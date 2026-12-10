"""`heatguard check-traces`: check recorded sensor traces against heatguard's stop rule, no hardware.

Reads heatguard's own samples CSV (`wall`, `hottest_c`, `state`) and the A-LEMS thermal
supervisor's sensors CSV (`time`, `hottest_c`, `batch_running`), one row per second.

A trace records what really happened, so after a stop the real heat curve is not known: a
check cannot say how the machine would have cooled. It therefore judges each
*episode* (a stretch of time with the hottest sensor at or above the stop level while work
ran) and answers, for each: would heatguard's rule have stopped it, and when; would the
rule recorded with the trace (consecutive rows, as the supervisor counted) have stopped
it; did the batch really stop. Missing rows (gaps between timestamps) are counted.
"""

import csv
import datetime
import glob
import os
import re
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

from heatguard.rules import StopCounter

Row = NamedTuple("Row", [("t", float), ("hottest_c", Optional[float]), ("sensor", Optional[str]),
                         ("running", bool)])

RULE_LINE = re.compile(r"stop ([0-9.]+) C x([0-9]+)")


def _float(text):
    # type: (Optional[str]) -> Optional[float]
    """A number, or None for an empty or bad cell."""
    try:
        return float(text) if text not in (None, "") else None
    except ValueError:
        return None


def read_trace(path):
    # type: (str) -> List[Row]
    """Rows of a heatguard samples CSV or a supervisor sensors CSV, in time order."""
    rows = []  # type: List[Row]
    with open(path) as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames or []
        for r in reader:
            if "wall" in fields:  # heatguard
                t = _float(r.get("wall"))
                running = (r.get("state") or "") == "RUNNING"
                sensor = r.get("hottest_sensor")
            elif "time" in fields:  # A-LEMS thermal supervisor
                try:
                    t = datetime.datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S").timestamp()
                except (ValueError, KeyError):
                    continue
                running = (r.get("batch_running") or "0").strip() == "1"
                sensor = r.get("hottest_source")
            else:
                raise ValueError("%s: not a heatguard or supervisor trace (no wall or time column)" % path)
            if t is not None:
                rows.append(Row(t, _float(r.get("hottest_c")), sensor, running))
    rows.sort(key=lambda x: x.t)
    return rows


def recorded_rule(path):
    # type: (str) -> Optional[Tuple[float, int]]
    """(stop level, rows) the supervisor used, from the .log next to a supervisor CSV."""
    log = path.replace("_sensors.csv", ".log")
    if not os.path.exists(log):
        return None
    with open(log) as f:
        for line in f:
            m = RULE_LINE.search(line)
            if m:
                return float(m.group(1)), int(m.group(2))
    return None


def _clock(t):
    # type: (float) -> str
    """Local date and time of a timestamp."""
    return datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S")


def episodes(rows, stop_c, end_gap_s=5.0):
    # type: (List[Row], float, float) -> List[List[Row]]
    """Stretches of running time at or above stop_c; rows below the level or a long gap end one."""
    out, cur = [], []  # type: List[List[Row]], List[Row]
    for r in rows:
        hot = r.running and r.hottest_c is not None and r.hottest_c >= stop_c
        if hot and cur and r.t - cur[-1].t > end_gap_s:
            out.append(cur)
            cur = []
        if hot:
            cur.append(r)
        elif cur and r.hottest_c is not None:
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return out


def consecutive_rows_fire(rows, stop_c, hits):
    # type: (List[Row], float, int) -> Optional[Row]
    """The row where a count of consecutive rows at or above stop_c reaches hits (old rule)."""
    count = 0
    prev = None  # type: Optional[float]
    for r in rows:
        if prev is not None and r.t - prev > 1.5:
            count = 0  # a missing row broke the count, as in the supervisor
        prev = r.t
        count = count + 1 if r.running and r.hottest_c is not None and r.hottest_c >= stop_c else 0
        if count >= hits:
            return r
    return None


def heatguard_fire(rows, stop_c, hits, tick_s, ceiling_c):
    # type: (List[Row], float, int, float, Optional[float]) -> Tuple[Optional[Row], Optional[str]]
    """The row where heatguard's rule fires on these rows, and why ("ceiling" or "hold")."""
    rule = StopCounter(stop_c, hits, tick_s, ceiling_c)
    for r in rows:
        if r.running and rule.update(r.hottest_c, r.t):
            return r, rule.fired_by
    return None, None


def _around(rows, ep, before_s=3.0, after_s=6.0):
    # type: (List[Row], List[Row], float, float) -> List[Row]
    """The episode with a few seconds either side (so a ceiling or a hold sees its context)."""
    return [r for r in rows if ep[0].t - before_s <= r.t <= ep[-1].t + after_s]


def replay_file(path, stop_c, hits, tick_s, ceiling_c):
    # type: (str, float, int, float, Optional[float]) -> Dict[str, Any]
    """One trace: totals, gaps, and a verdict per episode."""
    rows = read_trace(path)
    if not rows:
        return {"file": os.path.basename(path), "rows": 0, "episodes": []}
    gaps = [(b.t - a.t) for a, b in zip(rows, rows[1:]) if b.t - a.t > 1.5]
    old = recorded_rule(path)
    hot = [r for r in rows if r.hottest_c is not None]
    peak = max(hot, key=lambda r: r.hottest_c) if hot else None
    result = {"file": os.path.basename(path), "rows": len(rows), "hours": (rows[-1].t - rows[0].t) / 3600.0,
              "running_hours": sum(min(b.t - a.t, 5.0) for a, b in zip(rows, rows[1:]) if a.running) / 3600.0,
              "missing_rows": int(sum(round(g) - 1 for g in gaps)), "longest_gap_s": max(gaps) if gaps else 0.0,
              "peak_c": peak.hottest_c if peak else None, "peak_at": _clock(peak.t) if peak else None,
              "peak_sensor": peak.sensor if peak else None, "recorded_rule": old, "episodes": []}
    for ep in episodes(rows, stop_c):
        ctx = _around(rows, ep)
        hg_row, why = heatguard_fire(ctx, stop_c, hits, tick_s, ceiling_c)
        old_row = consecutive_rows_fire(ctx, old[0], old[1]) if old else None
        stopped = any(not r.running for r in rows if ep[0].t <= r.t <= ep[-1].t + 10.0)
        result["episodes"].append({
            "start": _clock(ep[0].t), "seconds": round(ep[-1].t - ep[0].t + 1.0, 1),
            "peak_c": max(r.hottest_c for r in ep), "readings": len(ep),
            "missing_inside": int(sum(round(b.t - a.t) - 1 for a, b in zip(ep, ep[1:]) if b.t - a.t > 1.5)),
            "heatguard": None if hg_row is None else {"at": _clock(hg_row.t), "value_c": hg_row.hottest_c, "by": why},
            "recorded_rule_fires": None if old_row is None else _clock(old_row.t),
            "batch_stopped": stopped})
    return result


def expand(paths):
    # type: (Iterable[str]) -> List[str]
    """Files and folders (all *_sensors.csv and samples_*.csv inside) as a sorted file list."""
    out = []  # type: List[str]
    for p in paths:
        if os.path.isdir(p):
            out += glob.glob(os.path.join(p, "*_sensors.csv")) + glob.glob(os.path.join(p, "samples_*.csv"))
        else:
            out.append(p)
    return sorted(set(out))


def report(results, stop_c, hits, tick_s, ceiling_c):
    # type: (List[Dict[str, Any]], float, int, float, Optional[float]) -> str
    """Plain text: the rule, totals, then every episode with the three verdicts."""
    hold = max(0.0, (hits - 1) * tick_s)
    lines = ["heatguard check-traces: stop %.1f C held %.0f s (%d readings at %.0f s), hard ceiling %s"
             % (stop_c, hold, hits, tick_s, "none" if ceiling_c is None else "%.1f C" % ceiling_c), ""]
    eps = [(r, e) for r in results for e in r["episodes"]]
    total_h = sum(r.get("hours", 0) for r in results)
    run_h = sum(r.get("running_hours", 0) for r in results)
    missing = sum(r.get("missing_rows", 0) for r in results)
    lines.append("%d traces, %.1f h recorded, %.1f h with work running, %d missing rows"
                 % (len(results), total_h, run_h, missing))
    peak = max((r for r in results if r.get("peak_c") is not None), key=lambda r: r["peak_c"], default=None)
    if peak:
        lines.append("hottest reading %.1f C (%s) at %s, %s" % (peak["peak_c"], peak["peak_sensor"], peak["peak_at"],
                                                              peak["file"]))
    hg = sum(1 for _, e in eps if e["heatguard"])
    old = sum(1 for _, e in eps if e["recorded_rule_fires"])
    real = sum(1 for _, e in eps if e["batch_stopped"])
    lines += ["%d episodes at or above %.1f C while work ran: heatguard stops %d; the recorded rule would stop %d; "
              "the batch really stopped in %d" % (len(eps), stop_c, hg, old, real), ""]
    if eps:
        lines.append("  %-19s %6s %6s %4s  %-32s %-19s %s" % ("episode start", "length", "peak", "gap",
                                                            "heatguard stops", "recorded rule", "batch"))
    for r, e in eps:
        h = e["heatguard"]
        lines.append("  %-19s %5.0fs %6.1f %4d  %-32s %-19s %s" % (
            e["start"], e["seconds"], e["peak_c"], e["missing_inside"],
            "-" if h is None else "%s at %.1f C (%s)" % (h["at"][11:], h["value_c"], h["by"]),
            e["recorded_rule_fires"][11:] if e["recorded_rule_fires"] else "-",
            "stopped" if e["batch_stopped"] else "kept running"))
    return "\n".join(lines)
