# 在远端后端机器 (10.8.8.28) 上启用 chat-export

chat-export（`/api/export-chat` + `/chat-exports/`）原来跑在前端机本机后端上，
现迁移到远端后端 10.8.8.28:9000。需要在远端机器上补齐以下依赖。

> 需要 sudo 权限。SSH 从前端机无法连通 22 端口，请在 10.8.8.28 本机执行。

## 依赖清单

| 依赖 | 用途 | 远端现状 |
|------|------|----------|
| Google Chrome (`/usr/bin/google-chrome`) | mermaid 渲染 + PDF 打印 | ❌ 缺失（报 500） |
| Node.js + npx | mermaid-cli（`npx @mermaid-js/mermaid-cli`） | 待确认 |
| npm 镜像 (npmmirror) | mermaid-cli 国内下载加速 | 待配置 |
| 中文字体 (wqy / noto-cjk) | PDF/HTML 中文渲染 | 待确认 |
| Python 包（uv sync） | `markdown_pdf`、`Pillow` 等 | 随 git pull 后 `uv sync` |
| pdf2htmlEX | PDF→HTML（chat-export 最后一步） | ✅ 已有（351 篇论文 HTML 证明可用） |
| LLM `http://223.108.218.44:54001` | mermaid 预清洗 | 公网地址，应可达 |

注意：`puppeteer-config.json` 与 `_find_chrome_executable()` 都假定 Chrome 在
`/usr/bin/google-chrome`，装 Chromium 的话请建软链接：
`sudo ln -sf /usr/bin/chromium /usr/bin/google-chrome`

## 一键安装脚本（在 10.8.8.28 上执行）

```bash
#!/bin/bash
set -e
cd /home/huapad/paper-lib        # 按实际路径调整

# 0. 拉最新代码
git pull

# 1. Google Chrome（装到 /usr/bin/google-chrome）
if [ ! -f /usr/bin/google-chrome ]; then
  wget -q https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb -O /tmp/chrome.deb
  sudo apt-get update
  sudo apt-get install -y /tmp/chrome.deb
fi

# 2. Node.js + npm 国内镜像（mermaid-cli 需要）
if ! command -v node >/dev/null 2>&1; then
  curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
  sudo apt-get install -y nodejs
fi
npm config set registry https://registry.npmmirror.com

# 3. 中文字体
sudo apt-get install -y fonts-wqy-zenhei fonts-wqy-microhei fonts-noto-cjk

# 4. Python 依赖
export UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
uv sync

# 5. 重启后端
pm2 restart paper-lib-backend
```

## 验证（在任意机器执行）

```bash
# 应返回 {"ok": true, "url": "/chat-exports/<id>.html", ...} 而不是 500
curl -s -X POST -H 'Content-Type: application/json' \
  -d '{"markdown": "# 测试\n\n你好世界", "title": "迁移测试"}' \
  http://10.8.8.28:9000/api/export-chat

# 检查返回的 url 可访问
curl -s -o /dev/null -w '%{http_code}\n' http://10.8.8.28:9000/chat-exports/<id>.html
```

## 前端机 nginx 切换（已完成）

前端机 `/etc/nginx/sites-enabled/paper-lib.huamedicine.com` 中
`/api/export-chat` 与 `/chat-exports/` 已改指 `paper_lib_backend_remote`
（10.8.8.28:9000），`paper_lib_backend_local` upstream 已删除。

## 历史导出文件

本机 `chat_exports/` 目录下的旧导出文件不会自动迁移，域名下旧链接会 404。
如需保留，把目录 rsync 到远端：

```bash
rsync -av /home/huapad/paper-lib/chat_exports/ \
  huapad@10.8.8.28:/home/huapad/paper-lib/chat_exports/
```
