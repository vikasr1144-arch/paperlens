"""AI-Based Paper Recommendation and Validation System -- Flask application.

Run locally:
    pip install -r requirements.txt
    python app.py
Then open http://127.0.0.1:5000
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from collections import Counter
from functools import wraps
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session
from werkzeug.security import check_password_hash, generate_password_hash

# Load the project's .env before config reads the environment. Render injects
# real environment variables; locally this makes OPENALEX_API_KEY behave the
# same way as it does in production.
load_dotenv(Path(__file__).resolve().parent / ".env")

import database
from config import Config
from services import retrieval
from services.embedding import embedder
from services.insights import build_search_insights
from services.preprocessing import clean_text
from services.ranking import rank_papers
from services.validation import recommendation_reason, validate_metadata

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def create_app(config_object=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)
    database.init_db(app.config["DATABASE"])
    app.teardown_appcontext(database.close_db)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def current_user() -> dict | None:
        user_id = session.get("user_id")
        return database.get_user(user_id) if user_id else None

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if current_user() is None:
                return jsonify({"error": "Please start guest mode or sign in first."}), 401
            return view(*args, **kwargs)

        return wrapped

    def public_user(user: dict) -> dict:
        return {
            "id": user["id"],
            "username": user["username"],
            "is_guest": bool(user["is_guest"]),
            "research_topic": user["research_topic"],
            "created_at": user["created_at"],
        }

    def decorate(paper: dict) -> dict:
        """Add validation data and a readable reason to stored library papers."""
        validation = validate_metadata(paper)
        score = paper.get("feedback", {}).get("score") or 0
        result = dict(paper)
        for key in (
            "raw_json",
            "embedding_model",
            "cached_at",
            "feedback_action",
            "feedback_score",
            "feedback_tags",
            "feedback_notes",
            "feedback_updated_at",
        ):
            result.pop(key, None)
        result["score"] = score
        result["validation"] = validation
        result["is_free"] = bool(paper.get("is_free"))
        result["access_label"] = (
            "Free / Open Access" if result["is_free"] else "Paid / Publisher Access"
        )
        result["reason"] = recommendation_reason(
            score,
            validation,
            paper["source"],
            0,
        )
        return result

    def paper_payload_from_client(payload: dict) -> dict:
        badges = payload.get("source_badges")
        if not isinstance(badges, list) or not badges:
            badges = [payload.get("source") or "arXiv"]
        return {
            "external_id": str(payload.get("external_id") or ""),
            "title": clean_text(payload.get("title")) or "Untitled paper",
            "authors": payload.get("authors") if isinstance(payload.get("authors"), list) else [],
            "abstract": clean_text(payload.get("abstract")),
            "year": payload.get("year"),
            "source": payload.get("source") or "arXiv",
            "source_badges": [str(badge) for badge in badges if badge],
            "url": payload.get("url") or "https://arxiv.org/",
            "pdf_url": payload.get("pdf_url"),
            "doi": payload.get("doi"),
            "arxiv_id": payload.get("arxiv_id"),
            "category": payload.get("category"),
            "citation_count": payload.get("citation_count"),
            "lead_author_h_index": retrieval.sanitize_h_index(
                payload.get("lead_author_h_index")
            ),
            "is_free": bool(payload.get("is_free")),
            "oa_url": payload.get("oa_url"),
            "raw_json": {},
        }

    # ------------------------------------------------------------------
    # Pages and system endpoints
    # ------------------------------------------------------------------
    @app.get("/")
    def index():
        return render_template("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok", "app": "AI-Based Paper Recommendation and Validation System"})

    @app.get("/api/status")
    def status():
        info = embedder.status()
        info["arxiv_endpoint"] = Config.ARXIV_API_URL
        info["max_results"] = Config.RESULT_LIMIT
        info["sources"] = list(retrieval.SOURCE_ORDER)
        info["source_order"] = list(retrieval.SOURCE_ORDER)
        info["semantic_scholar_api_key"] = bool(Config.SEMANTIC_SCHOLAR_API_KEY)
        info["openalex_api_key"] = bool(os.getenv("OPENALEX_API_KEY") or Config.OPENALEX_API_KEY)
        return jsonify(info)

    # ------------------------------------------------------------------
    # Authentication and profile
    # ------------------------------------------------------------------
    @app.get("/api/auth/me")
    def me():
        user = current_user()
        return jsonify({"user": public_user(user) if user else None})

    @app.post("/api/auth/guest")
    def guest_login():
        user = current_user()
        if user:
            return jsonify({"user": public_user(user)})
        user_id = database.create_user(
            f"guest_{secrets.token_hex(4)}", password_hash=None, is_guest=True
        )
        session["user_id"] = user_id
        session.permanent = True
        return jsonify({"user": public_user(database.get_user(user_id))}), 201

    @app.post("/api/auth/register")
    def register():
        data = request.get_json(silent=True) or {}
        username = clean_text(data.get("username")).strip()
        password = str(data.get("password") or "")
        if not (3 <= len(username) <= 30) or not username.replace("_", "").isalnum():
            return jsonify({"error": "Username must be 3-30 letters, numbers or underscores."}), 400
        if len(password) < 6:
            return jsonify({"error": "Password must contain at least 6 characters."}), 400
        if database.get_user_by_username(username):
            return jsonify({"error": "That username is already taken."}), 409

        user_id = database.create_user(
            username, generate_password_hash(password), is_guest=False
        )
        session["user_id"] = user_id
        session.permanent = True
        return jsonify({"user": public_user(database.get_user(user_id))}), 201

    @app.post("/api/auth/login")
    def login():
        data = request.get_json(silent=True) or {}
        username = clean_text(data.get("username")).strip()
        password = str(data.get("password") or "")
        user = database.get_user_by_username(username)
        if not user or not user["password_hash"] or not check_password_hash(user["password_hash"], password):
            return jsonify({"error": "Invalid username or password."}), 401
        session["user_id"] = user["id"]
        session.permanent = True
        return jsonify({"user": public_user(user)})

    @app.post("/api/auth/logout")
    def logout():
        session.clear()
        return jsonify({"ok": True})

    @app.post("/api/profile")
    @login_required
    def update_profile():
        data = request.get_json(silent=True) or {}
        topic = clean_text(data.get("research_topic"))
        database.set_research_topic(current_user()["id"], topic)
        return jsonify({"user": public_user(database.get_user(current_user()["id"]))})

    # ------------------------------------------------------------------
    # Core workflow: retrieve -> embed -> rank -> validate
    # ------------------------------------------------------------------
    @app.post("/api/search")
    @login_required
    def search():
        data = request.get_json(silent=True) or {}
        query = clean_text(data.get("query"))[:1000]
        mode = "abstract" if data.get("mode") == "abstract" else "topic"
        if len(query) < 3:
            return jsonify({"error": "Please enter a topic or paste an abstract (at least 3 characters)."}), 400

        started = time.perf_counter()
        use_s2 = bool(data.get("use_semantic_scholar", True))
        use_openalex = bool(data.get("use_openalex", True))
        use_crossref = bool(data.get("use_crossref", True))
        use_dblp = bool(data.get("use_dblp", True))
        use_europepmc = bool(data.get("use_europepmc", True))
        use_doaj = bool(data.get("use_doaj", True))
        use_pubmed = bool(data.get("use_pubmed", True))
        include_skipped = bool(data.get("include_skipped"))
        fetched, warnings = retrieval.fetch_papers(
            query,
            use_semantic_scholar=use_s2,
            use_openalex=use_openalex,
            use_crossref=use_crossref,
            use_dblp=use_dblp,
            use_europepmc=use_europepmc,
            use_doaj=use_doaj,
            use_pubmed=use_pubmed,
        )

        stored = []
        for paper in fetched:
            paper["id"] = database.upsert_paper(paper, embedder.model_id)
            stored.append(paper)

        user = current_user()
        results = rank_papers(query, stored, user["id"], include_skipped=include_skipped)
        try:
            feature_meta = build_search_insights(results, stored)
        except Exception:  # noqa: BLE001 - analytics must never break search
            logger.exception("Search insights failed")
            feature_meta = {
                "topic_map": {"points": [], "clusters": [], "method": "unavailable"},
                "hubs": [],
                "graph": {"edges": 0, "mode": "unavailable"},
                "reading_path": [],
                "access_counts": {
                    "all": len(results),
                    "free": sum(1 for paper in results if paper.get("is_free")),
                    "paid": sum(1 for paper in results if not paper.get("is_free")),
                },
            }
        database.log_search(user["id"], query, len(results), mode)

        source_counts = {name: 0 for name in retrieval.SOURCE_ORDER}
        # Count every badge, not only the primary source, so deduplicated
        # records still contribute to each index that matched them.
        for paper in fetched:
            badges = paper.get("source_badges") or [paper.get("source")]
            for badge in badges:
                if badge:
                    source_counts[badge] = source_counts.get(badge, 0) + 1

        warning_by_source = {
            warning.get("source"): warning
            for warning in warnings
            if isinstance(warning, dict) and warning.get("source")
        }
        source_flags = {
            "Semantic Scholar": use_s2,
            "OpenAlex": use_openalex,
            "Crossref": use_crossref,
            "DBLP": use_dblp,
            "Europe PMC": use_europepmc,
            "DOAJ": use_doaj,
            "PubMed": use_pubmed,
        }
        selected_sources = ["arXiv"] + [
            name
            for name in retrieval.SOURCE_ORDER
            if name != "arXiv" and source_flags.get(name)
        ]
        selected_set = set(selected_sources)

        source_statuses = []
        for name in retrieval.SOURCE_ORDER:
            count = int(source_counts.get(name, 0))
            if name not in selected_set:
                source_statuses.append(
                    {
                        "source": name,
                        "ok": True,
                        "enabled": False,
                        "status": "Off",
                        "count": 0,
                        "http_status": None,
                        "detail": "Not selected for this search",
                        "warning": None,
                    }
                )
                continue
            warning = warning_by_source.get(name)
            if warning:
                kind = warning.get("kind")
                code = warning.get("code")
                http_note = f" (HTTP {code})" if code else ""
                if kind == "rate_limit" or code == 429:
                    status = f"Rate-limited{http_note} / Skipped"
                elif kind == "timeout":
                    status = f"Timed out{http_note} / Skipped"
                elif kind == "connection":
                    status = f"Connection failed{http_note} / Skipped"
                else:
                    status = f"Unavailable{http_note} / Skipped"
                source_statuses.append(
                    {
                        "source": name,
                        "ok": False,
                        "enabled": True,
                        "status": status,
                        "count": count,
                        "http_status": code,
                        "detail": warning.get("message") or status,
                        "warning": warning,
                    }
                )
            else:
                label = (
                    f"OK · {count} result{'s' if count != 1 else ''}"
                    if count
                    else "No matches"
                )
                source_statuses.append(
                    {
                        "source": name,
                        "ok": True,
                        "enabled": True,
                        "status": label,
                        "count": count,
                        "http_status": 200,
                        "detail": f"{count} result{'s' if count != 1 else ''} returned",
                        "warning": None,
                    }
                )

        failed_sources = list(warning_by_source)
        available_sources = [
            name
            for name in retrieval.SOURCE_ORDER
            if source_counts.get(name, 0) > 0 and name not in failed_sources
        ]
        return jsonify(
            {
                "query": query,
                "mode": mode,
                "results": results,
                "meta": {
                    "fetched": len(fetched),
                    "returned": len(results),
                    "sources": source_counts,
                    "source_statuses": source_statuses,
                    "failed_sources": failed_sources,
                    "available_sources": available_sources,
                    "warnings": warnings,
                    "access_counts": feature_meta["access_counts"],
                    "topic_map": feature_meta["topic_map"],
                    "hubs": feature_meta["hubs"],
                    "graph": feature_meta["graph"],
                    "reading_path": feature_meta["reading_path"],
                    "ranking": {
                        "citation_weight": Config.CITATION_WEIGHT,
                        "semantic_weight": Config.SEMANTIC_WEIGHT,
                    },
                    "backend": embedder.backend,
                    "model": embedder.status()["model"],
                    "elapsed_ms": round((time.perf_counter() - started) * 1000),
                },
            }
        )

    # ------------------------------------------------------------------
    # Feedback loop and saved library
    # ------------------------------------------------------------------
    @app.post("/api/feedback")
    @login_required
    def add_feedback():
        data = request.get_json(silent=True) or {}
        action = data.get("action")
        if action not in {"save", "skip"}:
            return jsonify({"error": "Action must be 'save' or 'skip'."}), 400

        paper_id = data.get("paper_id")
        if not paper_id:
            payload = data.get("paper") or {}
            external_id = str(payload.get("external_id") or "")
            if not external_id:
                return jsonify({"error": "A paper_id or paper.external_id is required."}), 400
            existing = database.get_paper_by_external_id(external_id)
            paper_id = (
                existing["id"]
                if existing
                else database.upsert_paper(paper_payload_from_client(payload), embedder.model_id)
            )

        paper_id = int(paper_id)
        if database.get_paper(paper_id) is None:
            return jsonify({"error": "Paper not found."}), 404

        score = data.get("score")
        try:
            score = float(score) if score is not None else None
        except (TypeError, ValueError):
            score = None

        database.set_feedback(current_user()["id"], paper_id, action, score)
        return jsonify({"ok": True, "paper_id": paper_id, "action": action})

    @app.patch("/api/feedback/<int:paper_id>")
    @login_required
    def edit_feedback(paper_id: int):
        data = request.get_json(silent=True) or {}
        tags = str(data.get("tags") or "")
        notes = str(data.get("notes") or "")
        if not database.update_feedback_extras(current_user()["id"], paper_id, tags, notes):
            return jsonify({"error": "Saved paper not found."}), 404
        return jsonify({"ok": True})

    @app.delete("/api/feedback/<int:paper_id>")
    @login_required
    def remove_feedback(paper_id: int):
        if not database.delete_feedback(current_user()["id"], paper_id):
            return jsonify({"error": "Saved paper not found."}), 404
        return jsonify({"ok": True})

    @app.get("/api/library")
    @login_required
    def library():
        papers = [
            decorate(paper)
            for paper in database.list_feedback_papers(current_user()["id"], "save")
        ]
        tag_counts = Counter(
            tag.strip()
            for paper in papers
            for tag in (paper.get("feedback", {}).get("tags") or "").split(",")
            if tag.strip()
        )
        return jsonify({"papers": papers, "tag_counts": dict(tag_counts)})

    @app.get("/api/history")
    @login_required
    def history():
        user_id = current_user()["id"]
        return jsonify(
            {
                "searches": database.list_searches(user_id),
                "saved": [
                    decorate(paper)
                    for paper in database.list_feedback_papers(user_id, "save")[:12]
                ],
                "skipped": [
                    decorate(paper)
                    for paper in database.list_feedback_papers(user_id, "skip")[:12]
                ],
            }
        )

    @app.errorhandler(404)
    def not_found(_error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return render_template("index.html")

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7860"))
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(host="0.0.0.0", port=port, debug=debug)
