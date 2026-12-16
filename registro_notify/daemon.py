"""Long-running process: Telegram polling thread + 30-minute Registro checks + morning digest."""
from __future__ import annotations

import logging
import random
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import checkin as ci, config
from .bot import Bot
from .checker import check_user, send_digest, today
from .store import Store
from .telegram import Telegram

log = logging.getLogger("daemon")


def poll_loop(bot: Bot, tg: Telegram) -> None:
    offset = 0
    while True:
        try:
            for u in tg.updates(offset):
                offset = u["update_id"] + 1
                bot.handle(u)
        except Exception as e:
            log.warning("poll error: %s", e)
            time.sleep(5)


def tick(store: Store, tg: Telegram) -> None:
    now = time.time()
    interval = config.CHECK_INTERVAL_MIN * 60
    local = datetime.now(ZoneInfo(config.TIMEZONE))
    for row in store.active_users():
        try:
            if now - row["last_checked"] >= interval:
                check_user(store, tg, row)
                time.sleep(random.uniform(1, 3))      # be gentle with Registro
                row = store.get_user(row["chat_id"])
            due_digest = (config.DIGEST_HOUR, config.DIGEST_MINUTE) <= (local.hour, local.minute) and local.hour < 12
            if due_digest and row["last_digest"] != today().isoformat():
                snap = store.snapshot(row) or []
                if any(x.date == today().isoformat() for x in snap):      # nothing on the calendar -> stay quiet
                    send_digest(store, tg, row)
                else:
                    store.mark_digest(row["chat_id"], today().isoformat())
            if ci.due(store.snapshot(row), row["last_checkin"], local):
                Bot(store, tg).send_checkin(row["chat_id"], local.date())
        except Exception:
            log.exception("tick error for user %s", row["chat_id"])


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)   # its INFO lines contain the bot token
    store, tg = Store(), Telegram()
    try:
        from .bot import MENU
        tg.set_commands(MENU)                       # the / menu shows only /leave and /condonation
    except Exception as e:
        log.warning('could not set command menu: %s', e)
    threading.Thread(target=poll_loop, args=(Bot(store, tg), tg), daemon=True).start()
    log.info("started; checking every %d min", config.CHECK_INTERVAL_MIN)
    while True:
        tick(store, tg)
        time.sleep(60)
