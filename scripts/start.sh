#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

if [ ! -d ".venv" ]; then
  echo "[初始化] 未找到 .venv，正在创建 Python 虚拟环境并安装依赖..."
  python3 -m venv .venv
  ./.venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple \
    fastapi "uvicorn[standard]" pydantic pydantic-settings sqlalchemy aiosqlite \
    numpy scipy scikit-learn lightgbm joblib opencv-python-headless pillow httpx \
    websockets python-multipart pypinyin pytest pytest-asyncio
fi

if [ ! -f "frontend/dist/index.html" ]; then
  echo "[构建] 正在构建前端界面..."
  (cd frontend && npm install && npm run build)
fi

URL="http://127.0.0.1:8765"
echo "=========================================="
echo "  银耳斗技小助手 (yiner-duel-assistant) 启动中..."
echo "  访问地址: $URL"
echo "  (仅监听本机 127.0.0.1，按 Ctrl+C 停止)"
echo "=========================================="

(sleep 1.5 && open "$URL" >/dev/null 2>&1 || true) &
exec ./.venv/bin/python -m backend.main
