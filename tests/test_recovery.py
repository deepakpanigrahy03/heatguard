"""Recovery after a crash: fake survivors and real surviving processes."""

import os
import signal
import subprocess
import sys
import time

from heatguard.idle import PlaceholderIdleVerifier
from heatguard.sensors import FakeSensorSource
from heatguard.statefile import atomic_write_json, read_json
from heatguard.states import State
from heatguard.watchdog import Watchdog
from heatguard.workload import Launcher, start_time

from conftest import Rig, make_settings


def _write_previous(rig, workload, state="RUNNING", boot=None, restarts=4):
    from heatguard.heartbeat import boot_id
    atomic_write_json(rig.dog.paths["state"], {
        "watchdog_id": "old", "session_id": "batch-7", "state": state, "restart_count": restarts,
        "workload": workload, "boot_id": boot if boot is not None else boot_id(),
    })


def test_fake_survivor_stopped_and_never_resumed(tmp_path):
    rig = Rig(tmp_path)
    rig.launcher.alive_set.add(4242)
    _write_previous(rig, {"command": ["work"], "leader_pid": 4242, "leader_start": 1,
                          "supervision": "process_group_only"})
    rig.dog.start()
    assert rig.dog.state is State.STOPPING and rig.dog.session_id == "batch-7"
    rig.until(State.PAUSED_ALERT)
    assert rig.launcher.terminated == [4242]
    rig.sensors.temp_c = 40.0
    rig.run_for(3600)
    assert rig.dog.state is State.PAUSED_ALERT and rig.launcher.launched == []
    kinds = [e["kind"] for e in rig.events()]
    assert kinds.index("recovery_started") < kinds.index("survivor_found")
    rig.dog.lock.release()


def test_no_survivor_still_pauses(tmp_path):
    rig = Rig(tmp_path)
    _write_previous(rig, {"command": ["work"], "leader_pid": 4242, "leader_start": 1,
                          "supervision": "process_group_only"})
    rig.dog.start()
    assert rig.dog.state is State.VERIFY_IDLE
    rig.until(State.PAUSED_ALERT)
    assert rig.launcher.terminated == []
    rig.dog.lock.release()


def test_previous_boot_pids_never_signalled(tmp_path):
    rig = Rig(tmp_path)
    rig.launcher.alive_set.add(4242)  # a pid that now belongs to someone else
    _write_previous(rig, {"command": ["work"], "leader_pid": 4242, "leader_start": 1,
                          "supervision": "process_group_only"}, boot="older-boot")
    rig.dog.start()
    rig.until(State.PAUSED_ALERT)
    assert rig.launcher.terminated == []
    rig.dog.lock.release()


def test_corrupt_state_file_means_recovery(tmp_path):
    rig = Rig(tmp_path)
    os.makedirs(os.path.dirname(rig.dog.paths["state"]), exist_ok=True)
    open(rig.dog.paths["state"], "w").write("{broken")
    rig.dog.start()
    rig.until(State.PAUSED_ALERT)
    rig.dog.lock.release()


def test_clean_previous_run_starts_normally(tmp_path):
    rig = Rig(tmp_path)
    _write_previous(rig, None, state="DONE")
    rig.dog.start()
    assert rig.dog.state is State.WAIT_START
    rig.dog.lock.release()


def test_auto_resume_still_needs_resume_and_start_rules(tmp_path):
    rig = Rig(tmp_path, recovery_auto_resume=True, test_mode=True)
    _write_previous(rig, None)
    rig.dog.start()
    rig.until(State.COOLING)
    rig.sensors.temp_c = 75.0  # above resume level: must wait
    rig.run_for(300)
    assert rig.dog.state is State.COOLING and rig.launcher.launched == []
    rig.sensors.temp_c = 50.0
    rig.until(State.RUNNING)
    assert rig.dog.restart_count == 5  # carried over and counted as a restart
    rig.dog.lock.release()


def test_stale_lock_reported_and_recovered(tmp_path):
    rig = Rig(tmp_path)
    os.makedirs(os.path.dirname(rig.dog.paths["lock"]), exist_ok=True)
    open(rig.dog.paths["lock"], "w").write('{"pid": 1, "watchdog_id": "ghost"}')
    rig.dog.start()
    kinds = [e["kind"] for e in rig.events()]
    assert "stale_lock" in kinds and "recovery_started" in kinds
    rig.until(State.PAUSED_ALERT)
    rig.dog.lock.release()


def test_real_surviving_group_is_stopped(tmp_path):
    """A real orphaned workload (process group with a child) is found and stopped."""
    survivor = subprocess.Popen(["sh", "-c", "sleep 600 & sleep 600; wait"], start_new_session=True)
    time.sleep(0.3)
    settings = make_settings(tmp_path, stop_grace_s=2.0, idle_placeholder_wait_s=1.0)
    rig = Rig(tmp_path)
    launcher = Launcher(settings, "w2", str(tmp_path / "run/hb.json"), str(tmp_path / "k.jsonl"))
    from heatguard.clock import SystemClock
    dog = Watchdog(settings, ["work"], FakeSensorSource({"temp_c": 45.0}), launcher,
                   PlaceholderIdleVerifier(1.0), SystemClock())
    _write_previous(rig, {"command": ["sh"], "leader_pid": survivor.pid,
                          "leader_start": start_time(survivor.pid),
                          "supervision": "process_group_only"})
    handle_members = None
    dog.start()
    assert dog.state is State.STOPPING
    for _ in range(50):
        if dog.state is State.PAUSED_ALERT:
            break
        dog.tick()
        time.sleep(0.2)
    survivor.wait(timeout=5)
    assert dog.state is State.PAUSED_ALERT
    assert not os.path.exists("/proc/%d" % survivor.pid) or survivor.poll() is not None
    from heatguard.workload import group_members
    assert group_members(survivor.pid, None) == []  # the child is gone too (zombies excluded)
    assert handle_members is None
    dog.lock.release()
