"""The pages as HTML text. Everything here is text in, text out: no file, no clock.

Every value that comes from a status file, a collection or a file name is
data and goes through `e` (HTML escaping) on its way into the page; nothing
is put into a page any other way. One inline stylesheet, no script, nothing
loaded from elsewhere.
"""
import json
import os
from html import escape

from . import plot


def _logo():
    """The logo as inline SVG (logo.svg beside this file); a page without it is still a page."""
    try:
        with open(os.path.join(os.path.dirname(__file__), "logo.svg"), encoding="utf-8") as f:
            text = f.read(8192).strip()
        return text if text.startswith("<svg") and "<script" not in text else ""
    except OSError:
        return ""


LOGO = _logo()
ICON = '<link rel="icon" type="image/svg+xml" href="/favicon.svg">' if LOGO else ""     # the browser tab's icon

NAV = (("/", "Status"), ("/collections", "Collections"), ("/telemetry", "Telemetry"), ("/api/status.json", "status.json"))


def _vars(c, extra):
    return f":root{{--bg:{c['bg']};--ink:{c['ink']};--ink2:{c['ink2']};--line:{c['grid']};{extra}}}"


CSS = (
    _vars(plot.LIGHT, "--card:#ffffff;--bad:#b3261e;--badbg:#fdecea;--good:#0b6b0b") + plot.plot_css(plot.LIGHT)
    + "body{margin:0;padding:12px 16px;background:var(--bg);color:var(--ink);font:14px/1.4 sans-serif}"
    "a{color:inherit}nav a{margin-right:14px}header{margin-bottom:10px}h1{font-size:18px;margin:0 0 4px}.logo{vertical-align:middle;margin:0 8px 2px 0}"
    "h2{font-size:14px;margin:0 0 6px}.muted{color:var(--ink2)}"
    ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:10px}"
    ".card{background:var(--card);border:1px solid var(--line);border-radius:6px;padding:8px 10px;overflow-x:auto}"
    "table{border-collapse:collapse;width:100%}td,th{text-align:left;vertical-align:top;padding:2px 8px 2px 0;"
    "border-top:1px solid var(--line);overflow-wrap:anywhere}th{font-weight:600;white-space:nowrap}"
    "td.k{color:var(--ink2);white-space:nowrap;width:1%}"
    ".state{font-size:22px;font-weight:700;margin:6px 0}"
    ".warn{background:var(--badbg);border:1px solid var(--bad);border-radius:6px;padding:8px 10px;margin:8px 0}"
    ".warn b,.bad{color:var(--bad);font-weight:700}.ok{color:var(--good);font-weight:700}"
    "ul{margin:4px 0;padding-left:20px}pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:0;font-size:12px}"
    "img{max-width:100%;border:1px solid var(--line);image-rendering:pixelated}svg{max-width:100%;height:auto}"
    "@media (prefers-color-scheme:dark){"
    + _vars(plot.DARK, "--card:#242423;--bad:#ff8a80;--badbg:#3a1f1d;--good:#5fd35f") + plot.plot_css(plot.DARK) + "}"
    ".card .plot{background:transparent}"
)


def e(value):
    """Any value as text that is safe inside HTML, also inside an attribute."""
    return escape("" if value is None else value if isinstance(value, str) else str(value), quote=True)


def page(title, unit, body, refresh_s=None, stamp=""):
    refresh = f'<meta http-equiv="refresh" content="{int(refresh_s)}">' if refresh_s else ""
    nav = "".join(f'<a href="{e(href)}">{e(text)}</a>' for href, text in NAV)
    return ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"{refresh}{ICON}<title>{e(unit)}: {e(title)}</title><style>{CSS}</style></head><body>"
            f"<header><h1>{LOGO}{e(unit)}: {e(title)}</h1><nav>{nav}</nav>"
            f"<div class=\"muted\">{e(stamp)}</div></header>{body}</body></html>")


def _value(value):
    if isinstance(value, (list, tuple)):
        return "<br>".join(e(v) for v in value)
    return e(value)


def table(rows):
    """A two-column table from {label: value or list of values}."""
    return "<table>" + "".join(f'<tr><td class="k">{e(k)}</td><td>{_value(v)}</td></tr>' for k, v in rows.items()) \
        + "</table>"


def card(title, inner):
    return f'<section class="card"><h2>{e(title)}</h2>{inner}</section>'


def stamp(status):
    return f"{status.get('time_utc')} (Pi system time), up {_uptime(status.get('uptime_s'))}."


def _uptime(seconds):
    """931678.4 -> "10 d 18 h 47 min"."""
    if type(seconds) not in (int, float) or seconds < 0:
        return "unknown"
    minutes = int(seconds // 60)
    return f"{minutes // 1440} d {minutes // 60 % 24} h {minutes % 60} min"


def warnings_box(warnings):
    if not warnings:
        return '<div class="card"><span class="ok">No warnings</span> published by the services.</div>'
    items = "".join(f"<li><b>{e(w.get('source'))}</b>: {e(w.get('text'))}</li>" for w in warnings)
    return f'<div class="warn"><b>WARNINGS ({len(warnings)})</b><ul>{items}</ul></div>'


def services_table(services):
    rows = {}
    for name, s in services.items():
        if s.get("status") == "ok":
            rows[name] = f"ok ({s.get('age_s')} s old)"
        else:
            rows[name] = f"{str(s.get('status')).upper()}: {s.get('error')}"
    return table(rows)


def previews(name, images, info, on):
    """The preview images of one collection, or why there are none. `on`: the preview service is at work."""
    if not images and isinstance(info, dict) and info.get("problem"):
        return f'<p class="muted">No preview: {e(info["problem"])}.</p>'
    if not images:
        return "<p class=\"muted\">" + ("No preview of this collection (yet)." if on else
                                         "Previews are off (preview.enabled is false, or the preview service "
                                         "is not running).") + "</p>"
    out = []
    if info:
        out.append(table({k: v for k, v in info.items() if isinstance(v, (str, int, float)) and not isinstance(v, bool)}))
    for image in images:
        out.append(f'<p><img src="/collections/{e(name)}/{e(image)}" alt="{e(image)} of {e(name)}"></p>')
    return "".join(out)


def previews_on(status):
    section = status["sections"].get("Previews", {})
    return bool(section.get("known")) and section.get("rows", {}).get("state") not in ("disabled", "stopped")


def status_page(status, refresh_s, preview=None):
    radar = status["sections"].get("Radar", {})
    rows = radar.get("rows", {})
    if radar.get("known"):
        headline = f"Radar: {rows.get('state')}"
        if rows.get("triggered by"):
            headline += f", triggered by {rows['triggered by']}"
        if rows.get("collection") not in (None, "none"):
            headline += f", collection {rows['collection']}"
        state = f'<div class="state">{e(headline)}</div>'
    else:
        state = f'<div class="state bad">Radar: UNKNOWN ({e(rows.get("state"))})</div>'
    cards = [card(title, table(section["rows"])) for title, section in status["sections"].items()]
    if preview is not None:
        name, images, info = preview
        cards.append(card(f"Preview of {name}", previews(name, images, info, previews_on(status))))
    cards.append(card("Status files", services_table(status["services"])))
    body = state + warnings_box(status["warnings"]) + f'<div class="grid">{"".join(cards)}</div>'
    return page("status", status["unit"], body, refresh_s, stamp(status))


def collections_page(status, listing):
    head = ("Collection", "Started (UTC)", "Length", "Stop condition", "Flags", "Trigger", "Time base", "Size", "Offloaded")
    rows = []
    for c in listing["collections"]:
        cells = (f'<a href="/collections/{e(c["name"])}">{e(c["name"])}</a>', e(c.get("start")), e(c.get("duration")),
                 e(c.get("ended")), _value(c.get("flags") or []), e(c.get("trigger")), e(c.get("time_base")),
                 e(c.get("size")), e(c.get("offloaded") or "unknown"))
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    note = f"The newest {len(listing['collections'])} of {listing['total']} collections."
    if listing.get("problem"):
        note = f'<span class="bad">{e(listing["problem"])}</span> ' + note
    body = (f"<p>{note}</p><div class=\"card\"><table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>"
            + "".join(rows) + "</table></div>")
    return page("collections", status["unit"], body, None, stamp(status))


def collection_page(status, d, running):
    if d["meta"] is None:
        meta = f'<p class="bad">collection.json: {e(d["meta_problem"])}</p>'
    else:
        meta = f"<pre>{e(json.dumps(d['meta'], indent=1, ensure_ascii=False))}</pre>"
    listing = table(dict(d["files"])) + ("<p class=\"muted\">More files than are listed.</p>" if d["more_files"] else "")
    body = ('<p><a href="/collections">All collections</a></p><div class="grid">'
            + card("Preview", previews(d["name"], d["images"], d["preview"], previews_on(status)))
            + card("Files", listing) + card("collection.json", meta) + "</div>")
    return page(d["name"], status["unit"], body, 30 if running else None, stamp(status))


def telemetry_page(status, latest, plots, note, refresh_s):
    cards = [card(title, svg) for title, svg in plots]
    tables = [card(f"Latest: {name}", table(rows)) for name, rows in latest.items()]
    body = (f"<p>{e(note)}</p><div class=\"grid\">{''.join(cards)}</div><h2 style=\"margin-top:12px\">Latest readings "
            f"(from the telemetry status file)</h2><div class=\"grid\">{''.join(tables)}</div>")
    return page("telemetry", status["unit"], body, refresh_s, stamp(status))
