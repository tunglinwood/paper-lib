#!/usr/bin/env python3
"""Ensure the pdf2htmlEX outline sidebar is collapsed by default."""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"

MARKER = "paper-sidebar-collapsed-default"
STYLE_HTML = """<style type="text/css">
#sidebar, #sidebar.opened { display: none !important; }
#sidebar.user-opened { display: block !important; }
#page-container { left: 0 !important; }
#sidebar.user-opened + #page-container { left: 250px !important; }
</style>"""


def inject(html_path: Path) -> bool:
    """Add collapse-by-default CSS if not already present."""
    text = html_path.read_text(encoding="utf-8")
    if MARKER in text:
        return False

    # Insert right before the toggle button style so it is easy to find,
    # or before </head> if the toggle style is not present.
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
        if inject(html_path):
            updated += 1
        else:
            skipped += 1

    print(f"Updated: {updated}, Skipped (already collapsed): {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
