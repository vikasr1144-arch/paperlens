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

A full-stack academic research tool with live arXiv retrieval, FastEmbed semantic ranking, metadata validation, feedback-driven personalisation and a saved reading library.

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
│   ├── retrieval.py           # arXiv Atom API + Semantic Scholar Graph API
│   ├── validation.py          # Metadata checks and recommendation reasons
│   └── ranking.py             # Cosine similarity + profile re-ranking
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

Optional: copy `.env.example` to `.env` and set `S2_API_KEY` for more reliable Semantic Scholar search. Without a key, Semantic Scholar can be rate-limited; failures appear as non-blocking warnings.

## Interface

The frontend is a custom editorial theme rather than a component framework:

- Warm paper background (`#FAF9F6`), white surfaces, 1px `#E5E7EB` rules.
- Ink text (`#111827`) and one navy accent (`#1E3A8A`). No gradients or glowing shadows.
- Newsreader serif for paper titles, Inter for controls.
- Compact workspace bar for search, mode toggle, filters and research profile.
- Results presented as an academic index with thin dividers and quiet Save/Skip actions.
- All element IDs, event listeners, tabs and Flask API routes are preserved.

## How the workflow maps to the code

| Step | Implementation |
|------|----------------|
| 1. Auth and profile | `users` table, Flask sessions, guest login, register/login with Werkzeug password hashes, saved `research_topic` |
| 2. Live retrieval | `services/retrieval.py` fetches up to 20 arXiv papers and optionally 10 Semantic Scholar papers with `requests` |
| 3. Preprocessing and embeddings | `services/preprocessing.py` cleans text; `services/embedding.py` encodes title and abstract with FastEmbed ONNX vectors, L2-normalised for cosine ranking |
| 4. Semantic ranking | `services/ranking.py` uses `sklearn.metrics.pairwise.cosine_similarity` between the query vector and cached paper vectors |
| 5. Metadata validation | `services/validation.py` checks arXiv ID/DOI, author list, year, abstract and source URL. Cards show a Verified Metadata badge with a per-check breakdown and a reason such as `92% semantic match • Verified arXiv source` |
| 6. Feedback loop | `feedback` table stores save/skip plus tags and notes. Saved papers and the research topic form a taste vector: `0.8 × query similarity + 0.2 × profile similarity`. Skipped papers are hidden, or penalised when included |
| 7. Saved library | Saved Library tab with tag chips, text filter, editable tags/notes and removal. History tab lists searches and feedback |

## Database schema

- **users**: `id`, `username`, `password_hash` (NULL for guests), `is_guest`, `research_topic`, `created_at`
- **papers**: `id`, `external_id` (unique), `title`, `authors` (JSON), `abstract`, `year`, `source`, `url`, `pdf_url`, `doi`, `arxiv_id`, `category`, `citation_count`, `embedding` (cached float32 vector), `embedding_model`, `cached_at`, `raw_json`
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
| POST | `/api/search` | `{query, mode, use_semantic_scholar, include_skipped}` returns ranked and validated results |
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
```

`EMBEDDING_BACKEND=fastembed` requests the ONNX engine explicitly. If it fails to load, the app logs a warning and falls back to TF-IDF automatically.

### 4. Verify

Open the service URL. `/api/status` should report `"backend": "fastembed"` and `"dimensions": 384`. If it reports `tfidf`, check the build logs for a failed `fastembed` install or model download.

### Render free-tier limits

- **512 MB RAM and 0.1 CPU.** The first search after a cold start can take 20-60 seconds while the model loads and encodes the papers. The 300-second Gunicorn timeout covers it.
- **Free services spin down** after 15 minutes of inactivity and wake on the next request.
- **The filesystem is ephemeral.** SQLite resets on every deploy or restart. For durable accounts and libraries, attach a disk (paid plans only) and set `DATABASE_PATH=/var/data/papers.db`, or move the schema to managed Postgres.
- **Keep one Gunicorn worker.** Each worker loads its own copy of the model and can exceed 512 MB. Threads share the worker's memory.
- **Do not add `torch` or `sentence-transformers` back.** That stack needs roughly 800 MB before the model even runs. The FastEmbed model is about 90 MB on disk and runs on `onnxruntime`.

### Alternative: Hugging Face Spaces

The included `Dockerfile` also works on a Docker Space. Push this repository to a new Docker Space, keep the `sdk: docker` and `app_port: 7860` metadata in this README, and add `SECRET_KEY` plus the optional `S2_API_KEY` under **Settings > Variables and secrets**. The image pre-bakes the FastEmbed model and uses the same Gunicorn command. Free Spaces sleep after inactivity and have ephemeral storage as well.

## Presentation notes

- Embeddings are cached per paper and per embedding model in SQLite, so repeated searches avoid re-encoding.
- FastEmbed replaces PyTorch/SBERT: the MiniLM checkpoint runs through `onnxruntime` (about 90 MB), so the app fits small cloud instances.
- A failed API source never breaks a search; warnings are surfaced in the UI.
- Cosine similarity is used for query matching and the personalised profile vector.
- For MySQL, replace `INTEGER PRIMARY KEY AUTOINCREMENT` with `INT AUTO_INCREMENT PRIMARY KEY` and `BLOB` with `LONGBLOB` in `schema.sql`.

## Troubleshooting

- **No results or arXiv warning:** arXiv may rate-limit shared IPs. Wait a minute or enable Semantic Scholar as a second source.
- **The header shows the TF-IDF fallback:** install the requirements (`pip install -r requirements.txt`) and allow FastEmbed's first ONNX model download. On Render, check the build logs for the model download step.
- **Render runs out of memory during inference:** keep `--workers 1`, set `FASTEMBED_THREADS=1`, and make sure `torch` / `sentence-transformers` are not installed. Extra Gunicorn workers each load a full model.
- **Slow first search after idle:** the Render free instance has 0.1 CPU and spins down when idle. Model loading plus warm-up can take 20-60 seconds; later searches reuse the cache.
- **Render build fails on `libgomp.so.1`:** switch the Render service to the **Docker** runtime. The included Dockerfile installs `libgomp1`, bakes the FastEmbed model and still fits the free 512 MB instance.
- **Stale embeddings after changing models:** cached vectors are invalidated automatically when the embedding model identifier changes.
- **Docker Space fails to start:** check the build logs for the port. The app must listen on `7860`, and `README.md` must keep `sdk: docker` and `app_port: 7860`.
