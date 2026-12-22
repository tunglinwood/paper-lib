#!/usr/bin/env python3
"""Paper Library MCP server (read-only, Streamable HTTP).

Exposes 6 read-only tools backed by the Paper Library production backend API
(whitelisted endpoints only, fixed upstream base URL):

    search_papers       -> GET /api/search
    list_papers         -> GET /api/papers           (trimmed fields)
    get_paper           -> GET /api/paper
    get_paper_markdown  -> GET /api/papers/{id}/markdown
    get_paper_html      -> GET /api/papers/{id}/html
    get_rankings        -> GET /api/rankings

MCP endpoint: http://<host>:<MCP_PORT>/mcp (Streamable HTTP, Bearer auth)
Health check: http://<host>:<MCP_PORT>/health

Environment variables:
    MCP_HOST             bind address (default 0.0.0.0)
    MCP_PORT             listen port (default 9100)
    MCP_TOKEN            required Bearer token for the MCP endpoint
    PAPER_LIB_API_BASE   loopback upstream base URL (default http://127.0.0.1:9000)
    MCP_LOG_LEVEL        uvicorn log level (default info)
"""

from __future__ import annotations

import hmac
import json
import os
import sys
from typing import Annotated, Any, Literal
from urllib.parse import quote, urlparse

import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import Field
from starlette.datastructures import Headers
from starlette.responses import JSONResponse

SERVICE_NAME = "paper-lib-mcp"
MCP_PATH = "/mcp"
ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _load_config() -> tuple[str, int, str, str, str]:
    host = os.environ.get("MCP_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port_raw = os.environ.get("MCP_PORT", "9100").strip() or "9100"
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise SystemExit(f"MCP_PORT must be an integer, got {port_raw!r}") from exc
    token = os.environ.get("MCP_TOKEN", "").strip()
    if not token:
        raise SystemExit("MCP_TOKEN environment variable is required (non-empty Bearer token)")
    api_base = os.environ.get("PAPER_LIB_API_BASE", "http://127.0.0.1:9000").strip().rstrip("/")
    parsed = urlparse(api_base)
    if parsed.scheme != "http" or parsed.hostname not in ALLOWED_LOOPBACK_HOSTS:
        raise SystemExit(
            "PAPER_LIB_API_BASE must be an http loopback URL such as http://127.0.0.1:9000 "
            f"(got {api_base!r})"
        )
    log_level = os.environ.get("MCP_LOG_LEVEL", "info").strip() or "info"
    return host, port, token, api_base, log_level


MCP_HOST, MCP_PORT, MCP_TOKEN, API_BASE, LOG_LEVEL = _load_config()

mcp = FastMCP(
    SERVICE_NAME,
    instructions=(
        "论文库（Paper Library）只读 MCP 服务。提供论文检索、清单总览、单篇元数据/摘要、"
        "Markdown 全文、HTML 全文与热度排行；所有工具均为只读，不提供任何写入或删除能力。"
        "检索论文请优先使用 search_papers。"
    ),
    host=MCP_HOST,
    port=MCP_PORT,
    streamable_http_path=MCP_PATH,
    stateless_http=True,
    json_response=True,
    # Clients reach this service by IP (10.8.8.28) behind a bearer token, not a browser
    # origin; DNS-rebinding host checks would reject legitimate non-localhost Host headers.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)

HTTP_TIMEOUT = httpx.Timeout(60.0, connect=5.0)
TRIMMED_PAPER_FIELDS = ("paper_id", "title", "authors", "year", "venue", "doi")


async def _api_request(
    method: str,
    path: str,
    params: dict[str, Any] | None = None,
    *,
    raw_text: bool = False,
) -> Any:
    """Call a whitelisted backend endpoint.

    ``path`` is always built internally from a fixed table; no tool argument can
    influence the host, scheme, or arbitrary path (prevents SSRF / path traversal).
    """
    url = f"{API_BASE}{path}"
    query = {k: v for k, v in (params or {}).items() if v is not None}
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as client:
            response = await client.request(method, url, params=query)
    except httpx.HTTPError as exc:
        raise ToolError(f"无法连接论文库后端 {API_BASE}: {exc}") from exc

    if response.status_code >= 400:
        detail: Any = response.text.strip()
        try:
            payload = response.json()
            if isinstance(payload, dict) and "detail" in payload:
                raw_detail = payload["detail"]
                detail = raw_detail if isinstance(raw_detail, str) else json.dumps(raw_detail, ensure_ascii=False)
        except ValueError:
            pass
        if not detail:
            detail = response.reason_phrase or "无响应体"
        raise ToolError(f"论文库后端返回 HTTP {response.status_code}: {detail}")

    if raw_text:
        return response.text
    try:
        return response.json()
    except ValueError as exc:
        raise ToolError(
            f"论文库后端返回非 JSON 响应（HTTP {response.status_code}）: {response.text[:500]}"
        ) from exc


@mcp.tool()
async def search_papers(
    q: Annotated[
        str,
        Field(description="模糊检索词：匹配标题、作者、期刊/会议、标签、DOI、摘要；留空表示不按关键词过滤"),
    ] = "",
    year_from: Annotated[
        int | None,
        Field(description="起始出版年份（含），例如 2020；不传表示不限制"),
    ] = None,
    year_to: Annotated[
        int | None,
        Field(description="结束出版年份（含），例如 2024；不传表示不限制"),
    ] = None,
    source: Annotated[
        str | None,
        Field(description="按来源集合过滤（精确匹配），例如 \"Hua Publication\"；不传表示不限制"),
    ] = None,
    venue: Annotated[
        str | None,
        Field(description="按期刊/会议名称过滤（精确匹配），例如 \"Nature Medicine\"；不传表示不限制"),
    ] = None,
    sort: Annotated[
        Literal["year", "title", "relevance"] | None,
        Field(
            description=(
                "排序方式：year=按年份倒序；title=按标题升序；relevance=相关性"
                "（有 q 时后端默认）；不传则由后端决定"
            )
        ),
    ] = None,
    page: Annotated[
        int,
        Field(ge=1, description="页码，从 1 开始（默认 1）"),
    ] = 1,
    page_size: Annotated[
        int,
        Field(ge=1, le=100, description="每页返回条数，1-100（默认 20）"),
    ] = 20,
) -> dict[str, Any]:
    """论文检索（主入口）。

    按关键词模糊匹配（标题/作者/期刊/标签/DOI/摘要）并可按年份、来源、期刊筛选，
    分页返回论文列表，每项包含 paper_id、标题、作者、年份、期刊、DOI、摘要等字段。
    需要查找论文或做主题调研时优先调用本工具；拿到 paper_id 后再用 get_paper /
    get_paper_markdown 获取详情与正文。
    """
    params: dict[str, Any] = {
        "q": q or "",
        "page": page,
        "page_size": page_size,
    }
    if year_from is not None:
        params["year_from"] = year_from
    if year_to is not None:
        params["year_to"] = year_to
    if source:
        params["source"] = source
    if venue:
        params["venue"] = venue
    if sort:
        params["sort"] = sort
    return await _api_request("GET", "/api/search", params)


@mcp.tool(structured_output=False)
async def list_papers() -> str:
    """列出论文库全部论文的精简清单。

    只返回精简字段（paper_id、title、authors、year、venue、doi），不含摘要、正文、
    文件路径等大字段，适合快速总览或查找 paper_id。全库书目较多时建议改用
    search_papers 分页检索。
    """
    papers = await _api_request("GET", "/api/papers")
    if not isinstance(papers, list):
        raise ToolError("论文库后端 /api/papers 返回了非预期的响应格式（期望 JSON 数组）")
    trimmed = [
        {field: paper.get(field) for field in TRIMMED_PAPER_FIELDS}
        for paper in papers
        if isinstance(paper, dict)
    ]
    return json.dumps(
        {"total": len(trimmed), "fields": list(TRIMMED_PAPER_FIELDS), "papers": trimmed},
        ensure_ascii=False,
        separators=(",", ":"),
    )


@mcp.tool()
async def get_paper(
    paper_id: Annotated[
        str,
        Field(description="论文唯一标识，形如 sha256_<64位十六进制>（可由 search_papers 或 list_papers 获得）"),
    ],
) -> dict[str, Any]:
    """按 paper_id 获取单篇论文的完整元数据与摘要（abstract）。

    返回标题、作者、年份、期刊、DOI、摘要、标签、文件信息等。若只需浏览正文，
    请分别使用 get_paper_markdown 或 get_paper_html。
    """
    paper_id = (paper_id or "").strip()
    if not paper_id:
        raise ToolError("paper_id 不能为空")
    return await _api_request("GET", "/api/paper", {"paper_id": paper_id})


@mcp.tool()
async def get_paper_markdown(
    paper_id: Annotated[
        str,
        Field(description="论文唯一标识，形如 sha256_<64位十六进制>"),
    ],
) -> str:
    """按 paper_id 获取单篇论文的 Markdown 正文。

    返回该论文转换后的 Markdown 全文纯文本，适合阅读或引用正文内容。
    """
    paper_id = (paper_id or "").strip()
    if not paper_id:
        raise ToolError("paper_id 不能为空")
    path = f"/api/papers/{quote(paper_id, safe='')}/markdown"
    return await _api_request("GET", path, raw_text=True)


@mcp.tool()
async def get_paper_html(
    paper_id: Annotated[
        str,
        Field(description="论文唯一标识，形如 sha256_<64位十六进制>"),
    ],
) -> str:
    """按 paper_id 获取单篇论文的 HTML 全文。

    返回 pdf2htmlEX 生成的 XHTML 全文，保留版面结构但体积较大（可达数百 KB）。
    仅在需要完整排版/图表结构时调用；纯文本阅读优先用 get_paper_markdown。
    """
    paper_id = (paper_id or "").strip()
    if not paper_id:
        raise ToolError("paper_id 不能为空")
    path = f"/api/papers/{quote(paper_id, safe='')}/html"
    return await _api_request("GET", path, raw_text=True)


@mcp.tool()
async def get_rankings(
    window: Annotated[
        str,
        Field(description="统计时间窗口：all=全部时间（默认），7=近 7 天，30=近 30 天"),
    ] = "all",
) -> dict[str, Any]:
    """获取论文热度排行（按浏览次数统计）。

    返回按浏览次数从高到低排列的 paper_id 与 count 列表；可再用 get_paper 查询
    对应论文详情。window 支持 all / 7 / 30。
    """
    window = (window or "all").strip() or "all"
    rows = await _api_request("GET", "/api/rankings", {"window": window})
    return {"window": window, "rankings": rows}


class GatewayMiddleware:
    """Bearer-token gate for the MCP endpoint + unauthenticated /health probe."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if scope.get("method") == "GET" and path == "/health":
            response = JSONResponse({"status": "ok", "service": SERVICE_NAME})
            await response(scope, receive, send)
            return

        headers = Headers(scope=scope)
        auth_header = headers.get("authorization", "")
        scheme, _, credential = auth_header.partition(" ")
        credential = credential.strip()
        if scheme.lower() != "bearer" or not credential:
            response = JSONResponse(
                {"error": "unauthorized", "detail": "缺少 Authorization: Bearer <token>"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return
        if not hmac.compare_digest(credential, MCP_TOKEN):
            response = JSONResponse(
                {"error": "forbidden", "detail": "无效的 Bearer 令牌"},
                status_code=403,
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def build_app():
    app = mcp.streamable_http_app()
    app.add_middleware(GatewayMiddleware)
    return app


def main() -> None:
    uvicorn.run(build_app(), host=MCP_HOST, port=MCP_PORT, log_level=LOG_LEVEL)


if __name__ == "__main__":
    main()
