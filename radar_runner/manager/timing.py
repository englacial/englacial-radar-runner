"""The time base of a collection's records: what the radar says about the PPS (stage 8).

With `manager.pps.enabled` the derived config carries `DEVICE.pps_time: true`. An
ORCA with docs/orca-proposals/0004 then sets the SDR's time to 0 at a PPS edge
and prints, before its start line, one of

    [PPS] time_base=pps epoch_utc=<whole UTC second> host_minus_device=<s>
    [PPS] not used: <why>
    [PPS] time_base=host epoch_utc=<UTC seconds, from the Pi's clock>

then `[PPS] first_chirp_device_time=<s>`, and, only with the PPS, at every
change of data file and at its exit `[PPS] last_pps_device_time=<s>`. An ORCA
without the patch ignores the key and prints none of them: the time base is
then "host", with no epoch. How record times follow from these: README.md,
"Record times".

    timing = new(requested, clock_synced)   # at the launch of the radar
    parse(timing, line)                     # every "[PPS] " line of its output
    flags = settle(timing)                  # at its start line: the collection's flags
"""
import math
import re

PREFIX = "[PPS] "
KEY = "pps_time"                    # in DEVICE of the radar's config
NO_PPS_FLAG, CLOCK_FLAG = "no_pps_time", "clock_unsynchronised"
NOT_REQUESTED = "not asked for (manager.pps.enabled is false)"
NO_LINE = "the radar printed no [PPS] line (an ORCA without docs/orca-proposals/0004?)"

_NUMBER = r"([-+]?\d+(?:\.\d+)?)"
_LOCKED = re.compile(r"\[PPS\] time_base=pps epoch_utc=" + _NUMBER + r" host_minus_device=" + _NUMBER + r"\s*$")
_HOST = re.compile(r"\[PPS\] time_base=host epoch_utc=" + _NUMBER + r"\s*$")
_NOT_USED = re.compile(r"\[PPS\] not used: (.*)$")
_FIRST = re.compile(r"\[PPS\] first_chirp_device_time=" + _NUMBER + r"\s*$")
_EDGE = re.compile(r"\[PPS\] last_pps_device_time=" + _NUMBER + r"\s*$")


def new(requested, clock_synced):
    """`clock_synced`: was the Pi's clock synchronised (True, False, None = unknown) when the radar was launched."""
    return {"requested": bool(requested),
            "time_base": None,                  # "pps" or "host", once the radar has started
            "epoch_utc": None,                  # UTC (Unix seconds) at device time 0
            "host_minus_device_s": None,        # with the PPS: the Pi's clock minus the SDR's time, as the radar measured it
            "first_chirp_device_time_s": None,  # device time at which the receive window of chirp 0 starts
            "reason": "",                       # why the time base is "host"
            "clock_synced": clock_synced if isinstance(clock_synced, bool) else None,
            "last_pps": None,                   # the latest report of the device time at a PPS edge
            "pps_reports": 0}


def _value(text):
    value = float(text)
    return value if math.isfinite(value) else None


def parse(timing, line):
    """Take one line of the radar's output into `timing`. Lines that are not understood change nothing."""
    m = _LOCKED.match(line)
    if m:
        epoch, offset = _value(m.group(1)), _value(m.group(2))
        if epoch is not None and epoch == int(epoch) and offset is not None:
            timing.update(time_base="pps", epoch_utc=int(epoch), host_minus_device_s=offset, reason="")
        return
    m = _HOST.match(line)
    if m:
        timing.update(time_base="host", epoch_utc=_value(m.group(1)), host_minus_device_s=None)
        return
    m = _NOT_USED.match(line)
    if m:
        timing["reason"] = m.group(1).strip()[:200]
        return
    m = _FIRST.match(line)
    if m:
        timing["first_chirp_device_time_s"] = _value(m.group(1))
        return
    m = _EDGE.match(line)
    if m and _value(m.group(1)) is not None:
        at = _value(m.group(1))
        seconds = round(at)
        drift = at - seconds
        timing["last_pps"] = {"device_time_s": at, "drift_s": round(drift, 9),
                              "drift_ppm": round(1e6 * drift / seconds, 4) if seconds > 0 else None}
        timing["pps_reports"] += 1


def settle(timing):
    """At the radar's start line: decide the time base. Returns the flags for the collection."""
    if timing["time_base"] is None:
        timing["time_base"] = "host"
        timing["reason"] = NO_LINE if timing["requested"] else NOT_REQUESTED
    elif timing["time_base"] == "host" and not timing["reason"]:
        timing["reason"] = "the radar gave no reason"
    flags = []
    if timing["requested"] and timing["time_base"] != "pps":     # not asked for: as intended, no flag
        flags.append(NO_PPS_FLAG)
    if timing["clock_synced"] is False:
        flags.append(CLOCK_FLAG)
    return flags
