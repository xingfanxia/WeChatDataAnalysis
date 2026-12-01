# Fork 说明

这是 `LifeArchiveProject/WeChatDataAnalysis` 的私有 fork，自用。和上游的区别：

1. **不依赖上游的闭源原生核心**（独立模式，默认开启）。
2. **MCP 服务**：任何 MCP 客户端（Claude Code、Codex、Cursor 等）可以读聊天记录、朋友圈、收藏等。
3. **内置 AI 助手**：在应用里对聊天记录提问、总结，回答标注出自哪条消息。

各部分的细节文档在本目录下，由实现它的改动一并维护。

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
- 工具通过 `InternalApi` 在进程内调用后端已有接口，复用上游的消息解析，不重复读库。
- 工具返回的每条消息带引用标记 `[[msg:<会话 username>|<消息 id>]]`，前端把它渲染成可点击的出处。

## 访问控制

聊天记录是隐私数据，接口默认只监听本机。

- `/mcp` 和来自非本机的所有 `/api` 请求必须带 API Token（`Authorization: Bearer <token>`，也接受 `X-MCP-Token`）。
- Token 首次启动时生成，存在 `output/agent_access.json`（权限 0600）；可用环境变量 `WECHAT_TOOL_MCP_TOKEN` 指定。
- 本机网页界面不需要 Token，但请求的 `Origin` 和 `Host` 必须是本机地址，防止其他网站通过浏览器读取本机接口。
- 局域网访问默认关闭，需在设置里手动开启。

## 做不了的部分

上游高级版里依赖「独立登录微信账号」的在线功能（发消息、朋友圈互动、群管理、加好友、红包转账、内容搜索、视频号、小程序、定时群发等）需要一套微信协议客户端，本 fork 不做。修改和补录本地消息需要直接写微信的加密库，有损坏数据的风险，也不在当前范围内。

## 运行

见仓库根目录 `AGENTS.md` 的 Working here。
