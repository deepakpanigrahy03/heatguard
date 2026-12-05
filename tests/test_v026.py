"""0.2.6: heatguard record, nanosecond times and format version, the not-available line, compact view."""

import csv
import io
import json
import os

import pytest

from heatguard.clock import FakeClock
from heatguard.events import FORMAT, EventLog
from heatguard.gpu import GpuSample
from heatguard.observe import SignalRecorder
from heatguard.profiles import ProfileSensorSource, load_profile
from heatguard.show import render

from conftest import GB10_PROFILE, GN100_HWMON, add_spbm_extras, make_settings, make_sysfs


class Gpu(object):
    def __init__(self, sample):
        self.sample = sample

    def read(self):
        return self.sample


def _source(tmp_path, spbm=True, status=None):
    thermal, hw = make_sysfs(str(tmp_path / "sys"))
    if spbm:
        add_spbm_extras(hw, status=status)
    gpu = Gpu(GpuSample("NVIDIA GB10", 66.0, 50.4, 96.0, 0.0, "fake", 1200.0))
    return ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hw, gpu), hw


def test_events_carry_ns_times_and_format(tmp_path):
    clock = FakeClock()
    log = EventLog(str(tmp_path / "e.jsonl"), "w1", "s1", clock)
    log.emit("x")
    e = json.loads(open(str(tmp_path / "e.jsonl")).read())
    assert e["format"] == FORMAT == 1
    assert e["wall_ns"] == int(round(e["wall"] * 1e9)) and e["mono_ns"] == int(round(e["mono"] * 1e9))


def test_record_writes_rows_events_and_summary_without_a_lock(tmp_path):
    src, hw = _source(tmp_path)
    settings = make_settings(tmp_path, clock_throttle_mhz=1400.0)
    rec = SignalRecorder(settings, src, FakeClock(), str(tmp_path / "rec"), "r1")
    assert rec.run(duration_s=4) == 5
    events = [json.loads(x) for x in open(str(tmp_path / "rec" / "events.jsonl"))]
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "record_started" and kinds[-1] == "record_stopped"
    assert "prochot_active" in kinds and "clock_throttled" in kinds
    assert events[0]["deciding_points"] == ["zone0", "zone1", "zone2", "zone3", "zone4", "zone5", "zone6"]
    rows = list(csv.DictReader(open(rec.csv.path)))
    assert len(rows) == 5 and rows[0]["state"] == "RECORDING" and rows[0]["prochot"] == "1"
    assert rows[0]["wall_ns"] and rows[0]["power_gpu_w"] == "50.4"
    summary = json.load(open(rec.csv.path.replace("samples_", "summary_").replace(".csv", ".json")))
    assert summary["prochot_ticks"] == 5 and summary["format"] == 1 and summary["final_state"] == "RECORDING"
    assert not os.path.exists(settings["lock_path"])  # record never takes the machine lock


def test_record_logs_prochot_turning_off(tmp_path):
    src, hw = _source(tmp_path)
    rec = SignalRecorder(make_settings(tmp_path), src, FakeClock(), str(tmp_path / "rec"), "r2")
    rec.tick()
    add_spbm_extras(hw, status={"prochot": 0, "pl_level": 0, "tj_max_c": 40})
    rec.tick()
    rec.close()
    kinds = [json.loads(x)["kind"] for x in open(str(tmp_path / "rec" / "events.jsonl"))]
    assert kinds.count("prochot_active") == 1 and kinds.count("prochot_cleared") == 1


def test_not_available_line_only_when_the_profile_expects_the_device(tmp_path):
    src, _ = _source(tmp_path, spbm=False)
    hw = [h for h in GN100_HWMON if h[0] != "spbm"]
    thermal, hwroot = make_sysfs(str(tmp_path / "spark"), hwmon=hw)
    profile = load_profile(GB10_PROFILE)
    spark = ProfileSensorSource(profile, thermal, hwroot)
    text = render(spark.read(), {"_profile": profile, "stop_c": 92.0}, None, {}, "now", spark.extras_last)
    assert "POWER AND STATUS: not available on this machine" in text
    generic = {k: v for k, v in profile.items() if k != "extras"}  # a platform with no such device
    text = render(spark.read(), {"_profile": generic, "stop_c": 92.0}, None, {}, "now", {})
    assert "POWER AND STATUS" not in text


def test_compact_drops_nvidia_table_and_shows_its_temperature_in_the_header(tmp_path):
    pytest.importorskip("rich")
    from rich.console import Console
    from heatguard import display
    src, _ = _source(tmp_path)
    readings = src.read()
    settings = {"_profile": load_profile(GB10_PROFILE), "stop_c": 92.0, "component_stop_devices": ["nvme"]}
    out = io.StringIO()
    Console(file=out, width=160, color_system=None).print(display.screen(
        readings, settings, src.gpu_last, {}, "now", src.extras_last, None, compact=True))
    text = out.getvalue()
    assert "RECORDED ONLY" not in text and "NVIDIA temp 66 C (recorded only)" in text
    assert "zone5, GPU" in text  # the hottest point, without nested brackets


def test_first_event_names_version_and_platform_and_summary_names_clock_rule(tmp_path):
    from heatguard import __version__
    src, hw = _source(tmp_path)
    settings = make_settings(tmp_path, clock_throttle_mhz=1400.0)
    settings["_profile"] = {"platform": "gb10"}
    rec = SignalRecorder(settings, src, FakeClock(), str(tmp_path / "rec"), "r9")
    rec.run(duration_s=1)
    first = json.loads(open(str(tmp_path / "rec" / "events.jsonl")).readline())
    assert first["kind"] == "record_started" and first["heatguard_version"] == __version__
    assert first["platform"] == "gb10"
    summary = json.load(open(rec.csv.path.replace("samples_", "summary_").replace(".csv", ".json")))
    assert summary["clock_throttle_mhz"] == 1400.0 and summary["clock_check_util_pct"] == 50.0
    assert summary["platform"] == "gb10"


def test_watchdog_started_names_version(tmp_path):
    from heatguard import __version__
    from heatguard.states import State
    from conftest import Rig
    rig = Rig(tmp_path)
    rig.dog.start()
    rig.until(State.RUNNING)
    started = [e for e in rig.events() if e["kind"] == "watchdog_started"][0]
    assert started["heatguard_version"] == __version__ and "platform" in started
