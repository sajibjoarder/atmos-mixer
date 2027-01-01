"""AI separation: a small model interface, and a streaming wrapper used both offline and live."""
import torch

from .layout import HOP, RATE


class Demucs:
    """Input and output are 48 kHz. Resampling is done in the frequency domain, so it adds no delay."""

    def __init__(self, name="htdemucs_6s", device="cuda"):
        from demucs.pretrained import get_model
        bag = get_model(name)
        models = list(getattr(bag, "models", [bag]))
        if len(models) != 1:
            raise ValueError(f"{name} needs {len(models)} passes per window; only single models are supported")
        self.model = models[0].to(device).eval()
        self.device = device
        self.sources = tuple(self.model.sources)
        self.model_len = int(self.model.samplerate * float(self.model.segment))
        self.window, rest = divmod(self.model_len * RATE, self.model.samplerate)
        if rest:
            raise ValueError("the model window is not a whole number of 48 kHz samples")

    @staticmethod
    def _resample(x, n):
        m = x.shape[-1]
        spectrum = torch.fft.rfft(x)
        out = torch.zeros(*x.shape[:-1], n // 2 + 1, dtype=spectrum.dtype, device=x.device)
        k = min(m, n) // 2
        out[..., :k] = spectrum[..., :k]
        return torch.fft.irfft(out, n=n) * (n / m)

    @torch.inference_mode()
    def __call__(self, window):
        """(2, window) -> (sources, 2, window)"""
        x = self._resample(window, self.model_len)
        mean, std = x.mean(), x.std() + 1e-5
        if std < 1e-4:
            return torch.zeros(len(self.sources), 2, self.window, device=window.device)
        with torch.autocast("cuda", torch.float16, enabled=self.device == "cuda"):
            y = self.model(((x - mean) / std)[None])[0]
        return self._resample(y.float() * std, self.window)


class StreamingSeparator:
    """Feeds HOP new samples at a time and returns HOP finished samples of every stem.

    Neighbouring AI results are crossfaded. `delay` is how far the output lags the input.
    """

    def __init__(self, model, lookahead, fade=4800):
        self.model, self.fade = model, fade
        self.delay = HOP + fade + lookahead
        if self.delay + HOP > model.window:
            raise ValueError("look-ahead is too long for this model")
        self.ramp = torch.sin(torch.linspace(0, torch.pi / 2, fade, device=model.device)) ** 2
        self.reset()

    def reset(self):
        self.buffer = torch.zeros(2, self.model.window, device=self.model.device)
        self.previous = None

    @torch.inference_mode()
    def push(self, hop, bypass=False):
        """(2, HOP) -> stems (sources, 2, HOP), original (2, HOP), agreement (sources,).

        With bypass the AI is skipped and all stems are silent, so the sound stays in the front.
        """
        self.buffer = torch.cat([self.buffer[:, HOP:], hop.to(self.buffer)], 1)
        stems = (torch.zeros(len(self.model.sources), 2, self.model.window, device=self.model.device)
                 if bypass else self.model(self.buffer))
        a = self.model.window - self.delay
        out = stems[..., a:a + HOP].clone()
        agreement = torch.ones(len(stems), device=stems.device)
        if self.previous is not None:
            tail, full = self.previous
            out[..., :self.fade] = tail * (1 - self.ramp) + out[..., :self.fade] * self.ramp
            new = stems[..., a:a + HOP]
            error = (new - full).square().sum((1, 2))
            power = new.square().sum((1, 2)) + full.square().sum((1, 2))
            agreement = torch.where(power > 1e-4, 1 - error / power.clamp_min(1e-9), agreement).clamp(0, 1)
        self.previous = (stems[..., a + HOP:a + HOP + self.fade].clone(), stems[..., a + HOP:a + 2 * HOP].clone())
        return out, self.buffer[:, a:a + HOP].clone(), agreement
