#!/usr/bin/env python3
"""
Shared MinerU Precision API (v4) helpers.

Used by scripts/convert_papers_to_markdown_mineru.py (batch) and
backend.py (single-file admin conversion).

Requires MINERU_API_TOKEN in .env (get one at https://mineru.net/apiManage).
API docs: https://mineru.net/apiManage/docs
"""
import io
import os
import re
import time
import zipfile
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent

API_BASE = "https://mineru.net/api/v4"
MAX_FILES_PER_BATCH = 50          # API hard limit: "单次申请链接不能超过 50 个"
MAX_PDF_SIZE_MB = 200             # API limit
POLL_INTERVAL_S = 15
BATCH_TIMEOUT_S = 3600            # 1h per batch before giving up
UPLOAD_TIMEOUT_S = 600

# Shared flat images dir: markdown files reference images relatively as
# "images/<hash>.jpg", so they must live in an "images/" folder next to the
# .md files. Filenames are content hashes, so a single shared dir is safe.
MARKDOWN_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "markdown"
IMAGES_DIR = MARKDOWN_DIR / "images"

load_dotenv(ROOT / ".env")
TOKEN = os.environ.get("MINERU_API_TOKEN", "")


class MinerUError(RuntimeError):
    pass


def headers():
    return {
        "Authorization": f"Bearer {TOKEN}",
        "Content-Type": "application/json",
    }


def require_token():
    if not TOKEN:
        raise MinerUError("MINERU_API_TOKEN not set. Add it to .env "
                          "(get one at https://mineru.net/apiManage)")


def api_post(path, payload):
    resp = requests.post(f"{API_BASE}{path}", headers=headers(), json=payload, timeout=60)
    resp.raise_for_status()
    body = resp.json()
    if body.get("code") != 0:
        raise MinerUError(f"MinerU API error on {path}: {body.get('code')} {body.get('msg')} "
                          f"(trace_id={body.get('trace_id')})")
    return body["data"]


def api_get(path):
    resp = requests.get(f"{API_BASE}{path}", headers=headers(), timeout=60)
    resp.raise_for_status()
    body = resp.json()
    if body.get("code") != 0:
        raise MinerUError(f"MinerU API error on {path}: {body.get('code')} {body.get('msg')} "
                          f"(trace_id={body.get('trace_id')})")
    return body["data"]


def submit_batch(paper_ids, force_ocr=False):
    """Request signed upload URLs. Returns (batch_id, file_urls)."""
    files = []
    for pid in paper_ids:
        f = {"name": f"{pid}.pdf", "data_id": pid}
        if force_ocr:
            f["is_ocr"] = True
        files.append(f)
    data = api_post("/file-urls/batch", {
        "enable_formula": True,
        "enable_table": True,
        "language": "ch",
        "files": files,
    })
    return data["batch_id"], data["file_urls"]


def upload_file(pdf_path, url):
    """PUT a PDF to its signed upload URL. No Content-Type header per API docs."""
    with open(pdf_path, "rb") as f:
        resp = requests.put(url, data=f, timeout=UPLOAD_TIMEOUT_S)
    if resp.status_code != 200:
        raise MinerUError(f"Upload failed for {Path(pdf_path).name}: "
                          f"HTTP {resp.status_code} {resp.text[:200]}")


def poll_batch(batch_id, on_progress=None):
    """Poll until every file in the batch is done or failed. Returns extract_result list."""
    deadline = time.time() + BATCH_TIMEOUT_S
    while True:
        data = api_get(f"/extract-results/batch/{batch_id}")
        results = data["extract_result"]
        if on_progress:
            states = {}
            for r in results:
                states[r["state"]] = states.get(r["state"], 0) + 1
            on_progress(states)
        if all(r["state"] in ("done", "failed") for r in results):
            return results
        if time.time() > deadline:
            raise MinerUError(f"Batch {batch_id} not finished after {BATCH_TIMEOUT_S}s")
        time.sleep(POLL_INTERVAL_S)


def extract_markdown_from_zip(zip_bytes):
    """Pull full.md out of a MinerU result zip. Returns markdown str or None."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        # MinerU zips nest files under a folder; find the full.md entry
        md_names = [n for n in zf.namelist() if n.endswith("full.md")]
        if not md_names:
            # fallback: any .md file
            md_names = [n for n in zf.namelist() if n.endswith(".md")]
        if not md_names:
            return None
        # prefer the shallowest full.md
        md_names.sort(key=len)
        return zf.read(md_names[0]).decode("utf-8", errors="replace")


# MinerU image filenames are content hashes; accept them anywhere in the zip.
_IMAGE_ENTRY_RE = re.compile(r"^[0-9a-f]{64}\.(jpg|jpeg|png|gif|webp|svg)$")


def extract_images_from_zip(zip_bytes, images_dir=IMAGES_DIR):
    """Save image entries from a MinerU result zip into the shared images dir.

    Handles both the usual top-level `images/<hash>.jpg` layout and nested
    layouts produced by chunked/batch conversions (e.g. `{data_id}/images/`).
    Without this, the "images/<hash>.jpg" refs in full.md are dead links.
    Returns the number of image entries found.
    """
    images_dir = Path(images_dir)
    images_dir.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        for name in zf.namelist():
            if name.endswith("/"):
                continue
            basename = Path(name).name
            if not _IMAGE_ENTRY_RE.fullmatch(basename):
                continue
            target = images_dir / basename
            if not target.exists():
                target.write_bytes(zf.read(name))
            n += 1
    return n


def download_markdown(full_zip_url, images_dir=IMAGES_DIR):
    """Download a result zip and return its markdown, or None.

    Also extracts the zip's images/ folder into images_dir (the shared dir
    served next to the markdown files) so image refs in the markdown resolve.
    Pass images_dir=None to skip image extraction."""
    resp = requests.get(full_zip_url, timeout=300)
    if resp.status_code != 200:
        raise MinerUError(f"Zip download failed: HTTP {resp.status_code}")
    if images_dir is not None:
        extract_images_from_zip(resp.content, images_dir)
    return extract_markdown_from_zip(resp.content)


def convert_single_pdf(pdf_path, paper_id, force_ocr=False, on_progress=None):
    """Convert one PDF to Markdown via MinerU. Returns markdown str.

    Raises MinerUError on any failure.
    """
    require_token()
    batch_id, file_urls = submit_batch([paper_id], force_ocr)
    upload_file(pdf_path, file_urls[0])
    results = poll_batch(batch_id, on_progress)
    result = next((r for r in results if r.get("data_id") == paper_id), None)
    if not result:
        raise MinerUError("paper missing from batch results")
    if result["state"] == "failed":
        raise MinerUError(f"MinerU parse failed: {result.get('err_msg', 'unknown')}")
    md = download_markdown(result["full_zip_url"])
    if not md or not md.strip():
        raise MinerUError("no markdown found in result zip")
    return md
