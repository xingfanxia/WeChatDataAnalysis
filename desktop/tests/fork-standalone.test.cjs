// Fork: standalone desktop identity, native-core gates and the fork build config.
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const path = require("path");

const {
  FORK_DEFAULT_BACKEND_PORT,
  applyForkAppIdentity,
  isForkStandalone,
  resolveForkDataDir,
  withDevUiOrigins,
} = require("../src/fork-standalone.cjs");

const desktopRoot = path.resolve(__dirname, "..");
const mainSource = fs.readFileSync(path.join(desktopRoot, "src", "main.cjs"), "utf8");
const devSource = fs.readFileSync(path.join(desktopRoot, "scripts", "dev.cjs"), "utf8");
const devBackendSource = fs.readFileSync(path.join(desktopRoot, "scripts", "dev-backend.cjs"), "utf8");
const buildBackendSource = fs.readFileSync(path.join(desktopRoot, "scripts", "build-backend.cjs"), "utf8");

test("standalone is the default and only WECHAT_TOOL_STANDALONE=0 turns it off", () => {
  assert.equal(isForkStandalone({}), true);
  assert.equal(isForkStandalone({ WECHAT_TOOL_STANDALONE: "1" }), true);
  assert.equal(isForkStandalone({ WECHAT_TOOL_STANDALONE: "0" }), false);
  assert.equal(FORK_DEFAULT_BACKEND_PORT, 10400);
});

test("fork data directory never resolves to the upstream app's directory", () => {
  const appData = "/Users/someone/Library/Application Support";
  assert.equal(
    resolveForkDataDir({ env: {}, appDataDir: appData }),
    path.join(appData, "wechat-data-analysis-fork")
  );
  assert.equal(
    resolveForkDataDir({ env: { WDA_FORK_DATA_DIR: "/tmp/fork-data" }, appDataDir: appData }),
    "/tmp/fork-data"
  );
});

test("dev launcher allowlists the Nuxt dev UI origin for the backend's access control", () => {
  assert.equal(
    withDevUiOrigins("", { host: "127.0.0.1", port: 3496 }),
    "http://127.0.0.1:3496,http://localhost:3496"
  );
  assert.equal(
    withDevUiOrigins("http://127.0.0.1:3496, https://x.example", { host: "127.0.0.1", port: 3496 }),
    "http://127.0.0.1:3496,https://x.example,http://localhost:3496"
  );
  assert.match(devSource, /WECHAT_TOOL_UI_ORIGINS: withDevUiOrigins\(process\.env\.WECHAT_TOOL_UI_ORIGINS, \{\s*host: frontendHost,\s*port: frontendPort,/);
});

test("applyForkAppIdentity sets name and userData before the single-instance lock", () => {
  const calls = [];
  const fakeApp = {
    getPath: (name) => {
      assert.equal(name, "appData");
      return "/Users/someone/Library/Application Support";
    },
    setName: (value) => calls.push(["setName", value]),
    setPath: (name, value) => calls.push(["setPath", name, value]),
  };
  applyForkAppIdentity(fakeApp, {});
  assert.deepEqual(calls, [
    ["setName", "WeChatDataAnalysis Fork"],
    ["setPath", "userData", "/Users/someone/Library/Application Support/wechat-data-analysis-fork"],
  ]);
  const identityAt = mainSource.indexOf("if (FORK_STANDALONE) applyForkAppIdentity(app);");
  const lockAt = mainSource.indexOf("app.requestSingleInstanceLock()");
  assert.ok(identityAt > 0 && lockAt > identityAt, "identity must be applied before the lock");
});

test("main process gates native core, private PKI, updater and port switching", () => {
  assert.match(mainSource, /if \(FORK_STANDALONE\) \{\s*\/\/ Fork: no native core[\s\S]*?\} else \{\s*configureNativeCoreRuntime\(env\);/);
  assert.match(mainSource, /process\.platform === "darwin" && !FORK_STANDALONE\) \{\s*const evidence = ensureMacosPrivatePkiTrust/);
  assert.match(mainSource, /if \(FORK_STANDALONE\) \{\s*\/\/ Fork: upstream's feed[\s\S]*?return false;/);
  assert.match(mainSource, /if \(app\.isPackaged && !FORK_STANDALONE\) \{\s*const prevPort = getBackendPort\(\);/);
  assert.match(mainSource, /FORK_STANDALONE\s*\?\s*spawn\("uv", \["run", "--no-sync", "main\.py"\], spawnOptions\)/);
});

test("dev launcher and backend build skip upstream's closed components", () => {
  assert.match(devSource, /FORK_STANDALONE\s*\?\s*\{ nativeDir: null, reason: "fork-standalone" \}\s*:\s*ensureSourceNativeCore/);
  assert.match(devBackendSource, /FORK_STANDALONE\s*\?\s*\{ nativeDir: null, reason: "fork-standalone" \}\s*:\s*ensureSourceNativeCore/);
  assert.match(devBackendSource, /FORK_STANDALONE\s*\?\s*\{ \.\.\.process\.env \}\s*:\s*applySourceRuntimeEnvironment/);
  assert.match(buildBackendSource, /if \(forkStandalone\) \{[\s\S]*?\} else \{\s*stageNativeCoreArtifacts\(\);\s*stageMacosXkeyArtifacts/);
  assert.match(buildBackendSource, /forkStandalone \? null : buildIntegrityNativeBinary\(\)/);
});

test("fork electron-builder config: own identity, no feed, no upstream hooks or signing", () => {
  const config = require("../electron-builder.fork.cjs");
  assert.equal(config.appId, "ai.ax.wechatdataanalysis.fork");
  assert.equal(config.productName, "WeChatDataAnalysis Fork");
  assert.equal(config.extraMetadata.name, "wechat-data-analysis-fork");
  assert.equal(config.publish, null);
  assert.equal(config.beforePack, null);
  assert.equal(config.afterSign, null);
  assert.equal(config.afterPack, "scripts/after-pack.cjs");
  assert.equal(config.mac.identity, null);
  assert.equal(config.mac.sign, null);
  assert.equal(config.directories.output, "dist/fork");
  assert.equal(
    config.extraResources.some((entry) => entry.from === "resources/signing"),
    false
  );
});
