#!/usr/bin/env python3
"""heatguard phase 2 evidence: how well can the next seconds of the hottest sensor be predicted?

Reads one heatguard record trace (1 s rows; wall, hottest_c, gpu_power_w, energy_cpu_p_j).
Writes nothing. Standard library only.

PART 1  Settle model (for smart restart): hottest_c = a + sum(R_i x smoothed power_i).
        Smoothing = first-order warm-up with time constant tau (the linear thermal model).
        One time constant (taus 5 to 500 s) and two (one fast + one slow) are compared.
PART 2  Look-ahead (for pause-before-stop): predict hottest_c H seconds ahead
        (H = 10, 20, 30 s) with four predictors, judged on held-out data:
          now      the current reading (baseline every other predictor must beat)
          trend    straight line through the last W s, extended H s
          model    the settle model's prediction, approached at its own warm-up speed
          hybrid   the larger of trend and model (an alarm if either says so)
PART 3  Alarms: "will reach L C within H s" (L = 88, 90, 92), against what really happened.
        Compared with simply stopping 2 C earlier (lower2).
        Recall (share of real crossings warned in time), false alarm events per hour,
        warning time before each real crossing, with 95% intervals from resampling
        whole hours (block bootstrap, 500 draws).

Both directions are checked: fit early / test late, and fit late / test early.

Usage (GN100):
    python3 fit_heat_formula.py <samples csv>
"""
import bisect, csv, datetime, math, os, random, sys

GAP_S = 10
EXCLUDE = [("2026-12-09 21:58", "2026-12-10 03:56")]   # stuck gate, no workload (machine local time)
TAUS = [5, 10, 20, 30, 60, 120, 250, 500]
SLOW_TAUS = [120, 250, 500, 1000]
HORIZONS = [10, 20, 30]
TREND_W = [10, 20, 30]
LEVELS = [88.0, 90.0, 92.0]
NEW_EPISODE_S = 60       # a crossing counts as new after this long below the level
BOOT = 500
random.seed(20261210)


def ts(text):
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp()


def num(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def load(path):
    with open(path, newline="") as f:
        r = csv.DictReader(f)
        need = ["wall", "hottest_c", "gpu_power_w", "energy_cpu_p_j"]
        miss = [c for c in need if c not in (r.fieldnames or [])]
        if miss:
            sys.exit("missing columns: %s\ncolumns found: %s" % (miss, r.fieldnames))
        rows = [(num(d["wall"]), num(d["hottest_c"]), num(d["gpu_power_w"]), num(d["energy_cpu_p_j"]))
                for d in r]
    rows = [x for x in rows if x[0] is not None]
    rows.sort()
    skip = [(ts(a), ts(b)) for a, b in EXCLUDE]
    out, prev = [], None
    for wall, t, g, e in rows:  # CPU-P watts from cumulative joules
        p = None
        if prev is not None and e is not None and prev[1] is not None:
            dt, de = wall - prev[0], e - prev[1]
            if 0 < dt <= GAP_S and de >= 0:
                p = de / dt
        prev = (wall, e)
        if any(a <= wall <= b for a, b in skip):
            continue
        out.append([wall, t, g, p])
    return out


def segments(rows):
    """Unbroken stretches: every row has temp, GPU and CPU-P power, no hole over GAP_S."""
    segs, cur, last = [], [], None
    for r in rows:
        ok = r[1] is not None and r[2] is not None and r[3] is not None
        if not ok or (last is not None and r[0] - last > GAP_S):
            if len(cur) > 1:
                segs.append(cur)
            cur = []
        if ok:
            cur.append(r)
        last = r[0]
    if len(cur) > 1:
        segs.append(cur)
    return segs


def smooth(seg, idx, tau):
    out, s = [], None
    for r in seg:
        s = r[idx] if s is None else s + (r[idx] - s) * (1.0 - math.exp(-1.0 / tau))
        out.append(s)
    return out


def features(seg, taus):
    """Per row: [1, gpu_s(tau1), cpu_s(tau1), gpu_s(tau2), cpu_s(tau2) ...]."""
    cols = []
    for tau in taus:
        cols.append(smooth(seg, 2, tau))
        cols.append(smooth(seg, 3, tau))
    return [[1.0] + [c[i] for c in cols] for i in range(len(seg))]


def lstsq(X, y):
    n = len(X[0])
    S = [[0.0] * (n + 1) for _ in range(n)]
    for x, t in zip(X, y):
        for i in range(n):
            xi = x[i]
            Si = S[i]
            for j in range(n):
                Si[j] += xi * x[j]
            Si[n] += xi * t
    for i in range(n):
        piv = max(range(i, n), key=lambda r: abs(S[r][i]))
        S[i], S[piv] = S[piv], S[i]
        if abs(S[i][i]) < 1e-12:
            return None
        for r in range(n):
            if r != i:
                f = S[r][i] / S[i][i]
                S[r] = [S[r][k] - f * S[i][k] for k in range(n + 1)]
    return [S[i][n] / S[i][i] for i in range(n)]


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))] if xs else float("nan")


def split_segs(segs, cut, early):
    out = []
    for s in segs:
        part = [r for r in s if (r[0] < cut) == early]
        if len(part) > 1:
            out.append(part)
    return out


def warm(segs, tau):
    """Rows after the first 3 tau of each stretch (smoothing settled)."""
    return 3 * tau


def fit_model(segs, taus):
    X, y = [], []
    lead = 3 * max(taus)
    for s in segs:
        F = features(s, taus)
        for r, x in zip(s, F):
            if r[0] - s[0][0] >= lead:
                X.append(x)
                y.append(r[1])
    if len(X) < 500:
        return None, 0
    return lstsq(X, y), len(X)


def settle_errors(segs, taus, coef, hot=None):
    errs = []
    lead = 3 * max(taus)
    for s in segs:
        F = features(s, taus)
        for r, x in zip(s, F):
            if r[0] - s[0][0] >= lead and (hot is None or r[1] >= hot):
                errs.append(abs(sum(c * v for c, v in zip(coef, x)) - r[1]))
    return errs


def predictions(seg, H, taus, coef, W):
    """For each row i: (wall, now, future max over (t, t+H], {predictor: value})."""
    walls = [r[0] for r in seg]
    temps = [r[1] for r in seg]
    F = features(seg, taus) if coef else None
    out = []
    for i, r in enumerate(seg):
        t0 = walls[i]
        if t0 - walls[0] < max(W, 3 * max(taus) if coef else 0):
            continue
        end = bisect.bisect_right(walls, t0 + H)
        if walls[-1] < t0 + H or end <= i + 1:
            continue
        fut = max(temps[i + 1:end])
        k = bisect.bisect_left(walls, t0 - W)
        dtw = t0 - walls[k]
        slope = (temps[i] - temps[k]) / dtw if dtw > 0 else 0.0
        p = {"now": temps[i], "trend": temps[i] + slope * H}
        if coef:
            x = F[i]
            now_model = sum(c * v for c, v in zip(coef, x))
            fut_model = coef[0]
            for k, tau in enumerate(taus):
                for m, raw in ((0, seg[i][2]), (1, seg[i][3])):
                    s = x[1 + 2 * k + m]
                    fut_model += coef[1 + 2 * k + m] * (s + (raw - s) * (1 - math.exp(-H / tau)))
            p["model"] = temps[i] + (fut_model - now_model)
            p["hybrid"] = max(p["trend"], p["model"])
        out.append((t0, temps[i], fut, p))
    return out


def alarm_stats(preds, name, L, H):
    """Per row alarms; real crossings = first row >= L after NEW_EPISODE_S below."""
    if name == "lower2":
        rows = [(t, now, fut, now + 2.0) for t, now, fut, p in preds]
    else:
        rows = [(t, now, fut, p[name]) for t, now, fut, p in preds]
    alarms = [t for t, now, fut, v in rows if now < L and v >= L]
    fa_rows = [t for t, now, fut, v in rows if now < L and v >= L and fut < L]
    fa = [t for k, t in enumerate(fa_rows) if k == 0 or t - fa_rows[k - 1] > 30]
    # crossings: from the present readings of the same rows
    cross, below_since = [], None
    for t, now, fut, v in rows:
        if now < L:
            if below_since is None:
                below_since = t
        else:
            if below_since is not None and t - below_since >= NEW_EPISODE_S:
                cross.append(t)
            below_since = None
    leads = []
    for c in cross:
        k = bisect.bisect_left(alarms, c - 120)
        warned = [a for a in alarms[k:] if a < c]
        leads.append(c - warned[0] if warned and c - warned[-1] <= H + 2 else None)
    hours = (rows[-1][0] - rows[0][0]) / 3600.0 if rows else 0
    return cross, leads, fa, hours


def boot_ci(cross, leads, fa, t0, t1):
    """95% intervals for recall and false alarms per hour, resampling whole hours."""
    nh = int((t1 - t0) // 3600) + 1
    by_h_c = [[0, 0] for _ in range(nh)]
    by_h_f = [0] * nh
    for c, l in zip(cross, leads):
        h = int((c - t0) // 3600)
        by_h_c[h][0] += 1
        by_h_c[h][1] += l is not None
    for f in fa:
        by_h_f[int((f - t0) // 3600)] += 1
    rec, far = [], []
    for _ in range(BOOT):
        pick = [random.randrange(nh) for _ in range(nh)]
        n = sum(by_h_c[h][0] for h in pick)
        w = sum(by_h_c[h][1] for h in pick)
        if n:
            rec.append(w / n)
        far.append(sum(by_h_f[h] for h in pick) / nh)
    return (pct(rec, .025), pct(rec, .975)) if rec else (float("nan"),) * 2, (pct(far, .025), pct(far, .975))


def run_direction(segs, cut, early_fit):
    fit = split_segs(segs, cut, early_fit)
    test = split_segs(segs, cut, not early_fit)
    label = "fit EARLY / test LATE" if early_fit else "fit LATE / test EARLY"
    print("=" * 100)
    print(label)
    print("=" * 100)
    print("\nPART 1  settle model (smart restart): error on test rows, C")
    print("%-12s %8s %8s %8s %8s %8s %9s %9s %8s" % ("taus_s", "a", "R_gpu", "R_cpu", "R_gpu2", "R_cpu2",
                                                   "median", "p90", "hot_med"))
    models = []
    for taus in [[t] for t in TAUS] + [[f, s] for f in (5, 10, 20, 30) for s in SLOW_TAUS]:
        coef, n = fit_model(fit, taus)
        if coef is None:
            continue
        e = settle_errors(test, taus, coef)
        eh = settle_errors(test, taus, coef, hot=85.0)
        if not e:
            continue
        c = coef + [float("nan")] * (5 - len(coef))
        print("%-12s %8.2f %8.3f %8.3f %8.3f %8.3f %9.2f %9.2f %8.2f" % (
            "+".join(map(str, taus)), c[0], c[1], c[2], c[3], c[4], pct(e, .5), pct(e, .9),
            pct(eh, .5) if eh else float("nan")))
        models.append((pct(e, .5), taus, coef))
    models.sort(key=lambda m: m[0])
    _, taus, coef = models[0]
    print("best settle model: taus %s, coefficients %s" % (taus, ["%.3f" % c for c in coef]))

    print("\nPART 2  look-ahead error on test rows, C (all rows / rows already >= 85 C)")
    print("%4s %-14s %10s %9s %12s %10s" % ("H_s", "predictor", "median", "p90", "hot_median", "hot_p90"))
    best_w = {}
    for H in HORIZONS:
        tbl = {}
        for W in TREND_W:
            P = [x for s in test for x in predictions(s, H, taus, coef, W)]
            for name in ("now", "trend", "model", "hybrid"):
                if name in ("now", "model") and W != TREND_W[0]:
                    continue
                key = name if name in ("now", "model") else "%s W=%d" % (name, W)
                err = [abs(p[name] - fut) for _, now, fut, p in P]
                hot = [abs(p[name] - fut) for _, now, fut, p in P if now >= 85.0]
                tbl[key] = (pct(err, .5), pct(err, .9), pct(hot, .5) if hot else float("nan"),
                            pct(hot, .9) if hot else float("nan"))
        for key, v in tbl.items():
            print("%4d %-14s %10.2f %9.2f %12.2f %10.2f" % (H, key, v[0], v[1], v[2], v[3]))
        cands = [k for k in tbl if k.startswith("trend")]
        best_w[H] = int(min(cands, key=lambda k: tbl[k][2]).split("=")[1])

    print("\nPART 3  alarms 'will reach L within H s' on test data")
    print("%4s %4s %-8s %6s %7s %15s %8s %16s %10s" % ("L_C", "H_s", "pred", "cross", "recall",
                                                       "recall_95%", "FA/h", "FA/h_95%", "lead_med_s"))
    for L in LEVELS:
        for H in HORIZONS:
            P = [x for s in test for x in predictions(s, H, taus, coef, best_w[H])]
            P.sort(key=lambda x: x[0])
            if not P:
                continue
            for name in ("lower2", "trend", "model", "hybrid"):
                cross, leads, fa, hours = alarm_stats(P, name, L, H)
                got = [l for l in leads if l is not None]
                rc = len(got) / len(cross) if cross else float("nan")
                rci, fci = boot_ci(cross, leads, fa, P[0][0], P[-1][0])
                print("%4.0f %4d %-8s %6d %7.2f %7.2f-%-7.2f %8.2f %7.2f-%-8.2f %10s" % (
                    L, H, name, len(cross), rc, rci[0], rci[1], len(fa) / hours if hours else float("nan"),
                    fci[0], fci[1], "%.0f" % pct(got, .5) if got else "-"))
    print("(trend window W per horizon: %s s, chosen on hot-row error)" % best_w)


def main():
    if len(sys.argv) != 2 or not os.path.isfile(sys.argv[1]):
        sys.exit("usage: python3 fit_heat_formula.py <samples csv>  (file not found)")
    rows = load(sys.argv[1])
    segs = segments(rows)
    first, end = rows[0][0], rows[-1][0]
    cut = first + (end - first) * 2 / 3
    fmt = lambda w: datetime.datetime.fromtimestamp(w).strftime("%Y-%m-%d %H:%M")
    print("trace: %s" % sys.argv[1])
    print("rows kept: %d, %s to %s (machine local time); split at %s" % (len(rows), fmt(first), fmt(end), fmt(cut)))
    print("unbroken stretches: %d, covering %.1f h; left out %s" % (
        len(segs), sum(s[-1][0] - s[0][0] for s in segs) / 3600.0, EXCLUDE))
    hot = sum(1 for r in rows if r[1] is not None and r[1] >= 92.0)
    print("rows >= 92 C: %d; real crossings are counted per test half below" % hot)
    run_direction(segs, cut, True)
    run_direction(segs, cut, False)
    print("\nRead: PART 2 a predictor helps only if it beats 'now' on hot rows. PART 3 compares each")
    print("predictor with simply stopping 2 C earlier (lower2): it must warn as often, as early, with")
    print("fewer false alarm events per hour (alarms within 30 s of each other count as one event).")


if __name__ == "__main__":
    main()
