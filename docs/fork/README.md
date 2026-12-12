# Fork 说明

这是 `LifeArchiveProject/WeChatDataAnalysis` 的 fork，自用。源码同时推到公开 fork `xingfanxia/WeChatDataAnalysis`，安装包只放在私有仓库的 release（见 [running.md](running.md) 的「发布」）。和上游的区别：

1. **不依赖上游的闭源原生核心**（独立模式，默认开启）。
2. **MCP 服务**：任何 MCP 客户端（Claude Code、Codex、Cursor 等）可以读聊天记录、朋友圈、收藏等，看聊天和朋友圈里的图片，读聊天里发的文件。
3. **内置 AI 助手**：在应用里对聊天记录提问、总结，回答标注出自哪条消息。

各部分的细节文档，由实现它的改动一并维护：

| 文档 | 内容 |
|---|---|
| [standalone-sync.md](standalone-sync.md) | 实时同步：解密线上库、保留微信删掉的消息、搜索索引跟随、等新消息 |
| [agent-access.md](agent-access.md) | MCP 接入各客户端、令牌、访问规则、工具清单 |
| [agent-skill.md](agent-skill.md) | 给 AI agent 的使用指南（MCP 资源和提示词提供的就是它） |
| [ai-assistant.md](ai-assistant.md) | 内置 AI 助手：服务商配置、哪些内容会离开本机、出处、任务 |
| [semantic-search.md](semantic-search.md) | 本地语义搜索：模型、索引、成本 |
| [voice-transcription.md](voice-transcription.md) | 语音转文字：Apple GPU 模型、各模型实测对比、给服务装依赖、跑完积压语音、换模型时的缓存 |
| [insights.md](insights.md) | 联系人和群的整理、排行、变化、通话、朋友圈互动 |
| [exports.md](exports.md) | 导出在独立模式下的行为（不封签）；账号归档带什么、可选带上微信目录里的媒体 |
| [local-edits.md](local-edits.md) | 撤回消息的原文显示、只在本应用生效的修改/隐藏/备注/补录，以及写回微信的副本实验 |
| [send-message.md](send-message.md) | 代发消息的试验结果、限制和审查结论（没有做成功能） |
| [network-audit.md](network-audit.md) | 外连清单，哪些在独立模式下被关掉 |
| [running.md](running.md) | 运行方式、搬数据、合并上游 |

## 为什么要独立模式

上游源码在启动时强制校验闭源组件 `libwechatdb_client.dylib` 和 `wechatdb_broker`，缺少就拒绝启动；这些组件带签名、45 天过期，实时读取和会员功能都在里面。

实测（2026-12-02）：跳过启动校验后，会话、消息、搜索、联系人、朋友圈、收藏、转账红包、小程序、服务号、年度总结等读取接口全部走已解密的 sqlite，功能正常。闭源核心只承担「实时读取」和会员功能。

独立模式的做法：

- `standalone.is_standalone()` 为真时不加载闭源核心（环境变量 `WECHAT_TOOL_STANDALONE=0` 可关）。
- `standalone_sync/` 用账号的数据库密钥直接解密微信的线上加密库（含 WAL），把 `output/databases/<账号>/` 下的解密库保持最新。解密用仓库自带的纯 Python 实现（`wechat_decrypt.py`）。
- 数据库密钥来自 `output/account_keys.json`。

## 架构

```
MCP 客户端 ──► /mcp ─────────┐
                             ├─► agent_api（工具注册表）──► InternalApi ──► 本后端已有的 /api/... 处理函数 ──► 解密后的 sqlite
应用内 AI 助手 ──► /api/ai ──┘                                                                              ▲
                                                                              standalone_sync ──────────────┘
                                                                              （读微信线上加密库，只读）
```

- 工具只定义一次，放在 `agent_api/tools/`，MCP 和 AI 助手共用。
- 工具通过 `InternalApi` 在进程内调用后端已有接口，复用上游的消息解析，不重复读库。读文件的工具例外：文件的位置由服务端按消息记录找出（`agent_api/local_files.py`），文字在子进程里提取（`agent_api/file_text.py`），规则见 [agent-access.md](agent-access.md)「看图和读文件」。
- 工具返回的每条消息带引用标记 `[[msg:<会话 username>|<消息 id>]]`，前端把它渲染成可点击的出处。

## 访问控制

聊天记录是隐私数据，接口只监听本机。上游原本没有任何鉴权，且跨域设置为允许任意来源。

- **API Token 只能用于 `/mcp`**（`Authorization: Bearer <token>`，也接受 `X-MCP-Token`）。它不能读原始密钥、改设置、导入数据或触发桌面操作。
- Token 首次启动时生成，存在 `output/agent_access.json`（创建时即为 0600）；可用环境变量 `WECHAT_TOOL_MCP_TOKEN` 指定。
- **非本机的请求只能访问 `/mcp`**，且必须带 Token；其余 `/api` 一律拒绝，即使进程被绑到了 `0.0.0.0`。
- 本机网页界面不需要 Token，但每个请求都要来自可信的界面：`Host` 与服务地址一致；带 `Origin` 时必须精确匹配；`Sec-Fetch-Site` 为跨站的请求（包括图片、导航、SSE 这类不受 CORS 约束的）一律拒绝。
- 进程内的工具调用用 ASGI scope 标记识别，网络请求无法伪造。
- 给 agent 的导出工具不含账号归档（整个账号的全部解密库，见 [exports.md](exports.md)），导出目录由服务端生成。
- 工具不接受网址和本机路径：看图、读文件都按服务端从数据库解析出的记录找，在微信账号目录里按目录描述符逐级打开（不跟随符号链接），文件要和消息记录的校验和一致；消息引用必须属于它写明的会话，本应用里隐藏的消息不给工具读。只有看朋友圈图片的工具会联网（本机没有缓存时向朋友圈 CDN 的域名白名单取图，可用 `local_only` 关掉）；看聊天和收藏里的图片只用本机文件。文件正文在受限的子进程里解析（无网络、不能写文件、最小环境变量、内存和时间上限）。内置助手默认拿不到读文件正文的工具，要在 AI 设置里单独打开。

**信任假设**：同一系统账号下的本机进程、以及有权读取页面内容的浏览器扩展，可以像界面一样读到数据。这一点不设防。

**远程 agent 怎么接**：不提供局域网模式。远程访问走你自己开的、**只转发 `/mcp`** 的加密入口（`tailscale serve --set-path /mcp`、反向代理只放行 `/mcp`），并在设置里把入口域名加入「`/mcp` 额外允许的 Host」。带转发头的请求只能访问 `/mcp`。注意 `ssh -L` 这类整端口转发不在此列：它到达时就是本机请求，等于把完整的本机界面交给能用这条隧道的人。配置示例见 [agent-access.md](agent-access.md)。

设计经过两轮独立评审（2026-12-02，第二轮对着实现后的代码）。第二轮补上的主要是：后端代抓网址的接口统一限制目标和返回类型、MCP 看图工具不使用消息里的地址、跨站请求一律拒绝、会启动操作的 GET 只接受同源请求。原方案是「Token 可访问全部远程接口 + 局域网模式用 Cookie 登录」，评审指出：同一枚 Token 能通过 REST 接口读到数据库密钥、能让导出写到任意目录；明文局域网会暴露 Token 和 Cookie。因此收窄为上面的规则，局域网界面模式不做。以后要做局域网界面，前提是 HTTPS 和独立的短期会话。

## 聊天窗口里的合并转发

合并转发的浮窗和上游的不同（2026-12-03）：

- 窗口拿到的是消息里存的记录原文（`agent_api/stored_record.py`）。上游先把整条消息反转义、删掉 CDATA 标记、取到第一个 `</recorditem>` 为止，引用消息里自带的 XML 声明、被引用的另一段合并转发、文字里转义的 `<` 会让窗口显示「没有可显示的聊天记录」（实测 298 条里 22 条），像标签的文字会被当成标签吞掉。
- 记录里指向 XML 不允许的字符的字符引用显示成「�」，不再让整条记录读不出来。
- 文件显示成文件卡片（名字、大小），不再当图片、语音或（带网址时）链接显示。
- 嵌套的聊天记录按 server id 打开原消息时，在本应用里隐藏的原消息当作没找到。
- 每条都显示发送者名字，和微信自己的聊天记录页一样；上游只在群聊的转发记录里显示。

MCP 工具只给窗口显示的内容，规则见 [agent-access.md](agent-access.md)「看图和读文件」。导出用的是同一份记录，HTML 查看器按窗口的读法列条目，见 [exports.md](exports.md)「合并转发」。

## 做不了的部分

上游高级版里依赖「独立登录微信账号」的在线功能（发消息、朋友圈互动、群管理、加好友、红包转账、内容搜索、视频号、小程序、定时群发等）需要一套微信协议客户端，本 fork 不做。修改和补录消息只做成本应用内的覆盖层（[local-edits.md](local-edits.md)），不写微信的加密库：写回只在一次性副本上做过实验，官方客户端是否接受没有验证，对真实账号写回不在当前范围内。

## 运行

- 日常使用（后台服务 + 浏览器，或桌面应用）、搬数据、合并上游：[running.md](running.md)。
- 外连情况、哪些请求在独立模式下被关掉：[network-audit.md](network-audit.md)。
- 开发：见仓库根目录 `AGENTS.md` 的 Working here。
