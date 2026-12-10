"""Service paths and per-workspace credentials. Callers pass the workspace directory."""

import os
import re
import secrets
import stat
import tempfile
from pathlib import Path


_ENV = {"web": "STOCKINSIGHT_WEB_PASSWORD", "mcp": "STOCKINSIGHT_MCP_KEY",
        "portfolio": "STOCKINSIGHT_PORTFOLIO_KEY"}


def data_dir():
    configured = os.environ.get("STOCKINSIGHT_DATA_DIR")
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "StockInsight" / "v1"
    return Path(os.getenv("XDG_STATE_HOME") or (Path.home() / ".local" / "state")) / "stockinsight" / "v1"


def local_path(value):
    """Reject links and reparse points when resolving a private store or backup."""
    path = Path(value).absolute()
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Choose a workspace path without links or junctions.")
    return path.resolve()


def _private(path, *, create=False):
    if os.name == "nt":
        from .private_windows import check_access
        check_access(path, create=create)
    else:
        info = path.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise ValueError("Workspace and credential files must be private to the service user.")


def ensure_workspace(directory):
    folder = local_path(directory)
    try:
        folder.mkdir(mode=0o700, parents=True)
    except FileExistsError:
        if not folder.is_dir():
            raise
    else:
        _private(folder, create=True)
    _private(folder)
    return folder


def _directory(directory, *, create):
    folder = local_path(Path(directory) / "secrets")
    if create:
        try:
            folder.mkdir(mode=0o700, parents=True)
        except FileExistsError:
            pass
        else:
            _private(folder, create=True)
    if folder.exists():
        _private(folder)
    return folder


def _read(path):
    path = local_path(path)
    if not path.is_file():
        raise FileNotFoundError(path)
    _private(path)
    with path.open("rb") as stream:
        data = stream.read(8193)
    if not 0 < len(data) <= 8192:
        raise ValueError("Invalid private credential file.")
    return data


def _publish(folder, name, data):
    # Linking a finished file prevents concurrent initializers seeing a partial key.
    stream = tempfile.NamedTemporaryFile(dir=folder, delete=False)
    path = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(path, folder / name)
        if os.name == "posix":
            fd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        path.unlink(missing_ok=True)


def secret(directory, name, create=False):
    variable = _ENV[name]
    configured = os.getenv(variable)
    if configured:
        if len(configured) > 2048 or any(ord(c) < 32 or ord(c) > 126 for c in configured):
            raise ValueError(f"Invalid service credential in {variable}.")
        return configured
    folder = _directory(directory, create=create)
    path = folder / name
    if create and not path.exists():
        try:
            _publish(folder, name, secrets.token_urlsafe(36).encode("ascii"))
        except FileExistsError:
            pass
    try:
        return _read(path).decode("ascii")
    except FileNotFoundError:
        return None


def _ref(value):
    if not isinstance(value, str) or not re.fullmatch("sub-[a-f0-9]{48}", value):
        raise ValueError("Invalid subscription secret reference.")
    return value


def store_subscription(directory, raw):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 8192:
        raise ValueError("Invalid subscription credential.")
    name = "sub-" + secrets.token_hex(24)
    _publish(_directory(directory, create=True), name, raw)
    return name


def read_subscription(directory, ref):
    return _read(_directory(directory, create=False) / _ref(ref))


def remove_subscription(directory, ref):
    (_directory(directory, create=False) / _ref(ref)).unlink(missing_ok=True)
