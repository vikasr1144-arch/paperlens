"""Lightweight text cleaning shared by retrieval, embedding and display."""

from __future__ import annotations

import html
import re
import unicodedata

_HTML_TAG = re.compile(r"<[^>]+>")
_WHITESPACE = re.compile(r"\s+")
_LATEX_ARTIFACT = re.compile(r"\\(?:emph|textbf|textit|texttt|cite|ref)\{([^}]*)\}")


def clean_text(text: str | None) -> str:
    """Remove markup/control characters and normalise whitespace."""
    if not text:
        return ""
    text = html.unescape(str(text))
    text = _HTML_TAG.sub(" ", text)
    text = _LATEX_ARTIFACT.sub(r"\1", text)
    text = "".join(
        char for char in text if unicodedata.category(char)[0] != "C" or char == "\n"
    )
    return _WHITESPACE.sub(" ", text).strip()


def truncate_for_embedding(text: str, max_chars: int) -> str:
    """Keep the beginning of long abstracts; MiniLM truncates at 256 tokens anyway."""
    text = clean_text(text)
    if len(text) <= max_chars:
        return text or "untitled document"
    cut = text[:max_chars]
    return cut.rsplit(" ", 1)[0] + "…"


def snippet(text: str, max_chars: int = 280) -> str:
    text = clean_text(text)
    if len(text) <= max_chars:
        return text
    return text[:max_chars].rsplit(" ", 1)[0] + "…"


def normalise_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", clean_text(title).lower())


def embedding_text(title: str, abstract: str) -> str:
    """Titles are strong signals, so include the title twice in the input."""
    title, abstract = clean_text(title), clean_text(abstract)
    return f"{title}. {title}. {abstract}".strip()
