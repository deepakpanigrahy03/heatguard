"""`heatguard record`: write down what the machine does, without supervising anything.

The same files as a watchdog run (samples CSV, events, summary; docs/INTERFACE.md), in
their own folder, so it can run beside a batch that heatguard does not control, or beside
a watchdog. It takes no machine lock, starts no workload and never stops anything.
"""

import json
import logging
import os
import uuid
from typing import Any, Dict, Optional

from heatguard.events import FORMAT, EventLog
from heatguard.insight import Insight
from heatguard.slowdown import SlowdownTracker
from heatguard.machine import MachineReader, capabilities, flatten_machine
from heatguard.policy import guarded_summary
from heatguard.record import SamplesCsv, SessionSummary, flatten_extras
from heatguard.signals import SignalTracker

logger = logging.getLogger(__name__)

STATE = "RECORDING"  # the state column of every row


class SignalRecorder(object):
    """Reads every tick; writes rows, change events (PROCHOT, clock, aliases, components) and a summary."""

    def __init__(self, settings, sensors, clock, out_dir, record_id=None):
        # type: (Dict[str, Any], Any, Any, str, Optional[str]) -> None
        """sensors: a SensorSource (with gpu_last / extras_last when it has them); out_dir: where files go."""
        self.s, self.sensors, self.clock, self.out_dir = settings, sensors, clock, out_dir
        self.id = record_id or uuid.uuid4().hex[:12]
        self.session_id = settings["session_id"] or "record-%s" % self.id
        os.makedirs(out_dir, exist_ok=True)
        self.events = EventLog(os.path.join(out_dir, "events.jsonl"), self.id, self.session_id, clock)
        self.csv = SamplesCsv(out_dir, self.session_id, self.id)
        self.signals = SignalTracker(self.events, settings)
        self.slowdown = SlowdownTracker(self.events)
        self.machine = MachineReader(settings)
        self.machine_last, self.throttle_seen, self.hottest_c = {}, None, None  # type: Dict[str, Any], Optional[int], Optional[float]
        self.insight = Insight(settings, self.events, os.path.join(settings["run_dir"], "live_record.json"), "record")
        self.summary = SessionSummary()
        self.ticks, self.lost, self.stop_requested = 0, False, False
        self._last_log = None  # type: Optional[float]

    def _decider(self, hottest):
        # type: (Any) -> Dict[str, Any]
        """The hottest deciding sensor, in the same shape as the watchdog's records."""
        if hottest is None:
            return {"sensor": None, "label": None, "value_c": None}
        return {"sensor": hottest.sensor, "label": hottest.label, "value_c": hottest.temp_c}

    def tick(self):
        # type: () -> None
        """One read: rows, events for every change, summary update."""
        try:
            readings, hottest = self.sensors.read(), self.sensors.hottest()
        except Exception as e:  # recorded as a lost reading, never as a cool one
            logger.warning("sensor read failed: %s", e)
            readings, hottest = [], None
        if self.ticks == 0:
            from heatguard import __version__
            self.events.emit("record_started", out_dir=self.out_dir, tick_s=self.s["tick_s"],
                             heatguard_version=__version__, platform=(self.s.get("_profile") or {}).get("platform"),
                             **guarded_summary(readings, self.s["component_stop_devices"], []))
        lost = hottest is None
        if lost != self.lost:
            self.events.emit("monitoring_lost" if lost else "monitoring_restored")
            self.lost = lost
        extras = getattr(self.sensors, "extras_last", None) or {}
        gpu = getattr(self.sensors, "gpu_last", None)
        decider = self._decider(hottest)
        self.signals.update(readings, extras, gpu, decider)
        wall = self.clock.wall()
        base = {"wall": round(wall, 3), "wall_ns": int(round(wall * 1e9)), "mono": round(self.clock.monotonic(), 3),
                "state": STATE, "hottest_c": decider["value_c"], "hottest_sensor": decider["sensor"],
                "restart_count": 0}
        self.summary.update(readings, gpu, extras, self.s["clock_check_util_pct"])
        m = self.machine_last = self.machine.read()
        self.summary.update_machine(m)
        t = m.get("cpu_throttle_count")
        if t is not None and self.throttle_seen is not None and t > self.throttle_seen:
            self.events.emit("cpu_throttle", count=t, delta=t - self.throttle_seen, state=STATE)
        self.throttle_seen = t if t is not None else self.throttle_seen
        self.hottest_c = decider["value_c"]
        self.csv.write(base, readings, gpu, dict(flatten_extras(extras), **flatten_machine(m)))
        self.slowdown.update(wall, STATE, gpu)
        self.insight.update(wall, STATE, hottest, gpu, extras, self.machine_last)
        self.ticks += 1
        self._log(decider)

    def _log(self, decider):
        # type: (Dict[str, Any]) -> None
        """A status line every log_every_s, so a long recording never looks stuck."""
        now = self.clock.monotonic()
        if self._last_log is not None and now - self._last_log < self.s["log_every_s"]:
            return
        self._last_log = now
        logger.info("recording: %d rows, hottest %s C (%s), firmware PROCHOT flag %s, files in %s", self.ticks,
                    None if decider["value_c"] is None else round(decider["value_c"], 2), decider["sensor"],
                    1 if self.signals.prochot_on else 0, self.out_dir)

    def run(self, duration_s=None):
        # type: (Optional[float]) -> int
        """Tick every tick_s until stop_requested or duration_s; returns the number of rows."""
        begin = self.clock.monotonic()
        try:
            while not self.stop_requested:
                started = self.clock.monotonic()
                self.tick()
                if duration_s is not None and self.clock.monotonic() - begin >= duration_s:
                    break
                self.clock.sleep(max(0.0, self._step() - (self.clock.monotonic() - started)))
        finally:
            self.close()
        return self.ticks

    def _step(self):
        # type: () -> float
        """fast_tick_s within fast_within_c of the stop level, tick_s otherwise (item 11)."""
        within, stop, fast = self.s.get("fast_within_c"), self.s.get("stop_c"), self.s.get("fast_tick_s")
        if within is not None and stop is not None and fast and self.hottest_c is not None \
                and self.hottest_c >= stop - within:
            return fast
        return self.s["tick_s"]

    def close(self):
        # type: () -> str
        """End event, CSV closed, summary written; returns the summary path."""
        self.events.emit("record_stopped", ticks=self.ticks)
        self.csv.close()
        path = self.csv.path.replace("samples_", "summary_").replace(".csv", ".json")
        from heatguard import __version__
        gpu = getattr(self.sensors, "gpu_last", None)
        with open(self.events.path) as f:
            mine = [e for e in (json.loads(x) for x in f) if e.get("watchdog_id") == self.id]
        self.summary.write(path, {"record_id": self.id, "watchdog_id": self.id, "session_id": self.session_id,
                                  "final_state": STATE, "heatguard_version": __version__,
                                  "gpu_name": gpu.name if gpu else None, "format": FORMAT,
                                  "platform": (self.s.get("_profile") or {}).get("platform"),
                                  "clock_throttle_mhz": self.s["clock_throttle_mhz"],
                                  "clock_check_util_pct": self.s["clock_check_util_pct"],
                                  "files": {"events": os.path.abspath(self.events.path),
                                            "samples": os.path.abspath(self.csv.path)},
                                  "capabilities": capabilities(self.s, self.machine_last, gpu)}, mine)
        logger.info("recording ended: %d rows; summary %s", self.ticks, path)
        try:
            from heatguard.report import write as write_report
            logger.info("session report: %s", write_report(path, self.s["tick_s"]))
        except Exception as e:  # never let the report break a clean end
            logger.warning("session report not written: %s", e)
        return path
