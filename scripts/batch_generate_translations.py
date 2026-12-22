"""Batch-generate full-document translation caches for all paper HTMLs.

Usage:
    uv run scripts/batch_generate_translations.py --lang zh
    uv run scripts/batch_generate_translations.py --lang zh --limit 50 --offset 0 --concurrency 3
    uv run scripts/batch_generate_translations.py --lang zh --force  # regenerate existing caches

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
TRANSLATION_DIR = HTML_DIR.parent / "translations"
TRANSLATION_DIR.mkdir(parents=True, exist_ok=True)

PAPER_LLM_BASE_URL = os.getenv("PAPER_LLM_BASE_URL", "http://223.108.218.44:53000/api/v1").rstrip("/")
PAPER_LLM_API_KEY = os.getenv("PAPER_LLM_API_KEY", "")
PAPER_LLM_MODEL = os.getenv("PAPER_LLM_MODEL", "gkcharger")

MAX_CHUNK_LEN = 800


class _TextSpanParser(HTMLParser):
    def __init__(self) -> None:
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


def extract_html_text_spans(html_text: str) -> list[tuple[int, str]]:
    parser = _TextSpanParser()
    parser.feed(html_text)
    return parser.spans


def chunk_spans(spans: list[tuple[int, str]], max_len: int = MAX_CHUNK_LEN) -> list[list[tuple[int, str]]]:
    chunks: list[list[tuple[int, str]]] = []
    current_chunk: list[tuple[int, str]] = []
    current_len = 0
    for idx, text in spans:
        if current_len + len(text) > max_len and current_chunk:
            chunks.append(current_chunk)
            current_chunk = []
            current_len = 0
        current_chunk.append((idx, text))
        current_len += len(text)
    if current_chunk:
        chunks.append(current_chunk)
    return chunks


async def call_llm(messages: list[dict], temperature: float = 0.2, max_tokens: int = 4096, max_retries: int = 3) -> str | None:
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


def build_translation_prompt(spans: list[dict], target_lang_name: str) -> str:
    lines = [f"Translate each of the following text snippets into {target_lang_name}."]
    lines.append(
        "Return results in this exact delimiter format (one entry per idx). "
        "Preserve order, do not add or remove entries, and do not include any explanation."
    )
    lines.append("Do not put the delimiter pattern '===IDX:' inside the translated text.")
    lines.append("")
    for s in spans:
        lines.append(f"===IDX:{s['idx']}===")
        lines.append(s["text"])
    lines.append("")
    return "\n".join(lines)


def parse_delimited_translations(content: str) -> list[dict] | None:
    """Parse translations in ===IDX:N===\ntext\n format."""
    if not content:
        return None
    text = content.replace("\r\n", "\n")
    fence = re.search(r"```(?:text|json)?\s*\n(.*?)\n```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    matches = list(re.finditer(r"(?:^|\n)===IDX:(\d+)===\n?", text))
    if not matches:
        return None
    translations: list[dict] = []
    for i, match in enumerate(matches):
        idx = int(match.group(1))
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        translation = text[start:end].strip()
        lines = translation.splitlines()
        while lines and (lines[-1].strip() == "" or lines[-1].strip().startswith(">")):
            lines.pop()
        translation = "\n".join(lines).strip()
        translations.append({"idx": idx, "text": translation})
    return translations if translations else None


async def translate_chunk(paper_id: str, chunk_index: int, chunk: list[tuple[int, str]], lang: str, total_chunks: int) -> list[dict] | None:
    target_lang_name = "Chinese" if lang == "zh" else "English"
    payload = [{"idx": idx, "text": text} for idx, text in chunk]
    prompt = build_translation_prompt(payload, target_lang_name)
    print(f"  [chunk {chunk_index + 1}/{total_chunks}] {sum(len(t) for _, t in chunk)} chars")
    content = await call_llm(
        [
            {"role": "system", "content": f"You are a precise scientific/medical translator into {target_lang_name}."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
        max_tokens=4096,
    )
    if not content:
        print(f"  [chunk {chunk_index + 1}] LLM failed")
        return None
    parsed = parse_delimited_translations(content)
    if not parsed:
        print(f"  [chunk {chunk_index + 1}] Could not parse delimiter response")
        debug_path = ROOT / "logs" / f"translation_raw_{paper_id}_{lang}_{chunk_index}.txt"
        debug_path.parent.mkdir(parents=True, exist_ok=True)
        debug_path.write_text(content, encoding="utf-8")
        return None
    return parsed


async def generate_one(paper_id: str, lang: str, semaphore: asyncio.Semaphore) -> bool:
    html_path = HTML_DIR / f"{paper_id}.html"
    if not html_path.is_file():
        print(f"[skip] {paper_id} HTML not found")
        return False

    cache_path = TRANSLATION_DIR / f"{paper_id}.{lang}.json"

    html_text = html_path.read_text(encoding="utf-8", errors="replace")
    spans = extract_html_text_spans(html_text)
    if not spans:
        print(f"[skip] {paper_id} no text spans")
        return False

    chunks = chunk_spans(spans)
    print(f"[generate] {paper_id} - {len(spans)} spans, {len(chunks)} chunks")

    translations: list[dict] = []
    async with semaphore:
        for i, chunk in enumerate(chunks):
            result = await translate_chunk(paper_id, i, chunk, lang, len(chunks))
            if result is None:
                return False
            translations.extend(result)

    result = {"paper_id": paper_id, "lang": lang, "translations": translations}
    cache_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(f"[done] {paper_id} -> {cache_path} ({len(translations)} translations)")
    return True


async def worker(queue: asyncio.Queue, lang: str, semaphore: asyncio.Semaphore, force: bool, stats: dict):
    while True:
        paper_id = await queue.get()
        if paper_id is None:
            queue.task_done()
            break
        try:
            cache_path = TRANSLATION_DIR / f"{paper_id}.{lang}.json"
            if not force and cache_path.is_file():
                print(f"[skip] {paper_id} cache exists")
                stats["skipped"] += 1
                queue.task_done()
                continue

            ok = await generate_one(paper_id, lang, semaphore)
            if ok:
                stats["success"] += 1
            else:
                stats["failed"] += 1
        except Exception as e:
            print(f"[error] {paper_id}: {type(e).__name__}: {e}")
            traceback.print_exc()
            stats["failed"] += 1
        finally:
            queue.task_done()


async def main():
    parser = argparse.ArgumentParser(description="Batch generate paper translation caches")
    parser.add_argument("--lang", required=True, choices=["zh", "en"], help="Target language")
    parser.add_argument("--limit", type=int, default=0, help="Max papers to process (0 = all)")
    parser.add_argument("--offset", type=int, default=0, help="Offset into paper list")
    parser.add_argument("--concurrency", type=int, default=3, help="Concurrent LLM requests")
    parser.add_argument("--force", action="store_true", help="Regenerate existing caches")
    args = parser.parse_args()

    import sqlite3

    if not DB_PATH.is_file():
        print(f"Database not found: {DB_PATH}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    total = conn.execute("SELECT COUNT(*) FROM papers WHERE html_path IS NOT NULL").fetchone()[0]
    print(f"Total papers with HTML: {total}")

    query = "SELECT paper_id FROM papers WHERE html_path IS NOT NULL ORDER BY paper_id LIMIT ? OFFSET ?"
    limit = args.limit if args.limit > 0 else -1
    rows = conn.execute(query, (limit, args.offset)).fetchall()
    paper_ids = [row["paper_id"] for row in rows]
    conn.close()

    print(f"Processing {len(paper_ids)} papers (offset={args.offset}, lang={args.lang}, concurrency={args.concurrency}, force={args.force})")

    queue: asyncio.Queue = asyncio.Queue()
    for paper_id in paper_ids:
        await queue.put(paper_id)

    stats = {"success": 0, "failed": 0, "skipped": 0}
    semaphore = asyncio.Semaphore(args.concurrency)
    workers = [asyncio.create_task(worker(queue, args.lang, semaphore, args.force, stats)) for _ in range(args.concurrency)]
    for _ in range(args.concurrency):
        await queue.put(None)

    await asyncio.gather(*workers)

    print("\n=== Summary ===")
    print(f"Success: {stats['success']}")
    print(f"Failed:  {stats['failed']}")
    print(f"Skipped: {stats['skipped']}")


if __name__ == "__main__":
    asyncio.run(main())
