"""The live path with a fake AI model and a fake player that consumes sound in real time."""
import asyncio
import json
import re
import threading
import time
from pathlib import Path

import numpy as np
import pytest
import torch
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from atmos_helper import layout as L
from atmos_helper.drift import DriftControl, Resampler
from atmos_helper.engine import Engine
from atmos_helper.player import FLUSH, HOLD, Status
from atmos_helper.server import AUDIO, Server
from atmos_helper.session import VERSIONS
from test_engine import FakeModel

ID = "a" * 32
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"      # as in real use; the processor alone is too slow when busy


class FakePlayer:
    def __init__(self):
        self.log, self.alive, self.messages, self.generation = [], True, [], 0
        self.margins = []
        self.level, self.held, self.at = 0.0, False, time.monotonic()

    def _tick(self):
        now = time.monotonic()
        if not self.held:
            self.level = max(0.0, self.level - (now - self.at))
        self.at = now

    @property
    def status(self):
        self._tick()
        return Status(self.generation, self.level, 0, 0, self.level > 0, True)

    def play(self, audio, positions, generation):
        self._tick()
        self.margins.append(self.level)
        if generation == self.generation:
            self.level += audio.shape[1] / L.RATE
        self.log.append(("play", generation, audio))

    def command(self, command, generation):
        self._tick()
        self.log.append((command, generation, None))
        if command == FLUSH:
            self.generation, self.level, self.held = generation, 0.0, False
        else:
            self.held = command == HOLD

    def close(self):
        self.alive = False


@pytest.fixture
def server():
    players, ready, box = [], threading.Event(), {}

    def player():
        players.append(FakePlayer())
        return players[-1]

    def run():
        async def go():
            box["loop"], box["task"] = asyncio.get_running_loop(), asyncio.current_task()
            await Server(lambda: Engine(FakeModel(DEVICE)), player, ID, "secret").run(18765, ready)
        try:
            asyncio.run(go())
        except asyncio.CancelledError:
            pass
    t = threading.Thread(target=run)
    t.start()
    ready.wait(5)
    yield players
    if not box["loop"].is_closed():             # a test may have stopped the server itself
        box["loop"].call_soon_threadsafe(box["task"].cancel)
    t.join(5)


def client(origin=f"chrome-extension://{ID}"):
    return connect("ws://127.0.0.1:18765", origin=origin)


def packet(generation, n=2400, value=0.1, sequence=0):
    return AUDIO.pack(b"ATMC", generation, sequence, n, 0) + np.full((n, 2), value, "<f4").tobytes()


async def started(ws):
    await ws.send(json.dumps({"type": "hello", "token": "secret"}))
    await ws.send(json.dumps({"type": "start", "generation": 1}))
    while json.loads(await ws.recv())["type"] != "started":
        pass


def test_rejects_other_pages_and_wrong_tokens(server):
    async def go():
        for origin in ("https://evil.example", None):
            with pytest.raises(InvalidStatus):
                async with client(origin):
                    pass
        async with client() as ws:
            await ws.send(json.dumps({"type": "hello", "token": "guess"}))
            with pytest.raises(ConnectionClosed):
                await ws.recv()
    asyncio.run(go())
    assert not server


def test_pause_seek_and_stop(server):
    async def go():
        async with client() as ws:
            await started(ws)
            player = server[0]

            async def stream(generation, seconds, value=0.1):
                for i in range(round(seconds / 0.05)):
                    await ws.send(packet(generation, value=value, sequence=i))
                    await asyncio.sleep(0.05)
            await stream(1, 2.5)
            assert sum(e[0] == "play" for e in player.log) >= 4
            began = time.monotonic()
            await ws.send(json.dumps({"type": "pause"}))
            while not player.held:
                await asyncio.sleep(0.002)
            assert time.monotonic() - began < 0.1
            level = player.status.buffered
            await asyncio.sleep(0.3)
            assert player.status.buffered == level > 0         # nothing lost while paused
            await ws.send(json.dumps({"type": "resume"}))
            await ws.send(json.dumps({"type": "flush", "generation": 2}))
            await stream(1, 0.3, 0.5)                            # late audio from before the seek
            await stream(2, 2.5, 0.2)
            after = player.log[[e[:2] for e in player.log].index((FLUSH, 2)) + 1:]
            assert all(e[1] == 2 for e in after if e[0] == "play")
            assert max(np.abs(e[2]).max() for e in after if e[0] == "play") < 0.45
            await ws.send(json.dumps({"type": "stop"}))
            with pytest.raises(ConnectionClosed):
                while True:
                    await ws.recv()
        for _ in range(50):
            if not player.alive:
                return
            await asyncio.sleep(0.05)
        pytest.fail("the player was not closed")
    asyncio.run(go())


@pytest.mark.parametrize("chunk", [2400, 1000])
def test_buffer_stays_full_with_any_packet_size(server, chunk):
    async def go():
        async with client() as ws:
            await started(ws)
            began = time.monotonic()
            for i in range(round(11 * L.RATE / chunk)):
                await ws.send(packet(1, chunk, sequence=i))
                await asyncio.sleep(max(0, began + (i + 1) * chunk / L.RATE - time.monotonic()))
        later = server[0].margins[1:]
        assert len(later) >= 18 and min(later) > 0.08, later
    asyncio.run(go())


def test_every_version_can_be_chosen(server):
    """Steady input is at the same level everywhere, so a gap, a wrong channel or old sound would show."""
    async def go():
        async with client() as ws:
            await started(ws)
            player, n, began, seen = server[0], 0, time.monotonic(), {}

            async def choose(name, seconds):
                nonlocal n
                first = len(player.log)
                await ws.send(json.dumps({"type": "setMode", "value": name}))
                until = n + round(seconds / 0.05)
                while n < until:
                    await ws.send(packet(1, sequence=n))
                    n += 1
                    await asyncio.sleep(max(0, began + n * 0.05 - time.monotonic()))
                seen[name] = player.log[first:]
            for name, seconds in (("mix", 3), ("stereo", 1.6), ("upmix", 1.6), ("plus", 6.5), ("stereo", 1.6)):
                await choose(name, seconds)
                flushes = sum(e[0] == FLUSH for e in seen[name])
                if name == "plus":                              # nothing from before the change may follow it
                    marks = [e[:2] for e in seen[name]]
                    after = marks[[m[0] for m in marks].index(FLUSH):]
                    assert len({m[1] for m in after}) == 1 and after[0][1] not in {e[1] for e in seen["stereo"]}
                assert flushes == (name == "plus"), name        # only a new delay interrupts the sound
                last = [e[2] for e in seen[name] if e[0] == "play"][-1][:, -L.STEP:]
                used = np.abs(last).max(1) > 1e-4
                if name == "stereo":
                    assert used[:2].all() and not used[2:].any()
                elif name == "upmix":
                    assert used[L.FC] and not used[L.N_BED:].any()
                else:
                    assert used[L.N_BED:].any()
            assert min(player.margins[1:5]) > 0.08
    asyncio.run(go())


def test_plugin_can_check_and_stop_the_helper(server):
    async def ask(command, secret="secret"):
        async with client() as ws:
            await ws.send(json.dumps({"type": "hello", "token": secret, "command": command}))
            return json.loads(await ws.recv())

    async def go():
        with pytest.raises(ConnectionClosed):
            await ask("quit", "guess")
        assert (await ask("ping"))["busy"] is False
        async with client() as ws:
            await started(ws)
            assert (await ask("ping"))["busy"] is True          # asking does not disturb the sound
            for i in range(50):
                await ws.send(packet(1, sequence=i))
                await asyncio.sleep(0.02)
            while "scene" not in (m := json.loads(await ws.recv())) or not m["scene"]["parts"]:
                pass
            assert set(m["scene"]["parts"]) <= set(L.SLOTS) and len(m["scene"]["speakers"]) == L.N_BED
            await ask("quit")
            with pytest.raises(ConnectionClosed):
                while True:
                    await ws.recv()
        await asyncio.sleep(1)
        assert not server[0].alive
        with pytest.raises(OSError):
            await ask("ping")
    asyncio.run(go())


def test_helper_closes_when_unused():
    async def go():
        s = Server(None, None, ID, "secret")
        await asyncio.wait_for(s.run(18766, idle_minutes=0.01), 15)
    asyncio.run(go())


def test_plugin_and_helper_offer_the_same_versions():
    text = (Path(__file__).parents[2] / "extension/src/messages.ts").read_text(encoding="utf-8")
    assert re.findall(r'\{ id: "(\w+)"', text) == list(VERSIONS)


def test_player_failure_tells_the_plugin(server):
    async def go():
        async with client() as ws:
            await started(ws)
            server[0].messages, server[0].alive = ["Dolby Atmos is not active"], False
            kinds = []
            with pytest.raises(ConnectionClosed):
                while True:
                    kinds.append(json.loads(await ws.recv()))
            assert "not active" in [k for k in kinds if k["type"] == "error"][0]["message"]
    asyncio.run(go())


def test_bypass_is_seamless_and_complete():
    e, rng = Engine(FakeModel()), np.random.default_rng(3)
    for i in range(14):
        e.push(0.05 * rng.standard_normal((2, L.HOP)).astype(np.float32), bypass=6 <= i < 10)
        last = e.last
        fold = L.FOLD @ last["slots"] + last["front"] + last["ambience"]
        assert np.abs(fold - last["orig"]).max() < 1e-5
        if i == 9:
            assert np.abs(last["slots"]).max() < 1e-6
    assert np.abs(last["slots"]).max() > 1e-3


def test_resampler_quality_and_rate():
    n = L.RATE * 2
    t = np.arange(n) / L.RATE
    x = np.stack([np.sin(2 * np.pi * 1000 * t), np.sin(2 * np.pi * 15000 * t)]).astype(np.float32)
    for rate in (1.0, 1.0005, 0.999):
        r = Resampler()
        y = np.concatenate([r.push(c, rate) for c in np.array_split(x, 37, 1)], 1)
        assert abs(y.shape[1] - n * rate) < 40
        at = (np.arange(y.shape[1]) / rate - 16) / L.RATE      # the filter delays by half its length
        want = np.stack([np.sin(2 * np.pi * 1000 * at), np.sin(2 * np.pi * 15000 * at)])
        assert np.abs(y - want)[:, 100:].max() < 2e-3


@pytest.mark.parametrize("ppm", [-400, 0, 400])
def test_drift_control_holds_the_buffer_for_an_hour(ppm):
    control, level, rng, rate, seen = DriftControl(0.2), 0.2, np.random.default_rng(0), 1.0, []
    for _ in range(round(3600 * L.RATE / L.HOP)):
        rate = control.push(level + rng.normal(0, 0.01))
        seconds = L.HOP / L.RATE
        level += seconds * (1 + ppm * 1e-6) * rate - seconds
        seen.append(level)
    assert min(seen) > 0.12 and max(seen) < 0.28
    assert abs(np.mean(seen[-500:]) - 0.2) < 0.01
