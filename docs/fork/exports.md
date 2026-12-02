# 导出（独立模式）

独立模式下，界面里的所有导出都能用：聊天记录、朋友圈、联系人、收藏、好友验证、小程序、视频号直播、转账与红包、服务号记录、账号数据归档。导出的文件**不带上游的完整性签名**（下文叫「未封签」），内容和上游导出一致。

## 为什么要改

上游给每个导出加了一层「完整性保护」，靠两个闭源组件：

- `wce_integrity` 扩展模块（仓库里只有 Windows 的 `wce_integrity.pyd`）：提供各类导出的样式表、HTML 离线查看器的运行时、每个文件的哈希清单和签名。
- 闭源原生核心：给清单再加一层 WES1/WES2 封签，以及 WEC1 整包加密。

独立模式不带这两样，所以改动前所有导出一开始就报「导出完整性组件初始化失败」。fork 没有去模拟它们，而是在独立模式下跳过封签这一步，直接写普通文件。

## 「未封签」是什么意思

- 不生成任何封签文件：ZIP 里没有 `_integrity/`、`assets/_wce/`；单文件导出旁边没有 `*.wce`、`*.wce.sig`、`*.manifest.json`、`*.signature.wes`。
- 单文件导出（联系人、记录）的接口返回 `sealStatus: "unsealed"`，`authoritativeSealFormat` 也是 `"unsealed"`，各个 `integrity*Path` 字段为空。
- 浏览器端联系人导出调用的 `/api/chat/contacts/export/seal` 返回 `{"status":"success","sealStatus":"unsealed"}`，页面直接写原文件，不再写附带文件。
- HTML 页面里没有上游的校验脚本、`data-wce-sri` 属性和页脚署名。
- 后果：文件被改过无法从签名上看出来。这是自用备份，不需要这层保护。导入账号归档时，没有 `_integrity/manifest.wce` 就不做逐文件哈希核对（ZIP 自带的 CRC 仍会发现损坏）。

加密导出（WEC1）依赖闭源原生核心，独立模式不支持：带 `encrypt: true` 的请求返回 400，说明原因。界面本来就没有加密选项。

## 能导出什么

| 内容 | 格式 | 产物 |
|---|---|---|
| 聊天记录 | HTML / JSON / TXT / Excel | ZIP，或可持续更新的增量目录 |
| 朋友圈 | HTML / JSON / TXT / Excel | ZIP，或增量目录 |
| 收藏 | HTML / JSON / TXT / Excel | ZIP（走聊天记录的导出管线） |
| 联系人 | HTML / JSON / TXT / Excel / CSV | 单个文件（后端写，或浏览器直接写） |
| 好友验证、小程序、视频号直播、转账与红包、服务号记录 | HTML / JSON / TXT / Excel | 单个文件 |
| 账号数据归档 | ZIP | 数据库和资源文件原样打包 |

## HTML 怎么显示

- **聊天记录**：页面结构沿用上游的开源模板。样式取自应用自己构建出的界面样式（`frontend/.output/public/_nuxt/` 下的 `entry.*.css` 和聊天页的样式块，服务模式和桌面版通过 `WECHAT_TOOL_UI_DIR` 指向它），再加 fork 补的一份导出专用样式。查看器脚本是 fork 自己写的，支持：分页加载更早的消息、搜索（会先加载全部分页）、按日期定位、按消息类型筛选、会话列表搜索、语音播放、合并聊天记录弹窗、增量目录的公共会话目录。从 `file://` 直接打开即可。
- 没有构建界面（例如只跑了后端、没跑 `service.sh build-ui`）时，聊天 HTML 只有 fork 的补充样式，气泡等样式会缺失，`report.json` 的 `errors` 里会记一条 `WARN: built UI ...`。
- **朋友圈**：同样用界面样式加 fork 补充样式，写成 `assets/sns.css`，页面不带脚本。
- **联系人、各类记录**：单个 HTML 文件，样式内嵌。联系人的样式来自上游早先开源的版本，记录页的样式是 fork 写的。

增量目录在 HTML 格式下的配置里多了一项 `htmlRuntime: fork-standalone-1`。用上游应用建的 HTML 增量目录，查看器和分页文件格式都不同，fork 继续往里追加会报「导出格式或筛选配置与该增量目录不一致」，选新目录或重置基线后完整重建即可。

## 媒体

- 只用本机已有的文件（解密库、`resource/`、微信的本地缓存）。导出不调用 WxCDN，也不受「自动获取原图」开关影响。
- 本地没有原文件时页面里留占位：聊天记录显示消息原有的文字（如「[视频]」），图片加载失败显示「[图片] 未能加载」，合并聊天记录弹窗里显示「未导出」，朋友圈显示「图片未导出 / 视频未导出」。缺失数量在任务进度的 `mediaMissing`，明细在聊天记录 ZIP 的 `report.json` → `missingMedia`。
- 仍会连外网的情况，和[外连审计](network-audit.md)里一致：勾选「下载远程媒体」（默认关）时下载链接缩略图等；朋友圈导出和朋友圈页面一样，本地缓存没有时从朋友圈 CDN 取图；导出的 HTML 里，本地缺失而消息自带 `http(s)` 地址的表情或缩略图，打开页面时由浏览器直接加载。
- 境外注册账号的朋友圈媒体在 `*.c2c.wechat.com`（图片 `mmsns.`，视频、视频封面、实况 `snsvideo.`）和少量 `*.hk.wechat.com` 上。它们是腾讯同一套 CDN 的境外域名（`mmsns.c2c.wechat.com` 是 `mmsns.qpic.cn` 的别名，`snsvideo.c2c.wechat.com` 是 `socwxsns.video.qq.com` 的别名），取图、解密、缓存和 `*.qpic.cn` 完全一样，朋友圈页面和导出都能显示。`snsvideo.c2c.wechat.com` 的 HTTPS 证书不含这个名字，所以和 `vweixinf.tc.qq.com` 一样改连 `socwxsns.video.qq.com`（`sns_media._SNS_CDN_TLS_HOST_ALIASES`）。2026-12-02 抽样：缩略图 39/40、原图 38/40、视频封面 29/30、视频 10/10、实况 9/10 成功，失败的是 CDN 返回 404/400 的失效链接，与 `*.qpic.cn` 抽样的失败率相当。
- 朋友圈视频超过 200 MB 不下载（所有主机一样），页面报错、导出里显示「视频未导出」。

## 文件写到哪里

- 界面（浏览器）：ZIP 先由后端生成在 `output/exports/<账号>/`，再由浏览器写进你选的目录；增量目录由浏览器按变更清单逐个下载后调用 `commit`。
- 桌面版，或请求里给了 `output_dir`：直接写进所选目录。
- 联系人、各类记录：写进所选目录（必填）。
- 账号数据归档：默认 `output/exports/<账号>/`，也可指定目录。
- 给 agent 的导出工具（`wechat_start_export`）是另一条路，由 `agent_api/tools/actions.py` 自己写到 `output/agent_exports/<导出 id>/`，不走这里的管线。

## 账号归档和 agent

归档里有数据库和密钥相关文件（如 `_media_keys.json`），只给本机界面用：

- MCP 工具里没有归档工具，agent 工具调用的接口也不包括 `/api/account/archive_export`。
- API Token 只对 `/mcp` 有效：带 Token 从非本机地址访问归档接口一律 403（见 [agent-access.md](agent-access.md)）。
- 本机进程不靠 Token 区分，和界面一样能调这个接口，这是 agent-access 里写明的信任假设。

## 代码位置

- `src/wechat_decrypt_tool/standalone_export/`：`sealing_enabled()` 开关、加密拒绝、未封签的返回字段，fork 的样式（`styles.py`）和聊天查看器脚本（`chat_runtime.py`）。
- 跳过封签的地方都是一行判断调用上面的开关：`export_integrity.py`、`native_core_export.py`、`chat_export_service.py`、`sns_export_service.py`、`chat_incremental_export.py`、`routers/record_export.py`、`routers/chat_contacts.py`（导出相关函数）、`routers/account_archive_export.py`，以及 `frontend/pages/contacts.vue` 的浏览器写文件函数。
- 在独立模式下误调闭源组件会直接报错（`load_wce_integrity_native`、`seal_export_manifest` 在独立模式下拒绝执行）。
- 测试：`tests/test_fork_exports.py`。每个用例都让 `wce_integrity` 无法导入、把闭源组件和原生核心的入口换成「一调用就失败」，并拦截外连。设 `WECHAT_TOOL_STANDALONE=0` 时恢复上游的封签行为，上游原有的封签测试就在这个模式下跑；它们要用上游只有 Windows 版的 `wce_integrity`，在 macOS 上按 `tests/fork_test_policy.py` 跳过。
