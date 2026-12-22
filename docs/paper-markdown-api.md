# Paper Markdown API

## `GET /api/papers/{paper_id}/markdown/content`

Returns the paper's Markdown **inline as JSON**, together with metadata. Designed for RAG ingestion pipelines — loop over `/api/papers` and fetch each paper's content without file-download handling.

This endpoint is **public** — no authentication token is required.

### Path Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `paper_id` | string | Paper identifier, must match `sha256_[0-9a-f]{64}`. |

### Response

**Success (200 OK):**

```json
{
  "paper_id": "sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce",
  "title": "Application and Development of Continuous Glucose Monitoring in Diabetes Management",
  "authors": ["FENG Lingge"],
  "year": 2023,
  "venue": "Progress in Pharmaceutical Sciences",
  "doi": "10.20053/j.issn1001-5094.2023.10.009",
  "markdown_path": "01_curated/markdown/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce.md",
  "markdown": "# 连续血糖监测技术在糖尿病管理中的应用与发展\n\n..."
}
```

**Error responses:**

| Status | Condition |
|--------|-----------|
| 400 | `paper_id` does not match the `sha256_` + 64 hex format. |
| 404 | Paper has no converted Markdown or the file is missing on disk. |

### Usage instructions

**Step 1 — Find papers that have Markdown.** `/api/papers` includes a `markdown_path` field; it is non-empty only for converted papers (currently 357 of 358):

```bash
curl -s "http://localhost:9000/api/papers" | python3 -c "
import sys, json
papers = json.load(sys.stdin)
ready = [p for p in papers if p.get('markdown_path')]
print(f'{len(ready)}/{len(papers)} papers have markdown')
for p in ready[:5]:
    print(' ', p['paper_id'], '|', (p.get('title') or '')[:60])
"
```

**Step 2 — Fetch one paper's content:**

```bash
curl -s "http://localhost:9000/api/papers/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce/markdown/content"
```

**Step 3 — Extract just the markdown text** (e.g. to feed a chunker directly):

```bash
curl -s "http://localhost:9000/api/papers/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce/markdown/content" \
  | python3 -c "import sys, json; print(json.load(sys.stdin)['markdown'])"
```

**Save every paper's markdown to disk as `.md` files:**

```bash
mkdir -p rag_corpus
curl -s "http://localhost:9000/api/papers" |
  python3 -c "import sys,json; [print(p['paper_id']) for p in json.load(sys.stdin) if p.get('markdown_path')]" |
  while read -r pid; do
    curl -s "http://localhost:9000/api/papers/${pid}/markdown/content" |
      python3 -c "import sys, json; print(json.load(sys.stdin)['markdown'])" \
      > "rag_corpus/${pid}.md"
  done
```

**Full RAG ingestion example (Python, with error handling):**

```python
import requests

BASE = "http://<server-ip>:9000"
session = requests.Session()

papers = session.get(f"{BASE}/api/papers", timeout=30).json()
ready = [p for p in papers if p.get("markdown_path")]
print(f"{len(ready)} papers with markdown")

for p in ready:
    resp = session.get(
        f"{BASE}/api/papers/{p['paper_id']}/markdown/content", timeout=60
    )
    if resp.status_code != 200:
        print(f"skip {p['paper_id']}: HTTP {resp.status_code}")
        continue
    doc = resp.json()

    metadata = {
        "paper_id": doc["paper_id"],
        "title": doc["title"],
        "authors": doc["authors"],
        "year": doc["year"],
        "venue": doc["venue"],
        "doi": doc["doi"],
    }
    chunks = my_chunker.split(doc["markdown"])       # your chunking logic
    vectors = my_embedder.embed(chunks)              # your embedding model
    my_vectorstore.upsert(vectors, metadata=metadata)
```

**JavaScript / Node.js example:**

```javascript
const BASE = "http://<server-ip>:9000";

const papers = await fetch(`${BASE}/api/papers`).then(r => r.json());
for (const p of papers.filter(p => p.markdown_path)) {
  const doc = await fetch(
    `${BASE}/api/papers/${p.paper_id}/markdown/content`
  ).then(r => r.json());
  // doc.markdown -> chunk + embed; doc.title/authors/year/doi -> metadata
}
```

**Practical notes:**

- Always check `markdown_path` in `/api/papers` first — requesting content for a paper without one returns `404`.
- Payloads range from ~4 KB (short letters) to ~5.7 MB (textbooks); set HTTP timeouts accordingly (60s is safe).
- Responses carry `Cache-Control: public, max-age=86400` — content is immutable per paper, so client-side caching is safe.
- The `markdown` field may contain `![](images/...)` figure references; the image files are not served — use the surrounding captions, which are preserved as text.
- For raw file download with a title-based filename instead of JSON, use `GET /api/papers/{paper_id}/markdown` (below).

---

## `GET /api/papers/{paper_id}/markdown`

Returns the MinerU-converted Markdown for a single paper. The response is a Markdown file with a `Content-Disposition` filename derived from the paper title.

This endpoint is **public** — no authentication token is required.

Markdown is generally better than HTML for RAG ingestion because it has clean semantic structure, less token waste, and natural chunk boundaries at headings.

### Path Parameters

| Parameter | Type | Description |
|-----------|------|-------------|
| `paper_id` | string | Paper identifier, must match `sha256_[0-9a-f]{64}`. |

### Response

**Success (200 OK):**

```
Content-Type: text/markdown; charset=utf-8
Content-Disposition: attachment; filename="{safe_title}.md"
Cache-Control: public, max-age=86400
```

The body is the raw Markdown generated by MinerU from the paper PDF.

**Error responses:**

| Status | Condition |
|--------|-----------|
| 400 | `paper_id` does not match the `sha256_` + 64 hex format. |
| 404 | Paper has no converted Markdown (`markdown_path` is null/empty) or the Markdown file is missing on disk. |

### Examples

**Fetch Markdown by paper ID:**

```bash
curl -s "http://localhost:9000/api/papers/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce/markdown"
```

**Save with server-suggested filename:**

```bash
curl -s -OJ "http://localhost:9000/api/papers/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce/markdown"
# Saves as e.g. Application_and_Development_of_Continuous_Glucose_Monitoring_in_Diabetes_Management.md
```

**Check headers:**

```bash
curl -sI "http://localhost:9000/api/papers/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce/markdown"
```

---

## `GET /api/papers`

Returns a JSON array of all papers. Now includes `markdown_path` when a paper has been converted to Markdown.

### Response (excerpt)

```json
[
  {
    "paper_id": "sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce",
    "title": "Application and Development of Continuous Glucose Monitoring in Diabetes Management",
    "html_path": "01_curated/html/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce.html",
    "markdown_path": "01_curated/markdown/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce.md",
    ...
  }
]
```

### Examples

**List papers that have Markdown available:**

```bash
curl -s "http://localhost:9000/api/papers" | python3 -c "
import sys, json
papers = json.load(sys.stdin)
for p in papers:
    if p.get('markdown_path'):
        print(p['paper_id'], p['title'])
"
```

**Download all paper Markdowns:**

```bash
mkdir -p paper_markdowns
curl -s "http://localhost:9000/api/papers" |
  python3 -c "import sys,json; [print(p['paper_id']) for p in json.load(sys.stdin) if p.get('markdown_path')]" |
  while read -r pid; do
    curl -s "http://localhost:9000/api/papers/${pid}/markdown" -o "paper_markdowns/${pid}.md"
  done
```

**Download all paper Markdowns with title-based filenames:**

```bash
mkdir -p paper_markdowns
curl -s "http://localhost:9000/api/papers" |
  python3 -c "
import sys, json, re
papers = json.load(sys.stdin)
for p in papers:
    if p.get('markdown_path'):
        title = re.sub(r'[^a-zA-Z0-9_-]', '_', p.get('title') or p['paper_id'])
        print(f\"{p['paper_id']}\t{title[:100]}\")
" |
  while IFS=$'\t' read -r pid title; do
    curl -s "http://localhost:9000/api/papers/${pid}/markdown" -o "paper_markdowns/${title}.md"
  done
```

---

## Batch conversion

Convert all PDFs to Markdown using the MinerU Precision API (v4):

```bash
# Convert all papers
uv run python scripts/convert_papers_to_markdown_mineru.py

# Resume (skip already-converted)
uv run python scripts/convert_papers_to_markdown_mineru.py --resume

# Limit for testing
uv run python scripts/convert_papers_to_markdown_mineru.py --limit 5

# Dry run
uv run python scripts/convert_papers_to_markdown_mineru.py --dry-run

# Control batch size (max 50 files per API request)
uv run python scripts/convert_papers_to_markdown_mineru.py --batch-size 20

# Force OCR parsing for scanned PDFs
uv run python scripts/convert_papers_to_markdown_mineru.py --ocr

# Convert specific papers only (e.g. retry failures)
uv run python scripts/convert_papers_to_markdown_mineru.py --paper-ids sha256_xxx sha256_yyy
```

Requires `MINERU_API_TOKEN` in `.env` — get a token at <https://mineru.net/apiManage>.
API limits: 200MB / 200 pages per PDF, max 50 files per batch request, 1000 priority pages/day per account.

The script stores output in `archive/_unsorted/Library/01_curated/markdown/{paper_id}.md` and updates `markdown_path` in `papers.db`. Failures are logged to `archive/_unsorted/Library/01_curated/markdown/_failed.json`.

A local Docling-based converter is also available as a fallback (no API token needed):

```bash
uv run python scripts/convert_papers_to_markdown.py --resume --workers 4
```

---

## Admin endpoint: `POST /api/admin/generate-markdown`

Convert a single paper's PDF to Markdown on demand (admin only).

```bash
curl -s -X POST "http://localhost:9000/api/admin/generate-markdown" \
  -H "Authorization: Bearer <admin_token>" \
  -H 'Content-Type: application/json' \
  -d '{"paper_id": "sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce"}'
```

Response:

```json
{
  "ok": true,
  "paper_id": "sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce",
  "markdown_path": "01_curated/markdown/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce.md",
  "markdown_url": "/api/papers/sha256_ea73d268fd4a75488b9e8fdc15e5fae09b3c67d7a5793f5c097f8a4237971cce/markdown"
}
```
