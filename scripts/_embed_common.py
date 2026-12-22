#!/usr/bin/env python3
"""
Shared embedding utilities for paper embedding scripts.
Used by embed_all_papers.py and embed_new_paper.py.
"""
import json
import os
import time
from pathlib import Path

import psycopg2
import requests

from extract_text import extract_paper_text

# --- Configuration ---
EMBED_BASE = os.getenv("EMBED_BASE_URL", "http://174.1.21.3:8001/v1")
EMBED_MODEL = os.getenv("EMBED_MODEL", "kalm-emb-12b")

DB_HOST = os.getenv("DB_HOST", "174.1.21.3")
DB_PORT = int(os.getenv("DB_PORT", "5432"))
DB_NAME = os.getenv("DB_NAME", "postgres")
DB_USER = os.getenv("DB_USER", "username")
DB_PASS = os.getenv("DB_PASS", "password")

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
DB_PATH = ROOT / "papers.db"

CHUNK_SIZE = 50000


def get_paper_from_db(paper_id: str) -> dict | None:
    """Look up paper metadata from SQLite database."""
    import sqlite3

    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    d = dict(row)
    for field in ("authors", "tags"):
        if isinstance(d.get(field), str):
            try:
                d[field] = json.loads(d[field])
            except (json.JSONDecodeError, TypeError):
                d[field] = []
    return d


def get_embedding(text: str) -> list[float] | None:
    """Get embedding vector from the embedding model API."""
    try:
        resp = requests.post(
            f"{EMBED_BASE}/embeddings",
            headers={"Content-Type": "application/json"},
            json={"model": EMBED_MODEL, "input": text},
            timeout=120,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["data"][0]["embedding"]
    except Exception as e:
        print(f"  Embedding error: {e}", file=__import__("sys").stderr)
        return None


def chunk_embed_average(text: str) -> list[float] | None:
    """Chunk long text, embed each chunk, and average the vectors."""
    if not text:
        return None

    if len(text) <= CHUNK_SIZE:
        return get_embedding(text)

    chunks = [text[i : i + CHUNK_SIZE] for i in range(0, len(text), CHUNK_SIZE)]
    print(f"  Text too long ({len(text)} chars), splitting into {len(chunks)} chunks", file=__import__("sys").stderr)

    vectors = []
    for chunk in chunks:
        vec = get_embedding(chunk)
        if vec:
            vectors.append(vec)
        time.sleep(0.2)

    if not vectors:
        return None

    dim = len(vectors[0])
    avg = [sum(v[i] for v in vectors) / len(vectors) for i in range(dim)]
    return avg


def get_db():
    """Connect to PostgreSQL."""
    return psycopg2.connect(host=DB_HOST, port=DB_PORT, dbname=DB_NAME, user=DB_USER, password=DB_PASS)


def upsert_embedding(conn, paper_id: str, full_text: str, embedding: list[float] | None, abstract_embedding: list[float] | None):
    """Upsert paper embedding into PostgreSQL."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO paper_embeddings (paper_id, full_text, embedding, abstract_embedding, updated_at)
            VALUES (%s, %s, %s, %s, NOW())
            ON CONFLICT (paper_id) DO UPDATE SET
                full_text = EXCLUDED.full_text,
                embedding = EXCLUDED.embedding,
                abstract_embedding = EXCLUDED.abstract_embedding,
                updated_at = NOW()
            """,
            (paper_id, full_text, embedding, abstract_embedding),
        )
    conn.commit()


def get_existing_ids(conn) -> set[str]:
    """Get set of already-embedded paper IDs."""
    with conn.cursor() as cur:
        cur.execute("SELECT paper_id FROM paper_embeddings")
        return {row[0] for row in cur.fetchall()}


# --- FAQ embeddings helpers ---


def ensure_faq_embeddings_table(conn):
    """Create the faq_embeddings table if it doesn't exist."""
    with conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS faq_embeddings (
                chunk_id SERIAL PRIMARY KEY,
                item_id INTEGER NOT NULL,
                question TEXT,
                chunk_text TEXT,
                embedding VECTOR(3840),
                updated_at TIMESTAMP DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_faq_embeddings_item_id
            ON faq_embeddings (item_id)
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS idx_faq_embeddings_vector
            ON faq_embeddings USING ivfflat (embedding vector_l2_ops)
        """)
    conn.commit()


def delete_faq_embeddings(conn):
    """Remove all FAQ embeddings."""
    with conn.cursor() as cur:
        cur.execute("DELETE FROM faq_embeddings")
    conn.commit()


def upsert_faq_embedding(conn, item_id: int, question: str, chunk_text: str, embedding: list[float] | None):
    """Insert a single FAQ chunk embedding."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO faq_embeddings (item_id, question, chunk_text, embedding, updated_at)
            VALUES (%s, %s, %s, %s, NOW())
            """,
            (item_id, question, chunk_text, embedding),
        )
    conn.commit()


def search_faq_embeddings(conn, query_vec: list[float], top_k: int = 20):
    """Return top-k FAQ chunks by L2 distance to query vector."""
    vec_str = "[" + ",".join(str(v) for v in query_vec) + "]"
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT chunk_id, item_id, question, chunk_text, embedding <=> %s::vector AS distance
            FROM faq_embeddings
            WHERE embedding IS NOT NULL
            ORDER BY distance ASC
            LIMIT %s
            """,
            (vec_str, top_k),
        )
        results = []
        for row in cur.fetchall():
            results.append({
                "chunk_id": row[0],
                "item_id": row[1],
                "question": row[2],
                "chunk_text": row[3],
                "distance": float(row[4]),
            })
    return results
