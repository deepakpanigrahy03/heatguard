"""heatguard-mac: macOS platform for heatguard: thermal pressure on Apple Silicon.

Registers the "mac" profile under the "heatguard.platforms" entry point group.
"""

import os

__version__ = "0.4.0.dev11"

PROFILE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "mac.json")


def platform():
    """Entry point: the platform's name and profile file."""
    return {"name": "mac", "profile_path": PROFILE_PATH}
