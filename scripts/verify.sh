#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
PYTEST_BIN="$BACKEND_DIR/.venv/bin/pytest"

if [[ ! -x "$PYTEST_BIN" ]]; then
  echo "[FAIL] 未找到 $PYTEST_BIN。若当前在独立 Worktree 中，请先执行 ./scripts/setup_worktree.sh" >&2
  exit 1
fi

if [[ ! -d "$FRONTEND_DIR/node_modules" ]]; then
  echo "[FAIL] 未找到 $FRONTEND_DIR/node_modules。若当前在独立 Worktree 中，请先执行 ./scripts/setup_worktree.sh" >&2
  exit 1
fi

echo "==> [1/3] 后端单测与只读安全守卫 (pytest)"
(cd "$BACKEND_DIR" && "$PYTEST_BIN" -q)

echo "==> [2/3] 前端类型检查 (tsc --noEmit)"
(cd "$FRONTEND_DIR" && npm run typecheck)

echo "==> [3/3] 前端生产构建 (vite build)"
(cd "$FRONTEND_DIR" && npm run build)

echo "[PASS] 全部验证门禁已通过。"
