# 用 MCP 接入 AI 客户端

后端在 `/mcp` 提供 MCP 服务（Streamable HTTP），Claude Code、Codex、Cursor 等任何 MCP 客户端都能用它读你的聊天记录、联系人、群、朋友圈、收藏和转账红包。只能启动命令、不能连网址的客户端，用仓库根目录的 `mcp_stdio.py`。

工具定义在 `src/wechat_decrypt_tool/agent_api/tools/`，MCP 和应用内 AI 助手共用同一套。给 agent 看的使用说明是 [`agent-skill.md`](agent-skill.md)，MCP 里以资源 `wechat://guide` 和提示词 `wechat_guide` 提供。

## 地址和令牌

- MCP 地址：`http://127.0.0.1:<端口>/mcp`。fork 的后台服务和桌面版默认端口 10400（10392 是上游安装版的，与本 fork 无关）；开发时是你启动后端用的 `WECHAT_TOOL_PORT`。下面的例子都用 10400。
- 访问令牌：首次启动时生成，存在输出目录的 `agent_access.json`（创建时即为 0600）。在应用「设置 → 接口与 MCP」里查看、复制、重新生成。设了环境变量 `WECHAT_TOOL_MCP_TOKEN` 时以它为准，界面里不能重新生成。
- 请求时带 `Authorization: Bearer <令牌>`，也接受 `X-MCP-Token: <令牌>`。不接受放在网址参数里。
- 令牌**只能用于 `/mcp`**。它不能访问其余 `/api` 接口：读不到密钥、改不了设置、触发不了导入或桌面操作。
- 重新生成令牌后，已经配置好的客户端都要换成新令牌。

「设置 → 接口与 MCP」里有下面这些配置的现成片段，复制时会带上真实令牌。

## 各客户端怎么接

### Claude Code

```bash
claude mcp add --transport http wechat http://127.0.0.1:10400/mcp --header "Authorization: Bearer <令牌>"
```

默认写在当前项目的本地范围；要在所有项目里用，加 `--scope user`。

### Codex

```bash
export WECHAT_MCP_TOKEN=<令牌>
codex mcp add wechat --url http://127.0.0.1:10400/mcp --bearer-token-env-var WECHAT_MCP_TOKEN
```

等价的 `~/.codex/config.toml`：

```toml
[mcp_servers.wechat]
url = "http://127.0.0.1:10400/mcp"
bearer_token_env_var = "WECHAT_MCP_TOKEN"
```

### Cursor 和其他支持网址的客户端

```json
{
  "mcpServers": {
    "wechat": {
      "url": "http://127.0.0.1:10400/mcp",
      "headers": { "Authorization": "Bearer <令牌>" }
    }
  }
}
```

### 只能启动命令的客户端（stdio）

```json
{
  "mcpServers": {
    "wechat": {
      "command": "uv",
      "args": ["run", "--directory", "<仓库路径>", "--no-sync", "python", "mcp_stdio.py", "--output-dir", "<应用的 output 目录>"]
    }
  }
}
```

stdio 模式在客户端启动的进程里直接读输出目录，不经过网络，所以不需要令牌：能启动这个命令的人本来就能读这些文件。它不跑同步任务，数据新旧取决于正在运行的应用。`--output-dir` 要指向应用实际用的输出目录（后台服务默认是 `~/Library/Application Support/wechat-data-analysis-fork/output`），设置页给出的片段已经填好；不传时用仓库的 `output/`。

## 访问规则

聊天记录是隐私数据，后端只监听本机。规则在 `src/wechat_decrypt_tool/access_control.py`：

- **`/mcp`**：每个请求都要令牌，本机也一样。`Host` 必须是 `127.0.0.1`、`localhost`、`[::1]` 或「额外允许的 Host」里的名字；带 `Origin` 时必须是本服务自己的地址或开发白名单里的地址（`null` 一律拒绝），否则令牌正确也拒绝。
- **其余所有路径（`/api`、界面、`/docs`）**：只给本机的界面用，不需要令牌，但每个请求都要像是来自本应用：
  - 对方地址是本机回环地址；来自其他机器的请求一律 403，带令牌也不行，进程被绑到 `0.0.0.0` 时也一样。
  - `Host` 必须是回环名字加上实际服务端口。
  - 带 `Origin` 时必须与服务地址完全一致，或在 `WECHAT_TOOL_UI_ORIGINS` 白名单里。
  - `Sec-Fetch-Site` 为 `cross-site` 或 `same-site` 的请求拒绝（白名单来源除外）。图片、页面跳转、SSE 这类不走 CORS 预检的请求也受这条约束。
  - 跨域（CORS）只对白名单来源开放；上游原来的「任意来源 + 携带凭据」已去掉。
- `/api/` 的响应带 `Cross-Origin-Resource-Policy: same-origin`，聊天和朋友圈媒体的缓存头由 `public` 改为 `private`。
- 进程内的工具调用（MCP 工具、AI 助手）通过 ASGI scope 标记识别，网络请求无法伪造。
- 导出工具不碰账号归档（里面有密钥文件），也不接受调用方指定的目录。

**信任假设**：不带 `Origin`、也不带 `Sec-Fetch-*` 头的本机请求（命令行工具、桌面壳的主进程、本机脚本）会被当作界面放行。也就是说，同一系统账号下的本机进程，以及有权读取页面内容的浏览器扩展，都能像界面一样读到数据。这一点不设防；要防的是其他网站借浏览器读本机接口。

## 远程 agent

没有局域网模式。另一台机器上的 agent 要用，就自己开一条加密隧道到本机端口，只暴露 `/mcp`：

- `tailscale serve`、cloudflared：把隧道的域名加进「设置 → 接口与 MCP → /mcp 额外允许的 Host」（也可以用环境变量 `WECHAT_TOOL_MCP_ALLOWED_HOSTS`，逗号分隔），客户端用隧道地址加 `/mcp`，照常带令牌。
- `ssh -L 10400:127.0.0.1:10400 <这台电脑>`：远端用 `http://127.0.0.1:10400/mcp`，不用加 Host。

这个设置只对 `/mcp` 生效，不会让隧道访问其余接口。

## 开发时

- 前端开发服务器（如 `localhost:3034`）直连后端时，后端要设 `WECHAT_TOOL_UI_ORIGINS=http://localhost:3034,http://127.0.0.1:3034`，否则浏览器请求会被拒。
- 因为 `Cross-Origin-Resource-Policy: same-origin`，跨端口开发时图片等媒体不会显示。需要看媒体时，让前端走 Nuxt 的 `/api` 代理（启动 Nuxt 时设 `WECHAT_TOOL_PORT=<后端端口>`，不设 `NUXT_PUBLIC_API_BASE`）；如果请求仍被拒（代理转发了浏览器的 `Origin`），同样把前端地址加进白名单。
- 默认只返回给模型看的紧凑文本。要在 MCP 结果里附带结构化数据（`structuredContent`），设 `WECHAT_TOOL_MCP_STRUCTURED=1`。有些客户端会把结构化数据整个塞给模型，所以默认关闭。
- 接口文档（Swagger）：`http://127.0.0.1:<端口>/docs`。

## 工具一览

| 工具 | 作用 |
|---|---|
| `wechat_overview` | 数据概况：账号、会话和联系人数量、搜索索引状态、朋友圈、收藏、转账红包、同步状态 |
| `wechat_list_sessions` | 最近会话列表，可按名字、群聊/单聊筛选 |
| `wechat_find_contacts` | 按备注、昵称、微信号、拼音找人或群，列出候选和 username |
| `wechat_get_contact` | 联系人或群的资料（备注、地区、签名、共同群、群公告、人数） |
| `wechat_list_group_members` | 群成员列表 |
| `wechat_get_messages` | 读一个会话的消息，按时间段向前读或读最近的，带分页游标和发送人、类型筛选 |
| `wechat_get_message_context` | 某条消息前后的上下文 |
| `wechat_get_message` | 单条消息的全部字段，含合并转发的完整内容 |
| `wechat_search_messages` | 全文搜索，可限会话、发送人、时间、类型；索引在建时会说明 |
| `wechat_chat_stats` | 一个会话每天的消息数、最活跃的日子、第一条消息时间 |
| `wechat_get_image` | 图片消息（或视频封面、表情）作为图片内容返回，大图自动缩小 |
| `wechat_get_voice_transcript` | 语音消息的转写，可选当场本地识别 |
| `wechat_list_moments` | 朋友圈动态，含点赞和评论，可按人、关键词、时间筛选 |
| `wechat_list_moments_authors` | 发过朋友圈的人和条数 |
| `wechat_list_favorites` | 收藏 |
| `wechat_list_payments` | 聊天里的转账和红包；`kind=wechat_pay` 为微信支付通知 |
| `wechat_list_official_accounts` | 公众号和服务号列表 |
| `wechat_get_official_account_messages` | 某个公众号推送的文章 |
| `wechat_list_records` | 好友验证、小程序、视频号、撤回消息、微信内搜索记录 |
| `wechat_annual_summary` | 年度总结数据（某年首次调用可能要一分钟） |
| `wechat_sync_now` | 立即从正在运行的微信同步最新数据（会改本地副本） |
| `wechat_start_export` | 把会话导出成文本文件，后台进行（会写文件） |
| `wechat_export_status` | 导出进度和生成的文件 |
| `wechat_read_export_file` | 分段读取导出文件 |

每条消息都带出处标记 `[[msg:<会话 username>|<消息 id>]]`，应用里会变成能跳回原消息的链接。

导出文件写在输出目录的 `agent_exports/<导出 id>/` 下，文件名由服务端生成（`chat-01.txt` 等），只能通过导出 id 读取；不支持指定目录，也不导出账号归档。导出是 fork 自己按消息接口写的，因为上游的聊天导出依赖闭源的导出组件。

## 已知限制

- 朋友圈图片还没有工具，只给出图片和视频的数量。
- 文件消息只有文件名和大小，读不到文件内容。
- 搜索索引按需构建；建好之后的新消息要等索引更新。限定会话的搜索会额外扫描索引之后的新消息，全局搜索不会。
- 语音转写需要先在应用里装好本地语音模型。
