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
| 3 | process-group-only fallback | acceptance without systemd | — (has systemd) | — (has systemd) | ✅ (also on the Mac, Dec 10) |
| 4 | macOS process backend (`ps`) | unit test, compared with `/proc` | ✅ (unit) | ✅ (unit) | ✅ (unit) |
| 5 | real thermal stop on a hot GPU | GPU batch under heatguard | ⬜ | ⬜ | — |
| 6 | GB10 sensors through the A-LEMS adapter | `heatguard probe` with `examples/gb10_with_alems.json` | — replaced by the built-in GB10 platform (0.2.0, rows 9 and M4) | — replaced | — |
| 7 | user service with restart on failure | `examples/heatguard.service` | ⬜ | ⬜ | — |
| 8 | macOS end to end | unit tests + acceptance on a Mac | — | — | ✅ on the Mac mini M4 (Dec 10, matrix check M1, M2, M12 to M18) |
| 9 | GB10 platform recognised, 7 zones, aliases agree (0.2.0) | `gpu_kit.sh` step 1 (probe) | ⬜ | ✅ hottest zone0 69.2 C, GPU 14.16 W | ✅ (GN100 sensor files, Dec 1 values) |
| 10 | loaded-idle floor and idle power | `gpu_kit.sh` step 2 (baseline) | ⬜ | ✅ floor 69.7 C on zone0, 14.09 W, slope 0.035 C/min | ✅ (simulated) |
| 11 | server stops when its client is killed; stop delay | `gpu_kit.sh` step 3 | ⬜ | ✅ vLLM: GPU idle 1.16 s after SIGKILL (41.4 W under load) | ✅ (simulated) |
| 12 | real thermal stops, hardware-verified idle, automatic restarts | `gpu_kit.sh` step 4 | ⬜ | ✅ 10 stops (zone0, 78.3-80.5 C at a 77.7 C test level), 10/10 verified, 9 restarts, escalation pause | ✅ (simulated sensors and power) |
| 12a | overshoot at detection, peak after stop | `analyse_stops.py` | ⬜ | 0.6-2.8 C above the stop level at detection; no rise after the stop | ✅ (simulated) |
| 12b | SSD stop at its own warning limit; guarded-sensor record | unit tests, `probe` | ✅ nvme.composite guarded with action stop (Dec 10, matrix check M12 log) | ⬜ | ✅ (GN100 NVMe limits 82.85 / 84.85 C) |
| 12c | heavy load: 16 streams | `STREAMS=16 gpu_kit.sh` | ⬜ | ✅ 5 stops, 4 verified, 4 restarts; rise 1.0-1.26 C/s at the stop; 1.5-2.1 C above the level at detection | — |
| 12d | network ports' own limit read | `heatguard show` | ✅ mlx5 crit 105 C (recorded, never stops) | ⬜ | ✅ (fixture) |
| 12e | placeholder limits ignored (65535 K written as "not set") | `heatguard show`, unit test | ✅ NVMe sensors 1 and 2 | ⬜ | ✅ |
| 13 | GN100 power from a spark_hwmon rail | `POWER_SOURCE=hwmon:spbm:gpu gpu_kit.sh` | ⬜ | — (module not installed) | ✅ (unit) |
| 14 | spark_hwmon power, energy, PROCHOT, power-limit level read and shown (0.2.4) | `heatguard show` | ✅ PROCHOT 1, pl_level 1 at 79.7 C, GPU 50.4 W / 96 % during a batch (Dec 2) | — (module not installed) | ✅ (unit) |
| 15 | PROCHOT and GPU-clock events, CSV columns, session summary (0.2.4) | unit tests; a GPU run | ⬜ | ⬜ | ✅ (unit) |
| 16 | `show` in colour; plain when piped, `--plain` or `NO_COLOR` (0.2.4) | `heatguard show`, `heatguard show \| cat` | ✅ (screenshots, Dec 2) | ✅ (Dec 10, matrix check M3) | ✅ (unit, preview) |
| 17 | compact `show --watch` in a short window (0.2.5) | `heatguard show --watch 1` | ✅ (screenshot, Dec 2) | ✅ (Dec 10, matrix check M3) | ✅ (unit) |
| 18 | `heatguard record`: rows, PROCHOT events, summary, Ctrl+C (0.2.6) | `heatguard record --duration 60` | ✅ (Dec 10, matrix check M10) | ✅ (Dec 10, matrix check M10) | ✅ (unit, CLI on fake sysfs) |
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
| X4 | crash tests | `validation/acceptance.sh` | ✅ 6 of 6 (Dec 10, matrix check M2) | ✅ 6 of 6 (Dec 10, matrix check M2) | — |
| X5 | `heatguard record` beside a GPU batch | `heatguard record` | GN100 Dec 2, 09:35-14:14: 15,736 rows, peak 83.8 C, PROCHOT 1 throughout | — | ✅ (unit, CLI) |
| X6 | Mac die temperatures in `show` | `heatguard show` | — | ✅ Dec 2: 24 die probes decide, 43-53 C at rest, on Mac16,10 | ✅ (unit) |


## 0.4.0 (Dec 10, 2026): dev2 to dev7

Machines: GN100 (Acer Veriton GN100, GB10), SPARK (DGX Spark, GB10), THINKPAD (ThinkPad 20TD, x86), MAC (Mac mini M4), DEV (Linux container, process_group_only).

### Unit tests (`python -m pytest`)
| version | GN100 | SPARK | THINKPAD | MAC | DEV |
|---|---|---|---|---|---|
| 0.4.0.dev3 | ✅ 168 passed, 1 skipped | ✅ 168 passed, 1 skipped | ✅ 168 passed, 1 skipped | ✅ 167 passed, 2 skipped (dev2 failed the boot-id test; fixed in dev3) | ✅ 169 passed |
| 0.4.0.dev4 | ✅ 179 passed | — covered by dev7 | — covered by dev7 | — covered by dev7 | ✅ 179 passed |
| 0.4.0.dev5 | ✅ 187 passed | — covered by dev7 | — covered by dev7 | — covered by dev7 | ✅ 186 passed, 1 skipped |
| 0.4.0.dev6 | ✅ 199 passed | — covered by dev7 | — covered by dev7 | — covered by dev7 | ✅ 198 passed, 1 skipped |
| 0.4.0.dev7 | ✅ 201 passed | ✅ 200 passed, 1 skipped | ✅ 199 passed, 2 skipped (205 s: per-tick memory reads, capped at 1 per second in dev8) | ✅ 198 passed, 3 skipped (207 s, same cause) | ✅ 200 passed, 1 skipped |

Crash tests (`bash validation/acceptance.sh`): DEV ✅ a, a2, b, c, d, e on every version dev3 to dev7.

### Features
| # | feature | how tested | GN100 | SPARK | THINKPAD | MAC | DEV |
|---|---|---|---|---|---|---|---|
| R1 | hard ceiling; hold by the clock; every reading over the level logged | `heatguard check-traces` on 43 GN100 supervisor traces | ✅ 71 climbs past 92 C: 12 stops (3 s hold), all 4 readings of 95 C or more stopped (the rules used then: 0) | — | — | — | ✅ unit, same traces |
| R2 | `check-traces`, clear message for a wrong path | command | ✅ | ✅ M-check | ✅ M-check | ✅ M-check | ✅ |
| R3 | hand back with exit codes 77/78/79, the command's own code, `run_result.json`, `workload_output.log` | real run with a failing command; unit | ✅ M-check | ✅ M-check | ✅ M-check | ✅ M-check | ✅ failing command returned 3, output and last lines saved |
| R4 | `wait-cool` | `heatguard wait-cool --max-c 99 --hold-s 3` | ✅ 3.1 s, exit 0 | ✅ 3.1 s, exit 0 | ✅ 3.2 s, exit 0 | ✅ 3.2 s, exit 0 | ✅ unit |
| R5 | macOS boot id (`kern.bootsessionuuid`) | unit test on the Mac | — | — | — | ✅ | ✅ |
| R6 | `live.json` written every reading | crash-test run | ✅ M-check | ✅ M-check | ✅ M-check | ✅ M-check | ✅ |
| R7 | `estimate` with the fitted GB10 formula | `heatguard estimate --gpu-w 40 --cpu-w 12` | ✅ 86.03 C, not safe, exit 1 | ✅ M-check | — | — | ✅ |
| R8 | GPU slowdown reasons and counters (driver 580.159.03) | `nvidia-smi` fields; `heatguard record` | ✅ counters read (0 s during a 15 s idle recording; 33.6 s SW and 2.2 s HW heat slowdown since driver start) | ✅ counters read (Dec 10, matrix check M10) | — | — | ✅ unit, from the GN100 answer |
| R9 | session report, capabilities | `heatguard record --duration 20` | ✅ report written; fan "acpi_fan always reads 2"; lowest free memory 31.8 GB | ✅ same as GN100; lowest free 55.3 GB | ✅ fan readable; CPU throttle counters readable (0 events); lowest free 3.2 GB | ✅ 24 die probes, hottest 55.6 C; fan "needs SMC"; lowest free 5.4 GB | ✅ |
| R10 | `mem-check` refuses an oversized model | `heatguard mem-check --weights-gb 70` | ✅ refused (65 GB limit), exit 1 | ✅ M-check | — | — | ✅ unit |
| R11 | `api.hottest_now()` between runs | Python call | ✅ 57.5 C, zone0 | ✅ M-check | ✅ M-check | ✅ M-check | ✅ unit |
| R12 | readings every 0.25 s near the stop level; memory floor stop (exit 80); ceiling exit 81 | unit tests | ✅ M14-M18; real GPU load ✅ M14-M18 | ✅ M14-M18 | ✅ M14-M18 | ✅ M14-M18 | ✅ unit |
| R13 | fans and CPU throttle counters read on real hardware | `heatguard record` | — fan not readable (by design) | — | ✅ fan and throttle counters read | — fan needs SMC | — |

### Evidence runs (`analysis/`)
| run | data | result |
|---|---|---|
| `fit_heat_formula.py` | GN100 record trace, Dec 8 04:49 to Dec 10 12:10 (162,202 rows, 49 h) | hottest_c = 39.4 + 0.63 x GPU W + 1.79 x CPU-P W, warm-up 30 s; median error 1.8 C, 90 % within 5.7 C on held-out data; the current reading beats every look-ahead predictor on error |
| `compare_alarms_traces.py` | 44 GN100 supervisor traces (199 running hours; 217 climbs past 90 C, 62 past 92 C), run on DEV and on GN100 with the same result | a 3 C margin warns of 74 % of climbs past 92 C at 1.9 false warnings per running hour; extending the trend does no better and warns falsely more often; about 1 climb in 4 is too fast for any temperature-only warning |

## Matrix check (`bash validation/matrix_check.sh`, 0.4.0.dev13, Dec 10: 72 of 72 checks passed on the four machines)

One script per machine, about 5 minutes, safe beside running work (own folders and lock under `/tmp/heatguard-matrix`; it guards only commands it starts). It covers every feature that needs no model server and prints a `RESULTS` block to paste here. The rows above marked ⬜ for R2, R3, R6, R7, R10, R11 and R12 are covered by M11, M12, M13, M8, M9, M6 and M14 to M18.

| id | what it checks | GN100 | SPARK | THINKPAD | MAC | DEV |
|---|---|---|---|---|---|---|
| M1 | unit tests | ✅ 206 passed | ✅ 205 passed, 1 skipped | ✅ 204 passed, 2 skipped | ✅ 203 passed, 3 skipped | ✅ 203 passed, 1 skipped |
| M2 | crash tests a, a2, b, c, d, e | ✅ 6 of 6 | ✅ 6 of 6 | ✅ 6 of 6 | ✅ 6 of 6 (process groups, no systemd) | ✅ 6 of 6 |
| M3 | `show --plain` | ✅ 63 lines | ✅ 34 lines | ✅ 27 lines | ✅ 51 lines | ✅ |
| M4 | `probe`: platform recognised | ✅ gb10 | ✅ gb10 | ✅ x86-intel | ✅ mac | ✅ generic |
| M5 | `levels`: stop, hold, warning, ceiling, start cap | ✅ 92, 4, 89, 95, 80 | ✅ 92, 4, 89, 95, 80 | ✅ 90, 2, 87, 95, 70 (from the CPU's limit) | ✅ 95, 2, 92, 100, 75 | ✅ (none: observe only) |
| M6 | `api.hottest_now()` | ✅ 62.7 C zone0 | ✅ 63.3 C zone0 | ✅ 42.0 C zone7 | ✅ 36.61 C pmu.tdie6 | — no sensors |
| M7 | `wait-cool` | ✅ 2.1 s | ✅ 2.1 s | ✅ 2.1 s | ✅ 2.1 s | — no sensors |
| M8 | `estimate` (GB10 formula; others: none, by design) | ✅ 86.03 C, not safe | ✅ 86.03 C, not safe | ✅ none, exit 2 | ✅ none, exit 2 | ✅ none, exit 2 |
| M9 | `mem-check` refuses 1000 GB (GB10; others: no limits, by design) | ✅ refused (65 GB) | ✅ refused (65 GB) | ✅ no limits, exit 2 | ✅ no limits, exit 2 | ✅ no limits, exit 2 |
| M10 | `record` 15 s: rows, report, GPU slowdown seconds, what cannot be read | ✅ 17 rows; GPU slowdown 0 s; cannot read CPU throttle, fan | ✅ same as GN100 | ✅ 17 rows; cannot read GPU slowdown (no NVIDIA GPU) | ✅ 17 rows; cannot read CPU throttle, fan, GPU slowdown | ✅ 17 rows |
| M11 | `check-traces`: a 96.6 C spike stopped by the ceiling | ✅ | ✅ | ✅ | ✅ | ✅ |
| M12 | real sensors, return mode: a command's own failure keeps its code, output saved | ✅ (failed in dev12: fixed in dev13) | ✅ | ✅ | ✅ | — no sensors |
| M13 | real sensors: guarded run, `live.json`, report | ✅ | ✅ | ✅ | ✅ | — no sensors |
| M14 | ceiling stop: exit 81 | ✅ | ✅ | ✅ | ✅ | ✅ |
| M15 | 92 C held 3 s: exit 77 | ✅ | ✅ | ✅ | ✅ | ✅ |
| M16 | no reading for 3 s: exit 78 | ✅ | ✅ | ✅ | ✅ | ✅ |
| M17 | free memory below the floor: exit 80 | ✅ | ✅ | ✅ | ✅ | ✅ |
| M18 | readings every 0.25 s within 10 C of the stop level | ✅ 0.25 s | ✅ 0.25 s | ✅ 0.25 s | ✅ 0.26 s | ✅ 0.25 s |

Still open, by design not covered by the script. Needs a model server (`validation/gpu_kit.sh`, GB10 only; on the GN100 only when no experiment is running): real thermal stops on a hot GPU with hardware-verified idle (features 5, 9 to 12c, 13 above) and the 0.25 s readings under real load. The user service (feature 7) needs a systemd user unit set up by hand.
