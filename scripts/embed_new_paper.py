#!/usr/bin/env python3
"""
Embed a single paper by paper_id. Used for:
- Auto-triggering after PDF upload
- Manual embedding of individual papers

Usage: uv run python scripts/embed_new_paper.py [--clean] <paper_id>
"""
import argparse
import sqlite3
import sys
from pathlib import Path

# Allow imports from the project root when this script is run directly.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from extract_text import extract_paper_text, clean_text_with_llm

from _embed_common import (
    ROOT,
    DB_PATH,
    get_db,
    get_paper_from_db,
    chunk_embed_average,
    get_embedding,
    upsert_embedding,
)


def main():
    parser = argparse.ArgumentParser(description="Embed a single paper")
    parser.add_argument("--clean", action="store_true", help="Use LLM to clean extracted text before embedding")
    parser.add_argument("paper_id", help="Paper ID to embed")
    args = parser.parse_args()

    paper = get_paper_from_db(args.paper_id)
    if not paper:
        print(f"Error: paper {args.paper_id} not found in database", file=sys.stderr)
        sys.exit(1)

    if not paper.get("file_path"):
        print(f"Error: no file_path for paper {args.paper_id}", file=sys.stderr)
        sys.exit(1)

    print(f"Embedding paper: {paper.get('title', 'Untitled')[:60]}...", file=sys.stderr)

    try:
        conn = get_db()
    except Exception as e:
        print(f"Error connecting to DB: {e}", file=sys.stderr)
        sys.exit(1)

    try:
        full_text = extract_paper_text(paper, prefer_html=True)
        print(f"Extracted {len(full_text)} chars", file=sys.stderr)

        if not full_text:
            upsert_embedding(conn, args.paper_id, "", None, None)
            print("No text extracted, saved empty record", file=sys.stderr)
        else:
            if args.clean:
                full_text = clean_text_with_llm(full_text)
                print(f"Cleaned text: {len(full_text)} chars", file=sys.stderr)

            full_embedding = chunk_embed_average(full_text)
            abstract_embedding = get_embedding(full_text[:5000])
            upsert_embedding(conn, args.paper_id, full_text, full_embedding, abstract_embedding)

            # Also keep SQLite in sync for the API
            local_conn = sqlite3.connect(str(DB_PATH))
            local_conn.execute(
                "UPDATE papers SET full_text = ?, updated_at = datetime('now') WHERE paper_id = ?",
                (full_text, args.paper_id),
            )
            local_conn.commit()
            local_conn.close()

            print("Saved to DB", file=sys.stderr)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        conn.close()
        sys.exit(1)

    conn.close()


if __name__ == "__main__":
    main()
