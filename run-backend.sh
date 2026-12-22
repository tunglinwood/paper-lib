#!/bin/bash
export PATH="/home/huapad/.local/bin:$PATH"
export HOME="/home/huapad"
export UV_INDEX_URL="https://pypi.tuna.tsinghua.edu.cn/simple"
export UV_PYTHON_INSTALL_MIRROR="https://mirror.tuna.tsinghua.edu.cn/github-release/astral-sh/python-build-standalone/"
cd /home/huapad/paper-lib
exec uv run uvicorn backend:app --host 0.0.0.0 --port 9000
