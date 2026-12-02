"""GPU temperature, power and utilisation.

NVML (NVIDIA's management library) through its Python binding when that is
installed, otherwise the nvidia-smi command with a time limit. Any value the
GPU does not report is None, never 0.
"""

import logging
import shutil
import subprocess
import time
from typing import Any, NamedTuple, Optional

logger = logging.getLogger(__name__)

_SMI_FIELDS = "name,temperature.gpu,power.draw,utilization.gpu,clocks.sm"


class GpuSample(NamedTuple):
    """One GPU reading; mono is the reader's monotonic time."""

    name: Optional[str]
    temp_c: Optional[float]
    power_w: Optional[float]
    util_pct: Optional[float]
    mono: float
    source: str  # "nvml", "nvidia-smi" or "none"
    clock_mhz: Optional[float] = None  # GPU (SM) clock: low under load means throttled


def _number(text):
    # type: (str) -> Optional[float]
    """nvidia-smi prints "[N/A]" or "N/A" for values it does not have."""
    try:
        return float(text.strip())
    except ValueError:
        return None


class GpuReader(object):
    """Reads GPU 0; picks NVML or nvidia-smi once, at construction."""

    def __init__(self, timeout_s, nvml=None):
        # type: (float, Any) -> None
        """timeout_s bounds each nvidia-smi call; nvml is injectable for tests."""
        self.timeout_s = timeout_s
        self._nvml, self._handle = nvml, None
        self.source = "none"
        if self._nvml is None:
            self._nvml = self._try_nvml()
        if self._nvml is not None:
            self.source = "nvml"
        elif shutil.which("nvidia-smi"):
            self.source = "nvidia-smi"

    @staticmethod
    def _try_nvml():
        # type: () -> Any
        """The pynvml module, initialised, or None."""
        try:
            import pynvml  # optional: pip install nvidia-ml-py
            pynvml.nvmlInit()
            return pynvml
        except Exception as e:  # missing module or no driver: fall back
            logger.info("NVML not used (%s); trying nvidia-smi", e)
            return None

    def read(self):
        # type: () -> GpuSample
        """One sample; all values None when no GPU reader works."""
        if self.source == "nvml":
            return self._read_nvml()
        if self.source == "nvidia-smi":
            return self._read_smi()
        return GpuSample(None, None, None, None, time.monotonic(), "none")

    def _read_nvml(self):
        # type: () -> GpuSample
        """Each value read on its own, so one unsupported call leaves the others."""
        n, now = self._nvml, time.monotonic()
        if self._handle is None:
            self._handle = n.nvmlDeviceGetHandleByIndex(0)
        values = {}
        calls = {
            "name": lambda: n.nvmlDeviceGetName(self._handle),
            "temp": lambda: float(n.nvmlDeviceGetTemperature(self._handle, n.NVML_TEMPERATURE_GPU)),
            "power": lambda: n.nvmlDeviceGetPowerUsage(self._handle) / 1000.0,
            "util": lambda: float(n.nvmlDeviceGetUtilizationRates(self._handle).gpu),
            "clock": lambda: float(n.nvmlDeviceGetClockInfo(self._handle, n.NVML_CLOCK_SM)),
        }
        for key, call in calls.items():
            try:
                values[key] = call()
            except Exception as e:  # not supported on this GPU: stays None
                logger.debug("NVML %s unavailable: %s", key, e)
                values[key] = None
        name = values["name"].decode() if isinstance(values["name"], bytes) else values["name"]
        return GpuSample(name, values["temp"], values["power"], values["util"], now, "nvml", values["clock"])

    def _read_smi(self):
        # type: () -> GpuSample
        """One nvidia-smi call, bounded by timeout_s."""
        now = time.monotonic()
        try:
            out = subprocess.run(["nvidia-smi", "--query-gpu=" + _SMI_FIELDS, "--format=csv,noheader,nounits",
                                  "--id=0"], capture_output=True, text=True, timeout=self.timeout_s).stdout
        except (OSError, subprocess.SubprocessError) as e:
            logger.warning("nvidia-smi failed: %s", e)
            return GpuSample(None, None, None, None, now, "nvidia-smi")
        parts = [p.strip() for p in out.strip().split(",")]
        if len(parts) < 4:
            return GpuSample(None, None, None, None, now, "nvidia-smi")
        clock = _number(parts[4]) if len(parts) > 4 else None
        return GpuSample(parts[0], _number(parts[1]), _number(parts[2]), _number(parts[3]), now, "nvidia-smi", clock)


class PowerReader(object):
    """The power figure the idle check uses: the GPU's own, or a named hwmon channel.

    source "gpu" uses GpuReader (NVML or nvidia-smi). source "hwmon:<device>:<label>"
    reads that hwmon power channel (microwatts), e.g. a spark_hwmon power rail (hwmon:spbm:gpu).
    Utilisation always comes from the GPU reader when one works.
    """

    def __init__(self, source, gpu_reader, hwmon_root):
        # type: (str, GpuReader, str) -> None
        """source from settings (idle_power_source)."""
        self.source, self.gpu, self.hwmon_root = source, gpu_reader, hwmon_root
        if source != "gpu" and not (source.startswith("hwmon:") and source.count(":") == 2):
            raise ValueError("idle_power_source must be 'gpu', 'cpu' or 'hwmon:<device>:<label>', got %r" % source)

    def read(self):
        # type: () -> GpuSample
        """A GpuSample whose power_w comes from the configured source."""
        sample = self.gpu.read()
        if self.source == "gpu":
            return sample
        from heatguard.linux import read_hwmon_power
        _, device, label = self.source.split(":")
        for p in read_hwmon_power(self.hwmon_root):
            if p.device == device and (p.label or p.channel) == label and p.raw_uw is not None:
                return sample._replace(power_w=p.raw_uw / 1e6, source=self.source)
        return sample._replace(power_w=None, source=self.source)

