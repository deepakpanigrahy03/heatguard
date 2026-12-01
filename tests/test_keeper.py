"""The keeper with real processes: watchdog death, hung watchdog, normal exit."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "python")

# A stand-in watchdog: launches the workload through the real Launcher (no
# systemd), beats the heartbeat while told to, and prints the group id.
PARENT = r"""
import sys, time, json, os
sys.path.insert(0, %(src)r)
from heatguard.workload import Launcher
from heatguard.heartbeat import HeartbeatWriter
from heatguard.clock import SystemClock
s = {"use_systemd_scope": "never", "scope_ready_timeout_s": 5.0, "keeper_stale_s": %(stale)s,
     "keeper_poll_s": 0.1, "stop_grace_s": 1.0}
hb = HeartbeatWriter(%(hb)r, "w", SystemClock())
hb.beat("RUNNING")
l = Launcher(s, "w", %(hb)r, %(ev)r)
h = l.launch(%(cmd)r, 0)
print(h.leader_pid, flush=True)
end = time.monotonic() + %(beat_for)s
code = None
while code is None:
    if time.monotonic() < end:
        hb.beat("RUNNING")
    code = l.poll_exit(h)
    time.sleep(0.1)
print("exit", code, flush=True)
"""

WORK = ["sh", "-c", "sleep 600 & sleep 600; wait"]


def _start(tmp_path, cmd=WORK, beat_for=600, stale=1.0):
    code = PARENT % {"src": SRC, "hb": str(tmp_path / "hb.json"), "ev": str(tmp_path / "k.jsonl"),
                     "cmd": cmd, "beat_for": beat_for, "stale": stale}
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    pgid = int(parent.stdout.readline())
    return parent, pgid


def _group_alive(pgid):
    """Live, non-zombie members (zombies are finished processes not yet collected)."""
    sys.path.insert(0, SRC)
    from heatguard.workload import group_members
    return bool(group_members(pgid, None))


def _wait_gone(pgid, limit_s=8.0):
    end = time.monotonic() + limit_s
    while time.monotonic() < end:
        if not _group_alive(pgid):
            return True
        time.sleep(0.1)
    return False


def _events(tmp_path):
    return [json.loads(x) for x in open(str(tmp_path / "k.jsonl"))]


def test_watchdog_sigkill_stops_workload(tmp_path):
    parent, pgid = _start(tmp_path)
    time.sleep(0.5)
    assert _group_alive(pgid)
    parent.send_signal(signal.SIGKILL)
    parent.wait()
    assert _wait_gone(pgid), "workload kept running after the watchdog was killed"
    assert any(e["kind"] == "stopping" and e["reason"] == "watchdog_exited" for e in _events(tmp_path))


def test_hung_watchdog_stops_workload(tmp_path):
    parent, pgid = _start(tmp_path, beat_for=0.5, stale=1.0)  # stops beating, stays alive
    time.sleep(0.3)
    assert _group_alive(pgid)
    assert _wait_gone(pgid), "workload kept running with a hung watchdog"
    assert any(e["kind"] == "stopping" and e["reason"] == "heartbeat_stale" for e in _events(tmp_path))
    parent.wait(timeout=10)


def test_workload_exit_code_passes_through(tmp_path):
    parent, pgid = _start(tmp_path, cmd=["sh", "-c", "exit 7"])
    out = parent.stdout.readline().split()
    parent.wait(timeout=10)
    assert out == ["exit", "7"]


def test_keeper_refuses_to_start_without_parent(tmp_path):
    from heatguard.keeper import LOST_EXIT_CODE
    env = dict(os.environ, PYTHONPATH=SRC)
    done = subprocess.run([sys.executable, "-m", "heatguard.keeper", "--parent-pid", "1",
                           "--heartbeat", str(tmp_path / "hb"), "--stale-s", "1", "--poll-s", "0.1",
                           "--grace-s", "1", "--events", str(tmp_path / "k.jsonl"),
                           "--watchdog-id", "w", "--", "sleep", "600"], env=env, timeout=10)
    assert done.returncode == LOST_EXIT_CODE
