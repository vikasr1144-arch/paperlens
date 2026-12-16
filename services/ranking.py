"""Semantic ranking: query similarity + personalisation from saved papers."""

from __future__ import annotations

import logging
import math

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

import database
from config import Config
from services.embedding import embedder
from services.preprocessing import clean_text, embedding_text, truncate_for_embedding
from services.validation import recommendation_reason, validate_metadata

logger = logging.getLogger(__name__)


def _unit(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm > 0 else vector


def _clean_h_index(value) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def rank_papers(
    query: str,
    papers: list[dict],
    user_id: int,
    include_skipped: bool = False,
) -> list[dict]:
    """Score, personalise, validate and sort fetched papers."""
    if not papers:
        return []

    model_id = embedder.model_id
    feedback_map = database.get_feedback_map(user_id)
    saved_ids = [
        paper_id
        for paper_id, feedback in feedback_map.items()
        if feedback["action"] == "save"
    ]

    # Current results and previously saved papers both need vectors: the latter
    # form the personalisation profile and must survive across sessions.
    paper_by_id = {paper["id"]: paper for paper in papers}
    saved_papers = database.get_papers_by_ids(saved_ids)
    lookup = {**saved_papers, **paper_by_id}
    vectors = database.load_embeddings(list(lookup.keys()), model_id)

    missing_ids = [paper_id for paper_id in lookup if paper_id not in vectors]
    if missing_ids:
        texts = [
            truncate_for_embedding(
                embedding_text(lookup[paper_id]["title"], lookup[paper_id]["abstract"]),
                Config.MAX_EMBED_CHARS,
            )
            for paper_id in missing_ids
        ]
        computed = embedder.encode(texts)
        updates = []
        for paper_id, vector in zip(missing_ids, computed):
            vectors[paper_id] = vector
            updates.append((paper_id, vector, model_id))
        try:
            database.save_embeddings(updates)
        except Exception as exc:  # caching is an optimisation, not a requirement
            logger.warning("Could not cache embeddings: %s", exc)

    ordered_ids = [paper["id"] for paper in papers]
    matrix = np.vstack([vectors[paper_id] for paper_id in ordered_ids])

    query_vector = embedder.encode([clean_text(query)])[0]
    query_scores = cosine_similarity(query_vector.reshape(1, -1), matrix)[0]

    # Taste vector = mean of saved-paper vectors + the user's research topic.
    user = database.get_user(user_id) or {}
    topic = clean_text(user.get("research_topic"))
    profile_components = [vectors[paper_id] for paper_id in saved_ids if paper_id in vectors]
    if topic:
        profile_components.append(embedder.encode([topic])[0])
    profile_vector = (
        _unit(np.mean(np.vstack(profile_components), axis=0))
        if profile_components
        else None
    )
    profile_scores = (
        cosine_similarity(profile_vector.reshape(1, -1), matrix)[0]
        if profile_vector is not None
        else np.zeros(len(papers))
    )

    results = []
    candidates = []
    for paper, query_score, profile_score in zip(papers, query_scores, profile_scores):
        feedback = feedback_map.get(paper["id"])
        if feedback and feedback["action"] == "skip" and not include_skipped:
            continue
        candidates.append((paper, float(query_score), float(profile_score), feedback))

    if not candidates:
        return []

    # Log-normalised citation impact plus a small lead-author h-index boost.
    # Maxima are computed over the current result set, so ranking is stable
    # regardless of absolute citation scale.
    citation_values = [
        max(0, int(paper.get("citation_count") or 0))
        for paper, *_ in candidates
    ]
    h_index_values = [
        max(0, int(_clean_h_index(paper.get("lead_author_h_index")) or 0))
        for paper, *_ in candidates
    ]
    max_citations = max(citation_values, default=0)
    max_h_index = max(h_index_values, default=0)

    for paper, query_score, profile_score, feedback in candidates:
        citations = max(0, int(paper.get("citation_count") or 0))
        clean_h_index = _clean_h_index(paper.get("lead_author_h_index"))
        h_index = clean_h_index if clean_h_index is not None else 0
        semantic_score = float(np.clip(query_score, 0.0, 1.0))
        citation_norm = (
            math.log1p(citations) / math.log1p(max_citations)
            if max_citations > 0
            else 0.0
        )
        h_index_norm = (
            math.log1p(h_index) / math.log1p(max_h_index)
            if max_h_index > 0
            else 0.0
        )
        citation_score = float(
            (1.0 - Config.H_INDEX_BOOST_WEIGHT) * citation_norm
            + Config.H_INDEX_BOOST_WEIGHT * h_index_norm
        )
        final_score = (
            Config.CITATION_WEIGHT * citation_score
            + Config.SEMANTIC_WEIGHT * semantic_score
        )
        if feedback and feedback["action"] == "skip":
            final_score -= Config.SKIP_PENALTY
        if paper.get("is_stub"):
            final_score -= Config.STUB_PENALTY
        final_score = float(np.clip(final_score, 0.0, 1.0))

        validation = validate_metadata(paper)
        presentation = dict(paper)
        presentation.pop("raw_json", None)
        presentation.update(
            {
                "score": round(final_score * 100, 1),
                "final_score": round(final_score, 4),
                "semantic_score": round(semantic_score * 100, 1),
                "citation_score": round(citation_score * 100, 1),
                "query_score": round(query_score * 100, 1),
                "profile_score": round(profile_score * 100, 1),
                "citation_count": citations,
                "lead_author_h_index": clean_h_index,
                "is_free": bool(paper.get("is_free")),
                "is_stub": bool(paper.get("is_stub")),
                "validation": validation,
                "reason": recommendation_reason(
                    final_score * 100,
                    validation,
                    paper["source"],
                    float(profile_score) if profile_vector is not None else 0.0,
                    bool(feedback and feedback["action"] == "skip"),
                    semantic_score=semantic_score * 100,
                    citations=citations,
                ),
                "feedback": feedback,
            }
        )
        results.append(presentation)

    results.sort(
        key=lambda item: (
            item["final_score"],
            item.get("citation_count") or 0,
            item.get("semantic_score") or 0,
            item.get("year") or 0,
        ),
        reverse=True,
    )
    return results[: Config.RESULT_LIMIT]
