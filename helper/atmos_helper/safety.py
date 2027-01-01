"""Loudness, tone and peak control. All state is kept between hops."""
import numpy as np
from scipy.ndimage import minimum_filter1d
from scipy.signal import butter, firwin, lfilter, sosfilt, upfirdn

from .layout import FL, HOP, LFE, N_BED, RATE, SL, SR, STEP

# ITU-R BS.1770 K-weighting at 48 kHz (coefficients from the recommendation).
K_SOS = np.array([[1.53512485958697, -2.69169618940638, 1.19839281085285, 1, -1.69065929318241, 0.73248077421585],
                  [1.0, -2.0, 1.0, 1, -1.99004745483398, 0.99007225036621]])


def db(x):
    return 10 * np.log10(np.maximum(x, 1e-12))


class KMeter:
    """K-weighted mean power per channel."""

    def __init__(self, channels):
        self.zi = np.zeros((2, channels, 2))

    def push(self, x):
        y, self.zi = sosfilt(K_SOS, x, axis=-1, zi=self.zi)
        return np.mean(y ** 2, axis=-1)


def surround_weight(azimuth, elevation):
    """BS.1770 position weighting: +1.5 dB for sound from the sides near ear level."""
    a = np.abs((np.asarray(azimuth) + 180) % 360 - 180)
    return np.where((np.abs(elevation) < 30) & (a >= 60) & (a <= 120), 1.41, 1.0)


BED_WEIGHT = np.ones(N_BED)
BED_WEIGHT[[SL, SR]] = 1.41
BED_WEIGHT[LFE] = 0


class SlowAverage:
    """Plain average at first, then exponential, so levels settle quickly at the start of a song."""

    def __init__(self, seconds):
        self.hops, self.n, self.value = seconds * RATE / HOP, 0, 0.0

    def push(self, x):
        self.n += 1
        self.value = self.value + (x - self.value) / min(self.n, self.hops)
        return self.value


class Matcher:
    """Matches loudness and broad tone (below 150 Hz, above 4 kHz) to the original."""

    def __init__(self, channels, max_gain_db, max_tone_db):
        self.max_gain, self.max_tone = max_gain_db, max_tone_db
        self.low = butter(1, 150, fs=RATE)
        self.high = butter(1, 4000, "high", fs=RATE)
        self.zi = {k: np.zeros((channels, 1)) for k in ("low", "high")}
        self.zo = {k: np.zeros((2, 1)) for k in ("low", "high")}
        self.k_mix, self.k_orig = KMeter(channels), KMeter(2)
        self.levels = {k: (SlowAverage(6), SlowAverage(6)) for k in ("loud", "low", "high", "all")}
        self.gain = np.ones(3)          # overall, low, high

    def _ramp(self, new):
        t = np.arange(1, HOP + 1) / HOP
        ramp = self.gain[:, None] + (new - self.gain)[:, None] * t
        self.gain = new
        return ramp

    def push(self, mix, orig, weight):
        bands = {}
        for k, (b, a) in (("low", self.low), ("high", self.high)):
            bands[k], self.zi[k] = lfilter(b, a, mix, axis=-1, zi=self.zi[k])
            o, self.zo[k] = lfilter(b, a, orig, axis=-1, zi=self.zo[k])
            bands[k + "_o"] = np.mean(o ** 2, -1).sum()
        audible = weight > 0
        now = {
            "loud": (weight @ self.k_mix.push(mix), self.k_orig.push(orig).sum()),
            "low": (np.mean(bands["low"] ** 2, -1)[audible].sum(), bands["low_o"]),
            "high": (np.mean(bands["high"] ** 2, -1)[audible].sum(), bands["high_o"]),
            "all": (np.mean(mix ** 2, -1)[audible].sum(), np.mean(orig ** 2, -1).sum()),
        }
        target = self.gain.copy()
        if db(now["loud"][1]) > -60:    # do not learn from silence
            d = {}
            for k, (m, o) in now.items():
                am, ao = self.levels[k]
                d[k] = db(ao.push(o)) - db(am.push(m))
            tone = np.clip([d["low"] - d["all"], d["high"] - d["all"]], -self.max_tone, self.max_tone)
            target = 10 ** (np.array([np.clip(d["loud"], -self.max_gain, self.max_gain), *tone]) / 20)
        g, low, high = self._ramp(target)
        return g * (mix + (low - 1) * bands["low"] + (high - 1) * bands["high"])


class Limiter:
    """Linked look-ahead limiter on 4x oversampled peaks. Delays the sound by STEP samples."""
    delay = STEP
    TAPS = 16                       # future samples needed to find a true peak
    LOOK = STEP - TAPS + 1          # the gain starts to fall this many samples before a peak
    HOLD = (LOOK + 4800) | 1        # and recovers about 100 ms after it

    def __init__(self, channels, ceiling_dbtp):
        self.ceiling = 10 ** ((ceiling_dbtp - 0.1) / 20)    # small margin for the gain curve itself
        self.fir = firwin(8 * self.TAPS + 1, 1 / 4) * 4
        self.audio = np.zeros((channels, self.delay), np.float32)
        self.need = np.ones(self.HOLD + self.LOOK)
        self.smooth = np.hanning(self.LOOK + 2)[1:-1]
        self.smooth /= self.smooth.sum()
        self.reduction_db = 0.0

    def true_peaks(self, x):
        """Largest level at and just after each sample. x has TAPS extra samples on both sides."""
        n = x.shape[-1] - 2 * self.TAPS
        peak = np.abs(x[:, self.TAPS:self.TAPS + n]).max(0)
        loud = np.abs(x).max(1) > 0.4 * self.ceiling        # quieter channels cannot reach the ceiling
        if loud.any():
            up = np.abs(upfirdn(self.fir, x[loud], up=4, axis=-1)).max(0)
            start = 8 * self.TAPS                           # filter delay plus leading context
            peak = np.maximum(peak, up[start:start + 4 * n].reshape(n, 4).max(1))
        return peak

    def push(self, x):
        n = x.shape[-1]
        x = np.concatenate([self.audio, x.astype(np.float32)], -1)
        peak = self.true_peaks(x[:, -(n + 2 * self.TAPS):])
        need = np.concatenate([self.need, np.minimum(1, self.ceiling / np.maximum(peak, 1e-9))])
        # Lowest value among each sample and the HOLD-1 before it, then a moving average ahead of the sound.
        lowest = minimum_filter1d(need, self.HOLD, origin=self.HOLD // 2, mode="nearest")
        gain = np.convolve(lowest, self.smooth, "valid")[-n:]
        out = x[:, :n] * gain.astype(np.float32)
        self.need, self.audio = need[-len(self.need):], x[:, -self.delay:]
        self.reduction_db = float(-20 * np.log10(gain.min()))
        return out
