# heatguard file interface (format 1)

Other programs, such as A-LEMS, learn what heatguard saw and did by **reading the files it writes**, not by importing it. heatguard guards a batch live; a reader judges stored runs afterwards. Files written by heatguard 0.2.6 or newer carry `"format": 1`. The heatguard version that wrote them is in the first event of every session (`heatguard_version`, from 0.3.3) and in the summary; the summary is missing after a crash or power cut, the first event never is. Levels in force (`stop_c`, `start_level_c`, `floor`) are in the summary and the events, not in the platform profile: a run can override them, the start level is measured per session, and on x86 the stop level is read from each CPU. The format number goes up only when a field changes meaning or disappears; new fields can appear at any time, so readers should ignore keys they do not know.

## Where the files are

| writer | folder | files |
|---|---|---|
| `heatguard run` (watchdog) | `state_dir` (default `~/.local/state/heatguard/`) | `state.json`, `events.jsonl`, `keeper_events.jsonl`, `samples_<session>_<watchdog>.csv`, `summary_<session>_<watchdog>.json` |
| `heatguard record` (records only, never acts) | `--out DIR` (default `<state_dir>/record/`) | `events.jsonl`, `samples_<session>_<record>.csv`, `summary_<session>_<record>.json` |
| `heatguard show` | none | writes nothing |

`run_dir` (default `$XDG_RUNTIME_DIR/heatguard/`) holds `heartbeat.json` (rewritten every second while a watchdog lives) and `request.json`. Neither is a record.

## Times

Every event and every CSV row has:

| field | meaning |
|---|---|
| `wall` | `time.time()`, seconds since 1970 (float) |
| `wall_ns` | the same, as integer nanoseconds |
| `mono` | `time.monotonic()`, seconds since boot (float; per boot, never steps) |
| `mono_ns` (events) | the same, as integer nanoseconds |

To join with another program's records, use `wall_ns`. Use `mono` only for durations within one boot.

## Identity and linking

- `watchdog_id` (12 hex characters): one watchdog or one recording. `seq` counts from 1 for each id. The pair (`watchdog_id`, `seq`) is unique and makes ingestion idempotent.
- `session_id`: whatever the caller sets (`--set session_id=...` or the environment variable `HEATGUARD_SESSION_ID`). Otherwise `session-<id>` for a watchdog, `record-<id>` for a recording. **To link heatguard records to an A-LEMS batch, pass the A-LEMS batch or session id here.** heatguard knows nothing of A-LEMS run ids; per-run linking is done by the reader, by `wall_ns`.

## events.jsonl

One JSON object per line. Lines are appended and flushed at once and never rewritten. Common fields: `kind`, `watchdog_id`, `session_id`, `seq`, `wall`, `wall_ns`, `mono`, `mono_ns`, `format`.

| kind | when | extra fields |
|---|---|---|
| `watchdog_started` / `record_started` | start | `heatguard_version`, `platform`; command or out_dir; `record_started` also carries the guarded set (see `sensors_guarded`) |
| `sensors_guarded` | first watchdog read | `deciding` [sensor, group, label, value_c], `deciding_points`, `components` [sensor, value_c, limit_c, limit_source max/crit, action stop/record], `recorded_only` [sensor, why], `missing_expected_zones` |
| `transition` | every state change | `from_state`, `to_state`, `reason`. States: WAIT_START, RUNNING, STOPPING, VERIFY_IDLE, COOLING, PAUSED_ALERT, CANCELLED, DONE |
| `stop_rule` / `rate_rule` / `prochot_stop` / `component_limit` | what started a stop | the deciding `sensor`, `label`, `value_c`; levels; `stop_rule` has `rule`: `hold` (held at or above the stop level) or `ceiling` (the hard ceiling, at once) (0.4.0) |
| `over_stop_level` | every reading at or above the stop level while work runs (0.4.0) | `held_s` (time since the first such reading; a missing reading does not reset it), `count`, `hold_s`, deciding sensor |
| `near_stop_level` | the deciding reading reached `stop_c - warn_margin_c` (default 3 C below); once, re-armed after `warn_rearm_s` below (0.4.0.dev4) | `hottest_c`, `sensor`, `warn_c`, `stop_c`, `state`, `action`: always `none` (a warning only) |
| `forecast_alarm` | watch-only: the power forecast reaches the stop level within `horizon_s` while the reading is below the warning level; at most one per 30 s (0.4.0.dev4) | `hottest_c`, `sensor`, `forecast_c`, `horizon_s`, `stop_c`, `gpu_w`, `cpu_w`, `state`, `action`: `none (watch only)` |
| `start_rule_met` / `resume_rule_met` | start or resume allowed | level, deciding sensor |
| `floor_measured` | loaded-idle floor | `outcome` ok / too_high / not_stable, values |
| `idle_result` | after a stop | `verified` true/false, `note` |
| `workload_stopped` / `forced_kill` / `workload_exited` | workload | `forced`, processes, `code`; `workload_exited` also `signal` and `last_lines` (from 0.4.0) |
| `run_ended` | the run ends by itself (from 0.4.0) | as `run_result.json` |
| `monitoring_lost` / `monitoring_restored` | no valid deciding sensor (3 s for a watchdog) | none |
| `alias_disagreement` / `alias_agreement_restored` | copies of one point disagree | `group`, `spread_c` |
| `component_hot` / `component_cooled` | a component within the margin of its own limit | `sensor`, `value_c`, `limit_c` |
| `prochot_active` / `prochot_cleared` | PROCHOT turns on or off (spark_hwmon) | `pl_level`, `tj_max_c`, deciding sensor |
| `gpu_slowdown_started` / `gpu_slowdown_ended` | the GPU starts or stops running below its requested clock, by label (0.4.0.dev5) | `label`: `power` (power cap, power brake), `heat` (software or hardware thermal slowdown) or `other`; started: `reasons` (NVIDIA names), `state`, `gpu_temp_c`, `gpu_power_w`, `gpu_clock_mhz`; ended: `duration_s` |
| `cpu_throttle` | the kernel's CPU thermal throttle counters grew (x86 Linux) (0.4.0.dev6) | `count` (sum of core and package counters), `delta`, `state` |
| `memory_low` | free memory below `memory_floor_gb` for `memory_floor_hits` readings; the command is stopped (0.4.0.dev6) | `available_gb`, `floor_gb`, `hits` |
| `gpu_heat_slowdown_brief` | the GPU's own counters show a heat slowdown between two readings that both showed none (shorter than a reading) (0.4.0.dev5) | `heat_us`, `state`, `gpu_temp_c` |
| `clock_throttled` / `clock_recovered` | GPU clock below `clock_throttle_mhz` under load | `clock_mhz`, `limit_mhz` |
| `recovery_started`, `survivor_found`, `no_survivor`, `stale_lock`, `previous_boot`, `request_refused`, `launch_failed` | watchdog bookkeeping | see the names |
| `record_stopped` | recording ends | `ticks` |

A single sensor turning invalid is not an event. Its value is empty in the CSV, and `monitoring_lost` fires when no deciding sensor is valid.

## samples CSV

One row per tick (`tick_s`, default 1 s). The header row is the authority on which columns exist.

| column | meaning |
|---|---|
| `wall`, `wall_ns`, `mono` | times (above) |
| `state` | watchdog state, or `RECORDING` |
| `hottest_c`, `hottest_sensor` | the deciding reading |
| `restart_count` | automatic restarts so far |
| `gpu_temp_c`, `gpu_power_w`, `gpu_util_pct`, `gpu_clock_mhz`, `gpu_source` | GPU from NVML or nvidia-smi |
| `fan_<name>_rpm`, `cpu_throttle_count`, `mem_available_gb` | fan speeds where readable, the kernel CPU throttle counter, free memory in GB (0.4.0.dev6) |
| `gpu_slowdown` | why the GPU runs below its requested clock now: `none`, or labels joined by `+` (`power`, `heat`, `other`); empty when the driver does not report it (0.4.0.dev5) |
| `gpu_slow_<reason>_us` | the GPU's cumulative microseconds slowed per reason since the driver started (`sw_power_cap`, `sw_thermal_slowdown`, `hw_thermal_slowdown`, `hw_power_brake_slowdown`, `sync_boost`); the difference between two rows is the exact time slowed. With NVML these refresh every 5 s (from nvidia-smi) |
| `<sensor>_c`, `<sensor>_raw` | each sensor in C (empty when not valid) and as read |
| `power_<rail>_w`, `energy_<counter>_j`, `prochot`, `pl_level`, `tj_max_c` | only with spark_hwmon (GB10) |

## run_result.json (heatguard run, from 0.4.0)

Written when a run ends by itself (not on cancel): `ended_by` (`workload_done`, `workload_failed`, `heat_stop`, `heat_stop_idle_unverified`, `sensor_loss`, `memory_low`, `hard_ceiling`, `needs_review`), `exit_code` (what `heatguard run` returned: the command's own code, or 77 heat stop, 78 sensor loss, 79 heat stop with idle unverified, 80 memory low, 81 hard ceiling; 0.4.0.dev7; 82 needs review, with `pause_reason`, 0.4.0.dev13). The file is written atomically (temporary file, flushed to disk, renamed), so a reader never sees half a result, `workload_exit_code`, `signal` (e.g. `SIGKILL`), `last_lines` (the command's last 20 output lines), `stop_reason` and the deciding sensor for a heat stop, `watchdog_id`, `session_id`, `wall`, `format`. The same fields are in the `run_ended` event. The command's own output is in `workload_output.log` (setting `workload_log`), appended, never overwritten.

## live.json and heatguard.api (any program, from 0.4.0.dev4)

While `heatguard run` or `heatguard record` runs, it rewrites a small JSON file on every reading, in the run folder (`run_dir`, memory-backed): `live.json` for `run`, `live_record.json` for `record`. Fields: `wall`, `state`, `hottest_c`, `hottest_sensor`, `stop_c`, `hard_ceiling_c`, `warn_c`, `near_stop` (true from the warning until re-armed), `gpu_slowdown` (labels active now, `[]` when none, null when not reported), `mem_available_gb`, `fans_rpm`, `forecast_c` and `forecast_horizon_s` (null without a fitted formula or CPU power), `gpu_w`, `cpu_w`, `role`, `pid`, `heatguard_version`, `format`. Each write is atomic, so a reader never sees half a file.

Any program can read it without importing heatguard, or use the Python interface, which only reads:

```python
from heatguard import api
view = api.live_status()            # freshest view with "age_s" and "fresh" (False when older than 5 s); None if absent
api.wait_until_cool(max_c=58, hold_s=30)   # blocks; also timeout_s=...; returns {"cool", "waited_s", "hottest_c", ...}
api.levels()                        # this machine's stop_c, warn_c, hard_ceiling_c, start_cap_c and their source;
                                    # validation_status, provisional, allow_provisional, would_protect, refusal:
                                    # the answer heatguard run would give at its start, before any run (1.0.0)
api.hottest_now()                   # one reading now, with or without a run: {"hottest_c", "sensor", "wall"} (0.4.0.dev7)
api.memory_check(weights_gb=60, engine_fraction=0.8)   # would a model server fit? (0.4.0.dev6)
api.estimate(gpu_w=40, cpu_w=12)    # {"settled_c", "safe", "margin_c", "stop_c", "formula", ...}
```

**Stability:** from 1.0.0 these functions, their arguments and the fields they return only gain new fields within 1.x; nothing is renamed or removed. `live.json` carries `wall` (the reading's time, Unix seconds): its age is now minus `wall`, and `api.live_status()` returns it as `age_s` with `fresh`.

Command line: `heatguard live` (exit 0 fresh, 1 stale or absent), `heatguard wait-cool`, `heatguard estimate --gpu-w W --cpu-w W [--margin-c C]` (exit 0 safe, 1 too hot, 2 no formula for this platform). The estimate is where an average power settles: `a + R_gpu x GPU W + R_cpu x CPU W`, safe when that plus the margin (default 6 C) stays below `stop_c`. Only GB10 has a fitted formula (setting `forecast`, from `analysis/fit_heat_formula.py`).

## summary JSON

Written when the watchdog or the recording ends: `peaks_c` per physical point, `hottest_peak_c`, `max_power_w` per rail, `max_gpu_power_w`, `prochot_ticks` (rows with PROCHOT on), `ticks`, `min_gpu_clock_under_load_mhz`, `stop_reasons`, `verified_idle`, `event_counts`, `final_state`, `heatguard_version`, `platform`, `clock_throttle_mhz` and `clock_check_util_pct` (the throttle rule in force), `min_mem_available_gb`, `cpu_throttle_increase`, `capabilities` (what this machine cannot read, in plain words), `files` (events and samples paths), `report` (the session report numbers and time line; also written as `report_<session>_<id>.txt`; 0.4.0.dev6), `gpu_slowdown_s` (exact seconds the GPU slowed itself during the session, `by_reason` and `by_label` power / heat / other, from its own counters; null when the driver does not report them; 0.4.0.dev5), `format`, plus, for a watchdog, `floor`, `start_level_c`, `stop_c`, `restart_count`, `kernel`, `gpu_name`.

## state.json (watchdog only)

The current state, rewritten atomically on every state change: `watchdog_id`, `session_id`, `command`, `state`, `restart_count`, `last_stop_reason`, `pause_reason`, `supervision`, `workload`, `wall`, `mono`, `boot_id`, `pid`, `start_level_c`, `resume_level_c`, `floor`, `settings_provenance`, `format`. Whether the watchdog is alive is answered by `heartbeat.json` (fresh within `heartbeat_stale_s`).

## Sensor roles

Set by the platform profile (GB10: `packages/heatguard-gb10/python/heatguard_gb10/gb10.json`) and by what the machine publishes:

| role | rule |
|---|---|
| decides | kind `chip` and valid; copies of one physical point (`group`) count once |
| ignored (invalid) | outside the profile's `valid_range_c`, or unreadable |
| component, stops the batch | another hwmon temperature device whose kind is in `component_stop_devices` (GB10: `nvme`), at its own `max` if published, else `crit` |
| component, recorded | any other such device; limits outside 1-150 C are placeholders and are not limits |
| recorded only | NVIDIA's own GPU temperature |

## PROCHOT and power (GB10 with spark_hwmon only)

Read from the hwmon device named `spbm`, created by the optional [spark_hwmon](https://github.com/antheas/spark_hwmon) kernel module: the files `prochot`, `pl_level`, `tj_max_c`, `power*_input` (microwatts) and `energy*_input` (microjoules), once per tick. The module documents `prochot` as "thermal throttle status (0 = normal)" and `pl_level` as the current active power limit level, without defining its values. `tj_max_c` is the rise above ambient in decidegrees. Without the module these columns and events are absent, and `heatguard show` says so.

## Reading the files in Python

```python
import csv, json
events = [json.loads(line) for line in open("events.jsonl")]
throttled = [(e["wall_ns"], e["kind"]) for e in events if e["kind"] in ("prochot_active", "prochot_cleared")]
rows = list(csv.DictReader(open("samples_<session>_<id>.csv")))
```

## Runner command protocol (format 1)

A supervising runner (for example a campaign runner) talks to a long-running watchdog
through files in the watchdog's state folder. The watchdog never depends on the runner
being alive.

| File | Writer | Content |
| --- | --- | --- |
| `commands/<command_id>.json` | runner | `protocol`, `command_id`, `command_type` (supervise, stop, resume, reconcile, status), `campaign_run_id`, `session_id`, `args` |
| `command_acks.jsonl` | watchdog | one line per first outcome: `command_id`, `command_type`, `outcome`, `detail`, `watchdog_id`, `watchdog_seq` |
| `watchdog_status.json` | watchdog | `state`, `workload` (running, exited, stopped_thermal, stopped, paused_alert, none), `exit_code`, `start_conditions_met`, `hottest_c`, `reason`, `pid` |
| `runner_heartbeat.json` | runner | `state`, `step_id`, `journal_seq`, `pid`, `counter` (changes on every write) |

Rules: a command id is handled once; a repeated command returns the first outcome and does
nothing again. The runner heartbeat is judged by change on the watchdog's monotonic clock
(limit 60 s by default, configurable per machine profile). When it goes stale the watchdog
stops the workload, verifies idle and enters PAUSED_ALERT; it never resumes because the
heartbeat returns. The watchdog journal is authoritative for thermal decisions, workload
stops, idle verification and recovery.
