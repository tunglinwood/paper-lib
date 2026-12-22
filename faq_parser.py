"""FAQ parser — convert Markdown FAQ into structured items.

Source of truth: 多格列艾汀FAQ_20260902.md
Structured cache: 多格列艾汀FAQ_20260902.json

Expected clean markdown format:
    # FAQ问答对集合

    > 来源：...
    > 转换时间：...

    ## 1. Question?

    Answer paragraph.

    **参考文献：**

    - Reference 1
    - Reference 2

    ## 2. Question?
    ...
"""
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).parent
FAQ_MD_PATH = ROOT / "多格列艾汀FAQ_20260902.md"
FAQ_JSON_PATH = ROOT / "多格列艾汀FAQ_20260902.json"
FAQ_BACKUP_DIR = ROOT / "archive" / "faq" / "backups"


def parse_faq_markdown(text: str) -> dict:
    """Parse FAQ markdown text into structured items."""
    paras = [p.strip() for p in text.split("\n\n") if p.strip()]
    if not paras:
        return {"title": "FAQ", "total_qa": 0, "items": []}

    title = paras[0].lstrip("# ").strip()
    body_paras = paras[1:]
    # Skip metadata blockquote(s) at the top.
    body_paras = [p for p in body_paras if not p.startswith(">")]

    items = []
    current = {"question": "", "answer": [], "references": []}
    state = "start"  # start, answer, refs

    for p in body_paras:
        # Question heading: ## [N.] Question text
        m = re.match(r"^##\s*(?:\d+\.\s*)?(.+)$", p, re.DOTALL)
        if m:
            if current["question"] or current["answer"] or current["references"]:
                items.append(current)
            current = {"question": m.group(1).strip(), "answer": [], "references": []}
            state = "answer"
            continue

        if re.match(r"^(\*\*)?(参考文献|References)[：:]?(\*\*)?$", p, re.IGNORECASE):
            state = "refs"
            continue

        if state == "answer":
            current["answer"].append(p)
        elif state == "refs":
            # Reference list items may be grouped in one paragraph; split by line.
            for line in p.split("\n"):
                line = line.strip()
                if not line:
                    continue
                ref_text = re.sub(r"^-\s+", "", line)
                current["references"].append(ref_text)

    if current["question"] or current["answer"] or current["references"]:
        items.append(current)

    return {
        "title": title,
        "source_file": FAQ_MD_PATH.name,
        "markdown_file": FAQ_MD_PATH.name,
        "total_qa": len(items),
        "items": [
            {
                "id": idx,
                "question": it["question"],
                "answer_markdown": "\n\n".join(it["answer"]).strip(),
                "references": it["references"],
            }
            for idx, it in enumerate(items, 1)
        ],
    }


def load_faq_items() -> list[dict]:
    """Load FAQ items from JSON cache, regenerating from markdown if missing."""
    if FAQ_JSON_PATH.exists():
        try:
            data = json.loads(FAQ_JSON_PATH.read_text(encoding="utf-8"))
            return data.get("items", [])
        except Exception:
            pass
    return rebuild_faq_json().get("items", [])


def rebuild_faq_json() -> dict:
    """Re-parse markdown and write JSON cache."""
    text = FAQ_MD_PATH.read_text(encoding="utf-8")
    data = parse_faq_markdown(text)
    FAQ_JSON_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def _backup_faq_markdown() -> Path | None:
    """Copy the current FAQ markdown to a timestamped backup, if it exists."""
    if not FAQ_MD_PATH.exists():
        return None
    FAQ_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = FAQ_BACKUP_DIR / f"{FAQ_MD_PATH.stem}_{timestamp}{FAQ_MD_PATH.suffix}"
    shutil.copy2(FAQ_MD_PATH, backup_path)
    return backup_path


def save_faq_markdown(text: str) -> dict:
    """Save markdown to disk and regenerate JSON."""
    _backup_faq_markdown()
    FAQ_MD_PATH.write_text(text, encoding="utf-8")
    return rebuild_faq_json()
