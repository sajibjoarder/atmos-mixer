"""One live session: audio from the plugin in, Atmos sound out. Runs the AI on its own thread."""
import collections
import logging
import threading
import time

import numpy as np

from .drift import DriftControl, Resampler
from .engine import LIVE_LOOKAHEAD, OFFLINE_LOOKAHEAD
from .layout import HOP, N_BED, N_OUT, RATE, SLOTS, STEP
from .player import FLUSH, HOLD, RESUME

log = logging.getLogger("atmos")
MARGIN = 33 * STEP / RATE       # 0.35 s kept ready in atmos-out
BUSY_LIMIT = 0.60               # share of each hop the AI may use
# Simple surround and stereo keep the current look-ahead (None), so changing to them is instant.
VERSIONS = {"mix": LIVE_LOOKAHEAD, "plus": OFFLINE_LOOKAHEAD, "upmix": None, "stereo": None}


class Session:
    def __init__(self, engine, player, on_error=lambda message: None):
        self.engine, self.player, self.on_error = engine, player, on_error
        self.wake = threading.Condition()
        self.input = collections.deque()
        self.waiting = 0                    # input samples not yet taken
        self.delays = collections.deque(maxlen=5)
        self.generation = 0
        self.held = False
        self.version = "mix"
        self.lookahead = engine.lookahead
        self.epoch = 0                      # goes up whenever all older sound must be dropped. Marks sound sent to the player
        self.running = True
        self.times = collections.deque(maxlen=60)
        self.bypass_until = 0.0
        self.scene = {"speakers": [], "parts": {}}      # what plays where, for the map in the plugin
        self.rate = 1.0
        self.drift = DriftControl(MARGIN)
        self.began = time.monotonic()
        self.thread = threading.Thread(target=self._run, name="engine", daemon=True)
        self.thread.start()

    # Called from the network thread.
    def audio(self, generation, samples):
        """samples: (2, n) float32"""
        with self.wake:
            if self.held or generation != self.generation:
                return
            self.input.append(samples)
            self.waiting += samples.shape[1]
            self.wake.notify()

    def begin(self, generation):
        with self.wake:
            self.generation = self.epoch = generation
            self.player.command(FLUSH, self.epoch)

    def flush(self, generation=None):
        with self.wake:
            self.generation = self.generation + 1 if generation is None else generation
            self.epoch += 1
            self.input.clear()
            self.waiting = 0
            self.delays.clear()
            self.player.command(FLUSH, self.epoch)     # silent within 20 ms
            if self.held:
                self.player.command(HOLD, self.epoch)
            self.wake.notify()

    def hold(self, on):
        with self.wake:
            if on != self.held:
                self.held = on
                self.player.command(HOLD if on else RESUME, self.epoch)

    def set_version(self, name):
        lookahead = VERSIONS[name]
        with self.wake:
            self.version = name
            if lookahead in (None, self.lookahead):
                return
            self.lookahead = lookahead
            self.flush(self.generation)     # the delay changes, so start again

    def set_intensity(self, value):
        self.engine.config["mix"]["intensity"] = float(np.clip(value, 0, 100))

    def close(self):
        s = self.status()
        log.info("Played for %.1f minutes: %d dropouts, delay %.2f s, GPU time %.0f%%, clock correction %d ppm",
                 (time.monotonic() - self.began) / 60, s["underruns"], s["delay"], s["load"], s["drift_ppm"])
        with self.wake:
            self.running = False
            self.wake.notify()
        self.thread.join(5)
        self.player.close()

    def status(self):
        times = np.array(self.times or [0.0])
        last = self.player.status
        with self.wake:
            delay = float(np.median(self.delays)) if self.delays else (self.engine.delay + HOP) / RATE + MARGIN
        return {"type": "status", "delay": round(delay, 3), "load": round(float(times.mean()) / (HOP / RATE) * 100, 1),
                "load_p95": round(float(np.percentile(times, 95)) / (HOP / RATE) * 100, 1), "buffered": round(last.buffered, 3),
                "underruns": last.underruns, "sounding": last.sounding, "held": self.held, "generation": self.generation,
                "version": self.version, "intensity": self.engine.config["mix"]["intensity"],
                "scene": self.scene, "fallback": time.monotonic() < self.bypass_until, "drift_ppm": round((self.rate - 1) * 1e6)}

    @staticmethod
    def _describe(audio, places):
        """Level in dB of each bed speaker; x, y, z and level of each part that can be heard."""
        level = 10 * np.log10(np.mean(audio ** 2, -1) + 1e-9)
        return {"speakers": [round(float(v)) for v in level[:N_BED]],
                "parts": {s: [*(round(float(v), 2) for v in p), round(float(v))]
                          for s, p, v in zip(SLOTS, places, level[N_BED:]) if v > -60}}

    # The engine thread.
    def _take(self, missing):
        """Waits for the input that completes the next hop, and takes no more than that.

        missing(epoch) gives the number of samples needed. Returns (epoch, look-ahead, samples), or None when closing.
        """
        with self.wake:
            while self.running and self.waiting < missing(self.epoch):
                self.wake.wait(0.5)
                if not self.player.alive:
                    raise RuntimeError(" ".join(self.player.messages[-5:]) or "The Atmos player stopped.")
            if not self.running:
                return None
            need = missing(self.epoch)
            got, size = [], 0
            while size < need:
                x = self.input.popleft()
                if size + x.shape[1] > need:
                    self.input.appendleft(x[:, need - size:])
                    x = x[:, :need - size]
                got.append(x)
                size += x.shape[1]
            self.waiting -= size
            return self.epoch, self.lookahead, np.concatenate(got, 1)

    def _run(self):
        try:
            self._loop()
        except Exception as e:
            log.exception("The session stopped")
            self.on_error(str(e))

    def _loop(self):
        current, ready, playing, first = None, None, self.version, True
        resampler = Resampler()
        ramp = np.arange(1, HOP + 1, dtype=np.float32) / HOP
        away = False

        def missing(epoch):
            have = ready.shape[1] if epoch == current else 0
            return int(np.ceil((HOP - have) / self.rate)) + (2 if have else 20)     # a little for the resampler

        while (taken := self._take(missing)) is not None:
            epoch, lookahead, samples = taken
            if epoch != current:                    # start, seek, new song or new delay
                current = epoch
                self.engine.reset(lookahead)
                playing = self.version
                resampler.reset()
                self.drift.reset()
                ready = np.zeros((2, 0), np.float32)
                first = True
            ready = np.concatenate([ready, resampler.push(samples, self.rate)], 1)
            while ready.shape[1] >= HOP and self.epoch == epoch:
                hop, ready = ready[:, :HOP].copy(), ready[:, HOP:]
                began = time.perf_counter()
                behind = self.waiting > 1.5 * HOP
                bypass = time.monotonic() < self.bypass_until
                try:
                    audio, positions, others = self.engine.push(hop, bypass)
                except RuntimeError as e:           # for example out of GPU memory
                    log.warning("AI step failed, playing stereo for 10 s: %s", e)
                    self.bypass_until = time.monotonic() + 10
                    self.engine.reset()
                    audio, positions, others = self.engine.push(hop, True)
                spent = time.perf_counter() - began
                if not bypass:
                    self.times.append(spent)
                    slow = len(self.times) >= 8 and np.mean(list(self.times)[-8:]) > BUSY_LIMIT * HOP / RATE
                    if slow or behind:
                        log.warning("The GPU is behind, playing stereo for 10 s")
                        self.bypass_until = time.monotonic() + 10
                        self.times.clear()
                target = self.version
                if (playing, target) not in (("mix", "mix"), ("plus", "plus")):
                    versions = {"mix": audio, "plus": audio, **others}
                    old, new = versions[playing], versions[target]
                    audio = np.zeros((N_OUT, HOP), np.float32)
                    if old is new:
                        audio[:len(new)] = new
                    else:                           # crossfade at equal loudness and delay
                        audio[:len(old)] += old * np.sqrt(1 - ramp)
                        audio[:len(new)] += new * np.sqrt(ramp)
                    playing = target
                self.scene = self._describe(audio, positions[-1])
                status = self.player.status
                if not status.device_open:
                    away = True
                    continue                        # do not pile up old sound while the device is away
                if away:
                    away = False
                    self.flush()
                    break
                level = 0.0 if first or status.generation != epoch else status.buffered
                refill = not self.held and level < 0.03     # at the start, or after running dry
                if refill:
                    steps = round((MARGIN - level) * RATE / STEP)
                    audio = np.concatenate([np.zeros((N_OUT, steps * STEP), np.float32), audio], 1)
                    positions = np.concatenate([np.repeat(positions[:1], steps, 0), positions])
                    self.drift.reset()
                elif not self.held:
                    self.rate = self.drift.push(level)
                first = False
                with self.wake:
                    fresh = self.epoch == epoch
                    if fresh:               # always at the same point of a step, so the value does not jump
                        behind_now = self.waiting + ready.shape[1] + self.engine.delay + audio.shape[1]
                        self.delays.append(behind_now / RATE + level)
                if fresh:
                    self.player.play(audio, positions, epoch)
