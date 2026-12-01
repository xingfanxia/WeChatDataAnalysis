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
7. **多个后端**：同一数据目录下用 `sync.lock` 选出一个后端负责同步，其他后端只读（状态 `follower`），领头的退出后下一轮接手。跟随者读到的数据同样是新的，但它自己的消息推送要等接手后才有。

## 保留应用自己的数据

实测（2026-12-02，对比一份五周前的输出库和当次的线上库）：

| 库 | 应用加的东西 | 处理 |
|---|---|---|
| `session.db` | `session_last_message` 表（会话列表预览缓存） | 整表搬到新库，再按变化的会话刷新 |
| `sns.db` | 索引 `idx_sns_timeline_user_tid`；`SnsTimeLine` 是只增不删的归档 | 索引重建；旧库里有、微信已经不缓存的 `SnsTimeLine` 行（按 `tid`）补回新库 |
| 其他库 | 没有 | 以微信当前数据为准 |

通用规则：旧输出库里有、微信库里没有的表、索引、视图、触发器，连同表里的行一起搬到新库；名字和微信新建的对象冲突时跳过并记日志。

不在输出库里的应用数据不受影响：语音转写（`_cache/*.sqlite3`）、搜索索引（`chat_search_index.db`）、媒体索引（`media_path_index.db`）、头像缓存等。同步只替换和微信库同名的文件。

微信里删掉的会话、消息、联系人，同步后在输出库里也会消失（朋友圈除外，见上表）。

## 读接口在独立模式下的行为

服务运行时（`standalone_sync.runtime.sync_owns_reads()` 为真）：

- `account_prefers_decrypted_snapshot()` 对有解密库的账号返回真，`source=auto` 直接读同步后的 sqlite。
- `WCDB_REALTIME.ensure_connected()` 直接抛错、`get_status()` 不去找原生组件，所以任何路径都不会尝试启动 `wechatdb` broker。
- `build_source_fallback_meta()` 只在同步本身出问题时给出 `sourceFallback: true`（例如密钥缺失或不匹配、连续失败超过一分钟），文案说明当前是最近一次同步的数据；正常时不报警。
- `/api/chat/realtime/status` 返回同步状态；健康时 `available: true`，前端照常打开实时消息流。
- `/api/chat/realtime/messages`（SSE）改为订阅同步事件：每次同步写入新消息后，按事件里的库、表和 `local_id` 范围读出新消息，以原来的 `message` 事件格式推给前端；会话有变化但没有推送新消息时推 `conversation_updated`，前端会刷新会话列表。启动追赶阶段的事件不推。每条流最长 5 分钟后结束，前端会自动重连；不设上限的话，开着的页面会让正在退出的后端一直等这条连接（uvicorn 退出前要等流式响应结束），同步锁也一直不放。
- 朋友圈：`sns.db` 发布后通过 `SNS_REALTIME_AUTOSYNC.publish_external_event()` 推一条 `change`；`POST /api/sns/realtime/sync_latest` 改为立即跑一次同步。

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

- `GET /api/standalone-sync/status[?account=]`：每个账号的状态，包括 `state`、`healthy`、`lastRunAt`、`lastSuccessAt`、`lastError`/`lastErrorCode`、`lagSeconds`（线上库有变化但还没同步完的时长）、`databasesSynced`/`databasesTotal`、`keyPresent`/`keyValid`、上一轮的统计 `lastRun`。不返回密钥。
- `POST /api/standalone-sync/run[?account=&full=1&wait=1]`：立即同步；`full=1` 整库重建镜像。

## 配置

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `WECHAT_TOOL_STANDALONE` | `1` | 独立模式总开关（`standalone.py`） |
| `WECHAT_TOOL_STANDALONE_SYNC` | `1` | `0` 关闭同步；读接口仍走 sqlite，但会提示「实时同步已关闭」 |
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
- 从微信写入到 `/api/chat/messages` 读到：约 1.2–1.4 秒（在 `db_storage` 的克隆上模拟写入测得，含文件监听的防抖）。
- 31 个库全部重新发布（clone + 搬运）：约 2.2 秒。
- 空闲：FSEvents 监听 + 30 秒一次 stat 检查，后端进程 60 秒内 CPU 约 0.04 秒。

## 已知限制

- 撤回、已读等「改已有行」的变化只体现为 `sessions` 事件，打开中的聊天窗口不会就地更新被撤回的那条消息，重新打开会话即可。
- `chat_search_index.db` 不随同步更新，新消息要等重建索引后才能被全文搜索搜到（上游原有行为）。
- 朋友圈「全量同步」（`/api/sns/realtime/full_sync`）依赖闭源核心，独立模式下不可用。
- 磁盘：镜像大小约等于线上库总大小；APFS 上输出库是镜像的 clone，未改动的块共享。
