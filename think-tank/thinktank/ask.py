"""Ask: any question, any niche, or a situation to get out of. Not a research run on an industry, and not only for ideas that make money.

  understand  what the owner really wants, what winning looks like, the limits, the obvious answers (set aside), niche viewpoints, what decides
  search      only if the web would help, and only the searches the owner approved, word for word
  think       six ways of thinking, each from its own viewpoint; each sees what is taken
  attack      the strongest reason that each one fails, what it gets wrong, whether it breaks a limit
  improve     the survivors answer their critic; the two best are joined into one more
  judge       twice, in shuffled order, on the criteria of this question
  answer      what the think tank would do, plan B, what to avoid, what to find out

Everything stays on this computer (thinktank/privacy.py): it refuses to run on a model somewhere else. About Cerys Desktop, it reads Cerys Desktop's own documents
first (thinktank/knowledge.py). The ideas land in the same place as those of a run, so the Council can take them up.
"""

from __future__ import annotations

import random
import re
from typing import Any

from . import knowledge, store
from .config import ROLE_KEYS
from .llm import Budget, BudgetExceeded, LLMError
from .pipeline import Pipeline, fill_prompt, prompt_text, validate_list
from .privacy import stays_here_problem
from .report import render_ask
from .utils import clamp_number, clean_text, domain_of, jaccard, safe_http_url, text_similarity, today_iso

STAGES = [
    {"key": "understand", "label": "Understand"},
    {"key": "search", "label": "Search"},
    {"key": "think", "label": "Think"},
    {"key": "attack", "label": "Attack"},
    {"key": "improve", "label": "Improve"},
    {"key": "judge", "label": "Judge"},
    {"key": "answer", "label": "Answer"},
    {"key": "report", "label": "Save"},
]
KINDS = ("auto", "ideas", "scenario")
FOR = {"ideas": ("inside", "strip", "invert", "borrow", "rules", "small"), "scenario": ("solid", "sides", "invert", "rules", "inside", "small")}
AGAIN = {"ideas": ("borrow", "invert", "solid"), "scenario": ("solid", "sides", "small")}          # the second round, with what the first one got wrong
MIN_QUESTION, MAX_QUESTION, MAX_LIMITS = 8, 6000, 1000

# Ways of thinking. Each forces a different first move, which is what keeps one model from giving the same answer six times.
METHODS = [
    ("strip", "Strip it down", "Forget how this is normally done. List what physically, legally and humanly HAS to be true for the great outcome, and what is only habit. Rebuild from the first list alone."),
    ("invert", "Turn it round", "Work out how to guarantee the worst outcome. Then reverse each step. Look for the limit everybody complains about and make it the thing that does the work."),
    ("borrow", "Borrow it", "Find a completely different field that solved the same underlying problem: nature, a kitchen, a stage, a harbour, an old craft, a sport, a hospital. Name the real mechanism there, then carry it over."),
    ("rules", "Change the game", "Don't play this better: change what is being played. Move the timing, the place, who decides, who pays, what counts, or what happens by default."),
    ("solid", "Do the known thing right", "Take what a very good professional would advise here and make it sharper than most people ever do it: the exact order, the timing, the wording, the one detail that decides whether it works."),
    ("inside", "Know the trade", "Think like somebody who has done exactly this for twenty years. Use the workaround, the back door or the dull detail that outsiders don't know about."),
    ("small", "Small and odd", "The smallest, cheapest and strangest thing that could shift this within a week, with only what is already there."),
]
METHODS.append(("sides", "Every side at once", "Take the seat of each person involved in turn. What do they want, what are they afraid of, what can't they say aloud? Find the move that gives one of them what they want and gets the owner out."))


def clean_question(value: object) -> str:
    text = re.sub(r"[^\S\n]+", " ", re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", str(value or ""))).strip()
    if len(text) < MIN_QUESTION:
        raise ValueError("ask something (at least a few words)")
    if len(text) > MAX_QUESTION:
        raise ValueError(f"a question is at most {MAX_QUESTION} characters")
    return text


def short(question: str) -> str:
    return clean_text(question.splitlines()[0], 100)


def problem(config: dict[str, Any]) -> str:
    """Why this can't run now, or empty."""
    return stays_here_problem(config, roles=ROLE_KEYS)


def _texts(value: Any, n: int, cap: int = 220) -> list[str]:
    items = value if isinstance(value, list) else [value] if isinstance(value, str) else []
    return [t for t in (clean_text(x if not isinstance(x, dict) else " ".join(str(v) for v in x.values()), cap) for x in items) if t][:n]


def _bullets(items: list[str], none: str = "(none)") -> str:
    return "\n".join(f"- {x}" for x in items) or none


def _key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:28]


def _validate_frame(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict) or not data.get("goal"):
        raise ValueError("missing goal")
    return data


class Ask(Pipeline):
    private = True

    def __init__(self, run_id: str, question: str, config: dict[str, Any], secrets: dict[str, str] | None = None, *, kind: str = "auto", limits: str = "",
                 about_app: bool | None = None, **kw: Any) -> None:
        if why := problem(config):
            raise ValueError(why)                        # before anything is read or sent
        self.question = clean_question(question)
        self.limits = clean_text(limits, MAX_LIMITS)
        self.kind = kind if kind in KINDS else "auto"
        self.about_app = knowledge.about(f"{self.question} {self.limits}") if about_app is None else bool(about_app)
        super().__init__(run_id, short(self.question), config, secrets, **kw)
        self.stages = STAGES
        ask = config.get("ask") or {}
        self.client.budget = Budget(ask.get("max_llm_calls", 40), ask.get("max_tokens", 260000), stop=self.stop)
        self.keep = int(ask.get("keep") or 5)
        self.effort = "low" if ask.get("deep", True) else ""
        self.frame: dict[str, Any] = {}
        self.facts: list[dict[str, Any]] = []
        self.answer: dict[str, Any] = {}
        self.best: list[dict[str, Any]] = []
        self.approved: list[str] = []
        self.known = ""
        self.read: list[str] = []

    # ---------- helpers ----------

    def _json(self, prompt: str, role: str, validator: Any, temperature: float, purpose: str, effort: str = "", **values: Any) -> Any:
        messages = [{"role": "user", "content": fill_prompt(prompt_text(prompt), **values)}]
        if effort:
            try:
                return self.client.chat_json(messages, role=role, validator=validator, temperature=temperature, purpose=purpose, effort=effort, retries=0)[0]
            except BudgetExceeded:
                raise
            except LLMError:                           # it thought so long that no answer came: straight to the answer then
                self._log("Thought too long about that; answering directly.", "warn")
        return self.client.chat_json(messages, role=role, validator=validator, temperature=temperature, purpose=purpose)[0]

    def _known(self) -> str:
        parts = [self.known] if self.known else []
        if self.facts:
            parts.append("FROM THE WEB (searches the owner approved):\n" + "\n".join(f"- {f['fact']} [{', '.join(f['source_ids'])}]" for f in self.facts))
        return "\n\n".join(parts).replace("KNOWN>>>", "KNOWN> >>") or "(nothing special: use what you know, and say what you aren't sure of)"

    def _common(self) -> dict[str, str]:
        return {"question": self.question, "goal": self.frame["goal"], "winning": self.frame["winning"], "limits": _bullets(self.frame["limits"], "(none given)"),
                "strengths": "; ".join(self.frame["strengths"]) or "-",
                "known": self._known()}

    def _blocks(self, ideas: list[dict[str, Any]], *, critic: bool = False) -> str:
        out = []
        for i in ideas:
            d = i["details"]
            text = f"[{i['id']}] {i['title']}\nWhat is done: {i['solution']}\nWhy it works: {i['problem']}\nFirst step: {d.get('first_step') or '-'}"
            if d.get("steps"):
                text += "\nSteps: " + "; ".join(d["steps"])
            if critic and i["critic"]:
                c = i["critic"]
                text += "\nThe critic: " + " ".join(x for x in (c.get("notes"), f"Wrong: {c['wrong']}" if c.get("wrong") else "",
                                                               f"Exists: {c['exists']}" if c.get("exists") else "", f"Suggested: {c['fix']}" if c.get("fix") else "") if x)
            out.append(text)
        return "\n\n".join(out)

    def _save_ask(self) -> None:
        try:
            store.update_run(self.run_id, ask={"question": self.question, "limits": self.limits, "kind": self.frame.get("kind") or self.kind,
                                               "about_app": self.about_app, "read": self.read, "frame": {k: v for k, v in self.frame.items() if k != "searches"},
                                               "searches": self.approved, "facts": self.facts, "answer": self.answer})
        except Exception as exc:
            self._log(f"Could not save the question: {clean_text(exc, 120)}", "warn")

    # ---------- stages ----------

    def _work(self) -> None:
        self._understand()
        self._look_up()
        self._begin_stage("think")
        self._think(FOR[self.frame["kind"]])
        self._finish_stage()
        self._begin_stage("attack")
        self._attack(self.ideas)
        if len(self.best) < 3 and self.ideas:
            self._log(f"Only {len(self.best)} survived. Thinking again, with what the critic said.")
            before = len(self.ideas)
            self._think(AGAIN[self.frame["kind"]], again=True)
            self._attack(self.ideas[before:])
        self._finish_stage()
        self._improve_best()
        self._judge()
        self._say()

    def _understand(self) -> None:
        self._begin_stage("understand")
        if self.about_app:
            self.known = knowledge.brief(f"{self.question} {self.limits}")
            self.read = knowledge.summary(f"{self.question} {self.limits}")["documents"]
            self._log("Read about Cerys Desktop: " + (", ".join(self.read) or "what it knows of itself") + ".")
        memory = self._remember(f"{self.question} {self.limits}")
        if memory != "(none)":
            self.known = (self.known + "\n\nIDEAS IT HAD BEFORE (don't give them again; learn from what became of them):\n" + memory).strip()
        self._log("Working out what this is really about...")
        raw = self._json("ask_frame", "forecaster", _validate_frame, 0.4, "understand", today=today_iso(), question=self.question,
                         limits=self.limits or "(none)", known=self._known(), searches=min(5, int(self.config["search"].get("max_queries") or 5)))
        kind = self.kind if self.kind != "auto" else "scenario" if "scenario" in str(raw.get("kind")).lower() else "ideas"
        criteria = []
        for c in raw.get("criteria") if isinstance(raw.get("criteria"), list) else []:
            name = clean_text(c.get("name") if isinstance(c, dict) else c, 40)
            if name and _key(name) and _key(name) not in {x["key"] for x in criteria} | {"id", "because", "originality", "really_works"}:
                criteria.append({"key": _key(name), "name": name, "question": clean_text(c.get("question") if isinstance(c, dict) else "", 200),
                                 "weight": clamp_number(c.get("weight") if isinstance(c, dict) else 2, 1, 3, 2)})
        criteria = [{"key": "really_works", "name": "Really works", "question": "If the owner does exactly this, does it get them there in the real world, and could they do it with what they have?", "weight": 3}] \
            + criteria[:3]
        criteria.append({"key": "originality", "name": "Originality", "question": "Is it something a good professional would NOT have thought of?", "weight": 2})
        angles = [{"name": clean_text(a.get("name"), 90), "sees": clean_text(a.get("sees") or a.get("view"), 220)}
                  for a in (raw.get("angles") if isinstance(raw.get("angles"), list) else []) if isinstance(a, dict) and a.get("name")][:6]
        self.frame = {"kind": kind, "title": clean_text(raw.get("title"), 90) or self.industry, "goal": clean_text(raw.get("goal"), 400),
                      "winning": clean_text(raw.get("winning"), 400) or clean_text(raw.get("goal"), 400),
                      "limits": _texts(([self.limits] if self.limits else []) + _texts(raw.get("limits"), 8), 8, 400), "strengths": _texts(raw.get("strengths"), 6), "assumptions": _texts(raw.get("assumptions"), 6),
                      "obvious": _texts(raw.get("obvious"), 10, 160), "unknowns": _texts(raw.get("unknowns"), 6),
                      "people": [p for p in ({"who": clean_text(p.get("who"), 80), "wants": clean_text(p.get("wants"), 200)}
                                             for p in (raw.get("people") if isinstance(raw.get("people"), list) else []) if isinstance(p, dict)) if p["who"]][:6],
                      "angles": angles, "criteria": criteria, "searches": _texts(raw.get("searches"), 5, 150)}
        self._log(f"The goal: {self.frame['goal']}")
        self._save_ask()
        self._finish_stage()

    def _look_up(self) -> None:
        self._begin_stage("search")
        queries = [q for q in self.frame["searches"] if q]
        if not queries:
            self._log("The web wouldn't help here: nothing to search.")
            self._finish_stage()
            return
        self.approved = self._approved(queries, "General facts that would make the answers better", f"{self.question} {self.limits}")
        pages: list[dict[str, Any]] = []
        for n, query in enumerate(self.approved):
            try:
                results = self.search.search(query, max_results=4)
            except Exception as exc:
                self._log(f"Search failed for '{query}': {clean_text(exc, 140)}", "warn")
                continue
            for r in results:
                url = safe_http_url(r.get("url", ""))
                if url and url not in {p["url"] for p in pages} and self.search.is_fetchable(url):
                    pages.append({"url": url, "title": r.get("title", ""), "snippet": r.get("snippet", ""), "query": query})
            self._set_progress(0.4 * (n + 1) / len(self.approved))
        # one page of every search first, then the rest
        order = sorted(range(len(pages)), key=lambda i: ([p["query"] for p in pages[:i]].count(pages[i]["query"]), i))
        for n, page in enumerate([pages[i] for i in order][:8], start=1):
            got = self.search.fetch(page["url"])
            text = got.get("text") if got.get("ok") else page["snippet"]
            if text:
                source = {"id": f"S{n}", "title": clean_text(got.get("title") or page["title"], 200), "url": page["url"], "domain": domain_of(page["url"]),
                          "snippet": clean_text(page["snippet"], 320), "fetched": bool(got.get("ok")), "text": text, "text_chars": len(text), "error": ""}
                self.sources.append(source)
                self.source_by_id[source["id"]] = source
            self._set_progress(0.4 + 0.05 * n)
        if self.sources:
            store.add_sources(self.run_id, [{k: s.get(k) for k in ("id", "title", "url", "domain", "snippet", "fetched", "text_chars", "error")} for s in self.sources])
            for start in range(0, len(self.sources), 4):
                try:
                    data = self._json("ask_facts", "scout", validate_list("facts"), 0.1, "read the pages", goal=self.frame["goal"], count=6,
                                      sources=self._format_sources(self.sources[start:start + 4]))
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    self._log(f"Some pages couldn't be read: {clean_text(exc, 140)}", "warn")
                    continue
                for raw in data["facts"]:
                    ids = [s for s in re.findall(r"S\d+", str(raw.get("source_ids") or raw.get("source") or "")) if s in self.source_by_id]
                    fact = clean_text(raw.get("fact"), 320)
                    if fact and ids and not any(jaccard(fact, f["fact"]) > 0.6 for f in self.facts):
                        self.facts.append({"fact": fact, "source_ids": ids, "url": self.source_by_id[ids[0]]["url"]})
            self._log(f"Took {len(self.facts)} fact(s) from {len(self.sources)} page(s).")
        self._finish_stage()

    def _think(self, ways: tuple[str, ...], again: bool = False) -> None:
        methods = [next(m for m in METHODS if m[0] == key) for key in ways]
        failed = ""
        if again:
            worst = [i for i in self.ideas if i["critic"].get("verdict") == "drop"]
            failed = ("\nTHESE FAILED, AND WHY. Don't make the same mistake in other words:\n"
                      + _bullets([f"{i['title']}: {i['critic'].get('wrong') or i['critic'].get('notes') or i['critic'].get('breaks')}" for i in worst][:10]) + "\n")
        angles = self.frame["angles"] or [{"name": "somebody who has dealt with exactly this", "sees": "what really happens"}]
        people = "; ".join(f"{p['who']}: {p['wants']}" for p in self.frame["people"])
        everybody = list(self.frame["obvious"])
        for n, (key, label, how) in enumerate(methods):
            angle = angles[(n + (3 if again else 0)) % len(angles)]
            self._log(f"{label}, as {angle['name']}...")
            taken = [i["title"] for i in self.ideas]
            try:
                data = self._json("ask_think", "inventor", validate_list("ideas", require_nonempty=True), 0.8, f"think {key}", self.effort, **self._common(), angle=angle["name"],
                                  sees=angle["sees"], assumptions="; ".join(self.frame["assumptions"]) or "-", people=f"Who is involved: {people}" if people else "",
                                  obvious=_bullets(everybody), failed=failed,
                                  obvious_rule="do one of these far better than usual, or go beyond them." if key == "solid" else "go beyond it.", taken=_bullets(taken, "(none yet)"), method=f"{label}. {how}", count=3)
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"{label} gave nothing usable: {clean_text(exc, 140)}", "warn")
                continue
            got = 0
            for raw in data["ideas"][:4]:
                idea = self._idea(raw, key, angle["name"])
                if idea is None or self._same(idea) or self._known_already(idea["title"]) or (key != "solid" and any(text_similarity(idea["title"], o) >= 0.8 for o in everybody)):
                    continue
                idea["id"] = f"I{len(self.ideas) + 1}"
                self.ideas.append(idea)
                got += 1
            self._log(f"  {got} new answer(s).")
            self._set_progress((n + 1) / len(methods) if not again else 0.5 + 0.25 * (n + 1) / len(methods))
        if not self.ideas:
            self.notes.append("No usable answers came back. Try the question in other words.")

    def _same(self, idea: dict[str, Any]) -> bool:
        return any(text_similarity(idea["title"], x["title"]) >= 0.72 or jaccard(idea["solution"], x["solution"]) >= 0.5 for x in self.ideas)

    def _idea(self, raw: Any, method: str, angle: str) -> dict[str, Any] | None:
        title, move = clean_text(raw.get("title"), 140), clean_text(raw.get("move") or raw.get("solution"), 900)
        if not title or len(move) < 20:
            return None
        return {"title": title, "problem": clean_text(raw.get("why"), 500), "who_has_it": "", "solution": move, "software_angle": "", "why_now": "", "persona": method,
                "evidence_sids": [], "evidence": [], "critic": {}, "verdict": "", "competition_level": "", "scores": {}, "total_score": None, "rationale": "", "rank": None,
                "status": "pending", "details": {"ask": True, "angle": angle, "first_step": clean_text(raw.get("first_step"), 300), "steps": [],
                                                 "check": _texts(raw.get("check"), 3)}}

    def _attack(self, ideas: list[dict[str, Any]]) -> None:
        for start in range(0, len(ideas), 4):               # few enough to think about each within the cap
            batch = ideas[start:start + 4]
            self._log(f"Attacking {batch[0]['id']} to {batch[-1]['id']}...")
            try:
                data = self._json("ask_attack", "critic", validate_list("reviews", require_nonempty=True), 0.2, "attack", self.effort, **self._common(), ideas=self._blocks(batch))
                reviews = {str(r.get("id") or r.get("idea_id") or "").strip().upper(): r for r in data["reviews"]}
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"The critic failed: {clean_text(exc, 140)}", "warn")
                reviews = {}
            for idea in batch:
                r = reviews.get(idea["id"])
                if r is None:
                    idea["critic"], idea["_first"] = {"verdict": "keep", "notes": "Not checked by the critic.", "critic_failed": True}, 8.0
                    continue
                fresh, useful = clamp_number(r.get("fresh"), 0, 10, 5), clamp_number(r.get("useful"), 0, 10, 5)
                breaks = clean_text(r.get("breaks"), 160)
                breaks = "" if not self.frame["limits"] or breaks.lower().strip(" .") in ("", "none", "no", "n/a", "-") else breaks
                idea["critic"] = {"verdict": "drop" if breaks or useful < 3 or (fresh < 2.5 and idea["persona"] != "solid") else "keep", "notes": clean_text(r.get("flaw"), 400), "wrong": clean_text(r.get("wrong"), 240),
                                  "exists": clean_text(r.get("exists"), 160), "fresh": fresh, "useful": useful, "fix": clean_text(r.get("fix"), 320), "breaks": breaks,
                                  "failure_reasons": [f"Breaks a limit: {breaks}"] if breaks else []}
                idea["_first"] = fresh * 0.45 + useful * 0.55 - (1.5 if idea["critic"]["wrong"] else 0)
            self._set_progress(0.5 * min(1.0, (start + 4) / max(1, len(ideas))) + (0.5 if ideas is not self.ideas else 0.0))
        keep: list[dict[str, Any]] = []
        for idea in sorted((i for i in self.ideas if i["critic"].get("verdict") != "drop"), key=lambda i: -i["_first"]):
            if len(keep) < self.keep + 1 and sum(k["persona"] == idea["persona"] for k in keep) < 2:       # no single way of thinking takes over
                keep.append(idea)
        if len(keep) < 2 and ideas is not self.ideas:                       # still next to nothing: the best of them, with the critic's warning in plain sight
            rest = sorted((i for i in self.ideas if i not in keep and not i["critic"].get("breaks")), key=lambda i: -i["_first"])
            keep += rest[:3 - len(keep)]
            self.notes.append("The critic wasn't convinced by any of these. Read its objections first.")
        for idea in self.ideas:
            idea["verdict"], idea["status"] = ("keep", "survivor") if idea in keep else ("drop", "cut")
        self.best = keep
        self._log(f"{len(keep)} of {len(self.ideas)} answers survived.")

    def _improve_best(self) -> None:
        self._begin_stage("improve")
        batches = [self.best[i:i + 3] for i in range(0, len(self.best), 3)]
        for n, batch in enumerate(batches):
            join = n == 0 and len(batch) >= 2
            hybrid = ('\nThen add one more with the id "NEW": join the strongest parts of two of them into a single answer that is better than both. Leave it out if it would only be a list.'
                      if join else "")
            try:
                data = self._json("ask_improve", "inventor", validate_list("ideas", require_nonempty=True), 0.6, "improve", **self._common(),
                                  ideas=self._blocks(batch, critic=True), hybrid=hybrid)
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"Some answers weren't improved: {clean_text(exc, 140)}", "warn")
                continue
            by_id = {i["id"]: i for i in batch}
            for raw in data["ideas"]:
                iid = str(raw.get("id") or "").strip().upper()
                idea = by_id.pop(iid, None)
                if idea is None:
                    if iid != "NEW" or not join or (idea := self._idea(raw, "joined", "two answers joined")) is None:
                        continue
                    join = False
                    idea.update(id=f"I{len(self.ideas) + 1}", verdict="keep", status="survivor")
                    self.ideas.append(idea)
                    self.best.append(idea)
                move = clean_text(raw.get("move"), 900)
                if len(move) >= 20:
                    idea["solution"], idea["problem"] = move, clean_text(raw.get("why"), 500) or idea["problem"]
                    idea["title"] = clean_text(raw.get("title"), 140) or idea["title"]
                steps = _texts(raw.get("steps"), 5, 500)
                idea["details"].update(steps=steps, first_step=steps[0] if steps else idea["details"]["first_step"], risk=clean_text(raw.get("risk"), 300),
                                       stop_if=clean_text(raw.get("stop_if"), 300), check=_texts(raw.get("check"), 4))
            self._set_progress((n + 1) / len(batches))
        self._finish_stage()

    def _judge(self) -> None:
        self._begin_stage("judge")
        if not self.best:
            self.notes.append("No answer survived the critic.")
            self._finish_stage()
            return
        criteria = self.frame["criteria"]
        text = "\n".join(f"- {c['key']}: {c['name']}. {c['question']}" for c in criteria)
        keys = ",".join(f'"{c["key"]}":0' for c in criteria)
        order = random.Random(self.run_id).sample(self.best, len(self.best))
        marks: dict[str, list[dict[str, Any]]] = {i["id"]: [] for i in self.best}
        for look, batch in enumerate((order, order[::-1])):                # a judge favours what it reads first, so it looks twice
            try:
                data = self._json("ask_judge", "judge", validate_list("scores", require_nonempty=True), 0.1, f"judge {look + 1}", self.effort, question=self.question,
                                  winning=self.frame["winning"], limits=_bullets(self.frame["limits"]), criteria=text, keys=keys, ideas=self._blocks(batch, critic=False))
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"A judge failed: {clean_text(exc, 140)}", "warn")
                continue
            for raw in data["scores"]:
                iid = str(raw.get("id") or raw.get("idea_id") or "").strip().upper()
                if iid in marks and len(marks[iid]) <= look and any(c["key"] in raw for c in criteria):
                    marks[iid].append(raw)
            self._set_progress((look + 1) / 2)
        weight = sum(c["weight"] for c in criteria)
        for idea in self.best:
            looks = marks[idea["id"]]
            if not looks:
                continue
            idea["scores"] = {c["key"]: round(sum(clamp_number(m.get(c["key"]), 0, 10, 0) for m in looks) / len(looks), 1) for c in criteria}
            idea["total_score"] = round(sum(idea["scores"][c["key"]] * c["weight"] for c in criteria) / weight, 2)
            idea["rationale"] = clean_text(looks[0].get("because"), 400)
            totals = [sum(clamp_number(m.get(c["key"]), 0, 10, 0) * c["weight"] for c in criteria) / weight for m in looks]
            idea["details"]["split"] = max(totals) - min(totals) >= 2
        self.best.sort(key=lambda i: -(i["total_score"] or 0))
        for n, idea in enumerate(self.best, start=1):
            idea["rank"], idea["status"] = n, "top" if n <= self.keep else "survivor"
            self._log(f"  #{n} {idea['title']}" + (f": {idea['total_score']:.1f}/10" if idea["total_score"] is not None else ""))
        self._finish_stage()

    def _say(self) -> None:
        self._begin_stage("answer")
        if self.best:
            top = self.best[:self.keep]
            scored = "\n\n".join(f"{self._blocks([i], critic=True)}\nScore: {i['total_score']}" + (f"\nRisk: {i['details']['risk']}" if i["details"].get("risk") else "") for i in top)
            try:
                raw = self._json("ask_answer", "judge", lambda d: d if isinstance(d, dict) and d.get("answer") else (_ for _ in ()).throw(ValueError("missing answer")), 0.3,
                                 "answer", self.effort, question=self.question, winning=self.frame["winning"], limits=_bullets(self.frame["limits"]), ideas=scored,
                                 unknowns="; ".join(self.frame["unknowns"]) or "-", obvious="; ".join(self.frame["obvious"]) or "-",
                                 strengths="; ".join(self.frame["strengths"]) or "-")
                pick = next((i for i in top if i["id"] == str(raw.get("pick") or "").strip().upper()), top[0])
                sure = raw.get("sure") if isinstance(raw.get("sure"), dict) else {"level": raw.get("sure")}
                level = str(sure.get("level") or "").lower()

                def named(text: str) -> str:                       # "I7" means nothing to the owner
                    titles = {i["id"]: i["title"] for i in self.ideas}
                    return re.sub(r"\[?\b(I\d+)\b\]?", lambda m: f"“{titles[m[1]]}”" if m[1] in titles else m[0], text)
                self.answer = {"answer": named(clean_text(raw.get("answer"), 1200)), "pick": pick["title"], "next": [named(t) for t in _texts(raw.get("next"), 5, 500)],
                               "basics": [named(t) for t in _texts(raw.get("basics"), 3, 300)], "plan_b": named(clean_text(raw.get("plan_b"), 700)), "avoid": [named(t) for t in _texts(raw.get("avoid"), 3, 300)],
                               "find_out": [named(t) for t in _texts(raw.get("find_out"), 3, 300)],
                               "sure": level if level in ("low", "medium", "high") else "", "sure_why": named(clean_text(sure.get("why"), 200))}
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"No closing answer: {clean_text(exc, 140)}", "warn")
        self._finish_stage()

    def _stage_report(self) -> None:
        for n, idea in enumerate(self.ideas, start=1):                # stopped halfway: what there is, in the order it came
            if idea["status"] == "pending":
                idea.update(status="survivor", verdict="keep", rank=n)
        self._save_ask()
        super()._stage_report()

    def _render(self, ctx: dict[str, Any]) -> tuple[str, str]:
        return render_ask({**ctx, "question": self.question, "frame": self.frame, "answer": self.answer, "facts": self.facts, "searches": self.approved, "read": self.read})

    def _summary(self) -> dict[str, Any]:
        out = super()._summary()
        out.update(kind="ask", answer=clean_text(self.answer.get("answer"), 400), searches=len(self.approved))
        return out
