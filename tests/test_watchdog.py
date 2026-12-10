"""State machine behaviour with fake sensors, fake workloads and a fake clock."""

import json

import pytest

from heatguard.sensors import FAILED, FRESH
from heatguard.states import State
from heatguard.statefile import atomic_write_json, read_json


def started(rig):
    rig.dog.start()
    return rig


def test_full_cycle_without_test_mode_ends_paused(rig):
    """Placeholder idle is never verified: a thermal stop ends in PAUSED_ALERT."""
    started(rig)
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.STOPPING)
    rig.until(State.VERIFY_IDLE)
    rig.until(State.PAUSED_ALERT)
    assert rig.dog.pause_reason == "idle_not_verified"
    assert len(rig.launcher.launched) == 1


def test_stop_needs_consecutive_hits(rig):
    started(rig)
    rig.until(State.RUNNING)
    for value in (93.0, 80.0, 93.0, 80.0):  # never two in a row
        rig.sensors.temp_c = value
        rig.run_for(1)
    assert rig.dog.state is State.RUNNING


def test_full_cycle_in_test_mode_restarts(rig_factory):
    rig = started(rig_factory(test_mode=True, restart_command=["work", "--resume"]))
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.COOLING)
    rig.sensors.temp_c = 69.0
    rig.until(State.WAIT_START)
    rig.sensors.temp_c = 50.0
    rig.until(State.RUNNING)
    assert rig.launcher.launched == [["work"], ["work", "--resume"]]
    assert rig.dog.restart_count == 1


def test_start_rule_waits_for_hold(rig):
    started(rig)
    rig.sensors.temp_c = 60.0
    rig.run_for(100)
    assert rig.dog.state is State.WAIT_START
    rig.sensors.temp_c = 50.0
    rig.run_for(29)
    assert rig.dog.state is State.WAIT_START
    rig.run_for(3)
    assert rig.dog.state is State.RUNNING


def test_sensor_loss_stops_and_stays_paused_after_restore(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.sensors.quality = FAILED
    rig.until(State.PAUSED_ALERT)
    assert rig.launcher.terminated  # workload stopped
    rig.sensors.quality = FRESH
    rig.sensors.temp_c = 40.0
    rig.run_for(3600)  # an hour of perfect readings
    assert rig.dog.state is State.PAUSED_ALERT
    assert len(rig.launcher.launched) == 1


def test_reader_exception_counts_as_loss(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.sensors.raise_error = OSError("reader gone")
    rig.until(State.PAUSED_ALERT)
    kinds = [e["kind"] for e in rig.events()]
    assert "monitoring_lost" in kinds


def test_short_dropout_below_loss_time_does_not_stop(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.sensors.quality = FAILED
    rig.run_for(2)
    rig.sensors.quality = FRESH
    rig.run_for(10)
    assert rig.dog.state is State.RUNNING


def test_required_sensor_missing_counts_as_loss(rig_factory):
    rig = started(rig_factory(required_sensors=["fake0", "zone6"]))
    rig.run_for(5)
    assert rig.dog.state is State.PAUSED_ALERT
    assert rig.dog.pause_reason == "sensor_loss"


def test_operator_resume_needs_resume_then_start_rule(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.PAUSED_ALERT)
    atomic_write_json(rig.dog.paths["request"], {"action": "resume"})
    rig.sensors.temp_c = 50.0
    rig.run_for(1)
    assert rig.dog.state is State.WAIT_START and rig.dog.need_resume_rule
    rig.run_for(50)  # resume hold is 60 s: not yet
    assert len(rig.launcher.launched) == 1
    rig.run_for(15)  # resume rule met; start hold (30 s) begins
    assert len(rig.launcher.launched) == 1
    rig.until(State.RUNNING)
    assert len(rig.launcher.launched) == 2


def test_resume_refused_while_monitoring_lost(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.sensors.quality = FAILED
    rig.until(State.PAUSED_ALERT)
    atomic_write_json(rig.dog.paths["request"], {"action": "resume"})
    rig.run_for(2)
    assert rig.dog.state is State.PAUSED_ALERT
    assert any(e["kind"] == "request_refused" for e in rig.events())


def test_restart_ceiling_never_overrides_paused(rig_factory):
    rig = started(rig_factory(restart_ceiling=5))
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.PAUSED_ALERT)
    rig.sensors.temp_c = 40.0
    rig.run_for(7200)
    assert rig.dog.restart_count == 0 and rig.dog.state is State.PAUSED_ALERT


def test_restart_ceiling_reached_pauses(rig_factory):
    rig = started(rig_factory(test_mode=True, restart_ceiling=1, escalation_stops=10))
    for _ in range(2):
        rig.sensors.temp_c = 50.0
        rig.until(State.RUNNING)
        rig.sensors.temp_c = 93.0
        rig.until(State.COOLING)
    rig.sensors.temp_c = 50.0
    rig.until(State.PAUSED_ALERT)
    assert rig.dog.pause_reason == "restart_ceiling" and rig.dog.restart_count == 1


def test_escalation_pauses(rig_factory):
    rig = started(rig_factory(test_mode=True, escalation_stops=2))
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.COOLING)
    rig.sensors.temp_c = 50.0
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.until(State.PAUSED_ALERT)
    assert rig.dog.pause_reason == "escalation"


def test_wall_clock_jump_does_not_shorten_hold(rig):
    started(rig)
    rig.sensors.temp_c = 50.0
    rig.run_for(10)
    rig.clock.jump_wall(86400)  # date jumps a day forward
    rig.run_for(10)
    assert rig.dog.state is State.WAIT_START  # 20 s of a 30 s hold
    rig.clock.jump_wall(-86400 * 2)  # and back
    rig.run_for(12)
    assert rig.dog.state is State.RUNNING


def test_stubborn_workload_is_killed_after_grace(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.launcher.stubborn.add(rig.dog.handle.leader_pid)
    rig.sensors.temp_c = 93.0
    rig.until(State.STOPPING)
    rig.run_for(9)
    assert rig.dog.state is State.STOPPING and not rig.launcher.killed
    rig.until(State.VERIFY_IDLE)
    assert rig.launcher.killed


def test_workload_completes_done(rig):
    started(rig)
    rig.until(State.RUNNING)
    rig.launcher.finish(rig.dog.handle.leader_pid, 0)
    rig.run_for(1)
    assert rig.dog.state is State.DONE


def test_workload_failure_ends_with_its_own_code_and_last_lines(rig):
    # heatguard records how the workload ended and hands back; rerunning is the caller's decision
    started(rig)
    rig.until(State.RUNNING)
    with open(rig.dog.paths["workload_log"], "w") as f:
        f.write("step 1 ok\nTraceback: boom\n")
    rig.launcher.finish(rig.dog.handle.leader_pid, 137)  # killed by SIGKILL (128 + 9)
    rig.run_for(1)
    assert rig.dog.state is State.DONE and rig.dog.ended_by == "workload_failed" and rig.dog.exit_code == 137
    ev = [e for e in rig.events() if e["kind"] == "workload_exited"][0]
    assert ev["signal"] == "SIGKILL" and ev["last_lines"] == ["step 1 ok", "Traceback: boom"]
    result = json.load(open(rig.dog.paths["result"]))
    assert result["ended_by"] == "workload_failed" and result["exit_code"] == 137


def test_cancel_stops_workload_first(rig):
    started(rig)
    rig.until(State.RUNNING)
    atomic_write_json(rig.dog.paths["request"], {"action": "cancel"})
    rig.until(State.CANCELLED)
    assert rig.launcher.terminated


def test_refuses_pause_while_workload_alive(rig):
    started(rig)
    rig.until(State.RUNNING)
    with pytest.raises(RuntimeError, match="alive"):
        rig.dog._pause("test")


def test_state_file_written_on_every_transition(rig):
    started(rig)
    rig.until(State.RUNNING)
    data = read_json(rig.dog.paths["state"])
    assert data["state"] == "RUNNING" and data["workload"]["leader_pid"] == rig.dog.handle.leader_pid
    assert data["supervision"] == "process_group_only" and data["session_id"]
    transitions = [e for e in rig.events() if e["kind"] == "transition"]
    assert [t["to_state"] for t in transitions] == ["WAIT_START", "RUNNING"]
    assert [e["seq"] for e in rig.events()] == list(range(1, len(rig.events()) + 1))


def test_heartbeat_written_every_tick(rig):
    started(rig)
    rig.run_for(5)
    beat = json.loads(open(rig.dog.paths["heartbeat"]).read())
    assert beat["counter"] == 6  # one at start plus five ticks


def test_hard_ceiling_stops_at_once_and_readings_over_the_level_are_logged(tmp_path):
    from conftest import Rig
    rig = Rig(tmp_path, hard_ceiling_c=95.0, stop_hits=5)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 93.0
    rig.run_for(2)
    assert rig.dog.state is State.RUNNING  # held 2 of 5 readings: not yet
    rig.sensors.temp_c = 96.0
    rig.until(State.STOPPING)
    kinds = [e for e in rig.events() if e["kind"] in ("over_stop_level", "stop_rule")]
    assert [e for e in kinds if e["kind"] == "stop_rule"][0]["rule"] == "ceiling"
    assert sum(1 for e in kinds if e["kind"] == "over_stop_level") >= 2



def test_return_mode_ends_after_a_heat_stop_with_its_own_code(tmp_path):
    from conftest import Rig
    from heatguard.watchdog import EXIT_HEAT_STOP
    rig = Rig(tmp_path, after_heat_stop="return", start_gate=False, test_mode=True)  # test mode accepts idle
    rig.dog.start()
    rig.until(State.RUNNING)  # no start gate: starts at once
    assert [e for e in rig.events() if e["kind"] == "start_rule_met"][0]["gate"] == "caller"
    rig.sensors.temp_c = 96.0
    rig.until(State.DONE, limit=60)
    assert rig.dog.ended_by == "heat_stop" and rig.dog.exit_code == EXIT_HEAT_STOP
    result = json.load(open(rig.dog.paths["result"]))
    assert result["stop_reason"] == "hard_ceiling" or result["stop_reason"] == "over_temperature"
    assert rig.launcher.terminated  # the workload was stopped before the run ended


def test_return_mode_sensor_loss_has_its_own_code(tmp_path):
    from conftest import Rig
    from heatguard.watchdog import EXIT_SENSOR_LOSS
    rig = Rig(tmp_path, after_heat_stop="return", start_gate=False)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = None
    rig.until(State.DONE, limit=60)
    assert rig.dog.ended_by == "sensor_loss" and rig.dog.exit_code == EXIT_SENSOR_LOSS


def test_after_heat_stop_value_is_checked(tmp_path):
    from conftest import make_settings
    from heatguard.settings import SettingsError
    with pytest.raises(SettingsError):
        make_settings(tmp_path, after_heat_stop="sometimes")



def test_return_mode_says_when_idle_was_not_verified(tmp_path):
    from conftest import Rig
    from heatguard.watchdog import EXIT_HEAT_STOP_UNVERIFIED
    rig = Rig(tmp_path, after_heat_stop="return", start_gate=False)  # the stand-in idle check never confirms
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 96.0
    rig.until(State.DONE, limit=60)
    assert rig.dog.ended_by == "heat_stop_idle_unverified" and rig.dog.exit_code == EXIT_HEAT_STOP_UNVERIFIED
