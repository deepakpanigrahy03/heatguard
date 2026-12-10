"""GB10 profile, sensor readers, platform identification and the protection check."""

import json
import os

import pytest

from heatguard import profiles
from heatguard.gpu import GpuSample
from heatguard.linux import UNITS
from heatguard.parts import protection_refusal
from heatguard.policy import alias_spreads, hot_components
from heatguard.profiles import ProfileSensorSource, identify, load_profile
from heatguard.sensors import CHIP, COMPONENT, FAILED, FRESH, GPU, INVALID
from heatguard.settings import SettingsError, load_settings

from conftest import GB10_PROFILE, make_settings, make_sysfs, set_zone


class FakeGpu(object):
    def __init__(self, temp=69.0, power=50.9, util=0.0, name="NVIDIA GB10"):
        self.s = GpuSample(name, temp, power, util, 0.0, "fake")

    def read(self):
        return self.s


@pytest.fixture
def gn100(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    src = ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hw, FakeGpu())
    return src, thermal, hw


def test_decikelvin_conversion_matches_live_data():
    assert UNITS["decikelvin"](34990) == pytest.approx(76.7)
    assert UNITS["decikelvin"](27290) == pytest.approx(-0.3)


def test_gn100_readings(gn100):
    src, _, _ = gn100
    r = {x.sensor: x for x in src.read()}
    assert r["zone0"].temp_c == 76.6 and r["zone0"].label.startswith("package max") and r["zone0"].kind == CHIP
    assert r["spbm.tj_max"].temp_c == pytest.approx(76.7) and r["spbm.tj_max"].group == "zone0"
    assert r["spbm.gpu"].group == "zone5" and r["acpitz.temp6"].group == "zone5"
    assert r["spbm.dla"].quality == INVALID and r["spbm.dla"].temp_c is None
    nv = r["nvme.composite"]
    assert nv.kind == COMPONENT and nv.limit_c == 82.85 and nv.raw["limit_source"] == "max"  # own warning limit
    assert nv.raw["crit_c"] == 84.85 and r["mlx5.asic"].limit_c == 105.0  # network port crit, GN100 Dec 2
    assert r["nvme.sensor_1"].limit_c is None  # 65535 K placeholder is not a published limit
    assert r["mlx5.asic"].kind == COMPONENT and r["mlx51.asic"].kind == COMPONENT
    assert r["mt7925_phy0.temp1"].kind == COMPONENT
    assert r["gpu.nvml_temp"].kind == GPU and r["gpu.nvml_temp"].temp_c == 69.0
    assert not any(x.sensor.startswith("acpi_fan") for x in r.values())
    assert src.hottest().temp_c == pytest.approx(76.7)


def test_aliases_agree_on_live_values(gn100):
    src, _, _ = gn100
    assert alias_spreads(src.read(), 2.0) == []


def test_alias_disagreement_detected(gn100):
    src, thermal, _ = gn100
    set_zone(thermal, 2, 90000)  # zone2 says 90 C, its spbm and hwmon copies still 74 C
    assert [g for g, _ in alias_spreads(src.read(), 2.0)] == ["zone2"]


def test_hot_component_never_decides_but_is_flagged(tmp_path):
    import conftest
    hot_ssd = ("nvme", [("temp1", "Composite", 99000, 84850, 82850)])
    hw = [h if h[0] != "nvme" else hot_ssd for h in conftest.GN100_HWMON]
    thermal, hwroot = make_sysfs(str(tmp_path), hwmon=hw)
    src = ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hwroot, None)
    readings = src.read()
    assert src.hottest().temp_c == pytest.approx(76.7)  # the 99 C SSD does not decide
    assert [r.sensor for r in hot_components(readings, 5.0)] == ["nvme.composite"]


def test_nvml_gpu_temp_does_not_decide(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    src = ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hw, FakeGpu(temp=99.0))
    src.read()
    assert src.hottest().temp_c == pytest.approx(76.7)


def test_failed_zone_is_failed_not_zero(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    open(os.path.join(thermal, "thermal_zone3", "temp"), "w").write("garbage")
    r = {x.sensor: x for x in ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hw).read()}
    assert r["zone3"].quality == FAILED and r["zone3"].temp_c is None


def test_spark_layout_without_spbm(tmp_path):
    """The DGX Spark has the same zones and no spbm device: fully supported."""
    import conftest
    hw = [h for h in conftest.GN100_HWMON if h[0] != "spbm"]
    thermal, hwroot = make_sysfs(str(tmp_path), hwmon=hw)
    src = ProfileSensorSource(load_profile(GB10_PROFILE), thermal, hwroot)
    assert src.missing_expected() == []
    src.read()
    assert src.hottest().temp_c == 76.7


def test_identify_by_gpu_name_first():
    gb10 = load_profile(GB10_PROFILE)
    assert identify({"gb10": gb10}, {"gpu_name": "NVIDIA GB10", "dmi_product": "Some Box"}) == "gb10"
    assert identify({"gb10": gb10}, {"gpu_name": None, "dmi_product": "Acer Veriton GN100"}) == "gb10"
    assert identify({"gb10": gb10}, {"gpu_name": "RTX 4090", "dmi_product": "Desktop"}) is None


def _gb10_settings(tmp_path, thermal, hw, **extra):
    values = dict(profile_path=GB10_PROFILE, thermal_root=thermal, hwmon_root=hw,
                  state_dir=str(tmp_path / "st"), run_dir=str(tmp_path / "rn"), lock_path=str(tmp_path / "l"))
    values.update(extra)
    return load_settings(env={}, overrides=["%s=%s" % (k, json.dumps(v)) for k, v in values.items()])


def test_profile_values_and_provenance(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    s = _gb10_settings(tmp_path, thermal, hw, stop_c=91.0)
    assert s["start_mode"] == "floor" and s["stop_hits"] == 4 and s["floor_settle_s"] == 300.0
    assert s["stop_c"] == 91.0 and s["_provenance"]["stop_c"] == "operator"
    assert s["_provenance"]["stop_hits"] == "profile:measured"
    assert s["_provenance"]["tick_s"] == "default"


def test_provisional_needs_opt_in(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    s = _gb10_settings(tmp_path, thermal, hw)
    src = ProfileSensorSource(s["_profile"], thermal, hw)
    assert "provisional" in protection_refusal(s, src)
    s2 = _gb10_settings(tmp_path, thermal, hw, allow_provisional=True)
    assert protection_refusal(s2, src) is None


def test_missing_expected_zone_refuses(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path), skip_zones=(5,))
    s = _gb10_settings(tmp_path, thermal, hw, allow_provisional=True)
    assert "thermal zone 5" in protection_refusal(s, ProfileSensorSource(s["_profile"], thermal, hw))


def test_unknown_machine_is_observe_only(tmp_path, monkeypatch):
    monkeypatch.setattr(profiles, "discover_platforms", lambda: {})
    thermal, hw = make_sysfs(str(tmp_path))
    s = _gb10_settings(tmp_path, thermal, hw, profile_path=None, platform="auto")
    assert s["_profile"]["platform"] == "generic"
    src = ProfileSensorSource(s["_profile"], thermal, hw)
    assert "observe-only" in protection_refusal(s, src)
    readings = src.read()
    assert len([r for r in readings if r.kind == CHIP]) == 7  # still records every zone


def test_floor_mode_needs_cap(tmp_path):
    with pytest.raises(SettingsError, match="start_cap_c"):
        make_settings(tmp_path, start_mode="floor", start_max_c=None)


def test_profile_cannot_set_unknown_keys(tmp_path):
    bad = json.load(open(GB10_PROFILE))
    bad["values"]["stop_temp"] = {"value": 1}
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(bad))
    thermal, hw = make_sysfs(str(tmp_path))
    with pytest.raises(SettingsError, match="unknown setting"):
        _gb10_settings(tmp_path, thermal, hw, profile_path=str(path))


def test_guarded_summary_gn100(gn100):
    from heatguard.policy import guarded_summary
    src, _, _ = gn100
    g = guarded_summary(src.read(), ["nvme"], src.missing_expected())
    assert g["deciding_points"] == ["zone%d" % i for i in range(7)]  # 7 physical points
    assert len(g["deciding"]) == 7 + 7 + 7  # zones, spbm copies (dla excluded), hwmon copies
    actions = {c["sensor"]: c["action"] for c in g["components"]}
    assert actions["nvme.composite"] == "stop" and actions["mlx5.asic"] == "record"
    assert actions["nvme.sensor_1"] == "record"  # no limit published for that channel
    recorded = {x["sensor"] for x in g["recorded_only"]}
    assert recorded == {"spbm.dla", "gpu.nvml_temp"} and g["missing_expected_zones"] == []


def test_profile_sets_nvme_stop_and_slope(tmp_path):
    thermal, hw = make_sysfs(str(tmp_path))
    s = _gb10_settings(tmp_path, thermal, hw)
    assert s["component_stop_devices"] == ["nvme"] and s["floor_max_slope_c_per_min"] == 0.1
