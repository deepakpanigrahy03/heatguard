"""heatguard-x86: Intel x86 platform for heatguard (Linux, coretemp): laptops and desktops.

Registers the "x86-intel" profile under the "heatguard.platforms" entry point group.
"""

import os

__version__ = "0.4.0.dev14"

PROFILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "x86_intel.json")


def platform():
    """Entry point: the platform's name and profile file."""
    return {"name": "x86-intel", "profile_path": PROFILE_PATH}
