#!/usr/bin/env bash
# 线上/本地统一启动脚本：避免 FaaS 把 `sh -c "a b c"` 的引号吃掉导致命令被截断。
set -euo pipefail

cd "$(dirname "$0")"

PORT="${DEPLOY_RUN_PORT:-5000}"

if [[ ! -f web/dist/index.html ]]; then
  if ! command -v npm >/dev/null 2>&1; then
    echo "缺少前端构建产物。请安装 Node.js 22.12+，或部署预先构建的 web/dist 目录。" >&2
    exit 1
  fi
  npm --prefix web ci
  npm --prefix web run build
fi

# 通过 python -m 方式启动，不依赖 PATH 中是否存在 uvicorn 可执行文件。
# 本地可能同时安装多个 Python 版本，优先使用当前解释器；若它没有依赖，
# 再尝试项目约定的 Python 3.12。也可用 PYTHON_BIN 显式指定解释器。
PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! "${PYTHON_BIN}" -c 'import uvicorn' >/dev/null 2>&1; then
  if command -v python3.12 >/dev/null 2>&1 && python3.12 -c 'import uvicorn' >/dev/null 2>&1; then
    PYTHON_BIN="python3.12"
  fi
fi
exec "${PYTHON_BIN}" -m uvicorn main:app --host 0.0.0.0 --port "${PORT}"
