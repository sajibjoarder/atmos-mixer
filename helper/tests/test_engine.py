from pathlib import Path

import numpy as np
import pytest
import torch
from scipy.signal import resample_poly, sosfiltfilt, butter

from atmos_helper import layout as L
from atmos_helper.engine import LIVE_LOOKAHEAD, OFFLINE_LOOKAHEAD, Engine
from atmos_helper.mixer import Activity, FrontPart, Mixer, arrange, load_config
from atmos_helper.parts import PartSplitter
from atmos_helper.safety import BED_WEIGHT, K_SOS, KMeter, Limiter, db
from atmos_helper.separation import Demucs, StreamingSeparator

SOURCES = ("drums", "bass", "other", "vocals", "guitar", "piano")
rng = np.random.default_rng(1)


class FakeModel:
    """Splits by fixed weights, so the correct answer is known."""
    window, sources = 374_400, SOURCES
    weights = torch.tensor([.25, .15, .2, .2, .1, .05])

    def __init__(self, device="cpu"):
        self.device = device

    def __call__(self, x):
        return self.weights.to(x.device)[:, None, None] * x


def music(hops):
    """Noise plus tones with different left and right content."""
    n = hops * L.HOP
    t = np.arange(n) / L.RATE
    x = 0.05 * rng.standard_normal((2, n)) + 0.1 * np.sin(2 * np.pi * np.array([[55], [55]]) * t)
    x[0] += 0.1 * np.sin(2 * np.pi * 440 * t)
    x[1] += 0.1 * np.sin(2 * np.pi * 3000 * t) * (t % 0.5 < 0.05)
    return x.astype(np.float32)


def run(engine, x):
    out = [engine.push(x[:, i:i + L.HOP]) for i in range(0, x.shape[1], L.HOP)]
    others = {k: np.concatenate([o[2][k] for o in out], 1) for k in out[0][2]}
    return np.concatenate([o[0] for o in out], 1), np.concatenate([o[1] for o in out]), others


def test_layout_matches_spec_and_cpp():
    assert L.BED == ("front_left", "front_right", "centre", "lfe", "side_left", "side_right", "rear_left", "rear_right",
                     "top_front_left", "top_front_right", "top_rear_left", "top_rear_right")
    assert L.N_OBJ == 19 <= L.MAX_OBJ and L.HOP % L.STEP == 0
    source = (Path(__file__).parents[2] / "atmos-out/src/layout.h").read_text(encoding="utf-8")
    order = ["FrontLeft", "FrontRight", "FrontCenter", "LowFrequency", "SideLeft", "SideRight", "BackLeft", "BackRight",
             "TopFrontLeft", "TopFrontRight", "TopBackLeft", "TopBackRight"]
    table = source[source.index("kBed{{"):source.index("}};")]
    assert [x.split("}")[0] for x in table.split("AudioObjectType_")[1:]] == order
    for angles, expected in [((0, 0), (0, 0, -1)), ((90, 0), (1, 0, 0)), ((180, 0), (0, 0, 1)), ((-90, 0), (-1, 0, 0)), ((0, 90), (0, 1, 0))]:
        np.testing.assert_allclose(L.from_angles(*angles, 1), expected, atol=1e-6)


def test_separator_has_no_gaps_or_clicks_and_correct_delay():
    sep, x = StreamingSeparator(FakeModel(), 48_000), music(12)
    got = torch.cat([sep.push(torch.from_numpy(x[:, i:i + L.HOP]))[0] for i in range(0, x.shape[1], L.HOP)], -1)
    lag = sep.delay - L.HOP
    want = FakeModel.weights[:, None, None] * torch.from_numpy(x[:, :-lag])
    assert (got[..., lag:] - want).abs().max() < 1e-6


def test_parts_fold_back_to_original():
    split, x = PartSplitter(SOURCES, 0.8, "cpu"), torch.from_numpy(music(6))
    for i in range(0, x.shape[1], L.HOP):
        mix = x[:, i:i + L.HOP]
        slots, front, amb, amb_high, orig = split.push(FakeModel()(mix), mix)
        fold = torch.from_numpy(L.FOLD) @ slots + front + amb
        assert (fold - orig).abs().max() < 1e-5
    assert slots.abs().max() > 0.01


def test_parts_do_not_depend_on_hop_boundaries():
    x = torch.from_numpy(music(9))
    def split(y):
        s = PartSplitter(SOURCES, 0.8, "cpu")
        return torch.cat([s.push(FakeModel()(y[:, i:i + L.HOP]), y[:, i:i + L.HOP])[0] for i in range(0, y.shape[1] - L.HOP + 1, L.HOP)], -1)
    shift = 24 * L.STEP
    a, b = split(x), split(x[:, shift:])
    a = a[:, shift:shift + b.shape[1]]
    skip = 3 * L.HOP
    assert (a[:, skip:] - b[:, skip:]).abs().max() < 1e-5


def test_full_chain_limits_bass_and_level():
    engine, x = Engine(FakeModel()), music(24)
    audio, positions, others = run(engine, x)
    stereo = others["stereo"]
    assert audio.shape == (L.N_OUT, x.shape[1]) and positions.shape == (x.shape[1] // L.STEP, L.N_OBJ, 3)
    assert np.isfinite(audio).all()
    np.testing.assert_allclose(stereo[:, engine.delay:], x[:, :-engine.delay], atol=1e-4)   # A/B is time-aligned
    low = butter(8, 110, fs=L.RATE, output="sos")
    raised = (positions[..., 1] > 0.01).any(0)
    rows = list(L.HEIGHTS) + [L.N_BED + i for i in np.flatnonzero(raised)]
    bass = np.mean(sosfiltfilt(low, audio[rows]) ** 2, -1).max()
    assert db(bass) - db(np.mean(x ** 2)) < -50
    assert abs(positions[:, 0, 0]).max() < 0.95 and (positions[:, 0, 2] < 0).all()          # lead stays in front
    assert np.linalg.norm(np.diff(positions, axis=0), axis=-1).max() < 0.15                # glides, never jumps
    meter_in, meter_out = KMeter(2), KMeter(L.N_OUT)
    tail = slice(12 * L.HOP, None)
    change = db(meter_out.push(audio[:, tail]).sum()) - db(meter_in.push(stereo[:, tail]).sum())
    assert abs(change) < 1.5
    surround = others["upmix"]
    change = db(BED_WEIGHT @ KMeter(L.N_BED).push(surround[:, tail])) - db(KMeter(2).push(stereo[:, tail]).sum())
    assert abs(change) < 0.5
    a, b = surround[L.FL, tail], stereo[0, tail]
    assert a @ b / np.sqrt((a @ a) * (b @ b)) > 0.99                                       # same delay as the others


def test_look_ahead_can_change():
    engine = Engine(FakeModel())
    short = engine.delay
    engine.reset(OFFLINE_LOOKAHEAD)
    assert engine.delay - short == OFFLINE_LOOKAHEAD - LIVE_LOOKAHEAD
    x = music(12)
    stereo = run(engine, x)[2]["stereo"]
    np.testing.assert_allclose(stereo[:, engine.delay:], x[:, :-engine.delay], atol=1e-4)


@pytest.mark.parametrize("kind", ["noise", "music", "impulse", "square", "quarter"])
def test_limiter_ceiling(kind):
    n = 8 * L.HOP
    noise = np.random.default_rng(0).standard_normal((4, n))
    falling = np.fft.irfft(np.fft.rfft(noise) / np.sqrt(np.arange(n // 2 + 1) + 1), n)
    x = {"noise": 3 * noise, "music": 3 * falling / falling.std(), "impulse": np.zeros((4, n)), "quarter": np.zeros((4, n)),
         "square": 2 * np.sign(np.sin(np.arange(n) * 0.03))[None].repeat(4, 0)}[kind]
    if kind == "impulse":
        x[1, ::9001] = 5
    if kind == "quarter":       # peaks fall between the samples
        x[:] = 1.3 * np.sin(np.pi / 2 * np.arange(n) + np.pi / 4)
    lim = Limiter(4, -1)
    y = np.concatenate([lim.push(x[:, i:i + L.HOP]) for i in range(0, n, L.HOP)], 1)
    peak = np.abs(resample_poly(y, 8, 1, axis=1)).max()
    # 4x oversampling reads full-band noise up to 0.2 dB too low (measured with 16 signals). Music is not affected.
    assert 20 * np.log10(peak) < (-0.75 if kind == "noise" else -0.9) and peak > 0.3


def test_limiter_is_transparent_when_quiet():
    x, lim = 0.1 * rng.standard_normal((3, 4 * L.HOP)).clip(-3, 3), Limiter(3, -1)
    y = np.concatenate([lim.push(x[:, i:i + L.HOP]) for i in range(0, x.shape[1], L.HOP)], 1)
    np.testing.assert_allclose(y[:, L.STEP:], x[:, :-L.STEP], atol=1e-6)


def test_k_weighting_reference():
    # BS.1770: a full-scale 997 Hz sine in one channel reads -3.01 LKFS.
    x = np.sin(2 * np.pi * 997 * np.arange(L.RATE * 2) / L.RATE)[None]
    assert abs(-0.691 + db(KMeter(1).push(x)[0]) + 3.01) < 0.05


def test_arrangement_rules():
    base = load_config()["positions"]
    for bits in range(2 ** len(L.PARTS)):
        on = {p: bool(bits >> i & 1) for i, p in enumerate(L.PARTS)}
        for part, (left, right, el) in arrange(base, on).items():
            assert el == 0 or part in L.RAISED_PARTS
            assert part != "lead" or abs(left) <= 30
    on = dict.fromkeys(L.PARTS, True) | {"piano": False}
    assert arrange(base, on)["plucks"][0] > 0           # fills the empty right side
    on["plucks"] = False
    assert arrange(base, on)["guitar"][:2] == [-90, 90]


def test_strongest_instrument_plays_in_front_without_vocals():
    cfg = load_config()
    on = dict.fromkeys(L.PARTS, True) | {"lead": False, "backing": False}
    quiet = dict.fromkeys(L.PARTS, 0.001)
    sung, rule = on | {"lead": True}, FrontPart(cfg["automix"])
    for _ in range(5):
        assert rule.push(quiet | {"piano": 0.1}, sung, False) is None
    seen = [rule.push(quiet | {"piano": 0.1}, on, False) for _ in range(20)]
    assert seen[10] is None and seen[-1] == "piano"             # a short break changes nothing
    for i in range(40):                                         # nearly equal instruments do not swap places
        assert rule.push(quiet | {"piano": 0.1, "guitar": 0.1 + 0.05 * (i % 2)}, on, False) == "piano"
    assert rule.push(quiet | {"piano": 0.1}, sung, False) is None
    assert FrontPart(cfg["automix"]).push(quiet | {"piano": 0.1, "kick": 0.5}, on, True) is None
    for main in ("guitar", "piano", "plucks", "pads"):
        for bits in range(2 ** len(L.PARTS)):
            some = {p: bool(bits >> i & 1) for i, p in enumerate(L.PARTS)} | {main: True}
            assert arrange(cfg["positions"], some, main)[main] == [-35, 35, 0]


def test_activity_ignores_short_gaps():
    a = Activity(load_config()["automix"])
    loud, quiet = dict.fromkeys(L.PARTS, 0.1), dict.fromkeys(L.PARTS, 0.1) | {"guitar": 0.0}
    for _ in range(20):
        a.push(loud, 1.0)
    for _ in range(3):
        a.push(quiet, 1.0)
    assert a.on["guitar"]
    for _ in range(80):
        a.push(quiet, 1.0)
    assert not a.on["guitar"]


@pytest.mark.gpu
@pytest.mark.skipif(not torch.cuda.is_available(), reason="needs a GPU")
def test_model_resampling_is_aligned():
    n = 374_400
    t = torch.arange(n, device="cuda", dtype=torch.float64) / L.RATE
    x = torch.sin(2 * torch.pi * 1000 * t * (1 + t / 20))[None].repeat(2, 1) * torch.hann_window(n, device="cuda")
    x = x.float()
    y = Demucs._resample(Demucs._resample(x, 343_980), n)
    assert (x - y).abs().max() < 1e-5


def test_rear_and_heights_reach_their_targets():
    """Instruments only in the front half: the diffuse copy must fill the rear and heights."""
    engine, x = Engine(FakeModel()), music(60)
    run(engine, x)
    z = {k: db(v.value) for k, v in engine.mixer.zone_power.items()}
    want = engine.config["fill"]
    for zone in ("rear", "top"):
        reached = z[zone] - z["front"] >= want[zone + "_target_db"] - 1.5
        assert reached or engine.mixer.fill_db[zone] == want["max_level_db"]
