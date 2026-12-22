#!/usr/bin/env python3
"""
Batch convert all PDF papers to Markdown using the MinerU Precision API (v4).

Flow per batch (max 50 files per API request):
  1. POST /api/v4/file-urls/batch   -> batch_id + signed upload URLs
  2. PUT each PDF to its signed URL -> parsing starts automatically
  3. Poll GET /api/v4/extract-results/batch/{batch_id} until done/failed
  4. Download full_zip_url, extract full.md, save as {paper_id}.md
  5. Update markdown_path in papers.db

Requires MINERU_API_TOKEN in .env (get one at https://mineru.net/apiManage).

Usage:
    uv run python scripts/convert_papers_to_markdown_mineru.py                # Convert all
    uv run python scripts/convert_papers_to_markdown_mineru.py --resume       # Skip already-converted
    uv run python scripts/convert_papers_to_markdown_mineru.py --limit 3      # First 3 only
    uv run python scripts/convert_papers_to_markdown_mineru.py --dry-run      # Show what would be done
    uv run python scripts/convert_papers_to_markdown_mineru.py --batch-size 20
    uv run python scripts/convert_papers_to_markdown_mineru.py --ocr          # Force OCR parsing
    uv run python scripts/convert_papers_to_markdown_mineru.py --paper-ids sha256_xxx sha256_yyy
"""
import argparse
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

from mineru_common import (
    IMAGES_DIR,
    MAX_FILES_PER_BATCH,
    MAX_PDF_SIZE_MB,
    MinerUError,
    download_markdown,
    poll_batch,
    require_token,
    submit_batch,
    upload_file,
)

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
PDF_BASE = ROOT / "archive" / "_unsorted" / "Library"
MARKDOWN_DIR = PDF_BASE / "01_curated" / "markdown"
FAILED_LOG = MARKDOWN_DIR / "_failed.json"


def get_papers_from_db():
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT paper_id, title, file_path, markdown_path FROM papers"
    ).fetchall()
    papers = [dict(r) for r in rows]
    conn.close()
    print(f"Loaded {len(papers)} papers from papers.db", file=sys.stderr)
    return papers


def update_markdown_path_in_db(paper_id, markdown_path):
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    try:
        conn.execute(
            "UPDATE papers SET markdown_path = ?, updated_at = datetime('now') WHERE paper_id = ?",
            (markdown_path, paper_id),
        )
        conn.commit()
    finally:
        conn.close()


def submit_paper_batch(batch, force_ocr):
    """Request signed upload URLs for a batch of papers. Returns (batch_id, file_urls)."""
    return submit_batch([p["paper_id"] for p in batch], force_ocr)


def upload_files(batch, file_urls):
    """PUT each PDF to its signed upload URL."""
    for paper, url in zip(batch, file_urls):
        pdf_path = PDF_BASE / paper["file_path"]
        upload_file(pdf_path, url)
        print(f"  uploaded {paper['paper_id'][:24]}... ({pdf_path.stat().st_size // 1024} KB)",
              file=sys.stderr)


def _print_poll(states):
    print(f"  poll: {json.dumps(states)}", file=sys.stderr)


def download_and_save(result, paper):
    """Download the result zip and save full.md. Returns 'ok' or 'fail'."""
    paper_id = paper["paper_id"]
    try:
        md = download_markdown(result["full_zip_url"])
    except MinerUError as e:
        print(f"  FAIL download {paper_id[:24]}: {e}", file=sys.stderr)
        return "fail"
    if not md or not md.strip():
        print(f"  FAIL {paper_id[:24]}: no markdown found in result zip", file=sys.stderr)
        return "fail"
    output_path = MARKDOWN_DIR / f"{paper_id}.md"
    output_path.write_text(md, encoding="utf-8")
    update_markdown_path_in_db(paper_id, f"01_curated/markdown/{paper_id}.md")
    print(f"  OK {paper_id[:24]}... -> {len(md) // 1024} KB markdown", file=sys.stderr)
    return "ok"


def record_failures(failures):
    """Append failed papers to _failed.json for later inspection/retry."""
    if not failures:
        return
    existing = []
    if FAILED_LOG.exists():
        try:
            existing = json.loads(FAILED_LOG.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing = []
    existing.extend(failures)
    FAILED_LOG.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description="Batch convert PDFs to Markdown via MinerU API")
    parser.add_argument("--resume", action="store_true",
                        help="Skip papers that already have markdown_path")
    parser.add_argument("--limit", type=int, default=None,
                        help="Process only the first N papers")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be done without calling the API")
    parser.add_argument("--batch-size", type=int, default=MAX_FILES_PER_BATCH,
                        help=f"Files per API batch request (max {MAX_FILES_PER_BATCH})")
    parser.add_argument("--ocr", action="store_true",
                        help="Force OCR-based parsing (is_ocr=true)")
    parser.add_argument("--paper-ids", nargs="+", default=None,
                        help="Convert only these paper_ids (implies no resume filter)")
    parser.add_argument("--reconvert-images", action="store_true",
                        help="Re-convert papers whose markdown contains image refs "
                             "and whose images are missing")
    parser.add_argument("--delay", type=int, default=0,
                        help="Seconds to sleep between batch submissions "
                             "(helps avoid MinerU API rate limits)")
    args = parser.parse_args()

    try:
        require_token()
    except MinerUError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    args.batch_size = min(args.batch_size, MAX_FILES_PER_BATCH)

    papers = get_papers_from_db()

    if args.paper_ids:
        wanted = set(args.paper_ids)
        papers = [p for p in papers if p["paper_id"] in wanted]
        missing_ids = wanted - {p["paper_id"] for p in papers}
        if missing_ids:
            print(f"WARNING: paper_ids not found in DB: {sorted(missing_ids)}", file=sys.stderr)

    # Filter to papers whose PDF exists on disk
    available = []
    skipped_missing = 0
    for p in papers:
        if not p.get("file_path") or not (PDF_BASE / p["file_path"]).exists():
            skipped_missing += 1
            continue
        size_mb = (PDF_BASE / p["file_path"]).stat().st_size / (1024 * 1024)
        if size_mb > MAX_PDF_SIZE_MB:
            print(f"  SKIP {p['paper_id'][:24]}: {size_mb:.0f}MB over {MAX_PDF_SIZE_MB}MB API limit",
                  file=sys.stderr)
            skipped_missing += 1
            continue
        available.append(p)

    if args.resume and not args.paper_ids:
        available = [p for p in available if not p.get("markdown_path")]
        print(f"Resume mode: {len(available)} papers to convert "
              f"({skipped_missing} skipped: missing PDF)", file=sys.stderr)

    if args.reconvert_images and not args.paper_ids:
        image_ref_re = re.compile(r"!\[.*?\]\(images/([0-9a-f]{64}\.[a-z0-9]+)\)")
        reconverts = []
        for p in available:
            md_file = MARKDOWN_DIR / f"{p['paper_id']}.md"
            if not md_file.exists():
                continue
            text = md_file.read_text(encoding="utf-8", errors="ignore")
            refs = image_ref_re.findall(text)
            if not refs:
                continue
            missing = [r for r in refs if not (IMAGES_DIR / r).exists()]
            if missing:
                reconverts.append(p)
        available = reconverts
        print(f"Reconvert-images mode: {len(available)} papers with missing images to re-convert",
              file=sys.stderr)

    if args.limit:
        available = available[:args.limit]
        print(f"Limit mode: processing {len(available)} papers", file=sys.stderr)

    if args.dry_run:
        print(f"\nDry run — would convert {len(available)} papers via MinerU "
              f"in batches of {args.batch_size}:", file=sys.stderr)
        for p in available:
            print(f"  {p['paper_id'][:40]}  {(p.get('title') or 'Untitled')[:60]}",
                  file=sys.stderr)
        return

    MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)

    total_ok = total_fail = 0
    failures = []
    t0 = time.time()
    batches = [available[i:i + args.batch_size]
               for i in range(0, len(available), args.batch_size)]

    for bi, batch in enumerate(batches, 1):
        if bi > 1 and args.delay > 0:
            print(f"  sleeping {args.delay}s before next batch ...", file=sys.stderr)
            time.sleep(args.delay)
        print(f"\n=== Batch {bi}/{len(batches)}: {len(batch)} files ===", file=sys.stderr)
        try:
            batch_id, file_urls = submit_paper_batch(batch, args.ocr)
            print(f"  batch_id: {batch_id}", file=sys.stderr)
            upload_files(batch, file_urls)
            results = poll_batch(batch_id, _print_poll)
        except Exception as e:
            print(f"  BATCH ERROR: {e}", file=sys.stderr)
            for p in batch:
                failures.append({"paper_id": p["paper_id"], "title": p.get("title"),
                                 "error": str(e)})
                total_fail += 1
            continue

        by_data_id = {r.get("data_id"): r for r in results}
        for paper in batch:
            result = by_data_id.get(paper["paper_id"])
            if not result:
                print(f"  FAIL {paper['paper_id'][:24]}: missing from batch results",
                      file=sys.stderr)
                failures.append({"paper_id": paper["paper_id"], "title": paper.get("title"),
                                 "error": "missing from batch results"})
                total_fail += 1
                continue
            if result["state"] == "failed":
                err = result.get("err_msg", "unknown")
                print(f"  FAIL {paper['paper_id'][:24]}: {err}", file=sys.stderr)
                failures.append({"paper_id": paper["paper_id"], "title": paper.get("title"),
                                 "error": err})
                total_fail += 1
                continue
            status = download_and_save(result, paper)
            if status == "ok":
                total_ok += 1
            else:
                failures.append({"paper_id": paper["paper_id"],
                                 "title": paper.get("title"),
                                 "error": "zip download/extract failed"})
                total_fail += 1

    record_failures(failures)
    elapsed = (time.time() - t0) / 60
    print(f"\nDone in {elapsed:.1f}m! Success: {total_ok}, Failed: {total_fail}, "
          f"Skipped (missing PDF): {skipped_missing}", file=sys.stderr)
    if failures:
        print(f"Failures logged to {FAILED_LOG}", file=sys.stderr)


if __name__ == "__main__":
    main()
