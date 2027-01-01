"""Starts atmos-out and talks to it. Byte layout: atmos-out/src/protocol.h."""
import struct
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .layout import N_BED, RATE, STEP

EXE = Path(__file__).parents[2] / "atmos-out/build/atmos-out.exe"
HEADER = struct.Struct("<4sIIIqIIII")
REPORT = struct.Struct("<4sIIIQII")
AUDIO, FLUSH, HOLD, RESUME = range(4)
assert HEADER.size == 40 and REPORT.size == 32


def header(command, generation, sequence=0, start=0, frames=0, objects=0):
    return HEADER.pack(b"ATMX", command, generation, sequence, start, frames, objects, (1 << objects) - 1, 0)


def encode(audio, positions, generation, sequence, start):
    """(12 + N, k * STEP) audio and (k, N, 3) positions to k blocks of bytes."""
    objects, out = audio.shape[0] - N_BED, []
    frames = audio.T.astype("<f4")
    for i in range(audio.shape[1] // STEP):
        out.append(header(AUDIO, generation, sequence + i, start + i * STEP, STEP, objects))
        out.append(positions[i].astype("<f4").tobytes())
        out.append(frames[i * STEP:(i + 1) * STEP].tobytes())
    return b"".join(out)


@dataclass
class Status:
    generation: int = 0
    buffered: float = 0.0       # seconds waiting in atmos-out
    underruns: int = 0
    played: int = 0
    sounding: bool = False
    device_open: bool = False


class Player:
    def __init__(self, exe=EXE):
        if not Path(exe).exists():
            raise FileNotFoundError(f"{exe} is missing. Build it with atmos-out/build.ps1")
        self.process = subprocess.Popen([str(exe), "--pipe"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, bufsize=0, creationflags=subprocess.CREATE_NO_WINDOW)
        self.status, self.messages = Status(), []
        self.lock = threading.Lock()
        self.sequence = self.start = 0
        threading.Thread(target=self._reports, daemon=True).start()
        threading.Thread(target=self._messages, daemon=True).start()

    def _reports(self):
        pending = b""
        while data := self.process.stdout.read(4096):
            pending += data
            while len(pending) >= REPORT.size:
                magic, generation, frames, underruns, played, flags, _ = REPORT.unpack(pending[:REPORT.size])
                pending = pending[REPORT.size:]
                if magic != b"ATMR":
                    raise RuntimeError("atmos-out sent damaged data")
                self.status = Status(generation, frames / RATE, underruns, played, bool(flags & 1), bool(flags & 2))

    def _messages(self):
        for line in self.process.stderr:
            self.messages = self.messages[-20:] + [line.decode("utf-8", "replace").rstrip()]

    @property
    def alive(self):
        return self.process.poll() is None

    def _send(self, data):
        with self.lock:
            view = memoryview(data)
            while view:
                view = view[self.process.stdin.write(view):]

    def play(self, audio, positions, generation):
        self._send(encode(audio, positions, generation, self.sequence, self.start))
        self.sequence += audio.shape[1] // STEP
        self.start += audio.shape[1]

    def command(self, command, generation):
        self._send(header(command, generation))

    def close(self):
        try:
            self.process.stdin.close()
            self.process.wait(4)
        except (OSError, subprocess.TimeoutExpired):
            self.process.kill()
