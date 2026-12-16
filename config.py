"""Central configuration. Every value can be overridden with an environment variable."""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


class Config:
    # Flask
    SECRET_KEY = os.getenv("SECRET_KEY", "academic-mini-project-dev-secret-change-me")
    DATABASE = os.getenv("DATABASE_PATH", str(BASE_DIR / "instance" / "papers.db"))
    JSON_SORT_KEYS = False

    # Embeddings: "auto" tries FastEmbed and falls back to a deterministic
    # TF-IDF hashing vectorizer if fastembed/onnxruntime is unavailable.
    EMBEDDING_BACKEND = os.getenv("EMBEDDING_BACKEND", "auto").lower()
    EMBEDDING_MODEL = os.getenv(
        "EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
    )
    # FastEmbed downloads the ONNX model here. One inference thread keeps the
    # memory footprint predictable on small instances.
    FASTEMBED_CACHE_DIR = os.getenv("FASTEMBED_CACHE_DIR", "")
    FASTEMBED_THREADS = int(os.getenv("FASTEMBED_THREADS", "1"))
    HASHING_DIMENSIONS = int(os.getenv("HASHING_DIMENSIONS", "4096"))
    MAX_EMBED_CHARS = int(os.getenv("MAX_EMBED_CHARS", "1400"))

    # Live retrieval
    ARXIV_API_URL = "https://export.arxiv.org/api/query"
    S2_API_URL = "https://api.semanticscholar.org/graph/v1/paper/search"
    # Accept both spellings; the explicit SEMANTIC_SCHOLAR_* name is preferred.
    S2_API_KEY = os.getenv("SEMANTIC_SCHOLAR_API_KEY") or os.getenv("S2_API_KEY", "")
    SEMANTIC_SCHOLAR_API_KEY = S2_API_KEY
    OPENALEX_API_URL = "https://api.openalex.org/works"
    OPENALEX_AUTHORS_API_URL = "https://api.openalex.org/authors"
    OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "").strip()
    # OpenAlex allows only a small burst on new/keyless accounts. Every request
    # is spaced out and a 429 is retried once after this backoff.
    OPENALEX_MIN_INTERVAL = float(os.getenv("OPENALEX_MIN_INTERVAL", "0.35"))
    OPENALEX_RETRY_BACKOFF = float(os.getenv("OPENALEX_RETRY_BACKOFF", "1.5"))
    CROSSREF_API_URL = "https://api.crossref.org/works"
    # Zero-API-key scholarly indexes.
    DBLP_API_URL = "https://dblp.org/search/publ/api"
    EUROPEPMC_API_URL = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
    DOAJ_API_URL = "https://doaj.org/api/search/articles"
    PUBMED_ESEARCH_API_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    PUBMED_ESUMMARY_API_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
    CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "student@example.edu")
    REQUEST_TIMEOUT = float(os.getenv("REQUEST_TIMEOUT", "20"))
    # Semantic Scholar is deliberately capped so an anonymous 429 cannot hold
    # up the other providers. OpenAlex/Crossref keep a wider cold-start window.
    S2_TIMEOUT = float(os.getenv("SEMANTIC_SCHOLAR_TIMEOUT", "3.5"))
    SOURCE_TIMEOUT = float(os.getenv("SOURCE_TIMEOUT", "12"))
    OPENALEX_TIMEOUT = float(os.getenv("OPENALEX_TIMEOUT", str(SOURCE_TIMEOUT)))
    CROSSREF_TIMEOUT = float(os.getenv("CROSSREF_TIMEOUT", str(SOURCE_TIMEOUT)))
    OPENALEX_AUTHOR_TIMEOUT = float(os.getenv("OPENALEX_AUTHOR_TIMEOUT", "3.5"))
    ARXIV_MAX_RESULTS = int(os.getenv("ARXIV_MAX_RESULTS", "20"))
    S2_MAX_RESULTS = int(os.getenv("S2_MAX_RESULTS", "10"))
    OPENALEX_MAX_RESULTS = int(os.getenv("OPENALEX_MAX_RESULTS", "10"))
    CROSSREF_MAX_RESULTS = int(os.getenv("CROSSREF_MAX_RESULTS", "10"))
    DBLP_MAX_RESULTS = int(os.getenv("DBLP_MAX_RESULTS", "15"))
    EUROPEPMC_MAX_RESULTS = int(os.getenv("EUROPEPMC_MAX_RESULTS", "15"))
    DOAJ_MAX_RESULTS = int(os.getenv("DOAJ_MAX_RESULTS", "15"))
    PUBMED_MAX_RESULTS = int(os.getenv("PUBMED_MAX_RESULTS", "12"))

    # Citation-weighted ranking. The lead-author h-index is a small boost inside
    # the citation component so relevance still anchors the results.
    CITATION_WEIGHT = float(os.getenv("CITATION_WEIGHT", "0.55"))
    SEMANTIC_WEIGHT = float(os.getenv("SEMANTIC_WEIGHT", "0.45"))
    H_INDEX_BOOST_WEIGHT = float(os.getenv("H_INDEX_BOOST_WEIGHT", "0.15"))
    # Authorless, abstractless book/place stubs should sit below real records.
    STUB_PENALTY = float(os.getenv("STUB_PENALTY", "0.35"))
    # Kept for the saved-paper profile shown in library recommendations.
    QUERY_WEIGHT = float(os.getenv("QUERY_WEIGHT", "0.8"))
    PROFILE_WEIGHT = float(os.getenv("PROFILE_WEIGHT", "0.2"))
    SKIP_PENALTY = float(os.getenv("SKIP_PENALTY", "0.35"))
    RESULT_LIMIT = int(os.getenv("RESULT_LIMIT", "20"))
