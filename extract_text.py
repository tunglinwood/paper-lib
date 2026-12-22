#!/usr/bin/env python3
"""
Shared text extraction for the Paper Library.

- HTML extraction from pdf2htmlEX-generated files (preferred).
- PDF extraction via pypdf (fallback when HTML is missing).
- Optional LLM-based cleaning of extracted paper text.
"""
from __future__ import annotations

import os
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

import requests

LLM_BASE = os.getenv("LLM_BASE_URL", "http://223.108.218.44:54001/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "hua-llm")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")

ROOT = Path(__file__).parent.resolve()
ARCHIVE_BASE = ROOT / "archive" / "_unsorted" / "Library"
HTML_DIR = ARCHIVE_BASE / "01_curated" / "html"

_CLEAN_PROMPT = """You are a research-paper text cleaner. Clean the following text extracted from an academic paper HTML rendering.

Tasks:
- Remove running headers, footers, page numbers, repeated journal names, copyright lines, and other repeated artifacts.
- Fix hyphenation broken across lines (e.g. "metabo- lism" -> "metabolism", "gluco- kinase" -> "glucokinase").
- Remove extra whitespace caused by line breaks, but keep paragraph boundaries.
- Preserve the original wording, citations, equations, and section headings.
- Do NOT summarize, shorten, omit, paraphrase, or rewrite any content.
- Do NOT add commentary, explanations, or markdown code blocks.

Return ONLY the cleaned plain text, with paragraphs separated by blank lines. The output length should be roughly the same as the input. Wrap the final cleaned text between <CLEANED> and </CLEANED> tags. Do not include any other text outside those tags."""


class _HTMLTextExtractor(HTMLParser):
    """Strip HTML tags, keeping text content. Skip script/style/head blocks."""

    _SKIP_TAGS = {"script", "style", "head", "noscript"}
    _BLOCK_TAGS = {
        "p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6",
        "li", "tr", "td", "th", "blockquote", "section", "article",
        "figure", "figcaption",
    }

    def __init__(self) -> None:
        super().__init__()
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        return "".join(self._parts)


class _HTMLTextSpanExtractor(HTMLParser):
    """Extract visible text spans from pdf2htmlEX-generated HTML.

    Returns ordered (index, text) tuples for elements that look like real text
    nodes (class containing the pdf2htmlEX 't' text marker). Empty or whitespace-
    only spans are skipped.
    """

    _SKIP_TAGS = {"script", "style", "head", "noscript"}

    def __init__(self) -> None:
        super().__init__()
        self._spans: list[tuple[int, str]] = []
        self._skip_depth = 0
        self._in_text_span = False
        self._current_text = ""
        self._index = 0

    def _has_text_class(self, attrs: list[tuple[str, str | None]]) -> bool:
        for name, value in attrs:
            if name == "class" and value:
                # pdf2htmlEX marks text containers with a leading 't' class.
                classes = value.split()
                if "t" in classes:
                    return True
        return False

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if self._has_text_class(attrs):
            self._in_text_span = True
            self._current_text = ""

    def handle_endtag(self, tag):
        if tag in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if self._skip_depth > 0:
            return
        if self._in_text_span:
            text = self._current_text.strip()
            if text:
                self._spans.append((self._index, text))
                self._index += 1
            self._in_text_span = False
            self._current_text = ""

    def handle_data(self, data):
        if self._skip_depth == 0 and self._in_text_span:
            self._current_text += data

    def get_spans(self) -> list[tuple[int, str]]:
        return self._spans


def extract_paper_html_text_spans(html_text: str) -> list[tuple[int, str]]:
    """Return ordered text spans extracted from a pdf2htmlEX HTML string."""
    extractor = _HTMLTextSpanExtractor()
    try:
        extractor.feed(html_text)
    except Exception:
        # If parsing fails, fall back to treating the whole visible text as one span.
        try:
            plain = extract_html_text_from_string(html_text)
            if plain:
                return [(0, plain)]
        except Exception:
            pass
        return []
    return extractor.get_spans()


def extract_html_text_from_string(html_text: str, max_chars: int | None = None) -> str:
    """Extract clean text from an HTML string (convenience wrapper)."""
    extractor = _HTMLTextExtractor()
    extractor.feed(html_text)
    text = _sanitize_text(extractor.get_text())
    if max_chars:
        text = text[:max_chars]
    return text


def _sanitize_text(text: str) -> str:
    """Remove surrogate pairs, null bytes, and collapse excessive blank lines."""
    text = text.replace("\x00", "")
    text = "".join(c for c in text if not (0xD800 <= ord(c) <= 0xDFFF))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_html_text(html_path: str | Path, max_chars: Optional[int] = None) -> str:
    """Extract clean text from a pdf2htmlEX-generated HTML file."""
    path = Path(html_path)
    html_content = path.read_text(encoding="utf-8", errors="ignore")

    extractor = _HTMLTextExtractor()
    extractor.feed(html_content)
    raw = extractor.get_text()

    lines = []
    for line in raw.split("\n"):
        cleaned = re.sub(r"[ \t]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)

    text = "\n\n".join(lines)
    text = _sanitize_text(text)
    if max_chars:
        text = text[:max_chars]
    return text


def extract_pdf_text(pdf_path: str | Path, max_pages: int = 50) -> str:
    """Extract text from a PDF using pypdf."""
    from pypdf import PdfReader

    reader = PdfReader(str(pdf_path))
    texts = []
    for page in reader.pages[:max_pages]:
        try:
            raw = page.extract_text()
        except Exception:
            raw = ""
        if raw:
            cleaned = raw.replace("\ufffd", "").replace("\x00", "")
            cleaned = "".join(c for c in cleaned if not (0xD800 <= ord(c) <= 0xDFFF))
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if cleaned:
                texts.append(cleaned)
    return "\n\n".join(texts)


class _TextSpanParser(HTMLParser):
    """Collect text content from pdf2htmlEX .t div spans with a stable index."""

    def __init__(self):
        super().__init__()
        self.spans: list[tuple[int, str]] = []
        self._in_t = False
        self._idx = 0
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        classes = attrs_dict.get("class", "")
        if tag == "div" and "t" in classes.split():
            self._in_t = True
            self._buf = []

    def handle_endtag(self, tag):
        if self._in_t and tag == "div":
            text = "".join(self._buf).strip()
            if text:
                self.spans.append((self._idx, text))
                self._idx += 1
            self._in_t = False
            self._buf = []

    def handle_data(self, data):
        if self._in_t:
            self._buf.append(data)

    def handle_entityref(self, name):
        if self._in_t:
            self._buf.append(f"&{name};")

    def handle_charref(self, name):
        if self._in_t:
            self._buf.append(f"&#{name};")


def extract_paper_html_text_spans(html_text: str) -> list[tuple[int, str]]:
    """Return indexed text spans from a pdf2htmlEX HTML string."""
    parser = _TextSpanParser()
    parser.feed(html_text)
    return parser.spans


def extract_paper_text(
    paper: dict,
    *,
    prefer_html: bool = True,
    max_pages: int = 50,
    max_chars: Optional[int] = None,
) -> str:
    """
    Extract text for a paper record.

    Prefers the converted HTML file when `prefer_html=True` and `html_path` is
    present and the file exists; otherwise falls back to the PDF.
    """
    paper_id = paper.get("paper_id", "")
    html_path = paper.get("html_path")
    file_path = paper.get("file_path", "")

    if prefer_html and html_path:
        resolved = ARCHIVE_BASE / html_path
        if resolved.exists():
            return extract_html_text(resolved, max_chars=max_chars)

    if file_path:
        pdf_path = ARCHIVE_BASE / file_path
        if pdf_path.exists():
            text = extract_pdf_text(pdf_path, max_pages=max_pages)
            if max_chars:
                text = text[:max_chars]
            return text

    return ""


def _paragraph_chunks(text: str, chunk_size: int = 8000) -> list[str]:
    """Split text into chunks at paragraph boundaries, respecting chunk_size."""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for para in paragraphs:
        para_len = len(para)
        if para_len > chunk_size:
            # Oversized paragraph: flush current, then split the paragraph itself.
            if current:
                chunks.append("\n\n".join(current))
                current = []
                current_len = 0
            for i in range(0, para_len, chunk_size):
                chunks.append(para[i : i + chunk_size])
            continue

        if current_len + para_len + 2 > chunk_size and current:
            chunks.append("\n\n".join(current))
            current = [para]
            current_len = para_len
        else:
            current.append(para)
            current_len += para_len + 2

    if current:
        chunks.append("\n\n".join(current))

    return chunks


def _llm_clean_chunk(chunk: str, max_tokens: int = 12288) -> str:
    """Send a single text chunk to the configured LLM for cleaning."""
    resp = requests.post(
        f"{LLM_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        json={
            "model": LLM_MODEL,
            "messages": [
                {"role": "system", "content": _CLEAN_PROMPT},
                {"role": "user", "content": chunk},
            ],
            "temperature": 0.1,
            "max_tokens": max_tokens,
            "chat-template-kwargs": {"enable_thinking": False},
        },
        timeout=300,
    )
    resp.raise_for_status()
    data = resp.json()
    msg = data["choices"][0]["message"]
    content = msg.get("content")
    if content is None and msg.get("reasoning_content"):
        content = msg["reasoning_content"]
    if not content and msg.get("reasoning_content"):
        # Some deployments return the chain-of-thought in reasoning_content when
        # the final answer did not fit in the content field. Try to salvage it.
        content = msg["reasoning_content"]

    if not content:
        raise ValueError("LLM returned empty content during text cleaning")

    content = content.strip()

    # The model is instructed to wrap the final answer in <CLEANED>...</CLEANED>.
    start = content.rfind("<CLEANED>")
    end = content.rfind("</CLEANED>")
    if start != -1 and end != -1 and end > start:
        content = content[start + len("<CLEANED>") : end].strip()
    elif start != -1:
        # Opening tag present but no closing tag (truncation): drop the tag and keep the rest.
        content = content[start + len("<CLEANED>") :].strip()
    else:
        # No tags at all: strip markdown fences if present, otherwise return as-is.
        if content.startswith("```"):
            content = content[3:]
            if content.lower().startswith("text"):
                content = content[4:]
            content = content.strip()
        if content.endswith("```"):
            content = content[:-3].strip()

    return _sanitize_text(content)


def clean_text_with_llm(
    text: str,
    *,
    chunk_size: int = 8000,
    max_chunks: int = 20,
    sleep_between: float = 0.2,
) -> str:
    """
    Clean extracted paper text with the configured LLM.

    The text is split into paragraph-aligned chunks, each cleaned independently,
    then joined. For very long papers only the first `max_chunks` chunks are
    cleaned to keep runtime/cost reasonable; the remainder is appended raw.
    """
    if not text:
        return text

    chunks = _paragraph_chunks(text, chunk_size=chunk_size)
    if not chunks:
        return text

    if len(chunks) == 1:
        return _llm_clean_chunk(chunks[0])

    cleaned_parts: list[str] = []
    remaining: list[str] = []

    if len(chunks) > max_chunks:
        print(
            f"[WARN] Text too long ({len(text)} chars, {len(chunks)} chunks); "
            f"cleaning first {max_chunks} chunks and appending the rest raw.",
            file=sys.stderr,
        )
        remaining = chunks[max_chunks:]
        chunks = chunks[:max_chunks]

    for idx, chunk in enumerate(chunks, 1):
        print(f"  Cleaning chunk {idx}/{len(chunks)} ({len(chunk)} chars)...", file=sys.stderr)
        cleaned_parts.append(_llm_clean_chunk(chunk))
        if idx < len(chunks):
            time.sleep(sleep_between)

    if remaining:
        cleaned_parts.append("\n\n".join(remaining))

    return _sanitize_text("\n\n".join(cleaned_parts))
