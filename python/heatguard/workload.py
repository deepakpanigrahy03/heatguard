"""Launch, find and stop the workload.

The workload always runs under a keeper process (see keeper.py). The keeper is
started in a new session, so its process id is also the process group id and
the session id; the workload inherits both. Where systemd is available the
keeper also runs inside a transient systemd scope, whose cgroup (the kernel's
list of the scope's processes) catches children that left the process group.

Process ids are reused by the kernel, so a process is only treated as part of
the workload when its group and session match and it started no earlier than
the keeper. Signals go to that verified list, never blindly to a group id.
"""

import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

from heatguard.processes import default_table

logger = logging.getLogger(__name__)

CGROUP_ROOT = "/sys/fs/cgroup"
SUPERVISION_SCOPE = "systemd_scope"
SUPERVISION_GROUP = "process_group_only"


class LaunchError(RuntimeError):
    """The workload could not be started under supervision."""


@dataclass
class WorkloadHandle(object):
    """Everything needed to find the workload again, also after a crash."""

    command: List[str]
    leader_pid: int  # the keeper: also the process group id and session id
    leader_start: Optional[float]  # in start_unit; rules out a reused pid
    supervision: str
    start_unit: str = ""
    scope: Optional[str] = None
    cgroup: Optional[str] = None

    def to_state(self):
        # type: () -> Dict[str, Any]
        """Plain dictionary for the state file."""
        return asdict(self)

    @staticmethod
    def from_state(data):
        # type: (Dict[str, Any]) -> WorkloadHandle
        """Rebuild from the state file."""
        return WorkloadHandle(**{k: data.get(k) for k in WorkloadHandle.__dataclass_fields__})


def start_time(pid):
    # type: (int) -> Optional[float]
    """Start time of a process in the default table's unit; None when gone."""
    return default_table().start_of(pid)


def group_members(pgid, min_start):
    # type: (int, Optional[float]) -> List[int]
    """Live members of a keeper's group and session (see processes.py)."""
    return default_table().group_members(pgid, min_start)


def cgroup_procs(cgroup):
    # type: (str) -> Optional[List[int]]
    """Processes in a cgroup; None when the cgroup no longer exists."""
    try:
        with open(CGROUP_ROOT + cgroup + "/cgroup.procs", "r") as f:
            return [int(x) for x in f.read().split()]
    except OSError:
        return None


def cgroup_kill(cgroup):
    # type: (str) -> bool
    """Write the cgroup v2 kill switch: the kernel kills every process in it at once."""
    try:
        with open(CGROUP_ROOT + cgroup + "/cgroup.kill", "w") as f:
            f.write("1")
    except OSError as e:
        logger.warning("cgroup.kill failed for %s: %s", cgroup, e)
        return False
    return True


def systemd_scope_available(timeout_s):
    # type: (float) -> bool
    """True when a user scope can actually be created here (probed, not assumed)."""
    tool = shutil.which("systemd-run")
    if not tool:
        return False
    try:
        done = subprocess.run([tool, "--user", "--scope", "--quiet", "true"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning("systemd scope probe failed: %s", e)
        return False
    return done.returncode == 0


def _package_parent():
    # type: () -> str
    """Folder that contains the heatguard package, so the keeper can import it."""
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Launcher(object):
    """Starts the keeper (and through it the workload), signals and inspects it."""

    def __init__(self, settings, watchdog_id, heartbeat_path, keeper_events_path):
        # type: (Dict[str, Any], str, str, str) -> None
        """Decides once whether a systemd scope is used, and records why."""
        self.s, self.watchdog_id = settings, watchdog_id
        self.heartbeat_path, self.keeper_events_path = heartbeat_path, keeper_events_path
        self._procs = {}  # type: Dict[int, subprocess.Popen]
        self.output_path = None  # type: Optional[str]  # set by the watchdog: the workload's output log
        self.table = default_table()
        self.use_scope = self._decide_scope(settings["use_systemd_scope"], settings["scope_ready_timeout_s"])
        self.supervision = SUPERVISION_SCOPE if self.use_scope else SUPERVISION_GROUP

    @staticmethod
    def _decide_scope(mode, timeout_s):
        # type: (str, float) -> bool
        """never / always / auto; "always" without systemd is a start error."""
        if mode == "never":
            return False
        available = systemd_scope_available(timeout_s)
        if mode == "always" and not available:
            raise LaunchError("use_systemd_scope=always but a user scope cannot be created here")
        if not available:
            logger.warning("no systemd user scope here: process group supervision only")
        return available

    def _keeper_command(self, command):
        # type: (List[str]) -> List[str]
        """The keeper's own command line; it runs the workload after "--"."""
        s = self.s
        return [sys.executable, "-m", "heatguard.keeper",
                "--parent-pid", str(os.getpid()), "--heartbeat", self.heartbeat_path,
                "--stale-s", str(s["keeper_stale_s"]), "--poll-s", str(s["keeper_poll_s"]),
                "--grace-s", str(s["stop_grace_s"]), "--events", self.keeper_events_path,
                "--watchdog-id", self.watchdog_id] + (["--output", self.output_path] if self.output_path else []) \
            + ["--"] + list(command)

    def launch(self, command, run_index):
        # type: (List[str], int) -> WorkloadHandle
        """Start the workload under a keeper; inside a scope when available."""
        full = self._keeper_command(command)
        unit = "heatguard-%s-%d" % (self.watchdog_id, run_index) if self.use_scope else None
        if unit:
            full = [shutil.which("systemd-run") or "systemd-run", "--user", "--scope", "--quiet",
                    "--unit=" + unit] + full
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(p for p in (_package_parent(), env.get("PYTHONPATH")) if p)
        try:
            proc = subprocess.Popen(full, start_new_session=True, env=env)
        except OSError as e:
            raise LaunchError("cannot start workload: %s" % e)
        self._procs[proc.pid] = proc
        handle = WorkloadHandle(list(command), proc.pid, self.table.start_of(proc.pid), self.supervision,
                                start_unit=self.table.unit, scope=unit + ".scope" if unit else None)
        if unit:
            handle.cgroup = self._wait_cgroup(handle)
        return handle

    def _wait_cgroup(self, handle):
        # type: (WorkloadHandle) -> Optional[str]
        """systemd-run moves itself into the scope before it runs the keeper; wait for that.

        A command that has already finished (it can end within milliseconds) did start:
        its exit code is collected on the next tick, so this is not a launch failure.
        """
        deadline = time.monotonic() + self.s["scope_ready_timeout_s"]
        while time.monotonic() < deadline:
            path = self._cgroup_of(handle.leader_pid)
            if path and path.endswith("/" + handle.scope):
                return path
            if self.poll_exit(handle) is not None:
                return None  # started and already finished
            time.sleep(self.s["keeper_poll_s"])
        self.kill(handle)
        raise LaunchError("workload did not appear in scope %s" % handle.scope)

    @staticmethod
    def _cgroup_of(pid):
        # type: (int) -> Optional[str]
        """The cgroup v2 path of a process ("0::<path>" line)."""
        try:
            with open("/proc/%d/cgroup" % pid, "r") as f:
                lines = [ln.strip() for ln in f if ln.startswith("0::")]
        except OSError:
            return None
        return lines[0][3:] if lines else None

    def poll_exit(self, handle):
        # type: (WorkloadHandle) -> Optional[int]
        """The keeper's exit code when it has ended; None while running or not ours."""
        proc = self._procs.get(handle.leader_pid)
        return proc.poll() if proc is not None else None

    def members(self, handle):
        # type: (WorkloadHandle) -> List[int]
        """Verified workload processes: group members plus anything in the scope cgroup."""
        self.poll_exit(handle)  # reap our own keeper so a zombie is not counted
        found = set(self.table.group_members(handle.leader_pid, handle.leader_start))
        if handle.cgroup:
            found.update(cgroup_procs(handle.cgroup) or [])
        found.discard(os.getpid())  # never signal the watchdog itself
        return sorted(found)

    def alive(self, handle):
        # type: (WorkloadHandle) -> bool
        """True while any workload process remains."""
        return bool(self.members(handle))

    def terminate(self, handle):
        # type: (WorkloadHandle) -> None
        """Polite stop: SIGTERM to every verified process."""
        self._signal(handle, signal.SIGTERM)

    def kill(self, handle):
        # type: (WorkloadHandle) -> None
        """Forced stop: the cgroup kill switch when in a scope, plus SIGKILL to each process."""
        if handle.cgroup:
            cgroup_kill(handle.cgroup)
        self._signal(handle, signal.SIGKILL)

    def _signal(self, handle, sig):
        # type: (WorkloadHandle, int) -> None
        """Send sig to each verified process; one that just exited is not an error."""
        for pid in self.members(handle):
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                continue  # exited between listing and signalling
            except PermissionError as e:
                logger.warning("cannot signal pid %d: %s", pid, e)
