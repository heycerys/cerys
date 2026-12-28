"""How free she is, in Settings: the three presets and the owner's own list, one choice for all of Cerys.

  freedom_get                                  the presets with their words, the one that counts, and the list
  freedom_set    {preset, confirm?}            a freer one needs a yes
  freedom_add    {do, kind, value, confirm?}   allow | ask | block, about a command | folder | site | ability; what takes a limit away needs a yes
  freedom_remove {id, confirm?}                taking an "ask" or a "block" off the list needs one too

The rules and the words are Cerys's (assistant/scripts/freedom.py, through desk/freedom_menu.py); this only checks what a page may send.
"""

from __future__ import annotations

from typing import Any

FIELDS = ("preset", "presets", "yours", "always", "about_list", "rules", "abilities", "problem")


class DemoFreedom:
    """Made up for ``--demo`` and the browser test. Nothing is kept."""

    ORDER = ("careful", "moderate", "free")

    def __init__(self) -> None:
        self.now, self.rows = "moderate", [{"id": "d1", "do": "block", "kind": "folder", "value": "~/Documents/Taxes", "text": "~/Documents/Taxes"}]

    def view(self) -> dict:
        words = {"careful": "She asks before every command and every change.", "moderate": "She works by herself in the project folder and asks before the rest.",
                 "free": "She acts as you would. Only what can't be undone waits for you."}
        return {"preset": self.now, "presets": [{"id": p, "name": p.capitalize(), "text": words[p]} for p in self.ORDER], "problem": "",
                "yours": "How free she is, is your decision, and what she does with it is your responsibility.", "always": "In every one: sudo is refused.",
                "about_list": "Allow: she doesn't ask. Ask: she always asks. Block: she doesn't do it.", "rules": list(self.rows),
                "abilities": [{"id": "typing", "name": "Type, click and press keys"}, {"id": "web", "name": "Search the web and read pages"}]}

    def choose(self, name: str, confirm: bool = False) -> None:
        if name not in self.ORDER:
            raise ValueError("one of: " + ", ".join(self.ORDER))
        if self.ORDER.index(name) > self.ORDER.index(self.now) and confirm is not True:
            raise ValueError("That needs a yes first.")
        self.now = name

    def add(self, do: str, kind: str, value: str, confirm: bool = False) -> None:
        if do == "allow" and confirm is not True:
            raise ValueError("That takes a limit away, so it needs a yes first.")
        self.rows.append({"id": f"d{len(self.rows) + 1}{do[0]}", "do": do, "kind": kind, "value": value, "text": value})

    def remove(self, ident: str, confirm: bool = False) -> None:
        row = next((r for r in self.rows if r["id"] == ident), None)
        if row is None:
            raise ValueError("there is no such row any more")
        if row["do"] != "allow" and confirm is not True:
            raise ValueError("That takes a limit away, so it needs a yes first.")
        self.rows.remove(row)


class FreedomControl:
    def __init__(self, *, demo: bool = False, link: Any = None):
        self._link = link or (DemoFreedom() if demo else None)

    def _menu(self) -> Any:
        if self._link is None:
            try:
                import freedom_menu
            except ImportError:
                raise ValueError("this Cerys is too old for this choice; she follows her own settings file") from None
            return freedom_menu
        return self._link

    def get(self) -> dict:
        try:
            shown = self._menu().view()
            return {"available": True, "error": "", **{k: shown[k] for k in FIELDS}}
        except (ValueError, OSError) as exc:
            return {"available": False, "error": str(exc)}

    @staticmethod
    def _text(value: Any, most: int = 300) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > most:
            raise ValueError("write what it is about, in one line")
        return value

    def set(self, preset: Any, confirm: Any) -> dict:
        self._menu().choose(self._text(preset, 20), confirm is True)
        return self.get()

    def add(self, do: Any, kind: Any, value: Any, confirm: Any) -> dict:
        self._menu().add(self._text(do, 10), self._text(kind, 10), self._text(value), confirm is True)
        return self.get()

    def remove(self, ident: Any, confirm: Any) -> dict:
        self._menu().remove(self._text(ident, 20), confirm is True)
        return self.get()


def dispatch_freedom(freedom: FreedomControl, kind: str, data: dict) -> dict:
    if kind == "freedom_get":
        return freedom.get()
    if kind == "freedom_set":
        return freedom.set(data.get("preset"), data.get("confirm"))
    if kind == "freedom_add":
        return freedom.add(data.get("do"), data.get("kind"), data.get("value"), data.get("confirm"))
    if kind == "freedom_remove":
        return freedom.remove(data.get("id"), data.get("confirm"))
    raise KeyError(kind)
