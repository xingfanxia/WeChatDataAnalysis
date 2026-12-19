# 在 Mac 上日常运行

两种方式任选其一：**后台服务 + 浏览器**，或 **桌面应用**。两者用同一个数据目录、同一个端口，不能同时开；外连情况见 [network-audit.md](network-audit.md)。

| | 后台服务 | 桌面应用 |
|---|---|---|
| 入口 | `tools/fork/service.sh`，可装成登录自启的 LaunchAgent | `WeChatDataAnalysis Fork.app`（本地构建、ad-hoc 签名） |
| 界面 | 浏览器打开 `http://127.0.0.1:10400/` | 应用窗口 |
| 后端 | 本仓库源码 + `.venv` | 打包进应用的 PyInstaller 后端 |
| 端口 | 10400 | 10400 |
| 数据目录 | `~/Library/Application Support/wechat-data-analysis-fork` | 同左（也是 Electron 的 userData） |
| 应用标识 | LaunchAgent `ai.ax.wechatdataanalysis.fork` | bundle id `ai.ax.wechatdataanalysis.fork` |

已安装的上游应用（wuuud.app）用 10392 端口和 `~/Library/Application Support/wechat-data-analysis-desktop`，和 fork 互不相干，可以同时开着。fork 桌面应用的 bundle id、签名标识、辅助进程标识、数据目录和单实例锁都是自己的（`ai.ax.wechatdataanalysis.fork`，上游是 `com.lifearchive.wechatdataanalysis`）。2026-12-13 实测：wuuud 开着时在后台启动打包版（临时数据目录、端口 10461），wuuud（10392）、fork 应用（10461）和 fork 后台服务（10400）三个后端同时正常，退出 fork 应用后 wuuud 不受影响。

数据目录里的结构：`output/`（解密库、密钥、日志、AI 助手和访问令牌等，后端写）、`logs/service.log`（后台服务的标准输出）、`desktop-main.log` / `backend-stdio.log`（桌面应用日志）和 Electron 自己的缓存文件。

两种方式都运行在独立模式：不加载上游闭源核心，不发遥测，不请求许可证，不自动更新。付费 WxCDN 只在设置里打开「自动获取原图」后才会用（fork 界面没有上游的套餐窗口）；远程图片密钥解析默认关闭，需要时设 `WECHAT_TOOL_ALLOW_REMOTE_IMAGE_KEY=1`。

## 准备（一次）

```bash
cd ~/projects/_forks/WeChatDataAnalysis
uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra semantic-search-gpu   # 后端依赖装进 .venv
(cd frontend && npm ci)                # 前端依赖
```

三个 extra 都可以不加，不加时服务照常运行：

- `voice-transcription`、`voice-transcription-apple` 是语音转文字用的：不加时语音转文字不可用（状态接口报 `dependencyAvailable: false`）。`voice-transcription-apple` 只在 Apple 芯片的 Mac 上装东西，让语音在 GPU 上识别，见 [voice-transcription.md](voice-transcription.md)。
- `semantic-search-gpu` 只在 Apple 芯片的 Mac 上安装 PyTorch（约 700 MB），语义搜索用它在 GPU 上跑更准的嵌入模型，见 [semantic-search.md](semantic-search.md)；它和 Windows 用的 `voice-transcription-gpu` 互斥。不加时语义搜索退回 CPU 模型，之前用 GPU 模型建的索引这时不能查，要重建。`tools/fork/service.sh status` 会显示当前是哪种。

以后再跑 `uv sync` 时带上同样的 `--extra`，否则 uv 会把它们卸掉。

## 方式一：后台服务

```bash
tools/fork/service.sh build-ui   # nuxt generate，产物在 frontend/.output/public
tools/fork/service.sh start      # 后台启动，等 /api/health 通过后返回
tools/fork/service.sh status     # 状态、端口、数据目录、日志位置
tools/fork/service.sh logs -f    # 跟日志
tools/fork/service.sh stop       # 停掉占用该端口的 fork 后端
tools/fork/service.sh restart
```

浏览器打开 `http://127.0.0.1:10400/`。前端代码有改动时重新 `build-ui` 再 `restart`；只改后端代码时 `restart` 就够（服务直接跑仓库里的 `src/`）。

`stop` 只停「从本仓库运行 `main.py`」的进程；端口被别的程序占着时只报告，不动它。

可选环境变量：

| 变量 | 默认 | 作用 |
|---|---|---|
| `WDA_FORK_DATA_DIR` | `~/Library/Application Support/wechat-data-analysis-fork` | 数据目录 |
| `WDA_FORK_PORT` | `10400` | 端口；不允许 10392 |
| `WDA_FORK_UI_DIR` | `frontend/.output/public` | 前端产物目录 |
| `WDA_FORK_PYTHON` | `.venv/bin/python` | Python 解释器 |

### 登录自启（LaunchAgent）

```bash
tools/fork/launchagent.sh install     # 写入 ~/Library/LaunchAgents/ai.ax.wechatdataanalysis.fork.plist 并加载
tools/fork/launchagent.sh status
tools/fork/launchagent.sh uninstall   # 卸载并删除 plist
```

- 模板是 `tools/fork/ai.ax.wechatdataanalysis.fork.plist.template`；`install` 时填入仓库路径、数据目录、端口、日志路径，以及当前 shell 里 `node`、`ffmpeg` 所在的目录（launchd 的 PATH 很短，后端解朋友圈媒体要用 node，转码要用 ffmpeg）。
- 登录时启动；崩溃后由 launchd 重新拉起（两次启动至少间隔 30 秒）；`service.sh stop` 是正常退出，不会被拉起，下次登录才会再启动。加载着 LaunchAgent 时，`service.sh start` 会改用 `launchctl kickstart`。
- `install --no-load` 只写 plist 不加载；`render <路径>` 只生成填好的 plist，方便先看一眼。
- 读微信容器的权限：2026-12-02 在本机装上后，LaunchAgent 启动的后端能正常同步（31 个库全部跟上，无报错），没有弹授权。换一台机器时，如果服务健康但同步一直报错，多半是 macOS 拒绝了「访问其他 App 的数据」（从终端启动时用的是终端的授权）：到「系统设置 → 隐私与安全性 → 完全磁盘访问权限」里加入 `realpath .venv/bin/python` 输出的那个文件。
- 装好服务后，用 `tools/fork/mcp-clients.sh install` 把 MCP 接到本机的 Claude Code、Codex、agy（见 [agent-access.md](agent-access.md)）。

## 方式二：桌面应用

### 构建

```bash
(cd desktop && npm ci)
# npm 11 默认不跑安装脚本时，补装 Electron 和 ffmpeg 二进制：
(cd desktop/node_modules/electron && node install.js)
(cd desktop/node_modules/ffmpeg-static && node install.js)

tools/fork/build-desktop.sh               # 前端 + 后端 + 应用，约 2 分钟
tools/fork/build-desktop.sh --app-only    # 只重打应用，复用 desktop/resources/{ui,backend}
```

产物：`desktop/dist/fork/mac-arm64/WeChatDataAnalysis Fork.app`（约 600 MB，ad-hoc 签名，`codesign --verify --deep --strict` 通过）。可以拖到「应用程序」文件夹；本地构建的应用没有隔离属性，Gatekeeper 不会拦。

构建脚本做的事：

- 前端：`service.sh build-ui`，再复制到 `desktop/resources/ui`。
- 后端：在独立的虚拟环境 `desktop/build/fork-backend-venv` 里按现有 `uv.lock`（`--frozen`）装依赖和 PyInstaller，不动仓库的 `.venv` 和 `uv.lock`；`build-backend.cjs` 在独立模式下跳过上游的原生核心、macOS Xkey 助手和 wce_integrity。
- 应用：`electron-builder --config electron-builder.fork.cjs`，在 `package.json` 的 `build` 基础上改应用名、bundle id、输出目录，去掉 beforePack（校验和打包原生核心与私有 PKI）、afterSign、签名钩子和更新源（`publish: null`，包里没有 `app-update.yml`），由 `after-pack.cjs` 做 ad-hoc 签名。

上游自己的 `npm run dist:mac` 需要闭源原生核心和私有签名材料，在 fork 里跑不通，也不要用。

### 运行

双击应用即可。应用启动自己的后端（10400），窗口加载 `http://127.0.0.1:10400/`。

- 10400 已被占用时（通常是后台服务开着），应用不会换端口，而是报错退出并提示：要么直接用浏览器打开服务，要么先 `tools/fork/service.sh stop`。这样不会有两个后端同时写同一个数据目录。
- 想换端口：从终端启动时设 `WECHAT_TOOL_PORT`，或在设置里改端口（存进数据目录的 `desktop-settings.json`）。
- 想用别的数据目录：从终端启动 `WDA_FORK_DATA_DIR=<目录> "/Applications/WeChatDataAnalysis Fork.app/Contents/MacOS/WeChatDataAnalysis Fork"`。
- 打包版实测（2026-12-02，在数据目录的 APFS 副本上无界面直接运行 `Contents/Resources/backend/wechat-backend`，同步和语义索引自动更新关闭）：
  - 启动、后端就绪、界面加载。
  - MCP：`initialize`、`tools/list`（当时 35 个工具），概览、会话列表、消息搜索、读单条消息、找联系人、读语音转写各调一次均正常。
  - 语音转写：通过接口下载 Zipformer（约 29 MB）、选中、`POST /api/chat/media/voice/transcription` 转写成功（CPU，约 1 秒）。打包时装上了 `sherpa-onnx-core`，PyInstaller 不再有 sherpa-onnx 子模块收集警告，只剩可选的 `sentencepiece`（Zipformer 用不到）。
  - Apple GPU 语音模型：打包版不含 `voice-transcription-apple`，模型列表里标为不可用，选它返回 400 并提示「打包版应用不含 Apple GPU 运行组件，请选择 CPU 模型」，不崩溃；它只在后台服务（源码运行）里可用。
  - 语义搜索：打包版没有 PyTorch，自动选 CPU 模型（a8m）。用 GPU 模型建的索引不能查：状态接口报 `modelMatches: false` 和原因，`wechat_semantic_search` 返回「索引由另一个模型建立，请重建」的说明，`/query` 返回 409 `index_model_mismatch`。在打包版里用语义搜索要先重建索引（CPU 上约 1 小时，见 [semantic-search.md](semantic-search.md)）。
  - AI 助手：用本机的 OpenAI 兼容假服务跑了一轮，工具调用、流式事件和出处都正常。
  - 应用窗口（同日，按当时的代码重新打包）：用空数据目录在后台启动打包好的应用（`open -g -n <应用> --env WDA_FORK_HIDDEN_WINDOW=1 --env WECHAT_TOOL_PORT=10461 --env WDA_FORK_DATA_DIR=<空目录> --args --remote-debugging-port=9339`），经 DevTools 协议确认：应用自己启动了后端，窗口加载了 `http://127.0.0.1:10461/`（页面加载完成、preload 桥存在、从窗口内请求 `/api/health` 返回 200），退出应用后它的后端一起退出。`WDA_FORK_HIDDEN_WINDOW=1` 是为这种检查加的开关：窗口照常创建和加载，但不显示、不抢焦点。用同一条调试连接截了窗口的渲染图（1200×800，空数据目录的首页）：标题、「开始检测」按钮和三个入口卡片排版正常。那次窗口没有真的显示到屏幕上。2026-12-04 经 AX 同意把重新打包后的应用窗口在屏幕上显示了约十秒（空数据目录、端口 10461）：应用成为前台应用，屏幕上有它的一个普通窗口，退出后它的后端一起退出；`screencapture` 因为终端没有屏幕录制权限没截到图，所以标题栏、红绿灯按钮和托盘图标的样子仍然没有留下记录。
  - 读文件的解析子进程（2026-12-03，按当时的代码在独立虚拟环境里重新打包后端，PyInstaller 6.18.0，合成数据，端口 10455，无界面）：经 `/mcp` 调 `wechat_read_file`，合成的 docx、xlsx、PDF 都读出了文字。读的时候从外面抓到 3 个解析子进程：都是同一个打包可执行文件加 `--wda-file-text-worker`，父进程是后端；环境变量只有 `PATH`、`LANG`、`LC_ALL` 和 PyInstaller 的三个启动变量；`sandbox_check` 显示它们在沙箱里，联网（出、入）、新建文件、fork 都被拒绝（后端主进程不在沙箱里，作对照）。临时目录里的单文件解压目录数前后不变，结束后没有残留子进程。不传那三个变量时（874e204 的做法），子进程会先尝试解压到临时目录，被沙箱拦下，直接失败。子进程的启动方式和限制见 [agent-access.md](agent-access.md)。
  - 整个应用按最新代码重新打包后的复查（2026-12-03，`tools/fork/build-desktop.sh`，签名校验通过，合成数据和空数据目录）：应用包里的后端经 `/mcp` 列出 38 个工具，`wechat_read_file` 读出合成的 docx、xlsx、PDF；读的时候抓到的 3 个解析子进程都是包里的可执行文件加 `--wda-file-text-worker`，环境变量只有 PATH、LANG、LC_ALL 和 PyInstaller 的三个启动变量，`sandbox_check` 报告联网、新建文件、fork 都被拒；用 `WDA_FORK_HIDDEN_WINDOW=1` 在后台启动应用，窗口加载了界面（从窗口内请求 `/api/health` 返回 200），退出后它的后端一起退出。
  - 没有实测：真实服务商（Claude、OpenAI 等）在打包版里的对话；在打包版里重建语义索引；打包版自己做同步（这次关掉了）。

### 开发模式

```bash
cd desktop
WECHAT_TOOL_PORT=10496 WDA_FORK_DATA_DIR=../scratch/data/desktop-dev npm run dev
```

`dev.cjs` 起 Nuxt 开发服务器和 Electron，Electron 再用 `uv run --no-sync main.py` 起后端。独立模式下不下载上游源码运行时，也不校验原生核心；Electron 的 userData 放在 `WDA_FORK_DATA_DIR`（不设时就是正式的 fork 数据目录），不会碰上游应用的目录和单实例锁。开发时请指定临时数据目录。

开发模式的界面来自 Nuxt 开发服务器（另一个端口），对后端来说是跨源请求。后端的访问控制只认自己的源和环境变量 `WECHAT_TOOL_UI_ORIGINS` 里列出的源（见 [agent-access.md](agent-access.md)），所以 `dev.cjs` 会把 `http://127.0.0.1:<前端端口>` 和 `http://localhost:<前端端口>` 加进这个变量再传给后端；不加的话，带 `Origin` 的接口请求一律 403。不用 `dev.cjs`、自己分开起前端和后端时，要手动设这个变量（见 `AGENTS.md` 的 Working here）。后台服务和打包应用的界面由后端自己提供（打包应用的窗口加载 `http://127.0.0.1:10400/`，不是 `file://` 或 `app://`），同源，不需要设置。

## 发布

源码推两个远端，安装包只传私有仓库：

```bash
git push origin fork/standalone-mcp-ai    # 私有仓库 xingfanxia/WeChatDataAnalysis-private
git push public fork/standalone-mcp-ai    # 公开 fork xingfanxia/WeChatDataAnalysis，只推这个分支，不推 tag

tools/fork/build-desktop.sh
ditto -c -k --sequesterRsrc --keepParent "desktop/dist/fork/mac-arm64/WeChatDataAnalysis Fork.app" \
  desktop/dist/fork/WeChatDataAnalysis-Fork-<版本>-mac-arm64.zip
gh release create fork-v<版本>-<日期> --repo xingfanxia/WeChatDataAnalysis-private \
  --target "$(git rev-parse HEAD)" desktop/dist/fork/WeChatDataAnalysis-Fork-<版本>-mac-arm64.zip
```

- 上游没有许可证：在 GitHub 上 fork 公开仓库是 GitHub 条款允许的，分发它的构建不在其中，而且包里带着上游仓库里的第三方 Windows DLL。所以公开 fork 上不建 release、不传安装包。
- `--target` 要用完整的提交哈希，缩写会被 GitHub 拒绝（`target_commitish is invalid`）。
- 公开 fork 的默认分支是 `fork/standalone-mcp-ai`（2026-12-13 起）；它原来的 `main` 是 2026-10-26 的上游快照，留着没动。
- 公开 fork 的 Actions 是开着的。推这个分支不触发工作流（push 触发的只认 `main`，所以 fork 分支不要改名成 `main`），但 `pages.yml` 的定时任务每天在默认分支上跑一次；公开 fork 没开 Pages，fork 也删掉了它要读的 `frontend/lib/pro-demos/catalog.js`，所以它每天失败一次并发一封邮件。2026-12-20 已在公开 fork 上停用（`gh workflow disable pages.yml --repo xingfanxia/WeChatDataAnalysis`）；这个开关存在 GitHub 上，重建 fork 后要再执行一次。
- 浏览器下载的包带隔离属性，ad-hoc 签名会被 Gatekeeper 拦：`xattr -dr com.apple.quarantine "/Applications/WeChatDataAnalysis Fork.app"`。用 `gh release download` 下载的不带。

## 从已安装的上游应用搬数据

上游应用的数据在 `~/Library/Application Support/wechat-data-analysis-desktop/output/`（如果在它的设置里改过 output 目录，就以那里为准）。用 `cp -c` 走 APFS clone，十几 GB 也是瞬间完成、不额外占空间。上游目录只读，不要在里面改东西。

```bash
SRC="$HOME/Library/Application Support/wechat-data-analysis-desktop/output"
DST="$HOME/Library/Application Support/wechat-data-analysis-fork/output"

# 先退出 wuuud.app，避免它正在写的 -wal 文件和主库不一致
tools/fork/service.sh stop
mkdir -p "$DST/databases"
ls "$SRC/databases"                                   # 看账号目录名
cp -c -R "$SRC/databases/<账号目录>" "$DST/databases/"
cp -c "$SRC/account_keys.json" "$DST/"
tools/fork/service.sh start
```

- 账号目录里的 `_source.json` 记录了微信数据目录的位置，图片、语音等媒体靠它定位，整目录复制即可。
- `account_keys.json` 里是数据库和图片密钥，独立模式的同步要用它解密微信的线上库。
- 仓库里的 `output/`（开发时用的数据）也可以按同样的方式复制过去。

## 合并上游

```bash
git fetch upstream
git merge upstream/main
```

fork 改过的上游文件，合并时最容易冲突（都是小范围的闸门，冲突时保留两边：上游的新逻辑 + fork 的 `is_standalone()` / `FORK_STANDALONE` 分支）：

| 文件 | fork 改了什么 |
|---|---|
| `desktop/src/main.cjs` | 应用身份、端口、原生核心、私有 PKI、自动更新、开发模式 `uv run --no-sync` |
| `desktop/scripts/build-backend.cjs`、`desktop/scripts/dev.cjs`、`desktop/scripts/dev-backend.cjs` | 跳过原生核心、Xkey、wce_integrity 和源码运行时下载（`npm run dev:backend` 在独立模式下只起 `uv run --no-sync main.py`）；开发模式的 `WECHAT_TOOL_UI_ORIGINS` |
| `src/wechat_decrypt_tool/api.py`、`main.py`、`backend_entry.py` | 独立模式启动、fork 路由 |
| `native_core_telemetry.py`、`native_core_lease.py` | 遥测、许可证闸门 |
| `key_service.py`、`cdn_image_service.py`、`routers/chat_media.py` | 远程图片密钥、WxCDN 闸门 |
| `tests/test_chat_media_image_cache_upgrade.py`、`tests/test_image_key_workflow_weflow.py`、`tests/test_key_service_image_key_account_match.py` | 上游测试里走 WxCDN / 远程密钥的用例加了 fork 的开启条件，另加一个「未开启不连 WxCDN」的用例 |
| `frontend/components/SettingsDialog.vue`、`frontend/pages/ai.vue` 等 | AI 助手、访问控制界面 |
| `frontend/app.vue`、`SidebarRail.vue`、`SettingsDialog.vue`、`pages/sns.vue`、`pages/detection-result.vue`、`components/chat/ConversationPane.vue`、`ChatOverlays.vue`、`composables/chat/useChatEditing.js` | 去掉使用须知、升级/套餐/高级版入口、更新弹窗和自动弹出的提示框；修改/补录消息入口由 `frontend/lib/chat/local-editing.js` 的开关隐藏。fork 删掉的上游文件（`PlanWindow.vue`、`AdvancedFeaturesDialog.vue`、`DesktopUpdateDialog.vue`、`lib/pro-demos/`、`lib/wxcdn-card/` 等）合并时若上游有改动，继续删掉即可 |
| `pyproject.toml`、`uv.lock` | fork 新增依赖；冲突时以合并后的 `pyproject.toml` 为准重新 `uv lock` |
| `tests/conftest.py` | 引入 `tests/fork_test_policy.py`：fork 跑不了的上游测试按测试名跳过并写明原因。上游改名或删掉其中的测试时，收集阶段直接报错；标着「上游自己的测试与代码不一致」的几条，合并后看上游是否已修好，修好了就从清单里删掉 |

上游的 `desktop/package.json` fork 没改，fork 构建配置在 `desktop/electron-builder.fork.cjs` 里从它派生，所以上游打包配置的变化会自动带进来。

合并后：

```bash
uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra semantic-search-gpu
uv run --no-sync pytest tests -q
node --test desktop/tests/fork-standalone.test.cjs
```

再按 [network-audit.md](network-audit.md) 末尾的命令查一遍有没有新的外连。
