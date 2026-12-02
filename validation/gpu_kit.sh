#!/usr/bin/env bash
# GPU tests for heatguard 0.2.0 on a GB10 machine with a model server running.
#   1 probe      platform recognised, 7 zones, aliases agree, protection allowed (provisional opt-in)
#   2 baseline   loaded-idle floor and idle power (server loaded, no requests)
#   3 stop delay does the server stop when its client is killed; time to verified idle
#   4 full cycle real thermal stop at a test level (floor + 8 C), verified idle, automatic restart, DONE
# The model server must be up and idle for at least 5 minutes before step 2.
# Usage (from a clone, venv active):
#   bash validation/gpu_kit.sh                              # vLLM on port 8000, power from NVML/nvidia-smi
#   URL=http://localhost:30000 METRICS=sglang:num_running_reqs bash validation/gpu_kit.sh
#   POWER_SOURCE=hwmon:spbm:<label> bash validation/gpu_kit.sh   # GN100: an SPBM power rail
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"; cd "$ROOT" || exit 2
export PYTHONPATH="$ROOT/python:$ROOT/packages/heatguard-gb10/python"
URL="${URL:-http://localhost:8000}"
METRICS="${METRICS:-vllm:num_requests_running,vllm:num_requests_waiting}"
POWER_SOURCE="${POWER_SOURCE:-gpu}"
SETTLE_S="${SETTLE_S:-0}"   # 0: you already waited 5 minutes with the server loaded and idle
OUT=/tmp/heatguard-gpu-kit; rm -rf "$OUT"; mkdir -p "$OUT"
PROFILE="$ROOT/packages/heatguard-gb10/python/heatguard_gb10/gb10.json"
S=(--set "profile_path=\"$PROFILE\"" --set allow_provisional=true --set "idle_power_source=\"$POWER_SOURCE\""
   --set "state_dir=\"$OUT/state\"" --set "run_dir=\"$OUT/run\"" --set "lock_path=\"$OUT/heatguard.lock\"")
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
  python3 validation/stop_delay.py --url "$URL" --idle-power-w "$IDLEW" --power-source "$POWER_SOURCE" \
     --metrics "$METRICS" > "$OUT/stop_delay.json" 2> "$OUT/stop_delay.log"
  if [ "$(python3 -c "import json; print(json.load(open('$OUT/stop_delay.json'))['stopped'])" 2>/dev/null)" = "True" ]; then
    result stop_delay "PASS (server stopped after client kill; verified idle after $(jget "$OUT/stop_delay.json" "['stop_delay_s']") s)"
  else result stop_delay "FAIL (GPU not idle within 180 s after the client was killed: $(why "$OUT/stop_delay.log") see $OUT/stop_delay.json)"; fi
else result stop_delay "SKIPPED (no baseline)"; fi

# 4 full cycle at a test stop level
if [ -n "$FLOOR" ]; then
  STOP=$(python3 -c "print(round($FLOOR + 8, 1))"); CAP=$(python3 -c "print(round($FLOOR + 4, 1))")
  FMAX=$(python3 -c "print(round($FLOOR + 3, 1))"); RES=$(python3 -c "print(round($FLOOR + 3, 1))")
  say "full cycle: test stop level $STOP C (floor $FLOOR C + 8), load 300 s"
  python -m heatguard run "${S[@]}" --set stop_c=$STOP --set start_cap_c=$CAP --set floor_max_c=$FMAX \
     --set resume_max_c=$RES --set floor_margin_c=2 --set floor_settle_s=$SETTLE_S --set escalation_stops=10 \
     --set "engine_check_url=\"$URL/metrics\"" --set "engine_check_metrics=$(python3 -c "import json; print(json.dumps('$METRICS'.split(',')))")" \
     --set log_every_s=15 -- python3 validation/load_client.py --url "$URL" --seconds 300 > "$OUT/cycle.log" 2>&1
  CODE=$?
  EV="$OUT/state/events.jsonl"
  [ -f "$EV" ] || : > "$EV"
  STOPS=$(grep -c '"stop_rule"' "$EV"); VERIFIED=$(grep '"idle_result"' "$EV" | grep -c '"verified": true')
  RESTARTS=$(grep '"transition"' "$EV" | grep -c '"reason": "restart"')
  if [ $CODE -eq 0 ] && [ "$STOPS" -ge 1 ] && [ "$VERIFIED" -ge 1 ] && [ "$RESTARTS" -ge 1 ]; then
    result cycle "PASS ($STOPS stops, $VERIFIED verified idle, $RESTARTS restarts, ended DONE; deciding sensor: $(grep '"stop_rule"' "$EV" | head -1 | python3 -c "import json,sys; e=json.loads(sys.stdin.read()); print(e['sensor'], e['value_c'])"))"
  else result cycle "FAIL (exit $CODE, $STOPS stops, $VERIFIED verified, $RESTARTS restarts: $(why "$OUT/cycle.log") see $OUT/cycle.log)"; fi
else result cycle "SKIPPED (no baseline)"; fi

echo; say "SUMMARY"; for r in "${RESULTS[@]}"; do echo "  $r"; done
echo "  files: $OUT (probe.json, baseline.json, stop_delay.json, cycle.log, state/events.jsonl, state/samples_*.csv)"
