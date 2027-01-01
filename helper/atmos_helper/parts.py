"""Splits AI stems into object parts, front residual and ambience.

Everything folds back to the original stereo: FOLD @ slots + front + ambience == original.
Chunks are aligned to the STFT grid and every mask has a short, fixed memory, so the
result does not depend on where the chunks start.
"""
import torch
import torch.nn.functional as F

from .layout import HOP, N_OBJ, RATE, SLOTS

N_FFT, STRIDE = 2048, 512
PAST, FUTURE = 32 * STRIDE, 12 * STRIDE     # context around each hop


def _rise(freqs, low, high):
    """0 below `low`, 1 above `high`, smooth in between (log frequency)."""
    x = ((freqs.clamp_min(1) / low).log2() / torch.log2(torch.tensor(high / low))).clamp(0, 1)
    return torch.sin(x * torch.pi / 2) ** 2


def _smooth(x, time=9, freq=3):
    shape = x.shape
    return F.avg_pool2d(x.reshape(-1, 1, *shape[-2:]), (freq, time), 1, (freq // 2, time // 2), count_include_pad=False).reshape(shape)


class PartSplitter:
    delay = FUTURE

    def __init__(self, sources, ambience_amount, device="cuda"):
        self.sources, self.amount, self.device = sources, ambience_amount, device
        self.window = torch.hann_window(N_FFT, device=device)
        f = torch.fft.rfftfreq(N_FFT, 1 / RATE).to(device)[:, None]
        self.kick = 1 - _rise(f, 100, 170)
        self.cymbals = _rise(f, 4000, 6500)
        self.high = _rise(f, 3000, 5000)
        self.air = 0.75 * _rise(f, 2000, 4500)      # bright part of guitar and keys, placed above
        self.no_bass = _rise(f, 170, 260)           # fully closed below 170 Hz, for raised sound
        self.not_low = _rise(f, 150, 300)           # bass never counts as ambience
        self.reset()

    def reset(self):
        n = PAST + HOP + FUTURE
        self.stems = torch.zeros(len(self.sources), 2, n, device=self.device)
        self.mix = torch.zeros(2, n, device=self.device)

    def _stft(self, x):
        y = torch.stft(x.reshape(-1, x.shape[-1]), N_FFT, STRIDE, window=self.window, return_complex=True)
        return y.reshape(*x.shape[:-1], *y.shape[-2:])

    def _istft(self, y, n):
        x = torch.istft(y.reshape(-1, *y.shape[-2:]), N_FFT, STRIDE, window=self.window, length=n)
        return x.reshape(*y.shape[:-2], n)

    def _ambience_mask(self, left, right, pl, pr, cross):
        """Diffuse sound: left and right unrelated, or energy that only decays like a room."""
        coherence = cross.abs() / (pl * pr).sqrt().clamp_min(1e-12)
        balance = (2 * torch.minimum(pl, pr) / (pl + pr).clamp_min(1e-12)).sqrt()
        diffuse = ((0.85 - coherence) / 0.6).clamp(0, 1) * balance
        power = _smooth(left.abs() ** 2 + right.abs() ** 2, 3, 3)
        late = torch.zeros_like(power)
        for k in (4, 8, 12, 16):                    # 43 to 170 ms earlier, decaying with RT60 = 0.8 s
            late[..., k:] = torch.maximum(late[..., k:], power[..., :-k] * 10 ** (-6 * k * STRIDE / RATE / 0.8))
        reverb = ((late / power.clamp_min(1e-12) - 0.75) / 0.5).clamp(0, 1)
        return self.amount * torch.maximum(diffuse, 0.6 * reverb) * self.not_low

    @torch.inference_mode()
    def push(self, stems, mix):
        """Returns slots (N_OBJ, HOP), front (2, HOP), ambience (2, HOP), raised ambience (2, HOP), original (2, HOP)."""
        self.stems = torch.cat([self.stems[..., HOP:], stems], -1)
        self.mix = torch.cat([self.mix[..., HOP:], mix], -1)
        n = self.mix.shape[-1]
        spec = dict(zip(self.sources, self._stft(self.stems)))
        zero = torch.zeros_like(spec["vocals"][0])
        slots = dict.fromkeys(SLOTS, zero)
        ambience = torch.zeros_like(spec["vocals"])

        def dry(name, band=1.0):
            s = spec[name] * band
            left, right = s
            pl, pr = _smooth(left.abs() ** 2), _smooth(right.abs() ** 2)
            cross = torch.complex(_smooth((left * right.conj()).real), _smooth((left * right.conj()).imag))
            mask = self._ambience_mask(left, right, pl, pr, cross)
            ambience.add_(s * mask)
            centre = (2 * cross.real / (pl + pr).clamp_min(1e-12)).clamp(0, 1) ** 2
            return s * (1 - mask), centre

        def pair(name, s):
            slots[name + "_l"], slots[name + "_r"] = s

        vocals, centre = dry("vocals")
        slots["lead"] = vocals.mean(0) * centre
        pair("backing", (vocals - slots["lead"]) * self.no_bass)

        slots["kick"] = spec["drums"].mean(0) * self.kick
        upper, centre = dry("drums", 1 - self.kick)
        pair("cymbals", upper * self.cymbals)
        slots["snare"] = upper.mean(0) * (1 - self.cymbals) * centre

        pair("bass", spec["bass"])
        other, _ = dry("other")
        above = other * self.high
        for name in ("guitar", "piano"):
            if name in spec:
                s = dry(name)[0]
                pair(name, s * (1 - self.air))
                above = above + s * self.air
        pair("high", above)
        body = other * (1 - self.high)
        power = (spec["other"] * (1 - self.high)).abs().square().sum(0)
        sustained, transient = _smooth(power, 17, 1) ** 2, _smooth(power, 1, 17) ** 2
        share = transient / (sustained + transient).clamp_min(1e-20)
        pair("plucks", body * share)
        pair("pads", body * (1 - share))

        time = self._istft(torch.cat([torch.stack([slots[s] for s in SLOTS]), ambience, ambience * self.no_bass]), n)
        cut = slice(PAST, PAST + HOP)
        time, mix = time[:, cut], self.mix[:, cut]
        objects, amb, amb_high = time[:N_OBJ], time[N_OBJ:N_OBJ + 2], time[N_OBJ + 2:]
        fold = torch.stack([objects[:3].sum(0) + objects[3::2].sum(0), objects[:3].sum(0) + objects[4::2].sum(0)])
        return objects, mix - fold - amb, amb, amb_high, mix        # front = everything not placed elsewhere
