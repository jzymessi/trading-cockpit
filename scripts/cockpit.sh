#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
RUN_DIR="$ROOT_DIR/.run"

PYTHON_BIN="$BACKEND_DIR/.venv/bin/python"
SERVER_PID="$RUN_DIR/server.pid"
SERVER_LOG="$RUN_DIR/backend.log"
PORT=8788
APP_URL="http://127.0.0.1:${PORT}"

mkdir -p "$RUN_DIR"

port_pid() {
  lsof -tiTCP:"$1" -sTCP:LISTEN 2>/dev/null | head -n 1 || true
}

start_all() {
  if [[ ! -f "$FRONTEND_DIR/dist/index.html" ]]; then
    echo "首次构建前端静态资源..."
    (cd "$FRONTEND_DIR" && npm run build >/dev/null)
  fi

  local existing
  existing="$(port_pid "$PORT")"
  if [[ -n "$existing" ]]; then
    echo "驾驶舱已在运行 (PID ${existing}) -> ${APP_URL}"
    return 0
  fi

  echo "启动交易驾驶舱 (${APP_URL})..."
  (cd "$BACKEND_DIR" && nohup "$PYTHON_BIN" -m cockpit.api.app >"$SERVER_LOG" 2>&1 </dev/null & echo $! >"$SERVER_PID")

  for _ in 1 2 3 4 5 6; do
    if curl -sf "${APP_URL}/api/health" >/dev/null 2>&1; then
      break
    fi
    sleep 0.5
  done
  status_all
}

stop_all() {
  if [[ -f "$SERVER_PID" ]]; then
    kill "$(cat "$SERVER_PID")" 2>/dev/null || true
    rm -f "$SERVER_PID"
  fi
  local p
  p="$(port_pid "$PORT")"
  if [[ -n "$p" ]]; then
    kill "$p" 2>/dev/null || true
  fi
  # 顺手清理可能残留的旧 5173 进程
  local fp
  fp="$(port_pid 5173)"
  if [[ -n "$fp" ]]; then
    kill "$fp" 2>/dev/null || true
  fi
  sleep 0.5
  echo "交易驾驶舱已停止。"
}

status_all() {
  local p
  p="$(port_pid "$PORT")"
  if [[ -n "$p" ]]; then
    echo "驾驶舱服务: 运行中 (PID ${p}) -> ${APP_URL}"
  else
    echo "驾驶舱服务: 未运行（日志见 ${SERVER_LOG}）"
  fi
}

case "${1:-status}" in
  start) start_all ;;
  stop) stop_all ;;
  restart) stop_all; start_all ;;
  status) status_all ;;
  *) echo "用法: $0 {start|stop|restart|status}" >&2; exit 1 ;;
esac
