"""The stable interface for any program that uses heatguard (docs/INTERFACE.md).

    from heatguard import api
    api.live_status()                       # what heatguard sees right now, or None
    api.wait_until_cool(max_c=58, hold_s=30)
    api.estimate(gpu_w=40, cpu_w=12)         # where this power settles, and whether it is safe

Every function reads only; none starts or stops anything. The same answers are on the
command line: heatguard live, heatguard wait-cool, heatguard estimate.
"""

import os
import time
from typing import Any, Dict, Optional

from heatguard.insight import estimate_settled_c
from heatguard.statefile import StateFileError, read_json

ESTIMATE_MARGIN_C = 6.0  # 90 % of settle errors on the GN100 record trace were within 5 to 7 C


def _settings(settings=None):
    # type: (Optional[Dict[str, Any]]) -> Dict[str, Any]
    if settings is not None:
        return settings
    from heatguard.settings import load_settings
    return load_settings(None, overrides=['platform="auto"'])


def live_paths(settings=None):
    # type: (Optional[Dict[str, Any]]) -> Dict[str, str]
    """live.json written by `heatguard run`, live_record.json by `heatguard record`."""
    rd = _settings(settings)["run_dir"]
    return {"run": os.path.join(rd, "live.json"), "record": os.path.join(rd, "live_record.json")}


def live_status(settings=None, max_age_s=5.0):
    # type: (Optional[Dict[str, Any]], float) -> Optional[Dict[str, Any]]
    """The freshest live view, with "age_s" and "fresh"; None when no heatguard has written one.

    A view older than max_age_s is returned with fresh=False: heatguard is not watching now.
    """
    best = None
    for role, path in live_paths(settings).items():
        try:
            data = read_json(path)
        except StateFileError:
            continue
        if data and (best is None or data.get("wall", 0) > best.get("wall", 0)):
            best = data
    if best is None:
        return None
    best["age_s"] = round(time.time() - best.get("wall", 0), 1)
    best["fresh"] = best["age_s"] <= max_age_s
    return best


def wait_until_cool(max_c, hold_s, timeout_s=None, settings=None):
    # type: (float, float, Optional[float], Optional[Dict[str, Any]]) -> Dict[str, Any]
    """Block until the hottest sensor is <= max_c for hold_s s; see heatguard.cool."""
    from heatguard.clock import SystemClock
    from heatguard.cool import wait_until_cool as wait
    from heatguard.parts import build_sensors
    s = _settings(settings)
    sensors, _ = build_sensors(s)
    return wait(sensors, SystemClock(), max_c, hold_s, timeout_s, s["tick_s"], s["log_every_s"])


def estimate(gpu_w, cpu_w, settings=None, margin_c=ESTIMATE_MARGIN_C):
    # type: (float, float, Optional[Dict[str, Any]], float) -> Dict[str, Any]
    """Where a workload with this average power settles, and whether settled + margin stays below stop_c.

    Returns {"available", "settled_c", "margin_c", "stop_c", "safe", "formula"}; available is
    False when the platform has no fitted formula (only GB10 has one today).
    """
    s = _settings(settings)
    f = s.get("forecast")
    if not f:
        return {"available": False, "reason": "no fitted formula for this platform"}
    settled = round(estimate_settled_c(f, gpu_w, cpu_w), 2)
    return {"available": True, "settled_c": settled, "margin_c": margin_c, "stop_c": s.get("stop_c"),
            "safe": s.get("stop_c") is not None and settled + margin_c < s["stop_c"],
            "formula": "%.2f + %.3f x GPU W + %.3f x CPU W" % (f["a_c"], f["r_gpu_c_per_w"], f["r_cpu_c_per_w"]),
            "gpu_w": gpu_w, "cpu_w": cpu_w}
