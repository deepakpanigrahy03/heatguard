"""macOS thermal pressure as heatguard's chip sensor.

Apple Silicon does not publish chip temperatures through a public interface. macOS
publishes a thermal pressure level for the whole machine (NSProcessInfo.thermalState),
readable without root: 0 nominal, 1 fair, 2 serious, 3 critical. heatguard treats the
level as the deciding reading, so the Mac profile stops at a level (e.g. 2, serious)
instead of a temperature. Read through the Objective-C runtime with ctypes: no extra
package needed.
"""

import ctypes
import ctypes.util
import time
from typing import Callable, List, Optional

from heatguard.sensors import CHIP, FAILED, FRESH, Reading, SensorSource

LEVEL_NAMES = {0: "nominal", 1: "fair", 2: "serious", 3: "critical"}
SENSOR = "macos.thermal_pressure"
LABEL = "macOS thermal pressure (0 nominal, 1 fair, 2 serious, 3 critical)"


def read_thermal_state():
    # type: () -> Optional[int]
    """NSProcessInfo.processInfo.thermalState, or None when it cannot be read."""
    try:
        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc") or "/usr/lib/libobjc.A.dylib")
        ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.restype = ctypes.c_void_p
        send = objc.objc_msgSend
        send.restype, send.argtypes = ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]
        info = send(objc.objc_getClass(b"NSProcessInfo"), objc.sel_registerName(b"processInfo"))
        send.restype = ctypes.c_long
        state = int(send(info, objc.sel_registerName(b"thermalState")))
        return state if state in LEVEL_NAMES else None
    except (OSError, AttributeError, TypeError):
        return None


class MacPressureSource(SensorSource):
    """One chip reading: the thermal pressure level (the reader is injectable for tests)."""

    def __init__(self, profile, reader=None):
        # type: (dict, Optional[Callable[[], Optional[int]]]) -> None
        """profile: the Mac profile; reader: returns the level or None."""
        SensorSource.__init__(self)
        self.profile, self.reader = profile, reader or read_thermal_state
        self.gpu_last, self.extras_last = None, {}

    def missing_expected(self):
        # type: () -> List[str]
        """The pressure level must be readable before protecting."""
        return [] if self.reader() is not None else ["macOS thermal pressure (NSProcessInfo)"]

    def _read(self):
        # type: () -> List[Reading]
        """The level, as a chip reading in unit "level"."""
        level, now = self.reader(), time.monotonic()
        raw = {"raw": level, "unit": "level", "value_c": level, "name": LEVEL_NAMES.get(level),
               "source": "NSProcessInfo.thermalState"}
        if level is None:
            return [Reading(SENSOR, None, FAILED, now, raw, CHIP, "pressure", LABEL)]
        return [Reading(SENSOR, float(level), FRESH, now, raw, CHIP, "pressure", LABEL)]
