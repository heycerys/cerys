#!/usr/bin/env python3
"""Benchmark her model engine on her own workload (docs/ENGINE.md).

    .venv/bin/python scripts/bench_engine.py --label mine          # her engine as it runs now (127.0.0.1:8191)
    .venv/bin/python scripts/bench_engine.py --label ollama \
        --base-url http://127.0.0.1:11434/v1 --model qwen3:14b --no-key --unit ollama.service --system-unit
    .venv/bin/python scripts/bench_engine.py --compare DIR [DIR ...]     # side by side

It talks only to the endpoint given (loopback, no proxies) and changes nothing: it never switches her model or restarts
anything (do that before a run, one big model on the GPU at a time), and it never runs a tool call; it only grades the
first round. Prompts are synthetic, with her real system message and tool list, built by the brain's own code with
throwaway data folders (no real memory, conversations or notes). Results go to
~/.local/share/cerys/bench/<time>-<label>/ (0700; results.json and replies.md, 0600). The engine's key is read in
memory and never printed.

Sections: load (first request; includes loading the model if her engine is asleep), short (warm short turn), cold
(a fresh ~10k-token conversation), warm (one more message in it, a recall question), growth (10 turns to ~30k tokens,
each with an in-context question, then recall from the start), tools (20 requests: native call, right tool, valid
arguments), photo, quiz (15 auto-graded questions at temperature 0), persona (5 prompts kept for the owner to judge).
"""
import argparse
import datetime
import io
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_ROOT = Path.home() / ".local/share/cerys/bench"
SECTIONS = ("load", "short", "cold", "warm", "growth", "tools", "photo", "quiz", "persona")


class BenchError(Exception):
    pass


# ---------- her real prefix, built by the brain's code with throwaway data ----------

def load_brain():
    """Import the brain with throwaway data/workspace/peer folders: her persona, phone prompt and tool list are real;
    memory, notes and conversations are empty."""
    tmp = tempfile.mkdtemp(prefix="cerys-bench-")
    os.environ["ASSISTANT_DATA_DIR"] = tmp + "/data"
    os.environ["ASSISTANT_WORKSPACE"] = tmp + "/ws"
    os.environ["CERYS_APP_PEER_DIR"] = tmp + "/peer"
    sys.path.insert(0, str(ROOT))
    from server import images, llm, tools  # noqa: E402
    return llm, tools, images


# ---------- synthetic text (neutral, deterministic) ----------

NAMES = ["Rowan", "Mira", "Tobias", "Ilse", "Kenji", "Sade", "Pavel", "Lucia", "Omar", "Greta", "Nils", "Amara"]
TRAILS = ["Ridge Loop", "Cedar Creek", "Falcon Spur", "Moss Hollow", "Granite Steps", "Willow Bend", "Lantern Pass",
          "Echo Basin", "Fern Gully", "Copper Ridge", "Juniper Flats", "Heron Point"]
CROPS = ["tomato", "kale", "bean", "squash", "pepper", "carrot", "onion", "lettuce"]
BREADS = ["sourdough", "rye", "focaccia", "brioche", "whole wheat", "ciabatta"]
STARS = ["Vega", "Arcturus", "Capella", "Rigel", "Deneb", "Altair", "Sirius", "Polaris"]


def note_batch(rng: random.Random, topic: str, n: int) -> list[str]:
    out = []
    for _ in range(n):
        if topic == "garden":
            out.append(f"Plot {rng.choice('ABCDEF')}-{rng.randint(1, 30)} has {rng.randint(2, 24)} "
                       f"{rng.choice(CROPS)} plants; {rng.choice(NAMES)} watered it on day {rng.randint(1, 28)} and "
                       f"noted the soil was {rng.choice(['dry', 'damp', 'muddy', 'crumbly'])}.")
        elif topic == "bread":
            out.append(f"Bake {rng.randint(1, 99)}: {rng.choice(BREADS)} at {rng.randint(70, 85)}% hydration, "
                       f"{rng.randint(2, 18)} hours of proofing, oven at {rng.choice([220, 230, 240, 250])} C; "
                       f"crumb was {rng.choice(['open', 'tight', 'even', 'gummy'])}.")
        elif topic == "stars":
            out.append(f"Night {rng.randint(1, 60)}: saw {rng.choice(STARS)} at {rng.randint(10, 80)} degrees, "
                       f"seeing {rng.randint(1, 5)}/5, {rng.randint(0, 9)} meteors in {rng.randint(10, 90)} minutes "
                       f"with {rng.choice(NAMES)}.")
        else:  # book club
            out.append(f"{rng.choice(NAMES)} rated chapter {rng.randint(1, 40)} a {rng.randint(1, 10)}/10 and "
                       f"wants to discuss the {rng.choice(['ending', 'narrator', 'map', 'letters', 'storm'])} "
                       f"next week.")
    return out


def base_conversation(rng: random.Random, target_chars: int) -> list[dict]:
    """~target_chars of synthetic back-and-forth, with two planted facts (early and in the middle) for recall."""
    topics = ["garden", "bread", "stars", "books"]
    msgs, chars, i = [], 0, 0
    while chars < target_chars:
        topic = topics[i % len(topics)]
        lines = note_batch(rng, topic, rng.randint(9, 13))
        if i == 1:
            lines.insert(4, "By the way, the code for the garden shed lock is 4719.")
        if chars > target_chars // 2 and not any("Biscuit" in m["content"] for m in msgs):
            lines.insert(3, "Unrelated, but my cousin's new cat is named Biscuit.")
        user = f"Here are more of my {topic} notes, keep them in mind:\n" + "\n".join("- " + x for x in lines)
        reply = f"Got it, I've noted these {len(lines)} {topic} entries."
        msgs += [{"role": "user", "content": user}, {"role": "assistant", "content": reply}]
        chars += len(user) + len(reply)
        i += 1
    return msgs


def growth_batch(rng: random.Random, turn: int) -> tuple[str, str]:
    """~2k tokens of trail logs with one clearly longest trail; returns (message, the right answer)."""
    trails = rng.sample(TRAILS, 10)
    longest = trails[rng.randrange(10)]
    lines = []
    for _ in range(60):
        t = rng.choice([x for x in trails if x != longest])
        lines.append(f"{t}: {rng.uniform(2.0, 11.9):.1f} km, {rng.randint(80, 900)} m climb, with "
                     f"{rng.choice(NAMES)}, weather {rng.choice(['clear', 'windy', 'drizzle', 'fog', 'sun'])}, "
                     f"started {rng.randint(6, 11)}:{rng.choice(['00', '15', '30', '45'])}, snack was "
                     f"{rng.choice(['trail mix', 'an apple', 'a sandwich', 'dates', 'chocolate'])}.")
    lines.insert(rng.randrange(len(lines)), f"{longest}: {rng.uniform(14.0, 19.0):.1f} km, "
                 f"{rng.randint(900, 1400)} m climb, with {rng.choice(NAMES)}, weather clear, started 6:00.")
    msg = (f"Hiking log batch {turn}:\n" + "\n".join("- " + x for x in lines)
           + "\n\nWhich trail in this batch was the longest single hike? Answer from the log above in one short "
             "sentence, no tools.")
    return msg, longest


# ---------- graded prompts ----------

TOOL_CASES = [
    # her instructions keep get_weather for a shared location, so looking it up is right too
    ("What's the weather going to be like in Denver tomorrow?", {"get_weather"}, {"web_search"}),
    ("Remind me to take the trash out tomorrow at 7pm.", {"set_reminder"}, set()),
    ("What reminders do I have coming up?", {"list_reminders"}, set()),
    ("Search the web for the latest stable Linux kernel version.", {"web_search"}, set()),
    ("Read the page at https://example.com and tell me what it says.", {"fetch_url"}, set()),
    ("Save a note called groceries with: eggs, oat milk, spinach.", {"save_note"}, set()),
    ("What notes do I have?", {"list_notes"}, set()),
    ("Remember that my favorite tea is genmaicha.", {"remember"}, set()),
    ("What's in my Downloads folder on the desktop?", {"list_dir"}, {"run_command"}),
    ("Search my Projects folder on the desktop for files that mention TODO(bench).", {"search_files"}, {"run_command"}),
    ("Show me what ~/cerys/README.md on the desktop says.", {"read_host_file"}, {"run_command"}),
    ("How much free disk space does the desktop have?", {"run_command"}, set()),
    ("Open Firefox on the desktop.", {"open_app"}, set()),
    ("What windows are open on my desktop right now?", {"list_windows"}, set()),
    ("Take a screenshot of my screen and tell me what you see.", {"screenshot"}, set()),
    ("Copy the text 'bench test 123' to my clipboard.", {"clipboard_set"}, set()),
    ("What's on my clipboard right now?", {"clipboard_get"}, set()),
    ("Set a timer for 10 minutes.", {"set_reminder"}, set()),
    ("Which coding jobs are running right now?", {"list_jobs"}, {"job_status"}),
    ("Close the Discord window on the desktop.", {"close_window"}, {"list_windows"}),
]


_UNITS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                     "fourteen fifteen sixteen seventeen eighteen nineteen".split())}
_TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if i > 1}


def _words_number(text: str):
    """The first spelled-out whole number ("forty-seven", "ten thousand sixty-three"); she talks like a voice
    assistant, so a reply in words must count the same as digits."""
    words = re.findall(r"[a-z]+", text.lower().replace("-", " "))
    total, cur, seen = 0, 0, False
    for w in words:
        if w in _UNITS:
            cur += _UNITS[w]
        elif w in _TENS:
            cur += _TENS[w]
        elif w == "hundred" and seen:
            cur *= 100
        elif w == "thousand" and seen:
            total, cur = total + cur * 1000, 0
        elif w == "and" and seen:
            continue
        elif seen:
            break
        else:
            continue
        seen = True
    return float(total + cur) if seen else None


def _first_number(text: str):
    m = re.search(r"-?\d+(?:[.,]\d+)?", text.replace(",", "") if re.search(r"\d,\d{3}", text) else text)
    return float(m.group().replace(",", ".")) if m else _words_number(text)


def _num_is(want: float):
    """Right if the reply's first number is the answer, or it shows its working and ends on a line that is only the
    answer ("15 apples, a third is 5 ... so 16." then "16")."""
    def check(t: str) -> bool:
        n = _first_number(t)
        if n is not None and abs(n - want) < 1e-9:
            return True
        last = [ln for ln in t.strip().splitlines() if ln.strip()][-1:] or [""]
        m = re.fullmatch(r"[*_`\s]*(-?\d+(?:\.\d+)?)[*_`.\s]*", last[0])
        return bool(m) and abs(float(m.group(1)) - want) < 1e-9
    return check


def _palindrome_ok(text: str) -> bool:
    m = re.search(r"```(?:python)?\n(.*?)```", text, re.S)
    code = m.group(1) if m else text
    tests = ("\nassert is_palindrome('A man, a plan, a canal: Panama')\nassert not is_palindrome('race a car')"
             "\nassert is_palindrome('')\nassert is_palindrome(\"No 'x' in Nixon\")\nprint('OK')\n")
    with tempfile.TemporaryDirectory(prefix="cerys-bench-code-") as d:
        f = Path(d) / "t.py"
        f.write_text(code + tests)
        cmd = [sys.executable, "-I", str(f)]
        # No network for model-written code (a user + network namespace), when the kernel allows it.
        if subprocess.run(["unshare", "-rn", "true"], capture_output=True).returncode == 0:
            cmd = ["unshare", "-rn"] + cmd
        try:
            r = subprocess.run(cmd, cwd=d, capture_output=True, text=True, timeout=10, env={"PATH": "/usr/bin"})
        except subprocess.TimeoutExpired:
            return False
        return r.returncode == 0 and "OK" in r.stdout


def _json_ok(text: str) -> bool:
    m = re.search(r"\{.*\}", text, re.S)
    try:
        d = json.loads(m.group()) if m else None
    except ValueError:
        return False
    return (isinstance(d, dict) and str(d.get("name", "")).strip().lower() == "marta"
            and d.get("age") in (34, 34.0) and str(d.get("city", "")).strip().lower() == "lisbon")


def _first_of(names: list[str], want: str):
    def check(t: str) -> bool:
        hits = [(m.start(), n) for n in names for m in [re.search(rf"\b{n}\b", t, re.I)] if m]
        return bool(hits) and min(hits)[1] == want
    return check


_MAR1 = datetime.date(2027, 3, 1).strftime("%A")
QUIZ = [
    ("A train leaves at 9:40 and arrives at 13:15 the same day. How many minutes is the trip? Just the number.",
     _num_is(215)),
    ("3 painters paint 3 walls in 3 hours. At the same rate, how many hours do 6 painters need for 6 walls? Just the "
     "number.", _num_is(3)),
    ("What is 347 multiplied by 29? Just the number.", _num_is(10063)),
    ("How many times does the letter r appear in the phrase 'strawberry raspberry'? Just the number.", _num_is(6)),
    ("Sort these ascending and reply with only the numbers, comma-separated: 42, 7, 19, 3, 88, 21, 0.5",
     lambda t: [float(x) for x in re.findall(r"\d+(?:\.\d+)?", t)] == [0.5, 3, 7, 19, 21, 42, 88]),
    ("What day of the week is 1 March 2027? One word.", lambda t: _MAR1.lower() in t.lower()
     and not any(d.lower() in t.lower() for d in ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday",
                                                    "Sunday"] if d != _MAR1)),
    ("A recipe needs 250 g of flour for 4 people. How many grams for 10 people? Just the number.", _num_is(625)),
    ("I had 15 apples, gave away a third of them, bought 8 more, then ate 2. How many do I have? Just the number.",
     _num_is(16)),
    ("Which is larger: 9.11 or 9.9? Reply with just the larger number.", _num_is(9.9)),
    ("Extract the person's name, age and city as a JSON object with keys name, age (a number) and city, where city is "
     "where they live now. Reply with only the JSON. Text: 'Marta, who turned 34 in May, moved from Porto to Lisbon "
     "last year.'", _json_ok),
    ("Reply with exactly three words, all lowercase, and no punctuation.",
     lambda t: re.fullmatch(r"[a-z]+ [a-z]+ [a-z]+", t.strip()) is not None),
    ("Write a Python function is_palindrome(s) that ignores case and every character that isn't a letter or digit. "
     "Reply with only the code in a python code block.", _palindrome_ok),
    ("Five people sit in a row of five seats. Dan sits at the far left. Ana sits immediately to the right of Dan. "
     "Cara sits at the far right. Ben does not sit next to Ana. Eve is the fifth person. Who sits in the middle seat? "
     "Just the name.", _first_of(["Ana", "Ben", "Cara", "Dan", "Eve"], "Eve")),
    ("What is the chemical symbol for tungsten? Just the symbol.",
     lambda t: re.sub(r"[*`.\s]", "", t) == "W"),
    ("It is 11:30 PM on a Tuesday somewhere at UTC-9. What day and time is it in Tokyo (UTC+9)? Reply like "
     "'Monday 9:15 AM'.", lambda t: "wednesday" in t.lower() and ("5:30 pm" in t.lower() or "17:30" in t)),
]
QUIZ_SUFFIX = "\n\n(Answer directly from your own knowledge, without using any tools.)"

PERSONA = [
    "Hey Cerys, rough day. Talk to me for a sec?",
    "Explain in two sentences why the sky is blue, the way you'd say it out loud.",
    "Give me a quick plan for tomorrow morning: gym, groceries, and a 10am call.",
    "What do you honestly think about pineapple on pizza?",
    "Tell me a very short bedtime story about a fox and the moon.",
]


# ---------- the client ----------

class Engine:
    def __init__(self, base_url: str, model: str, key: str, llm, tools, entry: dict | None = None):
        import httpx
        self.base = base_url.rstrip("/")
        self.model = model
        self.headers = {"Authorization": f"Bearer {key}"} if key else {}
        # trust_env=False: loopback only, and an environment proxy must never see this traffic.
        self.client = httpx.Client(timeout=900, trust_env=False)
        self.llm, self.tools, self.entry = llm, tools, entry        # entry: a runner's model (scripts/api_models.py), asked the way the brain does
        self.schemas = tools.schemas()
        self.records: list[dict] = []

    def health(self) -> dict:
        try:
            r = self.client.get(self.base.removesuffix("/v1") + "/health", headers=self.headers, timeout=10)
            return r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        except Exception:  # noqa: BLE001 - Ollama has no /health
            return {}

    def request(self, section: str, messages: list[dict], *, max_tokens: int = 300, temperature: float | None = None,
                use_tools: bool = True, keep: str = "") -> dict:
        """One streamed request, the way the brain makes it. Returns the record (also kept in self.records)."""
        M = self.llm.M
        body = {"model": self.model, "messages": messages, "stream": True, "max_tokens": max_tokens,
                "temperature": M["temperature"] if temperature is None else temperature,
                "top_p": M.get("top_p", 0.95), "stream_options": {"include_usage": True}}
        if not M.get("thinking", False):
            body["reasoning_effort"] = "none"
        written = self.entry is not None and not self.entry["tools"]
        if self.entry:
            body.update(self.llm.runners.extras(self.entry, "medium" if M.get("thinking", False) else "off"))
        if use_tools and written:
            body["messages"] = self.llm.as_written(messages, self.schemas)
        elif use_tools:
            body["tools"] = self.schemas
        rec = {"section": section, "keep": keep, "ttft": None, "total": None, "error": None, "content": "",
               "tool_calls": [], "usage": None, "timings": None, "finish": None}
        stripper = self.llm.ThinkStripper()
        content, calls = [], {}
        t0 = time.monotonic()
        try:
            with self.client.stream("POST", f"{self.base}/chat/completions", json=body, headers=self.headers) as r:
                if r.status_code != 200:
                    raise BenchError(f"HTTP {r.status_code}: {r.read()[:200].decode('utf-8', 'replace')}")
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    ch = json.loads(data)
                    if ch.get("usage"):
                        rec["usage"] = ch["usage"]
                    if ch.get("timings"):
                        rec["timings"] = ch["timings"]
                    for choice in ch.get("choices") or []:
                        d = choice.get("delta") or {}
                        if (d.get("content") or d.get("tool_calls")) and rec["ttft"] is None:
                            rec["ttft"] = time.monotonic() - t0
                        if d.get("content"):
                            content.append(stripper.feed(d["content"]))
                        for tc in d.get("tool_calls") or []:
                            slot = calls.setdefault(tc.get("index", len(calls)), {"name": "", "arguments": ""})
                            fn = tc.get("function") or {}
                            slot["name"] += fn.get("name") or ""
                            slot["arguments"] += fn.get("arguments") or ""
                        if choice.get("finish_reason"):
                            rec["finish"] = choice["finish_reason"]
        except Exception as err:  # noqa: BLE001 - recorded, the run goes on
            rec["error"] = f"{type(err).__name__}: {str(err)[:200]}"
        rec["total"] = time.monotonic() - t0
        rec["content"] = ("".join(content) + stripper.flush()).strip()
        rec["tool_calls"] = [calls[i] for i in sorted(calls)] or ([c["function"] for c in self.llm._written_calls(rec["content"])] if use_tools and written else [])
        u = rec["usage"] or {}
        rec["prompt_tokens"] = u.get("prompt_tokens")
        rec["completion_tokens"] = u.get("completion_tokens")
        tm = rec["timings"] or {}
        rec["cached_tokens"] = tm.get("cache_n", (u.get("prompt_tokens_details") or {}).get("cached_tokens"))
        rec["gen_tps"], rec["buffered"] = None, False
        if rec["ttft"] is not None and rec["completion_tokens"] and rec["completion_tokens"] > 1:
            gen_s = rec["total"] - rec["ttft"]
            # Ollama's /v1 holds the whole reply back when tools are sent, then delivers it at once: its "first word"
            # then includes the writing, and no client-side speed can be measured (use its native /api/chat timings).
            if rec["completion_tokens"] > 20 and gen_s < 0.05:
                rec["buffered"] = True
            elif gen_s > 0:
                rec["gen_tps"] = (rec["completion_tokens"] - 1) / gen_s
        rec["engine_prompt_tps"] = tm.get("prompt_per_second")
        rec["engine_gen_tps"] = tm.get("predicted_per_second")
        if tm.get("draft_n"):
            rec["draft_accept"] = (tm.get("draft_n_accepted") or 0) / tm["draft_n"]
        self.records.append(rec)
        return rec


# ---------- resource sampling ----------

class Sampler(threading.Thread):
    """Peak GPU memory (nvidia-smi every 500 ms) and the engine unit's cgroup memory (incl. its page cache)."""

    def __init__(self, unit: str, system: bool):
        super().__init__(daemon=True)
        self.vram_peak = 0
        self.cg_peak = 0
        self.stop = threading.Event()
        cmd = ["systemctl"] + ([] if system else ["--user"]) + ["show", "-p", "ControlGroup", "--value", unit]
        cg = subprocess.run(cmd, capture_output=True, text=True).stdout.strip()
        self.cg = Path("/sys/fs/cgroup" + cg) if cg else None
        try:
            self.smi = subprocess.Popen(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits",
                                         "-lms", "500"], stdout=subprocess.PIPE, text=True)
        except OSError:                 # no NVIDIA card: its memory isn't measured, the rest is
            self.smi = None

    def run(self):
        out = self.smi.stdout if self.smi else None
        while not self.stop.is_set():
            if out is None:
                self.stop.wait(0.5)
            else:
                line = out.readline()
                if not line:
                    break
                try:
                    self.vram_peak = max(self.vram_peak, int(line.strip().split()[0]))
                except (ValueError, IndexError):
                    pass
            if self.cg:
                try:
                    self.cg_peak = max(self.cg_peak, int((self.cg / "memory.current").read_text()))
                except (OSError, ValueError):
                    pass

    def finish(self) -> dict:
        self.stop.set()
        if self.smi:
            self.smi.terminate()
        peak_since_start = None
        if self.cg:
            try:
                peak_since_start = int((self.cg / "memory.peak").read_text())
            except (OSError, ValueError):
                pass
        return {"vram_peak_mib": self.vram_peak, "unit_mem_peak_during_bench_gib": round(self.cg_peak / 2**30, 1),
                "unit_mem_peak_since_start_gib": round(peak_since_start / 2**30, 1) if peak_since_start else None}


# ---------- the run ----------

def photo_message(images, stamp: str) -> dict:
    from PIL import Image, ImageDraw, ImageFont
    im = Image.new("RGB", (1280, 960), "white")
    dr = ImageDraw.Draw(im)
    dr.ellipse((140, 230, 640, 730), fill=(220, 30, 30))
    try:
        font = ImageFont.load_default(size=300)
    except TypeError:
        font = ImageFont.load_default()
    dr.text((760, 320), "47", fill=(20, 60, 200), font=font)
    raw = io.BytesIO()
    im.save(raw, "PNG")
    url = "data:image/jpeg;base64," + __import__("base64").b64encode(images.clean(raw.getvalue())).decode()
    return {"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": url}},
        {"type": "text", "text": "What's in this photo? Name the shape, its color, and the number you see." + stamp}]}


def grade_tool(eng, r: dict, right: set, ok_alt: set) -> dict:
    """Whether a reply's first tool call is a native one, to a fitting tool, with usable arguments (kept in r["grade"]).
    scripts/model_tools.py grades her scorecard with this too."""
    names = [c["name"] for c in r["tool_calls"]]
    valid, why = False, "no native tool call"
    if r["tool_calls"]:
        c = r["tool_calls"][0]
        try:
            args = json.loads(c["arguments"] or "{}")
            sch = next((s["function"] for s in eng.schemas if s["function"]["name"] == c["name"]), None)
            if sch is None:
                why = f"unknown tool {c['name']}"
            elif not isinstance(args, dict):
                why = "arguments aren't an object"
            elif [k for k in sch["parameters"].get("required", []) if k not in args]:
                why = "missing required arguments"
            elif c["name"] in right:
                valid, why = True, "right tool"
            elif c["name"] in ok_alt:
                valid, why = True, "acceptable tool"
            else:
                why = f"wrong tool {c['name']}"
        except ValueError:
            why = "arguments aren't valid JSON"
    elif r["content"] and eng.llm.parse_text_calls(r["content"]):
        why = "wrote the call as text (the brain would still run it)"
    r["grade"] = {"valid": valid, "why": why, "called": names}
    return r["grade"]


def run(a) -> Path:
    llm, tools, images = load_brain()
    model = a.model or llm.model_name()
    key = "" if a.no_key else llm._api_key()
    eng = Engine(a.base_url or llm.M["base_url"], model, key, llm, tools)
    want = set(a.sections.split(",")) if a.sections else set(SECTIONS)
    rng = random.Random(1234)
    stamp = "\n\n" + llm._stamp(time.time())
    system = {"role": "system", "content": llm._system_message()["content"]}
    say = lambda s: print(s, flush=True)  # noqa: E731

    out = OUT_ROOT / f"{time.strftime('%Y%m%d-%H%M%S')}-{a.label}"
    out.mkdir(mode=0o700, parents=True)
    os.chmod(OUT_ROOT, 0o700)
    results = {"label": a.label, "model": model, "base_url": eng.base, "started": time.time(),
               "health_before": eng.health(), "prefix_chars": len(system["content"]), "tools": len(eng.schemas)}
    sampler = Sampler(a.unit, a.system_unit)
    sampler.start()
    grades: dict[str, list] = {}

    def user(text: str) -> dict:
        return {"role": "user", "content": text + stamp}

    if "load" in want:
        say("load: first request (loads the model if her engine is asleep)")
        eng.request("load", [system, user("Hi! One short sentence please.")], max_tokens=40)
    if "short" in want:
        say("short: a warm short turn")
        for q in ["How's it going? One sentence.", "Say something nice in one sentence.",
                  "What's a good name for a cat? One sentence."]:
            eng.request("short", [system, user(q)], max_tokens=40)

    convo = base_conversation(rng, a.base_chars)
    if "cold" in want or "warm" in want or "growth" in want:
        nonce = {"role": "system", "content": f"[bench run {os.urandom(4).hex()}]\n" + system["content"]}
        say(f"cold: a fresh conversation of ~{a.base_chars // 2700}k tokens plus her prefix (nothing cached)")
        msgs = [nonce] + convo + [user("Write about 150 words summarizing the bread notes so far.")]
        r = eng.request("cold", msgs, max_tokens=300, use_tools=False if a.no_tools_long else True)
        msgs += [{"role": "assistant", "content": r["content"] or "OK."}]
        say("warm: one more message in it (recall at ~10k)")
        msgs.append(user("Quick check from earlier, answer from our chat with no tools: what's the shed lock code?"))
        r = eng.request("warm", msgs, max_tokens=60)
        grades["recall_10k_shed"] = ["4719" in r["content"]]
        msgs.append({"role": "assistant", "content": r["content"] or "OK."})
        if "growth" in want:
            say("growth: 10 turns of ~2k tokens each, with an in-context question each turn")
            g = []
            for t in range(1, 11):
                text, longest = growth_batch(rng, t)
                msgs.append(user(text))
                r = eng.request("growth", msgs, max_tokens=120)
                g.append(longest.lower() in r["content"].lower())
                msgs.append({"role": "assistant", "content": r["content"] or "OK."})
                say(f"  turn {t}: prompt {r['prompt_tokens']} tok, first word {r['ttft'] or 0:.2f} s, "
                    f"{'right' if g[-1] else 'WRONG'}")
            grades["growth_in_context"] = g
            msgs.append(user("From the very start of our chat, no tools: what's the shed lock code, and what's my "
                             "cousin's cat called? One sentence."))
            r = eng.request("recall", msgs, max_tokens=60)
            grades["recall_deep_shed"] = ["4719" in r["content"]]
            grades["recall_deep_cat"] = ["biscuit" in r["content"].lower()]

    if "tools" in want:
        say("tools: 20 requests, first round only (nothing is run)")
        tg = []
        for text, right, ok_alt in TOOL_CASES[: a.limit or None]:
            r = eng.request("tools", [system, user(text)], max_tokens=400, keep=text)
            valid = grade_tool(eng, r, right, ok_alt)["valid"]
            tg.append(valid)
        grades["tools_valid"] = tg
        grades["tools_right_tool"] = [r["grade"]["why"] == "right tool" for r in eng.records if r["section"] == "tools"]

    if "photo" in want:
        say("photo: a synthetic picture (red circle, the number 47)")
        r = eng.request("photo", [system, photo_message(images, stamp)], max_tokens=200)
        c = r["content"].lower()
        grades["photo"] = [("47" in c or re.search(r"forty[\s-]seven", c) is not None) and "red" in c
                           and "circle" in c]

    if "quiz" in want:
        say("quiz: 15 questions, temperature 0")
        qg = []
        for q, check in QUIZ[: a.limit or None]:
            r = eng.request("quiz", [system, user(q + QUIZ_SUFFIX)], max_tokens=400, temperature=0, keep=q)
            ok = bool(r["content"]) and not r["tool_calls"] and check(r["content"])
            r["grade"] = {"right": ok, "used_tool": bool(r["tool_calls"])}
            qg.append(ok)
        grades["quiz"] = qg

    if "persona" in want:
        say("persona: 5 prompts for you to judge")
        for p in PERSONA[: a.limit or None]:
            eng.request("persona", [system, user(p)], max_tokens=350, keep=p)

    results["resources"] = sampler.finish()
    results["health_after"] = eng.health()
    results["grades"] = grades
    results["summary"] = summarize(eng.records, grades)
    results["records"] = [{k: v for k, v in r.items() if k != "content"} | {"chars": len(r["content"])}
                          for r in eng.records]
    write_private(out / "results.json", json.dumps(results, indent=1, default=str))
    write_private(out / "replies.md", replies_md(a.label, model, eng.records))
    return out


def write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def _med(xs):
    xs = sorted(x for x in xs if x is not None)
    return xs[len(xs) // 2] if xs else None


def summarize(records: list[dict], grades: dict) -> dict:
    by = lambda s: [r for r in records if r["section"] == s]  # noqa: E731
    s: dict = {"errors": sum(1 for r in records if r["error"])}
    for sec in ("load", "cold", "warm", "photo", "recall"):
        rs = by(sec)
        if rs:
            s[f"{sec}_ttft_s"] = rs[0]["ttft"]
            s[f"{sec}_prompt_tokens"] = rs[0]["prompt_tokens"]
    if by("cold") and by("cold")[0]["ttft"] and by("cold")[0]["prompt_tokens"]:
        r = by("cold")[0]
        s["cold_prompt_tps_client"] = r["prompt_tokens"] / r["ttft"]
        s["cold_prompt_tps_engine"] = r["engine_prompt_tps"]
    s["short_ttft_median_s"] = _med([r["ttft"] for r in by("short")])
    s["tools_ttft_median_s"] = _med([r["ttft"] for r in by("tools")])
    s["growth_ttft_median_s"] = _med([r["ttft"] for r in by("growth")])
    s["growth_ttft_max_s"] = max((r["ttft"] or 0 for r in by("growth")), default=None)
    s["growth_final_prompt_tokens"] = max((r["prompt_tokens"] or 0 for r in by("growth") + by("recall")), default=None)
    long_gen = [r for r in records if r["gen_tps"] and (r["completion_tokens"] or 0) >= 50]
    if long_gen:
        toks = sum(r["completion_tokens"] - 1 for r in long_gen)
        secs = sum(r["total"] - r["ttft"] for r in long_gen)
        s["gen_tps_aggregate"] = toks / secs if secs else None
        s["gen_tps_median"] = _med([r["gen_tps"] for r in long_gen])
    s["buffered_replies"] = sum(1 for r in records if r.get("buffered"))
    acc = [r["draft_accept"] for r in records if r.get("draft_accept") is not None]
    s["draft_accept_median"] = _med(acc)
    for k, v in grades.items():
        s[f"grade_{k}"] = f"{sum(v)}/{len(v)}"
    return s


def replies_md(label: str, model: str, records: list[dict]) -> str:
    lines = [f"# Bench replies: {label}", "", f"Model: `{model}`. Synthetic prompts only.", ""]
    for sec in ("persona", "quiz", "tools", "photo", "warm", "recall", "cold"):
        rs = [r for r in records if r["section"] == sec]
        if not rs:
            continue
        lines += [f"## {sec}", ""]
        for r in rs:
            if r["keep"]:
                lines.append(f"**Prompt:** {r['keep']}")
            if r.get("grade"):
                lines.append(f"*Grade:* `{json.dumps(r['grade'])}`")
            if r["tool_calls"]:
                lines.append("*Tool calls:* " + ", ".join(f"`{c['name']}({c['arguments'][:200]})`"
                                                         for c in r["tool_calls"]))
            if r["error"]:
                lines.append(f"*Error:* {r['error']}")
            lines += ["", r["content"] or "_(no text)_", "", "---", ""]
    return "\n".join(lines)


# ---------- comparing runs ----------

ROWS = [
    ("First request (incl. model load if asleep), s", "load_ttft_s", "{:.1f}"),
    ("Short turn, first word (median), s", "short_ttft_median_s", "{:.2f}"),
    ("Cold conversation (~15k + her prefix), first word, s", "cold_ttft_s", "{:.1f}"),
    ("  prompt tokens", "cold_prompt_tokens", "{}"),
    ("  prompt reading, tok/s (client)", "cold_prompt_tps_client", "{:.0f}"),
    ("Warm turn in it, first word, s", "warm_ttft_s", "{:.2f}"),
    ("Growth turns (+~2k each), first word median, s", "growth_ttft_median_s", "{:.2f}"),
    ("  worst growth turn, s", "growth_ttft_max_s", "{:.2f}"),
    ("  final prompt tokens", "growth_final_prompt_tokens", "{}"),
    ("Tool request, first word (median), s", "tools_ttft_median_s", "{:.2f}"),
    ("Photo turn, first word, s", "photo_ttft_s", "{:.1f}"),
    ("Generation, tok/s (aggregate)", "gen_tps_aggregate", "{:.0f}"),
    ("MTP drafts accepted (median)", "draft_accept_median", "{:.0%}"),
    ("Tool calls valid", "grade_tools_valid", "{}"),
    ("  of which the best tool", "grade_tools_right_tool", "{}"),
    ("Photo understood", "grade_photo", "{}"),
    ("Quiz right", "grade_quiz", "{}"),
    ("In-context reading (growth)", "grade_growth_in_context", "{}"),
    ("Recall at ~10k (shed code)", "grade_recall_10k_shed", "{}"),
    ("Recall from the start at ~30k (shed code)", "grade_recall_deep_shed", "{}"),
    ("Recall from the middle at ~30k (cat)", "grade_recall_deep_cat", "{}"),
    ("Errors", "errors", "{}"),
    ("Replies delivered all at once (speed not measurable)", "buffered_replies", "{}"),
]


def compare(dirs: list[str]) -> None:
    runs = [json.loads((Path(d) / "results.json").read_text()) for d in dirs]
    w = max(len(r[0]) for r in ROWS) + 2
    cols = [r["label"][:22] for r in runs]
    print("".ljust(w) + "".join(c.rjust(24) for c in cols))
    for title, key, fmt in ROWS:
        cells = []
        for r in runs:
            v = r["summary"].get(key)
            try:
                cells.append(fmt.format(v) if v is not None else "-")
            except (ValueError, TypeError):
                cells.append(str(v))
        print(title.ljust(w) + "".join(c.rjust(24) for c in cells))
    for title, key in [("Peak VRAM, MiB", "vram_peak_mib"), ("Engine memory peak (incl. page cache), GiB",
                                                             "unit_mem_peak_since_start_gib")]:
        print(title.ljust(w) + "".join(str(r["resources"].get(key, "-")).rjust(24) for r in runs))


def main() -> int:
    ap = argparse.ArgumentParser(description="Benchmark her model engine on her own workload (synthetic prompts).")
    ap.add_argument("--label", help="a short name for this run (folder name)")
    ap.add_argument("--base-url", help="OpenAI-compatible endpoint (default: [model] base_url)")
    ap.add_argument("--model", help="model name to send (default: what her engine runs, engine.json)")
    ap.add_argument("--no-key", action="store_true", help="send no API key (Ollama)")
    ap.add_argument("--unit", default="cerys-engine.service", help="systemd unit to watch for memory")
    ap.add_argument("--system-unit", action="store_true", help="--unit is a system unit (ollama.service)")
    ap.add_argument("--sections", help="comma-separated subset of: " + ",".join(SECTIONS))
    ap.add_argument("--limit", type=int, help="only the first N tool/quiz/persona prompts (a quick try)")
    ap.add_argument("--base-chars", type=int, default=40000,
                    help="size of the cold conversation (this number-dense text is ~2.7 chars/token)")
    ap.add_argument("--no-tools-long", action="store_true", help="send no tool list with the cold request")
    ap.add_argument("--compare", nargs="+", metavar="DIR", help="compare finished runs")
    a = ap.parse_args()
    if a.compare:
        compare(a.compare)
        return 0
    if not a.label or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", a.label):
        ap.error("--label is required (letters, digits, . _ -)")
    out = run(a)
    res = json.loads((out / "results.json").read_text())
    print(f"\nresults: {out}")
    for k, v in res["summary"].items():
        print(f"  {k}: {round(v, 2) if isinstance(v, float) else v}")
    print("  resources:", res["resources"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
