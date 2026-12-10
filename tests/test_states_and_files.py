"""States, lock, state file, heartbeat, events, settings."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from heatguard.clock import FakeClock
from heatguard.events import EventLog
from heatguard.heartbeat import HeartbeatWriter, read_heartbeat
from heatguard.lock import AlreadyRunning, InstanceLock
from heatguard.settings import SettingsError, load_settings
from heatguard.statefile import StateFileError, atomic_write_json, read_json
from heatguard.states import TRANSITIONS, IllegalTransition, State, check_transition

from conftest import make_settings

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "python")


# ----- states ---------------------------------------------------------------

def test_design_transitions_allowed():
    for a, b in [(State.WAIT_START, State.RUNNING), (State.RUNNING, State.STOPPING),
                 (State.STOPPING, State.VERIFY_IDLE), (State.VERIFY_IDLE, State.COOLING),
                 (State.COOLING, State.WAIT_START), (State.RUNNING, State.DONE),
                 (State.PAUSED_ALERT, State.WAIT_START)]:
        check_transition(a, b)


def test_every_live_state_can_pause_and_cancel():
    for state, targets in TRANSITIONS.items():
        if state in (State.DONE, State.CANCELLED):
            assert targets == set()
            continue
        assert State.CANCELLED in targets
        if state is not State.PAUSED_ALERT:
            assert State.PAUSED_ALERT in targets


@pytest.mark.parametrize("a,b", [(State.PAUSED_ALERT, State.RUNNING), (State.COOLING, State.RUNNING),
                                 (State.DONE, State.WAIT_START), (State.CANCELLED, State.RUNNING),
                                 (State.STOPPING, State.RUNNING)])
def test_illegal_transitions_refused(a, b):
    with pytest.raises(IllegalTransition):
        check_transition(a, b)


# ----- lock -----------------------------------------------------------------

def test_second_instance_refused(tmp_path):
    path = str(tmp_path / "x.lock")
    first = InstanceLock(path)
    assert first.acquire({"pid": 1, "watchdog_id": "a"}) is None
    with pytest.raises(AlreadyRunning) as info:
        InstanceLock(path).acquire({"pid": 2, "watchdog_id": "b"})
    assert info.value.holder["watchdog_id"] == "a"
    first.release()
    assert InstanceLock(path).acquire({"pid": 3}) is None  # clean release: no stale report


def test_stale_lock_from_killed_process_reported(tmp_path):
    path = str(tmp_path / "x.lock")
    code = ("import sys,time; sys.path.insert(0,%r); from heatguard.lock import InstanceLock;"
            "InstanceLock(%r).acquire({'pid': 0, 'watchdog_id': 'dead'}); print('held', flush=True);"
            "time.sleep(60)") % (SRC, path)
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "held"
    with pytest.raises(AlreadyRunning):
        InstanceLock(path).acquire({"pid": 9})
    proc.send_signal(signal.SIGKILL)
    proc.wait()
    lock = InstanceLock(path)
    stale = lock.acquire({"pid": 9, "watchdog_id": "new"})
    assert stale["watchdog_id"] == "dead"  # reported, not silently taken over
    lock.release()


# ----- state file -----------------------------------------------------------

def test_atomic_write_and_read(tmp_path):
    path = str(tmp_path / "s" / "state.json")
    atomic_write_json(path, {"state": "RUNNING", "n": 1})
    atomic_write_json(path, {"state": "STOPPING", "n": 2})
    assert read_json(path) == {"state": "STOPPING", "n": 2}
    assert [f for f in os.listdir(os.path.dirname(path)) if ".tmp." in f] == []


def test_crash_during_write_keeps_old_file(tmp_path):
    path = str(tmp_path / "state.json")
    atomic_write_json(path, {"state": "RUNNING"})
    with open(path + ".tmp.999", "w") as f:  # a writer that died half-way
        f.write('{"state": "STOP')
    assert read_json(path) == {"state": "RUNNING"}


def test_missing_and_corrupt_state_file(tmp_path):
    assert read_json(str(tmp_path / "none.json")) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(StateFileError):
        read_json(str(bad))


# ----- heartbeat ------------------------------------------------------------

def test_heartbeat_fresh_then_stale(tmp_path):
    clock = FakeClock()
    path = str(tmp_path / "hb.json")
    assert read_heartbeat(path, 3.0, clock.monotonic()).status == "missing"
    writer = HeartbeatWriter(path, "w1", clock)
    writer.beat("RUNNING")
    assert read_heartbeat(path, 3.0, clock.monotonic()).status == "fresh"
    clock.advance(2.0)
    assert read_heartbeat(path, 3.0, clock.monotonic()).status == "fresh"
    clock.advance(2.0)
    status = read_heartbeat(path, 3.0, clock.monotonic())
    assert status.status == "stale" and status.age_s == pytest.approx(4.0)
    writer.beat("RUNNING")
    assert read_heartbeat(path, 3.0, clock.monotonic()).data["counter"] == 2


def test_heartbeat_from_previous_boot_is_stale(tmp_path):
    clock = FakeClock()
    path = str(tmp_path / "hb.json")
    HeartbeatWriter(path, "w1", clock).beat("RUNNING")
    data = json.loads(open(path).read())
    data["boot_id"] = "another-boot"
    open(path, "w").write(json.dumps(data))
    assert read_heartbeat(path, 3.0, clock.monotonic(), this_boot="this-boot").status == "stale"


def test_heartbeat_with_real_clock(tmp_path):
    from heatguard.clock import SystemClock
    path = str(tmp_path / "hb.json")
    HeartbeatWriter(path, "w1", SystemClock()).beat("RUNNING")
    assert read_heartbeat(path, 3.0, time.monotonic()).status == "fresh"


# ----- events ---------------------------------------------------------------

def test_events_sequence_and_ids(tmp_path):
    log = EventLog(str(tmp_path / "e.jsonl"), "w1", "s1", FakeClock())
    assert log.emit("a") == 1
    assert log.emit("b", x=2) == 2
    lines = [json.loads(x) for x in open(str(tmp_path / "e.jsonl"))]
    assert [(e["seq"], e["kind"], e["watchdog_id"], e["session_id"]) for e in lines] == \
        [(1, "a", "w1", "s1"), (2, "b", "w1", "s1")]


# ----- settings -------------------------------------------------------------

def test_settings_refuse_without_thermal_values():
    with pytest.raises(SettingsError, match="required"):
        load_settings(env={})


def test_settings_unknown_key_refused(tmp_path):
    with pytest.raises(SettingsError, match="unknown"):
        make_settings(tmp_path, stop_temp=90)


def test_settings_order_and_env(tmp_path):
    f = tmp_path / "s.json"
    base = make_settings(tmp_path)
    f.write_text(json.dumps({k: base[k] for k in ("sensor_source", "sensor_loss_s", "start_max_c",
                                                  "start_hold_s", "stop_c", "stop_hits", "resume_max_c",
                                                  "resume_hold_s", "escalation_stops",
                                                  "escalation_window_s", "restart_ceiling")}))
    s = load_settings(str(f), env={"HEATGUARD_STOP_C": "91"}, overrides=["stop_hits=3"])
    assert s["stop_c"] == 91 and s["stop_hits"] == 3


def test_settings_level_order_checked(tmp_path):
    with pytest.raises(SettingsError, match="start_max_c"):
        make_settings(tmp_path, resume_max_c=95.0)


def test_adopt_not_offered(tmp_path):
    with pytest.raises(SettingsError, match="recovery_on_survivor"):
        make_settings(tmp_path, recovery_on_survivor="adopt")
