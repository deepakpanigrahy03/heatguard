<p align="center">
  <img src="assets/heatguard-banner.svg" alt="heatguard: thermal safety for long AI workloads" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-blue.svg">
  <img alt="Platform: Linux" src="https://img.shields.io/badge/platform-Linux-informational.svg">
  <img alt="Dependencies: none" src="https://img.shields.io/badge/dependencies-none-brightgreen.svg">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-orange.svg">
</p>

# heatguard

**A watchdog that keeps a machine thermally safe while a long AI workload runs: it starts the work, watches every temperature sensor every second, stops the work before the machine gets too hot, waits for it to cool, and starts it again.**

Small AI machines such as the NVIDIA GB10 systems (DGX Spark, Acer GN100) run long inference batches for hours. When a batch heats the machine past its limit, the machine can cut its own power, and the batch, its data and sometimes the filesystem go with it. heatguard sits outside the workload and stops it first.

## ✨ What it gives you

| | feature | command or setting |
|---|---|---|
| 1 | run any batch under thermal protection, without changing it | `heatguard run --settings FILE -- CMD` |
| 2 | stop before the machine overheats, wait for it to cool, start again | `stop_c`, `resume_max_c`, start level |
| 2a | recognise the machine and read its sensors itself (GB10: 7 ACPI zones, their kernel copies, the spark_hwmon channels when installed, GPU) | `platform: auto`, `heatguard-gb10` |
| 2b | prove the heat source stopped before restarting: GPU power back at loaded idle, utilisation near 0 | automatic (`idle_verifier: hardware`) |
| 2c | start level from the measured loaded-idle floor, not a fixed number | `heatguard baseline`, `start_mode: floor` |
| 2d | name the deciding sensor in every start, stop and resume record | `events.jsonl`, 1 s CSV |
| 2e | state which sensors it guards, at every start | `sensors_guarded` event, `heatguard probe` |
| 2f | protect the SSD that holds your data: stop at the drive's own warning limit | `component_stop_devices` |
| 3 | the job stops if the watchdog dies or hangs | automatic (keeper, systemd scope) |
| 4 | recovery after a crash, before any new work | automatic on restart |
| 5 | one watchdog per machine | automatic (kernel lock) |
| 6 | see the state and whether the watchdog is alive | `heatguard status` |
| 7 | continue after a pause, or end the batch | `heatguard resume`, `heatguard cancel` |
| 8 | check what the sensors report | `heatguard probe` |
| 9 | a plain reason for every pause, with what to do | `pause_reason` in `status`; [User guide](docs/USER_GUIDE.md#5-why-did-it-pause) |
| 10 | a record that survives a power cut, and a 1 s CSV of every sensor | `state.json`, `events.jsonl`, `samples_*.csv` |
| 11 | pause for a person when the machine keeps running hot | `escalation_stops`, `restart_ceiling` |
| 12 | your own temperature source in about 20 lines | `sensor_source: module:Class`; [Developer guide](docs/DEVELOPER_GUIDE.md#4-write-a-sensor-source) |
| 13 | use it from a platform: refuse work when nothing is watching | heartbeat file and event log |
| 14 | crash tests on your own machine, no GPU work | `bash validation/acceptance.sh` |

## 🖥️ `heatguard show`

![heatguard show on an Acer Veriton GN100](assets/show_preview.svg)

*Acer Veriton GN100, from the values our tests use: temperatures from the sensor read of Dec 1, 2026; GPU power, utilisation, power rails, PROCHOT and the zone0 peak from the read of Dec 2, taken during a batch. Green, yellow and red show the headroom to each limit; grey rows are copies of a point already shown.*

## 🌡️ What it guards (GB10)

**These decide** (the hottest valid one is compared with the stop level):

| sensor | what it measures | Acer GN100 | DGX Spark |
|---|---|---|---|
| ACPI zone 0 | package maximum (hottest point of the chip) | ✅ | ✅ |
| ACPI zones 1, 3 | CPU efficiency clusters 0 and 1 | ✅ | ✅ |
| ACPI zones 2, 4 | CPU performance clusters 0 and 1 | ✅ | ✅ |
| ACPI zone 5 | GPU | ✅ | ✅ |
| ACPI zone 6 | SoC | ✅ | ✅ |
| `spbm` channels of the [spark_hwmon](https://github.com/antheas/spark_hwmon) kernel module (optional add-on) | the same 7 points (counted once with their zone) | ✅ module installed | — module not installed |
| hwmon `acpitz` channels | the kernel's copy of the 7 zones (counted once) | ✅ | ✅ |

**These are judged against their own limit:** the NVMe drive (stops the batch at the drive's own warning limit, e.g. 82.85 C on the GN100; a warning event 5 C before), network ports and Wi-Fi (recorded, warning near a published limit, never stop).

**These are recorded and never decide:** NVIDIA's GPU temperature (NVML), which reads about 8 C below ACPI zone 5 on the GN100; the spark_hwmon `dla` channel (another unit, invalid). With spark_hwmon installed, heatguard also records 14 power rails, 4 energy counters, PROCHOT (the chip being throttled; documented by the module as thermal, also seen on at 70.7 C under high power, so heat or a power limit) and the power-limit level every second, and logs when PROCHOT starts and ends.

Every run records the exact guarded set for that machine as its first event (`sensors_guarded`), and `heatguard probe` prints it. A missing expected zone refuses protection; losing every deciding sensor for 3 s stops the work and pauses.

## 🛡️ What it promises

| | promise | how |
|---|---|---|
| 1 | **No unmonitored work.** If the watchdog dies or hangs, the work stops too. | A small keeper process sits with the workload and stops it when the watchdog's heartbeat stops. On Linux the work also runs in a systemd scope, whose process list catches everything it started. |
| 2 | **One watchdog per machine.** | A kernel file lock. A lock left by a watchdog that died is reported, and recovery runs before any work. |
| 3 | **Recovery before work.** | A restarted watchdog reads its state file, stops anything the old one left running, and waits for a person. It never resumes by itself after a crash. |
| 4 | **A sensor that comes back does not restart work.** | Losing a sensor stops the work and pauses. Resuming needs the machine to cool first, then to stay cool for the start time. |
| 5 | **Time cannot be fooled.** | Every wait uses the monotonic clock, which only moves forward. Changing the date never shortens a cool-down. |
| 6 | **Survives a power cut.** | State is written atomically and flushed to disk; every event is appended and flushed at once. |

## 🚀 Start

heatguard is not on PyPI yet. From a clone:

```bash
git clone https://github.com/deepakpanigrahy03/heatguard
cd heatguard
python3 -m venv .venv && source .venv/bin/activate
pip install -e '.[test]' -e packages/heatguard-gb10   # core + the GB10 platform
python -m pytest                      # no hardware needed, about 15 seconds
bash validation/acceptance.sh         # the crash tests on this machine, about 3 minutes, no GPU
heatguard show                                        # every sensor, with what it means
```

Run a workload under the watchdog (GB10, model server loaded and idle for 5 minutes first):

```bash
heatguard run --settings examples/gb10.json -- python my_batch.py
```

## 🧭 Commands

| | command | what it does |
|---|---|---|
| 1 | `heatguard run --settings FILE -- CMD` | run CMD under the watchdog until it finishes or is cancelled |
| 2 | `heatguard status --settings FILE` | the current state and whether the watchdog's heartbeat is fresh |
| 3 | `heatguard resume --settings FILE` | let a paused watchdog continue (it still waits for the cool-down and start rules) |
| 4 | `heatguard cancel --settings FILE` | stop the workload and end the batch |
| 5 | `heatguard probe --settings FILE` | the platform, every sensor, the deciding sensor and the GPU, once |
| 6 | `heatguard baseline --settings FILE` | measure the loaded-idle floor (server loaded, no requests) |
| 7 | `heatguard show [--watch 1]` | every sensor in a colour table, like `nvidia-smi`: file read, plain meaning, temperature, limit, role, headroom bar, power rails and PROCHOT; no settings needed on a GB10 |
| 8 | `heatguard record [--out DIR] [--duration S]` | record only, beside any batch: samples every second, PROCHOT and clock events, a summary; never acts, takes no lock |

Any setting can be overridden: `--set stop_c=90` or the environment variable `HEATGUARD_STOP_C=90`.

## 🔁 States

```
WAIT_START ──start rule──▶ RUNNING ──too hot──▶ STOPPING ──▶ VERIFY_IDLE ──▶ COOLING ──cool──▶ WAIT_START
                              │                                   │
                              └──finished──▶ DONE                 └── not sure the work stopped ──▶ PAUSED_ALERT
```

Any state can go to `PAUSED_ALERT` (a person must look) or `CANCELLED`, always after the workload has stopped. Too many stops in an hour, a lost sensor, a crash recovery or the restart limit all end in `PAUSED_ALERT`, and the restart limit never overrides it.

## ⚙️ Settings

A settings file (JSON, or YAML with PyYAML installed) gives the thermal values. They have **no defaults**: without them heatguard refuses to start.

| setting | meaning |
|---|---|
| `sensor_source` | where temperatures come from, as `module:Class` |
| `start_max_c`, `start_hold_s` | start only after the hottest sensor stays at or below this for this long |
| `stop_c`, `stop_hits` | stop when the hottest sensor is at or above this on this many readings in a row |
| `resume_max_c`, `resume_hold_s` | after a stop, cool to this and stay there this long |
| `sensor_loss_s` | no valid reading for this long counts as a lost sensor |
| `escalation_stops`, `escalation_window_s` | this many stops in this window: pause for a person |
| `restart_ceiling` | the most restarts in one batch |

Examples: [examples/acceptance.json](examples/acceptance.json) (a temperature in a text file, for tests) and [examples/gb10_with_alems.json](examples/gb10_with_alems.json) (GB10 sensors through the A-LEMS reader). The GB10 values were measured on one machine after cleaning its air intake: they are provisional operating values for that machine, **not a vendor specification and not a guaranteed safe limit**.

## 📁 Files it writes

| file | where | content |
|---|---|---|
| `state.json` | `state_dir` (disk) | current state, workload identity, restart count |
| `events.jsonl` | `state_dir` | one event per line, with watchdog id and sequence number |
| `keeper_events.jsonl` | `state_dir` | what the keeper did |
| `heartbeat.json` | `run_dir` (memory) | a counter and the time, rewritten every second |

## 🧪 Status of this release (0.2.2)

Tested on a DGX Spark (Dec 2, 2026): GB10 recognised; loaded-idle floor measured; vLLM stops generating 1.16 s after its client is killed; 10 real thermal stops with the deciding sensor named, 10 hardware-verified idles and 9 automatic restarts. One open point for the real stop level: on a fast climb the stop fires 0.6 to 2.8 C above the stop level (two readings, one per second), so the GB10 stop level and the rate-of-rise rule will be set from heavy-load measurements.

New in 0.2.0: its own GB10 sensor readers and platform profile (`heatguard-gb10`), hardware-verified stopping (so restarts after cooling need no person), the start level from the measured loaded-idle floor, the deciding sensor in every record, and a 1 s CSV. Crash safety from 0.1.0 is unchanged.

The GB10 profile is **provisional**: its values come from one GN100 and have not passed the validation gate, so protection needs `allow_provisional: true`. Still to come: durable recording joined with energy data, calibration and the validation gate per platform, then PyPI.

## 📚 Documentation

| read this | if you want to |
|---|---|
| [The whole idea](docs/THE_WHOLE_IDEA.md) | understand everything in one read: start here |
| [User guide](docs/USER_GUIDE.md) | install, write settings, run a batch, read pause reasons |
| [Developer guide](docs/DEVELOPER_GUIDE.md) | write a sensor source, use heatguard from a harness, change the code |
| [Test matrix](docs/TEST_MATRIX.md) | see every test on every machine; add yours |
| [File interface](docs/INTERFACE.md) | read heatguard's records from another program (A-LEMS): files, fields, times, ids |
| [Why heatguard](docs/WHY_HEATGUARD.md) | common approaches (hardware protection, monitors, policy engines, scripts) and how heatguard relates |
| [Contributing](CONTRIBUTING.md) | report results from your machine, or change the code |

## 📦 Requirements

Linux, Python 3.9 or newer, no other packages. A systemd user session is used when present. macOS runs the core but has no sensor backend yet.

## 📖 Cite

See [CITATION.cff](CITATION.cff).

## License

MIT. Copyright (c) 2026 MANTRA Labs.
