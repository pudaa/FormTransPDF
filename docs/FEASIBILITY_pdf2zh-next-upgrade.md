# pdf2zh-next / BabelDOC 升级可行性

> 日期：2026-12-13 ｜ 对应 docs/PRODUCT_DIRECTION.md 的 Phase 6
> 结论：**能升，第一步几乎零代码改动；但真正想要的质量改进卡在上游依赖 pin 上，建议分两步。**

## 1. 版本现状

| 包 | 本项目实际安装 | 最新发布 | 发布时间 | 落差 |
|---|---|---|---|---|
| pdf2zh-next | **2.9.0** | **2.10.2** | 2026-11-07 | 1 个 minor |
| BabelDOC | **0.6.2** | **0.8.2** | 2026-12-08 | 2 个 minor（跨 Rust 重写） |
| Python | 3.11.15 | — | — | 满足要求 |

实测环境：D:/DevVmEnv/Anaconda_envs/envs/formtranspdf（不是项目目录下的 .conda）。同环境：PyMuPDF 1.25.2、PySide6 6.11.1、qasync 0.28.0、onnxruntime 1.26.0、pydantic 2.11.10。

**关键约束**：pdf2zh-next 2.10.2 的 requires_dist 写死 babeldoc<0.8.0,>=0.7.1。
→ **升级到最新 pdf2zh-next 只能拿到 BabelDOC 0.7.1，拿不到 0.8.2**，而 0.8.1 才是质量改进的大头。这是整个升级决策的瓶颈。

## 2. 第一步的收益（2.9.0 → 2.10.2 + BabelDOC 0.7.1）

| 收益 | 价值 | 说明 |
|---|---|---|
| **安全修复** GHSA-h972-phhq-7368、GHSA-wrv8-h9rp-6fqq（影响 BabelDOC ≤0.6.4） | **高** | 本应用会打开从网上随机下载的 PDF，当前版本正处在受影响区间。这是升级最硬的理由 |
| PDF 解析链路 Rust 重写（parser / detector / layout / 排版 / 写出） | 高 | 影响 engine.py:192 的 3~4 秒导入、整篇耗时、大论文内存峰值 |
| 首页水印不再写入 PDF 内容（WatermarkOutputMode 保留，仍决定命名与文件数） | 中 | engine.py:268 的 no_watermark 从「去水印」退化为「仅影响命名」，逻辑仍安全 |
| 新增解析资源上限 ParserResourceLimitError（畸形 PDF 不再拖死进程） | 中 | 需要在 UI 上翻成人话错误 |
| 去掉 bitstring 依赖 | 低 | 消除该包 5.0 导入失败的老坑 |

## 3. 第二步才有（BabelDOC 0.8.x，等上游放开 pin）

| 收益 | 价值 | 对本项目的意义 |
|---|---|---|
| 绘图保真修复（内联图 / Type3 字形 / 软遮罩） | 高 | 论文里的图不再丢字或损坏 |
| 按 PDF 结构检测纯图扫描件 + 段落级 OCR；adaptive_ocr_mask 深底白字；remove_occluded_text | **高** | 直击现有 auto_enable_ocr_workaround 对 Zotero「整页背景图」误判的痛点 |
| 三态 ocr_mode（auto/on/off），旧参数自动迁移 | 中 | 可去掉 engine.py:255 的 try/except 兜底 |
| 公式横线（分数线 / 根号线）跟随公式保留 | 中 | 论文公式场景 |
| 自动术语提取保留并优先用户词条 | 中 | 现在为了绕开 JSON 解析错误直接 no_auto_extract_glossary=True 关掉了 |
| ToUnicode / CMap 修复 | **高** | 复制译文不再出现 CJK 兼容字符错误——中文阅读器的核心体验 |
| 依赖进一步瘦身（去掉 uharfbuzz / rtree / pyzstd / Levenshtein 等） | 中 | 抵消 Rust 扩展带来的体积增量 |

## 4. 破坏性变更：逐个核对后为零漂移

对本项目实际依赖面，把 2.9.0 与 2.10.2 源码逐项比对：

- SettingsModel 字段集完全一致：translation.output / lang_in / lang_out / no_auto_extract_glossary、pdf.auto_enable_ocr_workaround、pdf.watermark_output_mode、translate_engine_settings 全部保留
- 24 个翻译引擎设置类完全一致，TRANSLATION_ENGINE_METADATA_MAP 键名未变
- translator_impl 下 16 个模块名一致 → engine.py:36-61 的 Nuitka 预导入清单不用改
- do_translate_async_stream(settings, file) 签名一致；BabelDOCConfig 仍存在于 pdf2zh_next.high_level
- from pdf2zh_next.config import ConfigManager 仍可用
- 输出命名未变：仍为 {basename}.{lang_out}.mono.pdf / .dual.pdf → 历史分组与 sidecar 判定继续成立
- 子进程机制两版一致（都是 multiprocessing + AsyncCallback 30 分钟超时）——这不是本次升级引入的风险

真正要处理的只有 3 条：

| 变化 | 受影响位置 | 改法 |
|---|---|---|
| BabelDOC 0.7.x 强制 pymupdf>=1.26.7,<2（现 1.25.2） | records.py:59 的 import fitz、ui/pdf/* | 升级后跑全量渲染回归；fitz 别名仍可用 |
| 0.7.x 构造 TranslationConfig 会打弃用警告；BabelDOCConfig 实际未被使用 | engine.py:211 | 删掉 self._BabelDOCConfig，减少一个未来断点 |
| **0.8.x 才有**的语义漂移（届时必踩）：auto_enable_ocr_workaround 变 legacy 映射到 ocr_mode=auto；页面 ≥80% 判为无文字扫描页会抛 ScannedPDFError | engine.py:255 | 届时改为显式 ocr_mode=on（宁可 OCR 也不中断），并单独 catch ScannedPDFError 给中文提示 |
## 5. 顺带必须修的隐患：requirements 没有上限

现在写的是 pdf2zh-next>=2.8.0，无上限。任何人重建环境都会被动跳到 2.10.2 + BabelDOC 0.7.1——「没打算升级的人被迫升级」，而升级与不升级的产物行为不一致，排查会很难。

建议改成受控版本：

```
pdf2zh-next>=2.9.0,<2.11
babeldoc>=0.6.2,<0.7
```

## 6. 验证方案（5 篇论文 × 6 个指标）

**5 篇样本**（覆盖全部风险面）：

1. 双栏 IEEE/ACM 会议论文（公式、图表密集）→ 看公式是否错位、双栏是否串栏
2. arXiv LaTeX 预印本（长参考文献 + 超链接）→ 看引用编号与书签
3. Zotero 导出的「整页背景图 + 文本层」PDF → 验证扫描误判不回归（这正是 auto_enable_ocr_workaround 存在的理由）
4. 100 页以上大论文 → 压 30 分钟子进程超时与内存峰值
5. 含中文混排的 PDF → 看字体回退与译文复制

**6 个指标**：

1. .zh.mono.pdf / .zh.dual.pdf / .zh.glossary.csv 是否照旧生成，.zh.srcinfo.json 是否正常写入
2. finish 事件里 mono_pdf_path / dual_pdf_path / total_seconds 是否有值（engine.py:379-396 是 getattr 防御式读取，缺字段会**静默变 None**，必须显式断言）
3. 历史面板能否按后缀正确分组、_clean_name() 能否剥掉 .no_watermark
4. 同一 PDF 连翻 3 次，内存是否回落（子进程泄漏是已知关注点）
5. 单篇耗时对比 2.9.0 基线
6. Nuitka 产物冷启动 + 成功翻译

## 7. 风险

| 风险 | 说明 |
|---|---|
| **Nuitka 打包（唯一真风险）** | 0.7.x 由 hatchling 改 maturin 打包，包内是 abi3 编译扩展（.pyd）。要确认构建脚本把它当扩展模块收集、而不是当数据文件漏掉；漏掉的表现是「开发环境正常、打包后 ImportError」。必须实际跑一次打包验证，这是第一步的验收门槛 |
| 体积 | 轮子 5.8 MB → 10.9 MB（+5.1 MB 压缩）；安装后估计 20~25 MB（未实测），对 692 MB 产物约 +3%~5%，可接受 |
| Python 版本 | 3.11.15 同时满足两边；注意 BabelDOC 0.8.x 已不支持 3.10 |
| qasync 冲突 | 未发现：两版都是「子进程 + 线程 IPC + AsyncCallback」，现有 engine.py:346 的 async generator 封装照旧可用 |
| 能力边界 | 子进程 30 分钟硬超时（两版一致），超长论文可能被中断 |
| issue 层面 | 本次 GitHub 搜索接口多次返回空，issue 维度的已知 bug 未采信；以上结论来自 release notes、PyPI 元数据与源码比对 |

## 8. 建议

**Phase 6 只做第一步**：升级到 2.10.2 / BabelDOC 0.7.1 + 收紧 requirements 版本区间 + Nuitka 打包验证 + 5 篇论文回归。

**不建议一步到位到 0.8.2**：只能 pip install --no-deps 硬顶掉 pin，上游不认这个配套组合，生产不可接受（仅可作技术预研）。

BabelDOC 0.8.x 等 pdf2zh-next 放开上限后再做，届时一次性收走绘图保真、扫描件 OCR、公式横线、CJK 复制四项收益，并同步改 ocr_mode。

