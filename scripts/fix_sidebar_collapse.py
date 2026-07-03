#!/usr/bin/env python3
"""Force the pdf2htmlEX outline sidebar to be collapsed on page load.

pdf2htmlEX's own viewer automatically adds the 'opened' class to #sidebar when
an outline exists. We counteract that with !important CSS and a small script
that removes the class after the viewer initializes.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"

MARKER = "paper-sidebar-user-opened"
STYLE_HTML = """<style type="text/css">
#sidebar, #sidebar.opened { display: none !important; }
#sidebar.user-opened { display: block !important; }
#page-container { left: 0 !important; }
#sidebar.user-opened + #page-container { left: 250px !important; }
</style>"""


def fix(html_path: Path) -> bool:
    """Ensure sidebar is collapsed by default and uses user-opened class."""
    text = html_path.read_text(encoding="utf-8")
    changed = False

    # Inject CSS rule that ignores pdf2htmlEX's auto-added 'opened' class.
    if "#sidebar.user-opened" not in text:
        if "</head>" in text:
            text = text.replace("</head>", f"{STYLE_HTML}\n<!-- {MARKER} -->\n</head>", 1)
        else:
            text = text.replace("<body>", f"{STYLE_HTML}\n<!-- {MARKER} -->\n<body>", 1)
        changed = True

    # Make any existing toggle use the user-opened class.
    if "sidebar.classList.toggle('opened')" in text:
        text = text.replace(
            "sidebar.classList.toggle('opened')",
            "sidebar.classList.toggle('user-opened')",
        )
        changed = True

    # Remove any old collapse-on-load script (deprecated approach).
    import re
    pattern = re.compile(
        r'<script type="text/javascript">\s*\(function \(\) \{\s*function collapseSidebar\(\)[\s\S]*?</script>\s*(?:<!-- paper-sidebar-force-collapsed -->\s*)?',
        re.MULTILINE,
    )
    new_text, count = pattern.subn("", text)
    if count:
        text = new_text
        changed = True

    if changed:
        html_path.write_text(text, encoding="utf-8")
    return changed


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
