"""GPU temperature, power and utilisation.

NVML (NVIDIA's management library) through its Python binding when that is
installed, otherwise the nvidia-smi command with a time limit. Any value the
GPU does not report is None, never 0.
"""

import logging
import shutil
import subprocess
import time
from typing import Any, Dict, List, NamedTuple, Optional

logger = logging.getLogger(__name__)

_SMI_FIELDS = "name,temperature.gpu,power.draw,utilization.gpu,clocks.sm"

# Why the GPU is running below its requested clock (NVIDIA "clocks event reasons").
# The counters are microseconds since the driver started, so the difference between two
# readings is the exact time slowed, even for slowdowns shorter than one reading.
SLOW_REASONS = ("sw_power_cap", "sw_thermal_slowdown", "hw_thermal_slowdown", "hw_power_brake_slowdown",
                "sync_boost")
SLOW_LABEL = {"sw_power_cap": "power", "hw_power_brake_slowdown": "power", "sw_thermal_slowdown": "heat",
              "hw_thermal_slowdown": "heat", "hw_slowdown": "other", "sync_boost": "other",
              "applications_clocks_setting": "other", "display_clock_setting": "other"}
# Bits of the active-reasons mask (nvml.h); 0x1 (GPU idle) is not a slowdown.
_MASK_BITS = ((0x2, "applications_clocks_setting"), (0x4, "sw_power_cap"), (0x8, "hw_slowdown"),
              (0x10, "sync_boost"), (0x20, "sw_thermal_slowdown"), (0x40, "hw_thermal_slowdown"),
              (0x80, "hw_power_brake_slowdown"), (0x100, "display_clock_setting"))
_SMI_SLOW = ",clocks_event_reasons.active," + ",".join("clocks_event_reasons_counters." + r for r in SLOW_REASONS)
COUNTER_EVERY_S = 5.0  # with NVML, the counters come from nvidia-smi this often


def active_reasons(mask):
    # type: (Optional[int]) -> List[str]
    """Names of the active slowdown reasons; the generic hw_slowdown is dropped when a specific one is set."""
    if mask is None:
        return []
    names = [name for bit, name in _MASK_BITS if mask & bit]
    if "hw_slowdown" in names and ("hw_thermal_slowdown" in names or "hw_power_brake_slowdown" in names):
        names.remove("hw_slowdown")
    return names


def slow_labels(names):
    # type: (List[str]) -> List[str]
    """power / heat / other for a list of reason names, sorted, no repeats."""
    return sorted({SLOW_LABEL.get(n, "other") for n in names})


class GpuSample(NamedTuple):
    """One GPU reading; mono is the reader's monotonic time."""

    name: Optional[str]
    temp_c: Optional[float]
    power_w: Optional[float]
    util_pct: Optional[float]
    mono: float
    source: str  # "nvml", "nvidia-smi" or "none"
    clock_mhz: Optional[float] = None  # GPU (SM) clock: low under load means throttled
    reasons_mask: Optional[int] = None  # active slowdown reasons (bits, see _MASK_BITS)
    slowdown_us: Optional[Dict[str, float]] = None  # cumulative microseconds per SLOW_REASONS name


def _number(text):
    # type: (str) -> Optional[float]
    """nvidia-smi prints "[N/A]" or "N/A" for values it does not have."""
    try:
        return float(text.strip())
    except ValueError:
        return None


def _mask(text):
    # type: (str) -> Optional[int]
    """'0x0000000000000004' -> 4; None for N/A."""
    try:
        return int(text.strip(), 16)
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
        self._smi_slow = True  # False once this driver refuses the slowdown fields
        self._counters, self._counters_at = None, None  # type: Optional[Dict[str, float]], Optional[float]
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
        reasons = getattr(n, "nvmlDeviceGetCurrentClocksEventReasons", None) or \
            getattr(n, "nvmlDeviceGetCurrentClocksThrottleReasons", None)
        if reasons is not None:
            calls["mask"] = lambda: int(reasons(self._handle))
        for key, call in calls.items():
            try:
                values[key] = call()
            except Exception as e:  # not supported on this GPU: stays None
                logger.debug("NVML %s unavailable: %s", key, e)
                values[key] = None
        name = values["name"].decode() if isinstance(values["name"], bytes) else values["name"]
        if self._smi_slow and shutil.which("nvidia-smi") and \
                (self._counters_at is None or now - self._counters_at >= COUNTER_EVERY_S):
            self._counters_at = now
            self._counters = self._smi_counters() or self._counters
        return GpuSample(name, values["temp"], values["power"], values["util"], now, "nvml", values["clock"],
                         values.get("mask"), self._counters)

    def _smi_counters(self):
        # type: () -> Optional[Dict[str, float]]
        """The slowdown counters alone, from nvidia-smi (NVML's Python binding does not expose them)."""
        fields = ",".join("clocks_event_reasons_counters." + r for r in SLOW_REASONS)
        try:
            res = subprocess.run(["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits", "--id=0"],
                                 capture_output=True, text=True, timeout=self.timeout_s)
        except (OSError, subprocess.SubprocessError):
            return None
        parts = [p.strip() for p in res.stdout.strip().split(",")]
        if getattr(res, "returncode", 0) != 0 or len(parts) != len(SLOW_REASONS):
            self._smi_slow = False
            logger.info("GPU slowdown counters not available from this driver: not recorded")
            return None
        return {r: _number(v) for r, v in zip(SLOW_REASONS, parts)}

    def _read_smi(self):
        # type: () -> GpuSample
        """One nvidia-smi call, bounded by timeout_s."""
        now = time.monotonic()
        fields = _SMI_FIELDS + (_SMI_SLOW if self._smi_slow else "")
        try:
            res = subprocess.run(["nvidia-smi", "--query-gpu=" + fields, "--format=csv,noheader,nounits",
                                  "--id=0"], capture_output=True, text=True, timeout=self.timeout_s)
        except (OSError, subprocess.SubprocessError) as e:
            logger.warning("nvidia-smi failed: %s", e)
            return GpuSample(None, None, None, None, now, "nvidia-smi")
        parts = [p.strip() for p in res.stdout.strip().split(",")]
        if self._smi_slow and (getattr(res, "returncode", 0) != 0 or len(parts) != 6 + len(SLOW_REASONS)):
            self._smi_slow = False  # an older driver without these fields: read the rest as before
            logger.info("GPU slowdown reasons not available from this driver: not recorded")
            return self._read_smi()
        if len(parts) < 4:
            return GpuSample(None, None, None, None, now, "nvidia-smi")
        clock = _number(parts[4]) if len(parts) > 4 else None
        mask, counters = None, None
        if self._smi_slow:
            mask = _mask(parts[5])
            counters = {r: _number(v) for r, v in zip(SLOW_REASONS, parts[6:])}
        return GpuSample(parts[0], _number(parts[1]), _number(parts[2]), _number(parts[3]), now, "nvidia-smi", clock,
                         mask, counters)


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

