"""Cleanup converted FAQ markdown to match faq_parser expected format.

Usage:
    uv run scripts/cleanup_faq_markdown.py 多格列艾汀FAQ_20260902.md
"""
import re
import sys
from pathlib import Path


def cleanup_markdown(input_path: Path, output_path: Path) -> None:
    text = input_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    out = []

    title = "FAQ问答对集合"
    q_index = 0
    in_refs = False

    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Skip empty artifacts.
        if not stripped:
            if in_refs:
                # refs already emit their own spacing; skip extra blanks
                i += 1
                continue
            out.append("")
            i += 1
            continue

        # Remove duplicate title line(s).
        cleaned_stripped = stripped.replace("**", "").replace(" ", "").strip()
        if cleaned_stripped == title:
            i += 1
            continue

        # Skip empty bold artifacts.
        if re.match(r"^\\*+\\s*\\*+$", stripped):
            i += 1
            continue

        # First H1 is title.
        if re.match(r"^#\\s+", stripped) and q_index == 0:
            out.append(stripped)
            q_index += 1
            i += 1
            continue

        # Subsequent H1s are questions.
        if re.match(r"^#\\s+", stripped):
            in_refs = False
            question = re.sub(r"^#\\s+", "", stripped).strip()
            question = re.sub(r"^[A-Za-z]：\\s*", "", question)
            out.append("")
            out.append(f"## {q_index}. {question}")
            q_index += 1
            i += 1
            continue

        # Detect references section (plain or bold).
        if re.match(r"^\\*?\\*?参考文献\\*?\\*?:?\\s*$", stripped):
            in_refs = True
            out.append("")
            out.append("**参考文献：**")
            out.append("")
            i += 1
            continue

        if in_refs:
            # References end when we hit a heading.
            if re.match(r"^#{1,6}\\s+", stripped):
                in_refs = False
                continue
            ref = stripped.lstrip("- ").strip()
            # Remove bold markers around whole reference.
            ref = ref.replace("**", "")
            if ref:
                out.append(f"- {ref}")
            i += 1
            continue

        # Remove standalone "A：" or "A:" lines.
        if re.match(r"^[A-Za-z]：[\\s\\u3000]*$", stripped):
            i += 1
            continue
        # Remove "A：" prefix from answer paragraph.
        line = re.sub(r"^[A-Za-z]：\\s*", "", line)

        # Clean excessive bold markers from converter noise.
        line = re.sub(r"\\*\\*\\s*\\*\\*", "", line)
        line = re.sub(r"\\*\\*\\*\\*", "", line)

        out.append(line)
        i += 1

    # Normalize blank lines.
    content = "\n".join(out)
    content = re.sub(r"\n{3,}", "\n\n", content)
    content = content.strip() + "\n"

    output_path.write_text(content, encoding="utf-8")
    print(f"Cleaned {input_path} -> {output_path}")


def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <md_path>")
        sys.exit(1)

    input_path = Path(sys.argv[1])
    if not input_path.is_absolute():
        input_path = Path.cwd() / input_path

    cleanup_markdown(input_path, input_path)


if __name__ == "__main__":
    main()
