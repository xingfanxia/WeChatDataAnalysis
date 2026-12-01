#!/bin/sh
# Run a command of the local write-back experiment under no-wechat-writes.sb.
#
#   tools/fork/experiments/local-write/run-sandboxed.sh experiment.py run --db message_10.db
#   tools/fork/experiments/local-write/run-sandboxed.sh experiment.py run --synthetic
#   tools/fork/experiments/local-write/run-sandboxed.sh -- uv run --no-sync pytest ...   (any command)
#
# A first argument ending in .py is run as `uv run --no-sync python <this dir>/<script>`.
# Writes are only possible under scratch/{data,reports}/local-write-exp/, /dev and
# the uv cache; TMPDIR and SQLITE_TMPDIR point into scratch.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd -P)
REPO=$(cd "$HERE/../../../.." && pwd -P)
SCRATCH_DATA="$REPO/scratch/data/local-write-exp"
SCRATCH_REPORTS="$REPO/scratch/reports/local-write-exp"
mkdir -p "$SCRATCH_DATA/tmp" "$SCRATCH_DATA/sandbox-canary" "$SCRATCH_REPORTS"
UV_CACHE=$(uv cache dir)
mkdir -p "$UV_CACHE"
UV_CACHE=$(cd "$UV_CACHE" && pwd -P)
HOME_REAL=$(cd "$HOME" && pwd -P)

export TMPDIR="$SCRATCH_DATA/tmp/"
export SQLITE_TMPDIR="$SCRATCH_DATA/tmp"
export PYTHONDONTWRITEBYTECODE=1
export LWEXP_SANDBOX_PROFILE="$HERE/no-wechat-writes.sb"

if [ "${1:-}" = "--" ]; then
    shift
    set -- "$@"
else
    case "${1:-}" in
        *.py) script="$1"; shift; set -- uv run --no-sync python "$HERE/$script" "$@" ;;
        *) echo "usage: $0 <script.py> [args] | -- <command> [args]" >&2; exit 2 ;;
    esac
fi

cd "$REPO"
exec sandbox-exec -f "$HERE/no-wechat-writes.sb" \
    -D REPO_OUTPUT="$REPO/output" \
    -D APP_DATA="$HOME_REAL/Library/Application Support/wechat-data-analysis-desktop" \
    -D SCRATCH_DATA="$SCRATCH_DATA" \
    -D SCRATCH_REPORTS="$SCRATCH_REPORTS" \
    -D UV_CACHE="$UV_CACHE" \
    -D CANARY="$SCRATCH_DATA/sandbox-canary" \
    "$@"
