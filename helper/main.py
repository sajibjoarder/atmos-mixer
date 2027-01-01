"""The helper. Start this, then switch the Chrome plugin to Atmos."""
import argparse
import asyncio
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

import numpy as np

from atmos_helper.engine import Engine
from atmos_helper.layout import HOP
from atmos_helper.mixer import load_config
from atmos_helper.player import Player
from atmos_helper.separation import Demucs
from atmos_helper.server import EXTENSION_ID_FILE, Server, token
from native_host import build


IDLE_MINUTES = 30


def main():
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--background", action="store_true",
                   help=f"write to helper.log instead of a window, and close after {IDLE_MINUTES} minutes without use")
    a.add_argument("--prepare", action="store_true", help="download the AI model, test it on the GPU and stop")
    args = a.parse_args()
    background = args.background
    if background:
        file = RotatingFileHandler(Path(__file__).with_name("helper.log"), maxBytes=500_000, backupCount=1, encoding="utf-8")
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[file])
    else:
        logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    log = logging.getLogger("atmos")
    try:
        serve(log, IDLE_MINUTES if background else None, args.prepare)
    except KeyboardInterrupt:
        pass
    except Exception as e:
        log.error("%s", str(e).splitlines()[0] if str(e) else type(e).__name__)
        log.info("Details", exc_info=True)
        raise SystemExit(1)


def serve(log, idle_minutes, prepare=False):
    log.info("Loading the AI model...")
    model = Demucs()
    warm = Engine(model)
    for _ in range(6):
        warm.push(0.01 * np.random.default_rng(0).standard_normal((2, HOP)).astype(np.float32))
    if prepare:
        return
    server = Server(lambda: Engine(model, config=load_config()), Player, EXTENSION_ID_FILE.read_text().strip(), token(), build())
    asyncio.run(server.run(idle_minutes=idle_minutes))


if __name__ == "__main__":
    main()
