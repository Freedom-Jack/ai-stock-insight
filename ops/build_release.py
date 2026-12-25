"""Build the two release assets from a single committed tree, never the live workspace."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile

from . import release_source


REQUIRED = {
    "pyproject.toml", "uv.lock", "ops/release_host.py", "ops/release_source.py",
    "ops/windows/dot.py", "ops/windows/notifications.py", "ops/windows/toast.py",
    "ops/windows/tray.py", "ops/windows/start-tray.pyw", "ops/windows/stock-insight.ico",
    "ops/windows/stock-insight.png", "stockinsight/__init__.py", "stockinsight/__main__.py",
    "stockinsight/db.py", "stockinsight/web.py", "stockinsight/release_status.py",
    "stockinsight/templates/workbench.html",
    "stockinsight/templates/assistant_status.html", "stockinsight/templates/research_review.html",
    "stockinsight/templates/stress_result.html", "stockinsight/static/workbench.js",
    "stockinsight/static/workbench.css",
}
MODULE = re.compile(r"stockinsight/(?!test_|tests\.)(?:[a-z_][a-z0-9_]*\.py|sql/[a-z_][a-z0-9_]*\.sql)")


def _files(root, commit):
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip() != commit:
        raise ValueError("Release commit must match HEAD")
    archive = subprocess.check_output([
        "git", "-c", "core.autocrlf=false", "archive", "--format=tar", commit, "--",
        "pyproject.toml", "uv.lock", "stockinsight", "ops",
    ], cwd=root)
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        for item in source:
            if item.name not in REQUIRED and not MODULE.fullmatch(item.name):
                continue
            if not item.isfile() or item.size == 0:
                raise ValueError(f"Expected a non-empty regular file: {item.name}")
            files[item.name] = source.extractfile(item).read()
    missing = REQUIRED - files.keys()
    if missing:
        raise ValueError(f"Missing release files: {sorted(missing)}")
    return files


def _schema(files):
    # Apply the packaged migrations to an empty in-memory database using only the standard library.
    with tempfile.TemporaryDirectory() as folder:
        for name, data in files.items():
            target = Path(folder, name)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        check = ("import sys; sys.path.insert(0, '.'); from stockinsight import db, release_status; "
                 "print(db.schema_version(db.connect(':memory:')), release_status.CONTRACT)")
        result = subprocess.run([sys.executable, "-I", "-B", "-S", "-c", check],
                                cwd=folder, capture_output=True, text=True)
        if result.returncode:
            raise ValueError(f"Packaged database check failed: {result.stderr}")
        schema, contract = map(int, result.stdout.split())
        if contract != 1:
            raise ValueError("Unsupported server contract")
        return schema


def _json(data):
    return (json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n").encode()


def build(root, commit, sequence, output):
    if not re.fullmatch("[0-9a-f]{40}", commit) or type(sequence) is not int or sequence <= 0:
        raise ValueError("Expected a full lowercase Git SHA and a positive sequence")
    files = _files(root, commit)
    info = dict(format=1, commit=commit, sequence=sequence, schema=_schema(files), contract=1)
    files["release.json"] = _json(info)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name)  # fixed timestamp, even on Windows
            entry.create_system = 3
            entry.external_attr = (stat.S_IFREG | 0o644) << 16
            bundle.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED)
    package = buffer.getvalue()
    tag = f"stock-insight-{sequence}-{commit[:12]}"
    manifest = dict(info, sha256=hashlib.sha256(package).hexdigest(), size=len(package))
    release_source.validate(tag, manifest)
    with zipfile.ZipFile(buffer) as bundle:
        release_source.check_archive(bundle, manifest)
    output.mkdir(parents=True)
    (output / "stock-insight.zip").write_bytes(package)
    (output / "stock-insight.json").write_bytes(_json(manifest))
    return tag


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--sequence", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(build(Path.cwd(), args.commit, args.sequence, args.output))
