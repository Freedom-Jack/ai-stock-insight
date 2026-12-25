import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from ops import build_release, release_source as source


BASE = "/repos/Freedom-Jack/ai-stock-insight/releases"
API = "https://api.github.com" + BASE


def _asset(asset_id, name, data):
    return dict(id=asset_id, name=name, url=f"{API}/assets/{asset_id}", state="uploaded",
                digest="sha256:" + hashlib.sha256(data).hexdigest(), size=len(data))


def _connection(data=b"", location=None):
    connection = MagicMock()
    response = connection.getresponse.return_value.__enter__.return_value
    response.status = 302 if location else 200
    response.getheader.return_value = location
    response.read.side_effect = io.BytesIO(data).read
    return connection


class ReleaseSourceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, STOCKINSIGHT_RELEASE_TOKEN=""))
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.destination = root / "unpacked"
        output = root / "assets"
        files = {name: b"content" for name in build_release.REQUIRED}
        with (patch.object(build_release, "_files", return_value=files),
              patch.object(build_release, "_schema", return_value=21)):
            tag = build_release.build(root, "abcde" * 8, 27, output)
        self.info = (output / "stock-insight.json").read_bytes()
        self.zip = (output / "stock-insight.zip").read_bytes()
        self.release = dict(tag=tag, manifest=json.loads(self.info), asset_id=8)
        assets = [_asset(7, "stock-insight.json", self.info), _asset(8, "stock-insight.zip", self.zip)]
        self.meta = dict(id=6, url=API + "/6", immutable=True, prerelease=False,
                         target_commitish="abcde" * 8, draft=False, assets=assets, tag_name=tag)
        self.connect = self.enterContext(patch.object(source, "HTTPSConnection"))

    def test_packager_round_trip_and_private_redirect(self):
        hosts = [_connection(json.dumps(self.meta).encode()), _connection(self.info),
                 _connection(location="https://release-assets.githubusercontent.com/a?sig=fixture"),
                 _connection(self.zip)]
        self.connect.side_effect = hosts
        with patch.dict(os.environ, STOCKINSIGHT_RELEASE_TOKEN="fixture"):
            release = source.latest()
            self.assertEqual(release, self.release)
            source.extract(release, self.destination)
        self.assertEqual((self.destination / "ops/release_host.py").read_bytes(), b"content")
        self.assertEqual([c.args[0] for c in self.connect.call_args_list],
                         ["api.github.com"] * 3 + ["release-assets.githubusercontent.com"])
        calls = [c.request.call_args for c in hosts]
        self.assertEqual([c.args[1] for c in calls], [BASE + "/latest", BASE + "/assets/7",
                                                     BASE + "/assets/8", "/a?sig=fixture"])
        self.assertEqual(calls[2].kwargs["headers"]["Authorization"], "Bearer fixture")
        self.assertNotIn("Authorization", calls[-1].kwargs["headers"])

    def test_reject_unexpected_redirects_and_oversized_responses(self):
        for url in ("http://release-assets.githubusercontent.com/a", "https://elsewhere.invalid/",
                    "https://user@release-assets.githubusercontent.com/"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.connect.side_effect = [_connection(location=url)]
                source._get("/asset", 10, asset=True)
        self.connect.side_effect = [_connection(b"123456")]
        with self.assertRaises(ValueError):
            source._get("/asset", 5, asset=True)

    def test_require_official_immutable_release_and_matching_tag(self):
        for change in (dict(draft=True), dict(prerelease=True), dict(immutable=False), dict(id=7),
                       dict(target_commitish="abcde" * 7 + "abcda"),
                       dict(tag_name="stock-insight-26-abcdeabcdeab"), dict(assets=self.meta["assets"] * 2)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.connect.side_effect = [_connection(json.dumps(self.meta | change).encode()),
                                            _connection(self.info)]
                source.latest()

    def test_reject_invalid_github_assets_and_mismatched_downloads(self):
        for change in (dict(id=True), dict(url=API + "/assets/7"), dict(digest=None),
                       dict(digest="sha256:" + "0" * 64), dict(size=1), dict(state="open")):
            assets = self.meta["assets"]
            meta = self.meta | dict(assets=[assets[0], assets[1] | change])
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.connect.side_effect = [_connection(json.dumps(meta).encode()), _connection(self.info)]
                source.latest()
        self.connect.side_effect = [_connection(json.dumps(self.meta).encode()), _connection(self.info[:-1] + b" ")]
        with self.assertRaises(ValueError):
            source.latest()
        self.connect.side_effect = [_connection(self.zip[:-1] + b"!")]
        with self.assertRaises(ValueError):
            source.extract(self.release, self.destination)
        self.assertFalse(self.destination.exists())

    def test_reject_invalid_manifest_and_excessive_expansion_before_writing(self):
        manifest = self.release["manifest"]
        for change in (dict(format=True), dict(schema=0), dict(size=source.MAX_ZIP + 1),
                       dict(commit="a" * 12), dict(sha256="x" * 64), dict(sequence=3)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                source.extract(self.release | dict(manifest=manifest | change), self.destination)
        self.connect.assert_not_called()
        with zipfile.ZipFile(io.BytesIO(self.zip)) as bundle:
            bundle.filelist[0].file_size = 128 * 1024**2
            with self.assertRaisesRegex(ValueError, "limits"):
                source.check_archive(bundle, manifest)
        self.assertFalse(self.destination.exists())

    def test_reject_unsafe_names_links_duplicates_and_wrong_embedded_manifest(self):
        for name in ("../escape", "/absolute", "C:/test", "ops\\x", "NUL.txt", "a.", "a:b",
                     "RELEASE.json", "link", "release.json"):
            with self.subTest(name=name):
                data = io.BytesIO(self.zip)
                if name == "release.json":
                    manifest = self.release["manifest"] | {"contract": 2}
                else:
                    with zipfile.ZipFile(data, "a") as bundle:
                        entry = zipfile.ZipInfo(name)
                        entry.filename = name  # Keep raw backslashes even on Windows.
                        entry.create_system = 3
                        entry.external_attr = (stat.S_IFLNK if name == "link" else stat.S_IFREG) << 16
                        bundle.writestr(entry, b"content", compress_type=zipfile.ZIP_DEFLATED)
                    manifest = self.release["manifest"] | dict(size=len(data.getvalue()),
                                                                sha256=hashlib.sha256(data.getvalue()).hexdigest())
                self.connect.side_effect = [_connection(data.getvalue())]
                with self.assertRaises(ValueError):
                    source.extract(self.release | dict(manifest=manifest), self.destination)
                self.assertFalse(self.destination.exists())
                self.assertFalse((self.destination.parent / "escape").exists())

    def test_partial_extraction_is_removed_but_existing_directory_survives(self):
        self.connect.side_effect = [_connection(self.zip), _connection(self.zip)]
        with patch.object(source.shutil, "copyfileobj", side_effect=OSError), self.assertRaises(OSError):
            source.extract(self.release, self.destination)
        self.assertFalse(self.destination.exists())
        self.destination.mkdir()
        existing = self.destination / "existing"
        existing.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            source.extract(self.release, self.destination)
        self.assertEqual(existing.read_bytes(), b"original")
