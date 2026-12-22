"""Paper Agent powered by camel-ai.

Provides a ChatAgent with native tool use for answering questions about a
specific academic paper. Tools retrieve paper metadata, search the markdown
full text, read named sections, and fetch pre-generated insights.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Optional

from camel.agents import ChatAgent
from camel.messages import BaseMessage
from camel.models import ModelFactory
from camel.toolkits import FunctionTool
from camel.types import ModelPlatformType

from db import get_db, row_to_dict

PAPER_LLM_BASE_URL = os.environ.get(
    "PAPER_LLM_BASE_URL", "http://223.108.218.44:53000/api/v1"
).rstrip("/")
PAPER_LLM_API_KEY = os.environ.get("PAPER_LLM_API_KEY", "")
PAPER_LLM_MODEL = os.environ.get("PAPER_LLM_MODEL", "gkcharger")

_AGENT_SYSTEM_PROMPT = """You are a scientific/medical research assistant helping a user understand an academic paper.
Answer using ONLY the provided paper context. If the answer is not in the context, say so clearly.
Be concise but thorough. When citing information, mention the source naturally (e.g., 'According to the Methods section...' or 'The paper notes that...').
Do NOT use bracketed labels like '[Source: ...]' or '[Pre-generated insights: ...]'.
If you include a references section, use real markdown links with URLs, not '(CITE)' placeholders.
Respond in the same language as the user's question. Use Markdown formatting in your answer.
"""


def _parse_markdown_sections(text: str) -> list[tuple[int, str, str]]:
    """Parse markdown into (level, title, content) sections."""
    sections: list[tuple[int, str, str]] = []
    current_level = 0
    current_title = "Introduction"
    current_lines: list[str] = []

    for line in text.splitlines():
        heading_match = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading_match:
            if current_lines:
                sections.append(
                    (current_level, current_title, "\n".join(current_lines).strip())
                )
            current_level = len(heading_match.group(1))
            current_title = heading_match.group(2).strip()
            current_lines = []
        else:
            current_lines.append(line)

    if current_lines:
        sections.append((current_level, current_title, "\n".join(current_lines).strip()))
    return sections


def _search_markdown(text: str, query: str, max_chars: int = 4000) -> str:
    """Return the most relevant chunks of markdown for the query."""
    if not text or not query:
        return ""
    query_terms = [t.lower() for t in re.findall(r"\b\w+\b", query) if len(t) > 2]
    if not query_terms:
        return text[:max_chars]

    sections = _parse_markdown_sections(text)
    scored = []
    for level, title, content in sections:
        candidate = f"{title}\n{content}".lower()
        score = sum(candidate.count(term) for term in query_terms)
        title_lower = title.lower()
        score += sum(title_lower.count(term) * 3 for term in query_terms)
        if score > 0:
            scored.append((score, level, title, content))

    scored.sort(key=lambda x: (-x[0], x[1]))
    results = []
    total = 0
    for score, level, title, content in scored:
        chunk = f"{'#' * level} {title}\n{content}".strip()
        if total + len(chunk) > max_chars:
            remaining = max_chars - total
            if remaining > 100:
                results.append(chunk[:remaining])
            break
        results.append(chunk)
        total += len(chunk) + 2
    return "\n\n".join(results)


def _read_markdown_section(text: str, section_title: str) -> str:
    """Return the content of the section whose title best matches section_title."""
    if not text:
        return ""
    sections = _parse_markdown_sections(text)
    target_lower = section_title.lower()
    for level, title, content in sections:
        if title.lower() == target_lower:
            return content
    for level, title, content in sections:
        if target_lower in title.lower() or title.lower() in target_lower:
            return content
    return "Section not found."


def _format_paper_metadata(paper: dict) -> str:
    parts = [
        f"Title: {paper.get('title') or ''}",
        f"Authors: {', '.join(paper.get('authors') or [])}",
        f"Year: {paper.get('year') or ''}",
        f"Venue: {paper.get('venue') or ''}",
    ]
    if paper.get("abstract"):
        parts.append(f"Abstract: {paper['abstract']}")
    return "\n".join(parts)


def _format_insights_summary(paper_id: str, lang: str) -> str:
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT en_json, zh_json FROM paper_insights WHERE paper_id = ?", (paper_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return "No pre-generated insights available."
    try:
        sections = json.loads(row["en_json"] if lang == "en" else row["zh_json"])
    except json.JSONDecodeError:
        return "No pre-generated insights available."

    order = ["summary", "key_findings", "methods", "clinical_implications", "limitations"]
    titles = {
        "summary": "Summary" if lang == "en" else "摘要",
        "key_findings": "Key Findings" if lang == "en" else "主要发现",
        "methods": "Methods" if lang == "en" else "研究方法",
        "clinical_implications": "Clinical Implications" if lang == "en" else "临床意义",
        "limitations": "Limitations" if lang == "en" else "局限性",
    }
    parts = []
    for key in order:
        value = sections.get(key)
        if not value:
            continue
        if isinstance(value, list):
            value = "\n".join(str(v) for v in value)
        parts.append(f"{titles.get(key, key)}:\n{value}")
    return "\n\n".join(parts) or "No pre-generated insights available."


def _clean_agent_output(text: str) -> str:
    """Remove common LLM disclaimer lines and citation artifacts from agent answers.

    Also resolves FastGPT-style `[text](CITE)` placeholders by looking up the real
    URL in the response's reference section, so inline citations become real links.
    """
    if not text:
        return text

    cutoff_patterns = [
        r"^>\s*内容为AI生成",
        r"^>\s*本内容为AI生成",
        r"^>\s*.*AI生成.*",
        r"^>\s*.*医学部确认.*",
        r"^>\s*.*说明书为准.*",
        r"^>\s*.*分享之前.*",
        r"^#{1,6}\s*参考来源",
        r"^\*\*参考来源\*\*$",
        r"^参考来源$",
        r"^\*\*知识库文献\*\*$",
        r"^知识库文献$",
        r"^\*\*网页搜索\*\*$",
        r"^网页搜索$",
        r"^\*\*网页搜索结果\*\*$",
        r"^网页搜索结果$",
    ]

    lines = text.splitlines()
    cutoff_index = len(lines)
    for i, line in enumerate(lines):
        if any(re.match(p, line.strip(), re.IGNORECASE) for p in cutoff_patterns):
            cutoff_index = i
            break

    body_lines = lines[:cutoff_index]
    ref_lines = lines[cutoff_index:]

    ref_url_map: dict[str, str] = {}
    ref_pattern = re.compile(r"^\s*(?:\d+\.|[-*])\s*\[([^\]]+)\]\((https?://[^)]+)\)")
    for line in ref_lines:
        m = ref_pattern.match(line.strip())
        if m:
            label, url = m.group(1), m.group(2)
            if label not in ref_url_map:
                ref_url_map[label] = url

    cite_pattern = re.compile(r"\[([^\]]+)\]\(\s*CITE\s*\)")

    def replace_cite(match: re.Match) -> str:
        label = match.group(1)
        url = ref_url_map.get(label)
        if url:
            return f"[{label}]({url})"
        return label

    cleaned_body = cite_pattern.sub(replace_cite, "\n".join(body_lines))
    cleaned_body = re.sub(r"\s*\bchunk-[a-f0-9]{32}\b", "", cleaned_body)

    cleaned_refs = []
    if ref_url_map:
        cleaned_refs.append("\n---\n\n**References / 参考来源**")
        for idx, (label, url) in enumerate(ref_url_map.items(), start=1):
            cleaned_refs.append(f"{idx}. [{label}]({url})")

    cleaned_lines = cleaned_body.splitlines()
    while cleaned_lines and not cleaned_lines[-1].strip():
        cleaned_lines.pop()

    if cleaned_refs:
        cleaned_lines.extend(cleaned_refs)

    return "\n".join(cleaned_lines)


def _paper_tools(paper: dict, md_text: Optional[str], lang: str) -> list[FunctionTool]:
    """Build camel-ai FunctionTool list bound to a specific paper."""

    def get_paper_metadata() -> str:
        """Get the paper title, authors, year, venue, and abstract."""
        return _format_paper_metadata(paper)

    def search_markdown(query: str) -> str:
        """Search the paper markdown for content relevant to a query. Returns the most relevant sections/chunks."""
        if not md_text:
            return "Markdown not available."
        return _search_markdown(md_text, query)

    def read_markdown_section(section_title: str) -> str:
        """Read the full content of a specific markdown section by heading title."""
        if not md_text:
            return "Markdown not available."
        return _read_markdown_section(md_text, section_title)

    def get_paper_insights_summary() -> str:
        """Get the pre-generated structured insights summary for the paper."""
        return _format_insights_summary(paper["paper_id"], lang)

    return [
        FunctionTool(get_paper_metadata),
        FunctionTool(search_markdown),
        FunctionTool(read_markdown_section),
        FunctionTool(get_paper_insights_summary),
    ]


def _create_paper_agent(
    paper: dict,
    md_text: Optional[str],
    lang: str,
    history: Optional[list[dict]] = None,
    stream: bool = True,
) -> ChatAgent:
    """Create a camel-ai ChatAgent for the given paper."""
    model = ModelFactory.create(
        model_platform=ModelPlatformType.OPENAI_COMPATIBLE_MODEL,
        model_type=PAPER_LLM_MODEL,
        url=f"{PAPER_LLM_BASE_URL}/",
        api_key=PAPER_LLM_API_KEY,
        model_config_dict={
            "temperature": 0.3,
            "max_tokens": 4096,
            "stream": stream,
        },
    )

    context_parts = [_format_paper_metadata(paper)]
    insights = _format_insights_summary(paper["paper_id"], lang)
    if insights and "No pre-generated insights" not in insights:
        context_parts.append(f"Pre-generated insights:\n{insights}")
    if md_text:
        context_parts.append(
            f"Relevant excerpts from the paper:\n{_search_markdown(md_text, '', max_chars=2000)}"
        )

    system_prompt = _AGENT_SYSTEM_PROMPT + "\n\n" + "\n\n".join(context_parts)

    agent = ChatAgent(
        system_message=system_prompt,
        model=model,
        tools=_paper_tools(paper, md_text, lang),
        message_window_size=12,
    )

    if history:
        for msg in history[-10:]:
            role = msg.get("role")
            content = msg.get("content", "")
            if role == "user" and content:
                agent.update_memory(
                    BaseMessage.make_user_message(role_name="User", content=content),
                    role="user",
                )
            elif role == "assistant" and content:
                agent.update_memory(
                    BaseMessage.make_assistant_message(
                        role_name="Assistant", content=content
                    ),
                    role="assistant",
                )

    return agent


async def run_paper_agent(
    paper: dict, md_text: Optional[str], user_question: str, lang: str = "en"
) -> str:
    """Run the camel-ai paper agent and return the final answer (non-streaming)."""
    agent = _create_paper_agent(paper, md_text, lang, stream=False)
    response = await agent.astep(user_question)
    if not response.msgs:
        return "The model did not return a response."
    return _clean_agent_output(response.msgs[-1].content)


async def stream_paper_agent(
    paper: dict, md_text: Optional[str], messages: list[dict], lang: str = "en"
):
    """Stream the camel-ai paper agent response.

    Yields `(delta: str | None, done: bool, full: str)` tuples. While the model
    is generating text, `delta` contains the incremental token and `done` is
    False. After the response is complete, yields `(None, True, full_cleaned)`.
    """
    if not messages:
        yield None, True, ""
        return

    question = messages[-1].get("content", "")
    history = messages[:-1]

    agent = _create_paper_agent(paper, md_text, lang, history=history)
    streaming_response = await agent.astep(question)

    full_parts: list[str] = []
    async for response in streaming_response:
        if response.msgs:
            delta = response.msgs[-1].content
            if delta:
                full_parts.append(delta)
                yield delta, False, ""

    full = _clean_agent_output("".join(full_parts))
    yield None, True, full
