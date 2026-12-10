#!/usr/bin/env bash
# Test-matrix check: every heatguard feature that can be tested without a model server,
# on this machine, in about 5 minutes. Prints one RESULTS block to paste into
# docs/TEST_MATRIX.md (or an issue).
#
# Safe beside running work: every test uses its own folders under /tmp/heatguard-matrix
# and its own lock, guards only "sleep" or "sh" commands it starts itself, and never
# signals anything else. The real-sensor runs stop only their own sleep.
#
# Usage (from a clone, with heatguard and this machine's platform package installed):
#   bash validation/matrix_check.sh
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 2
D=/tmp/heatguard-matrix
rm -rf "$D"; mkdir -p "$D"
PY=python3
command -v python >/dev/null 2>&1 && PY=python
HG="$PY -m heatguard"
RESULTS=""
say()    { echo "[matrix $(date +%H:%M:%S)] $*"; }
result() { RESULTS="$RESULTS
  $1 $2"; say "RESULT $1: $2"; }
jget()   { $PY -c "import json,sys; d=json.load(open(sys.argv[1])); print(eval(sys.argv[2], {}, {'d': d}))" "$1" "$2" 2>/dev/null; }

say "machine: $(hostname), $(uname -sm), $($PY --version 2>&1), heatguard $($PY -c 'import heatguard; print(heatguard.__version__)')"

# ---- M1 unit tests -------------------------------------------------------------------
say "M1 unit tests (python -m pytest)"
$PY -m pytest -q >"$D/pytest.txt" 2>&1
line=$(grep -E "passed|failed" "$D/pytest.txt" | tail -1)
if grep -q " failed" "$D/pytest.txt"; then result M1 "FAIL $line"; else result M1 "PASS $line"; fi

# ---- M2 crash tests ------------------------------------------------------------------
say "M2 crash tests (validation/acceptance.sh, about 2 minutes)"
bash validation/acceptance.sh >"$D/acceptance.txt" 2>&1
n=$(grep -c "RESULT .*PASS" "$D/acceptance.txt")
f=$(grep "RESULT" "$D/acceptance.txt" | grep -v PASS | sed 's/.*RESULT //' | tr '\n' ';')
if [ "$n" -ge 6 ]; then result M2 "PASS $n of 6 (a, a2, b, c, d, e)"; else result M2 "FAIL $n of 6 passed; $f"; fi

# ---- M3 to M9: reading commands ------------------------------------------------------
$HG show --plain >"$D/show.txt" 2>&1 && result M3 "PASS show: $(wc -l <"$D/show.txt" | tr -d ' ') lines" || result M3 "FAIL show (see $D/show.txt)"
$HG probe >"$D/probe.json" 2>"$D/probe.err" && result M4 "PASS probe: platform $(jget "$D/probe.json" "d.get('platform')")" \
    || result M4 "FAIL probe (see $D/probe.err)"
if $HG levels >"$D/levels.json" 2>"$D/levels.err"; then
    result M5 "PASS levels: $(jget "$D/levels.json" "'%s stop %s held %s readings, warn %s, ceiling %s, start cap %s' % (d['platform'], d['stop_c'], d['stop_hits'], d['warn_c'], d['hard_ceiling_c'], d['start_cap_c'])")"
else result M5 "FAIL levels (see $D/levels.err)"; fi
PLATFORM=$(jget "$D/probe.json" "d.get('platform')")
nosensors() { [ "$PLATFORM" = "generic" ] || [ "$PLATFORM" = "None" ]; }
if nosensors; then
    result M6 "SKIP api.hottest_now: this machine has no temperature sensors heatguard knows"
    result M7 "SKIP wait-cool: no temperature sensors"
else
now=$($PY -c "from heatguard import api; n=api.hottest_now(); print('%s C (%s)' % (n['hottest_c'], n['sensor']) if n['hottest_c'] is not None else 'NONE')" 2>"$D/now.err")
[ "$now" != "NONE" ] && [ -n "$now" ] && result M6 "PASS api.hottest_now: $now" || result M6 "FAIL api.hottest_now: no reading (see $D/now.err)"
$HG wait-cool --max-c 120 --hold-s 2 --timeout 30 >"$D/waitcool.json" 2>"$D/waitcool.err"; rc=$?
[ $rc -eq 0 ] && result M7 "PASS wait-cool: exit 0 after $(jget "$D/waitcool.json" "d['waited_s']") s" || result M7 "FAIL wait-cool exit $rc"
fi
$HG estimate --gpu-w 40 --cpu-w 12 >"$D/estimate.json" 2>/dev/null; rc=$?
if [ $rc -eq 2 ]; then result M8 "PASS estimate: no fitted formula on this platform (exit 2, by design)"
elif [ $rc -le 1 ]; then result M8 "PASS estimate: settles at $(jget "$D/estimate.json" "d['settled_c']") C, safe $(jget "$D/estimate.json" "d['safe']") (exit $rc)"
else result M8 "FAIL estimate exit $rc"; fi
$HG mem-check --weights-gb 1000 >"$D/memcheck.json" 2>/dev/null; rc=$?
if [ $rc -eq 1 ]; then result M9 "PASS mem-check: 1000 GB refused ($(jget "$D/memcheck.json" "d['reason']"))"
elif [ $rc -eq 2 ]; then result M9 "PASS mem-check: no memory limits set on this platform (exit 2, by design)"
else result M9 "FAIL mem-check exit $rc"; fi

# ---- M10 record and report ------------------------------------------------------------
say "M10 record 15 s"
$HG record --duration 15 --out "$D/record" >"$D/record.log" 2>&1
rep=$(ls "$D"/record/report_*.txt 2>/dev/null | head -1)
if [ -n "$rep" ]; then
    rows=$(grep -c . "$(ls "$D"/record/samples_*.csv | head -1)")
    cannot=$(grep "cannot read" "$rep" | sed 's/.*cannot read: *//' | cut -d: -f1 | tr '\n' ',' | sed 's/,$//')
    slow=$(grep "GPU slowed" "$rep" | sed 's/.*seconds //')
    result M10 "PASS record: $rows rows, report written; GPU slowdown seconds: $slow; cannot read: ${cannot:-nothing}"
else result M10 "FAIL record: no report (see $D/record.log)"; fi

# ---- M11 check-traces on a made-up trace with a 96 C spike ----------------------------
$PY - "$D/trace" <<'EOF'
import csv, os, sys
os.makedirs(sys.argv[1], exist_ok=True)
with open(os.path.join(sys.argv[1], "samples_check_check.csv"), "w", newline="") as f:
    w = csv.writer(f); w.writerow(["wall", "hottest_c", "state"])
    temps = [80] * 30 + [84.5, 92.6, 95.6, 96.6, 89.5] + [80] * 30
    for i, t in enumerate(temps):
        w.writerow([1765000000 + i, t, "RUNNING"])
EOF
$HG check-traces "$D/trace" --stop-c 92 --hits 4 --ceiling 95 >"$D/traces.txt" 2>&1
grep -q "ceiling" "$D/traces.txt" && result M11 "PASS check-traces: the 96.6 C spike is stopped by the ceiling" \
    || result M11 "FAIL check-traces (see $D/traces.txt)"

# ---- M12, M13 real sensors, return mode -----------------------------------------------
if nosensors; then
    result M12 "SKIP guarded run on real sensors: no temperature sensors (protection refuses, by design)"
    result M13 "SKIP live.json on real sensors: no temperature sensors"
else
real=(--set allow_provisional=true --set 'after_heat_stop="return"' --set start_gate=false
      --set "state_dir=\"$D/real/state\"" --set "run_dir=\"$D/real/run\"" --set "lock_path=\"$D/real/lock\"")
$HG run "${real[@]}" -- sh -c 'echo matrix-check-output; exit 3' >"$D/real_fail.log" 2>&1; rc=$?
ended=$(jget "$D/real/state/run_result.json" "d['ended_by']")
if [ $rc -eq 3 ] && [ "$ended" = "workload_failed" ] && grep -q matrix-check-output "$D/real/state/workload_output.log" 2>/dev/null; then
    result M12 "PASS a command's own failure: exit 3, ended_by workload_failed, output saved"
else result M12 "FAIL exit $rc, ended_by $ended (see $D/real_fail.log)"; fi
rm -rf "$D/real"
( for i in $(seq 1 16); do [ -f "$D/real/run/live.json" ] && cp "$D/real/run/live.json" "$D/live_seen.json" && break; sleep 0.5; done ) &
$HG run "${real[@]}" -- sleep 8 >"$D/real_ok.log" 2>&1; rc=$?
wait
rep=$(ls "$D"/real/state/report_*.txt 2>/dev/null | head -1)
if [ $rc -eq 0 ] && [ -f "$D/live_seen.json" ] && [ -n "$rep" ]; then
    result M13 "PASS guarded run on real sensors: exit 0, live.json seen (hottest $(jget "$D/live_seen.json" "d['hottest_c']") C), report written"
else result M13 "FAIL exit $rc, live.json $( [ -f "$D/live_seen.json" ] && echo seen || echo missing ), report ${rep:-missing} (see $D/real_ok.log)"; fi
fi

# ---- M14 to M18 every stop path, with a temperature file -------------------------------
F="$D/file"; mkdir -p "$F"
settings() {  # settings NAME extra-json
    $PY - "$F" "$1" "$2" <<'EOF'
import json, sys
f, name, extra = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
s = {"sensor_source": "heatguard.sensors:FileSensorSource",
     "sensor_source_options": {"path": f + "/temp_c", "sensor": "test_file"},
     "sensor_loss_s": 3.0, "state_dir": f + "/" + name + "/state", "run_dir": f + "/" + name + "/run",
     "lock_path": f + "/" + name + "/lock", "start_max_c": 53.0, "start_hold_s": 3.0, "stop_c": 92.0,
     "stop_hits": 4, "hard_ceiling_c": 95.0, "resume_max_c": 70.0, "resume_hold_s": 3.0,
     "escalation_stops": 3, "escalation_window_s": 3600.0, "restart_ceiling": 200,
     "idle_placeholder_wait_s": 2.0, "stop_grace_s": 5.0, "log_every_s": 5.0, "idle_verifier": "placeholder",
     "test_mode": True, "after_heat_stop": "return", "start_gate": False}
s.update(extra)
json.dump(s, open(f + "/" + name + ".json", "w"))
EOF
}
stop_path() {  # stop_path ID NAME WANT_CODE WANT_ENDED extra-json action
    settings "$2" "$5"
    echo 45 >"$F/temp_c"
    $HG run --settings "$F/$2.json" -- sleep 60 >"$F/$2.log" 2>&1 &
    pid=$!
    sleep 4
    eval "$6"
    for i in $(seq 1 60); do kill -0 $pid 2>/dev/null || break; sleep 1; done
    wait $pid; rc=$?
    ended=$(jget "$F/$2/state/run_result.json" "d['ended_by']")
    if [ $rc -eq "$3" ] && [ "$ended" = "$4" ]; then result "$1" "PASS $2: exit $rc, ended_by $ended"
    else result "$1" "FAIL $2: exit $rc (want $3), ended_by $ended (want $4); see $F/$2.log"; fi
}
say "M14-M17 every stop path (about 1 minute)"
stop_path M14 ceiling 81 hard_ceiling '{}' 'echo 96 >"$F/temp_c"'
stop_path M15 heat_hold 77 heat_stop '{}' 'echo 93 >"$F/temp_c"'
stop_path M16 sensor_loss 78 sensor_loss '{}' 'rm -f "$F/temp_c"'
stop_path M17 memory_low 80 memory_low '{"memory_floor_gb": 100000.0}' 'true'

say "M18 faster readings near the stop level"
settings fast '{}'
echo 86 >"$F/temp_c"
$HG run --settings "$F/fast.json" -- sleep 6 >"$F/fast.log" 2>&1
gap=$($PY - "$F/fast/state" <<'EOF'
import csv, glob, sys
rows = [float(r["wall"]) for p in glob.glob(sys.argv[1] + "/samples_*.csv") for r in csv.DictReader(open(p))]
gaps = sorted(b - a for a, b in zip(rows, rows[1:]))
print("%.2f" % gaps[len(gaps) // 2] if gaps else "none")
EOF
)
case "$gap" in 0.[0-4]*) result M18 "PASS readings every $gap s at 86 C (stop 92)";; *) result M18 "FAIL median reading gap $gap s at 86 C";; esac

echo
echo "RESULTS $(hostname) $(uname -sm) heatguard $($PY -c 'import heatguard; print(heatguard.__version__)') $(date +%Y-%m-%d)$RESULTS"
echo "details: $D"
