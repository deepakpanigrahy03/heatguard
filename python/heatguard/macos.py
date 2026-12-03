"""macOS sensors for heatguard: die temperatures and the thermal pressure level.

Die temperatures: Apple Silicon publishes its on-chip temperature probes (PMU tdie*,
tdev*, the SSD's NAND sensor) through IOHIDEventSystemClient, the same interface and
constants as sensors.m (Koan-Sin Tan, BSD 3-Clause) used by A-LEMS. Read here with
ctypes: no root, no compiled helper. Apple publishes no chip limit, so the profile's die
stop level is inferred, not published.

Thermal pressure: NSProcessInfo.thermalState, readable without root: 0 nominal,
1 fair, 2 serious, 3 critical. Reported as a component with its own limit (2), so a
"serious" level stops the batch through the component rule.
"""

import ctypes
import ctypes.util
import time
from typing import Callable, Dict, List, Optional

from heatguard.sensors import CHIP, COMPONENT, FAILED, FRESH, INVALID, Reading, SensorSource

LEVEL_NAMES = {0: "nominal", 1: "fair", 2: "serious", 3: "critical"}
PRESSURE = "macos.thermal_pressure"
PRESSURE_LABEL = "macOS thermal pressure level (0 to 3)"
EXCLUDED = ("tcal",)  # calibration constants: fixed value, not a live reading

_PAGE_APPLE_VENDOR, _USAGE_TEMPERATURE, _EVENT_TEMPERATURE = 0xFF00, 5, 15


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


class HidTemperatures(object):
    """Every temperature sensor macOS lists through IOHIDEventSystemClient, by product name."""

    def __init__(self):
        # type: () -> None
        """Loads the frameworks once; .read() is then cheap."""
        c = ctypes
        self.iokit = c.cdll.LoadLibrary("/System/Library/Frameworks/IOKit.framework/IOKit")
        self.cf = c.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cf, io, vp = self.cf, self.iokit, c.c_void_p
        cf.CFStringCreateWithCString.restype = vp
        cf.CFStringCreateWithCString.argtypes = [vp, c.c_char_p, c.c_uint32]
        cf.CFNumberCreate.restype, cf.CFNumberCreate.argtypes = vp, [vp, c.c_long, vp]
        cf.CFDictionaryCreate.restype = vp
        cf.CFDictionaryCreate.argtypes = [vp, vp, vp, c.c_long, vp, vp]
        cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = c.c_long, [vp]
        cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = vp, [vp, c.c_long]
        cf.CFStringGetCString.restype = c.c_bool
        cf.CFStringGetCString.argtypes = [vp, c.c_char_p, c.c_long, c.c_uint32]
        cf.CFRelease.argtypes = [vp]
        io.IOHIDEventSystemClientCreate.restype, io.IOHIDEventSystemClientCreate.argtypes = vp, [vp]
        io.IOHIDEventSystemClientSetMatching.argtypes = [vp, vp]
        io.IOHIDEventSystemClientCopyServices.restype, io.IOHIDEventSystemClientCopyServices.argtypes = vp, [vp]
        io.IOHIDServiceClientCopyProperty.restype, io.IOHIDServiceClientCopyProperty.argtypes = vp, [vp, vp]
        io.IOHIDServiceClientCopyEvent.restype = vp
        io.IOHIDServiceClientCopyEvent.argtypes = [vp, c.c_int64, c.c_int32, c.c_int64]
        io.IOHIDEventGetFloatValue.restype = c.c_double
        io.IOHIDEventGetFloatValue.argtypes = [vp, c.c_int32]
        keys = (vp * 2)(self._str("PrimaryUsagePage"), self._str("PrimaryUsage"))
        vals = (vp * 2)(self._num(_PAGE_APPLE_VENDOR), self._num(_USAGE_TEMPERATURE))
        self._match = cf.CFDictionaryCreate(None, keys, vals, 2,
                                            c.byref(c.c_byte.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")),
                                            c.byref(c.c_byte.in_dll(cf, "kCFTypeDictionaryValueCallBacks")))
        self._client = io.IOHIDEventSystemClientCreate(None)
        io.IOHIDEventSystemClientSetMatching(self._client, self._match)
        self._product = self._str("Product")

    def _str(self, text):
        # type: (str) -> int
        """A CFString."""
        return self.cf.CFStringCreateWithCString(None, text.encode(), 0x08000100)

    def _num(self, value):
        # type: (int) -> int
        """A CFNumber (SInt32)."""
        v = ctypes.c_int32(value)
        return self.cf.CFNumberCreate(None, 3, ctypes.byref(v))

    def read(self):
        # type: () -> Dict[str, Optional[float]]
        """{product name: C or None} for every temperature service."""
        cf, io = self.cf, self.iokit
        services = io.IOHIDEventSystemClientCopyServices(self._client)
        out = {}  # type: Dict[str, Optional[float]]
        if not services:
            return out
        try:
            for i in range(cf.CFArrayGetCount(services)):
                svc = cf.CFArrayGetValueAtIndex(services, i)
                ref = io.IOHIDServiceClientCopyProperty(svc, self._product)
                buf = ctypes.create_string_buffer(256)
                name = buf.value.decode() if ref and cf.CFStringGetCString(ref, buf, 256, 0x08000100) else None
                if ref:
                    cf.CFRelease(ref)
                if not name:
                    continue
                event = io.IOHIDServiceClientCopyEvent(svc, _EVENT_TEMPERATURE, 0, 0)
                out[name] = io.IOHIDEventGetFloatValue(event, _EVENT_TEMPERATURE << 16) if event else None
                if event:
                    cf.CFRelease(event)
        finally:
            cf.CFRelease(services)
        return out


def _die_reader():
    # type: () -> Optional[Callable[[], Dict[str, Optional[float]]]]
    """The IOHID reader, or None where it cannot load (not macOS, interface missing)."""
    try:
        return HidTemperatures().read
    except (OSError, AttributeError, ValueError):
        return None


def sensor_name(product):
    # type: (str) -> str
    """'PMU2 tdie10' -> 'pmu2.tdie10'; 'NAND CH0 temp' -> 'nand.ch0_temp'."""
    head, _, rest = product.strip().partition(" ")
    return "%s.%s" % (head.lower(), rest.strip().lower().replace(" ", "_") or "temp")


class MacPressureSource(SensorSource):
    """Die probes as chip sensors, other probes and the SSD recorded, pressure as a component.

    Readers are injectable for tests: dies() -> {product: C}, pressure() -> level or None.
    """

    def __init__(self, profile, reader=None, dies=None):
        # type: (dict, Optional[Callable[[], Optional[int]]], Optional[Callable[[], Dict[str, Optional[float]]]]) -> None  # noqa: E501
        """profile: the Mac profile."""
        SensorSource.__init__(self)
        self.profile, self.reader = profile, reader or read_thermal_state
        self.dies = dies if dies is not None else (_die_reader() if profile.get("die_sensors", True) else None)
        self.gpu_last, self.extras_last = None, {}
        self.meanings = profile.get("channel_meanings", {})

    def missing_expected(self):
        # type: () -> List[str]
        """Die temperatures (when the profile uses them) and the pressure level must be readable."""
        missing = []
        if self.reader() is None:
            missing.append("macOS thermal pressure (NSProcessInfo)")
        if self.profile.get("die_sensors", True):
            values = self.dies() if self.dies else {}
            if not any(v is not None and "tdie" in k.lower() for k, v in values.items()):
                missing.append("die temperatures (IOHIDEventSystemClient)")
        return missing

    def _kind(self, product):
        # type: (str) -> str
        """Die probes decide; every other temperature is recorded."""
        return CHIP if "tdie" in product.lower() else COMPONENT

    def _meaning(self, product):
        # type: (str) -> str
        """Plain meaning of a product name."""
        low = product.lower()
        for key, text in self.meanings.items():
            if key in low:
                return text
        return product

    def _read(self):
        # type: () -> List[Reading]
        """Die and other probes (sorted), then the pressure level."""
        now, out = time.monotonic(), []  # type: float, List[Reading]
        lo, hi = self.profile.get("chip_sensors", {}).get("valid_range_c", [1.0, 150.0])
        for product, value in sorted((self.dies() if self.dies else {}).items(), key=lambda x: sensor_name(x[0])):
            name, kind = sensor_name(product), self._kind(product)
            raw = {"raw": value, "unit": "celsius", "path": "IOHID " + product, "device": product.split(" ")[0].lower(),
                   "source": "IOHIDEventSystemClient"}
            if any(x in product.lower() for x in EXCLUDED):
                q = INVALID
            elif value is None:
                q = FAILED
            else:
                q = FRESH if lo <= value <= hi else INVALID
            out.append(Reading(name, value if q == FRESH else None, q, now, raw, kind, name,
                               self._meaning(product)))
        level = self.reader()
        raw = {"raw": level, "unit": "level", "value_c": level, "name": LEVEL_NAMES.get(level), "device": "pressure",
               "path": "NSProcessInfo.thermalState", "source": "NSProcessInfo.thermalState"}
        q = FAILED if level is None else FRESH
        stop_level = float(self.profile.get("pressure_stop_level", 2))
        out.append(Reading(PRESSURE, None if level is None else float(level), q, now, raw, COMPONENT, PRESSURE,
                           PRESSURE_LABEL, stop_level))
        return out
