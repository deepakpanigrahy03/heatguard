"""Watchdog states and the allowed moves between them (design section 7)."""

from enum import Enum


class State(str, Enum):
    """One state at a time; str-based so it writes cleanly to JSON."""

    WAIT_START = "WAIT_START"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    VERIFY_IDLE = "VERIFY_IDLE"
    COOLING = "COOLING"
    PAUSED_ALERT = "PAUSED_ALERT"
    CANCELLED = "CANCELLED"
    DONE = "DONE"


# The design allows "any -> PAUSED_ALERT" and "any -> CANCELLED". The watchdog
# adds one rule on top: it never enters either while a workload is alive; it
# stops the workload first (see Watchdog._enter).
TRANSITIONS = {
    State.WAIT_START: {State.RUNNING, State.PAUSED_ALERT, State.CANCELLED, State.DONE},
    State.RUNNING: {State.STOPPING, State.DONE, State.PAUSED_ALERT, State.CANCELLED},
    State.STOPPING: {State.VERIFY_IDLE, State.PAUSED_ALERT, State.CANCELLED, State.DONE},
    State.VERIFY_IDLE: {State.COOLING, State.PAUSED_ALERT, State.CANCELLED, State.DONE},
    State.COOLING: {State.WAIT_START, State.PAUSED_ALERT, State.CANCELLED, State.DONE},
    State.PAUSED_ALERT: {State.WAIT_START, State.CANCELLED},
    State.CANCELLED: set(),
    State.DONE: set(),
}

# States a watchdog may begin in: normal start, or recovery after a crash.
INITIAL_STATES = {State.WAIT_START, State.STOPPING, State.VERIFY_IDLE}

TERMINAL_STATES = {State.DONE, State.CANCELLED}


class IllegalTransition(RuntimeError):
    """A move that is not on the design's list."""


def check_transition(current, target):
    # type: (State, State) -> None
    """Raise IllegalTransition unless current -> target is allowed."""
    if target not in TRANSITIONS[current]:
        raise IllegalTransition("%s -> %s is not allowed" % (current.value, target.value))
