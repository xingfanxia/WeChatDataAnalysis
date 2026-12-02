# 语义搜索（本地）

按「意思」找聊天记录：关键词想不起来时，用一句话描述那段对话，比如「聊过搬家的那次」「有人推荐过牙医」，也能找到。模型和索引都在本机，聊天内容不出这台电脑。

聊天页的搜索栏可以切到「按意思找」直接用，AI 助手和 MCP 客户端通过工具 `wechat_semantic_search` 使用；在应用的「设置 → 语义搜索」里下载模型、构建和管理索引；也可以直接调 HTTP 接口。

## 怎么工作

1. **切成对话片段**。检索单位是一段对话：同一个会话里连续的消息，遇到停顿（相邻两条间隔超过 30 分钟）就切开，单段最多约 360 个字符、30 条消息，超长时切开并把最后两条带到下一段开头。每行写成 `发送者: 内容`。
   - 收录：文字、引用回复（连同被引用的内容）、链接标题和摘要、文件名、聊天记录卡片标题、位置名，以及已有的语音转写（微信自带转写，或本应用转写过的缓存）。
   - 不收录：图片、视频、表情、通话、转账红包、系统消息、拍一拍，以及内容加起来不到 4 个字的片段。
   - 默认不收录公众号和服务号（`gh_` 开头等），与关键词搜索的会话过滤规则一致。
   - 消息解析复用关键词索引的 `chat_helpers._row_to_search_hit`，所以片段里记录的消息 id 就是 `/api/chat/messages` 返回的 `id`，可直接用作 `/api/chat/messages/around` 的 `anchor_id`。
2. **向量化**。每个片段用本地嵌入模型转成向量（GPU 模型 1024 维，CPU 模型 384 维，见下文「模型」），归一化后以 float16 存盘。
3. **检索**。查询句子同样向量化，对全部片段做余弦相似度（numpy 暴力计算，几十万条以内足够快），可按会话、时间范围、发送者过滤。
4. **混合排序**（默认）。同时用现有关键词搜索（`/api/chat/search`）查一次，把命中的消息映射到所在片段，再和语义结果做 RRF（reciprocal rank fusion，k=60）合并。这样人名、数字、订单号之类的精确词仍然能命中。关键词索引还没建好时只用语义结果，不会顺带触发关键词索引的构建。

## 模型

有两个模型，后端按机器自动选一个（见下文「选哪个模型」）：

| | GPU 模型（Apple 芯片上的默认） | CPU 模型 |
|---|---|---|
| 模型 | [`intfloat/multilingual-e5-large-instruct`](https://huggingface.co/intfloat/multilingual-e5-large-instruct)，MIT 许可，固定在提交 `274baa43` | [`hotchpotch/bekko-embedding-v1-a8m`](https://huggingface.co/hotchpotch/bekko-embedding-v1-a8m)，MIT 许可，固定在提交 `c721113d` |
| 结构 | XLM-RoBERTa large，24 层，约 5.6 亿参数，100 种语言，mean pooling，最长 512 个 token | 4 层编码器，约 770 万个参与计算的参数，100+ 种语言，mean pooling |
| 维度 | 1024 | 384 |
| 前缀 | 查询前加一句任务说明（模型卡要求，不加效果会变差），用描述本场景的：`Instruct: Given a description of a conversation, retrieve the chat messages that match it\nQuery: `；片段不加 | 都不加 |
| 运行 | PyTorch，Apple GPU（MPS），float16；在工作进程里 | ONNX Runtime，CPU；在工作进程里 |
| 下载 | `model.safetensors`（float16）、`tokenizer.json`、`config.json`，约 1.14 GB | `onnx/model.onnx`（词表嵌入 int8，其余 fp32）、`tokenizer.json`、`config.json`，约 164 MB |
| 依赖 | 可选 extra `semantic-search-gpu`（`torch==2.15.0`、`transformers==5.17.0`，只在 Apple 芯片的 Mac 上安装，约 700 MB） | 基础依赖 |
| 「意思」召回，全部 38.5 万片段（@1 / @5 / @10，中位排名） | 0.25 / 0.43 / 0.50，10 | 0.05 / 0.15 / 0.25，88 |
| 全量构建（本机实测） | 约 1 小时；和别的 GPU 任务同时跑实测 80 分钟 | 约 53 分钟 |

CoreML 执行器跑不了 CPU 模型（只支持约一半的算子，编译失败），所以 GPU 走 PyTorch 而不是 ONNX Runtime。

`semantic-search-gpu` 固定 `torch==2.15.0`：同一模型在 2.9.1（`voice-transcription-gpu` 固定的版本）上，嵌入工作进程的物理占用在构建时涨到约 17 GB（MPS 显存缓存），2.15 约 3 GB；速度相近或 2.15 更快（测量时机器上还有别的 GPU 任务，差别在波动范围内）。两个 extra 的 torch 版本不同，`pyproject.toml` 里声明为互斥（`[tool.uv] conflicts`），不能同时装；`voice-transcription-gpu` 只用于 Windows + NVIDIA，Mac 上不受影响，和 Mac 上语音转写用的 `voice-transcription`、`voice-transcription-apple` 可以一起装（三者一起只比语音那两个多出 torch 和 networkx）。声明互斥后 uv 会重新分叉求解，所以另用 `constraint-dependencies` 把 fastapi、starlette 固定在原来的版本，基础环境和打包环境的依赖与之前完全相同。

### 选哪个模型

环境变量 `WECHAT_TOOL_SEMANTIC_MODEL`：

- `auto`（默认）：Apple 芯片的 Mac、从源码运行、装了 `semantic-search-gpu`（能找到 `torch` 和 `transformers`）时用 GPU 模型，否则用 CPU 模型。判断时不在后端进程里导入 PyTorch。
- `cpu`：总用 CPU 模型。
- `gpu`：要 GPU 模型；条件不满足时退回 CPU 模型，并在状态里说明原因。

当前用的是哪个、为什么，看 `GET /status` 的 `model`：`key`、`runtime`（`gpu` / `cpu`）、`dim`、`sizeMb`，以及 `selection`（`requested`、`reason`、`gpuAvailable`、`gpuReason`、`gpuInstallCommand`）。设置页的模型一行和 `tools/fork/service.sh status` 也会显示。打包的桌面应用不带 PyTorch，Windows 和 Linux 也一样，都用 CPU 模型；在这些环境里不需要做任何事。

索引记下了建它的模型。换了模型（包括装上或卸掉 GPU 组件）之后，旧索引不能再查（接口返回 `index_model_mismatch`，设置页显示「需要重建」，AI 工具会说明两边各是哪个模型），要重新构建；自动更新不会替你重建。所以重新 `uv sync` 时记得带上 `--extra semantic-search-gpu`，否则会退回 CPU 模型。

### 换到 GPU 模型（一次）

1. 装 GPU 组件：在仓库目录 `uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple --extra semantic-search-gpu`（前两个是语音转写用的，已经在用就要带上，否则 uv 会卸掉；PyTorch 等约 700 MB）。
2. 重启后端（`tools/fork/service.sh restart`）。`GET /api/semantic-search/status` 里 `model.key` 应为 `multilingual-e5-large-instruct`、`model.runtime` 为 `gpu`。
3. 下载模型：`POST /api/semantic-search/model/download`，等 `GET /api/semantic-search/model` 里 `downloaded` 变成 `true`（约 1.14 GB）。
4. 重建索引：`POST /api/semantic-search/build?rebuild=true`，进度看 `GET /api/semantic-search/build`。旧索引在新版本第一次发布（约 10 分钟后）之前不能查；之后可以查已完成的部分，全部完成约 1 小时（GPU 同时被别的任务占用时更久）。

设置页里「下载」和「重新构建」两个按钮做的就是第 3、4 步。想退回 CPU 模型：设 `WECHAT_TOOL_SEMANTIC_MODEL=cpu`（或不装 extra），重启，再重建一次。

### 为什么选它（GPU）

2026-12-02 在本机（Apple M4 Max，40 核 GPU，128 GB；测量期间同时有其他任务，系统负载 11–44）测了能在 Apple GPU 上跑、许可允许私人使用、公开可下载的候选。测法和下文「CPU 模型为什么是 a8m」里那张 2 万片段的表完全相同（同一批随机抽的 2 万个真实片段作干扰项，同样 40 条编写查询，取前 1 / 5 / 10 和中位排名），另加原话探针（从其中 300 个真实片段中间取一句原话，看能否找回原片段）。查询前缀都按各自模型卡；a8m、a25m 两行重新测过，和上面的表一致。

| 模型 | 运行 | 维度 | @1 | @5 | @10 | 中位排名 | 探针 @1 / @5 | 片段/秒 | 全量 38.5 万片段只算向量化 |
|---|---|---|---|---|---|---|---|---|---|
| bekko-embedding-v1-a8m（CPU 模型） | CPU，ONNX，4 线程 | 384 | 0.30 | 0.48 | 0.55 | 7 | 0.45 / 0.60 | 139 | 46 分钟 |
| bekko-embedding-v1-a25m | CPU，ONNX，4 线程 | 384 | 0.35 | 0.60 | 0.73 | 3 | 0.47 / 0.60 | 43 | 2.5 小时 |
| bekko-embedding-v1-a25m | GPU，fp32 | 384 | 0.35 | 0.60 | 0.73 | 3 | 0.47 / 0.61 | 533 | 12 分钟 |
| microsoft/harrier-oss-v1-270m（MIT） | GPU，bf16 | 640 | 0.23 | 0.50 | 0.68 | 5 | 0.54 / 0.70 | 137 | 47 分钟 |
| Qwen/Qwen3-Embedding-0.6B（Apache-2.0） | GPU，bf16 | 1024 | 0.38 | 0.65 | 0.78 | 2 | 0.51 / 0.63 | 41 | 2.6 小时 |
| microsoft/harrier-oss-v1-0.6b（MIT） | GPU，fp16 | 1024 | 0.45 | 0.80 | 0.85 | 2 | 0.61 / 0.73 | 49 | 2.2 小时 |
| BAAI/bge-m3（MIT） | GPU，fp16 | 1024 | 0.45 | 0.73 | 0.80 | 2 | 0.53 / 0.65 | 99–106 | 约 1 小时 |
| **intfloat/multilingual-e5-large-instruct**（MIT，选用） | GPU，fp16 | 1024 | **0.50** | **0.83** | **0.93** | **1** | 0.53 / 0.65 | 110 | 58 分钟 |

- 「意思」召回最好的是 e5-large-instruct 和 harrier-0.6b，两者在 40 条查询上差一两条，分不出高下；harrier-0.6b 是 Qwen3 结构，在这块 GPU 上慢一倍多，全量要两个多小时。e5-large-instruct 在约一小时内建完，40 条查询里排进前 5 / 前 10 的比 a25m 多 9 / 8 条，比 a8m 多 14 / 15 条。原话探针各模型差别小，这类查询主要靠混合模式里的关键词。
- 召回列的 GPU 行用 sentence-transformers 测（按各模型自己的 pooling、归一化和前缀配置）；本仓库的 `TorchEmbedder`（fp16）算出的向量和它比，余弦相似度最低 0.9996（e5-large-instruct）、0.998（bge-m3）。片段/秒用 `TorchEmbedder` 按构建时的方式（每次 256 段、按长度分批，每批 64 段）在 torch 2.15 + transformers 5.23 上测；harrier-270m、Qwen3、a25m（GPU）三行是 sentence-transformers 的速度。测量期间机器上还有别的 GPU 任务，同一模型前后相差 10–20%。最终固定的 transformers 5.17 和每批 16 段的设置下，全量构建的实际耗时见「实测」。
- 维度：e5-large-instruct 没有用 Matryoshka 训练，截到 768 维 @1 / @5 / @10 降到 0.45 / 0.80 / 0.90，512 维 0.45 / 0.78 / 0.88，所以保留 1024 维（索引约是 384 维的 2.7 倍，查询延迟见「实测」）。
- 查询前缀：模型卡的写法是「一句任务说明 + 查询」，示例是网页检索的说明（上表用的就是它）。换成描述本场景的说明（`Given a description of a conversation, retrieve the chat messages that match it`），2 万片段时 @1 / @5 / @10 为 0.58 / 0.80 / 0.88，互有高低；在全部 38.5 万片段上是 0.25 / 0.43 / 0.50（中位排名 10），好于网页检索说明的 0.18 / 0.38 / 0.45（中位排名 14），所以用本场景的说明。前缀只影响查询，改它不用重建索引。

没有用的：

- **MLX**（`mlx` 0.32.2、`mlx-lm` 0.32.2）：同一模型、同样形状的前向计算比 PyTorch MPS 慢（harrier-0.6b fp16 每秒 7.0k 对 9.4k token，harrier-270m 27k 对 35k），而且只支持部分模型结构；`mlx-embeddings` 是 GPL-3、0.1.0 版。
- **google/embeddinggemma-300m**：Hugging Face 上要登录同意条款才能下载，不符合「只下公开权重、不带凭据」。**google/embeddinggemma-2**（Apache-2.0）需要 transformers 5.18 以上，sentence-transformers 加载时要 torchvision，用 transformers 只加载文本部分又卡在音频编码器不支持 SDPA，没有测成；它在多语言 MTEB 上（61.4）低于 harrier-270m（66.5），而 harrier-270m 在这里已经不如 a25m。
- **更大的模型**（Qwen3-Embedding-4B / 8B、harrier-oss-v1-27b、nvidia/Nemotron-3-Embed-1B）：计算量是 0.6B 级的 2 倍以上，0.6B 级全量已经要两个多小时。
- **perplexity-ai/pplx-embed-v2-late**：每个 token 一个向量（late interaction），和现在一段一个向量的索引不兼容。
- **jina-embeddings-v5**（CC-BY-NC，私人使用可以）：`text-small-retrieval` 是 Qwen3 0.6B 结构，计算量和上表的 0.6B 模型一样，全量要两个多小时；`text-nano-retrieval` 和 **jina-embeddings-v3** 要执行模型仓库里的自定义代码（`trust_remote_code`）。都没有测。

### CPU 模型为什么是 a8m

2026-12-02 在本机（Apple M4 Max，同时有其他任务，负载约 30）对 Hugging Face 上带 ONNX 权重、许可允许使用的 7 个候选做了同一套测试：

- 语料：从真实会话中随机抽 3,000 个片段作干扰项，加入 40 段自己编写的对话；
- 「意思」召回：40 条自己编写的查询，刻意避开原文用词（如「有人推荐过牙医」），看对应编写片段能否排进前 1 / 前 5；
- 探针召回：从真实片段中间取一句原话作查询，看能否找回原片段（只统计数字）；
- 速度：4 个线程处理全部片段。

| 模型 | ONNX 大小 | 维度 | 片段/秒 | 意思召回 @1 / @5 | 探针召回 @1 / @5 |
|---|---|---|---|---|---|
| **bekko-embedding-v1-a8m**（选用） | 130 MB | 384 | **218** | **0.50 / 0.80** | 0.49 / 0.72 |
| bekko-embedding-v1-a25m | 199 MB | 384 | 67 | 0.48 / 0.85 | 0.55 / 0.69 |
| multilingual-e5-small | 470 MB | 384 | 74 | 0.48 / 0.78 | 0.57 / 0.75 |
| granite-embedding-97m-multilingual-r2（fp32） | 390 MB | 384 | 51 | 0.45 / 0.73 | 0.46 / 0.65 |
| granite-embedding-97m-multilingual-r2（int8） | 98 MB | 384 | 131 | 0.38 / 0.65 | 0.37 / 0.54 |
| bge-small-zh-v1.5（fp32） | 95 MB | 512 | 130 | 0.40 / 0.50 | 0.49 / 0.67 |
| bge-small-zh-v1.5（int8） | 24 MB | 512 | 371 | 0.33 / 0.53 | 0.46 / 0.65 |

a8m 的「意思」召回和体量大得多的模型持平或更好，速度是 multilingual-e5-small 的 3 倍。jina-embeddings-v5 系列是 CC-BY-NC 许可，没有纳入。线程数对 a8m 的影响：2 线程 114 片段/秒，4 线程 218，8 线程 370。

全量建好后又在更大规模上复测了前三名：同样 40 条编写查询，干扰项换成随机抽的 2 万个真实片段：

| 模型 | @1 | @5 | @10 | 中位排名 | 2 万片段耗时 |
|---|---|---|---|---|---|
| bekko-embedding-v1-a8m | 0.30 | 0.48 | 0.55 | 7 | 119 秒 |
| multilingual-e5-small | 0.38 | 0.48 | 0.63 | 6 | 331 秒 |
| bekko-embedding-v1-a25m | 0.35 | 0.60 | 0.73 | 3 | 364 秒 |

规模变大后 a25m 更稳，代价是 CPU 上构建慢约 3 倍（全量估计 2 小时以上，a8m 约 1 小时）。CPU 模型只在没有 GPU 组件时使用（打包应用、其他平台），所以仍取构建更快的 a8m；要在 CPU 上换 a25m，把 `semantic_search/models.py` 里的 `CPU_MODEL` 改成 `hotchpotch/bekko-embedding-v1-a25m`（提交 `44f0b8af0f487acd0ccf1a7cb7ae7a29a6dfc09c`，同样是 `onnx/model.onnx`、384 维、mean pooling），重新下载模型后重建。

## 开销（本机实测）

见文末「实测」一节。

## 使用

**聊天页入口**：聊天页搜索栏（Ctrl+F）顶部有「关键词 / 按意思找」切换，默认关键词，行为不变。切到「按意思找」后，输入一句话按 Enter（不会边打字边查），调用 `GET /query`（混合模式，最多 20 段），「当前 / 全部」、时间范围和发送者筛选都会带上；会话类型（群聊/单聊）接口不支持，这个模式下隐藏。每条结果是一段对话的节选：会话名、时间范围、片段各行，被引用的那一行高亮，点击后跳到这条消息（和关键词结果同一套定位）。模型没下载、索引没建、索引模型不符或正在构建时，只提示缺什么、去「设置 → 语义搜索」处理，并给一个打开设置的按钮，这里不会触发下载或构建。代码在 `frontend/composables/chat/useChatSemanticSearch.js`、`frontend/lib/chat/semantic-results.js`、`frontend/components/chat/SemanticSearchPanel.vue`。

所有接口都在 `/api/semantic-search` 下，和其他 `/api` 一样受访问控制（本机网页直接用，远程需要 Token）。

| 操作 | 接口 |
|---|---|
| 查看状态（模型、索引、构建进度、自动更新） | `GET /status?account=` |
| 下载模型（显式操作，后台进行） | `POST /model/download`，进度看 `GET /model` |
| 构建或更新索引 | `POST /build?account=`，可选 `rebuild=true`、`threads=`、`max_chats=`、`only_usernames=a,b`、`include_official=true` |
| 构建进度 | `GET /build?account=` |
| 取消构建 | `POST /build/cancel?account=` |
| 查询 | `GET /query?q=…&k=10&mode=hybrid\|semantic&usernames=a,b&sender=&start_time=&end_time=&keywords=` |
| 删除索引 | `DELETE /index?account=` |

第一次使用（设置界面里的「下载」「开始构建」按钮调的就是下面这些接口）：

1. `POST /api/semantic-search/model/download`，等 `GET /api/semantic-search/model` 里 `downloaded` 变成 `true`。下载源跟随应用设置里的「语音模型下载源」（官方或 hf-mirror），只下载公开权重，不发送任何 Hugging Face 凭据。文件放在 `output/semantic_models/`。
2. `POST /api/semantic-search/build`，在 `GET /api/semantic-search/build` 看进度（已完成/总会话数、片段数、速度、预计剩余秒数）。构建期间每 10 分钟发布一次，已完成部分即可查询。
3. 查询，或在 AI 助手里直接提问。

**更新**：索引建好以后会自动跟上新消息（见下文「自动更新」）；也可以随时手动调 `POST /build`。更新只处理有变化的会话：每个会话按各分片表的最大 `local_id`、最大 `sort_seq` 和行数比对，没变的直接跳过；变了的重新切块，只有内容变了的片段（通常是最后一两段）重新向量化。什么都没变时不会加载模型。

**重建**：`rebuild=true` 全部重做。更换模型或切块规则后会自动全部重做。

**线程数**：默认 4 个线程（环境变量 `WECHAT_TOOL_SEMANTIC_THREADS` 可改，或在 `POST /build` 里传 `threads`）。批次之间会短暂让出 CPU。GPU 模型的计算在 GPU 上，线程数只影响分词等 CPU 部分；GPU 每次前向最多 16 段、2048 个 token（实测比更大的批次快）。

模型不会自动下载，第一次构建和重建也不会自动开始，都要用户手动触发。

### 自动更新

索引建好之后，后端（`semantic_search/auto_update.py`）在后台让它跟上新消息：

- **触发**：独立同步每次写入新消息都会发出 `messages` 事件（`standalone_sync/events.py`），事件里带着是哪个会话。收不到事件的后端（本机关闭了同步，或者另一个后端在负责同步），每 5 分钟检查一次同步日志（`standalone_sync/journal.py`，也带会话名）和消息库文件的修改时间；只有文件变了、日志里没有记录时，就对全部会话做一次增量检查。
- **节流**：变化停止 60 秒后再更新（一直有新消息时最多等 10 分钟），同一账号每 5 分钟最多一次。
- **低优先级**：2 个线程，批次之间停顿更长。
- **不会做的事**：同一账号有构建在跑时不启动；没有索引、或者索引需要重建（换了模型或切块规则）时不启动，第一次构建和重建都留给用户。
- **不占内存**：自动更新用到模型时，结束后立刻卸载，不会延长空闲计时（见下文）。
- 环境变量 `WECHAT_TOOL_SEMANTIC_AUTO_UPDATE=0` 可以关闭。状态在 `GET /status` 的 `autoUpdate` 里。

### 内存与空闲卸载

模型在单独的工作进程里运行（`semantic_search/embed_worker.py`，做法和语音转写的 `asr_worker.py` 一样），用的时候才启动；没有查询、也没有用户手动发起的构建，过 10 分钟就结束这个进程，内存交还系统，下次用的时候再启动。空闲时长用 `WECHAT_TOOL_SEMANTIC_IDLE_UNLOAD_SECONDS` 设置（默认 600）。

为什么要单独开一个进程：实测在 macOS 上，分词器和 ONNX Runtime 在后端进程里释放后，内存并不会还给系统（释放前后物理占用都约 540 MB）。只有结束进程才能真正收回。GPU 模型同理：PyTorch 和它在 GPU 上的缓存都在工作进程里，后端进程从不导入 PyTorch。冷启动（启动进程并加载模型）：CPU 模型约 0.5 秒；GPU 模型约 3 秒，加上第一次查询约 4 秒。

GPU 模型的工作进程（本机，torch 2.15）：载入后物理占用约 1.9 GB（RSS 0.86 GB），构建时峰值约 3.0 GB。

CPU 模型实测（本机，后端用 `WECHAT_TOOL_SEMANTIC_IDLE_UNLOAD_SECONDS=60`）：

| 时刻 | 后端进程（物理占用 / RSS） | 工作进程 |
|---|---|---|
| 查询前 | 151 MB / 170 MB | 无 |
| 查询后（模型已加载） | 264 MB / 565 MB | 489 MB / 765 MB |
| 空闲卸载后 | 169 MB / 203 MB | 无（只剩 multiprocessing 的资源跟踪进程，8 MB） |

### 多个后端

同一个数据目录可能同时跑着几个后端。同一份索引一次只允许一个后端构建（`semantic_index/build.lock`，用 `flock` 加锁）；另一个后端此时发起的构建会返回状态 `busy`。Windows 上没有这把锁。

### 工具 `wechat_semantic_search`

参数：`query`（必填，描述要找的对话）、`keywords`（可选，混合检索里关键词那一半用的精确词，默认等于 `query`）、`chat`、`sender`、`since` / `until` / `period`、`limit`、`mode`、`account`，含义与 `wechat_search_messages` 相同。

每条结果输出会话名、时间范围、片段内容（最多 8 行）和一个引用标记 `[[msg:<会话>|<消息 id>]]`，指向片段中与查询最相关的一条（关键词命中的那条优先，否则取与查询字面重合最多的一行，再否则取第一条）。模型或索引不可用时，工具返回下一步该做什么，而不是空结果。

## 存储与崩溃安全

每个账号一份，位于 `output/databases/<账号>/semantic_index/`：

- `index.sqlite`：构建状态（WAL 模式）。表 `chat` 存每个会话的签名，`chunk` 存片段文本、消息 id、时间和 float16 向量，`chunk_sender` 存发送者（用于按人过滤），`meta` 记录模型、切块规则指纹和当前发布的版本号。
- `vectors-<版本>.npy`：发布版本的向量矩阵（float16，内存映射读取）。
- `rows-<版本>.npz`：发布版本每一行对应的片段 id、起止时间、会话。

构建时，每批会话的新片段和签名在一个事务里写入；被替换的旧片段只标记为失效，不删除，当前发布版本仍能读到。发布时先写完新版本的临时文件、刷盘、改名，再在 `meta` 里切换版本号，之后才删除失效片段和旧文件。所以构建中途崩溃、被取消或发布失败，之前的索引都不受影响；下次构建从已提交的会话继续，并补发布上次没发布成功的内容。

消息库一律只读打开。独立模式的同步（`standalone_sync`）会用原子改名替换 `message_*.db`，构建期间也会发生；构建器在读每个会话前检查分片文件是否被替换（比较 inode），替换了就重新打开，读到一半遇到替换则重开全部分片再读一次。（第一次全量构建就因为没有这一步，在第 515 个会话处报 `disk I/O error` 停下；当时已发布的版本完好，修复后续跑跳过了已完成的 515 个会话。）

## 隐私

- 模型推理、索引、查询全部在本机完成，聊天内容不发送到任何地方。唯一的联网操作是用户主动触发的模型下载，只下载公开的模型文件。
- 索引里存有片段原文，和关键词索引一样位于 `output/` 下（已被 git 忽略）。不需要时用 `DELETE /api/semantic-search/index` 删除。

## 局限

- **编辑、撤回不会触发更新**：签名只看最大 `local_id`、最大 `sort_seq` 和行数，消息内容原地改变（如撤回）时，该会话不会被重新处理。需要时用 `rebuild=true`。
- 媒体内容（图片、视频、文件正文）不索引；没有转写的语音不索引。
- 发送者名称来自 `contact.db`（备注、昵称、群昵称），识别不到的群成员写成「群成员」。
- 关键词那一半依赖已建好的关键词索引，只取按时间最新的 100 条命中；关键词搜索要求每个空格分隔的词都出现在同一条消息里，所以混合模式下最好把人名、数字放进 `keywords`。
- 一个会话的全部消息读进内存后才切块、向量化，消息很多的会话单次占用内存较多（30 万条消息的会话约百 MB 级临时数据）。
- 使用时内存：CPU 模型约 1 GB（工作进程约 0.5 GB：分词器、ONNX Runtime 会话、推理缓冲）；GPU 模型约 2–3 GB（工作进程 1.9 GB，构建时到 3 GB）。后端进程这边约 0.1 GB，外加内存映射的向量矩阵（GPU 模型 1024 维约 0.8 GB，只算在 RSS 里）。空闲后会释放，见上文。
- 构建和查询共用一个工作进程，请求按顺序处理：构建进行中时，一次查询最多要等当前这一批（256 段）向量化完成，CPU 模型约 1 秒，GPU 模型约 2–3 秒。
- 自动更新只看新增的消息（事件、日志或文件修改时间），所以消息被编辑或撤回同样不会触发更新。

## 实测

只记录数量和耗时，不含任何聊天内容。

### GPU 模型（multilingual-e5-large-instruct）

2026-12-02，同一台 Mac（M4 Max，40 核 GPU），在真实数据的副本上用后端接口从下载模型到全量构建走了一遍。两次全量构建时，这台机器上另有程序在持续占用 GPU（构建开始前 GPU 利用率已在 90% 以上），所以构建耗时偏长；GPU 空闲时另测了同样调用方式的速度。

| 项目 | 结果 |
|---|---|
| 规模 | 2,517 个会话，生成 384,850 个片段（和 CPU 模型同样的切块） |
| 下载模型 | 1.14 GB，`POST /model/download` 用时 168 秒（Hugging Face 官方源） |
| 首次全量构建（`rebuild=true`） | 79.6 分钟（4,776 秒，平均 81 片段/秒），期间 GPU 一直被另一个程序同时占用。第二次在同样情况下重建，前 9 分钟 103 片段/秒，随后取消（取消后已提交的会话照常发布） |
| 正式服务上的全量重建 | 同日在 LaunchAgent 启动的后台服务上（GPU 没有别的任务，索引含当天新转写的两万条语音）：69 分钟内完成，发布 388,968 个片段，中途实测 115–125 片段/秒；之后经 MCP 调 `wechat_semantic_search` 每次 0.08–0.14 秒返回 |
| GPU 空闲时的速度 | 2 万片段按构建的调用方式（每次 256 段）112 片段/秒，折算全量向量化 57 分钟；读库、切块全部会话约 2 分钟，写入和发布另需几分钟，合计约 1 小时 |
| 内存 | 构建时后端进程峰值物理占用 0.52 GB（RSS 1.24 GB，含内存映射的向量；构建时同时查询到 0.68 GB / 1.6 GB）；工作进程峰值 3.1 GB（RSS 0.96 GB），载入后空闲时 1.9 GB |
| 空闲卸载 | 60 秒无查询后工作进程退出，后端回到 0.26 GB（RSS 0.42 GB），只剩 multiprocessing 的资源跟踪进程 |
| 冷启动 | 启动工作进程并载入模型约 2.4 秒；卸载后的第一次查询约 4 秒（含载入向量矩阵） |
| 磁盘 | 索引 2.47 GB：`vectors-*.npy` 788 MB、`rows-*.npz` 11 MB、`index.sqlite` 1.67 GB（含片段原文和 1024 维向量；副本里原来的 384 维索引删除后留下的空闲页也算在内，全新构建估计约 1.25 GB）；模型 1.14 GB |
| 增量更新（没有新消息） | 23 秒，不加载模型 |
| 查询延迟 | 200 条原话探针（k=5）：纯语义 p50 60 ms / p95 65 ms，混合 p50 83 ms / p95 149 ms；空闲卸载后的第一次查询约 4 秒；构建进行中的查询要排在当前一批（256 段，约 2–3 秒）后面 |
| 查询向量化与比对 | GPU 上向量化一条查询 p50 17 ms / p95 31 ms；38.5 万 × 1024 维暴力余弦 p50 51 ms / p95 62 ms |

检索自检（同 CPU 模型的两项）：

- **意思查询**：40 条编写的查询和编写片段，放进全部 384,850 个真实片段中：@1 0.25、@5 0.43、@10 0.50、@50 0.73，中位排名 10（CPU 模型 0.05 / 0.15 / 0.25 / 0.40，中位排名 88）。用模型卡的网页检索说明时 0.18 / 0.38 / 0.45 / 0.78，中位排名 14。
- **原话探针**：随机 200 个片段，纯语义 @1 0.31、@5 0.44；混合 @1 0.46、@5 0.86（用模型卡说明测；CPU 模型是 0.30 / 0.44 和 0.51 / 0.88，抽到的片段不同）。原话查询主要靠关键词，GPU 模型在这一项上没有提升。

### CPU 模型（bekko a8m）

2026-12-02，Apple M4 Max（16 核，128 GB），测量期间同时有其他任务在跑（系统负载 20–37），数字偏保守。

| 项目 | 结果 |
|---|---|
| 规模 | 2,517 个会话，约 290 万条可检索消息（跳过图片、表情、系统消息等之后），生成 384,849 个片段（2,483 个会话有片段） |
| 首次全量构建（4 线程） | 墙钟共约 53 分钟：第一段 18.4 分钟后因分片被替换中断（见上文），续跑 34.8 分钟；平均约 121 片段/秒（含读库与写入） |
| 后端进程峰值内存 | 1.81 GB（构建前 0.18 GB；当时模型还在后端进程里，现在分到工作进程，合计相近） |
| 磁盘 | 索引 1.06 GB（`index.sqlite` 753 MB，含片段原文和向量；`vectors-*.npy` 296 MB；`rows-*.npz` 11 MB）；模型 164 MB |
| 增量更新 | 34 秒（列出会话约 20 秒，其余为比对签名）。2,516 个会话跳过；1 个有新消息的会话重新切块，只新算 1 个片段，复用 29,764 个 |
| 查询延迟（20 条查询，k=10） | 纯语义 p50 27 ms / p95 35 ms；混合 p50 130 ms / p95 173 ms（主要是关键词检索） |
| 引用可用性 | 400 条结果的引用消息 id 全部能被 `/api/chat/messages/around` 定位 |

检索自检：

- **原话探针**：随机取 200 个片段，用中间一句原话查询，看能否找回原片段。纯语义 @1 0.30、@5 0.44；混合 @1 0.51、@5 0.88。原话查询主要靠关键词命中，混合模式明显更好。
- **意思查询**：40 条自己编写的查询和对应的编写片段，放进全部 38 万个真实片段中：@1 0.05、@5 0.15、@10 0.25、中位排名 88。真实记录里大量同话题的对话会排在编写的目标前面，这本身多半是对的结果，所以这个数只是下限；但也说明在几十万片段的规模下，单靠语义找某一段特定对话不容易，最好配合会话、时间、发送者过滤，或在 `keywords` 里给出确定的词。
