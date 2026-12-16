---
title: PaperLens
emoji: 📚
colorFrom: indigo
colorTo: gray
sdk: docker
app_port: 7860
pinned: false
---

# PaperLens: AI-Based Paper Recommendation and Validation System

A full-stack academic research tool with live multi-source retrieval (arXiv, Semantic Scholar, OpenAlex, Crossref, DBLP, Europe PMC, DOAJ and PubMed), FastEmbed semantic ranking, citation-weighted result ordering, lead-author h-index resolution, free-vs-paid access classification, a UMAP topic map, NetworkX citation influence, metadata validation, a tiered reading path, feedback-driven personalisation and a saved reading library.

## Folder structure

```
ai-paper-recommender/
├── app.py                     # Flask app, routes, auth, search and feedback APIs
├── config.py                  # Environment-driven configuration
├── database.py                # SQLite connection and query helpers
├── schema.sql                 # Users / Papers / Feedback / Searches schema
├── requirements.txt           # Linux deployment dependencies
├── Dockerfile                 # Container image for Render / Hugging Face (port 7860)
├── .dockerignore
├── run.bat                    # Windows one-click setup and start
├── .env.example               # Copy to .env to override defaults
├── services/
│   ├── preprocessing.py       # Text cleaning and title normalisation
│   ├── embedding.py           # FastEmbed (all-MiniLM-L6-v2) + TF-IDF fallback
│   ├── retrieval.py           # arXiv, Semantic Scholar, OpenAlex, Crossref, DBLP, Europe PMC, DOAJ and PubMed
│   ├── validation.py          # Metadata checks and recommendation reasons
│   ├── ranking.py             # Citation-weighted semantic ranking
│   └── insights.py            # UMAP/K-Means topics, PageRank influence, reading path
├── templates/
│   └── index.html             # Editorial single-page UI
├── static/
│   ├── css/styles.css         # Custom academic theme, no CSS framework
│   └── js/app.js
└── instance/                  # Created automatically: papers.db
```

## Quick start

```bash
cd ai-paper-recommender
python -m venv venv
# Windows: venv\Scripts\activate
# macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
python app.py
```

Open **http://127.0.0.1:7860**. Guest mode is created automatically, so no signup is needed.

On Windows, `run.bat` performs the virtual environment setup and starts the server. The app reads `PORT` from the environment and defaults to `7860`.

> **Embedding engine:** the first run downloads the ONNX build of `all-MiniLM-L6-v2` (about 90 MB) through FastEmbed. It runs on `onnxruntime`, so there is no PyTorch install. If `fastembed` cannot load, the app automatically uses a deterministic scikit-learn `HashingVectorizer`, so every feature still works. The active engine appears in the header. Force an engine with `EMBEDDING_BACKEND=fastembed` or `EMBEDDING_BACKEND=tfidf` in `.env`.

Optional: copy `.env.example` to `.env` and set `SEMANTIC_SCHOLAR_API_KEY` (or the older `S2_API_KEY`) for more reliable Semantic Scholar search. Without a key, Semantic Scholar can be rate-limited; the request is capped at 3.5 seconds and a 429, timeout or connection failure skips only that source. `config.py` and `app.py` load `.env` at startup with `python-dotenv`, so a local `OPENALEX_API_KEY` behaves exactly like a Render environment variable. The key is sent on every `/works` and `/authors` call both as `api_key` and as an `Authorization: Bearer` header; if it is rejected with HTTP 401/403, the same request is retried without the key using the polite-pool address `paperlens@example.com`. OpenAlex requests are spaced 0.35 seconds apart and a 429 is retried once after a 1.5-second backoff. Semantic Scholar uses a 3.5-second timeout; OpenAlex, Crossref, DBLP, Europe PMC, DOAJ and PubMed use 12 seconds by default, and OpenAlex author lookups use a fast 3.5-second timeout (`SEMANTIC_SCHOLAR_TIMEOUT`, `OPENALEX_TIMEOUT`, `CROSSREF_TIMEOUT`, `SOURCE_TIMEOUT`, `OPENALEX_AUTHOR_TIMEOUT`).

## Interface

The frontend is a custom editorial theme rather than a component framework:

- Cool academic background (`#F8FAFC`), white table surfaces, 1px `#E2E8F0` rules and `#F1F5F9` table headers.
- Ink headings (`#0F172A`) and one navy accent (`#1E3A8A`). No gradients or glowing shadows.
- Newsreader serif for paper titles, Inter for controls.
- Compact workspace bar for search, mode toggle, filters and research profile.
- Each search result is a self-contained HTML table, separated by 22px, with a two-column key/value layout instead of a stacked card.
- Every table shows linked paper titles, authors, one or more source badges (a duplicate found in several APIs keeps every badge), source and access badges, a prominent lead-author h-index beside the citations, year and venue, citation count, graph influence, semantic relevance, verification badge, abstract preview and Open Paper / Free PDF / Google Scholar / Save / Skip actions.
- Results are grouped by access: **All Papers**, **Free / Open Access** and **Paid / Paywalled** tabs show live counts. An optional **Split Free / Paid** view renders the two groups side by side (stacked on mobile).
- A sort control defaults to **Top Cited & Relevant** and can switch to **Highest Citations Only** or **Semantic Relevance**.
- The source checkboxes show a live match count after every search (`arXiv · 20`, `OpenAlex · 10`, `DBLP · 7`, …), and the summary bar reports the same per-platform counts plus free/paid totals.
- When a source fails, a compact source-status bar shows `Rate-limited / Skipped`, `Timed out / Skipped` or `Connection failed / Skipped` and names the sources that still returned results. All eight sources appear in the bar; unchecked sources show `Off`.
- Every result card and table includes a one-click **Google Scholar ↗** link that searches `scholar.google.com` for the exact paper title.
- A Plotly topic map places papers by UMAP (or PCA for small result sets), colours K-Means clusters and shows paper titles, citations, h-index and access on hover. Cluster badges also appear on every result.
- Foundational-hub chips summarize the top PageRank papers, and each paper shows its normalized influence score (`0–100`).
- The **Reading Path** tab builds a three-stage sequence: Foundations & Surveys, Core Methods & Frameworks, and Recent & State-of-the-Art, with a one-line reason for every placement.
- Tables stack their key/value rows on narrow screens; all element IDs, event listeners, tabs and Flask API routes are preserved.

## Sources, citations and h-index

- **arXiv** is always queried. **Semantic Scholar**, **OpenAlex**, **Crossref**, **DBLP**, **Europe PMC**, **DOAJ** and **PubMed** are enabled by default and can be toggled off in the search bar.
- Duplicate papers are collapsed by normalised DOI or lowercase title. The record with the richest metadata becomes the base, missing fields are filled from the other record, and every matching source badge is kept (for example `OpenAlex` + `Crossref` on one result).
- The four zero-key indexes add complementary coverage:
  - **DBLP** searches `dblp.org/search/publ/api` and extracts title, authors (single object or list), venue, year, DOI and the `ee` link.
  - **Europe PMC** searches its REST API with `resultType=core` and extracts title, `authorString`, abstract, year, journal, `citedByCount`, DOI, `isOpenAccess` and the `fullTextUrlList` PDF link.
  - **DOAJ** searches the Directory of Open Access Journals and extracts `bibjson` title, authors, abstract, year, journal, DOI and the `fulltext` link. Every DOAJ record is marked Free / Open Access.
  - **PubMed** uses NCBI E-utilities `esearch` + `esummary` to extract title, authors, publication year, journal and the canonical `https://pubmed.ncbi.nlm.nih.gov/{uid}/` link.
- Citation counts come from the record's own platform: Semantic Scholar `citationCount`, OpenAlex `cited_by_count`, Crossref `is-referenced-by-count` and Europe PMC `citedByCount`. DBLP, DOAJ, PubMed and the arXiv Atom feed do not publish citation counts, so those records show `N/A` citations but still receive an h-index through OpenAlex enrichment.
- Crossref retrieval is limited to scholarly work types (articles, proceedings, preprints, chapters, books, reports and dissertations) so figures and supplemental components do not flood the results. It over-fetches, then puts records with authors or abstracts first; authorless, abstractless book/place stubs such as “San Francisco” are excluded when real records exist and receive a score penalty otherwise.
- Lead-author h-index is resolved through OpenAlex for every source. OpenAlex records use `authorships[0].author.id` and all uncached IDs are resolved in one batched `GET /authors?filter=openalex:A…|A…&per-page=50&select=id,display_name,summary_stats` request per search. arXiv, Semantic Scholar, Crossref, DBLP, Europe PMC, DOAJ and PubMed records fall back to `GET /authors?search=<first author>&per-page=1&select=id,display_name,summary_stats`; initials are normalized (`I. A. Usenko` → `I A Usenko`) and surname-only search is used as a fallback for initial-only names. Hits and misses are cached per process by both author ID and normalized name, so repeated authors cost zero extra API calls. A valid `0` is preserved and rendered as `0`, and `N/A` appears only when authors are unavailable or OpenAlex has no matching author.
- Access is classified conservatively. A paper is **Free / Open Access** when it is an arXiv or DOAJ record, OpenAlex reports `open_access.is_oa`, Europe PMC reports open access or a full-text PDF, a valid open-access URL is present, or the full-text URL is a direct PDF. Otherwise it is **Paid / Paywalled**. Paid papers are never removed; the access tabs only filter the displayed results.
- A failing source never breaks the search. Failures are returned in `meta.warnings` as structured objects such as `{"source": "Semantic Scholar", "code": 429, "kind": "rate_limit", "message": "Rate limit exceeded (HTTP 429)"}` and shown in the compact source-status bar, which also reports each source's result count and any HTTP error code. All eight sources are listed; unselected ones show `Off`. Semantic Scholar uses `x-api-key` when a key is configured and is capped at 3.5 seconds with no retries.
- Retrieval, UMAP clustering, K-Means, NetworkX PageRank and reading-path generation all run inside defensive `try/except` blocks. A sparse result set or a failed analytics step falls back to PCA, citation influence or an empty optional panel rather than returning HTTP 500/502.

## How the workflow maps to the code

| Step | Implementation |
|------|----------------|
| 1. Auth and profile | `users` table, Flask sessions, guest login, register/login with Werkzeug password hashes, saved `research_topic` |
| 2. Live retrieval | `services/retrieval.py` fetches up to 20 arXiv papers plus up to 10 each from Semantic Scholar, OpenAlex and Crossref, and up to 15 each from DBLP, Europe PMC and DOAJ plus 12 from PubMed. Sources run concurrently; duplicates are merged by DOI/title with source badges retained |
| 3. Preprocessing and embeddings | `services/preprocessing.py` cleans text; `services/embedding.py` encodes title and abstract with FastEmbed ONNX vectors, L2-normalised for cosine ranking |
| 4. Citation-weighted ranking | `services/ranking.py` normalizes semantic similarity and log-scaled citations, adds a small normalized h-index boost, then computes `0.55 × citation_score + 0.45 × semantic_score` |
| 5. Topic map and influence | `services/insights.py` reuses cached embeddings, projects them with UMAP (PCA for fewer than four papers), clusters with K-Means, labels clusters from TF-IDF terms, and runs NetworkX PageRank over OpenAlex `referenced_works` plus high-overlap reference links |
| 6. Reading path | `services/insights.py` assigns papers to Foundations & Surveys, Core Methods & Frameworks, and Recent & State-of-the-Art, with a one-line reason per paper |
| 7. Metadata validation | `services/validation.py` checks arXiv ID/DOI, author list, year, abstract and source URL. Result tables show a Verified Metadata badge with a per-check breakdown |
| 8. Feedback loop | `feedback` table stores save/skip plus tags and notes. Saved papers and the research topic form a taste vector: `0.8 × query similarity + 0.2 × profile similarity`. Skipped papers are hidden, or penalised when included |
| 9. Saved library | Saved Library tab with tag chips, text filter, editable tags/notes and removal. History tab lists searches and feedback |

## Database schema

- **users**: `id`, `username`, `password_hash` (NULL for guests), `is_guest`, `research_topic`, `created_at`
- **papers**: `id`, `external_id` (unique), `title`, `authors` (JSON), `abstract`, `year`, `source`, `url`, `pdf_url`, `doi`, `arxiv_id`, `category`, `citation_count`, `lead_author_h_index`, `is_free`, `oa_url`, `embedding` (cached float32 vector), `embedding_model`, `cached_at`, `raw_json`
- **feedback**: `id`, `user_id` to users, `paper_id` to papers, `action` (`save`/`skip`), `score`, `tags`, `notes`, timestamps; unique per `(user_id, paper_id)`
- **searches**: `id`, `user_id`, `query`, `mode`, `result_count`, `created_at`

Full DDL is in `schema.sql` and is applied automatically on startup.

## REST API

| Method | Endpoint | Purpose |
|--------|----------|---------|
| GET | `/api/status` | Active embedding engine, model and dimensions |
| POST | `/api/auth/guest`, `/register`, `/login`, `/logout` | Authentication |
| GET | `/api/auth/me` | Current user |
| POST | `/api/profile` | Save research topic |
| POST | `/api/search` | `{query, mode, use_semantic_scholar, use_openalex, use_crossref, use_dblp, use_europepmc, use_doaj, use_pubmed, include_skipped}` returns ranked and validated results plus per-source counts, all eight source statuses, structured `meta.warnings`, `meta.access_counts`, `meta.topic_map`, `meta.hubs`, `meta.graph` and `meta.reading_path` |
| POST | `/api/feedback` | `{paper_id, action, score}` or `{paper:{...}, action}` |
| PATCH/DELETE | `/api/feedback/<paper_id>` | Edit tags/notes or remove feedback |
| GET | `/api/library` | Saved papers and tag counts |
| GET | `/api/history` | Recent searches and feedback |
| GET | `/api/health` | Health check |

## Deploy on Render (512 MB free tier)

The app is sized for Render's free web service. FastEmbed runs MiniLM through `onnxruntime`, so the deployment has no PyTorch download and stays within 512 MB of RAM.

- `app.py` binds to `0.0.0.0` and reads `PORT`.
- `requirements.txt` includes `gunicorn` and excludes `torch` / `sentence-transformers`.
- `FASTEMBED_THREADS=1` keeps inference memory predictable; run exactly one Gunicorn worker.

### 1. Push to GitHub

Create an empty repository on GitHub first (do not add a README), then run:

```bash
cd "C:\Users\Vikas\OneDrive\Documents\Default Project\ai-paper-recommender"
git remote add origin https://github.com/<your-github-username>/paperlens.git
git branch -M main
git push -u origin main
```

### 2. Create the web service

1. Open https://dashboard.render.com and choose **New > Web Service**.
2. Connect the GitHub repository.
3. Set **Root Directory** to `ai-paper-recommender` if the repo contains the parent folder; leave it blank if you pushed only the app.
4. Set **Runtime** to **Python 3**. Add a `PYTHON_VERSION` environment variable with the latest 3.12 release listed in Render's docs (`3.12.x` has current FastEmbed and onnxruntime wheels).
5. Use this **Build Command**:

```bash
pip install -r requirements.txt && python -c "from fastembed import TextEmbedding; TextEmbedding(model_name='sentence-transformers/all-MiniLM-L6-v2', cache_dir='.fastembed_cache', threads=1)"
```

This installs the dependencies and pre-downloads the ONNX model into `.fastembed_cache`, so the first request does not wait for the download. Keep `FASTEMBED_CACHE_DIR=.fastembed_cache` in the environment so runtime uses the same copy.

6. Use this **Start Command**:

```bash
gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 300 --access-logfile - app:app
```

7. Choose the **Free** instance type and deploy.

### 3. Configure environment variables

In **Environment**, add:

```text
SECRET_KEY=<long random string>
EMBEDDING_BACKEND=fastembed
FASTEMBED_THREADS=1
FASTEMBED_CACHE_DIR=.fastembed_cache
S2_API_KEY=<optional>
SEMANTIC_SCHOLAR_API_KEY=<optional preferred name>
OPENALEX_API_KEY=<recommended; sent as api_key and Bearer header>
CONTACT_EMAIL=<your email>
SEMANTIC_SCHOLAR_TIMEOUT=3.5
OPENALEX_TIMEOUT=12
CROSSREF_TIMEOUT=12
SOURCE_TIMEOUT=12
OPENALEX_AUTHOR_TIMEOUT=3.5
OPENALEX_MIN_INTERVAL=0.35
OPENALEX_RETRY_BACKOFF=1.5
```

`EMBEDDING_BACKEND=fastembed` requests the ONNX engine explicitly. If it fails to load, the app logs a warning and falls back to TF-IDF automatically. Locally, put the same values in `.env`; `python-dotenv` loads it before `Config` is read, and on Render the platform-injected environment variables take precedence.

### 4. Verify

Open the service URL. `/api/status` should report `"backend": "fastembed"` and `"dimensions": 384`. If it reports `tfidf`, check the build logs for a failed `fastembed` install or model download.

### Render free-tier limits

- **512 MB RAM and 0.1 CPU.** The first search after a cold start can take 20-60 seconds while the model loads and encodes the papers. The 300-second Gunicorn timeout covers it.
- **Free services spin down** after 15 minutes of inactivity and wake on the next request.
- **The filesystem is ephemeral.** SQLite resets on every deploy or restart. For durable accounts and libraries, attach a disk (paid plans only) and set `DATABASE_PATH=/var/data/papers.db`, or move the schema to managed Postgres.
- **Keep one Gunicorn worker.** Each worker loads its own copy of the model and can exceed 512 MB. Threads share the worker's memory.
- **Do not add `torch` or `sentence-transformers` back.** That stack needs roughly 800 MB before the model even runs. The FastEmbed model is about 90 MB on disk and runs on `onnxruntime`.

### Alternative: Hugging Face Spaces

The included `Dockerfile` also works on a Docker Space. Push this repository to a new Docker Space, keep the `sdk: docker` and `app_port: 7860` metadata in this README, and add `SECRET_KEY` plus the optional `SEMANTIC_SCHOLAR_API_KEY` under **Settings > Variables and secrets**. The image pre-bakes the FastEmbed model and uses the same Gunicorn command. Free Spaces sleep after inactivity and have ephemeral storage as well.

## Presentation notes

- Embeddings are cached per paper and per embedding model in SQLite, so repeated searches avoid re-encoding.
- FastEmbed replaces PyTorch/SBERT: the MiniLM checkpoint runs through `onnxruntime` (about 90 MB), so the app fits small cloud instances.
- A failed API source never breaks a search; warnings are surfaced in the UI.
- Citation counts, lead-author h-index values and open-access metadata are stored with each paper, so saved-library cards keep their metrics after restart.
- Each source is queried concurrently, so eight providers do not multiply the worst-case search latency. Semantic Scholar is capped at 3.5 seconds and never retried; OpenAlex is spaced at 0.35 seconds and retried once after a 1.5-second 429 backoff.
- OpenAlex requests carry the key in both `api_key` and an `Authorization: Bearer` header. Lead-author IDs are batched into one `/authors` call per search, and the in-memory h-index cache makes repeated authors free.
- Duplicate records are merged by DOI or normalised title: the richer metadata record wins, missing fields are backfilled, and every matching source badge is shown.
- Cosine similarity is used for query matching; citation-weighted ranking uses log-normalized citations and a small h-index boost.
- UMAP and NetworkX are imported lazily and are optional at runtime: if either library is unavailable, the map falls back to PCA and influence falls back to citation impact.
- For MySQL, replace `INTEGER PRIMARY KEY AUTOINCREMENT` with `INT AUTO_INCREMENT PRIMARY KEY` and `BLOB` with `LONGBLOB` in `schema.sql`.

## Troubleshooting

- **No results or arXiv warning:** arXiv may rate-limit shared IPs. Wait a minute or use the other enabled sources.
- **Semantic Scholar or OpenAlex warnings:** both services rate-limit anonymous traffic. Set `SEMANTIC_SCHOLAR_API_KEY` (or `S2_API_KEY`) and `OPENALEX_API_KEY` in `.env` (or the Render environment) for reliable search. The OpenAlex key is sent as both `api_key` and a Bearer header. Anonymous OpenAlex requests share a small daily budget per IP, so a keyless 429 on `/works` can last until midnight UTC; a free key has its own budget. `/works` and `/authors` are handled independently, so a works budget warning does not stop h-index lookups for the other seven sources; only an `/authors` rate limit pauses them temporarily.
- **DBLP shows “Unavailable / Skipped”:** DBLP now fronts its search API with a JavaScript anti-bot challenge on some networks, returning HTTP 202 with an HTML “Making sure you're not a bot!” page instead of JSON. PaperLens reports this as a source warning and keeps the other seven sources. Retry from a network where the DBLP search UI loads normally, or use the DBLP website directly.
- **OpenAlex still rate-limited with a key:** a brand-new key can burst-limit for a few seconds. The client already spaces requests by 0.35 seconds and retries once after 1.5 seconds; if the warning persists, check that `OPENALEX_API_KEY` is non-empty in `/api/status` (`"openalex_api_key": true`).
- **Topic map says “PCA fallback”:** install the optional analytics dependencies (`pip install umap-learn networkx`). The map, clusters and reading path still work without UMAP.
- **Influence scores are all zero or missing:** the result set has no OpenAlex reference links, so PageRank cannot differentiate the papers. Citation influence is used as a fallback.
- **The header shows the TF-IDF fallback:** install the requirements (`pip install -r requirements.txt`) and allow FastEmbed's first ONNX model download. On Render, check the build logs for the model download step.
- **Render runs out of memory during inference:** keep `--workers 1`, set `FASTEMBED_THREADS=1`, and make sure `torch` / `sentence-transformers` are not installed. Extra Gunicorn workers each load a full model.
- **Slow first search after idle:** the Render free instance has 0.1 CPU and spins down when idle. Model loading plus warm-up can take 20-60 seconds; later searches reuse the cache.
- **Render build fails on `libgomp.so.1`:** switch the Render service to the **Docker** runtime. The included Dockerfile installs `libgomp1`, bakes the FastEmbed model and still fits the free 512 MB instance.
- **Stale embeddings after changing models:** cached vectors are invalidated automatically when the embedding model identifier changes.
- **Docker Space fails to start:** check the build logs for the port. The app must listen on `7860`, and `README.md` must keep `sdk: docker` and `app_port: 7860`.
