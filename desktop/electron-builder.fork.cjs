"use strict";

// Fork: electron-builder config for the local macOS build in standalone mode.
// Used by tools/fork/build-desktop.sh; derived from package.json "build" so
// upstream packaging changes still flow in. See docs/fork/running.md.

const base = require("./package.json").build;

const FORK_APP_ID = "ai.ax.wechatdataanalysis.fork";
const FORK_PRODUCT_NAME = "WeChatDataAnalysis Fork";

module.exports = {
  ...base,
  appId: FORK_APP_ID,
  productName: FORK_PRODUCT_NAME,
  // Package metadata name also names Electron's default userData directory;
  // keep it distinct from the installed upstream app.
  extraMetadata: {
    name: "wechat-data-analysis-fork",
    productName: FORK_PRODUCT_NAME,
  },
  // Under desktop/dist/, which .gitignore already excludes.
  directories: { ...base.directories, output: "dist/fork" },
  // Upstream's beforePack validates and stages the closed native core and
  // private-PKI evidence; the fork bundles neither.
  beforePack: null,
  // afterPack (scripts/after-pack.cjs) ad-hoc seals the bundle; afterSign only
  // serves upstream distribution signing/notarisation.
  afterSign: null,
  // No update feed: without "publish" electron-builder writes no app-update.yml,
  // and the fork's main process disables electron-updater anyway.
  publish: null,
  extraResources: (base.extraResources || []).filter((entry) => entry.from !== "resources/signing"),
  mac: {
    ...base.mac,
    artifactName: "${productName}-${version}-mac-${arch}.${ext}",
    // Skip electron-builder signing (upstream's sign hook requires the native
    // core and the Xkey helper); afterPack applies an ad-hoc signature.
    identity: null,
    sign: null,
    target: ["dir"],
  },
};
