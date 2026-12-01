#!/usr/bin/env bash
# Fork: build the standalone macOS desktop app (Apple Silicon, ad-hoc signed).
# Output: desktop/dist/fork/mac-arm64/WeChatDataAnalysis Fork.app
# See docs/fork/running.md.
#
#   tools/fork/build-desktop.sh            # UI + backend + app
#   tools/fork/build-desktop.sh --app-only # reuse desktop/resources/{ui,backend}
#
# The PyInstaller backend is built in its own virtualenv
# (desktop/build/fork-backend-venv) from the existing uv.lock (--frozen), so
# the repo's .venv and uv.lock are never modified.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
DESKTOP="$REPO_ROOT/desktop"
APP_ONLY="${1:-}"

export WECHAT_TOOL_STANDALONE=1
export UV_PROJECT_ENVIRONMENT="$DESKTOP/build/fork-backend-venv"
export UV_FROZEN=1

[[ "$(uname -s)/$(uname -m)" == "Darwin/arm64" ]] || { echo "build-desktop.sh: macOS arm64 only" >&2; exit 1; }
[[ -x "$DESKTOP/node_modules/electron/dist/Electron.app/Contents/MacOS/Electron" ]] || {
  echo "build-desktop.sh: run 'npm ci' in desktop/ first (and 'node install.js' in node_modules/electron if npm skipped install scripts)" >&2
  exit 1
}

if [[ "$APP_ONLY" != "--app-only" ]]; then
  echo "== UI"
  "$REPO_ROOT/tools/fork/service.sh" build-ui
  node "$DESKTOP/scripts/copy-ui.cjs"

  echo "== backend (PyInstaller, venv: $UV_PROJECT_ENVIRONMENT)"
  # --reinstall-package: a non-editable install is a copy of src/, and uv keeps the old copy while
  # the version is unchanged. Without it the app is built from stale code.
  (cd "$REPO_ROOT" && uv sync --frozen --no-editable --reinstall-package wechat-decrypt-tool --extra build --extra voice-transcription)
  (cd "$REPO_ROOT" && UV_NO_SYNC=1 node "$DESKTOP/scripts/build-backend.cjs")
fi

[[ -f "$DESKTOP/resources/ui/index.html" ]] || { echo "build-desktop.sh: desktop/resources/ui is empty" >&2; exit 1; }
[[ -x "$DESKTOP/resources/backend/wechat-backend" ]] || { echo "build-desktop.sh: desktop/resources/backend/wechat-backend missing" >&2; exit 1; }

echo "== app (electron-builder, config electron-builder.fork.cjs)"
(cd "$DESKTOP" && npx --no-install electron-builder --mac --arm64 --publish never --config electron-builder.fork.cjs)

APP="$DESKTOP/dist/fork/mac-arm64/WeChatDataAnalysis Fork.app"
[[ -d "$APP" ]] || { echo "build-desktop.sh: expected app not found: $APP" >&2; exit 1; }
codesign --verify --deep --strict "$APP"
echo "built: $APP"
/usr/libexec/PlistBuddy -c "Print :CFBundleIdentifier" -c "Print :CFBundleName" "$APP/Contents/Info.plist"
