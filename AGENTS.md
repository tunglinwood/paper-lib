<!-- From: /home/huapad/paper-lib/AGENTS.md -->
# AGENTS.md — Paper Library

This file contains project-specific guidance for AI coding agents working on the Paper Library codebase. Read this first before making any changes.

---

## Project Overview

**Paper Library** is a browser-based research archive for browsing, searching, and exporting academic papers. It focuses on Dorzagliatin, Glucokinase, and Diabetes research literature.

- **~360 papers** indexed across multiple sources, spanning years 2014–2024+
- **~1.5 GB** total PDF size
- **No frontend build step**, no framework dependencies — vanilla HTML/JS/CSS with ES modules
- Serves a local/internal research team
- **Default UI language:** Chinese (`zh`); English (`en`) is available via the header toggle

> **Note:** Older documentation files in this repo (`README.md`, `PAPER_LIBRARY_README.md`, `IMPLEMENTATION_SUMMARY.md`, etc.) describe earlier Flask/JSONL or FastGPT-only versions. This `AGENTS.md` reflects the current FastAPI/SQLite codebase.

---

## Technology Stack

| Layer | Technology |
|-------|-----------|
| Frontend | Vanilla HTML5, CSS3, JavaScript (ES modules) |
| Backend | FastAPI (`backend.py`) served by Uvicorn |
| Frontend Dev Server | Bun (`server.mjs`, port 5173) or Node.js (`server.node.mjs`, port configurable) |
| Process Manager | PM2 (`ecosystem.config.cjs`) |
| Reverse Proxy | nginx (configs in `deploy/`) |
| Primary Database | SQLite (`papers.db`, `users.db`) |
| Embeddings Database | PostgreSQL + pgvector (`paper_embeddings` table) |
| PDF Metadata Extraction | Python 3.13+ with `extract_text.py` (HTML-first, pypdf fallback), and a local LLM |
| PDF → HTML Conversion | `pdf2htmlEX` (native binary) or Docker image `pdf2htmlex/pdf2htmlex:0.18.8.rc2-master-20200820-ubuntu-20.04-x86_64` |
| Full Text Cleaning | `scripts/prettify_full_text.py` — optional LLM-based cleaning of `papers.full_text` |
| Chat Export | `markdown-pdf` renders Markdown to PDF; pdf2htmlEX converts the PDF to static HTML |
| Embedding Model | `kalm-emb-12b` via `174.1.21.3:8001/v1/embeddings` |
| Authentication | JWT (HS256), LDAP/Active Directory only by default; local password login behind `LOCAL_AUTH_ENABLED` |
| Python Package Manager | `uv` |

---

## Directory Structure

```
/home/huapad/paper-lib/                  # Project root
├── index.html                           # Public frontend HTML shell
├── admin.html                           # Admin frontend HTML shell
├── login.html                           # Login page
├── embed.html                           # Embed widget (legacy, inline onclick)
├── backend.py                           # FastAPI application (main entry)
├── db.py                                # SQLite helper + schema
├── auth.py                              # Local JWT/PBKDF2 authentication
├── ldap_auth.py                         # LDAP/AD authentication
├── server.mjs                           # Bun dev server + API proxy
├── server.node.mjs                      # Node.js static server + API proxy
├── run-backend.sh                       # PM2 backend wrapper
├── run-frontend.sh                      # PM2 frontend wrapper
├── start.sh                             # Dev start script (backend + Bun frontend, background)
├── stop.sh                              # Dev stop script
├── package.json                         # Bun project metadata
├── ecosystem.config.cjs                 # PM2 process manager config
├── pyproject.toml                       # Python project metadata + dependencies
├── uv.lock                              # uv lockfile
├── .python-version                      # "3.13"
├── .env.example                         # Environment variable template
├── .gitignore                           # Ignores __pycache__, dist/, .venv, archive/, *.db
├── src/                                 # Shared frontend source
│   ├── css/                             # Region-based stylesheets
│   │   ├── base.css                     # Reset, CSS custom properties
│   │   ├── layout.css                   # Grid, responsive breakpoints
│   │   ├── header.css
│   │   ├── search.css
│   │   ├── sidebar.css                  # Stats, year pills, source filters, topics
│   │   ├── trending.css                 # Trending bar and rankings
│   │   ├── cards.css                    # Paper cards, bulk actions
│   │   ├── pagination.css
│   │   ├── modal.css
│   │   ├── loading.css
│   │   └── admin.css                    # Admin-specific table styles
│   └── js/                              # ES module JavaScript
│       ├── main.js                      # Public site entry point
│       ├── admin.js                     # Admin site entry point
│       ├── api.js                       # API config + fetch wrappers
│       ├── auth.js                      # JWT helpers, login/logout, apiFetch
│       ├── state.js                     # Global application state
│       ├── i18n.js                      # EN/ZH translations
│       ├── agent.js                     # Page agent (currently not loaded)
│       ├── download-button.js           # Download button for converted paper HTML pages
│       ├── render/
│       │   ├── papers.js                # Paper card rendering + pagination
│       │   ├── filters.js               # Year pills, source filters, topics
│       │   ├── trending.js              # Trending list rendering
│       │   └── modal.js                 # Paper detail modal + PDF preview
│       ├── actions/
│       │   └── views.js                 # View tracking, trending API calls
│       └── utils/
│           └── helpers.js               # escapeHtml, formatSize
├── archive/                             # PDFs + HTML conversions (gitignored data)
│   └── _unsorted/Library/
│       ├── 01_curated/original/         # PDF files (SHA256-named)
│       └── 01_curated/html/             # Converted HTML files
├── scripts/                             # Python automation scripts
│   ├── convert_papers_to_html.py
│   ├── crawl_all_papers.py
│   ├── extract_pdf_metadata.py
│   ├── embed_all_papers.py
│   ├── embed_new_paper.py
│   ├── prettify_full_text.py            # LLM-based full_text cleaning
│   ├── search_semantic.py
│   └── migrate_jsonl_to_sqlite.py
├── extract_text.py                      # Shared HTML/PDF text extraction utilities
├── deploy/                              # Deployment guides and nginx configs
│   ├── README.md
│   ├── DEPLOYMENT-OPTIONS.md
│   ├── CHECKLIST.md
│   ├── DATA-RESTORE.md
│   ├── nginx-frontend.conf
│   └── nginx-paper-lib.huamedicine.com.conf
├── docs/                                # Additional documentation
│   ├── project-overview.md
│   └── search-api.md
└── *.md                                 # README, CLAUDE.md, PLAN.md, etc.
```

**Important:** The actual data files (`archive/`, `papers.db`, `users.db`) live **inside** the project directory but are gitignored. They are not in the parent `static-assets/` directory as described by older docs.

---

## Architecture

### Frontend (Public Site)

- `index.html` is a skeleton that loads CSS from `src/css/` and a single JS module entry point (`src/js/main.js`).
- All JS uses ES modules (`type="module"`). No bundler, no transpilation.
- Event delegation is used for most interactive elements via `data-action` attributes (e.g., `data-action="show-paper"`, `data-action="toggle-select"`).
- `src/js/api.js` sets `API_BASE = ''` (same-origin). All API calls use relative paths like `/api/papers`.
- `src/js/auth.js` stores the JWT in `localStorage` under `paper_lib_token` and attaches it as `Authorization: Bearer <token>` via `apiFetch()`. On 401, it redirects to `/login?next=...`.
- `index.html` calls `requireAuth()`; `admin.html` calls `requireAdmin()`.
- `src/js/i18n.js` provides English/Chinese translations. Default language is `zh`. The localStorage key is `paperLibLang`.
- The `escapeHtml()` utility from `src/js/utils/helpers.js` must be used on all user-provided values inserted into HTML strings.

### Frontend (Admin Site)

- `admin.html` loads `src/js/admin.js` as its entry point.
- Provides a table view of all papers with search, sort, bulk selection, preview modal, edit metadata, upload, PDF→HTML conversion, and permanent deletion.
- Deletions call `POST /api/admin/delete-papers`, which removes entries from `papers.db` and deletes the associated PDF files.

### Backend (`backend.py`)

- FastAPI application using only standard Python dependencies declared in `pyproject.toml`.
- **Port**: configurable via `PORT` env var (default: `9000`).
- **CORS**: configured from `ALLOWED_ORIGINS` env var (default: `*`).
- Global exception handler returns JSON for any unhandled error.
- `ROOT = Path(__file__).parent`; data lives in `archive/_unsorted/Library/`.
- Upload directories: `01_curated/original/` (PDFs), `01_curated/html/` (converted HTMLs).
- Subprocess helper `run_python_script()` calls `uv run python <script>` with `UV_PROJECT_ENVIRONMENT=/opt/fastgpt/paper-lib-venv`.

**Public API routes** (all require any logged-in user via `require_user`):
- `POST /api/track-view` — record a paper view event
- `GET /api/rankings?window={7|30|all}` — return trending paper rankings
- `GET /api/paper?paper_id=` — return full paper metadata + full_text
- `GET /api/papers` — return all papers (excludes full_text)
- `GET /api/search?q=...&year_from=...&year_to=...&source=...&venue=...&sort=...&page=...` — fuzzy search + filter + paginate
- `POST /api/search-semantic` — semantic search via pgvector (not wired into the frontend)

**Auth API:**
- `POST /api/auth/login` — LDAP/AD only by default; local password login only when `LOCAL_AUTH_ENABLED=true`; auto-provisions LDAP users; grants admin per `LDAP_ADMIN_USERS`
- `GET /api/auth/me` — return current user or null
- `POST /api/auth/register` — disabled (403) unless `LOCAL_AUTH_ENABLED=true`
- `POST /api/auth/logout` — clear auth cookie

**Admin API** (require admin via `require_admin`):
- `POST /api/admin/delete-papers` — delete papers by ID (DB + PDF)
- `POST /api/admin/update-paper` — update paper metadata fields
- `POST /api/admin/crawl-pdf` — extract metadata from an existing paper's PDF/HTML
- `POST /api/admin/fetch-metadata` — fetch metadata from a URL (`autofill_url.py`)
- `POST /api/admin/extract-pdf-metadata` — extract metadata from a base64 PDF buffer
- `POST /api/admin/upload` — upload new papers (multipart form or JSON+base64)
- `POST /api/admin/upload-and-crawl` — upload a single PDF, convert to HTML, extract metadata, return for review (no DB insert)
- `POST /api/admin/confirm-papers` — commit reviewed paper records into the database
- `POST /api/admin/check-duplicates` — check which paper_ids already exist
- `POST /api/admin/generate-html` — convert a paper's PDF to HTML via pdf2htmlEX
- `POST /api/export-chat` — convert chat markdown to PDF, then to HTML; returns a URL

**Static routes:**
- `/` → `index.html`
- `/admin`, `/admin/`, `/admin.html` → admin
- `/login`, `/login/`, `/login.html` → login
- `/papers/{paper_id}.html` → converted HTML (login-protected)
- `/chat-exports/{export_id}.html` → chat export HTML (login-protected)
- `/chat-exports/{export_id}.pdf` → chat export PDF (login-protected)
- `/{full_path:path}` → static files; `/archive/*` is login-protected

### Frontend Servers

- `server.mjs` (Bun): proxies `/api/*` and `/papers/*` to `http://127.0.0.1:9000`, serves static files, SPA fallback to `index.html`.
- `server.node.mjs` (Node.js): equivalent; used by PM2 `run-frontend.sh`. Default `API_TARGET=http://10.8.12.24:9000`, `PORT=3000`.

### Authentication Flow

- JWT is stored in `localStorage` (`paper_lib_token`) and also set as an HTTP-only cookie (`access_token`) on login.
- `apiFetch()` sends the Bearer token and redirects to `/login?next=...` on 401.
- `/api/auth/login` authenticates via LDAP/AD (`LDAP_ENABLED=true`, the default). Local PBKDF2 login is disabled unless `LOCAL_AUTH_ENABLED=true`.
- LDAP users are auto-provisioned as regular local users on first successful login; usernames listed in `LDAP_ADMIN_USERS` get admin rights.

---

## Data Model

### SQLite `papers` table (`db.py`)

| Field | Description |
|-------|-------------|
| `paper_id` | `sha256_<hash>` (primary key) |
| `title` | Paper title (human-readable) |
| `authors` | JSON array of strings |
| `year` | Integer publication year |
| `venue` | Journal or conference name |
| `doi` | DOI string or null |
| `arxiv_id`, `pmid`, `pmcid` | External IDs (usually null) |
| `file_path` | Relative path to PDF (e.g., `01_curated/original/sha256_...pdf`) |
| `file_hash_sha256` | SHA256 of file content |
| `file_size_bytes` | Integer |
| `file_ext` | `".pdf"` |
| `added_at` | ISO timestamp |
| `tags` | JSON array of strings |
| `abstract` | Abstract text or null |
| `status` | `"curated"` |
| `source` | Source collection name (e.g., `"Hua Publication"`) |
| `kind` | `"original"` |
| `source_path` | Original import path |
| `display_path` | Human-friendly display path |
| `html_path` | Relative path to converted HTML, or null |
| `full_text` | Extracted full text (not served by `/api/papers`) |
| `created_at`, `updated_at` | Timestamps |

### `views` table

- `id`, `paper_id`, `ts` (epoch ms), `type` (`preview`, `pdf_open`, `embed_preview`)

### `users` table (separate `users.db`)

- `id`, `username` UNIQUE, `password_hash`, `email`, `is_admin`, `created_at`, `last_login`

### pgvector `paper_embeddings`

- `paper_id` PK, `full_text`, `embedding VECTOR(3840)`, `abstract_embedding VECTOR(3840)`, `updated_at`

---

## Build and Development Commands

### Start the Server (Development)

```bash
# Backend + frontend (background)
./start.sh

# Backend only
uv run uvicorn backend:app --host 0.0.0.0 --port 9000

# Frontend only (Bun)
bun run --hot server.mjs

# Frontend only (Node.js)
node server.node.mjs
```

### Stop Development Servers

```bash
./stop.sh
```

### Start via PM2 (Production)

```bash
pm2 start ecosystem.config.cjs && pm2 save
```

The PM2 config starts two apps:
- `paper-lib-backend` → `run-backend.sh` → Uvicorn on `:9000`
- `paper-lib-frontend` → `run-frontend.sh` → Node.js on `:3000`

### PM2 Management

```bash
pm2 restart all              # Restart all services
pm2 stop all                 # Stop all services
pm2 restart paper-lib-backend
pm2 restart paper-lib-frontend
pm2 status                  # Process status
pm2 logs                   # View logs
pm2 monit                  # Interactive monitor
```

### Install Python Dependencies

```bash
uv sync
```

### Run Metadata Extraction Scripts

```bash
# Extract metadata for all papers missing fields
uv run crawl_all_papers.py

# Convert all PDFs to HTML
uv run convert_papers_to_html.py

# Embed all papers in pgvector
uv run scripts/embed_all_papers.py
```

---

## Access URLs

| Context | URL |
|---------|-----|
| Backend direct | `http://localhost:9000/` |
| Frontend dev (Bun) | `http://localhost:5173/` |
| Frontend dev (Node) | `http://localhost:3000/` |
| Admin | `.../admin` |
| Login | `.../login` |
| Via nginx (HTTPS) | `https://paper-lib.huamedicine.com/` |

---

## Nginx Configuration

Production nginx templates are in `deploy/`:

- `deploy/nginx-paper-lib.huamedicine.com.conf` — domain-specific config
- `deploy/nginx-frontend.conf` — generic frontend config

The production config proxies `/api/`, `/papers/`, and `/archive/` to the backend, and serves `/src/` and other static files either directly or via the frontend dev server.

Reload nginx after config changes:
```bash
nginx -t && nginx -s reload
```

---

## Code Style Guidelines

### JavaScript

- Use **ES module syntax** (`import` / `export`). No CommonJS in frontend source.
- Use **event delegation** for dynamically generated elements. Attach listeners to stable parent containers (e.g., `#papersList`, `#yearFilters`).
- Use **`data-action`** attributes on interactive elements, not inline `onclick` (legacy `embed.html` is an exception).
- Always **`escapeHtml()`** user-provided strings before inserting into HTML templates.
- Keep render functions **pure** — they receive data and return HTML strings. Event handling stays in entry points (`main.js`, `admin.js`).
- State lives in `src/js/state.js` as a single exported `state` object.
- API base is `''` (same-origin) in `src/js/api.js`. For distributed deployments, update `API_BASE` and/or `server.mjs`/`server.node.mjs` `API_TARGET`.

### CSS

- Split by UI region (header, sidebar, cards, modal, etc.).
- CSS custom properties (variables) are defined in `src/css/base.css`.
- No CSS-in-JS, no preprocessor. Plain CSS files loaded via `<link>`.

### HTML

- Keep HTML shells minimal. All dynamic content is rendered via JS.
- `index.html`, `admin.html`, and `login.html` load modules with inline `<script type="module">` blocks.

### Python

- FastAPI routes in `backend.py`; DB helpers in `db.py`; auth in `auth.py`.
- Use `get_db()` for `papers.db`, `get_auth_db()` for `users.db`.
- Serialize list fields (`authors`, `tags`) as JSON before inserting into SQLite; `row_to_dict()` deserializes them.
- Use `BEGIN IMMEDIATE` transactions for writes.

---

## Testing Strategy

There is **no automated test framework** in this project. All verification is manual:

1. **Manual checklist** after any change:
   - Login/logout and auth redirect on 401
   - Search works (empty query, partial match, no results)
   - Year filter toggles (single, multiple, clear)
   - Source filter checkboxes
   - Topic tag clicks
   - Sort by year/title/relevance
   - Pagination (first, last, middle, edge pages)
   - Paper modal opens with correct data
   - PDF preview and converted HTML view
   - Trending loads and tabs switch (7d/30d/all)
   - Responsive layout at mobile width
   - Admin: search, sort, preview, edit, delete, upload, PDF→HTML conversion

2. **Network tab verification**: Confirm API calls hit correct endpoints and include the Bearer token.

3. **Console errors**: Verify zero console errors on load and during interactions.

4. **Server restart test**: After backend changes, restart and verify with `curl`:
   ```bash
   curl -s http://localhost:9000/api/rankings?window=all
   curl -s -X POST -H "Content-Type: application/json" -d '{"paper_id":"sha256_test","type":"preview"}' http://localhost:9000/api/track-view
   ```

---

## Security Considerations

- **XSS**: The app renders user-provided metadata (titles, authors, venues, tags) into HTML. Always use `escapeHtml()` in render modules. Never use `innerHTML` with unescaped strings.
- **CORS**: `ALLOWED_ORIGINS=*` by default. This is intentional for internal development but should be restricted in production.
- **Admin APIs**: Protected by JWT + `is_admin` flag. They rely on network-level access control for additional safety.
- **LDAP**: `LDAP_VERIFY_SSL=false` by default to match the Java reference implementation; set to `true` in production.
- **File uploads**: Filenames are generated from SHA256 hashes of file contents, preventing directory traversal in filenames. The `file_path` field is still constructed server-side and should not contain `..` segments.
- **Static archive**: `/archive/*` paths require login in FastAPI.
- **JWT secret**: Change `JWT_SECRET` in production to a long random string.
- **Default admin**: A default admin user (`ADMIN_USERNAME`/`ADMIN_PASSWORD`, defaults to `admin`/`admin`) is created on first startup **only when `LOCAL_AUTH_ENABLED=true`**. With LDAP-only authentication (the default), admin rights are granted via the `LDAP_ADMIN_USERS` env variable instead.

---

## Deployment Process

1. **Frontend changes** (`src/`, `index.html`, `admin.html`, `login.html`) take effect immediately when served as static files.
2. **Backend changes** (`backend.py`, `db.py`, `auth.py`, etc.) require a restart:
   ```bash
   pm2 restart paper-lib-backend
   # or
   ./stop.sh && ./start.sh
   ```
3. **Nginx config changes** require:
   ```bash
   nginx -t && nginx -s reload
   ```
4. There is no CI/CD pipeline. Changes are deployed directly to the server filesystem.
5. For distributed deployments, see `deploy/README.md` and `deploy/DEPLOYMENT-OPTIONS.md`. Key steps:
   - Update `src/js/api.js` `API_BASE` to the backend URL.
   - Update `server.mjs`/`server.node.mjs`/`run-frontend.sh` `API_TARGET` if using the dev server in production.
   - Restrict `ALLOWED_ORIGINS` to the frontend origin.
6. For data restore from a release, see `deploy/DATA-RESTORE.md`.

---

## Extending the Project

- **New frontend features**: Add render modules in `src/js/render/`, actions in `src/js/actions/`, then wire up in `main.js` or `admin.js`.
- **New styles**: Add CSS files to `src/css/` and link them in the HTML shell.
- **New API endpoints**: Add routes in `backend.py` with appropriate `Depends(require_user)` or `Depends(require_admin)`. Use `BEGIN IMMEDIATE` transactions for writes.
- **New export formats**: Add helpers in `src/js/` and corresponding endpoints in `backend.py`.
- **New admin capabilities**: Extend `src/js/admin.js` and add corresponding routes in `backend.py`.

---

## Important Notes

- The `backend.py` file is the application entry point. `main.py` does not exist.
- `pyproject.toml` declares all Python dependencies; `uv.lock` locks them.
- The `archive/` directory, `papers.db`, and `users.db` are gitignored but are essential at runtime.
- The `index.jsonl` file described in older docs is no longer used; data now lives in SQLite.
- `src/js/agent.js` exists but is **not currently loaded** by `index.html`.
- Semantic search (`/api/search-semantic`) exists on the backend but is **not wired into the frontend**.
- `embed.html` contains legacy inline `onclick` handlers and older API-base detection logic; treat it as legacy code if modifying.
