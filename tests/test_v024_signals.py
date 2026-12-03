"""0.2.4: placeholder limits, spark_hwmon power/status, PROCHOT and clock events, session summary, show."""

import csv
import json

import pytest

from heatguard.gpu import GpuSample
from heatguard.linux import read_hwmon_extras, read_status
from heatguard.profiles import ProfileSensorSource, _plausible, load_profile
from heatguard.record import SamplesCsv, SessionSummary, flatten_extras
from heatguard.sensors import CHIP, FRESH, Reading
from heatguard.show import render
from heatguard.states import State
from heatguard.watchdog import Watchdog

from conftest import GB10_PROFILE, Rig, add_spbm_extras, make_sysfs


def test_placeholder_limits_are_not_published():
    assert _plausible(65261.85) is None and _plausible(-273.15) is None and _plausible(None) is None
    assert _plausible(84.85) == 84.85 and _plausible(105.0) == 105.0


def test_spbm_extras_reader(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    add_spbm_extras(hw)
    found = read_hwmon_extras(hw, "spbm")
    assert found["power_w"]["gpu"] == pytest.approx(50.4) and found["power_w"]["dc_input"] == pytest.approx(66.0)
    assert found["energy_j"]["gpu"] == pytest.approx(123.456)
    assert read_status(found["dir"]["path"], ["prochot", "pl_level", "missing"]) == \
        {"prochot": 1, "pl_level": 1, "missing": None}
    assert read_hwmon_extras(hw, "nosuchdevice") == {"power_w": {}, "energy_j": {}, "dir": {}}


def test_profile_source_fills_extras_and_absent_module_gives_none(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path / "a"))
    add_spbm_extras(hw)
    src = ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hw)
    src.read()
    assert src.extras_last["status"]["prochot"] == 1 and src.extras_last["device"] == "spbm"
    flat = flatten_extras(src.extras_last)
    assert flat["power_gpu_w"] == 50.4 and flat["prochot"] == 1 and flat["energy_gpu_j"] == 123.456
    # the Spark: no spark_hwmon module, so no spbm device and no extras
    t2, h2 = make_sysfs(str(tmp_path / "b"), hwmon=[("acpitz", [("temp1", None, 60000, None)])])
    src2 = ProfileSensorSource(load_profile(GB10_PROFILE), t2, h2)
    src2.read()
    assert src2.extras_last == {}


def _gpu(clock, util, power=40.0):
    return GpuSample("NVIDIA GB10", 60.0, power, util, 0.0, "fake", clock)


def test_prochot_events_flip_once_each_way(tmp_path):
    rig = Rig(tmp_path)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.extras_last = {"status": {"prochot": 1, "pl_level": 2}}
    rig.run_for(3)
    rig.sensors.extras_last = {"status": {"prochot": 0}}
    rig.run_for(3)
    kinds = [e["kind"] for e in rig.events()]
    assert kinds.count("prochot_active") == 1 and kinds.count("prochot_cleared") == 1
    on = [e for e in rig.events() if e["kind"] == "prochot_active"][0]
    assert on["pl_level"] == 2
    assert rig.dog.state is State.RUNNING  # prochot_stop is off by default: record only


def test_prochot_stop_when_enabled(tmp_path):
    rig = Rig(tmp_path, prochot_stop=True)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.extras_last = {"status": {"prochot": 1}}
    rig.until(State.STOPPING)
    assert "prochot_stop" in [e["kind"] for e in rig.events()]


def test_clock_throttle_events_only_under_load(tmp_path):
    rig = Rig(tmp_path, clock_throttle_mhz=1400.0)
    rig.dog.start()
    rig.until(State.RUNNING)
    rig.sensors.gpu_last = _gpu(800.0, 5.0)  # low clock while idle is normal: no event
    rig.run_for(2)
    rig.sensors.gpu_last = _gpu(800.0, 95.0)
    rig.run_for(2)
    rig.sensors.gpu_last = _gpu(2400.0, 95.0)
    rig.run_for(2)
    kinds = [e["kind"] for e in rig.events()]
    assert kinds.count("clock_throttled") == 1 and kinds.count("clock_recovered") == 1


def test_csv_columns_and_session_summary(tmp_path):
    rig = Rig(tmp_path)
    rec = SamplesCsv(str(tmp_path / "state"), "s1", "w1")
    rig.dog.close()  # replace the rig's watchdog with one that records
    dog = Watchdog(rig.settings, ["work"], rig.sensors, rig.launcher, rig.idle, rig.clock, "w1", rec)
    rig.dog = dog
    rig.sensors.extras_last = {"power_w": {"gpu": 50.4, "dc_input": 66.0}, "status": {"prochot": 1}}
    rig.sensors.gpu_last = _gpu(1200.0, 96.0, 50.4)
    dog.start()
    rig.until(State.RUNNING)
    rig.run_for(3)
    dog.close()
    with open(rec.path) as f:
        rows = list(csv.DictReader(f))
    assert {"power_gpu_w", "power_dc_input_w", "prochot", "gpu_clock_mhz"} <= set(rows[0])
    assert rows[-1]["prochot"] == "1" and rows[-1]["gpu_clock_mhz"] == "1200.0"
    summary = json.load(open(rec.path.replace("samples_", "summary_").replace(".csv", ".json")))
    assert summary["prochot_ticks"] >= 3 and summary["max_power_w"]["dc_input"] == 66.0
    assert summary["min_gpu_clock_under_load_mhz"] == 1200.0 and summary["watchdog_id"] == "w1"
    assert "heatguard_version" in summary and summary["stop_c"] == 92.0


def test_summary_peaks_by_point():
    s = SessionSummary()
    for v in (70.0, 81.5, 75.0):
        s.update([Reading("zone0", v, FRESH, 0.0, kind=CHIP, group="zone0")], None, {}, 50.0)
    assert s.peaks == {"zone0": 81.5}


def test_show_power_status_section_and_peaks(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    add_spbm_extras(hw)
    profile = load_profile(GB10_PROFILE)
    src = ProfileSensorSource(profile, thermal, hw)
    readings = src.read()
    settings = {"_profile": profile, "stop_c": 92.0, "component_stop_devices": ["nvme"]}
    text = render(readings, settings, _gpu(2400.0, 96.0, 50.4), {}, "now", src.extras_last, {"zone0": 79.7})
    assert "POWER AND STATUS" in text and "PROCHOT firmware flag" in text and "<-- active" not in text
    assert "DC input (the power brick)" in text and "clock 2400 MHz" in text
    assert "peak since start: zone0 79.7" in text
    assert "65261" not in text  # placeholder limit never shown as a limit
