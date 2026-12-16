"""Settings, loaded from environment variables or a local .env file."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

BASE_URL = os.environ.get("REGISTRO_BASE_URL", "https://registro-tapmi-manipal.edtex.in")
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
# Secret key used to encrypt stored Registro passwords (generate with `python -m registro_notify keygen`)
SECRET_KEY = os.environ.get("SECRET_KEY", "")
# Users must send `/register <INVITE_CODE>` to sign up. Leave empty to allow anyone (not recommended).
INVITE_CODE = os.environ.get("INVITE_CODE", "")
# Telegram chat ids allowed to run admin commands (comma separated)
ADMIN_CHAT_IDS = {int(x) for x in os.environ.get("ADMIN_CHAT_IDS", "").split(",") if x.strip()}
TIMEZONE = os.environ.get("TIMEZONE", "Asia/Kolkata")
CHECK_INTERVAL_MIN = int(os.environ.get("CHECK_INTERVAL_MIN", "30"))
DIGEST_HOUR = int(os.environ.get("DIGEST_HOUR", "7"))
DIGEST_MINUTE = int(os.environ.get("DIGEST_MINUTE", "30"))
DB_PATH = Path(os.environ.get("DB_PATH", str(ROOT / "data" / "registro.db")))
CHECKIN_HOUR = int(os.environ.get("CHECKIN_HOUR", "20"))      # evening "which classes did you miss?" prompt
CHECKIN_MINUTE = int(os.environ.get("CHECKIN_MINUTE", "30"))
CHECKIN_AFTER_LAST_CLASS_MIN = int(os.environ.get("CHECKIN_AFTER_LAST_CLASS_MIN", "15"))
# Leave tracking starts on this date (nothing before it can be logged). Format YYYY-MM-DD.
from datetime import date as _date
TRACKING_START = _date.fromisoformat(os.environ.get("TRACKING_START", "2026-12-08"))
