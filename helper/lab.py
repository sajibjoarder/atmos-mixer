"""Sound lab: one song in; Atmos mix, simulated live mix, stereo and simple upmix out, at matched loudness.

  python lab.py ../test-songs/song.flac [--start 60] [--seconds 60]
"""
import argparse
import json
import time
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr
import torch

from atmos_helper.engine import LIVE_LOOKAHEAD, OFFLINE_LOOKAHEAD, Engine
from atmos_helper.layout import BED, FOLD, HOP, N_BED, N_OUT, RATE, SLOTS, STEP
from atmos_helper.mixer import load_config
from atmos_helper.safety import BED_WEIGHT, KMeter, Limiter, db, surround_weight
from atmos_helper.separation import Demucs
from atmos_helper.upmix import Upmix


def load(path, start=0.0, seconds=None):
    info = sf.info(path)
    frames = -1 if seconds is None else int(seconds * info.samplerate)
    x, rate = sf.read(path, start=int(start * info.samplerate), frames=frames, dtype="float32", always_2d=True)
    x = x[:, :2] if x.shape[1] >= 2 else np.repeat(x, 2, 1)
    return (soxr.resample(x, rate, RATE) if rate != RATE else x).T.astype(np.float32).copy()


def lufs(x, weight):
    """Gated loudness (BS.1770): 400 ms blocks, 75% overlap."""
    hop = RATE // 10
    meter, power = KMeter(len(x)), []
    for i in range(0, x.shape[1] - hop + 1, hop):
        power.append(meter.push(x[:, i:i + hop]))
    p = np.array(power)
    if len(p) < 4:
        return -70.0
    blocks = ((p[:-3] + p[1:-2] + p[2:-1] + p[3:]) / 4) @ weight
    kept = blocks[db(blocks) - 0.691 > -70]
    if not len(kept):
        return -70.0
    kept = kept[db(kept) > db(kept.mean()) - 10]
    return float(db(kept.mean()) - 0.691)


def render(model, x, lookahead, config):
    engine = Engine(model, lookahead, config)
    n = x.shape[1]
    hops = -(-(n + engine.delay) // HOP)
    padded = np.zeros((2, hops * HOP), np.float32)
    padded[:, :n] = x
    audio = np.empty((N_OUT, hops * HOP), np.float32)
    positions, errors, times, agreements = [], [], [], []
    for h in range(hops):
        t = time.perf_counter()
        cut = slice(h * HOP, (h + 1) * HOP)
        audio[:, cut], pos, _ = engine.push(padded[:, cut])
        times.append((time.perf_counter() - t) * 1000)
        positions.append(pos)
        last = engine.last
        fold = FOLD @ last["slots"] + last["front"] + last["ambience"]
        errors.append((np.square(fold - last["orig"]).sum(), np.square(last["orig"]).sum()))
        agreements.append(last["agreement"])
    skip = engine.delay
    step = skip // STEP
    audio, positions = audio[:, skip:skip + n], np.concatenate(positions)[step:step + -(-n // STEP)]
    e, o = np.array(errors).sum(0)
    t = np.array(times[2:])
    facts = {
        "delay_seconds": round((engine.delay + HOP) / RATE, 2),
        "fold_back_error_db": round(float(db(e) - db(o)), 1),
        "ms_per_hop": {"mean": round(t.mean(), 1), "p95": round(np.percentile(t, 95), 1), "max": round(t.max(), 1),
                       "percent_of_hop_mean": round(t.mean() / (HOP / RATE * 10), 1)},
        "agreement": dict(zip(model.sources, np.mean(agreements, 0).round(3).tolist())),
        "layout_changes": engine.mixer.changes,
        "parts_active_at_end": [p for p, on in engine.mixer.activity.on.items() if on],
    }
    return audio, positions, facts


def simple_upmix(x):
    """The comparison to beat: the same stereo sound copied to more speakers."""
    return Upmix().push(x).astype(np.float32)


def save(path, audio, positions=None):
    sf.write(path, audio.T, RATE, subtype="PCM_24", format="WAVEX")
    if positions is not None:
        np.savetxt(path.with_suffix(".positions.txt"), positions.reshape(len(positions), -1), fmt="%.3f")


def channel_table(audio, names):
    rows = []
    for name, c in zip(names, audio):
        blocks = np.square(c[:len(c) // 4800 * 4800].reshape(-1, 4800)).mean(1)
        rows.append({"name": name, "active_percent": round(float((db(blocks) > -60).mean() * 100)),
                     "rms_db": round(float(db(np.square(c).mean())), 1), "peak_db": round(float(20 * np.log10(np.abs(c).max() + 1e-9)), 1)})
    return rows


def directions(audio, mean):
    """Loudness arriving from each direction, relative to the front."""
    power = np.array([m.sum() for m in np.square(audio.astype(np.float64))])
    power[3] = 0
    el = np.degrees(np.arctan2(mean[:, 1], np.hypot(mean[:, 0], mean[:, 2])))
    az = np.abs(np.degrees(np.arctan2(mean[:, 0], -mean[:, 2])))
    zone = ["front"] * 4 + ["side"] * 2 + ["rear"] * 2 + ["top"] * 4
    zone += ["top" if e > 20 else "front" if a < 50 else "side" if a < 105 else "rear" for a, e in zip(az, el)]
    total = {z: sum(p for p, q in zip(power, zone) if q == z) for z in ("front", "side", "rear", "top")}
    return {z: round(float(db(p / total["front"])), 1) for z, p in total.items()}


def process(path, out_dir, start=0.0, seconds=None, model=None):
    config, model = load_config(), model or Demucs()
    x = load(path, start, seconds)
    out = Path(out_dir) / Path(path).stem
    out.mkdir(parents=True, exist_ok=True)
    flat = np.concatenate([BED_WEIGHT, np.ones(len(SLOTS))])
    reference = lufs(x, np.ones(2))
    report = {"song": Path(path).name, "original_lufs": round(reference, 2), "versions": {}}
    rendered = {}
    for name, lookahead in (("atmos", OFFLINE_LOOKAHEAD), ("live", LIVE_LOOKAHEAD)):
        audio, positions, facts = render(model, x, lookahead, config)
        mean = positions.mean(0)
        flat[N_BED:] = surround_weight(np.degrees(np.arctan2(mean[:, 0], -mean[:, 2])),
                                       np.degrees(np.arctan2(mean[:, 1], np.hypot(mean[:, 0], mean[:, 2]))))
        facts["lufs"] = round(lufs(audio, flat), 2)
        facts["directions_db"] = directions(audio, mean)
        facts["channels"] = channel_table(audio, BED + SLOTS)
        report["versions"][name] = facts
        rendered[name] = audio, positions
    up = simple_upmix(x)
    gain = 10 ** ((reference - lufs(up, BED_WEIGHT)) / 20)
    for name, audio in (("stereo", np.concatenate([x, np.zeros((N_BED - 2, x.shape[1]), np.float32)])), ("upmix", up * gain)):
        lim = Limiter(N_BED, config["safety"]["ceiling_dbtp"])
        audio = lim.push(np.pad(audio, ((0, 0), (0, STEP))))[:, STEP:]
        report["versions"][name] = {"lufs": round(lufs(audio, BED_WEIGHT), 2), "channels": channel_table(audio, BED)}
        rendered[name] = audio, None
    quietest = min(v["lufs"] for v in report["versions"].values())
    for name, (audio, positions) in rendered.items():       # the limiter lowers loud songs by different amounts
        v = report["versions"][name]
        cut = quietest - v["lufs"]
        v["lufs"] = quietest
        v["matching_cut_db"] = round(cut, 2)
        save(out / f"{name}.wav", audio * 10 ** (cut / 20), positions)
    (out / "report.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    return report


def show(report):
    print(f"\n{report['song']}: original {report['original_lufs']} LUFS")
    for name, v in report["versions"].items():
        extra = ""
        if "ms_per_hop" in v:
            m = v["ms_per_hop"]
            extra = (f" | delay {v['delay_seconds']} s | fold-back error {v['fold_back_error_db']} dB | {m['mean']} ms per hop"
                     f" ({m['percent_of_hop_mean']}%), p95 {m['p95']}, max {m['max']} | {v['layout_changes']} layout changes")
        print(f"  {name:7} {v['lufs']} LUFS{extra}")
    v = report["versions"]["live"]
    print("  level by direction, relative to the front:", v["directions_db"])
    print("  agreement:", v["agreement"], "\n  active:", ", ".join(v["parts_active_at_end"]))
    print("  live channels (RMS dB / peak dB / active %):")
    for i, c in enumerate(v["channels"]):
        print(f"    {c['name']:16}{c['rms_db']:7} {c['peak_db']:7} {c['active_percent']:4}", end="\n" if i % 2 else "")
    print()


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("songs", nargs="+")
    a.add_argument("--start", type=float, default=0)
    a.add_argument("--seconds", type=float)
    a.add_argument("--out", default=str(Path(__file__).parents[1] / "output"))
    args = a.parse_args()
    shared = Demucs()
    for song in args.songs:
        show(process(song, args.out, args.start, args.seconds, shared))
