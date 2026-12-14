# FormTransPDF 定位与重构方案

> 日期：2026-12-13 ｜ 基线 v1.2.0（HEAD `20a88fe`，工作区干净）
> 本文只回答三件事：**这个项目是什么、现在卡在哪、接下来怎么分步改。**

---

## 0. 结论摘要

**定位**
FormTransPDF 是一个本地优先的「**论文阅读台**」——把英文论文变成可读的中文工作区。翻译是阅读的加速层，不是终点产物。

**病因（一句话）**
不是功能太多，而是**这个应用从来没有"文档"这个对象**。它把「PDF 文件」当实体，所有能力（打开、翻译、复用、历史）都建立在文件路径与目录扫描上，所以文档管理只能粗糙；同时三种不同时间尺度的东西（资料库 / 翻译任务 / 阅读交互）被压进同一个 40px 标题栏与 280px 侧栏，所以必然拥挤。

**重构边界**

| 处置 | 内容 |
|---|---|
| **保持不动** | 渲染内核（`text_overlay.py` / `cover.py` / `viewer.py` / `selection.py`）与翻译管线（`engine.py` / `text.py` / `scheduler.py`）——这是本项目最贵的资产，重构期间不许碰算法 |
| **重写** | 壳层（单窗口 → 页面）、数据层（目录扫描 → SQLite 文档库）、配置层（侧栏表单 → 设置窗口） |
| **删除** | 死代码 `src/ui/main_window.py`（1067 行）、5 个 mixin 的隐式契约、6 份重复的路径探测 |

**路线**：Phase 0 清地基 → Phase 1 文档库 → Phase 2 壳重建 → Phase 3 任务中心 → Phase 4 阅读连续性。每阶段都能独立跑起来、独立验收。

---

## 1. 为什么现在会迷茫

### 1.1 起点决定了天花板

最初目标是「BabelDoc 的 Python 封装」：输入一个 PDF → 输出译文 PDF → 结束。

这是一个**工具型**定位（转换器），它天然只有一个输入、一个输出、一个动作，所以一个窗口 + 一个工具栏是**完全够用**的。

但真实需求是**过程型**的——「读论文」。过程需要三样东西：

1. **持续存在的对象**：几十上百篇论文，反复打开、反复译；
2. **持续存在的状态**：读到第几页、译到哪一步、哪些读完了；
3. **时间轴**：最近在读什么、还有几篇没译、上周译过什么。

工具型外壳里没有这三样的位置。于是功能每长一个，只能往仅有的两个容器（工具栏、侧栏）里塞——这正是「配置栏和工具栏已经放不下」的真实原因。

### 1.2 三层时间尺度被压成一个面

| 时间尺度 | 真实需求 | 现在放在哪 | 结果 |
|---|---|---|---|
| **跨周/跨月**<br>资料层 | 我有 419 篇论文；要能找回「那篇讲认知负荷的」；要知道哪些读完了 | 280px 侧栏底部一个时间倒序列表 | 无搜索、无分类、无进度；长标题截断到 42 字；一篇论文译两次出现两条记录 |
| **分钟级**<br>任务层 | 这篇要译；进度多少；失败了重试；能不能排队 | 侧栏一根进度条 + 一个「翻译」按钮 | 关掉应用任务就消失；无队列；无重试；无历史任务 |
| **秒级**<br>阅读层 | 缩放；跳页；切原文/译文；划词即译 | 40px 标题栏 15 个入口 + 34px 标签行 | 工具栏已饱和，再加任何功能都没有位置 |

### 1.3 四个可验证的症状

#### 症状 A：承载面已经饱和

- 标题栏只有 **40px 高**，里面塞了 **15 个可点控件**，并同时承担「窗口标题栏」与「主工具栏」两种职责。
- 侧栏只有 **280px 宽**，一列里放了 5 件事：品牌、翻译配置（3 组表单 + 2 按钮）、进度条、状态文字、历史列表；两块都没有滚动区，被挤压时只有历史列表让位。
- 标签行只有 **34px 高**，同时放「文档标签 + 原文/译文切换 + 粗糙翻译开关」，而粗糙翻译一个控件承载 4 种文案、3 种状态。

整个界面**只有这一屏**，合计 **62 个用户可见入口**：

| 区域 | 尺寸 | 承载的功能类别 | 入口数 |
|---|---|---|---|
| 顶栏（兼标题栏） | 40px | 外壳 2 + 阅读器 5 + 翻译 2 + 全局偏好 2 + 窗口控制 3 + 拖拽/双击 | 15 |
| 侧栏 | 280px | 翻译配置 7 + 任务进度 1 + 资料库 4 | 15 |
| 标签行 | 34px | 文档身份 6 + 视图切换 2 + 任务开关 1 | 9 |
| 阅读器 | 剩余 | 阅读 / 划词 / 定位 | 13 |
| 弹窗 | — | 即时翻译 | 10 |

**混装的直接证据**（这些不是审美问题，是分层缺失）：

- **同一屏三个「翻译」按钮**：设置面板「翻译」（整篇 BabelDoc）、标签行「粗糙翻译」（逐段流式）、顶栏/浮动条「翻译」（划词即时）。三者的互斥关系只靠按钮 enable 状态隐式表达。
- **同一个 280px 列里两个都叫「选择」的按钮**：一个打开文件，一个进入多选模式。
- **一个配置项服务两个领域**：`output_mode` 既是产物格式，又决定查看器类型——改它会触发 viewer 重建与 minimap 销毁重建（`history_flow.py:116-131`）。
- **一个按钮两种产物**：「下载译文」按运行期状态决定另存 PDF 还是导出 txt（`_on_download` 分支）。

证据：`src/ui/windows/main_window.py:487-597`（工具栏构建）、`:437-486`（侧栏构建）、`src/ui/panels/settings.py:237-368`（配置表单）。

再加「内置引擎参数（GPU 层数 / 上下文 / 批大小 / 空闲释放）」「模型管理」「数据目录」「阅读偏好」这些**已经存在的需求**，这个容器就彻底装不下了——不是控件排布问题，是没有第二层。

#### 症状 B：文档不是实体（这是"文档管理粗糙"的根因）

应用里没有「文档」这个对象。存在的只有：一个文件路径 + 它的 hash，挂在标签页上（`document_tab_bar.py:34-45`）。所谓历史记录，是**每次刷新全量扫描 `output` 目录**、按文件名后缀分组的结果（`history_panel.py:272-342`）。

于是必然出现这些现象：

| 现象 | 机制 |
|---|---|
| 一条记录只有「显示名 + 时间」两个字段 | `HistoryEntry` 定义（`history_panel.py:41-57`）只有 display_name / timestamp |
| 无标题、作者、年份、页数、耗时 | 同上，字段不存在 |
| 同名 PDF 互相覆盖 | 输出名 = 源文件 stem，不同目录同名即同组 |
| 39 组结果里 25 组没有 sidecar → 永远命中不了复用 | 复用靠 `find_by_hash`（`history_panel.py:385-410`），空 hash 直接返回 None |
| 删除 = 物理 `unlink()`，不可恢复 | `history_panel.py:596-602` |
| 同一篇论文译两次，出现两条互不相干的记录 | 列表是按「结果文件组」而非「论文」聚合 |
| 列表无搜索、无过滤、无排序 | 固定按 timestamp 倒序（`history_panel.py:346-349`） |
| 长标题无法区分 | 显示名截断 42 字符（`history_panel.py:634-647`） |
| 每次刷新都要对 100+ 文件逐个 stat + 读 JSON | 无索引、无文件监听 |
| 一次拖入多个 PDF 只有第一个生效 | `dropEvent` 取第一个后直接 return |
| 不支持命令行打开（`app.exe paper.pdf`）或文件关联 | `app.py:153` 创建 `MainWindow()` 不带参数 |

**结论**：文档管理的粗糙不是 UI 层面的粗糙，是**实体选错了**——现在的「历史记录」本质是「翻译产物列表」，不是「文档列表」。

#### 症状 C：阅读不可续

应用有页码、有缩放、有视图切换，但**没有一处持久化**。QSettings 全部键只有 10 个（附录 A），全是翻译配置与划词开关。

- 关掉再打开 → 回到空白页，不记得在读哪篇、读到第几页。
- 没有目录 / 大纲（全仓 `outline` / `get_toc` 0 命中；PyMuPDF 已随 pdf2zh-next 引入，`text_extractor.py:15` 已在用，可行）。
- 没有「最近打开」。
- 多标签页纯内存（`_doc_tabs`），重启全丢。
- 连**阅读偏好都不保存**：主题每次启动回亮色、缩略图回默认、侧栏回展开（`ThemeManager` 只有内存模式，全库无对应 QSettings 写入）。

一个叫「论文阅读台」的应用，记不住你在读哪篇——这是定位和执行之间的最大裂缝。

#### 症状 D：任务不可见

翻译是一次**前台动作**：点按钮 → 进度条 → 完成（`translation_flow.py:145-147`）。

- 没有任务对象，因此无法排队、无法重试、无法查看历史任务；
- 关闭应用任务即丢失；
- 内置引擎的模型下载、引擎启动、显存释放这些「分钟级、可能失败、需要用户等待」的过程没有可见的归宿，只能塞进侧栏一行状态文字。

### 1.4 结论

**缺的不是功能，是骨架**：一个能承载「文档」的实体层 + 一个按时间尺度分层的界面结构。

顺带说明：结构债也要一并处理，否则新骨架会继承旧债——

- `src/ui/main_window.py` 共 1067 行是**死代码**：全仓 `ui.main_window` 0 命中，且它 import 的 6 个模块已不存在（`core/translator`、`ui/pdf_viewer`、`ui/settings_panel`、`ui/theme` 等），导入即 ImportError。
- 主窗口由 5 个 mixin 拼成，状态靠 20+ 个隐式 `self._xxx` 约定（`_settings` 被读 22 次、`_current_pdf` 11 次、`_engine` 8 次）；mixin 之间还会互相调用对方定义在别处的方法（`minimap_controller.py:59,85` 调 `_position_minimap`，定义在 `:107`）。这导致主窗口**无法单测**。
- 资源/数据目录探测有 **6 份副本**且语义已分叉（`app.py:71-111`、`core/paths.py:30-56`、`ui/base/icon_factory.py:31-64`、`main.py:27-38`、`windows/main_window.py:99-115`、`core/local_engine.py:51-55`）。
- `core` 层泄漏 Qt：`core/signals.py:8`、`core/translation/rough.py:26` 直接 import PySide6 并用 `QObject`/`Signal`，导致 core 无法脱离 Qt 运行与测试。

---

## 2. 重新定位

### 2.1 一句话定义

> **FormTransPDF 是你自己的论文阅读台。**
> 它把「读英文论文」这件事的摩擦降到最低：**找得到 → 读得下去 → 看不明白立刻译。**

它不是一个转换器（不追求"一个 PDF 进去、一个译文出来"就结束），也不是一个知识库（不追求管理你的全部学术资产）。它是**工作区**。

### 2.2 用户与场景（就是你自己）

| 维度 | 事实 |
|---|---|
| 形态 | Windows 单机、单用户、便携 exe 安装 |
| 语料 | Zotero 库实测 **419 篇** PDF（`D:/AppData/ZoteroData/storage`） |
| 已译 | 本地 output 实测 **39 组**结果（78 个 PDF，134 MB） |
| 频率 | 每天读；一篇论文会反复打开多次 |
| 真实痛点排序 | ① 找不到/记不住读没读 ② 读长文没耐心/需要中英对照 ③ 某个词某段看不懂 |

### 2.3 明确不做（非目标）

- **不做通用 PDF 阅读器**：不做批注生态、云同步、多端、手写笔。
- **不做 CAT 工具**：不做翻译记忆库、术语库管理、译者协作。
- **不做批量转换器**：不做「选一个文件夹全译」——那是 CLI 的活。
- **不替代 Zotero**：Zotero 是**来源**，本应用是**工作区**。不在本应用里做文献元数据编辑、引文管理、PDF 原件收纳。

### 2.4 三条产品原则

1. **文档是实体，文件是它的附属物。**
   一切以数据库为准；文件丢了可以从 DB 提示、可以从 `info.json` 重建；删文档是「移入回收站」，不是 `unlink`。

2. **配置只住在设置里。**
   界面上只保留「当前上下文的高频动作」，每屏主操作 ≤ 5 个。低频率的配置（引擎参数、GPU 层数、数据目录、更新）一律进设置窗口，且**界面上不写解释性文案**（延续既有 UI 硬约束）。

3. **状态必须连续。**
   关掉再打开，回到原位：上次的文档、页码、视图、打开的标签。这是「阅读台」和「转换器」的分水岭。

### 2.5 已定案的决策（2026-12-13）

| # | 决策 | 落地含义 |
|---|---|---|
| 1 | **源文件只引用，不复制** | 库里只存 `source_path` + 指纹。同一篇论文被复制到多个位置也不会变成多条记录；删除文档不碰原件。 |
| 2 | **Zotero 是本机第一来源，但不是唯一来源** | 本机：自动探测 Zotero 数据目录并读其数据库取标题/作者。分发给其他用户时：检测不到 Zotero 就退化为「扫描文件夹 + 拖入」——任何人可用，不绑定 Zotero。 |
| 3 | **取消快速通道** | 不再保留「拖入文件 → 立即翻译」的一步流。所有入口统一到「导入书架 → 在书架操作」，界面因此**面向书架，不面向单篇文章**。 |
| 4 | **书架支持多选批量翻译** | 选中 N 篇 → 生成 N 个任务进队列。任务中心必须支持排队与并发上限（见 3.6）。 |
| 5 | **系统托盘进路线图** | 关闭窗口最小化到托盘、托盘菜单显示任务进度、翻译完成托盘通知。实现参考鲸坞（`D:/PersonApps/dsh-launcher`）。 |
| 6 | **PDF 渲染清晰度独立成项** | 与浏览器 PDF 仍有模糊差距，单独排期（Phase 5），不与壳重建混做。 |
| 7 | **跟踪 BabelDoc 升级** | 独立课题（Phase 6）：先调研新版本与新功能，再决定是否升级，不阻塞重构主线。 |
| 8 | **多版本译文保留** | 换引擎/换语言重译保留旧产物，`translations` 表多行，不覆盖。 |
| 9 | **节奏：严格分阶段** | Phase 0→6 逐段验收，每段都能独立运行。 |

---

## 3. 目标形态

### 3.1 四个面（一个 QMainWindow + 页面栈）

```
┌──────────────────────────────────────────────────────────────────┐
│  书架  Library（启动页）                                          │
├──────────────────────────────────────────────────────────────────┤
│  [搜索…]      在读 ▾   最近打开 ▾        [+ 导入]  [⚙ 设置]        │
├──────────────────────────────────────────────────────────────────┤
│  ☑ 已选 3 篇     [翻译所选]  [加标签]  [移入回收站]                │
│                                                                  │
│  ┌────────┐ ┌────────┐ ┌────────┐ ┌────────┐                     │
│  │ 封面   │ │ 封面   │ │ 封面   │ │ 封面   │   ← 卡片：标题2行    │
│  │ 缩略图 │ │ 缩略图 │ │ 缩略图 │ │ 缩略图 │      状态徽标        │
│  └────────┘ └────────┘ └────────┘ └────────┘      阅读进度条      │
│   Situated Cognition …    Help Seeking …    Feedback Matrix …     │
│   ● 已译 · 读到 62%      ◐ 未译 · 未读       ◓ 排队中 · 2/3        │
└──────────────────────────────────────────────────────────────────┘
```

```
┌──────────────────────────────────────────────────────────────────┐
│  阅读器  Reader                                                   │
├──────┬───────────────────────────────────────────────────────────┤
│ 目录 │  原文               │  译文                              │
│ (大纲)│                    │                                    │
│      │        PDF         │        PDF          ← 双视口        │
│ 1 引言│      竖向滚动       │      竖向滚动                       │
│ 2 方法│                    │                                    │
│ 3 结果│  ┌──────────────┐  │                                    │
│      │  │ 原文 | 翻译  │  │  ← 划词浮起的小工具条               │
│      │  └──────────────┘  │                                    │
├──────┴───────────────────────────────────────────────────────────┤
│ ← 书架   第 12 / 34 页   单栏|双栏   −  100%  +      ⚡ 后台任务(1) │
└──────────────────────────────────────────────────────────────────┘
```

```
任务抽屉（从阅读器底栏 ⚡ 展开，或 Ctrl+J）
┌────────────────────────────────────┐
│ 进行中                             │
│  Situated Cognition    ▓▓▓▓░░ 62%  │  ← 取消
│ 内置引擎  已加载 · Hy-MT3 · 显存 1.4G│
├────────────────────────────────────┤
│ 已完成（点击直接进阅读器）          │
│  12-13 09:20  Anchored Instruction │
│  12-12 21:05  Brown 1989           │
└────────────────────────────────────┘
```

```
设置窗口（独立 QDialog，左侧分类导航 + 右侧表单）
  资料库     来源：自动探测 Zotero（可关） / 添加扫描文件夹 / 拖入即导入
             重建索引、清理回收站、导入旧 output
  翻译引擎   服务商 / 密钥 / 模型 / BaseURL
             内置引擎：模型管理（下载/校验/切换）、GPU 层数、上下文、空闲释放
             并发上限（批量翻译时同时跑几篇）
  语言与输出 源语言 / 目标语言 / 输出模式（双语对照 | 纯译文）
  阅读       默认视图、缩放方式、翻页方式、双视口比例
  外观       主题（Gilded Ink / Vellum）
  托盘       关闭窗口时：退出 / 最小化到托盘；翻译完成通知；开机启动
  存储       数据目录、清缓存、导出/备份
  更新与关于  版本、检查更新、日志目录入口
```

**为什么书架是启动页**：每天打开应用的第一句话是「我要读哪一篇」，不是「我要翻译哪个文件」。当前启动后是空窗口 + 空侧栏、等你拖入文件——这等于在产品上写着"我是个转换器"。

### 3.2 主流程

```
导入（拖入多选 / 导入按钮 / 扫描文件夹 / 自动探测 Zotero）
   ↓  建 documents 记录（算指纹、读页数、抓标题与作者）
书架（卡片，状态：未译 / 排队中 / 翻译中 / 已译 / 失败）
   │
   ├─ 双击一篇 → 阅读器（原文视图；无译文时只有一个「翻译这篇」，不弹配置）
   │     ↓ 点「翻译」（用设置里的引擎配置，不再问参数）
   │  任务抽屉（进度、可取消、可离开页面）
   │     ↓ 完成 → 托盘通知；阅读器可切译文；阅读位置与视图持久化
   │
   └─ 多选 N 篇 → 「翻译所选」→ N 个任务入队，按并发上限依次推进
         ↓ 全部完成 → 托盘通知
下次打开 → 回到上次那一页
```

### 3.3 数据模型

#### 目录结构

```
%LOCALAPPDATA%/FormTransPDF/
├─ library.db                SQLite（WAL），几十 KB ~ 1 MB
├─ library/
│  └─ <uid>/                 一篇文档一个目录（uid = 8 位 hex）
│     ├─ info.json           自描述快照：可重建 DB（便携/迁移自愈）
│     ├─ dual.pdf            双语对照结果
│     ├─ mono.pdf            纯译文结果
│     ├─ glossary.csv        术语表（可选）
│     └─ rough.json          粗糙翻译缓存（可选）
├─ library/.trash/<uid>/     回收站（软删，7 天后清理）
├─ models/                   1.35 GB 模型（不入库，不入备份）
├─ logs/FormTransPDF.log     日志（**从 %USERPROFILE% 迁回这里**）
└─ legacy_imported/          旧 output 一次性归档，此后不再触碰
```

**回答「也许我不能把文档都放在一个数据目录中」**：问题不是「目录太少」，是「目录没有结构」。现在 101 个文件平铺在 `output/` 里，结果、sidecar、缓存混在同一层，靠文件名后缀猜关系。正确做法是**一篇文档一个目录 + 一个索引数据库**：删除是删目录（原子、不会误伤）、导出是打包目录、DB 丢了可以按 `info.json` 重建。同时**大文件（原件、模型）不进库、也不复制**——原件留在 Zotero，库里只存引用路径 + 指纹。

#### 表结构

```sql
PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;

-- 文档：一篇论文一条，本应用的"实体"
CREATE TABLE documents(
  id INTEGER PRIMARY KEY,
  uid TEXT NOT NULL UNIQUE,          -- 目录名
  title TEXT NOT NULL,
  authors TEXT DEFAULT '', year INTEGER,
  source_name TEXT DEFAULT '',       -- 原文件名
  source_path TEXT DEFAULT '',       -- 引用模式：不复制原件
  source_missing INTEGER DEFAULT 0,  -- 原件是否已不可达
  content_hash TEXT DEFAULT '',      -- 内容指纹（现有算法）
  bytes_hash TEXT DEFAULT '',        -- 字节指纹
  page_count INTEGER DEFAULT 0,
  status TEXT DEFAULT 'none',        -- none|running|done|failed
  starred INTEGER DEFAULT 0,
  last_page INTEGER DEFAULT 0,       -- 阅读进度
  last_read_at REAL,
  created_at REAL NOT NULL, updated_at REAL NOT NULL,
  deleted_at REAL                    -- 软删
);
CREATE UNIQUE INDEX ux_doc_content ON documents(content_hash)
  WHERE deleted_at IS NULL AND content_hash<>'';
CREATE INDEX ix_doc_list ON documents(deleted_at, last_read_at DESC);

-- 译文产物：一篇文档可有多份（换引擎/换语言/重译）
CREATE TABLE translations(
  id INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  lang_in TEXT, lang_out TEXT,
  translator TEXT, model TEXT, output_mode TEXT,
  rel_dir TEXT NOT NULL,            -- 相对 library/<uid>/
  status TEXT, created_at REAL, error TEXT,
  UNIQUE(doc_id, lang_in, lang_out, translator, model)
);

-- 标签
CREATE TABLE tags(id INTEGER PRIMARY KEY, name TEXT UNIQUE, color TEXT DEFAULT '');
CREATE TABLE doc_tags(doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
                      tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
                      PRIMARY KEY(doc_id, tag_id));

-- 任务：这是"任务中心"的数据来源
CREATE TABLE tasks(
  id INTEGER PRIMARY KEY,
  doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,               -- translate|model_download|reindex
  status TEXT NOT NULL,             -- queued|running|done|failed|cancelled
  progress REAL DEFAULT 0, total REAL DEFAULT 0,
  started_at REAL, finished_at REAL, error TEXT, payload_json TEXT
);

-- 打开的标签（重启恢复）
CREATE TABLE open_tabs(idx INTEGER PRIMARY KEY,
  doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
  view TEXT DEFAULT 'source', page INTEGER DEFAULT 0);

-- 元数据与设置
CREATE TABLE app_meta(key TEXT PRIMARY KEY, value TEXT);      -- schema_version 等
CREATE TABLE app_settings(key TEXT PRIMARY KEY, value TEXT);  -- 领域配置（替代 QSettings）
```

**为什么单一 documents 表就能替代整个历史面板**：列表查询退化成一次索引扫描，不再全量 stat 目录；同一篇论文译两次变成「一条文档 + 两条 translations」，同名覆盖问题消失（身份由指纹决定，不由文件名决定）。

#### 迁移（一次、幂等、可回滚）

1. 建表，`PRAGMA user_version=1`。
2. 扫描旧 `output/`，按现有规则（`.zh.dual.pdf` / `.zh.mono.pdf` / `.zh.glossary.csv` / `.zh.srcinfo.json`，剥离 `.no_watermark`）分组得到 base 集合。
3. 有 sidecar → 用现有 `read_source_info()` 填指纹与源路径；**无 sidecar 的 25 组** → 建文档记录但指纹留空，书架标「待补全指纹」，允许用户手动选源文件补算（否则它们永远不能复用）。
4. 把文件 `os.replace` 进 `library/<uid>/`（同卷原子），写 `info.json`。
5. 旧目录整体 rename 为 `legacy_imported/`，写 `app_meta.legacy_imported`；**同时删除 `paths.py:104-113` 的每次启动合并逻辑**——它现在会把用户已删的记录从旧目录「复活」回来（实测两个目录 102 项完全一致）。
6. 修复日志目录（`main.py:32-38` 仍写 `%USERPROFILE%`），否则旧目录永远删不掉，第 5 条无解。

### 3.4 模块划分（目标）

```
src/
├─ main.py / app.py            组合根：只装配，不含业务
├─ core/                       纯 Python（**不 import PySide6**）
│  ├─ paths.py                 唯一的资源/数据/目录探测（收敛现有 6 份）
│  ├─ library/                 新增：文档库
│  │  ├─ db.py                 连接、建表、迁移（schema_version）
│  │  ├─ documents.py          文档 CRUD、指纹、导入、软删/回收站
│  │  ├─ translations.py       产物登记、路径解析、旧 sidecar 兼容
│  │  ├─ reading.py            阅读状态读写
│  │  └─ rebuild.py            从 info.json 重建 DB
│  ├─ tasks/                   新增：任务与队列（translate / model_download）
│  ├─ config.py                新增：设置读写与校验（替代散落 QSettings 键）
│  ├─ events.py                Qt 无关的事件类型（替代 core/signals.py 的 QObject）
│  ├─ engine/                  现 translation/engine.py + engine_lifecycle + local_engine
│  └─ pipeline/                现 translation/text.py、scheduler.py、rough.py
└─ ui/
   ├─ shell/                   新增：MainWindow(QStackedWidget) + 路由 + 任务抽屉
   ├─ pages/
   │  ├─ library/              书架页
   │  └─ reader/               阅读器页（包住现有 pdf/，只做装配与状态）
   ├─ dialogs/settings_dialog/ 分页设置窗口
   ├─ pdf/                     **保持不动**（viewer/overlay/cover/selection/minimap）
   └─ base/                    theme / icon_factory
```

关键约束：
- **ui/pdf/ 只加装配代码，不改算法**。重构期间 `text_overlay.py` 的渲染行为必须保持现有 107 个测试全绿。
- **mixin 全部取消**，改为显式控制器/视图模型：`ReaderController`（视图/缩放/切栏）、`TranslationController`（发起/进度/落库）。它们通过构造参数拿到 core 服务，不再靠 `self._xxx` 隐式约定。
- core 通过**回调/队列**发事件，Qt 信号只在 `ui/` 层包装。

### 3.5 视觉与交互约束（沿用既有硬约束）

- Qt 原生控件优先，不自绘假控件；禁用 `[ ]` / `[✓]` 这类演示符号。
- 界面不写「控件背后的设计说明」；引导只靠克制的标题、控件类型与色彩。
- 视觉洁净：无 focus 矩形、无黑边框、不过度留白。
- 主题色一致：新增图标/控件必须走 `icon_factory` + `theme_manager` 的模板色机制（`#8b6914`），不允许硬编码颜色。
- 保留双主题（Gilded Ink / Vellum）与既有字体层级。

### 3.6 并发翻译的边界（代码已核，需实测确认）

- `TranslationEngine.run()` 是异步生成器，每次调用都走独立的 `build_settings()` 构造新 settings 对象 → **任务之间参数不串**。
- 但 `ConfigManager` 是构造时创建的**共享实例**（`engine.py:173` 的 `_lock` 只保护加载），`initialize_config()` 是否可重入要实测。
- 内置引擎以 `--parallel 1` 启动（显存考虑，`EngineConfig.server_args()` 已锁定），**并发请求只会在 llama-server 内部排队** → 本地引擎实际等价串行。
- BabelDOC 的版面模型（doclayout / onnxruntime / cv2 / scipy）是模块级共享，并发不会成倍占内存；但每个任务各自的 PyMuPDF 与版面中间结果会叠加。
- **结论：先做队列（并发 1），把上限做成配置项**。Phase 3 用 3 篇真实论文实测 1/2/3 并发下的耗时、内存峰值、失败率，再定默认值。

---

## 4. 重构路线

每个 Phase 都能**独立运行、独立验收**，随时可以停。

### Phase 0 — 清地基（半天，低风险）✅ 已完成 2026-12-13

> 结果：**119 passed**（原 107 + 新增 12）；`src/core` 已无任何 PySide6 import；导入自检通过。
> 净变化（已跟踪文件）+203 / −1451 行（其中删除死代码 1067 行、搬迁适配层 187 行，其余为路径探测去重与配置集中）。
> 离屏启动冒烟：主窗口可构建、配置可读、正常关闭。

| 项 | 内容 |
|---|---|
| 删死代码 | `src/ui/main_window.py`（1067 行，已确认 0 引用）；`FormTransPDF.spec` 与 `FormTransPDF_thin.spec` 二选一 |
| 收敛路径探测 | 6 份 → 1 份（`core/paths.py`），删除 `_get_output_dir`、`_is_frozen` 的 5 份副本 |
| 配置键集中 | 10 个散落 QSettings 键 → `core/config.py` 单一声明式表 |
| core 去 Qt | `core/signals.py`、`core/translation/rough.py` 的 `QObject/Signal` → 纯 dataclass + 回调；Qt 适配留在 `ui/` |
| 修数据陷阱 | 迁移改为「移走 + 归档」，日志目录迁入 `%LOCALAPPDATA%` |

**验收**：107 个测试全绿；`grep -r "from PySide6" src/core` 为空；启动/翻译/历史三条主链路行为不变。

**实际完成内容**

| 项 | 结果 |
|---|---|
| 删死代码 | `src/ui/main_window.py`（1067 行）已删，全仓 0 引用 |
| 路径探测收敛 | 6 份 → 1 份：新增 `paths.resource_root()`、`paths.logs_dir()`、`paths.find_bundled()`；`app.py` / `main.py` / `icon_factory.py` / `local_engine.py` / 主窗口的 5 份副本全部改为调用 |
| core 去 Qt | `core/signals.py` 拆为 `core/events.py`（纯 dataclass + EventSink 协议）+ `ui/services/signals.py`（Qt 信号）；`core/translation/rough.py` 搬到 `ui/services/rough_translator.py` |
| 配置键集中 | 新增 `core/config.py`（DEFAULTS / 旧键别名 / org / app）+ `ui/services/config_store.py`（QSettings 适配）；10 个散落键收敛为 8 个声明 |
| 修数据陷阱 | 迁移由「复制」改为「搬移 + 整目录归档为 `legacy_imported/`」，并加一次性标记，杜绝已删记录"复活"；日志目录迁入应用数据目录 |
| 测试 | 新增 `tests/test_paths.py` 5 项、`tests/test_config_store.py` 7 项 |

### Phase 1 — 文档库（2~3 天，核心）✅ 已完成 2026-12-13

> 结果：**164 passed**（新增 45 项）；真实旧数据已迁移 —— output/ 101 个平铺文件
> → 39 篇文档（25 组缺 sidecar 标「待补全指纹」）；书架替换历史面板，落叶 647 行旧代码。

| 项 | 内容 |
|---|---|
| `core/library/` | db / documents / translations / reading / rebuild + 迁移脚本 |
| 迁移执行 | 现有 39 组结果入库 + 25 组无指纹记录标记待补全 |
| 最小书架 UI | 先只做**列表**（不做卡片美化）：标题、状态、最近打开、双击进阅读器 |
| 替换 HistoryPanel | 侧栏历史 → 读 DB；删掉目录扫描代码 |

**验收**：重启后文档仍在；同一 PDF 译两次 = 一条文档两条译文；删除进回收站可恢复；`library.db` 删掉后能从 `info.json` 重建。

**实际完成内容**

| 项 | 结果 |
|---|---|
| `core/library/` | db（schema/WAL/user_version/事务）、models、documents、translations、session、migrate、rebuild 七个模块，全部无 Qt 依赖 |
| 写入路径 | 打开 PDF 即入库（引用模式 + 内容指纹去重）；译文输出到 `library/<uid>/`；完成后登记 `translations` 并把文档状态置 done；**不再写旧 sidecar** |
| 书架 | `LibraryPanel` 取代 `HistoryPanel`（647 行删除）：搜索标题/作者、状态筛选、双击打开、右键移入回收站、标题省略 + hover 全名 |
| 打开流程 | 有译文进译文视图、无译文进原文视图；回到上次阅读页；源文件缺失时只开译文 |
| 删除保护 | 先 `release_sessions` 再软删（Windows 文件句柄），并关闭引用该文档的标签页 |
| 一次性迁移 | `migrate.migrate_once()` + `app_meta` 标记；**只在打包态自动执行**，开发态不碰项目根 output/ |
| 真实数据 | 39 篇入库、101 个文件搬入 `library/<uid>/`、rough_cache 归位；验证：39 行书架、打开/复用/软删/恢复全部正常 |

**踩到的坑（已修）**：测试里实例化真实 `MainWindow` 会打开开发态文档库并触发迁移，
把项目 `output/` 搬进仓库根 `library/` 并误提交。修法：`MainWindow(library=...)` 支持注入 +
测试 fixture 隔离数据目录 + 迁移只在 `is_frozen()` 时执行 + `.gitignore` 忽略 `library/`。

### Phase 2 — 壳重建（3~4 天，可见变化最大）🟢 主体完成（2a/2b 2026-12-14）

> 2b 结果：真正拆成 **书架页 / 阅读器页**（QStackedWidget）。双击书架进阅读器、
> 阅读器点「返回书架」回列表且标签保留、关掉最后一个标签自动回书架、工具栏按页面
> 上下文显示。书架页改用整页宽度（标题不再截断），页头显示「449 篇 · 已译 39 篇」。

> 2a 结果：配置搬出侧栏 → 独立设置窗口；新增底部状态条；工具栏补「打开/翻译/设置」。
> 侧栏 280px 现在只放书架。**178 passed**。

| 项 | 内容 |
|---|---|
| 窗口骨架 | `MainWindow` → `QStackedWidget`（书架 / 阅读器）+ 路由 |
| 阅读器页 | 现有 viewer + 标签行 + 工具栏迁入，工具栏按"阅读"裁剪到 ≤6 项 |
| 书架页 | 卡片视图、搜索、状态过滤、排序、拖入导入、空状态 |
| 设置窗口 | 侧栏表单 → 独立分页对话框；侧栏删除配置区 |
| 侧栏 | 取消（或仅保留目录树），280px 全部交给阅读 |

**验收**：顶栏入口从 15 降到 ≤6 且只剩「阅读」语义；界面任一屏都不出现引擎/密钥/模型/数据目录配置；设置对话框改完立即生效并持久化（含主题、缩略图、侧栏）。

### Phase 3 — 任务中心（1~2 天）

| 项 | 内容 |
|---|---|
| `core/tasks/` | 任务对象 + 队列 + 状态持久化（`tasks` 表）+ **并发上限**（默认 1，可配） |
| 批量翻译 | 书架多选 → 入队 N 个任务；队列推进，单篇失败不阻塞后续 |
| 任务抽屉 | 进行中（进度/取消）+ 已完成（点击进阅读器）+ 引擎状态（模型/显存/加载中） |
| 引擎过程可见 | 模型下载、引擎启动、空闲释放都变成任务或状态条目 |

**验收**：翻译中切到书架不中断；关机再开未完成任务标记为中断可重试；多选 3 篇批量翻译时队列正确推进、单篇失败不影响其余；用这 3 篇实测并发 1/2/3 的耗时与内存峰值，定下默认并发值。

### Phase 4 — 阅读连续性 ✅ 完成（2026-12-14）

> 标签集合 + 页码写回书架（open_tabs / documents.last_page），启动按配置恢复；
> 滚动空闲 1.2s 防抖落一次。设置里可分别关闭「恢复标签」与「回到上次页码」。

### Phase 3 — 任务中心
> 批量翻译已可用（书架 Ctrl/Shift 多选 → 页头「批量翻译」→ 顺序排队，
> 复用单篇流程：打开 → 翻译 → 完成/失败自动下一篇）。队列可见性（任务面板）
> 与托盘驻留仍未做。

### Phase 4 — 阅读连续性（旧记录）（1~2 天）

| 项 | 内容 |
|---|---|
| 阅读态持久化 | 页码 / 缩放 / 视图 / 打开的标签（`open_tabs` + `documents.last_page`） |
| 启动恢复 | 启动回到书架且高亮「上次在读」；或按设置直达上次文档 |
| 目录大纲 | PyMuPDF `get_toc()`（已随 pdf2zh-next 可用）→ 阅读器左侧目录树，点击跳转 |
| 最近打开 | 书架排序依据之一 |

**验收**：关掉再打开，同一篇论文回到同一页、同一视图、同一缩放。

### Phase 2.5 — 系统托盘（0.5 天，独立可插拔）

| 项 | 内容 |
|---|---|
| 托盘图标 | 复用 `icon_factory` 模板色机制，生成多尺寸 QIcon（16/24/32/48），跟随主题 |
| 托盘菜单 | 显示主窗口 / 当前任务（「翻译中 62%」或「空闲」）/ 打开书架 / 设置 / 退出 |
| 关闭语义 | 关窗 → 最小化到托盘；真退出走托盘「退出」（设置可改为直接退出） |
| 通知 | 翻译完成 / 失败 / 批量完成 → `showMessage()`，点击跳到对应文档 |
| 单实例 | 第二次启动唤起已有窗口（QLocalServer），避免两份托盘并存 |

**验收**：关窗后进程存活、图标在、菜单可用；点「退出」干净退出（无残留 llama-server）；Explorer 重启后图标可恢复；125%/150% 缩放下图标不糊。

**参考**：鲸坞 `D:/PersonApps/dsh-launcher`。完整方案与 12 条踩坑清单见 **`docs/PLAN_tray.md`**。

三条必须照抄的结论：
1. `app.setQuitOnLastWindowClosed(False)` 必须与 `closeEvent` 一起改——只改一处就是「关窗后进程还在但托盘没了」。
2. 隐藏到托盘时**不要**关引擎，否则「收到托盘省心」变成「显存一直占着」；引擎释放只放在真退出里。
3. 托盘图标用多分辨率 `.ico`，不要用固定 px 的 SVG 渲染（DPI 一变就糊）。

### Phase 5 — PDF 渲染清晰度（1~2 天，独立课题）

| 项 | 内容 |
|---|---|
| 诊断结论 | Qt 6.11 的 QPdfView **本来就按 devicePixelRatio 渲染**，且**没有 renderScale 这个 API**（实测）。糊的真实来源是三处自身问题：① 换屏/改缩放后位图不重建被拉伸；② 粗糙翻译覆盖层主动降分辨率 + 缓存键 1% 量化 + 关抗锯齿；③ 分数坐标绘制且未开平滑。详见 **`docs/DIAGNOSIS_pdf_render_sharpness.md`** |
| 快速修复（先做） | 约 20 行：监听 `DevicePixelRatioChange` 借 setZoomFactor 抖动强制重渲；覆盖层像素上限 24M→48M、缓存 24→8 页、量化 1%→0.1%、开抗锯齿、绘制坐标对齐设备像素 |
| 彻底方案 | 自绘渲染层（`QPdfDocument.render` + 复用 PdfLayoutEngine 几何），行为等价 Chrome；代价 300~450 行 + pageNavigator/scrollbar 语义重写 |
| 硬约束 | 不改 viewer 对外 API（`load_pdf` / `zoom_*` / `goto_page` / `page_count` / `scale` / `verticalScrollBar`）——粗糙翻译覆盖层与 minimap 依赖它 |

**验收**：150% 系统缩放下、页面放大到 200% 截图，文字边缘无发虚；滚动流畅度不退化（首屏 < 200ms）；107 个测试全绿。

### Phase 6 — 依赖升级（0.5 天调研 + 1~2 天升级，独立课题）

| 项 | 内容 |
|---|---|
| 现状 | 本机 **pdf2zh-next 2.9.0 / BabelDOC 0.6.2**；最新 **2.10.2 / 0.8.2** |
| 关键约束 | pdf2zh-next 2.10.2 写死 `babeldoc<0.8.0,>=0.7.1` → **只能升到 BabelDOC 0.7.1**，0.8.x 的质量改进拿不到 |
| 第一步（建议做） | 升 2.10.2 + 0.7.1：API/配置/模块逐项核对**零漂移**，换来 2 个安全通告修复（当前版本正受影响区间）、Rust 解析性能 |
| 调研 | 新功能与破坏性变更见 **`docs/FEASIBILITY_pdf2zh-next-upgrade.md`** |
| 顺带修复 | `requirements.txt` 现在无上限（`pdf2zh-next>=2.8.0`），重建环境会被动升级——应改为 `>=2.9.0,<2.11` |
| 兼容面 | `build_settings()` 的字段（`translation.*`、`pdf.auto_enable_ocr_workaround`、`pdf.watermark_output_mode`、`translate_engine_settings` 联合类型）、`do_translate_async_stream` 签名、输出命名规则 |
| 策略 | 小步升级：先小版本观察行为，再评估大版本；每步用 3~5 篇真实论文回归 |
| 附加收益 | 若新版列检测 / OCR / 术语表更强，可回补粗糙翻译的覆盖质量 |

**验收**：3~5 篇论文翻译结果人工对比无明显退化；输出命名仍能识别；安装包体积增量 < 15%。

### 可选后续（先不做）

- 笔记/标注（`notes` 表可预留）
- 全文搜索（FTS5）
- 双语对齐高亮（点译文跳原文）
- 从 Zotero 自动同步元数据（标题/作者/DOI）

---

## 5. 取舍与风险

| 取舍 | 决定 | 理由 |
|---|---|---|
| 原件是否复制进库 | **引用**（记录路径 + 指纹），可选「归档副本」 | Zotero 已有 419 篇原件；复制会让库膨胀并破坏用户既有组织方式 |
| 模型文件是否入库 | **否** | 1.35 GB 且可重新下载；只存模型标识字符串 |
| 旧 output 文件 | **搬进 library/<uid>/，旧目录归档** | 用户已有的 39 组结果不能丢；但也不能留着让迁移反复"复活" |
| 设置存哪 | 领域配置进 `app_settings` 表，窗口几何留 QSettings | 单一来源，可导出/可迁移 |
| 侧栏是否保留 | **删除配置区**，目录树另论 | 280px 是阅读器最贵的横向空间 |

**主要风险**

1. **迁移做错会丢用户数据**：39 组结果、134 MB、不可再生（重译要花钱和时间）。→ 迁移必须「只移动不删除」+ 旧目录整目录归档 + 迁移前备份 DB。
2. **壳体引入回归**：107 个测试只覆盖算法，不覆盖 UI 装配。→ Phase 2 每步手动过：打开、拖入、翻译、切视图、缩放、划词、关窗。
3. **范围失控**：书架很容易做成 Zotero。→ 严守 2.3 非目标，书架只做「读」需要的最小集合。

---

## 6. 已定与待定

### 已定（2026-12-13 确认）

1. 源文件**只引用不复制**；Zotero 为本机第一来源，其他用户走「扫描文件夹 + 拖入」
2. **取消快速通道**，所有入口统一到书架（面向书架，不面向单篇文章）
3. 书架支持**多选批量翻译**
4. **托盘 / 渲染清晰度 / BabelDoc 升级**都进路线图（Phase 2.5 / 5 / 6）
5. **多版本译文保留**；按 Phase 逐段验收

### 仍需确认（3 项，可边做边定，不阻塞 Phase 0/1）

1. **并发上限默认值**：内置引擎必须 1（`--parallel 1` 已锁定）；API 引擎默认 1 还是 2？建议先 1，Phase 3 实测后再放开。
2. **Zotero 探测方式**：读 `%APPDATA%/Zotero/Zotero/Profiles/*/prefs.js` 里的 `extensions.zotero.dataDir`，失败再回退常见路径。依据：之前踩过 `C:/Users/21591/Zotero` 是空壳、真实库在 `D:/AppData/ZoteroData` 的坑，说明**不能猜路径，必须读 prefs**。
3. **托盘关闭语义**：默认「关窗 = 最小化到托盘」，还是「关窗 = 退出、仅手动最小化进托盘」？建议前者 + 设置可改。

---

## 附录 A：现有 QSettings 键（全部 10 个）

| 键 | 默认 | 位置 |
|---|---|---|
| `translator` | openai | `settings.py:373,407` |
| `api_key` | "" | `settings.py:378,408` |
| `model` | "" | `settings.py:380,409` |
| `base_url` | "" | `settings.py:384,410` |
| `lang_in` | en | `settings.py:386,411` |
| `lang_out` | zh | `settings.py:390,412` |
| `output_mode` | dual | `settings.py:396,413` |
| `output_mode`（窗口侧冗余读取） | dual | `windows/main_window.py:252` |
| `quick_translate_auto_popup` | true | `windows/main_window.py:147,173`、`translation_flow.py:207` |
| `rough_layout`（旧键，兼容） | dual | `settings.py:399` |

无窗口几何、无最近文档、无阅读位置、无标签页。

## 附录 B：证据索引

| 结论 | 证据 |
|---|---|
| 主窗口由 5 mixin 拼成、20+ 隐式属性 | `windows/main_window.py:138-197` |
| 工具栏 40px / 15 入口，全界面 62 入口 | `windows/main_window.py:487-597` |
| 侧栏 280px 承担配置+进度+历史 | `windows/main_window.py:437-486` |
| 死代码 1067 行、import 6 个不存在模块 | `src/ui/main_window.py:40-46` |
| 历史面板全量扫目录 | `history_panel.py:272-342` |
| 记录只有名字+时间 | `history_panel.py:41-57` |
| 删除是 unlink | `history_panel.py:596-602` |
| 复用靠 hash、空 hash 直接放弃 | `history_panel.py:385-410` |
| sidecar 写源指纹 | `translation_flow.py:158-197` |
| 输出名 = 源 stem（同名覆盖） | `engine.py:229-236` |
| 迁移只复制不删源（复活） | `core/paths.py:104-113` |
| 日志仍写旧目录 | `main.py:32-38` |
| 6 份路径探测 | 见 1.4 节清单 |
| core 泄漏 Qt | `core/signals.py:8,37,43`、`core/translation/rough.py:26,41-45` |
| 无大纲/无阅读态持久化 | 全仓 `outline|get_toc` 0 命中；QSettings 仅 10 键 |
