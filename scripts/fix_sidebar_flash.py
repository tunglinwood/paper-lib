#!/usr/bin/env python3
"""Eliminate the sidebar flash by using a dedicated user-opened class.

pdf2htmlEX adds the 'opened' class automatically. We ignore that class and use
'user-opened' for our toggle, so the sidebar stays hidden until the user clicks.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"

OLD_CSS = "#sidebar { display: none !important; }\n#sidebar.opened { display: block; }"
NEW_CSS = """#sidebar, #sidebar.opened { display: none !important; }
#sidebar.user-opened { display: block !important; }
#page-container { left: 0 !important; }
#sidebar.user-opened + #page-container { left: 250px !important; }"""

OLD_TOGGLE = "var open = sidebar.classList.toggle('opened');"
NEW_TOGGLE = "var open = sidebar.classList.toggle('user-opened');"

COLLAPSE_MARKER = "paper-sidebar-force-collapsed"


def fix(html_path: Path) -> bool:
    """Update CSS/JS and remove the collapse-on-load script."""
    text = html_path.read_text(encoding="utf-8")
    changed = False

    # Update CSS rule
    if OLD_CSS in text:
        text = text.replace(OLD_CSS, NEW_CSS, 1)
        changed = True
    elif "#sidebar.user-opened" not in text:
        # If somehow the rule is missing, inject it near the toggle style
        if "#paper-sidebar-toggle" in text:
            text = text.replace(
                "#paper-sidebar-toggle {",
                f"{NEW_CSS}\n\n#paper-sidebar-toggle {{",
                1,
            )
            changed = True

    # Update toggle JS
    if OLD_TOGGLE in text:
        text = text.replace(OLD_TOGGLE, NEW_TOGGLE, 1)
        changed = True

    # Remove the collapse-on-load script block and marker
    pattern = re.compile(
        r'<script type="text/javascript">\s*\(function \(\) \{\s*function collapseSidebar\(\)[\s\S]*?</script>\s*(?:<!-- ' + re.escape(COLLAPSE_MARKER) + r' -->\s*)?',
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

    print(f"Updated: {updated}, Skipped: {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
