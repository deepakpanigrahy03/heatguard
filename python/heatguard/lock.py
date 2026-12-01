"""One watchdog per machine.

The lock is a kernel file lock (flock) on a file whose content names the
holder. The kernel releases the lock when the holder dies, however it dies, so
pid reuse cannot fool it. A file that still names a holder while the kernel
lock is free means the previous watchdog died without releasing: that is a
stale lock. It is reported to the caller, which must run recovery before work.
"""

import fcntl
import json
import os
from typing import Any, Dict, Optional


class AlreadyRunning(RuntimeError):
    """Another watchdog holds the lock."""

    def __init__(self, holder):
        # type: (Optional[Dict[str, Any]]) -> None
        """Keep the holder description for the error message."""
        RuntimeError.__init__(self, "another watchdog is running: %s" % (holder or "unknown holder"))
        self.holder = holder


def _parse(text):
    # type: (str) -> Optional[Dict[str, Any]]
    """The holder description, or a raw marker when the content is damaged."""
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        return {"unparsed": text[:200]}


class InstanceLock(object):
    """Exclusive machine-wide lock; acquire() returns stale-holder info, if any."""

    def __init__(self, path):
        # type: (str) -> None
        """path: lock file location (from settings)."""
        self.path = path
        self._fd = None  # type: Optional[int]

    def acquire(self, holder):
        # type: (Dict[str, Any]) -> Optional[Dict[str, Any]]
        """
        Take the lock or raise AlreadyRunning.

        Args:
            holder: description of this watchdog (pid, watchdog id, start time).

        Returns:
            The previous holder's description when its lock was stale, else None.
        """
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            previous = _parse(os.pread(fd, 4096, 0).decode("utf-8", "replace"))
            os.close(fd)
            raise AlreadyRunning(previous)
        stale = _parse(os.pread(fd, 4096, 0).decode("utf-8", "replace"))
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps(holder, sort_keys=True).encode("utf-8"), 0)
        os.fsync(fd)
        self._fd = fd
        return stale

    def release(self):
        # type: () -> None
        """Clear the holder text (a clean exit leaves no stale marker), then unlock."""
        if self._fd is None:
            return
        os.ftruncate(self._fd, 0)
        os.fsync(self._fd)
        fcntl.flock(self._fd, fcntl.LOCK_UN)
        os.close(self._fd)
        self._fd = None
