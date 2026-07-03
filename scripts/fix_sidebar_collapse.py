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

MARKER = "paper-sidebar-force-collapsed"
COLLAPSE_SCRIPT = """<script type="text/javascript">
(function () {
  function collapseSidebar() {
    var sb = document.getElementById('sidebar');
    if (sb) sb.classList.remove('opened');
    document.body.classList.remove('sidebar-open');
    var btn = document.getElementById('paper-sidebar-toggle');
    if (btn) btn.textContent = '☰ Outline';
  }
  if (document.readyState === 'complete') {
    setTimeout(collapseSidebar, 50);
  } else {
    window.addEventListener('load', function () {
      setTimeout(collapseSidebar, 50);
    });
  }
})();
</script>"""


def fix(html_path: Path) -> bool:
    """Ensure sidebar is collapsed by default."""
    text = html_path.read_text(encoding="utf-8")

    # 1. Make the default hidden rule !important so pdf2htmlEX cannot override it
    #    with a class-only rule.
    old_rule = "#sidebar { display: none; }"
    new_rule = "#sidebar { display: none !important; }"
    if old_rule in text:
        text = text.replace(old_rule, new_rule, 1)
        changed = True
    elif new_rule not in text:
        # If neither rule exists, inject one before </head>
        if "</head>" in text:
            text = text.replace(
                "</head>",
                f'<style type="text/css">{new_rule}</style>\n</head>',
                1,
            )
        changed = True
    else:
        changed = False

    # 2. Inject the collapse-on-load script if not already present.
    if MARKER not in text:
        if "</body>" in text:
            text = text.replace("</body>", f"{COLLAPSE_SCRIPT}\n<!-- {MARKER} -->\n</body>", 1)
        elif "</html>" in text:
            text = text.replace("</html>", f"{COLLAPSE_SCRIPT}\n<!-- {MARKER} -->\n</html>", 1)
        else:
            text = text + "\n" + COLLAPSE_SCRIPT + f"\n<!-- {MARKER} -->\n"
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
