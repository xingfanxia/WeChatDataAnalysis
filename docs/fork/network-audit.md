# 外连审计（独立模式）

审计日期 2026-12-02，对象是后端 `src/`、桌面壳 `desktop/src` 与 `desktop/scripts`、前端 `frontend/`。

**结论**：独立模式（默认）下，后端启动和后台任务都不连外网；遥测、许可证租约、自动更新这三类回传上游的请求在代码里已经关掉，fork 的桌面构建也不带更新源。后端在本机跑了 4 分钟（其中 2.5 分钟模拟界面操作），没有连过任何外部地址，更没有连上游控制的主机。仍会连外网的，是打开聊天、朋友圈、公众号页面时去微信 CDN 取图，以及用户自己点的下载；这些保留，下面逐项列出。

## 核实方法

- **读代码**：搜 `requests` / `httpx` / `urllib` / `urlopen` / `socket` / `snapshot_download` 和所有 `https://` 字面量，逐个追到触发它的接口或启动钩子。
- **实测后端**：用仓库自带数据在 10496 端口起后端，`nettop -L 0 -m tcp -p <pid>`（按连接记录，短连接也能抓到）加每 0.5 秒一次 `lsof -nP -i -a -p <pid>`，共 240 秒：先空闲 45 秒，再用脚本按界面的方式调 150 秒接口（会话、消息、头像、联系人、搜索、收藏、公众号、朋友圈时间线、年度总结、实时状态，以及带 `fetch_remote=true` 的「尝试加载大图」），最后空闲约 45 秒。
- **对照组**：同一后端请求 `/api/chat/media/proxy_image` 去取两个微信 CDN 地址，观测脚本记下了两个外部 IP，说明这套观测能抓到外连。
- **实测桌面版**：打包出来的应用启动后，对主进程、GPU、网络服务、渲染进程和后端各采样 30 秒，只有本机回环连接。
- 观测脚本和原始记录在 `scratch/scripts/desktop-packaging/`、`scratch/logs/desktop-packaging/netobs*/`，已被 git 忽略。

## 回传上游、或连上游合作方服务器的请求

| 去向 | 发送什么 | 什么时候发 | 独立模式下 | 代码位置与处理 |
|---|---|---|---|---|
| `license.fqyw.love/v1/events`（产品遥测） | 设备凭据作 Bearer，事件 ID、事件类型（打开应用、打开数据库、会话列表、消息页、搜索、导出开始/完成/失败）、时间 | 拿到许可证租约后由后台线程批量发送 | **不发**：`record_product_event` / `configure_product_telemetry` 直接返回，不排队、不起线程；真正发请求的 `_post_events` 也会拒绝 | `native_core_telemetry.py`（本次加闸） |
| `license.fqyw.love/v1/leases`（许可证/租约/会员） | 设备 ID、构建 ID、启动随机数、设备证明、请求的功能位、设备凭据 | 闭源核心拒绝某项功能时续租；每小时心跳 | **不发**：没有闭源核心就走不到这里；唯一发请求的 `_post_json` 在独立模式下也直接报错 | `native_core_lease.py`（本次加闸） |
| GitHub Releases `LifeArchiveProject/WeChatDataAnalysis`（electron-updater 更新源） | 版本检查和下载安装包 | 打包版启动 3 秒后自动检查，托盘和设置里也能手动检查 | **关闭**：主进程 `isAutoUpdateEnabled()` 在独立模式下恒为 false；fork 构建配置 `publish: null`，包里没有 `app-update.yml` | `desktop/src/main.cjs`、`desktop/electron-builder.fork.cjs` |
| `dl.fqyw.love/desktop-updates/...`（「高级版」过渡更新） | 用浏览器打开下载地址 | 2.10.1 打包版检查更新时 | **关闭**：同样在 `isAutoUpdateEnabled()` 之后 | `desktop/src/main.cjs` `getTransitionUpdateInfo` |
| GitHub Releases 上游源码运行时（闭源原生核心） | 用 curl 下载 `wechatdataanalysis-macos-source-runtime-arm64-*.tar.gz` | 源码开发模式启动时（`npm run dev`、直接 `electron .`） | **不下载**：`dev.cjs` 和 `main.cjs` 在独立模式下跳过 `ensureSourceNativeCore` 及原生核心校验 | `desktop/scripts/dev.cjs`、`desktop/src/main.cjs` |
| 本机钥匙串（不是网络） | 把上游私有 PKI 根证书装进用户钥匙串并设为代码签名信任 | 上游 macOS 打包版每次启动 | **不装**：独立模式跳过 `ensureMacosPrivatePkiTrust` | `desktop/src/main.cjs` |
| `wxcdn.c3o.re`（付费 WxCDN） | `POST /token` 上传账号目录名和微信的 `global_config`、`global_config.crc` 两个文件；`/download` 带 fileid，本地解不开时还会把图片 AES 密钥发给服务端 | 上游的套餐窗口打开或连接时；设置里打开「自动获取原图」后；上游还会在点「尝试加载大图」时自动走它 | **只在用户明确启用后**：fork 界面已去掉套餐窗口，只留设置里的「自动获取原图」开关（默认关）；「尝试加载大图」只有在开了这个开关，或以前在套餐窗口连接过账号时才会连 WxCDN，否则只找本地 | `cdn_image_service.standalone_implicit_download_allowed`、`routers/chat_media.py`（本次加闸）；客户端代码原样保留 |
| `view.free.c3o.re/api/key`（远程图片密钥解析，WxCDN 同一家） | 上传账号目录名和 `global_config`、`global_config.crc` | 「获取图片密钥」时本地派生和验真都失败后的最后一步 | **默认关**：要设 `WECHAT_TOOL_ALLOW_REMOTE_IMAGE_KEY=1` 才会发；否则报错并说明原因 | `key_service.fetch_and_save_remote_keys`（本次加闸） |
| `wuuud.com`（官网）、`t.me/...`（开发者联系方式） | 无，系统浏览器打开链接 | 上游在侧栏「Pro」和套餐/高级版弹窗里放了这些链接 | **已去掉**：fork 前端删了这些入口和 `lib/developer-support.js` | — |
| `dl.fqyw.love`、`wuuud.com/changelog`（发版工具） | 上游发版 | 只在上游维护者运行 `tools/publish-desktop-release.py` 时 | fork 不用 | `tools/publish-desktop-release.py` |

前端没有单独轮询上游的更新弹窗。fork 前端已删掉更新弹窗、设置里的「更新」栏和 `useDesktopUpdate.js`（它原本只通过桌面 IPC 调主进程）。

## 保留的外部请求（不是上游）

**打开页面就会自动发生**（不用点）：

| 去向 | 触发 | 说明 |
|---|---|---|
| 联系人头像 URL（通常是 `*.qlogo.cn`） | `/api/chat/avatar`：`head_image.db` 里没有头像、且缓存缺失或超过 7 天时 | 带浏览器 UA，失败时换几种伪造的 Referer 重试（`servicewechat.com`、`wx.qq.com`、`mp.weixin.qq.com`、`www.baidu.com`，这些只是请求头，不是去向）。`WECHAT_TOOL_AVATAR_CACHE_ENABLED=0` 可整体关掉远程头像 |
| `*.qpic.cn`、`*.qlogo.cn`、`*.tc.qq.com` | `/api/chat/media/proxy_image`：链接卡片、引用、合并转发、朋友圈、年度总结里的图片 | 只允许这几个域名 |
| 朋友圈 CDN（`*.qpic.cn`、`*.qlogo.cn`、`*.tc.qq.com`、`*.video.qq.com`，境外账号的 `*.c2c.wechat.com`、`*.hk.wechat.com`；`snsvideo.c2c.wechat.com` 改连 `socwxsns.video.qq.com`） | `/api/sns/media` 本地缓存没命中（朋友圈页面，以及 agent 工具 `wechat_get_moment_image` 不带 `local_only` 时）；`/api/sns/video_remote` 悬停实况图或点开视频；朋友圈导出（图片、视频、实况视频） | URL 里带帖子 XML 中的 CDN token。只允许这几个域名后缀（`sns_media.is_allowed_sns_media_host`），经 `safe_fetch` 发出：只连公网地址，跟随重定向时每一跳都重新检查地址和域名。视频边收边写临时文件（上限 2 GB）；浏览器断开或导出取消后，下载在下一个数据块停止 |
| 表情 CDN（朋友圈评论里的表情多在 `wxapp.tc.qq.com`、`vweixinf.tc.qq.com`、`snsvideo.c2c.wechat.com`，http） | `/api/chat/media/emoji` 本地文件缺失或解不开：聊天里的表情，以及朋友圈页面上评论里的表情（按 md5 先找本地，再用帖子 XML 里的地址） | 经 `safe_fetch` |
| 公众号图片（任意 URL） | `/api/biz/proxy_image`：打开公众号页面 | 见文末附带发现 |
| 分享文章所在站点（多为 `mp.weixin.qq.com`） | `/api/sns/article_thumb`：朋友圈里没有缩略图的文章 | |
| **任意第三方网站** | `/api/chat/media/favicon`：聊天里的链接卡片 | 先请求完整的分享链接（含查询参数），再取 `/favicon.ico`。滚动经过链接卡片时，对方站点就能看到你的 IP |
| `webrd01.is.autonavi.com`（高德地图瓦片） | 浏览器直接加载：聊天里的位置消息 | 瓦片坐标能大致看出分享的位置 |
| 非 qpic/qlogo 的缩略图、视频封面、远程表情 | 浏览器直接加载 | 不经后端代理 |

**用户主动触发**：

| 去向 | 触发 |
|---|---|
| `huggingface.co` 或 `hf-mirror.com` | 设置或解密页里点下载语音转写模型，或在「设置 → 语义搜索」里点下载嵌入模型；不带本地 HF 凭据 |
| `files.pythonhosted.org`、`download*.pytorch.org` | Qwen GPU 运行时，只支持 Windows + NVIDIA，这台 Mac 上不会出现 |
| 链接、表情、远程缩略图所在主机 | 导出时勾选「下载远程媒体」（默认关）；点击下载表情 |
| `uri.amap.com`、`channels.weixin.qq.com`、`mp.weixin.qq.com`、`github.com/recarto404`、`sqlitebrowser.org` | 点击链接，用系统浏览器打开 |

**开发和构建时**（不是应用运行时）：`npm ci` 访问 npm 源；Electron 和 ffmpeg-static 的安装脚本从 GitHub 下载各自的开源二进制；electron-builder 下载 Electron 压缩包和图标包；`uv sync` 访问 PyPI。都不碰上游的仓库和服务器。

## 实测记录

| 项目 | 结果 |
|---|---|
| 后端（源码，独立模式，真实数据），240 秒，nettop 784 行、lsof 431 次采样 | 外部地址 0 个，上游主机 0 个 |
| 期间调用的接口 | 会话列表 43 次，消息、头像各 344 次；「尝试加载大图」（`fetch_remote=true`）14 次，本地找到 11 张，另外 3 张本地没有，返回 404，没有连 WxCDN；其余接口各 43 次 |
| 对照组：`proxy_image` 两个微信 CDN 地址，25 秒 | 记录到 2 个外部 IP（微信 CDN），说明观测有效 |
| 打包的桌面版：主进程、GPU、网络服务、渲染、后端各 30 秒 | 外部地址 0 个（网络服务进程 78 行，全是本机回环） |

上游主机解析到的 IP（`dl.fqyw.love`、`wuuud.com`、`wxcdn.c3o.re`、`view.free.c3o.re`、GitHub 各域名）都没出现在记录里。`license.fqyw.love` 当时解析不到地址，只能靠代码闸门保证，所以测试里专门断言了「不会建立连接」（`tests/test_fork_network_gates.py`）。

**没覆盖到的**：头像远程回退这次没被触发，因为本机的 `head_image.db` 都有头像；朋友圈远程媒体也没触发，因为驱动脚本没拿到相对路径的朋友圈媒体地址。这两项的去向来自读代码，都是微信 CDN。WxCDN 套餐窗口和「获取图片密钥」都是用户手动操作，没有实测，由单元测试覆盖。

## 以后合并上游时怎么复查

```bash
grep -rnoE "https?://[A-Za-z0-9.-]*(fqyw|wuuud|c3o\.re|lifearchive)[A-Za-z0-9./_-]*" \
  --exclude-dir=node_modules --exclude-dir=.nuxt --exclude-dir=.output --exclude-dir=output --exclude-dir=scratch .
uv run --no-sync pytest tests/test_fork_network_gates.py
node --test desktop/tests/fork-standalone.test.cjs
```

有新的域名或新的发请求代码时，按上面的表补一行，并确认独立模式下有闸门。

## 附带发现（不在本次范围，未修）

- `/api/biz/proxy_image` 不检查协议和主机，`urllib` 连 `file://` 也接受，等于能读本机文件、访问本机或局域网地址。现在靠访问控制挡住非本机来源。
- `/api/sns/article_thumb` 只检查是不是 `http` 开头，同样能访问本机和局域网地址。
- ~~`proxy_image`、`favicon`、表情下载跟随重定向后都不再检查目标主机。~~ 已改：三者都经 `safe_fetch`，每一跳都检查。
