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

from heatguard.gpu import GpuSample
from heatguard.sensors import Reading

FIXED = ["wall", "mono", "state", "hottest_c", "hottest_sensor", "restart_count",
         "gpu_temp_c", "gpu_power_w", "gpu_util_pct", "gpu_source"]


class SamplesCsv(object):
    """Appends rows; opens the file on the first row."""

    def __init__(self, folder, session_id, watchdog_id):
        # type: (str, str, str) -> None
        """folder is the state folder."""
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in session_id)
        self.path = os.path.join(folder, "samples_%s_%s.csv" % (safe, watchdog_id))
        self._file, self._writer, self._columns = None, None, None  # type: Any, Any, Optional[List[str]]

    def _open(self, readings):
        # type: (List[Reading]) -> None
        """Columns: the fixed ones, then <sensor>_c and <sensor>_raw for each sensor."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        sensor_cols = []
        for r in readings:
            sensor_cols += ["%s_c" % r.sensor, "%s_raw" % r.sensor]
        self._columns = FIXED + sensor_cols
        self._file = open(self.path, "a", newline="")
        self._writer = csv.DictWriter(self._file, fieldnames=self._columns, extrasaction="ignore")
        if self._file.tell() == 0:
            self._writer.writeheader()

    def write(self, base, readings, gpu):
        # type: (Dict[str, Any], Optional[List[Reading]], Optional[GpuSample]) -> None
        """One row; readings may be None when the reader failed this tick."""
        readings = readings or []
        if self._writer is None:
            if not readings:
                return  # wait for a first good read to fix the columns
            self._open(readings)
        row = dict(base)
        if gpu is not None:
            row.update(gpu_temp_c=gpu.temp_c, gpu_power_w=gpu.power_w, gpu_util_pct=gpu.util_pct,
                       gpu_source=gpu.source)
        for r in readings:
            value = (r.raw or {}).get("value_c", r.temp_c)
            row["%s_c" % r.sensor] = "" if value is None else round(value, 3)
            row["%s_raw" % r.sensor] = "" if not r.raw or r.raw.get("raw") is None else r.raw["raw"]
        self._writer.writerow(row)
        self._file.flush()

    def close(self):
        # type: () -> None
        """Close the file if it was opened."""
        if self._file is not None:
            self._file.close()
            self._file = None
