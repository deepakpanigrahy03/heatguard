"""Keeper: sits with the workload and stops it when supervision is lost.

The watchdog starts the keeper; the keeper starts the workload in its own
process group. The keeper stops the whole workload when:

- the watchdog dies (the kernel sends a parent-death signal at once; a check
  of the parent id every poll covers systems without that signal), or
- the watchdog's heartbeat stops changing for stale_s seconds (a hung watchdog).

This closes the gap where a killed watchdog would leave the workload running
with nothing watching it. The keeper does not judge temperatures; that stays
with the watchdog.
"""

import argparse
import ctypes
import json
import logging
import os
import signal
import subprocess
import sys
import time
from typing import List, Optional

from heatguard.statefile import StateFileError, append_line, read_json
from heatguard.workload import cgroup_kill, group_members, start_time

logger = logging.getLogger("heatguard.keeper")

PR_SET_PDEATHSIG = 1  # Linux prctl option number (kernel ABI constant, not a tunable)
LOST_EXIT_CODE = 75  # exit code when the keeper stopped the workload itself (EX_TEMPFAIL)


class Keeper(object):
    """One keeper per workload launch."""

    def __init__(self, args):
        # type: (argparse.Namespace) -> None
        """args from parse_args()."""
        self.a = args
        self.lost = None  # type: Optional[str]
        self.stop_requested = False
        self._counter = None  # type: Optional[int]
        self._last_change = time.monotonic()

    def _event(self, kind, **fields):
        # type: (str, object) -> None
        """Append to the keeper's own event file; never raises."""
        record = dict(fields, kind=kind, watchdog_id=self.a.watchdog_id, keeper_pid=os.getpid(),
                      mono=time.monotonic(), wall=time.time())
        logger.info("keeper: %s %s", kind, fields)
        try:
            append_line(self.a.events, json.dumps(record, sort_keys=True))
        except OSError as e:
            logger.warning("keeper: cannot write event: %s", e)

    def _install_signals(self):
        # type: () -> None
        """SIGUSR1 = parent died (via prctl); SIGTERM/SIGINT = stop requested."""
        signal.signal(signal.SIGUSR1, lambda *_: setattr(self, "lost", "watchdog_exited"))
        signal.signal(signal.SIGTERM, lambda *_: setattr(self, "stop_requested", True))
        signal.signal(signal.SIGINT, lambda *_: setattr(self, "stop_requested", True))
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(PR_SET_PDEATHSIG, signal.SIGUSR1) != 0:
                logger.warning("keeper: prctl failed (errno %d); parent polling only", ctypes.get_errno())
        except (OSError, AttributeError) as e:
            logger.warning("keeper: no parent-death signal here (%s); parent polling only", e)

    def _loss_reason(self, now):
        # type: (float) -> Optional[str]
        """Why supervision is lost, or None while it is fine."""
        if self.lost:
            return self.lost
        if os.getppid() != self.a.parent_pid:
            return "watchdog_exited"
        try:
            data = read_json(self.a.heartbeat) or {}
        except StateFileError:
            data = {}  # a damaged beat is no beat
        if data.get("counter") is not None and data.get("counter") != self._counter:
            self._counter, self._last_change = data["counter"], now
        return "heartbeat_stale" if now - self._last_change > self.a.stale_s else None

    def _others(self):
        # type: () -> List[int]
        """Workload processes in this group, excluding the keeper."""
        me = os.getpid()
        return [p for p in group_members(me, start_time(me)) if p != me]

    def _signal_others(self, sig):
        # type: (int) -> None
        """Signal every workload process but not the keeper itself."""
        for pid in self._others():
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                continue

    def _stop_all(self, child):
        # type: (subprocess.Popen) -> None
        """SIGTERM, wait up to grace_s, then the cgroup kill switch or SIGKILL."""
        self._signal_others(signal.SIGTERM)
        deadline = time.monotonic() + self.a.grace_s
        while time.monotonic() < deadline and (child.poll() is None or self._others()):
            time.sleep(self.a.poll_s)
        child.poll()
        if not self._others():
            return
        self._event("forced_kill", remaining=self._others())
        self._signal_others(signal.SIGKILL)
        self._cgroup_kill()

    def _cgroup_kill(self):
        # type: () -> None
        """In a heatguard scope, kill everything in it (this ends the keeper too)."""
        try:
            with open("/proc/self/cgroup", "r") as f:
                path = [ln.strip()[3:] for ln in f if ln.startswith("0::")][0]
        except (OSError, IndexError):
            return
        if "/heatguard-" not in path or not path.endswith(".scope"):
            return
        self._event("cgroup_kill", cgroup=path)
        cgroup_kill(path)

    def run(self):
        # type: () -> int
        """Start the workload and watch it; returns the exit code for the watchdog."""
        self._install_signals()
        if os.getppid() != self.a.parent_pid:
            self._event("not_started", reason="watchdog already gone")
            return LOST_EXIT_CODE
        out = open(self.a.output, "ab") if self.a.output else None  # appended across restarts, never truncated
        if out is not None:
            out.write(("\n=== %s workload started: %s ===\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                                                " ".join(self.a.command))).encode())
            out.flush()
        child = subprocess.Popen(self.a.command, stdout=out, stderr=subprocess.STDOUT if out else None)
        self._event("workload_started", pid=child.pid, command=self.a.command)
        while True:
            code = child.poll()
            if code is not None:
                self._signal_others(signal.SIGTERM)  # sweep leftovers of a finished workload
                self._event("workload_exited", code=code)
                return code if code >= 0 else 128 - code
            reason = self._loss_reason(time.monotonic())
            if reason or self.stop_requested:
                self._event("stopping", reason=reason or "stop_requested")
                self._stop_all(child)
                return LOST_EXIT_CODE
            time.sleep(self.a.poll_s)


def parse_args(argv):
    # type: (List[str]) -> argparse.Namespace
    """Command line built by Launcher._keeper_command."""
    p = argparse.ArgumentParser(prog="heatguard-keeper")
    p.add_argument("--parent-pid", type=int, required=True)
    p.add_argument("--heartbeat", required=True)
    p.add_argument("--stale-s", type=float, required=True)
    p.add_argument("--poll-s", type=float, required=True)
    p.add_argument("--grace-s", type=float, required=True)
    p.add_argument("--events", required=True)
    p.add_argument("--watchdog-id", required=True)
    p.add_argument("--output", default=None, help="file the workload output is appended to")
    p.add_argument("command", nargs=argparse.REMAINDER)
    args = p.parse_args(argv)
    args.command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not args.command:
        p.error("no workload command after --")
    return args


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    """Entry point: python -m heatguard.keeper ... -- <command>."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    return Keeper(parse_args(sys.argv[1:] if argv is None else argv)).run()


if __name__ == "__main__":
    sys.exit(main())
