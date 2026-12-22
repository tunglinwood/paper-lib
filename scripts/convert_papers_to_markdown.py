#!/usr/bin/env python3
"""
Batch convert all PDF papers to Markdown using Docling.

Each paper's Markdown is stored in archive/_unsorted/Library/01_curated/markdown/{paper_id}.md
and the markdown_path field in papers.db is updated accordingly.

Usage:
    uv run python scripts/convert_papers_to_markdown.py           # Convert all
    uv run python scripts/convert_papers_to_markdown.py --resume  # Skip already-converted
    uv run python scripts/convert_papers_to_markdown.py --limit 3 # Convert first 3 only
    uv run python scripts/convert_papers_to_markdown.py --dry-run # Show what would be done
    uv run python scripts/convert_papers_to_markdown.py --workers 4   # Use 4 workers
"""
import argparse
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from docling.document_converter import DocumentConverter

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
PDF_BASE = ROOT / "archive" / "_unsorted" / "Library"
MARKDOWN_DIR = PDF_BASE / "01_curated" / "markdown"

MAX_PDF_SIZE_MB = 100
MAX_MD_SIZE_MB = 10


# Thread-safe progress counter
class Progress:
    def __init__(self):
        self._lock = threading.Lock()
        self.success = 0
        self.fail = 0
        self.skip = 0
        self.total = 0

    def snapshot(self):
        with self._lock:
            return self.success, self.fail, self.skip

    def report(self, index, total, title, status):
        s, f, sk = self.snapshot()
        print(f"[{index}/{total}] {status} {title}...  [{s} ok, {f} fail, {sk} skip]", file=sys.stderr)

    def inc_success(self):
        with self._lock:
            self.success += 1

    def inc_fail(self):
        with self._lock:
            self.fail += 1

    def inc_skip(self):
        with self._lock:
            self.skip += 1


progress = Progress()


def get_papers_from_db():
    """Load all papers from SQLite."""
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT paper_id, title, file_path, markdown_path FROM papers").fetchall()
    papers = [dict(r) for r in rows]
    conn.close()
    print(f"Loaded {len(papers)} papers from papers.db", file=sys.stderr)
    return papers


def convert_pdf_to_markdown(pdf_path: Path, output_path: Path) -> bool:
    """Run Docling to convert PDF to Markdown."""
    if not pdf_path.exists():
        return False

    try:
        converter = DocumentConverter()
        result = converter.convert(pdf_path)
        md = result.document.export_to_markdown()

        if not md or not md.strip():
            print(f"Empty markdown output for {pdf_path.name}", file=sys.stderr)
            return False

        md_size_mb = len(md.encode('utf-8')) / (1024 * 1024)
        if md_size_mb > MAX_MD_SIZE_MB:
            print(f"Markdown too large for {pdf_path.name}: {md_size_mb:.1f}MB", file=sys.stderr)
            return False

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(md, encoding='utf-8')
        return True

    except Exception as e:
        print(f"Exception converting {pdf_path.name}: {e}", file=sys.stderr)
        return False


def update_markdown_path_in_db(paper_id: str, markdown_path: str):
    """Update markdown_path for a paper in SQLite."""
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    try:
        conn.execute("UPDATE papers SET markdown_path = ?, updated_at = datetime('now') WHERE paper_id = ?",
                     (markdown_path, paper_id))
        conn.commit()
    finally:
        conn.close()


def convert_paper(paper: dict, index: int, total: int) -> str:
    """Convert a single paper. Returns 'ok', 'fail', or 'skip'."""
    paper_id = paper["paper_id"]
    title = paper.get("title", "Untitled")[:60]
    file_path = paper.get("file_path", "")

    progress.report(index, total, title, "Converting...")

    if not file_path:
        progress.inc_skip()
        progress.report(index, total, title, "SKIP (no file_path)")
        return "skip"

    pdf_path = PDF_BASE / file_path
    if not pdf_path.exists():
        progress.inc_skip()
        progress.report(index, total, title, f"SKIP (PDF not found: {file_path})")
        return "skip"

    file_size_mb = pdf_path.stat().st_size / (1024 * 1024)
    if file_size_mb > MAX_PDF_SIZE_MB:
        progress.inc_skip()
        progress.report(index, total, title, f"SKIP (too large: {file_size_mb:.0f}MB)")
        return "skip"

    output_path = MARKDOWN_DIR / f"{paper_id}.md"

    if convert_pdf_to_markdown(pdf_path, output_path):
        relative_md_path = f"01_curated/markdown/{paper_id}.md"
        update_markdown_path_in_db(paper_id, relative_md_path)
        progress.inc_success()
        progress.report(index, total, title, "OK")
        return "ok"
    else:
        progress.inc_fail()
        progress.report(index, total, title, "FAIL")
        return "fail"


def main():
    parser = argparse.ArgumentParser(description="Batch convert PDFs to Markdown via Docling")
    parser.add_argument("--resume", action="store_true", help="Skip papers that already have markdown_path")
    parser.add_argument("--limit", type=int, default=None, help="Process only the first N papers")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done without executing")
    parser.add_argument("--workers", type=int, default=4, help="Number of concurrent workers (default: 4)")
    args = parser.parse_args()

    papers = get_papers_from_db()

    if args.resume:
        papers = [p for p in papers if not p.get("markdown_path")]
        print(f"Resume mode: {len(papers)} papers to convert", file=sys.stderr)

    if args.limit:
        papers = papers[:args.limit]
        print(f"Limit mode: processing {len(papers)} papers", file=sys.stderr)

    if args.dry_run:
        print(f"\nDry run — would process {len(papers)} papers:", file=sys.stderr)
        for p in papers:
            print(f"  {p['paper_id'][:30]}... -> 01_curated/markdown/{p['paper_id']}.md", file=sys.stderr)
        return

    MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)

    progress.total = len(papers)
    t0 = time.time()

    with ThreadPoolExecutor(max_workers=args.workers) as executor:
        futures = {}
        for i, paper in enumerate(papers, 1):
            future = executor.submit(convert_paper, paper, i, progress.total)
            futures[future] = paper["paper_id"]

        for future in as_completed(futures):
            paper_id = futures[future]
            try:
                future.result()
            except Exception as e:
                progress.inc_fail()
                print(f"Exception for {paper_id[:30]}...: {e}", file=sys.stderr)

    s, f, sk = progress.snapshot()
    total_elapsed = time.time() - t0
    print(f"\nDone in {total_elapsed/60:.1f}m! Success: {s}, Failed: {f}, Skipped: {sk}", file=sys.stderr)


if __name__ == "__main__":
    main()
