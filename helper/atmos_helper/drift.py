"""Clock drift correction: a tiny, continuously adjustable resampler and its controller."""
import numpy as np

from .layout import HOP, RATE

TAPS, PHASES = 32, 512


def _table():
    t = np.arange(PHASES + 1)[:, None] / PHASES
    x = np.arange(TAPS)[None] - (TAPS // 2 - 1) - t
    window = np.i0(9 * np.sqrt(np.clip(1 - (x / (TAPS / 2)) ** 2, 0, 1))) / np.i0(9)
    h = np.sinc(x) * window
    return (h / h.sum(1, keepdims=True)).astype(np.float32)


class Resampler:
    """push() takes stereo audio and a rate (output samples per input sample, near 1)."""
    TABLE = _table()

    def __init__(self):
        self.reset()

    def reset(self):
        self.tail = np.zeros((2, TAPS - 1), np.float32)
        self.position = 0.0

    def push(self, x, rate=1.0):
        x = np.concatenate([self.tail, x], 1)
        last = x.shape[1] - TAPS            # first tap of the final complete window
        step = 1.0 / rate
        count = max(0, int(np.floor((last - self.position) / step)) + 1)
        at = self.position + np.arange(count) * step
        base = np.floor(at).astype(np.int64)
        phase = (at - base) * PHASES
        low = phase.astype(np.int64)
        mix = (phase - low)[:, None].astype(np.float32)
        taps = self.TABLE[low] * (1 - mix) + self.TABLE[np.minimum(low + 1, PHASES)] * mix
        y = np.einsum("cnt,nt->cn", x[:, base[:, None] + np.arange(TAPS)], taps)
        next_at = self.position + count * step
        drop = min(int(next_at), x.shape[1])
        self.tail, self.position = x[:, drop:], next_at - drop
        return y


class DriftControl:
    """Keeps the smallest buffer level near `target` seconds by changing the rate by 0.1% at most."""
    LIMIT = 0.001

    def __init__(self, target):
        self.target = target
        self.trim = 0.0         # learned clock difference, kept across seeks
        self.reset()

    def reset(self):
        self.level, self.n = self.target, 0

    def push(self, margin):
        self.n += 1
        self.level += (margin - self.level) / min(self.n, 20)
        if self.n < 8:
            return 1 + self.trim
        error = self.level - self.target            # positive: too much is waiting
        self.trim = float(np.clip(self.trim - error * HOP / RATE / 4000, -self.LIMIT, self.LIMIT))
        return 1 + float(np.clip(self.trim - error / 60, -self.LIMIT, self.LIMIT))
