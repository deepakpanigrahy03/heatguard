"""heatguard: keeps a machine thermally safe while long AI workloads run.

This version provides the crash-safe watchdog core: states, machine lock,
atomic state file, recovery, keeper process, heartbeat and event log.
Verified idle, profiles, the rate-of-rise rule and recording come later.
"""

__version__ = "0.4.0.dev13"
