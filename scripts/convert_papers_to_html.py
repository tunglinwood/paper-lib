#!/usr/bin/env python3
"""
Batch convert all PDF papers to HTML using the native pdf2htmlEX binary
with the customized Paper Library manifest.

Each paper's HTML is stored in archive/_unsorted/Library/01_curated/html/{paper_id}.html
and the html_path field in papers.db is updated accordingly.

Uses concurrent workers via ThreadPoolExecutor for fast conversion.

Usage:
    uv run python scripts/convert_papers_to_html.py           # Convert all
    uv run python scripts/convert_papers_to_html.py --resume  # Skip already-converted
    uv run python scripts/convert_papers_to_html.py --limit 3 # Convert first 3 only
    uv run python scripts/convert_papers_to_html.py --dry-run # Show what would be done
    uv run python scripts/convert_papers_to_html.py --workers 8   # Use 8 workers
"""
import argparse
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
PDF_BASE = ROOT / "archive" / "_unsorted" / "Library"
HTML_DIR = PDF_BASE / "01_curated" / "html"
PDF2HTMLEX_DATA_DIR = ROOT / "pdf2htmlEX-template"

PDF2HTMLEX_FLAGS = [
    "--data-dir", str(PDF2HTMLEX_DATA_DIR.resolve()),
    "--embed-css", "1",
    "--embed-font", "1",
    "--embed-image", "1",
    "--embed-javascript", "1",
    "--embed-outline", "1",
    "--zoom", "1.3",
    "--fit-width", "1024",
]

MAX_PDF_SIZE_MB = 100
MAX_HTML_SIZE_MB = 50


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


def check_pdf2htmlEX():
    """Verify native pdf2htmlEX binary is available."""
    binary = shutil.which("pdf2htmlEX")
    if not binary:
        print("ERROR: pdf2htmlEX binary not found in PATH.", file=sys.stderr)
        sys.exit(1)
    result = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=10)
    if result.returncode != 0:
        print(f"ERROR: pdf2htmlEX --version failed:\n{result.stderr}", file=sys.stderr)
        sys.exit(1)
    print(f"pdf2htmlEX available: {binary}", file=sys.stderr)
    print(result.stdout.strip(), file=sys.stderr)


def get_papers_from_db():
    """Load all papers from SQLite."""
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT paper_id, title, file_path, html_path FROM papers").fetchall()
    papers = [dict(r) for r in rows]
    conn.close()
    print(f"Loaded {len(papers)} papers from papers.db", file=sys.stderr)
    return papers


def convert_pdf_to_html(pdf_path: Path, output_path: Path) -> bool:
    """Run native pdf2htmlEX to convert PDF to HTML with embedded resources.

    Uses a per-call temp directory to avoid file collisions when running
    multiple conversions in parallel (pdf2htmlEX writes CSS/fonts to the
    working directory).
    """
    if not pdf_path.exists():
        return False

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_pdf = Path(tmpdir) / pdf_path.name
        shutil.copy2(pdf_path, tmp_pdf)

        cmd = [
            "pdf2htmlEX",
            *PDF2HTMLEX_FLAGS,
            str(tmp_pdf.name),
        ]

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=tmpdir)
            if result.returncode != 0:
                print(f"pdf2htmlEX failed for {pdf_path.name}: {result.stderr[:500]}", file=sys.stderr)
                return False

            generated = Path(tmpdir) / tmp_pdf.name.replace(".pdf", ".html")
            if not generated.exists():
                print(f"No HTML output for {pdf_path.name}", file=sys.stderr)
                return False

            # Skip oversized HTML output
            html_size_mb = generated.stat().st_size / (1024 * 1024)
            if html_size_mb > MAX_HTML_SIZE_MB:
                print(f"HTML too large for {pdf_path.name}: {html_size_mb:.1f}MB", file=sys.stderr)
                return False

            output_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(generated), str(output_path))

            return True

        except subprocess.TimeoutExpired:
            print(f"Timeout converting {pdf_path.name}", file=sys.stderr)
            return False
        except Exception as e:
            print(f"Exception converting {pdf_path.name}: {e}", file=sys.stderr)
            return False


def update_html_path_in_db(paper_id: str, html_path: str):
    """Update html_path for a paper in SQLite."""
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    try:
        conn.execute("UPDATE papers SET html_path = ?, updated_at = datetime('now') WHERE paper_id = ?",
                     (html_path, paper_id))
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

    # Skip very large PDFs
    file_size_mb = pdf_path.stat().st_size / (1024 * 1024)
    if file_size_mb > MAX_PDF_SIZE_MB:
        progress.inc_skip()
        progress.report(index, total, title, f"SKIP (too large: {file_size_mb:.0f}MB)")
        return "skip"

    output_path = HTML_DIR / f"{paper_id}.html"

    if convert_pdf_to_html(pdf_path, output_path):
        relative_html_path = f"01_curated/html/{paper_id}.html"
        update_html_path_in_db(paper_id, relative_html_path)
        progress.inc_success()
        progress.report(index, total, title, "OK")
        return "ok"
    else:
        progress.inc_fail()
        progress.report(index, total, title, "FAIL")
        return "fail"


def main():
    parser = argparse.ArgumentParser(description="Batch convert PDFs to HTML via native pdf2htmlEX")
    parser.add_argument("--resume", action="store_true", help="Skip papers that already have html_path")
    parser.add_argument("--limit", type=int, default=None, help="Process only the first N papers")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be done without executing")
    parser.add_argument("--workers", type=int, default=8, help="Number of concurrent workers (default: 8)")
    args = parser.parse_args()

    check_pdf2htmlEX()
    papers = get_papers_from_db()

    # Filter papers that already have html_path (resume mode)
    if args.resume:
        papers = [p for p in papers if not p.get("html_path")]
        print(f"Resume mode: {len(papers)} papers to convert", file=sys.stderr)

    # Apply limit
    if args.limit:
        papers = papers[:args.limit]
        print(f"Limit mode: processing {len(papers)} papers", file=sys.stderr)

    # Dry run
    if args.dry_run:
        print(f"\nDry run — would process {len(papers)} papers:", file=sys.stderr)
        for p in papers:
            print(f"  {p['paper_id'][:30]}... -> 01_curated/html/{p['paper_id']}.html", file=sys.stderr)
        return

    # Ensure HTML output directory exists
    HTML_DIR.mkdir(parents=True, exist_ok=True)

    progress.total = len(papers)
    t0 = time.time()

    # Concurrent conversion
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
