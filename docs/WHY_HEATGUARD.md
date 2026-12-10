# Why heatguard

## How heatguard was born

It started with a simple problem: nothing would finish. A batch started at night, and by morning the machine had switched itself off.

1. **A guard on the GPU.** The GB10 reports a GPU limit of 97 C, so we stopped work at 92 C on the GPU. It did not help: with the GPU at 78 C, other parts of the chip (the CPU clusters) reached 95 C, and the machine switched off again.
2. **A guard on every sensor.** The machine stayed on, but the batch hardly ran: goals started at about 75 C and had almost no time before the guard stopped them.
3. **A machine that would not cool.** Even fully idle, the chip never went below 62 C, where it used to idle at 47 to 48 C. Two causes came up: firmware issues that can worsen thermal management (Acer has supplied an update), and a front air intake clogged with dust. Right after cleaning, idle dropped to 47 C.
4. **A start level.** With the model loaded in vLLM, idle rose to about 52 C, so a batch started only once the chip was back at 53 C. Runs got a proper window, and the cooling time could be measured.
5. **A start level that moves.** The SGLang serving engine keeps the CPU busy preparing the next batch while the GPU works, which saves energy but kept the loaded idle near 70 C. The batch waited all night for 53 C and never started. So the start level became dynamic, measured from the machine's own loaded idle.

heatguard grew out of these problems. It now runs on four kinds of machine, and it is gaining prediction (a simple linear formula) to decide when to start and when to stop.

A long GPU job on a small desktop machine (a GB10 box such as the DGX Spark or the Acer GN100) can heat the chip up to the point where the hardware protects itself. This page lists the usual ways people handle that, what each one does well, and where heatguard fits. They are complements more than alternatives: heatguard reads the same sensors, and works alongside the tools below.

## The approaches

| approach | what it does well | what it leaves to you | example |
|---|---|---|---|
| **Built-in hardware protection** | always there, needs no setup; slows the chip (throttling, PROCHOT) and finally powers off to protect the silicon | the job keeps running throttled, so timing and energy numbers change without warning; a power cut loses the job and its state | firmware and kernel thermal limits |
| **Monitors** | show temperatures, power, clocks and memory live; some log anomalies on their own | they watch and record; stopping, cooling and restarting the job is manual | `nvidia-smi`, `nvtop`, [sparkview](https://github.com/parallelArchitect/sparkview) |
| **Data-centre policy engines** | watch a GPU field against a threshold and report each violation to a controller | the response (drain a node, stop a job) is written by the operator in an external controller | NVIDIA DCGM policy ([docs](https://docs.nvidia.com/datacenter/dcgm/latest/learn/modules/policy.html)) |
| **A hand-written script** | quick to write: read a temperature in a loop, kill the job above a number | what happens when the script itself crashes; whether the job really stopped; when it is cool enough to go on; a record of what happened | a shell loop around `kill` |
| **heatguard** | stops the job at a set level, checks from the hardware that the GPU is really idle, waits for the chip to cool, restarts, and records every step | it needs a stop level and a resume level for the machine (provided, with their source, for GB10) | this library |

## What heatguard adds

1. **It acts, safely.** The stop and restart are part of the tool, not a script around it.
2. **No unmonitored work.** If heatguard itself crashes or hangs, the job is stopped too (a keeper process and a heartbeat). A restarted heatguard never resumes on its own.
3. **The stop is verified from the hardware.** GPU power and utilisation must return to the measured idle level, with no help from the model server. On a DGX Spark running vLLM, the GPU was idle 1.16 s after its client was killed.
4. **Every sensor, with a name.** On a GB10 it reads all 7 ACPI zones and their copies, judges each SSD against its own warning limit, and names the sensor that decided each stop.
5. **A start level from the machine itself.** It measures the floor with the model loaded and idle, and refuses to start if that floor is already too high.
6. **A record fit for a paper.** One CSV row per second (every sensor, GPU power and clock, and, with spark_hwmon, 14 power rails, energy counters and PROCHOT), an event log, and a summary file per session.

## When you may not need heatguard

- You only want to **watch** a machine: a monitor such as sparkview is simpler.
- You run a **cluster** with DCGM and a scheduler that already drains hot nodes.
- Your jobs are **short**, and the chip never gets near its limits.
- Losing a run to a throttle or a power cut **costs little**.

## Ideas we took from others, with thanks

- **[sparkview](https://github.com/parallelArchitect/sparkview)** (MIT): showing the GPU clock and calling it throttled when it falls below 1400 MHz under load; reading PROCHOT from spark_hwmon; session peaks; a summary written when the session ends. heatguard records these as events and CSV columns; it does not copy sparkview's code. Discussion: [NVIDIA developer forum](https://forums.developer.nvidia.com/t/sparkview-gpu-monitor-tool-with-gb10-aware-unified-memory-handling/366877).
- **[spark_hwmon](https://github.com/antheas/spark_hwmon)** (GPL-2.0): an optional kernel module that publishes the GB10's power rails, energy counters, PROCHOT and temperature channels as the `spbm` device. heatguard only reads the files it creates; nothing from it is bundled.
