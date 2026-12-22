#!/usr/bin/env python3
"""
Extract paper metadata from a PDF or HTML file using:
1. Text extraction from HTML (preferred) or PDF via `extract_text.py`
2. Local LLM (hua-llm) to extract structured metadata
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

import requests

from extract_text import extract_html_text, extract_pdf_text

LLM_BASE = os.getenv("LLM_BASE_URL", "http://223.108.218.44:54001/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "hua-llm")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")

EXTRACTION_PROMPT = """You are a research paper metadata extractor.
Given the text extracted from the first pages of a research paper, extract the following fields and return them as a single JSON object.

Required JSON schema:
{
  "title": "string or null",
  "authors": ["list of strings"],
  "year": "integer or null",
  "venue": "string or null",
  "doi": "string or null",
  "abstract": "string or null"
}

Rules:
- Return ONLY the JSON object. No markdown code blocks, no extra text.
- If a field is not found, use null (not empty string).
- For authors, extract full names as a list of strings.
- For year, extract the 4-digit publication year.
- For venue, extract the journal or conference name.
- For DOI, extract just the DOI string (e.g., "10.1234/example").
- For abstract, extract the paper abstract/summary if present.

Output ONLY valid JSON. Do not wrap in markdown fences. No explanations before or after.
"""


def extract_metadata(text: str) -> dict:
    """Use local LLM to extract structured paper metadata from text."""
    resp = requests.post(
        f"{LLM_BASE}/chat/completions",
        headers={"Authorization": f"Bearer {LLM_API_KEY}"},
        json={
            "model": LLM_MODEL,
            "messages": [
                {"role": "user", "content": f"{EXTRACTION_PROMPT}\n\n---\n\nExtracted text:\n{text[:100000]}"},
            ],
            "temperature": 0.1,
            "max_tokens": 4096,
            "chat-template-kwargs": {"enable_thinking": False},
        },
        timeout=300,
    )
    resp.raise_for_status()
    data = resp.json()
    msg = data["choices"][0]["message"]
    content = msg.get("content")

    if content is None and msg.get("reasoning_content"):
        content = msg["reasoning_content"]

    if not content:
        raise ValueError("LLM returned empty content")

    content = content.strip()
    if content.startswith("```json"):
        content = content[7:]
    if content.startswith("```"):
        content = content[3:]
    if content.endswith("```"):
        content = content[:-3]
    content = content.strip()

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        # Try to find and parse the first JSON object
        start = content.find("{")
        end = content.rfind("}")
        if start != -1 and end != -1 and end > start:
            try:
                return json.loads(content[start:end + 1])
            except json.JSONDecodeError:
                pass

        # Last resort: line-by-line extraction with safe defaults
        print(f"[WARN] JSON parse failed, falling back to line-by-line extraction", file=sys.stderr)
        fallback = {
            "title": None,
            "authors": [],
            "year": None,
            "venue": None,
            "doi": None,
            "abstract": None,
        }
        doi_match = re.search(r'10\.\d{4,}[^\s"]+', content)
        if doi_match:
            fallback["doi"] = doi_match.group(0).rstrip("\"').,>")
        year_match = re.search(r'\b(20\d{2}|19\d{2})\b', content)
        if year_match:
            fallback["year"] = int(year_match.group(1))
        # Title: first substantial line that isn't a DOI, year-only, or author list
        for line in content.split('\n'):
            line = line.strip()
            if len(line) > 10 and not re.match(r'^(10\.\d|20\d{2}|19\d{2})', line):
                fallback["title"] = line[:200]
                break
        return fallback


def main():
    parser = argparse.ArgumentParser(description="Extract paper metadata from a PDF or HTML file")
    parser.add_argument("input_path", help="Path to PDF or HTML file")
    parser.add_argument("--html", action="store_true", help="Treat input as HTML (pdf2htmlEX output) instead of PDF")
    args = parser.parse_args()

    if not os.path.exists(args.input_path):
        print(json.dumps({"error": f"File not found: {args.input_path}"}), file=sys.stderr)
        sys.exit(1)

    mode = "HTML" if args.html else "PDF"
    print(f"[1/3] Extracting text from {mode}: {args.input_path}", file=sys.stderr)
    if args.html:
        text = extract_html_text(args.input_path)
    else:
        text = extract_pdf_text(args.input_path)
    print(f"      Extracted {len(text)} chars", file=sys.stderr)

    print(f"[2/3] Extracting metadata via LLM ({LLM_MODEL})...", file=sys.stderr)
    metadata = extract_metadata(text)

    print(f"[3/3] Done.", file=sys.stderr)
    print(json.dumps({"metadata": metadata}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
