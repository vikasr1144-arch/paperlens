-- AI-Based Paper Recommendation and Validation System -- SQLite schema
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    username       TEXT NOT NULL UNIQUE,
    password_hash  TEXT,                       -- NULL for guest accounts
    is_guest       INTEGER NOT NULL DEFAULT 0,
    research_topic TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS papers (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    external_id    TEXT NOT NULL UNIQUE,       -- '<source>:<id>' such as arxiv:2401.01234 or openalex:W123
    title          TEXT NOT NULL,
    authors        TEXT NOT NULL DEFAULT '[]', -- JSON array of author names
    abstract       TEXT NOT NULL DEFAULT '',
    year           INTEGER,
    source         TEXT NOT NULL DEFAULT 'arXiv',
    source_badges  TEXT NOT NULL DEFAULT '[]', -- JSON array of every matching index
    url            TEXT NOT NULL,
    pdf_url        TEXT,
    doi            TEXT,
    arxiv_id       TEXT,
    category       TEXT,
    citation_count INTEGER,
    lead_author_h_index INTEGER,
    is_free        INTEGER NOT NULL DEFAULT 0, -- 1 = open access / free PDF
    oa_url         TEXT,                       -- direct open-access full-text link
    embedding      BLOB,                       -- float32 numpy vector, cached per model
    embedding_model TEXT,
    cached_at      TEXT,
    raw_json       TEXT,                       -- original API payload (JSON)
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    paper_id   INTEGER NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    action     TEXT NOT NULL CHECK (action IN ('save', 'skip')),
    score      REAL,
    tags       TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, paper_id)
);

CREATE TABLE IF NOT EXISTS searches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    query        TEXT NOT NULL,
    mode         TEXT NOT NULL DEFAULT 'topic',  -- 'topic' or 'abstract'
    result_count INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_feedback_user_action ON feedback (user_id, action);
CREATE INDEX IF NOT EXISTS idx_searches_user_created ON searches (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_papers_source ON papers (source);
