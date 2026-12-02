"""The watchdog: an independent supervisor that owns the workload.

Every tick it reads the sensors, applies the rules, acts, writes the
heartbeat and, on every state change, the state file and an event. On start it
takes the machine lock and runs recovery when the previous instance did not
finish cleanly. Two safety rules hold throughout:

- it never enters PAUSED_ALERT, CANCELLED or DONE while a workload is alive;
- it never leaves PAUSED_ALERT by itself, and a restored sensor or a finished
  recovery never restarts work without the resume rule and then the start rule.
"""

import json
import logging
import os
import uuid
from typing import Any, Dict, List, Optional

from heatguard.events import EventLog
from heatguard.heartbeat import HeartbeatWriter, boot_id
from heatguard.idle import IdleVerifier
from heatguard.lock import InstanceLock
from heatguard.policy import (FloorMeter, RateRule, alias_spreads, components_at_limit, guarded_summary,
                              hot_components)
from heatguard.rules import Escalation, HoldTimer, SensorMonitor, StopCounter
from heatguard.sensors import SensorSource
from heatguard.statefile import StateFileError, atomic_write_json, read_json
from heatguard.states import INITIAL_STATES, TERMINAL_STATES, State, check_transition
from heatguard.record import SessionSummary, flatten_extras
from heatguard.workload import LaunchError, WorkloadHandle

logger = logging.getLogger(__name__)

# States in which the watchdog itself pauses when monitoring is lost (no workload runs).
_PAUSE_ON_LOSS = (State.WAIT_START, State.COOLING)


def file_paths(settings):
    # type: (Dict[str, Any]) -> Dict[str, str]
    """Where each file lives; state on disk, heartbeat and requests in /run."""
    sd, rd = settings["state_dir"], settings["run_dir"]
    return {
        "state": os.path.join(sd, "state.json"), "events": os.path.join(sd, "events.jsonl"),
        "keeper_events": os.path.join(sd, "keeper_events.jsonl"),
        "heartbeat": os.path.join(rd, "heartbeat.json"), "request": os.path.join(rd, "request.json"),
        "lock": settings["lock_path"],
    }


class Watchdog(object):
    """State machine plus recovery; the CLI wires real parts, tests wire fakes."""

    def __init__(self, settings, command, sensors, launcher, idle, clock, watchdog_id=None, recorder=None,
                 power_reader=None):
        # type: (Dict[str, Any], List[str], SensorSource, Any, IdleVerifier, Any, Optional[str], Any, Any) -> None
        """All collaborators are injected so the logic runs without hardware.

        recorder: optional 1 s CSV writer; power_reader: the power source the idle
        check uses, read during the floor measurement so both use the same figure.
        """
        self.s, self.command, self.sensors = settings, list(command), sensors
        self.launcher, self.idle, self.clock = launcher, idle, clock
        self.id = watchdog_id or uuid.uuid4().hex[:12]
        self.paths = file_paths(settings)
        self.session_id = settings["session_id"] or "session-%s" % self.id
        self.lock = InstanceLock(self.paths["lock"])
        self.heartbeat = HeartbeatWriter(self.paths["heartbeat"], self.id, clock)
        self.events = None  # type: Optional[EventLog]
        self.state = None  # type: Optional[State]
        self.handle = None  # type: Optional[WorkloadHandle]
        self.restart_count, self.launches = 0, 0
        self.last_stop_reason = None  # type: Optional[str]
        self.pause_reason = None  # type: Optional[str]
        self.pause_after_stop, self.final_after_stop = False, None  # type: bool, Optional[State]
        self.need_resume_rule = False
        self.cancel_requested = False
        self._stop_started, self._killed = 0.0, False
        self._was_lost, self._last_log = False, None  # type: bool, Optional[float]
        self.recorder, self.power_reader = recorder, power_reader
        fixed = settings["start_mode"] == "fixed"
        # Fixed levels come from settings; in floor mode they are set by the floor measurement (A6).
        self.start_level = settings["start_max_c"] if fixed else None  # type: Optional[float]
        self.resume_level = settings["resume_max_c"] if fixed else None  # type: Optional[float]
        self.floor = None  # type: Optional[Dict[str, Any]]
        self.hottest = None  # type: Any
        self.hot_now = []  # type: List[Any]
        self.at_limit = []  # type: List[Any]
        self._alias_flagged, self._hot_flagged = set(), set()  # type: set, set
        self._started_mono = clock.monotonic()
        self.summary = SessionSummary()
        self._prochot_on, self._clock_low = False, False
        self._build_rules()

    def _build_rules(self):
        # type: () -> None
        """Rule objects from settings; monitoring loss counts from now."""
        s, now = self.s, self.clock.monotonic()
        self.start_hold = HoldTimer(s["start_hold_s"])
        self.resume_hold = HoldTimer(s["resume_hold_s"])
        self.stop_counter = StopCounter(s["stop_c"], s["stop_hits"])
        self.monitor = SensorMonitor(s["sensor_loss_s"], s["required_sensors"], now)
        self.escalation = Escalation(s["escalation_stops"], s["escalation_window_s"])
        self.rate = RateRule(bool(s["rate_rule_enabled"]), s["rate_window_s"], s["rate_stop_delay_s"],
                             s["stop_c"], s["rate_min_points"])
        self.floor_meter = FloorMeter(s["floor_window_s"], s["floor_max_slope_c_per_min"], s["floor_min_points"])

    # ----- start and recovery -------------------------------------------------

    def start(self):
        # type: () -> None
        """Take the lock (AlreadyRunning propagates), then start fresh or recover."""
        stale = self.lock.acquire({"pid": os.getpid(), "watchdog_id": self.id, "wall": self.clock.wall()})
        try:
            previous = read_json(self.paths["state"])
        except StateFileError as e:
            previous = {"unreadable": str(e)}  # damaged state is doubt, never "nothing to do"
        incomplete = previous is not None and previous.get("state") not in [t.value for t in TERMINAL_STATES]
        if incomplete:
            self.session_id = previous.get("session_id") or self.session_id
        self.events = EventLog(self.paths["events"], self.id, self.session_id, self.clock)
        self.events.emit("watchdog_started", pid=os.getpid(), command=self.command,
                         supervision=self.launcher.supervision, test_mode=bool(self.s["test_mode"]))
        if stale:
            logger.warning("stale lock from a watchdog that did not exit cleanly: %s", stale)
            self.events.emit("stale_lock", previous_holder=stale)
        self._announce_guarded()
        self.heartbeat.beat("STARTING")
        if incomplete or stale:
            self._recover(previous or {}, stale)
            return
        self._enter(State.WAIT_START, "start")

    def _announce_guarded(self):
        # type: () -> None
        """Record which sensors this run guards, on this machine, today (design A7)."""
        try:
            readings = self.sensors.read()
        except Exception as e:  # a failing reader is reported here and handled as sensor loss later
            logger.warning("first sensor read failed: %s", e)
            readings = []
        missing = self.sensors.missing_expected() if hasattr(self.sensors, "missing_expected") else []
        summary = guarded_summary(readings, self.s["component_stop_devices"], missing)
        self.events.emit("sensors_guarded", **summary)
        logger.info("guarding %d chip sensors (%d physical points: %s); components with own limits: %s",
                    len(summary["deciding"]), len(summary["deciding_points"]), ", ".join(summary["deciding_points"]),
                    ", ".join("%s(%s)" % (c["sensor"], c["action"]) for c in summary["components"]) or "none")

    def _recover(self, previous, stale):
        # type: (Dict[str, Any], Optional[Dict[str, Any]]) -> None
        """Find a surviving workload, stop it, verify idle; resume only per policy and [A4]."""
        self.restart_count = int(previous.get("restart_count") or 0)
        self.launches = 1  # the next launch is a restart of the previous execution
        auto = bool(self.s["recovery_auto_resume"])
        self.events.emit("recovery_started", previous_watchdog=previous.get("watchdog_id"),
                         previous_state=previous.get("state"), stale_lock=bool(stale),
                         unreadable=previous.get("unreadable"), auto_resume=auto)
        handle = self._previous_handle(previous)
        self.pause_after_stop, self.last_stop_reason = not auto, "recovery"
        if handle is not None and self.launcher.alive(handle):
            self.events.emit("survivor_found", workload=handle.to_state(),
                             processes=self.launcher.members(handle))
            self.handle = handle
            self._begin_stop("recovery_survivor", pause=not auto)
            return
        self.events.emit("no_survivor")
        self.idle.start(self.clock.monotonic())
        self._enter(State.VERIFY_IDLE, "recovery")

    def _previous_handle(self, previous):
        # type: (Dict[str, Any]) -> Optional[WorkloadHandle]
        """The old workload's identity; None when absent or from an earlier boot."""
        data = previous.get("workload")
        if not data:
            return None
        old_boot, now_boot = previous.get("boot_id"), boot_id()
        if old_boot and now_boot and old_boot != now_boot:
            # Process ids from before a reboot mean nothing now; signalling them
            # could hit unrelated processes. The reboot itself ended the workload.
            self.events.emit("previous_boot", previous_boot=old_boot)
            return None
        return WorkloadHandle.from_state(data)

    # ----- state changes ------------------------------------------------------

    def _enter(self, target, reason):
        # type: (State, str) -> None
        """The only place the state changes: checks, resets holds, persists, records."""
        if self.state is None and target not in INITIAL_STATES:
            raise RuntimeError("cannot begin in %s" % target.value)
        if self.state is not None:
            check_transition(self.state, target)
        if target in TERMINAL_STATES or target is State.PAUSED_ALERT:
            if self.handle is not None and self.launcher.alive(self.handle):
                raise RuntimeError("refusing %s while the workload is alive" % target.value)
            self.handle = None
        previous, self.state = self.state, target
        self.start_hold.reset()
        self.resume_hold.reset()
        self._persist()
        self.events.emit("transition", from_state=previous.value if previous else None,
                         to_state=target.value, reason=reason, restart_count=self.restart_count)
        logger.info("state %s -> %s (%s)", previous.value if previous else "-", target.value, reason)

    def _pause(self, reason):
        # type: (str) -> None
        """Enter PAUSED_ALERT; only an operator or the recovery policy leaves it."""
        self.pause_reason = reason
        self._enter(State.PAUSED_ALERT, reason)

    def _persist(self):
        # type: () -> None
        """Rewrite the state file atomically (durable on disk)."""
        atomic_write_json(self.paths["state"], {
            "watchdog_id": self.id, "session_id": self.session_id, "command": self.command,
            "restart_command": self.s["restart_command"], "state": self.state.value,
            "restart_count": self.restart_count, "last_stop_reason": self.last_stop_reason,
            "pause_reason": self.pause_reason, "supervision": self.launcher.supervision,
            "workload": self.handle.to_state() if self.handle else None,
            "mono": self.clock.monotonic(), "wall": self.clock.wall(), "boot_id": boot_id(),
            "pid": os.getpid(), "start_level_c": self.start_level, "resume_level_c": self.resume_level,
            "floor": self.floor, "settings_provenance": self.s.get("_provenance"),
        })

    # ----- the tick -----------------------------------------------------------

    def tick(self):
        # type: () -> None
        """One cycle: sample, handle requests, apply the current state's rule, beat."""
        now = self.clock.monotonic()
        hottest_c = self._sample(now)
        self._handle_requests(now)
        handlers = {
            State.WAIT_START: self._tick_wait_start, State.RUNNING: self._tick_running,
            State.STOPPING: self._tick_stopping, State.VERIFY_IDLE: self._tick_verify_idle,
            State.COOLING: self._tick_cooling,
        }
        handler = handlers.get(self.state)
        if handler is not None:
            handler(now, hottest_c)
        self.heartbeat.beat(self.state.value)
        self._log_status(now, hottest_c)

    def _sample(self, now):
        # type: (float) -> Optional[float]
        """Read sensors; a reader exception counts as no reading, never as cool."""
        readings, hottest = None, None
        try:
            readings = self.sensors.read()
            hottest = self.sensors.hottest()
        except Exception as e:  # any reader failure is a monitoring failure
            logger.warning("sensor read failed: %s", e)
        self.monitor.update(readings, hottest, now)
        lost = self.monitor.lost(now)
        if lost != self._was_lost:
            self.events.emit("monitoring_lost" if lost else "monitoring_restored")
            self._was_lost = lost
        self.hottest = hottest if hottest is not None and not lost else None
        self._check_extras(readings or [])
        self._check_hardware_signals()
        self._record(readings)
        return self.hottest.temp_c if self.hottest is not None else None

    def _decider(self):
        # type: () -> Dict[str, Any]
        """The deciding sensor, for every start, stop and resume record (design A7)."""
        h = self.hottest
        if h is None:
            return {"sensor": None, "label": None, "value_c": None}
        return {"sensor": h.sensor, "label": h.label, "value_c": h.temp_c}

    def _check_extras(self, readings):
        # type: (List[Any]) -> None
        """Alias disagreement and hot components: one event when each starts and ends."""
        spreads = dict(alias_spreads(readings, self.s["alias_tolerance_c"]))
        for group in set(spreads) ^ self._alias_flagged:
            kind = "alias_disagreement" if group in spreads else "alias_agreement_restored"
            self.events.emit(kind, group=group, spread_c=spreads.get(group))
        self._alias_flagged = set(spreads)
        self.hot_now = hot_components(readings, self.s["component_margin_c"])
        self.at_limit = components_at_limit(readings, self.s["component_stop_devices"])
        names = {r.sensor: r for r in self.hot_now}
        for name in set(names) ^ self._hot_flagged:
            r = names.get(name)
            self.events.emit("component_hot" if r else "component_cooled", sensor=name,
                             value_c=r.temp_c if r else None, limit_c=r.limit_c if r else None)
        self._hot_flagged = set(names)

    def _check_hardware_signals(self):
        # type: () -> None
        """PROCHOT (spark_hwmon) and a low GPU clock under load: one event when each starts and ends."""
        extras = getattr(self.sensors, "extras_last", None) or {}
        prochot = bool((extras.get("status") or {}).get("prochot"))
        if prochot != self._prochot_on:
            self.events.emit("prochot_active" if prochot else "prochot_cleared",
                             pl_level=(extras.get("status") or {}).get("pl_level"), **self._decider())
            self._prochot_on = prochot
        gpu, limit = getattr(self.sensors, "gpu_last", None), self.s["clock_throttle_mhz"]
        low = bool(limit and gpu is not None and gpu.clock_mhz and gpu.util_pct is not None
                   and gpu.util_pct >= self.s["clock_check_util_pct"] and gpu.clock_mhz < limit)
        if low != self._clock_low:
            self.events.emit("clock_throttled" if low else "clock_recovered",
                             clock_mhz=gpu.clock_mhz if gpu else None, limit_mhz=limit)
            self._clock_low = low

    def _record(self, readings):
        # type: (Optional[List[Any]]) -> None
        """One CSV row per tick, when recording is on."""
        if self.recorder is None:
            return
        d = self._decider()
        base = {"wall": round(self.clock.wall(), 3), "mono": round(self.clock.monotonic(), 3),
                "state": self.state.value if self.state else "", "hottest_c": d["value_c"],
                "hottest_sensor": d["sensor"], "restart_count": self.restart_count}
        extras = getattr(self.sensors, "extras_last", None) or {}
        gpu = getattr(self.sensors, "gpu_last", None)
        self.summary.update(readings or [], gpu, extras, self.s["clock_check_util_pct"])
        self.recorder.write(base, readings, gpu, flatten_extras(extras))

    def _handle_requests(self, now):
        # type: (float) -> None
        """Operator requests arrive as a file; a signal can also ask to cancel."""
        request = self._take_request()
        action = request.get("action") if request else None
        if self.cancel_requested or action == "cancel":
            self.cancel_requested = False
            self._cancel()
            return
        if action == "resume":
            self._operator_resume(now)
        elif action is not None:
            self.events.emit("request_refused", action=action, reason="unknown action")

    def _take_request(self):
        # type: () -> Optional[Dict[str, Any]]
        """Read and remove the request file; a damaged one is recorded and dropped."""
        try:
            request = read_json(self.paths["request"])
        except StateFileError as e:
            self.events.emit("request_refused", reason=str(e))
            request = None
        if os.path.exists(self.paths["request"]):
            os.remove(self.paths["request"])
        return request

    def _cancel(self):
        # type: () -> None
        """Cancel the batch; a live workload is stopped first."""
        if self.state in TERMINAL_STATES:
            return
        if self.state is State.STOPPING:
            self.final_after_stop = State.CANCELLED
            return
        if self.handle is not None and self.launcher.alive(self.handle):
            self._begin_stop("cancelled", pause=False, final=State.CANCELLED)
            return
        self._enter(State.CANCELLED, "cancelled")

    def _operator_resume(self, now):
        # type: (float) -> None
        """PAUSED_ALERT -> WAIT_START, which then needs the resume rule and the start rule."""
        if self.state is not State.PAUSED_ALERT:
            self.events.emit("request_refused", action="resume", reason="not paused")
            return
        if self.monitor.lost(now):
            self.events.emit("request_refused", action="resume", reason="monitoring lost")
            return
        self.need_resume_rule, self.pause_reason = True, None
        self._enter(State.WAIT_START, "operator_resume")

    # ----- per-state rules ----------------------------------------------------

    def _tick_wait_start(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """Resume rule first when coming from a pause or recovery, then the start rule."""
        if self.monitor.lost(now):
            self._pause("sensor_loss")
            return
        if self.start_level is None:
            self._measure_floor(now, hottest_c)
            return
        if self.need_resume_rule:
            if self.resume_hold.update(hottest_c is not None and hottest_c <= self.resume_level, now):
                self.need_resume_rule = False
                self.events.emit("resume_rule_met", resume_level_c=self.resume_level, **self._decider())
            return
        if self.start_hold.update(hottest_c is not None and hottest_c <= self.start_level, now):
            self.events.emit("start_rule_met", start_level_c=self.start_level, **self._decider())
            self._launch()

    def _measure_floor(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """Design A6: after the settle time, a stable window sets the start and resume levels."""
        s = self.s
        settled_at = self._started_mono + s["floor_settle_s"]
        if now < settled_at:
            return  # the server may still be loading: a floor taken now comes out too high
        power = self.power_reader.read().power_w if self.power_reader is not None else None
        result = self.floor_meter.add(now, hottest_c, power)
        if result is None or not result.stable:
            if now - settled_at > s["floor_timeout_s"]:
                self.events.emit("floor_measured", outcome="not_stable", last=result._asdict() if result else None)
                self._pause("floor_not_stable")
            return
        self.floor = dict(result._asdict(), sensor=self._decider()["sensor"])
        if result.floor_c > s["floor_max_c"]:
            self.events.emit("floor_measured", outcome="too_high", floor_max_c=s["floor_max_c"], **self.floor)
            self._pause("floor_too_high")
            return
        self.start_level = min(result.floor_c + s["floor_margin_c"], s["start_cap_c"])
        self.resume_level = max(s["resume_max_c"], self.start_level)
        if getattr(self.idle, "idle_power_w", "absent") is None and result.idle_power_w is not None:
            self.idle.idle_power_w = result.idle_power_w  # the loaded-idle power reference (A5)
        self.events.emit("floor_measured", outcome="ok", start_level_c=self.start_level,
                         resume_level_c=self.resume_level, **self.floor)
        self._persist()

    def _launch(self):
        # type: () -> None
        """Start or restart the workload; the restart ceiling ends in PAUSED_ALERT."""
        command = self.command
        if self.launches > 0:
            if self.restart_count >= self.s["restart_ceiling"]:
                self._pause("restart_ceiling")
                return
            self.restart_count += 1
            command = self.s["restart_command"] or self.command
        try:
            self.handle = self.launcher.launch(command, self.launches)
        except LaunchError as e:
            self.events.emit("launch_failed", error=str(e))
            self._pause("launch_failed")
            return
        self.launches += 1
        self.stop_counter.count = 0
        self._enter(State.RUNNING, "start_rule_met" if self.launches == 1 else "restart")

    def _tick_running(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """Watch for exit, monitoring loss and the absolute stop rule."""
        code = self.launcher.poll_exit(self.handle)
        if code is not None:
            self._workload_exited(code)
            return
        if self.monitor.lost(now):
            self._begin_stop("sensor_loss", pause=True)
            return
        rate_fired = self.rate.update(now, hottest_c)  # fed every tick so its window stays current
        if self.stop_counter.update(hottest_c):
            self.escalation.record(now)
            self.events.emit("stop_rule", stop_c=self.s["stop_c"], hits=self.s["stop_hits"], **self._decider())
            self._begin_stop("over_temperature", pause=False)
        elif rate_fired:
            self.escalation.record(now)
            self.events.emit("rate_rule", projected_c=self.rate.last_projection, **self._decider())
            self._begin_stop("rate_of_rise", pause=False)
        elif self._prochot_on and self.s["prochot_stop"]:
            self.events.emit("prochot_stop", **self._decider())
            self._begin_stop("prochot", pause=False)
        elif self.at_limit:
            r = self.at_limit[0]
            self.events.emit("component_limit", sensor=r.sensor, value_c=r.temp_c, limit_c=r.limit_c,
                             limit_source=(r.raw or {}).get("limit_source"))
            self._begin_stop("component_limit", pause=True)

    def _workload_exited(self, code):
        # type: (int) -> None
        """Exit 0 with nothing left is DONE; anything else waits for a person."""
        self.events.emit("workload_exited", code=code)
        if self.launcher.alive(self.handle):
            self._begin_stop("leftover_processes", pause=True)
            return
        if code == 0:
            self._enter(State.DONE, "workload_completed")
            return
        self._pause("workload_failed")

    def _begin_stop(self, reason, pause, final=None):
        # type: (str, bool, Optional[State]) -> None
        """Polite stop now; forced stop after stop_grace_s (see _tick_stopping)."""
        self.last_stop_reason, self.pause_after_stop, self.final_after_stop = reason, pause, final
        self._stop_started, self._killed = self.clock.monotonic(), False
        self.launcher.terminate(self.handle)
        self._enter(State.STOPPING, reason)

    def _tick_stopping(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """Wait for the workload to end; force it after the grace time."""
        if self.launcher.alive(self.handle):
            if not self._killed and now - self._stop_started >= self.s["stop_grace_s"]:
                self.events.emit("forced_kill", processes=self.launcher.members(self.handle))
                self.launcher.kill(self.handle)
                self._killed = True
            return
        self.events.emit("workload_stopped", forced=self._killed)
        self.handle = None
        if self.final_after_stop is State.CANCELLED:
            self._enter(State.CANCELLED, "cancelled")
            return
        self.idle.start(now)
        self._enter(State.VERIFY_IDLE, self.last_stop_reason or "stopped")

    def _tick_verify_idle(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """Unverified idle pauses (outside test mode); then pause, escalate or cool."""
        result = self.idle.poll(now)
        if result is None:
            return
        self.events.emit("idle_result", verified=result.verified, note=result.note,
                         accepted_in_test_mode=not result.verified and bool(self.s["test_mode"]))
        # The stop's own cause (sensor loss, recovery) is the more useful pause
        # reason; the unverified idle is already in the idle_result event.
        if self.pause_after_stop:
            self._pause(self.last_stop_reason or "paused")
        elif not result.verified and not self.s["test_mode"]:
            self._pause("idle_not_verified")
        elif self.escalation.exceeded(now):
            self._pause("escalation")
        else:
            self._enter(State.COOLING, "idle_ok")

    def _tick_cooling(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """Resume rule; then WAIT_START applies the start rule."""
        if self.monitor.lost(now):
            self._pause("sensor_loss")
            return
        if self.resume_hold.update(hottest_c is not None and hottest_c <= self.resume_level, now):
            self.need_resume_rule = False
            self.events.emit("resume_rule_met", resume_level_c=self.resume_level, **self._decider())
            self._enter(State.WAIT_START, "resume_rule_met")

    # ----- loop and exit ------------------------------------------------------

    def _log_status(self, now, hottest_c):
        # type: (float, Optional[float]) -> None
        """A progress line every log_every_s, so a long run visibly works."""
        if self._last_log is not None and now - self._last_log < self.s["log_every_s"]:
            return
        self._last_log = now
        d = self._decider()
        logger.info("status: state=%s hottest=%s C (%s) start_level=%s restarts=%d pause_reason=%s",
                    self.state.value, "none" if hottest_c is None else "%.1f" % hottest_c, d["sensor"],
                    self.start_level, self.restart_count, self.pause_reason)

    def run(self):
        # type: () -> State
        """Tick every tick_s until DONE or CANCELLED, then exit cleanly."""
        while self.state not in TERMINAL_STATES:
            started = self.clock.monotonic()
            self.tick()
            self.clock.sleep(self.s["tick_s"] - (self.clock.monotonic() - started))
        self.close()
        return self.state

    def close(self):
        # type: () -> None
        """Clean exit only: remove the heartbeat and release the lock."""
        self.heartbeat.remove()
        self.lock.release()
        if self.recorder is not None:
            self.recorder.close()
            self._write_summary()

    def _write_summary(self):
        # type: () -> None
        """summary_<session>_<watchdog>.json next to the CSV: peaks, power, PROCHOT, stops."""
        import platform as pf
        from heatguard import __version__
        try:
            with open(self.paths["events"]) as f:
                mine = [e for e in (json.loads(x) for x in f) if e.get("watchdog_id") == self.id]
        except (OSError, ValueError) as e:
            logger.warning("summary: cannot read events: %s", e)
            mine = []
        gpu = getattr(self.sensors, "gpu_last", None)
        header = {"watchdog_id": self.id, "session_id": self.session_id, "final_state": self.state.value,
                  "heatguard_version": __version__, "kernel": pf.release(), "gpu_name": gpu.name if gpu else None,
                  "floor": self.floor, "start_level_c": self.start_level, "stop_c": self.s["stop_c"],
                  "restart_count": self.restart_count}
        path = self.recorder.path.replace("samples_", "summary_").replace(".csv", ".json")
        self.summary.write(path, header, mine)
        logger.info("session summary: %s", path)
