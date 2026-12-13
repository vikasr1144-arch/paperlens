"""Live paper retrieval from arXiv, Semantic Scholar, OpenAlex and Crossref."""

from __future__ import annotations

import logging
import os
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlencode

import requests

from config import Config
from services.preprocessing import clean_text, normalise_title

logger = logging.getLogger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"

# Canonical display order used by source badges, counts and duplicate handling.
SOURCE_ORDER = ("arXiv", "Semantic Scholar", "OpenAlex", "Crossref")
_SOURCE_PRIORITY = {name: index for index, name in enumerate(SOURCE_ORDER)}
_STRICT_TIMEOUT_SOURCES = frozenset(("Semantic Scholar", "OpenAlex", "Crossref"))
_ARXIV_ID = re.compile(r"^(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})$", re.IGNORECASE)


def _source_timeout(source: str) -> int:
    return 20 if source in _STRICT_TIMEOUT_SOURCES else Config.REQUEST_TIMEOUT


def _get(
    url: str,
    params: dict | None = None,
    headers: dict | None = None,
    safe: str = "",
    timeout: float | None = None,
) -> requests.Response:
    query = urlencode(params, safe=safe) if params else ""
    full_url = f"{url}?{query}" if query else url
    response = requests.get(
        full_url,
        headers={
            "User-Agent": "AcademicPaperRecommender/1.0 (mini-project; contact: student@example.edu)",
            **(headers or {}),
        },
        timeout=timeout if timeout is not None else Config.REQUEST_TIMEOUT,
    )
    response.raise_for_status()
    return response


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _normalise_doi(value) -> str | None:
    if not value:
        return None
    doi = str(value).strip()
    doi = re.sub(r"^https?://(?:dx\.)?doi\.org/", "", doi, flags=re.IGNORECASE)
    return doi or None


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
        if not _ARXIV_ID.match(arxiv_id):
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
                # arXiv's Atom feed does not expose citation counts or author h-index.
                "lead_author_h_index": None,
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
                    "authors.name",
                    "authors.hIndex",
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
        timeout=_source_timeout("Semantic Scholar"),
    )
    payload = response.json()
    papers = []
    for item in payload.get("data") or []:
        paper_id = item.get("paperId")
        if not paper_id:
            continue
        ids = item.get("externalIds") or {}
        arxiv_id = ids.get("ArXiv") or None
        if arxiv_id:
            arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
            if not _ARXIV_ID.match(arxiv_id):
                arxiv_id = None
        year = _as_int(item.get("year"))
        authors_raw = item.get("authors") or []
        authors = [
            clean_text(author.get("name", ""))
            for author in authors_raw
            if author.get("name")
        ]
        lead_h_index = _as_int(authors_raw[0].get("hIndex")) if authors_raw else None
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
                "doi": _normalise_doi(ids.get("DOI")),
                "arxiv_id": arxiv_id,
                "category": clean_text(item.get("venue")) or None,
                "citation_count": _as_int(item.get("citationCount")),
                "lead_author_h_index": lead_h_index,
                "raw_json": item,
            }
        )
    return papers[:limit]


def _openalex_abstract(inverted_index) -> str:
    """Rebuild plain text from OpenAlex's word -> positions representation."""
    if not isinstance(inverted_index, dict):
        return ""
    positioned: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for position in positions:
            if isinstance(position, int):
                positioned.append((position, str(word)))
    positioned.sort(key=lambda item: item[0])
    return clean_text(" ".join(word for _, word in positioned))


def _openalex_author_h_index(author_ids: list[str]) -> dict[str, int]:
    """Batch lookup for lead-author h-index values (one request per search)."""
    if not author_ids:
        return {}
    params = {
        "filter": f"id:{'|'.join(author_ids)}",
        "per-page": len(author_ids),
        "mailto": Config.CONTACT_EMAIL,
    }
    openalex_api_key = os.getenv("OPENALEX_API_KEY")
    if openalex_api_key:
        params["api_key"] = openalex_api_key
    response = _get(
        Config.OPENALEX_AUTHORS_API_URL,
        params=params,
        headers={"User-Agent": "mailto:paperlens@example.com"},
        timeout=_source_timeout("OpenAlex"),
    )
    payload = response.json()
    h_indexes: dict[str, int] = {}
    for author in payload.get("results") or []:
        author_id = str(author.get("id") or "").rsplit("/", 1)[-1]
        h_index = _as_int((author.get("summary_stats") or {}).get("h_index"))
        if author_id and h_index is not None:
            h_indexes[author_id] = h_index
    return h_indexes


def fetch_openalex(query: str, limit: int | None = None) -> list[dict]:
    limit = limit or Config.OPENALEX_MAX_RESULTS
    params = {
        "search": query,
        "per-page": limit,
        "mailto": Config.CONTACT_EMAIL,
    }
    openalex_api_key = os.getenv("OPENALEX_API_KEY")
    if openalex_api_key:
        params["api_key"] = openalex_api_key
    response = _get(
        Config.OPENALEX_API_URL,
        params=params,
        headers={"User-Agent": "mailto:paperlens@example.com"},
        timeout=_source_timeout("OpenAlex"),
    )
    payload = response.json()

    papers = []
    lead_author_by_external: dict[str, str] = {}
    for work in payload.get("results") or []:
        work_id = str(work.get("id") or "").rsplit("/", 1)[-1]
        title = clean_text(work.get("title") or work.get("display_name"))
        if not work_id or not title:
            continue

        authorships = work.get("authorships") or []
        authors = [
            clean_text(
                (authorship.get("author") or {}).get("display_name")
                or authorship.get("raw_author_name")
            )
            for authorship in authorships
        ]
        authors = [name for name in authors if name]

        lead_author_id = None
        if authorships:
            lead_author_id = str(
                (authorships[0].get("author") or {}).get("id") or ""
            ).rsplit("/", 1)[-1] or None

        doi = _normalise_doi(work.get("doi"))
        primary = work.get("primary_location") or {}
        best_oa = work.get("best_oa_location") or {}
        landing_page = primary.get("landing_page_url") or best_oa.get("landing_page_url")
        url = (
            f"https://doi.org/{doi}"
            if doi
            else landing_page or str(work.get("id") or "https://openalex.org/")
        )
        pdf_url = primary.get("pdf_url") or best_oa.get("pdf_url")
        source = primary.get("source") or {}
        category = clean_text(
            (work.get("primary_topic") or {}).get("display_name")
            or source.get("display_name")
        )
        external_id = f"openalex:{work_id}"
        papers.append(
            {
                "external_id": external_id,
                "title": title,
                "authors": authors,
                "abstract": _openalex_abstract(work.get("abstract_inverted_index")),
                "year": _as_int(work.get("publication_year")),
                "source": "OpenAlex",
                "url": url,
                "pdf_url": pdf_url,
                "doi": doi,
                "arxiv_id": None,
                "category": category or None,
                "citation_count": _as_int(work.get("cited_by_count")),
                "lead_author_h_index": None,
                "raw_json": work,
            }
        )
        if lead_author_id:
            lead_author_by_external[external_id] = lead_author_id

    if lead_author_by_external:
        try:
            h_indexes = _openalex_author_h_index(
                sorted(set(lead_author_by_external.values()))
            )
        except Exception:  # noqa: BLE001 - h-index lookup is an enrichment
            _log_provider_failure("OpenAlex", exc)
            h_indexes = {}
        for paper in papers:
            author_id = lead_author_by_external.get(paper["external_id"])
            if author_id:
                paper["lead_author_h_index"] = h_indexes.get(author_id)

    return papers[:limit]


def fetch_crossref(query: str, limit: int | None = None) -> list[dict]:
    limit = limit or Config.CROSSREF_MAX_RESULTS
    response = _get(
        Config.CROSSREF_API_URL,
        params={
            "query.bibliographic": query,
            "rows": limit,
            # Keep scholarly works and preprints; exclude figures, components,
            # datasets and peer-review records that otherwise dominate matches.
            "filter": (
                "type:journal-article,type:proceedings-article,"
                "type:posted-content,type:book-chapter,type:book,"
                "type:report,type:dissertation"
            ),
            "select": (
                "DOI,title,author,issued,abstract,is-referenced-by-count,"
                "type,URL,container-title,link"
            ),
            "mailto": Config.CONTACT_EMAIL,
        },
        headers={"User-Agent": "mailto:paperlens@example.com"},
        timeout=_source_timeout("Crossref"),
    )
    payload = response.json()
    items = (payload.get("message") or {}).get("items") or []

    papers = []
    for item in items:
        doi = _normalise_doi(item.get("DOI"))
        if not doi:
            continue  # without a DOI there is no stable identifier or link
        raw_title = item.get("title")
        if isinstance(raw_title, list):
            raw_title = raw_title[0] if raw_title else ""
        title = clean_text(raw_title)
        if not title:
            continue

        authors = []
        for author in item.get("author") or []:
            name = " ".join(
                part for part in (author.get("given"), author.get("family")) if part
            ).strip()
            if not name:
                name = clean_text(author.get("name"))
            if name:
                authors.append(name)

        date_parts = (item.get("issued") or {}).get("date-parts") or []
        year = _as_int(date_parts[0][0]) if date_parts and date_parts[0] else None

        pdf_url = None
        for link in item.get("link") or []:
            if str(link.get("content-type") or "").lower() == "application/pdf":
                pdf_url = link.get("URL")
                break

        raw_container = item.get("container-title")
        if isinstance(raw_container, list):
            raw_container = raw_container[0] if raw_container else ""
        category = clean_text(raw_container)

        papers.append(
            {
                "external_id": f"crossref:{doi.lower()}",
                "title": title,
                "authors": authors,
                "abstract": clean_text(item.get("abstract")),
                "year": year,
                "source": "Crossref",
                "url": f"https://doi.org/{doi}",
                "pdf_url": pdf_url,
                "doi": doi,
                "arxiv_id": None,
                "category": category or None,
                "citation_count": _as_int(item.get("is-referenced-by-count")),
                # Crossref does not publish author h-index values.
                "lead_author_h_index": None,
                "raw_json": item,
            }
        )
    return papers[:limit]


def deduplicate(papers: list[dict]) -> list[dict]:
    seen_ids: set[str] = set()
    seen_titles: set[str] = set()
    seen_dois: set[str] = set()
    ordered = sorted(
        papers, key=lambda paper: _SOURCE_PRIORITY.get(paper.get("source"), len(SOURCE_ORDER))
    )
    unique = []
    for paper in ordered:
        key = paper["external_id"]
        title_key = normalise_title(paper["title"])
        doi_key = (paper.get("doi") or "").strip().lower()
        if (
            key in seen_ids
            or (title_key and title_key in seen_titles)
            or (doi_key and doi_key in seen_dois)
        ):
            continue
        seen_ids.add(key)
        if title_key:
            seen_titles.add(title_key)
        if doi_key:
            seen_dois.add(doi_key)
        unique.append(paper)
    return unique


def _failure_warning(source: str, exc: Exception) -> dict:
    """Describe a provider failure without leaking exception internals to the UI."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status is not None:
        if status == 429:
            kind, message = "rate_limit", "Rate limit exceeded (HTTP 429)"
        elif status in (401, 403):
            kind, message = "http_error", f"Access denied (HTTP {status})"
        elif 400 <= status < 500:
            kind, message = "http_error", f"Request rejected (HTTP {status})"
        else:
            kind, message = "http_error", f"Provider error (HTTP {status})"
        return {
            "source": source,
            "code": int(status),
            "kind": kind,
            "message": message,
        }

    if isinstance(exc, requests.Timeout):
        return {
            "source": source,
            "code": None,
            "kind": "timeout",
            "message": f"Request timed out after {_source_timeout(source)} seconds",
        }
    if isinstance(exc, requests.ConnectionError):
        return {
            "source": source,
            "code": None,
            "kind": "connection",
            "message": "Could not connect to the provider",
        }

    message = str(exc).strip()[:160] or exc.__class__.__name__
    return {
        "source": source,
        "code": None,
        "kind": "error",
        "message": message,
    }


def _log_provider_failure(source: str, exc: Exception) -> None:
    """Log provider failures with enough detail for cold-start debugging."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    snippet = ""
    if response is not None:
        try:
            snippet = (getattr(response, "text", "") or "")[:500]
        except Exception:  # noqa: BLE001 - diagnostic logging must remain safe
            snippet = ""

    logging.warning(
        "%s retrieval failed: exception_class=%s, HTTP status=%s, response_snippet=%r",
        source,
        exc.__class__.__name__,
        status if status is not None else "N/A",
        snippet,
    )


def _fetch_source(name: str, fetcher) -> tuple[list[dict], dict | None]:
    """Run one provider in isolation so failures stay local to that source."""
    try:
        return fetcher(), None
    except Exception as exc:  # noqa: BLE001 - network errors are reported to the UI
        if name in _STRICT_TIMEOUT_SOURCES:
            _log_provider_failure(name, exc)
        else:
            logger.exception("%s retrieval failed", name)
        return [], _failure_warning(name, exc)


def fetch_papers(
    query: str,
    use_semantic_scholar: bool = True,
    use_openalex: bool = True,
    use_crossref: bool = True,
) -> tuple[list[dict], list[dict]]:
    """Return (papers, warnings); a failing source never breaks the other ones."""
    warnings: list[dict] = []
    papers: list[dict] = []

    jobs = [("arXiv", lambda: fetch_arxiv(query))]
    if use_semantic_scholar:
        jobs.append(("Semantic Scholar", lambda: fetch_semantic_scholar(query)))
    if use_openalex:
        jobs.append(("OpenAlex", lambda: fetch_openalex(query)))
    if use_crossref:
        jobs.append(("Crossref", lambda: fetch_crossref(query)))

    # Each source has its own try/except inside _fetch_source, so a 429 or
    # timeout cannot cancel the other concurrent requests.
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {
            pool.submit(_fetch_source, name, job): name for name, job in jobs
        }
        for future in as_completed(futures):
            name = futures[future]
            try:
                source_papers, warning = future.result()
            except Exception as exc:  # noqa: BLE001 - last-resort isolation
                if name in _STRICT_TIMEOUT_SOURCES:
                    _log_provider_failure(name, exc)
                else:
                    logger.exception("%s retrieval wrapper failed", name)
                source_papers, warning = [], _failure_warning(name, exc)
            papers.extend(source_papers)
            if warning:
                warnings.append(warning)

    warnings.sort(
        key=lambda warning: _SOURCE_PRIORITY.get(
            warning.get("source", ""), len(SOURCE_ORDER)
        )
    )
    return deduplicate(papers), warnings
