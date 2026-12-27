# Paper Library MCP Server（论文库 MCP，只读）

把论文库**生产环境后端 API**（FastAPI · `http://127.0.0.1:9000`）封装成 MCP（Model Context Protocol）服务，
以 **Streamable HTTP** 长驻进程方式运行，由 **PM2** 托管（PM2 app 名：`paper-lib-mcp`）。

- 语言/运行时：Python 3.12 + `uv`（依赖由 `uv.lock` 锁定，启动时不联网安装依赖）
- 工具数量：**6 个，全部只读**；不暴露任何写/删/管理类后端接口
- 上游白名单：代码内固定映射到 6 个后端端点，不接受任意 URL / path 参数转发

---

## 1. 端点

| 项 | 值 |
| --- | --- |
| MCP 端点 URL | `http://10.8.8.28:9100/mcp` |
| 传输协议 | MCP Streamable HTTP（`POST /mcp`，JSON 响应） |
| 监听地址 | `0.0.0.0:9100` |
| 健康检查 | `GET http://10.8.8.28:9100/health`（免鉴权，返回 `{"status":"ok","service":"paper-lib-mcp"}`） |
| 鉴权 | `Authorization: Bearer <MCP_TOKEN>`；缺失 → `401`，错误 → `403` |
| 上游后端 | `http://127.0.0.1:9000`（仅允许回环地址，由 `PAPER_LIB_API_BASE` 指定） |
| 线上目录 | `/home/huapad/paper-lib/mcp/` |
| 线上 venv | `/home/huapad/paper-lib/mcp/.venv/bin/python` |
| 日志 | `~/.pm2/logs/paper-lib-mcp-out.log` / `~/.pm2/logs/paper-lib-mcp-error.log` |

> 本服务只在生产内网 `10.8.8.28` 上监听，**未**通过 `paper-lib.huamedicine.com` 的 nginx 对外暴露。

### 客户端接入示例

```json
{
  "mcpServers": {
    "paper-lib": {
      "url": "http://10.8.8.28:9100/mcp",
      "headers": {
        "Authorization": "Bearer <MCP_TOKEN>"
      }
    }
  }
}
```

> 令牌值不在 git 中。请向运维管理员获取，或在 `10.8.8.28` 上查看
> `/home/huapad/paper-lib/ecosystem.config.cjs` 中 `paper-lib-mcp` 的 `env.MCP_TOKEN`（文件权限 600）。

---

## 2. 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `MCP_HOST` | `0.0.0.0` | 监听地址 |
| `MCP_PORT` | `9100` | 监听端口 |
| `MCP_TOKEN` | （必填，无默认） | MCP 端点 Bearer 令牌；未设置时进程拒绝启动 |
| `PAPER_LIB_API_BASE` | `http://127.0.0.1:9000` | 上游后端地址；**只接受 http + 回环主机**，否则拒绝启动 |
| `MCP_LOG_LEVEL` | `info` | uvicorn 日志级别 |

`.env.example` 仅含占位值，**不要**把真实令牌提交进 git。

### 令牌生成与轮换

生成（任意 32+ 字节随机串）：

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

轮换步骤（只影响 MCP 进程，不触碰后端/前端）。**顺序不可调换**：

```bash
# 1. 备份线上 pm2 配置
cp -a /home/huapad/paper-lib/ecosystem.config.cjs \
      /home/huapad/paper-lib/ecosystem.config.cjs.bak-$(date +%F-%H%M%S)
# 2. 编辑 /home/huapad/paper-lib/ecosystem.config.cjs 中 paper-lib-mcp 的 env.MCP_TOKEN（仅改这一个值）
# 3. 删除并按新配置重启该 app（只动 MCP，不要 restart all / reload all）
export PATH=$HOME/.nvm/versions/node/v24.16.0/bin:$PATH
export MCP_TOKEN="<新令牌>"          # 明文不入库、不入文档
pm2 delete paper-lib-mcp
pm2 start /home/huapad/paper-lib/ecosystem.config.cjs --only paper-lib-mcp
# 4. 固化进程列表（必做；否则 PM2 daemon 重启后仍按旧配置拉起）
pm2 save
# 5. 用新令牌验证：无令牌 401，旧令牌 403，新令牌 200（三者齐备才算成功）
```

> ⚠️ **不要用 `pm2 restart paper-lib-mcp --update-env`**：它复用 PM2 daemon 内存里的旧 env，**不会重读 ecosystem 文件中的 env** —— 执行后进程仍持有旧 `MCP_TOKEN`，轮换静默不生效、旧令牌继续可用、且无任何报错（TEAM-560 实测证伪）。必须用上面的 `pm2 delete` + `pm2 start … --only` + `pm2 save`。
>
> ⚠️ 轮换后还需同步更新引用本端点的 FastGPT 工具集 Authorization，否则 FastGPT 侧调用会 403。

---

## 3. 工具清单（6 个，只读）

所有工具的 `inputSchema` 在 `tools/list` 中都会给出完整字段定义（类型、必填、默认值、约束、描述）。

### 3.1 `search_papers` — 论文检索（主入口）

上游：`GET /api/search`

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `q` | string | 否 | `""` | 模糊检索词：匹配标题/作者/期刊/标签/DOI/摘要 |
| `year_from` | integer | 否 | — | 起始出版年份（含） |
| `year_to` | integer | 否 | — | 结束出版年份（含） |
| `source` | string | 否 | — | 来源集合（精确匹配，如 `Hua Publication`） |
| `venue` | string | 否 | — | 期刊/会议（精确匹配，如 `Nature Medicine`） |
| `sort` | string enum：`year` / `title` / `relevance` | 否 | — | 排序方式；不传由后端决定（有 `q` 时默认 relevance） |
| `page` | integer (≥1) | 否 | `1` | 页码（从 1 开始） |
| `page_size` | integer (1–100) | 否 | `20` | 每页条数，最大 100 |

调用示例（MCP `tools/call`）：

```json
{"name": "search_papers", "arguments": {"q": "drug", "year_from": 2020, "page_size": 2}}
```

返回示例（结构同后端 `/api/search`）：

```json
{
  "results": [
    {
      "paper_id": "sha256_e6adca5e14a5a1035f804e98f66d4a487b636c0c80229de66ee4931047281b40",
      "title": "A new class of drug in the diabetes toolbox",
      "authors": ["Klara R. Klein", "John B. Buse"],
      "year": 2022,
      "venue": "Nature Medicine",
      "doi": "10.1038/s41591-022-01795-2`",
      "abstract": "For nearly three decades, ...",
      "tags": ["Hua Publication", "original"]
    }
  ],
  "total": 278,
  "page": 1,
  "page_size": 2,
  "total_pages": 139
}
```

### 3.2 `list_papers` — 论文精简清单

上游：`GET /api/papers`

- 参数：无（`inputSchema.properties = {}`）
- 只返回精简字段：`paper_id`、`title`、`authors`、`year`、`venue`、`doi`（**不含** `abstract`、`full_text`、文件路径等大字段，避免把 355 篇全量原文塞进模型上下文）
- 返回为紧凑 JSON 字符串：`{"total": 355, "fields": [...], "papers": [...]}`

调用示例：

```json
{"name": "list_papers", "arguments": {}}
```

### 3.3 `get_paper` — 单篇元数据 + 摘要

上游：`GET /api/paper?paper_id=...`

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `paper_id` | string | **是** | 论文 ID，形如 `sha256_<64位十六进制>` |

调用示例：

```json
{"name": "get_paper", "arguments": {"paper_id": "sha256_e6adca5e14a5a1035f804e98f66d4a487b636c0c80229de66ee4931047281b40"}}
```

返回示例（节选）：

```json
{
  "paper_id": "sha256_e6adca5e14a5a1035f804e98f66d4a487b636c0c80229de66ee4931047281b40",
  "title": "A new class of drug in the diabetes toolbox",
  "authors": ["Klara R. Klein", "John B. Buse"],
  "year": 2022,
  "venue": "Nature Medicine",
  "doi": "10.1038/s41591-022-01795-2`",
  "abstract": "For nearly three decades, ...",
  "tags": ["Hua Publication", "original"],
  "file_path": "01_curated/original/sha256_...pdf",
  "html_path": "01_curated/html/sha256_....html",
  "html_url": "/papers/sha256_....html",
  "markdown_path": "01_curated/markdown/sha256_....md",
  "markdown_url": "/api/papers/sha256_.../markdown"
}
```

### 3.4 `get_paper_markdown` — 单篇 Markdown 正文

上游：`GET /api/papers/{paper_id}/markdown`

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `paper_id` | string | **是** | 论文 ID；服务端会做 URL 编码后再拼路径 |

调用示例：

```json
{"name": "get_paper_markdown", "arguments": {"paper_id": "sha256_e6adca5e14a5a1035f804e98f66d4a487b636c0c80229de66ee4931047281b40"}}
```

返回：纯文本（Markdown 全文），如 `# Title ...` 约十几 KB。

### 3.5 `get_paper_html` — 单篇 HTML 全文

上游：`GET /api/papers/{paper_id}/html`

| 参数 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `paper_id` | string | **是** | 论文 ID；服务端会做 URL 编码后再拼路径 |

调用示例：

```json
{"name": "get_paper_html", "arguments": {"paper_id": "sha256_e6adca5e14a5a1035f804e98f66d4a487b636c0c80229de66ee4931047281b40"}}
```

返回：pdf2htmlEX 生成的 XHTML 全文纯文本。**体积大**（示例论文约 282 KB），仅在需要排版/图表结构时按需调用；
纯文本阅读请优先用 `get_paper_markdown`。

### 3.6 `get_rankings` — 热度排行

上游：`GET /api/rankings?window=...`

| 参数 | 类型 | 必填 | 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `window` | string | 否 | `all` | 统计窗口：`all`（全部）、`7`（近 7 天）、`30`（近 30 天） |

调用示例：

```json
{"name": "get_rankings", "arguments": {"window": "all"}}
```

返回示例：

```json
{
  "window": "all",
  "rankings": [
    {"paper_id": "sha256_d64ae76b8f764fc0be1eda84267d05326ddd7fa429b4955df82044328105f469", "count": 16},
    {"paper_id": "sha256_1d4f3a5bed4d3c28f44c6924791de269ea2052e58d0e87eab61402b2fa4db596", "count": 10}
  ]
}
```

---

## 4. 工具 ↔ 后端 API 映射表

| MCP 工具 | 方法 | 后端端点 | 处理 |
| --- | --- | --- | --- |
| `search_papers` | GET | `/api/search` | 参数透传（仅白名单字段） |
| `list_papers` | GET | `/api/papers` | 裁剪为 5 字段（+ `paper_id`）并紧凑序列化 |
| `get_paper` | GET | `/api/paper?paper_id=...` | 原样返回 |
| `get_paper_markdown` | GET | `/api/papers/{paper_id}/markdown` | `paper_id` URL 编码后拼路径，返回纯文本 |
| `get_paper_html` | GET | `/api/papers/{paper_id}/html` | `paper_id` URL 编码后拼路径，返回纯文本 |
| `get_rankings` | GET | `/api/rankings?window=...` | 包装为 `{window, rankings}` |

**不暴露**（v1 明确不做）：`/api/admin/*`（上传/删除/更新/爬取等）、`/api/faq*`、`agent-chat*`、
`POST /api/track-view`、`/api/search-semantic`、以及任何需要登录 JWT 的端点。

**错误处理**：上游返回 4xx/5xx 时，工具调用以 MCP error 形式返回，文本为
`论文库后端返回 HTTP <status>: <detail 原文>`（例如
`论文库后端返回 HTTP 404: Paper not found`），不吞错、不返回空串或伪造内容。
上游不可达时返回 `无法连接论文库后端 http://127.0.0.1:9000: ...`。

**安全**：
- 上游 URL 在代码内固定为 `PAPER_LIB_API_BASE` + 白名单路径，工具参数无法指定任意 URL/path（防 SSRF）
- `PAPER_LIB_API_BASE` 启动时校验：仅接受 `http://127.0.0.1|localhost|[::1]`
- MCP 端点强制 Bearer 令牌（`hmac.compare_digest` 常量时间比较）
- 后端 JWT / 管理员口令 / `access_token` 不写入本服务（6 个工具全部调用免鉴权后端端点）

---

## 5. 部署与依赖（`10.8.8.28`）

```bash
# 首次部署（已由运维执行；此处为复现步骤）
cd /home/huapad/paper-lib
# 同步 mcp/ 源码后，用 uv 按 lockfile 创建独立 venv（不影响后端 .venv）
cd /home/huapad/paper-lib/mcp
uv sync --frozen --python 3.12     # 生成 .venv/，依赖版本由 uv.lock 锁定
# 启动（仅启动新 app，不动 backend/frontend）
export PATH=$HOME/.nvm/versions/node/v24.16.0/bin:$PATH
pm2 start /home/huapad/paper-lib/ecosystem.config.cjs --only paper-lib-mcp
pm2 save
```

- 线上 PM2 app 条目位于 `/home/huapad/paper-lib/ecosystem.config.cjs`（`paper-lib-mcp`），
  `cwd=/home/huapad/paper-lib/mcp`，`script=server.py`，`interpreter=/home/huapad/paper-lib/mcp/.venv/bin/python`。
- 仓库内 `ecosystem.config.cjs` 同步保留同一条目，但 `env.MCP_TOKEN` 为占位符（**真实令牌只在线上机器的配置文件里**）。
- 启动时**不会**执行 `uv sync` / `pip install` / `npm install`，只运行现有 venv 中的 `server.py`。
- **`paper-lib-frontend` 不在这台机**：它跑在前端机 **`10.8.14.33`**（nginx `:443` → `:3000` 的 node 静态服务），与本机 `10.8.8.28` 的 PM2 无关。
  本机 `10.8.8.28` 的 PM2 只有 `paper-lib-backend` 与 `paper-lib-mcp` 两个 app，**本机不跑前端**。

---

## 6. PM2 常用运维命令

```bash
export PATH=$HOME/.nvm/versions/node/v24.16.0/bin:$PATH

pm2 ls                                    # 查看本机 app（paper-lib-backend / paper-lib-mcp；前端在 10.8.14.33）
pm2 describe paper-lib-mcp                # 查看 MCP app 详情（状态、重启次数、cwd、日志路径）
pm2 logs paper-lib-mcp --lines 50         # 查看 MCP 日志
pm2 logs paper-lib-mcp --lines 50 --err   # 只看错误日志
pm2 restart paper-lib-mcp                 # 只重启 MCP（不要 restart all）
pm2 stop paper-lib-mcp                    # 停止 MCP
pm2 start paper-lib-mcp                   # 启动已存在的 MCP app
pm2 save                                  # 保存进程列表到 ~/.pm2/dump.pm2（重启机器后自动拉起）
pm2 startup                               # 查看/配置开机自启（若尚无常驻 systemd 单元）
```

手动前台调试（不影响线上 PM2 进程，换个端口即可）：

```bash
cd /home/huapad/paper-lib/mcp
MCP_PORT=9101 MCP_TOKEN=<token> PAPER_LIB_API_BASE=http://127.0.0.1:9000 \
  ./.venv/bin/python server.py
curl -s http://127.0.0.1:9101/health
```

---

## 7. 回滚步骤

按顺序执行（只涉及 MCP，不影响 backend/frontend）：

```bash
export PATH=$HOME/.nvm/versions/node/v24.16.0/bin:$PATH
# 1. 停掉并删除 MCP app（保留日志；不要 stop all / delete all）
pm2 stop paper-lib-mcp
pm2 delete paper-lib-mcp
# 2. 还原 PM2 配置备份（备份文件在 10.8.8.28：/home/huapad/paper-lib/ecosystem.config.cjs.bak.<时间戳>）
cp -a /home/huapad/paper-lib/ecosystem.config.cjs.bak.<时间戳> /home/huapad/paper-lib/ecosystem.config.cjs
# 3. 重新保存进程列表
pm2 save
# 4. 确认 backend/frontend 仍在运行、端口 9100 已释放
pm2 ls
ss -ltnp | grep -E ':(9000|9100)\b'
# 5. 可选：删除运行目录（仅确认不再需要后）
# rm -rf /home/huapad/paper-lib/mcp
```

> 注意：步骤 1 用 `pm2 delete paper-lib-mcp` 而非 `pm2 delete all`，避免误删其余 app。

---

## 8. 已知限制与说明

- **仅只读**：v1 不提供写操作（无上传、无删除、无修改、无 FAQ、无 agent-chat）。
- **不包含 `get_paper_insights` / `get_paper_translation`**：后端这两个端点当前**上游 LLM 调用 502**
  （`LLM insight generation failed` / `LLM translation failed`，属既有故障），v1 不接入，待后端修复后再评估。
- **`list_papers` 返回精简字段**：只含 `paper_id/title/authors/year/venue/doi`，不含 abstract/正文/文件路径；
  返回体集中在 355 条书目上仍较大（约 100+ KB），需要筛选时请用 `search_papers` 分页。
- `search_papers` 返回项包含后端原始字段（含 `abstract`，不含 `full_text`），单条可能较长；
  建议用 `page_size` 控制返回量（最大 100）。
- `get_paper_html` 返回 pdf2htmlEX 全量 XHTML，单篇可达数百 KB，请按需调用。
- MCP 端点目前仅内网监听 `10.8.8.28:9100`，**未**对外暴露、未注册到 FastGPT；属后续阶段安排。
- 后端 `/api/track-view` 当前 500（`FOREIGN KEY constraint failed`）为既有故障，与 MCP 无关，v1 不修。
