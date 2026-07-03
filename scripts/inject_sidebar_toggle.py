#!/usr/bin/env python3
"""Inject an explicit outline sidebar toggle into all generated paper HTML files."""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
HTML_DIR = ROOT / "archive" / "_unsorted" / "Library" / "01_curated" / "html"

BUTTON_HTML = """<button id="paper-sidebar-toggle" type="button" aria-label="Toggle outline">☰ Outline</button>"""

STYLE_HTML = """<style type="text/css">
#sidebar, #sidebar.opened { display: none !important; }
#sidebar.user-opened { display: block !important; }
#page-container { left: 0 !important; }
#sidebar.user-opened + #page-container { left: 250px !important; }
#paper-sidebar-toggle {
  position: fixed;
  top: 8px;
  left: 8px;
  z-index: 100000;
  padding: 6px 10px;
  background: #2f3236;
  color: #fff;
  border: none;
  border-radius: 4px;
  cursor: pointer;
  font-family: sans-serif;
  font-size: 13px;
  line-height: 1.4;
  transition: left 0.3s ease;
}
#paper-sidebar-toggle:hover {
  background: #0cf;
  color: #000;
}
body.sidebar-open #paper-sidebar-toggle {
  left: 258px;
}
</style>"""

SCRIPT_HTML = """<script type="text/javascript">
(function () {
  var btn = document.getElementById('paper-sidebar-toggle');
  var sidebar = document.getElementById('sidebar');
  if (!btn || !sidebar) return;
  btn.addEventListener('click', function () {
    var open = sidebar.classList.toggle('user-opened');
    document.body.classList.toggle('sidebar-open', open);
    btn.textContent = open ? '✕ Close' : '☰ Outline';
  });
})();
</script>"""


def inject(html_path: Path) -> bool:
    """Inject sidebar toggle button/style/script if not already present."""
    text = html_path.read_text(encoding="utf-8")
    if "paper-sidebar-toggle" in text:
        return False

    # Inject toggle button right after <body>
    if "<body" in text:
        # Find the closing > of <body ...> tag
        body_start = text.lower().find("<body")
        body_tag_end = text.find(">", body_start)
        if body_tag_end != -1:
            text = text[: body_tag_end + 1] + "\n" + BUTTON_HTML + text[body_tag_end + 1 :]

    # Inject style into <head>
    if "</head>" in text:
        text = text.replace("</head>", f"{STYLE_HTML}\n</head>", 1)

    # Inject script before </body>
    if "</body>" in text:
        text = text.replace("</body>", f"{SCRIPT_HTML}\n</body>", 1)
    elif "</html>" in text:
        text = text.replace("</html>", f"{SCRIPT_HTML}\n</html>", 1)
    else:
        text = text + "\n" + SCRIPT_HTML + "\n"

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

    print(f"Updated: {updated}, Skipped (already present): {skipped}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
