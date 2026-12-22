#!/usr/bin/env python3
"""
Use the configured LLM to clean/prettify the full_text of all papers (or one paper).

Stores the cleaned text back to SQLite papers.full_text and optionally syncs it to
PostgreSQL paper_embeddings.full_text without regenerating embedding vectors.

Usage:
    uv run python scripts/prettify_full_text.py
    uv run python scripts/prettify_full_text.py --paper-id sha256_...
    uv run python scripts/prettify_full_text.py --no-pg
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

# Allow imports from the project root when this script is run directly.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from extract_text import clean_text_with_llm
from _embed_common import DB_PATH, get_db


def update_pg_full_text(conn, paper_id: str, full_text: str) -> None:
    """Update only the full_text column in PostgreSQL (do not touch vectors)."""
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE paper_embeddings
            SET full_text = %s, updated_at = NOW()
            WHERE paper_id = %s
            """,
            (full_text, paper_id),
        )
        if cur.rowcount == 0:
            # No existing embedding row; create a stub so search snippets stay in sync.
            cur.execute(
                """
                INSERT INTO paper_embeddings (paper_id, full_text, updated_at)
                VALUES (%s, %s, NOW())
                ON CONFLICT (paper_id) DO UPDATE SET
                    full_text = EXCLUDED.full_text,
                    updated_at = NOW()
                """,
                (paper_id, full_text),
            )
    conn.commit()


def main():
    parser = argparse.ArgumentParser(description="Prettify paper full_text with the configured LLM")
    parser.add_argument("--paper-id", help="Clean only a single paper")
    parser.add_argument("--no-pg", action="store_true", help="Do not sync cleaned text to PostgreSQL")
    args = parser.parse_args()

    # Connect to PostgreSQL unless disabled
    pg_conn = None
    if not args.no_pg:
        try:
            pg_conn = get_db()
            print("Connected to PostgreSQL", file=sys.stderr)
        except Exception as e:
            print(f"Warning: could not connect to PostgreSQL: {e}", file=sys.stderr)

    # Connect to SQLite
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row

    if args.paper_id:
        row = conn.execute(
            "SELECT paper_id, full_text FROM papers WHERE paper_id = ?",
            (args.paper_id,),
        ).fetchone()
        rows = [row] if row else []
    else:
        rows = conn.execute(
            "SELECT paper_id, full_text FROM papers WHERE full_text IS NOT NULL AND length(full_text) > 0"
        ).fetchall()

    print(f"Papers to clean: {len(rows)}", file=sys.stderr)

    updated = 0
    errors = 0
    skipped = 0

    for idx, row in enumerate(rows, 1):
        paper_id = row["paper_id"]
        original = row["full_text"]
        print(
            f"[{idx}/{len(rows)}] Cleaning {paper_id[:30]}... "
            f"({len(original)} chars)",
            file=sys.stderr,
        )

        try:
            t0 = time.time()
            cleaned = clean_text_with_llm(original)
            elapsed = time.time() - t0

            if not cleaned:
                skipped += 1
                print(f"       SKIPPED: LLM returned empty text", file=sys.stderr)
                continue

            conn.execute(
                "UPDATE papers SET full_text = ?, updated_at = datetime('now') WHERE paper_id = ?",
                (cleaned, paper_id),
            )
            conn.commit()

            if pg_conn:
                try:
                    update_pg_full_text(pg_conn, paper_id, cleaned)
                except Exception as e:
                    print(f"       PG sync warning: {e}", file=sys.stderr)

            print(
                f"       -> {len(cleaned)} chars in {elapsed:.1f}s",
                file=sys.stderr,
            )
            updated += 1

        except Exception as e:
            errors += 1
            print(f"       ERROR: {e}", file=sys.stderr)

        time.sleep(0.2)

    conn.close()
    if pg_conn:
        pg_conn.close()

    print(
        f"\nDone. Cleaned: {updated}, Skipped: {skipped}, Errors: {errors}",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
