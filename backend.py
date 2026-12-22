"""Paper Library Backend — FastAPI/Uvicorn with SQLite database."""
import asyncio
import base64
import hashlib
import html
from html.parser import HTMLParser
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Optional

import aiohttp
from dotenv import load_dotenv
from fastapi import FastAPI, Request, UploadFile, File, HTTPException, Query, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse, JSONResponse, Response, StreamingResponse

# TEAM-563: .env 已迁出 webroot（/home/huapad/paper-lib-secrets/.env），
# 避免静态路由闸门一旦回退就再次直出密钥；文件缺失时回退到工作目录查找。
_ENV_FILE = Path(os.environ.get("PAPER_LIB_ENV_FILE", "/home/huapad/paper-lib-secrets/.env"))
load_dotenv(_ENV_FILE if _ENV_FILE.is_file() else None)

from db import get_db, get_auth_db, init_db, row_to_dict
from auth import (
    get_user_by_username,
    verify_password,
    create_access_token,
    create_user,
    get_current_user,
    require_user,
    require_admin,
    ensure_default_admin,
    set_user_admin,
)
import ldap_auth

# MinerU shared helpers (scripts/mineru_common.py)
sys.path.insert(0, str(Path(__file__).parent / "scripts"))
from mineru_common import convert_single_pdf, MinerUError
from extract_text import extract_paper_html_text_spans

# FAQ support
import faq_parser

app = FastAPI()
_allowed_origins = os.getenv("ALLOWED_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in _allowed_origins],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    """Return JSON for any unhandled exception instead of an HTML traceback."""
    import traceback
    traceback.print_exc()
    return JSONResponse(
        status_code=500,
        content={"ok": False, "error": "Internal server error", "detail": str(exc)},
    )


# --- Config ---
ROOT = Path(__file__).parent
UPLOAD_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "original"
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"
CHAT_EXPORT_DIR = ROOT / "chat_exports"
CHAT_EXPORT_PDF_DIR = CHAT_EXPORT_DIR / "pdf"
CHAT_EXPORT_HTML_DIR = CHAT_EXPORT_DIR / "html"
PDF2HTMLEX_DATA_DIR = ROOT / "pdf2htmlEX-template"
DOCKER_IMAGE = "pdf2htmlex/pdf2htmlex:0.18.8.rc2-master-20200820-ubuntu-20.04-x86_64"
FASTGPT_BASE_URL = os.environ.get("FASTGPT_BASE_URL", "http://223.108.218.44:53000")
PAPER_LLM_BASE_URL = os.environ.get("PAPER_LLM_BASE_URL", "http://223.108.218.44:53000/api/v1").rstrip("/")
PAPER_LLM_API_KEY = os.environ.get("PAPER_LLM_API_KEY", "")
PAPER_LLM_MODEL = os.environ.get("PAPER_LLM_MODEL", "gkcharger")
_PAPER_READER_CSS_PATH = ROOT / "src" / "css" / "paper-reader.css"
_PAPER_READER_JS_PATH = ROOT / "src" / "js" / "paper-reader.js"


def _paper_reader_inline_css() -> str:
    """Return inlined paper-reader CSS, falling back to external link on error."""
    try:
        content = _PAPER_READER_CSS_PATH.read_text(encoding="utf-8")
        return f"<style>\n{content}\n</style>"
    except Exception:
        return '<link rel="stylesheet" href="/src/css/paper-reader.css">'


def _paper_reader_inline_js(paper_id: str) -> str:
    """Return inlined paper-reader JS, falling back to external script on error.

    Because the script is inlined into /papers/{id}.html, relative module imports
    would resolve against the paper page URL and 404. We therefore inline i18n.js
    into the same module and strip the import statement.
    """
    try:
        i18n_content = (ROOT / "src" / "js" / "i18n.js").read_text(encoding="utf-8")
        js_content = _PAPER_READER_JS_PATH.read_text(encoding="utf-8")
        # Strip the relative import so i18n.js exports live in the same module.
        js_content = re.sub(
            r"import\s+\{[^}]*\}\s+from\s+['\"]\./i18n\.js['\"]\s*;?\s*\n?",
            "",
            js_content,
            count=1,
        )
        return f'<script type="module" data-paper-id="{paper_id}">\n{i18n_content}\n{js_content}\n</script>'
    except Exception:
        return f'<script type="module" src="/src/js/paper-reader.js" data-paper-id="{paper_id}"></script>'

_PDF2HTMLEX_FLAGS = [
    "--data-dir", str(PDF2HTMLEX_DATA_DIR.resolve()),
    "--embed-css", "1",
    "--embed-font", "1",
    "--embed-image", "1",
    "--embed-javascript", "1",
    "--embed-outline", "1",
    "--zoom", "1.3",
    "--fit-width", "1024",
]


def _build_pdf2htmlEX_cmd(pdf_path: Path) -> list[str]:
    """Return a pdf2htmlEX command list. Prefer the native binary; fall back to Docker."""
    if shutil.which("pdf2htmlEX"):
        return ["pdf2htmlEX", *_PDF2HTMLEX_FLAGS, str(pdf_path)]
    data_dir_container = "/pdf2htmlEX-template"
    return [
        "docker", "run", "--rm",
        "-v", f"{pdf_path.parent}:/pdf",
        "-v", f"{PDF2HTMLEX_DATA_DIR.resolve()}:{data_dir_container}:ro",
        "-w", "/pdf",
        DOCKER_IMAGE,
        *_PDF2HTMLEX_FLAGS,
        pdf_path.name,
    ]


MIME_TYPES = {
    ".html": "text/html",
    ".css": "text/css",
    ".js": "text/javascript",
    ".json": "application/json",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

# --- Init DB on startup ---
init_db()
ensure_default_admin()

# --- Crawl Locks ---
crawl_locks: dict[str, asyncio.Lock] = {}

def get_crawl_lock(paper_id: str) -> asyncio.Lock:
    if paper_id not in crawl_locks:
        crawl_locks[paper_id] = asyncio.Lock()
    return crawl_locks[paper_id]

# --- Subprocess Helper ---
UV_PATH = os.environ.get("UV_PATH", "uv")
UV_PROJECT_ENV = str(ROOT / ".venv")

async def run_python_script(args: list[str], timeout: int = 300) -> tuple[str, str, int]:
    """Run a Python script via uv and return (stdout, stderr, returncode)."""
    env = os.environ.copy()
    env["UV_PROJECT_ENVIRONMENT"] = UV_PROJECT_ENV
    proc = await asyncio.create_subprocess_exec(
        UV_PATH, "run", "python", *args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        cwd=str(ROOT),
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    return stdout.decode(), stderr.decode(), proc.returncode

async def run_embed_new_paper(paper_id: str):
    """Background task: embed a newly uploaded paper."""
    script = str(ROOT / "scripts" / "embed_new_paper.py")
    try:
        stdout, stderr, rc = await run_python_script([script, paper_id], timeout=600)
        if rc != 0:
            print(f"Embed {paper_id} error: {stderr}")
        else:
            print(f"Embed {paper_id} done")
    except Exception as e:
        print(f"Embed {paper_id} exception: {e}")


# --- Paper reader LLM helpers ---

async def call_paper_llm(
    messages: list[dict],
    temperature: float = 0.2,
    max_tokens: int = 4096,
    max_retries: int = 3,
) -> Optional[str]:
    """Call the configured paper-reader LLM endpoint with retries."""
    chat_url = f"{PAPER_LLM_BASE_URL}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if PAPER_LLM_API_KEY:
        headers["Authorization"] = f"Bearer {PAPER_LLM_API_KEY}"
    body = {
        "model": PAPER_LLM_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }

    last_error: Optional[Exception] = None
    for attempt in range(1, max_retries + 1):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=300)) as session:
                async with session.post(chat_url, headers=headers, json=body) as resp:
                    if resp.status != 200:
                        text = await resp.text()
                        print(f"[paper-llm] attempt {attempt}/{max_retries} HTTP {resp.status}: {text[:500]}")
                        last_error = RuntimeError(f"HTTP {resp.status}: {text[:200]}")
                        await asyncio.sleep(attempt)
                        continue
                    data = await resp.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content")
            if content:
                return content.strip()
            print(f"[paper-llm] attempt {attempt}/{max_retries} empty content")
            last_error = RuntimeError("empty content")
            await asyncio.sleep(attempt)
        except Exception as e:
            print(f"[paper-llm] attempt {attempt}/{max_retries} error: {type(e).__name__}: {e}")
            last_error = e
            await asyncio.sleep(attempt)

    if last_error:
        traceback.print_exc()
    return None


def _parse_llm_json_array(content: str) -> Optional[list[dict]]:
    """Best-effort parse of a JSON array from LLM output."""
    if not content:
        return None
    # Try direct JSON parse
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        pass
    # Extract from a fenced code block
    fence = re.search(r"```(?:json)?\s*\n(.*?)\n```", content, re.DOTALL)
    if fence:
        try:
            return json.loads(fence.group(1).strip())
        except json.JSONDecodeError:
            pass
    # Find the first JSON array in the text
    match = re.search(r"\[\s*\{.*?\}\s*\]", content, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass
    return None


def _build_translation_prompt(spans: list[dict], target_lang_name: str) -> str:
    """Return a prompt that asks for delimiter-separated translations.

    Delimiter format avoids JSON escaping problems when translated text
    contains quotes.
    """
    lines = [f"Translate each of the following text snippets into {target_lang_name}."]
    lines.append(
        "Return results in this exact delimiter format (one entry per idx). "
        "Preserve order, do not add or remove entries, and do not include any explanation."
    )
    lines.append("Do not put the delimiter pattern '===IDX:' inside the translated text.")
    lines.append("")
    for s in spans:
        lines.append(f"===IDX:{s['idx']}===")
        lines.append(s["text"])
    lines.append("")
    return "\n".join(lines)


def _parse_llm_delimited_translations(content: str) -> Optional[list[dict]]:
    """Parse translations in ===IDX:N===\ntext\n format.

    Handles delimiters at the very start of the response and strips trailing
    LLM disclaimers (lines beginning with '>').
    """
    if not content:
        return None
    text = content.replace("\r\n", "\n")
    # Strip optional markdown fence
    fence = re.search(r"```(?:text|json)?\s*\n(.*?)\n```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    matches = list(re.finditer(r"(?:^|\n)===IDX:(\d+)===\n?", text))
    if not matches:
        return None
    translations: list[dict] = []
    for i, match in enumerate(matches):
        idx = int(match.group(1))
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        translation = text[start:end].strip()
        # Drop trailing disclaimer lines (e.g. markdown blockquotes)
        lines = translation.splitlines()
        while lines and (lines[-1].strip() == "" or lines[-1].strip().startswith(">")):
            lines.pop()
        translation = "\n".join(lines).strip()
        translations.append({"idx": idx, "text": translation})
    return translations if translations else None


# --- Public API Routes ---

@app.post("/api/track-view")
async def track_view(request: Request, user: dict = Depends(get_current_user)):
    body = await request.json()
    paper_id = body.get("paper_id")
    if paper_id:
        conn = get_db()
        try:
            conn.execute(
                "INSERT INTO views (paper_id, ts, type) VALUES (?, ?, ?)",
                (paper_id, int(time.time() * 1000), body.get("type", "preview")),
            )
            conn.commit()
        finally:
            conn.close()
    return {"ok": True}

@app.get("/api/rankings")
async def rankings(window: str = "all", user: dict = Depends(get_current_user)):
    days = None
    if window == "7":
        days = 7
    elif window == "30":
        days = 30

    now = int(time.time() * 1000)
    cutoff = now - days * 86400000 if days else 0

    conn = get_db()
    try:
        # Get valid paper IDs
        valid_ids = {r[0] for r in conn.execute("SELECT paper_id FROM papers").fetchall()}
        # Count views per paper
        if cutoff:
            rows = conn.execute(
                "SELECT paper_id, COUNT(*) as cnt FROM views WHERE ts >= ? GROUP BY paper_id",
                (cutoff,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT paper_id, COUNT(*) as cnt FROM views GROUP BY paper_id"
            ).fetchall()
    finally:
        conn.close()

    ranked = [
        {"paper_id": pid, "count": c}
        for pid, c in rows
        if pid in valid_ids
    ]
    ranked.sort(key=lambda x: -x["count"])
    return ranked[:10]

@app.get("/api/paper")
async def get_paper(paper_id: Optional[str] = None, user: dict = Depends(get_current_user)):
    if not paper_id:
        raise HTTPException(status_code=400, detail="paper_id parameter required")
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(status_code=404, detail="Paper not found")
    paper = row_to_dict(row)
    return {
        "paper_id": paper["paper_id"],
        "title": paper["title"],
        "authors": paper["authors"],
        "year": paper["year"],
        "venue": paper["venue"],
        "doi": paper["doi"],
        "abstract": paper.get("abstract"),
        "tags": paper["tags"],
        "file_path": paper["file_path"],
        "file_size_bytes": paper["file_size_bytes"],
        "html_path": paper.get("html_path"),
        "html_url": f"/papers/{paper['paper_id']}.html" if paper.get("html_path") else None,
        "markdown_path": paper.get("markdown_path"),
        "markdown_url": f"/api/papers/{paper['paper_id']}/markdown" if paper.get("markdown_path") else None,
        "full_text": paper.get("full_text"),
    }

@app.get("/api/papers")
async def list_papers(user: dict = Depends(get_current_user)):
    """Return all papers as a JSON array. Excludes full_text for lightweight payload."""
    conn = get_db()
    try:
        rows = conn.execute("SELECT paper_id, title, authors, year, venue, doi, arxiv_id, pmid, pmcid, file_path, file_hash_sha256, file_size_bytes, file_ext, added_at, tags, abstract, status, source, kind, source_path, display_path, html_path, markdown_path, created_at, updated_at FROM papers").fetchall()
    finally:
        conn.close()
    return [row_to_dict(r) for r in rows]


# --- Auth API ---

def _env_flag(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).lower() in ("true", "1", "yes")


@app.post("/api/auth/login")
async def api_login(request: Request):
    """Authenticate a user and return a JWT access token.

    LDAP/AD only by default. Local password login is disabled unless
    LOCAL_AUTH_ENABLED=true. LDAP users are auto-provisioned as regular
    local users on first success; admin rights come from LDAP_ADMIN_USERS.
    """
    body = await request.json()
    username = body.get("username", "").strip()
    password = body.get("password", "")

    if not username or not password:
        raise HTTPException(status_code=400, detail="Username and password are required")

    user = get_user_by_username(username)

    # 1. Try LDAP/AD authentication. If the local account has an email,
    # use it as the LDAP userPrincipalName.
    ldap_enabled = os.getenv("LDAP_ENABLED", "true").lower() in ("true", "1", "yes")
    ldap_upn = user.get("email") if user and user.get("email") else None
    authenticated = bool(
        ldap_enabled and ldap_auth.check_username_and_password(username, password, upn=ldap_upn)
    )
    if authenticated and not user:
        # Auto-provision a regular local account for the LDAP user.
        create_user(
            username,
            secrets.token_urlsafe(32),
            email=ldap_auth.ldap_user_email(username),
            is_admin=False,
        )
        user = get_user_by_username(username)
        if not user:
            raise HTTPException(status_code=500, detail="Failed to provision LDAP user")

    # 2. Local fallback (disabled unless LOCAL_AUTH_ENABLED=true).
    if not authenticated and _env_flag("LOCAL_AUTH_ENABLED"):
        authenticated = bool(user and verify_password(password, user["password_hash"]))

    if not authenticated or not user:
        raise HTTPException(status_code=401, detail="Invalid username or password")

    # Grant admin to AD accounts listed in LDAP_ADMIN_USERS (comma-separated).
    ldap_admin_users = {
        u.strip().lower() for u in os.getenv("LDAP_ADMIN_USERS", "").split(",") if u.strip()
    }
    if username.lower() in ldap_admin_users and not user.get("is_admin"):
        set_user_admin(username, True)
        user["is_admin"] = 1

    from auth import update_last_login
    update_last_login(user["id"])

    token = create_access_token(user["id"], user["username"], bool(user["is_admin"]))
    response = JSONResponse({
        "success": True,
        "token": token,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "is_admin": bool(user["is_admin"]),
        },
    })
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=60 * 60 * 24,
        samesite="lax",
    )
    return response


@app.get("/api/auth/me")
async def api_me(user: dict = Depends(get_current_user)):
    """Return the currently authenticated user, or null."""
    if not user:
        return {"user": None}
    return {"user": user}


@app.post("/api/auth/register")
async def api_register(request: Request):
    """Register a new regular user account.

    Disabled: accounts are managed via LDAP/AD only. Local registration is
    only available when LOCAL_AUTH_ENABLED=true.
    """
    if not _env_flag("LOCAL_AUTH_ENABLED"):
        raise HTTPException(status_code=403, detail="Registration is disabled. Please use your AD account.")
    body = await request.json()
    username = body.get("username", "").strip()
    password = body.get("password", "")
    email = body.get("email", "").strip()

    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码不能为空")
    if len(password) < 6:
        raise HTTPException(status_code=400, detail="密码长度至少为 6 位")

    result = create_user(username, password, email, is_admin=False)
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["error"])

    user = get_user_by_id(result["user_id"])
    token = create_access_token(user["id"], user["username"], bool(user["is_admin"]))
    response = JSONResponse({
        "success": True,
        "token": token,
        "user": {
            "id": user["id"],
            "username": user["username"],
            "email": user["email"],
            "is_admin": bool(user["is_admin"]),
        },
    })
    response.set_cookie(
        key="access_token",
        value=token,
        httponly=True,
        max_age=60 * 60 * 24,
        samesite="lax",
    )
    return response


@app.post("/api/auth/logout")
async def api_logout():
    """Logout by clearing the auth cookie."""
    response = JSONResponse({"success": True})
    response.delete_cookie(key="access_token")
    return response


# --- Search API ---

def _fuzzy_match(query: str, text: str) -> bool:
    """Check if all query chars appear in order in text (same as frontend fuzzyMatch)."""
    qi = 0
    for ti in range(len(text)):
        if qi < len(query) and text[ti] == query[qi]:
            qi += 1
    return qi == len(query)


def _gap_score(query: str, text: str) -> int:
    """Count gaps in fuzzy match — fewer gaps = more contiguous = better."""
    gaps = 0
    qi = 0
    for ti in range(len(text)):
        if qi < len(query) and text[ti] == query[qi]:
            if qi > 0 and ti > 0 and text[ti - 1] != query[qi - 1]:
                gaps += 1
            qi += 1
    return gaps


def _search_papers(papers: list, q: str) -> list:
    """Fuzzy search matching the frontend logic exactly. Returns relevance-sorted list."""
    query = q.strip().lower()
    if not query:
        return papers

    title_matches = []
    other_matches = []

    for paper in papers:
        title = (paper.get("title") or "").lower()
        searchable = " ".join(filter(None, [
            *(paper.get("authors") or []),
            paper.get("venue") or "",
            *(paper.get("tags") or []),
            paper.get("doi") or "",
            paper.get("abstract") or "",
        ])).lower()

        if _fuzzy_match(query, title):
            title_matches.append((paper, _gap_score(query, title)))
        elif _fuzzy_match(query, searchable):
            other_matches.append(paper)

    # Sort title matches by gap score, then alphabetically
    title_matches.sort(key=lambda x: (x[1], x[0].get("title", "")))
    return [p for p, _ in title_matches] + other_matches


@app.get("/api/search")
async def search_papers(
    q: str = Query(default="", description="Fuzzy search query (matches title, authors, venue, tags, DOI, abstract)"),
    user: dict = Depends(get_current_user),
    year_from: int = Query(default=None, description="Minimum year filter"),
    year_to: int = Query(default=None, description="Maximum year filter"),
    source: str = Query(default=None, description="Filter by source collection"),
    venue: str = Query(default=None, description="Filter by venue"),
    sort: str = Query(default=None, description="Sort: year, title, relevance (default: relevance when q provided)"),
    page: int = Query(default=1, ge=1, description="Page number"),
    page_size: int = Query(default=20, ge=1, le=100, description="Results per page"),
    include: str = Query(default=None, description="Comma-separated additional fields to include (e.g. 'full_text')"),
):
    """
    Search and filter papers via REST API.
    Returns paginated results with total count.
    """
    columns = "paper_id, title, authors, year, venue, doi, arxiv_id, pmid, pmcid, file_path, file_hash_sha256, file_size_bytes, file_ext, added_at, tags, abstract, status, source, kind, source_path, display_path, html_path, markdown_path, created_at, updated_at"
    if include and "full_text" in include:
        columns += ", full_text"

    conn = get_db()
    try:
        rows = conn.execute(f"SELECT {columns} FROM papers").fetchall()
    finally:
        conn.close()

    papers = [row_to_dict(r) for r in rows]

    # Apply exact filters
    if year_from is not None:
        papers = [p for p in papers if (p.get("year") or 0) >= year_from]
    if year_to is not None:
        papers = [p for p in papers if (p.get("year") or 0) <= year_to]
    if source:
        papers = [p for p in papers if p.get("source") == source]
    if venue:
        papers = [p for p in papers if p.get("venue") == venue]

    # Fuzzy search
    if q:
        papers = _search_papers(papers, q)

    # Explicit sort
    if sort == "title":
        papers.sort(key=lambda p: p.get("title", ""))
    elif sort == "year":
        papers.sort(key=lambda p: -(p.get("year") or 0))

    total = len(papers)

    # Paginate
    start = (page - 1) * page_size
    end = start + page_size
    papers = papers[start:end]

    # Add direct PDF and HTML hyperlinks to each result
    for paper in papers:
        if paper.get("file_path"):
            paper["url"] = f"/archive/_unsorted/Library/{paper['file_path']}"
        else:
            paper["url"] = None
        if paper.get("html_path"):
            paper["html_url"] = f"/papers/{paper['paper_id']}.html"
        else:
            paper["html_url"] = None

    return {
        "results": papers,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
    }

# --- Admin API Routes ---

@app.post("/api/admin/delete-papers")
async def delete_papers(request: Request, admin_user: dict = Depends(require_admin)):
    body = await request.json()
    paper_ids = body.get("paper_ids")
    if not paper_ids or not isinstance(paper_ids, list):
        raise HTTPException(status_code=400, detail="paper_ids array required")

    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Get file paths before deleting
            rows = conn.execute(
                "SELECT file_path FROM papers WHERE paper_id IN ({})".format(
                    ",".join("?" for _ in paper_ids)
                ),
                paper_ids,
            ).fetchall()
            # Delete PDFs from disk
            for row in rows:
                if row[0]:
                    pdf_path = ROOT / "archive" / "_unsorted" / "Library" / row[0]
                    try:
                        pdf_path.unlink()
                    except FileNotFoundError:
                        pass
            # Delete from DB
            conn.execute(
                "DELETE FROM papers WHERE paper_id IN ({})".format(
                    ",".join("?" for _ in paper_ids)
                ),
                paper_ids,
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()

    return {"ok": True, "deleted": len(paper_ids)}

@app.post("/api/admin/update-paper")
async def update_paper(request: Request, admin_user: dict = Depends(require_admin)):
    body = await request.json()
    paper_id = body.get("paper_id")
    updates = body.get("updates")
    if not paper_id or not updates:
        raise HTTPException(status_code=400, detail="paper_id and updates required")

    import json as _json

    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Paper not found")

        # Build SET clause dynamically
        set_clauses = []
        values = []
        for key, val in updates.items():
            # Serialize list fields as JSON
            if key in ("authors", "tags") and isinstance(val, list):
                val = _json.dumps(val, ensure_ascii=False)
            set_clauses.append(f"{key} = ?")
            values.append(val)
        set_clauses.append("updated_at = datetime('now')")
        values.append(paper_id)

        conn.execute(
            f"UPDATE papers SET {', '.join(set_clauses)} WHERE paper_id = ?",
            values,
        )
        conn.commit()
    finally:
        conn.close()

    return {"ok": True}

@app.post("/api/admin/crawl-pdf")
async def crawl_pdf(request: Request, admin_user: dict = Depends(require_admin)):
    body = await request.json()
    paper_id = body.get("paper_id")
    if not paper_id:
        raise HTTPException(status_code=400, detail="paper_id required")

    lock = get_crawl_lock(paper_id)
    if lock.locked():
        raise HTTPException(status_code=429, detail="Already crawling this paper, please wait")

    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Paper not found")
    paper = row_to_dict(row)
    if not paper.get("file_path"):
        raise HTTPException(status_code=400, detail="No PDF file path for this paper")

    pdf_path = ROOT / "archive" / "_unsorted" / "Library" / paper["file_path"]
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail=f"PDF file not found: {pdf_path}")

    async with lock:
        script = str(ROOT / "extract_pdf_metadata.py")
        # Prefer HTML extraction (higher quality) if html_path exists
        if paper.get("html_path"):
            html_path = ROOT / "archive" / "_unsorted" / "Library" / paper["html_path"]
            if html_path.exists():
                stdout, stderr, rc = await run_python_script([script, "--html", str(html_path)], timeout=300)
            else:
                stdout, stderr, rc = await run_python_script([script, str(pdf_path)], timeout=300)
        else:
            stdout, stderr, rc = await run_python_script([script, str(pdf_path)], timeout=300)
        if rc != 0:
            print(f"crawl-pdf error: {stderr}")
            raise HTTPException(status_code=500, detail=stderr or "Failed to extract metadata")
        try:
            result = json.loads(stdout)
        except json.JSONDecodeError:
            print(f"crawl-pdf parse error: {stdout}")
            raise HTTPException(status_code=500, detail="Invalid JSON from PDF extractor")

        if result.get("metadata"):
            m = result["metadata"]
            db = get_db()
            try:
                updates = {}
                if m.get("title"):
                    updates["title"] = m["title"]
                if m.get("authors"):
                    updates["authors"] = json.dumps(m["authors"], ensure_ascii=False)
                if m.get("year"):
                    updates["year"] = m["year"]
                if m.get("venue"):
                    updates["venue"] = m["venue"]
                if m.get("doi"):
                    updates["doi"] = m["doi"]
                if m.get("abstract"):
                    updates["abstract"] = m["abstract"]

                if updates:
                    set_clauses = [f"{k} = ?" for k in updates]
                    set_clauses.append("updated_at = datetime('now')")
                    vals = list(updates.values()) + [paper_id]
                    db.execute(
                        f"UPDATE papers SET {', '.join(set_clauses)} WHERE paper_id = ?",
                        vals,
                    )
                    db.commit()
            finally:
                db.close()

        return {"ok": True, "metadata": result.get("metadata")}

@app.post("/api/admin/fetch-metadata")
async def fetch_metadata(request: Request, admin_user: dict = Depends(require_admin)):
    body = await request.json()
    url = body.get("url")
    if not url:
        raise HTTPException(status_code=400, detail="url required")
    script = str(ROOT / "autofill_url.py")
    try:
        stdout, stderr, rc = await run_python_script([script, url], timeout=300)
    except Exception as e:
        print(f"fetch-metadata error: {e}")
        raise HTTPException(status_code=500, detail=f"Metadata fetch failed: {str(e)[:200]}")
    if rc != 0:
        print(f"fetch-metadata error: {stderr}")
        raise HTTPException(status_code=500, detail=stderr or "Failed to fetch metadata")
    try:
        return json.loads(stdout)
    except json.JSONDecodeError:
        print(f"fetch-metadata parse error: {stdout}")
        raise HTTPException(status_code=500, detail="Invalid JSON from metadata extractor")

@app.post("/api/admin/extract-pdf-metadata")
async def extract_pdf_metadata(request: Request, admin_user: dict = Depends(require_admin)):
    body = await request.json()
    pdf_base64 = body.get("pdf_base64")
    if not pdf_base64:
        raise HTTPException(status_code=400, detail="pdf_base64 required")
    import base64
    try:
        buffer = base64.b64decode(pdf_base64)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid base64: {e}")
    tmp_path = ROOT / f"tmp_extract_{int(time.time() * 1000)}.pdf"
    tmp_path.write_bytes(buffer)
    try:
        script = str(ROOT / "extract_pdf_metadata.py")
        stdout, stderr, rc = await run_python_script([script, str(tmp_path)], timeout=300)
        if rc != 0:
            print(f"extract-pdf-metadata error: {stderr}")
            raise HTTPException(status_code=500, detail=stderr or "Failed to extract metadata")
        try:
            return json.loads(stdout)
        except json.JSONDecodeError:
            print(f"extract-pdf-metadata parse error: {stdout}")
            raise HTTPException(status_code=500, detail="Invalid JSON from PDF extractor")
    finally:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass

@app.post("/api/search-semantic")
async def search_semantic(request: Request, user: dict = Depends(get_current_user)):
    body = await request.json()
    query = body.get("query")
    if not query:
        raise HTTPException(status_code=400, detail="query required")
    top_k = body.get("top_k", 20)

    # Step 1: Embed the query
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(
                "http://174.1.21.3:8001/v1/embeddings",
                json={"model": "kalm-emb-12b", "input": query},
                headers={"Content-Type": "application/json"},
            ) as resp:
                embed_data = await resp.json()
                query_vec = embed_data["data"][0]["embedding"]
    except Exception as e:
        print(f"Embedding request error: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to generate embedding: {e}")

    # Step 2: Query pgvector via Python subprocess
    script = str(ROOT / "scripts" / "search_semantic.py")
    vec_json = json.dumps(query_vec)
    stdout, stderr, rc = await run_python_script([script, vec_json, str(top_k)], timeout=30)
    if rc != 0:
        print(f"Semantic search error: {stderr}")
        raise HTTPException(status_code=500, detail=stderr or "Search failed")
    try:
        db_results = json.loads(stdout)
    except json.JSONDecodeError:
        print(f"Semantic search parse error: {stdout}")
        raise HTTPException(status_code=500, detail="Invalid search results")

    # Cross-reference with SQLite papers table
    conn = get_db()
    try:
        paper_ids = [r["paper_id"] for r in db_results]
        if paper_ids:
            placeholders = ",".join("?" for _ in paper_ids)
            rows = conn.execute(
                f"SELECT paper_id, title, authors, year, venue, tags, file_path FROM papers WHERE paper_id IN ({placeholders})",
                paper_ids,
            ).fetchall()
            paper_map = {r["paper_id"]: row_to_dict(r) for r in rows}
        else:
            paper_map = {}
    finally:
        conn.close()

    results = []
    for row in db_results:
        paper = paper_map.get(row["paper_id"])
        results.append({
            "paper_id": row["paper_id"],
            "similarity": 1 - float(row["similarity"]),
            "full_text_preview": (row.get("full_text") or "")[:500],
            "title": paper["title"] if paper else None,
            "authors": paper["authors"] if paper else [],
            "year": paper["year"] if paper else None,
            "venue": paper["venue"] if paper else None,
            "tags": paper["tags"] if paper else [],
            "file_path": paper["file_path"] if paper else None,
        })
    return {"query": query, "results": results}


# --- FAQ API ---

def _token_overlap_score(query: str, text: str) -> float:
    """Simple character-level overlap score between query and text."""
    if not query or not text:
        return 0.0
    q_chars = set(query)
    t_chars = set(text)
    if not q_chars:
        return 0.0
    return len(q_chars & t_chars) / len(q_chars)


@app.get("/api/faq")
async def get_faq(user: dict = Depends(require_user)):
    """Return parsed FAQ items and the raw markdown source."""
    try:
        data = faq_parser.rebuild_faq_json()
        markdown = faq_parser.FAQ_MD_PATH.read_text(encoding="utf-8")
        return {
            "ok": True,
            "title": data["title"],
            "total_qa": data["total_qa"],
            "items": data["items"],
            "markdown_file": faq_parser.FAQ_MD_PATH.name,
            "markdown": markdown,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to load FAQ: {e}")


def _faq_query_terms(query: str) -> list[str]:
    """Tokenize a query into CJK bigrams and latin word tokens."""
    terms: list[str] = []
    cjk_run = ""
    latin_run = ""

    def flush_cjk():
        nonlocal cjk_run
        if len(cjk_run) == 1:
            terms.append(cjk_run)
        elif len(cjk_run) >= 2:
            terms.extend(cjk_run[i:i + 2] for i in range(len(cjk_run) - 1))
        cjk_run = ""

    def flush_latin():
        nonlocal latin_run
        if latin_run:
            terms.append(latin_run)
            latin_run = ""

    for ch in query.lower():
        if "\u4e00" <= ch <= "\u9fff" or "\u3040" <= ch <= "\u30ff":
            flush_latin()
            cjk_run += ch
        elif ch.isalnum():
            latin_run += ch
        else:
            flush_cjk()
            flush_latin()
    flush_cjk()
    flush_latin()
    return terms


def _faq_keyword_score(terms: list[str], text: str) -> float:
    """Score text against query terms: fraction of terms present (substring match)."""
    if not terms or not text:
        return 0.0
    text = text.lower()
    hits = sum(1 for t in terms if t in text)
    return hits / len(terms)


@app.post("/api/faq/search")
async def search_faq(request: Request, user: dict = Depends(require_user)):
    """Plain keyword search over FAQ items (CJK bigram + latin token matching)."""
    body = await request.json()
    query = body.get("query", "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query required")
    top_k = int(body.get("top_k", 5))

    terms = _faq_query_terms(query)
    if not terms:
        return {"query": query, "results": []}

    items = faq_parser.load_faq_items()
    scored = []
    for item in items:
        q_score = _faq_keyword_score(terms, item.get("question", ""))
        a_score = _faq_keyword_score(terms, item.get("answer_markdown", ""))
        r_score = _faq_keyword_score(terms, " ".join(item.get("references", [])))
        score = 3.0 * q_score + 1.0 * a_score + 0.5 * r_score
        if score > 0:
            scored.append((score, item))

    scored.sort(key=lambda x: x[0], reverse=True)
    results = []
    for score, item in scored[:top_k]:
        results.append({
            "id": item["id"],
            "question": item.get("question", ""),
            "answer_markdown": item.get("answer_markdown", ""),
            "references": item.get("references", []),
            "similarity": round(score / 4.5, 6),
            "overlap_score": round(score / 4.5, 6),
            "rerank_score": round(score, 6),
        })

    return {"query": query, "results": results}


@app.post("/api/faq/update")
async def update_faq(request: Request, user: dict = Depends(require_admin)):
    """Save edited FAQ markdown and regenerate JSON cache."""
    body = await request.json()
    markdown = body.get("markdown", "")
    if not markdown.strip():
        raise HTTPException(status_code=400, detail="markdown required")
    try:
        data = faq_parser.save_faq_markdown(markdown)
        _sync_faq_references()
        return {"ok": True, "total_qa": data["total_qa"]}
    except Exception as e:
        print(f"FAQ update error: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save FAQ: {e}")


_FAQ_REF_LINK_RE = re.compile(r"^\[(.*)\]\((https?://[^)]+)\)$")


def _sync_faq_references() -> int:
    """Rebuild faq_references pool from the current FAQ.

    Upserts citation texts and refreshes use counts. Rows are never deleted so
    previously used references stay available for autocomplete.
    """
    items = faq_parser.load_faq_items()
    counts: dict[str, int] = {}
    urls: dict[str, str] = {}
    for item in items:
        for ref in item.get("references", []):
            m = _FAQ_REF_LINK_RE.match(ref)
            text = re.sub(r"\s+", " ", (m.group(1) if m else ref)).strip()
            if not text:
                continue
            counts[text] = counts.get(text, 0) + 1
            if m and text not in urls:
                urls[text] = m.group(2)
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        existing = {
            row["ref_text"]: row["id"]
            for row in conn.execute("SELECT id, ref_text FROM faq_references")
        }
        for text, n in counts.items():
            if text in existing:
                conn.execute(
                    "UPDATE faq_references SET use_count = ?, url = COALESCE(url, ?) WHERE id = ?",
                    (n, urls.get(text), existing[text]),
                )
            else:
                conn.execute(
                    "INSERT INTO faq_references (ref_text, url, use_count) VALUES (?, ?, ?)",
                    (text, urls.get(text), n),
                )
        conn.commit()
    finally:
        conn.close()
    return len(counts)


@app.get("/api/faq/references/autocomplete")
async def faq_reference_autocomplete(q: str = "", user: dict = Depends(require_user)):
    """Suggest known FAQ references for the editor (substring match, most-used first)."""
    conn = get_db()
    try:
        row = conn.execute("SELECT COUNT(*) AS c FROM faq_references").fetchone()
        if row["c"] == 0:
            conn.close()
            _sync_faq_references()
            conn = get_db()
        term = (q or "").strip()
        if term:
            cur = conn.execute(
                "SELECT ref_text, url, use_count FROM faq_references"
                " WHERE ref_text LIKE ? ORDER BY use_count DESC, ref_text LIMIT 20",
                (f"%{term}%",),
            )
        else:
            cur = conn.execute(
                "SELECT ref_text, url, use_count FROM faq_references"
                " ORDER BY use_count DESC, ref_text LIMIT 20"
            )
        return {"results": [
            {"ref_text": r["ref_text"], "url": r["url"], "use_count": r["use_count"]}
            for r in cur.fetchall()
        ]}
    finally:
        conn.close()


def _split_faq_markdown_sections(text: str) -> tuple[str, list[str]]:
    """Split FAQ markdown into (header, item sections).

    Each section starts at a line beginning with '## ' (the FAQ question headings
    produced by the editor). Everything before the first heading is the header.
    """
    header_lines: list[str] = []
    sections: list[str] = []
    current: list[str] | None = None
    for line in text.split("\n"):
        if line.startswith("## "):
            if current is not None:
                sections.append("\n".join(current))
            current = [line]
        elif current is None:
            header_lines.append(line)
        else:
            current.append(line)
    if current is not None:
        sections.append("\n".join(current))
    # Drop trailing blank lines from each section so re-joining with "\n\n"
    # doesn't accumulate extra newlines on every save.
    sections = [s.strip("\n") for s in sections]
    return "\n".join(header_lines).rstrip("\n"), sections


def _render_faq_item_markdown(number: int, question: str, answer_markdown: str, references: list) -> str:
    """Render a single FAQ item section in the same format the frontend generates."""
    parts = [f"## {number}. {question}", "", answer_markdown.strip()]
    if references:
        parts += ["", "**References:**", ""]
        parts += [f"- {ref}" for ref in references]
    return "\n".join(parts).strip("\n")


@app.patch("/api/faq/items/{item_id}")
async def update_faq_item(item_id: int, request: Request, user: dict = Depends(require_admin)):
    """Update a single FAQ item in place, leaving all other items untouched."""
    body = await request.json()
    question = (body.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="question required")
    answer_markdown = body.get("answer_markdown") or ""
    references = body.get("references") or []

    text = faq_parser.FAQ_MD_PATH.read_text(encoding="utf-8")
    header, sections = _split_faq_markdown_sections(text)
    if not 1 <= item_id <= len(sections):
        raise HTTPException(status_code=404, detail="item not found")

    sections[item_id - 1] = _render_faq_item_markdown(item_id, question, answer_markdown, references)
    new_text = header.rstrip("\n") + "\n\n" + "\n\n".join(sections) + "\n"

    try:
        data = faq_parser.save_faq_markdown(new_text)
        _sync_faq_references()
    except Exception as e:
        print(f"FAQ item update error: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save item: {e}")

    items = data.get("items", [])
    item = items[item_id - 1] if item_id <= len(items) else None
    return {"ok": True, "item": item, "total_qa": data["total_qa"]}


@app.post("/api/faq/items")
async def create_faq_item(request: Request, user: dict = Depends(require_admin)):
    """Append a new FAQ item at the end of the markdown."""
    body = await request.json()
    question = (body.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="question required")
    answer_markdown = body.get("answer_markdown") or ""
    references = body.get("references") or []

    text = faq_parser.FAQ_MD_PATH.read_text(encoding="utf-8")
    header, sections = _split_faq_markdown_sections(text)
    sections.append(_render_faq_item_markdown(len(sections) + 1, question, answer_markdown, references))
    new_text = header.rstrip("\n") + "\n\n" + "\n\n".join(sections) + "\n"

    try:
        data = faq_parser.save_faq_markdown(new_text)
        _sync_faq_references()
    except Exception as e:
        print(f"FAQ item create error: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to add item: {e}")

    items = data.get("items", [])
    return {"ok": True, "item": items[-1] if items else None, "total_qa": data["total_qa"]}


@app.post("/api/faq/upload-image")
async def upload_faq_image(file: UploadFile = File(...), user: dict = Depends(require_admin)):
    """Upload an image for the FAQ editor and return a public URL."""
    FAQ_IMAGE_DIR = ROOT / "static" / "faq"
    FAQ_IMAGE_DIR.mkdir(parents=True, exist_ok=True)

    if not file.content_type or not file.content_type.startswith("image/"):
        raise HTTPException(status_code=400, detail="file must be an image")

    ext = Path(file.filename or "image.png").suffix
    if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"):
        ext = ".png"

    file_hash = hashlib.sha256(await file.read()).hexdigest()
    dest_name = f"faq_{file_hash}{ext}"
    dest_path = FAQ_IMAGE_DIR / dest_name

    await file.seek(0)
    dest_path.write_bytes(await file.read())

    return {"ok": True, "url": f"/static/faq/{dest_name}"}


# --- Admin Upload API ---

def build_paper_record(file_data: bytes, filename: str, fields: Optional[dict] = None) -> dict:
    """Build a paper record from uploaded file data."""
    import hashlib
    hash_hex = hashlib.sha256(file_data).hexdigest()
    pdf_filename = f"sha256_{hash_hex}.pdf"
    dest_path = UPLOAD_DIR / pdf_filename
    relative_path = f"01_curated/original/{pdf_filename}"
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(file_data)
    paper = {
        "paper_id": f"sha256_{hash_hex}",
        "title": fields.get(f"title_{hash_hex}", filename.replace(".pdf", "")) if fields else filename.replace(".pdf", ""),
        "authors": (fields.get(f"authors_{hash_hex}", "Unknown").split(",") if fields else ["Unknown"]),
        "year": int(fields.get(f"year_{hash_hex}", str(time.gmtime().tm_year))) if fields else time.gmtime().tm_year,
        "venue": fields.get(f"venue_{hash_hex}", "") if fields else "",
        "doi": fields.get(f"doi_{hash_hex}", "") if fields else "",
        "arxiv_id": None,
        "pmid": None,
        "pmcid": None,
        "file_path": relative_path,
        "file_hash_sha256": hash_hex,
        "file_size_bytes": len(file_data),
        "file_ext": ".pdf",
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "tags": [s.strip() for s in fields.get(f"tags_{hash_hex}", "Uploaded").split(",") if s.strip()] if fields else ["Uploaded"],
        "abstract": fields.get(f"abstract_{hash_hex}", "") if fields else "",
        "status": "curated",
        "source": fields.get(f"source_{hash_hex}", "Upload") if fields else "Upload",
        "kind": "original",
        "source_path": f"Upload/{filename}",
        "display_path": relative_path,
    }
    paper["authors"] = [a.strip() for a in paper["authors"]]
    return paper

def insert_papers(papers: list[dict]):
    """Insert papers into SQLite database."""
    conn = get_db()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for p in papers:
                conn.execute(
                    """INSERT OR REPLACE INTO papers (
                        paper_id, title, authors, year, venue, doi, arxiv_id, pmid, pmcid,
                        file_path, file_hash_sha256, file_size_bytes, file_ext, added_at,
                        tags, abstract, status, source, kind, source_path, display_path, html_path
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        p["paper_id"],
                        p.get("title"),
                        json.dumps(p.get("authors", []), ensure_ascii=False),
                        p.get("year"),
                        p.get("venue"),
                        p.get("doi"),
                        p.get("arxiv_id"),
                        p.get("pmid"),
                        p.get("pmcid"),
                        p.get("file_path"),
                        p.get("file_hash_sha256"),
                        p.get("file_size_bytes"),
                        p.get("file_ext"),
                        p.get("added_at"),
                        json.dumps(p.get("tags", []), ensure_ascii=False),
                        p.get("abstract"),
                        p.get("status", "curated"),
                        p.get("source"),
                        p.get("kind", "original"),
                        p.get("source_path"),
                        p.get("display_path"),
                        p.get("html_path"),
                    ),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()

@app.post("/api/admin/check-duplicates")
async def check_duplicates(request: Request, admin_user: dict = Depends(require_admin)):
    """Check which paper_ids already exist in the library."""
    body = await request.json()
    paper_ids = body.get("paper_ids", [])
    if not paper_ids:
        return {"duplicates": []}
    conn = get_db()
    try:
        placeholders = ",".join("?" for _ in paper_ids)
        rows = conn.execute(
            f"SELECT paper_id, title FROM papers WHERE paper_id IN ({placeholders})",
            paper_ids,
        ).fetchall()
        return {"duplicates": [{"paper_id": r["paper_id"], "title": r["title"]} for r in rows]}
    finally:
        conn.close()

@app.post("/api/admin/upload")
async def upload(request: Request, file: Optional[UploadFile] = File(None), admin_user: dict = Depends(require_admin)):
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        # Multipart form upload
        if not file:
            raise HTTPException(status_code=400, detail="No files uploaded")
        file_data = await file.read()
        if not file_data:
            raise HTTPException(status_code=400, detail="No file data")
        try:
            form = await request.form()
            fields = dict(form)
            paper = build_paper_record(file_data, file.filename or "upload.pdf", fields)
            insert_papers([paper])
            asyncio.create_task(run_embed_new_paper(paper["paper_id"]))
            return {
                "ok": True,
                "uploaded": 1,
                "papers": [{"paper_id": paper["paper_id"], "title": paper["title"]}],
            }
        except HTTPException:
            raise
        except Exception as e:
            print(f"[upload] Multipart upload failed: {e}")
            raise HTTPException(status_code=500, detail=f"Upload failed: {str(e)[:200]}")
    else:
        # JSON body with base64-encoded file(s)
        body = await request.json()
        files_info = body.get("files", [])
        if not files_info:
            raise HTTPException(status_code=400, detail="No files provided")
        results = []
        errors = []
        for idx, file_info in enumerate(files_info):
            try:
                buffer = base64.b64decode(file_info["base64"])
                hash_hex = hashlib.sha256(buffer).hexdigest()
                paper = {
                    "paper_id": f"sha256_{hash_hex}",
                    "title": file_info.get("title", file_info.get("filename", "").replace(".pdf", "")),
                    "authors": [s.strip() for s in (file_info.get("authors", "Unknown") or "Unknown").split(",")],
                    "year": int(file_info.get("year", time.gmtime().tm_year)),
                    "venue": file_info.get("venue", ""),
                    "doi": file_info.get("doi", ""),
                    "arxiv_id": None,
                    "pmid": None,
                    "pmcid": None,
                    "file_path": f"01_curated/original/sha256_{hash_hex}.pdf",
                    "file_hash_sha256": hash_hex,
                    "file_size_bytes": len(buffer),
                    "file_ext": ".pdf",
                    "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "tags": [s.strip() for s in (file_info.get("tags", "Uploaded") or "Uploaded").split(",") if s.strip()],
                    "abstract": file_info.get("abstract", ""),
                    "status": "curated",
                    "source": file_info.get("source", "Upload"),
                    "kind": "original",
                    "source_path": f"Upload/{file_info.get('filename', 'upload.pdf')}",
                    "display_path": f"01_curated/original/sha256_{hash_hex}.pdf",
                }
                UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
                dest = UPLOAD_DIR / f"sha256_{hash_hex}.pdf"
                dest.write_bytes(buffer)
                results.append(paper)
            except Exception as e:
                filename = file_info.get("filename", f"item_{idx}")
                print(f"[upload] JSON upload failed for {filename}: {e}")
                errors.append({"filename": filename, "error": str(e)[:200]})
        if not results:
            raise HTTPException(status_code=400, detail={"message": "No files could be processed", "errors": errors})
        try:
            insert_papers(results)
        except Exception as e:
            print(f"[upload] DB insert failed: {e}")
            raise HTTPException(status_code=500, detail=f"Database insert failed: {str(e)[:200]}")
        for paper in results:
            asyncio.create_task(run_embed_new_paper(paper["paper_id"]))
        response = {
            "ok": True,
            "uploaded": len(results),
            "papers": [{"paper_id": p["paper_id"], "title": p["title"]} for p in results],
        }
        if errors:
            response["errors"] = errors
        return response

@app.post("/api/admin/upload-and-crawl")
async def upload_and_crawl(file: UploadFile = File(...), admin_user: dict = Depends(require_admin)):
    """Upload a single PDF, convert to HTML, extract metadata from HTML, return for review (no DB insert)."""
    file_data = await file.read()
    if not file_data:
        raise HTTPException(status_code=400, detail="No file data")

    hash_hex = hashlib.sha256(file_data).hexdigest()
    paper_id = f"sha256_{hash_hex}"

    # Check duplicate
    conn = get_db()
    existing = conn.execute("SELECT paper_id, title FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    conn.close()
    if existing:
        return {"status": "duplicate", "paper_id": paper_id, "title": existing["title"]}

    # Save PDF
    pdf_filename = f"sha256_{hash_hex}.pdf"
    dest = UPLOAD_DIR / pdf_filename
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(file_data)
    except Exception as e:
        print(f"[upload-and-crawl] Failed to save PDF for {paper_id}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to save PDF: {str(e)[:200]}")

    # --- Convert PDF → HTML via pdf2htmlEX ---
    html_output = HTML_DIR / f"{paper_id}.html"
    html_output.parent.mkdir(parents=True, exist_ok=True)
    html_error = None
    file_size_mb = len(file_data) / (1024 * 1024)

    if file_size_mb <= 100:
        def _run_conversion():
            with tempfile.TemporaryDirectory() as tmpdir:
                tmp_pdf = Path(tmpdir) / pdf_filename
                shutil.copy2(dest, tmp_pdf)
                cmd = _build_pdf2htmlEX_cmd(tmp_pdf)
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=180, cwd=tmpdir)
                if result.returncode != 0:
                    raise RuntimeError(f"pdf2htmlEX failed: {result.stderr[:500]}")
                generated = Path(tmpdir) / pdf_filename.replace(".pdf", ".html")
                if not generated.exists():
                    raise RuntimeError("pdf2htmlEX produced no output file")
                # Check HTML size — skip if > 50MB
                if generated.stat().st_size > 50 * 1024 * 1024:
                    raise RuntimeError(f"HTML output too large: {generated.stat().st_size / (1024*1024):.0f}MB")
                shutil.move(str(generated), str(html_output))

        try:
            await asyncio.to_thread(_run_conversion)
        except Exception as e:
            html_error = str(e)
            print(f"[upload-and-crawl] HTML conversion failed for {paper_id}: {html_error}")
    else:
        html_error = f"PDF too large for conversion: {file_size_mb:.0f}MB (max 100MB)"

    relative_html_path = f"01_curated/html/{paper_id}.html" if not html_error else None

    # --- Extract metadata from HTML (preferred) or PDF (fallback) ---
    script = str(ROOT / "extract_pdf_metadata.py")
    stdout, stderr, rc = "", "", -1
    try:
        if not html_error:
            # Extract from HTML
            stdout, stderr, rc = await run_python_script([script, "--html", str(html_output)], timeout=300)
        else:
            # Fall back to PDF extraction
            pdf_path = dest
            stdout, stderr, rc = await run_python_script([script, str(pdf_path)], timeout=300)
    except Exception as e:
        stderr = f"Metadata extraction failed: {str(e)[:300]}"
        rc = -1

    if rc != 0:
        fallback_title = file.filename.replace(".pdf", "").replace("_", " ").replace("-", " ") if file.filename else ""
        return {
            "status": "uploaded_no_extract",
            "paper_id": paper_id,
            "file_path": f"01_curated/original/{pdf_filename}",
            "html_path": relative_html_path,
            "file_size_bytes": len(file_data),
            "title": fallback_title,
            "metadata": None,
            "extract_error": (stderr or "Extraction failed")[:500],
        }

    try:
        result = json.loads(stdout)
    except json.JSONDecodeError:
        fallback_title = file.filename.replace(".pdf", "").replace("_", " ").replace("-", " ") if file.filename else ""
        return {
            "status": "uploaded_no_extract",
            "paper_id": paper_id,
            "file_path": f"01_curated/original/{pdf_filename}",
            "html_path": relative_html_path,
            "file_size_bytes": len(file_data),
            "title": fallback_title,
            "metadata": None,
            "extract_error": "Invalid JSON from extractor",
        }

    metadata = result.get("metadata") or {}
    return {
        "status": "extracted",
        "paper_id": paper_id,
        "file_path": f"01_curated/original/{pdf_filename}",
        "html_path": relative_html_path,
        "file_size_bytes": len(file_data),
        "filename": file.filename or "upload.pdf",
        "metadata": metadata,
    }

@app.post("/api/admin/confirm-papers")
async def confirm_papers(request: Request, admin_user: dict = Depends(require_admin)):
    """Commit reviewed paper records into the database."""
    body = await request.json()
    papers = body.get("papers", [])
    if not papers:
        raise HTTPException(status_code=400, detail="No papers to confirm")

    records = []
    errors = []
    for idx, p in enumerate(papers):
        try:
            record = {
                "paper_id": p["paper_id"],
                "title": p.get("title", ""),
                "authors": p.get("authors", []),
                "year": p.get("year"),
                "venue": p.get("venue", ""),
                "doi": p.get("doi", ""),
                "arxiv_id": None,
                "pmid": None,
                "pmcid": None,
                "file_path": p["file_path"],
                "file_hash_sha256": p["paper_id"].replace("sha256_", ""),
                "file_size_bytes": p.get("file_size_bytes", 0),
                "file_ext": ".pdf",
                "added_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "tags": p.get("tags", ["Uploaded"]),
                "abstract": p.get("abstract", ""),
                "status": "curated",
                "source": p.get("source", "Upload"),
                "kind": "original",
                "source_path": f"Upload/{p.get('filename', 'upload.pdf')}",
                "display_path": p["file_path"],
                "html_path": p.get("html_path"),
            }
            records.append(record)
        except Exception as e:
            paper_id = p.get("paper_id", f"item_{idx}")
            print(f"[confirm-papers] Record build failed for {paper_id}: {e}")
            errors.append({"paper_id": paper_id, "error": str(e)[:200]})

    if not records:
        raise HTTPException(status_code=400, detail={"message": "No valid paper records", "errors": errors})

    try:
        insert_papers(records)
    except Exception as e:
        print(f"[confirm-papers] DB insert failed: {e}")
        raise HTTPException(status_code=500, detail=f"Database insert failed: {str(e)[:200]}")

    # Trigger embeddings in background
    for r in records:
        asyncio.create_task(run_embed_new_paper(r["paper_id"]))

    response = {
        "ok": True,
        "confirmed": len(records),
        "papers": [{"paper_id": r["paper_id"], "title": r["title"]} for r in records],
    }
    if errors:
        response["errors"] = errors
    return response

def _convert_pdf_to_html(pdf_path: Path, output_html_path: Path, max_size_mb: float = 100) -> None:
    """Convert a PDF file to HTML using pdf2htmlEX and write it to output_html_path."""
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    file_size_mb = pdf_path.stat().st_size / (1024 * 1024)
    if file_size_mb > max_size_mb:
        raise RuntimeError(f"PDF too large for conversion: {file_size_mb:.0f}MB (max {max_size_mb:.0f}MB)")

    output_html_path.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_pdf = Path(tmpdir) / pdf_path.name
        shutil.copy2(pdf_path, tmp_pdf)
        cmd = _build_pdf2htmlEX_cmd(tmp_pdf)
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=180, cwd=tmpdir)
        if result.returncode != 0:
            raise RuntimeError(f"pdf2htmlEX failed: {result.stderr[:500]}")
        generated = Path(tmpdir) / pdf_path.name.replace(".pdf", ".html")
        if not generated.exists():
            raise RuntimeError("pdf2htmlEX produced no output file")
        shutil.move(str(generated), str(output_html_path))


# --- HTML Generation ---

@app.post("/api/admin/generate-html")
async def generate_html(request: Request, admin_user: dict = Depends(require_admin)):
    """Convert a single paper's PDF to HTML via pdf2htmlEX."""
    body = await request.json()
    paper_id = body.get("paper_id")
    if not paper_id:
        raise HTTPException(status_code=400, detail="paper_id required")

    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Paper not found")
    paper = row_to_dict(row)
    if not paper.get("file_path"):
        raise HTTPException(status_code=400, detail="No PDF file path for this paper")
    if paper.get("html_path"):
        raise HTTPException(status_code=409, detail=f"HTML already exists: {paper['html_path']}")

    pdf_path = ROOT / "archive" / "_unsorted" / "Library" / paper["file_path"]
    output_path = HTML_DIR / f"{paper_id}.html"

    try:
        await asyncio.to_thread(_convert_pdf_to_html, pdf_path, output_path)
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="PDF conversion timed out (180s)")
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Conversion failed: {e}")

    if not output_path.exists():
        raise HTTPException(status_code=500, detail="HTML file was not generated")

    # Update DB
    relative_html_path = f"01_curated/html/{paper_id}.html"
    conn = get_db()
    try:
        conn.execute(
            "UPDATE papers SET html_path = ?, updated_at = datetime('now') WHERE paper_id = ?",
            (relative_html_path, paper_id),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "paper_id": paper_id,
        "html_path": relative_html_path,
        "html_url": f"/papers/{paper_id}.html",
    }


@app.post("/api/admin/generate-markdown")
async def generate_markdown(request: Request, admin_user: dict = Depends(require_admin)):
    """Convert a single paper's PDF to Markdown via the MinerU API."""
    body = await request.json()
    paper_id = body.get("paper_id")
    if not paper_id:
        raise HTTPException(status_code=400, detail="paper_id required")

    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(status_code=404, detail="Paper not found")
    paper = row_to_dict(row)
    if not paper.get("file_path"):
        raise HTTPException(status_code=400, detail="No PDF file path for this paper")
    if paper.get("markdown_path"):
        raise HTTPException(status_code=409, detail=f"Markdown already exists: {paper['markdown_path']}")

    pdf_path = ROOT / "archive" / "_unsorted" / "Library" / paper["file_path"]
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="PDF file not found on disk")
    size_mb = pdf_path.stat().st_size / (1024 * 1024)
    if size_mb > 200:
        raise HTTPException(status_code=400, detail=f"PDF too large for MinerU API: {size_mb:.0f}MB (max 200MB)")
    output_path = MARKDOWN_PAPER_DIR / f"{paper_id}.md"

    def _run_mineru():
        md = convert_single_pdf(pdf_path, paper_id)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(md, encoding='utf-8')

    try:
        await asyncio.to_thread(_run_mineru)
    except MinerUError as e:
        raise HTTPException(status_code=502, detail=f"MinerU conversion failed: {str(e)[:200]}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Conversion failed: {str(e)[:200]}")

    if not output_path.exists():
        raise HTTPException(status_code=500, detail="Markdown file was not generated")

    relative_md_path = f"01_curated/markdown/{paper_id}.md"
    conn = get_db()
    try:
        conn.execute(
            "UPDATE papers SET markdown_path = ?, updated_at = datetime('now') WHERE paper_id = ?",
            (relative_md_path, paper_id),
        )
        conn.commit()
    finally:
        conn.close()

    return {
        "ok": True,
        "paper_id": paper_id,
        "markdown_path": relative_md_path,
        "markdown_url": f"/api/papers/{paper_id}/markdown",
    }


def _count_tokens(text: str) -> int:
    """Approximate token count for the given text (local heuristic)."""
    # Split into word-like tokens and standalone punctuation. This gives a
    # reasonable approximation without requiring external downloads.
    tokens = re.findall(r"\w+|[^\w\s]", text)
    return len(tokens)


def _find_chrome_executable() -> str:
    """Return the path to a usable Chrome/Chromium executable.

    Checks the PUPPETEER_EXECUTABLE_PATH environment variable first, then
    common system locations. Raises RuntimeError if none is found.
    """
    env_path = os.environ.get("PUPPETEER_EXECUTABLE_PATH")
    candidates = [
        env_path,
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/opt/google/chrome/google-chrome",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError(
        "No Chrome/Chromium executable found. Install Google Chrome or set PUPPETEER_EXECUTABLE_PATH."
    )


@app.post("/api/export-chat")
async def export_chat(request: Request):
    """
    Convert a chat markdown payload to a PDF, then to a self-contained HTML file.

    Public endpoint — no authentication required.

    Request body:
        - markdown (str, required)
        - user_id (str, optional — defaults to "guest")
        - chat_id (str, optional — defaults to "chat"; used in output filename)

    Response body:
        - url (str): direct link to the exported HTML
        - created_at (str): ISO UTC timestamp
        - token_count (int): approximate token count of the markdown input
    """
    body = await request.json()
    user_id = str(body.get("user_id", "") or "guest").strip()
    chat_id = str(body.get("chat_id", "") or "chat").strip()
    markdown_content = str(body.get("markdown", ""))

    if not markdown_content:
        raise HTTPException(status_code=400, detail="markdown content is required")

    # Log incoming request for debugging
    print(f"[export-chat] chat_id={chat_id}, user_id={user_id}, markdown_length={len(markdown_content)}")
    print(f"[export-chat] raw_markdown_preview=\n{markdown_content[:2000]}{'...' if len(markdown_content) > 2000 else ''}")

    # Extract and log all mermaid blocks (wrapped or bare) for debugging
    def _log_mermaid_blocks(md_text, label):
        # Strict keyword list shared with _preprocess_mermaid_blocks
        keyword_re = re.compile(
            r'^(?:graph\s+(?:TD|TB|BT|RL|LR)|flowchart|sequenceDiagram|classDiagram|'
            r'stateDiagram|erDiagram|gantt|pie\b|mindmap|timeline|gitGraph|'
            r'journey|requirementDiagram|C4Context|C4Container|C4Component|'
            r'C4Dynamic|C4Deployment|quadrantChart|block-beta|network|xyc)\b',
            re.MULTILINE
        )
        fence_re = re.compile(r'```mermaid\n(.*?)```', re.DOTALL)

        # Find wrapped blocks
        wrapped = list(fence_re.finditer(md_text))
        for idx, match in enumerate(wrapped):
            block = match.group(1)
            print(f"[export-chat] {label}_mermaid_block_{idx}_wrapped_length={len(block)}")
            print(f"[export-chat] {label}_mermaid_block_{idx}=\n{block[:1500]}{'...' if len(block) > 1500 else ''}")

        # Detect bare keyword starts outside wrapped blocks
        protected_ranges = [(m.start(), m.end()) for m in wrapped]
        bare_idx = len(wrapped)
        for match in keyword_re.finditer(md_text):
            start = match.start()
            in_wrapped = any(start >= s and start < e for s, e in protected_ranges)
            if in_wrapped:
                continue
            block_end = len(md_text)
            for i in range(start, len(md_text) - 1):
                if md_text[i:i+2] == '\n\n':
                    block_end = i
                    break
            block = md_text[start:block_end].rstrip('\n')
            print(f"[export-chat] {label}_mermaid_block_{bare_idx}_bare_length={len(block)}")
            print(f"[export-chat] {label}_mermaid_block_{bare_idx}=\n{block[:1500]}{'...' if len(block) > 1500 else ''}")
            bare_idx += 1

        if not wrapped and bare_idx == 0:
            print(f"[export-chat] {label}_mermaid_blocks_found=0")

    _log_mermaid_blocks(markdown_content, "raw")

    if not chat_id:
        raise HTTPException(status_code=400, detail="chat_id is required")
    if not markdown_content:
        raise HTTPException(status_code=400, detail="markdown content is required")

    # Strip FastGPT citation markers. Three forms are cleaned:
    #   [6809d06314e3d234e70197be](CITE)  -> ""
    #   [htu5Jf](CITE)                    -> ""
    #   [CITE] or [CITE](...)             -> ""
    #   [text](链接) placeholder links     -> text
    cite_link_re = re.compile(r'\[[^\]]+\]\(CITE\)')
    removed_cite_links = len(cite_link_re.findall(markdown_content))
    markdown_content = cite_link_re.sub('', markdown_content)

    cite_marker_re = re.compile(r'\s*\[CITE\](?:\([^)]*\))?')
    removed_cite_markers = len(cite_marker_re.findall(markdown_content))
    markdown_content = cite_marker_re.sub('', markdown_content)

    placeholder_link_re = re.compile(r'\[([^\]]+)\]\(链接\)')
    removed_placeholder_links = len(placeholder_link_re.findall(markdown_content))
    markdown_content = placeholder_link_re.sub(r'\1', markdown_content)

    total_removed = removed_cite_links + removed_cite_markers + removed_placeholder_links
    if total_removed:
        print(f"[export-chat] removed_citation_markers={removed_cite_links + removed_cite_markers} placeholder_links={removed_placeholder_links}")

    # Auto-wrap bare mermaid blocks that are not inside ```mermaid fences.
    # Some clients send mermaid code directly without triple-backtick wrappers.
    def _preprocess_mermaid_blocks(md_text):
        # Strict regex: bare mermaid must start with a mermaid keyword on its own line.
        # Optional short frontmatter (max 10 lines) is allowed only when it immediately
        # precedes the keyword and contains simple key:value pairs between two ---
        # delimiters. This prevents false matches like disclaimer/horizontal-rule blocks.
        keyword_re = re.compile(
            r'^(?:graph\s+(?:TD|TB|BT|RL|LR)|flowchart|sequenceDiagram|classDiagram|'
            r'stateDiagram|erDiagram|gantt|pie\b|mindmap|timeline|gitGraph|'
            r'journey|requirementDiagram|C4Context|C4Container|C4Component|'
            r'C4Dynamic|C4Deployment|quadrantChart|block-beta|network|xyc)\b',
            re.MULTILINE
        )
        fence_re = re.compile(r'```mermaid\n(.*?)```', re.DOTALL)
        frontmatter_kv_re = re.compile(r'^\s*[\w-]+\s*:.*$')

        protected_ranges = [(m.start(), m.end()) for m in fence_re.finditer(md_text)]

        def is_protected(pos):
            for start, end in protected_ranges:
                if start <= pos < end:
                    return True
            return False

        def find_frontmatter_start(pos):
            """Return index of opening '---' if a valid short frontmatter precedes pos."""
            # Walk back line by line from pos
            lines_before = md_text[:pos].split('\n')
            # If the line immediately before pos is non-empty, no frontmatter
            if lines_before and lines_before[-1].strip():
                return pos
            # Need at least: [opening ---, 0..N content lines, closing ---, empty/keyword line]
            if len(lines_before) < 3:
                return pos
            # The line just before the keyword must be the closing '---'
            if lines_before[-2].strip() != '---':
                return pos
            # Search backwards for opening '---', max 12 lines total frontmatter
            for i in range(len(lines_before) - 3, max(-1, len(lines_before) - 15), -1):
                line = lines_before[i]
                if line.strip() == '---':
                    # Validate intermediate lines are key:value or empty
                    for j in range(i + 1, len(lines_before) - 2):
                        inner = lines_before[j].strip()
                        if inner and not frontmatter_kv_re.match(inner):
                            return pos
                    # Return start of opening ---
                    return len('\n'.join(lines_before[:i])) + (1 if i else 0)
                if line.strip() and not frontmatter_kv_re.match(line.strip()):
                    # Not valid frontmatter content
                    return pos
            return pos

        replacements = []
        for match in keyword_re.finditer(md_text):
            start = match.start()
            if is_protected(start):
                continue

            block_start = find_frontmatter_start(start)

            # Find end of bare mermaid block. Mermaid blocks can contain blank lines,
            # so we cannot simply stop at the first double blank line. Stop at end of
            # text, a markdown heading, or a line that is clearly normal prose after
            # the diagram has content.
            block_end = len(md_text)
            lines = md_text[start:].split('\n')
            diagram_started = False
            prev_was_non_mermaid = False
            for idx, line in enumerate(lines):
                stripped = line.strip()
                if not stripped:
                    continue
                # Markdown heading is a hard boundary
                if re.match(r'^#{1,6}\s', stripped):
                    block_end = start + sum(len(l) + 1 for l in lines[:idx])
                    break
                # Heuristic: a non-blank line that doesn't look like mermaid syntax
                # after the diagram has content indicates the end of the block.
                if diagram_started and not re.match(
                    r'^\s*(%%|classDef\b|class\b|subgraph\b|end\b|linkStyle\b|click\b|style\b|'
                    r'direction\s+(?:TB|TD|BT|RL|LR)|[a-zA-Z0-9_]+\s*(?:-->|-.->|==>|->|---->|'
                    r'--\s*\|[^|]*\|\s*-->|\[|\(|\{|"|<|/)).*$',
                    line
                ):
                    if prev_was_non_mermaid:
                        block_end = start + sum(len(l) + 1 for l in lines[:idx])
                        break
                    prev_was_non_mermaid = True
                else:
                    diagram_started = True
                    prev_was_non_mermaid = False

            block = md_text[block_start:block_end].strip('\n')
            replacements.append((block_start, block_end, f"```mermaid\n{block}\n```\n"))

        # Apply replacements from end to start to preserve indices
        result = md_text
        for start, end, replacement in sorted(replacements, reverse=True):
            result = result[:start] + replacement + result[end:]

        return result

    markdown_content = _preprocess_mermaid_blocks(markdown_content)

    # Log preprocessed markdown to verify mermaid auto-wrapping
    print(f"[export-chat] preprocessed_markdown_preview=\n{markdown_content[:2000]}{'...' if len(markdown_content) > 2000 else ''}")
    _log_mermaid_blocks(markdown_content, "preprocessed")

    # Sanitize chat_id for safe file names
    safe_chat_id = re.sub(r"[^a-zA-Z0-9_-]", "_", chat_id)
    if not safe_chat_id:
        raise HTTPException(status_code=400, detail="Invalid chat_id")

    timestamp = int(time.time())
    base_name = f"{safe_chat_id}_{timestamp}"

    CHAT_EXPORT_PDF_DIR.mkdir(parents=True, exist_ok=True)
    CHAT_EXPORT_HTML_DIR.mkdir(parents=True, exist_ok=True)

    pdf_path = CHAT_EXPORT_PDF_DIR / f"{base_name}.pdf"
    html_path = CHAT_EXPORT_HTML_DIR / f"{base_name}.html"

    # 1. Process external images (download from FastGPT / other sources) then mermaid
    async def _process_external_images(md):
        """Download external image references (e.g. /api/system/img/...) and replace with local paths."""
        img_pattern = re.compile(r'!\[([^\]]*)\]\(([^)]+)\)')
        matches = list(img_pattern.finditer(md))
        if not matches:
            return md

        images_dir = CHAT_EXPORT_PDF_DIR / f"images_{base_name}"
        images_dir.mkdir(parents=True, exist_ok=True)

        modified_md = md
        for idx, match in enumerate(matches):
            alt = match.group(1)
            src = match.group(2).strip()

            # Resolve external URLs that need proxying/downloading
            original_src = src
            if src.startswith('/api/system/img/'):
                src = f"{FASTGPT_BASE_URL}{src}"
            elif src.startswith('/static-assets/'):
                src = f"{FASTGPT_BASE_URL}{src}"

            # Only download HTTP(S) URLs
            if not src.startswith(('http://', 'https://')):
                continue

            try:
                parsed = urllib.parse.urlparse(src)
                ext = Path(parsed.path).suffix.lower()
                if not ext:
                    ext = '.png'
                local_filename = f"image_{idx}{ext}"
                local_path = images_dir / local_filename
                relative_path = local_path.relative_to(CHAT_EXPORT_DIR)

                proc = await asyncio.create_subprocess_exec(
                    'curl', '-s', '-L', '-o', str(local_path), src,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE
                )
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=30)

                if proc.returncode == 0 and local_path.exists() and local_path.stat().st_size > 0:
                    new_ref = f"![{alt}]({relative_path})"
                    old_ref = match.group(0)
                    modified_md = modified_md.replace(old_ref, new_ref, 1)
                    print(f"✓ Downloaded image {idx}: {original_src} -> {relative_path}")
                else:
                    print(f"✗ Failed to download image {idx}: {original_src} (curl exit {proc.returncode})")

            except Exception as e:
                print(f"✗ Error downloading image {idx} ({original_src}): {e}")

        return modified_md

    def _sanitize_mermaid_code(code):
        """Apply safe automatic fixes to common upstream mermaid syntax errors."""
        original = code
        # Fix malformed dotted arrow labels. Upstream sometimes emits:
        #   -.label.-.>   or   -.label.->
        # Valid mermaid syntax for a labeled dotted arrow is:
        #   -.->|label|
        code = re.sub(
            r'-\.\s*([^<\n|]+?)\s*\.-\.\s*>',
            lambda m: f"-.->|{m.group(1).strip()}|",
            code
        )
        code = re.sub(
            r'-\.\s*([^<\n|]+?)\s*\.-\s*>',
            lambda m: f"-.->|{m.group(1).strip()}|",
            code
        )
        # Fix a third malformed dotted arrow variant where the arrow head is only two dashes:
        #   A -.label.-- B  ->  A -.->|label| B
        code = re.sub(
            r'-\.\s*([^<\n|]+?)\s*\.--\s*>?',
            lambda m: f"-.->|{m.group(1).strip()}|",
            code
        )
        # Fix another malformed dotted arrow variant missing the arrow head entirely:
        #   A -.label.-. B  ->  A -.->|label| B
        code = re.sub(
            r'-\.\s*([^<\n|]+?)\s*\.-\.',
            lambda m: f"-.->|{m.group(1).strip()}|",
            code
        )
        # Fix common LLM artifact "Rootnull"/"rootnull" by dropping the "null" suffix,
        # preserving the casing so it merges with an existing root node when possible.
        code = re.sub(r'\b([Rr]oot)null\b', r'\1', code)
        # Quote node labels that contain HTML line breaks. An unquoted label
        # mixing <br/> with parentheses or other special chars fails to parse
        # (e.g. cns_src[动物实验<br/>(说明书)] -> parse error). Quoted labels
        # parse fine and keep the line break.
        def _quote_br_label(m):
            inner = m.group(2)
            if inner.strip().startswith('"'):
                return m.group(0)
            return f'{m.group(1)}"{inner.replace(chr(34), "#quot;")}"{m.group(3)}'
        fixed_lines = []
        for _line in code.split('\n'):
            if _line.strip().startswith('%%'):
                fixed_lines.append(_line)
                continue
            fixed_lines.append(re.sub(
                r'([\[\({])([^\]})]*?<br[^>\]}]*>[^\]})]*?)([\]})])',
                _quote_br_label, _line, flags=re.IGNORECASE
            ))
        code = '\n'.join(fixed_lines)
        # Fix spaces around commas in 'class' statements. Mermaid's class
        # statement does not tolerate whitespace around commas
        # (e.g. 'class a, b L2' -> parse error); the compact form
        # 'class a,b L2' renders fine. LLMs consistently emit the spaced form.
        code = re.sub(
            r'^(\s*class\s+)(.+)$',
            lambda m: m.group(1) + re.sub(r'\s*,\s*', ',', m.group(2)),
            code,
            flags=re.MULTILINE
        )
        code = _rewrite_subgraph_selfrefs(code)
        if code != original:
            print(f"[export-chat] sanitized_mermaid_code:\n--- before ---\n{original[:500]}\n--- after ---\n{code[:500]}")
        return code

    def _rewrite_subgraph_selfrefs(code):
        """Fix "Setting X as parent of X would create a cycle" render errors.

        Upstream generators often emit edges that use a subgraph's own id as a
        node inside that subgraph's body, e.g.:

            subgraph evidence [证据]
                direction TB
                evidence --> child
            end

        Mermaid rejects this because the implicit node created by the edge would
        be parented to the subgraph with the same id. Edges to/from a subgraph id
        are only legal when declared outside the subgraph body, so move any such
        edge to just after the subgraph's closing ``end``. This is a purely
        structural move: no nodes, edges, or labels are removed.
        """
        out_lines = []
        # stack entries: [subgraph_id, [deferred edge lines]]
        stack = []
        src_edge_re = re.compile(r'^\s*([\w-]+)\s*(-->|---|==>|-\.)')
        tgt_edge_res = (
            re.compile(r'(?:-->|---|==>)\s*([\w-]+)\s*$'),
            re.compile(r'-\..*?->\s*([\w-]+)\s*$'),
        )
        for line in code.split('\n'):
            stripped = line.strip()
            sub_match = re.match(r'subgraph\s+([\w-]+)', stripped)
            if sub_match:
                stack.append([sub_match.group(1), []])
                out_lines.append(line)
                continue
            if stripped == 'end' and stack:
                _sid, deferred = stack.pop()
                out_lines.append(line)
                out_lines.extend(deferred)
                continue
            if stack and not stripped.startswith('%%'):
                ref_id = None
                src_match = src_edge_re.match(line)
                if src_match and any(entry[0] == src_match.group(1) for entry in stack):
                    ref_id = src_match.group(1)
                else:
                    for tgt_re in tgt_edge_res:
                        tgt_match = tgt_re.search(stripped)
                        if tgt_match and any(entry[0] == tgt_match.group(1) for entry in stack):
                            ref_id = tgt_match.group(1)
                            break
                if ref_id:
                    for entry in reversed(stack):
                        if entry[0] == ref_id:
                            entry[1].append(line)
                            break
                    continue
            out_lines.append(line)
        return '\n'.join(out_lines)

    async def _fix_mermaid_with_llm(mermaid_code: str, errors: list, phase: str = "fallback") -> Optional[str]:
        """Ask the local LLM to rewrite invalid or risky mermaid code.

        Args:
            mermaid_code: the current mermaid code.
            errors: list of render error messages from previous attempts (may be empty).
            phase: "preclean" when called before the first render attempt, or "fallback"
                after a render failure.

        Returns:
            The corrected mermaid code (without fences) or None if the LLM
            cannot be reached or does not return a valid fenced block.
        """
        if phase == "preclean":
            prompt = (
                "Clean and normalize the following Mermaid diagram. "
                "Fix invalid syntax such as HTML tags (e.g. <br/>) inside node text, unquoted special characters, and duplicate root nodes. "
                "Preserve every node, edge, subgraph, class definition, style, and all Chinese text exactly. "
                "Do not summarize or omit anything. "
                "Return ONLY the complete corrected Mermaid code inside a single ```mermaid fenced block.\n\n"
                f"```mermaid\n{mermaid_code}\n```"
            )
        else:
            error_history = "\n".join(f"Attempt {i + 1}: {e}" for i, e in enumerate(errors))
            prompt = (
                "The following Mermaid diagram failed to render. "
                "Fix any invalid syntax so it is valid Mermaid code. "
                f"This is attempt {len(errors)}. Previous attempts failed with these errors:\n"
                f"{error_history}\n\n"
                "Return ONLY the corrected Mermaid code inside a ```mermaid fenced block, "
                "with no explanation.\n\n"
                f"```mermaid\n{mermaid_code}\n```"
            )
        llm_base_url = os.environ.get("LLM_BASE_URL", "http://223.108.218.44:54001").rstrip("/")
        llm_api_key = os.environ.get("LLM_API_KEY", "sk-1234")
        # Some deployments include the /v1 suffix in the base URL; avoid /v1/v1/.
        if llm_base_url.endswith("/v1"):
            chat_url = f"{llm_base_url}/chat/completions"
        else:
            chat_url = f"{llm_base_url}/v1/chat/completions"
        headers = {"Content-Type": "application/json"}
        if llm_api_key:
            headers["Authorization"] = f"Bearer {llm_api_key}"
        request_body = {
            "model": "hua-llm",
            "messages": [
                {"role": "system", "content": "You are a Mermaid syntax expert. Clean and normalize Mermaid diagrams. Return only the full corrected code in a ```mermaid block."},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 8192,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        request_json = json.dumps(request_body, ensure_ascii=False)
        print(f"[export-chat] LLM request to {chat_url}, prompt_length={len(prompt)}")
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
                async with session.post(
                    chat_url,
                    headers=headers,
                    data=request_json.encode('utf-8'),
                ) as resp:
                    if resp.status != 200:
                        print(f"[export-chat] LLM fallback returned HTTP {resp.status}")
                        return None
                    data = await resp.json()
            content = data.get("choices", [{}])[0].get("message", {}).get("content")
            if not content:
                print("[export-chat] LLM fallback returned empty content")
                return None

            # Extract code from a ```mermaid ... ``` fence if present
            fence_match = re.search(r"```mermaid\s*\n(.*?)```", content, re.DOTALL)
            if fence_match:
                return fence_match.group(1).strip()

            # Otherwise, if the response is just code without fences, accept it
            return content.strip()
        except Exception as e:
            print(f"[export-chat] LLM fallback failed: {e}")
            return None

    async def _process_mermaid(md, svg_files):
        """Find mermaid code blocks and render them to SVG images.

        Args:
            md: markdown content
            svg_files: dict to populate with relative_svg_path -> absolute_svg_path

        Returns:
            Modified markdown
        """
        mermaid_pattern = re.compile(r'```mermaid\s*\n(.*?)```', re.DOTALL)
        matches = list(mermaid_pattern.finditer(md))

        if not matches:
            return md

        # Create temp directory for mermaid images
        mermaid_dir = CHAT_EXPORT_PDF_DIR / f"mermaid_{base_name}"
        mermaid_dir.mkdir(parents=True, exist_ok=True)

        modified_markdown = md

        async def _run_mmdc(code, mmd_file, img_path):
            """Render a single mermaid diagram to SVG. Returns (ok, stderr_text)."""
            mmd_file.write_text(code, encoding='utf-8')
            # Use timeout command for reliable process group cleanup
            chrome_path = _find_chrome_executable()
            puppeteer_config_path = ROOT / "puppeteer-config.json"
            mermaid_css_path = ROOT / "mermaid-render.css"
            cmd = [
                'timeout', '20',
                'npx', '-y', '@mermaid-js/mermaid-cli',
                '-i', str(mmd_file),
                '-o', str(img_path),
                '-b', 'white',
                '-p', str(puppeteer_config_path),
                '-C', str(mermaid_css_path)
            ]
            env = os.environ.copy()
            # Keep npm/npx caches inside the project so they are writable by the
            # service user and do not depend on /root permissions.
            npm_cache_dir = ROOT / ".npm-cache"
            npm_cache_dir.mkdir(parents=True, exist_ok=True)
            env['HOME'] = str(ROOT)
            env['NPM_CONFIG_CACHE'] = str(npm_cache_dir)
            env['PUPPETEER_EXECUTABLE_PATH'] = chrome_path
            env['PUPPETEER_SKIP_CHROMIUM_DOWNLOAD'] = 'true'
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(mermaid_dir),
                env=env
            )
            try:
                stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                return False, "mermaid rendering timed out (Chrome/puppeteer hang)"

            stderr_text = stderr.decode()
            # timeout command returns 124 on timeout
            if proc.returncode == 124:
                return False, "mermaid rendering timed out (Chrome/puppeteer hang)"

            ok = proc.returncode == 0 and img_path.exists()
            return ok, stderr_text

        for idx, match in enumerate(matches):
            original_code = match.group(1).strip()
            mermaid_code = _sanitize_mermaid_code(original_code)
            img_filename = f"mermaid_{idx}.svg"
            img_path = mermaid_dir / img_filename
            mmd_file = mermaid_dir / f"diagram_{idx}.mmd"
            old_block = match.group(0)
            err = ""
            llm_fixed = False

            try:
                max_attempts = 3
                errors = []
                ok = False
                stderr = ""

                # Validate the RAW input code with a throwaway render so the API
                # response can acknowledge whether the caller's original mermaid
                # was renderable before any automatic fixes were applied.
                validate_path = mermaid_dir / f"mermaid_{idx}.validate.svg"
                input_ok, input_stderr = await _run_mmdc(original_code, mmd_file, validate_path)
                validate_path.unlink(missing_ok=True)
                report = {
                    "index": idx,
                    "input_valid": input_ok,
                    "input_error": "" if input_ok else input_stderr[:300],
                    "rendered": False,
                    "rewritten": False,
                }
                mermaid_report.append(report)
                if not input_ok:
                    print(f"[export-chat] diagram {idx} raw input is not valid mermaid: {input_stderr[:200]}")

                # Primary path: pre-clean the diagram with the LLM before rendering.
                # This fixes issues like <br/> in node text before mmdc silently produces an empty SVG.
                print(f"[export-chat] Pre-cleaning mermaid diagram {idx} with LLM")
                preclean_code = await _fix_mermaid_with_llm(mermaid_code, [], phase="preclean")
                if preclean_code:
                    mermaid_code = _sanitize_mermaid_code(preclean_code)
                    llm_fixed = True
                    print(f"[export-chat] LLM pre-clean succeeded for diagram {idx} (code length {len(mermaid_code)})")
                else:
                    print(f"[export-chat] LLM pre-clean failed for diagram {idx}; using original code")

                for attempt in range(max_attempts):
                    ok, stderr = await _run_mmdc(mermaid_code, mmd_file, img_path)
                    if ok:
                        break
                    err = stderr[:500]
                    errors.append(err)
                    print(f"✗ Failed to render mermaid diagram {idx} (attempt {attempt + 1}/{max_attempts}): {err}")

                    # On the last attempt, don't call the LLM again; just keep the failure.
                    if attempt == max_attempts - 1:
                        break

                    fixed_code = await _fix_mermaid_with_llm(mermaid_code, errors, phase="fallback")
                    if fixed_code:
                        print(f"[export-chat] LLM fallback attempt {attempt + 1} for diagram {idx}")
                        mermaid_code = _sanitize_mermaid_code(fixed_code)
                        llm_fixed = True
                    else:
                        break

                if ok and img_path.exists():
                    relative_img_path = img_path.relative_to(CHAT_EXPORT_DIR)
                    new_block = f"![Mermaid Diagram]({relative_img_path})"
                    modified_markdown = modified_markdown.replace(old_block, new_block)
                    svg_files[str(relative_img_path)] = str(img_path)
                    report["rendered"] = True
                    report["rewritten"] = (mermaid_code != original_code)
                    if not llm_fixed:
                        print(f"✓ Rendered mermaid diagram {idx} to {img_path.name}")
                    else:
                        print(f"✓ Rendered mermaid diagram {idx} (LLM-corrected) to {img_path.name}")
                else:
                    err_text = err or "unknown mmdc error"
                    print(f"✗ Keeping original mermaid block for diagram {idx}")
                    fallback_block = (
                        f"```mermaid\n{original_code}\n```\n\n"
                        f"<div class=\"mermaid-error\" style=\"color:#c00;font-size:12px;\">"
                        f"Diagram could not be rendered: {html.escape(err_text)}"
                        f"</div>"
                    )
                    modified_markdown = modified_markdown.replace(old_block, fallback_block)

                # Clean up temp .mmd file
                mmd_file.unlink(missing_ok=True)

            except Exception as e:
                print(f"✗ Error rendering mermaid diagram {idx}: {e}")
                traceback.print_exc()
                if not any(r["index"] == idx for r in mermaid_report):
                    mermaid_report.append({
                        "index": idx,
                        "input_valid": False,
                        "input_error": str(e)[:300],
                        "rendered": False,
                        "rewritten": False,
                    })
                fallback_block = (
                    f"```mermaid\n{original_code}\n```\n\n"
                    f"<div class=\"mermaid-error\" style=\"color:#c00;font-size:12px;\">"
                    f"Diagram render error: {html.escape(str(e))}"
                    f"</div>"
                )
                modified_markdown = modified_markdown.replace(old_block, fallback_block)
                mmd_file.unlink(missing_ok=True)

        return modified_markdown

    def _build_markdown_pdf(html_path_local):
        """Build PDF by printing the HTML through Chrome headless (best SVG support)."""
        chrome_path = _find_chrome_executable()
        if not Path(chrome_path).exists():
            raise RuntimeError(f"Chrome not found at {chrome_path}")

        cmd = [
            chrome_path,
            '--headless',
            '--no-sandbox',
            '--disable-gpu',
            '--disable-dev-shm-usage',
            '--disable-setuid-sandbox',
            '--no-pdf-header-footer',
            '--run-all-compositor-stages-before-draw',
            f'--print-to-pdf={str(pdf_path)}',
            f'file://{str(html_path_local)}'
        ]

        result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise RuntimeError(f"Chrome PDF printing failed: {result.stderr[:500]}")
        if not pdf_path.exists() or pdf_path.stat().st_size == 0:
            raise RuntimeError("Chrome PDF printing produced no output")

    def _build_markdown_html(content, svg_files):
        """Build a high-quality HTML preview with inline SVG mermaid diagrams and images."""
        from markdown_pdf import MarkdownPdf, Section

        def normalize_headings(md_text):
            heading_levels = []
            for line in md_text.split('\n'):
                match = re.match(r'^(#+)\s', line)
                if match:
                    heading_levels.append(len(match.group(1)))

            if not heading_levels:
                return f"# GK充电宝对话PDF输出\n\n{md_text}"

            min_level = min(heading_levels)
            offset = min_level - 1

            if offset > 0:
                def adjust_heading(match):
                    hashes = match.group(1)
                    new_level = max(1, len(hashes) - offset)
                    return '#' * new_level + match.group(0)[len(hashes):]

                md_text = re.sub(r'^(#+)\s', adjust_heading, md_text, flags=re.MULTILINE)

            return md_text

        normalized_markdown = normalize_headings(content)
        pdf = MarkdownPdf()
        html_body = pdf.add_section(Section(normalized_markdown, root=str(CHAT_EXPORT_DIR)))

        # Inline images to make HTML self-contained and avoid path issues
        img_pattern = re.compile(r'<img src="([^"]+)" alt="([^"]*)"\s*/?>')

        def replace_img(match):
            src = match.group(1)
            alt = match.group(2)
            abs_path = svg_files.get(src)
            if not abs_path:
                # Try resolving relative to CHAT_EXPORT_DIR
                abs_path = str(CHAT_EXPORT_DIR / src)

            try:
                path_obj = Path(abs_path)
                if not path_obj.exists():
                    return match.group(0)

                if src.lower().endswith('.svg'):
                    svg_content = path_obj.read_text(encoding='utf-8')
                    # Strip XML declaration if present
                    svg_content = re.sub(r'\s*<\?xml[^?]*\?>\s*', '', svg_content, count=1)
                    # Add alt text as aria-label if not present
                    if 'aria-label' not in svg_content and alt:
                        svg_content = svg_content.replace('<svg', f'<svg aria-label="{alt}"', 1)
                    return svg_content
                else:
                    # Inline raster images as base64 data URI
                    mime_type = {
                        '.png': 'image/png',
                        '.jpg': 'image/jpeg',
                        '.jpeg': 'image/jpeg',
                        '.gif': 'image/gif',
                        '.webp': 'image/webp',
                    }.get(path_obj.suffix.lower(), 'application/octet-stream')
                    data = path_obj.read_bytes()
                    b64 = base64.b64encode(data).decode('utf-8')
                    return f'<img src="data:{mime_type};base64,{b64}" alt="{alt}" style="max-width:100%;height:auto;" />'
            except Exception as e:
                print(f"✗ Failed to inline image {src}: {e}")
                return match.group(0)

        html_body = img_pattern.sub(replace_img, html_body)

        # Embed brand logos as base64 data URIs for the print header
        def embed_logo(path: Path) -> Optional[str]:
            if not path.exists():
                return None
            try:
                suffix = path.suffix.lower()
                mime_type = {
                    '.png': 'image/png',
                    '.jpg': 'image/jpeg',
                    '.jpeg': 'image/jpeg',
                    '.gif': 'image/gif',
                    '.webp': 'image/webp',
                }.get(suffix, 'application/octet-stream')
                b64 = base64.b64encode(path.read_bytes()).decode('utf-8')
                return f"data:{mime_type};base64,{b64}"
            except Exception as e:
                print(f"✗ Failed to embed logo {path}: {e}")
                return None

        huamed_logo_path = ROOT / "properties" / "huamed logo.png"
        gk_logo_path = ROOT / "properties" / "GK Charger LOGO.png"
        huamed_logo_data = embed_logo(huamed_logo_path)
        gk_logo_data = embed_logo(gk_logo_path)

        header_html = ""
        logo_block = ""
        if huamed_logo_data and gk_logo_data:
            logo_block = f'''
                <div class="header-logos">
                    <img class="logo-huamed" src="{huamed_logo_data}" alt="Hua Medicine" />
                    <img class="logo-gk" src="{gk_logo_data}" alt="GK Charger" />
                </div>'''
        disclaimer_text = "本内容由AI生成，仅供内部学习使用，分享前请先核对内容准确。最终华堂宁产品相关信息以说明书为准。"
        header_html = f'''
            <div class="print-header">
                {logo_block}
                <div class="header-disclaimer">{disclaimer_text}</div>
            </div>'''
        footer_html = ""

        html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>GK充电宝对话PDF输出</title>
    <style>
        :root {{
            --bg: #ffffff;
            --text: #1f2937;
            --link: #2563eb;
            --border: #e5e7eb;
            --code-bg: #f3f4f6;
        }}
        @page {{ margin: 0; }}
        * {{ box-sizing: border-box; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
            line-height: 1.6;
            color: var(--text);
            background: var(--bg);
            margin: 0;
            padding: 0;
        }}
        .print-wrapper {{
            width: 100%;
            border-collapse: collapse;
        }}
        .print-wrapper thead td {{ padding: 0; }}
        .print-header {{
            padding: 0.75rem 1.5rem;
            border-bottom: 1px solid var(--border);
        }}
        .print-header img {{
            display: block;
            width: auto;
        }}
        .logo-huamed {{ height: 40px; }}
        .logo-gk {{ height: 50px; }}
        .header-logos {{
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 0.5rem;
        }}
        .header-disclaimer {{
            text-align: center;
            font-size: 0.75rem;
            color: #856404;
            background: #fff3cd;
            padding: 0.5rem 0.75rem;
            border: 1px solid #ffeaa7;
            border-radius: 4px;
            line-height: 1.5;
        }}
        .print-wrapper tfoot td {{ padding: 0; }}
        .print-footer {{
            text-align: center;
            font-size: 0.75rem;
            color: #6b7280;
            padding: 0.75rem 1.5rem;
            border-top: 1px solid var(--border);
        }}
        .print-wrapper tbody td {{ padding: 0; }}
        .print-content {{
            max-width: 900px;
            margin: 0 auto;
            padding: 1.5rem;
        }}
        .download-bar {{
            margin-bottom: 1.5rem;
            padding: 0.75rem 1rem;
            background: var(--code-bg);
            border: 1px solid var(--border);
            border-radius: 6px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            gap: 1rem;
        }}
        .download-bar > div {{
            display: flex;
            gap: 0.5rem;
        }}
        .download-bar .btn {{
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            padding: 0.45rem 0.9rem;
            background: var(--link);
            color: #fff;
            border: none;
            border-radius: 5px;
            font: inherit;
            font-weight: 500;
            text-decoration: none;
            cursor: pointer;
        }}
        .download-bar .btn:hover {{ background: #1d4ed8; }}
        .download-bar .btn-miniapp {{
            background: #07c160;
        }}
        .download-bar .btn-miniapp:hover {{ background: #06ad56; }}
        .download-bar .btn-text {{
            display: flex;
            flex-direction: column;
            align-items: flex-start;
            line-height: 1.25;
        }}
        .download-bar .btn-title {{
            font-weight: 600;
            color: #fff;
        }}
        .download-bar .btn-sub {{
            font-size: 0.68rem;
            font-weight: 400;
            color: #fff;
            white-space: nowrap;
        }}
        .download-bar span {{
            font-size: 1.15rem;
            font-weight: 600;
            color: var(--text);
        }}
        @media (max-width: 640px) {{
            .download-bar {{
                flex-wrap: wrap;
            }}
            .download-bar > div {{
                width: 100%;
            }}
            .download-bar .btn {{
                flex: 1;
                justify-content: center;
                margin-left: 0;
                padding: 0.5rem 0.4rem;
            }}
            .download-bar .btn-text {{
                align-items: center;
            }}
        }}
        h1, h2, h3, h4, h5, h6 {{ line-height: 1.3; margin-top: 1.5em; margin-bottom: 0.5em; }}
        h1 {{ font-size: 2em; border-bottom: 2px solid var(--border); padding-bottom: 0.3em; }}
        h2 {{ font-size: 1.5em; border-bottom: 1px solid var(--border); padding-bottom: 0.3em; }}
        p {{ margin: 0.8em 0; }}
        a {{ color: var(--link); text-decoration: none; }}
        a:hover {{ text-decoration: underline; }}
        code {{
            background: var(--code-bg);
            padding: 0.2em 0.4em;
            border-radius: 3px;
            font-family: "SFMono-Regular", Consolas, "Liberation Mono", Menlo, monospace;
            font-size: 0.9em;
        }}
        pre {{
            background: var(--code-bg);
            padding: 1em;
            border-radius: 6px;
            overflow-x: auto;
        }}
        pre code {{ background: transparent; padding: 0; }}
        blockquote {{
            border-left: 4px solid var(--border);
            margin: 1em 0;
            padding: 0 1em;
            color: #4b5563;
        }}
        ul, ol {{ padding-left: 1.5em; }}
        table {{
            border-collapse: collapse;
            width: 100%;
            margin: 1em 0;
        }}
        th, td {{ border: 1px solid var(--border); padding: 0.5em; text-align: left; }}
        th {{ background: var(--code-bg); }}
        svg {{ max-width: 100%; height: auto; display: block; margin: 1em 0; }}
        img {{ max-width: 100%; height: auto; }}
        @media print {{
            .download-bar {{ display: none; }}
            svg {{ break-inside: avoid; }}
        }}
    </style>
</head>
<body>
    <table class="print-wrapper">
        <thead>
            <tr>
                <td>
                    {header_html}
                </td>
            </tr>
        </thead>
        <tbody>
            <tr>
                <td>
                    <div class="download-bar">
                        <span>GK充电宝对话PDF输出</span>
                        <div>
                            <a class="btn" href="/chat-exports/{base_name}.pdf" download="{base_name}.pdf">
                                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                    <polyline points="7 10 12 15 17 10"></polyline>
                                    <line x1="12" y1="15" x2="12" y2="3"></line>
                                </svg>
                                <span class="btn-text">
                                    <span class="btn-title">下载 PDF</span>
                                    <span class="btn-sub">适用于电脑端浏览器下载</span>
                                </span>
                            </a>
                            <button type="button" class="btn btn-miniapp" id="miniapp-download" hidden onclick="downloadInMiniapp()">
                                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                                    <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                    <polyline points="7 10 12 15 17 10"></polyline>
                                    <line x1="12" y1="15" x2="12" y2="3"></line>
                                </svg>
                                <span class="btn-text">
                                    <span class="btn-title">小程序内下载</span>
                                    <span class="btn-sub">适用于GK充电宝手机端下载</span>
                                </span>
                            </button>
                        </div>
                    </div>
                    <div class="print-content">
{html_body}
                    </div>
                </td>
            </tr>
        </tbody>
        <tfoot>
            <tr>
                <td>
                    {footer_html}
                </td>
            </tr>
        </tfoot>
    </table>
    <script src="https://res.wx.qq.com/open/js/jweixin-1.6.0.js"></script>
    <script>
        (function() {{
            const pdfUrl = '/chat-exports/{base_name}.pdf';
            const miniappPage = '/pages/download/download';

            function isWechatMiniapp() {{
                return (
                    typeof wx !== 'undefined' &&
                    wx.miniProgram &&
                    typeof wx.miniProgram.getEnv === 'function'
                );
            }}

            window.downloadInMiniapp = function() {{
                if (!isWechatMiniapp()) {{
                    alert('请在微信小程序中打开');
                    return;
                }}
                const fullUrl = window.location.origin + pdfUrl;
                wx.miniProgram.navigateTo({{
                    url: miniappPage + '?url=' + encodeURIComponent(fullUrl) + '&filename={base_name}.pdf'
                }});
            }};

            // Show the miniapp download button only when running inside a WeChat miniapp.
            if (isWechatMiniapp()) {{
                document.getElementById('miniapp-download').style.display = 'inline-flex';
            }}
        }})();
    </script>
</body>
</html>"""

        html_path.write_text(html_doc, encoding='utf-8')
        return html_doc

    try:
        # Process external images first, then mermaid diagrams
        svg_files = {}
        mermaid_report = []
        md_after_images = await _process_external_images(markdown_content)
        processed_markdown = await _process_mermaid(md_after_images, svg_files)

        # Build high-quality HTML directly (avoid PDF -> HTML conversion losses)
        await asyncio.to_thread(_build_markdown_html, processed_markdown, svg_files)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Markdown/HTML processing failed: {str(e)[:200]}")

    if not html_path.exists():
        raise HTTPException(status_code=500, detail="HTML file was not generated")

    # 2. Build PDF by printing the HTML through Chrome headless (best SVG support)
    try:
        await asyncio.to_thread(_build_markdown_pdf, html_path)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"PDF generation failed: {str(e)[:200]}")

    if not pdf_path.exists():
        raise HTTPException(status_code=500, detail="PDF file was not generated")

    created_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    token_count = _count_tokens(markdown_content)

    return {
        "url": f"/chat-exports/{base_name}.html",
        "created_at": created_at,
        "token_count": token_count,
        # Per-diagram mermaid acknowledgment: whether the caller's raw input
        # code was valid, whether it had to be rewritten, and whether the
        # final diagram rendered.
        "mermaid": mermaid_report,
    }
_NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
}


def _file_response(file_path: Path, media_type: str) -> FileResponse:
    """Return a FileResponse that instructs browsers not to cache the file."""
    return FileResponse(str(file_path), media_type=media_type, headers=_NO_CACHE_HEADERS)


# --- Static File Serving ---
@app.get("/")
async def serve_index():
    file_path = ROOT / "index.html"
    if file_path.is_file():
        return _file_response(file_path, "text/html")
    raise HTTPException(status_code=404, detail="Not Found")

@app.get("/admin")
@app.get("/admin/")
async def serve_admin():
    file_path = ROOT / "admin.html"
    if file_path.is_file():
        return _file_response(file_path, "text/html")
    raise HTTPException(status_code=404, detail="Not Found")

@app.get("/admin.html")
async def serve_admin_html():
    return RedirectResponse(url="/admin", status_code=302, headers=_NO_CACHE_HEADERS)

@app.get("/login")
@app.get("/login/")
async def serve_login():
    file_path = ROOT / "login.html"
    if file_path.is_file():
        return _file_response(file_path, "text/html")
    raise HTTPException(status_code=404, detail="Not Found")

@app.get("/login.html")
async def serve_login_html():
    return RedirectResponse(url="/login", status_code=302, headers=_NO_CACHE_HEADERS)

@app.get("/faq")
@app.get("/faq/")
async def serve_faq():
    file_path = ROOT / "faq.html"
    if file_path.is_file():
        return _file_response(file_path, "text/html")
    raise HTTPException(status_code=404, detail="Not Found")

@app.get("/faq.html")
async def serve_faq_html():
    return RedirectResponse(url="/faq", status_code=302, headers=_NO_CACHE_HEADERS)

@app.get("/items")
@app.get("/items/")
@app.get("/items.html")
async def serve_items_redirect():
    # The standalone items editor was removed; the /faq page now covers it.
    return RedirectResponse(url="/faq", status_code=302, headers=_NO_CACHE_HEADERS)

# --- HTML Paper Serving ---
HTML_PAPER_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"
MARKDOWN_PAPER_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "markdown"
TRANSLATION_DIR = HTML_PAPER_DIR.parent / "translations"
TRANSLATION_DIR.mkdir(parents=True, exist_ok=True)

_PAPER_ID_RE = re.compile(r"^sha256_[0-9a-f]{64}$")


def _inject_paper_reader(html_text: str, paper_id: str) -> str:
    """Inject the paper-reader CSS/JS into a paper HTML response.

    CSS and JS are inlined so the panel works even when an upstream reverse
    proxy does not serve /src/ static files with the correct MIME types.
    """
    if 'id="paper-reader-toolbar"' in html_text:
        return html_text

    css_injection = _paper_reader_inline_css()
    js_injection = _paper_reader_inline_js(paper_id)

    # Replace any existing external paper-reader references with inlined versions.
    # Use a lambda replacement so JS/CSS content is not parsed as a re template.
    html_text, css_repl = re.subn(
        r'<link[^>]*href="/src/css/paper-reader\.css"[^>]*>',
        lambda _m: css_injection,
        html_text,
    )
    html_text, js_repl = re.subn(
        r'<script[^>]*src="/src/js/paper-reader\.js"[^>]*>.*?</script>',
        lambda _m: js_injection,
        html_text,
        flags=re.DOTALL,
    )

    # If no external references were present, inject fresh before the closing tag.
    if css_repl == 0 and js_repl == 0:
        injection = f'{css_injection}\n{js_injection}\n'
        if "</body>" in html_text:
            return html_text.replace("</body>", f"{injection}</body>", 1)
        if "</html>" in html_text:
            return html_text.replace("</html>", f"{injection}</html>", 1)
        return html_text + "\n" + injection
    return html_text


@app.get("/papers/{paper_id}.html")
async def serve_paper_html(paper_id: str, request: Request):
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    file_path = HTML_PAPER_DIR / f"{paper_id}.html"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="HTML version not found")
    html_text = file_path.read_text(encoding="utf-8", errors="replace")
    html_text = _inject_paper_reader(html_text, paper_id)
    return Response(
        content=html_text,
        media_type="text/html",
        headers=_NO_CACHE_HEADERS,
    )


@app.get("/api/papers/{paper_id}/translation")
async def get_paper_translation(paper_id: str, lang: str = Query("zh")):
    """Return a cached or freshly generated translation of the paper text spans."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    if lang not in ("zh", "en"):
        raise HTTPException(status_code=400, detail="lang must be 'zh' or 'en'")

    html_path = HTML_PAPER_DIR / f"{paper_id}.html"
    if not html_path.is_file():
        raise HTTPException(status_code=404, detail="HTML file not found")

    cache_path = TRANSLATION_DIR / f"{paper_id}.{lang}.json"
    if cache_path.is_file() and cache_path.stat().st_mtime >= html_path.stat().st_mtime:
        return JSONResponse(content=json.loads(cache_path.read_text(encoding="utf-8")), headers=_NO_CACHE_HEADERS)

    html_text = html_path.read_text(encoding="utf-8", errors="replace")
    spans = extract_paper_html_text_spans(html_text)
    if not spans:
        return JSONResponse(content={"paper_id": paper_id, "lang": lang, "translations": []}, headers=_NO_CACHE_HEADERS)

    # Chunk spans by character length to keep LLM requests reasonable
    chunks: list[list[tuple[int, str]]] = []
    current_chunk: list[tuple[int, str]] = []
    current_len = 0
    max_chunk_len = 800
    for idx, text in spans:
        if current_len + len(text) > max_chunk_len and current_chunk:
            chunks.append(current_chunk)
            current_chunk = []
            current_len = 0
        current_chunk.append((idx, text))
        current_len += len(text)
    if current_chunk:
        chunks.append(current_chunk)

    target_lang_name = "Chinese" if lang == "zh" else "English"
    semaphore = asyncio.Semaphore(3)

    async def translate_chunk(chunk_index: int, chunk: list[tuple[int, str]]) -> list[dict]:
        async with semaphore:
            payload = [{"idx": idx, "text": text} for idx, text in chunk]
            prompt = _build_translation_prompt(payload, target_lang_name)
            print(f"[translation] paper={paper_id} chunk={chunk_index+1}/{len(chunks)} chars={len(prompt)}")
            content = await call_paper_llm(
                [
                    {"role": "system", "content": f"You are a precise scientific/medical translator into {target_lang_name}."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
                max_tokens=4096,
            )
            if not content:
                raise HTTPException(status_code=502, detail=f"LLM translation failed for chunk {chunk_index+1}")
            parsed = _parse_llm_delimited_translations(content)
            if not parsed:
                raise HTTPException(status_code=502, detail=f"Could not parse LLM translation response for chunk {chunk_index+1}")
            return parsed

    chunk_results = await asyncio.gather(*[translate_chunk(i, chunk) for i, chunk in enumerate(chunks)])
    translations: list[dict] = []
    for result in chunk_results:
        translations.extend(result)

    result = {"paper_id": paper_id, "lang": lang, "translations": translations}
    cache_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    return JSONResponse(content=result, headers=_NO_CACHE_HEADERS)


@app.post("/api/papers/{paper_id}/translate-batch")
async def translate_paper_batch(paper_id: str, request: Request):
    """Translate a small batch of paper text spans (used by the in-page reader)."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")

    body = await request.json()
    lang = str(body.get("lang", "zh"))
    spans = body.get("spans", [])
    if lang not in ("zh", "en"):
        raise HTTPException(status_code=400, detail="lang must be 'zh' or 'en'")
    if not isinstance(spans, list) or not spans:
        raise HTTPException(status_code=400, detail="spans array required")
    if len(spans) > 60:
        raise HTTPException(status_code=400, detail="spans array too large (max 60)")

    target_lang_name = "Chinese" if lang == "zh" else "English"
    prompt = _build_translation_prompt(spans, target_lang_name)
    content = await call_paper_llm(
        [
            {"role": "system", "content": f"You are a precise scientific/medical translator into {target_lang_name}."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.2,
        max_tokens=4096,
    )
    if not content:
        raise HTTPException(status_code=502, detail="LLM translation failed")
    parsed = _parse_llm_delimited_translations(content)
    if not parsed:
        raise HTTPException(status_code=502, detail="Could not parse LLM translation response")
    return JSONResponse(content={"paper_id": paper_id, "lang": lang, "translations": parsed}, headers=_NO_CACHE_HEADERS)


@app.get("/api/papers/{paper_id}/insights")
async def get_paper_insights(paper_id: str, lang: str = Query("en")):
    """Return structured paper insights in the requested language (cached)."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    if lang not in ("zh", "en"):
        raise HTTPException(status_code=400, detail="lang must be 'zh' or 'en'")

    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Paper not found")
        paper = row_to_dict(row)
        # Return cached insights if available
        cached = conn.execute("SELECT en_json, zh_json FROM paper_insights WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()

    if cached:
        try:
            data = json.loads(cached["en_json"] if lang == "en" else cached["zh_json"])
            return JSONResponse(content={"paper_id": paper_id, "lang": lang, "sections": data}, headers=_NO_CACHE_HEADERS)
        except json.JSONDecodeError:
            pass

    # Build source content: markdown > full_text > html text
    source_parts = [f"Title: {paper.get('title') or ''}", f"Authors: {', '.join(paper.get('authors') or [])}"]
    if paper.get("abstract"):
        source_parts.append(f"Abstract: {paper['abstract']}")

    full_content = ""
    md_path = MARKDOWN_PAPER_DIR / f"{paper_id}.md"
    if md_path.is_file():
        full_content = md_path.read_text(encoding="utf-8", errors="replace")
    elif paper.get("full_text"):
        full_content = paper["full_text"]
    else:
        html_path = HTML_PAPER_DIR / f"{paper_id}.html"
        if html_path.is_file():
            spans = extract_paper_html_text_spans(html_path.read_text(encoding="utf-8", errors="replace"))
            full_content = "\n".join(text for _, text in spans[:500])  # limit to first 500 spans
    if full_content:
        source_parts.append(f"Paper content:\n{full_content[:12000]}")

    prompt = (
        "Read the following scientific paper information and produce a structured insight summary "
        "in BOTH English and Chinese. Return a single JSON object with two top-level keys 'en' and 'zh'. "
        "Each key maps to an object with these exact keys: summary, key_findings, methods, "
        "clinical_implications, limitations. Keep each value to 1-3 concise paragraphs. "
        "The English and Chinese content must correspond section-by-section.\n\n"
        + "\n\n".join(source_parts)
    )
    content = await call_paper_llm(
        [
            {"role": "system", "content": "You are a medical/scientific literature analyst. Return only the requested JSON."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.3,
        max_tokens=4096,
    )
    if not content:
        raise HTTPException(status_code=502, detail="LLM insight generation failed")

    # Robust JSON extraction
    insight_json = None
    try:
        insight_json = json.loads(content)
    except json.JSONDecodeError:
        fence = re.search(r"```(?:json)?\s*\n(.*?)\n```", content, re.DOTALL)
        if fence:
            try:
                insight_json = json.loads(fence.group(1).strip())
            except json.JSONDecodeError:
                pass
    if not isinstance(insight_json, dict):
        raise HTTPException(status_code=502, detail="Could not parse LLM insight response")

    en_data = insight_json.get("en") or {}
    zh_data = insight_json.get("zh") or {}
    conn = get_db()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO paper_insights (paper_id, en_json, zh_json, updated_at) VALUES (?, ?, ?, datetime('now'))",
            (paper_id, json.dumps(en_data, ensure_ascii=False), json.dumps(zh_data, ensure_ascii=False)),
        )
        conn.commit()
    finally:
        conn.close()

    data = en_data if lang == "en" else zh_data
    return JSONResponse(content={"paper_id": paper_id, "lang": lang, "sections": data}, headers=_NO_CACHE_HEADERS)


# --- Paper camel-ai agent ---
from paper_agent import stream_paper_agent


async def ensure_paper_markdown(paper_id: str) -> Optional[Path]:
    """Return the markdown path for a paper, generating it on demand if needed."""
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT file_path, markdown_path FROM papers WHERE paper_id = ?", (paper_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return None

    file_path = row["file_path"]
    markdown_path = row["markdown_path"]

    if markdown_path:
        md_file = ROOT / "archive" / "_unsorted" / "Library" / markdown_path
        if md_file.is_file():
            return md_file

    output_path = MARKDOWN_PAPER_DIR / f"{paper_id}.md"
    pdf_path = ROOT / "archive" / "_unsorted" / "Library" / file_path

    # Try MinerU conversion if PDF exists and is not too large
    if pdf_path.is_file() and pdf_path.stat().st_size <= 200 * 1024 * 1024:
        try:
            def _run_mineru():
                MARKDOWN_PAPER_DIR.mkdir(parents=True, exist_ok=True)
                md = convert_single_pdf(pdf_path, paper_id)
                output_path.write_text(md, encoding="utf-8")

            await asyncio.to_thread(_run_mineru)
        except Exception:
            output_path = None

    # Fallback: extract text from HTML if MinerU failed or PDF too large
    if not output_path or not output_path.is_file():
        html_path = HTML_PAPER_DIR / f"{paper_id}.html"
        if html_path.is_file():
            MARKDOWN_PAPER_DIR.mkdir(parents=True, exist_ok=True)
            spans = extract_paper_html_text_spans(html_path.read_text(encoding="utf-8", errors="replace"))
            text = "\n\n".join(text for _, text in spans)
            output_path = MARKDOWN_PAPER_DIR / f"{paper_id}.md"
            output_path.write_text(text, encoding="utf-8")

    if not output_path.is_file():
        return None

    relative_md_path = f"01_curated/markdown/{paper_id}.md"
    conn = get_db()
    try:
        conn.execute(
            "UPDATE papers SET markdown_path = ?, updated_at = datetime('now') WHERE paper_id = ?",
            (relative_md_path, paper_id),
        )
        conn.commit()
    finally:
        conn.close()

    return output_path


def _get_paper_for_agent(paper_id: str) -> Optional[dict]:
    conn = get_db()
    try:
        row = conn.execute("SELECT * FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
        return row_to_dict(row) if row else None
    finally:
        conn.close()


def _get_markdown_text(paper_id: str) -> Optional[str]:
    conn = get_db()
    try:
        row = conn.execute("SELECT markdown_path FROM papers WHERE paper_id = ?", (paper_id,)).fetchone()
    finally:
        conn.close()
    if not row or not row["markdown_path"]:
        return None
    md_file = ROOT / "archive" / "_unsorted" / "Library" / row["markdown_path"]
    if not md_file.is_file():
        return None
    return md_file.read_text(encoding="utf-8", errors="replace")


@app.post("/api/papers/{paper_id}/agent-chat")
async def agent_chat_about_paper(paper_id: str, request: Request):
    """Stream a retrieval-augmented answer about a specific paper as SSE.

    Uses camel-ai ChatAgent with native tool use. Markdown is generated on demand
    if missing; the agent has access to paper metadata, pre-generated insights,
    and searchable markdown sections.
    """
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")

    body = await request.json()
    messages = body.get("messages", [])
    lang = str(body.get("lang", "en"))
    if lang not in ("zh", "en"):
        lang = "en"
    if not isinstance(messages, list) or not messages:
        raise HTTPException(status_code=400, detail="messages array required")

    user_question = messages[-1].get("content", "")
    if not user_question:
        raise HTTPException(status_code=400, detail="Last message content is empty")

    paper = _get_paper_for_agent(paper_id)
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")

    # Prepare markdown on demand
    md_path = await ensure_paper_markdown(paper_id)
    md_text = _get_markdown_text(paper_id)
    if not md_path and not md_text:
        raise HTTPException(status_code=502, detail="Could not prepare paper text")

    async def event_generator():
        try:
            async for delta, done, full in stream_paper_agent(paper, md_text, messages, lang):
                if done:
                    yield f"data: {json.dumps({'done': True, 'full': full})}\n\n"
                elif delta:
                    yield f"data: {json.dumps({'delta': delta})}\n\n"
        except Exception as e:
            traceback.print_exc()
            yield f"data: {json.dumps({'error': str(e)})}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream", headers=_NO_CACHE_HEADERS)


def _migrate_paper_chat_history() -> None:
    """One-time migration from the legacy single-conversation table to sessions."""
    conn = get_auth_db()
    try:
        legacy = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='paper_chat_history'"
        ).fetchone()
        if not legacy:
            return
        rows = conn.execute(
            "SELECT user_id, paper_id, messages_json FROM paper_chat_history"
        ).fetchall()
        for row in rows:
            already = conn.execute(
                "SELECT 1 FROM _paper_chat_history_migrated WHERE user_id = ? AND paper_id = ?",
                (row["user_id"], row["paper_id"]),
            ).fetchone()
            if already:
                continue
            messages = []
            try:
                data = json.loads(row["messages_json"])
                if isinstance(data, dict) and isinstance(data.get("messages"), list):
                    messages = data["messages"]
                elif isinstance(data, list):
                    messages = data
            except json.JSONDecodeError:
                messages = []
            if messages:
                title = messages[0].get("content", "")[:40] or "Saved conversation"
                conn.execute(
                    """
                    INSERT INTO paper_chat_sessions (user_id, paper_id, title, messages_json, updated_at)
                    VALUES (?, ?, ?, ?, datetime('now'))
                    """,
                    (
                        row["user_id"],
                        row["paper_id"],
                        title,
                        json.dumps({"messages": messages}, ensure_ascii=False),
                    ),
                )
            conn.execute(
                "INSERT OR REPLACE INTO _paper_chat_history_migrated (user_id, paper_id) VALUES (?, ?)",
                (row["user_id"], row["paper_id"]),
            )
        conn.commit()
    finally:
        conn.close()


def _count_messages(conn, session_id: int) -> int:
    row = conn.execute(
        "SELECT messages_json FROM paper_chat_sessions WHERE id = ?", (session_id,)
    ).fetchone()
    if not row:
        return 0
    try:
        data = json.loads(row["messages_json"])
        if isinstance(data, dict) and isinstance(data.get("messages"), list):
            return len(data["messages"])
        if isinstance(data, list):
            return len(data)
    except json.JSONDecodeError:
        pass
    return 0


def _list_chat_sessions(user_id: int, paper_id: str) -> list:
    """Return all saved chat sessions for a user and paper, newest first."""
    _migrate_paper_chat_history()
    conn = get_auth_db()
    try:
        rows = conn.execute(
            """
            SELECT id, title, created_at, updated_at
            FROM paper_chat_sessions
            WHERE user_id = ? AND paper_id = ?
            ORDER BY updated_at DESC
            """,
            (user_id, paper_id),
        ).fetchall()
        return [
            {
                "id": row["id"],
                "title": row["title"] or "Untitled conversation",
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                "message_count": _count_messages(conn, row["id"]),
            }
            for row in rows
        ]
    finally:
        conn.close()


def _get_chat_session(user_id: int, paper_id: str, session_id: int) -> Optional[dict]:
    """Return a single session if it belongs to the user and paper."""
    conn = get_auth_db()
    try:
        row = conn.execute(
            """
            SELECT id, title, messages_json, created_at, updated_at
            FROM paper_chat_sessions
            WHERE id = ? AND user_id = ? AND paper_id = ?
            """,
            (session_id, user_id, paper_id),
        ).fetchone()
        if not row:
            return None
        messages = []
        try:
            data = json.loads(row["messages_json"])
            if isinstance(data, dict) and isinstance(data.get("messages"), list):
                messages = data["messages"]
            elif isinstance(data, list):
                messages = data
        except json.JSONDecodeError:
            messages = []
        return {
            "id": row["id"],
            "title": row["title"] or "Untitled conversation",
            "messages": messages,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    finally:
        conn.close()


def _create_chat_session(user_id: int, paper_id: str, title: str, messages: list) -> int:
    """Create a new chat session and return its id."""
    conn = get_auth_db()
    try:
        cursor = conn.execute(
            """
            INSERT INTO paper_chat_sessions (user_id, paper_id, title, messages_json, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            """,
            (user_id, paper_id, title, json.dumps({"messages": messages}, ensure_ascii=False)),
        )
        conn.commit()
        return cursor.lastrowid
    finally:
        conn.close()


def _update_chat_session(user_id: int, paper_id: str, session_id: int, title: str, messages: list) -> bool:
    """Update an existing session. Returns True if it existed."""
    conn = get_auth_db()
    try:
        cursor = conn.execute(
            """
            UPDATE paper_chat_sessions
            SET title = ?, messages_json = ?, updated_at = datetime('now')
            WHERE id = ? AND user_id = ? AND paper_id = ?
            """,
            (title, json.dumps({"messages": messages}, ensure_ascii=False), session_id, user_id, paper_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    finally:
        conn.close()


def _delete_chat_sessions(user_id: int, paper_id: str, session_ids: list) -> int:
    """Delete one or more sessions. Returns number of rows deleted."""
    if not session_ids:
        return 0
    placeholders = ",".join("?" * len(session_ids))
    conn = get_auth_db()
    try:
        cursor = conn.execute(
            f"""
            DELETE FROM paper_chat_sessions
            WHERE id IN ({placeholders}) AND user_id = ? AND paper_id = ?
            """,
            (*session_ids, user_id, paper_id),
        )
        conn.commit()
        return cursor.rowcount
    finally:
        conn.close()


@app.get("/api/papers/{paper_id}/agent-chat/sessions")
async def list_agent_chat_sessions(paper_id: str, user: dict = Depends(require_user)):
    """List the logged-in user's saved chat sessions for this paper."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    sessions = _list_chat_sessions(user["id"], paper_id)
    return {"paper_id": paper_id, "sessions": sessions}


@app.post("/api/papers/{paper_id}/agent-chat/sessions")
async def create_agent_chat_session(paper_id: str, request: Request, user: dict = Depends(require_user)):
    """Save the current conversation as a new chat session."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    body = await request.json()
    messages = body.get("messages", [])
    title = str(body.get("title", "")).strip()
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="messages must be an array")
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant") or not isinstance(msg.get("content"), str):
            raise HTTPException(status_code=400, detail="Invalid message format")
    if not title:
        title = messages[0].get("content", "")[:40] if messages else "Untitled conversation"
    session_id = _create_chat_session(user["id"], paper_id, title, messages)
    return {"ok": True, "paper_id": paper_id, "session_id": session_id, "title": title}


@app.get("/api/papers/{paper_id}/agent-chat/sessions/{session_id}")
async def get_agent_chat_session(paper_id: str, session_id: int, user: dict = Depends(require_user)):
    """Return a specific chat session."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    session = _get_chat_session(user["id"], paper_id, session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"paper_id": paper_id, "session": session}


@app.put("/api/papers/{paper_id}/agent-chat/sessions/{session_id}")
async def update_agent_chat_session(paper_id: str, session_id: int, request: Request, user: dict = Depends(require_user)):
    """Overwrite a saved chat session."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    body = await request.json()
    messages = body.get("messages", [])
    title = str(body.get("title", "")).strip()
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="messages must be an array")
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant") or not isinstance(msg.get("content"), str):
            raise HTTPException(status_code=400, detail="Invalid message format")
    if not title:
        title = messages[0].get("content", "")[:40] if messages else "Untitled conversation"
    updated = _update_chat_session(user["id"], paper_id, session_id, title, messages)
    if not updated:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True, "paper_id": paper_id, "session_id": session_id}


@app.delete("/api/papers/{paper_id}/agent-chat/sessions/{session_id}")
async def delete_agent_chat_session(paper_id: str, session_id: int, user: dict = Depends(require_user)):
    """Delete a single chat session."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    deleted = _delete_chat_sessions(user["id"], paper_id, [session_id])
    if deleted == 0:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"ok": True, "paper_id": paper_id, "deleted": deleted}


@app.post("/api/papers/{paper_id}/agent-chat/sessions/batch-delete")
async def batch_delete_agent_chat_sessions(paper_id: str, request: Request, user: dict = Depends(require_user)):
    """Delete multiple chat sessions at once."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    body = await request.json()
    session_ids = body.get("session_ids", [])
    if not isinstance(session_ids, list) or not all(isinstance(i, int) for i in session_ids):
        raise HTTPException(status_code=400, detail="session_ids must be an array of integers")
    deleted = _delete_chat_sessions(user["id"], paper_id, session_ids)
    return {"ok": True, "paper_id": paper_id, "deleted": deleted}


# Legacy endpoints kept for backwards compatibility during transition.
@app.get("/api/papers/{paper_id}/agent-chat/history")
async def get_agent_chat_history_legacy(paper_id: str, user: dict = Depends(require_user)):
    """Return the most recent saved session's messages for this paper, or []."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    _migrate_paper_chat_history()
    conn = get_auth_db()
    try:
        row = conn.execute(
            """
            SELECT messages_json FROM paper_chat_sessions
            WHERE user_id = ? AND paper_id = ?
            ORDER BY updated_at DESC LIMIT 1
            """,
            (user["id"], paper_id),
        ).fetchone()
        messages = []
        if row:
            try:
                data = json.loads(row["messages_json"])
                if isinstance(data, dict) and isinstance(data.get("messages"), list):
                    messages = data["messages"]
                elif isinstance(data, list):
                    messages = data
            except json.JSONDecodeError:
                pass
        return {"paper_id": paper_id, "messages": messages}
    finally:
        conn.close()


@app.post("/api/papers/{paper_id}/agent-chat/history")
async def save_agent_chat_history_legacy(paper_id: str, request: Request, user: dict = Depends(require_user)):
    """Save the current conversation as a new session (legacy one-shot endpoint)."""
    if not _PAPER_ID_RE.fullmatch(paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")
    body = await request.json()
    messages = body.get("messages", [])
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="messages must be an array")
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("user", "assistant") or not isinstance(msg.get("content"), str):
            raise HTTPException(status_code=400, detail="Invalid message format")
    title = messages[0].get("content", "")[:40] if messages else "Saved conversation"
    session_id = _create_chat_session(user["id"], paper_id, title, messages)
    return {"ok": True, "paper_id": paper_id, "session_id": session_id}


@app.get("/api/papers/{paper_id}/html")
async def get_paper_html(paper_id: str):
    """Return the converted HTML for a paper with a filename based on its title."""
    if not re.fullmatch(r"sha256_[0-9a-f]{64}", paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT title, html_path FROM papers WHERE paper_id = ?",
            (paper_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row or not row["html_path"]:
        raise HTTPException(status_code=404, detail="HTML not found for this paper")

    file_path = HTML_PAPER_DIR / f"{paper_id}.html"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="HTML file missing on disk")

    title = row["title"] or paper_id
    safe_title = re.sub(r"[^a-zA-Z0-9_-]", "_", title)
    if len(safe_title) > 120:
        safe_title = safe_title[:120]
    filename = f"{safe_title}.html"

    return FileResponse(
        file_path,
        media_type="text/html",
        filename=filename,
        headers={"Cache-Control": "public, max-age=86400"}
    )


@app.get("/api/papers/{paper_id}/markdown")
async def get_paper_markdown(paper_id: str):
    """Return the converted Markdown for a paper with a filename based on its title."""
    if not re.fullmatch(r"sha256_[0-9a-f]{64}", paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT title, markdown_path FROM papers WHERE paper_id = ?",
            (paper_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row or not row["markdown_path"]:
        raise HTTPException(status_code=404, detail="Markdown not found for this paper")

    file_path = MARKDOWN_PAPER_DIR / f"{paper_id}.md"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Markdown file missing on disk")

    title = row["title"] or paper_id
    safe_title = re.sub(r"[^a-zA-Z0-9_-]", "_", title)
    if len(safe_title) > 120:
        safe_title = safe_title[:120]
    filename = f"{safe_title}.md"

    return FileResponse(
        file_path,
        media_type="text/markdown",
        filename=filename,
        headers={"Cache-Control": "public, max-age=86400"}
    )


@app.get("/api/images/{filename}")
async def get_markdown_image(filename: str):
    """Serve MinerU markdown images under /api/.

    Reverse proxies in front of this service (e.g. paper-lib.huamedicine.com)
    only forward /api/*, so the /archive/... static path 404s through them.
    Filenames are MinerU content hashes; the strict whitelist blocks traversal.
    Content-hash names are immutable, so cache aggressively.
    """
    if not re.fullmatch(r"[0-9a-f]{64}\.(jpg|jpeg|png|gif|webp|svg)", filename):
        raise HTTPException(status_code=404, detail="Not Found")
    file_path = MARKDOWN_PAPER_DIR / "images" / filename
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    media_type = MIME_TYPES.get(
        file_path.suffix,
        {".jpeg": "image/jpeg", ".webp": "image/webp"}.get(
            file_path.suffix, "application/octet-stream"
        ),
    )
    return FileResponse(
        str(file_path),
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


def _public_base_url(request: Request) -> str:
    """Base URL clients can reach, honoring reverse-proxy forwarding headers."""
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    host = request.headers.get("x-forwarded-host") or request.headers.get(
        "host", request.url.netloc
    )
    return f"{proto}://{host}"


@app.get("/api/papers/{paper_id}/markdown/content")
async def get_paper_markdown_content(paper_id: str, request: Request):
    """Return the paper's Markdown inline as JSON (metadata + content).

    Designed for RAG ingestion pipelines: loop over /api/papers and fetch
    each paper's markdown without file-download handling. Relative MinerU
    image refs ("images/<hash>.jpg") are rewritten to absolute URLs served
    by /api/images/, built from the caller's own host so they resolve
    through whichever proxy the caller used.
    """
    if not re.fullmatch(r"sha256_[0-9a-f]{64}", paper_id):
        raise HTTPException(status_code=400, detail="Invalid paper_id")

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT paper_id, title, authors, year, venue, doi, markdown_path "
            "FROM papers WHERE paper_id = ?",
            (paper_id,)
        ).fetchone()
    finally:
        conn.close()

    if not row or not row["markdown_path"]:
        raise HTTPException(status_code=404, detail="Markdown not found for this paper")

    file_path = MARKDOWN_PAPER_DIR / f"{paper_id}.md"
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Markdown file missing on disk")

    paper = row_to_dict(row)
    markdown = file_path.read_text(encoding="utf-8", errors="replace")
    if "](images/" in markdown:
        image_base = f"{_public_base_url(request)}/api/images"
        markdown = markdown.replace("](images/", f"]({image_base}/")

    return JSONResponse(
        {
            "paper_id": paper["paper_id"],
            "title": paper["title"],
            "authors": paper["authors"],
            "year": paper["year"],
            "venue": paper["venue"],
            "doi": paper["doi"],
            "markdown_path": paper["markdown_path"],
            "markdown": markdown,
        },
        headers={"Cache-Control": "public, max-age=86400"},
    )


# --- Chat Export Serving ---

@app.get("/chat-exports/{export_id}.html")
async def serve_chat_html(export_id: str):
    """Serve a generated chat-export HTML file (public)."""
    file_path = CHAT_EXPORT_HTML_DIR / f"{export_id}.html"
    if file_path.is_file():
        return _file_response(file_path, "text/html")
    raise HTTPException(status_code=404, detail="Export not found")


@app.get("/chat-exports/{export_id}.pdf")
async def serve_chat_pdf(export_id: str):
    """Serve the original PDF for a chat export (public)."""
    file_path = CHAT_EXPORT_PDF_DIR / f"{export_id}.pdf"
    if file_path.is_file():
        return _file_response(file_path, "application/pdf")
    raise HTTPException(status_code=404, detail="Export PDF not found")


@app.get("/{full_path:path}")
async def serve_static(full_path: str, request: Request):
    """Serve public paper files under /archive/ only.

    Hardened 2026-12-22 (TEAM-560): the fallback used to serve ANY file on
    disk under ROOT (e.g. /.env, /.git/HEAD, /papers.db). Only /archive/** is
    public now; every other path is handled by the explicit routes above.
    """
    segments = [seg for seg in full_path.split("/") if seg]
    if not segments or segments[0] != "archive":
        raise HTTPException(status_code=404, detail="Not Found")
    if any(seg.startswith(".") for seg in segments):
        raise HTTPException(status_code=404, detail="Not Found")
    archive_root = (ROOT / "archive").resolve()
    file_path = (ROOT / "archive" / "/".join(segments[1:])).resolve()
    if str(file_path) != str(archive_root) and not str(file_path).startswith(str(archive_root) + os.sep):
        raise HTTPException(status_code=404, detail="Not Found")
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Not Found")
    ext = file_path.suffix
    content_type = MIME_TYPES.get(ext, "application/octet-stream")
    return _file_response(file_path, content_type)
