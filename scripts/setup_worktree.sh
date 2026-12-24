#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
GIT_COMMON_DIR="$(git -C "$ROOT_DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null || true)"

if [[ -z "$GIT_COMMON_DIR" ]]; then
  echo "[SKIP] 当前目录不是 Git 仓库，无需初始化 Worktree 依赖。"
  exit 0
fi

MAIN_ROOT="$(cd "$GIT_COMMON_DIR/.." && pwd)"
if [[ "$MAIN_ROOT" == "$ROOT_DIR" ]]; then
  echo "[OK] 当前位于主仓库 ($MAIN_ROOT)，无需软链依赖。"
  exit 0
fi

link_if_missing() {
  local rel_path="$1"
  local src="$MAIN_ROOT/$rel_path"
  local dst="$ROOT_DIR/$rel_path"

  if [[ -e "$dst" || -L "$dst" ]]; then
    echo "[KEEP] $rel_path 已存在，跳过。"
    return 0
  fi

  if [[ ! -e "$src" ]]; then
    echo "[WARN] 主仓库不存在 $src，跳过。"
    return 0
  fi

  mkdir -p "$(dirname "$dst")"
  ln -s "$src" "$dst"
  echo "[LINK] $rel_path -> $src"
}

echo "初始化 Worktree 依赖（主仓库: $MAIN_ROOT）..."
link_if_missing "backend/.venv"
link_if_missing "backend/vendor"
link_if_missing "frontend/node_modules"

echo "[NOTE] 为保证安全与并发隔离，已刻意跳过 backend/.env 与 data/（请使用离线模式测试）。"
