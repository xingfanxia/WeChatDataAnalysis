# 语音转文字：在 Apple 芯片的 GPU 上跑

微信语音在本机转成文字。转写结果进 `wechat_get_voice_transcript`（MCP / AI 助手）、聊天页的转写显示和语义搜索索引。上游自带的几个模型在 Mac 上都只用 CPU；fork 加了一个在 Apple 芯片 GPU 上运行的模型，是实测里中文最准的一个。

## 什么在哪儿跑

| 模型（设置里的名字） | id | 运行时 | 设备 | 安装 |
|---|---|---|---|---|
| Zipformer CTC | `zipformer-small-ctc-int8` | sherpa-onnx | CPU | `voice-transcription` |
| Qwen3-ASR 0.6B · CPU | `qwen3-asr-06b-onnx-int4` | onnxruntime | CPU | `voice-transcription` |
| Turbo | `turbo` | faster-whisper | CPU / NVIDIA | `voice-transcription` |
| Qwen3-ASR 0.6B · GPU | `qwen3-asr-06b-hf` | PyTorch | 只认 NVIDIA CUDA | Windows 上由应用下载 GPU 组件 |
| **Qwen3-ASR 1.7B · Apple GPU**（fork） | `qwen3-asr-17b-mlx-int8` | MLX（`mlx-audio`） | Apple GPU（Metal） | `voice-transcription-apple` |

- Apple GPU 模型是 [`mlx-community/Qwen3-ASR-1.7B-8bit`](https://huggingface.co/mlx-community/Qwen3-ASR-1.7B-8bit)：Qwen3-ASR-1.7B（Qwen 团队，Apache 2.0）转成 MLX 格式、权重 8 位量化，固定在提交 `a8379a2e`，9 个文件约 2.47 GB，下载后逐个核对 sha256。运行库 `mlx-audio` 0.6.9 和 `mlx` 是 MIT 许可。
- 推理设备里多了「Apple GPU」（接口里的 `device` 值是 `metal`）。在 Apple 芯片的 Mac 上，设备开关里的 GPU 选项就是它；别的电脑上仍是 NVIDIA GPU。选中这个模型时设备自动切到 Apple GPU；Whisper（Turbo）没有 Metal 版本，从 Apple GPU 模型换成 Turbo 时按 CPU 运行。
- 模型在单独的语音工作进程里加载（和其他模型一样：`asr_worker.py`，空闲 120 秒退出、交还内存），应用进程不导入 MLX。工作进程设了 `HF_HUB_OFFLINE`，识别时不联网。
- 120 秒以内的语音整段识别（积压里超过 60 秒的只有 43 条），更长的在停顿处切段。语言设置 `zh`（默认）时提示模型「Chinese」，中英混说照样会写出英文单词。
- 没装 `voice-transcription-apple`、或者不是 Apple 芯片时，模型列表照常显示这个模型，并写明缺什么；状态接口的 `reason` 也会说明。别的模型不受影响，桌面打包版不含这个依赖，照常启动。

## 为什么选它（实测，2026-12-02）

机器：Apple M4 Max（16 核 CPU、40 核 GPU）、128 GB，macOS 27。测量期间另一个任务也在用 GPU 跑嵌入模型（多数测量开始时 GPU 占用已在 90% 以上），速度数字偏保守，表里注明了测量时的负载。

**账号里的语音**：21,434 条有音频，其中 1,180 条带微信自带转写；需要本机转写的积压 20,250 条，共 49.2 小时音频。中位时长 5.8 秒，90% 在 18.5 秒以内，超过 60 秒的 43 条。

**两套参照**：

- 微信自带转写：从带自带转写的语音里随机抽 260 条，再加 60 条 20 秒以上的（共 320 条、74 分钟音频）。微信的转写本身也有错，所以这里的数字是「和微信结果的不一致率」，不是对人工校对稿的错误率。
- 合成集：自己写的 44 句（40 句短句、4 段 15–20 秒的长语音；其中 14 句中英混说，如「这个 PR 我已经 review 过了」，还有数字、金额、日期），用 macOS `say` 的 9 个普通话声音朗读，再经过一次 SILK 编解码，模拟微信语音的音质。
- 两边都先做同样的归一化再算字错误率（CER）：繁转简、全半角、去标点和空白、英文小写、阿拉伯数字转中文读法（年份逐位读）、「两」记作「二」。

**结果**（同一批语音；RTF = 识别耗时 ÷ 音频时长；积压耗时按每条耗时对时长的线性拟合，代入 20,250 条、49.2 小时推算，不含 SILK 解码；内存是工作进程的峰值物理占用）：

| 模型 | 运行时 · 设备 | 微信一致率 CER | 其中 ≤10 秒 | 合成集 CER | 其中中英混说 | RTF | 积压耗时 | 冷启动 | 峰值内存 |
|---|---|---|---|---|---|---|---|---|---|
| **Qwen3-ASR 1.7B 8 位**（选用） | mlx-audio · GPU | **4.35%** | **4.04%** | **7.7%** | **14.7%** | 0.049–0.066 | 约 1.6–3.6 小时 | 1.8 秒 | 5.1 GB |
| Qwen3-ASR 1.7B 4 位 | mlx-audio · GPU | 4.57% | 4.36% | 10.6% | 20.1% | 0.034–0.041 | 约 2.1 小时 | 1.9 秒 | 4.2 GB |
| Qwen3-ASR 1.7B bf16 | qwen3-asr-mlx · GPU | 4.66% | 4.43% | 8.1% | 14.2% | 0.074–0.076 | 约 3.8 小时 | 1.7 秒 | 见下 |
| Fun-ASR-Nano-2512 | mlx-audio · GPU | 4.71% | 4.71% | 15.1% | 20.6% | 0.034 | 约 1.9 小时 | 2.0 秒 | 4.0 GB |
| FireRedASR2-AED | mlx-audio · GPU | 4.81% | 4.75% | 8.1% | 17.3% | 0.166 | 约 7.0 小时 | 2.3 秒 | 见下 |
| SenseVoice Small | mlx-audio · GPU | 4.86% | 5.32% | 18.4% | 28.7% | 0.008 | 约 0.5 小时 | 1.4 秒 | 见下 |
| Qwen3-ASR 0.6B 8 位 | mlx-audio · GPU | 5.28% | 5.32% | 14.4% | 22.7% | 0.022–0.039 | 约 1.0 小时 | 0.9 秒 | 3.5 GB |
| Qwen3-ASR 0.6B bf16 | PyTorch 2.9.1 · MPS | 5.35% | 5.68% | 14.3% | 23.5% | 0.170 | 约 8.3 小时 | 13 秒 | 16 GB |
| GLM-ASR-Nano-2512 8 位 | mlx-audio · GPU | 5.47% | 6.32% | 11.6% | 18.2% | 0.027 | 约 1.4 小时 | 1.8 秒 | 5.1 GB |
| Qwen3-ASR 0.6B int4（现有 CPU 模型） | onnxruntime · CPU 4 线程 | 6.05% | 6.82% | 16.3% | 26.8% | 0.100 | 约 5.0 小时 | 1.7 秒 | 3.6 GB |
| MiMo-V2.5-ASR 4 位 | mlx-audio · GPU | 6.19% | 8.71% | 14.9% | 23.2% | 0.139 | 约 6.9 小时 | 55 秒 | 见下 |
| Whisper large-v3-turbo | mlx-audio · GPU | 10.11% | 12.00% | 12.6% | 18.7% | 0.032 | 约 2.2 小时 | 3.0 秒 | 3.4 GB |
| Zipformer CTC（现有默认） | sherpa-onnx · CPU 4 线程 | 13.22% | 17.04% | 42.2% | 54.3% | 0.005 | 约 0.3 小时 | 0.3 秒 | 0.5 GB |

- 选 Qwen3-ASR 1.7B 8 位：两套参照上都最准。和最好的 CPU 模型（Qwen3-ASR 0.6B int4）比，与微信结果的不一致少了约四分之一（4.35% 对 6.05%，自助抽样 95% 区间 1.2–2.2 个百分点），合成集的错误少一半以上（7.7% 对 16.3%，中英混说 14.7% 对 26.8%）；同时更快（RTF 0.05–0.07 对 0.10）。
- 和第二梯队（Fun-ASR-Nano、SenseVoice）在微信一致率上差距小（SenseVoice 的差距统计上显著，Fun-ASR 不显著），但合成集上差得多，主要差在中英混说和数字，这正是 AX 语音里常见的。FireRedASR2-AED 的纯中文合成句最准（1.4%，选用的是 2.6%），但中英混说差、慢 3 倍。
- 4 位版本快约 1.5 倍，合成集错误多约四成；积压只需一次性跑几个小时，所以要准确率。
- 同样的 1.7B 权重换 `qwen3-asr-mlx`（bf16，依赖更少）：更慢、略差，峰值内存也异常（见下），不用。
- PyTorch MPS 能跑（现有 `qwen-hf` 后端换成 `mps` 设备即可，准确率与 MLX 版相同），但同样的 0.6B 比 MLX 8 位慢约 7 倍、占 16 GB，所以没有沿这条路实现。

**速度的复测**：只取前 120 条真实语音（20 分钟音频），按 1.7B 8 位、1.7B 4 位、0.6B 8 位、bf16 的顺序连测两轮：

| 模型 | 第一轮 RTF（条/秒） | 第二轮 RTF（条/秒） | 全量那次 RTF |
|---|---|---|---|
| Qwen3-ASR 1.7B 8 位 | 0.049（2.1） | 0.051（2.0） | 0.066 |
| Qwen3-ASR 1.7B 4 位 | 0.034（3.0） | 0.034（3.0） | 0.041 |
| Qwen3-ASR 0.6B 8 位 | 0.039（2.6） | 0.022（4.6） | 0.022 |
| Qwen3-ASR 1.7B bf16（qwen3-asr-mlx） | 0.076（1.3） | 0.057（1.8） | 0.074 |

两轮期间另一个任务的 GPU 工作没有停（开始前 GPU 占用 69–98%，系统负载 6–52），同一模型的波动主要来自它。

**真实批量**：用 worktree 的后端在账号数据的副本上发起批量任务（接口和服务一样，含 SILK 解码、临时文件、写缓存），跑 5 分钟后取消：本机转写 3.5 条/秒，这段语音平均 8.5 秒/条（积压的平均是 8.7 秒），开始时 GPU 占用 97%（另一个任务在用）。照这个速度 20,250 条约 1.6 小时；按上面的 RTF 0.05–0.066 推算是 2.5–3.3 小时。实际在 1.5–3.5 小时之间，取决于 GPU 上同时还有什么。工作进程常驻约 3.0 GB，峰值 5.0 GB。

**内存**：SenseVoice、`qwen3-asr-mlx` bf16、FireRedASR2 和 MiMo 的工作进程峰值物理占用分别到了 61、67、42、110 GB（MLX 自己统计的峰值只有 2.7、5.8、6.2、8.8 GB），原因没有深究；这也是不选它们的理由之一。选用的模型峰值 5.1 GB（MLX 统计 4.1 GB），空闲 120 秒后工作进程退出、全部交还。

**没有测的**：whisper.cpp（Metal / Core ML）和 sherpa-onnx 的 Core ML 执行器——前者只有 Whisper 系列，Whisper large-v3-turbo 的中文已经明显落后；后者要单独编译，而 sherpa-onnx 能跑的中文模型（Zipformer、Paraformer、SenseVoice）在 MLX 上已有同类结果。

## 给后台服务装上

服务直接用仓库的 `.venv`。默认的 `uv sync --no-editable` 不装任何语音依赖，状态接口会报 `dependencyAvailable: false`。

```bash
cd ~/projects/_forks/WeChatDataAnalysis
uv sync --no-editable --extra voice-transcription --extra voice-transcription-apple
tools/fork/service.sh restart
```

- `voice-transcription`：上游的 CPU 模型和 OpenCC（所有模型都要用它把结果统一成简体）。fork 顺带修了 macOS 上缺 `sherpa-onnx-core` 导致 Zipformer 加载失败的问题（`libonnxruntime.dylib` 在那个包里）。
- `voice-transcription-apple`：`mlx-audio`，带上 `mlx`、`mlx-metal`、`transformers`（与 `voice-transcription-gpu` 同为 5.17.0）、`scipy` 等，装好约 400 MB。只在 Apple 芯片的 macOS 上安装，其他平台这个 extra 为空。
- 注意：锁文件按平台分叉，Apple 芯片上即使不装这个 extra，`certifi`、`filelock`、`requests`、`urllib3` 也会升到 `mlx-audio` 要求的版本。

## 下载和选择模型

界面：设置 → 语音转文字 → 「Qwen3-ASR 1.7B · Apple GPU」→ 下载 → 选择。下载源跟随同一页的「模型下载源」（官方或 hf-mirror），只下载公开权重，不发送 Hugging Face 凭据；文件放在数据目录的 `voice_models/qwen3-asr-17b-mlx-int8/`。

接口（后台服务在 10400 端口时）：

```bash
B=http://127.0.0.1:10400/api/chat/media/voice/transcription
curl -s -X POST $B/models/qwen3-asr-17b-mlx-int8/download          # 返回 jobId
curl -s $B/models/downloads/<jobId>                                  # status 变成 done
curl -s -X PUT $B/settings -H 'Content-Type: application/json' -d '{"model":"qwen3-asr-17b-mlx-int8"}'
curl -s $B/status | jq '{available, model, device, backend, appleGpu, reason}'
```

`available: true`、`device: "metal"` 就可以用了。

## 跑完积压的语音

```bash
curl -s -X POST $B/batch -H 'Content-Type: application/json' -d '{}'      # 默认账号；返回 jobId
curl -s $B/batch/<jobId> | jq '{status, total, completed, success, native, cached, failed, percent, error}'
curl -s -X DELETE $B/batch/<jobId>                                    # 需要时取消；已转写的保留
```

- 实际跑完的一次（2026-12-02，LaunchAgent 启动的后台服务，设备 `metal`）：21,486 条用时 91 分钟，成功 21,441 条（其中 1,186 条是微信自带转写），失败 45 条。前 15 分钟 GPU 还被另一个任务占着，约 2.4 条/秒；之后约 4 条/秒。
- 不写 `account` 时用默认账号（`GET /api/chat/accounts` 里的 `default_account`）；多账号时写 `{"account":"<账号目录名>"}`。
- 批量任务先扫出全部语音，有微信自带转写的直接算完成（`native`），其余逐条用当前模型识别，结果写进 `_cache/voice_transcripts.sqlite3`。中途取消或服务重启后再发起一次，已完成的命中缓存（`cached`），很快跳过。
- 只有一个工作进程，串行识别（`concurrency` 对这类模型固定为 1）。
- 语音数据缺失（媒体库里没有，本账号 44 条）的消息记为失败，`error` 是最后一条失败的原因。
- 贪心解码偶尔会陷入重复、一直写到输出上限（第一次试跑时约 400 条里 1 条：26 秒的语音写出 8,192 个字，卡了 89 秒）。现在输出长度按时长封顶（每秒音频 20 个 token，另加 64），撞到上限就加重复惩罚（1.2）重来一次；仍撞上限则这条记为失败，不写缓存。修复后同一条语音 5 秒内得到正常结果。
- 跑完后语义搜索不会自动收进新转写（索引只在会话有新消息时更新该会话），需要重建一次：`POST /api/semantic-search/build?account=<账号目录名>&rebuild=true`（见 [semantic-search.md](semantic-search.md)）。关键词搜索本来就不索引语音转写。

## 换模型时缓存怎么处理

缓存键不变：`(server_id, 语音内容哈希, 模型标识, 语言)`，模型标识是 `<id>@<revision>:<backend>:v<cacheVersion>`。已有的转写一条不动、一直有效。

- **识别（单条、批量）只认当前模型的缓存。** 换到 Apple GPU 模型后，批量任务会把之前其他模型转过的语音用新模型再转一遍。这是有意的：新模型准得多，GPU 上全量重转也只要几个小时。
- **只读查询会退回其他模型的结果。** `cache_lookup`（聊天页、`wechat_get_voice_transcript`）先找当前模型的转写，没有就用其他模型最近的一条非空转写，返回的 `model` 是实际产出它的模型。换模型后，已有的转写不会从界面和 MCP 里消失。
- 语义索引一直读全部模型的转写，同一条语音取最新的那条。
- 删除转写缓存（设置里的按钮）照旧删除本应用生成的全部转写，不分模型。

## 限制

- 只在 Apple 芯片的 Mac 上可用；Intel Mac 和其他平台没有这个选项。
- 桌面打包版没有带 `mlx-audio`，选不了这个模型。
- 准确率是和微信自带转写比的「一致率」，不是对人工校对稿的错误率；合成测试集是 macOS 自带的朗读声音，比真人语音干净。
