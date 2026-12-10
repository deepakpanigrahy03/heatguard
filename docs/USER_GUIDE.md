# heatguard user guide

For people who run long jobs and want them stopped before the machine overheats. New to heatguard? Read [THE_WHOLE_IDEA.md](THE_WHOLE_IDEA.md) first.

## 1. Install
heatguard needs Linux or macOS and Python 3.9 or newer. pip installs its one library, rich (the colour screen of `show`), with it.

```bash
git clone https://github.com/deepakpanigrahy03/heatguard
cd heatguard
python3 -m venv .venv
source .venv/bin/activate          # in every new terminal before using heatguard
pip install -e '.[test]' -e packages/heatguard-gb10    # core + the GB10 platform
# or, for an Intel x86 Linux machine: -e packages/heatguard-x86
# or, for a Mac with Apple Silicon:   -e packages/heatguard-mac
pip install nvidia-ml-py                                # optional: GPU readings without nvidia-smi
```

Check it on this machine:
```bash
python -m pytest                    # about 10 seconds, no hardware needed
bash validation/acceptance.sh       # about 3 minutes, crash tests, no GPU work
```
The acceptance run ends with a SUMMARY: six PASS lines and the supervision mode. `systemd_scope` is the best mode; `process_group_only` means no systemd user session was found (see section 9).

## 2. On a GB10 machine: use the platform
`heatguard-gb10` knows the machine: its 7 ACPI zones, the kernel and spark_hwmon channels that repeat them, and provisional values with their provenance. The whole settings file can be two lines ([examples/gb10.json](../examples/gb10.json)):

```json
{"platform": "gb10", "allow_provisional": true}
```

`allow_provisional` is required because the GB10 values come from one machine and have not passed the validation gate. Check what heatguard sees:

```bash
heatguard probe --settings examples/gb10.json
```
It prints the platform, the profile status, the reason protection would be refused (if any), every sensor with its alias group, the hottest chip sensor, GPU power and utilisation, and which settings came from where.

**Start the model server first, and let it sit idle for 5 minutes.** On a GB10 the start level is not a fixed number: before the first start, heatguard waits `floor_settle_s` (300 s), then measures the machine's **loaded-idle floor** (the hottest sensor with the server loaded and no requests) over a flat 2-minute window. Start level = floor + 5 C, at most 80 C; a floor above 78 C means something is wrong and heatguard refuses. Measure it on its own with `heatguard baseline --settings examples/gb10.json`.

**Restarts need no person** on a GB10: after a thermal stop heatguard checks that GPU power is back at the loaded-idle level (measured with the floor) and GPU utilisation is near 0 for 10 seconds, then cools and restarts. If the GPU stays busy (for example the model server keeps generating, or someone else uses it), it pauses.

Every operator value overrides the profile's; `probe` and the state file show the provenance of each value (`default`, `profile:inferred`, `operator`).

### See every sensor: `heatguard show`
Like `nvidia-smi`, but for temperatures. On a GB10 it needs no settings file:

```bash
heatguard show              # once
heatguard show --watch 1    # refresh every second, in place, until Ctrl+C
heatguard show --plain      # plain text (also automatic when piped, or when NO_COLOR is set)
```

On a terminal the screen is in colour, and every colour means something:

| colour | meaning |
|---|---|
| green | more than 15 C below the limit |
| yellow | 5 to 15 C below the limit |
| red | under 5 C from the limit; PROCHOT active; GPU clock throttled under load |
| cyan `● decides` | sensors compared with the stop level (`● decides (copy)`, dimmed: a copy of a point already shown) |
| red `■ stops batch` | a component whose own limit stops the batch (the SSD on GB10) |
| grey `·` | recorded only; magenta `○`: ignored, with the reason |

The header shows a bar of how close the hottest point is to the stop level. With `--watch`, when the window is too short for everything, the screen becomes compact: power and status move up under the header, each physical point takes one row with a `copies` column (e.g. `2 agree (0.1 C)`, yellow when the copies are 2 C or more apart), and the power rails are listed three to a row. Make the window taller, or run `show` without `--watch`, for the full table. The colour library ([rich](https://github.com/Textualize/rich)) is installed with heatguard; only `show` uses it.

The header gives the platform, the hottest sensor, the headroom to the stop level, and GPU power, utilisation and clock. Then one row per sensor: heatguard's name, the file it reads (its machine name, e.g. `thermal/thermal_zone0/temp`), what it measures in plain words, the temperature, its own limit if it has one, and its role (decides, stops the batch at its limit, recorded, or ignored and why). Each physical point comes first with its copies underneath. It only reads, so it is safe to run during a batch.

With `--watch`, a line under the header gives the highest value of each physical point since `show` started.

When the optional [spark_hwmon](https://github.com/antheas/spark_hwmon) kernel module is installed (it creates the `spbm` device; on our machines it is installed on the GN100 and not on the Spark), a **POWER AND STATUS** section follows:

| item | meaning |
|---|---|
| `prochot` | 1 when the chip is being throttled (PROCHOT); 0 is normal. The module documents it as thermal throttle status; on the GN100 it was also on at 70.7 C with 130 W drawn, so the cause may be heat or a power limit. Marked `<-- active` when on |
| `pl_level` | the active power-limit level |
| `tj_max_c` | raw value from the module; see its documentation |
| power rails | 14 rails in watts, largest first: whole system, DC input (the power brick), GPU, SoC package, CPU clusters, the power seen by each power limit |

Without the module the section is simply absent; temperatures and the GPU are read the same way.

### Record without supervising: `heatguard record`
For a batch that heatguard does not control, or to log a machine while you work on it:

```bash
heatguard record                                          # until Ctrl+C; files in ~/.local/state/heatguard/record/
heatguard record --duration 3600 --out ~/hg_record        # one hour, into a folder of your choice
HEATGUARD_SESSION_ID=batch-42 heatguard record            # tie the files to your batch id
```

It writes the same files as a watchdog run (one CSV row per second, `events.jsonl` with `prochot_active` / `prochot_cleared`, `clock_throttled` / `clock_recovered`, alias and component events, and a summary at the end), prints a status line every 30 s, and ends cleanly on Ctrl+C or SIGTERM. It takes no machine lock, starts nothing and stops nothing, so it is safe beside any batch, and beside a watchdog. The file fields are in [INTERFACE.md](INTERFACE.md).

### Check recorded traces: `heatguard check-traces`
Checks recorded traces against the stop rule, with no hardware: heatguard's own `samples_*.csv` files and the A-LEMS thermal supervisor's `*_sensors.csv` files. Give it a file or a folder.

```bash
heatguard check-traces ~/.local/state/heatguard                    # heatguard's own recordings
heatguard check-traces ~/.local/state/heatguard --stop-c 92 --hits 4 --ceiling 95
heatguard check-traces ~/.local/state/heatguard --json > checked.json
```

For each stretch of time at or above the stop level while work ran, it reports: when heatguard's rule would stop (and whether the hold or the hard ceiling decided), when the rule recorded with a supervisor trace would stop, and whether the batch really stopped. It also counts missing rows. A recording cannot say how the machine would have cooled after a stop that did not happen, so the check judges each episode, not a whole new run.

### When the caller decides: `after_heat_stop`, `start_gate`, `heatguard wait-cool`
heatguard guards the machine; it does not know what your job is. When another program runs the work and decides what to run next (for example A-LEMS), let heatguard stop for heat and hand back:

```bash
heatguard wait-cool --max-c 58 --hold-s 30            # returns 0 once the hottest sensor held <= 58 C for 30 s
heatguard run --set after_heat_stop=\"return\" --set start_gate=false -- <your command>
echo $?                                               # why it ended: see the table below
```

| `heatguard run` exit code | meaning |
|---|---|
| 0 | the command finished by itself, successfully |
| the command's own code | the command failed by itself (killed by a signal: 128 + the signal number); heatguard does not rerun it |
| 77 | heatguard stopped the command for heat and confirmed the machine went idle (`after_heat_stop: "return"`) |
| 78 | heatguard stopped the command because no sensor could be read for `sensor_loss_s` |
| 79 | heatguard stopped the command for heat, but could not confirm the machine went idle: do not start new work yet |
| 80 | heatguard stopped the command because free memory stayed below `memory_floor_gb` (0.4.0.dev6) |
| 82 | return mode only: something that would pause for a person (launch failed, escalation, idle not confirmed after a non-heat stop, recovery after a crash); the run ends instead of waiting, and `pause_reason` says why; the caller should hold for review (0.4.0.dev13) |
| 81 | heatguard stopped the command because one reading reached the hard ceiling (`hard_ceiling_c`, 95 C on GB10); treat it as more serious than 77 (0.4.0.dev7) |
| 2 | refused to start (settings, platform, lock) |
| 3 | cancelled (Ctrl+C, SIGTERM, `heatguard cancel`) |

A command could itself exit with 77, 78 or 79, so `run_result.json` in the state folder is the authority: it names the reason (`ended_by`: `workload_done`, `workload_failed`, `heat_stop`, `heat_stop_idle_unverified`, `sensor_loss`). The command's own output is appended to `workload_output.log` in the state folder (never overwritten; a header line marks each start), and its last 20 lines are in the `workload_exited` event and in `run_result.json`.

`wait-cool` uses the same sensors and the same "hottest valid sensor" rule as the watchdog. A sensor that cannot be read is never cool: it restarts the hold. It prints the hottest reading every 30 s while it waits and never gives up unless `--timeout` is set (then exit 124). From Python: `from heatguard.cool import wait_until_cool`.

With the default `after_heat_stop: "restart"`, heatguard itself waits for the resume level and restarts the command, as before.

### Live view, warning and estimate (0.4.0.dev4)
heatguard is a live watch that any program can ask:

```bash
heatguard live                          # what the running heatguard sees now, as JSON (exit 1 if not watching)
heatguard estimate --gpu-w 40 --cpu-w 12   # where this average power settles, and whether that is safe
```

From Python: `from heatguard import api`, then `api.live_status()`, `api.wait_until_cool(...)`, `api.estimate(...)` (docs/INTERFACE.md).

- **Warning 3 C below the stop level** (`warn_margin_c`, default 3; null turns it off): heatguard writes `near_stop_level` and sets `near_stop` in `live.json`. It never touches the running command: the stop stays at the stop level and the hard ceiling. The caller may act on the warning, for example wait longer before its next job. On 199 running hours of GN100 traces, a 3 C warning came before 74 % of climbs past 92 C, with about 2 false warnings per running hour; extending the temperature trend did no better and warned falsely more often (`analysis/compare_alarms_traces.py`).
- **Power forecast, watch only** (GB10): power rises before temperature, so heatguard forecasts the hottest reading 20 s ahead from GPU and CPU power and writes `forecast_alarm` when it reaches the stop level early. It acts on nothing yet: about one climb in four past 92 C is too fast for any temperature-based warning, and the recorded alarms will show whether power sees those in time.
- **Estimate before starting:** `heatguard estimate` uses the same fitted formula (GB10: 39.4 + 0.63 x GPU W + 1.79 x CPU W; 90 % of errors within 5 to 7 C, so the default margin is 6 C). It only answers; the caller decides.

### When the GPU slows itself down (0.4.0.dev5)
A GPU lowers its own clock when it reaches its power limit or gets too hot. The work keeps running, slower, and nothing in the experiment notices, but its time and energy change. heatguard records it on every reading, in `run` and in `record`, labelled `power`, `heat` or `other`: events `gpu_slowdown_started` / `gpu_slowdown_ended`, the `gpu_slowdown` column, and in the summary the exact seconds slowed per label (`gpu_slowdown_s`), from the GPU's own microsecond counters, so even a slowdown shorter than one reading counts. On the GN100 on Dec 10, the counters already showed 33.6 s of software and 2.2 s of hardware heat slowdown since the driver started, none of it recorded before. Needs an NVIDIA driver that reports clock event reasons (580 does); otherwise these fields stay empty.

heatguard reads hwmon directly, so it needs no lm-sensors. On some x86 boards `sudo sensors-detect` loads extra drivers (for example a fan controller); heatguard then sees those sensors too.

### Memory guard (0.4.0.dev6)
On the GB10 the CPU and GPU share one 128 GB memory; a model server that fills it freezes the machine for hours, and a frozen machine records nothing.
- **Before a model server starts:** `heatguard mem-check --weights-gb 60 --engine-fraction 0.8` (or `--reserve-gb R`) adds what the server will hold, max(weights, reserve), to what is in use now. Exit 0 fits, 1 refused with the reason (weights above `memory_max_weights_gb`, 65 GB on GB10, or a total above `memory_safe_total_gb`, 110 GB on GB10). From Python: `api.memory_check(...)`. heatguard does not start model servers; the caller asks before starting one.
- **While running:** when free memory stays below `memory_floor_gb` (8 GB on GB10; off elsewhere unless set) for `memory_floor_hits` readings (default 2), heatguard stops the command cleanly (event `memory_low`). With `after_heat_stop: "return"` it ends with exit code 80; otherwise it pauses for a person, because cooling does not free memory.

### Faster readings near the limit, fans, CPU throttling (0.4.0.dev6)
- Within `fast_within_c` (10 C) of the stop level heatguard reads every `fast_tick_s` (0.25 s) instead of every second, so a 3 C-per-second climb is seen in quarter-second steps. The stop hold is counted by the clock, so it means the same time at either speed.
- Fans are recorded where the machine reports a real speed (column `fan_<name>_rpm`); the session report says plainly where they cannot be read (GB10, Mac).
- On x86 Linux the kernel's CPU thermal throttle counters are recorded (`cpu_throttle_count`, event `cpu_throttle`), next to the GPU's own slowdowns.
- The samples file is flushed on every row and forced to disk every 5 s, so a sudden power cut loses at most about 5 s.

### Session report (0.4.0.dev6)
At the end of every run and recording heatguard writes `report_<session>_<id>.txt` beside the summary, and a `report` block inside the summary JSON: hours watched, hottest reading and its sensor, stops and time paused, warnings, GPU slowdowns (count and seconds by power / heat / other), CPU throttle events, lowest free memory, missing readings and gaps, what this machine cannot read, and one time line of every chip slowdown and every heatguard action. `heatguard report <summary.json>` prints it again.

### When heatguard itself fails (fail safe)
- No valid reading for `sensor_loss_s` (3 s on every platform): the command is stopped; an unreadable sensor is never counted as cool.
- heatguard's watchdog stops, crashes or hangs: a separate small process (the keeper) holds the command and stops it when the watchdog's heartbeat stops changing for `keeper_stale_s` (default 5 s) or the watchdog's pipe closes. The keeper waits slightly longer than the 3 s of the spec on purpose: one GPU query may take up to 2 s (`gpu_query_timeout_s`), and a shorter wait could stop healthy work.

### The stop rule (0.4.0)
- **Hard ceiling** (`hard_ceiling_c`; GB10 95 C, x86 the CPU's limit minus 5 C, Mac 100 C): one reading at or above it stops the work at once.
- **Held stop level** (`stop_c`, `stop_hits`): readings at or above the stop level for `(stop_hits - 1) x tick_s` seconds by the clock. A missing reading neither resets nor counts, so a gap can no longer hide heat; a reading below the level resets.
- Every reading at or above the stop level is logged (`over_stop_level`), so a missed stop can be explained.

### What it guards
The first event of every run, `sensors_guarded`, lists for that machine: the sensors that **decide** (and the physical points they cover), the **components** judged against their own limit (with the action: stop or record), and the sensors **only recorded** (with the reason). The same list is in `heatguard probe`. On a GB10: the 7 ACPI zones and their kernel copies (and spark_hwmon copies, when installed) decide; the NVMe drive stops the batch at its own warning limit; network ports and Wi-Fi are recorded; NVML's GPU temperature is recorded but never decides (it reads lower than ACPI zone 5, the GPU zone).

### Testing on your GB10 with a model server
`validation/gpu_kit.sh` runs four checks against any OpenAI-compatible server (vLLM, SGLang): probe, loaded-idle floor, whether the server stops when its client is killed, and full stop-verify-cool-restart cycles at a safe test stop level (floor + 8 C). It prints the time by which it will end, a progress line every 30 s (state, hottest sensor, stops so far, time left), ends after a few stops, a pause or a time limit, and prints a per-stop table (temperature at the stop, overshoot, rise rate, peak afterwards, cooling time). Settings by environment: `URL`, `METRICS`, `POWER_SOURCE`, `MARGIN_C`, `LOAD_S`, `STREAMS`, `MAX_TOKENS`, `CYCLE_S`, `STOPS_WANTED`.

## 2a. On an Intel x86 machine or a Mac
Install, coverage and commands for every platform in one place: [PLATFORMS.md](PLATFORMS.md).

`heatguard show` recognises the machine by its hardware: Linux on x86_64 with Intel's `coretemp` driver selects `x86-intel`; macOS selects `mac`.

**Intel x86.** The CPU package and each core decide; the stop level is the CPU's own published critical limit minus 10 C (shown with its source in `heatguard probe`), so it fits each CPU. The SSD stops the batch at its own warning limit. Channels that read 0 C or below absolute zero are ignored. With no NVIDIA card, "the workload stopped" is checked from CPU utilisation, plus CPU package power from Intel's energy counter (RAPL) when it is readable; on most kernels that counter is readable by root only, and then utilisation alone decides (the note says so).

**Mac.** heatguard reads the chip's temperature probes through Apple's sensor interface (IOHIDEventSystemClient), without root and without any helper to install: on a Mac mini M4, 24 die probes (`pmu.tdie*`, `pmu2.tdie*`) decide, the other on-chip probes (`tdev`) and the built-in SSD (`nand`) are recorded, and the two fixed calibration values (`tcal`) are ignored. Apple publishes no chip limit, so the stop level, 95 C, is marked inferred. macOS's thermal pressure level (0 nominal, 1 fair, 2 serious, 3 critical) is read too, and "serious" also stops the batch.

`heatguard run`, `show`, `probe`, `record` and `baseline` recognise the machine by themselves; no settings file is needed to start.

## 2b. Write your own settings file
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
| `stop_c`, `stop_hits` | stop when the hottest sensor stays at or above this for (stop_hits - 1) x tick_s seconds, counted by the clock | GB10: 92 °C, 4 readings (3 s) |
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
| `floor_not_stable` | the loaded-idle floor never stayed flat within `floor_timeout_s` | wait until the server is loaded and idle; check nothing else runs |
| `floor_too_high` | the loaded-idle floor is above `floor_max_c` | check airflow, dust, room, and processes busy at idle |
| `component_limit` | a listed component (on GB10: the NVMe drive) reached its own warning limit | check the drive's cooling and airflow; the drive holds your data |

On a GB10, `idle_not_verified` means GPU power or utilisation did not return to the loaded-idle level within `idle_timeout_s`: the model server may still be generating, or another program uses the GPU. The note in `events.jsonl` (`idle_result`) gives the last power and utilisation.

## 6. Files it writes

| file | where (default) | content |
|---|---|---|
| `state.json` | `~/.local/state/heatguard/` | current state, the job's identity, restart count, last stop and pause reasons |
| `events.jsonl` | same folder | one line per event: every state change, stop, recovery, sensor loss |
| `keeper_events.jsonl` | same folder | what the keeper did |
| `heartbeat.json` | `$XDG_RUNTIME_DIR/heatguard/` (in memory) | a counter and the time, rewritten every second |
| `request.json` | same folder | a `resume` or `cancel` request waiting to be read |
| `samples_<session>_<watchdog>.csv` | `state_dir` | one row per second: state, hottest sensor, every sensor converted and raw, GPU temperature, power, utilisation and clock; with spark_hwmon: `power_<rail>_w`, `energy_<counter>_j`, `prochot`, `pl_level`, `tj_max_c` |
| `summary_<session>_<watchdog>.json` | `state_dir` | written when the watchdog ends: peak of each physical point, peak power per rail, seconds with PROCHOT on, lowest GPU clock under load, stop reasons, verified idles, versions, floor and levels |
| `heatguard.lock` | `/run/lock/` (or the temp folder) | the one-per-machine lock |

Change the folders with `state_dir`, `run_dir` and `lock_path` in the settings.

## 7. Where temperatures come from
| `sensor_source` | reads | use |
|---|---|---|
| `heatguard.sensors:FileSensorSource` | one number in a text file (`"path"` option) | tests; or a sensor you write to a file yourself |
| `alems_sensor_limit:AlemsSensorLimitSource` | every ACPI zone and spark_hwmon channel on GB10, through an A-LEMS checkout | GB10 machines with A-LEMS installed; see [examples/gb10_with_alems.json](../examples/gb10_with_alems.json) and set `repo_root` to your A-LEMS folder |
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
| `platform` | none | `auto` (recognise the machine), a name such as `gb10`, or none |
| `allow_provisional` | false | protect with a provisional profile |
| `start_mode` | `fixed` (GB10: `floor`) | `fixed` uses `start_max_c`; `floor` measures the loaded-idle floor |
| `floor_settle_s`, `floor_window_s`, `floor_max_slope_c_per_min` | 300, 120, 0.2 | wait before measuring; window length; how flat it must be |
| `floor_margin_c`, `start_cap_c`, `floor_max_c` | 5 (GB10: cap 80, max 78) | start = floor + margin, at most the cap; refuse above the maximum floor |
| `idle_verifier` | `hardware` | `hardware` (power and utilisation) or `placeholder` (tests) |
| `idle_power_source` | `gpu` | `gpu` (NVML or nvidia-smi) or `hwmon:<device>:<label>` (a hwmon power rail, e.g. `hwmon:spbm:gpu` from spark_hwmon) |
| `idle_power_w` | measured | loaded-idle power; set it to skip the floor measurement in `fixed` mode |
| `idle_power_band_w`, `idle_util_max_pct`, `idle_hold_s`, `idle_timeout_s` | 5, 5, 10, 120 | how close to idle, for how long, within what time |
| `engine_check_url`, `engine_check_metrics` | none | optional: a metrics page whose counters must read 0 (e.g. `http://localhost:8000/metrics`, `["vllm:num_requests_running"]`) |
| `component_margin_c` | 5 | a `component_hot` warning event this far below a component's own limit |
| `component_stop_devices` | none (GB10: `["nvme"]`) | device kinds whose own limit stops the batch; the limit is the device's warning limit (`max`) when it publishes one, else its critical limit (`crit`) |
| `prochot_stop` | false | stop the batch while PROCHOT is on (spark_hwmon); off: PROCHOT is recorded and logged (`prochot_active`, `prochot_cleared`) |
| `clock_throttle_mhz` | none (GB10: 1400) | a `clock_throttled` event when the GPU clock is below this while utilisation is at or above `clock_check_util_pct` (default 50); `clock_recovered` when it returns |
| `rate_rule_enabled` | false | the rate-of-rise rule (needs `rate_stop_delay_s` from calibration) |
| `record_csv` | true | write the 1 s CSV |

Any setting can also come from the environment (`HEATGUARD_STOP_C=90`) or the command line (`--set stop_c=90`); the command line wins.

## 11. Exit codes
| code | means |
|---|---|
| 0 | the job finished (`DONE`) |
| 2 | refused: settings missing or wrong, no command given, another watchdog running, or `use_systemd_scope` is `always` but no scope can be made |
| 3 | the batch was cancelled |
| 1 | an unexpected error (the keeper stops the job; the next start runs recovery) |
