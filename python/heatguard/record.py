"""The 1 s record: one CSV row per tick with every sensor, converted and raw.

One file per watchdog instance (samples_<session>_<watchdog>.csv in the state
folder), so a restart never mixes columns. The columns are fixed by the first
row; a sensor that appears later is ignored, one that disappears is left
empty (never 0). Rows are flushed at once; events, not this file, carry the
power-cut guarantee.
"""

import csv
import os
from typing import Any, Dict, List, Optional

from heatguard.gpu import SLOW_REASONS, GpuSample, active_reasons, slow_labels
from heatguard.sensors import Reading

FSYNC_EVERY_S = 5.0
FIXED = ["wall", "wall_ns", "mono", "state", "hottest_c", "hottest_sensor", "restart_count",
         "gpu_temp_c", "gpu_power_w", "gpu_util_pct", "gpu_source"]


class SamplesCsv(object):
    """Appends rows; opens the file on the first row."""

    def __init__(self, folder, session_id, watchdog_id):
        # type: (str, str, str) -> None
        """folder is the state folder."""
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session_id)
        self.path = os.path.join(folder, "samples_%s_%s.csv" % (safe, watchdog_id))
        self._file, self._writer, self._columns = None, None, None  # type: Any, Any, Optional[List[str]]
        self._synced = None  # type: Optional[float]

    def _open(self, readings, extra):
        # type: (List[Reading], Dict[str, Any]) -> None
        """Columns: the fixed ones, then <sensor>_c and <sensor>_raw per sensor, then extras."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        sensor_cols = []
        for r in readings:
            sensor_cols += ["%s_c" % r.sensor, "%s_raw" % r.sensor]
        self._columns = FIXED + ["gpu_clock_mhz", "gpu_slowdown"] + ["gpu_slow_%s_us" % r for r in SLOW_REASONS] \
            + sensor_cols + sorted(extra)
        self._file = open(self.path, "a", newline="")
        self._writer = csv.DictWriter(self._file, fieldnames=self._columns, extrasaction="ignore")
        if self._file.tell() == 0:
            self._writer.writeheader()

    def write(self, base, readings, gpu, extra=None):
        # type: (Dict[str, Any], Optional[List[Reading]], Optional[GpuSample], Optional[Dict[str, Any]]) -> None
        """One row; readings may be None when the reader failed this tick; extra = flat power/status values."""
        readings, extra = readings or [], extra or {}
        if self._writer is None:
            if not readings:
                return  # wait for a first good read to fix the columns
            self._open(readings, extra)
        row = dict(base)
        row.update(extra)
        if gpu is not None:
            row.update(gpu_temp_c=gpu.temp_c, gpu_power_w=gpu.power_w, gpu_util_pct=gpu.util_pct,
                       gpu_source=gpu.source, gpu_clock_mhz=gpu.clock_mhz)
            if gpu.reasons_mask is not None:
                row["gpu_slowdown"] = "+".join(slow_labels(active_reasons(gpu.reasons_mask))) or "none"
            for r, us in (gpu.slowdown_us or {}).items():
                row["gpu_slow_%s_us" % r] = "" if us is None else int(us)
        for r in readings:
            value = (r.raw or {}).get("value_c", r.temp_c)
            row["%s_c" % r.sensor] = "" if value is None else round(value, 3)
            row["%s_raw" % r.sensor] = "" if not r.raw or r.raw.get("raw") is None else r.raw["raw"]
        self._writer.writerow(row)
        self._file.flush()
        import time as _time
        now = _time.monotonic()
        if self._synced is None or now - self._synced >= FSYNC_EVERY_S:  # a power cut loses at most a few seconds
            os.fsync(self._file.fileno())
            self._synced = now

    def close(self):
        # type: () -> None
        """Close the file if it was opened."""
        if self._file is not None:
            self._file.close()
            self._file = None


def flatten_extras(extras):
    # type: (Dict[str, Any]) -> Dict[str, Any]
    """power_w/energy_j/status dictionaries as flat CSV columns (e.g. power_gpu_w, prochot)."""
    out = {}  # type: Dict[str, Any]
    for label, value in (extras.get("power_w") or {}).items():
        out["power_%s_w" % label] = None if value is None else round(value, 3)
    for label, value in (extras.get("energy_j") or {}).items():
        out["energy_%s_j" % label] = None if value is None else round(value, 3)
    out.update(extras.get("status") or {})
    return out


class SessionSummary(object):
    """Peaks and counts over one watchdog session, written as JSON when it ends."""

    def __init__(self):
        # type: () -> None
        """Everything starts empty; update() is called every tick."""
        self.peaks = {}  # type: Dict[str, float]
        self.max_power_w = {}  # type: Dict[str, float]
        self.prochot_ticks, self.ticks = 0, 0
        self.min_clock_under_load = None  # type: Optional[float]
        self.max_gpu_power_w = None  # type: Optional[float]
        from heatguard.slowdown import CounterTotals
        self.slowdown = CounterTotals()
        self.min_mem_gb = None  # type: Optional[float]
        self.throttle_first = self.throttle_last = None  # type: Optional[int]

    def update_machine(self, m):
        # type: (Dict[str, Any]) -> None
        """Lowest free memory and the kernel CPU throttle counter's growth."""
        mem = m.get("mem_available_gb")
        if mem is not None:
            self.min_mem_gb = mem if self.min_mem_gb is None else min(self.min_mem_gb, mem)
        t = m.get("cpu_throttle_count")
        if t is not None:
            self.throttle_first = t if self.throttle_first is None else self.throttle_first
            self.throttle_last = t

    def update(self, readings, gpu, extras, util_min_pct):
        # type: (List[Reading], Optional[GpuSample], Dict[str, Any], float) -> None
        """Fold one tick into the peaks and counts."""
        self.ticks += 1
        for r in readings:
            if r.kind == "chip" and r.quality == "fresh" and r.temp_c is not None and r.group:
                self.peaks[r.group] = max(self.peaks.get(r.group, r.temp_c), r.temp_c)
        for label, w in (extras.get("power_w") or {}).items():
            if w is not None:
                self.max_power_w[label] = max(self.max_power_w.get(label, w), w)
        if (extras.get("status") or {}).get("prochot"):
            self.prochot_ticks += 1
        if gpu is not None:
            self.slowdown.update(gpu.slowdown_us)
        if gpu is not None and gpu.power_w is not None:
            self.max_gpu_power_w = max(self.max_gpu_power_w or gpu.power_w, gpu.power_w)
        if gpu is not None and gpu.clock_mhz and gpu.util_pct is not None and gpu.util_pct >= util_min_pct:
            low = self.min_clock_under_load
            self.min_clock_under_load = gpu.clock_mhz if low is None else min(low, gpu.clock_mhz)

    def write(self, path, header, events):
        # type: (str, Dict[str, Any], List[Dict[str, Any]]) -> None
        """The summary file: header (ids, versions, floor), peaks, counts from the events."""
        import json
        kinds = {}  # type: Dict[str, int]
        for e in events:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
        stops = [e.get("reason") for e in events if e["kind"] == "transition" and e.get("to_state") == "STOPPING"]
        data = dict(header, peaks_c=self.peaks, hottest_peak_c=max(self.peaks.values()) if self.peaks else None,
                    max_power_w=self.max_power_w, max_gpu_power_w=self.max_gpu_power_w,
                    prochot_ticks=self.prochot_ticks, ticks=self.ticks,
                    min_gpu_clock_under_load_mhz=self.min_clock_under_load, stop_reasons=stops,
                    verified_idle=sum(1 for e in events if e["kind"] == "idle_result" and e.get("verified")),
                    event_counts=kinds, gpu_slowdown_s=self.slowdown.seconds(), min_mem_available_gb=self.min_mem_gb,
                    cpu_throttle_increase=None if self.throttle_first is None
                    else max(0, self.throttle_last - self.throttle_first))
        with open(path, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)

