#!/usr/bin/env bash
# Batch regenerate HTMLs, insights, and translations for all papers.
# Designed to run inside tmux so it survives SSH disconnect.
#
# Usage:
#   tmux new -s batch-gen -d './scripts/batch_generate_all.sh'
#   tmux attach -t batch-gen
#
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p logs

LOG="logs/batch_generate_all.log"
exec > >(tee -a "$LOG") 2>&1

echo "================================"
echo "Batch generation started at $(date)"
echo "================================"

echo ""
echo "[1/4] Regenerating missing HTMLs..."
uv run python scripts/convert_papers_to_html.py

echo ""
echo "[2/4] Generating insights for all papers..."
uv run python scripts/batch_generate_insights.py --concurrency 3

echo ""
echo "[3/4] Generating Chinese translations..."
uv run python scripts/batch_generate_translations.py --lang zh --concurrency 3

echo ""
echo "[4/4] Generating English translations..."
uv run python scripts/batch_generate_translations.py --lang en --concurrency 3

echo ""
echo "================================"
echo "Batch generation finished at $(date)"
echo "================================"
