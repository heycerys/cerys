"""FastAPI backend for the local dashboard."""

from __future__ import annotations

import json
import secrets
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, runlock, store
from .config import (
    PROVIDERS, REPORTS_DIR, ROLE_KEYS, ROOT, RUNS_DIR, STATIC_DIR, all_role_routes,
    ensure_dirs, load_config, load_secrets, save_config, save_secrets,
    sanitize_config,
)
from .llm import check_routes, list_models, test_model
from .pipeline import LIVE_RUNS, STAGES, Pipeline
from .privacy import Desk
from .report import SCORE_KEYS
from .utils import clean_text, now_iso

_ACTIVE_LOCK = threading.Lock()
_STOPS: dict[str, threading.Event] = {}
_DESKS: dict[str, Desk] = {}                       # a run's searches waiting for the owner's yes


def _active_run_id() -> str | None:
    """The run going now: this dashboard's own, or one held elsewhere (run.py, Cerys Desktop's Think Tank tab)."""
    for run_id, state in list(LIVE_RUNS.items()):
        if state.get("status") == "running":
            return run_id
    holder = runlock.current()
    return (holder or {}).get("run_id") or None


PAGE_POLICY = ("default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'self'; "
               "frame-ancestors 'none'")


def _stranger(request: Request) -> str:
    """Why this request doesn't come from the dashboard's own page, or empty. There is no login here, only this computer can connect; but every website that
    is open in a browser on it can try. One that lets its own name point to 127.0.0.1 is known by the Host it asks for, any other by its Origin."""
    host = (request.headers.get("host") or "").lower()
    if host.rpartition(":")[0 if ":" in host else 2] not in ("127.0.0.1", "localhost"):
        return "This page only answers at http://127.0.0.1."
    origin = request.headers.get("origin")
    linked = request.headers.get("sec-fetch-site") == "cross-site" and request.url.path.startswith("/api/")
    if linked or (origin is not None and origin.lower() != f"http://{host}"):
        return "That came from another website."
    return ""


def create_app() -> FastAPI:
    ensure_dirs()
    store.init_db()
    load_config()
    try:
        if runlock.current() is None:      # a run going in run.py or Cerys Desktop is not stale
            store.mark_stale_runs()
    except Exception:
        pass
    try:
        if runlock.current(runlock.COUNCIL_LOCK) is None:   # councils run in Cerys Desktop's Think Tank (run.py council)
            store.mark_stale_councils()
    except Exception:
        pass
    try:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        STATIC_DIR.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass

    app = FastAPI(title="AI Think Tank", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)      # its help page loads code from other companies

    @app.middleware("http")
    async def _headers(request: Request, call_next):
        if refusal := _stranger(request):
            return JSONResponse({"detail": refusal}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("Content-Security-Policy", PAGE_POLICY)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    if REPORTS_DIR.exists():
        app.mount("/reports", StaticFiles(directory=str(REPORTS_DIR)), name="reports")

    @app.get("/")
    def index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=500, detail="Dashboard files are missing.")
        return FileResponse(str(index_path), media_type="text/html")

    # ---------- meta / config ----------

    @app.get("/api/meta")
    def api_meta() -> dict[str, Any]:
        cfg = load_config()
        return {
            "version": __version__,
            "industries": cfg["run"]["industries"],
            "default_industry": cfg["run"]["default_industry"],
            "search_providers": ["auto", "bing", "duckduckgo", "google_news", "tavily"],
            "providers": list(PROVIDERS),
            "stages": STAGES,
            "roles": list(ROLE_KEYS),
            "score_keys": SCORE_KEYS,
            "active_run_id": _active_run_id(),
        }

    @app.get("/api/config")
    def api_get_config() -> dict[str, Any]:
        cfg = load_config()
        secrets_data = load_secrets()
        return {"config": sanitize_config(cfg, secrets_data)}

    @app.put("/api/config")
    def api_put_config(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Config must be a JSON object.")
        payload = dict(payload)
        # Accept either the raw config or {"config": {...}}
        if "config" in payload and isinstance(payload["config"], dict) and len(payload) == 1:
            payload = dict(payload["config"])
        payload.pop("secrets_status", None)
        saved = save_config(payload)
        secrets_data = load_secrets()
        return {"ok": True, "config": sanitize_config(saved, secrets_data)}

    @app.put("/api/secrets")
    def api_put_secrets(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="Secrets payload must be a JSON object.")
        current = load_secrets()
        changed = False
        for key in ("api_key", "tavily_api_key"):
            if payload.get("clear_" + key):
                current[key] = ""
                changed = True
            else:
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    current[key] = value.strip()
                    changed = True
        if changed:
            current = save_secrets(current)
        cfg = load_config()
        return {"ok": True, "changed": changed, "secrets_status": sanitize_config(cfg, current)["secrets_status"]}

    @app.get("/api/models")
    def api_models(provider: str | None = Query(default=None)) -> dict[str, Any]:
        cfg = load_config()
        return list_models(cfg, load_secrets(), provider=provider)

    @app.post("/api/models/test")
    def api_test_model(payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        cfg = load_config()
        secrets_data = load_secrets()
        # Allow testing unsaved form values for the global route.
        provider = (payload or {}).get("provider")
        model = (payload or {}).get("model")
        role = (payload or {}).get("role")
        if isinstance(provider, str) and provider not in PROVIDERS + ("",):
            provider = None
        if provider == "cerys" and not role:
            return test_model(cfg, secrets_data, provider="cerys")
        if provider and not role and model is not None and str(model).strip():
            test_cfg = json.loads(json.dumps(cfg))
            test_cfg[provider]["base_url"] = (payload.get("base_url") or test_cfg[provider]["base_url"]).strip() or test_cfg[provider]["base_url"]
            test_cfg[provider]["default_model"] = str(model).strip()
            return test_model(test_cfg, secrets_data, provider=provider, model=str(model).strip())
        return test_model(cfg, secrets_data, provider=provider, model=model, role=role)

    # ---------- runs ----------

    @app.post("/api/runs")
    def api_start_run(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        industry = clean_text((payload or {}).get("industry"), 100)
        if len(industry) < 2:
            raise HTTPException(status_code=400, detail="Enter an industry name (at least 2 characters).")
        with _ACTIVE_LOCK:
            active = _active_run_id()
            if active:
                raise HTTPException(status_code=409, detail=f"A run is already in progress ({active}).")
            cfg = load_config()
            secrets_data = load_secrets()
            problem = check_routes(cfg, secrets_data)
            if problem:
                raise HTTPException(status_code=400, detail=problem)
            routes = all_role_routes(cfg)
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
            stop = _STOPS[run_id] = threading.Event()
            started = threading.Event()
            outcome: dict[str, Any] = {}

            def show(request: dict[str, Any] | None) -> None:
                if run_id in LIVE_RUNS:
                    LIVE_RUNS[run_id]["search_request"] = request
            desk = _DESKS[run_id] = Desk(show, stop=stop)

        def _worker() -> None:
            try:
                with runlock.hold(run_id, industry, "the dashboard"):
                    store.create_run(run_id, industry, cfg.get("provider", "ollama"), routes)
                    pipeline = Pipeline(run_id, industry, cfg, secrets_data, verbose=False, stop=stop, approver=desk)
                    pipeline._init_live()          # visible as running before the thread gets going
                    started.set()
                    pipeline.run()
            except runlock.RunBusy as exc:
                outcome["busy"] = str(exc)
            except Exception as exc:  # last-resort guard
                message = f"{type(exc).__name__}: {exc}"
                state = LIVE_RUNS.get(run_id)
                if state:
                    state["status"] = "failed"
                    state["log"].append({
                        "time": now_iso(), "stage": "error", "level": "error",
                        "message": f"Pipeline crashed: {clean_text(message, 300)}",
                    })
                try:
                    store.update_run(run_id, status="failed", stage="done", progress=100,
                                     finished_at=now_iso(), error=clean_text(message, 500))
                except Exception:
                    pass
            finally:
                started.set()
                _STOPS.pop(run_id, None)
                _DESKS.pop(run_id, None)

        thread = threading.Thread(target=_worker, name=f"thinktank-{run_id}", daemon=True)
        thread.start()
        started.wait(timeout=5)
        if outcome.get("busy"):
            raise HTTPException(status_code=409, detail=outcome["busy"])
        return {"ok": True, "run_id": run_id}

    @app.post("/api/runs/{run_id}/stop")
    def api_stop_run(run_id: str) -> dict[str, Any]:
        """Stop this dashboard's run: it ends at its next step with a partial report. A run started in run.py or
        Cerys Desktop is stopped there."""
        stop = _STOPS.get(run_id)
        if stop is None:
            holder = runlock.current() or {}
            if holder.get("run_id") == run_id:
                raise HTTPException(status_code=409, detail=f"That run was started from {holder.get('where')}; "
                                                            "stop it there.")
            raise HTTPException(status_code=404, detail="That run isn't going.")
        stop.set()
        return {"ok": True, "stopping": run_id}

    @app.post("/api/runs/{run_id}/search")
    def api_answer_search(run_id: str, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        """The searches the owner said yes to, as they left them; an empty list is a no."""
        desk = _DESKS.get(run_id)
        try:
            ok = desk is not None and desk.answer((payload or {}).get("id"), (payload or {}).get("queries"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        if not ok:
            raise HTTPException(status_code=409, detail="Nothing is waiting for that answer any more.")
        return {"ok": True}

    @app.get("/api/runs")
    def api_runs(limit: int = Query(default=50, ge=1, le=200)) -> dict[str, Any]:
        runs = store.list_runs(limit)
        active = _active_run_id()
        return {"runs": runs, "active_run_id": active}

    @app.get("/api/runs/{run_id}")
    def api_run_detail(run_id: str) -> dict[str, Any]:
        detail = store.get_run_detail(run_id)
        if not detail:
            raise HTTPException(status_code=404, detail="Run not found.")
        live = LIVE_RUNS.get(run_id)
        if live:
            detail["live"] = live
            if live.get("status") == "running":
                detail["status"] = "running"
                detail["progress"] = live.get("progress", detail.get("progress", 0))
                detail["stage"] = live.get("stage", detail.get("stage", ""))
        detail["report_url"] = f"/reports/{detail['report_html']}" if detail.get("report_html") else None
        detail["raw_url"] = f"/api/runs/{run_id}/raw" if detail.get("raw_json") else None
        return detail

    @app.get("/api/runs/{run_id}/raw")
    def api_run_raw(run_id: str) -> Response:
        rel = store.get_run_raw(run_id)
        if not rel:
            raise HTTPException(status_code=404, detail="Raw run data not found.")
        raw_path = (ROOT / rel).resolve()
        runs_dir = RUNS_DIR.resolve()
        if runs_dir not in raw_path.parents or not raw_path.exists():
            raise HTTPException(status_code=404, detail="Raw run data not found.")
        return Response(content=raw_path.read_text(encoding="utf-8"), media_type="application/json")

    # ---------- collected data ----------

    @app.get("/api/stats")
    def api_stats() -> dict[str, Any]:
        data = store.stats()
        data["active_run_id"] = _active_run_id()
        return data

    @app.get("/api/ideas")
    def api_ideas(limit: int = Query(default=200, ge=1, le=1000), run_id: str | None = Query(default=None)) -> dict[str, Any]:
        return {"ideas": store.list_ideas(limit=limit, run_id=run_id)}

    @app.get("/api/signals")
    def api_signals(limit: int = Query(default=300, ge=1, le=1000)) -> dict[str, Any]:
        return {"signals": store.list_signals(limit=limit)}

    @app.get("/api/predictions")
    def api_predictions(limit: int = Query(default=200, ge=1, le=1000)) -> dict[str, Any]:
        return {"predictions": store.list_predictions(limit=limit)}

    @app.post("/api/ideas/{idea_id}/feedback")
    def api_idea_feedback(idea_id: int, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
        idea = store.get_idea(idea_id)
        if not idea:
            raise HTTPException(status_code=404, detail="Idea not found.")
        rating_raw = (payload or {}).get("rating")
        notes = clean_text((payload or {}).get("notes"), 1000)
        rating: int | None = None
        if rating_raw is not None and str(rating_raw).strip() != "":
            try:
                rating = int(rating_raw)
            except (TypeError, ValueError):
                raise HTTPException(status_code=400, detail="Rating must be an integer from 1 to 5.")
            if rating < 1 or rating > 5:
                raise HTTPException(status_code=400, detail="Rating must be between 1 and 5.")
        if rating is None and not notes:
            raise HTTPException(status_code=400, detail="Add a rating or a note before saving feedback.")
        created = store.add_feedback(idea_id, rating, notes)
        updated = store.get_idea(idea_id)
        return {"ok": True, "feedback": created, "all_feedback": updated.get("feedback", []) if updated else []}

    return app
