"""Append-only event log (JSONL), flushed to disk at once for every event.

Each line carries the watchdog id and a sequence number that starts at 1 for
each watchdog instance; the pair is the key for idempotent ingestion later.
The full recording format arrives in a later step.
"""

import json
import os
from typing import Any

from heatguard.statefile import append_line


class EventLog(object):
    """One JSON object per line; never rewritten, only appended."""

    def __init__(self, path, watchdog_id, session_id, clock):
        # type: (str, str, str, Any) -> None
        """The file is opened per event, so a crash never holds a partial buffer."""
        self.path, self.watchdog_id, self.session_id, self.clock = path, watchdog_id, session_id, clock
        self.seq = 0
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)

    def emit(self, kind, **fields):
        # type: (str, Any) -> int
        """
        Append one event and flush it to disk.

        Args:
            kind: event name, e.g. "transition", "recovery_started".
            fields: extra JSON-serialisable values.

        Returns:
            The sequence number given to the event.
        """
        self.seq += 1
        record = dict(fields, watchdog_id=self.watchdog_id, session_id=self.session_id,
                      seq=self.seq, kind=kind, mono=self.clock.monotonic(), wall=self.clock.wall())
        append_line(self.path, json.dumps(record, sort_keys=True))
        return self.seq
