"""GPU reader: NVML through a fake binding, nvidia-smi parsing."""

import subprocess

from heatguard import gpu as gpu_mod
from heatguard.gpu import GpuReader


class FakeNvml(object):
    NVML_TEMPERATURE_GPU = 0

    def nvmlDeviceGetHandleByIndex(self, i):
        return "h"

    def nvmlDeviceGetName(self, h):
        return b"NVIDIA GB10"

    def nvmlDeviceGetTemperature(self, h, kind):
        return 69

    def nvmlDeviceGetPowerUsage(self, h):
        return 50860

    def nvmlDeviceGetUtilizationRates(self, h):
        raise RuntimeError("not supported")


def test_nvml_path_keeps_working_values():
    s = GpuReader(2.0, nvml=FakeNvml()).read()
    assert (s.name, s.temp_c, s.power_w, s.util_pct, s.source) == ("NVIDIA GB10", 69.0, 50.86, None, "nvml")


def test_nvidia_smi_parsing(monkeypatch):
    class Done(object):
        stdout = "NVIDIA GB10, 69, 50.86, [N/A]\n"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    r = GpuReader(2.0, nvml=None)
    r.source = "nvidia-smi"
    s = r.read()
    assert (s.name, s.temp_c, s.power_w, s.util_pct) == ("NVIDIA GB10", 69.0, 50.86, None)


def test_nvidia_smi_timeout_gives_none(monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("nvidia-smi", 2.0)
    monkeypatch.setattr(subprocess, "run", boom)
    r = GpuReader(2.0, nvml=None)
    r.source = "nvidia-smi"
    assert r.read().power_w is None


# the GN100's answer on Dec 10 (counters in SLOW_REASONS order: power cap, SW heat, HW heat, power brake, sync)
GN100_LINE = ("NVIDIA GB10, 51, 15.31, 3, 2405, 0x0000000000000000, 320882180, 33598016, 2211200, 0, 0\n")


def test_slowdown_fields_parsed_from_the_gn100_answer(monkeypatch):
    class Done(object):
        stdout, returncode = GN100_LINE, 0
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: Done())
    r = GpuReader(2.0, nvml=None)
    r.source = "nvidia-smi"
    s = r.read()
    assert s.reasons_mask == 0 and s.clock_mhz == 2405.0
    assert s.slowdown_us == {"sw_power_cap": 320882180.0, "sw_thermal_slowdown": 33598016.0,
                             "hw_thermal_slowdown": 2211200.0, "hw_power_brake_slowdown": 0.0, "sync_boost": 0.0}


def test_old_driver_without_slowdown_fields_still_reads_the_rest(monkeypatch):
    calls = []

    def run(cmd, **k):
        calls.append(cmd[1])
        class Done(object):
            pass
        d = Done()
        if "clocks_event_reasons" in cmd[1]:
            d.stdout, d.returncode = "Field \"clocks_event_reasons.active\" is not a valid field to query.\n", 2
        else:
            d.stdout, d.returncode = "NVIDIA X, 60, 40.0, 50, 1800\n", 0
        return d
    monkeypatch.setattr(subprocess, "run", run)
    r = GpuReader(2.0, nvml=None)
    r.source = "nvidia-smi"
    s = r.read()
    assert s.temp_c == 60.0 and s.reasons_mask is None and s.slowdown_us is None
    r.read()
    assert sum(1 for c in calls if "clocks_event_reasons" in c) == 1  # asked once, then never again


def test_reason_names_and_labels():
    from heatguard.gpu import active_reasons, slow_labels
    assert active_reasons(0x1) == []                     # idle is not a slowdown
    assert active_reasons(0x4) == ["sw_power_cap"]
    assert active_reasons(0x8 | 0x40) == ["hw_thermal_slowdown"]
    assert slow_labels(active_reasons(0x4 | 0x20)) == ["heat", "power"]
    assert slow_labels(active_reasons(0x8)) == ["other"]
