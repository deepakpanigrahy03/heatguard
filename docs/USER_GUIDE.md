# heatguard user guide

For people who run long jobs and want them stopped before the machine overheats. New to heatguard? Read [THE_WHOLE_IDEA.md](THE_WHOLE_IDEA.md) first.

## 1. Install
heatguard needs Linux, Python 3.9 or newer, and nothing else.

```bash
git clone https://github.com/deepakpanigrahy03/heatguard
cd heatguard
python3 -m venv .venv
source .venv/bin/activate          # in every new terminal before using heatguard
pip install -e '.[test]'
```

Check it on this machine:
```bash
python -m pytest                    # about 10 seconds, no hardware needed
bash validation/acceptance.sh       # about 3 minutes, crash tests, no GPU work
```
The acceptance run ends with a SUMMARY: six PASS lines and the supervision mode. `systemd_scope` is the best mode; `process_group_only` means no systemd user session was found (see section 9).

## 2. Write a settings file
heatguard has **no built-in temperatures**. You must give them; without them it refuses to start. This is on purpose: a safety tool should never run on numbers nobody chose.

`my_settings.json`:
```json
{
  "sensor_source": "heatguard.sensors:FileSensorSource",
  "sensor_source_options": {"path": "/tmp/my_temp_c"},
  "sensor_loss_s": 3.0,
  "start_max_c": 53.0,  "start_hold_s": 30.0,
  "stop_c": 92.0,       "stop_hits": 2,
  "resume_max_c": 70.0, "resume_hold_s": 60.0,
  "escalation_stops": 3, "escalation_window_s": 3600.0,
  "restart_ceiling": 200
}
```

What each line means:

| setting | means | example |
|---|---|---|
| `sensor_source` | where temperatures come from, as `module:Class` (section 7) | `heatguard.sensors:FileSensorSource` |
| `sensor_loss_s` | no valid reading for this many seconds counts as a lost sensor | 3 |
| `start_max_c`, `start_hold_s` | start only after the hottest sensor stays at or below this many °C for this many seconds | 53 °C for 30 s |
| `stop_c`, `stop_hits` | stop when the hottest sensor is at or above this on this many readings in a row | 92 °C, 2 readings |
| `resume_max_c`, `resume_hold_s` | after a stop, the machine must cool to this and stay there this long | 70 °C for 60 s |
| `escalation_stops`, `escalation_window_s` | this many stops within this window means something is wrong: pause for a person | 3 in 3600 s |
| `restart_ceiling` | the most restarts in one batch | 200 |

Rules heatguard checks: `start_max_c ≤ resume_max_c < stop_c`. An unknown setting name is refused (it catches typos).

YAML works too (`my_settings.yaml`) once PyYAML is installed (`pip install PyYAML`).

**Choosing the numbers.** Measure your own machine: its temperature when idle with your model loaded (the start level is a little above that), and its highest temperature during normal work (the stop level is a little above that, and below the point where the machine cuts power). The GB10 example in [examples/gb10_with_alems.json](../examples/gb10_with_alems.json) was measured on one cleaned GN100; treat it as a starting point, not a guarantee.

## 3. Run a job
```bash
heatguard run --settings my_settings.json -- python my_batch.py --model mistral
```
Everything after `--` is your job, exactly as you would type it. heatguard waits for the start rule, runs the job, and keeps the terminal busy until the batch ends. It prints a status line every 30 seconds and a line for every state change:

```
INFO heatguard.watchdog: state - -> WAIT_START (start)
INFO heatguard.watchdog: state WAIT_START -> RUNNING (start_rule_met)
INFO heatguard.watchdog: status: state=RUNNING hottest=71.3 C restarts=0 pause_reason=None
```

To restart with a different command after a stop (for example, to continue where the batch left off), add `--set 'restart_command=["python","my_batch.py","--resume"]'`.

## 4. Watch, resume, cancel
Use the **same settings file** for every command, so they find the same files.

| command | what it does |
|---|---|
| `heatguard status --settings my_settings.json` | prints the state file and whether the heartbeat is fresh |
| `heatguard resume --settings my_settings.json` | lets a paused watchdog continue |
| `heatguard cancel --settings my_settings.json` | stops the job and ends the batch |
| `heatguard probe --settings my_settings.json` | reads every sensor once and prints what it sees |

`resume` does not start the job at once: the machine must first meet the cool-down rule (`resume_max_c` for `resume_hold_s`), then the start rule. Resume is refused while a sensor is still lost.

Pressing Ctrl+C in the watchdog's terminal, or `systemctl stop` on its service, also cancels: the job is stopped first, then heatguard exits.

## 5. Why did it pause?
`heatguard status` shows `pause_reason`:

| pause reason | means | what to do |
|---|---|---|
| `idle_not_verified` | it stopped the job for heat, but cannot yet prove the heat source stopped (this version always says so) | check the machine is quiet (e.g. GPU power low), then `resume` |
| `sensor_loss` | no valid temperature for `sensor_loss_s` | fix the sensor (`probe` shows what it sees), then `resume` |
| `escalation` | too many stops in the window | the machine runs hot: check airflow, dust, room temperature, the stop level |
| `restart_ceiling` | `restart_ceiling` restarts used up | look at why it stops so often before raising the limit |
| `workload_failed` | your job ended with an error | read your job's own output; `resume` runs it again |
| `leftover_processes` | your job ended, but processes it started were still running; heatguard stopped them | check your job cleans up after itself |
| `launch_failed` | the job could not be started | check the command; see `events.jsonl` |
| `recovery` | the watchdog restarted after a crash; nothing was left running | see why it crashed (its log), then `resume` |
| `recovery_survivor` | the watchdog restarted after a crash and stopped a job the old one left running | as above |

## 6. Files it writes

| file | where (default) | content |
|---|---|---|
| `state.json` | `~/.local/state/heatguard/` | current state, the job's identity, restart count, last stop and pause reasons |
| `events.jsonl` | same folder | one line per event: every state change, stop, recovery, sensor loss |
| `keeper_events.jsonl` | same folder | what the keeper did |
| `heartbeat.json` | `$XDG_RUNTIME_DIR/heatguard/` (in memory) | a counter and the time, rewritten every second |
| `request.json` | same folder | a `resume` or `cancel` request waiting to be read |
| `heatguard.lock` | `/run/lock/` (or the temp folder) | the one-per-machine lock |

Change the folders with `state_dir`, `run_dir` and `lock_path` in the settings.

## 7. Where temperatures come from
| `sensor_source` | reads | use |
|---|---|---|
| `heatguard.sensors:FileSensorSource` | one number in a text file (`"path"` option) | tests; or a sensor you write to a file yourself |
| `alems_sensor_limit:AlemsSensorLimitSource` | every ACPI zone and firmware channel on GB10, through an A-LEMS checkout | GB10 machines with A-LEMS installed; see [examples/gb10_with_alems.json](../examples/gb10_with_alems.json) and set `repo_root` to your A-LEMS folder |
| your own | anything | see [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md) section 4 |

`required_sensors` (a list of sensor names) makes the watchdog treat any one of them going missing as a lost sensor. Check the names with `probe`.

## 8. Run it as a service
[examples/heatguard.service](../examples/heatguard.service) is a systemd **user** service: no admin rights needed. If the watchdog crashes, systemd restarts it, and the restarted watchdog runs recovery and waits in `PAUSED_ALERT` (it never resumes on its own after a crash).

To keep it running after you log out, your user needs **linger**: `loginctl enable-linger $USER` (may ask for an admin). Without linger, logging out ends your systemd session and every job in it. That is safe, but it ends the batch.

## 9. Supervision modes
| mode | when | what it means |
|---|---|---|
| `systemd_scope` | a systemd user session is running (normal on Ubuntu desktops and servers you log into) | the job is in its own scope; every process it starts can be found, even ones that left its group |
| `process_group_only` | no systemd user session | the job and its children are tracked as a process group; a child that starts its own session can escape tracking |

Force a mode with `use_systemd_scope`: `"auto"` (default), `"always"` (refuse to run without a scope) or `"never"`.

## 10. Other settings
| setting | default | means |
|---|---|---|
| `tick_s` | 1.0 | seconds between checks |
| `log_every_s` | 30 | seconds between status lines |
| `stop_grace_s` | 10 | seconds between asking the job to stop (SIGTERM) and forcing it (SIGKILL) |
| `keeper_stale_s` | 5 | the keeper stops the job when the heartbeat has not changed for this long |
| `keeper_poll_s` | 0.5 | how often the keeper checks |
| `heartbeat_stale_s` | 3 | `status` calls the heartbeat stale after this long |
| `idle_placeholder_wait_s` | 30 | seconds spent in `VERIFY_IDLE` in this version |
| `test_mode` | false | accept unverified idle (restarts after cooling without a person). **For tests only** |
| `recovery_auto_resume` | false | after a crash, continue without a person, once idle is verified (in this version only together with `test_mode`) |
| `session_id` | generated | a name for the batch, kept across watchdog restarts |

Any setting can also come from the environment (`HEATGUARD_STOP_C=90`) or the command line (`--set stop_c=90`); the command line wins.

## 11. Exit codes
| code | means |
|---|---|
| 0 | the job finished (`DONE`) |
| 2 | refused: settings missing or wrong, no command given, another watchdog running, or `use_systemd_scope` is `always` but no scope can be made |
| 3 | the batch was cancelled |
| 1 | an unexpected error (the keeper stops the job; the next start runs recovery) |
