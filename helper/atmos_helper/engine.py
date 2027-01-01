"""The complete chain, one hop at a time: separation, parts, mix, safety. Used offline and live."""
import torch

from .layout import HOP
from .mixer import Mixer, load_config
from .parts import PartSplitter
from .separation import StreamingSeparator

LIVE_LOOKAHEAD = 48_000         # 1 s
OFFLINE_LOOKAHEAD = 168_000     # 3.5 s


class Engine:
    def __init__(self, model, lookahead=LIVE_LOOKAHEAD, config=None):
        self.model, self.config = model, config or load_config()
        self.lookahead = lookahead
        self.separator = StreamingSeparator(model, lookahead)
        self.splitter = PartSplitter(model.sources, self.config["ambience"]["amount"], model.device)
        self.mixer = Mixer(model.sources, self.config)
        self.last = None

    @property
    def delay(self):
        return self.separator.delay - HOP + self.splitter.delay + self.mixer.delay

    def reset(self, lookahead=None):
        if lookahead not in (None, self.lookahead):
            self.lookahead, self.separator = lookahead, StreamingSeparator(self.model, lookahead)
        self.separator.reset()
        self.splitter.reset()
        self.mixer = Mixer(self.model.sources, self.config)

    def push(self, hop, bypass=False):
        """(2, HOP) numpy in; (audio (N_OUT, HOP), positions (48, N_OBJ, 3), others) out.

        others: the same sound as "stereo" (2, HOP) and "upmix" (N_BED, HOP), at the same delay and loudness.

        Output sample n matches input sample n - delay.
        """
        stems, mix, agreement = self.separator.push(torch.from_numpy(hop), bypass)
        parts = self.splitter.push(stems, mix)
        sizes = [p.shape[0] for p in parts]
        parts = torch.cat(parts).double().cpu().numpy()
        slots, front, amb, amb_high, orig = (parts[sum(sizes[:i]):sum(sizes[:i + 1])] for i in range(5))
        agreement = agreement.cpu().numpy()
        self.last = dict(slots=slots, front=front, ambience=amb, orig=orig, agreement=agreement)
        return self.mixer.push(slots, front, amb, amb_high, orig, agreement)
