# Test matrix: what has been tested, where

Every feature, every machine. Please help fill the gaps: run the commands on your machine and send the result (see "Report your results" below).

Legend: ✅ passed · ❌ failed · ⬜ not yet tested · — not applicable

## Machines
| id | machine | supervision mode | date | version |
|---|---|---|---|---|
| GN100 | Acer Veriton GN100 (NVIDIA GB10), Linux, with desktop | systemd_scope | 2026-12-01 | 0.1.0 |
| SPARK | NVIDIA DGX Spark (GB10), Linux | systemd_scope | 2026-12-01 | 0.1.0 |
| SPARK-GPU | NVIDIA DGX Spark, vLLM with Qwen3-4B-Instruct-2507 (gpu-util 0.50, max-num-seqs 4) | systemd_scope | 2026-12-02 | 0.2.1 |
| DEV | Linux container without systemd (development) | process_group_only | 2026-11-30 | 0.1.0 |

## Unit tests (`python -m pytest`)
| | GN100 | SPARK | DEV |
|---|---|---|---|
| result | ✅ 64 passed, 1 skipped (PyYAML not installed) | ✅ 64 passed, 1 skipped (PyYAML not installed) | ✅ 65 passed (Python 3.13, with PyYAML); ✅ 64 + 1 skipped (Python 3.9) |

## Crash tests (`bash validation/acceptance.sh`)
| # | test | what must happen | GN100 | SPARK | DEV |
|---|---|---|---|---|---|
| a | kill the watchdog with `kill -9` | the job stops | ✅ | ✅ | ✅ |
| a2 | kill the watchdog and the keeper together | the restarted watchdog finds the survivors and stops them | ✅ 3 found, stopped | ✅ 3 found, stopped | ✅ 3 found, stopped |
| b | start a second watchdog | refused | ✅ | ✅ | ✅ |
| c | restart after a crash | recovery, then `PAUSED_ALERT`, no automatic restart | ✅ reason `recovery` | ✅ reason `recovery` | ✅ reason `recovery` |
| d | sensor unreadable, then back | job stops; stays paused after the sensor returns | ✅ reason `sensor_loss` | ✅ reason `sensor_loss` | ✅ reason `sensor_loss` |
| e | freeze the watchdog (SIGSTOP) | the keeper stops the job | ✅ | ✅ | ✅ |

## Features
| # | feature | how tested | GN100 | SPARK | DEV |
|---|---|---|---|---|---|
| 1 | systemd scope created and recorded | acceptance (mode in SUMMARY) | ✅ | ✅ | — |
| 2 | cgroup used to find survivors after keeper loss | acceptance a2 | ✅ | ✅ | — |
| 3 | process-group-only fallback | acceptance without systemd | ⬜ | ⬜ | ✅ |
| 4 | macOS process backend (`ps`) | unit test, compared with `/proc` | ✅ (unit) | ✅ (unit) | ✅ (unit) |
| 5 | real thermal stop on a hot GPU | GPU batch under heatguard | ⬜ | ⬜ | — |
| 6 | GB10 sensors through the A-LEMS adapter | `heatguard probe` with `examples/gb10_with_alems.json` | ⬜ | ⬜ | — |
| 7 | user service with restart on failure | `examples/heatguard.service` | ⬜ | ⬜ | — |
| 8 | macOS end to end | unit tests + acceptance on a Mac | — | — | ⬜ |
| 9 | GB10 platform recognised, 7 zones, aliases agree (0.2.0) | `gpu_kit.sh` step 1 (probe) | ⬜ | ✅ hottest zone0 69.2 C, GPU 14.16 W | ✅ (GN100 sensor files, Dec 1 values) |
| 10 | loaded-idle floor and idle power | `gpu_kit.sh` step 2 (baseline) | ⬜ | ✅ floor 69.7 C on zone0, 14.09 W, slope 0.035 C/min | ✅ (simulated) |
| 11 | server stops when its client is killed; stop delay | `gpu_kit.sh` step 3 | ⬜ | ✅ vLLM: GPU idle 1.16 s after SIGKILL (41.4 W under load) | ✅ (simulated) |
| 12 | real thermal stops, hardware-verified idle, automatic restarts | `gpu_kit.sh` step 4 | ⬜ | ✅ 10 stops (zone0, 78.3-80.5 C at a 77.7 C test level), 10/10 verified, 9 restarts, escalation pause | ✅ (simulated sensors and power) |
| 12a | overshoot at detection, peak after stop | `analyse_stops.py` | ⬜ | 0.6-2.8 C above the stop level at detection; no rise after the stop | ✅ (simulated) |
| 12b | SSD stop at its own warning limit; guarded-sensor record | unit tests, `probe` | ⬜ | ⬜ | ✅ (GN100 NVMe limits 82.85 / 84.85 C) |
| 12c | heavy load: 16 streams | `STREAMS=16 gpu_kit.sh` | ⬜ | ✅ 5 stops, 4 verified, 4 restarts; rise 1.0-1.26 C/s at the stop; 1.5-2.1 C above the level at detection | — |
| 12d | network ports' own limit read | `heatguard show` | ✅ mlx5 crit 105 C (recorded, never stops) | ⬜ | ✅ (fixture) |
| 12e | placeholder limits ignored (65535 K written as "not set") | `heatguard show`, unit test | ✅ NVMe sensors 1 and 2 | ⬜ | ✅ |
| 13 | GN100 power from a spark_hwmon rail | `POWER_SOURCE=hwmon:spbm:gpu gpu_kit.sh` | ⬜ | — (module not installed) | ✅ (unit) |
| 14 | spark_hwmon power, energy, PROCHOT, power-limit level read and shown (0.2.4) | `heatguard show` | ✅ PROCHOT 1, pl_level 1 at 79.7 C, GPU 50.4 W / 96 % during a batch (Dec 2) | — (module not installed) | ✅ (unit) |
| 15 | PROCHOT and GPU-clock events, CSV columns, session summary (0.2.4) | unit tests; a GPU run | ⬜ | ⬜ | ✅ (unit) |
| 16 | `show` in colour; plain when piped, `--plain` or `NO_COLOR` (0.2.4) | `heatguard show`, `heatguard show \| cat` | ✅ (screenshots, Dec 2) | ⬜ | ✅ (unit, preview) |
| 17 | compact `show --watch` in a short window (0.2.5) | `heatguard show --watch 1` | ✅ (screenshot, Dec 2) | ⬜ | ✅ (unit) |
| 18 | `heatguard record`: rows, PROCHOT events, summary, Ctrl+C (0.2.6) | `heatguard record --duration 60` | ⬜ | ⬜ | ✅ (unit, CLI on fake sysfs) |
| 19 | "not available" line without spark_hwmon (0.2.6) | `heatguard show` | — | ⬜ | ✅ (unit) |

## Report your results
Run on your machine:
```bash
python -m pytest
bash validation/acceptance.sh
```
and open an issue with the "Test report" template: paste the SUMMARY block and your machine's name, OS and Python version.

## x86 and Mac (0.3.0)

| # | test | how | ThinkPad 20TD (x86) | Mac mini M4 | simulated |
|---|---|---|---|---|---|
| X1 | sensors read, roles right | `heatguard show` | ✅ Dec 2: 6 deciding, SSD at 75.85 C, dead channels ignored | ✅ Dec 2: pressure 0 nominal; 40 sensors (24 die probes) through IOHID | ✅ (unit, from the real reads) |
| X2 | stop level from the published limit | `heatguard show` | ✅ 90 C from its 100 C limit | — (inferred 95 C) | ✅ (100 C -> 90, 105 C -> 95) |
| X3 | full cycle: stop, idle verified, cool, restart | `heatguard run` with a load | ✅ Dec 2: 3 stops at 70-71 C (test level 70), 2 idles verified (11 s), 2 restarts, then escalation pause; cancelled cleanly | ✅ Dec 2: stops at 58 C (test level), idle verified, restart; one idle check failed at a 10 % limit (Mac at rest: 11-15 %), limit now 25 % | ✅ (heatguard run on the ThinkPad's files) |
| X4 | crash tests | `validation/acceptance.sh` | ✅ b, a, c, a2 PASS in systemd_scope (d, e not yet reported) | ⬜ (macOS: process groups; keeper uses parent polling, no prctl) | — |
| X5 | `heatguard record` beside a GPU batch | `heatguard record` | GN100 Dec 2, 09:35-14:14: 15,736 rows, peak 83.8 C, PROCHOT 1 throughout | — | ✅ (unit, CLI) |
| X6 | Mac die temperatures in `show` | `heatguard show` | — | ✅ Dec 2: 24 die probes decide, 43-53 C at rest, on Mac16,10 | ✅ (unit) |

