"""Pulse compression of one record with the standard library only.

    profile = Compressor(chirp_bytes, record_samples).profile_db(record_bytes)

The profile is the transmitted chirp correlated with the record, as power in
dB relative to the chirp: a record that is the chirp at amplitude a gives
20 log10(a) at its delay. It is the same quantity as ORCA's
postprocessing/processing.py pulse_compress and tools/turn_on_check/measure.py
compute with numpy (correlation, mode "valid", divided by the chirp's
energy), computed with a fast Fourier transform written out here: the
service's Python environment has no numpy, and a direct correlation in Python
would cost about a second per record. One record of 2352 samples takes about
20 ms of processor time on the Pi 5 (README.md, "Cost").

Records and the chirp are complex float32, little-endian, real part first, as
the radar writes them (collection.json "sample_format").
"""
import array
import cmath
import math
import sys

MAX_SAMPLES = 1 << 16           # a longer record is not previewed
FLOOR_DB = -240.0               # for a sample that is zero or not a number


def to_complex(raw):
    """Complex float32 bytes as a list of complex numbers."""
    floats = array.array("f")
    floats.frombytes(raw[:len(raw) - len(raw) % 8])
    if sys.byteorder != "little":
        floats.byteswap()
    return [complex(floats[i], floats[i + 1]) for i in range(0, len(floats), 2)]


def fft(a, twiddles):
    """The discrete Fourier transform of the list `a` (a power of two long), in place."""
    n = len(a)
    j = 0
    for i in range(1, n):
        bit = n >> 1
        while j & bit:
            j ^= bit
            bit >>= 1
        j |= bit
        if i < j:
            a[i], a[j] = a[j], a[i]
    size = 2
    while size <= n:
        half, step = size >> 1, n // size
        for start in range(0, n, size):
            k = 0
            for i in range(start, start + half):
                t = a[i + half] * twiddles[k]
                u = a[i]
                a[i] = u + t
                a[i + half] = u - t
                k += step
        size <<= 1
    return a


class Compressor:
    """Correlates records of `record_samples` samples with one chirp."""

    def __init__(self, chirp_raw, record_samples):
        chirp = to_complex(chirp_raw)
        if not 0 < len(chirp) <= record_samples <= MAX_SAMPLES:
            raise ValueError(f"a chirp of {len(chirp)} samples and records of {record_samples} cannot be previewed")
        self.energy = sum(abs(c) ** 2 for c in chirp)
        if not self.energy > 0 or not math.isfinite(self.energy):
            raise ValueError("the chirp file holds no signal")
        self.record_samples = record_samples
        self.lags = record_samples - len(chirp) + 1         # delays at which the whole chirp lies inside the record
        self.n = 1 << (record_samples - 1).bit_length()
        self.twiddles = [cmath.exp(-2j * cmath.pi * k / self.n) for k in range(self.n // 2)]
        spectrum = fft(chirp + [0j] * (self.n - len(chirp)), self.twiddles)
        self.chirp_conj = [c.conjugate() for c in spectrum]

    def profile_db(self, record_raw):
        """Power in dB relative to the chirp at each of `lags` delays. Raises ValueError for a short record."""
        x = to_complex(record_raw)
        if len(x) != self.record_samples:
            raise ValueError("not a whole record")
        n = self.n
        spectrum = fft(x + [0j] * (n - len(x)), self.twiddles)
        # The inverse transform of X * conj(C), as the conjugate of the transform of the conjugate.
        product = [(a * b).conjugate() for a, b in zip(spectrum, self.chirp_conj)]
        fft(product, self.twiddles)
        scale = 1.0 / (n * self.energy)
        out = array.array("f")
        log10 = math.log10
        for value in product[:self.lags]:
            level = abs(value) * scale
            out.append(20.0 * log10(level) if level > 1e-12 and level < 1e30 else FLOOR_DB)
        return out


def reduce_max(profile, rows):
    """`profile` in at most `rows` values: the strongest of each block, so that a peak is never lost."""
    n = len(profile)
    if n <= rows:
        return array.array("f", profile)
    return array.array("f", (max(profile[i * n // rows:(i + 1) * n // rows]) for i in range(rows)))
