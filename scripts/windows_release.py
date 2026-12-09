"""Build the Windows desktop MSIX and generate an App Installer feed from a trusted signed package."""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / "ops" / "windows"
PACKAGE_NS = "http://schemas.microsoft.com/appx/manifest/foundation/windows10"
FEED_NS = "http://schemas.microsoft.com/appx/appinstaller/2018"
NAME = "StockInsight.Desktop"


def sdk(tool):
    folder = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/bin"
    candidates = [p for p in folder.glob(f"*/x64/{tool}.exe") if re.fullmatch(r"[\d.]+", p.parents[1].name)]
    if not candidates:
        raise ValueError(f"Install the Windows SDK containing {tool}.")
    return max(candidates, key=lambda p: tuple(map(int, p.parents[1].name.split("."))))


def build(output, publisher, offline=False):
    if platform.machine().upper() not in ("AMD64", "X86_64") or os.name != "nt":
        raise ValueError("Build with 64-bit CPython on Windows.")
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    numbers = version.split(".")
    if len(numbers) != 3 or any(not n.isdecimal() or int(n) > 65535 for n in numbers):
        raise ValueError("Use a three-part numeric release version.")
    output.mkdir(parents=True, exist_ok=True)
    target = output / f"StockInsight-{version}-x64.msix"
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        folder = Path(temp)
        stage = folder / "package"
        runtime = stage / "runtime"
        runtime.mkdir(parents=True)
        base = Path(sys.base_prefix)
        for name in ("python.exe", "pythonw.exe", "LICENSE.txt"):
            shutil.copy2(base / name, runtime / name)
        for path in base.glob("*.dll"):
            shutil.copy2(path, runtime / path.name)
        for name in ("DLLs", "Lib"):
            shutil.copytree(
                base / name,
                runtime / name,
                ignore=shutil.ignore_patterns("site-packages", "__pycache__", "*.pyc"),
            )
        requirements = folder / "requirements.txt"
        uv = shutil.which("uv")
        if not uv:
            raise ValueError("Install uv to assemble the locked desktop runtime.")
        offline_flags = ["--offline"] if offline else []
        subprocess.run(
            [
                uv,
                "export",
                "--locked",
                "--no-default-groups",
                "--extra",
                "fiscal",
                "--no-emit-project",
                "--quiet",
                "--output-file",
                requirements,
                *offline_flags,
            ],
            cwd=ROOT,
            check=True,
        )
        subprocess.run(
            [
                uv,
                "pip",
                "install",
                "--python",
                sys.executable,
                "--target",
                runtime / "Lib/site-packages",
                "--no-deps",
                "--require-hashes",
                "--only-binary",
                ":all:",
                "-r",
                requirements,
                *offline_flags,
            ],
            check=True,
        )
        # Include product source and public tracked examples only. Workspaces live outside this input set.
        for name in ("stockinsight", "stockwatch"):
            src = ROOT / name
            for path in src.rglob("*.py"):
                dest = stage / path.relative_to(ROOT)
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        for name in ("templates", "fixtures"):
            shutil.copytree(ROOT / "stockinsight" / name, stage / "stockinsight" / name)
        icon = ROOT / "stockinsight/stock-insight.ico"
        shutil.copy2(icon, stage / "stockinsight" / icon.name)
        examples = (
            subprocess.check_output(["git", "ls-files", "-z", "--", "examples"], cwd=ROOT)
            .decode()
            .split("\0")
        )
        for name in filter(None, examples):
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, dest)
        for name in ("pyproject.toml", "uv.lock"):
            shutil.copy2(ROOT / name, stage / name)
        (stage / "desktop-release.json").write_text(json.dumps({"version": version}), encoding="utf-8")
        (stage / "Assets").mkdir()
        subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-File",
                OPS / "New-DesktopAssets.ps1",
                "-Icon",
                icon,
                "-Destination",
                stage / "Assets",
            ],
            check=True,
        )
        compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        subprocess.run(
            [
                compiler,
                "/nologo",
                "/target:winexe",
                "/platform:x64",
                f"/win32icon:{icon}",
                f"/out:{stage / 'StockInsight.exe'}",
                OPS / "StockInsight.cs",
            ],
            check=True,
        )
        manifest = (OPS / "desktop-package.xml").read_text(encoding="utf-8")
        (stage / "AppxManifest.xml").write_text(
            manifest.replace("@VERSION@", version + ".0").replace(
                "@PUBLISHER@", escape(publisher, {'"': "&quot;"})
            ),
            encoding="utf-8",
        )
        subprocess.run(
            [
                runtime / "python.exe",
                "-E",
                "-s",
                "-B",
                "-c",
                "from stockinsight import desktop_host, web; import exchange_calendars, mcp, win32gui",
            ],
            cwd=stage,
            check=True,
        )
        packed = folder / "output.msix"
        subprocess.run([sdk("makeappx"), "pack", "/d", stage, "/p", packed, "/l"], check=True)
        packed.rename(target)
    return target


def feed(package, base_url, output):
    url = urlsplit(base_url)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError("Choose an HTTPS release directory.")
    subprocess.run([sdk("signtool"), "verify", "/pa", package], check=True)
    with zipfile.ZipFile(package) as contents:
        identity = ET.fromstring(contents.read("AppxManifest.xml")).find(f"{{{PACKAGE_NS}}}Identity")
    if identity is None or identity.get("Name") != NAME or identity.get("ProcessorArchitecture") != "x64":
        raise ValueError("Choose the signed Stock Insight desktop package.")
    base = base_url.rstrip("/") + "/"
    attrs = {k: identity.attrib[k] for k in ("Name", "Version", "Publisher", "ProcessorArchitecture")}
    root = ET.Element(
        "AppInstaller",
        xmlns=FEED_NS,
        Version=attrs["Version"],
        Uri=urljoin(base, "StockInsight.appinstaller"),
    )
    ET.SubElement(root, "MainPackage", attrs, Uri=urljoin(base, quote(package.name)))
    settings = ET.SubElement(root, "UpdateSettings")
    ET.SubElement(
        settings, "OnLaunch", HoursBetweenUpdateChecks="4", ShowPrompt="true", UpdateBlocksActivation="false"
    )
    ET.SubElement(settings, "AutomaticBackgroundTask")
    ET.indent(root)
    output.mkdir(parents=True, exist_ok=True)
    target = output / "StockInsight.appinstaller"
    if target.exists():
        previous = ET.parse(target).getroot().find(f"{{{FEED_NS}}}MainPackage")
        if previous is None or any(
            previous.get(k) != attrs[k] for k in ("Name", "Publisher", "ProcessorArchitecture")
        ):
            raise ValueError("Keep the existing update channel's package identity.")
        if tuple(map(int, attrs["Version"].split("."))) < tuple(
            map(int, previous.attrib["Version"].split("."))
        ):
            raise ValueError("Publish a higher package version to this channel.")
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as stream:
        file = Path(stream.name)
        ET.ElementTree(root).write(stream, encoding="utf-8", xml_declaration=True)
    try:
        file.replace(target)
    finally:
        file.unlink(missing_ok=True)
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    pack = actions.add_parser("build")
    pack.add_argument("--publisher", required=True)
    pack.add_argument("--offline", action="store_true")
    channel = actions.add_parser("feed")
    channel.add_argument("--package", type=Path, required=True)
    channel.add_argument("--base-url", required=True)
    for command in (pack, channel):
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        build(args.output.resolve(), args.publisher, args.offline)
        if args.action == "build"
        else feed(args.package, args.base_url, args.output.resolve())
    )
