#!/usr/bin/env python3
"""
Convert oversized PDFs (>200 pages or >200MB, over MinerU API limits) by
splitting them into page-range chunks locally, converting each chunk via
MinerU, and merging the markdown parts in order.

Targets papers recorded in 01_curated/markdown/_failed.json plus any paper
whose PDF exceeds the size limit and has no markdown_path yet.

Usage:
    uv run python scripts/convert_oversized_mineru.py            # all oversized
    uv run python scripts/convert_oversized_mineru.py --paper-ids sha256_xxx
    uv run python scripts/convert_oversized_mineru.py --dry-run
"""
import argparse
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import warnings
from pathlib import Path

from pypdf import PdfReader, PdfWriter

from mineru_common import (
    IMAGES_DIR,
    MAX_PDF_SIZE_MB,
    MinerUError,
    download_markdown,
    poll_batch,
    require_token,
    submit_batch,
    upload_file,
)

warnings.filterwarnings("ignore")

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
PDF_BASE = ROOT / "archive" / "_unsorted" / "Library"
MARKDOWN_DIR = PDF_BASE / "01_curated" / "markdown"
FAILED_LOG = MARKDOWN_DIR / "_failed.json"

CHUNK_PAGES = 150                 # stay safely under the 200-page API limit
CHUNK_MAX_MB = 180                # stay safely under the 200MB API limit
MAX_API_PAGES = 200


def log(msg):
    print(msg, file=sys.stderr)


def get_papers_from_db():
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT paper_id, title, file_path, markdown_path FROM papers").fetchall()
    conn.close()
    return [dict(r) for r in rows]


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


def find_oversized_papers(papers):
    """Papers without markdown whose PDF exceeds MinerU page/size limits."""
    oversized = {}
    # from _failed.json (page-limit failures)
    if FAILED_LOG.exists():
        try:
            for f in json.loads(FAILED_LOG.read_text(encoding="utf-8")):
                if "pages exceeds limit" in (f.get("error") or ""):
                    oversized[f["paper_id"]] = True
        except json.JSONDecodeError:
            pass
    # from disk scan (size-limit skips + still-unconverted)
    for p in papers:
        if p.get("markdown_path") or not p.get("file_path"):
            continue
        pdf = PDF_BASE / p["file_path"]
        if not pdf.exists():
            continue
        size_mb = pdf.stat().st_size / (1024 * 1024)
        if size_mb > MAX_PDF_SIZE_MB or p["paper_id"] in oversized:
            oversized[p["paper_id"]] = True
    return [p for p in papers if p["paper_id"] in oversized]


def split_pdf(pdf_path, paper_id, work_dir):
    """Split a PDF into chunk files of <=CHUNK_PAGES pages and <=CHUNK_MAX_MB.
    Returns list of (part_name, chunk_path)."""
    reader = PdfReader(str(pdf_path))
    total = len(reader.pages)
    chunks = []
    start = 0
    part = 1
    while start < total:
        end = min(start + CHUNK_PAGES, total)
        # shrink the range until the chunk file is small enough
        while True:
            writer = PdfWriter()
            for i in range(start, end):
                writer.add_page(reader.pages[i])
            part_name = f"{paper_id}__part{part:02d}"
            chunk_path = work_dir / f"{part_name}.pdf"
            with open(chunk_path, "wb") as f:
                writer.write(f)
            size_mb = chunk_path.stat().st_size / (1024 * 1024)
            if size_mb <= CHUNK_MAX_MB or end - start <= 10:
                break
            chunk_path.unlink()
            end = start + max(10, (end - start) // 2)
        chunks.append((part_name, chunk_path))
        log(f"  {part_name}: pages {start + 1}-{end} "
            f"({chunk_path.stat().st_size / (1024 * 1024):.0f} MB)")
        start = end
        part += 1
    return chunks


def _print_poll(states):
    log(f"  poll: {json.dumps(states)}")


_IMAGE_REF_RE = re.compile(r"!\[.*?\]\(images/([0-9a-f]{64}\.[a-z0-9]+)\)")


def _verify_images(md_text):
    """Return the list of referenced image filenames missing from disk."""
    refs = set(_IMAGE_REF_RE.findall(md_text))
    missing = [r for r in refs if not (IMAGES_DIR / r).is_file()]
    return sorted(missing)


def main():
    parser = argparse.ArgumentParser(description="Convert oversized PDFs via MinerU split+merge")
    parser.add_argument("--paper-ids", nargs="+", default=None,
                        help="Convert only these paper_ids")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    require_token()

    papers = get_papers_from_db()
    if args.paper_ids:
        wanted = set(args.paper_ids)
        selected = [p for p in papers if p["paper_id"] in wanted and p.get("file_path")]
        not_found = wanted - {p["paper_id"] for p in selected}
        if not_found:
            log(f"WARNING: paper_ids not found in DB or have no PDF: {sorted(not_found)}")
        oversized = selected
    else:
        oversized = find_oversized_papers(papers)

    if not oversized:
        log("No oversized papers to convert.")
        return

    log(f"Oversized papers to convert: {len(oversized)}")
    for p in oversized:
        log(f"  {p['paper_id'][:30]}  {(p.get('title') or '')[:60]}")

    if args.dry_run:
        return

    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        work_dir = Path(tmp)
        # 1. split all oversized PDFs into chunks
        paper_chunks = {}   # paper_id -> [part_name]
        chunk_files = {}    # part_name -> path
        for p in oversized:
            pdf_path = PDF_BASE / p["file_path"]
            log(f"\nSplitting {(p.get('title') or '')[:60]} ...")
            chunks = split_pdf(pdf_path, p["paper_id"], work_dir)
            paper_chunks[p["paper_id"]] = [name for name, _ in chunks]
            chunk_files.update(dict(chunks))

        # 2. submit all chunks in one MinerU batch
        part_names = list(chunk_files.keys())
        log(f"\nSubmitting {len(part_names)} chunks to MinerU ...")
        batch_id, file_urls = submit_batch(part_names)
        log(f"  batch_id: {batch_id}")
        for name, url in zip(part_names, file_urls):
            upload_file(chunk_files[name], url)
            log(f"  uploaded {name[-40:]}")
        results = poll_batch(batch_id, _print_poll)
        by_data_id = {r.get("data_id"): r for r in results}

        # 3. download parts and merge per paper
        ok = fail = 0
        for p in oversized:
            pid = p["paper_id"]
            parts = []
            failed_part = None
            for name in paper_chunks[pid]:
                r = by_data_id.get(name)
                if not r or r["state"] != "done":
                    failed_part = (name, (r or {}).get("err_msg", "missing from results"))
                    break
                try:
                    md = download_markdown(r["full_zip_url"])
                except MinerUError as e:
                    failed_part = (name, str(e))
                    break
                if not md or not md.strip():
                    failed_part = (name, "empty markdown")
                    break
                parts.append(md.strip())
            if failed_part:
                log(f"  FAIL {pid[:30]}: part {failed_part[0]}: {failed_part[1]}")
                fail += 1
                continue
            merged = "\n\n".join(parts)
            out = MARKDOWN_DIR / f"{pid}.md"
            backup = out.with_suffix(".md.bak")
            if out.exists():
                shutil.copy2(out, backup)
            out.write_text(merged, encoding="utf-8")
            update_markdown_path_in_db(pid, f"01_curated/markdown/{pid}.md")
            missing_images = _verify_images(merged)
            if missing_images:
                log(f"  WARN {pid[:30]}... -> {len(merged) // 1024} KB "
                    f"({len(parts)} parts merged, {len(missing_images)} images missing)")
            else:
                log(f"  OK {pid[:30]}... -> {len(merged) // 1024} KB "
                    f"({len(parts)} parts merged, all images present)")
            ok += 1

    log(f"\nDone in {(time.time() - t0) / 60:.1f}m! Success: {ok}, Failed: {fail}")


if __name__ == "__main__":
    main()
