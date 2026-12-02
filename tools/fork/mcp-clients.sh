#!/usr/bin/env bash
# Fork: register (or refresh) this service's MCP endpoint in the agent CLIs on this Mac.
#
#   tools/fork/mcp-clients.sh install     # Claude Code (user scope), Codex, agy
#   tools/fork/mcp-clients.sh status      # which clients have the server, and whether /mcp answers
#   tools/fork/mcp-clients.sh uninstall
#
# The access token is read from the service's data directory and handed to each
# client's own configuration; it is never printed. Run `install` again after
# regenerating the token in the app. Clients that are not installed are skipped.
# See docs/fork/agent-access.md.
#
# Environment (same meaning as tools/fork/service.sh):
#   WDA_FORK_DATA_DIR, WDA_FORK_PORT
#   WDA_FORK_MCP_NAME   server name in the clients (default: wechat)
set -euo pipefail

DATA_DIR="${WDA_FORK_DATA_DIR:-$HOME/Library/Application Support/wechat-data-analysis-fork}"
PORT="${WDA_FORK_PORT:-10400}"
NAME="${WDA_FORK_MCP_NAME:-wechat}"
URL="http://127.0.0.1:${PORT}/mcp"
TOKEN_FILE="$DATA_DIR/output/agent_access.json"
CODEX_CONFIG="${CODEX_HOME:-$HOME/.codex}/config.toml"

die() { echo "error: $*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

read_token() {
  [[ -f "$TOKEN_FILE" ]] || die "no token file at $TOKEN_FILE (start the service once: tools/fork/service.sh start)"
  /usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["token"])' "$TOKEN_FILE"
}

# Codex has no flag for a static header; write it into the server's table.
# config.toml must not be a tracked file, since the token ends up in it.
codex_set_header() {
  /usr/bin/python3 - "$CODEX_CONFIG" "$NAME" "$1" <<'PY'
import re, sys
path, name, token = sys.argv[1:4]
text = open(path, encoding="utf-8").read()
head = re.search(rf"(?m)^\[mcp_servers\.{re.escape(name)}\]\s*$", text)
if not head:
    sys.exit(f"[mcp_servers.{name}] not found in {path}")
nxt = re.search(r"(?m)^\[", text[head.end():])
end = head.end() + nxt.start() if nxt else len(text)
body = re.sub(r"(?m)^(http_headers|bearer_token_env_var)\s*=.*\n?", "", text[head.end():end]).rstrip("\n")
line = f'http_headers = {{ Authorization = "Bearer {token}" }}'
open(path, "w", encoding="utf-8").write(text[:head.end()] + body + "\n" + line + "\n" + ("\n" if nxt else "") + text[end:])
PY
}

install() {
  local token; token="$(read_token)"
  if have claude; then
    claude mcp remove --scope user "$NAME" >/dev/null 2>&1 || true
    claude mcp add --scope user --transport http "$NAME" "$URL" --header "Authorization: Bearer $token" >/dev/null
    echo "claude: registered (user scope)"
  else echo "claude: not installed, skipped"; fi
  if have codex; then
    if git -C "$(dirname "$CODEX_CONFIG")" ls-files --error-unmatch "$(basename "$CODEX_CONFIG")" >/dev/null 2>&1; then
      echo "codex: $CODEX_CONFIG is tracked by git; not writing a token into it, skipped"
    else
      codex mcp remove "$NAME" >/dev/null 2>&1 || true
      codex mcp add "$NAME" --url "$URL" >/dev/null
      codex_set_header "$token"
      echo "codex: registered"
    fi
  else echo "codex: not installed, skipped"; fi
  if have agy; then
    agy mcp remove "$NAME" >/dev/null 2>&1 || true
    agy mcp add --header "Authorization: Bearer $token" "$NAME" "$URL" >/dev/null
    echo "agy: registered"
  else echo "agy: not installed, skipped"; fi
}

uninstall() {
  have claude && { claude mcp remove --scope user "$NAME" >/dev/null 2>&1 && echo "claude: removed" || echo "claude: not registered"; }
  have codex && { codex mcp remove "$NAME" >/dev/null 2>&1 && echo "codex: removed" || echo "codex: not registered"; }
  have agy && { agy mcp remove "$NAME" >/dev/null 2>&1 && echo "agy: removed" || echo "agy: not registered"; }
  return 0
}

status() {
  local token code
  token="$(read_token)"
  code="$(curl -s -o /dev/null -w '%{http_code}' -m 5 -X POST "$URL" \
    -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
    -H 'Accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"mcp-clients.sh","version":"1"}}}' || true)"
  echo "endpoint: $URL -> HTTP ${code:-none} with the current token (200 = ok)"
  have claude && { claude mcp get "$NAME" >/dev/null 2>&1 && echo "claude: registered" || echo "claude: not registered"; }
  have codex && { codex mcp get "$NAME" >/dev/null 2>&1 && echo "codex: registered" || echo "codex: not registered"; }
  have agy && { agy mcp list 2>/dev/null | grep -q -w "$NAME" && echo "agy: registered" || echo "agy: not registered"; }
  return 0
}

case "${1:-}" in
  install) install ;;
  uninstall) uninstall ;;
  status) status ;;
  *) echo "usage: $0 install|status|uninstall" >&2; exit 2 ;;
esac
