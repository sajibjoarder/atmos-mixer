"""Blind test: rate unnamed versions of each song, then see which ones you preferred.

  python blind_test.py            uses every song in ../test-songs (60 s from each)
  python blind_test.py --results  shows the scores so far
"""
import argparse
import json
import random
import subprocess
from pathlib import Path

ROOT = Path(__file__).parents[1]
EXE, OUT = ROOT / "atmos-out/build/atmos-out.exe", ROOT / "output"
RESULTS = OUT / "blind_results.json"
VERSIONS = {"live": "3D mix", "atmos": "3D mix Plus", "upmix": "Simple surround", "stereo": "Original stereo"}     # file: name
TYPES = {".wav", ".flac", ".mp3", ".ogg", ".opus", ".aif", ".aiff"}


def load_results():
    return json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}


def show():
    results = load_results()
    if not results:
        return print("No results yet.")
    print(f"\nAverage score from {len(results)} song(s), 1 to 5:")
    for v in VERSIONS:
        scores = [r[v] for r in results.values()]
        print(f"  {VERSIONS[v]:16} {sum(scores) / len(scores):.2f}   scores: {' '.join(map(str, scores))}")
    for ours in ("atmos", "live"):
        wins = sum(r[ours] > max(r["stereo"], r["upmix"]) for r in results.values())
        print(f"  {VERSIONS[ours]} beat both stereo and upmix on {wins} of {len(results)} songs")


def listen(song, folder):
    order = random.sample(list(VERSIONS), len(VERSIONS))
    scores = {}
    print(f"\n=== {song} ===\nType 1 to 4 to play a version (Ctrl+C stops it), or 'rate' when ready.")
    while True:
        choice = input("> ").strip().lower()
        if choice in ("1", "2", "3", "4"):
            player = subprocess.Popen([str(EXE), "--wav", str(folder / f"{order[int(choice) - 1]}.wav")],
                                      stderr=subprocess.DEVNULL)      # hide names and channel counts
            try:
                player.wait()
            except KeyboardInterrupt:
                player.wait()
        elif choice == "rate":
            for i, version in enumerate(order, 1):
                while (s := input(f"  Score for version {i} (1 bad, 5 great): ").strip()) not in ("1", "2", "3", "4", "5"):
                    pass
                scores[version] = int(s)
            print("  They were: " + ", ".join(f"{i} = {VERSIONS[v]}" for i, v in enumerate(order, 1)))
            return scores


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--results", action="store_true")
    a.add_argument("--start", type=float, default=45)
    a.add_argument("--seconds", type=float, default=60)
    args = a.parse_args()
    if args.results:
        return show()
    songs = sorted(p for p in (ROOT / "test-songs").glob("*") if p.suffix.lower() in TYPES)
    if not songs:
        return print("Put some songs you own in the test-songs folder first.")
    missing = [s for s in songs if not all((OUT / s.stem / f"{v}.wav").exists() for v in VERSIONS)]
    if missing:
        import soundfile as sf

        from atmos_helper.separation import Demucs
        from lab import process
        model = Demucs()
        for s in missing:
            print("Preparing", s.name, flush=True)
            start = args.start if sf.info(s).duration > args.start + 20 else 0
            process(s, OUT, start, args.seconds, model)
    results = load_results()
    random.shuffle(songs)
    for s in songs:
        if s.name not in results:
            results[s.name] = listen(s.stem, OUT / s.stem)
            RESULTS.write_text(json.dumps(results, indent=1), encoding="utf-8")
    show()


if __name__ == "__main__":
    main()
