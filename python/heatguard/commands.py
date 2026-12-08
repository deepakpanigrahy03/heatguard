"""Command inbox for a supervising runner (runner-watchdog protocol, format 1).

A runner (for example the A-LEMS campaign runner) sends commands as files; the watchdog
handles each command once and records its first outcome. Files in the state folder:

  commands/<command_id>.json   written by the runner (atomic rename)
  command_acks.jsonl           appended here: one line per first outcome, flushed to disk
  watchdog_status.json         written here: what the runner needs to orchestrate

Idempotency: a command whose command_id already has an ack is never handled again; its
first outcome stands. A runner that restarts asks for the outcome of a command id before
sending anything again, so a duplicate resume never starts the same attempt twice.

The watchdog journal stays authoritative for thermal decisions, workload stops, idle
verification and recovery; the runner's journal for steps, retries and orchestration.
"""

import json
import os
from typing import Any, Callable, Dict, List, Optional, Tuple

from heatguard.statefile import append_line, atomic_write_json, read_json

PROTOCOL = 1
COMMAND_TYPES = ("supervise", "stop", "resume", "reconcile", "status")

# Workload states the runner sees (mapped from watchdog states by workload_view).
RUNNING, EXITED, STOPPED_THERMAL, STOPPED, PAUSED, NONE = (
    "running", "exited", "stopped_thermal", "stopped", "paused_alert", "none")

Handler = Callable[[Dict[str, Any]], Tuple[str, Optional[str], Optional[int]]]


class CommandInbox(object):
    """Reads command files, calls one handler per command type, records first outcomes."""

    def __init__(self, state_dir, watchdog_id, handlers):
        # type: (str, str, Dict[str, Handler]) -> None
        """handlers: command type -> fn(command) returning (outcome, detail, watchdog event seq)."""
        self.dir, self.watchdog_id, self.handlers = state_dir, watchdog_id, handlers
        os.makedirs(os.path.join(state_dir, "commands"), exist_ok=True)
        self._acks = self._load_acks()

    def _ack_path(self):
        return os.path.join(self.dir, "command_acks.jsonl")

    def _load_acks(self):
        # type: () -> Dict[str, Dict[str, Any]]
        """First outcome per command id (later duplicates in the file, if any, are ignored)."""
        acks = {}  # type: Dict[str, Dict[str, Any]]
        if not os.path.exists(self._ack_path()):
            return acks
        with open(self._ack_path()) as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # torn last line after a crash
                acks.setdefault(rec.get("command_id"), rec)
        return acks

    def outcome(self, command_id):
        # type: (str) -> Optional[Dict[str, Any]]
        return self._acks.get(command_id)

    def poll(self):
        # type: () -> List[Dict[str, Any]]
        """Handle every waiting command once, oldest first. Returns the acks written this call."""
        folder = os.path.join(self.dir, "commands")
        names = sorted((n for n in os.listdir(folder) if n.endswith(".json")),
                       key=lambda n: os.path.getmtime(os.path.join(folder, n)))
        written = []
        for name in names:
            path = os.path.join(folder, name)
            try:
                cmd = read_json(path)
            except Exception:
                cmd = None   # read_json may raise on a half-written file
            if cmd is None:
                continue  # half-written by the runner; picked up on the next poll
            ack = self._handle(cmd)
            if ack is not None:
                written.append(ack)
            os.remove(path)
        return written

    def _handle(self, cmd):
        # type: (Dict[str, Any]) -> Optional[Dict[str, Any]]
        """One command: refuse unknown types, never handle a command id twice."""
        cid = cmd.get("command_id")
        if not cid or cid in self._acks:
            return None
        ctype = cmd.get("command_type")
        if cmd.get("protocol") != PROTOCOL or ctype not in self.handlers:
            outcome, detail, seq = "refused", "unsupported protocol or command type %r" % ctype, None
        else:
            try:
                outcome, detail, seq = self.handlers[ctype](cmd)
            except Exception as e:  # a handler bug is reported as refused, never as accepted
                outcome, detail, seq = "refused", "%s: %s" % (type(e).__name__, e), None
        ack = {"command_id": cid, "command_type": ctype, "outcome": outcome, "detail": detail,
               "watchdog_id": self.watchdog_id, "watchdog_seq": seq, "protocol": PROTOCOL}
        append_line(self._ack_path(), json.dumps(ack, sort_keys=True))
        self._acks[cid] = ack
        return ack


def workload_view(state, workload_alive, last_exit_code, stop_initiator):
    # type: (str, bool, Optional[int], Optional[str]) -> str
    """Map a watchdog state onto the runner's workload states."""
    if state == "PAUSED_ALERT":
        return PAUSED
    if state in ("STOPPING", "VERIFY_IDLE", "COOLING") or (state == "WAIT_START" and stop_initiator == "thermal"):
        return STOPPED if stop_initiator == "runner" else STOPPED_THERMAL
    if workload_alive:
        return RUNNING
    if last_exit_code is not None:
        return EXITED
    return NONE


def write_status(state_dir, **fields):
    # type: (str, Any) -> None
    """watchdog_status.json: state, workload, exit_code, start_conditions_met, hottest_c, reason, pid."""
    atomic_write_json(os.path.join(state_dir, "watchdog_status.json"), dict(fields, protocol=PROTOCOL))
