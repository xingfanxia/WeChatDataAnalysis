# 撤回原文与本地修改（仅本应用）

三件事，都不碰微信自己的文件：

1. **防撤回显示**：微信把消息撤回成系统提示后，fork 保留下来的原文显示在提示下面。
2. **本地修改**：改文字、隐藏、加备注、补录一条文字消息。只改 fork 自己的显示（界面、导出、搜索、MCP 工具和 AI 助手），以覆盖层的方式存在 fork 自己的文件里，随时可撤销。
3. **写回微信**：能不能把修改写进微信的加密库让官方客户端显示。现在不做，只在一次性副本上做了实验，结论和真机试验的前提见最后一节。

代码在 `src/wechat_decrypt_tool/local_edits/`，接口在 `routers/local_edits.py`。

| 文件 | 内容 |
|---|---|
| `store.py` | 覆盖层存储 `local_edits.db`：每次操作一行，绑定目标行的身份，保留完整的修改前镜像 |
| `rows.py` | 按消息 id 读一行（在线库或它的归档）、算哈希、用聊天接口同一套解析渲染 |
| `revoked.py` | 找撤回提示的原文，组装 `revokedOriginal` |
| `overlay.py` | 读接口上的覆盖：消息列表、上下文窗口、搜索、导出 |
| `service.py` | 新建、撤销、列表；转账红包类拒绝 |

## 防撤回显示

同步引擎已经把微信原地改写的行在改写前的版本存进 `<库名>_fork_archive.db` 的 `fork_message_history`（见 [standalone-sync.md](standalone-sync.md)）。撤回会把消息改成同一 `local_id` 的系统提示（`local_type` 10000），所以「这一行现在是提示、历史里有它不是提示的版本」就是撤回，最近的那个版本就是原文。

- 历史表保存聊天表除 `local_id` 外的全部列：内容、`compress_content`、压缩标志 `WCDB_CT_message_content`、`source`、`packed_info_data`、发送者等。原文用和聊天接口同一套解析（`routers/chat.py` 的 `_append_full_messages_from_rows`）渲染，压缩过的文本、图片、语音都能还原成和原来一样的条目。旧的归档文件在下一次写入时自动补列。
- `/api/chat/messages`、`/api/chat/messages/around` 的条目和 `/api/chat/search` 的命中里，撤回提示带 `revokedOriginal`，`content` 仍然是提示本身，不会被原文覆盖：

  ```json
  {"renderType": "text", "type": 1, "content": "原文", "title": "", "fileSize": "",
   "createTime": 1700000002, "senderUsername": "...", "isSent": false, "retainedAt": 1764600000,
   "mediaAvailable": true, "imageUrl": "...", "voiceUrl": "...", "voiceLength": "...", "videoThumbUrl": "..."}
  ```

  图片、表情、视频缩略图、语音、文件：只有媒体还在本机（解密缓存或 `hardlink.db` 指向的文件存在、语音在 `media_*.db`）才给地址，`mediaAvailable` 为真；否则只有类型占位（`[图片]`、`[语音 3秒]`、`[文件] 名字`）。
- 界面：提示下面显示「已撤回 · 原文」。
- MCP 和 AI 助手的消息行：`[system] … [revoked; original: …]`，引用标记不变。
- 搜索：同步的增量索引给原文另加一条索引（同一 `local_id`，原消息的 `local_type`，`payload_json` 里 `forkRevokedOriginal: 1`）。命中时条目是提示本身，附 `revokedOriginal`，`matchedRevokedOriginal: true`，摘要取自原文。索引被完整重建后，下一轮跟随会补回这些条目（`meta` 里 `fork_revoked_built_at` 记着上次补齐时的 `built_at`）。

只有保留开始以后（同步引擎开启归档保留之后）才发生的撤回有原文。2026-12-02 在一份输出库副本上数：519 条撤回提示，0 条有保留的原文，因为这之前还没有归档文件。

## 本地修改

### 能做什么

| 操作 | 说明 |
|---|---|
| 改文字 | 文字消息和引用回复里的文字；本地补录的消息也能改。图片、文件等不能改文字，可以隐藏或加备注 |
| 隐藏 / 恢复 | 隐藏后从聊天、上下文、搜索、导出、工具输出里去掉 |
| 备注 | 挂在消息下面的一段文字，不算消息内容 |
| 补录 | 在会话里选一个时间加一条文字消息，「我」发的或对方发的（群里可指定成员）。到处都标明是本地补录：接口里 `localOnly: true`，界面有「本地补录」标记，工具输出带 `[locally added]`，导出里标「本地补录·非微信消息」 |
| 撤销 | 任何一次操作都能单独撤销；「重置这条消息」撤销这条消息的全部操作，「重置这个会话」撤销整个会话的 |
| 列表 | 当前会话或全部会话里有本地修改的消息，含已撤销的历史（`include_undone`） |

界面入口：消息右键菜单「本地修改 · 仅本应用」一组（修改文字、添加/修改备注、在此后补录、隐藏、撤销上次修改、重置这条消息）；会话标题栏的「+」补录一条，铅笔按钮打开「本地修改」列表（当前会话 / 全部会话，可定位、恢复、撤销、重置）。改过的消息下面有「已编辑（仅本应用）」，点开能看到原文和撤销；补录的消息是虚线气泡加「本地补录」标记；备注显示在气泡下方。对话框里都写明只在本应用生效、不会改微信。前端代码：`frontend/composables/chat/useLocalEdits.js`、`frontend/lib/chat/local-edits-api.js`、`frontend/components/chat/LocalEditDialogs.vue`、`LocalEditMarkers.vue`、`RevokedOriginal.vue`，开关在 `frontend/lib/chat/local-editing.js`。

不做：转账、红包、支付、收款通知等资金类记录一律不能改、隐藏、加备注，也不能补录成这些类型（接口返回 `financial_record`）；判断依据是微信库里那一行（`renderType` 为 `transfer`/`redPacket`、appmsg 类型 2000–2003、带 `<wcpayinfo`、或微信支付服务号的会话），不看界面传来的类型。也不做任何发送或和微信服务器通信的事。

### 存储

`<output>/databases/<账号>/local_edits.db`，fork 自己的文件。文件名不含 `message`，读接口不会把它当消息库；同步只替换和微信库同名的文件，不会碰它。

表 `local_edit_ops`，每次操作一行：

| 列 | 内容 |
|---|---|
| `kind` | `edit` / `hide` / `note` / `add` |
| `account`、`username` | 账号、会话 |
| `message_id`、`db_stem`、`table_name`、`local_id` | 目标行。`db_stem` 是去掉 `_fork_archive` 的库名，所以微信删掉、被移进归档的消息仍然对得上。补录的消息 `db_stem = 'local'`，id 是 `local:<操作 id>` |
| `server_id`、`create_time`、`local_type` | 做操作时目标行的身份 |
| `row_hash` | 整行（每列的类型和字节）的 sha256 |
| `content_hash` | `local_type`、`message_content`、`compress_content` 的 sha256 |
| `before_json` | 完整的修改前镜像：整行（文本和 BLOB 按十六进制）、当时界面上显示的内容、是否已隐藏、备注 |
| `payload_json` | 新文字 / 备注 / 补录内容和时间 |
| `created_at`、`undone_at`、`undone_reason` | 撤销是标记，不删行；原因是 `undo` / `restore` / `reset_message` / `reset_chat` |

约束（CHECK）：类型只能是这四种；撤销时间和原因同时有或同时没有；`add` 只能落在 `local` 上。

### 冲突

每次读都把操作和目标行当前的样子对一遍：

- 行不在了：`missing`；
- `server_id` 或 `create_time` 变了（同一个位置换成了另一条消息）：`replaced`；
- 内容哈希变了（例如被撤回）：`changed`；
- 只有已读、下载状态之类的列变了：照常生效。

冲突的操作不生效，消息按微信当前的样子显示，条目带 `localConflict: {reason, message, opIds, kinds}`，列表里也标出来，可以撤销。

### 读接口在哪里套上覆盖

都是 `routers/chat.py` 和 `chat_export_service.py` 里一两行的调用，覆盖逻辑全在 `local_edits/overlay.py`。

**按返回的那一行判断**：聊天接口读出一行时记下它的标识和内容列（`local_type`、`message_content`、`compress_content`）的指纹（条目上的私有字段 `_forkRow`，`rows.captured_row`；`overlay.drop_private` 在 `finish_page` 和 `_postprocess_full_messages` 开头把它去掉，所以聊天消息、上下文、收藏的 `originalMessage` 等页面响应里都没有它）。这一条是否隐藏、修改和备注是否生效，都对着这个指纹和操作当时记下的那一行比（`overlay.resolve_captured`），不再按路径重新打开数据库读一遍。所以同步在两次读取之间替换数据库文件（`os.replace`）或改写这一行时，被判断的就是返回的那一份。比较不看 SQLite 的存储类：内容相同、只有存储类变了时隐藏照常生效（宁可多藏）。微信真的把这一行换成了别的内容、而返回的正是新内容时，隐藏不再适用，按冲突显示。搜索结果、语义搜索的句子和导出的文字不是从被检查的那一行读出的，只要有生效的隐藏就不显示，即使那一行后来变了。

**读不出不等于没有**：没有修改库，或库里还没有表，当作没有任何修改；修改库的位置上有东西却用不了（是目录、悬空的符号链接，损坏、读错误，或锁被占用超过读取的等待时间）时，抛 `store.StoreUnreadable`。它故意不是 HTTPException，路上的 `except HTTPException` 吞不掉它，由应用统一转成 503（`routers/local_edits.install_store_error_handler`）：消息列表、上下文、会话列表、关键词搜索、语义搜索、导出都不返回内容，不当作「没有隐藏」。关键词搜索只有在隐藏过滤做完后才返回索引的命中（不论搜索状态是不是 success、查询有没有词）；语义搜索的句子和消息对不上号时整段不显示。两个搜索索引在建的时候都不看修改库（隐藏的消息照样进索引，按查询时过滤），所以修改库读不出不会改变写进索引的内容。读取连接设了 SQLite 的忙等待（`store.READ_BUSY_TIMEOUT`，10 秒）：界面保存一条本地修改时的写锁只有几毫秒，同时打开的聊天页会等它放开再读，不会报错；按 server id 找消息的两个接口把这时找到的行当作没找到。为搜索等重新读消息行时读不出，生效的隐藏照常生效，修改和备注不套用。


- `/api/chat/messages`：先按本会话隐藏的条数多读几行，排序后套覆盖（去掉隐藏的、插入补录的、改文字、加备注），所以一页还是满的；补录的消息只插在已读到的、完整的那一段时间里，按「已加载条数」翻页不重也不漏。按类型筛选（渐进扫描）时只去掉隐藏的，不插入补录。最后附上撤回原文。
- `/api/chat/messages/around`：同样多读，窗口大小不变；锚点是补录的消息时，先找它旁边的真实消息定位。锚点本身被隐藏时仍然返回它，带 `localHidden`，只留位置和发送者（`id`、`localId`、`serverId`、`type`、时间、`senderUsername`、`isSent`），其余取自这条消息的字段（文字、标题、链接、合并转发的记录、引用、媒体的 md5/文件 id/地址、金额、位置、语音转写、原始文字等）一律清空，本地修改和备注也不带，`renderType` 为 `localHidden`，后面的步骤不会再为它生成媒体地址（`overlay.seal_hidden_anchor`）。
- 按 server id 在整个账号里找消息的两个界面接口（嵌套聊天记录 `/api/chat/chat_history/resolve`、卡片 `/api/chat/appmsg/resolve`）：找到的那一行在本应用里被隐藏时（对着这一行本身判断，`overlay.is_hidden`），当作没找到（404「Message not found」）。嵌在一条可见消息里的副本照常显示。
- 不经过聊天接口、但会带出某条聊天消息内容的列表：撤回缓存（`/api/general/revokes`，可批量撤回的候选按会话和 local id、实际撤回按会话和 server id 对应到消息）、服务号消息（`/api/biz/messages`）、通话和撤回提示列表（`/api/insights/calls`、`/revokes`）里，对应的消息只要有生效的隐藏就不列出（`overlay.HiddenIndex`，和搜索一样不看那一行后来有没有变）。服务号消息和两个洞察列表都在 SQL 里先去掉隐藏的行再分页（`overlay.hidden_local_ids_sql`、`insights.records._exclude`），所以偏移、`total`、`hasMore`、`scanned` 和导出（`/api/insights/export` 的 JSON/CSV/XLSX）看到的是同一批可见的行；第一页全是隐藏的时候也会直接给出后面的可见记录，不会原地重复。洞察的 `summary` 汇总数字仍含隐藏的（是总数，不是消息）；服务号工具按 `scanned`（这一页消耗的行数）给下一页偏移，解析不出文章的行也算进去；收藏里的 `originalMessage`（按 server id 找原消息）按读到的那一行判断，隐藏的不带（`overlay.drop_hidden_items`）。等新消息（`/api/standalone-sync/messages/wait`）本来就经消息列表接口取消息，隐藏、修改的规则和列表一样。修改库读不出时这些列表同样 503（收藏是不带原消息）。
- `/api/chat/search`：隐藏的去掉；改过文字的按新文字判断是否命中；第一页额外加上命中的改过的消息和补录的消息（`localEditHits` 是加了几条）。
- `/api/chat/sessions`：有本地修改的会话，列表预览按覆盖后的最新一条显示（补录的前面加「[本地补录]」，改过的后面加「[已编辑]」）。
- 导出：隐藏的不导出；改过的导出新文字；补录的按时间插入；JSON 里带 `localEdit` / `localOnly` / `localNote`，TXT、Excel、HTML 里有可见标记。导出里不含被替换掉的原文。`manifest.json` 的 `localEdits` 和导出任务的提示写明有多少条带本地修改。HTML 导出里合并转发的条目只带原消息 server id 时，原消息有生效的隐藏就不按它找图片（`overlay.HiddenServerIds`，和搜索一样不看那一行后来有没有变；修改库读不出时一律不找），见 [exports.md](exports.md)「合并转发」。
- 年度总结（`/api/wrapped/annual`、`/api/wrapped/annual/cards/{id}`，`wechat_annual_summary` 工具也经它们取数）：卡片在**选取**要展示的单条消息内容时，按那一行本身判断是否有生效的隐藏，跳过隐藏的，选下一条合格的，没有就不给。涉及的出口：卡片 0 峰值日的首/末条文字和「说得最多的一句话」，卡片 1 全年第一/最后一条发出的消息、最早/最晚发出的时刻、深夜时刻，卡片 2 输入法小剧场的短句，卡片 5 的表情包样本（年度 C 位、新表情、回归表情、表情池的图片和所在会话），卡片 6 常用语、气泡和例句，卡片 7 从这些卡片取来的同样字段。从搜索索引选的加 `overlay.hidden_fts_sql`，直接扫消息表的加 `overlay.hidden_local_ids_sql`，都是 SQL 里的一个条件；一边统计全部消息、一边从单条里取东西的扫描（卡片 2 收集短句、卡片 5 收集表情包样本）在取之前用 `overlay.hidden_row_test` 对着源行（库、表、local id）判断。不按文字事后比较：搜索索引去掉了所有空白字符，被隐藏的多行短消息在索引里是一行短句，按文字对不上。修改库读不出时这些条件变成「一条都不选」，`hidden_row_test` 把每一行都当作隐藏：卡片照常返回统计数字，只是没有原文和样本，整页不报错。统计数字（总条数、深夜条数、峰值日条数、字数、键盘统计、表情包总数和活跃天数/时段分布、小黄脸和 Emoji 次数等）仍含隐藏的，和洞察的 `summary` 一致；例外是跟着单条内容走的数：常用语的次数（卡片 0 的「×N 次」、卡片 6 的词频和扫描计数）和卡片 5 按表情包种类算的数（种类数、新表情/回归表情的个数和间隔天数），只数可见的消息，因为它们和选出来的内容是同一次扫描。小黄脸和 Emoji 是固定字表里的符号计数，还原不出消息内容，不过滤。卡片 3（回复速度）、卡片 4（月度好友墙）不读消息内容，只给会话、联系人显示名/头像和计数、时长。缓存：会展示单条消息内容的卡片（0、1、2、5、6、7）的单卡缓存文件名和整页缓存的键都带上隐藏集合的摘要和过滤规则的版本（`overlay.quoting_cache_tag`、`overlay.QUOTING_RULES_VERSION`；没有隐藏时为空，没有可去掉的东西，原来的缓存照常有效），隐藏或恢复一条消息、或者过滤规则改了（改规则时把版本号加一），旧条目都不会再被读出；修改库读不出时既不读也不写这些缓存。没有采用「读出缓存后再过滤」：过滤只能把被隐藏的内容去掉，选不出下一条。每次构建（一张卡片或整页）只在开头读一次隐藏集合（`overlay.hidden_snapshot`，`wrapped/service.py` 的 `_fork_hidden_snapshot` 套在两个构建函数上），这次构建里所有的过滤条件和缓存键都用这一份：构建途中有人隐藏或恢复，缓存条目里的内容仍和它的键对得上，也不会每扫一张表就打开一次修改库。

条目上的字段：`localEdit: {kind, opId, originalContent, editedAt}`（`content` 已是新文字）、`localNote: {opId, text, notedAt}`、`localOnly: true` 和 `localAdd: {opId, addedAt}`、`localConflict`、`localHidden`。

MCP 和 AI 助手的工具通过这些读接口拿数据，看到的就是覆盖后的内容，行末带 `[locally edited]` / `[locally added]` / `[local note: …]`；结构化输出里不含被替换的原文。

### 接口（只给本机界面用）

| 接口 | 作用 |
|---|---|
| `GET /api/local-edits?account=&username=&include_undone=` | 列表；不带 `username` 是全部会话 |
| `POST /api/local-edits/edit` `{username, messageId, content}` | 改文字 |
| `POST /api/local-edits/hide` / `restore` `{username, messageId}` | 隐藏 / 恢复 |
| `POST /api/local-edits/note` `{username, messageId, note}` | 备注 |
| `POST /api/local-edits/add` `{username, content, createTime, isSent, senderUsername?}` | 补录 |
| `POST /api/local-edits/undo` `{opId}` | 撤销一次操作（撤销补录会连带它的修改） |
| `POST /api/local-edits/reset-message` `{username, messageId}` | 撤销这条消息的全部操作 |
| `POST /api/local-edits/reset-chat` `{username}` | 撤销这个会话的全部操作 |

错误是 `{"detail": {"code", "message"}}`：`financial_record`、`message_not_found`、`not_editable`、`empty_content`、`already_hidden`、`not_hidden`、`op_not_found`、`already_undone`、`local_edits_ui_only` 等。

访问规则和其他 `/api` 一样（[agent-access.md](agent-access.md)）：只给本机界面，MCP 令牌不能用，带转发头的请求一律拒绝。另外，修改类接口拒绝进程内的工具调用（`local_edits_ui_only`），所以 MCP 和 AI 助手的任何工具都不能新建、修改或撤销本地修改；工具注册表里也没有这样的工具。2026-12-02 对运行中的开发后端实测：带令牌加 `X-Forwarded-For`、带令牌加外部 Host、`Forwarded`、`X-Forwarded-Host`、跨站 Origin 的修改请求都是 403；`/mcp` 的工具列表（当时 35 个工具）里没有本地修改相关的。

### 已知限制

- 语义搜索的索引（[semantic-search.md](semantic-search.md)）按微信库建，不含本地修改：结果返回时会去掉隐藏的消息、把改过的消息换成修改后的文字，但排序仍按原文，补录的消息搜不到。
- 增量导出只追加新消息，以前导出过的内容不会因为后来的本地修改而改变。
- 走原生核心实时读取的上下文接口不套覆盖；独立模式下不走这条路。
- 按类型筛选消息时不显示补录的消息。

## 写回微信

**评审结论。** 能不能把本地修改写回微信自己的加密库、让官方客户端显示？独立评审的结论是现在不做线上写回。自己拼的「解密、改明文、重新加密、替换文件」可能得到一个客户端照样能打开、却悄悄丢了最近提交的库，比如替换期间微信又写进了新消息。要写，只能让真正的 SQLCipher/WCDB 引擎对单个库做一次普通事务，而且先要在一次性副本上证明它只改了该改的。下面的实验只回答其中一半：在一次性副本上，真正的 SQLCipher 引擎改一条文本消息后，独立的读取方是否发现其余内容都没变。产品里没有任何代码路径、接口、按钮或脚本会写微信的目录。

### 实验怎么做

代码在 `tools/fork/experiments/local-write/`：

| 文件 | 内容 |
|---|---|
| `experiment.py` | 命令行入口：快照、对照、修改、验证、出报告 |
| `lwexp_common.py` | 写入路径守卫、读密钥、快照和克隆、调用 `sqlcipher` |
| `lwexp_verify.py` | 严格的纯 Python 解密（逐页校验 HMAC，有一页不过就中止）和各项对比 |
| `lwexp_sandbox.py` | 写入沙箱自检 |
| `lwexp_summary.py` | 结果表 |
| `no-wechat-writes.sb`、`run-sandboxed.sh` | macOS `sandbox-exec` 配置和启动脚本 |

步骤：

1. **快照**：用 APFS clone 复制线上库 `<db_storage>/message/message_N.db` 和它的 `-wal`、`-shm`，复制前后比较大小、mtime、inode，一致才接受（和 `standalone_sync` 取快照的办法相同）。
2. **基线**：用仓库自己的页解密和 WAL 读取（`standalone_sync/sqlcipher.py`）把快照解成明文，每一页的 HMAC 都必须通过。
3. **预检**：在快照的一个克隆上跑 `PRAGMA cipher_integrity_check`。快照本身从不交给引擎打开。
4. **对照**：另一个克隆，`sqlcipher` 打开，执行 `SELECT count(*) FROM sqlite_master`，关闭，看引擎对文件做了什么。
5. **修改**：再一个克隆，`BEGIN IMMEDIATE; UPDATE <聊天表> SET message_content = '<合成文本>' WHERE local_id = <id>; COMMIT;`，正常关闭。目标行要求：`local_type = 1`，`WCDB_CT_message_content` 为 0，内容是 200 字以内的 TEXT，由本人发出（`real_sender_id` 等于本人在 `Name2Id` 里的 rowid），且不是所在表最新的一行。
6. **修改留在 WAL**：同样的修改，`COMMIT` 后立刻 SIGKILL 引擎（不 checkpoint、不关闭）。先用纯 Python 读 WAL，再让引擎打开、做恢复，然后再读一次。
7. **对比**：每个状态都严格解密成明文，和基线比：解密后的文件头各字段、每一页、`sqlite_master`（含索引和触发器）、每张表的每一行（按每列 `(typeof(c), c)` 算哈希，NULL 和 BLOB 都算在内）、目标行哪些列变了。再跑 `PRAGMA integrity_check`、`PRAGMA foreign_key_check`；修改后的加密库另用引擎跑 `cipher_integrity_check`。

引擎是 Homebrew 的 `sqlcipher`（SQLCipher 4.20.0，基于 SQLite 3.54.1），参数按微信 4.x：页大小 4096，保留区 80 字节（16 IV + 64 HMAC），HMAC-SHA512，PBKDF2-HMAC-SHA512。这个账号的密钥是 SQLCipher 口令（`PRAGMA hexkey`，256000 次迭代），不是原始 AES 密钥；脚本按第 1 页的 HMAC 自动判断。密钥运行时从 `output/account_keys.json`（或环境变量 `LWEXP_DB_KEY`）读，只经标准输入交给 `sqlcipher`。

真实数据必须在写入沙箱里跑。`sandbox-exec` 配置拒绝写 `~/Library/Containers/com.tencent.xinWeChat*`、`~/Library/Group Containers/*tencent*`、`~/Library/Application Support/wechat-data-analysis-desktop` 和仓库的 `output/`；除 `scratch/data/local-write-exp/`、`scratch/reports/local-write-exp/`、`/dev` 和 uv 缓存以外，哪里都不可写。程序一开始先自检：在这些目录里各尝试新建一个原本不存在的文件，必须全部返回 EPERM、事后也不存在，否则不碰真实数据。系统日志会记下每次拒绝（`Sandbox: python3.11(pid) deny(1) file-write-create <路径>`）。

重跑（在仓库根目录）：

    tools/fork/experiments/local-write/run-sandboxed.sh experiment.py run --db message_10.db   # 真实数据
    tools/fork/experiments/local-write/run-sandboxed.sh experiment.py run --synthetic          # 生成的加密库，不含真实数据
    tools/fork/experiments/local-write/run-sandboxed.sh experiment.py sandbox-test             # 只做沙箱自检
    WECHAT_TOOL_DATA_DIR=$PWD/scratch/data/local-write-exp/pytest-data \
      tools/fork/experiments/local-write/run-sandboxed.sh -- \
      uv run --no-sync pytest tests/test_standalone_sync_write_interruption.py -p no:cacheprovider

报告只有数字、布尔值和哈希，写到 `scratch/reports/local-write-exp/<时间>-real.json`。克隆和解密副本在结束时删除；加 `--keep` 会保留，真实数据要自己删。跑 pytest 时要设 `WECHAT_TOOL_DATA_DIR`：导入 `standalone_sync` 会在数据目录下建日志文件，而沙箱里写不了仓库的 `output/`。

### 结果（2026-12-02，`message_10.db`）

库的情况：16 MB，3999 页。快照时 `-wal` 4 MiB、已提交帧 0（微信已经 checkpoint），`-shm` 32 KiB。144 张表，其中 140 张聊天表，另外是 `Name2Id`、`TimeStamp`、`sqlite_sequence`、`wcdb_builtin_compression_record`；561 个索引，没有触发器和视图，共 53,771 行。目标行所在的表里有 11 条符合条件的候选。微信写的文件头里，SQLite 版本号是 3027002。

| 检查 | 空操作打开/关闭 | 一次修改，正常关闭 | 修改后杀进程（修改只在 WAL 里） |
|---|---|---|---|
| 修改前 `cipher_integrity_check` | 0 行，通过 | 同一快照 | 同一快照 |
| `UPDATE` 改动的行数 | — | 1 | 1 |
| 主文件被改写的页（密文） | 0 | 1 页 | 0 |
| 主文件 + 已提交 WAL 合起来的有效镜像中不同的页（密文） | 0 | 1 页 | 1 页 |
| 页数 | 3999 → 3999 | 3999 → 3999 | 3999 → 3999 |
| 第 1 页 salt / 第 1 页密文 16–100 字节 | 不变 / 不变 | 不变 / 不变 | 不变 / 不变 |
| 解密后文件头各字段中不同的 | 0 | 0 | 0 |
| `-wal` | 关闭时被删除 | 关闭时被删除 | 保留，已提交帧 0 → 1 |
| `-shm` | 关闭时被删除 | 关闭时被删除 | 内容改变 |
| 严格 HMAC（纯 Python，逐页） | 3999 页通过 | 3999 页通过 | 3999 页通过，从 WAL 读到 1 帧 |
| 解密后不同的页 / 字节 | 0 / 0 | 1 / 213 | 1 / 213 |
| `sqlite_master` 705 个对象中不同的 | 0 | 0 | 0 |
| 144 张表中不同的 | 0 | 1（目标表） | 1（目标表） |
| 53,771 行中不同的 | 0 | 1（目标行） | 1（目标行） |
| 目标行变化的列 | — | 只有 `message_content` | 只有 `message_content` |
| `sqlite_sequence`、`wcdb_builtin_compression_record` | 相同 | 相同 | 相同 |
| 明文副本 `integrity_check` / `foreign_key_check` | ok / 0 行 | ok / 0 行 | ok / 0 行 |
| 引擎在加密库上跑 `cipher_integrity_check` / `integrity_check` / `foreign_key_check` | — | 0 行 / ok / 0 行 | 恢复后 0 行 / ok / 0 行 |
| 引擎和纯 Python 都读到新文本 | — | 是 | 是；引擎恢复并 checkpoint 后再严格解密，仍然只有目标行这一列不同 |

两点值得记下：

- 引擎没有改写第 1 页，文件头里的修改计数和「最后写入的 SQLite 版本号」都没动（WAL 模式下普通的 UPDATE 不更新它们）。如果一次修改让库变长，或动了空闲页链、表结构，第 1 页就会被改写，版本号会变成引擎自己的 3054001，留下外来写入者的痕迹。这次没有发生，也没有专门测。
- **什么都不改，普通 SQLCipher 作为最后一个连接关闭时也会删掉 `-wal` 和 `-shm`。** 微信平时保留着一个 4 MiB 的 WAL。内容没变，文件集合却变了。所以绝不能让引擎直接打开微信目录下的文件去「只读一下」；`standalone_sync` 一直只读克隆，原因就在这里。

中断（合成的加密库，`tests/test_standalone_sync_write_interruption.py`，10 个用例）。每种情况读三次：纯 Python 读原样的崩溃现场；引擎在另一个副本上做恢复后读；恢复后的文件再用纯 Python 读。三次必须一致，而且要么是整个旧库，要么是整个新库。

| 情况 | 结果 |
|---|---|
| 合成库能被 `sqlcipher` 用 `x'<KEY><SALT>'` 打开（确认构造器把 KEY 当原始 AES 密钥用） | `cipher_integrity_check` 0 行，`integrity_check` ok |
| (a) WAL 里有已提交、未 checkpoint 的帧（+40 行） | 两边都读到新库；引擎关闭时 checkpoint 并删除 WAL，之后只读主文件也是新库 |
| (b) 一次提交后面跟着一个合法、但没有提交帧的事务（+5 行，校验和链连续） | 两边都只读到已提交的部分；给同一段尾部加上提交标记作对照，两边都读到 +45 |
| (c1) 事务还没溢出到 WAL 时，在 COMMIT 前 SIGKILL | WAL 0 帧；旧库 |
| (c2) `cache_size = 10`、3000 行的事务，在 COMMIT 前 SIGKILL | WAL 里 269 个有效帧、0 个提交帧；两边都是旧库 |
| (c3) 同样的大事务提交后（278 帧、1 个提交帧），把 WAL 截在 7 个位置：只剩文件头、1 帧、一半、少最后一帧、最后一帧中间、少 1 字节、完整 | 只有完整的 WAL 得到新库，其余都是旧库；在提交帧里翻转一个字节也是旧库。截短的 WAL 配着描述完整 WAL 的旧 `-shm`，引擎也没被误导（它作为唯一的连接会从 WAL 重建索引） |
| (c4) 发出 COMMIT 后 0 / 1 / 5 / 20 ms SIGKILL（pytest），另用一次性脚本跑了 40 次（0–50 ms） | 每次都是整旧或整新。0 ms 的 5 次都在提交帧写出之前被杀（269–270 帧、0 个提交帧，其中 1 次正好杀在提交过程中），读到旧库；其余全部读到新库 |

在沙箱里跑 `uv run --no-sync pytest tests/test_standalone_sync*.py`：35 passed。

### 这个实验回答不了什么

- **官方客户端认不认。** 微信从没打开过改过的文件。它会照常显示，还是发现异常后修复或重建这个分片，还是从别处把原文覆盖回来，都不知道。
- **WCDB 自己的东西。** 每个分片旁边有 `message_N.db-first.material`、`-last.material`、`-incremental.material`，这是 WCDB 修复损坏时用的备份材料。实验没读，也没更新它们；它们过时以后会不会被拿来比对、会不会在一次修复中把修改冲掉，不知道。WCDB 在 SQLCipher 之外的行为（它的 checkpoint 策略、损坏检测、压缩）都不在覆盖范围内。
- **压缩过的消息。** 只试了未压缩的文本（`WCDB_CT_message_content = 0`）。压缩内容要按 WCDB 的格式写；WCDB 以后会不会把改过的行重新压缩，也不知道。
- **搜索和会话预览。** 全文索引在 `message_fts.db`，会话列表的摘要在 `session.db`，都是别的库。只改分片，搜索仍然搜得到原文；如果改的是会话的最后一条，列表预览仍是旧文本。fork 自己的输出库和搜索索引会在下一次同步时跟上，但这说的是 fork，不是微信。
- **手机、云端和多设备。** 修改只在这台电脑上。手机里还是原文；漫游、备份恢复、换设备登录时会怎样，不知道。
- **和正在运行的微信同时写。** 实验写的是没有别的进程打开的克隆。微信开着的时候写同一个文件，要求双方遵守同一套锁（fcntl 和 `-shm`）；WCDB 是否用标准的 unix VFS 锁，没有验证。微信关着的时候用普通引擎打开，会像上面那样删掉它的 `-wal` 和 `-shm`。
- **更大的修改。** 只改了一行短文本，修改落在一个叶子页里。更长的文本（页分裂、溢出页）、库变长、删行、改别的列、别的消息类型都没试。
- **只试了一个分片**（`message_10.db`，平时几乎不写）。正在写入的分片（比如 `message_11.db`）没试。

### 真机试验需要什么

要真让客户端显示修改，得另做一次真机试验。前提和步骤至少包括：

1. **隔离的环境**：单独的 macOS 用户或虚拟机，不在日常登录的账户里做；装同一个版本的微信，记下版本号。
2. **可以作废的账号数据**：用测试账号，或一份完全可以丢掉的数据副本；不用主账号。
3. **不动的对照副本**：开始前完整复制整个 `db_storage`（含 `-wal`、`-shm`、`*.material`），记下哈希，放在微信目录之外。
4. **写入时微信完全退出**。用这里的引擎路径在一个分片上做一次事务，写完马上用严格读取方复核。
5. **两次冷启动**：第一次看改过的消息是否显示，其他消息、搜索、会话列表是否正常，有没有修复提示；退出后再冷启动一次，比对分片和 `*.material` 有没有被微信改写，修改是否还在。
6. **恢复演练**：事先用对照副本演练一次恢复，确认恢复后冷启动能回到原状。试验中出现提示、崩溃或聊天缺失，就停下来恢复。
7. **AX 单独授权**这次真机试验。本实验不构成这项授权。
