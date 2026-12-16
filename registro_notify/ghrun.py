"""One GitHub Actions run: listen to Telegram for ~4.5 minutes, check Registro, save the encrypted DB.

  python -m registro_notify ghrun            normal run
  python -m registro_notify seed <db file>   upload an existing database (encrypted) as the starting data
"""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

from cryptography.fernet import Fernet

from . import config
from .bot import MENU, Bot
from .daemon import tick
from .persist import Persist
from .store import Store
from .telegram import Telegram

log = logging.getLogger("ghrun")
RUN_SECONDS = int(os.environ.get("RUN_SECONDS", "270"))


def _fernet() -> Fernet:
    return Fernet(config.SECRET_KEY.encode())


def dump(store: Store) -> bytes:
    with tempfile.TemporaryDirectory() as d:
        dst = sqlite3.connect(str(Path(d) / "x.db"))
        store.db.backup(dst)
        dst.close()
        return (Path(d) / "x.db").read_bytes()


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)              # its INFO lines contain the bot token
    deadline = time.time() + RUN_SECONDS
    p = Persist()
    blob = p.pull()
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if blob:
        config.DB_PATH.write_bytes(_fernet().decrypt(blob))
    store, tg = Store(), Telegram()
    bot = Bot(store, tg)
    offset, last_hash, last_tick = int(store.get_kv("offset", "0")), "", 0.0
    if not blob:
        log.info("no saved data yet; starting fresh")

    def persist() -> None:
        nonlocal last_hash
        raw = dump(store)
        h = hashlib.sha256(raw).hexdigest()
        if h != last_hash:
            p.save(_fernet().encrypt(raw))
            last_hash = h

    try:
        tg.set_commands(MENU)
    except Exception as e:
        log.warning("set_commands: %s", type(e).__name__)
    while time.time() < deadline:
        did = False
        if time.time() - last_tick >= 60:
            tick(store, tg)
            last_tick, did = time.time(), True
        timeout = int(min(25, max(1, deadline - time.time() - 3)))
        try:
            ups = tg.updates(offset, timeout)
        except Exception as e:
            log.warning("poll error: %s", type(e).__name__)
            time.sleep(3)
            ups = []
        for u in ups:
            offset = u["update_id"] + 1
            try:
                bot.handle(u)
            except Exception:
                log.exception("handler error")
        if ups:
            store.set_kv("offset", str(offset))
            did = True
        if did:
            persist()
    persist()


def seed(path: str) -> None:
    p = Persist()
    p.pull()
    p.save(_fernet().encrypt(Path(path).read_bytes()))
    print("uploaded (encrypted)")


if __name__ == "__main__":
    pass
