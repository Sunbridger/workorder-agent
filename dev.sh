#!/usr/bin/env bash

set -Eeuo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$ROOT_DIR/backend"
FRONTEND_DIR="$ROOT_DIR/frontend"
BACKEND_PORT="${BACKEND_PORT:-8002}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"
REDIS_PORT="${REDIS_PORT:-6381}"
MYSQL_PORT="${MYSQL_PORT:-3308}"

export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:${REDIS_PORT}/0}"
export CELERY_BROKER_URL="${CELERY_BROKER_URL:-$REDIS_URL}"
export MYSQL_HOST="${MYSQL_HOST:-127.0.0.1}"
export MYSQL_PORT
export MYSQL_DATABASE="${MYSQL_DATABASE:-workorder}"
export MYSQL_USER="${MYSQL_USER:-workorder}"
export MYSQL_PASSWORD="${MYSQL_PASSWORD:-workorder}"

BACKEND_PID=""
FRONTEND_PID=""
WORKER_PID=""

cleanup() {
  trap - INT TERM EXIT

  if [[ -n "$BACKEND_PID" ]] && kill -0 "$BACKEND_PID" 2>/dev/null; then
    kill "$BACKEND_PID" 2>/dev/null || true
  fi
  if [[ -n "$FRONTEND_PID" ]] && kill -0 "$FRONTEND_PID" 2>/dev/null; then
    kill "$FRONTEND_PID" 2>/dev/null || true
  fi
  if [[ -n "$WORKER_PID" ]] && kill -0 "$WORKER_PID" 2>/dev/null; then
    kill "$WORKER_PID" 2>/dev/null || true
  fi

  wait "$BACKEND_PID" 2>/dev/null || true
  wait "$FRONTEND_PID" 2>/dev/null || true
  wait "$WORKER_PID" 2>/dev/null || true
}

trap cleanup INT TERM EXIT

port_is_busy() {
  local port="$1"
  command -v lsof >/dev/null 2>&1 &&
    lsof -nP -iTCP:"$port" -sTCP:LISTEN -t >/dev/null 2>&1
}

wait_for_port() {
  local port="$1"
  local name="$2"
  local attempts="${3:-60}"
  for _ in $(seq 1 "$attempts"); do
    if port_is_busy "$port"; then
      return 0
    fi
    sleep 1
  done
  echo "$name 端口 $port 未就绪，请检查 Docker 容器。"
  exit 1
}

if port_is_busy "$BACKEND_PORT"; then
  echo "后端端口 $BACKEND_PORT 已被占用，请先关闭占用进程。"
  exit 1
fi

if port_is_busy "$FRONTEND_PORT"; then
  echo "前端端口 $FRONTEND_PORT 已被占用，请先关闭占用进程。"
  exit 1
fi

if ! port_is_busy "$MYSQL_PORT" || ! port_is_busy "$REDIS_PORT"; then
  if command -v docker >/dev/null 2>&1; then
    echo "启动 MySQL 与 Redis（Docker）..."
    docker compose -f "$ROOT_DIR/docker-compose.yml" up -d --wait mysql redis
  else
    echo "MySQL/Redis 未运行，且未找到 docker 命令。"
    echo "请先启动 MySQL 与 Redis，或安装 Docker。"
    exit 1
  fi
fi

wait_for_port "$MYSQL_PORT" "MySQL"
wait_for_port "$REDIS_PORT" "Redis"

echo "同步后端依赖..."
(
  cd "$BACKEND_DIR"
  uv sync
)

if [[ ! -d "$FRONTEND_DIR/node_modules" ]]; then
  echo "安装前端依赖..."
  (
    cd "$FRONTEND_DIR"
    npm install
  )
fi

echo "启动 Celery Worker..."
(
  cd "$BACKEND_DIR"
  exec uv run celery -A app.celery_app worker --pool=solo --concurrency=1 --loglevel=info
) &
WORKER_PID=$!

echo "启动后端：http://127.0.0.1:$BACKEND_PORT"
(
  cd "$BACKEND_DIR"
  exec uv run uvicorn app.main:app --host 127.0.0.1 --port "$BACKEND_PORT" --reload
) &
BACKEND_PID=$!

echo "启动前端：http://127.0.0.1:$FRONTEND_PORT"
(
  cd "$FRONTEND_DIR"
  exec npm run dev -- --host 127.0.0.1 --port "$FRONTEND_PORT"
) &
FRONTEND_PID=$!

echo "服务已启动，按 Ctrl+C 同时关闭前后端。"

EXIT_CODE=0
while true; do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
    wait "$BACKEND_PID" || EXIT_CODE=$?
    echo "后端已退出。"
    break
  fi

  if ! kill -0 "$FRONTEND_PID" 2>/dev/null; then
    wait "$FRONTEND_PID" || EXIT_CODE=$?
    echo "前端已退出。"
    break
  fi

  if ! kill -0 "$WORKER_PID" 2>/dev/null; then
    wait "$WORKER_PID" || EXIT_CODE=$?
    echo "Celery Worker 已退出。"
    break
  fi

  sleep 1
done

exit "$EXIT_CODE"

