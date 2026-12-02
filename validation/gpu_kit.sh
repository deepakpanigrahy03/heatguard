#!/usr/bin/env bash
# GPU tests for heatguard on a GB10 machine with a model server running.
#   1 probe      platform recognised, 7 zones, aliases agree, protection allowed (provisional opt-in)
#   2 baseline   loaded-idle floor and idle power (server loaded, no requests)
#   3 stop delay does the server stop when its client is killed; time to verified idle
#   4 full cycle real thermal stops at a test level (floor + MARGIN_C), verified idle, automatic restarts;
#                ends after STOPS_WANTED stops, a pause or CYCLE_S seconds; then a per-stop analysis
# Settings (environment): URL, METRICS, POWER_SOURCE, SETTLE_S, MARGIN_C, LOAD_S, STREAMS, MAX_TOKENS,
#                         CYCLE_S, STOPS_WANTED
# The model server must be up and idle for at least 5 minutes before step 2.
# Usage (from a clone, venv active):
#   bash validation/gpu_kit.sh                              # vLLM on port 8000, power from NVML/nvidia-smi
#   URL=http://localhost:30000 METRICS=sglang:num_running_reqs bash validation/gpu_kit.sh
#   POWER_SOURCE=hwmon:spbm:gpu bash validation/gpu_kit.sh   # GN100 with spark_hwmon: its GPU power rail
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT" || exit 2
export PYTHONPATH="$ROOT/python:$ROOT/packages/heatguard-gb10/python"
URL="${URL:-http://localhost:8000}"
METRICS="${METRICS:-vllm:num_requests_running,vllm:num_requests_waiting}"
POWER_SOURCE="${POWER_SOURCE:-gpu}"
SETTLE_S="${SETTLE_S:-0}"   # 0: you already waited 5 minutes with the server loaded and idle
MARGIN_C="${MARGIN_C:-8}"        # test stop level = floor + MARGIN_C (a safe test level, far below the real one)
LOAD_S="${LOAD_S:-300}"          # each load run; a real batch resumes, this test load starts again after each stop
STREAMS="${STREAMS:-8}"          # parallel requests (the server may cap them, e.g. --max-num-seqs)
MAX_TOKENS="${MAX_TOKENS:-1024}"
CYCLE_S="${CYCLE_S:-1200}"       # time limit for the full-cycle check
STOPS_WANTED="${STOPS_WANTED:-3}"  # end after this many stops (and as the escalation limit)
OUT=/tmp/heatguard-gpu-kit; rm -rf "$OUT"; mkdir -p "$OUT"
PROFILE="$ROOT/packages/heatguard-gb10/python/heatguard_gb10/gb10.json"
THERMAL_ROOT="${THERMAL_ROOT:-/sys/class/thermal}"; HWMON_ROOT="${HWMON_ROOT:-/sys/class/hwmon}"  # test hooks
S=(--set "profile_path=\"$PROFILE\"" --set allow_provisional=true --set "idle_power_source=\"$POWER_SOURCE\""
   --set "state_dir=\"$OUT/state\"" --set "run_dir=\"$OUT/run\"" --set "lock_path=\"$OUT/heatguard.lock\""
   --set "thermal_root=\"$THERMAL_ROOT\"" --set "hwmon_root=\"$HWMON_ROOT\"")
say() { echo "[gpu-kit $(date +%H:%M:%S)] $*"; }
why() { grep -E "ERROR|Traceback|Error" "$1" | tail -3 | tr '\n' ' '; }  # the real reason a step failed
RESULTS=()
result() { RESULTS+=("$1 $2"); say "RESULT $1: $2"; }
jget() { python3 -c "import json,sys; d=json.load(open('$1')); print(eval('d'+sys.argv[1]))" "$2"; }

say "server $URL; power source $POWER_SOURCE; output $OUT"
curl -s -m 5 "$URL/v1/models" > /dev/null || { say "no model server answers at $URL"; exit 2; }

# 1 probe
python -m heatguard probe "${S[@]}" > "$OUT/probe.json" 2> "$OUT/probe.log"
if [ "$(jget "$OUT/probe.json" "['platform']")" = "gb10" ] && [ "$(jget "$OUT/probe.json" "['protection_refusal']")" = "None" ] \
   && [ "$(jget "$OUT/probe.json" "['alias_disagreements']")" = "[]" ]; then
  result probe "PASS (hottest $(jget "$OUT/probe.json" "['hottest']['sensor']") $(jget "$OUT/probe.json" "['hottest']['temp_c']") C; GPU $(jget "$OUT/probe.json" "['gpu']['power_w']") W via $(jget "$OUT/probe.json" "['gpu']['source']"))"
else result probe "FAIL (see $OUT/probe.json)"; fi

# 2 baseline
say "measuring the loaded-idle floor (2-minute flat window) ..."
python -m heatguard baseline "${S[@]}" --set floor_settle_s=$SETTLE_S > "$OUT/baseline.json" 2> "$OUT/baseline.log"
BCODE=$?
if [ $BCODE -ne 0 ] && [ ! -s "$OUT/baseline.json" ]; then
  result baseline "FAIL (baseline did not run, exit $BCODE: $(why "$OUT/baseline.log"))"; FLOOR=""
elif [ "$(jget "$OUT/baseline.json" "['outcome']")" = "ok" ]; then
  FLOOR=$(jget "$OUT/baseline.json" "['floor_c']"); IDLEW=$(jget "$OUT/baseline.json" "['idle_power_w']")
  result baseline "PASS (floor $FLOOR C on $(jget "$OUT/baseline.json" "['sensor']"), idle power $IDLEW W, slope $(jget "$OUT/baseline.json" "['slope_c_per_min']") C/min)"
else result baseline "FAIL (not flat; see $OUT/baseline.log)"; FLOOR=""; fi

# 3 stop delay
if [ -n "$FLOOR" ] && [ "$IDLEW" != "None" ]; then
  python3 validation/stop_delay.py --url "$URL" --idle-power-w "$IDLEW" --power-source "$POWER_SOURCE" --hwmon-root "$HWMON_ROOT" \
     --metrics "$METRICS" > "$OUT/stop_delay.json" 2> "$OUT/stop_delay.log"
  if [ "$(python3 -c "import json; print(json.load(open('$OUT/stop_delay.json'))['stopped'])" 2>"$OUT/stop_delay.read.log")" = "True" ]; then
    result stop_delay "PASS (server stopped after client kill; verified idle after $(jget "$OUT/stop_delay.json" "['stop_delay_s']") s)"
  else result stop_delay "FAIL (GPU not idle within 180 s after the client was killed: $(why "$OUT/stop_delay.log") see $OUT/stop_delay.json)"; fi
else result stop_delay "SKIPPED (no baseline)"; fi

# 4 full cycle at a test stop level: judged by its events, within a time limit
if [ -n "$FLOOR" ]; then
  STOP=$(python3 -c "print(round($FLOOR + $MARGIN_C, 1))"); CAP=$(python3 -c "print(round($FLOOR + $MARGIN_C / 2, 1))")
  FMAX=$CAP; RES=$(python3 -c "print(round($FLOOR + $MARGIN_C / 2 - 1, 1))")
  say "full cycle: test stop level $STOP C (floor $FLOOR C + $MARGIN_C), load $LOAD_S s x $STREAMS streams, limit $CYCLE_S s"
  python -m heatguard run "${S[@]}" --set stop_c=$STOP --set start_cap_c=$CAP --set floor_max_c=$FMAX \
     --set resume_max_c=$RES --set floor_margin_c=1 --set floor_settle_s=$SETTLE_S --set escalation_stops=$STOPS_WANTED \
     --set "engine_check_url=\"$URL/metrics\"" --set "engine_check_metrics=$(python3 -c "import json; print(json.dumps('$METRICS'.split(',')))")" \
     --set log_every_s=15 -- python3 validation/load_client.py --url "$URL" --seconds "$LOAD_S" --streams "$STREAMS" \
     --max-tokens "$MAX_TOKENS" > "$OUT/cycle.log" 2>&1 &
  HG=$!
  EV="$OUT/state/events.jsonl"; END=$(( $(date +%s) + CYCLE_S )); NOTE="time limit"; NEXT_SAY=0
  say "full cycle ends by $(date -d @$END +%H:%M:%S) at the latest (sooner after $STOPS_WANTED stops or a pause); progress every 30 s"
  count() {  # number of event lines matching $1 (and $2); 0 when none or no file yet
    [ -f "$EV" ] || { echo 0; return; }
    grep "$1" "$EV" | grep -c "${2:-.}"; true
  }
  while kill -0 $HG 2>/dev/null; do
    sleep 5
    STOPS=$(count '"stop_rule"\|"rate_rule"'); VERIFIED=$(count '"idle_result"' '"verified": true')
    RESTARTS=$(count '"transition"' '"reason": "restart"')
    STATE=$(python3 -c "import json; print(json.load(open('$OUT/state/state.json'))['state'])" 2>/dev/null)
    NOW=$(date +%s)
    if [ "$NOW" -ge "$NEXT_SAY" ]; then  # a progress line, so a long run never looks stuck
      HOT=$(python3 - "$OUT/state" <<'PY' 2>/dev/null
import csv, glob, os, sys
files = sorted(glob.glob(os.path.join(sys.argv[1], "samples_*.csv")), key=os.path.getmtime)
rows = list(csv.DictReader(open(files[-1]))) if files else []
print("%s (%s)" % (rows[-1]["hottest_c"], rows[-1]["hottest_sensor"]) if rows else "-")
PY
)
      say "progress: state ${STATE:-starting}, hottest ${HOT:--} C, stops $STOPS/$STOPS_WANTED, verified idle $VERIFIED, restarts $RESTARTS, $(( (END - NOW) / 60 )) min left at most"
      NEXT_SAY=$(( NOW + 30 ))
    fi
    if [ "$STATE" = "PAUSED_ALERT" ]; then
      NOTE="paused: $(python3 -c "import json; print(json.load(open('$OUT/state/state.json'))['pause_reason'])")"; break
    fi
    if [ "$STOPS" -ge 1 ] && [ "$VERIFIED" -ge 1 ] && [ "$RESTARTS" -ge 1 ] && [ "$STOPS" -ge "$STOPS_WANTED" ]; then
      NOTE="enough cycles"; break
    fi
    [ "$(date +%s)" -ge "$END" ] && break
  done
  if kill -0 $HG 2>/dev/null; then
    python -m heatguard cancel "${S[@]}" > /dev/null 2>&1; wait $HG
  else wait $HG; NOTE="watchdog ended (exit $?)"; fi
  STOPS=$(count '"stop_rule"\|"rate_rule"'); VERIFIED=$(count '"idle_result"' '"verified": true')
  RESTARTS=$(count '"transition"' '"reason": "restart"')
  if [ "$STOPS" -ge 1 ] && [ "$VERIFIED" -ge 1 ] && [ "$RESTARTS" -ge 1 ]; then
    result cycle "PASS ($STOPS stops, $VERIFIED verified idle, $RESTARTS restarts; ended: $NOTE)"
  elif [ "$STOPS" -eq 0 ]; then
    result cycle "FAIL (no stop: the load never reached $STOP C; try MARGIN_C=4 or more STREAMS; ended: $NOTE)"
  else result cycle "FAIL ($STOPS stops, $VERIFIED verified, $RESTARTS restarts; ended: $NOTE; $(why "$OUT/cycle.log"))"; fi
  python3 validation/analyse_stops.py "$OUT/state" --csv "$OUT/stops.csv" > "$OUT/stops.txt" 2>&1
  sed 's/^/    /' "$OUT/stops.txt"
else result cycle "SKIPPED (no baseline)"; fi

echo; say "SUMMARY"; for r in "${RESULTS[@]}"; do echo "  $r"; done
echo "  files: $OUT (probe.json, baseline.json, stop_delay.json, cycle.log, state/events.jsonl, state/samples_*.csv)"
