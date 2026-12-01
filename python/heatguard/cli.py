"""Command line: heatguard run | status | resume | cancel | probe.

  heatguard run --settings FILE [--set key=value ...] -- <workload command>
  heatguard status --settings FILE          state file and heartbeat, as JSON
  heatguard resume --settings FILE          ask a paused watchdog to resume (resume rule, then start rule)
  heatguard cancel --settings FILE          stop the workload and end the batch
  heatguard probe --settings FILE           one sensor read, as JSON
"""

import argparse
import json
import logging
import signal
import sys
import time
import uuid
from dataclasses import asdict
from typing import List, Optional

from heatguard.clock import SystemClock
from heatguard.heartbeat import read_heartbeat
from heatguard.idle import PlaceholderIdleVerifier
from heatguard.lock import AlreadyRunning
from heatguard.sensors import load_source
from heatguard.settings import SettingsError, load_settings
from heatguard.statefile import atomic_write_json, read_json
from heatguard.states import State
from heatguard.watchdog import Watchdog, file_paths
from heatguard.workload import LaunchError, Launcher

logger = logging.getLogger("heatguard")

EXIT_OK, EXIT_ERROR, EXIT_REFUSED, EXIT_CANCELLED = 0, 1, 2, 3


def _parser():
    # type: () -> argparse.ArgumentParser
    """Shared options on every subcommand."""
    p = argparse.ArgumentParser(prog="heatguard", description="Thermal watchdog for long workloads.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "status", "resume", "cancel", "probe"):
        sp = sub.add_parser(name)
        sp.add_argument("--settings", help="settings file (JSON or YAML)")
        sp.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
        if name == "run":
            sp.add_argument("command", nargs=argparse.REMAINDER)
    return p


def _out(data):
    # type: (object) -> None
    """Command output (not logging) goes to stdout as JSON."""
    sys.stdout.write(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n")


def cmd_run(settings, command):
    # type: (dict, List[str]) -> int
    """Run the watchdog in the foreground until DONE or CANCELLED."""
    command = command[1:] if command[:1] == ["--"] else command
    if not command:
        logger.error("no workload command after --")
        return EXIT_REFUSED
    clock = SystemClock()
    watchdog_id = uuid.uuid4().hex[:12]
    paths = file_paths(settings)
    sensors = load_source(settings["sensor_source"], settings["sensor_source_options"],
                         settings["sensor_source_path"])
    launcher = Launcher(settings, watchdog_id, paths["heartbeat"], paths["keeper_events"])
    idle = PlaceholderIdleVerifier(settings["idle_placeholder_wait_s"])
    dog = Watchdog(settings, command, sensors, launcher, idle, clock, watchdog_id)
    # SIGTERM / SIGINT mean "stop the batch": the workload must not outlive supervision.
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: setattr(dog, "cancel_requested", True))
    logger.info("watchdog %s starting: supervision=%s test_mode=%s", watchdog_id,
                launcher.supervision, settings["test_mode"])
    dog.start()
    final = dog.run()
    return EXIT_OK if final is State.DONE else EXIT_CANCELLED


def cmd_status(settings):
    # type: (dict) -> int
    """State file plus heartbeat freshness."""
    paths = file_paths(settings)
    beat = read_heartbeat(paths["heartbeat"], settings["heartbeat_stale_s"], time.monotonic())
    _out({"state_file": read_json(paths["state"]), "heartbeat": beat._asdict()})
    return EXIT_OK


def cmd_request(settings, action):
    # type: (dict, str) -> int
    """Leave a request for the running watchdog; it acts on its next tick."""
    path = file_paths(settings)["request"]
    atomic_write_json(path, {"action": action, "wall": time.time()}, durable=False)
    logger.info("request %r written to %s", action, path)
    return EXIT_OK


def cmd_probe(settings):
    # type: (dict) -> int
    """One read of the configured sensor source."""
    source = load_source(settings["sensor_source"], settings["sensor_source_options"],
                         settings["sensor_source_path"])
    readings = source.read()
    hottest = source.hottest()
    _out({"readings": [asdict(r) for r in readings], "hottest": asdict(hottest) if hottest else None})
    return EXIT_OK


def main(argv=None):
    # type: (Optional[List[str]]) -> int
    """Entry point for the heatguard command."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    args = _parser().parse_args(sys.argv[1:] if argv is None else argv)
    try:
        settings = load_settings(args.settings, overrides=args.set)
    except (SettingsError, OSError) as e:
        logger.error("settings: %s", e)
        return EXIT_REFUSED
    try:
        if args.cmd == "run":
            return cmd_run(settings, args.command)
        if args.cmd == "status":
            return cmd_status(settings)
        if args.cmd == "probe":
            return cmd_probe(settings)
        return cmd_request(settings, args.cmd)
    except AlreadyRunning as e:
        logger.error("%s", e)
        return EXIT_REFUSED
    except LaunchError as e:
        logger.error("launch: %s", e)
        return EXIT_REFUSED


if __name__ == "__main__":
    sys.exit(main())
