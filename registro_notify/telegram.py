"""Minimal Telegram Bot API wrapper (long polling, no extra dependencies)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from . import config


class Telegram:
    def __init__(self, token: str = config.TELEGRAM_TOKEN):
        if not token:
            raise RuntimeError("TELEGRAM_BOT_TOKEN is not set")
        self.url = f"https://api.telegram.org/bot{token}"
        self.http = httpx.Client(timeout=90)

    def _call(self, method: str, **params: Any) -> Any:
        r = self.http.post(f"{self.url}/{method}", json=params)
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {data.get('description')}")
        return data["result"]

    def send(self, chat_id: int, text: str, buttons: Optional[List[List[tuple]]] = None) -> None:
        # Telegram caps messages at 4096 chars: split on whole lines (every line has balanced HTML tags).
        chunks, cur = [], ""
        for ln in text.split("\n"):
            if cur and len(cur) + len(ln) + 1 > 3800:
                chunks.append(cur)
                cur = ln
            else:
                cur = f"{cur}\n{ln}" if cur else ln
        chunks.append(cur)
        for i, c in enumerate(chunks):
            extra = {}
            if buttons and i == len(chunks) - 1:       # inline keyboard: [[(label, callback_data), ...], ...]
                extra["reply_markup"] = {"inline_keyboard": [[{"text": l, "callback_data": d} for l, d in row] for row in buttons]}
            self._call("sendMessage", chat_id=chat_id, text=c, parse_mode="HTML", disable_web_page_preview=True, **extra)

    def send_photo(self, chat_id: int, png: bytes, caption: str = "") -> None:
        r = self.http.post(f"{self.url}/sendPhoto", data={"chat_id": str(chat_id), "caption": caption[:1000]},
                           files={"photo": ("timetable.png", png, "image/png")})
        data = r.json()
        if not data.get("ok"):
            raise RuntimeError(f"Telegram sendPhoto failed: {data.get('description')}")

    def set_commands(self, commands: List[tuple]) -> None:
        """The slash-command menu Telegram shows: [(command, description), ...]. Empty list clears it."""
        self._call("setMyCommands", commands=[{"command": c, "description": d} for c, d in commands])

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        try:
            self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:150])
        except RuntimeError:
            pass

    def set_buttons(self, chat_id: int, message_id: int, buttons: List[List[tuple]]) -> None:
        try:
            self._call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id,
                       reply_markup={"inline_keyboard": [[{"text": l, "callback_data": d} for l, d in row] for row in buttons]})
        except RuntimeError:                       # "message is not modified" etc.
            pass

    def clear_buttons(self, chat_id: int, message_id: int) -> None:
        try:
            self._call("editMessageReplyMarkup", chat_id=chat_id, message_id=message_id, reply_markup={"inline_keyboard": []})
        except RuntimeError:
            pass

    def delete(self, chat_id: int, message_id: int) -> None:
        try:
            self._call("deleteMessage", chat_id=chat_id, message_id=message_id)
        except RuntimeError:
            pass

    def updates(self, offset: int, timeout: int = 50) -> List[Dict[str, Any]]:
        return self._call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"])
