# Platforms: install, use and coverage

heatguard has one core package (`heatguard`) and one package per platform. The platform package tells the core which sensors exist on that kind of machine, what each one means, which ones decide a stop, and where the stop level comes from. Install the core plus the package for your machine. Every command then recognises the machine by itself; no settings file is needed to start.

## Coverage

| | NVIDIA GB10 | Intel x86 | macOS, Apple Silicon | anything else on Linux |
|---|---|---|---|---|
| package | `heatguard-gb10` | `heatguard-x86` | `heatguard-mac` | core only |
| machines | DGX Spark, Acer Veriton GN100, other GB10 systems | Linux on x86_64 with Intel's `coretemp` driver: laptops and desktops | Mac mini, MacBook, iMac, Mac Studio with M-series chips | any |
| recognised by | GPU name "NVIDIA GB10" | Linux, x86_64, `coretemp` present | macOS | no profile matches |
| decides a stop | 7 ACPI zones (+ kernel and spark_hwmon copies) | CPU package and each core | every die probe (`tdie`; 24 on an M4) | nothing: records only |
| stop level | 92 C (measured on GN100) | the CPU's published critical limit minus 10 C (90 C at TjMax 100 C) | 95 C (inferred: Apple publishes no limit), or pressure "serious" | none |
| components with their own limit | SSD stops at its warning limit; network ports, Wi-Fi recorded | SSD stops at its warning limit; Wi-Fi, embedded controller recorded | pressure level stops at "serious"; SSD and other probes recorded | recorded |
| proof the workload stopped | GPU power and utilisation back to the loaded-idle level | CPU utilisation (and package power when RAPL is readable) | CPU utilisation (at most 25 %; a Mac at rest runs 11-15 %) | |
| extra signals | spark_hwmon (optional): 14 power rails, energy, PROCHOT flag | | thermal pressure level | |
| fan | not readable: `acpi_fan` always reads 2 (a level, not a speed) | readable where the machine has a hwmon fan (ThinkPad: `thinkpad` fan1) | not readable yet (needs the SMC interface) | any hwmon fan |
| chip slows itself (recorded) | GPU clock event reasons with microsecond counters, labelled power / heat | kernel CPU thermal throttle counters; GPU reasons if an NVIDIA card is present | none readable | kernel counters where present |
| memory guard | free-memory floor 8 GB; start check: total at most 110 GB, weights at most 65 GB | readable; no default floor (set `memory_floor_gb`) | readable (vm_stat); no default floor | readable on Linux |
| needs root | no | no | no | no |
| status | provisional | provisional | provisional | |
| proven on | DGX Spark: 15 real stops (light and heavy load), crash tests; GN100: sensors, `show`, `record` | ThinkPad 20TD: 3 real stops, 2 verified idles and restarts, escalation pause, crash tests | Mac mini M4: 40 sensors read, real stops and idle check | |

"Provisional" means the values come from our own machines and have not passed a validation gate on others, so protection needs `allow_provisional: true` (`--set allow_provisional=true`). Reading (`show`, `record`, `probe`) works without it.

Not covered yet: AMD x86 (`k10temp`), Windows, other ARM boards. On those, heatguard records but never stops anything, and says so.

## Install

Python 3.9 or newer. heatguard is not on PyPI yet, so install from GitHub.

**From a clone** (to run the tests, or to change the code):
```bash
git clone https://github.com/deepakpanigrahy03/heatguard
cd heatguard
python3 -m venv .venv && source .venv/bin/activate     # in every new terminal
pip install -e . -e packages/heatguard-gb10           # GB10
pip install -e . -e packages/heatguard-x86            # Intel x86 Linux
pip install -e . -e packages/heatguard-mac            # Mac
```

**Without a clone:**
```bash
python3 -m venv hg && source hg/bin/activate
pip install "git+https://github.com/deepakpanigrahy03/heatguard"
pip install "heatguard-gb10 @ git+https://github.com/deepakpanigrahy03/heatguard#subdirectory=packages/heatguard-gb10"
# for x86 or Mac, replace gb10 with x86 or mac in both places
```

Optional, GB10: `pip install nvidia-ml-py` (faster GPU readings than `nvidia-smi`), and the [spark_hwmon](https://github.com/antheas/spark_hwmon) kernel module for power rails (needs Secure Boot off).

Check the install:
```bash
heatguard show                    # recognises the machine, lists every sensor
python -m pytest                  # from a clone: no hardware needed, about 15 s
bash validation/acceptance.sh     # from a clone, Linux: crash tests, about 3 min
```

## Use (the same on every platform)

| command | what it does |
|---|---|
| `heatguard show [--watch 1]` | every sensor with its meaning, temperature, limit and role; `--watch` refreshes |
| `heatguard record [--out DIR]` | records every second beside any batch; never acts |
| `heatguard run --set allow_provisional=true -- <your command>` | runs the command under the watchdog: stops it at the stop level, confirms idle, cools, restarts |
| `heatguard status` / `resume` / `cancel` | the state of a running watchdog; carry on after a pause; stop |
| `heatguard probe` | the guarded set and where every setting comes from, as JSON |
| `heatguard wait-cool --max-c 58 --hold-s 30` | returns once the machine is cool enough (for a caller that gates its own starts) |
| `heatguard check-traces <folder>` | checks recorded traces against the stop rule, with no hardware |
| `heatguard live` / `estimate` / `mem-check` | what heatguard sees now; where a power level settles; whether a model server would fit in memory |
| `heatguard report <summary.json>` | prints a session's report again (it is also written at the end of every run and recording) |

A protected run, step by step:
1. **Start:** heatguard waits until the hottest deciding sensor is at or below the start level for the hold time, then starts your command.
2. **Stop:** when the hottest deciding sensor reaches the stop level twice in a row (one reading per second), or a component reaches its own limit, it stops the whole workload.
3. **Check:** it confirms from the hardware that the machine went idle.
4. **Cool:** it waits for the resume level to hold.
5. **Restart:** it starts your command again.
6. **Pause:** after three stops within 30 minutes, or if idle cannot be confirmed, it pauses and waits for you (`heatguard resume` or `cancel`).

To see a full cycle on a machine that never gets hot enough, set a test level below the loaded temperature, for example:
```bash
heatguard run --set allow_provisional=true --set stop_c=70 --set start_max_c=58 --set resume_max_c=58 -- python3 -c "while True: pass"
```

## Platform notes

**GB10.** Start a model server and let it sit loaded and idle for 5 minutes before `heatguard run`: the start level is measured from that loaded-idle floor. The SSD is judged against its own warning limit (82.85 C on the GN100). PROCHOT, from spark_hwmon, is shown as a firmware flag only: on the GN100 it reads 1 even at idle.

**Intel x86.** The stop level is read from the CPU itself (`coretemp` crit), so it fits each CPU; `heatguard probe` shows the value and its source. Channels that read 0 C or below absolute zero, and Intel's fixed 20 C placeholder zone (INT3400), are ignored. CPU package power from Intel's energy counter is usually readable by root only; without it, utilisation alone confirms idle.

**Mac.** Temperatures come from Apple's sensor interface (IOHIDEventSystemClient), read directly from Python: no helper to compile, no root. The die probes decide; other on-chip probes (`tdev`) and the SSD (`nand`) are recorded; the two calibration constants (`tcal`, fixed near 51.8 C) are ignored. macOS's thermal pressure level (0 nominal, 1 fair, 2 serious, 3 critical) stops the batch at "serious". Supervision is by process group (macOS has no systemd).

## Adding a platform

A platform is one JSON profile in a small package that registers it under the `heatguard.platforms` entry point. Copy `packages/heatguard-x86` and adapt: identity (what recognises the machine), the deciding sensors, the valid range, components that stop the batch, and each value with its provenance. The [developer guide](DEVELOPER_GUIDE.md) has the details.
