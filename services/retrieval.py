"""Live paper retrieval from arXiv and (optionally) Semantic Scholar."""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlencode

import requests

from config import Config
from services.preprocessing import clean_text, normalise_title

logger = logging.getLogger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"


def _get(url: str, params: dict | None = None, headers: dict | None = None, safe: str = "") -> requests.Response:
    query = urlencode(params, safe=safe) if params else ""
    full_url = f"{url}?{query}" if query else url
    response = requests.get(
        full_url,
        headers={
            "User-Agent": "AcademicPaperRecommender/1.0 (mini-project; contact: student@example.edu)",
            **(headers or {}),
        },
        timeout=Config.REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response


def build_arxiv_query(query: str) -> str:
    """Turn free text into an arXiv 'all:' AND query (avoids brittle phrase syntax)."""
    terms = re.findall(r"[A-Za-z0-9]+", query)
    if not terms:
        return "all:research"
    return "+AND+".join(f"all:{term}" for term in terms[:8])


def _entry_text(entry: ET.Element, path: str, default: str = "") -> str:
    node = entry.find(path)
    return clean_text(node.text if node is not None and node.text else default)


def parse_arxiv_feed(xml_text: str) -> list[dict]:
    root = ET.fromstring(xml_text)
    papers = []
    for entry in root.findall(f"{ATOM}entry"):
        raw_url = _entry_text(entry, f"{ATOM}id")
        if not raw_url:
            continue
        arxiv_id = raw_url.rsplit("/abs/", 1)[-1] if "/abs/" in raw_url else raw_url.rsplit("/", 1)[-1]
        arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
        if not re.match(r"^(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})$", arxiv_id, re.IGNORECASE):
            continue  # skip malformed identifiers

        published = _entry_text(entry, f"{ATOM}published")
        year_match = re.match(r"(\d{4})", published)
        authors = [
            clean_text(author.findtext(f"{ATOM}name", ""))
            for author in entry.findall(f"{ATOM}author")
        ]
        authors = [name for name in authors if name]

        pdf_url = ""
        for link in entry.findall(f"{ATOM}link"):
            if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                pdf_url = link.get("href", "")
                break
        if not pdf_url:
            pdf_url = raw_url.replace("/abs/", "/pdf/")

        category_node = entry.find(f"{ARXIV_NS}primary_category")
        category = ""
        if category_node is not None:
            category = category_node.get("term", "")

        papers.append(
            {
                "external_id": f"arxiv:{arxiv_id}",
                "title": _entry_text(entry, f"{ATOM}title"),
                "authors": authors,
                "abstract": _entry_text(entry, f"{ATOM}summary"),
                "year": int(year_match.group(1)) if year_match else None,
                "source": "arXiv",
                "url": raw_url.replace("http://", "https://"),
                "pdf_url": pdf_url.replace("http://", "https://"),
                "doi": _entry_text(entry, f"{ARXIV_NS}doi") or None,
                "arxiv_id": arxiv_id,
                "category": category or None,
                "citation_count": None,
                "raw_json": ET.tostring(entry, encoding="unicode"),
            }
        )
    return papers


def fetch_arxiv(query: str, limit: int | None = None) -> list[dict]:
    limit = limit or Config.ARXIV_MAX_RESULTS
    response = _get(
        Config.ARXIV_API_URL,
        params={
            "search_query": build_arxiv_query(query),
            "start": 0,
            "max_results": limit,
            "sortBy": "relevance",
            "sortOrder": "descending",
        },
        safe="+",
    )
    return parse_arxiv_feed(response.text)[:limit]


def fetch_semantic_scholar(query: str, limit: int | None = None) -> list[dict]:
    limit = limit or Config.S2_MAX_RESULTS
    headers = {}
    if Config.S2_API_KEY:
        headers["x-api-key"] = Config.S2_API_KEY

    response = _get(
        Config.S2_API_URL,
        params={
            "query": query,
            "limit": limit,
            "fields": ",".join(
                [
                    "title",
                    "abstract",
                    "authors",
                    "year",
                    "externalIds",
                    "url",
                    "openAccessPdf",
                    "citationCount",
                    "venue",
                    "publicationDate",
                ]
            ),
        },
        headers=headers,
    )
    payload = response.json()
    papers = []
    for item in payload.get("data", []):
        paper_id = item.get("paperId")
        if not paper_id:
            continue
        ids = item.get("externalIds") or {}
        arxiv_id = ids.get("ArXiv") or None
        if arxiv_id:
            arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
            if not re.match(r"^(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})$", arxiv_id, re.IGNORECASE):
                arxiv_id = None
        year = item.get("year")
        try:
            year = int(year) if year else None
        except (TypeError, ValueError):
            year = None
        authors = [
            clean_text(author.get("name", ""))
            for author in (item.get("authors") or [])
            if author.get("name")
        ]
        pdf_url = (item.get("openAccessPdf") or {}).get("url")
        url = item.get("url") or (
            f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "https://www.semanticscholar.org/"
        )
        papers.append(
            {
                "external_id": f"s2:{paper_id}",
                "title": clean_text(item.get("title")),
                "authors": authors,
                "abstract": clean_text(item.get("abstract")),
                "year": year,
                "source": "Semantic Scholar",
                "url": url,
                "pdf_url": pdf_url,
                "doi": ids.get("DOI"),
                "arxiv_id": arxiv_id,
                "category": clean_text(item.get("venue")) or None,
                "citation_count": item.get("citationCount"),
                "raw_json": item,
            }
        )
    return papers


def deduplicate(papers: list[dict]) -> list[dict]:
    """Prefer arXiv records when the same paper appears in both sources."""
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    ordered = sorted(papers, key=lambda paper: 0 if paper["source"] == "arXiv" else 1)
    unique = []
    for paper in ordered:
        key = paper["external_id"]
        title_key = normalise_title(paper["title"])
        if key in seen_ids or (title_key and title_key in seen_titles):
            continue
        seen_ids.add(key)
        if title_key:
            seen_titles.add(title_key)
        unique.append(paper)
    return unique


def fetch_papers(query: str, use_semantic_scholar: bool = False) -> tuple[list[dict], list[str]]:
    """Return (papers, warnings); a failing source never breaks the other one."""
    warnings: list[str] = []
    papers: list[dict] = []

    try:
        papers.extend(fetch_arxiv(query))
    except Exception as exc:  # noqa: BLE001 - network errors are reported to the UI
        logger.exception("arXiv retrieval failed")
        warnings.append(f"arXiv lookup failed: {exc}")

    if use_semantic_scholar:
        try:
            papers.extend(fetch_semantic_scholar(query))
        except Exception as exc:  # noqa: BLE001
            logger.exception("Semantic Scholar retrieval failed")
            warnings.append(
                f"Semantic Scholar lookup failed ({exc}). It is rate-limited without an API key."
            )

    return deduplicate(papers), warnings
