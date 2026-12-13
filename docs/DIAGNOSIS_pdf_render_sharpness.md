# PDF 渲染清晰度诊断

> 日期：2026-12-13 ｜ 对应 docs/PRODUCT_DIRECTION.md 的 Phase 5
> 症状：与浏览器 PDF 相比，本项目渲染仍有模糊。
> 结论：**不是 Qt 没给我们分辨率，是三处项目自身的问题在丢分辨率。**

## 1. 环境实测（先定性）

| 项 | 实测值 |
|---|---|
| PySide6 / Qt | **6.11.3** |
| 屏幕 | 双屏：A dpr=1.25（2048×1152）、B dpr=1.5（960×1707）；两屏 logicalDotsPerInch 都是 96 |
| 高 DPI 策略 | highDpiScaleFactorRoundingPolicy = **PassThrough**（默认值） |
| QPdfView 的 renderScale | **不存在**（dir() 实测只有 setZoomFactor / setZoomMode / render） |

Qt PDF 源码关键事实（与 6.11.3 一致）：

- m_screenResolution = logicalDpi / 72
- 页尺寸 = pt × res × zoomFactor
- **requestPage(page, pageGeometry.size() × devicePixelRatioF())** —— 本身就按设备像素渲染
- 绘制用 drawImage(pageGeometry, img)，**未设任何 render hint**
- 只在 **viewport 尺寸变化**时 invalidatePageCache()；全文无 changeEvent / screenChanged / DPR 处理
- setZoomFactor → invalidateDocumentLayout()（内含清页缓存），这是唯一能从外部触发重渲的杠杆
- m_pageCacheLimit = 20

**推论：所谓「Qt 内部固定 96 DPI 位图」并不存在。** 换屏、改缩放、高倍缩放这三类场景才是真问题。

## 2. 根因排序

| # | 致因 | 是否存在（证据） | 影响 | 修复代价 |
|---|---|---|---|---|
| 1 | **DPI 变化后位图不重建，被拉伸** | 有。Qt 只在 viewport 尺寸变化时清缓存；FitToWidth 换屏时逻辑尺寸不变 → 不重建。项目侧 viewer.py 的 resizeEvent(1051) 与 eventFilter(1069) 只处理 Resize，全仓无 DevicePixelRatioChange | **高**：1.25× 位图在 1.5× 屏上被放大 1.2× 且无平滑 → 1~2px 硬台阶。这台机器正好是 125%+150% 双屏 | 低（约 10 行） |
| 2 | **覆盖层主动降分辨率 + 缓存键量化 + 关抗锯齿**（仅粗糙翻译态） | 有。text_overlay.py:48 像素上限 _PIXMAP_MAX_PIXELS=24000000，:1204 超限按 sqrt 反比压低 dpr（注释自承「视觉轻微变糊」）；:362 缓存键 int(scale*100) 为 1% 量化；:1213 setRenderHint(Antialiasing, False) | **中高**：4× 以上缩放时 dpr 掉到 0.6~0.9，等于 40~60% 分辨率损失 | 低（约 6 行） |
| 3 | **分数坐标绘制 + 未开平滑** | 有。text_overlay.py:381 drawPixmap(page_vp.topLeft(), pix)，而 rect.x() 可能是 .5（layout_engine.py 居中取整）；QPdfView 侧也未开 SmoothPixmapTransform | **中**：整体平移 0.5 逻辑像素（0.75 设备像素）→ 最近邻重采样，边缘毛刺。与 Chrome（Skia 精确对齐设备像素）的观感差距主要在此 | 中（自绘才能根治） |
| 4 | HiDPI 未显式声明 | **不是致因**。Qt6 默认开启，实测 dpr 生效；AA_EnableHighDpiScaling / AA_UseHighDpiPixmaps 在 Qt6 已无实际作用 | 无 | 不需要 |
| 5 | 未用 renderScale 提升渲染分辨率 | **不成立**，该 API 在 6.11.3 不存在 | 无 | 不需要 |
| 6 | fit-width 整数取整 | 没有。layout_engine.py:159-200 精确复刻 Qt 的 qRound 规则，误差 ≤1px | 可忽略 | 不需要 |
| 7 | 缩略图低分辨率放大 | 有，但只影响导航面板（thumb_scale=0.10） | 与正文无关 | 低 |

补充推断（非实测）：Qt PDF 用 PDFium 的 AGG 后端（灰度抗锯齿），Chrome 用 PDFium+Skia（LCD 子像素抗锯齿）→ 即使 1:1 渲染，Chrome 观感也会略锐。

## 3. 快速修复（约 20 行，3 处）

### ① 响应 DPI 变化强制重渲染（viewer.py）

在 eventFilter 里与 Resize 分支并行加一条：

```python
if obj is self._pdf_view.viewport() and event.type() == QEvent.Type.DevicePixelRatioChange:
    QTimer.singleShot(0, self._force_rerender)
    return False
```

```python
def _force_rerender(self):
    """DPI/屏幕变化后 QPdfView 不会自己清位图缓存（Qt 只在 viewport 尺寸变化时清），
    借 setZoomFactor 的副作用 invalidateDocumentLayout() 强制按新 dpr 重渲。"""
    if not self._doc_is_valid() or not shiboken6.isValid(self._pdf_view):
        return
    f = self._pdf_view.zoomFactor()
    self._pdf_view.setZoomFactor(f * (1.0 + 1e-6))   # 触发清页缓存
    self._pdf_view.setZoomFactor(f)                  # 复原，再触发一次
    self._sync_overlay_geometry()
    self._on_viewport_changed()
```

### ② 覆盖层保分辨率（text_overlay.py，5 处）

| 位置 | 改动 |
|---|---|
| :48 | 像素上限 24_000_000 → **48_000_000** |
| :45 | 缓存页数 24 → **8**（48M×RGBA≈192MB/页，缓存 8 页使峰值可控；现在「既降分辨率又攒满内存」是最差组合） |
| :362 | 缓存键 int(scale*100) → **int(round(scale*1000))**，0.1% 量化 |
| :1213 | Antialiasing False → **True**（白底有 2px 外扩，开 AA 不会露原文） |
| :381 | 绘制坐标对齐设备像素：QPointF(round(x*dpr)/dpr, round(y*dpr)/dpr) |

### ③ 可选（无实际收益）

在 QApplication 创建前显式设置 setHighDpiScaleFactorRoundingPolicy(PassThrough)。当前默认即此值，只在未来 Qt 改默认时起保护作用。**不要**加 AA_EnableHighDpiScaling（Qt6 无效）。

## 4. 彻底方案

| 方案 | 做法 | 代价 | 风险 |
|---|---|---|---|
| **A 自绘渲染层（推荐）** | 用 QPdfDocument.render(page, QSize(pageW*dpr, pageH*dpr)) 自绘到 QWidget，按「可见页 ±1 屏」渲染；页几何复用现有 PdfLayoutEngine | 300~450 行 | 需自实现 pageNavigator 语义（goto_page 现在依赖 pageNavigator().jump()）、scrollbar、滚动惯性；dual_viewer 的滚动同步与 minimap 依赖都要回归 |
| **B 回退 PyMuPDF** | fitz 已是现役依赖（text_extractor.py:15），page.get_pixmap(matrix=Matrix(zoom*dpr, zoom*dpr)) 直接出设备像素，FreeType 通常比 PDFium-AGG 更锐 | 中等 | 推翻 2e084d1 的架构；页导航/间距/scrollbar 生态全部重做；几何公式必须重写并在测试里锁定，否则文本层/覆盖层错位 0.5~1px——历史上「划词失效 / 白底盖偏」的温床 |
| **C 混合** | 平时用 QPdfView，仅高 DPI 或缩放 > 2× 时切自绘层 | 中等 | 两套绘制路径叠加，首次切换可能闪 |

**建议顺序**：先做 ①②（当天可完成），同时加一条诊断日志打印 dpr / zoomFactor / 页逻辑尺寸 / 实际位图尺寸；拿到现场数据再决定是否投入方案 A。

## 5. 顺带说明：为什么「100%」比浏览器小

本项目把 100% 定义为「1pt = 1 逻辑像素」，而 Qt 的 m_screenResolution = 96/72 ≈ 1.33。所以本项目的 100% 只有浏览器的约 **75%**，观感「更小更糊」有一部分来自初始缩放基准不同，而不全是渲染质量。若要让 100% 与浏览器一致，把基准乘以 1.33 即可（会改变现有缩放标签语义，需产品确认）。

## 6. 验收

- **必须由你在真实双屏（125% / 150%）上目视验收**——项目既有硬约束：渲染改动不接受「逻辑上应该好了」。
- offscreen 下 grab() 像素回读不可靠（返回全 0/全 255），无法做自动像素断言，只能真实截图对比。
- 回归：107 个测试全绿；粗糙翻译四态（原文/译文/双栏/单栏）切换无错位；划词高亮贴边。
