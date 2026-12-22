# Plan: In-Page Translation & LLM Insight Panel for Paper HTMLs

## Goal
Add two features to the converted paper HTML pages (`/papers/{paper_id}.html`):
1. **In-page translation toggle** — switch between the original language and Chinese (or the reverse if the original is Chinese), translating the paper content in-place without altering the pdf2htmlEX layout.
2. **LLM insight panel** — generate a structured summary of the paper (background, methods, key findings, clinical implications, limitations) in both English and Chinese, with a matching toggle.

Both features must work on existing HTMLs **without regenerating all files**.

---

## High-Level Design

Use a **shared client-side augmentation layer** that is injected into every served paper HTML:
- Existing HTMLs are served through the existing `/papers/{paper_id}.html` route, which rewrites the response to inject one `<script type="module" src="/src/js/paper-reader.js" data-paper-id="..."></script>` before `</body>`.
- Future conversions get the same script automatically by updating `pdf2htmlEX-template/manifest`.

The injected module renders a fixed toolbar with:
- Language toggle (Original / 中文).
- "Insights" button that opens a slide-out panel.

LLM calls are proxied through new backend endpoints so the API key is not exposed to the browser and responses can be cached.

---

## Backend Changes

### 1. Environment variables (`.env.example`)
Add three new variables for the paper-specific LLM endpoint:
```bash
PAPER_LLM_BASE_URL=http://223.108.218.44:53000/api/v1
PAPER_LLM_API_KEY=<REDACTED-ROTATE-ME>
PAPER_LLM_MODEL=gkcharger
```

### 2. LLM helper
Create a reusable async helper `call_paper_llm(messages, temperature=0.2, max_tokens=4096)` that:
- Reads the env vars above.
- POSTs to `{PAPER_LLM_BASE_URL}/chat/completions`.
- Sends `{model, messages, temperature, max_tokens, chat_template_kwargs: {enable_thinking: false}}`.
- Returns the string content of the first choice.
- Handles JSON parse / HTTP errors gracefully.

### 3. Database cache for insights (`db.py`)
Add a new table in `papers.db`:
```sql
CREATE TABLE IF NOT EXISTS paper_insights (
    paper_id TEXT PRIMARY KEY,
    en_json TEXT NOT NULL,
    zh_json TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    FOREIGN KEY (paper_id) REFERENCES papers(paper_id)
);
```

### 4. New endpoints (`backend.py`)

#### `GET /api/papers/{paper_id}/translation`
Query params: `lang` (default `zh`).
- Validate `paper_id`.
- Read the converted HTML file from `HTML_DIR / {paper_id}.html`.
- Extract all text snippets from pdf2htmlEX `.t` spans, assigning each a stable integer index (`data-paper-idx`).
- Group snippets into chunks of ~3,000 characters.
- For each chunk, call `call_paper_llm` with a prompt that asks for a JSON array of `{idx, text}` translations in the same order.
- Cache the merged result as JSON in `HTML_DIR.parent / "translations" / {paper_id}.{lang}.json`.
- Return the merged JSON.

If a cached translation file already exists and is newer than the HTML file, return it directly.

#### `GET /api/papers/{paper_id}/insights`
- Validate `paper_id`.
- Check `paper_insights` table. If present, return `{en, zh}`.
- Otherwise build a prompt from:
  - title, authors, abstract
  - markdown content if `markdown_path` exists
  - else `full_text` from SQLite
  - else extracted HTML text as fallback
- Ask the LLM for a single JSON object with shape:
```json
{
  "en": {"summary": "...", "key_findings": "...", "methods": "...", "clinical_implications": "...", "limitations": "..."},
  "zh": {"summary": "...", "key_findings": "...", "methods": "...", "clinical_implications": "...", "limitations": "..."}
}
```
- Store in `paper_insights` and return.

### 5. Paper HTML serving (`backend.py`)
Modify `serve_paper_html` so that instead of returning `FileResponse`, it:
- Reads the HTML file text.
- Injects before `</body>`:
```html
<link rel="stylesheet" href="/src/css/paper-reader.css">
<script type="module" src="/src/js/paper-reader.js" data-paper-id="{paper_id}"></script>
```
- Returns a `Response` with `media_type="text/html"` and the no-cache headers already used elsewhere.

This is the key step that avoids regenerating existing HTMLs.

---

## Frontend Changes

### 1. `src/css/paper-reader.css`
Styles for:
- A fixed top-right toolbar that avoids the existing AI disclaimer banner and sidebar toggle.
- Language toggle button and insights button.
- Slide-out insight panel (right side, scrollable, close button).
- Loading / error states.

### 2. `src/js/paper-reader.js`
On load:
1. Read `paper_id` from the script's `data-paper-id` attribute or from the URL.
2. Render the toolbar into a new fixed container appended to `<body>`.
3. Default language = `original`. Persist the user's choice in `sessionStorage` per paper.

#### Translation flow
- When the user toggles to Chinese:
  - Show a loading indicator.
  - Fetch `/api/papers/{paper_id}/translation?lang=zh`.
  - For each returned `{idx, text}`, find the matching `.t` span (mark them with `data-paper-idx` on first run) and replace its text content.
  - Store the translation in `sessionStorage` for quick re-toggles.
- When toggling back to original, restore the original text saved before translation.

To preserve layout, only the **text content** of pdf2htmlEX `.t` elements is replaced; CSS positioning, fonts, and page coordinates stay unchanged.

#### Insight panel flow
- Clicking "Insights" opens a right-side panel.
- Fetch `/api/papers/{paper_id}/insights`.
- Render the section list in the currently selected language.
- The same language toggle updates the panel content between `en` and `zh`.

---

## pdf2htmlEX Manifest Update

In `pdf2htmlEX-template/manifest`, add near the end (before `</body>`):
```html
<link rel="stylesheet" href="/src/css/paper-reader.css">
<script type="module" src="/src/js/paper-reader.js" data-paper-id="$paper_id"></script>
```

pdf2htmlEX should support a `$paper_id` template variable in the manifest; if not, the script can derive the ID from `window.location.pathname` so the `data-paper-id` attribute is optional.

This means newly converted papers will carry the features natively, while existing papers receive them through the backend wrapper.

---

## Files to Change / Create

| File | Action |
|------|--------|
| `.env.example` | Add `PAPER_LLM_*` variables |
| `backend.py` | Add LLM helper, two endpoints, rewrite `serve_paper_html`, add DB migration call for insights table |
| `db.py` | Add `paper_insights` table to `SCHEMA` |
| `pdf2htmlEX-template/manifest` | Inject paper-reader CSS/JS |
| `src/js/paper-reader.js` | Create new module |
| `src/css/paper-reader.css` | Create new stylesheet |

---

## Validation

1. Open a paper page (`/papers/{paper_id}.html`).
2. Confirm the language toggle and Insights button appear.
3. Toggle to Chinese; verify text inside `.t` spans changes while page layout is preserved.
4. Open Insights; verify structured EN/ZH content loads.
5. Convert a new PDF and confirm the features appear without extra backend wrapping.

---

## Notes / Risks

- Long papers will require multiple LLM translation chunks on first toggle. The UI should show progress and handle errors per chunk.
- Chinese translations can be longer than English; overflow in fixed-width `.t` spans is possible. The first version will accept minor overflow; font scaling can be added later if needed.
- Translation files are cached on disk to avoid repeated LLM calls and cost.
- The insight endpoint uses markdown/full_text first; if neither exists it falls back to extracting text from HTML, which may be noisier.
