#!/usr/bin/env python3
"""Early warning on the A-LEMS supervisor traces: stop earlier, or extend the trend?

Uses only temperature (the supervisor traces have no CPU power), so it compares:
  lowerM     alarm when the hottest reading reaches L - M  (M = 1, 2, 3 C): "stop earlier"
  trend      alarm when the straight line through the last W s reaches L within H s
  trend+gate trend, but only once the reading is already within 5 C of L
Only rows while a batch ran count (batch_running = 1); time before the airflow fix is left out.

For each level L (90, 92) and look-ahead H (10, 20, 30 s), against what really happened:
  climbs   first reading >= L after at least 60 s below it, while running
  recall   share of climbs with an alarm in the H s before them (the warning came in time)
  FA/h     false alarm events per running hour (alarm, but the next H s stayed below L;
           alarms within 30 s of each other count as one event)
  lead     median seconds from the first alarm to the climb
95% ranges: resample whole running hours, 1000 draws.
Overlapping traces are merged: each second is counted once.

Reads the CSVs only; writes nothing. Standard library only.
Usage:  python3 compare_alarms_traces.py <folder with *_sensors.csv>
"""
import bisect, csv, datetime, glob, os, random, sys, time

AIRFLOW_FIX = "2026-11-30 11:15"
LEVELS = [90.0, 92.0]
HORIZONS = [10, 20, 30]
MARGINS = [1.0, 2.0, 3.0]
WINDOWS = [10, 20, 30]
GATE_C = 5.0
NEW_CLIMB_S = 60
GAP_S = 10
BOOT = 1000
random.seed(20261210)


def load(folder):
    files = sorted(glob.glob(os.path.join(folder, "**", "*_sensors.csv"), recursive=True))
    if not files:
        sys.exit("no *_sensors.csv under %s" % folder)
    fix = datetime.datetime.strptime(AIRFLOW_FIX, "%Y-%m-%d %H:%M").timestamp()
    by_t = {}
    for k, path in enumerate(files, 1):
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                try:
                    t = datetime.datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S").timestamp()
                    c = float(r["hottest_c"])
                except (KeyError, ValueError, TypeError):
                    continue
                if t < fix or c != c:
                    continue
                run = (r.get("batch_running") or "0").strip() == "1"
                by_t[t] = (c, run or by_t.get(t, (0, False))[1])
        print("  read %d/%d %s" % (k, len(files), os.path.basename(path)), flush=True)
    return files, sorted((t, c, run) for t, (c, run) in by_t.items())


def segments(rows):
    segs, cur = [], []
    for r in rows:
        if cur and r[0] - cur[-1][0] > GAP_S:
            segs.append(cur)
            cur = []
        cur.append(r)
    if cur:
        segs.append(cur)
    return [s for s in segs if len(s) > 60]


def evaluate(segs, L, H, kind, param):
    """Per-row alarm decisions -> climbs, leads, false alarm events, running seconds."""
    climbs, leads, fa_rows, run_s = [], [], [], 0.0
    for s in segs:
        walls = [r[0] for r in s]
        temps = [r[1] for r in s]
        alarms, below_since = [], None
        for i, (t, c, run) in enumerate(s):
            if run and i > 0:
                run_s += min(t - walls[i - 1], GAP_S)
            if kind == "lower":
                alarm = L - param <= c < L
            else:
                k = bisect.bisect_left(walls, t - param)
                dt = t - walls[k]
                slope = (c - temps[k]) / dt if dt > 0 else 0.0
                alarm = c < L and c + slope * H >= L
                if kind == "trend+gate":
                    alarm = alarm and c >= L - GATE_C
            if run and alarm:
                alarms.append(t)
                end = bisect.bisect_right(walls, t + H)
                if walls[-1] >= t + H and max(temps[i + 1:end] or [c]) < L:
                    fa_rows.append(t)
            if c < L:
                if below_since is None:
                    below_since = t
            else:
                if run and below_since is not None and t - below_since >= NEW_CLIMB_S:
                    climbs.append(t)
                    j = bisect.bisect_left(alarms, t - 120)
                    w = [a for a in alarms[j:] if a < t]
                    leads.append(t - w[0] if w and t - w[-1] <= H + 2 else None)
                below_since = None
    fa_rows.sort()
    fa = [t for n, t in enumerate(fa_rows) if n == 0 or t - fa_rows[n - 1] > 30]
    return climbs, leads, fa, run_s


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else float("nan")


def ci(climbs, leads, fa, hours_of):
    """95% ranges for recall and FA/h, resampling running hours."""
    hours = sorted(hours_of)
    idx = {h: n for n, h in enumerate(hours)}
    c = [[0, 0] for _ in hours]
    f = [0] * len(hours)
    for t, l in zip(climbs, leads):
        h = idx.get(int(t // 3600))
        if h is not None:
            c[h][0] += 1
            c[h][1] += l is not None
    for t in fa:
        h = idx.get(int(t // 3600))
        if h is not None:
            f[h] += 1
    rec, far = [], []
    n = len(hours)
    for _ in range(BOOT):
        pick = [random.randrange(n) for _ in range(n)]
        a = sum(c[p][0] for p in pick)
        if a:
            rec.append(sum(c[p][1] for p in pick) / a)
        far.append(sum(f[p] for p in pick) / n)
    return (pct(rec, .025), pct(rec, .975)), (pct(far, .025), pct(far, .975))


def main():
    if len(sys.argv) != 2 or not os.path.isdir(sys.argv[1]):
        sys.exit("usage: python3 compare_alarms_traces.py <folder with *_sensors.csv>  (folder not found)")
    t0 = time.time()
    print("reading traces under %s" % sys.argv[1], flush=True)
    files, rows = load(sys.argv[1])
    segs = segments(rows)
    hours_of = {int(r[0] // 3600) for s in segs for r in s if r[2]}
    fmt = lambda w: datetime.datetime.fromtimestamp(w).strftime("%Y-%m-%d %H:%M")
    print("\nfiles: %d; seconds kept: %d (%s to %s); running hours touched: %d" % (
        len(files), len(rows), fmt(rows[0][0]), fmt(rows[-1][0]), len(hours_of)))
    print("left out: before %s (airflow fix); idle rows count for nothing" % AIRFLOW_FIX)
    print("\n%4s %4s %-15s %6s %7s %13s %7s %13s %8s" % ("L_C", "H_s", "method", "climbs", "recall",
                                                        "recall_95%", "FA/h", "FA/h_95%", "lead_s"))
    for L in LEVELS:
        for H in HORIZONS:
            methods = [("lower", m, "lower%g" % m) for m in MARGINS]
            methods += [("trend", w, "trend W=%d" % w) for w in WINDOWS]
            methods += [("trend+gate", w, "trend+gate W=%d" % w) for w in WINDOWS]
            for kind, param, name in methods:
                climbs, leads, fa, run_s = evaluate(segs, L, H, kind, param)
                got = [l for l in leads if l is not None]
                (r0, r1), (f0, f1) = ci(climbs, leads, fa, hours_of)
                print("%4.0f %4d %-15s %6d %7.2f %6.2f-%-6.2f %7.2f %6.2f-%-6.2f %8s" % (
                    L, H, name, len(climbs), len(got) / len(climbs) if climbs else float("nan"), r0, r1,
                    len(fa) / (run_s / 3600) if run_s else float("nan"), f0, f1,
                    "%.0f" % pct(got, .5) if got else "-"), flush=True)
            print()
    print("running hours (seconds while a batch ran / 3600): %.1f" % (run_s / 3600))
    print("done in %.0f s" % (time.time() - t0))


if __name__ == "__main__":
    main()
