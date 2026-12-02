# heatguard developer guide

For people who build on heatguard: write a sensor source, run the watchdog from their own harness, or change the code. Read [THE_WHOLE_IDEA.md](THE_WHOLE_IDEA.md) first.

## 1. The code in one table
Everything is in `python/heatguard/`. The watchdog and every safety path use the standard library only; `display.py` (the colour screen of `show`) uses [rich](https://github.com/Textualize/rich), which pip installs with heatguard, and a test checks that no safety module imports it.

| module | job |
|---|---|
| `watchdog.py` | the state machine: start, rules every tick, recovery, state file, events |
| `states.py` | the eight states and the allowed moves between them |
| `rules.py` | the rules as small classes with no input or output: hold timers, stop counter, sensor monitor, escalation |
| `keeper.py` | the helper process that stops the job when the watchdog dies or hangs |
| `workload.py` | starts the keeper (inside a systemd scope when possible), signals and inspects the job |
| `processes.py` | finds the job's processes: `/proc` on Linux, `ps` elsewhere (macOS) |
| `lock.py` | one watchdog per machine |
| `statefile.py` | all-or-nothing JSON files, flushed to disk |
| `heartbeat.py` | the heartbeat file and its fresh/stale reader |
| `events.py` | the append-only event log |
| `sensors.py` | the sensor interface, the file source and the test source |
| `linux.py` | reads thermal zones and hwmon temperature and power channels; unit conversions |
| `gpu.py` | GPU temperature, power and utilisation (NVML or `nvidia-smi`); the power source for the idle check |
| `profiles.py` | platform profiles, platform discovery and identification, the profile sensor source |
| `policy.py` | alias checks, component limits, the rate-of-rise rule, the loaded-idle floor |
| `parts.py` | builds sensors, power reader and idle verifier from settings; the protection check |
| `record.py` | the 1 s CSV |
| `idle.py` | the idle-verification interface and its placeholder |
| `settings.py`, `defaults.json` | settings from file, environment and command line |
| `clock.py` | the real clocks and a fake clock for tests |
| `cli.py` | the `heatguard` command |

No module imports any outside project. A harness talks to heatguard only through settings, files and the classes below.

## 2. The state machine
```
WAIT_START ──start rule──▶ RUNNING ──stop rule──▶ STOPPING ──▶ VERIFY_IDLE ──▶ COOLING ──resume rule──▶ WAIT_START
                              │                                    │
                              └── exit 0 ──▶ DONE                  └── unverified / paused stop ──▶ PAUSED_ALERT
any state ──▶ PAUSED_ALERT or CANCELLED (after the job has stopped);  PAUSED_ALERT ──operator resume──▶ WAIT_START
```

The allowed moves are listed in `states.TRANSITIONS`; any other move raises `IllegalTransition`. One extra rule is enforced in `Watchdog._enter`, the only place the state changes: **it refuses to enter `PAUSED_ALERT`, `CANCELLED` or `DONE` while any job process is alive.** It stops the job first. Every `_enter` resets the hold timers, rewrites the state file and appends a `transition` event.

Each tick (`Watchdog.tick`):
1. read the sensors (an exception counts as "no reading", never as "cool");
2. handle a request file (`resume`, `cancel`) or a cancel signal;
3. run the handler for the current state;
4. write the heartbeat.

Stopping does not block: `STOPPING` sends SIGTERM once, then each tick checks whether the job is gone, and sends SIGKILL (plus the cgroup kill switch) after `stop_grace_s`. The heartbeat keeps beating while it waits, so the keeper never mistakes a slow stop for a dead watchdog.

## 3. Crash safety in detail

**The keeper.** `Launcher.launch` starts `python -m heatguard.keeper ... -- <job>` in a new session, so the keeper's process id is also the process group id and session id of the job. Inside a systemd scope when `systemd-run --user --scope` works (probed with a harmless command at start, not assumed). The keeper:
* asks the kernel for a signal when its parent dies (`prctl(PR_SET_PDEATHSIG)`, Linux), and also checks its parent id every `keeper_poll_s` (all systems);
* watches the heartbeat counter; unchanged for `keeper_stale_s` means a hung watchdog;
* on either, sends SIGTERM to the job, waits up to `stop_grace_s`, then SIGKILL and, in a scope, the cgroup kill switch;
* refuses to start the job if the watchdog is already gone;
* passes the job's exit code back (75 when the keeper itself stopped the job).

**Process identity.** Process ids are reused by the kernel. A process counts as part of the job only when its process group **and** session equal the keeper's id **and** it started no earlier than the keeper (`processes.ProcessTable.group_members`). Zombies (finished, not yet collected) are ignored. In a scope, the scope's cgroup list is added. Signals go only to this checked list, never blindly to a group id.

**The lock.** `lock.InstanceLock` uses `flock`, a kernel lock the operating system releases when its holder dies, however it dies. The file also holds the holder's description. File content present but lock free means the holder died without releasing: `acquire()` returns that description, and the watchdog emits `stale_lock` and runs recovery.

**The state file.** `statefile.atomic_write_json` writes a temporary file, flushes it to disk, renames it over the old one, then flushes the folder. It holds: watchdog id, session id, command, restart command, state, restart count, last stop reason, pause reason, supervision mode, the job's identity (keeper pid, start time and unit, scope name, cgroup path), both clocks, boot id, pid.

**Recovery** (`Watchdog._recover`), when the previous state was not `DONE` or `CANCELLED`, or the lock was stale:
1. restart count and session id are carried over;
2. a job from an earlier boot (different boot id) is never signalled: its process ids now belong to others;
3. a surviving job is stopped (`recovery_survivor`), otherwise `no_survivor`;
4. `VERIFY_IDLE`, then `PAUSED_ALERT`, unless `recovery_auto_resume` is set **and** idle is verified, and then only through `COOLING` (the resume rule) and `WAIT_START` (the start rule);
5. a state file that cannot be read counts as doubt and also ends in `PAUSED_ALERT`.

**Clocks.** Every duration uses `clock.monotonic()`. Wall time is only written into records. The heartbeat stores monotonic time, which all processes on one boot share, plus the boot id.

## 4. Write a sensor source
A sensor source is a class with `_read()` returning a list of `Reading`s. heatguard calls `read()` (which calls `_read()` and remembers the result) and `hottest()` once per tick.

```python
# my_sensors.py
import time
from heatguard.sensors import FAILED, FRESH, INVALID, Reading, SensorSource


class ThermalZones(SensorSource):
    """Every /sys/class/thermal zone of one type, in degrees Celsius."""

    def __init__(self, options):
        SensorSource.__init__(self)
        self.zone_type = options.get("type", "acpitz")

    def _read(self):
        import glob
        now = time.monotonic()
        out = []
        for zone in sorted(glob.glob("/sys/class/thermal/thermal_zone*")):
            name = zone.rsplit("/", 1)[-1]
            try:
                if open(zone + "/type").read().strip() != self.zone_type:
                    continue
                value = int(open(zone + "/temp").read()) / 1000.0
            except (OSError, ValueError):
                out.append(Reading(name, None, FAILED, now))
                continue
            quality = FRESH if 1.0 <= value <= 150.0 else INVALID
            out.append(Reading(name, value if quality == FRESH else None, quality, now))
        return out
```

Settings:
```json
"sensor_source": "my_sensors:ThermalZones",
"sensor_source_path": "/home/me/heatguard_plugins",
"sensor_source_options": {"type": "acpitz"}
```
`sensor_source_path` is a folder added to Python's search path, so the class can live outside heatguard. Check it with `heatguard probe --settings ...`.

Rules for a source:
* `temp_c` is a number only when `quality` is `"fresh"`; otherwise `None`. Never report a missing value as 0.
* Qualities: `fresh`, `stale`, `invalid` (a number in the wrong unit or range), `failed` (could not read), `unavailable`.
* `_read()` may raise: the watchdog counts that as a failed read and keeps going.
* Read fast: the watchdog reads once per tick.

The A-LEMS adapter in `integrations/alems_sensor_limit.py` is a full example over a real reader.

## 4b. Add a platform
A platform is a small package with a profile file and one entry point, like `packages/heatguard-gb10`:

```toml
[project.entry-points."heatguard.platforms"]
myboard = "heatguard_myboard:platform"     # returns {"name": "myboard", "profile_path": ".../myboard.json"}
```

The profile (see `gb10.json`) gives:
* `identity`: GPU names, DMI product names or device-tree models that mean "this machine";
* `chip_sensors`: thermal zone types, `expected_zones` (missing one refuses protection when `missing_policy` is `refuse`), zone labels, hwmon devices with their unit and `aliases` (channel -> zone it repeats), `valid_range_c`;
* `components.ignore`: hwmon devices not to record;
* `values`: any setting, each as `{"value", "provenance", "reason", "date", "source"}`;
* `validation_status`: `provisional` until the platform passes the validation gate; `observe-only` never protects.

## 5. Write an idle verifier
`idle.IdleVerifier` has two methods: `start(now)` once when the job has stopped, then `poll(now)` every tick, returning `None` while checking and an `IdleResult(verified, note)` when done. `HardwareIdleVerifier` (the default) checks GPU power against the loaded-idle reference plus a band and utilisation against a maximum, for `hold_s`, within `timeout_s`; an optional `EngineCheck` reads counters from any Prometheus metrics page. `PlaceholderIdleVerifier` waits and always answers `verified=False` (tests).

## 6. Run heatguard from a harness
**As a separate process (recommended).** Start `heatguard run --settings ... -- <your batch>` and read its files. Before starting protected work, check the heartbeat:

```python
import time
from heatguard.heartbeat import read_heartbeat
from heatguard.settings import load_settings
from heatguard.watchdog import file_paths

settings = load_settings("my_settings.json")
beat = read_heartbeat(file_paths(settings)["heartbeat"], settings["heartbeat_stale_s"], time.monotonic())
if beat.status != "fresh":
    raise SystemExit("no live heatguard watchdog (%s): refusing protected work" % beat.status)
```

The event log (`events.jsonl`) is append-only, and every line carries `watchdog_id` and `seq` (sequence number). The pair is unique, so a harness can read the log more than once without counting an event twice.

**In-process (tests and custom tools).** All parts are injected, so the watchdog runs with fakes:

```python
from heatguard.clock import FakeClock
from heatguard.idle import PlaceholderIdleVerifier
from heatguard.sensors import FakeSensorSource
from heatguard.watchdog import Watchdog
# settings from load_settings(...); launcher: heatguard.workload.Launcher or a fake with the same methods
dog = Watchdog(settings, ["my", "job"], FakeSensorSource({"temp_c": 45.0}), launcher,
               PlaceholderIdleVerifier(settings["idle_placeholder_wait_s"]), FakeClock())
dog.start()
dog.tick()
```
`tests/conftest.py` has a complete fake launcher (`FakeLauncher`) and a test rig.

## 7. Tests
```bash
python -m pytest                 # 65 tests, no hardware, about 10 seconds
bash validation/acceptance.sh    # 6 crash tests on this machine, about 3 minutes
```

| file | covers |
|---|---|
| `test_states_and_files.py` | states, lock (including a really killed holder), state file, heartbeat, events, settings |
| `test_watchdog.py` | the state machine with fake sensors, jobs and clock |
| `test_recovery.py` | recovery, including a real leftover process group |
| `test_keeper.py` | the keeper with real processes: watchdog killed, watchdog hung, exit codes |
| `test_processes.py` | the Linux and `ps` backends agree; reused-pid and zombie rules |
| `test_sensors_and_adapter.py` | the sources and the A-LEMS adapter |

## 8. Rules for changes
* Keep the six promises in [THE_WHOLE_IDEA.md](THE_WHOLE_IDEA.md). A change that weakens one needs a test that shows it still holds.
* No temperature or limit in code: every number comes from settings.
* Python 3.9 compatible, standard library only (rich only in `display.py`), a docstring on every function, failures logged and never silenced, functions short.
* New state moves go in `states.TRANSITIONS` with a test.
* Run both test levels, and add your machine's results to [TEST_MATRIX.md](TEST_MATRIX.md).
