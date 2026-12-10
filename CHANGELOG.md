# Changelog

Versions from 1.0.0 follow MAJOR.MINOR.PATCH: a PATCH release (1.0.1) only fixes bugs, a MINOR release (1.1.0) adds features and keeps everything working as before, a MAJOR release (2.0.0) is the only one that may change how something works. The 0.4.0.devN entries below are the builds that led to 1.0.0.

## 1.0.0 (2026-12-10): first stable release

Everything in 0.4.0.dev2 to dev14, below, as one release: hard ceiling and clock-counted hold; faster readings near the limit; return mode with exit codes 77 to 82 and `run_result.json`; `wait-cool`, `live`, `levels`, `estimate`, `mem-check`, `report`, `check-traces`; `heatguard.api` (`live_status`, `wait_until_cool`, `hottest_now`, `levels`, `estimate`, `memory_check`); the 3 C warning and the watch-only power forecast; GPU slowdowns labelled power or heat with exact seconds; kernel CPU throttle counters, fans, the memory guard and one report per session. GB10 stops at 92 C held 3 s or at once at 95 C. Tested on the GN100, DGX Spark, ThinkPad 20TD and Mac mini M4 (`validation/matrix_check.sh`: 72 of 72 checks passed).

`api.levels()` / `heatguard levels` also say whether the platform profile is provisional and whether `heatguard run` would protect or refuse on this machine with these settings (`validation_status`, `provisional`, `allow_provisional`, `would_protect`, `refusal`), so a caller can check before a run.

The commands, exit codes, files and `heatguard.api` functions documented in docs/INTERFACE.md are stable from this version: within 1.x they gain fields, never lose or rename them.

## 0.4.0.dev14 (2026-12-10)

- Test matrix: the matrix check passed 72 of 72 on the GN100, DGX Spark, ThinkPad 20TD and Mac mini M4 (dev13); every box it covers is filled; what is left needs a model server or a hand-made systemd service, and says so.
- `live.json` temperatures rounded to 0.01 C.

## 0.4.0.dev13 (2026-12-10): two bugs found by the matrix check on the GN100

- A command that finished before its systemd scope reported ready (12 ms on the GN100) was taken as a failed launch and the guard paused. It now counts as started, and its own exit code is handed back.
- Return mode never waits for a person: anything that would pause (launch failed, escalation, recovery, idle not confirmed after a non-heat stop) ends the run with exit code 82 and `pause_reason` in `run_result.json`, so the caller holds instead of hanging.

## 0.4.0.dev12 (2026-12-10)

- `validation/matrix_check.sh`: every feature that needs no model server, on one machine, in about 5 minutes (unit tests, crash tests, reading commands, record and report, check-traces, a real-sensor guarded run with live.json, every stop path with its exit code 77, 78, 80, 81, and the 0.25 s readings). Safe beside running work. Prints a RESULTS block for the test matrix.

## 0.4.0.dev11 (2026-12-10)

- Plain `heatguard` prints an overview of every command, grouped, with examples (it was an argparse error). Every command's `--help` has a one-line meaning and an example; `heatguard run` with no command says how to give one.

## 0.4.0.dev10 (2026-12-10)

- GB10: the stop hold is 3 s by default (`stop_hits` 4, was 2). On 199 running hours of GN100 traces with the 95 C ceiling: 12 stops instead of 24, every reading of 95 C or more still stopped at once. A-LEMS E3 no longer needs to override it.

## 0.4.0.dev9 (2026-12-10)

- `api.levels()` and `heatguard levels`: this machine's stop, warning, ceiling and start levels with the source of each, at any time, so a caller logs the limits that applied instead of fixing numbers itself.

## 0.4.0.dev8 (2026-12-10)

- Fans, CPU throttle counters and memory are read at most once per second (real time): on the Mac each read starts `vm_stat`, and per-tick reads made the test suite take 3.5 minutes on the ThinkPad and the Mac. The memory floor still checks every second.
- README and test matrix brought up to date for 0.4, with the Dec 10 results on all four machines.

## 0.4.0.dev7 (2026-12-10): for callers (A-LEMS 46.12)

- The hard ceiling has its own exit code in return mode: 81, `ended_by: "hard_ceiling"` (before: 77 with `stop_reason: "hard_ceiling"`).
- `api.hottest_now()`: one reading with the watchdog's sensors and rule, at any time, with or without a run.
- The `api` functions and their fields are stable within 0.4 from this version (fields may be added, never renamed or removed).
- Temperatures in logs, reports and wait-cool are rounded to 0.01 C.

## 0.4.0.dev6 (2026-12-10): the rest of the improvement spec (items 4 to 8, 11, 12)

- Item 11: within 10 C of the stop level readings come every 0.25 s instead of every second (`fast_tick_s`, `fast_within_c`), in `run` and `record`.
- Item 4: fan speeds from hwmon where they are real (`fan_<name>_rpm`); GB10 (acpi_fan always reads 2) and Mac (needs SMC) say "not readable".
- Item 2 (rest): the kernel's CPU thermal throttle counters on x86 Linux (`cpu_throttle_count`, event `cpu_throttle`).
- Item 5: the samples file is forced to disk every 5 s (still flushed every row).
- Item 6: a report per session (`report_<session>_<id>.txt` and `report` in the summary): hours, hottest and sensor, stops and paused time, warnings, GPU slowdowns by label, CPU throttling, lowest free memory, missing readings, what cannot be read, one time line; `heatguard report <summary.json>`.
- Item 7: every platform reports the same capabilities list (fan, GPU slowdown, CPU throttle, memory) and the same report; the Mac's no-reading stop is 3 s like the others.
- Item 8: memory guard. `heatguard mem-check` / `api.memory_check()` refuses a model server that would not fit (GB10: weights at most 65 GB, total at most 110 GB); free memory below `memory_floor_gb` (GB10 8 GB) stops the command cleanly (event `memory_low`; exit code 80 with `after_heat_stop: "return"`).
- Item 12: documented as built (3 s no-reading stop on every platform; the keeper stops the command when the watchdog dies or hangs).
- The recording log says "firmware PROCHOT flag 1" instead of "PROCHOT on": on GB10 the flag reads 1 even at idle and is not a sign of throttling.

## 0.4.0.dev5 (2026-12-10): items 2 and 3, the GPU's own slowdowns, labelled

- Every reading records why the GPU runs below its requested clock (NVIDIA clocks event reasons) and labels it `power`, `heat` or `other`: events `gpu_slowdown_started` / `gpu_slowdown_ended` (with duration), CSV columns `gpu_slowdown` and `gpu_slow_<reason>_us`, `gpu_slowdown` in live.json.
- Exact seconds slowed per reason and label in the summary (`gpu_slowdown_s`), from the GPU's microsecond counters; a slowdown between two readings is still counted, and a heat slowdown shorter than a reading gets its own event (`gpu_heat_slowdown_brief`).
- Older drivers without these fields: heatguard asks once, then reads the rest as before.

## 0.4.0.dev4 (2026-12-10): phase 2, a live watch any program can ask

- `live.json` (run) and `live_record.json` (record), rewritten on every reading in the run folder; `heatguard live`; `heatguard.api` with `live_status()`, `wait_until_cool()` and `estimate()` as the stable Python interface for any program.
- Warning 3 C below the stop level (`warn_margin_c`, `warn_rearm_s`): event `near_stop_level`, `near_stop` in live.json. A warning only; the stop rules are unchanged.
- Power forecast, watch only (setting `forecast`; GB10 fitted from the record trace): event `forecast_alarm` when GPU and CPU power say the stop level comes within 20 s while the reading is still below the warning level. Never acts.
- `heatguard estimate --gpu-w W --cpu-w W`: where an average power settles, and whether settled + 6 C stays below the stop level.
- `analysis/`: `fit_heat_formula.py` (the formula and the look-ahead test, record trace) and `compare_alarms_traces.py` (warning methods on the supervisor traces: 217 climbs past 90 C, 62 past 92 C, 199 running hours; a 3 C margin warns of 74 % of climbs past 92 C at about 2 false warnings per running hour, the temperature trend does no better).

## 0.4.0.dev3 (2026-12-10)

heatguard guards the machine; the caller decides what to run (A-LEMS from E3 on):
- `after_heat_stop: "return"`: after a heat stop and the idle check, `heatguard run` ends instead of cooling and restarting, with its own exit code: 77 heat stop, 78 sensor loss, 79 heat stop with idle unverified. `start_gate: false` starts the command at once (the caller gates).
- `heatguard wait-cool --max-c X --hold-s Y` and `heatguard.cool.wait_until_cool()`: "cool enough?" with the watchdog's sensors and rule; an unreadable sensor is never cool; logs every 30 s; never times out unless asked (exit 124).
- A command that ends by itself is recorded and handed back: `heatguard run` returns the command's own exit code (no pause); `workload_exited` and the new `run_result.json` / `run_ended` carry the code, the signal and the last 20 output lines.
- The command's output (stdout and stderr) is appended to `workload_output.log` in the state folder, never overwritten, with a header at each start.
- `heatguard replay` is now `heatguard check-traces`; a wrong path gives a clear message.
- macOS: the boot id comes from `kern.bootsessionuuid`, so process ids from before a restart are never signalled (found by the test suite on the Mac mini).
- `docs/WHY_HEATGUARD.md` opens with how heatguard was born.

## 0.4.0.dev2 (2026-12-10): phase 1 of the improvement spec

- Hard ceiling (`hard_ceiling_c`): one reading at or above it stops at once. GB10 95 C; x86 the CPU's published limit minus 5 C; Mac 100 C.
- The stop hold is counted by the clock, not by consecutive rows: a missing reading no longer resets it. On Dec 5, 01:46 the GN100 went 84.5 -> 96.6 C in 4 s with one row missing and no stop fired; the new rule stops at 01:46:36 at 95.6 C (ceiling).
- `over_stop_level` event for every reading at or above the stop level, with the time held; `stop_rule` names the rule that fired (`hold` or `ceiling`).
- `heatguard replay`: runs heatguard samples and A-LEMS supervisor traces through the stop rule, episode by episode, with the recorded rule and the real outcome beside it.
- Replay of the 43 GN100 traces (Nov 30 to Dec 10, 203 h): 71 episodes at or above 92 C while work ran; heatguard 0.4 stops 24 (0.12 per hour of work), the rules used then 4; four readings at or above 95 C went uncaught (Nov 30, Dec 2, Dec 4, Dec 5); 23,860 missing rows (about 3 %).

## 0.3.3 (2026-12-04)

For readers of heatguard's files (A-LEMS `alems validate thermal`, `docs/INTERFACE.md`; format stays 1):
- The first event of every session (`watchdog_started`, `record_started`) names `heatguard_version` and `platform`, so the version is known even when a crash or power cut leaves no summary.
- The summary names `platform` and the throttle rule in force (`clock_throttle_mhz`, `clock_check_util_pct`).
- `docs/INTERFACE.md`: where the levels in force live (the run's files, not the platform profile) and which field is the contract version (`format`) and which the program version (`heatguard_version`).

## 0.3.2 (2026-12-02)

- Mac: the idle check allows 25 % CPU (a Mac mini M4 at rest runs 11-15 %; 10 % failed at random).
- `status`, `resume` and `cancel` recognise the machine, like the other commands.
- `show`: long lists (24 Mac die probes) are summarised in the header; the peak line shows the hottest five.
- `docs/PLATFORMS.md`: install, use and coverage for GB10, Intel x86 and Mac in one page; README and user guide point to it.
- Test matrix: the ThinkPad full cycle (3 stops, 2 verified idles and restarts, escalation pause) and the Mac results of Dec 2.

## 0.3.1 (2026-12-02)

New
- Mac: die temperatures in degrees through IOHIDEventSystemClient (ctypes; no root, no helper to compile). The die probes decide; other on-chip probes and the SSD are recorded; calibration constants (tcal) are ignored. Stop at 95 C (inferred: Apple publishes no limit) or at pressure "serious" (the pressure level is a component with its own limit, 2). Machine name from `hw.model` (e.g. Mac16,10). Built from a Mac mini M4 read of 40 sensors.
- `heatguard run` and `baseline` recognise the machine by themselves, like `show`, `probe` and `record`.

Changed
- PROCHOT is shown as a neutral firmware flag, never as an alarm: on the GN100 it reads 1 even at idle.
- `show` says CPU, not GPU, when the power figure is the CPU's (x86 without NVIDIA, Mac); the header names what the hottest sensor is (no stray comma); ThinkPad embedded-controller channels have meanings.

Fixed
- The colour `show --watch` closed at once on macOS: it now redraws in the normal screen, where any error stays visible.
- No false warning "stops will pause" on machines that check idle from the CPU.

## 0.3.0 (2026-12-02)

New platforms
- `heatguard-x86`: Linux on Intel x86 (coretemp). The CPU package and cores decide; the stop level is derived from the CPU's own published critical limit minus 10 C (90 C at TjMax 100 C; 90 C when unreadable), start and resume 30 C below the limit; the SSD stops at its own warning limit. Built from a Lenovo ThinkPad 20TD read.
- `heatguard-mac`: macOS on Apple Silicon. The deciding reading is the macOS thermal pressure level (NSProcessInfo, no root, no extra package): stop at 2 (serious), start and resume at 0 (nominal). Built from a Mac mini M4 read.

New in the core
- Platform matching by hardware (`identity.requires`: os, arch, hwmon devices) as well as by model name.
- Values derived from a published limit (`from_limit` in a profile), with the limit named in the provenance.
- `idle_power_source: "cpu"`: CPU utilisation (Linux /proc/stat, macOS ps) and package power (RAPL) when readable; the idle check then accepts utilisation alone and says so.
- Expected hwmon devices (`expected_hwmon`), zone labels by type (`zone_type_labels`), and component channels outside the valid range marked invalid (a laptop's unused channels read 0 C).
- `nvidia_gpu: "auto"`: no GPU row on a machine without an NVIDIA card.

## 0.2.6 (2026-12-02)

New
- `heatguard record [--out DIR] [--duration S]`: records only, beside any batch. One CSV row per second, change events (`prochot_active` / `prochot_cleared`, `clock_throttled` / `clock_recovered`, alias and component events), `record_started` with the guarded set, and a summary at the end. No lock, no workload, never acts. For logging PROCHOT during runs that heatguard does not supervise.
- `docs/INTERFACE.md`: the file contract for other programs (A-LEMS): folders, every event kind and field, CSV columns, summary, state, times, ids, sensor roles.
- Every event carries `wall_ns`, `mono_ns` (integer nanoseconds) and `format` (1); CSV rows carry `wall_ns`; `state.json` and the summary carry `format`.
- `show`: when the platform expects spark_hwmon but the machine lacks it (e.g. a DGX Spark without the module), one grey line says so in place of the power panel; platforms that never have it show nothing.
- `show`: NVIDIA's own GPU temperature in the header (recorded only).

Changed
- PROCHOT wording: "the chip is being throttled (heat or power limit)". The module documents it as thermal throttle status, but the GN100 showed it on at 70.7 C with 130.9 W drawn, so the cause is not certain.
- The watchdog's change detection (aliases, components, PROCHOT, clock) moved to `signals.py`, shared with `heatguard record`; behaviour unchanged.

Fixed
- Compact `show --watch`: the empty "RECORDED ONLY" heading no longer takes the last rows.
- Header: "zone0, package max (...)" instead of nested brackets.
- README: the caption of the `show` preview now states which values come from which sensor read (the 0.2.4 correction had not been applied).

## 0.2.5 (2026-12-02)

Fixed
- `show --watch` in a window shorter than the full screen cut off its bottom (on the GN100: the SSD rows and the whole power and status panel). It now switches to a compact view when the full one does not fit: power and status right under the header, each physical point on one row with a `copies` column (how many copies, and how far apart they read; yellow when 2 C or more), the 14 rails three to a row. A single `show` (no `--watch`) scrolls, so it stays full.

## 0.2.4 (2026-12-02)

New
- spark_hwmon support (the optional `spbm` kernel module; on our machines installed on the GN100, not the Spark): 14 power rails, 4 energy counters, PROCHOT, the power-limit level and `tj_max_c` read every second, written to the CSV (`power_<rail>_w`, `energy_<counter>_j`, `prochot`, `pl_level`, `tj_max_c`) and shown by `heatguard show` with their meanings.
- Events `prochot_active` / `prochot_cleared` (the chip throttling itself for heat starts and ends). Setting `prochot_stop` (default false) stops the batch while PROCHOT is on.
- GPU clock: read by NVML and `nvidia-smi`, in the CSV (`gpu_clock_mhz`) and `show`. Events `clock_throttled` / `clock_recovered` below `clock_throttle_mhz` under load (`clock_check_util_pct`, default 50 %); GB10 profile: 1400 MHz.
- `summary_<session>_<watchdog>.json` when the watchdog ends: peak of each physical point, peak power per rail, PROCHOT seconds, lowest GPU clock under load, stop reasons, verified idles, versions, floor and levels.
- `show --watch`: peak of each physical point since `show` started.
- `heatguard show` in colour on a terminal: a headroom bar to the stop level, temperatures green / yellow / red by headroom, role badges, copies dimmed under their point, a power panel with bars and a red PROCHOT badge, `THROTTLED` beside a low GPU clock; `--watch` redraws in place. `--plain`, a pipe or `NO_COLOR` gives the plain screen. New dependency: `rich>=13` (installed automatically); only `show` imports it, and a test checks that no safety module does.
- `gpu_kit.sh`: prints the time by which the full cycle ends, and a progress line every 30 s (state, hottest sensor, stops, time left).
- `docs/WHY_HEATGUARD.md`: common approaches and how heatguard relates; credits to sparkview and spark_hwmon.

Fixed
- A component limit outside 1-150 C is a placeholder, not a published limit (the GN100 SSD's sensors 1 and 2 write 65535 K, shown as 65261.85 C).
- `show` sets quiet logging before anything loads, so no log line appears above the table.
- Wording: the `spbm` channels come from the spark_hwmon kernel module, not the firmware.

Measured
- DGX Spark, heavy load (16 streams): 5 stops, 4 verified idles, 4 restarts; rise 1.0-1.26 C/s at the stop; detection 1.5-2.1 C above the level.
- GN100: network ports publish a critical limit of 105 C (recorded, never stop); PROCHOT 1 and power-limit level 1 seen at 79.7 C, GPU 50.4 W / 96 %, during a batch.

## 0.2.3 (2026-12-02)

New
- `heatguard show [--watch N]`: every sensor in a table, like `nvidia-smi`: the file it reads, what it measures in plain words, temperature, its own limit and its role; each physical point with its copies underneath; no settings needed on a GB10 (`show` and `probe` recognise the machine).
- GB10 profile: plainer zone meanings and a meaning for the firmware `dla` channel.

## 0.2.2 (2026-12-02)

New
- `sensors_guarded`: the first event of every run states which sensors decide (and the physical points they cover), which components are judged against their own limit (stop or record), and which sensors are only recorded, with the reason. `heatguard probe` prints the same.
- Components are judged against their own warning limit (hwmon `max`, e.g. NVMe WCTEMP) when published, else their critical limit (`crit`). `component_stop_devices` lists the device kinds that stop the batch (GB10 profile: `nvme`). Replaces `component_stop`.
- `validation/analyse_stops.py`: per stop, the temperature at detection, overshoot above the stop level, rise rate before the stop, peak afterwards and cooling time.

Changed
- GB10 profile: floor slope limit 0.1 C/min (was 0.2), matching the A-LEMS pre-idle stability rule.
- `validation/gpu_kit.sh`: the full-cycle check is judged by its events (stops, verified idle, restarts) and ends after `STOPS_WANTED` stops, a pause (reported with its reason) or `CYCLE_S`; load and margin are settable; a per-stop table is printed.

Fixed
- `validation/stop_delay.py` wrote progress lines into its JSON output, so the kit reported a failure for a run that had stopped (found on the DGX Spark: the GPU was idle 1.16 s after the client was killed).

## 0.2.1 (2026-12-01)

Fixed
- `floor_settle_s` may be 0 ("the server has already settled"); 0.2.0 refused it, so the GPU kit's baseline step could not start (found on the DGX Spark).
- `validation/gpu_kit.sh` reports the real error line when a step fails, instead of a generic message.

## 0.2.0 (2026-12-01)

New
- Platform profiles with provenance and evidence for every value, validation status (`validated`, `provisional`, `observe-only`), expected sensors, aliases, valid range; platform packages found through the `heatguard.platforms` entry point.
- `heatguard-gb10` (in `packages/heatguard-gb10`): the 7 ACPI zones, the firmware `spbm` channels (hundredths of a kelvin) and the hwmon copy of the zones as aliases; identified by the GPU name. DGX Spark (no `spbm`) supported.
- Generic observe-only profile for unknown machines: probe and recording work, protection refuses.
- Linux readers for thermal zones and hwmon; GPU temperature, power and utilisation from NVML or `nvidia-smi`; power from a named hwmon channel (`idle_power_source`).
- Hardware-verified stopping: GPU power within the loaded-idle band and utilisation near 0 for `idle_hold_s`; optional engine check on any Prometheus metrics page (vLLM, SGLang). Restarts after cooling no longer need a person.
- Start level from the loaded-idle floor (`start_mode: floor`): after `floor_settle_s`, a flat window sets start and resume levels, capped, with refusal above `floor_max_c`. `heatguard baseline` measures it alone.
- The deciding sensor in every `start_rule_met`, `stop_rule`, `resume_rule_met` event and the status line.
- Components (NVMe, network, Wi-Fi) recorded and judged against their own critical limits (`component_hot`; stop only with `component_stop`).
- Alias disagreement events.
- Rate-of-rise rule, present and off until calibrated.
- 1 s CSV of every sensor, converted and raw (`samples_<session>_<watchdog>.csv`).
- `validation/gpu_kit.sh`, `validation/load_client.py`, `validation/stop_delay.py`: GPU tests with any OpenAI-compatible server.

Changed
- `probe` reports platform, profile status, refusal reason, aliases, GPU and settings provenance.
- Settings: profile values sit under the operator's; the provenance of every value is kept in the state file.

## Unreleased

Docs
- `docs/THE_WHOLE_IDEA.md`, `docs/USER_GUIDE.md`, `docs/DEVELOPER_GUIDE.md`, `docs/TEST_MATRIX.md` (GN100 and DGX Spark results of Dec 1, 2026); documentation table and key features table in the README.

## 0.1.0 (2026-12-01)

First release: the crash-safe watchdog core.

New
- Watchdog with explicit states (WAIT_START, RUNNING, STOPPING, VERIFY_IDLE, COOLING, PAUSED_ALERT, CANCELLED, DONE) and a fixed list of allowed moves; it never pauses, cancels or finishes while a workload process is alive.
- Keeper process: stops the workload when the watchdog dies (parent-death signal, plus a parent check) or hangs (heartbeat unchanged for `keeper_stale_s`).
- Workload in its own process group; inside a systemd user scope when one can be created (probed), with the cgroup kill switch for forced stops. Process identity checked by group, session and start time, so a reused process id is never signalled.
- One watchdog per machine (kernel file lock); a lock left by a dead watchdog is reported and triggers recovery.
- Recovery on start: a surviving workload is stopped, then PAUSED_ALERT; automatic resumption only when allowed by settings and after the cool-down and start rules. Processes from an earlier boot are never signalled.
- Atomic state file flushed to disk; append-only event log with watchdog id and sequence number; heartbeat every tick with a fresh or stale reader.
- Minimal absolute rules: start hold, stop on consecutive readings, resume hold, sensor loss, escalation, restart ceiling. All durations on the monotonic clock.
- Idle verification interface with a placeholder that never counts as verified.
- Process layer for Linux (/proc) and macOS (ps).
- Commands: `run`, `status`, `resume`, `cancel`, `probe`. Settings from a file, environment and command line; thermal values have no defaults.
- Sensor sources: a file source for tests, and an adapter for the A-LEMS sensor reader (`integrations/`).
- `validation/acceptance.sh`: crash tests on a real machine without GPU work.
