"""Items 4, 5, 6, 8, 11 and 12: fans, CPU throttle, memory guard, faster readings, session report."""

import json
import os

import pytest

from heatguard import api
from heatguard.machine import capabilities, read_cpu_throttle, read_fans, read_memory
from heatguard.states import State


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def test_fans_read_from_hwmon(tmp_path):
    _write(str(tmp_path / "hwmon3" / "name"), "thinkpad\n")
    _write(str(tmp_path / "hwmon3" / "fan1_input"), "2650\n")
    _write(str(tmp_path / "hwmon3" / "fan1_label"), "CPU Fan\n")
    _write(str(tmp_path / "hwmon4" / "name"), "acpi_fan\n")
    _write(str(tmp_path / "hwmon4" / "fan1_input"), "2\n")
    assert read_fans(str(tmp_path)) == {"thinkpad_cpu_fan": 2650.0, "acpi_fan_fan1": 2.0}


def test_cpu_throttle_counters_summed(tmp_path):
    assert read_cpu_throttle(str(tmp_path)) is None  # ARM: no counters
    _write(str(tmp_path / "cpu0" / "thermal_throttle" / "core_throttle_count"), "3\n")
    _write(str(tmp_path / "cpu0" / "thermal_throttle" / "package_throttle_count"), "5\n")
    _write(str(tmp_path / "cpu1" / "thermal_throttle" / "core_throttle_count"), "1\n")
    assert read_cpu_throttle(str(tmp_path)) == 9


def test_memory_from_meminfo(tmp_path):
    p = str(tmp_path / "meminfo")
    _write(p, "MemTotal:       125829120 kB\nMemFree:  1000 kB\nMemAvailable:   20971520 kB\n")
    assert read_memory(p) == {"mem_total_gb": 120.0, "mem_available_gb": 20.0}


def test_capabilities_say_what_cannot_be_read():
    caps = capabilities({"fans": "none", "fans_note": "acpi_fan always reads 2"},
                        {"fans": {}, "cpu_throttle_count": None, "mem_available_gb": 50.0}, None)
    assert caps["fan"] == "not readable: acpi_fan always reads 2"
    assert caps["cpu_throttle"].startswith("not readable")
    assert caps["gpu_slowdown"] == "not readable: no NVIDIA GPU"
    assert caps["memory"] == "readable"


def _rig(tmp_path, **extra):
    from conftest import Rig
    return Rig(tmp_path, **extra)


def test_memory_floor_stops_cleanly_and_returns_80(tmp_path):
    from heatguard.watchdog import EXIT_MEMORY_LOW
    rig = _rig(tmp_path, after_heat_stop="return", start_gate=False, memory_floor_gb=8.0, test_mode=True)
    free = {"gb": 40.0}
    rig.dog.machine.read = lambda: {"fans": {}, "cpu_throttle_count": None, "mem_total_gb": 120.0,
                                    "mem_available_gb": free["gb"]}
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.until(State.RUNNING, limit=3)
    assert rig.dog.state is State.RUNNING
    free["gb"] = 7.5  # a run slowly filling memory goes under the floor
    rig.until(State.DONE, limit=60)
    assert rig.dog.ended_by == "memory_low" and rig.dog.exit_code == EXIT_MEMORY_LOW


def test_memory_floor_pauses_in_restart_mode(tmp_path):
    rig = _rig(tmp_path, start_gate=False, memory_floor_gb=8.0, test_mode=True)
    rig.dog.machine.read = lambda: {"fans": {}, "cpu_throttle_count": None, "mem_total_gb": 120.0,
                                    "mem_available_gb": 2.0}
    rig.dog.start()
    rig.until(State.PAUSED_ALERT, limit=60)  # cooling does not free memory: a person decides
    assert rig.dog.pause_reason == "memory_low"


def test_fast_readings_within_ten_degrees_of_the_stop_level(tmp_path):
    rig = _rig(tmp_path, start_gate=False)
    rig.dog.start()
    rig.sensors.temp_c = 70.0
    rig.dog.tick()
    assert not rig.dog.fast()
    rig.sensors.temp_c = 82.5
    rig.dog.tick()
    assert rig.dog.fast()


def test_fast_tick_cannot_be_slower_than_tick(tmp_path):
    from conftest import make_settings
    from heatguard.settings import SettingsError
    with pytest.raises(SettingsError):
        make_settings(tmp_path, fast_tick_s=2.0)


def test_cpu_throttle_increase_is_an_event(tmp_path):
    rig = _rig(tmp_path, start_gate=False)
    counts = {"n": 10}
    rig.dog.machine.read = lambda: {"fans": {}, "cpu_throttle_count": counts["n"], "mem_total_gb": None,
                                    "mem_available_gb": None}
    rig.dog.start()
    rig.dog.tick()
    counts["n"] = 13
    rig.dog.tick()
    with open(rig.dog.paths["events"]) as f:
        ev = [json.loads(x) for x in f]
    hits = [e for e in ev if e["kind"] == "cpu_throttle"]
    assert len(hits) == 1 and hits[0]["delta"] == 3


def test_mem_check_refuses_an_oversized_model(monkeypatch):
    import heatguard.machine as m
    monkeypatch.setattr(m, "read_memory", lambda *a: {"mem_total_gb": 120.0, "mem_available_gb": 110.0})
    s = {"memory_safe_total_gb": 110.0, "memory_max_weights_gb": 65.0}
    ok = api.memory_check(30.0, settings=s)
    assert ok["ok"] and ok["projected_total_gb"] == 40.0
    big = api.memory_check(70.0, settings=s)
    assert big["ok"] is False and "weights 70.0 GB exceed" in big["reason"]
    reserve = api.memory_check(50.0, engine_fraction=0.9, settings=s)  # 10 in use + 108 reserved
    assert reserve["ok"] is False and reserve["projected_total_gb"] == 118.0
    assert api.memory_check(30.0, settings={})["ok"] is None


def test_report_from_a_recording(tmp_path):
    from heatguard.clock import FakeClock
    from heatguard.observe import SignalRecorder
    from heatguard.sensors import FakeSensorSource
    from conftest import make_settings
    s = make_settings(tmp_path)
    src = FakeSensorSource({"temp_c": 60.0})
    rec = SignalRecorder(s, src, FakeClock(), str(tmp_path / "rec"))
    rec.machine.read = lambda: {"fans": {}, "cpu_throttle_count": None, "mem_total_gb": 120.0, "mem_available_gb": 50.0}
    rec.run(duration_s=3)
    reports = [f for f in os.listdir(str(tmp_path / "rec")) if f.startswith("report_")]
    assert len(reports) == 1
    text = open(str(tmp_path / "rec" / reports[0])).read()
    assert "hottest:" in text and "cannot read:" in text and "lowest free 50.0 GB" in text
    summary = [f for f in os.listdir(str(tmp_path / "rec")) if f.startswith("summary_")][0]
    data = json.load(open(str(tmp_path / "rec" / summary)))
    assert data["report"]["missing"]["rows_without_reading"] == 0 and data["min_mem_available_gb"] == 50.0


def test_report_counts_stops_and_paused_time(tmp_path):
    from heatguard import report
    ev = str(tmp_path / "events.jsonl")
    rows = [{"kind": "transition", "to_state": "RUNNING", "wall": 100.0},
            {"kind": "gpu_slowdown_started", "label": "heat", "wall": 105.0},
            {"kind": "stop_rule", "rule": "hold", "value_c": 92.4, "wall": 110.0},
            {"kind": "transition", "to_state": "STOPPING", "reason": "over_temperature", "wall": 110.0},
            {"kind": "transition", "to_state": "COOLING", "wall": 115.0},
            {"kind": "transition", "to_state": "RUNNING", "wall": 170.0}]
    with open(ev, "w") as f:
        for r in rows:
            f.write(json.dumps(dict(r, watchdog_id="w1")) + "\n")
    summary = {"watchdog_id": "w1", "files": {"events": ev}, "peaks_c": {"zone0": 92.4}, "hottest_peak_c": 92.4}
    rep = report.build(summary)
    assert rep["stops"] == 1 and rep["paused_s"] == 60.0 and rep["hottest_sensor"] == "zone0"
    assert [e["event"] for e in rep["timeline"]][:3] == ["transition", "gpu_slowdown_started", "stop_rule"]


def test_hard_ceiling_has_its_own_exit_code_in_return_mode(tmp_path):
    from heatguard.watchdog import EXIT_HARD_CEILING
    rig = _rig(tmp_path, after_heat_stop="return", start_gate=False, hard_ceiling_c=95.0, test_mode=True)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.temp_c = 95.5
    rig.until(State.DONE, limit=60)
    assert rig.dog.ended_by == "hard_ceiling" and rig.dog.exit_code == EXIT_HARD_CEILING
    with open(rig.dog.paths["result"]) as f:
        result = json.load(f)
    assert result["ended_by"] == "hard_ceiling" and result["exit_code"] == 81


def test_hottest_now_works_without_a_run(tmp_path):
    from conftest import make_settings
    s = make_settings(tmp_path, sensor_source_options={"temp_c": 61.237})
    now = api.hottest_now(s)
    assert now["hottest_c"] == 61.24 and now["sensor"] == "fake0"


def test_return_mode_never_waits_for_a_person(tmp_path):
    from heatguard.watchdog import EXIT_NEEDS_REVIEW
    from heatguard.workload import LaunchError
    rig = _rig(tmp_path, after_heat_stop="return", start_gate=False)

    def refuse(command, run_index):
        raise LaunchError("cannot start workload: test")
    rig.launcher.launch = refuse
    rig.dog.start()
    rig.until(State.DONE, limit=10)
    assert rig.dog.exit_code == EXIT_NEEDS_REVIEW and rig.dog.ended_by == "needs_review"
    with open(rig.dog.paths["result"]) as f:
        assert json.load(f)["pause_reason"] == "launch_failed"


def test_a_command_that_ends_before_its_scope_is_ready_did_start():
    from heatguard.workload import Launcher, WorkloadHandle

    class Done(object):
        def poll(self):
            return 3
    launcher = Launcher.__new__(Launcher)
    launcher.s = {"scope_ready_timeout_s": 5.0, "keeper_poll_s": 0.01}
    launcher._procs = {4242: Done()}
    launcher._cgroup_of = staticmethod(lambda pid: None)
    handle = WorkloadHandle(["sh"], 4242, 1, "systemd_scope", scope="heatguard-x-0.scope")
    assert launcher._wait_cgroup(handle) is None   # not a launch failure
    assert launcher.poll_exit(handle) == 3          # its own code is handed back next tick
