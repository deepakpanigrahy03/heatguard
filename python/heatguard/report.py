"""One report per session (items 2 and 6): the numbers the paper needs, and one time line.

Written next to the summary at the end of every run or recording (report_<id>.txt and a
"report" block inside the summary JSON); `heatguard report <summary.json>` prints it again.

Numbers: hours watched, hottest reading and its sensor, stops, time paused, chip slowdowns
(GPU by label, and the kernel's CPU throttle count), missing readings, what this machine
cannot read. Time line: every chip slowdown and every heatguard action, in order.
"""

import csv
import datetime
import json
import os
from typing import Any, Dict, List, Optional

PAUSED_STATES = ("STOPPING", "VERIFY_IDLE", "COOLING", "PAUSED_ALERT")
TIMELINE = ("transition", "stop_rule", "rate_rule", "prochot_stop", "component_limit", "memory_low",
            "near_stop_level", "forecast_alarm", "gpu_slowdown_started", "gpu_slowdown_ended",
            "gpu_heat_slowdown_brief", "cpu_throttle", "monitoring_lost", "monitoring_restored",
            "workload_exited", "run_ended", "forced_kill")


def _events(path, watchdog_id):
    # type: (Optional[str], str) -> List[Dict[str, Any]]
    out = []
    if path and os.path.isfile(path):
        with open(path) as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("watchdog_id") == watchdog_id:
                    out.append(e)
    return out


def _samples(path, tick_s):
    # type: (Optional[str], float) -> Dict[str, Any]
    """First and last time, rows, rows without a hottest reading, gaps longer than 2 ticks."""
    res = {"first": None, "last": None, "rows": 0, "missing_rows": 0, "gaps": 0, "gap_s": 0.0}
    if not path or not os.path.isfile(path):
        return res
    prev = None
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            try:
                t = float(r["wall"])
            except (KeyError, ValueError):
                continue
            res["rows"] += 1
            res["first"] = t if res["first"] is None else res["first"]
            res["last"] = t
            if not r.get("hottest_c"):
                res["missing_rows"] += 1
            if prev is not None and t - prev > 2 * tick_s:
                res["gaps"] += 1
                res["gap_s"] += t - prev - tick_s
            prev = t
    res["gap_s"] = round(res["gap_s"], 1)
    return res


def _paused_s(events, end_wall):
    # type: (List[Dict[str, Any]], Optional[float]) -> float
    total, since = 0.0, None
    for e in events:
        if e.get("kind") != "transition":
            continue
        to = e.get("to_state")
        if to in PAUSED_STATES and since is None:
            since = e["wall"]
        elif to not in PAUSED_STATES and since is not None:
            total += e["wall"] - since
            since = None
    if since is not None and end_wall is not None:
        total += end_wall - since
    return round(total, 1)


def build(summary, tick_s=1.0):
    # type: (Dict[str, Any], float) -> Dict[str, Any]
    """The report numbers and time line from a summary (with its "files" block)."""
    files = summary.get("files") or {}
    events = _events(files.get("events"), summary.get("watchdog_id"))
    rows = _samples(files.get("samples"), tick_s)
    kinds = {}  # type: Dict[str, int]
    for e in events:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    end_wall = rows["last"] or (events[-1]["wall"] if events else None)
    begin = rows["first"] or (events[0]["wall"] if events else None)
    hottest_sensor = None
    peaks = summary.get("peaks_c") or {}
    if peaks:
        hottest_sensor = max(peaks, key=lambda k: peaks[k])
    slow = summary.get("gpu_slowdown_s") or {}
    timeline = []
    for e in events:
        if e["kind"] not in TIMELINE:
            continue
        detail = {k: e[k] for k in ("to_state", "reason", "rule", "label", "duration_s", "value_c", "hottest_c",
                                    "forecast_c", "heat_us", "delta", "available_gb", "code") if k in e}
        timeline.append({"wall": e["wall"], "event": e["kind"], **detail})
    return {
        "hours_watched": round((end_wall - begin) / 3600.0, 3) if begin and end_wall else 0.0,
        "hottest_c": None if summary.get("hottest_peak_c") is None else round(summary["hottest_peak_c"], 2),
        "hottest_sensor": hottest_sensor,
        "stops": sum(1 for e in events if e["kind"] == "transition" and e.get("to_state") == "STOPPING"),
        "paused_s": _paused_s(events, end_wall),
        "near_stop_warnings": kinds.get("near_stop_level", 0), "forecast_alarms": kinds.get("forecast_alarm", 0),
        "gpu_slowdowns": {"started": kinds.get("gpu_slowdown_started", 0),
                          "brief_heat": kinds.get("gpu_heat_slowdown_brief", 0),
                          "seconds_by_label": slow.get("by_label")},
        "cpu_throttle_increase": summary.get("cpu_throttle_increase"),
        "memory_stops": kinds.get("memory_low", 0), "min_mem_available_gb": summary.get("min_mem_available_gb"),
        "missing": {"rows_without_reading": rows["missing_rows"], "gaps": rows["gaps"], "gap_s": rows["gap_s"],
                    "monitoring_lost": kinds.get("monitoring_lost", 0)},
        "cannot_read": {k: v for k, v in (summary.get("capabilities") or {}).items() if v.startswith("not readable")},
        "timeline": timeline,
    }


def _t(wall):
    # type: (float) -> str
    return datetime.datetime.fromtimestamp(wall).strftime("%Y-%m-%d %H:%M:%S")


def render(summary, rep):
    # type: (Dict[str, Any], Dict[str, Any]) -> str
    """Plain text for people."""
    g = rep["gpu_slowdowns"]
    m = rep["missing"]
    lines = [
        "heatguard session report: %s (%s, heatguard %s)" % (summary.get("session_id"), summary.get("platform"),
                                                            summary.get("heatguard_version")),
        "  watched:          %.2f h" % rep["hours_watched"],
        "  hottest:          %s C (%s)" % (rep["hottest_c"], rep["hottest_sensor"]),
        "  stops:            %d; time paused %.0f s" % (rep["stops"], rep["paused_s"]),
        "  warnings:         %d near the stop level; %d power forecast alarms (watch only)" % (
            rep["near_stop_warnings"], rep["forecast_alarms"]),
        "  GPU slowed down:  %d times, %d brief heat; seconds %s" % (g["started"], g["brief_heat"],
                                                                     g["seconds_by_label"] or "not readable"),
        "  CPU throttled:    %s" % ("not readable" if rep["cpu_throttle_increase"] is None
                                    else "%d kernel throttle events" % rep["cpu_throttle_increase"]),
        "  memory:           lowest free %s GB; %d memory stops" % (rep["min_mem_available_gb"], rep["memory_stops"]),
        "  missing:          %d rows without a reading, %d gaps (%.0f s), monitoring lost %d times" % (
            m["rows_without_reading"], m["gaps"], m["gap_s"], m["monitoring_lost"]),
    ]
    for k, v in sorted(rep["cannot_read"].items()):
        lines.append("  cannot read:      %s: %s" % (k, v))
    lines.append("  time line (%d entries):" % len(rep["timeline"]))
    for e in rep["timeline"]:
        rest = ", ".join("%s=%s" % (k, v) for k, v in e.items() if k not in ("wall", "event"))
        lines.append("    %s  %s  %s" % (_t(e["wall"]), e["event"], rest))
    return "\n".join(lines) + "\n"


def write(summary_path, tick_s=1.0):
    # type: (str, float) -> str
    """Add the report to the summary and write report_<id>.txt beside it; returns the text path."""
    with open(summary_path) as f:
        summary = json.load(f)
    rep = build(summary, tick_s)
    summary["report"] = rep
    with open(summary_path, "w") as f:
        json.dump(summary, f, indent=1, sort_keys=True)
    path = os.path.join(os.path.dirname(summary_path),
                        os.path.basename(summary_path).replace("summary_", "report_").replace(".json", ".txt"))
    with open(path, "w") as f:
        f.write(render(summary, rep))
    return path
