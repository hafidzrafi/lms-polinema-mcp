"""Secure atomic file persistence helpers for credentials and sessions."""

import contextlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise OSError(f"Refusing to operate on symlink path: {path}")


def ensure_private_dir(directory: Path) -> None:
    """Create directory if missing and apply POSIX 0o700 permissions."""
    _reject_symlink(directory)
    created = not directory.exists()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix" and created:
        os.chmod(directory, 0o700)


def atomic_write_json(file_path: Path, data: Mapping[str, object]) -> None:
    """Atomically write JSON with POSIX 0o600 permissions.

    Writes to a sibling temporary file, applies fchmod while open, fsyncs,
    then replaces the target path so crashes cannot truncate existing data.
    """
    _reject_symlink(file_path)
    ensure_private_dir(file_path.parent)
    fd, tmp_name = tempfile.mkstemp(
        dir=file_path.parent, prefix=f".{file_path.name}.", suffix=".tmp"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if os.name == "posix":
                os.fchmod(handle.fileno(), 0o600)
            json.dump(data, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, file_path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink()
        raise
