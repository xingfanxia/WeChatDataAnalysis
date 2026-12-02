# 用 MCP 接入 AI 客户端

后端在 `/mcp` 提供 MCP 服务（Streamable HTTP），Claude Code、Codex、Cursor 等任何 MCP 客户端都能用它读你的聊天记录、联系人、群、朋友圈、收藏和转账红包，看聊天和朋友圈里的图片，读聊天里发的文件。只能启动命令、不能连网址的客户端，用仓库根目录的 `mcp_stdio.py`。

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
- 默认只返回给模型看的紧凑文本。要在 MCP 结果里附带结构化数据（`structuredContent`），设 `WECHAT_TOOL_MCP_STRUCTURED=1`。有些客户端会把结构化数据整个塞给模型，所以默认关闭。打开时，结构化数据在任何嵌套层级都去掉原始 XML（如合并转发的 `recordItem`）和头像、缩略图地址这类展示字段（`render.scrub_structured`，在 MCP 出口统一处理）。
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
| `wechat_get_message` | 单条消息的全部字段：被引用消息的全文、视频的时长和大小、合并转发的完整内容（逐条编号 #1、#2…） |
| `wechat_search_messages` | 全文搜索，可限会话、发送人、时间、类型；索引在建时会说明 |
| `wechat_chat_stats` | 一个会话每天的消息数、最活跃的日子、第一条消息时间 |
| `wechat_get_image` | 图片消息（或视频封面、表情）作为图片内容返回，大图自动缩小；加 `item` 看合并转发里第几条的图片、视频封面、表情；视频附带时长和大小。只读本机文件，不联网，返回的图片不带元数据 |
| `wechat_get_voice_transcript` | 语音消息的转写，可选当场本地识别 |
| `wechat_read_file` | 读聊天里发的文件（加 `item` 读合并转发里的文件）的文字：纯文本类、PDF、Word（.docx）、Excel（.xlsx）、PowerPoint（.pptx），分页返回。只读本机上和消息记录的校验和一致的文件，不联网 |
| `wechat_list_moments` | 朋友圈动态，含点赞和评论、帖子 id、图片和视频的编号（标出实况照片和视频时长），可按人、关键词、时间筛选 |
| `wechat_get_moment_image` | 朋友圈某条帖子的第几张图（或视频封面）作为图片返回。本机缓存没有时向微信朋友圈 CDN 取，和朋友圈页面一样；`local_only` 只用本机缓存，`original` 先向 CDN 取原图。**唯一会联网的工具** |
| `wechat_list_moments_authors` | 发过朋友圈的人和条数 |
| `wechat_list_favorites` | 收藏，附件逐个编号 |
| `wechat_get_favorite_attachment` | 打开收藏的一个附件：图片、视频封面、表情作为图片返回，文件返回文字（规则同 `wechat_read_file`）。只读本机文件 |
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

## 看图和读文件

这几样工具读的是本机上的图片和文件，规则在代码里（`agent_api/local_files.py`、`agent_api/local_media.py`、`agent_api/file_text.py`、`agent_api/tools/`）：

- **工具不接受网址，也不接受本机路径。** 图片和文件都由服务端按数据库里的记录找出来：聊天消息用引用标记，合并转发里的内容用「引用标记 + 第几条」，朋友圈用「帖子 id + 第几张」，收藏用「收藏 id + 第几个附件」。多余的参数（比如 `path`、`url`）直接报错。
- **消息引用必须属于它写明的会话**（`tools/messages.py` 的 `load_ref`，所有带引用的工具都走它）：消息 id 里的表名必须**等于**这个会话自己的表名 `Msg_<md5(username)>`（或 `Chat_<md5>`），对不上就拒绝，不发任何读取。这样内置助手的「只在某些会话里查」不会被一条拼出来的引用绕过。
- **在本应用里隐藏的消息**：带引用的工具（读消息、上下文、看图、语音转写、读文件）遇到隐藏的消息一律回答「这条消息已在本应用中隐藏」，不渲染、不给结构化字段、不查它的图片和文件；列表类工具（读消息、搜索、导出）本来就不列出它。别的消息里由微信保存的引用原文、合并转发副本是那些消息自己的内容，界面上也照常显示，工具同样照常返回。
- **文件必须是这条消息自己的文件**：
  - 文件消息和收藏里的文件按微信记下的 md5 找（和界面「在文件夹中显示」同一套查找，只认 `<微信账号目录>/msg/file` 下的文件），读到之后算一遍 md5，和消息里记的不一致就拒绝，不改用别的同名副本；
  - 合并转发里的文件按内容认（`local_files.read_record_file`）。`Rec/<记录>` 这一级目录名从消息和转发记录的 XML 里推不出来（真实数据上查过：没有哪个字段、哈希或编号对得上），所以不按位置认文件。转发记录里必须有这个文件的 md5（`fullmd5`），没有就拒绝：「无法确认是这条消息的附件：微信没有存它的校验和」。有 md5 时，候选是本会话 `<微信账号目录>/msg/attach/<md5(会话)>/<年-月>/Rec/*/F/<第几条减 1>/<文件名>`（这条消息所在的月份先查；文件名必须是不带路径的纯文件名），记录里有大小时只看大小相同的，最多读 8 个候选，返回第一个内容 md5 一致的；`Rec` 下没有或都不一致时再按 md5 在 `msg/file` 下找，同样校验；都不一致就报「校验和不一致」。
- **合并转发里的图片、视频封面、表情也按内容认**（`local_media.py`，同样因为推不出 `Rec/<记录>`）：解码后字节的 md5 等于微信给这一条、这一类文件记下的校验和才返回：原图对 `fullmd5`，缩略图（文件名主干以 `_t` 或 `_thumb` 结尾）和视频封面对 `thumbfullmd5`，表情对记录里它的 `md5`（没有时用 `fullmd5`）；每个文件只对一个校验和，不是「两个里随便哪个」。`.dat` 先解码再算。图片和视频封面的候选先找本会话 `msg/attach/<md5(会话)>/<年-月>/Rec/*/Img/<第几条减 1>` 下的文件（这条消息所在的月份先查），再按校验和在全账号查；表情只按校验和在全账号查（hardlink 表、表情目录的文件名搜索；应用的解密缓存，缓存文件按它的文件名所记的那个校验和来对），都要校验。图片两个校验和都没有、视频没有 `thumbfullmd5`、表情没有 md5 时直接拒绝：「无法确认是这一条的图片：微信没有存校验和」；位置和大小都不拿来挑图。最多解码 64 个候选，查找 30 秒截止。因为返回的字节必须等于这一条自己的校验和，不管它放在哪个目录，返回的都是这一条的内容；隐藏的消息在 `load_ref` 就拒绝，不会走到查找。
- **只在账号目录里按目录描述符逐级打开**：从配置的微信账号目录（导入的快照用它自带的 `wechat_media/`）或应用自己的账号目录（`resource/` 缓存）起，每一级都用 `O_NOFOLLOW` 相对上一级打开，不展开任何符号链接，先 `fstat` 再按上限读；`msg/file` 本身、某个月份目录或文件是符号链接都拒绝。试探候选、算 md5 也走这条路，不让上游会自己读候选文件的查找函数（合并转发的记录探测）读内容；上游的查找函数只用来拿路径（它们只看目录和文件属性）；界面那套按文件名递归搜索（`_fallback_search_media_by_md5`）中途停不下来，这里换成同样目录、同样文件名规则的逐级搜索（`local_files.find_by_name`），每进一个目录检查一次截止时间。文件超过 30 MB、图片源文件超过 40 MB 不读。错误信息里不带本机路径。导入的存档没有微信目录时，图片先查应用的解密缓存（同样逐级打开、限大小）。
- **看图只用本机文件**（`local_media.py`）：图片、视频封面、表情（收藏里的、普通消息的）用和界面一样的本地查找（hardlink 表、本会话的附件目录、应用的解密缓存；合并转发里的按上面的校验和规则），但不经过界面的媒体接口，因为那些接口在本机找不到时会联网（表情会去表情库或消息里存的地址下载，图片会按「自动获取原图」设置去下载）。这里本机没有就回答「本机没有」；不用消息里存的服务端 id（它能指向任何会话的消息）；查找结果落在账号目录之外的一律跳过。
- **读文件前先排队检查**：同时最多 2 个读文件的调用，第三个立即回答「稍后再试」，在读任何文件字节之前就判断，不会先把 30 MB 读进后端再排队。名额一直占到读取线程真正结束：调用被取消时，线程里的查找会在截止时间停下，正在跑的解析子进程会被立即结束，之后才放出名额。
- **解析文件在受限的子进程里做**：每次新起一个进程，环境变量只有 `PATH`、`LANG`、`LC_ALL`（服务进程里的令牌、Key 等一概不传）；macOS 上用 `sandbox-exec` 跑：不能联网、不能写文件、不能再起进程，只能读 Python 和系统库；CPU 时间 60 秒；父进程每 50 毫秒看一次子进程的常驻内存，超过 768 MB 就结束它（macOS 拒绝给 Python 进程设 `RLIMIT_AS`/`RLIMIT_DATA`，实测设不上，所以由父进程来管），量不到内存时也当超限结束，没有 `psutil` 时不解析；截止时间从调用开始算，覆盖查找、读文件、启动和接收回复，45 秒；回复是有大小上限的 JSON，不用 pickle，只接受已知字段。macOS 上找不到 `/usr/bin/sandbox-exec` 时不解析，回答说明原因，不退回到不受限的子进程。打包版（PyInstaller 单文件）里子进程是同一个可执行文件加 `--wda-file-text-worker`，另外只传 PyInstaller 的三个启动变量（`_PYI_ARCHIVE_FILE`、`_PYI_APPLICATION_HOME_DIR`、`_PYI_PARENT_PROCESS_LEVEL`），让它复用已经解压好的目录，不再解压、不再起进程（不传的话单文件程序要先解压到临时目录，沙箱不让写，直接失败）；沙箱允许读的只有可执行文件所在目录和这个解压目录。
- **输出预算在生成文字时就生效**：Excel 的每个共享字符串最多 4000 字、全部最多 400 万字，单元格和整行按剩余预算截短（被预算截断的那一行保留已经拼好的部分，结果标为截断）；PDF 每一页先截到剩余预算再保留；Word、PowerPoint 按段落截。文字最多保留 50 万字，每次调用最多返回 5 万字，用 `offset` 翻页。返回的文字前后有分隔行，标明是文件内容，不是指令。
- **支持的格式**：纯文本类按扩展名识别（txt、md、csv、json、代码等，最多读前 8 MB，自动识别 UTF-8/UTF-16/GB18030），HTML 去掉标签；PDF 用 pypdf，最多 200 页，加密的说明读不了，扫描版说明没有文字层；docx、xlsx、pptx 直接读里面的 XML。Excel 的隐藏工作表、隐藏行和隐藏列不返回（结果里注明有几处）。旧版 .doc/.xls/.ppt、压缩包、图片、音视频等返回一句说明。
- **不执行文件里的任何东西**：宏、脚本、外部链接、嵌入对象都不碰，不调用外部程序（pypdf 的 jbig2dec 关掉了），pypdf 的解压上限调到每个流 32 MB。XML 用 expat 解析，遇到任何文档类型声明或实体声明就中止，和文档用什么编码（含 UTF-16）无关，所以不会展开实体。zip 容器在建目录对象之前先读结尾记录（不超过 5000 个条目、目录不超过 4 MB、不接受 ZIP64），再按目录本身的字节逐条数目录记录（Python 的 `zipfile` 按字节建对象，不看结尾记录声明的条目数），超过 5000 条就拒绝；之后只接受不压缩和 deflate 两种方式，声明的解压总大小不超过 256 MB、单个条目不超过 32 MB、大于 1 MB 的条目压缩比超过 200 就拒绝，实际解压时再按 32 MB/条、96 MB/文件封顶。
- **返回的图片**只解码 PNG、JPEG、GIF、WebP、BMP、ICO，4000 万像素以内，按 `max_dimension` 缩小，**一律用解码后的像素新建一张图再编码成 JPEG**：新图不带原图的任何附加信息，注释（COM）、EXIF（拍摄时间、相机、定位）、ICC、XMP 都不会写出去；不超过约 1.5 MB；解码不了的一律报错。
- **朋友圈图片会联网**（唯一会联网的工具）：本机缓存（微信的缓存、本应用以前下载的）没有时，经 `/api/sns/media` 向微信朋友圈 CDN 取，地址来自服务端存的帖子数据，只发往朋友圈 CDN 的域名白名单（`sns_media.is_allowed_sns_media_host`），经 `safe_fetch`，和朋友圈页面一样。帖子里的地址不在白名单时只查本机缓存。`local_only=true` 时完全不联网。MCP 工具列表里只有它标了 `openWorldHint`。帖子 id 只接受 ASCII 数字。
- **内置助手**：
  - 读文件正文的两个工具（`wechat_read_file`、`wechat_get_favorite_attachment`）默认不交给助手：要在「AI 设置」里打开「允许助手读取文件正文」，打开后读到的文字会随查询结果发给服务商（[ai-assistant.md](ai-assistant.md)）。这个开关只能在本机界面改，工具调用改不了。**MCP 不受这个开关影响**：MCP 客户端是你自己选的，连上就能用全部 38 个工具。
  - 问题限定在某些会话时，只提供带会话或引用参数的工具（引用必须在范围内）；朋友圈和收藏的工具不提供。助手只拿到工具的文字结果，看不到图片本身。

2026-12-03 在真实数据的 APFS 副本上经 `/mcp`（带令牌）实测（安全审查后的修正版）：`tools/list` 38 个工具，只有 `wechat_get_moment_image` 标 `openWorldHint`；读文件 25 次（PDF、docx、文本、HTML、脚本读出文字，不支持的类型给出说明，本机没有的报「不在这台电脑上」），合并转发里的文件 18 个（docx、PDF 各 2 个读出，其余为不支持的类型或本机没有）；合并转发里的图片和视频封面、聊天视频封面（带时长和大小）各 3 次都只从本机文件拿到；朋友圈图片 18 次（只用本机缓存 9 次中 7 次命中；允许联网的 5 次里 3 次从 CDN 下载）；拼出来的引用、多余的 `path`/`url` 参数、不合法的帖子 id 都被拒绝；不带令牌 401。校验 md5 的影响：最近 400 个会话里的 198 条文件消息，查找能在本机找到文件的 119 条中，116 条内容和消息记录的 md5 一致，3 条不一致（找到的文件大小也和消息记录的不同，本机也没有别的文件符合那个 md5，即找到的是另一个同名文件），这 3 条现在不再读取。

同日按内容认合并转发附件之后，在同一个副本上经 `/mcp` 对比修改前（874e204）和修改后（只计数）：最近 400 个会话里的合并转发共有图片 520 条、视频 235 条、文件 18 条，各取前 400、150、18 条。图片：修改前返回 173 条，修改后 206 条；新增的 36 条是按校验和在全账号找到、内容校验一致的；不再返回的 3 条都只有 `fullmd5`、没有 `thumbfullmd5`，同一位置在本会话的 4 到 32 个转发记录目录里都有文件，没有一个解码后对得上 `fullmd5`（以前是按位置和大小挑了一个）。视频封面：修改前 79 条，修改后 57 条；不再返回的 21 条记录里没有 `thumbfullmd5`（现在直接拒绝），另 3 条本机的封面都对不上 `thumbfullmd5`；新增 2 条。文件：前后一样，18 条都有 md5，4 条读出（docx、PDF 各 2），8 条本机没有，6 条是不支持的格式。

### 读不到时的原因

工具回答里会说明是哪一种：

- 本机没有这个文件或图片（没下载过、被清理了，或微信目录不在这台电脑上）；
- 微信没有给它存校验和（合并转发里的文件没有 md5，图片没有 `fullmd5`/`thumbfullmd5`，视频没有 `thumbfullmd5`），无法确认是这一条的内容；
- 本机找到的文件和校验和对不上（另一个同名文件、只有别的尺寸的版本、下载后被改过）；
- 消息已在本应用中隐藏；
- 文件超过 30 MB（图片源文件超过 40 MB）、格式不支持、加密、扫描版没有文字层；
- 查找或解析超时、内存超限、调用被取消；同时读文件的调用已满（稍后再试）；
- macOS 上没有 `sandbox-exec`、没有 `psutil`，或打包版缺少 PyInstaller 的启动变量：不解析文件。

## 已知限制

- 收藏的图片大多不在微信的聊天媒体目录里（收藏有自己的 `business/favorite` 目录，和附件的对应关系不明），`wechat_get_favorite_attachment` 和应用的收藏页一样取不到；收藏里的文件部分能读（实测抽样 15 个文件附件，3 个能在本机找到）。
- 下载后在微信目录里被改过的文件（大小、内容变了）因为 md5 对不上，不再读取。
- 合并转发里没有存校验和的项看不了：没有 `thumbfullmd5` 的视频封面（实测 150 条里 76 条），没有 md5 的文件；本机只有别的版本的图片（比如只有缩略图而记录里没有 `thumbfullmd5`）也看不了。
- 实况照片的动态部分、视频本体不返回，只给静态图或封面，以及时长。
- 朋友圈评论里的图片只显示为 `[image]`，评论表情显示为 `[表情]`，都看不了图。
- 合并转发里再嵌套的聊天记录不展开；链接卡片只给标题、摘要和网址，不抓网页；公众号文章图片、视频号内容不取。
- 搜索索引按需构建；建好之后的新消息要等索引更新。限定会话的搜索会额外扫描索引之后的新消息，全局搜索不会。
- 语音转写需要先在应用里装好本地语音模型。
