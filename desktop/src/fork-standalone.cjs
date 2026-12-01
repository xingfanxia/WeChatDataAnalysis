"use strict";

// Fork: standalone desktop mode (docs/fork/running.md).
//
// The fork never ships upstream's closed native core, so in standalone mode the
// shell skips native-core download/verification, private-PKI trust and the
// auto-updater, and runs under its own identity so it can sit next to the
// installed upstream app without sharing its data directory, port or
// single-instance lock. `WECHAT_TOOL_STANDALONE=0` restores upstream behaviour.

const path = require("path");

const ENV_STANDALONE = "WECHAT_TOOL_STANDALONE";
const ENV_FORK_DATA_DIR = "WDA_FORK_DATA_DIR";
const FORK_APP_NAME = "WeChatDataAnalysis Fork";
const FORK_DATA_DIR_NAME = "wechat-data-analysis-fork";
const FORK_DEFAULT_BACKEND_PORT = 10400;

function isForkStandalone(env = process.env) {
  return String(env?.[ENV_STANDALONE] ?? "1").trim() !== "0";
}

// Shared with tools/fork/service.sh so the desktop app and the background
// service read the same decrypted databases (they also share port 10400, so
// only one backend runs at a time).
function resolveForkDataDir({ env = process.env, appDataDir } = {}) {
  const explicit = String(env?.[ENV_FORK_DATA_DIR] || "").trim();
  if (explicit) return path.resolve(explicit);
  if (!appDataDir) throw new Error("appDataDir is required to resolve the fork data directory");
  return path.join(appDataDir, FORK_DATA_DIR_NAME);
}

// Must run before app.requestSingleInstanceLock(): the lock and every Electron
// profile file live under userData, which would otherwise default to the
// upstream app's directory (named after package.json "name").
function applyForkAppIdentity(app, env = process.env) {
  const userDataDir = resolveForkDataDir({ env, appDataDir: app.getPath("appData") });
  app.setName(FORK_APP_NAME);
  app.setPath("userData", userDataDir);
  return userDataDir;
}

// Dev mode serves the UI from the Nuxt dev server, a different origin than the
// backend. The fork's access control (src/wechat_decrypt_tool/access_control.py)
// trusts only the served origin plus WECHAT_TOOL_UI_ORIGINS, so the launcher
// adds the dev UI origins; without them API calls through the dev proxy get 403.
function withDevUiOrigins(existing, { host = "127.0.0.1", port } = {}) {
  const origins = String(existing || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  for (const name of [host, "127.0.0.1", "localhost"]) {
    const origin = `http://${name}:${port}`;
    if (name && !origins.includes(origin)) origins.push(origin);
  }
  return origins.join(",");
}

module.exports = {
  ENV_FORK_DATA_DIR,
  ENV_STANDALONE,
  FORK_APP_NAME,
  FORK_DATA_DIR_NAME,
  FORK_DEFAULT_BACKEND_PORT,
  applyForkAppIdentity,
  isForkStandalone,
  resolveForkDataDir,
  withDevUiOrigins,
};
