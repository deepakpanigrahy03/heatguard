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


LEVEL_KEYS = ("stop_c", "stop_hits", "hard_ceiling_c", "warn_margin_c", "start_mode", "start_max_c", "start_cap_c",
              "resume_max_c", "tick_s")


def levels(settings=None):
    # type: (Optional[Dict[str, Any]]) -> Dict[str, Any]
    """This machine's safety levels and where each comes from, at any time (no run needed).

    {"platform", "stop_c", "warn_c", "hard_ceiling_c", "start_cap_c", ..., "provenance": {key: source},
    "validation_status", "provisional", "allow_provisional", "would_protect", "refusal"}.
    would_protect and refusal give the same answer `heatguard run` would give at its start.
    start_cap_c is the hottest start heatguard itself would allow (fixed mode: start_max_c);
    a caller may use a stricter start gate, never a looser one. On x86 the levels come from the
    CPU's own published limit when it can be read.
    """
    s = _settings(settings)
    out = {k: s.get(k) for k in LEVEL_KEYS}
    out["warn_c"] = None if s.get("stop_c") is None or s.get("warn_margin_c") is None \
        else round(s["stop_c"] - s["warn_margin_c"], 2)
    if out["start_mode"] == "fixed":
        out["start_cap_c"] = s.get("start_max_c")
    profile = s.get("_profile") or {}
    out["platform"] = profile.get("platform")
    out["validation_status"] = profile.get("validation_status")  # validated / provisional / observe-only
    out["provisional"] = profile.get("validation_status") == "provisional"
    out["allow_provisional"] = bool(s.get("allow_provisional"))
    out["refusal"] = _refusal(s)  # why `heatguard run` would refuse here, or None when it would protect
    out["would_protect"] = out["refusal"] is None
    prov = s.get("_provenance") or {}
    out["provenance"] = {k: prov.get(k, "default") for k in LEVEL_KEYS if k in prov or s.get(k) is not None}
    return out


def _refusal(s):
    # type: (Dict[str, Any]) -> Optional[str]
    """The same check `heatguard run` makes before it starts; reads the sensors once."""
    from heatguard.parts import build_sensors, protection_refusal
    try:
        sensors, _ = build_sensors(s)
        return protection_refusal(s, sensors)
    except Exception as e:  # unreadable is a refusal, never a pass
        return "sensors not readable: %s" % e


def hottest_now(settings=None):
    # type: (Optional[Dict[str, Any]]) -> Dict[str, Any]
    """One reading now, with the same sensors and "hottest valid sensor" rule as the watchdog.

    Works at any time, with or without a heatguard run. {"hottest_c", "sensor", "wall"};
    hottest_c is None when no sensor can be read (treat that as not cool).
    """
    from heatguard.parts import build_sensors
    sensors, _ = build_sensors(_settings(settings))
    try:
        sensors.read()
        h = sensors.hottest()
    except Exception:
        h = None
    return {"hottest_c": None if h is None else round(h.temp_c, 2), "sensor": None if h is None else h.sensor,
            "wall": round(time.time(), 3)}


def wait_until_cool(max_c, hold_s, timeout_s=None, settings=None):
    # type: (float, float, Optional[float], Optional[Dict[str, Any]]) -> Dict[str, Any]
    """Block until the hottest sensor is <= max_c for hold_s s; see heatguard.cool."""
    from heatguard.clock import SystemClock
    from heatguard.cool import wait_until_cool as wait
    from heatguard.parts import build_sensors
    s = _settings(settings)
    sensors, _ = build_sensors(s)
    return wait(sensors, SystemClock(), max_c, hold_s, timeout_s, s["tick_s"], s["log_every_s"])


def memory_check(weights_gb, reserve_gb=None, engine_fraction=None, settings=None):
    # type: (float, Optional[float], Optional[float], Optional[Dict[str, Any]]) -> Dict[str, Any]
    """Before a model server starts: would it fit (item 8)?

    The server will hold max(weights, its reserve) on top of what is in use now. Its
    reserve is reserve_gb, or engine_fraction x total memory (an engine's memory setting,
    e.g. vLLM gpu_memory_utilization). Refused when the weights exceed memory_max_weights_gb
    or the projected total exceeds memory_safe_total_gb. Returns {"ok", "reason", ...}.
    """
    from heatguard.machine import read_memory
    s = _settings(settings)
    mem = read_memory()
    total, avail = mem["mem_total_gb"], mem["mem_available_gb"]
    safe, max_w = s.get("memory_safe_total_gb"), s.get("memory_max_weights_gb")
    if safe is None and max_w is None:
        return {"ok": None, "available": False, "reason": "memory_safe_total_gb and memory_max_weights_gb not set"}
    if total is None or avail is None:
        return {"ok": None, "available": False, "reason": "memory not readable on this machine"}
    reserve = reserve_gb if reserve_gb is not None else (engine_fraction * total if engine_fraction else 0.0)
    in_use = round(total - avail, 2)
    projected = round(in_use + max(weights_gb, reserve), 2)
    out = {"available": True, "weights_gb": weights_gb, "reserve_gb": round(reserve, 2), "in_use_now_gb": in_use,
           "projected_total_gb": projected, "mem_total_gb": total, "safe_total_gb": safe, "max_weights_gb": max_w}
    if max_w is not None and weights_gb > max_w:
        return dict(out, ok=False, reason="weights %.1f GB exceed the limit of %.1f GB" % (weights_gb, max_w))
    if safe is not None and projected > safe:
        return dict(out, ok=False, reason="projected total %.1f GB (in use now %.1f + model %.1f) exceeds the safe "
                    "level of %.1f GB" % (projected, in_use, max(weights_gb, reserve), safe))
    return dict(out, ok=True, reason="fits: projected %.1f GB of a safe %s GB" % (projected, safe))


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
