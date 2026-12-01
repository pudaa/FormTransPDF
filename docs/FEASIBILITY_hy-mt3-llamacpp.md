# Hy-MT3 模型替换 + llama.cpp 内嵌 + 安装包更新：可行性分析

日期：2026-11-30（v2，纳入老大补充的三条需求）
状态：计划确认中，Phase 0 准备就绪

## 一、结论摘要

| 议题 | 判断 | 主要依据 |
|---|---|---|
| translategemma:4b → Hy-MT3 | **建议换** | Hy-MT3 在论文场景最相关的三项（指令遵循、漏译/增译、术语一致性）上相对 Hy-MT2 分别改善 40% / 74% / 大幅下降；官方明确支持保留格式换行、专有名词、HTML 标签、学术引用。Apache 2.0，可商用可再分发。 |
| llama.cpp 内嵌 | **可行，改动集中在适配层** | 项目两条翻译链路都已走 OpenAI 兼容 `/v1/chat/completions`；llama-server 原生提供同一协议，可平替外部 Ollama。 |
| 单文件 exe → 安装包 | **可行** | Nuitka standalone（`build-nuitka/main.dist`）已产出完整目录，外层套 NSIS/Inno Setup 即可。真正的工作量在模型分发与路径迁移。 |
| GitHub Release 自动更新 | **可行，需自研更新器** | 用 GitHub Releases API 检查版本、下载安装包、校验、调起安装。国内直连下载慢，需镜像兜底。 |

### 老大补充的三条需求 → 计划调整

1. **内嵌的目的是比 Ollama 更易用、性能更好**：不能只是"把 Ollama 换个壳"。易用性 = 无需另装 Ollama、无需手动 pull 模型、无需自己启动服务；性能 = 直接控制 GPU 卸载层数（`-ngl`）、上下文、批大小、线程数，去掉 Ollama 的中间层开销，并针对论文翻译场景调参。这决定了必须做**内置引擎的独立配置面**，而不是复用外部 Ollama 的设置。
2. **模型禁止常驻占用**：阅读论文（无翻译）时显存/内存占用必须为零。原方案"启动时拉起常驻"作废，改为**按需启动 + 空闲释放**：只在真正发起翻译时加载模型，一批翻译结束后延迟 N 分钟无请求即杀掉 llama-server 进程、释放显存。这是架构级调整，见 3.4。
3. **复用 dsh-launcher 的多线程下载**：已确认其实现位于 `/d/PersonApps/dsh-launcher/dsh_host/selfupdate.py`（453–778 行），分段并行 + Range 续传 + 单连接回退 + SHA256 校验 + 进度节流，参数为实测调优（12 MB/段、最多 8 连接）。模型下载与安装包更新都复用这套，见 3.5。

**实测验证（2026-11-30）**：下载 llama.cpp CUDA 包（354 MB），单连接 curl 只有 **20 KB/s**（预计 5 小时）；换 `downloader.py` 的 8 连接分段后稳定在 **0.3 MB/s（约 15 倍）**，预计 20 分钟。分段下载器在真实 GitHub 链路上验证通过。

## 二、模型选型：为什么值得换

### 2.1 Hy-MT3 事实（官方口径，2026-11-24 发布，一周新）

- 三档尺寸：1.8B / 7B / 30B-A3B（MoE，激活 3B），102 个语种。
- 相对 Hy-MT2：误译样本占比 -43%，漏译/增译 -74%，指令遵循错误 -40%，术语错误同步下降。
- 指令遵循含：只输出译文、保留原文格式与换行、保留专有名词与 HTML 标签。
- 官方测评里 1.8B 已超过讯飞翻译、Microsoft Translator、Qwen-MT-Flash 等商用 API；30B-A3B 在非思考模式下综合最佳。
- 权重 + 代码开源协议为 **Apache-2.0**（腾讯混元仓库，无附加限制），允许商用与再分发。
- **官方直接提供 GGUF**（三个尺寸都有），README 内含 llama.cpp / llama-server 示例。

### 2.2 与 translategemma:4b 的对比

社区横评结论有分歧，要注意语料差异：

- LINUX DO 的 12 款 ≤7B 横评（论坛真实内容、黑话俗语多）：`translategemma:4b` 综合第一 90 分；`hy-mt1.5:1.8b` 只有 68.3，主要失分在黑话/俗语直译，但"中文泄漏率最低"。
- 直播字幕词表遵从率实测（280 个术语）：Hy-MT2 1.8B 词表遵从 66%、多词短语 65%；TranslateGemma 4B 分别只有 48% / 26%。

对本项目（学术论文查看与翻译）的判断：

- 论文文本以正式书面语、术语、引用标记、公式变量为主，**几乎不涉及直播黑话**，TranslateGemma 的横评优势用不上。
- Hy-MT3 专门强化了"学术引用"指令遵循：官方示例里作者名与期刊名按引用惯例保留原文不译。这正对 `src/core/translation/text.py:_build_system_prompt` 里"引用标记（如 [12]、(Smith et al., 2020)、Fig. 3）保持原样不译"的需求。
- **已实测（2026-11-30，5 类论文样张，见 `output/bench_translation_models.md`）**：结论比官方跑分克制得多——
  - ✅ Hy-MT3 明显更强的地方：**专名保留**（作者名 `Wang R、Liang L` 保持原样，TG 会译成"王锐、梁亮"）和**格式保真**（保留 `输入内容：` 引导行，TG 会丢掉）。这两条正对官方"学术引用"定位。
  - ⚠️ TG 不输甚至更好的地方：通用术语流畅度（"column-aware" Hy-MT3 译"柱体感知"偏生硬，TG 译"以列为中心的排版分析"更自然；"worksheet" Hy-MT3 译"工作表"、TG 译"练习册"更贴合教学场景）。
  - ⚠️ 速度：Hy-MT3 经 llama-server 0.8–3.3s，TG 经 Ollama 0.3–1.3s，TG 快 2–4 倍（含冷启动因素，需复测）。
  - **结论**：换 Hy-MT3 有真实收益（专名+格式），但不是碾压级差距。之前"明显优于"的推断部分成立，需按上述边界修正。

### 2.3 尺寸选择（本机 16GB RAM + RTX 4060 8GB VRAM）

| 档位 | GGUF Q4 体积 | 本机可行性 |
|---|---|---|
| 1.8B Q4_K_M | ~1.35 GB | 轻松，建议默认档 |
| 7B Q4_K_M | ~4.6 GB | 可跑，显存/内存余量足够，作为"高质量档" |
| 30B-A3B Q4_K_M | ~19.5 GB | **本机跑不动**，排除 |

## 三、llama.cpp 内嵌可行性

### 3.0 关键发现（2026-11-30 实测）：Hy-MT3 在 Ollama 上不可用

老大 pull 了 `hf.co/tencent/Hy-MT3-1.8B-GGUF:Q4_K_M` 后，我跑盲测脚本，**模型输出全是乱码** `onse }}` 或"你粘贴了一段模板文本……"。排查结论：

1. `ollama show` 显示自动生成的 TEMPLATE 是**损坏的**：
   ```
   {{ if .System }}<｜hy_begin...｜>{{ .System }}...{{ end }}{{ if .Prompt }}...{{ end }}onse }}
   ```
   `.Prompt` 分支是空的，末尾只剩 `onse }}` 残片——模型实际收到的是字面量 `{{onse}}`，翻译请求被当成"分析模板片段"。
2. 我手工构造 GGUF 内置的 Jinja 模板格式（从 blob 二进制里读出：`BOS + <｜hy_User｜> + {text}`）走 `/api/generate`，Ollama 仍会再套一层它自己那个坏模板，依旧失败。
3. **这不是模型质量问题，是 Ollama 的 Modelfile 自动推导 bug**。GGUF 里自带完整正确的 Jinja 模板（`<｜hy_begin▁of▁sentence｜>{% if ... %}<｜hy_User｜>{{ content }}<｜hy_Assistant｜>...`），但 Ollama 从 HF 导入时没解析对。

**这个发现直接强化了内置 llama.cpp 的必要性**：官方 llama.cpp 示例用 `--jinja` 参数，直接读 GGUF 内置模板、按原始 prompt 字符串推理，完全绕开 Ollama 这层。Phase 0 盲测因此改为用 llama-cpp-python 直读 GGUF（模型 blob 就在 `D:\Program Files\Ollama\models\blobs\sha256-bae6e591...942`，是标准 GGUF，可直接复用），不再走 Ollama API。

### 3.1 现状（已读源码确认）

- 精确翻译链路：`src/core/translation/engine.py` 把 pdf2zh-next 包装成 Qt 信号；`_ENGINE_SPECS` 已支持 `openai` / `ollama` 等 16+ 引擎，`base_url` 可指向任意兼容端点。
- 粗糙翻译链路：`src/core/translation/text.py` 自带 `OPENAI_COMPATIBLE_DEFAULTS`，ollama 默认 `http://localhost:11434/v1`；`translate_text` / `translate_batch` 都 POST `chat/completions`。
- 调度层 `scheduler.py` 有依赖注入点（single_fn / batch_fn / can_batch_fn），测试友好。

### 3.2 推荐形态（v2：按需启动，非常驻）

随包携带 `llama-server.exe`，**不在应用启动时拉起**。首次真正发起翻译时才以子进程启动，监听 `127.0.0.1` 上的动态端口，两条翻译链路的 `base_url` 指向它。翻译结束后进入空闲计时，超过阈值（建议 3–5 分钟，可配）无请求即杀进程、释放显存。用户界面上表现为"内置翻译引擎"，无需另装 Ollama、无需手动 pull 模型、无需自己起服务。

相比把 llama.cpp 编译成 Python 扩展嵌进主进程，子进程方案对现有 Nuitka 打包流程几乎无侵入：杀进程能彻底释放显存（Python 扩展里释放 GGUF 上下文容易残留），也方便单独升级推理后端。

### 3.3 相比 Ollama 的易用性与性能落点（需求 1）

- **易用性**：模型自动下载（见 3.5）、引擎自动启停、端口自动协商、设置面板只暴露"启用内置引擎 + 模型档位"，用户零配置。
- **性能**：直接给 llama-server 传针对论文场景调优的参数——`-ngl` 尽量卸载到 GPU（1.8B Q4 约 1.35 GB，4060 8GB 显存轻松）、`-c 8192`（官方 max_context）、`-b` 批大小、`--parallel` 控制并发；去掉 Ollama 的进程常驻与中间层开销。
- **实测生产配置（2026-11-30）**：`llama-server.exe -m <gguf> --port 18080 --jinja -ngl -1 -c 8192 -b 512` 启动成功，模型加载到 GPU，翻译正常。
  - ⚠️ **必须显式加 `--parallel 1`**：不加时 llama-server 默认 `n_slots = 4`，每个槽位 8192 上下文，显存占用翻几倍——这正是老大要避免的"常驻占显存"。论文翻译是串行请求，1 个槽位足够。
  - 日志有两个无害警告：`no API key is set and CORS allows all origins`（本机回环可接受，生产可加 `--api-key`）、`special_eos_id is not in special_eog_ids`（tokenizer 元数据小瑕疵，不影响输出）。
- **可测**：Ollama vs 内置的延迟对比已在 Phase 0 做了（见上节），TG 经 Ollama 反而更快，说明"性能更好"主要来自**可控的显存/并发**，而非裸速度——这点要如实写进产品判断。

### 3.4 引擎生命周期：按需启动 + 空闲释放（需求 2）

状态机：`STOPPED → STARTING → READY →（翻译请求刷新空闲计时）→ IDLE → STOPPING → STOPPED`。

- 触发启动：翻译链路 `text.py` / `engine.py` 在请求前调 `ensure_engine()`；首次会等待模型加载（1–3 秒），界面要给"正在加载翻译引擎"提示。
- 空闲释放：用 `threading.Event.wait(timeout)` 计时（不用 `time.sleep`，退出要能立刻醒），超时后杀 llama-server 进程；**翻译进行中禁止判定为空闲**（用活跃请求计数器守门）。
- 退出兜底：应用退出时 `wait()` 所有子进程，避免留孤儿进程占显存（dsh-launcher 有同类教训：QThread 活着时解释器退出会 abort）。
- 阅读论文零占用：只要不发翻译请求，进程始终 STOPPED，显存/内存占用为零。

### 3.5 复用 dsh-launcher 的分段并行下载（需求 3）

移植 `dsh_host/selfupdate.py` 的下载器到 `src/core/downloader.py`，用于 GGUF 模型下载和安装包更新：

- 分段：`_split(total, workers)` 按 12 MB 切段，最多 8 连接；小于 4 MB 走单连接。
- 续传：`_fetch_part` 带 `Range: bytes=start-end`，断流按已收字节续传，单段最多重试 3 次。
- 回退：服务端不支持 Range（非 206）或任何一环异常，安静退回单连接（慢但下得到）。
- 校验：体积 + SHA256（`_verify_digest`），GGUF 从 HF/ModelScope 的 API 拿摘要；PE 头校验仅用于安装包。
- 进度：`_Progress` 按 512 KB / 120 ms 节流，在锁内回调，避免跨线程刷屏。
- 覆盖：`DSH_DL_WORKERS` 环境变量对应改成 `FORMTRANS_DL_WORKERS`，方便沙箱/慢网时手工调连接数。

### 3.6 必须处理的点

1. **模型不进安装包，随包只带推理二进制。** GGUF 下载到 `%USERPROFILE%\FormTransPDF\models\`；HF + ModelScope 双通道（国内 HF 慢）。安装包体积可控制在几十 MB。
2. **采样参数与 prompt 要改。** 现有代码统一用 `temperature=0.2` 和"学术论文翻译助手"system prompt；Hy-MT3 官方推荐 `temperature=0.7 / top_p=0.6 / top_k=20 / repetition_penalty=1.05`，且明确说明模型**没有默认 system_prompt**，并提供了术语表/分隔符/结构化数据等模板。内置引擎应走独立的一套参数与 prompt，避免影响外部 API 服务。
3. **批量格式风险。** `translate_batch` 用 `<<<<n>>>>` 编号，1.8B 小模型可能不守格式；已有 `BatchFormatError` 回退逐段机制，但会退化成大量串行请求。建议内置引擎档降低批段数上限或关闭批量。
4. **已实测（2026-11-30）**：pdf2zh-next 用 openai SDK 构造 client，传 `api_key=None` 或 `''` 都会抛 `OpenAIError: Missing credentials`；**必须传非空 dummy key**（如 `"dummy"`）才能连本地 llama-server。Phase 2c 接入时 `openai_api_key` 要设成非空的占位值。

## 四、安装包与 GitHub 自动更新

### 4.1 安装包

- 现有 `build_nuitka.ps1` 默认 standalone，已产出 `build-nuitka/main.dist/` 完整目录；外层套 NSIS（开源、CI 友好、支持静默安装）或 Inno Setup 即可生成 setup.exe。
- 注意 `README.md` 记载：打包后输出目录自动变为 `%USERPROFILE%\FormTransPDF\output\`。安装到 `Program Files` 后路径逻辑要重新核对，模型与配置继续放用户目录，避免 UAC 写入问题。
- Apache-2.0 要求分发时随附 LICENSE 与 NOTICE，安装包里要带上。

### 4.2 自动更新

- 自研轻量更新器：启动时（或菜单手动触发）请求 `/repos/pudaa/FormTransPDF/releases/latest`，比对 `tag_name` 与 `src/__init__.py` 的 `__version__`（当前 1.1.0）；发现新版本时下载安装包 → 校验 SHA256 → 调起安装。
- 国内直连 GitHub Release 下载慢，需要镜像兜底（如 gh-proxy 类服务或自备镜像）；这一点直接影响用户体验，不能省略。
- 建议"检查更新"默认只提示、不静默安装，安装动作由用户确认。
- 模型文件与程序版本解耦：更新器只管程序包，模型按需独立下载，避免每次版本更新重复拉 1.35GB。

## 五、Phase 2c 实施记录（2026-11-30 晚，已完成）

接入方式：`local` translator key + 全局引擎单例（`src/core/local_engine.py`），两条翻译链路共用。

### 已落地代码

- `src/core/model_manager.py`：模型定位/下载。优先复用 Ollama 已有的同 SHA256 blob（省 1.35 GB），否则从 ModelScope 分段下载（HF 备选）。
- `src/core/local_engine.py`：`make_launcher()` 启动真实 llama-server 子进程（动态端口、`--alias local-model`、Windows 下 `CREATE_NO_WINDOW`）、`get_local_engine()` 单例、`__del__` + atexit 双重兜底防孤儿进程。
- `src/core/engine_lifecycle.py`：新增 `server_args()`（锁定实测参数）+ `__del__` 兜底。
- `src/core/translation/text.py`：`local` 分支（`_local_payload` 用官方 prompt/采样参数），关闭批量。
- `src/core/translation/engine.py`：`local` 引擎规格 + acquire/release 包裹整篇 PDF 翻译。
- `src/ui/panels/settings.py`：设置面板加"内置引擎（推荐）"选项。
- `src/ui/windows/main_window.py`：closeEvent 关闭引擎。

### 实施中实测发现并修复的 bug（全部有测试或端到端验证）

1. **`cfg.model_path` 没被设置** → server 用空模型路径启动，`/v1/models` 永远为空。已在 `make_launcher` 里把 `ensure_model()` 结果写回 cfg。
2. **`/health` 就绪 ≠ 模型就绪** → `/health` 在模型加载前就返回 ok，此时发翻译请求会 400 "model not found"。改为轮询 `/v1/models` 非空才算就绪。
3. **llama-server 要求请求带 `model` 字段且要匹配** → 加 `--alias local-model`，payload 统一填 `model: "local-model"`。
4. **openai SDK 传 `api_key=None/''` 抛 Missing credentials** → dummy key 必须是非空字符串。
5. **不显式 `--parallel 1` 会开 4 槽位** → 显存翻几倍，已锁定为 1。
6. **孤儿进程** → `__del__` + atexit + closeEvent 三重兜底。

### 端到端验证结果

- 文本翻译：`translate_text(..., {'translator':'local'})` → "所提出的方法保留了两列结构（Smith et al., 2020）。"（引用标记原样保留 ✅）
- 空闲释放：idle_timeout=0.5s 时，翻译后 2 秒状态从 idle → stopped、is_loaded=False（显存已释放 ✅）
- 全量测试：90 passed

## 五·Phase 3 实施记录（2026-11-30 晚，进行中）

### 已完成

- **NSIS 安装包脚本**：`installer/FormTransPDF.nsi`。每用户安装到 `$LOCALAPPDATA\FormTransPDF`（免 UAC），随包携带 `llama-bin/`（llama.cpp 二进制），卸载保留用户数据（模型/译文在 `%USERPROFILE%\FormTransPDF\`）。
- **构建脚本**：`installer/build_installer.ps1`，串起 Nuitka → 生成带版本号的 NSIS 脚本（UTF-8 BOM）→ makensis 编译。
- **更新器**：`src/core/updater.py`。GitHub Releases API 主路径 + Atom feed 兜底；版本比较支持 `v` 前缀与补零；下载复用分段下载器；SHA256 校验；资产名兼容新旧两种（新 `FormTransPDF-setup.exe`、旧 `FormTransPDF_nuitka.exe`）。
- **UI 入口**：设置面板"检查更新"按钮，后台 QThread 检查，只提示不自动安装。
- 更新器 8 项单测通过；真实 API 检查通过（检测到仓库 v1.1.1，旧资产名正确识别）。

### 实测坑

- NSIS 3.13 靠 BOM 识别 UTF-8：脚本必须存为 UTF-8 **with BOM**，否则报 `Bad text encoding`。构建脚本已处理。
- 安装包原始数据 1.67 GB（770 MB 主程序 + 354 MB llama.cpp CUDA 二进制 + 其他），LZMA 压缩耗时长。输出约 300-500 MB。
- GitHub Release 现有 v1.1.1 只有旧资产名，更新器已兼容。

### 验证结果（老大 2026-11-30 22:25 亲自安装）

- 老大把安装包装到了 `D:\Program Files\FormTransPDF\`，程序文件与 `llama-bin/llama-server.exe` 均到位 ✅
- 我原本要做的静默安装测试取消（老大已装），测试目录无残留。

### 覆盖安装加固（收到"后续直接覆盖安装"后补的）

- `RequestExecutionLevel` 从 `user` 改为 `highest`：装到 Program Files 需要写权限。
- 新增运行检测：覆盖安装时若 FormTransPDF 还在运行，弹窗提示先退出（exe/dll 被占用会导致"装完还是旧版"）。静默安装跳过提示。
- `InstallDirRegKey` 保留：覆盖安装自动指向原安装目录。
- 正在重新编译带这些修复的安装包（约 10 分钟）。

### 待完成

- 重新编译完成后，老大可用新包覆盖安装验证提示逻辑
- 发布流程文档已完成（`installer/README.md`）

## 五·旧、建议的分阶段路线（历史记录，Phase 0/2a/2b/2c 已完成）

- **Phase 0 — 验证（老大执行下载）**：本机 `ollama pull hf.co/tencent/Hy-MT3-1.8B-GGUF:Q4_K_M`，我准备盲测脚本与论文片段，A/B 对比 translategemma:4b，重点看术语、引用标记、公式、换行保留。**沙箱下载慢，这条命令由老大执行。**
- **Phase 1 — 最小切换**：设置面板加 Hy-MT3 预设，改采样参数与 prompt，仍走外部 Ollama，验证论文翻译质量与速度。
- **Phase 2a — 下载器骨架（不依赖 UI/翻译链路）**：移植分段并行下载器到 `src/core/downloader.py`，纯逻辑层 + 单测，可用小文件验证续传与回退。
- **Phase 2b — 引擎生命周期骨架（不依赖 UI）**：`llama-server` 子进程管理器，按需启动、空闲释放、崩溃重启，纯逻辑层 + 单测（用假进程验证状态机）。
- **Phase 2c — 接入 UI 与翻译链路**：设置面板加"内置引擎"，模型首次下载、状态提示、两条翻译链路的 base_url 切换；做 Ollama vs 内置的性能对比。
- **Phase 3 — 分发**：NSIS 安装包 + GitHub 更新器（复用 2a 下载器）+ Release 流水线。

每个 Phase 完成后单独确认再进入下一阶段。**现在从 Phase 0 + Phase 2a/2b 骨架开始并行准备。**

## 六、明确标注为推断的部分

- Hy-MT3 在论文场景优于 TranslateGemma 的结论，基于官方跑分与场景特性推断，未经本项目真实语料验证。
- ~~pdf2zh-next 接入 llama-server 时需要 dummy api_key~~ → 已实测确认：必须传非空占位 key。
- 1.8B 批量翻译编号格式稳定性未测，需实测决定批量策略。
- 空闲释放阈值 3–5 分钟是拍脑袋值，要按"一次翻译结束后用户多久会再发起下一次"实测调整。
- llama-server 的实际参数（`--parallel` / `-b` / `-ngl`）需拿到二进制后跑 `llama-bench` 定，不能照搬官方示例。
