"""Signals that start and end: one event when each starts and one when it ends.

Shared by the watchdog (which also acts on some of them) and `heatguard record`
(which only writes them down), so both logs use the same event kinds and fields.
"""

from typing import Any, Dict, List, Optional

from heatguard.policy import alias_spreads, hot_components


class SignalTracker(object):
    """Alias disagreement, components near their limit, PROCHOT and a throttled GPU clock."""

    def __init__(self, events, settings):
        # type: (Any, Dict[str, Any]) -> None
        """events: an EventLog; settings: alias_tolerance_c, component_margin_c,
        clock_throttle_mhz, clock_check_util_pct."""
        self.events, self.s = events, settings
        self.alias_flagged, self.hot_flagged = set(), set()  # type: set, set
        self.hot_now = []  # type: List[Any]
        self.prochot_on, self.clock_low = False, False

    def update(self, readings, extras, gpu, decider):
        # type: (List[Any], Dict[str, Any], Any, Dict[str, Any]) -> None
        """Compare this tick with the last one and emit an event for every change."""
        self._aliases(readings)
        self._components(readings)
        self._prochot(extras or {}, decider)
        self._clock(gpu)

    def _aliases(self, readings):
        # type: (List[Any]) -> None
        """Copies of one physical point that read further apart than the tolerance."""
        spreads = dict(alias_spreads(readings, self.s["alias_tolerance_c"]))
        for group in set(spreads) ^ self.alias_flagged:
            kind = "alias_disagreement" if group in spreads else "alias_agreement_restored"
            self.events.emit(kind, group=group, spread_c=spreads.get(group))
        self.alias_flagged = set(spreads)

    def _components(self, readings):
        # type: (List[Any]) -> None
        """Components within component_margin_c of their own limit."""
        self.hot_now = hot_components(readings, self.s["component_margin_c"])
        names = {r.sensor: r for r in self.hot_now}
        for name in set(names) ^ self.hot_flagged:
            r = names.get(name)
            self.events.emit("component_hot" if r else "component_cooled", sensor=name,
                             value_c=r.temp_c if r else None, limit_c=r.limit_c if r else None)
        self.hot_flagged = set(names)

    def _prochot(self, extras, decider):
        # type: (Dict[str, Any], Dict[str, Any]) -> None
        """PROCHOT from spark_hwmon (absent: never on)."""
        status = extras.get("status") or {}
        on = bool(status.get("prochot"))
        if on != self.prochot_on:
            self.events.emit("prochot_active" if on else "prochot_cleared", pl_level=status.get("pl_level"),
                             tj_max_c=status.get("tj_max_c"), **decider)
            self.prochot_on = on

    def _clock(self, gpu):
        # type: (Optional[Any]) -> None
        """GPU clock below clock_throttle_mhz while utilisation is at or above clock_check_util_pct."""
        limit = self.s["clock_throttle_mhz"]
        low = bool(limit and gpu is not None and gpu.clock_mhz and gpu.util_pct is not None
                   and gpu.util_pct >= self.s["clock_check_util_pct"] and gpu.clock_mhz < limit)
        if low != self.clock_low:
            self.events.emit("clock_throttled" if low else "clock_recovered",
                             clock_mhz=gpu.clock_mhz if gpu else None, limit_mhz=limit)
            self.clock_low = low
