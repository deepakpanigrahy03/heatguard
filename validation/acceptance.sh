#!/usr/bin/env bash
# Box acceptance for the heatguard watchdog core. No GPU: the workload is
# "sleep 600" plus a child, and the sensor is a text file.
#   (a)  kill -9 the watchdog: the workload does not continue unmonitored
#   (a2) kill -9 the watchdog and its keeper together: the restarted watchdog
#        finds the surviving workload and stops it
#   (b)  a second watchdog is refused
#   (c)  restarting the watchdog runs recovery and ends in PAUSED_ALERT, no resume
#   (d)  sensor unreadable: workload stopped; stays paused after the sensor returns
#   (e)  hung watchdog (SIGSTOP): the keeper stops the workload
# Usage: bash validation/acceptance.sh     (from a clone; uses the active Python)
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 2
PKG="$ROOT"
export PYTHONPATH="$PKG/python"
D=/tmp/heatguard-acceptance
HG=(python -m heatguard)
S=(--settings "$PKG/examples/acceptance.json")
RESULTS=()
W=""

say()    { echo "[acceptance $(date +%H:%M:%S)] $*"; }
result() { RESULTS+=("$1 $2"); say "RESULT $1: $2"; }
field()  { python - "$1" <<'EOF'
import json, sys
try:
    d = json.load(open("/tmp/heatguard-acceptance/state/state.json"))
except Exception:
    d = {}
v = d
for k in sys.argv[1].split("."):
    v = (v or {}).get(k) if isinstance(v, dict) else None
print(v)
EOF
}
# Live workload processes for the last recorded workload (group members + scope cgroup, zombies excluded).
work_left() { python - <<'EOF'
import json, sys
from heatguard.workload import group_members, cgroup_procs
w = json.load(open("/tmp/heatguard-acceptance/lastwork.json"))
procs = set(group_members(w["leader_pid"], w["leader_start"]))
procs.update(cgroup_procs(w["cgroup"]) or [] if w.get("cgroup") else [])
print(len(procs))
EOF
}
remember_work() { python -c "import json; w=json.load(open('$D/state/state.json'))['workload']; json.dump(w, open('$D/lastwork.json','w'))"; }
starts()  { grep -c '"workload_started"' "$D/state/keeper_events.jsonl" 2>/dev/null || echo 0; }
start_wd() {
  "${HG[@]}" run "${S[@]}" -- sh -c 'sleep 600 & sleep 600; wait' >> "$D/watchdog.log" 2>&1 &
  W=$!
  say "watchdog started, pid $W"
}
wait_state() {  # wait_state STATE SECONDS
  local i
  for ((i = 0; i < $2; i++)); do
    [ "$(field state)" = "$1" ] && return 0
    sleep 1
  done
  say "timeout waiting for $1 (now $(field state))"
  return 1
}
wait_gone() {  # wait_gone SECONDS
  local i
  for ((i = 0; i < $1; i++)); do
    [ "$(work_left)" = "0" ] && return 0
    sleep 1
  done
  return 1
}
resume_to_running() {
  echo 45 > "$D/temp_c"
  "${HG[@]}" resume "${S[@]}" > /dev/null 2>&1
  wait_state RUNNING 30 && remember_work
}

say "repository $ROOT; logs in $D"
pkill -f "heatguard run --settings $PKG/examples/acceptance.json" 2>/dev/null
rm -rf "$D"; mkdir -p "$D"
echo 45 > "$D/temp_c"

start_wd
if wait_state RUNNING 30; then remember_work; else result setup FAIL; fi
say "supervision: $(field supervision); scope: $(field workload.scope)"

# (b) second instance
if "${HG[@]}" run "${S[@]}" -- sleep 1 2>&1 | grep -q "another watchdog is running"; then
  result b PASS; else result b FAIL; fi

# (a) kill -9 the watchdog
kill -9 "$W"; wait "$W" 2>/dev/null
if wait_gone 15; then result a PASS; else result a "FAIL ($(work_left) processes left)"; fi

# (c) restart: recovery, PAUSED_ALERT, no automatic resume
before=$(starts)
start_wd
if wait_state PAUSED_ALERT 30 && grep -q '"recovery_started"' "$D/state/events.jsonl"; then
  sleep 20
  if [ "$(field state)" = "PAUSED_ALERT" ] && [ "$(starts)" = "$before" ]; then
    result c "PASS (pause reason $(field pause_reason))"; else result c "FAIL (resumed by itself)"; fi
else result c FAIL; fi

# (a2) kill -9 watchdog and keeper together; restart must find and stop the survivor
if resume_to_running; then
  keeper=$(field workload.leader_pid)
  kill -9 "$W" "$keeper"; wait "$W" 2>/dev/null
  sleep 2
  left=$(work_left)
  say "(a2) survivors after killing both: $left"
  start_wd
  if wait_state PAUSED_ALERT 40 && wait_gone 15 && grep -q '"survivor_found"' "$D/state/events.jsonl"; then
    result a2 "PASS ($left survivors found and stopped)"; else result a2 "FAIL ($(work_left) left)"; fi
else result a2 "FAIL (could not resume)"; fi

# (d) sensor loss, then sensor restored
if resume_to_running; then
  rm -f "$D/temp_c"
  if wait_state PAUSED_ALERT 30 && wait_gone 15; then
    before=$(starts)
    echo 40 > "$D/temp_c"
    sleep 30
    if [ "$(field state)" = "PAUSED_ALERT" ] && [ "$(starts)" = "$before" ]; then
      result d "PASS (pause reason $(field pause_reason))"; else result d "FAIL (resumed after restore)"; fi
  else result d "FAIL (not stopped)"; fi
else result d "FAIL (could not resume)"; fi

# (e) hung watchdog
if resume_to_running; then
  kill -STOP "$W"
  if wait_gone 25; then result e PASS; else result e "FAIL ($(work_left) left)"; fi
  kill -CONT "$W"
  wait_state PAUSED_ALERT 30 > /dev/null
else result e "FAIL (could not resume)"; fi

# clean up
"${HG[@]}" cancel "${S[@]}" > /dev/null 2>&1
wait_state CANCELLED 30 > /dev/null
wait "$W" 2>/dev/null
systemctl --user stop 'heatguard-*.scope' 2>/dev/null

echo
say "SUMMARY (supervision: $(field supervision))"
for r in "${RESULTS[@]}"; do echo "  $r"; done
echo "  logs: $D/watchdog.log  events: $D/state/events.jsonl  keeper: $D/state/keeper_events.jsonl"
