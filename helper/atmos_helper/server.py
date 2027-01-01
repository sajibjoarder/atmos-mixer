"""WebSocket server for the Chrome plugin. Listens on this computer only."""
import asyncio
import hmac
import json
import logging
import secrets
import struct
import time
from http import HTTPStatus
from pathlib import Path

import numpy as np
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from .session import Session

log = logging.getLogger("atmos")
HOST, PORT = "127.0.0.1", 8765
TOKEN_FILE = Path(__file__).parents[1] / "token.txt"
EXTENSION_ID_FILE = Path(__file__).parents[2] / "extension/extension-id.txt"
AUDIO = struct.Struct("<4sIIIq")        # "ATMC", generation, sequence, frames, start sample; then stereo float32


def token():
    if not TOKEN_FILE.exists():
        TOKEN_FILE.write_text(secrets.token_hex(24), encoding="ascii")
    return TOKEN_FILE.read_text(encoding="ascii").strip()


class Server:
    def __init__(self, make_engine, make_player, extension_id, secret, build="dev"):
        self.build = build
        self.make_engine, self.make_player = make_engine, make_player
        self.origin, self.secret = f"chrome-extension://{extension_id}", secret
        self.active = None
        self.used = time.monotonic()

    def check_origin(self, connection, request):
        if request.headers.get("Origin") != self.origin:
            return connection.respond(HTTPStatus.FORBIDDEN, "Not allowed\n")

    async def handle(self, ws):
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 5))
            allowed = hello.get("type") == "hello" and hmac.compare_digest(str(hello.get("token")).encode(), self.secret.encode())
        except (ValueError, AttributeError, asyncio.TimeoutError, ConnectionClosed):
            allowed = False
        if not allowed:
            return await ws.close(4001, "wrong token")
        command = hello.get("command")
        if command in ("ping", "quit"):             # asked by the plugin without starting sound
            await ws.send(json.dumps({"type": "hello", "version": 2, "busy": self.active is not None, "build": self.build}))
            await ws.close()
            if command == "quit":
                log.info("Stopped from the plugin")
                self.stop.set()
            return
        if self.active:
            return await ws.close(4002, "already in use")
        self.active = ws
        session = reporter = None
        loop = asyncio.get_running_loop()
        try:
            await ws.send(json.dumps({"type": "hello", "version": 2}))

            async def fail(message):
                try:
                    await ws.send(json.dumps({"type": "error", "message": message}))
                    await ws.close(4003, "session failed")
                except ConnectionClosed:
                    pass

            async def report():
                while True:
                    await asyncio.sleep(0.5)
                    await ws.send(json.dumps(session.status()))

            async for message in ws:
                if isinstance(message, bytes):
                    if session is None or len(message) < AUDIO.size:
                        continue
                    magic, generation, _, frames, _ = AUDIO.unpack_from(message)
                    if magic != b"ATMC" or len(message) != AUDIO.size + frames * 8 or frames > 48_000:
                        await fail("Damaged audio from the plugin.")
                        break
                    samples = np.frombuffer(message, "<f4", offset=AUDIO.size).reshape(-1, 2).T.copy()
                    session.audio(generation, np.nan_to_num(samples, posinf=0, neginf=0).clip(-4, 4))
                    continue
                m = json.loads(message)
                kind = m.get("type")
                if kind == "start" and session is None:
                    def create():
                        return Session(self.make_engine(), self.make_player(),
                                       lambda text: asyncio.run_coroutine_threadsafe(fail(text), loop))
                    try:
                        session = await asyncio.to_thread(create)
                    except Exception as e:
                        log.exception("Could not start")
                        await fail(str(e))
                        break
                    for _ in range(100):                            # wait until the Atmos device is open
                        if session.player.status.device_open or not session.player.alive:
                            break
                        await asyncio.sleep(0.05)
                    if not session.player.status.device_open:
                        await fail(" ".join(session.player.messages[-6:]) or "The Atmos output did not open.")
                        break
                    session.begin(int(m.get("generation", 0)))
                    await ws.send(json.dumps({"type": "started"}))
                    reporter = asyncio.create_task(report())
                elif session is None:
                    continue
                elif kind == "stop":
                    break
                elif kind in ("pause", "resume"):
                    session.hold(kind == "pause")
                elif kind == "flush":
                    session.flush(int(m["generation"]))
                elif kind == "track":
                    log.info("Now playing: %s - %s", m.get("artist", "?"), m.get("title", "?"))
                elif kind == "setMode":
                    session.set_version(m["value"])
                elif kind == "setIntensity":
                    session.set_intensity(float(m["value"]))
        except ConnectionClosed:
            pass
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            log.warning("Bad message from the plugin: %s", e)
        finally:
            if reporter:
                reporter.cancel()
            if session:
                await asyncio.to_thread(session.close)
            self.active = None
            self.used = time.monotonic()
            log.info("Session ended")

    async def run(self, port=PORT, ready=None, idle_minutes=None):
        self.stop = asyncio.Event()
        async with serve(self.handle, HOST, port, process_request=self.check_origin, max_size=1 << 20, compression=None) as s:
            log.info("Ready on ws://%s:%d. %s", HOST, port,
                     "Stop it from the plugin." if idle_minutes else "Keep this window open; Ctrl+C stops it.")
            if ready:
                ready.set()
            self.used = time.monotonic()
            while not self.stop.is_set():
                try:
                    await asyncio.wait_for(self.stop.wait(), 5)
                except asyncio.TimeoutError:
                    if idle_minutes and not self.active and time.monotonic() - self.used > idle_minutes * 60:
                        log.info("Not used for %d minutes, closing", idle_minutes)
                        return
