"""Heartbeat: a file the watchdog rewrites every tick, as proof it is alive.

Readers compare the stored monotonic time with their own. CLOCK_MONOTONIC is
shared by every process on one boot, so the comparison is valid across
processes; the boot id guards against a file left over from before a reboot.
"""

import os
import subprocess
import sys
from typing import Any, Dict, NamedTuple, Optional

from heatguard.statefile import StateFileError, atomic_write_json, read_json

BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"


def boot_id():
    # type: () -> Optional[str]
    """This boot's id: Linux /proc boot_id; macOS kern.bootsessionuuid; None elsewhere (checks skipped).

    Process ids from before a reboot mean nothing now, so the watchdog never signals them.
    """
    try:
        with open(BOOT_ID_PATH, "r") as f:
            return f.read().strip()
    except OSError:
        pass
    if sys.platform == "darwin":
        try:
            out = subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
            return out or None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


class HeartbeatStatus(NamedTuple):
    """Result of reading a heartbeat."""

    status: str  # "fresh", "stale" or "missing"
    age_s: Optional[float]
    data: Optional[Dict[str, Any]]


class HeartbeatWriter(object):
    """Writes the heartbeat file; the counter increases by one per beat."""

    def __init__(self, path, watchdog_id, clock):
        # type: (str, str, Any) -> None
        """path lives in memory-backed /run, so no disk flush is needed."""
        self.path, self.watchdog_id, self.clock = path, watchdog_id, clock
        self.counter = 0
        self._boot = boot_id()

    def beat(self, state):
        # type: (str) -> None
        """Write one beat with the current state."""
        self.counter += 1
        atomic_write_json(self.path, {
            "watchdog_id": self.watchdog_id, "counter": self.counter, "state": state,
            "mono": self.clock.monotonic(), "wall": self.clock.wall(),
            "boot_id": self._boot, "pid": os.getpid(),
        }, durable=False)

    def remove(self):
        # type: () -> None
        """Delete on clean exit, so readers see "missing" rather than "stale"."""
        try:
            os.remove(self.path)
        except FileNotFoundError:
            return


def read_heartbeat(path, stale_s, now_mono, this_boot=None):
    # type: (str, float, float, Optional[str]) -> HeartbeatStatus
    """
    Report whether the heartbeat is fresh.

    Args:
        path: heartbeat file.
        stale_s: age beyond which the beat counts as stale.
        now_mono: the reader's monotonic time.
        this_boot: current boot id (looked up when None).

    Returns:
        HeartbeatStatus; an unreadable file counts as stale, never as fresh.
    """
    try:
        data = read_json(path)
    except StateFileError:
        return HeartbeatStatus("stale", None, None)
    if data is None:
        return HeartbeatStatus("missing", None, None)
    this_boot = boot_id() if this_boot is None else this_boot
    if this_boot and data.get("boot_id") and data["boot_id"] != this_boot:
        return HeartbeatStatus("stale", None, data)  # written before a reboot
    age = now_mono - float(data.get("mono", float("-inf")))
    return HeartbeatStatus("fresh" if age <= stale_s else "stale", age, data)
