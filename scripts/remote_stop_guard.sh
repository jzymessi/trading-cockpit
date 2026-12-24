#!/usr/bin/env bash
# 远端 Mac 24 小时盘外移动止损守护脚本（无需 TWS、无需浏览器、内置防休眠）
# 用法:
#   ./scripts/remote_stop_guard.sh start
#   ./scripts/remote_stop_guard.sh status
#   ./scripts/remote_stop_guard.sh logs
#   ./scripts/remote_stop_guard.sh stop

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
RUN_DIR="$ROOT_DIR/.run"
PID_FILE="$RUN_DIR/remote_stop_guard.pid"
LOG_FILE="$RUN_DIR/remote_stop_guard.log"

mkdir -p "$RUN_DIR"

PYTHON_BIN="$BACKEND_DIR/.venv/bin/python"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3 || true)"
fi

if [[ -z "${PYTHON_BIN:-}" ]]; then
  echo "❌ 未找到 Python 3，请先创建 backend/.venv 或安装 Python 3.11+"
  exit 1
fi

is_running() {
  if [[ -f "$PID_FILE" ]]; then
    local pid
    pid="$(cat "$PID_FILE" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  return 1
}

cmd="${1:-status}"

case "$cmd" in
  start)
    if is_running; then
      echo "✅ 远端 24h 止损监护已在运行 (PID $(cat "$PID_FILE"))"
      exit 0
    fi
    if [[ ! -f "$BACKEND_DIR/.env" ]]; then
      echo "⚠️  未检测到 $BACKEND_DIR/.env，请先参考 REMOTE_GUARD_SETUP.md 配置长桥只读密钥、Bark 和 Gist 信息"
      exit 1
    fi
    echo "🚀 启动 24h 远端移动止损监护（防休眠模式）..."
    cd "$BACKEND_DIR"
    if command -v caffeinate >/dev/null 2>&1; then
      nohup caffeinate -s "$PYTHON_BIN" -m cockpit.services.stop_monitor >>"$LOG_FILE" 2>&1 &
    else
      nohup "$PYTHON_BIN" -m cockpit.services.stop_monitor >>"$LOG_FILE" 2>&1 &
    fi
    echo $! >"$PID_FILE"
    sleep 1
    if is_running; then
      echo "✅ 启动成功 (PID $(cat "$PID_FILE"))，日志: $LOG_FILE"
    else
      echo "❌ 启动失败，请查看日志:"
      tail -n 30 "$LOG_FILE" || true
      exit 1
    fi
    ;;
  stop)
    if is_running; then
      pid="$(cat "$PID_FILE")"
      kill "$pid" 2>/dev/null || true
      # 同步清理子进程
      pkill -P "$pid" 2>/dev/null || true
      rm -f "$PID_FILE"
      echo "🛑 已停止远端 24h 止损监护"
    else
      rm -f "$PID_FILE"
      echo "ℹ️  当前未运行"
    fi
    ;;
  restart)
    "$0" stop
    "$0" start
    ;;
  status)
    if is_running; then
      echo "✅ 运行中 (PID $(cat "$PID_FILE"))"
      tail -n 10 "$LOG_FILE" 2>/dev/null || true
    else
      echo "⚪ 未运行"
    fi
    ;;
  logs)
    tail -n 50 -f "$LOG_FILE"
    ;;
  *)
    echo "用法: $0 {start|stop|restart|status|logs}"
    exit 1
    ;;
esac
