#!/usr/bin/env python3
"""AI Think Tank entry point.

Examples:
  python run.py --industry "developer tooling"     run the full pipeline once
  python run.py dashboard                          open the local dashboard
  python run.py --list-models                      list configured provider models
  python run.py --test-model                       test the configured model route
  python run.py --industry "developer tooling" --dry-run
  python run.py --industry "farming" --events      JSON lines on stdout (Cerys Desktop's Think Tank tab runs this)
  python run.py ask --question "..."               any question, or a situation to get out of (on this computer's models only)
  python run.py council --idea 12                  convene the council on idea 12 (the debate prints as it goes)
  python run.py council --motion "..." --events    JSON lines on stdout, gavel commands on stdin (see council.py)

A run stops cleanly on SIGTERM (and on Ctrl+C with --events): status partial, with a report from what it found.
"""

from __future__ import annotations

import argparse
import json
import secrets
import signal
import sys
import threading
from datetime import datetime

from thinktank import __version__, ask, council, runlock, store
from thinktank.config import (
    PROMPTS_DIR, PROVIDERS, REPORTS_DIR, ROLE_KEYS, all_role_routes, load_config,
    load_secrets, ensure_dirs,
)
from thinktank.llm import check_routes, list_models, test_model
from thinktank.pipeline import Pipeline, STAGES
from thinktank.privacy import Desk
from thinktank.utils import clean_text


def _print_routes(cfg: dict) -> None:
    for role, route in all_role_routes(cfg).items():
        print(f"  {role:<11} {route['provider']:<7} {route['model'] or '(no model)'}")


def _dashboard(args: argparse.Namespace) -> int:
    try:
        import uvicorn
        from thinktank.server import create_app
    except Exception as exc:
        print(f"Could not load dashboard dependencies: {exc}", file=sys.stderr)
        print("Install them with: uv pip install --python .venv/bin/python fastapi uvicorn httpx beautifulsoup4", file=sys.stderr)
        return 1
    host = args.host or "127.0.0.1"
    port = int(args.port or 8420)
    if host not in ("127.0.0.1", "localhost"):
        print("The dashboard has no login, so it only opens on this computer (127.0.0.1).", file=sys.stderr)
        return 2
    print(f"AI Think Tank dashboard: http://{host}:{port}")
    print("Only this computer can open it; press Ctrl+C to stop.")
    uvicorn.run(create_app(), host=host, port=port, log_level="warning")
    return 0


def _run(args: argparse.Namespace) -> int:
    ensure_dirs()
    cfg = load_config()
    industry = clean_text(args.industry or cfg["run"].get("default_industry") or "developer tooling", 100)
    if args.ideas:
        cfg["run"]["ideas_per_report"] = max(1, min(10, int(args.ideas)))

    if args.dry_run:
        print("AI Think Tank dry run (no network or model calls)")
        print(f"  version:        {__version__}")
        print(f"  industry:       {industry}")
        routes = all_role_routes(cfg)
        print("  role routes:")
        for role, route in routes.items():
            print(f"    {role:<11} {route['provider']:<7} {route['model'] or '(no model)'}")
        run_cfg = cfg["run"]
        print(f"  provider:       {cfg.get('provider')}")
        print(f"  search:         {cfg['search'].get('provider')} "
              f"(queries={cfg['search'].get('max_queries')}, pages={cfg['search'].get('max_pages')}, "
              f"signals={cfg['search'].get('max_signals')})")
        print(f"  ideas/report:   {run_cfg.get('ideas_per_report')} "
              f"(ideas per inventor={run_cfg.get('ideas_per_inventor')}, wildcard={run_cfg.get('include_wildcard')})")
        print(f"  caps:           {run_cfg.get('max_llm_calls')} model calls / {run_cfg.get('max_tokens')} tokens")
        print(f"  stages:         {' -> '.join(s['label'] for s in STAGES)}")
        missing = [p for p in ("scout_queries", "scout_extract", "forecaster", "inventor", "wildcard", "critic", "judge",
                               "council_seat", "council_turn", "council_verdict")
                   if not (PROMPTS_DIR / f"{p}.md").exists()]
        print(f"  prompts:        {'all present' if not missing else 'missing ' + ', '.join(missing)}")
        print(f"  reports dir:    {REPORTS_DIR}")
        return 0

    if args.events:
        return _run_events(args, cfg, industry)

    secrets_data = load_secrets()
    problem = check_routes(cfg, secrets_data)
    if problem:
        print(problem, file=sys.stderr)
        return 1
    routes = all_role_routes(cfg)
    store.init_db()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    stop = _stop_on_signals(signal.SIGTERM)
    try:
        with runlock.hold(run_id, industry, args.origin):
            store.create_run(run_id, industry, cfg.get("provider", "ollama"), routes)
            print(f"AI Think Tank run {run_id} — industry: {industry}")
            print("Models: " + ", ".join(f"{r}={x['provider']}/{x['model']}" for r, x in routes.items()))
            pipeline = Pipeline(run_id, industry, cfg, secrets_data, verbose=True, stop=stop, approver=_ask_in_terminal)
            result = pipeline.run()
    except runlock.RunBusy as exc:
        print(str(exc), file=sys.stderr)
        return 3
    summary = result.get("summary", {})
    print("")
    print(f"Status: {result.get('status')}")
    print(f"Signals: {summary.get('signals', 0)} · Predictions: {summary.get('predictions', 0)} · "
          f"Ideas: {summary.get('ideas', 0)} · Survivors: {summary.get('survivors', 0)}")
    if summary.get("top_ideas"):
        print("Top ideas:")
        for item in summary["top_ideas"]:
            score = item.get("score")
            score_text = f" — {score:.1f}/10" if isinstance(score, (int, float)) else ""
            print(f"  #{item.get('rank')} {item.get('title')}{score_text}")
    for note in result.get("notes", []):
        print(f"Note: {note}")
    if result.get("report_html"):
        print(f"Report: {REPORTS_DIR / result['report_html']}")
    if result.get("report_md"):
        print(f"Markdown: {REPORTS_DIR / result['report_md']}")
    print(f"Run data: data/runs/{run_id}.json")
    return 0 if result.get("status") != "failed" else 1


def _stop_on_signals(*signals: int) -> threading.Event:
    """A stop the pipeline checks between steps; the given signals set it (the run then ends cleanly, partial)."""
    stop = threading.Event()
    for sig in signals:
        signal.signal(sig, lambda *_: stop.set())
    return stop


def _ask_in_terminal(searches: list[dict], why: str) -> list[str]:
    """The searches it would like to do, word for word. Only what you say yes to goes out."""
    if not sys.stdin.isatty():
        return []
    print(f"\n{why}. These would go to a search engine, exactly like this:")
    for n, item in enumerate(searches, start=1):
        print(f"  {n}. {item['q']}" + (f"   (looks personal: {', '.join(item['flags'])})" if item.get("flags") else ""))
    try:
        said = input("Send which? [a]ll, numbers like 1,3, your own words, or Enter for none: ").strip()
    except EOFError:
        return []
    if said.lower() in ("a", "all"):
        return [item["q"] for item in searches]
    if said and all(part.strip().isdigit() for part in said.split(",") if part.strip()):
        return [searches[int(n) - 1]["q"] for n in said.split(",") if n.strip() and 0 < int(n) <= len(searches)]
    return [] if said.lower() in ("", "n", "no", "none") else [said]


def _answers(desk: Desk, emit) -> None:
    """The parent process's answers, one JSON object per line on stdin: {"cmd": "search", "id": 1, "queries": ["..."]}. When stdin ends there
    is nobody left to say yes."""
    try:
        for raw in sys.stdin:
            try:
                cmd = json.loads(raw)
                if isinstance(cmd, dict) and cmd.get("cmd") == "search":
                    desk.answer(cmd.get("id"), cmd.get("queries"))
            except ValueError as exc:
                emit({"event": "log", "level": "warn", "message": f"Command ignored: {str(exc)[:200]}"})
    finally:
        desk.nobody()


def _desk(emit, stop: threading.Event) -> Desk:
    desk = Desk(lambda request: emit({"event": "search_request", **request} if request else {"event": "search_closed"}), stop=stop)
    threading.Thread(target=_answers, args=(desk, emit), name="search-answers", daemon=True).start()
    return desk


def _ask(args: argparse.Namespace) -> int:
    """One question (thinktank/ask.py). --events: JSON lines on stdout and answers to search requests on stdin, like a run. --from-stdin: the
    first stdin line is {"question", "kind", "limits", "about_app"}, so the owner's words never sit in the process's arguments."""
    ensure_dirs()
    cfg, secrets_data, lock = load_config(), load_secrets(), threading.Lock()

    def emit(event: dict) -> None:
        with lock:
            sys.stdout.write(json.dumps(event, ensure_ascii=False, default=str) + "\n")
            sys.stdout.flush()

    def fail(message: str, code: int = 1) -> int:
        emit({"event": "error", "message": message}) if args.events else print(message, file=sys.stderr)
        return code

    told = {"question": args.question, "kind": args.kind, "limits": args.constraint, "about_app": args.about_app}
    if args.from_stdin:
        try:
            told = json.loads(sys.stdin.readline() or "{}")
        except ValueError:
            told = None
        if not isinstance(told, dict):
            return fail("the first line on stdin is a JSON object")
    stop = _stop_on_signals(signal.SIGTERM, signal.SIGINT)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    about = told.get("about_app")
    try:
        run = ask.Ask(run_id, told.get("question"), cfg, secrets_data, kind=str(told.get("kind") or "auto"), limits=str(told.get("limits") or ""),
                      about_app=about if isinstance(about, bool) else None, verbose=not args.events, on_event=emit if args.events else None, stop=stop,
                      approver=_desk(emit, stop) if args.events else _ask_in_terminal)
    except ValueError as exc:
        return fail(str(exc))
    if why := check_routes(cfg, secrets_data):
        return fail(why)
    store.init_db()
    try:
        with runlock.hold(run_id, "a question", args.origin):          # not its words: the lock is read by other programs
            store.create_run(run_id, run.industry, cfg.get("provider", "ollama"), all_role_routes(cfg), kind="ask")
            if args.events:
                emit({"event": "created", "run_id": run_id, "industry": run.industry, "kind": "ask"})
            result = run.run()
    except runlock.RunBusy as exc:
        if args.events:
            emit({"event": "busy", "message": str(exc), "run_id": exc.holder.get("run_id")})
        return 3 if args.events else fail(str(exc), 3)
    if not args.events:
        a = run.answer
        print(f"\n{a.get('answer') or 'No closing answer.'}\n")
        for n, step in enumerate(a.get("next") or [], start=1):
            print(f"  {n}. {step}")
        if a.get("plan_b"):
            print(f"\nIf that fails: {a['plan_b']}")
        print(f"\nAll of it: {REPORTS_DIR / result['report_md']}\nLet the council debate it: run.py council --run {run_id}")
    return 0 if result.get("status") != "failed" else 1


def _run_events(args: argparse.Namespace, cfg: dict, industry: str) -> int:
    """One run, reporting as JSON lines on stdout: start, stage, progress, log, done (or error / busy), and search_request when it wants to
    search: the answer comes back on stdin (:func:`_answers`).

    Cerys Desktop's Think Tank tab runs this and shows the events; SIGTERM (its Stop button) ends the run cleanly."""
    lock = threading.Lock()

    def emit(event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False, default=str)
        with lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    stop = _stop_on_signals(signal.SIGTERM, signal.SIGINT)
    secrets_data = load_secrets()
    problem = check_routes(cfg, secrets_data)
    if problem:
        emit({"event": "error", "message": problem})
        return 1
    if stop.is_set():
        emit({"event": "error", "message": "Stopped before it started."})
        return 1
    routes = all_role_routes(cfg)
    store.init_db()
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    try:
        with runlock.hold(run_id, industry, args.origin):
            store.create_run(run_id, industry, cfg.get("provider", "ollama"), routes)
            emit({"event": "created", "run_id": run_id, "industry": industry, "routes": routes})
            result = Pipeline(run_id, industry, cfg, secrets_data, on_event=emit, stop=stop, approver=_desk(emit, stop)).run()
    except runlock.RunBusy as exc:
        emit({"event": "busy", "message": str(exc), "run_id": exc.holder.get("run_id")})
        return 3
    return 0 if result.get("status") != "failed" else 1


def _council(args: argparse.Namespace) -> int:
    """Convene the council on one idea (--idea) or any motion (--motion).

    Plain: the argument prints as it's written; Ctrl+C adjourns (straight to the verdict), a second Ctrl+C stops.
    --events: JSON lines on stdout (created, phase, turn, delta, line, gavel, resumed, verdict, usage, log, done, or
    error / busy), and one JSON command per line on stdin: {"cmd": "gavel"}, {"cmd": "address", "to": "advocate" |
    "all", "text": "..."}, {"cmd": "resume"}, {"cmd": "adjourn"}, {"cmd": "stop"}. SIGTERM stops (no verdict).
    --from-stdin: the first stdin line is {"motion": "...", "constraint": "..."} (both optional), so the owner's words
    never sit in the process's arguments, where other users of this computer could read them."""
    ensure_dirs()
    cfg = load_config()
    secrets_data = load_secrets()
    lock = threading.Lock()

    def emit(event: dict) -> None:
        line = json.dumps(event, ensure_ascii=False, default=str)
        with lock:
            sys.stdout.write(line + "\n")
            sys.stdout.flush()

    def fail(message: str, code: int = 1) -> int:
        if args.events:
            emit({"event": "error", "message": message})
        else:
            print(message, file=sys.stderr)
        return code

    store.init_db()
    if args.from_stdin:
        try:
            first = json.loads(sys.stdin.readline() or "{}")
        except ValueError:
            return fail("the first line on stdin isn't JSON")
        if not isinstance(first, dict):
            return fail("the first line on stdin is a JSON object")
        if first.get("motion") is not None:
            if args.idea is not None:
                return fail("give an idea or a motion, not both")
            args.motion = str(first.get("motion"))
        if isinstance(first.get("about_app"), bool):
            args.about_app = first["about_app"]
        if first.get("constraint"):
            args.constraint = str(first.get("constraint"))
        if args.idea is None and args.motion is None and args.run is None:
            return fail("council needs an idea, a run or a motion")
    try:
        motion = (council.motion_from_idea(args.idea) if args.idea is not None else council.motion_from_run(args.run) if args.run is not None
                  else council.motion_from_text(args.motion, about_app=args.about_app))
        if args.constraint:
            council.clean_owner_text(args.constraint)
    except ValueError as exc:
        return fail(str(exc))
    pragmatist = cfg["council"]["pragmatist"] if args.pragmatist is None else args.pragmatist
    problem = council.check_council_routes(cfg, secrets_data, council.seat_keys(pragmatist), private=bool(motion.get("private")))
    if problem:
        return fail(problem)

    printer = None if args.events else _CouncilPrinter()
    chamber = council.Council(council.new_council_id(), motion, cfg, secrets_data, rounds=args.rounds,
                              pragmatist=pragmatist, constraint=args.constraint or "",
                              on_event=emit if args.events else printer.on_event,
                              beat_s=0.0 if args.events else 0.6)
    if args.events:
        signal.signal(signal.SIGTERM, lambda *_: chamber.stop())
        signal.signal(signal.SIGINT, lambda *_: chamber.stop())
        threading.Thread(target=_council_commands, args=(chamber, emit), name="council-stdin", daemon=True).start()
    else:
        presses = {"n": 0}

        def on_int(*_):
            presses["n"] += 1
            if presses["n"] == 1:
                print("\n[adjourned: the Scribe is giving the verdict on what was said; Ctrl+C again to stop]",
                      flush=True)
                chamber.adjourn()
            else:
                chamber.stop()
        signal.signal(signal.SIGINT, on_int)
        signal.signal(signal.SIGTERM, lambda *_: chamber.stop())
    try:
        with runlock.hold(chamber.id, motion["title"][:100], args.origin, name=runlock.COUNCIL_LOCK):
            result = chamber.run()
    except runlock.RunBusy as exc:
        if args.events:
            emit({"event": "busy", "message": f"A council is already in session ({exc.holder.get('where') or 'elsewhere'}).",
                  "council_id": exc.holder.get("run_id")})
        else:
            print(f"A council is already in session ({exc.holder.get('where') or 'elsewhere'}).", file=sys.stderr)
        return 3
    return 0 if result["status"] in ("completed", "adjourned") else 1


def _council_commands(chamber: "council.Council", emit) -> None:
    """The parent process's commands, one JSON object per line on stdin (Cerys Desktop's gavel)."""
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            cmd = json.loads(raw)
            council.apply_command(chamber, cmd)
        except (ValueError, TypeError) as exc:
            emit({"event": "log", "level": "warn", "message": f"Command ignored: {str(exc)[:200]}"})


class _CouncilPrinter:
    """The council in a terminal: each line as it's written, labelled, then the verdict."""

    def __init__(self) -> None:
        self.open = False

    def _end_line(self) -> None:
        if self.open:
            print(flush=True)
            self.open = False

    def on_event(self, ev: dict) -> None:
        kind = ev.get("event")
        if kind == "created":
            print(f"Council {ev['council_id']} — {ev['motion']}")
            for seat in ev.get("seats") or []:
                print(f"  {seat['label']:<17} {seat['provider']}/{seat['model']} (temperature {seat['temperature']})")
            if ev.get("warning"):
                print(f"  ! {ev['warning']}")
        elif kind == "phase":
            self._end_line()
            print(f"\n— {ev.get('label')} —")
        elif kind == "turn":
            self._end_line()
            seat = council.SEATS.get(ev.get("speaker"), {}).get("label", ev.get("speaker"))
            tag = " (cuts in)" if ev.get("cut_in") else " (chair)" if ev.get("kind") == "chair" else ""
            print(f"\n{seat}{tag}: ", end="", flush=True)
            self.open = True
        elif kind == "delta":
            print(ev.get("text", ""), end="", flush=True)
        elif kind == "line" and ev.get("speaker") == "owner":
            self._end_line()
            print(f"\nYou: {ev.get('text')}")
        elif kind == "line" and ev.get("kind") == "verdict":
            print(ev.get("text", ""), end="", flush=True)     # the verdict comes whole, not word by word
        elif kind == "line" and ev.get("interrupted"):
            print(" —[gavel]", end="", flush=True)
        elif kind == "drop":
            print("(…)", end="", flush=True)
        elif kind == "log" and ev.get("level") in ("warn", "error"):
            self._end_line()
            print(f"! {ev.get('message')}")
        elif kind == "verdict":
            self._end_line()
            v = ev.get("verdict") or {}
            print(f"\nVERDICT: {v.get('label', '').upper()} — {v.get('headline', '')}")
            if v.get("reasoning"):
                print(f"  {v['reasoning']}")
            for change in v.get("changes") or []:
                print(f"  · {change}")
            for key, title in (("strongest_for", "Strongest for"), ("strongest_against", "Strongest against")):
                item = v.get(key) or {}
                if item.get("point"):
                    seat = council.SEATS.get(item.get("seat"), {}).get("label", item.get("seat"))
                    print(f"  {title} ({seat}): {item['point']}")
            if v.get("passed_because"):
                print(f"  Why we passed: {v['passed_because']}")
        elif kind == "done":
            self._end_line()
            usage = ev.get("usage") or {}
            print(f"\nStatus: {ev.get('status')} · {usage.get('calls', 0)} model calls · {usage.get('tokens', 0)} tokens")
            for note in ev.get("notes") or []:
                print(f"Note: {note}")
            if ev.get("error"):
                print(f"Error: {ev['error']}")


def _models(args: argparse.Namespace) -> int:
    cfg = load_config()
    result = list_models(cfg, load_secrets(), provider=args.provider)
    print(f"Provider: {result.get('provider')}")
    if result.get("error"):
        print(f"Error: {result['error']}")
    for model in result.get("models", []):
        print(f"  {model}")
    if not result.get("models") and not result.get("error"):
        print("  (no models found)")
    return 0 if not result.get("error") else 1


def _test(args: argparse.Namespace) -> int:
    cfg = load_config()
    result = test_model(cfg, load_secrets(), provider=args.provider, model=args.model, role=args.role)
    print(json.dumps(result, indent=2))
    return 0 if result.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="run.py",
        description="AI Think Tank — spot coming problems and turn them into buildable ideas.",
    )
    parser.add_argument("command", nargs="?", default=None,
                        choices=["dashboard", "run", "models", "test", "init", "council", "ask"],
                        help="dashboard: start the local web UI; run: run the pipeline (default when --industry is given)")
    parser.add_argument("--industry", "-i", help="Industry to research, e.g. 'developer tooling'")
    parser.add_argument("--ideas", type=int, default=None, help="Override ideas per report for this run")
    parser.add_argument("--dry-run", action="store_true", help="Print configuration and exit without model calls")
    parser.add_argument("--dashboard", action="store_true", help="Start the dashboard (same as 'dashboard')")
    parser.add_argument("--host", default="127.0.0.1", help=argparse.SUPPRESS)
    parser.add_argument("--port", type=int, default=8420, help="Dashboard port (default 8420)")
    parser.add_argument("--list-models", action="store_true", help="List models from the configured provider")
    parser.add_argument("--provider", choices=list(PROVIDERS), default=None)
    parser.add_argument("--model", default=None, help="Model to test (with --test-model / test)")
    parser.add_argument("--role", choices=list(ROLE_KEYS), default=None, help="Role to test")
    parser.add_argument("--test-model", action="store_true", help="Send a tiny test request to the model")
    parser.add_argument("--events", action="store_true",
                        help="Run with JSON-line events on stdout instead of a log (for Cerys Desktop's Think Tank tab)")
    parser.add_argument("--origin", default="command line", help=argparse.SUPPRESS)
    ask_args = parser.add_argument_group("ask", "with the 'ask' command (--constraint sets limits)")
    ask_args.add_argument("--question", "-q", default=None, help="Anything: a niche question, or a situation to get out of")
    ask_args.add_argument("--kind", choices=list(ask.KINDS), default="auto", help="ideas, scenario, or let it decide")
    ask_args.add_argument("--about-app", action=argparse.BooleanOptionalAction, default=None,
                          help="Read Cerys Desktop's own documents first (default: when the question mentions Cerys)")
    council_args = parser.add_argument_group("council", "with the 'council' command")
    council_args.add_argument("--run", default=None, help="Let the council debate the best answers of this run or question")
    council_args.add_argument("--idea", type=int, default=None, help="Convene the council on this idea id")
    council_args.add_argument("--motion", default=None, help="Convene the council on this motion (any text)")
    council_args.add_argument("--rounds", type=int, default=None, help="Rebuttal rounds, 1 to 4")
    council_args.add_argument("--pragmatist", action=argparse.BooleanOptionalAction, default=None,
                              help="Seat (or don't seat) the Pragmatist as a fourth seat")
    council_args.add_argument("--constraint", default=None, help="A constraint every seat must respect")
    council_args.add_argument("--from-stdin", action="store_true",
                              help="Read {motion, constraint} as JSON from the first stdin line (Cerys Desktop uses this)")
    parser.add_argument("--version", action="version", version=f"AI Think Tank {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "dashboard" or args.dashboard:
        return _dashboard(args)
    if args.command == "models" or args.list_models:
        return _models(args)
    if args.command == "test" or args.test_model:
        return _test(args)
    if args.command == "ask":
        if not args.from_stdin and not args.question:
            print("ask needs --question TEXT", file=sys.stderr)
            return 2
        return _ask(args)
    if args.command == "council":
        if not args.from_stdin and sum(x is not None for x in (args.idea, args.motion, args.run)) != 1:
            print("council needs --idea ID, --run ID or --motion TEXT (one of them)", file=sys.stderr)
            return 2
        return _council(args)
    if args.command == "init":
        ensure_dirs()
        store.init_db()
        cfg = load_config()
        print(f"Initialized data in {REPORTS_DIR.parent / 'data'}")
        print(f"Default industry: {cfg['run']['default_industry']}")
        _print_routes(cfg)
        return 0
    if args.industry or args.command == "run":
        return _run(args)
    build_parser().print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
