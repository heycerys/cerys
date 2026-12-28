"""/telegram in both Repls: her Telegram, as in Cerys Desktop's Settings and the phone's.

Her brain does all of it (../server/telegram.py). Nothing is stored here, and she has no tool for any of it. The bot's token isn't taken here:
what is typed in a Repl goes into its history. It goes into the password field in Settings, in Cerys Desktop or on the phone.
"""
from __future__ import annotations

HELP = ("/telegram: how it stands.  /telegram on|off · notices on|off · pair · unpair · test.  "
        "A new bot: make one with @BotFather in Telegram and put its token in Settings → Telegram, in Cerys Desktop or on the phone.")


def _ask_brain(method: str, path: str = "", body: dict | None = None) -> dict:
    from brain_link import BrainClient
    return BrainClient(client="desk").request(method, f"/api/telegram{path}", body)


def lines(s: dict) -> list[tuple[str, str]]:
    bot = f"@{s['bot']}" if s["bot"] else ""
    first = {
        "no_bot": ("Telegram isn't set up. Make a bot with @BotFather there, and put its token in Settings → Telegram, in Cerys Desktop or on the phone.", "dim"),
        "off": (f"Telegram is switched off ({bot}). /telegram on", "yellow"),
        "unpaired": (f"{bot} is ready, but your account isn't paired yet: /telegram pair", "yellow"),
        "pairing": (f"{bot} is waiting for you to open the link.", "yellow"),
        "connecting": (f"{bot} is on, connecting…", "yellow"),
        "connected": (f"She is on Telegram as {bot}, for your account only.", "green"),
        "error": (f"{bot}: {s['error']}.", "red"),
    }.get(s["state"], (s["state"], ""))
    out = [first]
    if s["paired"]:
        out.append((f"Notices there are {'on' if s['notices'] else 'off'}. What comes from your own things stays in the app, and changes wait for your tap there.", "dim"))
    if s["strangers"]:
        out.append((f"{s['strangers']} message{'s' if s['strangers'] != 1 else ''} from other people ignored since her brain started.", "dim"))
    return out


def command(arg: str) -> list[tuple[str, str]]:
    """/telegram as the owner typed it: [(text, style)]. BrainError goes up."""
    words = arg.lower().split()
    if not words:
        return lines(_ask_brain("GET"))
    if words in (["on"], ["off"]):
        return lines(_ask_brain("PUT", "", {"enabled": words == ["on"]}))
    if words in (["notices", "on"], ["notices", "off"]):
        return lines(_ask_brain("PUT", "", {"notices": words[1] == "on"}))
    if words == ["pair"]:
        s = _ask_brain("POST", "/pair")
        return [(f"Open this where your Telegram is, and press Start. It works once, for {s['minutes']} minutes:", ""), (f"  {s['link']}", "cyan")]
    if words == ["unpair"]:
        return lines(_ask_brain("DELETE", "/pair"))
    if words == ["test"]:
        _ask_brain("POST", "/test")
        return [("Sent. Look at Telegram.", "dim")]
    return [(HELP, "dim")]
