"""
PDF 文本覆盖层 — 覆盖在 QPdfView viewport 上的透明层。

只负责绘制：
1. 已选中文本的高亮矩形（蓝色半透明）
2. 浮动工具栏（选中后弹出，提供复制、搜索等操作）

所有坐标均为 viewport 相对坐标。
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import List, Optional

from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QPushButton, QLabel, QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
)
from PySide6.QtCore import Qt, QPoint, QPointF, QRectF, QTimer, QPropertyAnimation
from PySide6.QtGui import (
    QPainter, QColor, QFont, QFontDatabase, QTextDocument, QTextLayout,
    QTextOption, QPixmap,
)

from src.ui.base.icon_factory import svg_icon
from src.ui.base.theme import theme_manager
from src.ui.pdf.cover import COVER_TRANSPARENT, COVER_MODES, COVER_ORIGINAL

# ── 覆盖层绘制常量 ──────────────────────────────────────────
_COVER_BG = QColor("#FFFFFF")      # 覆盖白底
_COVER_FG = QColor("#1A1A1A")      # 覆盖黑字
_COVER_PAD = 2.0                   # 白底每侧外扩像素（覆盖原文抗锯齿边缘）
# 自适应字号下限：碰撞挤压时译文最多缩到该像素大小，低于此宁可轻微溢出/裁切。
# 注：原 _COVER_MIN_FONT_PX=6.5 的「低于此值整段不画」逻辑已移除 —— 那会留下
# 无字白块（原文被盖、译文缺失）。现在极小段统一放大到本下限绘制。
# （9 → 10：实测 9px 在 100% 缩放下已接近不可读；配合碰撞误判修复，
#  正常段落极少触底）
_FIT_MIN_FONT_PX = 10.0
# 小字段的起始字号：原文本身字号很小时（脚注/图注/参考文献），不直接钉在
# 10px 下限，而是先按 13px 排 —— 空间够就用大字号，放不下再由 _FIT_SCALES
# 缩回 _FIT_MIN_FONT_PX。这是「利用周边空白换可读性」的主要落点。
_READABLE_MIN_PX = 13.0
_COVER_CACHE_LIMIT = 24            # 页 pixmap 缓存上限（LRU 淘汰，不再全清）
# 单页 pixmap 像素上限（约 96MB RGBA）：极端缩放（8×+HiDPI）下整页可达数百 MB，
# 超限按比例降低内部分辨率渲染（视觉轻微变糊 vs 内存尖峰/OOM）
_PIXMAP_MAX_PIXELS = 24_000_000
# CJK 字形填满 em 方框，同 pt 下视觉比拉丁大 ~15%，故乘以 0.85 让译文与原 PDF 视觉等高
_CJK_VISUAL_SCALE = 0.85
# 段落之间的最小间距（像素）。保留常量用于无 scale 的调用（单元测试），
# 渲染路径改用 _seg_margin()：随字号缩放，避免大字段落挤在一起。
_SEG_GAP = 4.0
# 段间视觉 margin：0.45×字高，下限 6px、上限 24px。
# 旧实现固定 4px，且 _compute_next_y 与 avail_h 各扣一次 → 实际只剩 8px
#（大字号段落下"上一段底几乎贴住下一段顶"的根因）。
_SEG_MARGIN_RATIO = 0.45
_SEG_MARGIN_MIN = 6.0
_SEG_MARGIN_MAX = 24.0
# 栏内流式重排开关。几何层面已做到 0 重叠，但视觉验收未通过：
# 单栏页/双栏首页会把标题区卷入流动，出现标题与正文错位。
# 根因是 reflow 只移动位置、没有同步重算字号与绘制层次，且首页混合版面
# 识别不够可靠。等这三件事一起做时再打开（见 _compute_flow_offsets 注释）。
_ENABLE_FLOW_REFLOW = True
# 极小字合并开关。实现已完成，但实测在含表格/图的小字页（CNKI）会把
# 图表区域一起吞进合并块，文字覆盖表格，版面反而更乱。
# 启用前置条件：先做图区/表格检测，合并组遇到图元就断开。
_ENABLE_TINY_MERGE = False


def _seg_margin(font_px: float) -> float:
    """段间视觉 margin（像素）：随字号缩放，保证大字段落有呼吸空间。"""
    return min(_SEG_MARGIN_MAX, max(_SEG_MARGIN_MIN, _SEG_MARGIN_RATIO * font_px))
# 单段宽下限：低于此值不渲染。降低（原 12 → 6）让表格窄 cell 也能绘制。
_SEG_MIN_WIDTH = 6.0
# 行距系数：在 QTextLayout 实际 line.height 基础上乘以此值，给译文一点呼吸空间
_LINE_LEADING = 1.18
# 行间最小垂直间距（像素）：译文/回退行矩形之间绝不重叠的最小间隔。
# 译文字体（微软雅黑）行高通常大于原文行 bbox 高度，若直接沿用原文行 top，
# 相邻译文行会顶到上一行底 → 文字互相遮盖。布局器用 cursor_y 游标保证
# 每行 top ≥ 上一行底 + _LINE_GAP。
_LINE_GAP = 3.0


def _has_cjk(text: str) -> bool:
    """检测文本是否含中日韩字符（用于字体回退）。"""
    for ch in text:
        o = ord(ch)
        if 0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF:
            return True
    return False


# ── 字体回退链（QFontDatabase 运行时探测，替代硬编码平台判断）──
_FONT_FAMILY_CACHE: dict[str, str] = {}


def _first_available_family(candidates: list[str]) -> str:
    """返回系统中第一个实际安装的字体族；全缺时回退末项（由 Qt 自行兜底）。"""
    key = "|".join(candidates)
    if key not in _FONT_FAMILY_CACHE:
        try:
            available = set(QFontDatabase.families())
        except Exception:
            available = set()
        _FONT_FAMILY_CACHE[key] = next(
            (f for f in candidates if f in available), candidates[-1]
        )
    return _FONT_FAMILY_CACHE[key]


def _cjk_font_family() -> str:
    return _first_available_family([
        "Microsoft YaHei UI",   # Windows
        "PingFang SC",          # macOS
        "Noto Sans CJK SC",     # Linux 主流发行版
        "WenQuanYi Zen Hei",    # Linux 老发行版兜底
    ])


def _latin_font_family() -> str:
    return _first_available_family([
        "Segoe UI",             # Windows
        "Helvetica Neue",       # macOS
        "DejaVu Sans",          # Linux
    ])


def _cover_font(
    text: str, pixel_size: float, bold: bool = False, italic: bool = False
) -> QFont:
    """按文本语言选择字体并调整像素尺寸。

    CJK 字形在微软雅黑里填满 em 方框，同 pt 下视觉比拉丁字大 ~15%。
    因此对 CJK 文本乘以 _CJK_VISUAL_SCALE，使译文在视觉上贴合原 PDF 文字大小。
    像素尺寸公式：font_pt × layout_scale（与 PDF 渲染同坐标系，逐 pt 换算）。
    """
    family = _cjk_font_family() if _has_cjk(text) else _latin_font_family()
    size = pixel_size * (_CJK_VISUAL_SCALE if _has_cjk(text) else 1.0)
    font = QFont(family)
    font.setPixelSize(max(1, int(round(size))))
    # 复现原文的标题/强调层级：粗体、斜体
    if bold:
        font.setBold(True)
    if italic:
        font.setItalic(True)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def _rect_overlap_ratio(a: QRectF, b: QRectF) -> float:
    """a 被 b 覆盖的面积比例（0~1），用于判断 span 是否已落在段框内。"""
    if a.isEmpty() or b.isEmpty():
        return 0.0
    inter = a.intersected(b)
    if inter.isEmpty():
        return 0.0
    return (inter.width() * inter.height()) / (a.width() * a.height())


class TextOverlay(QWidget):
    """
    覆盖在 QPdfView viewport 上的透明层。

    只负责绘制：
    1. 已选中文本的高亮矩形（蓝色半透明）—— 必须实现
    2. 浮动工具栏（选中后弹出）
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setStyleSheet("background: transparent;")

        self._highlights: List[QRectF] = []

        # ── 覆盖层（粗糙翻译）状态 ──
        self._cover_mode: str = COVER_TRANSPARENT
        self._cover_pages: dict = {}       # page -> [CoverSegment]（content 坐标已就绪）
        self._cover_layouts: dict = {}     # page -> PageLayout
        # page -> [TextSpan]：用于识别「未进入任何段落、但紧邻有译文段」的游离原文
        self._cover_spans: dict = {}
        # page -> [(x0,y0,x1,y1)]：图片/矢量图（表格线）区域，合并块避让用
        self._cover_obstacles: dict = {}
        # 双层版本号：全局版本（模式切换）+ 页级版本（流式增量只失效脏页）
        self._global_version: int = 0
        self._page_versions: dict[int, int] = {}
        # LRU 页缓存：(page, scale_key, global_v, page_v) -> QPixmap
        self._cover_cache: OrderedDict = OrderedDict()

        # ── 浮动工具栏 ──
        # 父级必须是 viewport（而非本透明层）：WA_TransparentForMouseEvents 会使其
        # 整个子树（含工具栏按钮）被真实命中测试跳过——按钮收不到真实点击。
        # 坐标与覆盖层一致（覆盖层覆盖整个 viewport，位于 (0,0)）。
        self._toolbar = FloatingToolbar(self.parentWidget() or self)
        self._toolbar.hide()

        # ── 轻量提示气泡（如「已复制」）──
        self._toast = Toast(self)
        self._toast.hide()

    @property
    def toolbar(self):
        return self._toolbar

    def set_highlights(self, rects: List[QRectF]):
        """设置高亮矩形列表（仅更新绘制，不控制工具栏）"""
        self._highlights = rects
        self.update()

    def show_toolbar_at(self, rects: List[QRectF]):
        """在选区上方显示浮动工具栏（仅在鼠标松开时调用）"""
        if not rects:
            self._toolbar.hide()
            return

        # 计算选区的包围矩形
        united = rects[0]
        for r in rects[1:]:
            united = united.united(r)

        toolbar_w = self._toolbar.sizeHint().width()
        toolbar_h = self._toolbar.sizeHint().height()
        x = int(united.center().x() - toolbar_w / 2)
        y = int(united.top() - toolbar_h - 8)

        # 边界检查
        vp_w = self.width()
        x = max(8, min(x, vp_w - toolbar_w - 8))
        y = max(8, y)

        self._toolbar.move(x, y)
        self._toolbar.show()
        self._toolbar.raise_()

    def show_toast(self, text: str, anchor_rect: QRectF | None = None) -> None:
        """在选区附近显示轻量提示气泡（如「已复制」），边界自动夹取。"""
        self._toast.adjustSize()
        w = self._toast.width()
        h = self._toast.height()
        if anchor_rect is not None:
            x = int(anchor_rect.center().x() - w / 2)
            y = int(anchor_rect.bottom() + 8)
        else:
            x = (self.width() - w) // 2
            y = (self.height() - h) // 2
        x = max(8, min(x, self.width() - w - 8))
        y = max(8, min(y, self.height() - h - 8))
        self._toast.show_toast(text, QPoint(x, y))

    def clear_highlights(self):
        """清除所有高亮和工具栏"""
        self._highlights.clear()
        self._toolbar.hide()
        self.update()

    # ── 覆盖层（粗糙翻译）API ──────────────────────────────

    @property
    def cover_mode(self) -> str:
        return self._cover_mode

    def set_cover_mode(self, mode: str) -> None:
        """切换覆盖层渲染模式（透明 / 白底原文 / 白底译文）。"""
        if mode not in COVER_MODES:
            return
        if mode == self._cover_mode:
            return
        self._cover_mode = mode
        self._bump_cache(None)
        self.update()

    def _bump_cache(self, pages: set[int] | None) -> None:
        """失效页缓存：pages=None 全部；否则仅指定页（页级版本+1 并剔除旧项）。

        流式翻译期间每 150ms 防抖刷新只 bump 收到译文的页 —— 其余页缓存
        原样保留，不再整页重渲染（旧实现全清导致的卡顿根因之一）。
        """
        if pages is None:
            self._global_version += 1
            self._page_versions.clear()
            self._cover_cache.clear()
            return
        for pg in pages:
            self._page_versions[pg] = self._page_versions.get(pg, 0) + 1
        for key in [k for k in self._cover_cache if k[0] in pages]:
            self._cover_cache.pop(key, None)

    def set_cover(
        self,
        pages: dict,
        layouts: dict,
        bump: bool = False,
        bump_pages: set[int] | None = None,
        spans: dict | None = None,
        obstacles: dict | None = None,
    ) -> None:
        """设置覆盖层数据。

        :param pages:      page -> [CoverSegment]（content_rect 已由 viewer 计算）
        :param layouts:    page -> PageLayout（页矩形与缩放）
        :param bump:       True = 全量失效（模式切换/完成）；与 bump_pages 二选一
        :param bump_pages: 仅这些页数据变化（流式增量）；空集合 = 仅同步引用
        :param spans:      page -> [TextSpan]；用于把「紧邻有译文段的游离原文」
                           一并遮盖，避免页眉/引用编号/公式碎片与译文混排
        """
        self._cover_pages = pages or {}
        self._cover_layouts = layouts or {}
        self._cover_spans = spans or {}
        self._cover_obstacles = obstacles or {}
        if bump_pages is not None:
            if bump_pages:
                self._bump_cache(bump_pages)
        elif bump:
            self._bump_cache(None)
        self.update()

    def clear_cover(self) -> None:
        self._cover_pages = {}
        self._cover_layouts = {}
        self._cover_mode = COVER_TRANSPARENT
        self._bump_cache(None)
        self.update()

    # ── 覆盖层绘制 ─────────────────────────────────────────

    def _scroll_offset(self) -> tuple[int, int]:
        """当前视口滚动偏移（内容坐标 → viewport 坐标）。

        覆盖层是 QPdfView viewport 的子控件，滚动条在其祖父 QPdfView 上。
        """
        try:
            vp = self.parentWidget()
            if vp is None:
                return 0, 0
            view = vp.parentWidget()
            hs = view.horizontalScrollBar().value() if hasattr(view, "horizontalScrollBar") else 0
            vs = view.verticalScrollBar().value() if hasattr(view, "verticalScrollBar") else 0
            return int(hs), int(vs)
        except Exception:
            return 0, 0

    def _draw_cover(self, painter: QPainter) -> None:
        """绘制覆盖层：按页绘制白底黑字（带按页 QPixmap 缓存）。"""
        if self._cover_mode == COVER_TRANSPARENT or not self._cover_pages:
            return
        if not self._cover_layouts:
            return

        hs, vs = self._scroll_offset()
        vp_rect = QRectF(0, 0, self.width(), self.height())

        for page, segs in self._cover_pages.items():
            layout = self._cover_layouts.get(page)
            if layout is None or not segs:
                continue
            page_vp = layout.rect.translated(-hs, -vs)
            if not page_vp.intersects(vp_rect):
                continue

            scale_key = int(layout.scale * 100)
            key = (
                page, scale_key, self._global_version,
                self._page_versions.get(page, 0),
            )
            pix = self._cover_cache.get(key)
            if pix is None:
                pix = self._render_page_pixmap(
                    page, layout, segs, self._cover_spans.get(page)
                )
                if pix is None or pix.isNull():
                    continue
                self._cover_cache[key] = pix
                # LRU 淘汰最旧（旧实现超限全清 → 连续缩放时反复全量重渲染）
                while len(self._cover_cache) > _COVER_CACHE_LIMIT:
                    self._cover_cache.popitem(last=False)
            else:
                self._cover_cache.move_to_end(key)

            painter.drawPixmap(page_vp.topLeft(), pix)

    def _compute_next_y(
        self, segs: list, page_h: float, origin, scale: float | None = None
    ) -> dict[int, float]:
        """按 x 范围重叠规则计算每段向下扩展的下界 next_y。

        替代旧版列感知（_cluster_columns + 25/75 分位裁剪 + 跨列 overflow 单独列）三件套：
        1. 不再把段归到「列」再做聚类 —— 直接以「下方哪个段的 x 与本段重叠」作边界。
        2. 全宽段（width > page_w × 0.5）天然与所有下方段 x 重叠 → 退回为页底或最近段顶。
        3. 段之间不存在水平重叠 → 自然不互相覆盖（PDF 文字流本质保证）。
        4. 段与段的下方重叠判定使用 2px 缓冲，规避抗锯齿/坐标舍入造成的假接触。

        :returns: id(seg) -> 下一页内 y 上限（已扣 _SEG_GAP；无下方重叠段 → 页底）。
        """
        items = [s for s in segs if s.content_rect and not s.content_rect.isEmpty()]
        page_bottom = origin.y() + float(page_h)
        next_y_by_seg: dict[int, float] = {}
        for seg in items:
            r = seg.content_rect
            below_y = []
            for b in items:
                if b is seg:
                    continue
                br = b.content_rect
                if br.y() <= r.y() + 1:
                    continue
                # x 重叠判定：要求有效重叠宽度 ≥ **本段自身宽度**的 25%（仅数像素
                # 的擦边接触不算 —— 上下标/公式编号/栏沟毛边曾把本段可用高度压到
                # 极限，触发过度缩字）。基准取本段而非较窄者：避免"极窄碎段搭在
                # 本段边缘"时按窄段比例凑数通过。
                ovl = min(br.right(), r.right()) - max(br.left(), r.left())
                if ovl > 2 and ovl >= 0.25 * r.width():
                    below_y.append(br.y())
            # scale 提供时用「随字号缩放的 margin」，否则退回固定 _SEG_GAP
            margin = _SEG_GAP if scale is None else _seg_margin(seg.font_size * scale)
            next_y_by_seg[id(seg)] = (
                min(below_y) - margin if below_y else page_bottom
            )
        return next_y_by_seg

    def _compute_next_x(
        self, segs: list, page_w: float, origin, scale: float | None = None
    ) -> dict[int, float]:
        """按「右侧 y 重叠段」计算每段横向可用右边界 next_x。

        与 _compute_next_y（纵向碰撞）对称的**横向碰撞**：
        - 对每段，右侧最近的、y 范围与本段重叠的段，其左边缘即横向边界；
        - 右侧没有碰撞段（如页眉/单行短段）→ 边界 = 页宽（译文可占满整页，
          不再被原文行宽自限换行 —— 数字截断 bug 的根因修复）；
        - 返回值为页面局部 x 坐标（已扣 _SEG_GAP），行宽 = next_x − 段左。

        :returns: id(seg) -> 页面局部横向右边界（content 坐标，已扣 GAP）。
        """
        items = [s for s in segs if s.content_rect and not s.content_rect.isEmpty()]
        page_right = origin.x() + float(page_w)
        next_x_by_seg: dict[int, float] = {}
        for seg in items:
            r = seg.content_rect
            right_bound = page_right
            for b in items:
                if b is seg:
                    continue
                br = b.content_rect
                # 在右侧（左边缘 ≥ 本段右边缘 − 2px 容差）且 y 范围有**有效重叠**
                # （≥ 本段自身高度的 15% 且 > 2px）：斜向擦边的单像素接触不再收窄
                # 本段行宽，避免"横向剩余空间没用完就缩字"。
                if br.left() >= r.right() - 2:
                    y_ovl = min(br.bottom(), r.bottom()) - max(br.top(), r.top())
                    if y_ovl > 2 and y_ovl >= 0.15 * r.height():
                        if br.left() < right_bound:
                            right_bound = br.left()
            margin = _SEG_GAP if scale is None else _seg_margin(seg.font_size * scale)
            next_x_by_seg[id(seg)] = right_bound - margin
        return next_x_by_seg

    def _compute_flow_offsets(
        self, plans: list, page_w: float, scale: float = 1.0,
        page_h: float | None = None,
    ) -> dict[int, float]:
        """单栏页的纵向空间再分配：段整体上下移动，把分散留白集中到页底。

        只改 y：不动 x、不动栏宽、不改段序；标题/页眉固定不动，正文以
        标题的「实际译文底部」为起点。这是老大指定的保守边界 ——
        双栏页的栏模型在渲染层不够可靠，一律保持作者原版式。

        偏移始终相对 `r0`（原文锚定位置），不受本轮已施加位移的影响，
        所以可以安全迭代（位移 → 重排字号 → 再位移）。
        """
        if not _ENABLE_FLOW_REFLOW:
            return {}

        page_h = page_h or max((p["r0"].bottom() for p in plans), default=0.0)
        layout_groups = self._flow_groups(plans, page_w, page_h)
        if layout_groups is None:
            return {}
        groups, fixed_ids = layout_groups

        offsets: dict[int, float] = {}
        for group in groups:
            group = sorted(group, key=lambda p: (p["r0"].top(), p["r0"].left()))
            if not group:
                continue
            cursor = group[0]["r0"].top()
            for p in group:
                r0 = p["r0"]
                is_fixed = id(p["seg"]) in fixed_ids
                # 固定段不动，但必须推进游标 —— 否则后面的正文会跨过它，
                # 出现「正文叠在标题上」（旧版视觉验收失败的根因之一）。
                target = r0.top() if is_fixed else max(0.0, cursor)
                off = target - r0.top()
                if not is_fixed and abs(off) > 0.5:
                    offsets[id(p["seg"])] = off
                cursor = max(cursor, target + p["flow_h"] + _seg_margin(p["font_px"]))
        return offsets

    def _flow_groups(
        self, plans: list, page_w: float, page_h: float
    ) -> tuple[list, set] | None:
        """把段分成可串行的栏组，返回 (groups, fixed_ids)；不适用返回 None。

        统一了「单栏 / 双栏 / 混合首页 / 坏段」的判定，供 reflow 和高度预算共用。
        """
        movable = [p for p in plans if not p["is_floating"]]
        total = len(movable)
        if total == 0:
            return None
        wide = sum(1 for p in movable if p["r0"].width() > page_w * 0.6)

        # 坏段：纵向几乎占满整页（PyMuPDF 把整页文本合进一个 block）
        if any(p["r0"].height() > page_h * 0.55 for p in movable):
            return None

        if wide >= 0.4 * total:
            tops = sorted(p["r0"].top() for p in movable)
            if any(abs(a - b) < 5.0 for a, b in zip(tops, tops[1:])):
                return None
            groups = [movable]
        else:
            if any(p["r0"].width() > page_w * 0.6 for p in movable):
                return None
            # 按段 x 中心的自然间隙分栏：支持 2 栏 / 3 栏（Brown 1989 就是
            # 三栏）。只按一个栏沟分左右两组，会把相邻两栏并成一组算总高，
            # 逼出过度缩字号（hint 0.69 的根因）。
            centers = sorted(p["r0"].center().x() for p in movable)
            cuts = [
                (centers[i] + centers[i + 1]) / 2.0
                for i in range(len(centers) - 1)
                if centers[i + 1] - centers[i] > page_w * 0.15
            ]
            if not cuts:
                # 退化：栏沟被表格线/小字填满时（CNKI 常见），按 x 中心
                # 中位数二分 —— 双栏是最常见的多栏形态。
                med = centers[len(centers) // 2]
                left = [p for p in movable if p["r0"].center().x() < med]
                right = [p for p in movable if p["r0"].center().x() >= med]
                if len(left) < 2 or len(right) < 2:
                    return None
                groups = [left, right]
            else:
                bounds = [0.0, *cuts, page_w + 1.0]
                groups = []
                for a, b in zip(bounds, bounds[1:]):
                    g = [p for p in movable if a <= p["r0"].center().x() < b]
                    if g:
                        groups.append(g)
                if len(groups) < 2 or any(len(g) < 2 for g in groups):
                    return None

        fixed_ids = {
            id(p["seg"]) for p in movable
            if p["is_heading"] or p["r0"].top() < page_h * 0.18
        }
        return groups, fixed_ids

    def _height_scale_hint(
        self, plans: list, page_w: float, page_h: float
    ) -> float:
        """按栏总高度给出全局字号缩放比例（1.0 = 不需要缩）。

        译文总高超过栏的可用高度时，硬排必然溢出、末尾被裁。这里先算一个
        比例，让主流程按比例缩小字号重排 —— 信息完整优先，宁可字小一点。
        下限 0.60，避免缩到不可读。
        """
        layout_groups = self._flow_groups(plans, page_w, page_h)
        if layout_groups is None:
            return 1.0
        groups, _ = layout_groups
        hint = 1.0
        for group in groups:
            if not group:
                continue
            total_h = sum(
                p["flow_h"] + _seg_margin(p["font_px"]) for p in group
            )
            avail = page_h - group[0]["r0"].top() - 6.0
            if total_h > avail > 0:
                hint = min(hint, avail / total_h)
        return max(0.60, hint)

    def _available_from_offsets(
        self, plans: list, offsets: dict, page_w: float, page_h: float
    ) -> tuple[dict, dict]:
        """用「施加位移后的实际位置」重算可用边界。

        与 `_available_from_plans` 的区别：这里用 r0 + offset 的**新位置**，
        而不是上一轮排版的实际文字矩形。因为位移后邻段让出的空间就是
        新的可用空间，本段可以据此放大字号。
        """
        boxes = {
            id(p["seg"]): p["r0"].translated(0.0, offsets.get(id(p["seg"]), 0.0))
            for p in plans
        }
        ny: dict[int, float] = {}
        nx: dict[int, float] = {}
        for p in plans:
            r = boxes[id(p["seg"])]
            margin = _seg_margin(p["font_px"])
            below, right = [], []
            for q in plans:
                if q is p:
                    continue
                qr = boxes[id(q["seg"])]
                x_ovl = min(r.right(), qr.right()) - max(r.left(), qr.left())
                if x_ovl >= 0.5 * min(r.width(), qr.width()) and qr.top() > r.top() + 1:
                    below.append(qr.top())
                y_ovl = min(r.bottom(), qr.bottom()) - max(r.top(), qr.top())
                if y_ovl >= 0.15 * r.height() and qr.left() > r.left() + 1:
                    right.append(qr.left())
            ny[id(p["seg"])] = min(below) - margin if below else page_h
            nx[id(p["seg"])] = min(right) - margin if right else page_w
        return ny, nx

    def _detect_column_gap(
        self, plans: list, page_w: float, page_h: float
    ) -> float | None:
        """用页面下半部分的行 bbox 做 x 投影，找栏沟中心；无沟返回 None。

        只看下半部分：首页顶部有跨栏标题/摘要，会把中间区域填满，
        全页投影会漏检。差分数组实现，复杂度 O(行数 + 页宽)。
        """
        # 单栏优先判据：多数段接近页宽 → 不可能是双栏（双栏段宽约半页）。
        # 不能只靠投影找沟：单栏页的居中标题、缩进、公式块都会制造假空白。
        total = sum(1 for p in plans if not p["is_floating"])
        wide = sum(
            1 for p in plans
            if not p["is_floating"] and p["r"].width() > page_w * 0.6
        )
        if total == 0 or wide >= 0.5 * total:
            return None

        # 用「原文段框 r0」而不是译文行：译文行宽会撑满到邻段边界，
        # 把栏沟填掉，投影永远找不到零覆盖带。
        width = int(page_w) + 2
        diff = [0] * width
        for p in plans:
            r = p["r0"]
            a = max(0, int(r.left()))
            b = min(int(page_w), int(r.right()))
            if b > a:
                diff[a] += 1
                diff[b] -= 1
        cover = [0] * width
        cur = 0
        for i in range(width):
            cur += diff[i]
            cover[i] = cur

        lo, hi = int(page_w * 0.30), int(page_w * 0.70)
        best_start, best_len, run = 0, 0, 0
        for i in range(lo, hi):
            if cover[i] == 0:
                run += 1
                if run > best_len:
                    best_len = run
                    best_start = i - run + 1
            else:
                run = 0
        if best_len < 18:
            return None
        gap_center = best_start + best_len / 2.0
        # 两侧都要有足够多的段：单栏页的标题缩进/公式块也会在中间留出
        # 空白带，只按「有零覆盖」判双栏会把单栏页拆成左右两组、堆乱。
        left_n = sum(
            1 for p in plans
            if not p["is_floating"] and p["r"].center().x() < gap_center
        )
        total = sum(1 for p in plans if not p["is_floating"])
        right_n = total - left_n
        if left_n < 3 or right_n < 3:
            return None
        if min(left_n, right_n) < 0.20 * total:
            return None
        return gap_center

    # ── 第一遍遮盖：只依赖原文几何 ──────────────────────────

    def _build_cover_rects(
        self, segs: list, spans: list | None, layout, page_w: float, page_h: float
    ) -> list[QRectF]:
        """生成「必须被不透明白底盖住」的矩形（页面局部坐标）。

        规则（与译文长度/字号/是否放得下完全无关）：
        1. 有译文的段：段框 + 每条 line_rect（外扩 _COVER_PAD）；
        2. 未译段：不产生矩形（原 PDF 透出，流式期间允许看到原文）；
        3. 游离 span（未进入任何段落）：若「紧邻有译文段」也遮盖 ——
           页眉页脚/引用编号/公式碎片与译文混排，是文字边角噪音的主源。

        这里刻意不施加 next_y / next_x / max_bottom：那些是译文排版约束，
        不允许反过来缩小原文遮盖范围（旧实现的核心缺陷）。
        """
        origin = layout.rect.topLeft()
        scale = layout.scale
        rects: list[QRectF] = []
        seg_boxes: list[QRectF] = []         # 所有段框（含未译段）
        translated_boxes: list[QRectF] = []  # 有译文段框（游离 span 邻近判定）

        for seg in segs:
            r = seg.content_rect.translated(-origin.x(), -origin.y())
            seg_boxes.append(r)
            if seg.display_text is None:
                continue
            translated_boxes.append(r)
            # 段框：补行间空隙、段内上标/公式碎片
            rects.append(QRectF(
                r.x() - _COVER_PAD, r.y() - _COVER_PAD,
                r.width() + 2 * _COVER_PAD, r.height() + 2 * _COVER_PAD,
            ))
            # 逐行 bbox：精确贴合原文文字范围
            for (x0_p, y0_p, x1_p, y1_p) in (seg.line_rects or []):
                lx = r.x() + (x0_p - seg.pdf_x) * scale
                ly = r.y() + (y0_p - seg.pdf_y) * scale
                lw = (x1_p - x0_p) * scale
                lh = (y1_p - y0_p) * scale
                rects.append(QRectF(
                    lx - _COVER_PAD, ly - _COVER_PAD,
                    lw + 2 * _COVER_PAD, lh + 2 * _COVER_PAD,
                ))

        if not spans:
            return rects

        for sp in spans:
            text = (getattr(sp, "text", "") or "").strip()
            if not text:
                continue
            sr = QRectF(
                sp.pdf_x * scale, sp.pdf_y * scale,
                sp.pdf_width * scale, sp.pdf_height * scale,
            )
            # 已落在某个段框内 → 段框白底会盖住它。
            # 阈值必须接近 1.0：只用 60% 重叠判定会把「半只脚在段外」的行
            # 误判为已覆盖，结果是段框盖住一半、另一半原文露出来
            # （CNKI 小字密集页的主要残留来源）。
            covered = False
            for b in seg_boxes:
                if sr.intersects(b) and _rect_overlap_ratio(sr, b) > 0.95:
                    covered = True
                    break
            if covered:
                continue
            # 只盖「紧邻有译文段」的游离 span：远离正文的页眉/页脚/参考文献
            # 保持原样，避免把整页涂成白块。
            if not self._is_adjacent_to_translated(sr, translated_boxes):
                continue
            rects.append(QRectF(
                sr.x() - _COVER_PAD, sr.y() - _COVER_PAD,
                sr.width() + 2 * _COVER_PAD, sr.height() + 2 * _COVER_PAD,
            ))
        return rects

    @staticmethod
    def _is_adjacent_to_translated(rect: QRectF, boxes: list[QRectF]) -> bool:
        """rect 是否与任一有译文段「视觉紧邻」（同列上下接续 / 同行左右接续）。

        阈值取字高倍数而非固定 pt，保证不同字号/缩放下行为一致：
        - 上下相邻：水平投影重叠 ≥ 30% 宽度，垂直间距 ≤ max(8px, 1.6 字高)；
        - 左右相邻：垂直投影重叠 ≥ 50% 高度，水平间距 ≤ max(12px, 2.5 字高)。
        绝对下限不可省：CNKI 这类 2.6pt 小字（缩放后仅 ~5px 高）若纯按
        倍数算，阈值只有 7px，紧挨着的下一行反而盖不到。
        先用外扩 3 字高的探针做 O(1) 排除，避免大页面上 O(spans×segs) 变慢。
        """
        h = max(1.0, rect.height())
        probe = rect.adjusted(-3.0 * h, -3.0 * h, 3.0 * h, 3.0 * h)
        for b in boxes:
            if not probe.intersects(b):
                continue
            x_ovl = min(rect.right(), b.right()) - max(rect.left(), b.left())
            if x_ovl > 0.3 * rect.width():
                v_gap = max(0.0, rect.top() - b.bottom(), b.top() - rect.bottom())
                if v_gap <= max(8.0, 1.6 * h):
                    return True
            y_ovl = min(rect.bottom(), b.bottom()) - max(rect.top(), b.top())
            if y_ovl > 0.5 * h:
                h_gap = max(0.0, rect.left() - b.right(), b.left() - rect.right())
                if h_gap <= max(12.0, 2.5 * h):
                    return True
        return False

    def _layout_flow(self, text: str, font, line_rects: list,
                     fallback_rect: tuple, line_width: float | None = None,
                     base_x: float | None = None) -> tuple:
        """逐行流动排版：译文在「可用行宽」里换行，行间做碰撞消除。

        智能断行（WordWrap，Qt 默认）：中文任意处断行，**数字/英文按词不拆**
        （之前用 WrapAnywhere 会把 "1993" 硬拆成 "(1"+"993"）。
        行宽来源：
        - `line_width` 提供（推荐）：横向碰撞可用宽度 —— 右侧没有碰撞段/没到
          页边时，译文可占满可用空间，**不再被原文行宽自限换行**（根因修复）；
        - 否则退化为原文行宽（旧行为，兼容调用方）。
        行 X 起点：
        - `base_x` 提供（推荐）：**所有译文行统一从该 X 起排（左对齐整齐）**——
          原文段落存在首行缩进/悬挂缩进/参差短行时，各行 lx 不同，若译文行跟随
          各自原文行 x，会出现「第二行左侧大量空白、第三行继承缩进」的奇怪缩进；
        - 否则退化为跟随原文行 x（旧行为，兼容调用方）。
        行间碰撞消除：译文字体行高通常大于原文行 bbox，直接用原文行 top 会顶到
        上一行底 → cursor_y 单调递增游标保证任意两行矩形互不重叠。

        返回 (tl, draw_rects, text_h)：draw_rects 为每行页面局部矩形 (x,y,w,h)。
        """
        tl = QTextLayout(text)
        tl.setFont(font)
        t_opt = QTextOption()
        # 智能断行：中文任意断，数字/英文按词不拆（数字截断 bug 根因修复）
        t_opt.setWrapMode(QTextOption.WrapMode.WordWrap)
        tl.setTextOption(t_opt)
        tl.beginLayout()
        draw_rects: list[tuple[float, float, float, float]] = []
        if line_rects:
            last_lx = line_rects[-1][0]
            last_lw = line_rects[-1][2]
            cursor_y = line_rects[0][1]  # 首行对齐原文首行 top
            for (_lx, _ly, _lw, _lh) in line_rects:
                line = tl.createLine()
                if not line.isValid():
                    break
                lw = line_width if line_width is not None else _lw
                line.setLineWidth(max(1.0, lw))
                # 行高必须用「译文自身行高」，不能 max(原文行高)：
                # 原文行 bbox 常 30+px（含上下留白），会把 13px 的译文撑成
                # 30px 行，行间/段间出现大量空白。cursor_y 已保证不重叠。
                lh = line.height() * _LINE_LEADING
                # 碰撞消除：绝不顶到上一行；行距不足时顺延游标
                ly = max(_ly, cursor_y)
                x = base_x if base_x is not None else _lx
                draw_rects.append((x, ly, lw, lh))
                cursor_y = ly + lh + _LINE_GAP
            # 剩余文本继续排（宽 = 最后一行宽，y 沿游标向下累加）
            while True:
                line = tl.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(max(1.0, last_lw if line_width is None else line_width))
                hh = line.height() * _LINE_LEADING
                x = base_x if base_x is not None else last_lx
                draw_rects.append((x, cursor_y,
                                   last_lw if line_width is None else line_width, hh))
                cursor_y += hh + _LINE_GAP
        else:  # 无行矩形（旧数据兜底）：整段单矩形内换行
            fx, fy, fw, _fh = fallback_rect
            y = fy
            while True:
                line = tl.createLine()
                if not line.isValid():
                    break
                lw = line_width if line_width is not None else fw
                line.setLineWidth(max(1.0, lw))
                hh = line.height() * _LINE_LEADING
                x = base_x if base_x is not None else fx
                draw_rects.append((x, y, lw, hh))
                y += hh + _LINE_GAP
        tl.endLayout()
        text_h = sum(h for (_x, _y, _w, h) in draw_rects)
        return tl, draw_rects, text_h

    def _layout_segment(
        self, seg, layout, origin, next_y: dict, next_x: dict,
        page_w: float, page_h: float, y_shift: float = 0.0,
        font_scale: float = 1.0, heading_floor: float = 0.0,
        body_p90: float = 0.0,
    ) -> dict | None:
        """计算单段译文的排版方案（只算不画），返回 None 表示无需绘制。

        抽出来的目的：紧凑排布需要**真实 text_h** 才能串行推进 cursor。
        先对所有段跑一遍本函数拿到高度，再计算偏移，最后统一绘制。
        """
        if seg.display_text is None:
            if self._cover_mode != COVER_ORIGINAL:
                return None
            text = seg.text.strip()
        else:
            text = seg.display_text.strip()
        if not text:
            return None

        off_x = getattr(seg, "offset_x", 0.0)
        off_y = getattr(seg, "offset_y", 0.0)
        is_floating = off_x != 0.0 or off_y != 0.0
        # r0 = 原文锚定位置（reflow 排序/算偏移的基准，始终不变）；
        # r  = 本轮实际排版位置（含 reflow 位移），draw_rects 直接基于它，
        #      绘制时不再二次平移。
        r0 = seg.content_rect.translated(-origin.x() + off_x, -origin.y() + off_y)
        r = r0.translated(0.0, y_shift)
        if r.width() < _SEG_MIN_WIDTH:
            return None

        line_rects = []
        if seg.line_rects:
            for (x0_p, y0_p, x1_p, y1_p) in seg.line_rects:
                line_rects.append((
                    r.x() + (x0_p - seg.pdf_x) * layout.scale,
                    r.y() + (y0_p - seg.pdf_y) * layout.scale,
                    (x1_p - x0_p) * layout.scale,
                    (y1_p - y0_p) * layout.scale,
                ))
        fallback_rect = (r.x(), r.y(), r.width(), r.height())
        if not line_rects:
            line_rects = [fallback_rect]

        avail_h_guess = max(
            0.0,
            (page_h if is_floating else next_y[id(seg)] - origin.y()) - r.y(),
        )
        # 小字段：只有空间足够（≥3 行）才放大到可读字号，否则保持 10px 下限。
        # 无条件放大 13px 会把页面挤爆（实测 Brown p1 有 3 段超页）。
        min_px = (
            _READABLE_MIN_PX
            if avail_h_guess >= 3 * _READABLE_MIN_PX
            else _FIT_MIN_FONT_PX
        )
        # font_scale：高度预算不足时的全局字号缩放（1.0 = 不缩）
        base_px = max(
            max(seg.font_size * layout.scale, min_px) * font_scale,
            _FIT_MIN_FONT_PX,
        )
        # 标题层级保护：标题字号至少比正文 90 分位大 15%。否则正文被
        # 小字下限（10/13px）抬起后，可能反过来比小标题还大，视觉上
        # 正文看着更像标题。
        is_title = bool(getattr(seg, "is_heading", False)) or (
            body_p90 > 0 and seg.font_size >= body_p90 * 1.08
        )
        if is_title and heading_floor > 0:
            base_px = max(base_px, heading_floor)

        if is_floating:
            avail_h = max(0.0, page_h - r.y() - _seg_margin(base_px))
        else:
            avail_h = max(0.0, next_y[id(seg)] - origin.y() - r.y())

        avail_w = max(0.0, next_x[id(seg)] - origin.x() - r.x())
        avail_w = max(avail_w, min(24.0, max(0.0, page_w - r.x())))

        _FIT_SCALES = (1.0, 0.9, 0.8, 0.7, 0.65, 0.6)
        font = _cover_font(
            text, base_px, getattr(seg, "bold", False),
            getattr(seg, "italic", False),
        )
        tl, draw_rects, text_h = self._layout_flow(
            text, font, line_rects, fallback_rect, line_width=avail_w, base_x=r.x()
        )
        font_px = base_px
        if text_h > avail_h + 1.0:
            for cand_scale in _FIT_SCALES[1:]:
                cand = max(base_px * cand_scale, _FIT_MIN_FONT_PX)
                font = _cover_font(text, cand, getattr(seg, "bold", False),
                                    getattr(seg, "italic", False))
                tl, draw_rects, text_h = self._layout_flow(
                    text, font, line_rects, fallback_rect, line_width=avail_w, base_x=r.x()
                )
                if text_h <= avail_h + 1.0 or cand <= _FIT_MIN_FONT_PX + 0.5:
                    font_px = cand
                    break
            else:
                cand = min(_FIT_MIN_FONT_PX, base_px)
                font = _cover_font(text, cand, getattr(seg, "bold", False),
                                    getattr(seg, "italic", False))
                tl, draw_rects, text_h = self._layout_flow(
                    text, font, line_rects, fallback_rect, line_width=avail_w, base_x=r.x()
                )
                font_px = cand

        orig_h = sum(h for (_lx, _ly, _w, h) in line_rects)
        box_h = max(orig_h, text_h)
        if is_floating:
            max_bottom = r.y() + box_h + 2 * _COVER_PAD
        else:
            max_bottom = min(r.y() + box_h + 2 * _COVER_PAD,
                             next_y[id(seg)] - origin.y())
        max_bottom = max(0.0, max_bottom)

        x0 = max(0.0, r.x() - _COVER_PAD)
        x1 = min(page_w, next_x[id(seg)] - origin.x() + _COVER_PAD)
        clip_w = max(0.0, x1 - x0)
        if clip_w <= 0.0 or max_bottom <= 0.0:
            return None

        # 实际文字底部（相对 r0 顶）：draw_rects 的首行可能比段框顶低，
        # 只 sum 行高会低估底部 → reflow 的下一段压上来。
        flow_h = (
            draw_rects[-1][1] + draw_rects[-1][3] - r0.y()
            if draw_rects else text_h
        )
        return {
            "seg": seg, "text": text, "r": r, "r0": r0, "y_shift": y_shift,
            "font": font, "tl": tl,
            "draw_rects": draw_rects, "text_h": text_h, "flow_h": flow_h,
            "font_px": font_px,
            "box_h": box_h, "max_bottom": max_bottom, "x0": x0, "clip_w": clip_w,
            "is_floating": is_floating,
            "is_heading": bool(getattr(seg, "is_heading", False)),
        }

    @staticmethod
    def _plan_bbox(plan: dict) -> QRectF | None:
        """一段译文实际占据的矩形（所有绘制行的并集）。"""
        rects = plan["draw_rects"]
        if not rects:
            return None
        box = QRectF(rects[0][0], rects[0][1], rects[0][2], rects[0][3])
        for (x, y, w, h) in rects[1:]:
            box = box.united(QRectF(x, y, w, h))
        return box

    def _available_from_plans(
        self, plans: list, page_w: float, page_h: float
    ) -> tuple[dict, dict]:
        """用「邻段的实际译文占用」重算每段可用边界（空间再分配的核心）。

        旧做法用邻段的**原文框**算 next_y / next_x：原文段落一样长，
        译文却可能只有一两行，邻段下方/右侧的大片空白就白白浪费，
        被夹在中间的段落反而只能缩字号。

        这里改用上一轮排版的**实际矩形**：
        - 下方边界 = 同栏下方段实际译文顶部 − margin；
        - 右侧边界 = 右侧 y 重叠段实际译文左缘 − margin。
        邻段译文短 → 边界自然放宽 → 本段可以向下/向右扩展、字号变大。
        """
        items = []
        for p in plans:
            box = self._plan_bbox(p)
            if box is not None:
                items.append((p, box))

        ny: dict[int, float] = {}
        nx: dict[int, float] = {}
        for p, box in items:
            margin = _seg_margin(p["font_px"])
            below = []
            right = []
            for q, qb in items:
                if q is p:
                    continue
                x_ovl = min(box.right(), qb.right()) - max(box.left(), qb.left())
                if x_ovl >= 0.5 * min(box.width(), qb.width()) and qb.top() > box.top() + 1:
                    below.append(qb.top())
                y_ovl = min(box.bottom(), qb.bottom()) - max(box.top(), qb.top())
                if y_ovl >= 0.15 * box.height() and qb.left() > box.left() + 1:
                    right.append(qb.left())
            ny[id(p["seg"])] = min(below) - margin if below else page_h
            nx[id(p["seg"])] = min(right) - margin if right else page_w
        return ny, nx

    @staticmethod
    def _plans_overlap(a: dict, b: dict) -> bool:
        """两段译文是否有实质重叠（任一对方行面积的 30% 以上）。"""
        for (ax, ay, aw, ah) in a["draw_rects"]:
            for (bx, by, bw, bh) in b["draw_rects"]:
                iw = min(ax + aw, bx + bw) - max(ax, bx)
                ih = min(ay + ah, by + bh) - max(ay, by)
                if iw > 0 and ih > 0:
                    if iw * ih > 0.30 * min(aw * ah, bw * bh):
                        return True
        return False

    def _draw_plan(self, p: QPainter, plan: dict, align, page_h: float) -> None:
        """绘制单个排版方案（合并块与普通段共用）。"""
        max_bottom = min(
            plan["r"].y() + plan["box_h"] + 2 * _COVER_PAD, page_h
        )
        if max_bottom <= 0.0 or plan["clip_w"] <= 0.0:
            return
        p.save()
        p.setClipRect(QRectF(plan["x0"], 0.0, plan["clip_w"], max_bottom))
        p.setFont(plan["font"])
        pen = _COVER_FG
        raw_color = int(getattr(plan["seg"], "color", 0) or 0) & 0xFFFFFF
        if raw_color:
            src_color = QColor.fromRgb(raw_color)
            if src_color.lightness() < 190:
                pen = src_color
        p.setPen(pen)
        for i, (lx, ly, lw, lh) in enumerate(plan["draw_rects"]):
            if ly + lh <= 0 or ly >= max_bottom:
                continue
            line = plan["tl"].lineAt(i)
            if not line.isValid():
                continue
            start = line.textStart()
            line_text = plan["text"][start:start + line.textLength()]
            if line_text:
                p.drawText(QRectF(lx, ly, lw, lh), align, line_text)
        p.restore()

    def _merge_tiny_groups(
        self, plans: list, groups: list | None, page_w: float,
        page_h: float, scale: float, obstacles: list | None = None,
    ) -> tuple[list[dict], set[int]]:
        """把每栏内连续的极小字段落合并成一个可读块。

        整页 2.6pt 的 PDF（CNKI 常见）逐段排版时，段间 margin + 首行偏移
        会吃掉大量高度，最后只能缩到 10px 并裁切。合并成连续文本后按
        13px 排，段落间距消失，通常能完整放下。

        返回 (合并块计划列表, 已被合并的 seg id 集合)。
        """
        merged: list[dict] = []
        consumed: set[int] = set()
        if not groups:
            return merged, consumed

        obstacle_rects = [
            QRectF(x0 * scale, y0 * scale,
                   (x1 - x0) * scale, (y1 - y0) * scale)
            for (x0, y0, x1, y1) in (obstacles or [])
        ]

        for group in groups:
            ordered = sorted(
                group, key=lambda p: (p["r0"].top(), p["r0"].left())
            )
            blocks: list[list] = []
            cur: list = []
            for p in ordered:
                is_tiny = (
                    p["seg"].font_size * scale < _READABLE_MIN_PX
                    and p["text"].strip()
                )
                if not is_tiny:
                    if len(cur) >= 2:
                        blocks.append(cur)
                    cur = []
                    continue
                # 遇到图片/表格线：断开。否则合并块会把图元吞进文本里，
                # 文字直接盖在表格上（CNKI 页实测的翻车点）。
                if any(p["r0"].intersects(o) for o in obstacle_rects):
                    if len(cur) >= 2:
                        blocks.append(cur)
                    cur = []
                    continue
                cur.append(p)
            if len(cur) >= 2:
                blocks.append(cur)

            for tiny in blocks:
                x0 = min(p["r0"].left() for p in tiny)
                x1 = max(p["r0"].right() for p in tiny)
                y0 = tiny[0]["r0"].top()
                y1 = max(p["r0"].bottom() for p in tiny)
                width = max(24.0, x1 - x0)
                text = " ".join(p["text"].strip() for p in tiny)

                font = _cover_font(text, _READABLE_MIN_PX)
                tl, rects, th = self._layout_flow(
                    text, font,
                    [(x0, y0, width, max(12.0, y1 - y0))],
                    (x0, y0, width, max(12.0, y1 - y0)),
                    line_width=width, base_x=x0,
                )
                if not rects:
                    continue
                # 最终保护：合并块整体（含排版后的高度）一旦压到图片/表格，
                # 整组放弃合并 —— 回到逐段 10px，至少不破坏图表。
                merged_box = QRectF(x0, y0, width, max(th, 1.0))
                if any(merged_box.intersects(o) for o in obstacle_rects):
                    continue
                merged.append({
                    "seg": tiny[0]["seg"], "text": text,
                    "r": QRectF(x0, y0, width, th),
                    "r0": QRectF(x0, y0, width, th), "y_shift": 0.0,
                    "font": font, "tl": tl, "draw_rects": rects,
                    "text_h": th, "flow_h": th, "font_px": _READABLE_MIN_PX,
                    "box_h": th, "max_bottom": min(page_h, y0 + th + 4.0),
                    "x0": x0 - _COVER_PAD, "clip_w": width + 2 * _COVER_PAD,
                    "is_floating": False, "is_heading": False,
                })
                consumed.update(id(p["seg"]) for p in tiny)
        return merged, consumed

    def _render_page_pixmap(self, page: int, layout, segs, spans=None) -> QPixmap | None:
        """把一页的覆盖层（白底 + 文本）预渲染为透明底 pixmap。

        **渲染顺序（关键约束）**：先「遮盖」，后「译文」，两遍互不干扰。
        遮盖范围只由原文几何决定 —— 译文长度、字号、能否放下都不允许反过来
        缩小白底（旧实现共用 box_h/max_bottom，导致短译文时原文整行漏出）。

        第一遍遮盖：
        - 有译文的段：段框 + 逐行 bbox，无条件画满（不施加 next_y/clip）；
        - 紧邻有译文段的游离 span（被 build_segments 过滤掉的页眉/编号/公式碎片）；
        - 未译段：完全不画 → 原 PDF 透出（流式期间允许看到原文）。

        第二遍译文：碰撞边界只用于译文定位与裁剪。

        布局器逻辑（按段自身范围 + x 重叠碰撞消除）：
        - **next_y**：每段向下扩展上限 = 与本段 x 重叠的最近下方段顶部 − GAP（无则页底）。
          替代旧版「按 x 中心聚列 + 25/75 分位裁剪 + 跨列 overflow 单独全宽列」三件套：
            · 列聚类会把横跨坏段既归到原列又归到 overflow 列 → 重复绘制全宽白底盖邻列；
            · 分位裁剪在横跨坏段存在时拉偏列边界 → 本列段被裁窄 → 译文显示不全；
            · 新方案不再做「列」抽象，直接以「x 范围是否重叠」判定，根除双重问题。
        - **clip rect**：每段用自己的 content_rect（外扩 _COVER_PAD）水平裁剪，
          垂直裁到 max_bottom = min(段底+白底扩张, next_y)。
          保证：① 本段白底/文字完全覆盖本段原文；② 水平方向不会越界到不重叠的他段。
        - **字号**：先按 base_px 排版；若 text_h > avail_h 则迭代缩小
          （步长 0.9/0.8/0.7/0.65/0.6，floor = _FIT_MIN_FONT_PX），
          真正放不下时才允许轻微裁切。标题/正文字号差异化恢复，跨列不互相挤小字号。
        - **关键**：每行译文 drawText 前必须 p.setFont(font)（否则译文全用 painter
          默认字体渲染，导致「均码变小」的视觉问题——这是覆盖层一直存在的核心 bug）。
        """
        w = max(1, int(round(layout.rect.width())))
        h = max(1, int(round(layout.rect.height())))
        dpr = self.devicePixelRatioF() or 1.0

        # 像素帽：极端缩放（8×+HiDPI）下整页 RGBA 可达数百 MB —— 超限按比例
        # 降低内部分辨率（视觉轻微变糊，换取内存安全）
        total_px = float(w) * float(h) * dpr * dpr
        if total_px > _PIXMAP_MAX_PIXELS:
            dpr *= (_PIXMAP_MAX_PIXELS / total_px) ** 0.5

        pix = QPixmap(int(round(w * dpr)), int(round(h * dpr)))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)

        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        origin = layout.rect.topLeft()

        # ── 第一遍：遮盖（只依赖原文几何）──────────────────────
        # 不含任何「译文放不放得下」的判断：即使某段字号过小/行宽过窄导致
        # 译文画不出来，也必须先把它对应的原文盖干净。
        p.save()
        p.setClipRect(QRectF(0.0, 0.0, float(w), float(h)))
        for rect in self._build_cover_rects(segs, spans, layout, float(w), float(h)):
            p.fillRect(rect, _COVER_BG)
        p.restore()

        # ── 每段的下方扩展上界（纵向碰撞：x 重叠规则，仅约束译文）──
        next_y_by_seg = self._compute_next_y(segs, float(h), origin, layout.scale)
        # ── 每段的横向可用右边界（横向碰撞：右侧 y 重叠段 / 页边，仅约束译文）──
        next_x_by_seg = self._compute_next_x(segs, float(w), origin, layout.scale)

        # 绘制顺序：普通段按 (y, x) 升序（上方先画）；**被拖拽偏移的浮动段排序值
        # 更大 → 排在最后绘制，浮在其他段白底之上** —— 拖出来的字块不被盖住。
        # （旧代码键值写反：floating=0 排最前 → 最先画 → 反被普通段覆盖）
        def _float_key(s) -> tuple:
            floating = (
                getattr(s, "offset_x", 0.0) != 0.0
                or getattr(s, "offset_y", 0.0) != 0.0
            )
            return (1 if floating else 0, s.content_rect.y(), s.content_rect.x())

        ordered_segs = sorted(
            [s for s in segs if s.content_rect and not s.content_rect.isEmpty()],
            key=_float_key,
        )
        # ── 第二遍：先排版（拿真实 text_h）→ 算紧凑偏移 → 统一绘制 ──
        # 必须分成两阶段：紧凑排布的 cursor 要用真实译文高度；用估算值
        # 会在低估时叠成一团（之前两版上移算法翻车的根因）。
        def _run_round(
            ny_map: dict, nx_map: dict, shifts: dict | None = None,
            font_scale: float = 1.0,
        ) -> dict[int, dict]:
            shifts = shifts or {}
            out: dict[int, dict] = {}
            for seg in ordered_segs:
                plan = self._layout_segment(
                    seg, layout, origin, ny_map, nx_map, float(w), float(h),
                    shifts.get(id(seg), 0.0), font_scale,
                    heading_floor, body_p90,
                )
                if plan is not None:
                    out[id(seg)] = plan
            return out

        def _score(d: dict) -> tuple:
            reach = sum(1 for p in d.values() if p["font_px"] >= _FIT_MIN_FONT_PX - 0.5)
            return (reach, sum(p["font_px"] for p in d.values()))

        def _no_overlap(d: dict) -> bool:
            ps = list(d.values())
            return not any(
                self._plans_overlap(ps[i], ps[j])
                for i in range(len(ps)) for j in range(i + 1, len(ps))
            )

        def _fits_page(d: dict) -> bool:
            """所有译文必须完整落在页面内；超页意味着信息被裁掉，不可接受。"""
            page_h_px = float(h)
            for p in d.values():
                for (_x, y, _w, lh) in p["draw_rects"]:
                    if y + lh > page_h_px + 2.0:
                        return False
            return True

        # 闭环：排版 → 求位移 → 带位移重排（avail_h 变大，字号可能提升）
        # → 用新位置再求位移。没有位移（版面不适用）时自然退化为锚定版。
        # 标题层级基准：正文字号 90 分位 × 1.15 作为标题字号下限
        body_sizes = sorted(
            s.font_size for s in segs
            if s.display_text and s.text.strip()
            and not getattr(s, "is_heading", False)
        )
        body_p90 = (
            body_sizes[min(len(body_sizes) - 1, int(len(body_sizes) * 0.9))]
            if body_sizes else 0.0
        )
        heading_floor = body_p90 * layout.scale * 1.15

        round0 = _run_round(next_y_by_seg, next_x_by_seg)
        # 高度预算：译文总高超过栏高时，先算一个全局字号比例并重排，
        # 否则 reflow 必然把末尾推出页面（只能裁切，丢信息）。
        font_hint = self._height_scale_hint(
            list(round0.values()), float(w), float(h)
        )
        if font_hint < 0.98:
            round0 = _run_round(
                next_y_by_seg, next_x_by_seg, font_scale=font_hint
            )

        offs0 = self._compute_flow_offsets(
            list(round0.values()), float(w), layout.scale, float(h)
        )
        round1 = _run_round(
            next_y_by_seg, next_x_by_seg, offs0, font_hint
        )

        if offs0 and (not _no_overlap(round1) or not _fits_page(round1)):
            # 保底：reflow 一旦产生重叠或把译文推出页面，整页回到锚定版。
            # 信息完整性优先于空间利用率（weird_fonts 这类页会命中这里；
            # 双栏长文总高度超过页面时也会命中，需要全局字号缩放才能解）。
            plans_by_id = round0
        else:
            offs1 = self._compute_flow_offsets(
                list(round1.values()), float(w), layout.scale, float(h)
            )
            ny2, nx2 = self._available_from_offsets(
                list(round1.values()), offs1, float(w), float(h)
            )
            round2 = _run_round(ny2, nx2, offs1, font_hint)
            plans_by_id = round1
            if (_score(round2) > _score(round1)
                    and _no_overlap(round2) and _fits_page(round2)):
                plans_by_id = round2

        # 极小字合并：同栏连续的小字段落合成一个可读块（整页 2.6pt 的
        # CNKI 类 PDF，逐段排会因段间 margin/首行偏移而放不下）。
        if _ENABLE_TINY_MERGE:
            merged_plans, consumed = self._merge_tiny_groups(
                list(plans_by_id.values()),
                (self._flow_groups(
                    list(plans_by_id.values()), float(w), float(h)
                ) or (None,))[0],
                float(w), float(h), layout.scale,
                self._cover_obstacles.get(page),
            )
        else:
            merged_plans, consumed = [], set()

        _ALIGN = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        for m in merged_plans:
            self._draw_plan(p, m, _ALIGN, float(h))
        for seg in ordered_segs:
            if id(seg) in consumed:
                continue
            plan = plans_by_id.get(id(seg))
            if plan is None:
                continue
            self._draw_plan(p, plan, _ALIGN, float(h))

        p.end()
        return pix

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        # 覆盖层（粗糙翻译白底黑字）先画，选区高亮叠在上面
        self._draw_cover(painter)

        if self._highlights:
            painter.setBrush(QColor(0, 120, 255, 50))
            painter.setPen(Qt.NoPen)
            for rect in self._highlights:
                expanded = rect.adjusted(-1, -1, 1, 1)
                painter.drawRoundedRect(expanded, 2, 2)

        painter.end()


class FloatingToolbar(QWidget):
    """浮动工具栏 — 选中文本后弹出，显示在选区上方。

    提供：复制 / 翻译 / 搜索 / 关闭。
    固定暖象牙配色（不随主题），在任何 PDF 背景下都清晰可读。
    """

    # ── 固定配色（不依赖主题，保证明暗背景下都可读）──
    BG = "#f7ecd2"        # 暖象牙底色
    BG_HOVER = "#eddcae"  # 按钮悬浮
    BG_PRESS = "#dfc98e"  # 按钮按下
    BORDER = "#d4a853"    # 金色描边
    FG = "#2c2416"        # 深墨色文字
    CLOSE_FG = "#8a5a3a"  # 关闭按钮文字
    CLOSE_HOVER = "#f0d2c8"

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        # 关键：QSS 对 QWidget 本体的 background/border/border-radius
        # 必须设置 WA_StyledBackground 才会生效（否则背景透明、圆角丢失）
        self.setAttribute(Qt.WA_StyledBackground, True)

        self.setStyleSheet(f"""
            FloatingToolbar {{
                background-color: {self.BG};
                border: 1.5px solid {self.BORDER};
                border-radius: 8px;
            }}
            FloatingToolbar QPushButton {{
                background-color: transparent;
                color: {self.FG};
                border: none;
                border-radius: 5px;
                padding: 5px 12px;
                font-size: 12px;
                font-weight: 500;
            }}
            FloatingToolbar QPushButton:hover {{
                background-color: {self.BG_HOVER};
            }}
            FloatingToolbar QPushButton:pressed {{
                background-color: {self.BG_PRESS};
            }}
            FloatingToolbar QPushButton#closeBtn {{
                padding: 5px 9px;
                color: {self.CLOSE_FG};
                font-size: 13px;
            }}
            FloatingToolbar QPushButton#closeBtn:hover {{
                background-color: {self.CLOSE_HOVER};
                color: #8a2a2a;
            }}
        """)

        # 柔和浮起感
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(14)
        shadow.setColor(QColor(0, 0, 0, 70))
        shadow.setOffset(0, 2)
        self.setGraphicsEffect(shadow)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(6, 4, 6, 4)
        layout.setSpacing(2)

        self.copy_btn = QPushButton(" 复制")
        self.copy_btn.setIcon(svg_icon("copy", self.FG, 14))
        self.copy_btn.setToolTip("复制选中文本到剪贴板")
        layout.addWidget(self.copy_btn)

        self.translate_btn = QPushButton(" 翻译")
        self.translate_btn.setIcon(svg_icon("translate", self.FG, 14))
        self.translate_btn.setToolTip("把选中文本发到即时翻译")
        layout.addWidget(self.translate_btn)

        self.search_btn = QPushButton(" 搜索")
        self.search_btn.setIcon(svg_icon("search", self.FG, 14))
        self.search_btn.setToolTip("在 Google Scholar 中搜索")
        layout.addWidget(self.search_btn)

        # 分隔线
        sep = QWidget()
        sep.setAttribute(Qt.WA_StyledBackground, True)
        sep.setFixedSize(1, 16)
        sep.setStyleSheet("background-color: #cbb27a;")
        layout.addWidget(sep)

        self.close_btn = QPushButton("✕")
        self.close_btn.setObjectName("closeBtn")
        self.close_btn.setToolTip("取消选择")
        self.close_btn.setFixedWidth(32)
        layout.addWidget(self.close_btn)

        # 复制反馈恢复定时器（成员持有，避免 singleShot 绑方法被 GC）
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(1200)
        self._copy_reset_timer.timeout.connect(self.reset_copy)

        self.setFixedSize(self.sizeHint())

    def show_copied(self) -> None:
        """复制成功反馈：切换为「已复制」，1.2s 后自动恢复"""
        self.copy_btn.setIcon(svg_icon("check", self.FG, 14))
        self.copy_btn.setText(" 已复制")
        self._copy_reset_timer.start()

    def reset_copy(self) -> None:
        self.copy_btn.setIcon(svg_icon("copy", self.FG, 14))
        self.copy_btn.setText(" 复制")


class Toast(QLabel):
    """轻量提示气泡：深底浅字、圆角、淡入淡出后自动消失（如「已复制」）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(
            "background-color: rgba(46, 36, 20, 235);"
            "color: #f5e6c8;"
            "border: 1px solid #d4a853;"
            "border-radius: 6px;"
            "padding: 5px 14px;"
            "font-size: 12px;"
            "font-weight: 500;"
        )
        self.hide()
        self._fade = QGraphicsOpacityEffect(self)
        self._fade.setOpacity(0.0)
        self.setGraphicsEffect(self._fade)
        self._anim = QPropertyAnimation(self._fade, b"opacity", self)
        self._anim.finished.connect(self._on_anim_finished)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.setInterval(1500)
        self._hide_timer.timeout.connect(self._fade_out)
        self._fading_out = False

    def show_toast(self, text: str, pos: QPoint) -> None:
        """显示气泡：淡入 → 停留 1.5s → 淡出隐藏。"""
        self.setText(text)
        self.adjustSize()
        self.move(pos)
        self._anim.stop()
        self._hide_timer.stop()
        self._fading_out = False
        self._fade.setOpacity(0.0)
        self.show()
        self.raise_()
        self._anim.setDuration(150)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._hide_timer.start()

    def _fade_out(self) -> None:
        self._anim.stop()
        self._fading_out = True
        self._anim.setDuration(250)
        self._anim.setStartValue(self._fade.opacity())
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _on_anim_finished(self) -> None:
        if self._fading_out:
            self.hide()
            self._fading_out = False