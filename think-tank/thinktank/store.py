"""SQLite storage for runs, sources, signals, predictions, ideas and feedback."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from typing import Any, Iterator

from .config import DB_PATH, ensure_dirs
from .utils import now_iso

_INITIALIZED = False
_INIT_LOCK = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    industry TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',
    stage TEXT DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    provider TEXT,
    models_json TEXT,
    report_html TEXT,
    report_md TEXT,
    raw_json TEXT,
    tokens INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    cost_estimate REAL NOT NULL DEFAULT 0,
    error TEXT,
    notes_json TEXT,
    log_json TEXT,
    summary_json TEXT
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    source_key TEXT NOT NULL,
    title TEXT,
    url TEXT,
    domain TEXT,
    snippet TEXT,
    fetched INTEGER NOT NULL DEFAULT 0,
    text_chars INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    UNIQUE(run_id, source_key)
);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    signal_key TEXT NOT NULL,
    title TEXT,
    summary TEXT,
    kind TEXT,
    category TEXT,
    quote TEXT,
    date TEXT,
    source_keys_json TEXT,
    source_url TEXT,
    source_title TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS predictions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    pred_key TEXT,
    what_breaks TEXT,
    who_it_hits TEXT,
    horizon TEXT,
    check_back_date TEXT,
    confidence REAL DEFAULT 0.5,
    evidence_sids_json TEXT,
    evidence_json TEXT,
    reasoning TEXT,
    outcome TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ideas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL,
    idea_key TEXT,
    rank INTEGER,
    title TEXT,
    problem TEXT,
    who_has_it TEXT,
    solution TEXT,
    software_angle TEXT,
    why_now TEXT,
    persona TEXT,
    evidence_sids_json TEXT,
    evidence_json TEXT,
    critic_json TEXT,
    verdict TEXT,
    competition_level TEXT,
    scores_json TEXT,
    total_score REAL,
    rationale TEXT,
    status TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idea_id INTEGER NOT NULL REFERENCES ideas(id) ON DELETE CASCADE,
    rating INTEGER,
    notes TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS councils (
    id TEXT PRIMARY KEY,
    motion TEXT NOT NULL,
    brief TEXT,
    source_kind TEXT NOT NULL DEFAULT 'text',
    idea_id INTEGER,
    run_id TEXT,
    status TEXT NOT NULL DEFAULT 'running',
    rounds INTEGER NOT NULL DEFAULT 2,
    seats_json TEXT,
    constraints_json TEXT,
    verdict TEXT,
    verdict_json TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    tokens INTEGER NOT NULL DEFAULT 0,
    calls INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    notes_json TEXT
);
CREATE TABLE IF NOT EXISTS council_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    council_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    phase TEXT,
    round INTEGER NOT NULL DEFAULT 0,
    speaker TEXT NOT NULL,
    kind TEXT NOT NULL,
    addressed TEXT,
    cut_in INTEGER NOT NULL DEFAULT 0,
    interrupted INTEGER NOT NULL DEFAULT 0,
    answering_owner INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(council_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_council_lines ON council_lines(council_id, seq);
CREATE INDEX IF NOT EXISTS idx_councils_idea ON councils(idea_id);
CREATE INDEX IF NOT EXISTS idx_councils_run ON councils(run_id);
CREATE INDEX IF NOT EXISTS idx_signals_run ON signals(run_id);
CREATE INDEX IF NOT EXISTS idx_predictions_run ON predictions(run_id);
CREATE INDEX IF NOT EXISTS idx_ideas_run ON ideas(run_id);
CREATE INDEX IF NOT EXISTS idx_feedback_idea ON feedback(idea_id);
"""


def init_db() -> None:
    global _INITIALIZED
    with _INIT_LOCK:
        if _INITIALIZED:
            return
        ensure_dirs()
        conn = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            conn.executescript(SCHEMA)
            _migrate(conn)
            conn.commit()
        finally:
            conn.close()
        try:
            os.chmod(DB_PATH, 0o600)
        except OSError:
            pass
        _INITIALIZED = True


def _migrate(conn: sqlite3.Connection) -> None:
    """Columns added after a table first shipped (CREATE TABLE IF NOT EXISTS leaves an older table as it was)."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(council_lines)")}
    if "answering_owner" not in cols:
        conn.execute("ALTER TABLE council_lines ADD COLUMN answering_owner INTEGER NOT NULL DEFAULT 0")
    runs = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    if "kind" not in runs:                       # "industry" or "ask" (thinktank/ask.py)
        conn.execute("ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'industry'")
    if "ask_json" not in runs:                   # the question, how it was understood, and the answer
        conn.execute("ALTER TABLE runs ADD COLUMN ask_json TEXT")
    if "details_json" not in {row[1] for row in conn.execute("PRAGMA table_info(ideas)")}:
        conn.execute("ALTER TABLE ideas ADD COLUMN details_json TEXT")


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    if not _INITIALIZED:
        init_db()
    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _loads(value: str | None, fallback: Any) -> Any:
    if not value:
        return fallback
    try:
        return json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return fallback


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


# ---------- runs ----------

def create_run(run_id: str, industry: str, provider: str, models: dict[str, Any], kind: str = "industry") -> None:
    with _db() as conn:
        conn.execute(
            """INSERT INTO runs (id, industry, status, stage, progress, started_at, provider, models_json, kind)
               VALUES (?, ?, 'running', 'starting', 0, ?, ?, ?, ?)""",
            (run_id, industry, now_iso(), provider, _dumps(models), kind),
        )


def update_run(run_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols: list[str] = []
    values: list[Any] = []
    for key, value in fields.items():
        if key in ("models", "notes", "log", "summary", "ask"):
            col = key + "_json"
            value = _dumps(value)
        else:
            col = key
        cols.append(f"{col} = ?")
        values.append(value)
    values.append(run_id)
    with _db() as conn:
        conn.execute(f"UPDATE runs SET {', '.join(cols)} WHERE id = ?", values)


def _parse_run(row: sqlite3.Row, include_log: bool = True) -> dict[str, Any]:
    out = dict(row)
    out["models"] = _loads(out.pop("models_json", None), {})
    out["notes"] = _loads(out.pop("notes_json", None), [])
    out["summary"] = _loads(out.pop("summary_json", None), {})
    out["ask"] = _loads(out.pop("ask_json", None), None)
    if include_log:
        out["log"] = _loads(out.pop("log_json", None), [])
    else:
        out.pop("log_json", None)
    return out


def list_runs(limit: int = 50) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            """SELECT id, industry, status, stage, progress, started_at, finished_at, provider,
                      report_html, report_md, tokens, calls, cost_estimate, error, kind,
                      models_json, notes_json, summary_json
               FROM runs ORDER BY started_at DESC, id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    runs = []
    for row in rows:
        run = _parse_run(row, include_log=False)
        runs.append(run)
    return runs


def get_run(run_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if not row:
        return None
    return _parse_run(row, include_log=True)


def get_run_raw(run_id: str) -> str | None:
    with _db() as conn:
        row = conn.execute("SELECT raw_json FROM runs WHERE id = ?", (run_id,)).fetchone()
    return row["raw_json"] if row else None


def mark_stale_runs() -> None:
    with _db() as conn:
        conn.execute(
            """UPDATE runs SET status = 'failed', error = COALESCE(error, 'Server restarted before run finished'),
                      finished_at = COALESCE(finished_at, ?)
               WHERE status = 'running'""",
            (now_iso(),),
        )


# ---------- sources / signals / predictions ----------

def add_sources(run_id: str, sources: list[dict[str, Any]]) -> None:
    with _db() as conn:
        conn.executemany(
            """INSERT OR REPLACE INTO sources
               (run_id, source_key, title, url, domain, snippet, fetched, text_chars, error)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (run_id, s.get("id", ""), s.get("title", ""), s.get("url", ""), s.get("domain", ""),
                 s.get("snippet", ""), 1 if s.get("fetched") else 0, int(s.get("text_chars") or 0),
                 s.get("error", ""))
                for s in sources
            ],
        )


def add_signal(run_id: str, signal: dict[str, Any]) -> int:
    with _db() as conn:
        cur = conn.execute(
            """INSERT INTO signals (run_id, signal_key, title, summary, kind, category, quote, date,
                                    source_keys_json, source_url, source_title, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, signal.get("id", ""), signal.get("title", ""), signal.get("summary", ""),
             signal.get("kind", "leading"), signal.get("category", "other"), signal.get("quote", ""),
             signal.get("date", "unknown"), _dumps(signal.get("source_ids", [])),
             signal.get("source_url", ""), signal.get("source_title", ""), now_iso()),
        )
        return int(cur.lastrowid)


def add_prediction(run_id: str, pred: dict[str, Any]) -> int:
    with _db() as conn:
        cur = conn.execute(
            """INSERT INTO predictions (run_id, pred_key, what_breaks, who_it_hits, horizon, check_back_date,
                                        confidence, evidence_sids_json, evidence_json, reasoning, outcome, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)""",
            (run_id, pred.get("id", ""), pred.get("what_breaks", ""), pred.get("who_it_hits", ""),
             pred.get("horizon", ""), pred.get("check_back_date", ""), float(pred.get("confidence") or 0.5),
             _dumps(pred.get("evidence_sids", [])), _dumps(pred.get("evidence", [])),
             pred.get("reasoning", ""), now_iso()),
        )
        return int(cur.lastrowid)


def _parse_prediction(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["evidence_sids"] = _loads(out.pop("evidence_sids_json", None), [])
    out["evidence"] = _loads(out.pop("evidence_json", None), [])
    return out


def _parse_signal(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["source_ids"] = _loads(out.pop("source_keys_json", None), [])
    return out


def _parse_critic(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if not value:
        return {}
    return _loads(value, {}) if isinstance(value, str) else {}


def _parse_idea(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["evidence_sids"] = _loads(out.pop("evidence_sids_json", None), [])
    out["evidence"] = _loads(out.pop("evidence_json", None), [])
    out["critic"] = _parse_critic(out.get("critic_json"))
    out.pop("critic_json", None)
    out["scores"] = _loads(out.pop("scores_json", None), {}) or {}
    out["details"] = _loads(out.pop("details_json", None), {}) or {}
    fb_rows = conn.execute(
        "SELECT id, rating, notes, created_at FROM feedback WHERE idea_id = ? ORDER BY id DESC",
        (row["id"],),
    ).fetchall()
    out["feedback"] = [dict(r) for r in fb_rows]
    out["council"] = _latest_council(conn, row["id"])
    return out


def _latest_council(conn: sqlite3.Connection, idea_id: int) -> dict[str, Any] | None:
    """The most recent council verdict on an idea (what the council decided and, for a kill, why we passed)."""
    row = conn.execute(
        """SELECT id, status, verdict, verdict_json, finished_at FROM councils
           WHERE idea_id = ? AND verdict IS NOT NULL ORDER BY started_at DESC, id DESC LIMIT 1""",
        (idea_id,),
    ).fetchone()
    if not row:
        return None
    verdict = _loads(row["verdict_json"], {}) or {}
    return {"id": row["id"], "status": row["status"], "verdict": row["verdict"],
            "headline": verdict.get("headline", ""), "passed_because": verdict.get("passed_because", ""),
            "finished_at": row["finished_at"]}


def add_idea(run_id: str, idea: dict[str, Any]) -> int:
    with _db() as conn:
        cur = conn.execute(
            """INSERT INTO ideas (run_id, idea_key, rank, title, problem, who_has_it, solution,
                                  software_angle, why_now, persona, evidence_sids_json, evidence_json,
                                  critic_json, verdict, competition_level, scores_json, total_score,
                                  rationale, status, details_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, idea.get("id", ""), idea.get("rank"), idea.get("title", ""), idea.get("problem", ""),
             idea.get("who_has_it", ""), idea.get("solution", ""), idea.get("software_angle", ""),
             idea.get("why_now", ""), idea.get("persona", ""), _dumps(idea.get("evidence_sids", [])),
             _dumps(idea.get("evidence", [])), _dumps(idea.get("critic", {})),
             idea.get("verdict", ""), idea.get("competition_level", ""),
             _dumps(idea.get("scores", {})), idea.get("total_score"), idea.get("rationale", ""),
             idea.get("status", ""), _dumps(idea.get("details") or {}), now_iso()),
        )
        return int(cur.lastrowid)


def past_ideas(limit: int = 300) -> list[dict[str, Any]]:
    """Ideas from before, the newest first, with what became of them: so that no run pitches the same thing twice."""
    with _db() as conn:
        rows = conn.execute(
            """SELECT i.id, i.run_id, i.title, i.problem, i.solution, i.status, r.industry,
                      (SELECT rating FROM feedback f WHERE f.idea_id = i.id AND rating IS NOT NULL ORDER BY f.id DESC LIMIT 1) AS rating,
                      (SELECT c.verdict_json FROM councils c WHERE c.idea_id = i.id AND c.verdict = 'kill'
                       ORDER BY c.started_at DESC LIMIT 1) AS killed
               FROM ideas i JOIN runs r ON r.id = i.run_id ORDER BY i.id DESC LIMIT ?""", (limit,)).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        item["passed_because"] = (_loads(item.pop("killed"), {}) or {}).get("passed_because", "")
        out.append(item)
    return out


def update_idea(idea_id: int, **fields: Any) -> None:
    if not fields:
        return
    cols: list[str] = []
    values: list[Any] = []
    for key, value in fields.items():
        if key in ("evidence_sids", "evidence", "critic", "scores", "details"):
            col = key + "_json"
            value = _dumps(value)
        else:
            col = key
        cols.append(f"{col} = ?")
        values.append(value)
    values.append(idea_id)
    with _db() as conn:
        conn.execute(f"UPDATE ideas SET {', '.join(cols)} WHERE id = ?", values)


# ---------- reads ----------

def get_run_detail(run_id: str) -> dict[str, Any] | None:
    run = get_run(run_id)
    if not run:
        return None
    with _db() as conn:
        source_rows = conn.execute("SELECT * FROM sources WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        signal_rows = conn.execute("SELECT * FROM signals WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        pred_rows = conn.execute("SELECT * FROM predictions WHERE run_id = ? ORDER BY id", (run_id,)).fetchall()
        idea_rows = conn.execute(
            "SELECT * FROM ideas WHERE run_id = ? ORDER BY COALESCE(rank, 999), id", (run_id,)
        ).fetchall()
        ideas = [_parse_idea(conn, row) for row in idea_rows]
    run["sources"] = [dict(r) for r in source_rows]
    run["signals"] = [_parse_signal(r) for r in signal_rows]
    run["predictions"] = [_parse_prediction(r) for r in pred_rows]
    run["ideas"] = ideas
    return run


def get_idea(idea_id: int) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            """SELECT i.*, r.industry AS run_industry, r.started_at AS run_started_at, r.kind AS run_kind
               FROM ideas i JOIN runs r ON r.id = i.run_id WHERE i.id = ?""",
            (idea_id,),
        ).fetchone()
        if not row:
            return None
        return _parse_idea(conn, row)


def list_ideas(limit: int = 200, run_id: str | None = None) -> list[dict[str, Any]]:
    query = """SELECT i.*, r.industry AS run_industry, r.started_at AS run_started_at, r.kind AS run_kind
               FROM ideas i JOIN runs r ON r.id = i.run_id"""
    params: list[Any] = []
    if run_id:
        query += " WHERE i.run_id = ?"
        params.append(run_id)
    query += " ORDER BY r.started_at DESC, COALESCE(i.rank, 999), i.id LIMIT ?"
    params.append(limit)
    with _db() as conn:
        rows = conn.execute(query, params).fetchall()
        return [_parse_idea(conn, row) for row in rows]


def list_signals(limit: int = 300) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            """SELECT s.*, r.industry AS run_industry, r.started_at AS run_started_at
               FROM signals s JOIN runs r ON r.id = s.run_id
               ORDER BY s.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [_parse_signal(r) for r in rows]


def list_predictions(limit: int = 200) -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            """SELECT p.*, r.industry AS run_industry, r.started_at AS run_started_at
               FROM predictions p JOIN runs r ON r.id = p.run_id
               ORDER BY p.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [_parse_prediction(r) for r in rows]


# ---------- feedback ----------

def add_feedback(idea_id: int, rating: int | None, notes: str) -> dict[str, Any]:
    rating_value = None if rating is None else max(1, min(5, int(rating)))
    created = now_iso()
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO feedback (idea_id, rating, notes, created_at) VALUES (?, ?, ?, ?)",
            (idea_id, rating_value, notes or "", created),
        )
        feedback_id = int(cur.lastrowid)
    return {"id": feedback_id, "idea_id": idea_id, "rating": rating_value, "notes": notes or "", "created_at": created}


# ---------- deleting ----------
# The owner can delete anything a run made: one idea, signal or prediction, or a whole run with everything it made
# (its ideas and their feedback, signals, predictions, sources, its two report files and its raw JSON).

def _run_file(base, name: str | None):
    """A file a run row names, only when it sits directly in ``base`` (never a path from somewhere else)."""
    from pathlib import Path
    if not name:
        return None
    leaf = Path(str(name)).name
    if not leaf or leaf in (".", ".."):
        return None
    path = Path(base) / leaf
    try:
        if path.resolve().parent != Path(base).resolve():
            return None
    except OSError:
        return None
    return path


def delete_run(run_id: str) -> dict[str, Any]:
    """Delete one run and everything it made. Refuses a run whose status is still ``running`` (stop it first; a
    crashed run is marked failed by mark_stale_runs). Returns what went, or ``{"deleted": False}`` if it wasn't there."""
    from . import config as _config               # looked up now: tests (and THINKTANK_*_DIR) move these folders
    with _db() as conn:
        row = conn.execute("SELECT status, report_html, report_md, raw_json FROM runs WHERE id = ?",
                           (run_id,)).fetchone()
        if row is None:
            return {"deleted": False, "run_id": run_id}
        if row["status"] == "running":
            raise ValueError("that run is still going; stop it first")
        counts = {"feedback": conn.execute(
            "DELETE FROM feedback WHERE idea_id IN (SELECT id FROM ideas WHERE run_id = ?)", (run_id,)).rowcount}
        council_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM councils WHERE run_id = ? OR idea_id IN (SELECT id FROM ideas WHERE run_id = ?)",
            (run_id, run_id)).fetchall()]
        if council_ids:                            # only named when there were some (keeps the old shape otherwise)
            counts["councils"] = _delete_councils(conn, council_ids)
        for table in ("ideas", "signals", "predictions", "sources"):
            counts[table] = conn.execute(f"DELETE FROM {table} WHERE run_id = ?", (run_id,)).rowcount
        conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
    files = 0
    for base, name in ((_config.REPORTS_DIR, row["report_html"]), (_config.REPORTS_DIR, row["report_md"]),
                       (_config.RUNS_DIR, row["raw_json"])):
        path = _run_file(base, name)
        if path is not None and (path.is_file() or path.is_symlink()):
            path.unlink()
            files += 1
    return {"deleted": True, "run_id": run_id, "removed": counts, "files": files}


def delete_idea(idea_id: int) -> bool:
    """Delete one idea, its feedback and the councils held on it."""
    with _db() as conn:
        conn.execute("DELETE FROM feedback WHERE idea_id = ?", (int(idea_id),))
        _delete_councils(conn, [r["id"] for r in conn.execute(
            "SELECT id FROM councils WHERE idea_id = ?", (int(idea_id),)).fetchall()])
        return conn.execute("DELETE FROM ideas WHERE id = ?", (int(idea_id),)).rowcount > 0


def delete_signal(signal_id: int) -> bool:
    with _db() as conn:
        return conn.execute("DELETE FROM signals WHERE id = ?", (int(signal_id),)).rowcount > 0


def delete_prediction(prediction_id: int) -> bool:
    with _db() as conn:
        return conn.execute("DELETE FROM predictions WHERE id = ?", (int(prediction_id),)).rowcount > 0


def stats() -> dict[str, Any]:
    with _db() as conn:
        def count(table: str, where: str = "") -> int:
            q = f"SELECT COUNT(*) AS n FROM {table}" + (f" WHERE {where}" if where else "")
            return int(conn.execute(q).fetchone()["n"])
        last = conn.execute("SELECT id, industry, status, started_at FROM runs ORDER BY started_at DESC LIMIT 1").fetchone()
        return {
            "runs": count("runs"),
            "signals": count("signals"),
            "predictions": count("predictions"),
            "ideas": count("ideas"),
            "top_ideas": count("ideas", "status = 'top'"),
            "feedback": count("feedback"),
            "councils": count("councils"),
            "last_run": dict(last) if last else None,
        }


# ---------- councils ----------
# A council argues one idea (or any motion) out loud; its lines are the whole argument, in order. See council.py.

def _delete_councils(conn: sqlite3.Connection, council_ids: list[str]) -> int:
    for cid in council_ids:
        conn.execute("DELETE FROM council_lines WHERE council_id = ?", (cid,))
        conn.execute("DELETE FROM councils WHERE id = ?", (cid,))
    return len(council_ids)


def create_council(council_id: str, motion: str, brief: str, source_kind: str, idea_id: int | None,
                   run_id: str | None, rounds: int, seats: list[dict[str, Any]], constraints: list[dict[str, Any]]) -> None:
    with _db() as conn:
        conn.execute(
            """INSERT INTO councils (id, motion, brief, source_kind, idea_id, run_id, status, rounds, seats_json,
                                     constraints_json, started_at)
               VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)""",
            (council_id, motion, brief, source_kind, idea_id, run_id, int(rounds), _dumps(seats),
             _dumps(constraints), now_iso()),
        )


def update_council(council_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols: list[str] = []
    values: list[Any] = []
    for key, value in fields.items():
        if key in ("seats", "constraints", "notes"):
            col, value = key + "_json", _dumps(value)
        elif key == "verdict_detail":
            col, value = "verdict_json", _dumps(value)
        elif key in ("status", "verdict", "finished_at", "tokens", "calls", "error"):
            col = key
        else:
            raise ValueError(f"unknown council field: {key}")
        cols.append(f"{col} = ?")
        values.append(value)
    values.append(council_id)
    with _db() as conn:
        conn.execute(f"UPDATE councils SET {', '.join(cols)} WHERE id = ?", values)


def add_council_line(council_id: str, line: dict[str, Any]) -> None:
    with _db() as conn:
        conn.execute(
            """INSERT OR REPLACE INTO council_lines (council_id, seq, phase, round, speaker, kind, addressed, cut_in,
                                                    interrupted, answering_owner, text, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (council_id, int(line["seq"]), line.get("phase", ""), int(line.get("round") or 0), line["speaker"],
             line["kind"], line.get("addressed") or "", 1 if line.get("cut_in") else 0,
             1 if line.get("interrupted") else 0, 1 if line.get("answering_owner") else 0, line.get("text", ""),
             line.get("created_at") or now_iso()),
        )


def _parse_council(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out["seats"] = _loads(out.pop("seats_json", None), [])
    out["constraints"] = _loads(out.pop("constraints_json", None), [])
    out["notes"] = _loads(out.pop("notes_json", None), [])
    out["verdict_detail"] = _loads(out.pop("verdict_json", None), None)
    return out


def list_councils(limit: int = 50, idea_id: int | None = None) -> list[dict[str, Any]]:
    query = """SELECT c.*, i.title AS idea_title, r.industry AS run_industry
               FROM councils c LEFT JOIN ideas i ON i.id = c.idea_id LEFT JOIN runs r ON r.id = c.run_id"""
    params: list[Any] = []
    if idea_id is not None:
        query += " WHERE c.idea_id = ?"
        params.append(int(idea_id))
    query += " ORDER BY c.started_at DESC, c.id DESC LIMIT ?"
    params.append(int(limit))
    with _db() as conn:
        rows = conn.execute(query, params).fetchall()
    out = []
    for row in rows:
        item = _parse_council(row)
        item.pop("brief", None)
        out.append(item)
    return out


def get_council(council_id: str) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            """SELECT c.*, i.title AS idea_title, r.industry AS run_industry
               FROM councils c LEFT JOIN ideas i ON i.id = c.idea_id LEFT JOIN runs r ON r.id = c.run_id
               WHERE c.id = ?""", (council_id,)).fetchone()
        if not row:
            return None
        lines = conn.execute("SELECT * FROM council_lines WHERE council_id = ? ORDER BY seq", (council_id,)).fetchall()
    out = _parse_council(row)
    out["lines"] = [{**dict(r), "cut_in": bool(r["cut_in"]), "interrupted": bool(r["interrupted"]),
                     "answering_owner": bool(r["answering_owner"])} for r in lines]
    for line in out["lines"]:
        line.pop("id", None)
        line.pop("council_id", None)
    return out


def mark_stale_councils() -> None:
    """Councils left 'running' by a process that died: they ended without a verdict."""
    with _db() as conn:
        conn.execute(
            """UPDATE councils SET status = 'stopped', error = COALESCE(error, 'Ended before the verdict'),
                      finished_at = COALESCE(finished_at, ?) WHERE status = 'running'""",
            (now_iso(),),
        )


def delete_council(council_id: str) -> bool:
    """Delete one council and its whole argument. Refuses one still in session (adjourn or stop it first)."""
    with _db() as conn:
        row = conn.execute("SELECT status FROM councils WHERE id = ?", (council_id,)).fetchone()
        if row is None:
            return False
        if row["status"] == "running":
            raise ValueError("that council is still in session; stop it first")
        return _delete_councils(conn, [council_id]) > 0
