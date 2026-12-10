"""Fans, the kernel's CPU throttle counters and free memory (items 2, 4 and 8).

One read per tick, next to the temperature sensors. Anything a machine does not expose
is None, and machine_capabilities() says so in plain words for the session report.

fans               every hwmon fan*_input (RPM), unless the platform says its fan value is
                   not a real speed (GB10: acpi_fan always reads 2; setting fans "none")
cpu_throttle_count Linux x86: sum of the kernel's core and package thermal throttle counters
                   (/sys/devices/system/cpu/cpu*/thermal_throttle/*_throttle_count); none on ARM
mem_available_gb   Linux: MemAvailable from /proc/meminfo; macOS: free + inactive + speculative
                   pages from vm_stat
"""

import glob
import os
import re
import subprocess
import sys
from typing import Any, Dict, Optional

GB = 1024.0 ** 3
REFRESH_S = 1.0  # fans, counters and memory change slowly; a Mac read starts vm_stat


def _read(path):
    # type: (str) -> Optional[str]
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def read_fans(hwmon_root):
    # type: (str) -> Dict[str, float]
    """{"<device>_<label>": rpm} for every readable hwmon fan."""
    out = {}
    for f in sorted(glob.glob(os.path.join(hwmon_root, "hwmon*", "fan*_input"))):
        d = os.path.dirname(f)
        device = (_read(os.path.join(d, "name")) or os.path.basename(d)).lower()
        stem = f[:-len("_input")]
        label = (_read(stem + "_label") or os.path.basename(stem)).lower().replace(" ", "_")
        value = _read(f)
        try:
            out["%s_%s" % (device, label)] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def read_cpu_throttle(cpu_root="/sys/devices/system/cpu"):
    # type: (str) -> Optional[int]
    """Sum of every core and package throttle counter; None when the kernel has none."""
    files = glob.glob(os.path.join(cpu_root, "cpu[0-9]*", "thermal_throttle", "*_throttle_count"))
    if not files:
        return None
    total = 0
    for f in files:
        try:
            total += int(_read(f) or 0)
        except ValueError:
            continue
    return total


def read_memory(meminfo="/proc/meminfo"):
    # type: (str) -> Dict[str, Optional[float]]
    """{"mem_total_gb", "mem_available_gb"}; None when unreadable."""
    text = _read(meminfo)
    if text:
        vals = {}
        for line in text.splitlines():
            m = re.match(r"(\w+):\s+(\d+)\s*kB", line)
            if m:
                vals[m.group(1)] = int(m.group(2)) * 1024.0
        if "MemTotal" in vals and "MemAvailable" in vals:
            return {"mem_total_gb": round(vals["MemTotal"] / GB, 2), "mem_available_gb": round(vals["MemAvailable"] / GB, 2)}
    if sys.platform == "darwin":
        return _read_memory_mac()
    return {"mem_total_gb": None, "mem_available_gb": None}


def _read_memory_mac():
    # type: () -> Dict[str, Optional[float]]
    try:
        total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=2).stdout)
        text = subprocess.run(["vm_stat"], capture_output=True, text=True, timeout=2).stdout
        page = int(re.search(r"page size of (\d+)", text).group(1))
        pages = 0
        for key in ("Pages free", "Pages inactive", "Pages speculative"):
            m = re.search(key + r":\s+(\d+)", text)
            pages += int(m.group(1)) if m else 0
        return {"mem_total_gb": round(total / GB, 2), "mem_available_gb": round(pages * page / GB, 2)}
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        return {"mem_total_gb": None, "mem_available_gb": None}


class MachineReader(object):
    """Fans, CPU throttle counter and memory, read together once per tick."""

    def __init__(self, settings):
        # type: (Dict[str, Any]) -> None
        self.hwmon_root = settings.get("hwmon_root", "/sys/class/hwmon")
        self.fans_on = settings.get("fans", "auto") != "none"
        self.last = {}  # type: Dict[str, Any]
        self._at = None  # type: Optional[float]

    def read(self):
        # type: () -> Dict[str, Any]
        """At most one hardware read per second (real time); in between, the last values. Never raises."""
        import time
        now = time.monotonic()
        if self._at is not None and now - self._at < REFRESH_S:
            return self.last
        self._at = now
        out = {"fans": {}, "cpu_throttle_count": None, "mem_total_gb": None, "mem_available_gb": None}
        try:
            if self.fans_on:
                out["fans"] = read_fans(self.hwmon_root)
            out["cpu_throttle_count"] = read_cpu_throttle()
            out.update(read_memory())
        except Exception:
            pass
        self.last = out
        return out


def flatten_machine(m):
    # type: (Dict[str, Any]) -> Dict[str, Any]
    """CSV columns: fan_<name>_rpm, cpu_throttle_count, mem_available_gb."""
    out = {"fan_%s_rpm" % k: v for k, v in (m.get("fans") or {}).items()}
    out["cpu_throttle_count"] = m.get("cpu_throttle_count")
    out["mem_available_gb"] = m.get("mem_available_gb")
    return out


def capabilities(settings, machine, gpu):
    # type: (Dict[str, Any], Dict[str, Any], Any) -> Dict[str, str]
    """What this machine lets heatguard read, in plain words (item 7: each adapter says what it cannot read)."""
    fans = machine.get("fans") or {}
    if settings.get("fans") == "none":
        fan = "not readable: %s" % (settings.get("fans_note") or "the platform reports no real fan speed")
    else:
        fan = "readable (%s)" % ", ".join(sorted(fans)) if fans else "not readable: no hwmon fan on this machine"
    slow = getattr(gpu, "slowdown_us", None) if gpu is not None else None
    mask = getattr(gpu, "reasons_mask", None) if gpu is not None else None
    if gpu is None or getattr(gpu, "source", "none") == "none":
        gpu_slow = "not readable: no NVIDIA GPU"
    elif slow is None and mask is None:
        gpu_slow = "not readable: the driver does not report clock event reasons"
    else:
        gpu_slow = "readable" + ("" if slow else " (active reasons only, no counters)")
    cpu = "readable" if machine.get("cpu_throttle_count") is not None else \
        "not readable: the kernel exposes no thermal throttle counters here"
    mem = "readable" if machine.get("mem_available_gb") is not None else "not readable"
    return {"fan": fan, "gpu_slowdown": gpu_slow, "cpu_throttle": cpu, "memory": mem}
