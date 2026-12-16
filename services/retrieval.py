"""Live paper retrieval from arXiv, Semantic Scholar, OpenAlex, Crossref,
DBLP, Europe PMC, DOAJ and PubMed."""

from __future__ import annotations

import logging
import math
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, urlencode

import requests

from config import Config
from services.preprocessing import clean_text, normalise_title

logger = logging.getLogger(__name__)

ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"

# Canonical display order used by source badges, counts and duplicate handling.
SOURCE_ORDER = (
    "arXiv",
    "Semantic Scholar",
    "OpenAlex",
    "Crossref",
    "DBLP",
    "Europe PMC",
    "DOAJ",
    "PubMed",
)
_SOURCE_PRIORITY = {name: index for index, name in enumerate(SOURCE_ORDER)}
_STRICT_TIMEOUT_SOURCES = frozenset(
    (
        "Semantic Scholar",
        "OpenAlex",
        "Crossref",
        "DBLP",
        "Europe PMC",
        "DOAJ",
        "PubMed",
    )
)
_ARXIV_ID = re.compile(r"^(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})$", re.IGNORECASE)
_OPENALEX_MAILTO = "paperlens@example.com"
_OPENALEX_AUTHOR_BATCH = 50

# Author lookups are cached per process as well as per request. A paper's lead
# author is stable across searches, so this avoids repeated OpenAlex calls.
_AUTHOR_HINDEX_CACHE: dict[str, int | None] = {}
_AUTHOR_ID_HINDEX_CACHE: dict[str, int | None] = {}
_AUTHOR_CACHE_LOCK = threading.Lock()

# OpenAlex allows roughly 10 anonymous requests per second, and new keys can
# burst-limit. Every request is spaced out instead of bursting through the
# limit, and a 429 is retried once after a short backoff.
_OPENALEX_RATE_LOCK = threading.Lock()
_OPENALEX_LAST_CALL = 0.0
_OPENALEX_MIN_INTERVAL = Config.OPENALEX_MIN_INTERVAL
_OPENALEX_BLOCK_LOCK = threading.Lock()
_OPENALEX_BLOCKED_UNTIL = 0.0


def _throttle_openalex() -> None:
    global _OPENALEX_LAST_CALL
    with _OPENALEX_RATE_LOCK:
        wait = _OPENALEX_MIN_INTERVAL - (time.monotonic() - _OPENALEX_LAST_CALL)
        if wait > 0:
            time.sleep(wait)
        _OPENALEX_LAST_CALL = time.monotonic()


def _openalex_blocked() -> bool:
    return time.monotonic() < _OPENALEX_BLOCKED_UNTIL


def _mark_openalex_failure(exc: Exception) -> None:
    """Pause optional OpenAlex author enrichment after a rate limit or outage.

    A /works budget warning is not treated as an author-endpoint failure: the
    /authors endpoint can still answer (and is cheaper), so blocking it would
    leave every paper showing ``N/A`` for no reason.
    """
    global _OPENALEX_BLOCKED_UNTIL
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status == 429:
        try:
            body = (getattr(response, "text", "") or "").lower()
        except Exception:  # noqa: BLE001 - diagnostics must stay safe
            body = ""
        cooldown = 900 if ("daily budget" in body or "insufficient budget" in body) else 120
    elif isinstance(exc, (requests.Timeout, requests.ConnectionError)):
        cooldown = 60
    else:
        return
    until = time.monotonic() + cooldown
    with _OPENALEX_BLOCK_LOCK:
        if until > _OPENALEX_BLOCKED_UNTIL:
            _OPENALEX_BLOCKED_UNTIL = until


def _source_timeout(source: str) -> float:
    if source == "Semantic Scholar":
        return Config.S2_TIMEOUT
    if source == "OpenAlex":
        return Config.OPENALEX_TIMEOUT
    if source == "Crossref":
        return Config.CROSSREF_TIMEOUT
    if source in {"DBLP", "Europe PMC", "DOAJ", "PubMed"}:
        return Config.SOURCE_TIMEOUT
    return Config.REQUEST_TIMEOUT


def _openalex_api_key() -> str:
    """Read the key at call time; an explicitly empty env value means no key."""
    value = os.getenv("OPENALEX_API_KEY")
    if value is None:
        value = Config.OPENALEX_API_KEY
    return (value or "").strip()


def _get(
    url: str,
    params: dict | None = None,
    headers: dict | None = None,
    safe: str = "",
    timeout: float | None = None,
) -> requests.Response:
    query = urlencode(params, safe=safe) if params else ""
    full_url = f"{url}?{query}" if query else url
    if "api.openalex.org" in url:
        _throttle_openalex()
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


def _openalex_request(
    url: str,
    params: dict,
    headers: dict,
    timeout: float,
) -> requests.Response:
    """One OpenAlex attempt, with a single 1.5s retry for HTTP 429.

    New OpenAlex keys (and keyless polite-pool traffic) can hit a per-second
    burst limit even when the daily budget is intact. A short backoff is enough
    to let the burst window pass, so a transient 429 is retried once before the
    failure is surfaced to the source-status bar.
    """
    try:
        return _get(url, params=params, headers=headers, timeout=timeout)
    except requests.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if status != 429:
            raise
        logger.warning(
            "OpenAlex rate limit (HTTP 429); retrying once after %.1fs",
            Config.OPENALEX_RETRY_BACKOFF,
        )
        time.sleep(Config.OPENALEX_RETRY_BACKOFF)
        return _get(url, params=params, headers=headers, timeout=timeout)


def _openalex_get(
    url: str,
    params: dict | None,
    timeout: float,
) -> requests.Response:
    """Call OpenAlex with the key on every request and a keyless fallback.

    The key is sent both as ``api_key`` and as a bearer header, matching the
    OpenAlex authentication docs. If a keyed request is rejected with 401/403,
    the identical request is retried once without the key so the provider never
    disappears silently because of a stale credential.
    """
    request_params = dict(params or {})
    request_params["mailto"] = _OPENALEX_MAILTO
    api_key = _openalex_api_key()
    headers = {"User-Agent": f"mailto:{_OPENALEX_MAILTO}"}
    if api_key:
        request_params["api_key"] = api_key
        headers["Authorization"] = f"Bearer {api_key}"

    try:
        return _openalex_request(url, request_params, headers, timeout)
    except requests.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if not api_key or status not in (401, 403):
            raise
        logger.warning(
            "OpenAlex rejected api_key (HTTP %s); retrying without a key via the polite pool",
            status,
        )
        fallback = dict(params or {})
        fallback["mailto"] = _OPENALEX_MAILTO
        return _openalex_request(
            url,
            fallback,
            {"User-Agent": f"mailto:{_OPENALEX_MAILTO}"},
            timeout,
        )


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def sanitize_h_index(value) -> int | None:
    """Accept only real non-negative h-index values; never expose sentinels."""
    number = _as_int(value)
    return number if number is not None and number >= 0 else None


def _as_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def _is_pdf_url(value: str | None) -> bool:
    if not value:
        return False
    path = str(value).split("?", 1)[0].split("#", 1)[0].lower()
    return path.endswith(".pdf") or "/pdf/" in path


def _access_fields(
    source: str,
    *,
    pdf_url: str | None = None,
    oa_url: str | None = None,
    is_oa: bool = False,
) -> tuple[bool, str | None]:
    """Return (is_free, best_open_url) using a conservative open-access rule."""
    pdf_url = str(pdf_url).strip() if pdf_url else None
    oa_url = str(oa_url).strip() if oa_url else None
    free = source == "arXiv" or bool(is_oa) or bool(oa_url) or _is_pdf_url(pdf_url)
    if free:
        return True, oa_url or pdf_url
    return False, None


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
                # arXiv's Atom feed does not expose citation counts; the lead
                # author's h-index is enriched through OpenAlex after retrieval.
                "lead_author_h_index": None,
                "is_free": True,
                "oa_url": pdf_url.replace("http://", "https://"),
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
                    "year",
                    "externalIds",
                    "url",
                    "openAccessPdf",
                    "isOpenAccess",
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
        lead_h_index = sanitize_h_index(authors_raw[0].get("hIndex")) if authors_raw else None
        is_oa = _as_bool(item.get("isOpenAccess"))
        pdf_url = (item.get("openAccessPdf") or {}).get("url")
        url = item.get("url") or (
            f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "https://www.semanticscholar.org/"
        )
        is_free, oa_url = _access_fields(
            "Semantic Scholar",
            pdf_url=pdf_url,
            is_oa=is_oa or bool(arxiv_id),
        )
        papers.append(
            {
                "external_id": f"s2:{paper_id}",
                "title": clean_text(item.get("title")),
                "authors": authors,
                "abstract": clean_text(item.get("abstract")),
                "year": year,
                "source": "Semantic Scholar",
                "url": oa_url if is_free and oa_url else url,
                "pdf_url": pdf_url,
                "doi": _normalise_doi(ids.get("DOI")),
                "arxiv_id": arxiv_id,
                "category": clean_text(item.get("venue")) or None,
                "citation_count": _as_int(item.get("citationCount")),
                "lead_author_h_index": lead_h_index,
                "is_free": is_free,
                "oa_url": oa_url,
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


def _normalise_author_name(name: str) -> str:
    """Collapse initials and punctuation into a stable searchable name."""
    text = clean_text(name)
    if not text:
        return ""
    text = re.sub(r"[^\w\s'-]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _author_cache_key(name: str) -> str:
    return _normalise_author_name(name).casefold()


def _author_search_terms(name: str) -> list[str]:
    """Search the full cleaned name first, then the surname for initial-only names.

    OpenAlex handles ``I. A. Usenko`` unevenly, but ``I A Usenko`` and the
    surname ``Usenko`` both resolve reliably. The surname fallback is limited to
    names whose given-name tokens are initials so ordinary full names do not
    drift to an unrelated author.
    """
    normalised = _normalise_author_name(name)
    if not normalised:
        return []
    terms = [normalised]
    parts = normalised.split()
    if len(parts) > 1 and all(len(part) <= 2 for part in parts[:-1]):
        terms.append(parts[-1])
    return terms


def _openalex_author_h_index(author_ids: list[str]) -> dict[str, int | None]:
    """Batch lookup for lead-author h-index values, cached across searches.

    All uncached author IDs are resolved in a single ``/authors`` request per
    search. Repeated authors then cost zero API calls because both hits and
    misses are cached per process for the lifetime of the worker.
    """
    cleaned: list[str] = []
    for author_id in author_ids:
        value = str(author_id or "").strip().rsplit("/", 1)[-1]
        if value and value not in cleaned:
            cleaned.append(value)
    if not cleaned:
        return {}

    with _AUTHOR_CACHE_LOCK:
        h_indexes = {
            author_id: _AUTHOR_ID_HINDEX_CACHE[author_id]
            for author_id in cleaned
            if author_id in _AUTHOR_ID_HINDEX_CACHE
        }
    missing = [
        author_id for author_id in cleaned if author_id not in _AUTHOR_ID_HINDEX_CACHE
    ][:_OPENALEX_AUTHOR_BATCH]
    if not missing or _openalex_blocked():
        return h_indexes

    response = _openalex_get(
        Config.OPENALEX_AUTHORS_API_URL,
        {
            # OpenAlex author ID filters use the entity prefix, not bare ids.
            "filter": f"openalex:{'|'.join(missing)}",
            "per-page": _OPENALEX_AUTHOR_BATCH,
            "select": "id,display_name,summary_stats",
        },
        Config.OPENALEX_AUTHOR_TIMEOUT,
    )
    payload = response.json()
    fetched: dict[str, int | None] = {}
    results = payload.get("results") or []
    for author in results:
        author_id = str(author.get("id") or "").rsplit("/", 1)[-1]
        if author_id:
            fetched[author_id] = sanitize_h_index(
                (author.get("summary_stats") or {}).get("h_index")
            )

    with _AUTHOR_CACHE_LOCK:
        if len(_AUTHOR_ID_HINDEX_CACHE) > 2000:
            _AUTHOR_ID_HINDEX_CACHE.clear()
        for author_id in missing:
            _AUTHOR_ID_HINDEX_CACHE[author_id] = fetched.get(author_id)
    for author_id in missing:
        h_indexes[author_id] = fetched.get(author_id)
    logger.info(
        "OpenAlex authors OK: HTTP %s, requested=%d cached=%d returned=%d",
        getattr(response, "status_code", "N/A"),
        len(missing),
        len(cleaned) - len(missing),
        len(results),
    )
    return h_indexes


def _openalex_author_search(name: str) -> int | None:
    """Resolve one author name to an OpenAlex h-index; cached per process."""
    key = _author_cache_key(name)
    if not key or _openalex_blocked():
        return None
    with _AUTHOR_CACHE_LOCK:
        if key in _AUTHOR_HINDEX_CACHE:
            return _AUTHOR_HINDEX_CACHE[key]

    h_index: int | None = None
    for term in _author_search_terms(name):
        if _openalex_blocked():
            return None
        response = _openalex_get(
            Config.OPENALEX_AUTHORS_API_URL,
            {
                "search": term,
                "per-page": 1,
                "select": "id,display_name,summary_stats",
            },
            Config.OPENALEX_AUTHOR_TIMEOUT,
        )
        payload = response.json()
        results = payload.get("results") or []
        if not results:
            continue
        h_index = sanitize_h_index(
            (results[0].get("summary_stats") or {}).get("h_index")
        )
        if h_index is not None:
            break

    # Cache misses as well as hits: a missing author profile is stable for the
    # life of the process, and this keeps repeated searches from fanning out
    # the same lookups again. A transient 429 raises before reaching this block
    # and is therefore never cached as a permanent miss.
    with _AUTHOR_CACHE_LOCK:
        if len(_AUTHOR_HINDEX_CACHE) > 1000:
            _AUTHOR_HINDEX_CACHE.clear()
        _AUTHOR_HINDEX_CACHE[key] = h_index
    return h_index


def _paper_openalex_author_id(paper: dict) -> str | None:
    direct = paper.get("openalex_author_id")
    if direct:
        return str(direct)
    if paper.get("source") != "OpenAlex":
        return None
    raw = paper.get("raw_json") or {}
    authorships = raw.get("authorships") if isinstance(raw, dict) else None
    if not authorships:
        return None
    author_id = str((authorships[0].get("author") or {}).get("id") or "")
    return author_id.rsplit("/", 1)[-1] or None


def _enrich_lead_author_h_indexes(papers: list[dict]) -> None:
    """Fill missing lead-author h-indexes from OpenAlex without blocking search.

    OpenAlex works expose the first author's ID, so all of those are resolved
    in one batched request. arXiv, Semantic Scholar, Crossref, DBLP, Europe
    PMC, DOAJ and PubMed records fall back to a cached author-name search.
    """
    if not papers:
        return

    # 1. Batch resolve OpenAlex author IDs for OpenAlex records.
    id_map: dict[str, str] = {}
    for paper in papers:
        if sanitize_h_index(paper.get("lead_author_h_index")) is not None:
            paper["lead_author_h_index"] = sanitize_h_index(paper["lead_author_h_index"])
            continue
        author_id = _paper_openalex_author_id(paper)
        if author_id:
            id_map[paper["external_id"]] = author_id

    if id_map:
        try:
            h_indexes = _openalex_author_h_index(sorted(set(id_map.values())))
        except Exception as exc:  # noqa: BLE001 - enrichment is optional
            _log_provider_failure("OpenAlex authors", exc)
            _mark_openalex_failure(exc)
            h_indexes = {}
        for paper in papers:
            author_id = id_map.get(paper["external_id"])
            if author_id and h_indexes.get(author_id) is not None:
                paper["lead_author_h_index"] = h_indexes[author_id]

    # 2. Resolve remaining records by first-author name, concurrently.
    names: dict[str, str] = {}
    for paper in papers:
        if sanitize_h_index(paper.get("lead_author_h_index")) is not None:
            continue
        authors = paper.get("authors") or []
        if not authors:
            continue
        name = _normalise_author_name(authors[0])
        if name:
            names.setdefault(_author_cache_key(name), name)

    wanted = {
        key: name
        for key, name in names.items()
        if key not in _AUTHOR_HINDEX_CACHE
    }
    resolved: dict[str, int | None] = {}
    if wanted:
        with ThreadPoolExecutor(max_workers=min(8, len(wanted))) as pool:
            future_map = {
                pool.submit(_openalex_author_search, name): key
                for key, name in wanted.items()
            }
            for future in as_completed(future_map):
                key = future_map[future]
                try:
                    resolved[key] = future.result()
                except Exception as exc:  # noqa: BLE001 - a missing h-index is not fatal
                    if not _openalex_blocked():
                        _log_provider_failure("OpenAlex authors", exc)
                    _mark_openalex_failure(exc)
                    resolved[key] = None

    for paper in papers:
        if sanitize_h_index(paper.get("lead_author_h_index")) is not None:
            continue
        authors = paper.get("authors") or []
        if not authors:
            continue
        key = _author_cache_key(authors[0])
        value = resolved.get(key)
        if value is None:
            value = _AUTHOR_HINDEX_CACHE.get(key)
        paper["lead_author_h_index"] = value

    # Clear any negative sentinel from legacy records.
    for paper in papers:
        paper["lead_author_h_index"] = sanitize_h_index(paper.get("lead_author_h_index"))


def fetch_openalex(query: str, limit: int | None = None) -> list[dict]:
    """Fetch OpenAlex works, preferring relevant research records over stubs."""
    limit = limit or Config.OPENALEX_MAX_RESULTS
    # Over-fetch the top relevant works so local citation/relevance ordering can
    # choose the best research records rather than blindly taking raw order.
    fetch_limit = min(max(limit * 2, 25), 50)
    response = _openalex_get(
        Config.OPENALEX_API_URL,
        {
            "search": query,
            "per-page": fetch_limit,
            "sort": "relevance_score:desc",
        },
        _source_timeout("OpenAlex"),
    )
    payload = response.json()
    works = payload.get("results") or []

    entries: list[dict] = []
    for index, work in enumerate(works):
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
        abstract = _openalex_abstract(work.get("abstract_inverted_index"))

        lead_author_id = None
        if authorships:
            lead_author_id = str(
                (authorships[0].get("author") or {}).get("id") or ""
            ).rsplit("/", 1)[-1] or None

        doi = _normalise_doi(work.get("doi"))
        primary = work.get("primary_location") or {}
        best_oa = work.get("best_oa_location") or {}
        open_access = work.get("open_access") or {}
        landing_page = primary.get("landing_page_url") or best_oa.get("landing_page_url")
        is_oa = _as_bool(open_access.get("is_oa")) or bool(
            best_oa.get("pdf_url") or best_oa.get("landing_page_url")
        )
        oa_url = (
            open_access.get("oa_url")
            or best_oa.get("pdf_url")
            or best_oa.get("landing_page_url")
            or primary.get("pdf_url")
        )
        pdf_url = primary.get("pdf_url") or best_oa.get("pdf_url")
        is_free, oa_url = _access_fields(
            "OpenAlex", pdf_url=pdf_url, oa_url=oa_url, is_oa=is_oa
        )
        publisher_url = (
            f"https://doi.org/{doi}"
            if doi
            else landing_page or str(work.get("id") or "https://openalex.org/")
        )
        url = oa_url if is_free and oa_url else publisher_url
        source = primary.get("source") or {}
        category = clean_text(
            (work.get("primary_topic") or {}).get("display_name")
            or source.get("display_name")
        )

        try:
            relevance = float(work.get("relevance_score"))
        except (TypeError, ValueError):
            relevance = (len(works) - index) / len(works) if works else 0.0

        entries.append(
            {
                "external_id": f"openalex:{work_id}",
                "title": title,
                "authors": authors,
                "abstract": abstract,
                "year": _as_int(work.get("publication_year")),
                "source": "OpenAlex",
                "url": url,
                "pdf_url": pdf_url,
                "doi": doi,
                "arxiv_id": None,
                "category": category or None,
                "citation_count": _as_int(work.get("cited_by_count")),
                "lead_author_h_index": None,
                "is_free": is_free,
                "oa_url": oa_url if is_free else None,
                "openalex_author_id": lead_author_id,
                "is_stub": not authors and not abstract,
                "_relevance": max(0.0, relevance),
                "raw_json": work,
            }
        )

    substantive = [entry for entry in entries if not entry["is_stub"]]
    stubs = [entry for entry in entries if entry["is_stub"]]
    # Only fall back to authorless/abstractless stubs when OpenAlex has nothing
    # substantive for the query. Otherwise they are filtered out entirely.
    ranked = substantive or stubs
    stubs_filtered = len(stubs) if substantive else 0

    max_relevance = max((entry["_relevance"] for entry in ranked), default=0.0) or 1.0
    max_citations = max(
        (entry.get("citation_count") or 0 for entry in ranked), default=0
    )
    citation_denominator = math.log1p(max_citations) if max_citations > 0 else 1.0
    for entry in ranked:
        relevance = entry.pop("_relevance")
        citations = entry.get("citation_count") or 0
        entry["_rank_score"] = (
            0.6 * (relevance / max_relevance)
            + 0.4 * (math.log1p(citations) / citation_denominator)
        )
    ranked.sort(
        key=lambda entry: (
            entry["_rank_score"],
            entry.get("citation_count") or 0,
        ),
        reverse=True,
    )
    for entry in ranked:
        entry.pop("_rank_score", None)
    papers = ranked[:limit]

    logger.info(
        "OpenAlex works OK: HTTP %s, query=%r, fetched=%d, substantive=%d, "
        "stubs_filtered=%d, returned=%d",
        getattr(response, "status_code", "N/A"),
        query[:80],
        len(works),
        len(substantive),
        stubs_filtered,
        len(papers),
    )
    return papers


def fetch_crossref(query: str, limit: int | None = None) -> list[dict]:
    limit = limit or Config.CROSSREF_MAX_RESULTS
    fetch_limit = min(max(limit * 2, 20), 50)
    response = _get(
        Config.CROSSREF_API_URL,
        params={
            "query.bibliographic": query,
            "rows": fetch_limit,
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

        is_free, oa_url = _access_fields("Crossref", pdf_url=pdf_url)

        raw_container = item.get("container-title")
        if isinstance(raw_container, list):
            raw_container = raw_container[0] if raw_container else ""
        category = clean_text(raw_container)
        abstract = clean_text(item.get("abstract"))

        papers.append(
            {
                "external_id": f"crossref:{doi.lower()}",
                "title": title,
                "authors": authors,
                "abstract": abstract,
                "year": year,
                "source": "Crossref",
                "url": f"https://doi.org/{doi}",
                "pdf_url": pdf_url,
                "doi": doi,
                "arxiv_id": None,
                "category": category or None,
                "citation_count": _as_int(item.get("is-referenced-by-count")),
                # Crossref does not publish author h-index values; OpenAlex
                # enrichment fills this in after retrieval.
                "lead_author_h_index": None,
                "is_free": is_free,
                "oa_url": oa_url,
                # Authorless, abstractless book/place stubs ("San Francisco")
                # should never outrank real research records.
                "is_stub": not authors and not abstract,
                "raw_json": item,
            }
        )

    substantive = [paper for paper in papers if not paper.get("is_stub")]
    stubs = [paper for paper in papers if paper.get("is_stub")]
    # Research records win whenever any exist; authorless/abstractless stubs
    # are used only when Crossref has nothing better at all. The ranking layer
    # also penalises any stub that survives from the other sources.
    selected = (substantive or stubs)[:limit]
    logger.info(
        "Crossref works OK: HTTP %s, fetched=%d, substantive=%d, stubs=%d, returned=%d",
        getattr(response, "status_code", "N/A"),
        len(items),
        len(substantive),
        len(stubs),
        len(selected),
    )
    return selected


def _first_value(value):
    """DBLP occasionally returns a scalar where the docs show a list."""
    if isinstance(value, list):
        return value[0] if value else None
    return value


def _dblp_authors(raw_authors) -> list[str]:
    if isinstance(raw_authors, dict):
        raw_authors = [raw_authors]
    if not isinstance(raw_authors, list):
        return []
    names = []
    for author in raw_authors:
        if isinstance(author, dict):
            name = clean_text(author.get("text") or author.get("name") or author.get("value"))
        else:
            name = clean_text(str(author))
        if name:
            names.append(name)
    return names


def fetch_dblp(query: str, limit: int | None = None) -> list[dict]:
    """Search DBLP's publication index (no API key required)."""
    limit = limit or Config.DBLP_MAX_RESULTS
    response = _get(
        Config.DBLP_API_URL,
        params={"q": query, "format": "json", "h": limit},
        timeout=_source_timeout("DBLP"),
    )
    # DBLP now protects its search API with an Anubis browser challenge on some
    # networks. Detect the HTML page so the source-status bar reports a clear
    # warning instead of a JSON decoding error.
    content_type = str(
        getattr(response, "headers", {}).get("Content-Type", "")
    ).lower()
    if content_type and "json" not in content_type:
        raise requests.RequestException(
            "DBLP returned a browser-verification page instead of JSON"
        )
    payload = response.json()
    hits = (((payload.get("result") or {}).get("hits") or {}).get("hit")) or []
    if isinstance(hits, dict):
        hits = [hits]

    papers = []
    for hit in hits:
        info = hit.get("info") or {}
        title = clean_text(info.get("title"))
        if not title:
            continue
        raw_authors = info.get("authors") or {}
        if isinstance(raw_authors, dict):
            raw_authors = raw_authors.get("author")
        authors = _dblp_authors(raw_authors)

        ee = _first_value(info.get("ee"))
        ee = str(ee).strip() if ee else ""
        doi = _normalise_doi(info.get("doi") or (ee if "doi.org/" in ee else None))
        key = clean_text(info.get("key"))
        if not key:
            key = ee or normalise_title(title)
        if not key:
            continue

        pdf_url = ee if _is_pdf_url(ee) else None
        is_free, oa_url = _access_fields("DBLP", pdf_url=pdf_url)
        venue = clean_text(info.get("venue"))
        papers.append(
            {
                "external_id": f"dblp:{key}",
                "title": title,
                "authors": authors,
                "abstract": "",
                "year": _as_int(info.get("year")),
                "source": "DBLP",
                "url": ee or f"https://dblp.org/rec/{key}",
                "pdf_url": pdf_url,
                "doi": doi,
                "arxiv_id": None,
                "category": venue or None,
                # DBLP does not expose citation counts; OpenAlex h-index
                # enrichment still runs on the lead author.
                "citation_count": None,
                "lead_author_h_index": None,
                "is_free": is_free,
                "oa_url": oa_url,
                "raw_json": info,
            }
        )
    logger.info(
        "DBLP works OK: HTTP %s, fetched=%d, returned=%d",
        getattr(response, "status_code", "N/A"),
        len(hits),
        len(papers[:limit]),
    )
    return papers[:limit]


def _europepmc_author_names(author_string: str) -> list[str]:
    names = []
    for part in re.split(r",\s*", clean_text(author_string)):
        name = part.strip().rstrip(".")
        if name:
            names.append(name)
    return names


def _europepmc_fulltext(item: dict) -> tuple[str | None, str | None]:
    """Return (pdf_url, open_access_url) from a core Europe PMC record."""
    entries = (item.get("fullTextUrlList") or {}).get("fullTextUrl") or []
    if isinstance(entries, dict):
        entries = [entries]
    pdf_url = None
    first_url = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        url = str(entry.get("url") or "").strip()
        if not url:
            continue
        first_url = first_url or url
        if str(entry.get("documentStyle") or "").lower() == "pdf" or _is_pdf_url(url):
            pdf_url = pdf_url or url
    return pdf_url, first_url


def fetch_europepmc(query: str, limit: int | None = None) -> list[dict]:
    """Search Europe PMC's life-sciences index (no API key required)."""
    limit = limit or Config.EUROPEPMC_MAX_RESULTS
    response = _get(
        Config.EUROPEPMC_API_URL,
        params={
            "query": query,
            "format": "json",
            "resultType": "core",
            "pageSize": limit,
        },
        timeout=_source_timeout("Europe PMC"),
    )
    payload = response.json()
    results = ((payload.get("resultList") or {}).get("result")) or []
    if isinstance(results, dict):
        results = [results]

    papers = []
    for item in results:
        title = clean_text(item.get("title"))
        identifier = clean_text(item.get("id"))
        if not title or not identifier:
            continue
        journal = clean_text(
            item.get("journalTitle")
            or ((item.get("journalInfo") or {}).get("journal") or {}).get("title")
        )
        doi = _normalise_doi(item.get("doi"))
        pdf_url, fulltext_url = _europepmc_fulltext(item)
        is_oa = str(item.get("isOpenAccess") or "").upper() == "Y" or bool(
            item.get("pmcid")
        )
        is_free, oa_url = _access_fields(
            "Europe PMC",
            pdf_url=pdf_url,
            oa_url=fulltext_url if (is_oa or pdf_url) else None,
            is_oa=is_oa or bool(pdf_url),
        )
        source_id = clean_text(item.get("source")) or "MED"
        papers.append(
            {
                "external_id": f"europepmc:{identifier}",
                "title": title,
                "authors": _europepmc_author_names(item.get("authorString") or ""),
                "abstract": clean_text(item.get("abstractText")),
                "year": _as_int(item.get("pubYear")),
                "source": "Europe PMC",
                "url": (
                    f"https://europepmc.org/article/{source_id}/{identifier}"
                    if identifier
                    else f"https://doi.org/{doi}"
                ),
                "pdf_url": pdf_url,
                "doi": doi,
                "arxiv_id": None,
                "category": journal or None,
                "citation_count": _as_int(item.get("citedByCount")),
                "lead_author_h_index": None,
                "is_free": is_free,
                "oa_url": oa_url,
                "raw_json": item,
            }
        )
    logger.info(
        "Europe PMC works OK: HTTP %s, fetched=%d, returned=%d",
        getattr(response, "status_code", "N/A"),
        len(results),
        len(papers[:limit]),
    )
    return papers[:limit]


def _doaj_doi(bibjson: dict) -> str | None:
    identifiers = bibjson.get("identifier") or []
    if isinstance(identifiers, dict):
        identifiers = [identifiers]
    for identifier in identifiers:
        if not isinstance(identifier, dict):
            continue
        if str(identifier.get("type") or "").lower() == "doi":
            doi = _normalise_doi(identifier.get("id") or identifier.get("value"))
            if doi:
                return doi
    return None


def fetch_doaj(query: str, limit: int | None = None) -> list[dict]:
    """Search the Directory of Open Access Journals (no API key required)."""
    limit = limit or Config.DOAJ_MAX_RESULTS
    # DOAJ takes the query as a path segment, not a query-string parameter.
    response = _get(
        f"{Config.DOAJ_API_URL}/{quote(query, safe='')}",
        params={"pageSize": limit},
        timeout=_source_timeout("DOAJ"),
    )
    payload = response.json()
    results = payload.get("results") or []
    if isinstance(results, dict):
        results = [results]

    papers = []
    for item in results:
        bibjson = item.get("bibjson") or {}
        title = clean_text(bibjson.get("title"))
        if not title:
            continue
        doi = _doaj_doi(bibjson)
        identifier = clean_text(item.get("id")) or doi or normalise_title(title)
        if not identifier:
            continue

        authors = []
        for author in bibjson.get("author") or []:
            if isinstance(author, dict):
                name = clean_text(author.get("name"))
                if name:
                    authors.append(name)

        links = bibjson.get("link") or []
        if isinstance(links, dict):
            links = [links]
        fulltext_url = None
        pdf_url = None
        for link in links:
            if not isinstance(link, dict):
                continue
            url = str(link.get("url") or "").strip()
            if not url:
                continue
            if str(link.get("type") or "").lower() == "fulltext":
                fulltext_url = fulltext_url or url
            if _is_pdf_url(url):
                pdf_url = pdf_url or url

        # Everything indexed by DOAJ is open access by definition.
        oa_url = fulltext_url or pdf_url
        papers.append(
            {
                "external_id": f"doaj:{identifier}",
                "title": title,
                "authors": authors,
                "abstract": clean_text(bibjson.get("abstract")),
                "year": _as_int(bibjson.get("year")),
                "source": "DOAJ",
                "url": oa_url or (f"https://doi.org/{doi}" if doi else f"https://doaj.org/article/{identifier}"),
                "pdf_url": pdf_url or (fulltext_url if _is_pdf_url(fulltext_url) else None),
                "doi": doi,
                "arxiv_id": None,
                "category": clean_text((bibjson.get("journal") or {}).get("title")) or None,
                "citation_count": None,
                "lead_author_h_index": None,
                "is_free": True,
                "oa_url": oa_url,
                "raw_json": item,
            }
        )
    logger.info(
        "DOAJ works OK: HTTP %s, fetched=%d, returned=%d",
        getattr(response, "status_code", "N/A"),
        len(results),
        len(papers[:limit]),
    )
    return papers[:limit]


def _pubmed_doi(item: dict) -> str | None:
    article_ids = item.get("articleids") or []
    if isinstance(article_ids, dict):
        article_ids = [article_ids]
    for article_id in article_ids:
        if not isinstance(article_id, dict):
            continue
        if str(article_id.get("idtype") or "").lower() == "doi":
            doi = _normalise_doi(article_id.get("value") or article_id.get("id"))
            if doi:
                return doi
    return _normalise_doi(item.get("elocationid"))


def fetch_pubmed(query: str, limit: int | None = None) -> list[dict]:
    """Search PubMed through NCBI E-utilities (no API key required)."""
    limit = limit or Config.PUBMED_MAX_RESULTS
    common = {"db": "pubmed", "retmode": "json", "tool": "paperlens"}
    search_response = _get(
        Config.PUBMED_ESEARCH_API_URL,
        params={"term": query, "retmax": limit, **common},
        timeout=_source_timeout("PubMed"),
    )
    search_payload = search_response.json()
    ids = ((search_payload.get("esearchresult") or {}).get("idlist")) or []
    if not ids:
        logger.info("PubMed works OK: HTTP %s, fetched=0, returned=0", getattr(search_response, "status_code", "N/A"))
        return []

    summary_response = _get(
        Config.PUBMED_ESUMMARY_API_URL,
        params={"id": ",".join(str(uid) for uid in ids), **common},
        timeout=_source_timeout("PubMed"),
    )
    summary_payload = summary_response.json()
    result = summary_payload.get("result") or {}
    uid_order = result.get("uids") or ids

    papers = []
    for uid in uid_order:
        uid = str(uid)
        item = result.get(uid) or {}
        title = clean_text(item.get("title"))
        if not title:
            continue
        authors = []
        for author in item.get("authors") or []:
            if isinstance(author, dict):
                name = clean_text(author.get("name"))
                if name:
                    authors.append(name)
        pubdate = str(item.get("pubdate") or "")
        year_match = re.match(r"(\d{4})", pubdate)
        year = int(year_match.group(1)) if year_match else None
        doi = _pubmed_doi(item)
        is_free, oa_url = _access_fields("PubMed")
        papers.append(
            {
                "external_id": f"pubmed:{uid}",
                "title": title,
                "authors": authors,
                # esummary does not include abstracts; metadata validation
                # still checks title, authors, year and the PubMed URL.
                "abstract": "",
                "year": year,
                "source": "PubMed",
                "url": f"https://pubmed.ncbi.nlm.nih.gov/{uid}/",
                "pdf_url": None,
                "doi": doi,
                "arxiv_id": None,
                "category": clean_text(item.get("source")) or None,
                "citation_count": None,
                "lead_author_h_index": None,
                "is_free": is_free,
                "oa_url": oa_url,
                "raw_json": item,
            }
        )
    logger.info(
        "PubMed works OK: HTTP %s, fetched=%d, returned=%d",
        getattr(summary_response, "status_code", "N/A"),
        len(ids),
        len(papers[:limit]),
    )
    return papers[:limit]


def _paper_source_badges(paper: dict) -> list[str]:
    badges = paper.get("source_badges")
    if not isinstance(badges, list) or not badges:
        badges = [paper.get("source") or "Unknown"]
    ordered: list[str] = []
    for badge in badges:
        if badge and badge not in ordered:
            ordered.append(str(badge))
    return ordered


def _metadata_richness(paper: dict) -> int:
    """Rough completeness score used to pick the best duplicate record."""
    score = 0
    abstract = str(paper.get("abstract") or "")
    if abstract:
        score += 4 + min(len(abstract) // 400, 3)
    score += min(len(paper.get("authors") or []), 6)
    if paper.get("doi"):
        score += 2
    if paper.get("arxiv_id"):
        score += 1
    if paper.get("year"):
        score += 1
    if paper.get("citation_count") is not None:
        score += 2
    if paper.get("pdf_url"):
        score += 2
    if paper.get("oa_url"):
        score += 1
    if paper.get("category"):
        score += 1
    if not paper.get("is_stub"):
        score += 2
    return score


def _merge_duplicate(existing: dict, incoming: dict) -> dict:
    """Keep the richer record, fill its gaps and merge source badges."""
    base, extra = (
        (incoming, existing)
        if _metadata_richness(incoming) > _metadata_richness(existing)
        else (existing, incoming)
    )
    merged = dict(base)
    for field in (
        "abstract",
        "doi",
        "arxiv_id",
        "category",
        "pdf_url",
        "oa_url",
        "url",
        "year",
        "openalex_author_id",
    ):
        if not merged.get(field) and extra.get(field):
            merged[field] = extra[field]
    if len(extra.get("authors") or []) > len(merged.get("authors") or []):
        merged["authors"] = list(extra["authors"])
    # A clearly longer abstract is more useful even when the base record won
    # the completeness comparison on other fields.
    if len(str(extra.get("abstract") or "")) > len(str(merged.get("abstract") or "")):
        merged["abstract"] = extra["abstract"]
    for field in ("citation_count", "lead_author_h_index"):
        left = merged.get(field)
        right = extra.get(field)
        if right is not None and (left is None or right > left):
            merged[field] = right
    merged["is_free"] = bool(base.get("is_free") or extra.get("is_free"))
    merged["is_stub"] = bool(base.get("is_stub") and extra.get("is_stub"))
    badges = set(_paper_source_badges(base)) | set(_paper_source_badges(extra))
    merged["source_badges"] = [
        name for name in SOURCE_ORDER if name in badges
    ] + sorted(badges - set(SOURCE_ORDER))
    return merged


def deduplicate(papers: list[dict]) -> list[dict]:
    """Collapse duplicates by DOI or normalised title, merging source badges.

    Records arrive ordered by source priority. When two platforms describe the
    same paper, the richer metadata record becomes the base, missing fields are
    filled from the other record, and both source names are retained so the UI
    can show every index that matched.
    """
    ordered = sorted(
        papers, key=lambda paper: _SOURCE_PRIORITY.get(paper.get("source"), len(SOURCE_ORDER))
    )
    unique: list[dict] = []
    by_id: dict[str, int] = {}
    by_title: dict[str, int] = {}
    by_doi: dict[str, int] = {}

    for paper in ordered:
        paper["source_badges"] = _paper_source_badges(paper)
        key = paper["external_id"]
        title_key = normalise_title(paper["title"])
        doi_key = (paper.get("doi") or "").strip().lower()

        index = by_id.get(key)
        if index is None and title_key:
            index = by_title.get(title_key)
        if index is None and doi_key:
            index = by_doi.get(doi_key)

        if index is None:
            index = len(unique)
            unique.append(paper)
        else:
            unique[index] = _merge_duplicate(unique[index], paper)

        merged = unique[index]
        by_id[merged["external_id"]] = index
        by_id[key] = index
        merged_title = normalise_title(merged["title"])
        if merged_title:
            by_title[merged_title] = index
        if title_key:
            by_title[title_key] = index
        merged_doi = (merged.get("doi") or "").strip().lower()
        if merged_doi:
            by_doi[merged_doi] = index
        if doi_key:
            by_doi[doi_key] = index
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
    use_dblp: bool = True,
    use_europepmc: bool = True,
    use_doaj: bool = True,
    use_pubmed: bool = True,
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
    if use_dblp:
        jobs.append(("DBLP", lambda: fetch_dblp(query)))
    if use_europepmc:
        jobs.append(("Europe PMC", lambda: fetch_europepmc(query)))
    if use_doaj:
        jobs.append(("DOAJ", lambda: fetch_doaj(query)))
    if use_pubmed:
        jobs.append(("PubMed", lambda: fetch_pubmed(query)))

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
    unique = deduplicate(papers)
    try:
        _enrich_lead_author_h_indexes(unique)
    except Exception:  # noqa: BLE001 - h-index enrichment must never break search
        logger.exception("Lead-author h-index enrichment failed")
    return unique, warnings
