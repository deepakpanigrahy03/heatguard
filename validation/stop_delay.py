#!/usr/bin/env python3
"""Does the model server stop when its client is killed, and how fast does the GPU reach idle?

  python3 validation/stop_delay.py --url http://localhost:8000 --idle-power-w 30 --load-s 60

1. starts the load client and waits --load-s seconds (GPU busy);
2. kills it with SIGKILL (no clean shutdown, like a watchdog stop that has to force);
3. samples GPU power and utilisation every --sample-s until both are at idle
   (power <= idle + band, utilisation <= max) for --hold-s, or --max-s passes;
4. prints JSON: stopped (true/false), stop delay in seconds, and the trace.
--idle-power-w comes from `heatguard baseline` (its idle_power_w).
"""

import argparse
import functools
import json
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# Progress goes to stderr: stdout carries only the JSON result, so the kit can read it.
say = functools.partial(print, file=sys.stderr, flush=True)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "python"))

from heatguard.gpu import GpuReader, PowerReader  # noqa: E402
from heatguard.idle import EngineCheck  # noqa: E402


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--idle-power-w", type=float, required=True)
    p.add_argument("--band-w", type=float, default=5.0)
    p.add_argument("--util-max-pct", type=float, default=5.0)
    p.add_argument("--hold-s", type=float, default=10.0)
    p.add_argument("--load-s", type=float, default=60.0)
    p.add_argument("--max-s", type=float, default=180.0)
    p.add_argument("--sample-s", type=float, default=0.5)
    p.add_argument("--power-source", default="gpu", help="gpu, or hwmon:<device>:<label> (e.g. an SPBM rail)")
    p.add_argument("--metrics", default="vllm:num_requests_running,vllm:num_requests_waiting")
    p.add_argument("--hwmon-root", default="/sys/class/hwmon")
    a = p.parse_args()
    power = PowerReader(a.power_source, GpuReader(2.0), a.hwmon_root)
    engine = EngineCheck(a.url + "/metrics", a.metrics.split(","), 2.0)
    client = subprocess.Popen([sys.executable, os.path.join(HERE, "load_client.py"), "--url", a.url,
                               "--seconds", str(a.load_s + a.max_s + 60)], stdout=sys.stderr)
    say("stop_delay: loading for %.0f s ..." % a.load_s)
    time.sleep(a.load_s)
    before = power.read()
    client.send_signal(signal.SIGKILL)
    client.wait()
    killed, trace, quiet_since = time.monotonic(), [], None
    say("stop_delay: client killed at %.1f W; watching the GPU ..." % (before.power_w or -1))
    while time.monotonic() - killed < a.max_s:
        s, t = power.read(), time.monotonic() - killed
        busy, _ = engine.busy()
        trace.append({"t_s": round(t, 2), "power_w": s.power_w, "util_pct": s.util_pct, "engine_busy": busy})
        quiet = s.power_w is not None and s.power_w <= a.idle_power_w + a.band_w and \
            (s.util_pct is None or s.util_pct <= a.util_max_pct)
        quiet_since = (quiet_since if quiet_since is not None else t) if quiet else None
        if quiet_since is not None and t - quiet_since >= a.hold_s:
            print(json.dumps({"stopped": True, "stop_delay_s": round(quiet_since, 2),
                              "power_before_kill_w": before.power_w, "power_source": s.source,
                              "trace": trace}, indent=1))
            return 0
        time.sleep(a.sample_s)
    print(json.dumps({"stopped": False, "watched_s": a.max_s, "power_before_kill_w": before.power_w,
                      "trace": trace[-20:]}, indent=1))
    return 1


if __name__ == "__main__":
    sys.exit(main())
