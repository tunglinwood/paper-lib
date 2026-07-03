#!/usr/bin/env python3
"""Ensure the pdf2htmlEX page container starts at left:0 and only shifts when the
user explicitly opens the sidebar. This removes the empty white strip that appears
when the auto-opened sidebar is hidden.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"

MARKER = "paper-page-container-shift-fix"
STYLE_HTML = """<style type="text/css">
#page-container { left: 0 !important; }
#sidebar.user-opened + #page-container { left: 250px !important; }
</style>"""


def fix(html_path: Path) -> bool:
    """Inject page-container shift CSS if not already present."""
    text = html_path.read_text(encoding="utf-8")
    if MARKER in text:
        return False

    if "</head>" in text:
        text = text.replace("</head>", f"{STYLE_HTML}\n<!-- {MARKER} -->\n</head>", 1)
    else:
        text = text.replace("<body>", f"{STYLE_HTML}\n<!-- {MARKER} -->\n<body>", 1)

    html_path.write_text(text, encoding="utf-8")
    return True


def main() -> int:
    if not HTML_DIR.is_dir():
        print(f"HTML directory not found: {HTML_DIR}", file=sys.stderr)
        return 1

    updated = 0
    skipped = 0
    for html_path in sorted(HTML_DIR.glob("*.html")):
        if fix(html_path):
            updated += 1
        else:
            skipped += 1

    print(f"Updated: {updated}, Skipped (already fixed): {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
