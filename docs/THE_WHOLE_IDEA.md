# heatguard: the whole idea, in one read

## 1. The machine
Small AI machines such as the NVIDIA GB10 systems (DGX Spark, Acer GN100) put a CPU and a GPU in one package, in a small box. They run long jobs: an AI model answering thousands of questions in a row can keep the chip busy for hours.

All that work turns into heat. The box has fans and temperature sensors, and the firmware (the small program built into the machine) has a last line of defence: when the chip gets too hot, it **cuts the power**.

## 2. The problem
A power cut in the middle of a long job loses more than time:

* the job stops half-way, and its partial results may be wrong or unusable;
* a measurement experiment loses the run, and the energy data for it;
* files being written at that moment can be damaged.

The machine gives no warning before it cuts. And a hot machine is usually a machine that has been worked hard for a long time, which is exactly when losing the job hurts most.

So something must stop the work **before** the machine stops itself, let it cool, and start again.

## 3. The obvious answer, and why it is not enough
The obvious answer is a small script: read the temperature every second, kill the job when it gets too hot, wait, restart it. Such a script works on a good day. It fails on a bad one:

| what goes wrong | what the simple script does |
|---|---|
| the script itself crashes or is killed | the job keeps running, now with **nobody watching** |
| the script hangs (stuck, but alive) | the job keeps running, nobody watching |
| a sensor stops answering | the script sees "no number" and may treat it as "not hot" |
| the sensor comes back | the script restarts the job at once, without checking the machine cooled |
| someone starts a second copy | two scripts fight over one job |
| the power goes, then comes back | the script has no memory of what it was doing |
| the system clock jumps | a 60-second cool-down can end at once |

heatguard is that script, built so that every one of these cases ends safely.

> Picture a lifeguard at a pool. A good lifeguard watches the swimmers and calls them out when there is danger. But what if the lifeguard faints? A safe pool needs a rule: **no lifeguard, no swimming**. heatguard is the lifeguard and the rule together.

## 4. How it works
heatguard is a **watchdog**: a separate program that starts your job, watches it and the machine, and acts.

```
 you ──▶ heatguard watchdog ──▶ keeper ──▶ your job (and everything it starts)
             │      ▲               │
   sensors ──┘      └── heartbeat ──┘   (the keeper checks the watchdog is alive)
```

Every second the watchdog:
1. reads every temperature sensor and takes the **hottest** valid one;
2. applies its rules: start only when cool, stop when too hot, pause when unsure;
3. acts on the job;
4. writes a **heartbeat** (a small file that says "I am alive", with a counter that goes up every second).

The **keeper** is a tiny helper that sits next to your job. It has one task: if the watchdog dies or its heartbeat stops changing, stop the job. That is the "no lifeguard, no swimming" rule.

On Linux the job also runs inside a **systemd scope**: a container the operating system keeps for it, with a list (the **cgroup**) of every process the job started. Even a process that tried to slip away from the job is on that list, so it can be found and stopped.

## 5. The life of a job
The watchdog is always in exactly one **state**:

| state | means |
|---|---|
| `WAIT_START` | waiting until the machine has been cool long enough to start |
| `RUNNING` | the job runs; the watchdog watches |
| `STOPPING` | too hot (or another reason): asking the job to stop, then forcing it |
| `VERIFY_IDLE` | checking that the heat source really stopped |
| `COOLING` | waiting for the machine to cool down |
| `PAUSED_ALERT` | something needs a person; nothing runs until someone says `heatguard resume` |
| `DONE` | the job finished normally |
| `CANCELLED` | someone cancelled the batch |

A normal hot day: `WAIT_START → RUNNING → STOPPING → VERIFY_IDLE → COOLING → WAIT_START → RUNNING → … → DONE`.

When anything is unclear (a sensor lost, a crash, the job failing, too many stops in an hour), the watchdog goes to `PAUSED_ALERT` and waits. It never guesses in the direction of more heat.

## 6. The six promises

| | promise | how |
|---|---|---|
| 1 | **No unmonitored work.** If the watchdog dies or hangs, the job stops too. | the keeper, plus the systemd scope |
| 2 | **One watchdog per machine.** | a lock that the operating system releases by itself when its holder dies |
| 3 | **Recovery before work.** A restarted watchdog first finds and stops anything left running, then waits for a person. | a state file that says what was running |
| 4 | **A sensor that comes back does not restart work.** | losing a sensor pauses; resuming needs a person, then the cool-down rule, then the start rule |
| 5 | **Time cannot be fooled.** | every wait uses the monotonic clock, which only moves forward |
| 6 | **Survives a power cut.** | files written all-or-nothing and flushed to disk |

## 7. How we know it is right
Promises are only worth what tests show. heatguard is checked at three levels:

* **65 unit tests** run without any hardware in about 10 seconds: every state change, the lock, the state file, the clocks, recovery with real leftover processes, and the keeper with real processes.
* **Six crash tests on a real machine** (`validation/acceptance.sh`, about 3 minutes, no GPU work: the job is a `sleep` and the "sensor" is a text file):

| test | what it does | what must happen |
|---|---|---|
| a | kill the watchdog with `kill -9` (no chance to clean up) | the job stops |
| a2 | kill the watchdog **and** the keeper at once | the restarted watchdog finds the survivors and stops them |
| b | start a second watchdog | refused |
| c | restart the watchdog after a crash | recovery runs, ends paused, no automatic restart |
| d | make the sensor unreadable, then bring it back | the job stops; it stays paused after the sensor returns |
| e | freeze the watchdog (alive but stuck) | the keeper stops the job |

* All six passed on an Acer GN100 and on a DGX Spark, on Dec 1, 2026. See [TEST_MATRIX.md](TEST_MATRIX.md).

## 8. What it does not do (yet)
* Its GB10 values are **provisional**: measured on one machine, not yet through a validation gate, so protection needs an explicit opt-in.
* It proves the heat source stopped from the **hardware** (GPU power back at its loaded-idle level, utilisation near 0). It cannot tell which program used the GPU; another user of a shared model server keeps it from verifying, and it pauses.
* Only the GB10 has a platform profile so far; other machines are recorded but not protected.
* A stop fires when the hottest sensor is at or above the stop level on two readings in a row, one per second. On a fast climb the temperature is already a little above the stop level when it fires (0.6 to 2.8 C on the DGX Spark). The stop level and the rate-of-rise rule (which stops on the trend, about a second earlier) are to be set from heavy-load measurements.
* It does not control fans or clock speeds, and it does not predict chip damage.
* Its example temperature values come from one cleaned machine. They are **not a vendor specification and not a guaranteed safe limit**.

Next: [USER_GUIDE.md](USER_GUIDE.md) to run it, [DEVELOPER_GUIDE.md](DEVELOPER_GUIDE.md) to build on it.
