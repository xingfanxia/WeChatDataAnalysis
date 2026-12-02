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

### 一条命令接好本机的 Claude Code、Codex、agy

```bash
tools/fork/mcp-clients.sh install     # 登记到三个客户端（没装的跳过）
tools/fork/mcp-clients.sh status      # /mcp 是否应答、各客户端是否已登记
tools/fork/mcp-clients.sh uninstall
```

脚本从后台服务的数据目录读令牌，交给各客户端自己的配置，不会打印出来；服务名默认 `wechat`。在应用里重新生成令牌后，再跑一次 `install`。各客户端的写法：

- Claude Code：用户范围（所有项目可用），令牌作为请求头存在 `~/.claude.json`。
- Codex：`codex mcp add` 没有静态请求头的选项，脚本在 `~/.codex/config.toml` 的 `[mcp_servers.wechat]` 里写入 `http_headers`。这个文件如果被 git 跟踪，脚本会跳过 Codex，不往里写令牌。
- agy：`agy mcp add --header …`。交互模式下第一次调用会询问是否允许；无人值守（`-p`）模式不能询问，需要 `--dangerously-skip-permissions`，或在它的 `settings.json` 的 `permissions.allow` 里加 `mcp(wechat/*)`。

2026-12-02 实测：Claude Code 显示已连接；Codex（`codex exec`）和 agy（`agy -p`，带上述放行规则）各通过 MCP 调用了一次 `wechat_overview`。

下面是手动配置的写法。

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

- **请求头必须规整**：`Host` 恰好一个，`Origin` 最多一个。格式不对一律拒绝，包括不带方括号的 IPv6、`]` 后多出字符、端口为空或不是数字、`Origin` 里带账号密码或查询参数、主机名以点结尾。
- **`/mcp`（只认这个路径本身，`/mcp/xxx` 不算）**：每个请求都要令牌，本机也一样。`Host` 必须是 `127.0.0.1`、`localhost`、`[::1]` 或「额外允许的 Host」里的名字。带 `Origin` 时，必须是本服务自己的地址或白名单里的地址（`null` 一律拒绝），否则令牌正确也拒绝。白名单来源的 CORS 预检（`OPTIONS`）不需要令牌。
- **其余所有路径（`/api`、界面、`/docs`）**：只给本机的界面用，不需要令牌，但每个请求都要像是来自本应用：
  - 不带转发类请求头（`Forwarded`、`X-Forwarded-*`、`X-Real-IP`、`CF-Connecting-IP`、`Tailscale-User-*` 等）。经过代理或隧道的请求只能到 `/mcp`。唯一的例外是 Nuxt 开发代理，见「开发时」。
  - 对方地址是本机回环地址。来自其他机器的请求一律 403，带令牌也不行，进程被绑到 `0.0.0.0` 时也一样。
  - `Host` 必须是回环名字加上实际服务端口。
  - 带 `Origin` 时必须与服务地址完全一致，或在 `WECHAT_TOOL_UI_ORIGINS` 白名单里；带 `Referer` 时，它的来源也必须是这两者之一。
  - `Sec-Fetch-Site: cross-site` 一律拒绝；`same-site` 只有在 `Origin` 属于白名单时才放行。图片、页面跳转、SSE 这类不走 CORS 预检的请求也受这条约束。
  - 会启动操作的 GET 接口（导入、解密、取密钥、批量下载、选目录、建搜索索引、朋友圈时间线回写等，清单是 `access_control.SIDE_EFFECT_GET_PATHS`）：只要请求带了 `Sec-Fetch-*` 头，就必须是 `Sec-Fetch-Site: same-origin` 且不是页面跳转。这样，别的应用里点开的链接不能触发它们。
  - 跨域（CORS）只对白名单来源开放；上游原来的「任意来源 + 携带凭据」已去掉。
- `/api/` 的响应都带 `Cross-Origin-Resource-Policy: same-origin` 和 `X-Content-Type-Options: nosniff`，缓存头里的 `public` 改为 `private`。读令牌、重新生成令牌、连接信息这几个接口的响应带 `Cache-Control: no-store`。
- **代为抓取网址的接口**（链接 favicon、公众号图片、朋友圈文章封面、`/api/chat/media/proxy_image`、表情下载）统一走 `safe_fetch.py`：
  - 只抓 http/https；域名解析失败就拒绝，任何一个地址不是公网地址也拒绝；
  - 连接直接连到校验过的那个地址，`Host` 和 TLS 证书仍按原域名校验；
  - 每次跳转都重新检查；
  - 只返回能解码成位图的内容，类型按实际解码结果给出，不用对方声明的类型，SVG 和 HTML 一律不返回。
- 进程内的工具调用（MCP 工具、AI 助手）通过 ASGI scope 标记识别，网络请求无法伪造。
- 导出工具不碰账号归档（里面有密钥文件），也不接受调用方指定的目录。
- 启动脚本 `main.py` 关闭了 uvicorn 的代理头解析（`proxy_headers=False`），对方地址始终是真实的连接地址；环境变量 `FORWARDED_ALLOW_IPS` 也改变不了这一点。

**信任假设**：不带 `Origin`、`Referer`，也不带 `Sec-Fetch-*` 头的本机请求（命令行工具、桌面壳的主进程、本机脚本）会被当作界面放行。也就是说，同一系统账号下的本机进程，以及有权读取页面内容的浏览器扩展，都能像界面一样读到数据。这一点不设防；要防的是其他网站借浏览器读本机接口。

## 远程 agent

没有局域网模式。另一台机器上的 agent 要用，就开一条**只转发 `/mcp`** 的加密通道到本机端口：

- **tailscale serve**：`tailscale serve --bg --set-path /mcp http://127.0.0.1:10400/mcp`。客户端地址是 `https://<机器名>.<tailnet>.ts.net/mcp`，照常带令牌。如果请求到达时 `Host` 是 ts.net 域名，就把它加进「设置 → 接口与 MCP → /mcp 额外允许的 Host」（也可以用环境变量 `WECHAT_TOOL_MCP_ALLOWED_HOSTS`，逗号分隔）。
- **反向代理**（Caddy、nginx、cloudflared）：只为 `/mcp` 这一个路径配转发，其余路径返回 404。例如 nginx 写 `location = /mcp { proxy_pass http://127.0.0.1:10400; }`；cloudflared 的 ingress 规则写 `path: ^/mcp$`，后面跟一条兜底的 `http_status:404`。
- 「额外允许的 Host」只对 `/mcp` 生效。即使代理配宽了，带转发头的请求也到不了 `/mcp` 以外的路径。

**不要用整端口转发**（`ssh -L 10400:127.0.0.1:10400`、`socat` 之类的 TCP 转发）。这类连接在本机看来来自回环地址，`Host` 也是客户端原样填的 `127.0.0.1:端口`，和本机界面没有区别。所以能用这条隧道的人能用完整的本机界面，包括读出令牌。只有在隧道另一端和这台电脑一样可信（就是你自己）时才这样用，而且它不适合交给 agent。

## 开发时

- `WECHAT_TOOL_UI_ORIGINS` 是开发前端的来源白名单（逗号分隔，如 `http://localhost:3000`）。不设时，只有后端自己提供的界面能用。
- **走 Nuxt 的 `/api` 代理**（桌面版开发模式 `desktop/scripts/dev.cjs` 就是这样，它会自动设好白名单）：Nuxt 开发代理会加 `X-Forwarded-For/Port/Proto`。下面三条同时满足时，这类请求仍按本机界面处理：设置了白名单；转发头只有这三个，且 `X-Forwarded-For` 是单个回环地址；请求的 `Origin` 或 `Referer` 在白名单里。
- **前端直连后端**：后端地址要写成 `http://localhost:<后端端口>/api`，不要写 `127.0.0.1`。`localhost:3034` 到 `127.0.0.1` 属于跨站，会被拒绝；到 `localhost:<端口>` 是同站，`Origin` 在白名单里就放行。这种方式下图片等媒体不会显示（`Cross-Origin-Resource-Policy: same-origin`）。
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
| `wechat_semantic_search` | 按意思找聊天片段（不记得原话时用），本地向量索引加关键词混合检索；索引没建时会说明（[semantic-search.md](semantic-search.md)） |
| `wechat_wait_for_messages` | 等新消息：有新消息就返回，否则到超时返回空，可限定会话 |
| `wechat_filter_contacts` | 按活跃度和资料筛联系人：多久没聊、从没聊过、消息数、有无备注、标签、添加来源等 |
| `wechat_rank_contacts` | 一段时间内聊得最多的好友或群，并和上一段时间对比 |
| `wechat_find_groups` | 群聊列表和筛选：我从没说过话的、沉默多久的、没人说话多久的 |
| `wechat_group_speakers` | 一个群里谁发言最多，可列出从没发言的成员 |
| `wechat_list_labels` | 联系人标签和添加来源，各有多少人 |
| `wechat_contact_changes` | 联系人和群的变化：新增、消失、改名、标签变化、退出的群 |
| `wechat_list_calls` | 语音和视频通话记录及汇总 |
| `wechat_list_revokes` | 撤回记录：谁在哪个会话撤回过 |
| `wechat_moments_interactions` | 谁给我的朋友圈点赞评论最多，或按时间列出互动 |

每条消息都带出处标记 `[[msg:<会话 username>|<消息 id>]]`，应用里会变成能跳回原消息的链接。

导出文件写在输出目录的 `agent_exports/<导出 id>/` 下，文件名由服务端生成（`chat-01.txt` 等），只能通过导出 id 读取；不支持指定目录，也不导出账号归档。导出是 fork 自己按消息接口写的，因为上游的聊天导出依赖闭源的导出组件。

## 已知限制

- 朋友圈图片还没有工具，只给出图片和视频的数量。
- 文件消息只有文件名和大小，读不到文件内容。
- 搜索索引按需构建；建好之后的新消息要等索引更新。限定会话的搜索会额外扫描索引之后的新消息，全局搜索不会。
- 语音转写需要先在应用里装好本地语音模型。
