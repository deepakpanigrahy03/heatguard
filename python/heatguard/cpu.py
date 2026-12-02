"""CPU utilisation and package power, for checking that a workload has stopped on a
machine without an NVIDIA GPU (x86 laptops and desktops, Macs).

Linux: utilisation from /proc/stat, package power from the RAPL energy counter
(/sys/class/powercap/intel-rapl:0/energy_uj; often readable by root only, then
power is None). macOS: utilisation from `ps` (no power without root).
The result has the same shape as a GPU reading, so the idle check reads both alike.
"""

import os
import subprocess
import sys
import time
from typing import Optional, Tuple

from heatguard.gpu import GpuSample

PROC_STAT = "/proc/stat"
RAPL_DIR = "/sys/class/powercap/intel-rapl:0"


def _read(path):
    # type: (str) -> Optional[str]
    """File text, or None when unreadable."""
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


class CpuReader(object):
    """Utilisation (%) and package power (W) between two calls; the first call measures over 0.2 s."""

    def __init__(self, proc_stat=PROC_STAT, rapl_dir=RAPL_DIR, platform=None):
        # type: (str, str, Optional[str]) -> None
        """Paths are injectable for tests; platform defaults to sys.platform."""
        self.proc_stat, self.rapl_dir = proc_stat, rapl_dir
        self.platform = platform or sys.platform
        self._prev = None  # type: Optional[Tuple[float, Optional[Tuple[int, int]], Optional[int]]]

    def _times(self):
        # type: () -> Optional[Tuple[int, int]]
        """(busy, total) jiffies of all CPUs from /proc/stat."""
        text = _read(self.proc_stat)
        if not text:
            return None
        fields = [int(x) for x in text.splitlines()[0].split()[1:]]
        idle = fields[3] + (fields[4] if len(fields) > 4 else 0)  # idle + iowait
        return sum(fields) - idle, sum(fields)

    def _energy_uj(self):
        # type: () -> Optional[int]
        """RAPL package energy counter in microjoules, or None when unreadable."""
        text = _read(os.path.join(self.rapl_dir, "energy_uj"))
        return int(text) if text and text.strip().isdigit() else None

    def _mac_util(self):
        # type: () -> Optional[float]
        """Sum of per-process CPU % from ps, divided by the number of CPUs."""
        try:
            out = subprocess.run(["ps", "-A", "-o", "%cpu="], capture_output=True, text=True, timeout=5).stdout
            total = sum(float(x) for x in out.split() if x.replace(".", "", 1).isdigit())
            return min(100.0, total / (os.cpu_count() or 1))
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    def _sample(self):
        # type: () -> Tuple[float, Optional[Tuple[int, int]], Optional[int]]
        """One raw sample: time, CPU times, energy."""
        return time.monotonic(), self._times(), self._energy_uj()

    def read(self):
        # type: () -> GpuSample
        """Utilisation and power since the last call (power None without RAPL access)."""
        if self.platform == "darwin":
            return GpuSample("CPU", None, None, self._mac_util(), time.monotonic(), "cpu")
        if self._prev is None:
            self._prev = self._sample()
            time.sleep(0.2)
        (t0, c0, e0), cur = self._prev, self._sample()
        self._prev = cur
        t1, c1, e1 = cur
        util = None
        if c0 and c1 and c1[1] > c0[1]:
            util = 100.0 * (c1[0] - c0[0]) / (c1[1] - c0[1])
        power = None
        if e0 is not None and e1 is not None and t1 > t0:
            delta = e1 - e0
            if delta < 0:  # counter wrapped
                top = _read(os.path.join(self.rapl_dir, "max_energy_range_uj"))
                delta += int(top) if top and top.strip().isdigit() else 0
            power = delta / 1e6 / (t1 - t0) if delta >= 0 else None
        return GpuSample("CPU", None, power, util, t1, "cpu")
