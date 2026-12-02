#!/usr/bin/env bash
# Fork: run the backend and the static web UI as a local service on macOS.
# Usage and data layout: docs/fork/running.md.
#
#   tools/fork/service.sh build-ui   # nuxt generate -> frontend/.output/public
#   tools/fork/service.sh start      # background process, waits for /api/health
#   tools/fork/service.sh stop       # stops the backend that owns the port
#   tools/fork/service.sh restart
#   tools/fork/service.sh status
#   tools/fork/service.sh logs [-f]
#   tools/fork/service.sh run        # foreground (used by the LaunchAgent)
#
# Environment (all optional):
#   WDA_FORK_DATA_DIR  data directory (default ~/Library/Application Support/wechat-data-analysis-fork)
#   WDA_FORK_PORT      port (default 10400; 10392 belongs to the installed upstream app)
#   WDA_FORK_UI_DIR    generated UI directory (default frontend/.output/public)
#   WDA_FORK_PYTHON    Python interpreter (default .venv/bin/python of this checkout)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
DATA_DIR="${WDA_FORK_DATA_DIR:-$HOME/Library/Application Support/wechat-data-analysis-fork}"
PORT="${WDA_FORK_PORT:-10400}"
HOST="127.0.0.1"
UI_DIR="${WDA_FORK_UI_DIR:-$REPO_ROOT/frontend/.output/public}"
PYTHON="${WDA_FORK_PYTHON:-$REPO_ROOT/.venv/bin/python}"
LOG_DIR="$DATA_DIR/logs"
LOG_FILE="$LOG_DIR/service.log"
LAUNCH_AGENT_LABEL="ai.ax.wechatdataanalysis.fork"
HEALTH_URL="http://$HOST:$PORT/api/health"
START_TIMEOUT_SECONDS="${WDA_FORK_START_TIMEOUT:-60}"

die() { echo "service.sh: $*" >&2; exit 1; }

check_port() {
  [[ "$PORT" =~ ^[0-9]+$ ]] && (( PORT >= 1 && PORT <= 65535 )) || die "invalid port: $PORT"
  [[ "$PORT" != "10392" ]] || die "port 10392 belongs to the installed upstream app; pick another WDA_FORK_PORT"
}

listener_pid() {
  lsof -nP -t -iTCP:"$PORT" -sTCP:LISTEN 2>/dev/null | head -n 1 || true
}

# A listener counts as ours only if it runs main.py from this checkout.
is_our_backend() {
  local pid="$1" cmd cwd
  cmd="$(ps -o command= -p "$pid" 2>/dev/null || true)"
  cwd="$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -n 1)"
  [[ "$cmd" == *"$REPO_ROOT/main.py"* || ( "$cmd" == *"main.py"* && "$cwd" == "$REPO_ROOT" ) ]]
}

healthy() {
  curl -fsS --max-time 2 "$HEALTH_URL" 2>/dev/null | grep -q '"status":"healthy"'
}

agent_loaded() {
  launchctl print "gui/$(id -u)/$LAUNCH_AGENT_LABEL" >/dev/null 2>&1
}

SYNC_HINT="uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra semantic-search-gpu"

# Semantic search runs its more accurate model on the Apple GPU only when the
# semantic-search-gpu extra is installed; otherwise it falls back to the CPU model
# (docs/fork/semantic-search.md). Checked without importing torch.
semantic_runtime() {
  [[ "${WECHAT_TOOL_SEMANTIC_MODEL:-auto}" != "cpu" ]] || { echo "CPU model (WECHAT_TOOL_SEMANTIC_MODEL=cpu)"; return; }
  [[ "$(uname -s)/$(uname -m)" == "Darwin/arm64" ]] || { echo "CPU model (not Apple Silicon)"; return; }
  if "$PYTHON" -c 'import importlib.util as u, sys; sys.exit(0 if u.find_spec("torch") and u.find_spec("transformers") else 1)' 2>/dev/null; then
    echo "GPU model (semantic-search-gpu installed)"
  else
    echo "CPU model; GPU runtime missing (run: $SYNC_HINT)"
  fi
}

backend_env() {
  export WECHAT_TOOL_STANDALONE=1
  export WECHAT_TOOL_DATA_DIR="$DATA_DIR"
  export WECHAT_TOOL_HOST="$HOST"
  export WECHAT_TOOL_PORT="$PORT"
  export PYTHONIOENCODING=utf-8
  if [[ -f "$UI_DIR/index.html" ]]; then
    export WECHAT_TOOL_UI_DIR="$UI_DIR"
  else
    echo "service.sh: no generated UI at $UI_DIR (run: tools/fork/service.sh build-ui); serving the API only" >&2
  fi
}

cmd_build_ui() {
  [[ -d "$REPO_ROOT/frontend/node_modules" ]] || (cd "$REPO_ROOT/frontend" && npm ci --no-audit --no-fund)
  # Relative /api base: the backend serves both the UI and the API on one port.
  (cd "$REPO_ROOT/frontend" && env -u NUXT_PUBLIC_API_BASE npm run generate)
  [[ -f "$REPO_ROOT/frontend/.output/public/index.html" ]] || die "nuxt generate produced no index.html"
  echo "UI built: $REPO_ROOT/frontend/.output/public"
}

cmd_run() {
  check_port
  [[ -x "$PYTHON" ]] || die "Python not found at $PYTHON (run: $SYNC_HINT)"
  mkdir -p "$DATA_DIR"
  backend_env
  cd "$REPO_ROOT"
  exec "$PYTHON" "$REPO_ROOT/main.py"
}

cmd_start() {
  check_port
  local pid
  pid="$(listener_pid)"
  if [[ -n "$pid" ]]; then
    if is_our_backend "$pid"; then
      echo "already running: pid $pid, http://$HOST:$PORT/"
      return 0
    fi
    die "port $PORT is used by another program (pid $pid: $(ps -o command= -p "$pid" | cut -c1-120))"
  fi
  if agent_loaded; then
    launchctl kickstart "gui/$(id -u)/$LAUNCH_AGENT_LABEL"
    echo "kickstarted LaunchAgent $LAUNCH_AGENT_LABEL"
  else
    [[ -x "$PYTHON" ]] || die "Python not found at $PYTHON (run: $SYNC_HINT)"
    mkdir -p "$LOG_DIR"
    nohup "$0" run >>"$LOG_FILE" 2>&1 </dev/null &
  fi
  local waited=0
  until healthy; do
    sleep 1
    waited=$((waited + 1))
    if (( waited >= START_TIMEOUT_SECONDS )); then
      tail -n 40 "$LOG_FILE" >&2 2>/dev/null || true
      die "backend did not become healthy within ${START_TIMEOUT_SECONDS}s (log: $LOG_FILE)"
    fi
  done
  echo "running: pid $(listener_pid), http://$HOST:$PORT/ (data: $DATA_DIR)"
  echo "semantic search: $(semantic_runtime)"
}

cmd_stop() {
  check_port
  local pid
  pid="$(listener_pid)"
  if [[ -z "$pid" ]]; then
    echo "not running (nothing listens on port $PORT)"
    return 0
  fi
  is_our_backend "$pid" || die "port $PORT is used by another program (pid $pid); not stopping it"
  kill -TERM "$pid"
  local waited=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    waited=$((waited + 1))
    if (( waited >= 15 )); then
      echo "pid $pid did not exit after SIGTERM; sending SIGKILL" >&2
      kill -KILL "$pid" 2>/dev/null || true
      break
    fi
  done
  echo "stopped: pid $pid"
  if agent_loaded; then
    echo "note: LaunchAgent $LAUNCH_AGENT_LABEL is still loaded and starts it again at next login (tools/fork/launchagent.sh uninstall to remove it)"
  fi
}

cmd_status() {
  check_port
  local pid
  pid="$(listener_pid)"
  echo "repo:      $REPO_ROOT"
  echo "data dir:  $DATA_DIR"
  echo "port:      $PORT"
  echo "ui dir:    $UI_DIR $([[ -f "$UI_DIR/index.html" ]] && echo '(built)' || echo '(missing; run build-ui)')"
  echo "log:       $LOG_FILE"
  echo "agent:     $LAUNCH_AGENT_LABEL $(agent_loaded && echo loaded || echo 'not loaded')"
  echo "semantic:  $(semantic_runtime)"
  if [[ -z "$pid" ]]; then
    echo "state:     stopped"
    return 3
  fi
  if ! is_our_backend "$pid"; then
    echo "state:     port used by another program (pid $pid)"
    return 4
  fi
  if healthy; then
    echo "state:     running, healthy (pid $pid) http://$HOST:$PORT/"
  else
    echo "state:     running, health check failing (pid $pid)"
    return 1
  fi
}

cmd_logs() {
  [[ -f "$LOG_FILE" ]] || die "no log yet: $LOG_FILE"
  if [[ "${1:-}" == "-f" ]]; then tail -n 100 -f "$LOG_FILE"; else tail -n 100 "$LOG_FILE"; fi
}

case "${1:-}" in
  build-ui) cmd_build_ui ;;
  start) cmd_start ;;
  stop) cmd_stop ;;
  restart) cmd_stop; cmd_start ;;
  status) cmd_status ;;
  logs) shift; cmd_logs "$@" ;;
  run) cmd_run ;;
  *) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
