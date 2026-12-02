# Changelog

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
