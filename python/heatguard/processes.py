"""Find the workload's processes on Linux and on macOS.

Process ids are reused by the kernel, so a process only counts as part of the
workload when its process group and session match the keeper's and it started
no earlier than the keeper. Two backends report those facts:

- Linux reads /proc directly: fast, start time in clock ticks since boot.
- Other POSIX systems (macOS) ask `ps` once per call and use os.getsid();
  start time in seconds since the epoch (one-second resolution).

Start times are only compared within one machine, so the two units never mix;
the handle records which unit it holds.
"""

import logging
import os
import subprocess
import sys
import time
from abc import ABC, abstractmethod
from typing import List, NamedTuple, Optional

logger = logging.getLogger(__name__)

PROC_ROOT = "/proc"
# Field positions in /proc/<pid>/stat counted after the ")" that ends the
# command name (kernel ABI, see proc(5)): state, ppid, pgrp, session, ... starttime.
_STAT_STATE, _STAT_PGRP, _STAT_SESSION, _STAT_START = 0, 2, 3, 19
_PS_COLUMNS = "pid=,pgid=,stat=,lstart="
_PS_TIME_FORMAT = "%a %b %d %H:%M:%S %Y"  # lstart in the C locale, e.g. "Mon Nov 30 18:07:15 2026"


class ProcInfo(NamedTuple):
    """What the workload checks need to know about one process."""

    pid: int
    pgrp: int
    session: Optional[int]  # None when the system will not say (another user's process)
    start: float
    zombie: bool


class ProcessTable(ABC):
    """A view of the system's processes."""

    unit = ""

    @abstractmethod
    def info(self, pid):
        # type: (int) -> Optional[ProcInfo]
        """Facts about one process; None when it is gone."""

    @abstractmethod
    def in_group(self, pgid):
        # type: (int) -> List[ProcInfo]
        """Every process whose process group is pgid."""

    def start_of(self, pid):
        # type: (int) -> Optional[float]
        """Start time of a process in this table's unit; None when gone."""
        found = self.info(pid)
        return found.start if found else None

    def group_members(self, pgid, min_start):
        # type: (int, Optional[float]) -> List[int]
        """Live members of the keeper's group and session, started no earlier than it."""
        members = []
        for p in self.in_group(pgid):
            if p.zombie or p.session != pgid:
                continue  # zombies have finished; another session is not ours
            if min_start is None or p.start >= min_start:
                members.append(p.pid)
        return members


class LinuxProcTable(ProcessTable):
    """Reads /proc/<pid>/stat."""

    unit = "clock_ticks_since_boot"

    def __init__(self, root=PROC_ROOT):
        # type: (str) -> None
        """root is injectable for tests."""
        self.root = root

    def _fields(self, pid):
        # type: (int) -> Optional[List[str]]
        """Fields after the command name; None when the process is gone."""
        try:
            with open(os.path.join(self.root, str(pid), "stat"), "r") as f:
                text = f.read()
        except OSError:
            return None
        return text.rsplit(")", 1)[-1].split()

    def info(self, pid):
        # type: (int) -> Optional[ProcInfo]
        """One process from /proc."""
        f = self._fields(pid)
        if not f:
            return None
        return ProcInfo(pid, int(f[_STAT_PGRP]), int(f[_STAT_SESSION]), float(f[_STAT_START]),
                        f[_STAT_STATE] == "Z")

    def in_group(self, pgid):
        # type: (int) -> List[ProcInfo]
        """Scan /proc once."""
        found = []
        for name in os.listdir(self.root):
            info = self.info(int(name)) if name.isdigit() else None
            if info is not None and info.pgrp == pgid:
                found.append(info)
        return found


class PsProcessTable(ProcessTable):
    """Asks `ps` (works on macOS and on Linux)."""

    unit = "epoch_seconds"

    def _run(self, extra):
        # type: (List[str]) -> List[ProcInfo]
        """Run ps in the C locale and parse every line it prints."""
        env = dict(os.environ, LC_ALL="C", LANG="C")
        try:
            out = subprocess.run(["ps", "-o", _PS_COLUMNS] + extra, capture_output=True, text=True,
                                 env=env, check=False).stdout
        except OSError as e:
            logger.warning("ps failed: %s", e)
            return []
        rows = []
        for line in out.splitlines():
            parsed = self._parse(line)
            if parsed is not None:
                rows.append(parsed)
        return rows

    @staticmethod
    def _parse(line):
        # type: (str) -> Optional[ProcInfo]
        """pid, pgid, stat, then the start date with spaces in it."""
        parts = line.split(None, 3)
        if len(parts) < 4 or not parts[0].isdigit():
            return None
        try:
            start = time.mktime(time.strptime(parts[3].strip(), _PS_TIME_FORMAT))
        except ValueError:
            return None
        pid = int(parts[0])
        return ProcInfo(pid, int(parts[1]), _session(pid), start, parts[2].startswith("Z"))

    def info(self, pid):
        # type: (int) -> Optional[ProcInfo]
        """One process."""
        rows = self._run(["-p", str(pid)])
        return rows[0] if rows else None

    def in_group(self, pgid):
        # type: (int) -> List[ProcInfo]
        """All processes, filtered by group."""
        return [p for p in self._run(["-A"]) if p.pgrp == pgid]


def _session(pid):
    # type: (int) -> Optional[int]
    """Session id, or None when the process is gone or belongs to someone else."""
    try:
        return os.getsid(pid)
    except (ProcessLookupError, PermissionError):
        return None


def default_table():
    # type: () -> ProcessTable
    """/proc on Linux, ps elsewhere."""
    if sys.platform.startswith("linux") and os.path.isdir(os.path.join(PROC_ROOT, "self")):
        return LinuxProcTable()
    return PsProcessTable()
