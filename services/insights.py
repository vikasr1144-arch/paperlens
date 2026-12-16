"""Search insights: topic clustering, citation graph and a reading path.

Heavy optional dependencies (UMAP, NetworkX) are imported lazily and every
feature degrades to a safe fallback. A sparse result set or a failed analytics
step must never turn a successful search into a 500.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from itertools import combinations

import numpy as np
from sklearn.cluster import KMeans
from sklearn.decomposition import PCA
from sklearn.feature_extraction.text import TfidfVectorizer

import database
from services.embedding import embedder
from services.preprocessing import clean_text

logger = logging.getLogger(__name__)

_SURVEY_TERMS = (
    "survey",
    "review",
    "overview",
    "tutorial",
    "systematic review",
    "state of the art",
    "state-of-the-art",
    "meta-analysis",
)
_STOP_WORDS = "english"


def _safe_float(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _safe_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _paper_text(paper: dict) -> str:
    """Title and abstract drive clustering; the venue/category is too generic."""
    return " ".join(
        part
        for part in (
            clean_text(paper.get("title")),
            clean_text(paper.get("abstract")),
        )
        if part
    ).strip()


def _load_vectors(papers: list[dict]) -> tuple[np.ndarray, str]:
    """Load cached search embeddings, falling back to a local TF-IDF matrix."""
    ids = [int(paper["id"]) for paper in papers if paper.get("id") is not None]
    try:
        cached = database.load_embeddings(ids, embedder.model_id)
    except Exception:  # noqa: BLE001 - map generation is optional
        cached = {}
    if ids and len(cached) == len(ids):
        try:
            matrix = np.vstack([cached[paper_id] for paper_id in ids])
            return np.asarray(matrix, dtype=np.float32), "search-embeddings"
        except Exception:  # noqa: BLE001
            pass

    try:
        docs = [_paper_text(paper) or "untitled paper" for paper in papers]
        vectorizer = TfidfVectorizer(
            stop_words=_STOP_WORDS,
            ngram_range=(1, 2),
            max_features=1200,
            sublinear_tf=True,
        )
        matrix = vectorizer.fit_transform(docs).toarray()
        return np.asarray(matrix, dtype=np.float32), "tfidf-fallback"
    except Exception:  # noqa: BLE001 - deterministic positions are the last resort
        return np.zeros((len(papers), 2), dtype=np.float32), "position-fallback"


def _pca_coordinates(vectors: np.ndarray) -> np.ndarray:
    if len(vectors) == 0:
        return np.zeros((0, 2), dtype=np.float32)
    if len(vectors) == 1:
        return np.zeros((1, 2), dtype=np.float32)
    try:
        coords = PCA(n_components=2, random_state=42).fit_transform(vectors)
        return np.asarray(coords, dtype=np.float32)
    except Exception:  # noqa: BLE001
        return np.zeros((len(vectors), 2), dtype=np.float32)


def _fallback_coordinates(count: int) -> np.ndarray:
    """Place papers on a circle when both UMAP and PCA are unavailable."""
    if count <= 0:
        return np.zeros((0, 2), dtype=np.float32)
    if count == 1:
        return np.zeros((1, 2), dtype=np.float32)
    angles = np.linspace(0.0, 2.0 * math.pi, count, endpoint=False)
    return np.column_stack((np.cos(angles), np.sin(angles))).astype(np.float32)


def _coordinates(vectors: np.ndarray) -> tuple[np.ndarray, str]:
    count = len(vectors)
    if count < 4:
        return _pca_coordinates(vectors), "PCA fallback (small result set)"
    try:
        import umap  # type: ignore

        reducer = umap.UMAP(
            n_components=2,
            random_state=42,
            n_neighbors=min(5, max(2, count - 1)),
            min_dist=0.25,
            metric="cosine",
            n_jobs=1,
            low_memory=True,
        )
        coords = reducer.fit_transform(vectors)
        return np.asarray(coords, dtype=np.float32), "UMAP"
    except Exception as exc:  # noqa: BLE001 - PCA keeps the map usable
        logger.warning("UMAP unavailable (%s); using PCA topic map", exc)
        coords = _pca_coordinates(vectors)
        if np.isfinite(coords).all() and np.any(coords):
            return coords, "PCA fallback"
        return _fallback_coordinates(count), "position fallback"


def _cluster_count(count: int) -> int:
    if count < 2:
        return 1
    return min(4, max(2, count // 3))


def _cluster_labels(
    papers: list[dict], labels: np.ndarray, cluster_count: int
) -> dict[int, str]:
    labels_out: dict[int, str] = {}
    used_labels: set[str] = set()
    for cluster_id in range(cluster_count):
        docs = [
            _paper_text(paper)
            for paper, label in zip(papers, labels)
            if int(label) == cluster_id and _paper_text(paper)
        ]
        if not docs:
            labels_out[cluster_id] = f"Topic {cluster_id + 1}"
            continue
        try:
            vectorizer = TfidfVectorizer(
                stop_words=_STOP_WORDS,
                ngram_range=(1, 3),
                max_features=240,
                sublinear_tf=True,
            )
            matrix = vectorizer.fit_transform(docs)
            terms = vectorizer.get_feature_names_out()
            weights = np.asarray(matrix.sum(axis=0)).ravel()
            ordered = [terms[index] for index in weights.argsort()[::-1]]
            phrases = [
                term for term in ordered
                if 2 <= len(term.split()) <= 3
            ]
            unigrams = [
                term for term in ordered
                if len(term.split()) == 1 and len(term) > 2
            ]
            candidates = phrases + [
                " ".join(unigrams[index:index + 2])
                for index in range(max(0, len(unigrams) - 1))
            ]
            label = next(
                (
                    candidate for candidate in candidates[:18]
                    if candidate and candidate.lower() not in used_labels
                ),
                "",
            )
            if not label:
                label = f"Topic {cluster_id + 1}"
            labels_out[cluster_id] = label.title()
            used_labels.add(labels_out[cluster_id].lower())
        except Exception:  # noqa: BLE001 - a generic label is acceptable
            labels_out[cluster_id] = f"Topic {cluster_id + 1}"
    return labels_out


def _topic_clusters(papers: list[dict]) -> dict:
    if not papers:
        return {"points": [], "clusters": [], "method": "none", "embedding_source": "none"}

    vectors, embedding_source = _load_vectors(papers)
    count = len(papers)
    k = _cluster_count(count)
    labels = np.zeros(count, dtype=int)
    try:
        if count >= 2:
            k = min(k, count)
            model = KMeans(n_clusters=k, random_state=42, n_init="auto")
            labels = model.fit_predict(vectors)
        else:
            k = 1
    except Exception as exc:  # noqa: BLE001 - one topic is still a valid map
        logger.warning("K-Means clustering failed (%s); using one topic", exc)
        k = 1
        labels = np.zeros(count, dtype=int)

    coords, method = _coordinates(vectors)
    cluster_labels = _cluster_labels(papers, labels, k)
    points = []
    for paper, label, (x, y) in zip(papers, labels, coords):
        cluster_id = int(label)
        paper["cluster_id"] = cluster_id
        paper["cluster_label"] = cluster_labels.get(cluster_id, f"Topic {cluster_id + 1}")
        points.append(
            {
                "paper_id": int(paper["id"]),
                "title": paper.get("title") or "Untitled paper",
                "x": round(_safe_float(x), 4),
                "y": round(_safe_float(y), 4),
                "cluster_id": cluster_id,
                "cluster_label": paper["cluster_label"],
                "source": paper.get("source") or "Unknown",
                "citations": max(0, int(paper.get("citation_count") or 0)),
                "h_index": paper.get("lead_author_h_index"),
                "is_free": bool(paper.get("is_free")),
            }
        )

    clusters = [
        {"id": cluster_id, "label": label}
        for cluster_id, label in sorted(cluster_labels.items())
    ]
    return {
        "points": points,
        "clusters": clusters,
        "method": method,
        "embedding_source": embedding_source,
        "cluster_count": len(clusters),
    }


def _openalex_id(value) -> str | None:
    if not value:
        return None
    return str(value).rstrip("/").rsplit("/", 1)[-1] or None


def _references_for_result(paper: dict, raw_papers: dict[int, dict]) -> tuple[str | None, set[str]]:
    raw = raw_papers.get(int(paper["id"]), {}) if paper.get("id") is not None else {}
    raw_json = raw.get("raw_json") or {}
    if not isinstance(raw_json, dict):
        return None, set()
    openalex_id = _openalex_id(raw_json.get("id")) if raw.get("source") == "OpenAlex" else None
    referenced = {
        ref_id
        for ref_id in (_openalex_id(value) for value in raw_json.get("referenced_works") or [])
        if ref_id
    }
    return openalex_id, referenced


def _citation_graph(papers: list[dict], raw_papers: dict[int, dict]) -> dict:
    if not papers:
        return {"hubs": [], "edges": 0, "mode": "none"}

    try:
        import networkx as nx  # type: ignore
    except Exception as exc:  # noqa: BLE001 - citation fallback below
        logger.warning("NetworkX unavailable (%s); using citation influence", exc)
        nx = None

    info: dict[int, tuple[str | None, set[str]]] = {}
    openalex_to_paper: dict[str, int] = {}
    for paper in papers:
        paper_id = int(paper["id"])
        openalex_id, references = _references_for_result(paper, raw_papers)
        info[paper_id] = (openalex_id, references)
        if openalex_id:
            openalex_to_paper[openalex_id] = paper_id

    edges = 0
    graph = None
    pagerank: dict[int, float] = {}
    if nx is not None:
        try:
            graph = nx.DiGraph()
            for paper in papers:
                graph.add_node(int(paper["id"]), title=paper.get("title") or "")
            for paper in papers:
                paper_id = int(paper["id"])
                _, references = info[paper_id]
                for reference in references:
                    target = openalex_to_paper.get(reference)
                    if target and target != paper_id:
                        graph.add_edge(paper_id, target)
                        edges += 1

            # Papers that cite the same foundational works are connected in
            # both directions so PageRank captures shared intellectual roots.
            pairs = combinations(
                [
                    (paper_id, references)
                    for paper_id, (_, references) in info.items()
                    if len(references) >= 3
                ],
                2,
            )
            for (left_id, left_refs), (right_id, right_refs) in pairs:
                overlap = len(left_refs & right_refs) / max(1, len(left_refs | right_refs))
                if overlap >= 0.4:
                    if not graph.has_edge(left_id, right_id):
                        graph.add_edge(left_id, right_id, shared_references=True)
                        edges += 1
                    if not graph.has_edge(right_id, left_id):
                        graph.add_edge(right_id, left_id, shared_references=True)
                        edges += 1

            if graph.number_of_nodes() and graph.number_of_edges():
                pagerank = nx.pagerank(graph, alpha=0.85, max_iter=200, tol=1e-06)
                # Symmetric, fully connected graphs produce a uniform PageRank.
                # It carries no relative signal, so fall back to citations.
                values = list(pagerank.values())
                if values and (max(values) - min(values)) < 1e-9:
                    pagerank = {}
            elif graph.number_of_nodes():
                # PageRank on an edgeless graph is uniform and therefore not a
                # useful influence signal; use citations instead.
                pagerank = {}
        except Exception as exc:  # noqa: BLE001 - fall back to citations
            logger.warning("PageRank failed (%s); using citation influence", exc)
            pagerank = {}

    if not pagerank:
        # Sparse graphs are common because only OpenAlex exposes references.
        # Citation counts provide a deterministic, explainable influence proxy.
        pagerank = {
            int(paper["id"]): math.log1p(max(0, int(paper.get("citation_count") or 0)))
            for paper in papers
        }
        mode = "citation-fallback"
    else:
        mode = "pagerank"

    values = list(pagerank.values())
    low, high = min(values, default=0.0), max(values, default=0.0)
    normalized: dict[int, float] = {}
    for paper in papers:
        paper_id = int(paper["id"])
        value = pagerank.get(paper_id, 0.0)
        if high > low:
            score = 100.0 * (value - low) / (high - low)
        elif high > 0:
            score = 50.0
        else:
            score = 0.0
        normalized[paper_id] = round(score, 1)
        paper["influence_score"] = normalized[paper_id]
        paper["graph_hub"] = False

    hubs = sorted(
        papers,
        key=lambda paper: (
            normalized.get(int(paper["id"]), 0.0),
            paper.get("citation_count") or 0,
            paper.get("semantic_score") or 0,
        ),
        reverse=True,
    )[: min(3, len(papers))]
    for paper in hubs:
        paper["graph_hub"] = True

    return {
        "hubs": [
            {
                "paper_id": int(paper["id"]),
                "title": paper.get("title") or "Untitled paper",
                "influence_score": paper.get("influence_score"),
                "citations": max(0, int(paper.get("citation_count") or 0)),
                "source": paper.get("source") or "Unknown",
            }
            for paper in hubs
        ],
        "edges": edges,
        "mode": mode,
    }


def _is_survey(paper: dict) -> bool:
    text = " ".join(
        [
            clean_text(paper.get("title")),
            clean_text(paper.get("abstract")),
            clean_text(paper.get("category")),
        ]
    ).lower()
    return any(term in text for term in _SURVEY_TERMS)


def _reading_path(papers: list[dict]) -> list[dict]:
    if not papers:
        return []

    current_year = datetime.now().year
    candidates = papers[: min(15, len(papers))]
    used: set[int] = set()
    stages = [
        {
            "key": "foundations",
            "title": "Stage 1 · Foundations & Surveys",
            "description": "Start with framing surveys and older, highly cited work.",
            "papers": [],
        },
        {
            "key": "methods",
            "title": "Stage 2 · Core Methods & Frameworks",
            "description": "Study the methods with the strongest graph influence and citation impact.",
            "papers": [],
        },
        {
            "key": "frontier",
            "title": "Stage 3 · Recent & State-of-the-Art",
            "description": "Finish with the newest work and the open problems it addresses.",
            "papers": [],
        },
    ]

    def add(stage_index: int, paper: dict, reason: str, limit: int = 3) -> None:
        if len(stages[stage_index]["papers"]) >= limit:
            return
        used.add(int(paper["id"]))
        stages[stage_index]["papers"].append(
            {
                "paper_id": int(paper["id"]),
                "title": paper.get("title") or "Untitled paper",
                "authors": paper.get("authors") or [],
                "year": paper.get("year"),
                "source": paper.get("source") or "Unknown",
                "citations": max(0, int(paper.get("citation_count") or 0)),
                "h_index": paper.get("lead_author_h_index"),
                "influence_score": paper.get("influence_score"),
                "semantic_score": paper.get("semantic_score"),
                "cluster_label": paper.get("cluster_label"),
                "is_free": bool(paper.get("is_free")),
                "reason": reason,
            }
        )

    top_first = sorted(
        candidates,
        key=lambda item: (
            item.get("final_score") or 0,
            _safe_float(item.get("influence_score")),
            item.get("citation_count") or 0,
        ),
        reverse=True,
    )
    newest_first = sorted(
        candidates,
        key=lambda item: (
            item.get("year") or 0,
            item.get("semantic_score") or 0,
            item.get("final_score") or 0,
        ),
        reverse=True,
    )

    # Stage 1: at most two framing papers leave room for methods and frontier
    # (one for very small result sets, so all three stages can appear).
    foundation_limit = 2 if len(candidates) >= 6 else 1
    surveys = [paper for paper in candidates if _is_survey(paper)]
    for paper in sorted(
        surveys,
        key=lambda item: max(0, int(item.get("citation_count") or 0)),
        reverse=True,
    )[:foundation_limit]:
        add(
            0,
            paper,
            "Survey or review that frames the research area before deeper methods.",
        )
    for paper in sorted(
        candidates,
        key=lambda item: max(0, int(item.get("citation_count") or 0)),
        reverse=True,
    ):
        if len(stages[0]["papers"]) >= foundation_limit:
            break
        if int(paper["id"]) in used:
            continue
        year = _safe_int(paper.get("year"))
        citations = max(0, int(paper.get("citation_count") or 0))
        if year is not None and year <= current_year - 4 and citations >= 20:
            add(
                0,
                paper,
                "Older, highly cited work that helped establish the field's foundations.",
            )

    # Stage 3 is chosen before methods so the newest papers cannot be consumed
    # by the methods stage when the result set is small.
    frontier_limit = 3 if len(candidates) >= 9 else max(1, len(candidates) // 3)
    for paper in newest_first:
        if len(stages[2]["papers"]) >= frontier_limit:
            break
        if int(paper["id"]) in used:
            continue
        year = _safe_int(paper.get("year"))
        semantic = _safe_float(paper.get("semantic_score"))
        if year is not None and year >= current_year - 1:
            reason = (
                f"Recent ({year}) paper with {semantic:.0f}% semantic relevance "
                "to your query."
            )
        else:
            reason = (
                f"Newest available work in this result set ({year or 'year unknown'}), "
                "positioned for current practice and open problems."
            )
        add(2, paper, reason)

    # Stage 2: highest graph influence and citation weight remaining.
    for paper in sorted(
        [paper for paper in candidates if int(paper["id"]) not in used],
        key=lambda item: (
            _safe_float(item.get("influence_score")),
            item.get("citation_count") or 0,
            item.get("semantic_score") or 0,
        ),
        reverse=True,
    ):
        if len(stages[1]["papers"]) >= 3:
            break
        influence = _safe_float(paper.get("influence_score"))
        citations = max(0, int(paper.get("citation_count") or 0))
        semantic = _safe_float(paper.get("semantic_score"))
        if influence >= 20 or citations >= 10 or semantic >= 35:
            add(
                1,
                paper,
                f"High graph influence ({influence:.0f}/100) with {citations:,} citations.",
            )

    # Fill short stages fairly so all three stages remain readable for small or
    # unusually distributed result sets.
    for target in (1, 2, 3):
        for stage_index in range(3):
            pool = newest_first if stage_index == 2 else top_first
            for paper in pool:
                if len(stages[stage_index]["papers"]) >= target:
                    break
                if int(paper["id"]) in used:
                    continue
                if stage_index == 0:
                    reason = "Background context that prepares for the core methods."
                elif stage_index == 1:
                    reason = (
                        f"Core method with {int(paper.get('citation_count') or 0):,} "
                        "citations and direct relevance to the query."
                    )
                else:
                    reason = (
                        f"Newest available work ({paper.get('year') or 'year unknown'}) "
                        "for current practice and open problems."
                    )
                add(stage_index, paper, reason)

    for index, stage in enumerate(stages):
        if index == 2:
            stage["papers"].sort(
                key=lambda paper: (
                    paper.get("year") or 0,
                    paper.get("semantic_score") or 0,
                    paper.get("influence_score") or 0,
                ),
                reverse=True,
            )
        else:
            stage["papers"].sort(
                key=lambda paper: (
                    paper.get("influence_score") or 0,
                    paper.get("citations") or 0,
                    paper.get("semantic_score") or 0,
                ),
                reverse=True,
            )
    return stages


def _empty_payload(papers: list[dict]) -> dict:
    return {
        "topic_map": {"points": [], "clusters": [], "method": "unavailable"},
        "hubs": [],
        "reading_path": [],
        "access_counts": {
            "all": len(papers),
            "free": sum(1 for paper in papers if paper.get("is_free")),
            "paid": sum(1 for paper in papers if not paper.get("is_free")),
        },
        "graph": {"edges": 0, "mode": "unavailable"},
    }


def build_search_insights(
    papers: list[dict], raw_papers: list[dict] | None = None
) -> dict:
    """Attach cluster, access and influence fields, returning display metadata."""
    raw_by_id = {
        int(paper["id"]): paper
        for paper in (raw_papers or [])
        if paper.get("id") is not None
    }
    for paper in papers:
        paper["is_free"] = bool(paper.get("is_free"))
        paper["access_label"] = (
            "Free / Open Access" if paper["is_free"] else "Paid / Publisher Access"
        )

    try:
        topic_map = _topic_clusters(papers)
    except Exception:  # noqa: BLE001 - map is optional
        logger.exception("Topic clustering failed")
        topic_map = {"points": [], "clusters": [], "method": "unavailable"}

    try:
        graph = _citation_graph(papers, raw_by_id)
    except Exception:  # noqa: BLE001 - graph is optional
        logger.exception("Citation graph failed")
        graph = {"hubs": [], "edges": 0, "mode": "unavailable"}
        for paper in papers:
            paper.setdefault("influence_score", 0.0)
            paper.setdefault("graph_hub", False)

    try:
        reading_path = _reading_path(papers)
    except Exception:  # noqa: BLE001 - reading path is optional
        logger.exception("Reading path generation failed")
        reading_path = []

    return {
        "topic_map": topic_map,
        "hubs": graph.get("hubs", []),
        "graph": {"edges": graph.get("edges", 0), "mode": graph.get("mode", "none")},
        "reading_path": reading_path,
        "access_counts": {
            "all": len(papers),
            "free": sum(1 for paper in papers if paper.get("is_free")),
            "paid": sum(1 for paper in papers if not paper.get("is_free")),
        },
    }
