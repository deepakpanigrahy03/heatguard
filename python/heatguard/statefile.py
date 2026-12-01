"""Atomic JSON files that survive a power cut.

Write to a temporary file in the same folder, flush it to disk, rename it over
the old file, then flush the folder. A crash at any point leaves either the old
complete file or the new complete file, never a half-written one.
"""

import json
import os
from typing import Any, Dict, Optional


class StateFileError(RuntimeError):
    """The file exists but cannot be parsed: recovery must treat it as doubt."""


def _fsync_dir(folder):
    # type: (str) -> None
    """Flush the folder entry so the rename itself survives a power cut."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write_json(path, data, durable=True):
    # type: (str, Dict[str, Any], bool) -> None
    """
    Replace path with data as JSON, atomically.

    Args:
        path: target file.
        data: JSON-serialisable dictionary.
        durable: flush to disk; False for memory-backed files such as the heartbeat.
    """
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = "%s.tmp.%d" % (path, os.getpid())
    with open(tmp, "w") as f:
        json.dump(data, f, sort_keys=True)
        f.write("\n")
        f.flush()
        if durable:
            os.fsync(f.fileno())
    os.replace(tmp, path)  # atomic on POSIX within one filesystem
    if durable:
        _fsync_dir(folder)


def read_json(path):
    # type: (str) -> Optional[Dict[str, Any]]
    """The parsed file, None when absent; StateFileError when unreadable."""
    try:
        with open(path, "r") as f:
            text = f.read()
    except FileNotFoundError:
        return None
    try:
        data = json.loads(text)
    except ValueError as e:
        raise StateFileError("cannot parse %s: %s" % (path, e))
    if not isinstance(data, dict):
        raise StateFileError("%s does not hold a JSON object" % path)
    return data


def append_line(path, line):
    # type: (str, str) -> None
    """Append one line and flush it to disk before returning."""
    with open(path, "a") as f:
        f.write(line + "\n")
        f.flush()
        os.fsync(f.fileno())
