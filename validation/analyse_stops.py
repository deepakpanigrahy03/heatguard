#!/usr/bin/env python3
"""Per-stop analysis of a heatguard run: how hot at detection, how much above the
stop level, how fast it was climbing, the peak afterwards, and the cooling time.

  python3 validation/analyse_stops.py STATE_DIR [--csv OUT.csv]

Reads events.jsonl (stop events and the stop level) and the newest samples_*.csv
(one row per second). The rise rate is the least-squares slope of the hottest
chip sensor over the --window-s seconds before each stop: the number the
rate-of-rise rule and the choice of stop level depend on.
"""

import argparse
import csv
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "python"))

from heatguard.policy import least_squares_slope  # noqa: E402

COLUMNS = ["stop", "sensor", "stop_level_c", "at_stop_c", "overshoot_c", "rise_c_per_s", "peak_after_c",
           "peak_after_s", "cool_s"]


def value(row):
    """The hottest chip sensor of one CSV row, or None."""
    return float(row["hottest_c"]) if row.get("hottest_c") else None


def analyse(rows, stop_events, window_s):
    """One result per RUNNING -> STOPPING change in the CSV, matched in order with the stop events."""
    out, k, i = [], 0, 1
    while i < len(rows):
        if not (rows[i]["state"] == "STOPPING" and rows[i - 1]["state"] == "RUNNING"):
            i += 1
            continue
        ev = stop_events[k] if k < len(stop_events) else {}
        k += 1
        t0 = float(rows[i]["mono"])
        before = [(float(r["mono"]), value(r)) for r in rows[:i] if value(r) is not None
                  and t0 - float(r["mono"]) <= window_s]
        slope = least_squares_slope(before)
        at = ev.get("value_c", value(rows[i - 1]))
        peak, tpeak, j = at, t0, i
        while j < len(rows) and rows[j]["state"] in ("STOPPING", "VERIFY_IDLE", "COOLING"):
            v = value(rows[j])
            if v is not None and v > peak:
                peak, tpeak = v, float(rows[j]["mono"])
            j += 1
        level = ev.get("stop_c")
        out.append({"stop": k, "sensor": ev.get("sensor"), "stop_level_c": level, "at_stop_c": at,
                    "overshoot_c": None if level is None or at is None else round(at - level, 2),
                    "rise_c_per_s": None if slope is None else round(slope, 3), "peak_after_c": peak,
                    "peak_after_s": round(tpeak - t0, 1), "cool_s": round(float(rows[j - 1]["mono"]) - t0, 1)})
        i = j
    return out


def main():
    p = argparse.ArgumentParser()
    p.add_argument("state_dir")
    p.add_argument("--window-s", type=float, default=10.0)
    p.add_argument("--csv", default=None)
    a = p.parse_args()
    files = sorted(glob.glob(os.path.join(a.state_dir, "samples_*.csv")), key=os.path.getmtime)
    if not files:
        print("no samples_*.csv in %s" % a.state_dir)
        return 1
    rows = list(csv.DictReader(open(files[-1])))
    events = [json.loads(line) for line in open(os.path.join(a.state_dir, "events.jsonl"))]
    stops = [e for e in events if e["kind"] in ("stop_rule", "rate_rule")]
    result = analyse(rows, stops, a.window_s)
    print("  ".join(COLUMNS))
    for r in result:
        print("  ".join("-" if r[c] is None else str(r[c]) for c in COLUMNS))
    if a.csv:
        with open(a.csv, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
