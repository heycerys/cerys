"""Cerys on Telegram, in Settings (ADR-0040): a page for what her brain does there.

  telegram_get                          how it stands; never the bot's token
  telegram_set    {enabled?, notices?}  on or off, and the short notices
  telegram_bot    {token}               use this bot; her brain checks it with Telegram
  telegram_pair                         a link that pairs whoever opens it in the next ten minutes, once
  telegram_unpair {confirm}
  telegram_remove {confirm}             forget the bot and the pairing
  telegram_test                         send a line there

The brain (assistant/server/telegram.py) keeps the token and does the talking, so it also works while the app is closed or locked, and this
page, the phone and /telegram in both Repls show the same. Only passed on here: nothing is stored or logged, and an error never repeats
what was typed.
"""

from __future__ import annotations

from typing import Any

FIELDS = ("state", "error", "bot", "paired", "enabled", "notices", "strangers")


class DemoTelegram:
    """Made up for ``--demo`` and the browser test. Nobody is asked anything."""

    def __init__(self) -> None:
        self.s = {"state": "no_bot", "error": "", "bot": "", "paired": False, "enabled": False, "notices": True, "strangers": 0}

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        s, end = self.s, path.removeprefix("/api/telegram")
        if end == "/bot":
            s.update({"bot": "demo_bot", "enabled": True, "state": "unpaired"} if method == "PUT" else DemoTelegram().s)
        elif end == "/pair" and method == "POST":
            s["state"] = "pairing"
            return {**s, "link": "https://t.me/demo_bot?start=demo", "minutes": 10}
        elif end == "/pair":
            s.update(paired=False, state="unpaired")
        elif method == "PUT":
            s.update(body or {})
            s["state"] = "off" if not s["enabled"] else "connected" if s["paired"] else "unpaired"
        elif s["state"] == "pairing":                     # the next look: they pressed Start
            s.update(state="connected", paired=True)
        return dict(s)


class TelegramControl:
    def __init__(self, brain: Any, *, demo: bool = False):
        self.brain, self.demo = brain, DemoTelegram() if demo else None

    def _ask(self, method: str, end: str = "", body: dict | None = None) -> dict:
        if self.demo is not None:
            return self.demo.request(method, f"/api/telegram{end}", body)
        module = self.brain._module()
        if module is None:
            raise ValueError(self.brain.error or "Cerys isn't available here")
        try:
            return self.brain._client().request(method, f"/api/telegram{end}", body, timeout=45)
        except module.BrainError as exc:
            text = str(exc)
            raise ValueError("Cerys's brain is too old for Telegram; restart it" if text == "Not Found" else text) from None

    @staticmethod
    def _view(answer: dict) -> dict:
        return {"available": True, **{k: answer.get(k) for k in FIELDS}}

    def get(self) -> dict:
        try:
            return self._view(self._ask("GET"))
        except ValueError as exc:
            return {"available": False, "error": str(exc)}

    def set(self, data: dict) -> dict:
        change = {k: data[k] for k in ("enabled", "notices") if k in data}
        if not change or not all(type(v) is bool for v in change.values()):
            raise ValueError("enabled and notices are yes or no")
        return self._view(self._ask("PUT", "", change))

    def bot(self, token: Any) -> dict:
        if not isinstance(token, str) or not token.strip() or len(token) > 200:
            raise ValueError("paste the token from BotFather")
        return self._view(self._ask("PUT", "/bot", {"token": token.strip()}))

    def pair(self) -> dict:
        answer = self._ask("POST", "/pair")
        link = str(answer.get("link") or "")
        if not link.startswith("https://t.me/"):
            raise ValueError("there is no link to pair with")
        return {**self._view(answer), "link": link, "minutes": answer.get("minutes")}

    def unpair(self) -> dict:
        return self._view(self._ask("DELETE", "/pair"))

    def remove(self) -> dict:
        return self._view(self._ask("DELETE", "/bot"))

    def test(self) -> dict:
        self._ask("POST", "/test")
        return {"sent": True}


def dispatch_telegram(telegram: TelegramControl, kind: str, data: dict) -> dict:
    if kind == "telegram_get":
        return telegram.get()
    if kind == "telegram_set":
        return telegram.set(data)
    if kind == "telegram_bot":
        return telegram.bot(data.get("token"))
    if kind == "telegram_pair":
        return telegram.pair()
    if kind == "telegram_test":
        return telegram.test()
    if kind in ("telegram_unpair", "telegram_remove"):
        if data.get("confirm") is not True:
            raise ValueError("that needs a yes first")
        return telegram.unpair() if kind == "telegram_unpair" else telegram.remove()
    raise KeyError(kind)
