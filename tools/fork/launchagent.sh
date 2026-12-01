#!/usr/bin/env bash
# Fork: LaunchAgent that keeps tools/fork/service.sh running at login.
# See docs/fork/running.md.
#
#   tools/fork/launchagent.sh install [--no-load]  # write the plist, then bootstrap it
#   tools/fork/launchagent.sh uninstall            # bootout and remove the plist
#   tools/fork/launchagent.sh status
#   tools/fork/launchagent.sh render <out.plist>   # only write the filled plist
#
# Environment: WDA_FORK_DATA_DIR and WDA_FORK_PORT as for service.sh;
# WDA_FORK_LAUNCH_AGENTS_DIR (default ~/Library/LaunchAgents).

set -euo pipefail
# bash >= 5.2 would expand "&" in ${var//pattern/replacement}; keep it literal.
shopt -u patsub_replacement 2>/dev/null || true

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
LABEL="ai.ax.wechatdataanalysis.fork"
TEMPLATE="$REPO_ROOT/tools/fork/$LABEL.plist.template"
DATA_DIR="${WDA_FORK_DATA_DIR:-$HOME/Library/Application Support/wechat-data-analysis-fork}"
PORT="${WDA_FORK_PORT:-10400}"
AGENTS_DIR="${WDA_FORK_LAUNCH_AGENTS_DIR:-$HOME/Library/LaunchAgents}"
PLIST="$AGENTS_DIR/$LABEL.plist"
LOG_FILE="$DATA_DIR/logs/service.log"
DOMAIN="gui/$(id -u)"

die() { echo "launchagent.sh: $*" >&2; exit 1; }

xml_escape() {
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  printf '%s' "$s"
}

# launchd starts with a bare PATH; keep the directories that hold node and
# ffmpeg in the caller's shell so the backend can still find them.
agent_path() {
  local p="/usr/bin:/bin:/usr/sbin:/sbin" tool dir
  for tool in ffmpeg node; do
    dir="$(dirname "$(command -v "$tool" 2>/dev/null || echo /usr/bin/x)")"
    [[ ":$p:" == *":$dir:"* ]] || p="$dir:$p"
  done
  printf '%s' "$p"
}

render() {
  local out="$1" repo data port log path_value
  repo="$(xml_escape "$REPO_ROOT")"
  path_value="$(xml_escape "$(agent_path)")"
  data="$(xml_escape "$DATA_DIR")"
  port="$(xml_escape "$PORT")"
  log="$(xml_escape "$LOG_FILE")"
  [[ "$PORT" =~ ^[0-9]+$ && "$PORT" != "10392" ]] || die "invalid port: $PORT"
  mkdir -p "$(dirname "$out")"
  local content
  content="$(<"$TEMPLATE")"
  content="${content//@REPO_ROOT@/$repo}"
  content="${content//@DATA_DIR@/$data}"
  content="${content//@PORT@/$port}"
  content="${content//@LOG_FILE@/$log}"
  content="${content//@PATH@/$path_value}"
  printf '%s\n' "$content" >"$out"
  plutil -lint "$out" >/dev/null || die "rendered plist failed plutil -lint: $out"
}

loaded() { launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; }

cmd_install() {
  local no_load="${1:-}"
  [[ -x "$REPO_ROOT/.venv/bin/python" ]] || die "missing $REPO_ROOT/.venv (run: uv sync --no-editable)"
  [[ -f "$REPO_ROOT/frontend/.output/public/index.html" ]] \
    || echo "warning: UI not built; run tools/fork/service.sh build-ui (the API still works)" >&2
  render "$PLIST"
  echo "wrote $PLIST"
  if [[ "$no_load" == "--no-load" ]]; then
    echo "not loaded (--no-load); load with: launchctl bootstrap $DOMAIN \"$PLIST\""
    return 0
  fi
  # The agent must own the port: stop a manually started service first.
  WDA_FORK_DATA_DIR="$DATA_DIR" WDA_FORK_PORT="$PORT" "$REPO_ROOT/tools/fork/service.sh" stop
  mkdir -p "$(dirname "$LOG_FILE")"
  if loaded; then launchctl bootout "$DOMAIN/$LABEL" || true; fi
  launchctl bootstrap "$DOMAIN" "$PLIST"
  echo "loaded $LABEL; check with: tools/fork/service.sh status"
}

cmd_uninstall() {
  if loaded; then
    launchctl bootout "$DOMAIN/$LABEL"
    echo "unloaded $LABEL"
  else
    echo "$LABEL was not loaded"
  fi
  if [[ -f "$PLIST" ]]; then
    rm -f "$PLIST"
    echo "removed $PLIST"
  fi
}

cmd_status() {
  echo "plist:  $PLIST $([[ -f "$PLIST" ]] && echo '(present)' || echo '(absent)')"
  if loaded; then
    echo "state:  loaded"
    launchctl print "$DOMAIN/$LABEL" | grep -E '^\s*(state|pid|last exit code) =' || true
  else
    echo "state:  not loaded"
  fi
}

case "${1:-}" in
  install) shift; cmd_install "${1:-}" ;;
  uninstall) cmd_uninstall ;;
  status) cmd_status ;;
  render) shift; [[ -n "${1:-}" ]] || die "usage: launchagent.sh render <out.plist>"; render "$1"; echo "rendered $1" ;;
  *) sed -n '2,12p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
