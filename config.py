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
    S2_API_KEY = os.getenv("S2_API_KEY", "")
    OPENALEX_API_URL = "https://api.openalex.org/works"
    OPENALEX_AUTHORS_API_URL = "https://api.openalex.org/authors"
    OPENALEX_API_KEY = os.getenv("OPENALEX_API_KEY", "")
    CROSSREF_API_URL = "https://api.crossref.org/works"
    CONTACT_EMAIL = os.getenv("CONTACT_EMAIL", "student@example.edu")
    REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "20"))
    # Semantic Scholar, OpenAlex and Crossref allow 20 seconds for cold-start network delays.
    SOURCE_TIMEOUT = int(os.getenv("SOURCE_TIMEOUT", "20"))
    ARXIV_MAX_RESULTS = int(os.getenv("ARXIV_MAX_RESULTS", "20"))
    S2_MAX_RESULTS = int(os.getenv("S2_MAX_RESULTS", "10"))
    OPENALEX_MAX_RESULTS = int(os.getenv("OPENALEX_MAX_RESULTS", "10"))
    CROSSREF_MAX_RESULTS = int(os.getenv("CROSSREF_MAX_RESULTS", "10"))

    # Ranking weights: saved papers tune the ranking but never dominate the query.
    QUERY_WEIGHT = float(os.getenv("QUERY_WEIGHT", "0.8"))
    PROFILE_WEIGHT = float(os.getenv("PROFILE_WEIGHT", "0.2"))
    SKIP_PENALTY = float(os.getenv("SKIP_PENALTY", "0.35"))
    RESULT_LIMIT = int(os.getenv("RESULT_LIMIT", "20"))
