"""heatguard-gb10: the NVIDIA GB10 platform for heatguard (DGX Spark, Acer GN100 and other GB10 systems).

Registers the GB10 profile under the "heatguard.platforms" entry point group.
The profile lists the seven ACPI zones the platform must have, the firmware
channels that report the same points, and the policy values with provenance.
"""

import os

__version__ = "0.4.0.dev13"

PROFILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gb10.json")


def platform():
    """Entry point: the platform's name and profile file."""
    return {"name": "gb10", "profile_path": PROFILE_PATH}
