"""Runner-watchdog protocol: idempotent commands and the runner heartbeat monitor."""

import json
import os

from heatguard import commands as hc
from heatguard.runner_heartbeat import ABSENT, FRESH, STALE, RunnerHeartbeatMonitor


def _send(state_dir, cid, ctype, **extra):
    os.makedirs(os.path.join(state_dir, "commands"), exist_ok=True)
    with open(os.path.join(state_dir, "commands", cid + ".json"), "w") as f:
        json.dump(dict(extra, protocol=hc.PROTOCOL, command_id=cid, command_type=ctype), f)


def test_command_handled_once_and_first_outcome_stands(tmp_path):
    calls = []
    inbox = hc.CommandInbox(str(tmp_path), "wd-1", {"resume": lambda c: (calls.append(c) or ("accepted", None, 7))})
    _send(str(tmp_path), "c1", "resume")
    assert [a["outcome"] for a in inbox.poll()] == ["accepted"]
    _send(str(tmp_path), "c1", "resume")              # duplicate resume, same command id
    assert inbox.poll() == [] and len(calls) == 1      # never starts the same attempt twice
    again = hc.CommandInbox(str(tmp_path), "wd-1", {"resume": lambda c: ("accepted", None, 8)})
    assert again.outcome("c1")["watchdog_seq"] == 7    # a restarted watchdog keeps the first outcome


def test_unknown_type_and_handler_error_are_refused(tmp_path):
    def broken(cmd):
        raise RuntimeError("no workload")
    inbox = hc.CommandInbox(str(tmp_path), "wd-1", {"stop": broken})
    _send(str(tmp_path), "a", "dance")
    _send(str(tmp_path), "b", "stop")
    assert sorted(a["outcome"] for a in inbox.poll()) == ["refused", "refused"]


def test_workload_view_mapping():
    assert hc.workload_view("RUNNING", True, None, None) == hc.RUNNING
    assert hc.workload_view("COOLING", False, None, "thermal") == hc.STOPPED_THERMAL
    assert hc.workload_view("VERIFY_IDLE", False, -15, "runner") == hc.STOPPED
    assert hc.workload_view("PAUSED_ALERT", False, None, None) == hc.PAUSED
    assert hc.workload_view("DONE", False, 0, None) == hc.EXITED


def test_runner_heartbeat_change_based_and_latched(tmp_path):
    path = str(tmp_path / "runner_heartbeat.json")
    mon = RunnerHeartbeatMonitor(path, limit_s=60)
    assert mon.check(0.0) == ABSENT
    for i, t in enumerate((1.0, 30.0, 59.0)):
        with open(path, "w") as f:
            json.dump({"counter": i}, f)
        assert mon.check(t) == FRESH
    assert mon.check(100.0) == FRESH                    # 41 s without change: still under the limit
    assert mon.check(119.5) == STALE                    # 60.5 s with no update at all
    with open(path, "w") as f:
        json.dump({"counter": 99}, f)
    assert mon.check(120.0) == STALE                    # never resumes because the heartbeat comes back
    mon.reset()
    assert mon.check(121.0) == FRESH
