# Changelog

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
