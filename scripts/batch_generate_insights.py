"""Batch-generate paper insights for all papers and cache them in SQLite.

Usage:
    uv run scripts/batch_generate_insights.py
    uv run scripts/batch_generate_insights.py --limit 50 --offset 0 --concurrency 3
    uv run scripts/batch_generate_insights.py --force  # regenerate existing insights

Requires:
    PAPER_LLM_BASE_URL (default: http://223.108.218.44:53000/api/v1)
    PAPER_LLM_API_KEY
    PAPER_LLM_MODEL (default: gkcharger)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import traceback
from html.parser import HTMLParser
from pathlib import Path

import aiohttp
from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "papers.db"
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"
MARKDOWN_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "markdown"

PAPER_LLM_BASE_URL = os.getenv("PAPER_LLM_BASE_URL", "http://223.108.218.44:53000/api/v1").rstrip("/")
PAPER_LLM_API_KEY = os.getenv("PAPER_LLM_API_KEY", "")
PAPER_LLM_MODEL = os.getenv("PAPER_LLM_MODEL", "gkcharger")

MAX_CONTENT_LEN = 12000


class _TextSpanParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.spans: list[str] = []
        self._in_t = False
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
                self.spans.append(text)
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


def extract_html_text_spans(html_text: str) -> list[str]:
    parser = _TextSpanParser()
    parser.feed(html_text)
    return parser.spans


def parse_paper_row(row) -> dict:
    authors = row["authors"]
    if isinstance(authors, str):
        try:
            authors = json.loads(authors)
        except json.JSONDecodeError:
            authors = []
    return {
        "paper_id": row["paper_id"],
        "title": row["title"] or "",
        "authors": authors or [],
        "abstract": row["abstract"] or "",
        "full_text": row["full_text"] or "",
    }


def build_source_content(paper: dict) -> str:
    source_parts = [
        f"Title: {paper['title']}",
        f"Authors: {', '.join(paper['authors'])}",
    ]
    if paper["abstract"]:
        source_parts.append(f"Abstract: {paper['abstract']}")

    full_content = ""
    md_path = MARKDOWN_DIR / f"{paper['paper_id']}.md"
    if md_path.is_file():
        full_content = md_path.read_text(encoding="utf-8", errors="replace")
    elif paper["full_text"]:
        full_content = paper["full_text"]
    else:
        html_path = HTML_DIR / f"{paper['paper_id']}.html"
        if html_path.is_file():
            spans = extract_html_text_spans(html_path.read_text(encoding="utf-8", errors="replace"))
            full_content = "\n".join(spans[:500])

    if full_content:
        source_parts.append(f"Paper content:\n{full_content[:MAX_CONTENT_LEN]}")

    return "\n\n".join(source_parts)


async def call_llm(messages: list[dict], temperature: float = 0.3, max_tokens: int = 4096, max_retries: int = 3) -> str | None:
    chat_url = f"{PAPER_LLM_BASE_URL}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if PAPER_LLM_API_KEY:
        headers["Authorization"] = f"Bearer {PAPER_LLM_API_KEY}"
    body = {
        "model": PAPER_LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            timeout = aiohttp.ClientTimeout(total=300)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(chat_url, headers=headers, json=body) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        print(f"  [LLM] attempt {attempt}/{max_retries} HTTP {resp.status}: {text[:200]}")
                        last_error = RuntimeError(f"HTTP {resp.status}")
                        await asyncio.sleep(attempt)
                        continue
                    data = await resp.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content")
            if content:
                return content.strip()
            print(f"  [LLM] attempt {attempt}/{max_retries} empty content")
            last_error = RuntimeError("empty content")
            await asyncio.sleep(attempt)
        except Exception as e:
            print(f"  [LLM] attempt {attempt}/{max_retries} error: {type(e).__name__}: {e}")
            last_error = e
            await asyncio.sleep(attempt)

    if last_error:
        traceback.print_exc()
    return None


def parse_insight_json(content: str) -> dict | None:
    if not content:
        return None
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass
    fence = re.search(r"```(?:json)?\s*\n(.*?)\n```", content, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass
    # Find the first JSON object in the text
    match = re.search(r"\{\s*[\"']en[\"']\s*:", content, re.DOTALL)
    if match:
        try:
            return json.loads(content[match.start():])
        except json.JSONDecodeError:
            pass
    return None


async def generate_one(paper: dict) -> dict | None:
    source = build_source_content(paper)
    prompt = (
        "Read the following scientific paper information and produce a structured insight summary "
        "in BOTH English and Chinese. Return a single JSON object with two top-level keys 'en' and 'zh'. "
        "Each key maps to an object with these exact keys: summary, key_findings, methods, "
        "clinical_implications, limitations. Keep each value to 1-3 concise paragraphs. "
        "The English and Chinese content must correspond section-by-section.\n\n" + source
    )
    content = await call_llm(
        [
            {"role": "system", "content": "You are a medical/scientific literature analyst. Return only the requested JSON."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.3,
        max_tokens=4096,
    )
    if not content:
        return None
    parsed = parse_insight_json(content)
    if not isinstance(parsed, dict):
        print(f"  [parse] Could not parse JSON for {paper['paper_id']}")
        # Save raw output for debugging
        debug_path = ROOT / "logs" / f"insight_raw_{paper['paper_id']}.txt"
        debug_path.parent.mkdir(parents=True, exist_ok=True)
        debug_path.write_text(content, encoding="utf-8")
        return None
    return parsed


async def worker(queue: asyncio.Queue, conn, semaphore: asyncio.Semaphore, force: bool, stats: dict):
    while True:
        paper = await queue.get()
        if paper is None:
            queue.task_done()
            break
        async with semaphore:
            paper_id = paper["paper_id"]
            try:
                if not force:
                    row = conn.execute("SELECT 1 FROM paper_insights WHERE paper_id = ?", (paper_id,)).fetchone()
                    if row:
                        print(f"[skip] {paper_id} already cached")
                        stats["skipped"] += 1
                        continue

                print(f"[generate] {paper_id} - {paper['title'][:80]}")
                result = await generate_one(paper)
                if result is None:
                    stats["failed"] += 1
                    continue

                en_data = result.get("en") or {}
                zh_data = result.get("zh") or {}
                if not en_data or not zh_data:
                    print(f"[warn] {paper_id} missing en or zh sections")
                    stats["failed"] += 1
                    continue

                conn.execute(
                    "INSERT OR REPLACE INTO paper_insights (paper_id, en_json, zh_json, updated_at) VALUES (?, ?, ?, datetime('now'))",
                    (paper_id, json.dumps(en_data, ensure_ascii=False), json.dumps(zh_data, ensure_ascii=False)),
                )
                conn.commit()
                stats["success"] += 1
                print(f"[done] {paper_id}")
            except Exception as e:
                print(f"[error] {paper_id}: {type(e).__name__}: {e}")
                traceback.print_exc()
                stats["failed"] += 1
            finally:
                queue.task_done()


async def main():
    parser = argparse.ArgumentParser(description="Batch generate paper insights")
    parser.add_argument("--limit", type=int, default=0, help="Max papers to process (0 = all)")
    parser.add_argument("--offset", type=int, default=0, help="Offset into paper list")
    parser.add_argument("--concurrency", type=int, default=3, help="Concurrent LLM requests")
    parser.add_argument("--force", action="store_true", help="Regenerate existing insights")
    args = parser.parse_args()

    import sqlite3

    if not DB_PATH.is_file():
        print(f"Database not found: {DB_PATH}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    print(f"Total papers in DB: {total}")

    query = "SELECT * FROM papers ORDER BY paper_id LIMIT ? OFFSET ?"
    limit = args.limit if args.limit > 0 else -1
    rows = conn.execute(query, (limit, args.offset)).fetchall()
    papers = [parse_paper_row(row) for row in rows]
    print(f"Processing {len(papers)} papers (offset={args.offset}, concurrency={args.concurrency}, force={args.force})")

    queue: asyncio.Queue = asyncio.Queue()
    for paper in papers:
        await queue.put(paper)

    stats = {"success": 0, "failed": 0, "skipped": 0}
    semaphore = asyncio.Semaphore(args.concurrency)
    workers = [asyncio.create_task(worker(queue, conn, semaphore, args.force, stats)) for _ in range(args.concurrency)]
    for _ in range(args.concurrency):
        await queue.put(None)

    await asyncio.gather(*workers)
    conn.close()

    print("\n=== Summary ===")
    print(f"Success: {stats['success']}")
    print(f"Failed:  {stats['failed']}")
    print(f"Skipped: {stats['skipped']}")


if __name__ == "__main__":
    asyncio.run(main())
