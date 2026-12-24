#!/usr/bin/env bash
set -uo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
"$ROOT_DIR/scripts/cockpit.sh" start
open "http://127.0.0.1:8788" >/dev/null 2>&1 || true

echo
echo "提示：关闭此窗口不会停止服务；如需停止请运行："
echo "  $ROOT_DIR/scripts/cockpit.sh stop"
read -r -p "按回车键关闭窗口..." _
