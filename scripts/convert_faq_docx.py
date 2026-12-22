"""Convert FAQ Word document to markdown with image extraction and link preservation.

Usage:
    uv run scripts/convert_faq_docx.py FAQ/FAQ问答对集合_20260902.docx

Output:
    多格列艾汀FAQ_<date>.md in the project root
    FAQ/media/<image files>
"""
import hashlib
import re
import sys
from datetime import datetime
from pathlib import Path

from docx import Document
from docx.enum.text import WD_PARAGRAPH_ALIGNMENT

ROOT = Path(__file__).parent.parent
MEDIA_DIR = ROOT / "FAQ" / "media"


def ensure_media_dir() -> None:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)


def save_image(image_bytes: bytes, ext: str) -> str:
    file_hash = hashlib.sha256(image_bytes).hexdigest()[:12]
    name = f"faq_{file_hash}{ext}"
    path = MEDIA_DIR / name
    path.write_bytes(image_bytes)
    return f"/FAQ/media/{name}"


def get_image_extension(content_type: str | None) -> str:
    if not content_type:
        return ".png"
    mapping = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/svg+xml": ".svg",
    }
    return mapping.get(content_type, ".png")


def iter_paragraph_items(paragraph):
    """Yield text runs and inline shapes in document order."""
    from docx.oxml.ns import qn

    p = paragraph._element
    for child in p.iter():
        tag = child.tag.split("}")[-1]
        if tag == "r":
            yield ("run", child)
        elif tag == "drawing":
            inline = child.find(qn("wp:inline"))
            if inline is not None:
                yield ("image", inline)


def extract_run_text(run_elem, doc) -> str:
    """Extract text from a run element, converting bold/italic/hyperlinks."""
    from docx.oxml.ns import qn

    rPr = run_elem.find(qn("w:rPr"))
    bold = False
    italic = False
    if rPr is not None:
        bold = rPr.find(qn("w:b")) is not None
        italic = rPr.find(qn("w:i")) is not None

    t_elems = run_elem.findall(qn("w:t"))
    text = "".join(t.text or "" for t in t_elems)

    parent = run_elem.getparent()
    parent_tag = parent.tag.split("}")[-1] if parent is not None else ""
    if parent_tag == "hyperlink" and parent is not None:
        rel_id = parent.get(qn("r:id"))
        if rel_id:
            try:
                href = doc.part.rels[rel_id].target_ref
                text = f"[{text}]({href})"
            except Exception:
                pass

    if bold:
        text = f"**{text}**"
    if italic:
        text = f"*{text}*"

    return text


def extract_inline_image(inline_elem, doc) -> str | None:
    """Extract image bytes from inline element and return markdown reference."""
    from docx.oxml.ns import qn

    blip = inline_elem.find(".//" + qn("a:blip"))
    if blip is None:
        return None
    embed = blip.get(qn("r:embed"))
    if not embed:
        return None
    try:
        image_part = doc.part.related_parts[embed]
        image_bytes = image_part.blob
        ext = get_image_extension(image_part.content_type)
        url = save_image(image_bytes, ext)
        return f"![FAQ image]({url})"
    except Exception as e:
        print(f"Warning: failed to extract image: {e}")
        return None


def paragraph_to_markdown(paragraph, doc) -> str:
    """Convert a single paragraph to markdown string."""
    items = list(iter_paragraph_items(paragraph))
    if not items:
        return ""

    parts = []
    for kind, elem in items:
        if kind == "run":
            parts.append(extract_run_text(elem, doc))
        elif kind == "image":
            img_md = extract_inline_image(elem, doc)
            if img_md:
                parts.append(img_md)

    text = "".join(parts).strip()
    if not text:
        return ""

    return text


def is_bullet_paragraph(paragraph) -> bool:
    """Check if paragraph is a list item."""
    p = paragraph._element
    numPr = p.find(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}numPr")
    return numPr is not None


def is_heading1(paragraph) -> bool:
    """Check if paragraph style is Heading 1."""
    style_name = paragraph.style.name if paragraph.style else ""
    return style_name == "Heading 1" or style_name.startswith("标题 1")


def clean_text(text: str) -> str:
    """Remove excessive bold artifacts."""
    # Remove empty bold blocks.
    text = re.sub(r"\*\*\s*\*\*", "", text)
    text = re.sub(r"\*\*\*\*", "", text)
    # Remove leading A： answer prefix.
    text = re.sub(r"^[A-Za-z]：\s*", "", text)
    return text


def convert_docx_to_markdown(docx_path: Path, output_path: Path) -> None:
    doc = Document(str(docx_path))
    ensure_media_dir()

    lines = []
    lines.append("# FAQ问答对集合")
    lines.append("")
    lines.append(f"> 来源：{docx_path.name}")
    lines.append(f"> 转换时间：{datetime.now().isoformat()}")
    lines.append("")

    q_index = 0
    in_refs = False
    title_seen = False

    def is_title_text(text: str) -> bool:
        t = text.replace("**", "").replace(" ", "").strip()
        return t == "FAQ问答对集合" or ("FAQ" in t and "问答对集合" in t and len(t) < 20)

    for paragraph in doc.paragraphs:
        raw_text = paragraph.text.strip()
        if not raw_text and not paragraph._element.findall(".//{http://schemas.openxmlformats.org/wordprocessingml/2006/main}drawing"):
            if in_refs:
                in_refs = False
            continue

        md = paragraph_to_markdown(paragraph, doc)
        if not md:
            continue

        cleaned = clean_text(md)
        if not cleaned:
            continue

        # Duplicate title line (bold centered title).
        if is_title_text(cleaned) and title_seen:
            continue

        # H1 that looks like the document title is the title.
        if is_heading1(paragraph) and is_title_text(cleaned) and not title_seen:
            title_seen = True
            continue

        # Other H1s are questions.
        if is_heading1(paragraph):
            in_refs = False
            q_index += 1
            question = re.sub(r"^#\s+", "", cleaned).lstrip("#").strip()
            lines.append("")
            lines.append(f"## {q_index}. {question}")
            lines.append("")
            continue

        # Bullet paragraphs.
        if is_bullet_paragraph(paragraph):
            item = cleaned.lstrip("- ").strip()
            lines.append(f"- {item}")
            continue

        # References section header.
        if re.match(r"^\*?\*?参考文献\*?\*?:?\s*$", cleaned):
            in_refs = True
            # Ensure blank line before the references header so it becomes its own paragraph.
            if lines and lines[-1].strip():
                lines.append("")
            lines.append("**参考文献：**")
            lines.append("")
            continue

        if in_refs:
            # References end at next heading.
            if is_heading1(paragraph):
                in_refs = False
                continue
            ref = cleaned.lstrip("- ").strip().replace("**", "")
            if ref:
                lines.append(f"- {ref}")
            continue

        # Regular paragraph.
        lines.append(cleaned)

    content = "\n".join(lines)

    # Remove duplicate title line that appears as centered bold text.
    content = re.sub(r"\n\*\*FAQ问答对集合\*\*\n", "\n", content)

    # Normalize blank lines.
    content = re.sub(r"\n{3,}", "\n\n", content)
    content = content.strip() + "\n"

    output_path.write_text(content, encoding="utf-8")
    print(f"Wrote {output_path}")
    print(f"Extracted images to {MEDIA_DIR}")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <docx_path>")
        sys.exit(1)

    docx_path = Path(sys.argv[1])
    if not docx_path.is_absolute():
        docx_path = ROOT / docx_path

    if not docx_path.exists():
        print(f"File not found: {docx_path}")
        sys.exit(1)

    match = re.search(r"_(\d{8})\.docx$", docx_path.name)
    date_suffix = match.group(1) if match else datetime.now().strftime("%Y%m%d")
    output_path = ROOT / f"多格列艾汀FAQ_{date_suffix}.md"

    convert_docx_to_markdown(docx_path, output_path)


if __name__ == "__main__":
    main()
