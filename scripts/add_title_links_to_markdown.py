#!/usr/bin/env python3
"""
Prepend a hyperlinked paper title to the top of every converted Markdown file.

Each 01_curated/markdown/{paper_id}.md gets a first line:

    # [Paper Title](http://223.108.218.44:53003/papers/{paper_id}.html)

pointing at the paper's viewable HTML page (not the download endpoint),
so RAG chunks containing the header carry a clickable source link.
The title comes from papers.db (extraction first lines are unreliable:
189/357 files do not start with a proper title heading).

Idempotent: files already carrying the link line are skipped; files with
the older /api/papers/{id}/html download link are upgraded in place.

Usage:
    uv run python scripts/add_title_links_to_markdown.py           # all files
    uv run python scripts/add_title_links_to_markdown.py --dry-run
"""
import argparse
import sqlite3
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
MARKDOWN_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "markdown"

BASE_URL = "http://223.108.218.44:53003"


def log(msg):
    print(msg, file=sys.stderr)


def get_titles_from_db():
    conn = sqlite3.connect(str(ROOT / "papers.db"))
    rows = conn.execute("SELECT paper_id, title FROM papers").fetchall()
    conn.close()
    return {pid: title for pid, title in rows}


def sanitize_link_text(title):
    """Make a title safe for markdown link text (no unbalanced brackets)."""
    return title.replace("[", "(").replace("]", ")").replace("\n", " ").strip()


def main():
    parser = argparse.ArgumentParser(description="Prepend hyperlinked title to markdown files")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    titles = get_titles_from_db()
    md_files = sorted(MARKDOWN_DIR.glob("sha256_*.md"))
    log(f"Found {len(md_files)} markdown files")

    updated = skipped = missing_db = 0
    for md_path in md_files:
        paper_id = md_path.stem
        title = titles.get(paper_id)
        if title is None:
            log(f"  SKIP {paper_id[:30]}: not in DB")
            missing_db += 1
            continue
        link_text = sanitize_link_text(title) or paper_id
        link_line = f"# [{link_text}]({BASE_URL}/papers/{paper_id}.html)"

        text = md_path.read_text(encoding="utf-8")
        first_line = text.split("\n", 1)[0]
        # idempotency: already prepended with the page URL?
        if first_line.startswith("# [") and f"/papers/{paper_id}.html" in first_line:
            skipped += 1
            continue
        # upgrade: first line is our older download-endpoint link
        if first_line.startswith("# [") and f"/api/papers/{paper_id}/html" in first_line:
            if args.dry_run:
                log(f"  would upgrade -> {link_line[:100]}")
                updated += 1
                continue
            md_path.write_text(f"{link_line}\n{text[len(first_line) + 1:]}", encoding="utf-8")
            updated += 1
            continue

        if args.dry_run:
            log(f"  would prepend -> {link_line[:100]}")
            updated += 1
            continue

        md_path.write_text(f"{link_line}\n\n{text}", encoding="utf-8")
        updated += 1

    log(f"\nDone! Updated: {updated}, Already linked: {skipped}, Not in DB: {missing_db}")


if __name__ == "__main__":
    main()
