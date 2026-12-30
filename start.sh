#!/usr/bin/env bash
set -e

cd "$(dirname "$0")"
export PORT="${PORT:-8090}"
export OPENLIST_URL="${OPENLIST_URL:-http://127.0.0.1:5244}"

if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
fi

echo "启动 CineHub 影库播放器: http://$(hostname -I 2>/dev/null | awk '{print $1}' || echo '<你的设备IP>'):${PORT}"
echo "对接 OpenList 地址: ${OPENLIST_URL}"
exec python3 server.py
