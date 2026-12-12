# WeChatDataAnalysis — AX's fork

Self-use tool. A fork of `LifeArchiveProject/WeChatDataAnalysis`
(remote `upstream`) that runs **without upstream's closed native core** and adds
an MCP server and a built-in AI assistant over AX's own WeChat data.

Fork design, feature status and how to run it: [`docs/fork/README.md`](docs/fork/README.md).
Read it before changing fork code.

## Boundaries

- **No closed components.** Do not download, bundle, call or reverse-engineer
  upstream's `wechatdb` client/broker, its signed manifests, or its membership
  servers. Do not bypass or emulate upstream's membership/licence checks. Fork
  features are built independently on the open code and on data AX already has.
- **Private data.** `output/` and `scratch/` hold real chat records and keys and
  are git-ignored. Never commit them, never paste message content, wxids or keys
  into docs, tests, commits or logs. Tests use synthetic fixtures.
- **Read-only towards WeChat.** Never write to WeChat's own files
  (`~/Library/Containers/com.tencent.xinWeChat/...`) or to the installed
  `wuuud.app` data directory. Read them, copy from them, nothing else.
- **Source is public, builds are not.** Upstream ships no licence. The source
  branch is pushed to the public GitHub fork `xingfanxia/WeChatDataAnalysis`
  (remote `public`) as well as to the private repo (remote `origin`); forking a
  public repository on GitHub is covered by GitHub's terms, distributing builds
  of it is not. Attach builds only to releases of the private repo, never to the
  public fork (`docs/fork/running.md`, 发布). Every commit is public: the
  private-data rule above applies to all of them, including commit messages.

## Layout of fork code

Fork code lives in new modules so upstream merges stay small:

| Path | What |
|---|---|
| `src/wechat_decrypt_tool/standalone.py` | `is_standalone()` switch (default on) |
| `src/wechat_decrypt_tool/standalone_sync/` | keeps decrypted sqlite fresh from the live encrypted databases |
| `src/wechat_decrypt_tool/agent_api/` | tool registry shared by MCP and the assistant; tools in `agent_api/tools/`; `local_files.py` finds and verifies the local file behind an attachment (descriptor-anchored, no symlinks), `local_media.py` reads pictures from local files only, `file_text.py` extracts text in a sandboxed child process, `stored_record.py` reads a forwarded history's record document from the stored message for the chat window, chat exports and the tools (`docs/fork/agent-access.md`, 看图和读文件) |
| `src/wechat_decrypt_tool/access_control.py`, `routers/access.py` | API token (MCP only), per-request Host/Origin/Fetch-Metadata checks (`docs/fork/agent-access.md`) |
| `src/wechat_decrypt_tool/routers/mcp.py` | MCP endpoint |
| `src/wechat_decrypt_tool/ai/`, `routers/ai.py` | AI assistant backend |
| `src/wechat_decrypt_tool/semantic_search/` | local embedding index and hybrid search |
| `src/wechat_decrypt_tool/insights/` | contact/group activity index, triage queries, list snapshots |
| `src/wechat_decrypt_tool/local_edits/`, `routers/local_edits.py` | revoked originals and the fork-only edit overlay (UI only, no agent tool may change it); never writes to WeChat (`docs/fork/local-edits.md`) |
| `src/wechat_decrypt_tool/standalone_export/` | unsealed exports: fork-written export styles and HTML viewer script; `archive_media.py` copies WeChat's media (decrypted) into account archives |
| `src/wechat_decrypt_tool/asr_apple.py`, `frontend/lib/voice-devices.js` | voice transcription on the Apple GPU (MLX) and the `metal` device in the UI (`docs/fork/voice-transcription.md`) |
| `src/wechat_decrypt_tool/safe_fetch.py` | the only way backend code may fetch a URL that came from message data or a query parameter |
| `src/wechat_decrypt_tool/client_disconnect.py` | tells slow GET handlers (Moments video download) that the browser left; `request.is_disconnected()` cannot see it through the `@app.middleware("http")` layers |
| `frontend/pages/ai.vue`, `frontend/components/ai/` | AI assistant UI |
| `desktop/src/fork-standalone.cjs`, `desktop/electron-builder.fork.cjs` | desktop shell in standalone mode (own identity, no native core/updater) and its build config |
| `tools/fork/` | service, LaunchAgent and desktop build scripts (`docs/fork/running.md`) |
| `tools/fork/experiments/local-write/` | copy-only write-back experiment, run inside a sandbox that denies writes to WeChat's directories |
| `tools/fork/experiments/wechat-send/` | manual spike that drives the official WeChat client through the accessibility API (`docs/fork/send-message.md`); nothing in the backend calls it, and no agent tool may send messages |
| `docs/fork/` | fork documentation |

Edits to upstream files should be minimal and local (a call into fork code),
not rewrites.

## Working here

- Backend: `uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra semantic-search-gpu`
  (the extras are optional: voice transcription, and semantic search's GPU model; the Apple
  ones install nothing off Apple Silicon), then `WECHAT_TOOL_PORT=<port> uv run --no-sync main.py`.
  Without `semantic-search-gpu` the backend falls back to the CPU embedding model, and an index
  built with the GPU model must be rebuilt (`docs/fork/semantic-search.md`).
  Port `10392` belongs to the installed wuuud app; use another one.
  A backend started on the repo's `output/` becomes the syncing backend for it (it mirrors
  WeChat's live databases, archives deletions and maintains the search index). For a
  read-only dev or test backend set `WECHAT_TOOL_STANDALONE_SYNC=0`.
- Frontend: `cd frontend && npm ci && NUXT_PUBLIC_API_BASE=http://127.0.0.1:<port>/api npm run dev`.
  A dev frontend on another port is cross-origin: start the backend with
  `WECHAT_TOOL_UI_ORIGINS=http://localhost:<fe-port>,http://127.0.0.1:<fe-port>` or its requests get 403.
  No dev origin is allowed by default (other projects' dev servers also use port 3000).
  Open the dev frontend on the same host name the backend URL uses (both `127.0.0.1`, or both
  `localhost`): `localhost` → `127.0.0.1` is cross-site and is always rejected.
- Checks: `uv run --no-sync pytest tests/<file>` for the area you changed;
  `cd frontend && npm test` for frontend logic. This is a self-use tool: run the
  focused check that covers the change, not the whole suite.
  The whole backend suite (`uv run --no-sync pytest tests -q`) is green; a red test is a
  regression. Upstream tests that cannot run in the fork (closed components, Windows-only,
  no Tk, UI the fork removed, upstream's own stale tests) are skipped with a reason in
  `tests/fork_test_policy.py`; `-rs` prints them.
  Desktop shell: `cd desktop && node --test tests/*.test.cjs`. On macOS three upstream tests
  in `windows-package-smoke`, `windows-private-pki-sign` and `windows-real-database-smoke`
  fail (Windows path separators, `/var` symlink, upstream's signing hook); the rest pass.
- Stop a dev server by the PID that owns its port (`lsof -ti tcp:<port>`), never
  with a name-pattern kill.
- Temporary logs, reports and data go in `scratch/<category>/<task-key>/`.
