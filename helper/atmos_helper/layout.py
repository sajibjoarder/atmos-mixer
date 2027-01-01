"""The one Python definition of the bed order, object slots and position convention.

Must match atmos-out/src/layout.h.
"""
import numpy as np

RATE = 48_000
STEP = 512          # samples per position update and per audio block
HOP = 48 * STEP     # 24,576 samples: one processing step, 0.512 s

BED = ("front_left", "front_right", "centre", "lfe", "side_left", "side_right", "rear_left", "rear_right",
       "top_front_left", "top_front_right", "top_rear_left", "top_rear_right")
FL, FR, FC, LFE, SL, SR, BL, BR, TFL, TFR, TBL, TBR = range(12)
HEIGHTS = (TFL, TFR, TBL, TBR)

MONO_PARTS = ("lead", "kick", "snare")
PAIR_PARTS = ("backing", "cymbals", "bass", "guitar", "piano", "plucks", "pads", "high")
PARTS = MONO_PARTS + PAIR_PARTS
SLOTS = MONO_PARTS + tuple(f"{p}_{s}" for p in PAIR_PARTS for s in "lr")
N_BED, N_OBJ = len(BED), len(SLOTS)
N_OUT = N_BED + N_OBJ
MAX_OBJ = 20

# Which slots feed the left and right channel when folded back to stereo.
FOLD = np.array([[1, 1] if s in MONO_PARTS else [1, 0] if s.endswith("_l") else [0, 1] for s in SLOTS], np.float32).T

# Only these parts have their low band removed, so only these may be raised above ear level.
RAISED_PARTS = ("backing", "cymbals", "high")
DISTANCE = 1.8


def slots_of(part):
    return [SLOTS.index(part)] if part in MONO_PARTS else [SLOTS.index(part + "_l"), SLOTS.index(part + "_r")]


def from_angles(azimuth, elevation, distance=DISTANCE):
    """Degrees to metres: +x right, +y up, -z front. Azimuth 0 front, positive right."""
    az, el = np.broadcast_arrays(np.radians(azimuth), np.radians(elevation))
    return np.stack([distance * np.cos(el) * np.sin(az), distance * np.sin(el), -distance * np.cos(el) * np.cos(az)], -1)
