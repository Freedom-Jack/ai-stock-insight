"""Download immutable Stock Insight releases. This module also runs outside the application."""
from contextlib import closing
import hashlib
from http.client import HTTPSConnection
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
from urllib.parse import urlsplit
import zipfile


_API = "api.github.com"
_RELEASES = "/repos/Freedom-Jack/ai-stock-insight/releases"
_ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com",
                "github-releases.githubusercontent.com"}
MAX_ZIP = 64 * 1024**2
_WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)
_REQUIRED = {"release.json", "pyproject.toml", "uv.lock", "ops/release_host.py",
             "ops/release_source.py", "stockinsight/__init__.py"}


def _get(path, limit, *, asset=False):
    host = _API
    headers = {"User-Agent": "stock-insight-release",
               "Accept": "application/octet-stream" if asset else "application/vnd.github+json"}
    if token := os.getenv("STOCKINSIGHT_RELEASE_TOKEN"):
        if not token.isascii() or not token.isprintable():
            raise ValueError("Invalid GitHub token")
        headers["Authorization"] = f"Bearer {token}"
    while True:
        with closing(HTTPSConnection(host, timeout=20)) as connection:
            connection.request("GET", path, headers=headers)
            with connection.getresponse() as response:
                if response.status == 302 and asset and host == _API:
                    url = urlsplit(response.getheader("Location", ""))
                    if url.scheme != "https" or url.netloc not in _ASSET_HOSTS or url.fragment:
                        raise ValueError("Unexpected GitHub asset redirect")
                    host = url.netloc
                    path = url.path + ("?" + url.query if url.query else "")
                    headers = {"User-Agent": "stock-insight-release"}
                    continue
                if response.status != 200:
                    raise ValueError(f"GitHub release request failed ({response.status})")
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise ValueError("Oversized GitHub response")
                return data


def _positive(value):
    return type(value) is int and value > 0


def _asset(release, name, limit):
    matches = [a for a in release["assets"] if a["name"] == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one GitHub asset named {name}")
    asset = matches[0]
    if (not _positive(asset["id"]) or asset["state"] != "uploaded"
            or asset["url"] != f"https://{_API}{_RELEASES}/assets/{asset['id']}"
            or not _positive(asset["size"]) or asset["size"] > limit
            or not re.fullmatch("sha256:[0-9a-f]{64}", asset.get("digest") or "")):
        raise ValueError(f"Invalid GitHub metadata for {name}")
    return asset


def _download(asset_id, size, sha256):
    if not _positive(asset_id) or not _positive(size) or size > MAX_ZIP:
        raise ValueError("Invalid release asset ID or size")
    data = _get(f"{_RELEASES}/assets/{asset_id}", size, asset=True)
    if len(data) != size or hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError("Release asset integrity check failed")
    return data


def validate(tag: str, manifest: dict) -> None:
    numbers = {"format", "sequence", "contract", "schema", "size"}
    if (not isinstance(manifest, dict) or manifest.keys() != numbers | {"commit", "sha256"}
            or not all(_positive(manifest[k]) for k in numbers) or manifest["format"] != 1
            or manifest["size"] > MAX_ZIP
            or not isinstance(manifest["commit"], str) or not isinstance(manifest["sha256"], str)
            or not re.fullmatch("[0-9a-f]{40}", manifest["commit"])
            or not re.fullmatch("[0-9a-f]{64}", manifest["sha256"])
            or tag != f"stock-insight-{manifest['sequence']}-{manifest['commit'][:12]}"):
        raise ValueError("Invalid release manifest or tag")


def latest() -> dict:
    release = json.loads(_get(f"{_RELEASES}/latest", 2 * 1024**2))
    if (release.get("immutable") is not True or release.get("draft") is not False
            or release.get("prerelease") is not False or not _positive(release["id"])
            or release["url"] != f"https://{_API}{_RELEASES}/{release['id']}"):
        raise ValueError("Expected an immutable, published GitHub release")
    info = _asset(release, "stock-insight.json", 16384)
    package = _asset(release, "stock-insight.zip", MAX_ZIP)
    manifest = json.loads(_download(info["id"], info["size"], info["digest"][7:]).decode("utf-8"))
    validate(release["tag_name"], manifest)
    if (release["target_commitish"] != manifest["commit"] or info["id"] == package["id"]
            or manifest["size"] != package["size"]
            or "sha256:" + manifest["sha256"] != package["digest"]):
        raise ValueError("Release manifest disagrees with GitHub assets")
    return dict(tag=release["tag_name"], manifest=manifest, asset_id=package["id"])


def check_archive(bundle: zipfile.ZipFile, manifest: dict) -> None:
    if len(bundle.filelist) > 4096 or sum(i.file_size for i in bundle.filelist) > 128 * 1024**2:
        raise ValueError("Release exceeds extraction limits")
    seen = set()
    for item in bundle.filelist:
        name = item.orig_filename
        if (name != item.filename or name.lower() in seen or len(name) > 240
                or any(not re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_.-]*", p)
                       or p.endswith(".") or _WINDOWS_DEVICE.match(p)
                       for p in name.split("/"))
                or item.create_system != 3 or not stat.S_ISREG(item.external_attr >> 16)
                or item.compress_type != zipfile.ZIP_DEFLATED or item.flag_bits & 1):
            raise ValueError("Unsafe or unexpected release entry")
        seen.add(name.lower())
    if not _REQUIRED.issubset(bundle.namelist()):
        raise ValueError("Incomplete release archive")
    expected = {k: v for k, v in manifest.items() if k not in {"sha256", "size"}}
    encoded = (json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if bundle.getinfo("release.json").file_size != len(encoded) or bundle.read("release.json") != encoded:
        raise ValueError("Inconsistent embedded release manifest")


def extract(release: dict, destination: Path) -> None:
    """Extract regular files into a fresh directory only after verifying both manifests."""
    manifest = release["manifest"]
    validate(release["tag"], manifest)
    data = _download(release["asset_id"], manifest["size"], manifest["sha256"])
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        check_archive(bundle, manifest)
        destination.mkdir(mode=0o700)
        try:
            for item in bundle.filelist:
                path = destination / item.filename
                path.parent.mkdir(exist_ok=True, parents=True)
                with bundle.open(item) as src, path.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                    if dst.tell() != item.file_size:
                        raise ValueError("Truncated release entry")
        except BaseException:
            shutil.rmtree(destination)
            raise
