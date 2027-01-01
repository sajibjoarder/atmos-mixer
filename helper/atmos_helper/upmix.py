"""Simple surround: the same stereo sound copied to more speakers, without AI."""
import numpy as np
from scipy.signal import butter, sosfilt

from .layout import BL, FC, FL, FR, N_BED, RATE, SL, TBL, TFL

LATER = 720         # samples; the sides and rear play 15 ms later, so the front stays in front


class Upmix:
    FILTER = butter(2, 300, "high", fs=RATE, output="sos")

    def __init__(self):
        self.state = np.zeros((1, 2, 2))
        self.tail = np.zeros((2, LATER))

    def push(self, x):
        """(2, n) in, (N_BED, n) out. Not loudness matched."""
        side = np.concatenate([self.tail, (x - x[::-1]) / 2], 1)
        later, self.tail = side[:, :x.shape[1]], side[:, x.shape[1]:]
        high, self.state = sosfilt(self.FILTER, x, zi=self.state)
        y = np.zeros((N_BED, x.shape[1]))
        y[[FL, FR]] = x
        y[FC] = 0.5 * x.mean(0)
        y[SL:SL + 2] = y[BL:BL + 2] = 0.7 * later + 0.2 * x
        y[TFL:TFL + 2] = y[TBL:TBL + 2] = 0.3 * high
        return y
