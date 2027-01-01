"""Python to C++: the same bytes, in the same order."""
import subprocess

import numpy as np
import pytest
import soundfile as sf

from atmos_helper import layout as L
from atmos_helper.player import EXE, FLUSH, encode, header

pytestmark = pytest.mark.skipif(not EXE.exists(), reason="build atmos-out first")


def decode(data):
    out = subprocess.run([str(EXE), "--decode"], input=data, capture_output=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return np.frombuffer(out.stdout, "<f4").reshape(-1, L.N_BED + L.MAX_OBJ).T


def test_every_channel_arrives_in_place():
    blocks = 40
    levels = np.arange(1, L.N_OUT + 1) / 100
    audio = np.repeat(levels[:, None], blocks * L.STEP, 1)
    got = decode(encode(audio, np.zeros((blocks, L.N_OBJ, 3)), 0, 0, 0))
    middle = got[:, 10 * L.STEP]
    np.testing.assert_allclose(middle[:L.N_OUT], levels, atol=1e-6)
    assert (middle[L.N_OUT:] == 0).all()


def test_audio_is_unchanged():
    x = 0.1 * np.random.default_rng(0).standard_normal((L.N_OUT, 60 * L.STEP)).astype(np.float32)
    got = decode(encode(x, np.zeros((60, L.N_OBJ, 3)), 0, 0, 0))
    np.testing.assert_array_equal(got[:L.N_OUT, 960:x.shape[1]], x[:, 960:])    # after the 20 ms fade-in


def test_old_generation_is_dropped():
    old, new = np.full((L.N_OUT, 20 * L.STEP), 0.1), np.full((L.N_OUT, 20 * L.STEP), 0.2)
    p = np.zeros((20, L.N_OBJ, 3))
    got = decode(header(FLUSH, 1) + encode(old, p, 0, 0, 0) + encode(new, p, 1, 0, 0))
    steady = got[0][got[0] > 0.1001]
    assert abs(np.count_nonzero(got[0]) - 20 * L.STEP) < 5 and len(steady) > 18 * L.STEP
    assert abs(got[0].max() - 0.2) < 1e-6


def test_damaged_data_is_refused():
    out = subprocess.run([str(EXE), "--decode"], input=b"x" * 400, capture_output=True, timeout=30)
    assert b"damaged" in out.stderr
