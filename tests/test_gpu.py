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
