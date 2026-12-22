#!/usr/bin/env python3
"""Build or rebuild FAQ embeddings in pgvector.

Usage: uv run python scripts/faq_embed.py [--clean]
"""
import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from faq_parser import load_faq_items, FAQ_MD_PATH
from scripts._embed_common import (
    get_db,
    ensure_faq_embeddings_table,
    delete_faq_embeddings,
    upsert_faq_embedding,
    chunk_embed_average,
)


def main():
    parser = argparse.ArgumentParser(description="Build or rebuild FAQ embeddings")
    parser.add_argument("--clean", action="store_true", help="Delete existing embeddings first")
    args = parser.parse_args()

    if not FAQ_MD_PATH.exists():
        print(f"Error: FAQ markdown not found at {FAQ_MD_PATH}", file=sys.stderr)
        sys.exit(1)

    items = load_faq_items()
    if not items:
        print("Error: no FAQ items found", file=sys.stderr)
        sys.exit(1)

    print(f"Loaded {len(items)} FAQ items")

    try:
        conn = get_db()
    except Exception as e:
        print(f"Error connecting to DB: {e}", file=sys.stderr)
        sys.exit(1)

    ensure_faq_embeddings_table(conn)

    if args.clean:
        delete_faq_embeddings(conn)
        print("Deleted existing FAQ embeddings")

    for item in items:
        item_id = item["id"]
        question = item["question"]
        answer = item.get("answer_markdown", "")
        text_to_embed = f"Question: {question}\n\nAnswer: {answer}"
        embedding = chunk_embed_average(text_to_embed)
        if embedding:
            upsert_faq_embedding(conn, item_id, question, answer, embedding)
            print(f"  Embedded item {item_id}: {question[:60]}...")
        else:
            print(f"  Skipped item {item_id}: embedding failed", file=sys.stderr)

    conn.close()
    print("FAQ embeddings done")


if __name__ == "__main__":
    main()
