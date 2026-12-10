"""'Cool enough?': wait until the hottest deciding sensor has stayed at or below a level.

For a caller that gates its own starts (A-LEMS, or anyone): before starting or resuming
work, ask heatguard whether the machine is cool enough, with the same sensors and the
same "hottest valid sensor" rule the watchdog uses. A sensor that cannot be read never
counts as cool: it restarts the hold.

    heatguard wait-cool --max-c 58 --hold-s 30          # command line: exit 0 when cool
    from heatguard.cool import wait_until_cool          # Python
"""

import logging
from typing import Any, Callable, Dict, Optional

from heatguard.rules import HoldTimer

logger = logging.getLogger(__name__)

EXIT_COOL, EXIT_TIMED_OUT = 0, 124  # 124: the same code the `timeout` command uses


def wait_until_cool(sensors, clock, max_c, hold_s, timeout_s=None, tick_s=1.0, log_every_s=30.0, stop=None):
    # type: (Any, Any, float, float, Optional[float], float, float, Optional[Callable[[], bool]]) -> Dict[str, Any]
    """Block until the hottest deciding sensor is <= max_c for hold_s seconds without a break.

    Logs the hottest reading every log_every_s while waiting; never times out unless
    timeout_s is given. Returns {"cool", "waited_s", "hottest_c", "sensor", "reason"}.
    """
    hold, begin, last_log = HoldTimer(hold_s), clock.monotonic(), None  # type: HoldTimer, float, Optional[float]
    while True:
        now = clock.monotonic()
        try:
            sensors.read()
            h = sensors.hottest()
        except Exception as e:  # unreadable is not cool
            logger.warning("sensor read failed: %s", e)
            h = None
        value = round(h.temp_c, 2) if h is not None else None
        if hold.update(value is not None and value <= max_c, now):
            return {"cool": True, "waited_s": round(now - begin, 1), "hottest_c": value,
                    "sensor": h.sensor, "reason": "held at or below %.1f C for %.0f s" % (max_c, hold_s)}
        if last_log is None or now - last_log >= log_every_s:
            last_log = now
            logger.info("waiting for cool: hottest %s (%s), need <= %.1f C for %.0f s, waited %.0f s",
                        "unreadable" if value is None else "%.1f C" % value, h.sensor if h else "-",
                        max_c, hold_s, now - begin)
        if timeout_s is not None and now - begin >= timeout_s:
            return {"cool": False, "waited_s": round(now - begin, 1), "hottest_c": value,
                    "sensor": h.sensor if h else None, "reason": "timed out"}
        if stop is not None and stop():
            return {"cool": False, "waited_s": round(now - begin, 1), "hottest_c": value,
                    "sensor": h.sensor if h else None, "reason": "stopped"}
        clock.sleep(tick_s)
