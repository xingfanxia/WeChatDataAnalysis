# 独立模式数据库同步（standalone_sync）

不依赖上游闭源核心，让 `output/databases/<账号>/` 下的解密库跟上微信的线上加密库。微信收到新消息后，约几秒内 `/api/chat/sessions`、`/api/chat/messages`、`/api/sns/timeline` 等已有读接口就能读到，不需要手动操作。

代码在 `src/wechat_decrypt_tool/standalone_sync/`，`api.py` 在独立模式下调用 `STANDALONE_SYNC.start()` / `.stop()`。

| 文件 | 内容 |
|---|---|
| `sqlcipher.py` | 页解密（复用 `wechat_decrypt.py`）、按 salt 缓存密钥、WAL 读取、每页 IV 表 |
| `mirror.py` | 线上库的逐页明文镜像：一致性快照、按 IV 差异只改变化的页 |
| `publish.py` | 镜像发布到输出库，搬运应用自己加的数据 |
| `changes.py` | 新消息、会话变化的计算，`session_last_message` 按会话刷新 |
| `account.py` | 单个账号的一轮同步、发布记录、健康状态 |
| `service.py` | 线程、文件监听、手动触发、状态汇总 |
| `events.py` | 进程内事件订阅 |
| `runtime.py` | `sync_owns_reads()` 开关，读接口据此不碰原生核心 |
| `btree.py` | 读 SQLite b-tree：页属于哪张聊天表、叶子页上有哪些行 |
| `archive.py`、`retention.py` | 归档保留：微信删掉或改写的消息存进 `_fork_archive` 文件 |
| `search_index.py` | 让 `chat_search_index.db` 跟着同步增量更新 |
| `journal.py`、`waiter.py` | 磁盘上的新消息日志和长轮询，供 `wechat_wait_for_messages` 使用 |

## 怎么做的

1. **监听**：用 `watchfiles`（macOS 上走 FSEvents）监听账号的 `db_storage` 目录，只关心 `*.db` 和 `*.db-wal`；再加 30 秒一次的兜底检查（只做 stat）。监听不可用时退化成 2 秒一次的 stat 轮询。
2. **取快照**：对变了的库，用 APFS clone 把主库和 WAL 复制到私有临时目录（不支持 clone 时直接读），复制前后对比两个文件的大小、mtime、inode，不一致就重试。微信的文件只读不写，也不用 SQLite 打开。
3. **镜像**：每个线上库在 `output/standalone_sync/<账号>/mirror/` 下有一份逐页对齐的明文镜像，等于「主库 + WAL 中已提交的帧」解密后的样子。
   - WAL 按 SQLite 自己的恢复规则读：只认 salt 与文件头一致、校验链连续的帧，只用到最后一个提交帧为止。
   - SQLCipher 每写一页都会换一个随机 IV，所以对比前后两次的「每页 IV 表」就知道哪些页被改过，只解密这些页、原地写回镜像。主库在 checkpoint 时整页更新也一样处理。
   - 实测微信提交后几乎立刻 checkpoint，观察到的 WAL 里有效提交帧一直是 0，所以增量刷新绝大多数是主库的页差异，WAL 路径主要用于微信正在写的那一瞬间。
   - 镜像缺失、页数对不上、salt 变了（库被重建）时整库重建。
   - 解密原语复用 `wechat_decrypt.py`，WAL 校验和复用 `sqlite_wal.py`。
4. **发布**：镜像有变化时，把它 clone 成临时文件，把应用自己加进旧输出库的东西搬过去，再原子 rename 覆盖输出库。读接口看到的要么是旧文件，要么是新文件。发布前会处理旧输出库遗留的 `-journal` / `-wal`，并持有它的写锁直到替换完成。消息库先发布，`session.db` 最后发布。
5. **变化与事件**：比较每张 `Msg_<md5>` 表的 `max(local_id)` 得到每个会话的新消息；逐行比较 `SessionTable` 得到有变化的会话。随后只为这些会话重算 `session.db` 里的 `session_last_message` 预览缓存，并发出事件。
6. **发布记录**：`output/standalone_sync/<账号>/state.json` 记下每个库发布时的镜像版本号和输出文件的 stat。镜像改了但没发布成功（例如输出库被占用），下一轮或重启后会补发；输出库被别人替换或改写时也会重新发布。
7. **多个后端**：同一数据目录下用 `sync.lock` 选出一个后端负责同步，其他后端只读（状态 `follower`），领头的退出后下一轮接手。跟随者读到的数据同样是新的，但它自己的 SSE 推送要等接手后才有（`wechat_wait_for_messages` 不受影响，见下）。
8. **开发时的后端**：在仓库根目录启动的后端默认数据目录是仓库的 `output/`，会把它当成自己的同步目标。只想读、不想同步时启动前设 `WECHAT_TOOL_STANDALONE_SYNC=0`，日志里会有一行 `[standalone-sync] disabled by WECHAT_TOOL_STANDALONE_SYNC=0: this backend will not sync or write the output databases`。这样的后端在别处请求同步时也不同步：`POST /api/standalone-sync/run`、朋友圈页和朋友圈导出开头调用的 `/api/sns/realtime/sync_latest`（返回 `status: noop`、`reason: standalone_sync_disabled`）都直接返回，不写任何文件。要同步就用自己的数据目录（`WECHAT_TOOL_DATA_DIR=...`）。

## 保留应用自己的数据

实测（2026-12-02，对比一份五周前的输出库和当次的线上库）：

| 库 | 应用加的东西 | 处理 |
|---|---|---|
| `session.db` | `session_last_message` 表（会话列表预览缓存） | 整表搬到新库，再按变化的会话刷新 |
| `sns.db` | 索引 `idx_sns_timeline_user_tid`；`SnsTimeLine` 是只增不删的归档 | 索引重建；旧库里有、微信已经不缓存的 `SnsTimeLine` 行（按 `tid`）补回新库 |
| 其他库 | 没有 | 以微信当前数据为准 |

通用规则：旧输出库里有、微信库里没有的表、索引、视图、触发器，连同表里的行一起搬到新库；名字和微信新建的对象冲突时跳过并记日志。

不在输出库里的应用数据不受影响：语音转写（`_cache/*.sqlite3`）、搜索索引（`chat_search_index.db`）、媒体索引（`media_path_index.db`）、头像缓存等。同步只替换和微信库同名的文件。

## 归档保留（默认开启）

这是归档工具：微信里删掉的消息、清空的聊天、删除的会话，fork 都留着。做法是**输出的消息库仍然是微信库的精确副本**，被微信去掉的东西放进同目录下 fork 自己的文件 `<库名>_fork_archive.db`（例如 `message_11_fork_archive.db`）：

- 同名的 `Msg_<md5>` 表（表结构和索引照抄），存微信已经没有的行；微信整张删掉的表整表存进来。
- 一份该库 `Name2Id` 的副本，发送者照常能解析。
- `fork_message_history`：微信原地改写的行（撤回会把消息改成同一 `local_id` 的系统提示）在改写前的版本：`table_name`、`local_id`、`changed_at`，加上聊天表除 `local_id` 外的全部列（内容、压缩标志 `WCDB_CT_*`、`source`、`packed_info_data` 等，旧归档文件第一次写入时自动补列）。聊天里显示的是微信当前的那一行，旧版本不会被放回聊天表；撤回提示的原文由读接口另外附上（`revokedOriginal`，见 [local-edits.md](local-edits.md)）。
- `fork_archive_log`：每次归档的记录。

读接口不用改：`_iter_message_db_paths` 列出所有名字里带 `message` 的库，所以会话里归档的行和在线的行一起显示；消息 id 形如 `<库名>:<表>:<local_id>`，库名不同所以不会和在线的行冲突，引用和跳转照常可用。

检测方式（只看变了的表）：

- 删除：每次发布前比较每张聊天表的 `(行数, max(local_id))`，发布时的副本对比新的镜像（一次约 5 毫秒）。只有数字变了的表才对比行：`local_id` 自增且不复用，所以「新镜像里不大于旧 max 的行数」少于旧行数，就说明有行被删，只对这些表找出被删的行。
- 整表删除：旧副本有、新镜像没有的聊天表。
- 原地改写：镜像更新时记下被改写的页上原来和现在都有哪些行（b-tree 解析，页到表的映射有缓存），只比较这些行的 `local_type`、`message_content`、`compress_content`。候选会写进 `pending_edits.json`，发布成功后才清掉，所以发布失败或重启不会漏记。整库重建（首次、salt 变化）时没有页差异，那一次不记原地改写。

会话：微信删掉的会话，如果它的聊天在输出库或归档里还有消息，`session.db` 里保留它的 `SessionTable` 行，摘要和预览前加「[已在微信中删除] 」，记在 `fork_retained_sessions`。会话列表不用改前端就能看到它。微信里这个会话再出现时，标记自动去掉。

状态里的 `retention`：`enabled`、`archivedRows`、`archivedTables`、`droppedTables`、`historyRows`、`archiveFiles`、`retainedSessions`。

在真实使用中观察到的（2026-12-02，后台服务运行期间）：微信里发生了 3 次撤回（16:36、17:21、19:06），3 条都留下了改写前的版本（`fork_message_history` 3 行，`fork_archive_log` 3 条 `edit`），`/api/chat/messages` 在这 3 条撤回提示上返回 `revokedOriginal`；服务开始同步之前的撤回没有原文。这段时间微信里没有发生删除，所以删除消息、清空聊天、删除会话三条路径仍然只在克隆上模拟过；AX 决定不为此专门去微信里删消息，等真实使用中发生删除后再到 `fork_archive_log` 核对。

`WECHAT_TOOL_STANDALONE_RETAIN=0` 关闭：输出库按微信当前数据，不再往归档里加东西，已有的归档文件原样留着（不想要就手动删）。联系人、头像等其他库始终以微信当前数据为准。

## 搜索索引跟随同步

`chat_search_index.db`（用户建过全文索引时）在每次同步写入后由后台线程增量更新，有 1 秒防抖：

- 新消息按「库、表、`local_id` 范围」加进索引；
- 移进归档的行，索引条目改指向归档库，仍然能搜到，点开能跳到；
- 原地改写的行删掉旧条目、按新内容重建；改写成撤回提示的行，保留下来的原文另加一条索引（同一 `local_id`，原消息的 `local_type`），所以撤回的原文也搜得到。索引被完整重建后，下一轮跟随会把这些条目补回；
- 行的构造和完整构建（`chat_search_index._build_worker`）一样，单字词频表同步加减。

每个进程第一次运行时会补齐索引缺的部分（例如启动追赶、后端没开时到达的消息）。索引不存在就不管；存在但不可用（旧版本）时安排一次完整重建（每小时最多一次）；完整构建进行中时先排队，结束后再补，已有的行跳过。状态里的 `searchIndex` 有 `state`、`lastAppliedAt`、`lastAdded`/`lastRemoved`、`lastApplyMs`、`lastDelayMs`。

## 读接口在独立模式下的行为

服务运行时（`standalone_sync.runtime.sync_owns_reads()` 为真）：

- `account_prefers_decrypted_snapshot()` 对有解密库的账号返回真，`source=auto` 直接读同步后的 sqlite。
- `WCDB_REALTIME.ensure_connected()` 直接抛错、`get_status()` 不去找原生组件，所以任何路径都不会尝试启动 `wechatdb` broker。
- `build_source_fallback_meta()` 只在同步本身出问题时给出 `sourceFallback: true`（例如密钥缺失或不匹配、连续失败超过一分钟），文案说明当前是最近一次同步的数据；正常时不报警。
- `/api/chat/realtime/status` 返回同步状态；健康时 `available: true`，前端照常打开实时消息流。
- `/api/chat/realtime/messages`（SSE）改为订阅同步事件：每次同步写入新消息后，按事件里的库、表和 `local_id` 范围读出新消息，以原来的 `message` 事件格式推给前端；会话有变化但没有推送新消息时推 `conversation_updated`，前端会刷新会话列表。启动追赶阶段的事件不推。每条流最长 5 分钟后结束，前端会自动重连；不设上限的话，开着的页面会让正在退出的后端一直等这条连接（uvicorn 退出前要等流式响应结束），同步锁也一直不放。
- 朋友圈：`sns.db` 发布后通过 `SNS_REALTIME_AUTOSYNC.publish_external_event()` 推一条 `change`；`POST /api/sns/realtime/sync_latest` 改为立即跑一次同步（等这一轮完成，最多 30 秒；同步关闭时直接返回 `noop`）。

## 等待新消息（给 agent 用）

同步者每次发布新消息后，在 `output/standalone_sync/<账号>/journal.db` 里追加一行（会话、库、表、`local_id` 范围），保留最近 20 万行。任何共用这个数据目录的后端都能读它，所以跟随者也能等新消息。

- `GET /api/standalone-sync/messages/wait?usernames=a,b&cursor=&timeout=25&limit=100&include_official=false`：有新消息就立即返回，否则最多等 `timeout` 秒（上限 50）。返回 `messages`（`{username, message}`，message 和 `/api/chat/messages` 的条目一样）、`cursor`、`timedOut`、`cursorReset`。同步者进程里由进程内事件立刻唤醒，跟随者每 0.5 秒看一次日志。
- 游标 `<epoch>:<seq>:<local_id>`：下一次从这里继续，日志里的每条记录要么返回、要么因为不是所选会话而跳过，所以前后两次调用之间不漏也不重。不带游标只返回调用之后到达的消息。日志重建（epoch 变了）时从当前开始并标 `cursorReset`。启动追赶的记录不算新消息。
- agent 工具 `wechat_wait_for_messages`（`agent_api/tools/realtime.py`）：`chats` 接受名字、备注、微信号或 username，空表示任意会话（默认不含服务号）；输出格式和引用标记与 `wechat_get_messages` 一样，结尾给出游标。

服务没有启动时（例如单元测试、脚本直接调用），上述函数保持上游原来的行为。

## 订阅变化（进程内）

```python
from wechat_decrypt_tool.standalone_sync import STANDALONE_SYNC

token = STANDALONE_SYNC.subscribe(callback, account="<账号>", types={"messages"})
STANDALONE_SYNC.unsubscribe(token)

# asyncio 代码
token, queue = STANDALONE_SYNC.events.subscribe_queue(loop, account="<账号>", types={"messages", "sessions"})
```

事件格式见 `standalone_sync/events.py`：

- `messages`：某会话有新消息。`username`、`database`、`table`、`fromLocalId`（不含）、`toLocalId`（含）、`count`、`latestCreateTime`、`catchUp`。
- `sessions`：`SessionTable` 有变化的会话列表 `usernames`（新消息、已读、撤回、草稿都会触发）。
- `databases`：本轮重新发布的输出库。

回调在同步线程里执行，要尽快返回。

## HTTP 接口

- `GET /api/standalone-sync/status[?account=]`：每个账号的状态，包括 `state`、`healthy`、`lastRunAt`、`lastSuccessAt`、`lastError`/`lastErrorCode`、`lagSeconds`（线上库有变化但还没同步完的时长）、`databasesSynced`/`databasesTotal`、`keyPresent`/`keyValid`、上一轮的统计 `lastRun`、`retention`、`searchIndex`、`journal`。不返回密钥。
- `POST /api/standalone-sync/run[?account=&full=1&wait=1]`：立即同步；`full=1` 整库重建镜像。
- `GET /api/standalone-sync/messages/wait`：见「等待新消息」。

## 配置

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `WECHAT_TOOL_STANDALONE` | `1` | 独立模式总开关（`standalone.py`） |
| `WECHAT_TOOL_STANDALONE_SYNC` | `1` | `0` 关闭同步：这个后端不同步、不写输出库，读接口仍走 sqlite，但会提示「实时同步已关闭」。开发时只读的后端用它 |
| `WECHAT_TOOL_STANDALONE_RETAIN` | `1` | `0` 关闭归档保留，输出库按微信当前数据 |
| `WECHAT_TOOL_STANDALONE_SYNC_POLL_SECONDS` | `30` | 有文件监听时的兜底检查间隔 |
| `WECHAT_TOOL_STANDALONE_SYNC_POLL_FALLBACK_SECONDS` | `2` | 文件监听不可用时的轮询间隔 |

同步哪些账号：`list_chat_account_contexts()` 里有 `db_storage` 路径的账号（来自 `output/account_keys.json` 的 `db_key_source_db_storage_path`）。`_source.json` 标记为导入快照的账号不同步，避免用本机微信的数据覆盖导入的归档。同一个 `db_storage` 只同步到一个账号目录。

## 出错时

| 情况 | 表现 |
|---|---|
| 缺少密钥 / 密钥格式错 / 找不到 `db_storage` | 状态里 `lastErrorCode` 为 `missing_key` / `invalid_key_format` / `db_storage_missing`，读接口带提示；不会反复重试 |
| 密钥与数据库不匹配（例如微信重新登录） | `key_mismatch`；同一把错误的密钥 10 分钟内不再尝试，手动 `run` 或更新密钥后立即重试 |
| 微信正在写、快照对不上 | 记为 `source_busy`，1 秒后重试；持续一分钟以上才算异常 |
| 输出库被别的写操作占用 | 记为 `output_busy`，下一轮重试 |
| 镜像状态损坏或可疑 | `POST /api/standalone-sync/run?full=1` 整库重建 |

## 性能（2026-12-02，M4 Max，31 个库约 2.6 GB、约 361 万条消息）

- 首次追赶（31 个库整库解密 + 发布）：约 26 秒。之后重启没有变化时几毫秒。
- 一条新消息的增量（`message_11.db` 7 页 + `session.db` 2 页）：每轮 0.45–0.56 秒，其中读 IV 表和解密约 0.3–0.4 秒、发布约 0.15 秒。
- 从微信写入到 `/api/chat/messages` 读到：约 1.1–1.4 秒；到 `/api/chat/search` 搜得到：约 2.2–2.3 秒（索引写入 4–9 毫秒，其余是 1 秒防抖）。都在 `db_storage` 的克隆上模拟写入测得，含文件监听的防抖。
- 一轮里有删除、原地改写、整表删除和会话删除时：约 0.5 秒（含归档）。
- 索引补齐启动追赶的 48,375 条：6.4 秒（后台线程）。
- 31 个库全部重新发布（clone + 搬运）：约 2.2 秒。
- 空闲：FSEvents 监听 + 30 秒一次 stat 检查，后端进程 60 秒内 CPU 约 0.04 秒。

## 已知限制

- 撤回、已读等「改已有行」的变化只体现为 `sessions` 事件，打开中的聊天窗口不会就地更新被撤回的那条消息，重新打开会话即可（重新打开后撤回提示下会显示保留的原文）。
- 一张聊天表被微信删掉后又重建（`local_id` 从 1 重新开始），再被删掉时，第二次的行和归档里第一次的行 `local_id` 冲突，冲突的行不会进归档。
- 跟随者后端的 SSE 没有推送（数据是新的；`wechat_wait_for_messages` 走磁盘日志，不受影响）。
- 朋友圈「全量同步」（`/api/sns/realtime/full_sync`）依赖闭源核心，独立模式下不可用。
- 磁盘：镜像大小约等于线上库总大小；APFS 上输出库是镜像的 clone，未改动的块共享。
