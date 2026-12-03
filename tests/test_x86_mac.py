"""0.3.0: Intel x86 (ThinkPad 20TD read, Dec 2) and macOS (Mac mini M4 read, Dec 2) platforms."""

import os

import pytest

from heatguard.cpu import CpuReader
from heatguard.idle import HardwareIdleVerifier
from heatguard.gpu import GpuSample
from heatguard.macos import MacPressureSource
from heatguard.parts import protection_refusal
from heatguard.profiles import ProfileSensorSource, identify, load_profile, profile_values
from heatguard.settings import load_settings
from heatguard.show import render

HERE = os.path.dirname(os.path.abspath(__file__))
X86 = os.path.join(HERE, "..", "packages", "heatguard-x86", "python", "heatguard_x86", "x86_intel.json")
MAC = os.path.join(HERE, "..", "packages", "heatguard-mac", "python", "heatguard_mac", "mac.json")
GB10 = os.path.join(HERE, "..", "packages", "heatguard-gb10", "python", "heatguard_gb10", "gb10.json")

# The ThinkPad 20TD as read on Dec 2: (type, millicelsius) per zone; hwmon devices with
# (channel, label, input, max, crit). Values exactly as pasted.
THINKPAD_ZONES = [("INT3400 Thermal", 20000), ("SEN1", 32050), ("SEN2", 42050), ("SEN3", 27050), ("SEN4", 50),
                  ("iwlwifi_1", 32000), ("x86_pkg_temp", 34000), ("TCPU", -273150)]
THINKPAD_HWMON = [
    ("AC", []), ("BAT0", []),
    ("coretemp", [("temp1", "Package id 0", 34000, 100000, 100000), ("temp2", "Core 0", 31000, 100000, 100000),
                  ("temp3", "Core 1", 37000, 100000, 100000), ("temp4", "Core 2", 38000, 100000, 100000),
                  ("temp5", "Core 3", 32000, 100000, 100000)]),
    ("nvme", [("temp1", "Composite", 19850, 75850, 86850), ("temp2", "Sensor 1", 20850, 65261850, None)]),
    ("ucsi_source_psy_USBC000:001", []),
    ("thinkpad", [("temp1", "CPU", 42000, None, None), ("temp2", "GPU", 32000, None, None),
                  ("temp3", None, 27000, None, None), ("temp4", None, 0, None, None),
                  ("temp5", None, 0, None, None), ("temp6", None, 0, None, None), ("temp7", None, 0, None, None)]),
    ("iwlwifi_1", [("temp1", None, 32000, None, None)]),
]


def thinkpad(base, crit=100000):
    thermal, hw = os.path.join(base, "thermal"), os.path.join(base, "hwmon")
    for i, (typ, raw) in enumerate(THINKPAD_ZONES):
        d = os.path.join(thermal, "thermal_zone%d" % i)
        os.makedirs(d)
        open(os.path.join(d, "type"), "w").write(typ + "\n")
        open(os.path.join(d, "temp"), "w").write("%d\n" % raw)
    for n, (name, channels) in enumerate(THINKPAD_HWMON):
        d = os.path.join(hw, "hwmon%d" % n)
        os.makedirs(d)
        open(os.path.join(d, "name"), "w").write(name + "\n")
        for ch, label, raw, mx, cr in channels:
            open(os.path.join(d, ch + "_input"), "w").write("%d\n" % raw)
            if label:
                open(os.path.join(d, ch + "_label"), "w").write(label + "\n")
            if mx:
                open(os.path.join(d, ch + "_max"), "w").write("%d\n" % mx)
            if cr:
                open(os.path.join(d, ch + "_crit"), "w" if name != "coretemp" else "w").write(
                    "%d\n" % (crit if name == "coretemp" else cr))
    return thermal, hw


def test_identity_by_hardware_not_model_name():
    profiles = {"gb10": load_profile(GB10), "x86-intel": load_profile(X86), "mac": load_profile(MAC)}
    tp = {"gpu_name": None, "dmi_product": "20TDCTO1WW", "os": "linux", "arch": "x86_64",
          "hwmon_devices": ["ac", "bat0", "coretemp", "nvme", "thinkpad"]}
    assert identify(profiles, tp) == "x86-intel"
    assert identify(profiles, {"os": "darwin", "arch": "arm64", "hwmon_devices": []}) == "mac"
    assert identify(profiles, dict(tp, gpu_name="NVIDIA GB10", arch="aarch64", hwmon_devices=["acpitz"])) == "gb10"
    assert identify(profiles, dict(tp, hwmon_devices=["k10temp"])) is None  # AMD: not covered yet


def test_stop_level_from_the_cpus_published_limit(tmp_path):
    _, hw = thinkpad(str(tmp_path / "a"))
    values, prov = profile_values(load_profile(X86), hw)
    assert values["stop_c"] == 90.0 and values["resume_max_c"] == 70.0
    assert "published coretemp package_id_0 crit 100.00 C minus 10.0 C" in prov["stop_c"]
    _, hw2 = thinkpad(str(tmp_path / "b"), crit=105000)  # a CPU with TjMax 105 C
    assert profile_values(load_profile(X86), hw2)[0]["stop_c"] == 95.0
    values, prov = profile_values(load_profile(X86), str(tmp_path / "none"))
    assert values["stop_c"] == 90.0 and "fallback" in prov["stop_c"]


def test_thinkpad_sensor_roles(tmp_path):
    thermal, hw = thinkpad(str(tmp_path))
    profile = load_profile(X86)
    src = ProfileSensorSource(profile, thermal, hw)
    r = {x.sensor: x for x in src.read()}
    deciding = sorted(n for n, x in r.items() if x.kind == "chip" and x.quality == "fresh")
    assert deciding == ["coretemp.core_0", "coretemp.core_1", "coretemp.core_2", "coretemp.core_3",
                        "coretemp.package_id_0", "zone6"]
    assert r["zone6"].label == "CPU package (kernel thermal zone)" and src.hottest().temp_c == 38.0
    assert "zone7" not in r and "zone0" not in r  # TCPU -273 C and the INT3400 placeholder are not read
    assert r["nvme.composite"].limit_c == 75.85 and r["nvme.sensor_1"].limit_c is None
    assert r["thinkpad.temp4"].quality == "invalid"  # unused channels read 0 C: invalid, not cool
    assert r["thinkpad.cpu"].quality == "fresh"
    assert src.missing_expected() == []


def test_x86_without_coretemp_refuses(tmp_path):
    thermal, hw = thinkpad(str(tmp_path))
    import shutil
    shutil.rmtree(os.path.join(hw, "hwmon2"))
    s = load_settings(overrides=['profile_path="%s"' % X86, 'hwmon_root="%s"' % hw, 'thermal_root="%s"' % thermal,
                                 "allow_provisional=true", 'state_dir="%s"' % tmp_path, 'run_dir="%s"' % tmp_path])
    assert "hwmon coretemp" in protection_refusal(s, ProfileSensorSource(s["_profile"], thermal, hw))


def test_x86_settings_load_and_show(tmp_path):
    thermal, hw = thinkpad(str(tmp_path))
    s = load_settings(overrides=['profile_path="%s"' % X86, 'hwmon_root="%s"' % hw, 'thermal_root="%s"' % thermal,
                                 'state_dir="%s"' % tmp_path, 'run_dir="%s"' % tmp_path])
    assert s["stop_c"] == 90.0 and s["idle_power_source"] == "cpu" and s["component_stop_devices"] == ["nvme"]
    src = ProfileSensorSource(s["_profile"], thermal, hw)
    text = render(src.read(), s, None, {"dmi_product": "20TDCTO1WW"}, "now", src.extras_last)
    assert "x86-intel (provisional)" in text and "CPU package (hottest point of the CPU)" in text
    assert "hottest: coretemp.core_2 38.0 C, CPU core 2" in text  # a description, no stray comma
    assert "ThinkPad embedded controller: CPU" in text
    text = render(src.read(), s, GpuSample("CPU", None, 1.2, 0.0, 0.0, "cpu"), {}, "now", {})
    assert "CPU 1.2 W" in text and "GPU 1.2 W" not in text


def test_cpu_reader_utilisation_and_rapl_power(tmp_path, monkeypatch):
    stat, rapl = tmp_path / "stat", tmp_path / "rapl"
    rapl.mkdir()
    stat.write_text("cpu  100 0 100 800 0 0 0 0 0 0\n")
    (rapl / "energy_uj").write_text("1000000\n")
    reader = CpuReader(str(stat), str(rapl), "linux")
    times = iter([10.0, 11.0, 13.0])
    monkeypatch.setattr("heatguard.cpu.time.monotonic", lambda: next(times))
    monkeypatch.setattr("heatguard.cpu.time.sleep", lambda s: None)
    first = reader.read()  # baseline and second sample are the same: no utilisation yet
    assert first.util_pct is None and first.source == "cpu"
    stat.write_text("cpu  250 0 250 900 0 0 0 0 0 0\n")  # busy +300, total +400 -> 75 %
    (rapl / "energy_uj").write_text("31000000\n")  # 30 J in 2 s -> 15 W
    s = reader.read()
    assert s.util_pct == pytest.approx(75.0) and s.power_w == pytest.approx(15.0)


def test_cpu_reader_without_rapl_access(tmp_path):
    stat = tmp_path / "stat"
    stat.write_text("cpu  1 0 1 8 0 0 0 0 0 0\n")
    s = CpuReader(str(stat), str(tmp_path / "no_rapl"), "linux").read()
    assert s.power_w is None  # root-only on most kernels: utilisation alone then


class Fixed(object):
    def __init__(self, sample):
        self.sample = sample

    def read(self):
        return self.sample


def test_cpu_idle_check_uses_utilisation_when_power_is_unknown():
    quiet = Fixed(GpuSample("CPU", None, None, 3.0, 0.0, "cpu"))
    v = HardwareIdleVerifier(quiet, None, 5.0, 10.0, 10.0, 120.0, power_required=False)
    v.start(0.0)
    assert v.poll(0.0) is None
    result = v.poll(10.0)
    assert result.verified and "utilisation only" in result.note
    busy = HardwareIdleVerifier(Fixed(GpuSample("CPU", None, None, 60.0, 0.0, "cpu")), None, 5.0, 10.0, 10.0, 20.0,
                                power_required=False)
    busy.start(0.0)
    busy.poll(0.0)
    r = busy.poll(20.0)
    assert not r.verified and "CPU utilisation 60 % above 10 %" in r.note


# The Mac mini M4 as read on Dec 2 (40 sensors through IOHIDEventSystemClient), a selection
MAC_READ = {"NAND CH0 temp": 45.0, "PMU tcal": 51.82, "PMU tdev1": 51.94, "PMU tdie1": 58.12, "PMU tdie8": 59.32,
            "PMU tdie10": 55.32, "PMU2 tcal": 51.82, "PMU2 tdev2": 42.45, "PMU2 tdie1": 51.0, "PMU2 tdie10": 49.64}


def test_mac_die_sensors_and_pressure(tmp_path):
    level = {"v": 0}
    src = MacPressureSource(load_profile(MAC), reader=lambda: level["v"], dies=lambda: dict(MAC_READ))
    r = {x.sensor: x for x in src.read()}
    deciding = sorted(n for n, x in r.items() if x.kind == "chip" and x.quality == "fresh")
    assert deciding == ["pmu.tdie1", "pmu.tdie10", "pmu.tdie8", "pmu2.tdie1", "pmu2.tdie10"]
    assert src.hottest().sensor == "pmu.tdie8" and src.hottest().temp_c == 59.32
    assert r["pmu.tcal"].quality == "invalid" and r["pmu2.tcal"].quality == "invalid"  # fixed constants
    assert r["pmu.tdev1"].kind == "component" and r["nand.ch0_temp"].label == "built-in SSD (NAND)"
    p = r["macos.thermal_pressure"]
    assert p.kind == "component" and p.limit_c == 2.0 and p.temp_c == 0.0 and p.raw["device"] == "pressure"
    assert src.missing_expected() == []
    s = load_settings(overrides=['profile_path="%s"' % MAC, 'state_dir="%s"' % tmp_path, 'run_dir="%s"' % tmp_path])
    assert s["stop_c"] == 95.0 and s["resume_max_c"] == 75.0 and s["component_stop_devices"] == ["pressure"]
    from heatguard.policy import components_at_limit, hot_components
    level["v"] = 1
    assert not components_at_limit(src.read(), s["component_stop_devices"])
    assert not hot_components(src.read(), s["component_margin_c"])  # fair: no warning
    level["v"] = 2
    assert components_at_limit(src.read(), s["component_stop_devices"])  # serious stops the batch
    text = render(src.read(), s, GpuSample("CPU", None, None, 11.0, 0.0, "cpu"), {"dmi_product": "Mac16,10"},
                  "now", {})
    assert "2 serious" in text and "mac (provisional) on Mac16,10" in text and "CPU - W" in text
    assert "decides" in text and "copy" not in text


def test_mac_refuses_without_die_temperatures():
    src = MacPressureSource(load_profile(MAC), reader=lambda: 0, dies=lambda: {})
    assert src.missing_expected() == ["die temperatures (IOHIDEventSystemClient)"]
    src = MacPressureSource(load_profile(MAC), reader=lambda: None, dies=lambda: dict(MAC_READ))
    assert src.missing_expected() == ["macOS thermal pressure (NSProcessInfo)"]


def test_sensor_names():
    from heatguard.macos import sensor_name
    assert sensor_name("PMU2 tdie10") == "pmu2.tdie10" and sensor_name("NAND CH0 temp") == "nand.ch0_temp"


def test_long_point_lists_are_summarised():
    from heatguard.show import points_text, top_peaks
    pts = ["pmu.tdie%d" % i for i in range(1, 25)]
    assert points_text(pts) == "pmu.tdie1, pmu.tdie2, pmu.tdie3 ... pmu.tdie24"
    assert points_text(pts[:4]) == "pmu.tdie1, pmu.tdie2, pmu.tdie3, pmu.tdie4"
    peaks = {p: float(i) for i, p in enumerate(pts)}
    assert top_peaks(peaks) == ["pmu.tdie24", "pmu.tdie23", "pmu.tdie22", "pmu.tdie21", "pmu.tdie20"]


def test_mac_idle_limit_allows_a_mac_at_rest(tmp_path):
    s = load_settings(overrides=['profile_path="%s"' % MAC, 'state_dir="%s"' % tmp_path, 'run_dir="%s"' % tmp_path])
    assert s["idle_util_max_pct"] == 25.0  # Mac mini M4 at rest: 11-15 %
