"""A small line plot as SVG text: one y axis, one or two series, time on the x axis.

No library and no script: the page is often opened without the internet. The
colours come from the page's stylesheet (classes s1, s2, grid, ink; see
pages.CSS), or from `standalone_style()` for an SVG file on its own. Every
number is formatted here and every text passed in is escaped.
"""
import math
from html import escape

W, H = 480, 170
LEFT, RIGHT, TOP, BOTTOM = 46, 472, 30, 140
MAX_SERIES = 2

# The two series colours and the inks, light and dark (validated as a pair for colour-blind
# readers; the legend and the order carry the identity as well).
LIGHT = {"s1": "#2a78d6", "s2": "#eb6834", "ink": "#0b0b0b", "ink2": "#52514e", "grid": "#d9d8d2", "bg": "#fcfcfb"}
DARK = {"s1": "#3987e5", "s2": "#d95926", "ink": "#f0efec", "ink2": "#c3c2b7", "grid": "#3a3a37", "bg": "#1a1a19"}


def plot_css(c):
    return (f".plot{{background:{c['bg']}}}.plot text{{font:11px sans-serif;fill:{c['ink2']}}}"
            f".plot .title{{fill:{c['ink']};font-weight:600}}.plot .grid{{stroke:{c['grid']};stroke-width:1}}"
            f".plot polyline{{fill:none;stroke-width:2;stroke-linejoin:round}}"
            f".plot .s1{{stroke:{c['s1']}}}.plot .s2{{stroke:{c['s2']}}}"
            f".plot rect.s1{{fill:{c['s1']};stroke:none}}.plot rect.s2{{fill:{c['s2']};stroke:none}}"
            f".plot .mark{{stroke:{c['ink2']};stroke-width:1;stroke-dasharray:3 3}}")


def standalone_style():
    return f"<style>{plot_css(LIGHT)}@media (prefers-color-scheme:dark){{{plot_css(DARK)}}}</style>"


def number(value):
    """A number as short text: three significant digits, no exponent for ordinary sizes."""
    if value == 0:
        return "0"
    if abs(value) >= 1000 or abs(value) < 0.01:
        return f"{value:.3g}"
    return f"{value:.3g}" if abs(value) < 100 else f"{value:.0f}"


def _breaks(points, gap):
    """Split points into runs where neighbours are at most `gap` apart in x."""
    runs, run = [], []
    for p in points:
        if run and p[0] - run[-1][0] > gap:
            runs.append(run)
            run = []
        run.append(p)
    if run:
        runs.append(run)
    return runs


def line_plot(title, series, x0, x1, *, x_ticks=(), gap=None, marks=(), standalone=False, note=""):
    """SVG text. series: [(label, [(x, y)])], at most two; x_ticks: [(x, text)]; marks: [(x, text)] vertical lines."""
    series = [(label, [p for p in points if x0 <= p[0] <= x1]) for label, points in series[:MAX_SERIES]]
    ys = [p[1] for _, points in series for p in points]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" class="plot" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
           f'role="img" aria-label="{escape(title, quote=True)}">']
    if standalone:
        out.append(standalone_style())
        out.append(f'<rect x="0" y="0" width="{W}" height="{H}" fill="none"/>')
    out.append(f'<text class="title" x="{LEFT}" y="14">{escape(title)}</text>')
    if not ys:
        out.append(f'<text x="{LEFT}" y="{(TOP + BOTTOM) // 2}">no rows{escape(" " + note if note else "")}</text></svg>')
        return "".join(out)
    lo, hi = min(ys), max(ys)
    # Never a y axis narrower than 2 % of the level: the steps of a quiet reading would look like swings.
    least = max(abs(lo), abs(hi)) * 0.02 or 1.0
    if hi - lo < least:
        mid = (lo + hi) / 2
        lo, hi = mid - least / 2, mid + least / 2
    pad = (hi - lo) * 0.08
    lo, hi = lo - pad, hi + pad
    decimals = max(0, min(6, 1 - int(math.floor(math.log10(hi - lo)))))
    span_x = (x1 - x0) or 1.0

    def px(x):
        return LEFT + (x - x0) / span_x * (RIGHT - LEFT)

    def py(y):
        return BOTTOM - (y - lo) / (hi - lo) * (BOTTOM - TOP)

    for i in range(3):
        y = lo + (hi - lo) * i / 2
        out.append(f'<line class="grid" x1="{LEFT}" y1="{py(y):.1f}" x2="{RIGHT}" y2="{py(y):.1f}"/>'
                   f'<text x="{LEFT - 4}" y="{py(y) + 4:.1f}" text-anchor="end">{y:.{decimals}f}</text>')
    for x, text in x_ticks:
        if x0 <= x <= x1:
            anchor = "end" if px(x) > RIGHT - 20 else "middle"
            out.append(f'<text x="{px(x):.1f}" y="{BOTTOM + 14}" text-anchor="{anchor}">{escape(text)}</text>')
    for x, text in marks:
        if x0 <= x <= x1:
            out.append(f'<line class="mark" x1="{px(x):.1f}" y1="{TOP}" x2="{px(x):.1f}" y2="{BOTTOM}"/>'
                       f'<text x="{px(x) + 3:.1f}" y="{TOP + 10}">{escape(text)}</text>')
    legend_x = LEFT
    for n, (label, points) in enumerate(series):
        cls = f"s{n + 1}"
        for run in _breaks(points, gap if gap is not None else span_x):
            if len(run) == 1:
                run = [run[0], (run[0][0] + span_x / 400, run[0][1])]
            path = " ".join(f"{px(x):.1f},{py(y):.1f}" for x, y in run)
            out.append(f'<polyline class="{cls}" points="{path}"/>')
        # The legend: a swatch and the name with the newest value, in ink, below the plot.
        text = label + (f": {number(points[-1][1])}" if points else ": no rows")
        out.append(f'<rect class="{cls}" x="{legend_x}" y="{H - 11}" width="10" height="3" rx="1"/>'
                   f'<text x="{legend_x + 14}" y="{H - 5}">{escape(text)}</text>')
        legend_x += 24 + 6.2 * len(text)
    if note:
        out.append(f'<text x="{RIGHT}" y="14" text-anchor="end">{escape(note)}</text>')
    out.append("</svg>")
    return "".join(out)
