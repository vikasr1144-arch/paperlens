"""SQLite persistence layer: connections, schema bootstrap and small query helpers."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
from flask import current_app, g

from config import Config

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"

_PAPER_COLUMNS = (
    "title",
    "authors",
    "abstract",
    "year",
    "source",
    "source_badges",
    "url",
    "pdf_url",
    "doi",
    "arxiv_id",
    "category",
    "citation_count",
    "lead_author_h_index",
    "is_free",
    "oa_url",
    "raw_json",
)


def connect_db(path: str | None = None) -> sqlite3.Connection:
    path = path or current_app.config["DATABASE"]
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(path: str | None = None) -> None:
    """Create all tables. Safe to call on every startup."""
    conn = connect_db(path or Config.DATABASE)
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        # Lightweight migration for databases created before this column existed.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(papers)")}
        if "lead_author_h_index" not in columns:
            conn.execute("ALTER TABLE papers ADD COLUMN lead_author_h_index INTEGER")
        if "is_free" not in columns:
            conn.execute("ALTER TABLE papers ADD COLUMN is_free INTEGER NOT NULL DEFAULT 0")
        if "oa_url" not in columns:
            conn.execute("ALTER TABLE papers ADD COLUMN oa_url TEXT")
        if "source_badges" not in columns:
            conn.execute(
                "ALTER TABLE papers ADD COLUMN source_badges TEXT NOT NULL DEFAULT '[]'"
            )
        conn.commit()
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        g.db = connect_db()
    return g.db


def close_db(_error=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


# ---------------------------------------------------------------------------
# Row conversion
# ---------------------------------------------------------------------------
def paper_from_row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    data = {key: row[key] for key in row.keys() if key != "embedding"}
    try:
        data["authors"] = json.loads(data.get("authors") or "[]")
    except (TypeError, ValueError):
        data["authors"] = []
    try:
        badges = json.loads(data.get("source_badges") or "[]")
    except (TypeError, ValueError):
        badges = []
    if not isinstance(badges, list) or not badges:
        badges = [data.get("source") or "Unknown"]
    data["source_badges"] = [str(badge) for badge in badges if badge]
    h_index = data.get("lead_author_h_index")
    try:
        h_index = int(h_index) if h_index is not None else None
    except (TypeError, ValueError):
        h_index = None
    data["lead_author_h_index"] = h_index if h_index is not None and h_index >= 0 else None
    data["is_free"] = bool(data.get("is_free"))
    return data


def feedback_from_row(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {
        "paper_id": row["paper_id"],
        "action": row["action"],
        "score": row["score"],
        "tags": row["tags"],
        "notes": row["notes"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


# ---------------------------------------------------------------------------
# Papers
# ---------------------------------------------------------------------------
def upsert_paper(paper: dict, model_id: str) -> int:
    """Insert a fetched paper or refresh its metadata; return its database id."""
    db = get_db()
    values = []
    for column in _PAPER_COLUMNS:
        value = paper.get(column)
        if column in ("authors", "source_badges", "raw_json"):
            value = json.dumps(value or ([] if column in ("authors", "source_badges") else {}))
        values.append(value)

    existing = db.execute(
        "SELECT id, embedding_model FROM papers WHERE external_id = ?",
        (paper["external_id"],),
    ).fetchone()

    if existing:
        # Keep a previously known metric when a source temporarily omits it
        # (for example, an OpenAlex h-index enrichment request fails).
        preserved = {"citation_count", "lead_author_h_index"}
        changes = ", ".join(
            f"{column} = COALESCE(?, {column})" if column in preserved else f"{column} = ?"
            for column in _PAPER_COLUMNS
        )
        params = list(values)
        # A changed embedding model invalidates the cached vector.
        if existing["embedding_model"] != model_id:
            changes += ", embedding = NULL, cached_at = NULL"
        params.append(existing["id"])
        db.execute(f"UPDATE papers SET {changes} WHERE id = ?", params)
        db.commit()
        return int(existing["id"])

    columns = ("external_id",) + _PAPER_COLUMNS + ("embedding_model",)
    placeholders = ", ".join("?" for _ in columns)
    params = [paper["external_id"], *values, model_id]
    cursor = db.execute(
        f"INSERT INTO papers ({', '.join(columns)}) VALUES ({placeholders})", params
    )
    db.commit()
    return int(cursor.lastrowid)


def get_paper(paper_id: int) -> dict | None:
    return paper_from_row(
        get_db().execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
    )


def get_paper_by_external_id(external_id: str) -> dict | None:
    return paper_from_row(
        get_db().execute(
            "SELECT * FROM papers WHERE external_id = ?", (external_id,)
        ).fetchone()
    )


def get_papers_by_ids(paper_ids: list[int]) -> dict[int, dict]:
    if not paper_ids:
        return {}
    placeholders = ", ".join("?" for _ in paper_ids)
    rows = get_db().execute(
        f"SELECT * FROM papers WHERE id IN ({placeholders})", paper_ids
    ).fetchall()
    return {int(row["id"]): paper_from_row(row) for row in rows}


def save_embeddings(items: list[tuple[int, np.ndarray, str]]) -> None:
    """Persist float32 vectors so repeated searches do not re-embed papers."""
    if not items:
        return
    db = get_db()
    db.executemany(
        """UPDATE papers
           SET embedding = ?, embedding_model = ?, cached_at = datetime('now')
           WHERE id = ?""",
        [
            (
                sqlite3.Binary(np.ascontiguousarray(vec, dtype=np.float32).tobytes()),
                model_id,
                paper_id,
            )
            for paper_id, vec, model_id in items
        ],
    )
    db.commit()


def load_embeddings(paper_ids: list[int], model_id: str) -> dict[int, np.ndarray]:
    """Return cached vectors that were created with the current embedding model."""
    if not paper_ids:
        return {}
    placeholders = ", ".join("?" for _ in paper_ids)
    rows = get_db().execute(
        f"""SELECT id, embedding FROM papers
            WHERE id IN ({placeholders})
              AND embedding IS NOT NULL
              AND embedding_model = ?""",
        [*paper_ids, model_id],
    ).fetchall()
    return {
        int(row["id"]): np.frombuffer(bytes(row["embedding"]), dtype=np.float32)
        for row in rows
    }


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
def create_user(
    username: str, password_hash: str | None = None, is_guest: bool = False
) -> int:
    cursor = get_db().execute(
        """INSERT INTO users (username, password_hash, is_guest)
           VALUES (?, ?, ?)""",
        (username, password_hash, int(is_guest)),
    )
    get_db().commit()
    return int(cursor.lastrowid)


def get_user(user_id: int) -> dict | None:
    row = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_by_username(username: str) -> dict | None:
    row = get_db().execute(
        "SELECT * FROM users WHERE username = ?", (username,)
    ).fetchone()
    return dict(row) if row else None


def set_research_topic(user_id: int, topic: str) -> None:
    db = get_db()
    db.execute("UPDATE users SET research_topic = ? WHERE id = ?", (topic[:500], user_id))
    db.commit()


# ---------------------------------------------------------------------------
# Feedback / history
# ---------------------------------------------------------------------------
def set_feedback(
    user_id: int, paper_id: int, action: str, score: float | None = None
) -> None:
    db = get_db()
    db.execute(
        """INSERT INTO feedback (user_id, paper_id, action, score, created_at, updated_at)
           VALUES (?, ?, ?, ?, datetime('now'), datetime('now'))
           ON CONFLICT(user_id, paper_id) DO UPDATE SET
               action = excluded.action,
               score = COALESCE(excluded.score, feedback.score),
               updated_at = datetime('now')""",
        (user_id, paper_id, action, score),
    )
    db.commit()


def get_feedback_map(user_id: int) -> dict[int, dict]:
    rows = get_db().execute(
        "SELECT * FROM feedback WHERE user_id = ?", (user_id,)
    ).fetchall()
    return {int(row["paper_id"]): feedback_from_row(row) for row in rows}


def get_feedback(user_id: int, paper_id: int) -> dict | None:
    return feedback_from_row(
        get_db().execute(
            "SELECT * FROM feedback WHERE user_id = ? AND paper_id = ?",
            (user_id, paper_id),
        ).fetchone()
    )


def update_feedback_extras(user_id: int, paper_id: int, tags: str, notes: str) -> bool:
    db = get_db()
    cursor = db.execute(
        """UPDATE feedback SET tags = ?, notes = ?, updated_at = datetime('now')
           WHERE user_id = ? AND paper_id = ?""",
        (tags[:200], notes[:2000], user_id, paper_id),
    )
    db.commit()
    return cursor.rowcount > 0


def delete_feedback(user_id: int, paper_id: int) -> bool:
    db = get_db()
    cursor = db.execute(
        "DELETE FROM feedback WHERE user_id = ? AND paper_id = ?", (user_id, paper_id)
    )
    db.commit()
    return cursor.rowcount > 0


def list_feedback_papers(user_id: int, action: str) -> list[dict]:
    rows = get_db().execute(
        """SELECT p.*, f.action AS feedback_action, f.score AS feedback_score,
                  f.tags AS feedback_tags, f.notes AS feedback_notes,
                  f.updated_at AS feedback_updated_at
           FROM feedback f JOIN papers p ON p.id = f.paper_id
           WHERE f.user_id = ? AND f.action = ?
           ORDER BY f.updated_at DESC""",
        (user_id, action),
    ).fetchall()
    result = []
    for row in rows:
        paper = paper_from_row(row)
        paper.update(
            {
                "feedback": {
                    "action": row["feedback_action"],
                    "score": row["feedback_score"],
                    "tags": row["feedback_tags"],
                    "notes": row["feedback_notes"],
                    "updated_at": row["feedback_updated_at"],
                }
            }
        )
        result.append(paper)
    return result


def log_search(user_id: int, query: str, result_count: int, mode: str) -> None:
    db = get_db()
    db.execute(
        """INSERT INTO searches (user_id, query, mode, result_count)
           VALUES (?, ?, ?, ?)""",
        (user_id, query[:500], mode, result_count),
    )
    db.commit()


def list_searches(user_id: int, limit: int = 25) -> list[dict]:
    return [
        dict(row)
        for row in get_db().execute(
            """SELECT query, mode, result_count, created_at FROM searches
               WHERE user_id = ? ORDER BY created_at DESC, id DESC LIMIT ?""",
            (user_id, limit),
        ).fetchall()
    ]
