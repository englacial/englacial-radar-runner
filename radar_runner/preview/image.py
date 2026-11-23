"""The preview files: a greyscale PNG written with zlib, the trace as SVG, and atomic writes.

A file is written under a temporary name in the same directory and renamed
over the old one, so a reader sees the old image or the new one. It is not
synced: a preview is not worth a journal commit while the radar records
(telemetry/csvlog.py on what a sync can cost). After a power cut a preview
can therefore be empty or cut short; the web service shows an image only if
it is whole (its last bytes), and a collection whose preview.json does not
say "final" is done again.
"""
import json
import os
import struct
import zlib

from ..web import plot

ECHOGRAM, TRACE, META = "echogram.png", "trace.svg", "preview.json"
OWN_FILES = (ECHOGRAM, TRACE, META)
MIN_WIDTH = 300                 # few records: each is drawn several pixels wide
TRACE_POINTS = 900


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png_grey(width, height, pixels):
    """An 8-bit greyscale PNG from `height` rows of `width` bytes each."""
    raw = b"".join(b"\x00" + bytes(pixels[y * width:(y + 1) * width]) for y in range(height))
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(raw, 6)) + _chunk(b"IEND", b""))


def echogram(columns, rows):
    """(PNG bytes, dB shown as black, dB shown as white) from columns of `rows` dB values, oldest first.

    Fast time runs down, records run to the right, stronger is brighter. Black
    is the median level of the image (the noise), white its strongest value.
    """
    values = sorted(v for column in columns for v in column)
    low, high = values[len(values) // 2], values[-1]
    if high - low < 1.0:
        high = low + 1.0
    scale = 255.0 / (high - low)
    repeat = max(MIN_WIDTH // len(columns), 1)
    shades = [bytes(min(max(int((v - low) * scale + 0.5), 0), 255) for v in column) for column in columns]
    width = len(columns) * repeat
    pixels = bytearray()
    for y in range(rows):
        row = bytes(shade[y] for shade in shades)
        pixels += row if repeat == 1 else b"".join(bytes([b]) * repeat for b in row)
    return png_grey(width, rows, pixels), low, high


def trace_svg(profile, title, peak, sample_rate):
    """The newest record's profile as an SVG line plot, with the strongest arrival marked."""
    n = len(profile)
    step = max(-(-n // TRACE_POINTS), 1)
    points = [(float(i), max(profile[i:i + step])) for i in range(0, n, step)]
    ticks = []
    for i in range(5):
        x = (n - 1) * i / 4
        ticks.append((x, f"{x / sample_rate * 1e6:.1f} µs" if sample_rate > 0 else f"{x:.0f}"))
    mark = [(float(peak), f"strongest: sample {peak}, {profile[peak]:.1f} dB")]
    return plot.line_plot(title, [("power, dB relative to the chirp", points)], 0.0, float(max(n - 1, 1)),
                          x_ticks=ticks, marks=mark, standalone=True) + "\n"


def write_atomic(directory, name, data):
    """Replace `name` in `directory` by `data`. Raises OSError; never leaves a temporary file behind."""
    tmp = os.path.join(directory, f".{name}.{os.getpid()}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
        finally:
            os.close(fd)
        os.replace(tmp, os.path.join(directory, name))
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def write_meta(directory, info):
    write_atomic(directory, META, (json.dumps(info, indent=1) + "\n").encode())
