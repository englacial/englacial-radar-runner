"""What the status page shows, read from the services' status files.

    gather(config) -> {"unit", "time_utc", "uptime_s", "services", "warnings", "sections"}

`services` says for each status file whether it is ok, stale, missing or
corrupt (radar_runner/common/status.py: by uptime and boot ID). The values of
a file that is not ok are not used at all: its sections say "unknown" with the
reason, so an old value is never shown as the current one.

`warnings` are what the services themselves publish as wrong (the manager's
fault, gates and flags, the watcher's problems and warnings, telemetry's
problems, the power service's warnings, the alerts service's conditions, the
offload's conflicts) plus every status file that is not ok. No reading is
compared with a threshold here.

The files are data: a field may be missing or of another type. Every value is
taken with `_get`, which gives None for anything unexpected, and a section
that still fails is shown as "unreadable". Positions (latitude, longitude) are
not taken, as in the alerts.
"""
import socket
import time

from ..common import status as status_files

# (service, a status older than this is stale; None = status.stale_after_s)
SERVICES = (("manager", None), ("watcher", None), ("telemetry", None), ("power", None),
            ("alerts", 15.0), ("offload", 15.0), ("preview", 15.0))
OPTIONAL = ("preview",)         # no status file: not installed, no warning
MAX_ITEMS = 20                  # of any list shown
MAX_TEXT = 400                  # characters of any text shown


def _get(data, *keys):
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _text(value):
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "..."


def _list(value):
    """A list of short texts from what should be a list of texts."""
    if not isinstance(value, list):
        return []
    return [_text(v) for v in value[:MAX_ITEMS] if v not in (None, "")]


def _dict(value):
    return value if isinstance(value, dict) else {}


def _num(value, unit="", digits=None):
    """A number with its unit as text, or None."""
    if type(value) not in (int, float):
        return None
    if digits is not None:
        value = round(value, digits)
    return f"{value:g} {unit}".strip() if isinstance(value, float) else f"{value} {unit}".strip()


def _yes(value, yes="yes", no="no"):
    return yes if value is True or value == 1 else no if value is False or value == 0 else None


def _size(n):
    if type(n) not in (int, float):
        return None
    for unit, scale in (("TB", 1e12), ("GB", 1e9), ("MB", 1e6), ("kB", 1e3)):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{int(n)} B"


def _count(d):
    d = _dict(d)
    if type(d.get("files")) is not int:
        return None
    return f"{d['files']} files" + (f", {_size(d.get('bytes'))}" if d.get("bytes") else "")


def _ago(now, uptime_s):
    if type(uptime_s) not in (int, float) or type(now) not in (int, float):
        return None
    return duration(max(now - uptime_s, 0.0)) + " ago"


def duration(seconds):
    if type(seconds) not in (int, float):
        return None
    seconds = max(seconds, 0)
    if seconds < 120:
        return f"{seconds:.0f} s"
    if seconds < 7200:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def _clean(rows):
    """Drop the rows that have nothing to say."""
    return {k: v for k, v in rows.items() if v not in (None, "", [], {})}


# ------------------------------------------------------------------ one function per section
# Each takes the files that are ok ({service: data}) and returns (rows, warnings) or raises.

def _radar(ok, now):
    m = ok["manager"]
    radar = _dict(m.get("radar"))
    fault, last_fault = _dict(m.get("fault")), _dict(m.get("last_fault"))
    check = _dict(_get(m, "turn_on_check", "last"))
    auto = _dict(m.get("auto"))
    retries = _dict(m.get("retries"))
    warnings = []
    if fault:
        warnings.append(f"FAULT {_text(fault.get('kind'))}: {_text(fault.get('reason'))}")
    warnings += [f"not ready: {r}" for r in _list(m.get("not_ready"))]
    warnings += [f"collection flag: {f}" for f in _list(radar.get("flags"))]
    if m.get("sdr_state") == "unknown" and not radar.get("active"):    # with the radar running it is in use
        warnings.append(f"amplifier pin not known to be shut down ({_text(m.get('sdr_state_why'))})")
    if m.get("sdr_state_problem"):
        warnings.append(f"SDR state: {_text(m['sdr_state_problem'])}")
    if m.get("amp_enabled_while_idle"):
        warnings.append(f"AMPLIFIER ENABLED WITH NO RADAR RUNNING ({_text(m['amp_enabled_while_idle'])})")
    if _get(m, "overrides", "no_amp_telemetry"):
        warnings.append("override: running without amplifier telemetry is allowed")
    if check and check.get("passed") is False:
        warnings.append(f"turn-on check: {_text(check.get('text'))}")
    for key in ("panel", "events"):
        if _get(m, key, "error"):
            warnings.append(f"{key}: {_text(_get(m, key, 'error'))}")
    rows = _clean({
        "state": _text(m.get("state")),
        "detail": _text(m.get("detail")),
        "triggered by": _text(m.get("trigger")),
        "run wanted for": duration(m.get("run_wanted_for_s")) if m.get("run_wanted") else None,
        "fault": f"{_text(fault.get('kind'))}: {_text(fault.get('reason'))}" if fault else "none",
        "last fault": (f"{_text(last_fault.get('kind'))}: {_text(last_fault.get('reason'))} "
                       f"(cleared by: {_text(last_fault.get('cleared_by'))})" if last_fault and not fault else None),
        "not ready": _list(m.get("not_ready")),
        "collection": _text(radar.get("collection")) if radar.get("active") else "none",
        "recording": _yes(radar.get("recording")) if radar.get("active") else None,
        "data files closed": _num(radar.get("chunks_closed")) if radar.get("active") else None,
        "flags": _list(radar.get("flags")),
        "time base": _text(radar.get("time_base")) if radar.get("active") else None,
        "turn-on check now": _text(radar.get("turn_on_check")),
        "last run": _text(m.get("last_end")),
        "last turn-on check": (f"{_text(check.get('text'))} ({_text(check.get('collection'))})" if check else None),
        "failed starts": _num(retries.get("failed_starts")) if retries.get("failed_starts") else None,
        "interruptions": _num(retries.get("interruptions")) if retries.get("interruptions") else None,
        "automatic start": (f"{_text(auto.get('source'))} says {_text(auto.get('state'))}"
                            + (", blocked until stationary" if auto.get("blocked") else "")
                            if auto.get("enabled") else "off"),
        # The manager's record is "safe" or "unknown" (manager/ampsafe.py). While its radar runs the pin
        # is in use: "active". Unknown with no radar running is neither, and is said so (and warned of).
        "amplifier pin": ("shutdown" if m.get("sdr_state") == "safe" else
                          "active" if m.get("sdr_state") == "unknown" and radar.get("active") else
                          "unknown (may be active)" if m.get("sdr_state") == "unknown" else _text(m.get("sdr_state"))),
    })
    return rows, warnings


def _gates(ok, now):
    rows, warnings = {}, []
    for name, gate in list(_dict(ok["manager"].get("gates")).items())[:MAX_ITEMS]:
        gate = _dict(gate)
        good = gate.get("ok") is True
        text = "ok" if good else f"NOT OK: {_text(gate.get('reason'))}"
        rows[_text(name)] = text + (f" [{_text(gate['note'])}]" if gate.get("note") else "")
        if not good:
            warnings.append(f"gate {_text(name)}: {_text(gate.get('reason'))}")
    return rows, warnings


def _watcher(ok, now):
    w = ok["watcher"]
    warnings = []
    if w.get("ok") is not True:
        warnings.append(f"the radar may not run: {_text(w.get('reason'))}")
    warnings += _list(w.get("problems")) + _list(w.get("warnings"))
    if _get(w, "override", "no_amp_telemetry"):
        warnings.append("override: running without amplifier telemetry is allowed")
    rows = {"radar may run": _yes(w.get("ok")), "tripped": _yes(w.get("tripped")), "reason": _text(w.get("reason")),
            "radar process": _yes(_get(w, "radar", "running"), "running", "none")}
    for name, c in list(_dict(w.get("conditions")).items())[:MAX_ITEMS]:
        c = _dict(c)
        if name == "pin":       # the amplifier pin as the watcher has it: its record says shut down, or does not
            rows["shutdown_state"] = ("shutdown" if c.get("record_safe") is True else "not_shutdown") \
                + ("" if c.get("state") == "ok" else f" (watcher: {_text(c.get('state')) or 'unknown'})")
            continue
        value = _num(c.get("value"), digits=3)
        rows[_text(name)] = (_text(c.get("state")) or "unknown") + (f" ({value})" if value else "") \
            + (f": {_text(c['reason'])}" if c.get("reason") else "")
    return _clean(rows), warnings


def _amplifier(ok, now):
    amp = _dict(ok["telemetry"].get("amp"))
    if amp.get("fresh") is not True:
        return {"readings": f"unknown ({_text(amp.get('reason')) or 'not fresh'})"}, \
            [f"amplifier readings not fresh: {_text(amp.get('reason'))}"]
    return _clean({"temperature": _num(amp.get("temp_c"), "°C", 1), "case temperature": _num(amp.get("case_temp_c"), "°C", 1),
                   "current": _num(amp.get("current_a"), "A", 3), "voltage": _num(amp.get("voltage_v"), "V", 2),
                   "reading age": _num(amp.get("age_s"), "s", 1)}), []


def _power(ok, now):
    p = ok["power"]
    warnings = [f"{_text(k)}: {_text(v)}" for k, v in list(_dict(p.get("warnings")).items())[:MAX_ITEMS]]
    warnings += [f"mode: {r}" for r in _list(p.get("mode_reasons"))]
    if p.get("low_voltage") is True:
        warnings.append("capacitor voltage low")
    if p.get("power_present") is False:
        warnings.append("input power lost")
    if p.get("radar_stop_requested") is True:
        warnings.append("the power service asks for the radar to stop")
    if _get(p, "guard", "passive") is True:
        warnings.append("the power service is passive: it will not shut the Pi down")
    rows = _clean({"state": _text(p.get("state")), "mode": _text(p.get("mode")),
                   "input power": _yes(p.get("power_present"), "present", "LOST"),
                   "capacitor": _num(p.get("capacitor_v"), "V", 2), "current": _num(p.get("current_a"), "A", 3),
                   "power action": _text(p.get("power_action")),
                   "early shutdowns": _num(_get(p, "guard", "early_shutdowns"))})
    return rows, warnings


def _alerts(ok, now):
    a = ok["alerts"]
    queue, link = _dict(a.get("queue")), _dict(a.get("link"))
    raised = [_text(c.get("title")) for c in list(_dict(a.get("conditions")).values())[:MAX_ITEMS]
              if isinstance(c, dict) and c.get("raised")]
    warnings = [f"condition: {t}" for t in raised]
    for text in (_get(a, "ntfy", "problem"), queue.get("error"), _get(a, "state_file", "error")):
        if text:
            warnings.append(_text(text))
    warnings += [f"{_text(k)}: {_text(v)}" for k, v in list(_dict(a.get("errors")).items())[:MAX_ITEMS]]
    recent = [f"{_text(r.get('title'))} ({_text(r.get('result'))}, {_ago(now, r.get('uptime_s'))})"
              for r in (a.get("recent") if isinstance(a.get("recent"), list) else [])[-5:] if isinstance(r, dict)]
    rows = _clean({
        "sending": "configured" if _get(a, "ntfy", "configured") is True else "not configured: alerts are queued only",
        "queue": f"{_num(queue.get('length'))} waiting (at most {_num(queue.get('max'))})"
                 + (f", {queue['dropped']} dropped" if queue.get("dropped") else ""),
        "link": _text(link.get("state")),
        "last send": (f"{_text(link.get('last_result'))}, {_ago(now, link.get('last_attempt_uptime_s'))}"
                      if link.get("last_attempt_uptime_s") is not None else None),
        "failures in a row": _num(link.get("failures_in_a_row")) if link.get("failures_in_a_row") else None,
        "conditions raised": raised or "none",
        "recent alerts": recent,
    })
    return rows, warnings


def _offload(ok, now):
    o = ok["offload"]
    link, last, error, current = (_dict(o.get(k)) for k in ("link", "last_success", "last_error", "current"))
    conflicts, changed = _dict(o.get("conflicts")), _dict(o.get("changed_after_offload"))
    warnings = []
    if conflicts.get("files"):
        warnings.append(f"{conflicts['files']} files in conflict with the bucket (offloadctl list conflict)")
    if changed.get("files"):
        warnings.append(f"{changed['files']} files changed after their offload (offloadctl list changed)")
    # stalled_for_s counts from the last finished file, so it is above zero during every upload: a warning
    # only from the time at which the alerts service would send one (3 h)
    if (o.get("stalled_for_s") or 0) >= ok["config"]["alerts"]["conditions"]["offload_stalled_s"]:
        warnings.append(f"no progress for {duration(o['stalled_for_s'])} with files waiting and the bucket answering")
    if o.get("state") in ("error", "not_configured", "no_data_drive"):
        warnings.append(f"{_text(o.get('state'))}: {_text(o.get('detail'))}")
    if _get(o, "record", "error"):
        warnings.append(f"record: {_text(_get(o, 'record', 'error'))}")
    rows = _clean({
        "state": _text(o.get("state")), "detail": _text(o.get("detail")),
        "link": {True: "up", False: "down"}.get(link.get("up"), "not tried yet"),
        "files waiting": _count(o.get("pending")),
        "still being written": _count(o.get("waiting")),
        "offloaded in all": _count(o.get("offloaded")),
        "conflicts": _count(conflicts) if conflicts.get("files") else "none",
        "now": (f"{_text(current.get('step'))} {_text(current.get('file'))}" if current else None),
        "last upload": (f"{_text(last.get('file'))} ({_size(last.get('bytes'))}) at {_text(last.get('time_utc'))}, "
                        f"{_ago(now, last.get('uptime_s'))}" if last else "none since the service started"),
        "last error": (f"{_text(error.get('op'))} {_text(error.get('outcome'))}: {_text(error.get('text'))}, "
                       f"{_ago(now, error.get('uptime_s'))}" if error else None),
    })
    return rows, warnings


def _time(ok, now):
    t = ok["telemetry"]
    clock = _dict(t.get("clock"))
    gps = _dict(_get(t, "sources", "gps"))
    values = _dict(gps.get("values"))
    warnings = []
    if gps.get("health") != "ok" or gps.get("reason"):
        warnings.append(f"GPS {_text(gps.get('health'))}: {_text(gps.get('reason'))}")
    mode = values.get("mode")
    rows = _clean({
        "clock synchronised": _yes(clock.get("synced")),
        "clock steps this boot": _num(clock.get("steps")),
        "GPS": _text(gps.get("health")) + (f": {_text(gps['reason'])}" if gps.get("reason") else "")
               if gps.get("health") is not None else None,
        "GPS fix": {1: "no fix", 2: "2D", 3: "3D"}.get(mode, "unknown") if type(mode) is int else "unknown",
        "satellites used": _num(values.get("sats_used")),
        "speed": _num(values.get("speed_mps"), "m/s", 2),
        "horizontal error": _num(values.get("eph_m"), "m", 1),
        "GPS time": _text(values.get("gps_time")),
    })
    return rows, warnings


def _system(ok, now):
    t = ok["telemetry"]
    pi = _dict(_get(t, "sources", "pi"))
    values, logging = _dict(pi.get("values")), _dict(t.get("logging"))
    warnings = [f"telemetry: {p}" for p in _list(t.get("problems"))]
    for name, source in list(_dict(t.get("sources")).items())[:MAX_ITEMS]:
        if name != "gps" and _get(source, "health") != "ok":
            warnings.append(f"{_text(name)} {_text(_get(source, 'health'))}: {_text(_get(source, 'reason'))}")
    warnings += [f"Pi throttled now: {x}" for x in _list(pi.get("throttled_now"))]
    if logging.get("reason"):
        warnings.append(f"sensor logs: {_text(logging.get('directory')) or _text(logging.get('location'))}: "
                        f"{_text(logging['reason'])}")
    if pi.get("health") != "ok":
        return {"readings": f"unknown ({_text(pi.get('reason')) or _text(pi.get('health'))})"}, warnings
    rows = _clean({
        "data drive free": _num(values.get("nvme_free_gb"), "GB", 1),
        "SD card free": _num(values.get("sd_free_gb"), "GB", 1),
        "Pi temperature": _num(values.get("soc_temp_c"), "°C", 1),
        "load (1 min)": _num(values.get("load1"), digits=2),
        "memory available": _num(values.get("mem_avail_mb"), "MB"),
        "sensor logs": _text(logging.get("directory")) or _text(logging.get("location")),
        "rows dropped": _num(logging.get("rows_dropped")) if logging.get("rows_dropped") else None,
    })
    return rows, warnings


def _preview(ok, now):
    p = ok["preview"]
    last = _dict(p.get("last"))
    warnings = [f"{_text(p.get('state'))}: {_text(p.get('detail'))}"] if p.get("state") == "error" else []
    rows = _clean({"state": _text(p.get("state")), "detail": _text(p.get("detail")),
                   "last preview": (f"{_text(last.get('collection'))}, {_ago(now, last.get('uptime_s'))}, "
                                    f"{_num(last.get('cpu_s'), 's', 2)} of processor time" if last else None)})
    return rows, warnings


# (section title, the status file it comes from, its function)
SECTIONS = (("Radar", "manager", _radar), ("Gates", "manager", _gates), ("Safety watcher", "watcher", _watcher),
            ("Amplifier", "telemetry", _amplifier), ("Power and UPS", "power", _power),
            ("Time and GPS", "telemetry", _time), ("System and disk", "telemetry", _system),
            ("Alerts", "alerts", _alerts), ("Offload", "offload", _offload), ("Previews", "preview", _preview))


def read_all(config, *, wall=time.time, uptime=status_files.boottime_s, boot_id=None):
    """{service: StatusRead} for every status file."""
    run_dir = config["paths"]["run_dir"]
    reads = {}
    for name, limit in SERVICES:
        path = config["paths"]["power_status_file"] if name == "power" else status_files.status_path(name, run_dir)
        reads[name] = status_files.read_status(path, config["status"]["stale_after_s"] if limit is None else limit,
                                               wall=wall, uptime=uptime, boot_id=boot_id)
    return reads


def gather(config, *, wall=time.time, uptime=status_files.boottime_s, boot_id=None, hostname=None):
    now = uptime()
    reads = read_all(config, wall=wall, uptime=uptime, boot_id=boot_id)
    ok = {name: r.data for name, r in reads.items() if r.ok}
    ok["config"] = config           # for the builders; not a service, no section has it as its source
    services, warnings, sections = {}, [], {}
    for name, r in reads.items():
        services[name] = {"status": r.state, "age_s": r.age_s if r.ok else None, "error": r.error}
        if not r.ok and not (name in OPTIONAL and r.state == status_files.MISSING):
            warnings.append({"source": name, "text": f"status file {r.state}: {r.error}: its values are unknown"})
        for text in _list(_get(r.data, "config_warnings")) if r.ok else []:
            warnings.append({"source": name, "text": f"config: {text}"})
    for title, source, build in SECTIONS:
        if source not in ok:
            r = reads[source]
            if source in OPTIONAL and r.state == status_files.MISSING:
                sections[title] = {"source": source, "known": False, "rows": {"state": "off (not running)"}}
            else:
                sections[title] = {"source": source, "known": False,
                                   "rows": {"state": f"unknown: status file {r.state} ({r.error})"}}
            continue
        try:
            rows, found = build(ok, now)
        except Exception:       # a status file of an unexpected shape
            rows, found = {"state": "unreadable"}, [f"the {title} part of the status file is not as expected"]
        sections[title] = {"source": source, "known": True, "rows": rows}
        warnings += [{"source": source, "text": text} for text in found[:MAX_ITEMS]]
    return {"unit": hostname or socket.gethostname(),
            "time_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(wall())),
            "uptime_s": round(now, 1),
            "services": services, "warnings": warnings, "sections": sections}


def current_collection(status):
    """The collection in progress as the manager reports it, or None (also when the manager is not known)."""
    rows = _get(status, "sections", "Radar", "rows")
    name = _get(rows, "collection")
    return name if _get(status, "sections", "Radar", "known") and name not in (None, "none") else None
