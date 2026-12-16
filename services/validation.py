"""Deterministic metadata validation and human-readable recommendation reasons."""

from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

_ARXIV_ID = re.compile(r"^(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})$", re.IGNORECASE)
_DOI = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)
_TRUSTED_HOSTS = {
    "arxiv.org",
    "www.arxiv.org",
    "export.arxiv.org",
    "semanticscholar.org",
    "www.semanticscholar.org",
    "openalex.org",
    "www.openalex.org",
    "api.openalex.org",
    "crossref.org",
    "www.crossref.org",
    "api.crossref.org",
    "doi.org",
    "dx.doi.org",
}


def validate_metadata(paper: dict) -> dict:
    """Check identifier, authors, year, abstract and source URL of a paper."""
    checks: list[dict] = []

    arxiv_id = (paper.get("arxiv_id") or "").strip()
    doi = (paper.get("doi") or "").strip()
    identifier_ok = bool(_ARXIV_ID.match(arxiv_id) or _DOI.match(doi))
    checks.append(
        {
            "label": "Valid arXiv ID / DOI",
            "ok": identifier_ok,
            "detail": arxiv_id or doi or "No identifier returned by source",
        }
    )

    authors = paper.get("authors") or []
    checks.append(
        {
            "label": "Complete author list",
            "ok": len(authors) > 0,
            "detail": f"{len(authors)} author(s)",
        }
    )

    year = paper.get("year")
    current_year = datetime.now().year
    year_ok = isinstance(year, int) and 1930 <= year <= current_year + 1
    checks.append(
        {
            "label": "Publication year",
            "ok": year_ok,
            "detail": str(year) if year else "Not provided",
        }
    )

    abstract = (paper.get("abstract") or "").strip()
    checks.append(
        {
            "label": "Abstract present",
            "ok": len(abstract) >= 40,
            "detail": f"{len(abstract)} characters",
        }
    )

    parsed = urlparse(paper.get("url") or "")
    url_ok = parsed.scheme in {"http", "https"} and (
        parsed.netloc.lower() in _TRUSTED_HOSTS or parsed.netloc.lower().endswith(".arxiv.org")
    )
    checks.append(
        {
            "label": "Valid source URL",
            "ok": url_ok,
            "detail": parsed.netloc or "No URL",
        }
    )

    issues = [f"{check['label']}: {check['detail']}" for check in checks if not check["ok"]]
    valid = not issues
    return {
        "valid": valid,
        "status": "verified" if valid else "needs_review",
        "badge": "Verified Metadata" if valid else "Needs Review",
        "checks": checks,
        "issues": issues,
        "summary": "All 5 metadata checks passed" if valid else "; ".join(issues),
    }


def recommendation_reason(
    score: float,
    validation: dict,
    source: str,
    profile_boost: float = 0.0,
    was_skipped: bool = False,
    *,
    semantic_score: float | None = None,
    citations: int | None = None,
) -> str:
    parts = [f"{score:.0f}% ranking score"]
    if semantic_score is not None:
        parts.append(f"{semantic_score:.0f}% semantic relevance")
    if citations:
        parts.append(f"{citations:,} citations")
    parts.append(
        f"Verified {source} source" if validation["valid"] else "Metadata needs review"
    )
    if profile_boost > 0.01:
        parts.append("tuned to your saved papers")
    if was_skipped:
        parts.append("previously skipped")
    return " • ".join(parts)
