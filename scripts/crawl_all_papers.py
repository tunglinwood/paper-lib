#!/usr/bin/env python3
"""
Backfill full text and metadata for all papers.

- Extracts text from the converted HTML file when available, falling back to PDF.
- Optionally uses the configured LLM to clean the extracted full text.
- Uses the configured LLM to extract missing metadata fields.
- Writes full_text and updated metadata to SQLite papers.db.

Usage:
    uv run python scripts/crawl_all_papers.py            # Process all papers
    uv run python scripts/crawl_all_papers.py --resume   # Skip papers that already have full_text
    uv run python scripts/crawl_all_papers.py --clean    # Clean extracted text with LLM
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

import requests

# Allow imports from the project root when this script is run directly.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from extract_text import extract_paper_text, clean_text_with_llm

# --- Config ---
ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "papers.db"

LLM_BASE = os.getenv("LLM_BASE_URL", "http://223.108.218.44:54001/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "hua-llm")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")

MAX_TEXT_CHARS = 100_000  # Max text sent to LLM for metadata extraction

EXTRACTION_PROMPT = """You are a research paper metadata extractor.
Given the text extracted from a research paper, extract the following fields and return them as a single JSON object.

Required JSON schema:
{
  "title": "string or null",
  "authors": ["list of strings"],
  "year": "integer or null",
  "venue": "string or null",
  "doi": "string or null",
  "abstract": "string or null"
}

Rules:
- Return ONLY the JSON object. No markdown code blocks, no extra text.
- If a field is not found, use null (not empty string).
- For authors, extract full names as a list of strings.
- For year, extract the 4-digit publication year.
- For venue, extract the journal or conference name.
- For DOI, extract just the DOI string (e.g., "10.1234/example").
- For abstract, extract the paper abstract/summary if present.

Output ONLY valid JSON. Do not wrap in markdown fences. No explanations before or after.
"""


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.row_factory = sqlite3.Row
    return conn


def row_to_dict(row):
    """Convert sqlite Row to dict, deserializing JSON fields."""
    d = dict(row)
    for field in ("authors", "tags"):
        if isinstance(d.get(field), str):
            try:
                d[field] = json.loads(d[field])
            except (json.JSONDecodeError, TypeError):
                d[field] = []
    return d


def extract_metadata(text: str) -> dict:
    """Use local LLM to extract structured paper metadata from text."""
    resp = requests.post(
        f"{LLM_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        json={
            "model": LLM_MODEL,
            "messages": [
                {"role": "user", "content": f"{EXTRACTION_PROMPT}\n\n---\n\nExtracted text:\n{text[:MAX_TEXT_CHARS]}"},
            ],
            "temperature": 0.1,
            "max_tokens": 4096,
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

    if not content:
        raise ValueError("LLM returned empty content")

    content = content.strip()
    if content.startswith("```json"):
        content = content[7:]
    if content.startswith("```"):
        content = content[3:]
    if content.endswith("```"):
        content = content[:-3]
    content = content.strip()

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(content[start:end + 1])
            except json.JSONDecodeError:
                pass

        print(f"[WARN] JSON parse failed, using fallback", file=sys.stderr)
        fallback = {"title": None, "authors": [], "year": None, "venue": None, "doi": None, "abstract": None}
        doi_match = re.search(r'10\.\d{4,}[^\s"]+', content)
        if doi_match:
            fallback["doi"] = doi_match.group(0).rstrip("\"').,>")
        year_match = re.search(r'\b(20\d{2}|19\d{2})\b', content)
        if year_match:
            fallback["year"] = int(year_match.group(1))
        for line in content.split("\n"):
            line = line.strip()
            if len(line) > 10 and not re.match(r"^(10\.\d|20\d{2}|19\d{2})", line):
                fallback["title"] = line[:200]
                break
        return fallback


def main():
    parser = argparse.ArgumentParser(description="Backfill full text and metadata for all papers")
    parser.add_argument("--resume", action="store_true", help="Skip papers that already have full_text")
    parser.add_argument("--clean", action="store_true", help="Use LLM to clean extracted text before storage and metadata extraction")
    args = parser.parse_args()

    conn = get_db()
    papers = [row_to_dict(r) for r in conn.execute("SELECT * FROM papers").fetchall()]
    conn.close()

    print(f"Loaded {len(papers)} papers from papers.db", file=sys.stderr)

    if args.resume:
        skipped = [p for p in papers if p.get("full_text") and len(str(p["full_text"])) > 10]
        papers = [p for p in papers if not (p.get("full_text") and len(str(p["full_text"])) > 10)]
        print(f"Skipping {len(skipped)} already-crawled papers", file=sys.stderr)

    success_count = 0
    fail_count = 0
    skip_count = 0

    for idx, paper in enumerate(papers, 1):
        paper_id = paper.get("paper_id", "")
        if not paper_id:
            skip_count += 1
            print(f"[{idx}/{len(papers)}] SKIP (no paper_id)", file=sys.stderr)
            continue

        print(f"[{idx}/{len(papers)}] {paper.get('title', 'Untitled')[:60]}...", file=sys.stderr)

        try:
            # Extract text from HTML (preferred) or PDF
            t0 = time.time()
            full_text = extract_paper_text(paper, prefer_html=True)
            elapsed = time.time() - t0
            print(f"      Extracted {len(full_text)} chars in {elapsed:.1f}s", file=sys.stderr)

            if not full_text:
                print(f"      SKIP: no text", file=sys.stderr)
                skip_count += 1
                continue

            if args.clean:
                t0 = time.time()
                full_text = clean_text_with_llm(full_text)
                elapsed = time.time() - t0
                print(f"      Cleaned to {len(full_text)} chars in {elapsed:.1f}s", file=sys.stderr)

            # Extract missing metadata via LLM
            has_title = bool(paper.get("title") and str(paper.get("title")).strip())
            has_authors = bool(paper.get("authors") and len(paper.get("authors", [])) > 0)
            has_venue = bool(paper.get("venue") and str(paper.get("venue")).strip())
            has_year = bool(paper.get("year"))
            has_doi = bool(paper.get("doi") and str(paper.get("doi")).strip())
            has_abstract = bool(paper.get("abstract") and str(paper.get("abstract")).strip())

            updates = {}
            if not (has_title and has_authors and has_venue and has_year and has_doi and has_abstract):
                print(f"      Extracting metadata via LLM...", file=sys.stderr)
                metadata = extract_metadata(full_text)

                if not has_title and metadata.get("title"):
                    updates["title"] = metadata["title"]
                    print(f"      + title: {metadata['title'][:60]}...", file=sys.stderr)

                if not has_authors and metadata.get("authors"):
                    updates["authors"] = json.dumps(metadata["authors"], ensure_ascii=False)
                    print(f"      + authors: {metadata['authors'][:5]}", file=sys.stderr)

                if not has_venue and metadata.get("venue"):
                    updates["venue"] = metadata["venue"]
                    print(f"      + venue: {metadata['venue']}", file=sys.stderr)

                if not has_year and metadata.get("year"):
                    updates["year"] = int(metadata["year"])
                    print(f"      + year: {metadata['year']}", file=sys.stderr)

                if not has_doi and metadata.get("doi"):
                    updates["doi"] = metadata["doi"]
                    print(f"      + doi: {metadata['doi']}", file=sys.stderr)

                if not has_abstract and metadata.get("abstract"):
                    updates["abstract"] = metadata["abstract"]
                    print(f"      + abstract: {metadata['abstract'][:60]}...", file=sys.stderr)

            # Always store/overwrite full_text
            updates["full_text"] = full_text

            if updates:
                db = get_db()
                set_clauses = [f"{k} = ?" for k in updates]
                set_clauses.append("updated_at = datetime('now')")
                vals = list(updates.values()) + [paper_id]
                db.execute(
                    f"UPDATE papers SET {', '.join(set_clauses)} WHERE paper_id = ?",
                    vals,
                )
                db.commit()
                db.close()

            success_count += 1

        except Exception as e:
            fail_count += 1
            print(f"      ERROR: {str(e)[:200]}", file=sys.stderr)

        time.sleep(0.3)

    print(f"\nDone! Success: {success_count}, Failed: {fail_count}, Skipped: {skip_count}", file=sys.stderr)


if __name__ == "__main__":
    main()
