"""
书架面板 —— 文档库列表（QStyledItemDelegate 自绘，449 行不建控件）。

为什么用 delegate：早先每行塞一个 QWidget + StatusBadge（约 6 个控件/行），
449 行 ≈ 2700 个控件，构造要 1.4s、输入搜索卡顿。改成纯绘制后是毫秒级。
**行内不得改回每行一个控件**，行高固定才能走 setUniformItemSizes 的快速定位。

视觉约定（美术方向 §6.1 书架行 / §7.1 第二笔，颜色与尺寸全部取 theme 令牌）：
- 行高只有一个来源：ROW_HEIGHT_SHELF（72 = 上内距 8 + 封面 56 + 下内距 8）；
- 一行三行文字，**顶端对齐**（所有行书名同一 y，F 型左缘可纵向扫描）：书名
  TYPE_BODY_LG/500/text_primary ＋ 标题译文 TYPE_META/400（淡于书名、实于元信息）＋
  元信息 TYPE_META/text_secondary（作者 · 年份 · 页数，右侧 mono 页码）；
  状态徽标与书名同行、右缘对齐；
- 左侧封面 40x56：内容框左缘 → 选中金条 2px → 留白 8 → 封面 → 12 → 书名；
  封面 x 与选中态无关（选中只加金条与底色，整行不位移），金条永远不被封面压住；
- 状态徽标：RADIUS_SM 小圆角矩形 ＋ 6px 语义圆点 ＋ TYPE_MICRO，横向内距 6、纵向 0，
  语义 *_muted 底 ＋ 28% 同色描边；组件库 StatusBadge 仍是胶囊（其它页面在用），
  书架行内自绘，取色与它同源；
- 内容框：页头 / 筛选条 / 列表共用 CONTENT_MAX_WIDTH 的同一栏，避免文字横跨整屏；
- 右侧 25%：固定宽 300 的「论文信息」面板（1px 竖线分隔、只读、不新增查询；
  书目字段按重要性排「出处 → DOI → 摘要」，缺项整行不占位）；
- 行分隔：hairline 的 subtle 档（同 Divider(tone="subtle") 的 140 alpha），末行无；
- 选中 accent_soft ＋ 左缘 2px accent 金条；hover surface_hover；金只做签章（§3.2 铁律 3）。

封面异步加载：paint 里**只读** CoverLoader.cover()，绝不碰 IO；未命中时由面板在
refresh 后与滚动停手时按可见行范围批量 request()，就绪后只重绘视口。

公开接口与旧实现一致，主窗口无需改动：
    refresh() / refresh_theme() / find_by_hash(...) / 三个信号
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from src.core.library import (
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_RUNNING,
    Document,
    Library,
)
from src.ui.base.components import (
    Divider,
    EmptyState,
    SearchField,
    refresh_theme_tree,
    theme,
)
from src.ui.base.icon_factory import svg_icon
from src.ui.base.theme import (
    CONTROL_HEIGHT_SM,
    HAIRLINE,
    ICON_SM,
    LINE_HEIGHT_NORMAL,
    LINE_HEIGHT_SNUG,
    RADIUS_SM,
    ROW_HEIGHT_SHELF,
    SPACE_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XL,
    SPACE_XS,
    SPACE_XXL,
    SPACE_XXS,
    TYPE_BODY_LG,
    TYPE_META,
    TYPE_MICRO,
    WEIGHT_MEDIUM,
    WEIGHT_REGULAR,
    alpha,
    create_body_font,
    create_mono_font,
    hairline,
    line_spacing,
    mix,
    rgba,
)
from src.ui.widgets.cover_loader import CoverLoader

logger = logging.getLogger(__name__)

# 行渲染数据一次打包（含 doc_id）：449 行 x 6 次 setData 的 QVariant 往返
# 实测约 3ms，合成一条后 refresh 回到基线水平
_ROLE_ROW = Qt.ItemDataRole.UserRole

# ── 内容框 ────────────────────────────────────────────────────
# 书架是文档型界面：正文按「栏」排，不铺满整个窗口。页头、筛选条、列表行
# 三处共用同一个内容框宽度，书名左缘与页头标题落在同一条 x 轴上（§7.1 第三笔）。
CONTENT_MAX_WIDTH = 1120       # 内容框最大宽（1080~1150 区间，取居中值）


def content_inset(total_width: int) -> int:
    """内容框左右内缩量（px）。

    内容框 = min(窗口宽 - 2xSPACE_XXL, CONTENT_MAX_WIDTH)，居中放置：
    宽屏时两侧留白各占余额一半，窄屏时退化为 SPACE_XXL 的页边，文字永不贴边。
    """
    if total_width <= 0:
        return SPACE_XXL
    if total_width - 2 * SPACE_XXL >= CONTENT_MAX_WIDTH:
        return (total_width - CONTENT_MAX_WIDTH) // 2
    return SPACE_XXL


# ── 行内几何（§6.1 带封面行，全部为令牌或其派生） ────────────
# 行高只有一个来源：theme.ROW_HEIGHT_SHELF（8 + 56 + 8），本文件不再定义第二份
_ROW_PAD_Y = SPACE_SM          # 行内上下内距 8
_ROW_PAD_R = SPACE_MD          # 行右缘留白 12：徽标/页码不贴住右侧 1px 竖线
_COVER_W = 40                  # §6.1 封面缩略 40x56
_COVER_H = 56
# 内容框左缘 → 金条 2px → 留白 8 → 封面：封面不能压住选中态金条，
# 且选中 / 未选中必须同一 x（选中只加金条与底色，整行不位移）。
_BAR_W = SPACE_XXS             # 选中行左缘金条 2px（§3.2 铁律 3）
_BAR_GAP = SPACE_SM            # 金条 → 封面留白 8（≥6，取最近的标准间距档）
_COVER_GAP = SPACE_MD          # 书名左缘 = 封面右缘 + 12
_LINE_GAP = SPACE_XXS          # 书名 / 译文名 / 元信息 三行间距 2
_BADGE_H = 18                  # 状态徽标高（§6.1 唯一值）
_BADGE_DOT = 6                 # 语义圆点，与 StatusBadge 组件一致
_BADGE_PAD_X = 6               # 徽标横向内距：4 夹字、8 显空，定稿 6（同 _BADGE_H 口径）
_BADGE_DOT_GAP = SPACE_XS      # 圆点 → 文字 4
_BADGE_BORDER_ALPHA = 0.28     # 徽标描边 = 同色系 28%，与 *_muted 底成对
_SEARCH_MAX_W = 320            # §6.7 搜索框宽 ≤ 320
_LIST_LIMIT = 500              # 书架一次取够（实测 449 篇）

# ── 右侧论文信息面板（F 型第三笔右 25%）─────────────────────
_INFO_W = 300                  # 固定宽（300~320 取下限，给列表多留一点）
_INFO_PAD_L = SPACE_XL         # 与 1px 竖线之间的留白 24
_INFO_COVER_MAX_W = 120        # 封面大图最大 120x168，等比缩放不拉伸
_INFO_COVER_MAX_H = 168
_INFO_TITLE_LINES = 3          # 英文标题最多 3 行 wordwrap
_INFO_ZH_LINES = 2             # 标题译文最多 2 行
_INFO_AUTHOR_LINES = 2         # 作者最多 2 行
_INFO_CITE_LINES = 2           # 出处行（期刊 · 期刊页码）最多 2 行
_INFO_DOI_LINES = 1            # DOI 单行：放不下就省略号，完整值进 tooltip
_INFO_ABSTRACT_LINES = 4       # 摘要最多 4 行，超出末行省略，再长交给外层滚动

# 行分隔线 = hairline 的 subtle 档：72px 行已有留白撑开，线只做弱提示，
# 与 Divider(tone="subtle") 的 alpha 一致（组件库同一语义只有一种取值）。
_RULE_ALPHA = 140

# 标题译文取 text_secondary → text_primary 的中间色：比书名淡、比元信息实
_ZH_TINT = 0.45

# 封面按「可见行范围」预取：上下各多备 3 行，滚动停手 150ms 后再批量排队
_COVER_BUFFER_ROWS = 3
_COVER_SCROLL_DELAY = 150

# 状态 → (文案, 语义档)；档位与 StatusBadge 的 TONES 对齐
_STATUS_TEXT = {
    "none": ("未译", "neutral"),
    STATUS_RUNNING: ("翻译中", "accent"),
    STATUS_DONE: ("已译", "success"),
    STATUS_FAILED: ("失败", "error"),
}

# 第二笔的状态分类（§7.1 的 [全部][未译][…] 分段），None = 不过滤
_FILTER_OPTIONS: tuple[tuple[str, str | None], ...] = (
    ("全部", None),
    ("未译", "none"),
    ("翻译中", STATUS_RUNNING),
    ("已译", STATUS_DONE),
)


def _badge_colors(tone: str) -> tuple[QColor, QColor, QColor]:
    """徽标三色（底 / 边 / 字）——与 StatusBadge 组件的语义档位一一对应。

    行内徽标与右侧面板徽标共用这一份取色：底用语义 *_muted，描边用同色系 28%，
    只有文字色按档位取更深的强调色，保证 9pt 小字在淡底上也够看。
    """
    tp = theme()
    mapping = {
        "accent": (tp.accent_muted, alpha(tp.accent, _BADGE_BORDER_ALPHA), tp.accent_press),
        "success": (tp.success_muted, alpha(tp.success, _BADGE_BORDER_ALPHA), tp.success),
        "warning": (tp.warning_muted, alpha(tp.warning, _BADGE_BORDER_ALPHA), tp.warning),
        "error": (tp.error_muted, alpha(tp.error, _BADGE_BORDER_ALPHA), tp.error),
        "info": (tp.info_muted, alpha(tp.info, _BADGE_BORDER_ALPHA), tp.info),
    }
    return mapping.get(
        tone,
        (
            tp.surface_hover,
            alpha(tp.text_secondary, _BADGE_BORDER_ALPHA),
            tp.text_secondary,
        ),
    )


def _badge_width(fm: QFontMetrics, text: str) -> int:
    """徽标宽 = 横向内距 ＋ 圆点 ＋ 圆点-文字间距 ＋ 文字 ＋ 横向内距。

    行内徽标（delegate 自绘）与右侧面板徽标共用这一条公式，宽度才不会两处不一致。
    """
    return (
        _BADGE_PAD_X
        + _BADGE_DOT
        + _BADGE_DOT_GAP
        + fm.horizontalAdvance(text)
        + _BADGE_PAD_X
    )


def _draw_soft_badge(
    painter: QPainter, rect: QRect, text: str, tone: str, font
) -> None:
    """小圆角矩形徽标：RADIUS_SM ＋ 6px 语义圆点 ＋ 横向内距 6 / 纵向 0。

    组件库的 StatusBadge 保持胶囊形态（其它页面在用，本轮不动它）；书架行与
    论文信息面板用这里的矩形形态 —— 老大原话「椭圆形看上去很突兀」。
    两者取色同源（_badge_colors），只是圆角不同，同一语义不会出现两种颜色。
    """
    bg, border, fg = _badge_colors(tone)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # 描边落在半像素上，1px 才是实线而不是两行灰边（与封面同一口径）
    stroke = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
    painter.setPen(QPen(border, HAIRLINE))
    painter.setBrush(bg)
    painter.drawRoundedRect(stroke, RADIUS_SM, RADIUS_SM)

    dot_left = rect.left() + _BADGE_PAD_X
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fg)
    painter.drawEllipse(
        QRect(
            dot_left,
            rect.top() + (rect.height() - _BADGE_DOT) // 2,
            _BADGE_DOT,
            _BADGE_DOT,
        )
    )

    text_left = dot_left + _BADGE_DOT + _BADGE_DOT_GAP
    text_w = max(0, rect.right() - text_left - _BADGE_PAD_X + 1)
    painter.setPen(fg)
    painter.setFont(font)
    painter.drawText(
        QRect(text_left, rect.top(), text_w, rect.height()),
        int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
        text,
    )
    painter.restore()


def _rule_color(tp) -> QColor:
    """行分隔线：hairline 再压一档（subtle），保证亮/暗都只是弱提示。"""
    return alpha(hairline(tp), _RULE_ALPHA / 255.0)


def _zh_color(tp) -> QColor:
    """标题译文色：书名（text_primary）与元信息（text_secondary）之间。"""
    return mix(tp.text_secondary, tp.text_primary, _ZH_TINT)


def _cover_source_rect(pixmap: QPixmap, target_w: int, target_h: int) -> QRect:
    """封面等比铺满目标框的源矩形（按 cover 方式裁切，绝不拉伸变形）。"""
    pw, ph = pixmap.width(), pixmap.height()
    if pw <= 0 or ph <= 0 or target_w <= 0 or target_h <= 0:
        return QRect(0, 0, 1, 1)
    target = target_w / target_h
    if pw / ph > target:                     # 源更宽 → 裁左右
        w, h = int(round(ph * target)), ph
    else:                                    # 源更高 → 裁上下
        w, h = pw, int(round(pw / target))
    return QRect(max(0, (pw - w) // 2), max(0, (ph - h) // 2), max(1, w), max(1, h))


@dataclass(slots=True)
class _RowData:
    """一行书架的绘制数据（书名 / 译文名 / 元信息 / 状态 / 页码）。"""

    doc_id: int
    title: str
    title_zh: str
    meta: str
    status: str
    tone: str
    progress: str


@dataclass
class LibraryEntry:
    """列表项对应的文档摘要（供主窗口做复用检测等）。"""

    doc_id: int
    display_name: str
    dual_pdf: Path | None = None
    mono_pdf: Path | None = None
    source_path: str = ""


class _ShelfDelegate(QStyledItemDelegate):
    """书架行：封面 ＋ 书名/译文名/元信息 ＋ 页码 ＋ 状态徽标 ＋ 行底细线。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # 字体只由字阶决定、与主题无关 → 构造一次；绘制时只换颜色
        self._f_title = create_body_font(TYPE_BODY_LG, WEIGHT_MEDIUM)
        self._f_meta = create_body_font(TYPE_META, WEIGHT_REGULAR)
        self._f_page = create_mono_font(TYPE_MICRO)
        self._f_badge = create_body_font(TYPE_MICRO, WEIGHT_MEDIUM)
        self._fm_title = QFontMetrics(self._f_title)
        self._fm_meta = QFontMetrics(self._f_meta)
        self._fm_page = QFontMetrics(self._f_page)
        self._fm_badge = QFontMetrics(self._f_badge)
        # 内容框内缩与封面缓存都由面板注入：delegate 只读，不做 IO、不算全局几何
        self._inset = SPACE_XXL
        self._cover_loader: CoverLoader | None = None

    # ── 面板注入 ────────────────────────────────────────────

    def set_content_inset(self, inset: int) -> None:
        self._inset = max(0, int(inset))

    def set_cover_loader(self, loader: CoverLoader) -> None:
        self._cover_loader = loader

    # ── Qt ──────────────────────────────────────────────────

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt 命名
        # 行高只有一个来源：ROW_HEIGHT_SHELF。不得在组件里另立第二个数。
        return QSize(0, ROW_HEIGHT_SHELF)

    def helpEvent(self, event, view, option, index) -> bool:  # noqa: N802 - Qt 命名
        """行级 Tooltip：整行可悬停，省掉 449 次逐项 setToolTip。"""
        row = index.data(_ROLE_ROW)
        if row is None or event is None or view is None:
            return super().helpEvent(event, view, option, index)
        bits = [row.title]
        if row.title_zh:
            bits.append(row.title_zh)
        if row.meta:
            bits.append(row.meta)
        QToolTip.showText(event.globalPos(), "\n".join(bits), view)
        return True

    # ── 绘制 ────────────────────────────────────────────────

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        tp = theme()
        row = index.data(_ROLE_ROW)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = option.rect
        # 滚动条占位要补回来：行右缘必须与页头 / 筛选条落在同一条内容框竖线上
        gutter = 0
        view = option.widget
        if view is not None and view.viewport() is not None:
            gutter = max(0, view.width() - view.viewport().width())
        left = rect.left() + self._inset
        right = rect.left() + rect.width() + gutter - self._inset
        width = right - left
        # 文字列的右缘再让出 12：徽标 / 页码不贴住右侧 1px 竖线（行底色仍铺满整行）
        text_right = right - _ROW_PAD_R
        if row is None or width <= 0:
            painter.restore()
            return

        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        # 行底：选中 = accent_soft ＋ 左缘金条（§3.2 铁律 3：不做整块金底）；hover = surface_hover
        if selected:
            painter.fillRect(QRect(left, rect.top(), width, rect.height()), tp.accent_soft)
            painter.fillRect(
                QRect(left, rect.top(), _BAR_W, rect.height()), tp.accent
            )
        elif hovered:
            painter.fillRect(
                QRect(left, rect.top(), width, rect.height()), tp.surface_hover
            )

        # 封面：内容框左缘 → 金条 2 → 留白 8 → 封面（选中 / 未选中同一 x，整行不位移）
        cover = QRect(
            left + _BAR_W + _BAR_GAP, rect.top() + _ROW_PAD_Y, _COVER_W, _COVER_H
        )
        self._paint_cover(painter, cover, row.doc_id)

        # 文字列：书名左缘 = 封面右缘 + 12
        text_left = cover.right() + 1 + _COVER_GAP
        text_w = text_right - text_left
        if text_w <= 0:
            painter.restore()
            return

        self._paint_text(painter, row, text_left, text_w, text_right, rect.top(), tp)

        # 行分隔线（末行无）：与文字列同栏、只做弱提示
        if index.row() < index.model().rowCount() - 1:
            painter.fillRect(
                QRect(text_left, rect.bottom(), text_w, HAIRLINE), _rule_color(tp)
            )
        painter.restore()

    def _paint_text(
        self,
        painter: QPainter,
        row: _RowData,
        text_left: int,
        text_w: int,
        right: int,
        row_top: int,
        tp,
    ) -> None:
        """三行文字块**顶端对齐**：所有行的书名落在同一个 y，F 型左缘才可纵向扫描。

        没有译文名 / 没有元信息时不占空行，下面的行自然上移；状态徽标始终与书名同行，
        449 行的徽标因此落在同一条右缘竖线上，不会在空行里「浮动」。
        """
        h_title = self._fm_title.height()
        h_line = self._fm_meta.height()
        has_zh = bool(row.title_zh)
        has_meta = bool(row.meta or row.progress)

        # 书名基线固定 = 封面上缘（三行时 8 + 56 正好填满封面高度，不多不少）
        top = row_top + _ROW_PAD_Y

        # 状态徽标：右缘对齐、与书名同行
        badge_w = min(self._badge_width(row.status), text_w)
        badge_rect = QRect(
            right - badge_w, top + (h_title - _BADGE_H) // 2, badge_w, _BADGE_H
        )

        # 第一行：书名（行内唯一主键，字重 500）；右缘让给徽标
        title_w = max(0, badge_rect.left() - SPACE_SM - text_left)
        if title_w > 0:
            painter.setFont(self._f_title)
            painter.setPen(tp.text_primary)
            painter.drawText(
                QRect(text_left, top, title_w, h_title),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._fm_title.elidedText(
                    row.title, Qt.TextElideMode.ElideRight, title_w
                ),
            )
        self._paint_badge(painter, badge_rect, row.status, row.tone)

        # 第二行：标题译文（只在真有译文时占位，不写「暂无译文」这类文案）
        y = top + h_title + _LINE_GAP
        if has_zh:
            painter.setFont(self._f_meta)
            painter.setPen(_zh_color(tp))
            painter.drawText(
                QRect(text_left, y, text_w, h_line),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._fm_meta.elidedText(
                    row.title_zh, Qt.TextElideMode.ElideRight, text_w
                ),
            )
            y += h_line + _LINE_GAP

        # 第三行：元信息（左）＋ 页码（mono，右对齐）
        if has_meta:
            meta_w = text_w
            if row.progress:
                page_w = self._fm_page.horizontalAdvance(row.progress)
                if text_w - page_w > 0:
                    painter.setFont(self._f_page)
                    painter.setPen(tp.text_secondary)
                    painter.drawText(
                        QRect(text_left + text_w - page_w, y, page_w, h_line),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        row.progress,
                    )
                    meta_w = text_w - page_w - SPACE_SM
            if row.meta and meta_w > 0:
                painter.setFont(self._f_meta)
                painter.setPen(tp.text_secondary)
                painter.drawText(
                    QRect(text_left, y, meta_w, h_line),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    self._fm_meta.elidedText(
                        row.meta, Qt.TextElideMode.ElideRight, meta_w
                    ),
                )

    # ── 封面 ────────────────────────────────────────────────

    def _paint_cover(self, painter: QPainter, rect: QRect, doc_id: int) -> None:
        """封面 40x56 / RADIUS_SM / 1px outline；没封面画纸片占位（不造假图、不用图标顶替）。"""
        tp = theme()
        shape = QRectF(rect)
        path = QPainterPath()
        path.addRoundedRect(shape, RADIUS_SM, RADIUS_SM)

        pixmap = (
            self._cover_loader.cover(doc_id)
            if self._cover_loader is not None
            else None
        )
        if pixmap is None or pixmap.isNull():
            painter.fillPath(path, tp.surface_sunken)
        else:
            painter.save()
            painter.setClipPath(path)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(
                rect, pixmap, _cover_source_rect(pixmap, rect.width(), rect.height())
            )
            painter.restore()

        # 描边落在半像素上，1px 线才是实线而不是两行灰边
        stroke = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(tp.outline, HAIRLINE))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(stroke, RADIUS_SM, RADIUS_SM)

    # ── 徽标 ────────────────────────────────────────────────

    def _badge_width(self, text: str) -> int:
        """徽标宽（与右侧面板徽标同一条公式，见 _badge_width）。"""
        return _badge_width(self._fm_badge, text)

    def _paint_badge(self, painter: QPainter, rect: QRect, text: str, tone: str) -> None:
        """行内徽标：小圆角矩形（不是胶囊），与面板徽标共用同一套绘制。"""
        _draw_soft_badge(painter, rect, text, tone, self._f_badge)


# ═══════════════════════════════════════════════════════════════
# 右侧论文信息面板（F 型第三笔右 25%）
# ═══════════════════════════════════════════════════════════════


class _TextBlock(QWidget):
    """只读多行文字：按宽换行、行数上限内**末行省略**，绝不半行截断。

    为什么不直接用 QLabel：QLabel 的 wordwrap 只能靠 maximumHeight 硬裁，超长标题
    会在第 3 行中间被切一刀，看起来像渲染事故；这里末行显式补省略号，「最多 N 行」
    才是排版语义。颜色按 palette 字段名在绘制时取，主题切换只需重绘。

    tooltip_full=True 的块（长 DOI 这类没有空格可断的标识）需要悬停事件，只为在整行
    放不下时把完整值交给 tooltip；其余块保持鼠标穿透，滚轮与点击照常交给外层滚动区。
    """

    def __init__(
        self,
        size: int,
        weight: int,
        color_role: str,
        max_lines: int = 1,
        ratio: float = LINE_HEIGHT_SNUG,
        parent: QWidget | None = None,
        *,
        tooltip_full: bool = False,
    ) -> None:
        super().__init__(parent)
        self._font = create_body_font(size, weight)
        self._fm = QFontMetrics(self._font)
        self._line_h = max(1, line_spacing(self._font, ratio))
        self._color_role = color_role
        self._max_lines = max(1, int(max_lines))
        self._tooltip_full = bool(tooltip_full)
        self._text = ""
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        if not self._tooltip_full:
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    # ── 数据 ────────────────────────────────────────────────

    def set_text(self, text: str) -> None:
        self._text = (text or "").strip()
        self.setVisible(bool(self._text))
        self._sync_height()
        self._sync_tooltip()
        self.update()

    def text(self) -> str:
        return self._text

    # ── 排版 ────────────────────────────────────────────────

    def _build(self, width: int) -> QTextLayout:
        """把文字排成行（行数上限内）：绘制与测高共用同一次排版结果。"""
        layout = QTextLayout(self._text, self._font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        y = 0.0
        created = 0
        while created < self._max_lines:
            line = layout.createLine()
            if not line.isValid():
                break
            line.setLineWidth(float(max(1, width)))
            line.setPosition(QPointF(0.0, y))
            y += float(self._line_h)
            created += 1
        layout.endLayout()
        return layout

    def _sync_height(self) -> None:
        if not self._text or self.width() <= 0:
            return
        lines = max(1, self._build(self.width()).lineCount())
        height = lines * self._line_h
        if self.height() != height:
            self.setFixedHeight(height)

    def _sync_tooltip(self) -> None:
        """整行放不下才挂完整值提示：放得下不弹多余浮层，悬停也不干扰阅读。"""
        if not self._tooltip_full:
            return
        overflow = bool(self._text) and self._fm.horizontalAdvance(self._text) > max(
            1, self.width()
        )
        self.setToolTip(self._text if overflow else "")

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_height()
        self._sync_tooltip()

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._text:
            return
        width = self.width()
        layout = self._build(width)
        count = layout.lineCount()
        if count <= 0:
            return
        tp = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setFont(self._font)
        painter.setPen(getattr(tp, self._color_role, tp.text_primary))
        total = len(self._text)
        for index in range(count):
            line = layout.lineAt(index)
            start = line.textStart()
            end = start + line.textLength()
            label = self._text[start:end]
            if index == count - 1 and end < total:
                # 末行还有被截断的内容 → 用剩余的全文做省略，避免半个词突然消失
                label = self._fm.elidedText(
                    self._text[start:], Qt.TextElideMode.ElideRight, max(1, width)
                )
            painter.drawText(
                QRectF(0.0, line.position().y(), float(width), float(self._line_h)),
                int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                label,
            )
        painter.end()

    # ── 主题 ────────────────────────────────────────────────

    def refresh_theme(self) -> None:
        self.update()


class _CoverView(QWidget):
    """封面大图：等比缩放到最大 120x168、RADIUS_SM 圆角 ＋ 1px outline。

    paint 只读缓存（与列表行共用同一个 CoverLoader），IO 与线程都在面板外；
    未就绪时画纸片占位（surface_sunken ＋ outline），不造假图、不用图标顶替。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._pixmap: QPixmap | None = None
        self.setFixedSize(_INFO_COVER_MAX_W, _INFO_COVER_MAX_H)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_pixmap(self, pixmap: QPixmap | None) -> None:
        self._pixmap = pixmap
        width, height = self._target_size(pixmap)
        if (self.width(), self.height()) != (width, height):
            self.setFixedSize(width, height)
        self.update()

    def has_pixmap(self) -> bool:
        return self._pixmap is not None and not self._pixmap.isNull()

    @staticmethod
    def _target_size(pixmap: QPixmap | None) -> tuple[int, int]:
        """等比缩小到 120x168 以内（只缩不放，避免小封面被拉糊）。"""
        if pixmap is None or pixmap.isNull():
            return (_INFO_COVER_MAX_W, _INFO_COVER_MAX_H)
        pw, ph = pixmap.width(), pixmap.height()
        if pw <= 0 or ph <= 0:
            return (_INFO_COVER_MAX_W, _INFO_COVER_MAX_H)
        scale = min(_INFO_COVER_MAX_W / pw, _INFO_COVER_MAX_H / ph)
        return (
            max(1, int(round(pw * scale))),
            max(1, int(round(ph * scale))),
        )

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        tp = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(self.rect()), RADIUS_SM, RADIUS_SM)

        if self.has_pixmap():
            painter.save()
            painter.setClipPath(clip)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawPixmap(
                self.rect(),
                self._pixmap,
                _cover_source_rect(self._pixmap, self.width(), self.height()),
            )
            painter.restore()
        else:
            painter.fillPath(clip, tp.surface_sunken)

        painter.setPen(QPen(tp.outline, HAIRLINE))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), RADIUS_SM, RADIUS_SM
        )
        painter.end()

    def refresh_theme(self) -> None:
        self.update()


class _InfoBadge(QWidget):
    """面板用的小圆角状态徽标（与行内徽标同一套绘制，不是组件库的胶囊）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._font = create_body_font(TYPE_MICRO, WEIGHT_MEDIUM)
        self._fm = QFontMetrics(self._font)
        self._text = ""
        self._tone = "neutral"
        self.setFixedHeight(_BADGE_H)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def set_badge(self, text: str, tone: str) -> None:
        self._text = text or ""
        self._tone = tone or "neutral"
        self.setFixedWidth(max(1, _badge_width(self._fm, self._text)))
        self.setVisible(bool(self._text))
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._text:
            return
        painter = QPainter(self)
        _draw_soft_badge(painter, self.rect(), self._text, self._tone, self._font)
        painter.end()

    def refresh_theme(self) -> None:
        self.update()


class _DocumentInfoPanel(QWidget):
    """「论文信息」：选中单篇时显示已登记的元数据（全部只读）。

    数据来源只有列表行已有的 Document —— 不新增 SQL、不碰网络；封面走面板持有的
    同一个 CoverLoader 缓存。内容超高时整体在 QScrollArea 里滚动，内部不再嵌滚动条。
    空态只写一行事实（未选择 / 已选 N 篇），不写任何操作说明。

    版面顺序按重要性自上而下：封面大图 → 英文标题 → 标题译文 → 作者 → 出处（期刊 ·
    期刊页码）→ DOI → 年份·页数·读至 → 徽标 → 摘要（≤4 行）。v3 书目字段
    （publication / doi / abstract_note / pages_range）缺项就整行不占位；PDF 页数取
    page_count、期刊页码取 pages_range，两个来源不混用。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(_INFO_W)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._loader: CoverLoader | None = None
        self._doc_id = 0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(_INFO_PAD_L, 0, 0, 0)
        outer.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("dsInfoScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        outer.addWidget(self._scroll)

        content = QWidget()
        content.setObjectName("dsInfoBody")
        body = QVBoxLayout(content)
        body.setContentsMargins(0, SPACE_SM, 0, SPACE_LG)
        body.setSpacing(SPACE_SM)

        self._empty = QLabel("未选择文档", content)
        self._empty.setObjectName("dsInfoEmpty")
        self._empty.setFont(create_body_font(TYPE_META, WEIGHT_REGULAR))
        body.addWidget(self._empty)

        self._cover = _CoverView(content)
        body.addWidget(self._cover, 0, Qt.AlignmentFlag.AlignLeft)
        self._title = _TextBlock(
            TYPE_BODY_LG,
            WEIGHT_MEDIUM,
            "text_primary",
            _INFO_TITLE_LINES,
            LINE_HEIGHT_NORMAL,
            content,
        )
        self._zh = _TextBlock(
            TYPE_META,
            WEIGHT_REGULAR,
            "text_secondary",
            _INFO_ZH_LINES,
            LINE_HEIGHT_SNUG,
            content,
        )
        self._authors = _TextBlock(
            TYPE_META,
            WEIGHT_REGULAR,
            "text_secondary",
            _INFO_AUTHOR_LINES,
            LINE_HEIGHT_SNUG,
            content,
        )
        self._meta = _TextBlock(
            TYPE_META,
            WEIGHT_REGULAR,
            "text_secondary",
            1,
            LINE_HEIGHT_SNUG,
            content,
        )
        # 出处（期刊 · 期刊页码）与 DOI 是 v3 书目字段：排在作者之后、年份·页数之前
        self._cite = _TextBlock(
            TYPE_META,
            WEIGHT_REGULAR,
            "text_secondary",
            _INFO_CITE_LINES,
            LINE_HEIGHT_SNUG,
            content,
        )
        # DOI 没有空格可断 → 单行省略号截断，完整值只走 tooltip（不做成链接）
        self._doi = _TextBlock(
            TYPE_META,
            WEIGHT_REGULAR,
            "text_secondary",
            _INFO_DOI_LINES,
            LINE_HEIGHT_SNUG,
            content,
            tooltip_full=True,
        )
        for widget in (
            self._title,
            self._zh,
            self._authors,
            self._cite,
            self._doi,
            self._meta,
        ):
            body.addWidget(widget)

        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(0)
        self._badge = _InfoBadge(content)
        badge_row.addWidget(self._badge, 0, Qt.AlignmentFlag.AlignLeft)
        badge_row.addStretch(1)
        body.addLayout(badge_row)

        # 摘要固定收在最末：4 行封顶，再长也不撑爆面板（超高整体交给外层滚动）
        self._abstract = _TextBlock(
            TYPE_META,
            WEIGHT_REGULAR,
            "text_secondary",
            _INFO_ABSTRACT_LINES,
            LINE_HEIGHT_SNUG,
            content,
        )
        body.addWidget(self._abstract)
        body.addStretch(1)

        self._scroll.setWidget(content)
        self._detail = (
            self._cover,
            self._title,
            self._zh,
            self._authors,
            self._cite,
            self._doi,
            self._meta,
            self._badge,
            self._abstract,
        )
        self.show_placeholder(0)

    # ── 注入 ────────────────────────────────────────────────

    def set_cover_loader(self, loader: CoverLoader) -> None:
        self._loader = loader

    def doc_id(self) -> int:
        return self._doc_id

    # ── 内容 ────────────────────────────────────────────────

    def show_document(self, doc: Document, status_text: str, tone: str) -> None:
        """渲染一篇文档；缺字段的块直接隐藏（不补「未知」这类占位文字）。"""
        self._doc_id = int(doc.id)
        self._empty.setVisible(False)
        for widget in self._detail:
            widget.setVisible(True)
        self._title.set_text(doc.title or doc.source_name or "（未命名）")
        self._zh.set_text(doc.title_zh)
        self._authors.set_text(doc.authors)
        self._cite.set_text(self._cite_line(doc))
        self._doi.set_text(doc.doi)
        self._meta.set_text(self._meta_line(doc))
        self._badge.set_badge(status_text, tone)
        self._abstract.set_text(doc.abstract_note)
        self.refresh_cover()
        self._scroll.verticalScrollBar().setValue(0)

    def show_placeholder(self, selected: int = 0) -> None:
        """空态：一行克制的灰字，不写操作说明。"""
        self._doc_id = 0
        for widget in self._detail:
            widget.setVisible(False)
        self._empty.setText("未选择文档" if selected <= 0 else f"已选择 {selected} 篇")
        self._empty.setVisible(True)
        self._scroll.verticalScrollBar().setValue(0)

    def refresh_cover(self, doc_id: int | None = None) -> None:
        """封面就绪后只换图（doc_id 不匹配就忽略，避免串图）。"""
        if doc_id is not None and doc_id != self._doc_id:
            return
        pixmap = (
            self._loader.cover(self._doc_id)
            if self._loader is not None and self._doc_id
            else None
        )
        self._cover.set_pixmap(pixmap)

    @staticmethod
    def _cite_line(doc: Document) -> str:
        """出处 = 期刊/会议/出版社 · 期刊页码，任一为空就少一段，都空则整行不占位。

        期刊页码是 pages_range（如 "1-18"），**不是** PDF 页数；PDF 页数仍由
        _meta_line 从 doc.page_count 给出，两者不同源也不合并。
        """
        bits = [bit for bit in (doc.publication.strip(), doc.pages_range.strip()) if bit]
        return " · ".join(bits)

    @staticmethod
    def _meta_line(doc: Document) -> str:
        """年份 · 页数 · 阅读进度：缺项就少一项，不补占位符号（与列表行同一口径）。"""
        bits: list[str] = []
        if doc.year:
            bits.append(str(doc.year))
        if doc.page_count:
            bits.append(f"{doc.page_count} 页")
        if doc.last_page and doc.page_count:
            bits.append(f"读至 {doc.last_page + 1}/{doc.page_count}")
        return " · ".join(bits)

    # ── 主题 ────────────────────────────────────────────────

    def refresh_theme(self) -> None:
        self._empty.setFont(create_body_font(TYPE_META, WEIGHT_REGULAR))
        self.update()


def _panel_qss(tp) -> str:
    """面板子树的 QSS：只由令牌拼装，不新增全局选择器、不写裸色值。"""
    return f"""
QPushButton#dsFilterChip {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {RADIUS_SM}px;
    color: {tp.text_secondary.name()};
    padding: 0 {SPACE_MD}px;
    /* QSS 的 min-height 是内容盒高度：加上 1px 上下边框刚好是令牌高度 */
    min-height: {CONTROL_HEIGHT_SM - 2 * HAIRLINE}px;
    font-size: {TYPE_META}pt;
    font-weight: {WEIGHT_MEDIUM};
}}
QPushButton#dsFilterChip:hover {{
    background: {tp.surface_hover.name()};
    color: {tp.text_primary.name()};
}}
QPushButton#dsFilterChip:checked {{
    background: {tp.accent_muted.name()};
    border-color: {rgba(tp.accent, 0.22)};
    color: {tp.accent_press.name()};
}}
QLabel#dsShelfStats {{
    background: transparent;
    color: {tp.text_secondary.name()};
    font-size: {TYPE_META}pt;
}}
QLabel#dsInfoEmpty {{
    background: transparent;
    color: {tp.text_disabled.name()};
    font-size: {TYPE_META}pt;
}}
QListWidget#dsShelfList {{
    background: transparent;
    border: none;
    outline: none;
}}
"""


class _StatusFilter(QWidget):
    """状态分类：原生 QPushButton 分段（exclusive），第二笔的左 75% 区。"""

    changed = Signal(object)   # 选中的状态键（None = 全部）

    def __init__(self, options, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._value: str | None = options[0][1]
        self._buttons: list[QPushButton] = []

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE_XXS)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        for index, (label, _key) in enumerate(options):
            btn = QPushButton(label, self)
            btn.setObjectName("dsFilterChip")
            btn.setCheckable(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._group.addButton(btn, index)
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
            self._buttons.append(btn)
        self._buttons[0].setChecked(True)
        self._group.idClicked.connect(self._on_clicked)

    def value(self) -> str | None:
        return self._value

    def set_value(self, value: str | None, *, notify: bool = False) -> None:
        """外部改选（同步分段按钮的选中态）；notify=True 时再触发一次刷新。"""
        if value == self._value:
            return
        self._value = value
        for (_label, key), btn in zip(_FILTER_OPTIONS, self._buttons):
            btn.setChecked(key == value)
        if notify:
            self.changed.emit(value)

    def _on_clicked(self, index: int) -> None:
        key = _FILTER_OPTIONS[index][1]
        if key == self._value:
            return
        self._value = key
        self.changed.emit(key)


class LibraryPanel(QWidget):
    """书架：读 documents 表，双击打开，右键移入回收站。"""

    result_selected = Signal(int)        # doc_id
    selection_changed = Signal(int)      # 当前选中篇数（批量操作按钮的可用态）
    rough_selected = Signal(int)         # doc_id
    about_to_delete = Signal(int)        # doc_id（删除前先释放 viewer 句柄）

    def __init__(self, library: Library, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lib = library
        self._query = ""
        self._total = 0
        self._shown = 0
        self._theme_refreshing = False
        self._inset = content_inset(0)
        self._bar_layout: QHBoxLayout | None = None
        self._content_layout: QHBoxLayout | None = None
        # 列表下标 → (doc_id, uid, source_path)：封面按可见行批量请求时用，避免 QVariant 往返
        self._doc_refs: list[tuple[int, str, str]] = []
        # doc_id → (Document, 状态文案, 语义档)：右侧信息面板只读这份行数据，
        # 不额外查库（refresh 建字典，449 条约 0.1ms）
        self._rows_by_doc: dict[int, tuple[Document, str, str]] = {}
        self._info: _DocumentInfoPanel | None = None

        # 封面异步加载器由面板自己持有：paint 只读缓存，线程池与 IO 都在这里
        self._covers = CoverLoader(library, self)
        self._covers.cover_ready.connect(self._on_cover_ready)

        # 搜索防抖：449 行没必要每敲一个字都重建
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)

        # 滚动停手后再批量请求封面，滚动过程中不排队
        self._cover_timer = QTimer(self)
        self._cover_timer.setSingleShot(True)
        self._cover_timer.timeout.connect(self._request_visible_covers)

        self._build_ui()
        self.refresh()

    # ── UI ─────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACE_MD, 0, SPACE_SM)
        root.setSpacing(SPACE_SM)

        # ── 第二笔：左 75% 搜索＋状态分类，右 25% 只读统计（§7.1）──
        bar = QHBoxLayout()
        bar.setContentsMargins(self._inset, 0, self._inset, 0)
        bar.setSpacing(SPACE_SM)
        self._bar_layout = bar

        self._search = SearchField("搜索标题或作者")
        self._search.setMaximumWidth(_SEARCH_MAX_W)
        self._search.text_changed.connect(self._on_search_changed)
        bar.addWidget(self._search, 1)

        self._filter = _StatusFilter(_FILTER_OPTIONS, self)
        self._filter.changed.connect(self._on_filter_changed)
        bar.addWidget(self._filter, 0, Qt.AlignmentFlag.AlignVCenter)

        bar.addStretch(1)

        self._stats = QLabel("", self)
        self._stats.setObjectName("dsShelfStats")
        self._stats.setFont(create_body_font(TYPE_META, WEIGHT_REGULAR))
        self._stats.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        bar.addWidget(self._stats, 0)
        root.addLayout(bar)

        # ── 第三笔：列表（左缘纵向滑读，行由 delegate 自绘）──
        self._delegate = _ShelfDelegate(self)
        self._delegate.set_cover_loader(self._covers)
        # 列表已放在内容框内部，delegate 不再自己内缩（否则二次偏移）
        self._delegate.set_content_inset(0)

        self._list = QListWidget(self)
        self._list.setObjectName("dsShelfList")
        self._list.setItemDelegate(self._delegate)
        # 支持 Ctrl/Shift 多选：批量翻译要用
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setUniformItemSizes(True)     # 行高固定 → 列表可做快速定位
        self._list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._list.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._list.itemDoubleClicked.connect(self._on_item_activated)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        self._list.itemSelectionChanged.connect(self._on_selection_changed)
        self._list.verticalScrollBar().valueChanged.connect(self._on_scrolled)

        self._empty = EmptyState("shelf", "书架还是空的")
        self._empty.setVisible(False)

        # ── 第三笔：左 = 列表（纵向滑读）／右 = 论文信息（F 型右 25%）──
        list_host = QVBoxLayout()
        list_host.setContentsMargins(0, 0, 0, 0)
        list_host.setSpacing(0)
        list_host.addWidget(self._list, 1)
        list_host.addWidget(self._empty, 1)

        content = QHBoxLayout()
        content.setContentsMargins(self._inset, 0, self._inset, 0)
        content.setSpacing(0)
        self._content_layout = content
        content.addLayout(list_host, 1)
        # 分区只用 1px 竖线，不用色块（§5.3 描边是唯一的层次手段）
        content.addWidget(Divider("vertical"), 0)

        self._info = _DocumentInfoPanel(self)
        self._info.set_cover_loader(self._covers)
        content.addWidget(self._info, 0)
        root.addLayout(content, 1)

        self._apply_style()

    def _apply_style(self) -> None:
        self.setStyleSheet(_panel_qss(theme()))

    # ── 内容框（页头 / 筛选条 / 列表共用同一栏）─────────────

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_content_frame()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """首次可见才有视口高度：此时才按可见行排队封面。

        __init__ 里的 refresh() 发生在窗口显示之前（视口高度为 0），如果只在那里
        排队，首屏封面永远不会加载 —— 这里补上「显示后」这一次。
        """
        super().showEvent(event)
        QTimer.singleShot(0, self._request_visible_covers)

    def _sync_content_frame(self) -> None:
        if self._bar_layout is None:      # 构造尚未完成
            return
        inset = content_inset(self.width())
        if inset != self._inset:
            self._inset = inset
            self._bar_layout.setContentsMargins(inset, 0, inset, 0)
            if self._content_layout is not None:
                self._content_layout.setContentsMargins(inset, 0, inset, 0)
            self._delegate.set_content_inset(0)
            self._list.viewport().update()
        # 尺寸变化会改变可见行范围：每次都重新排队一次封面（已缓存的直接跳过）
        QTimer.singleShot(0, self._request_visible_covers)

    # ── 数据 ───────────────────────────────────────────────

    def refresh(self) -> None:
        """重新查询文档库并重建列表（一次 SQL ＋ 一次产物扫描，不 stat 目录）。"""
        docs = self._lib.documents.list(
            query=self._query, sort="recent", limit=_LIST_LIMIT
        )
        done_ids = self._lib.translations.doc_ids_with_output()
        try:
            self._total = self._lib.documents.count()
        except Exception:  # noqa: BLE001 - 计数失败不应影响列表
            logger.debug("文档计数失败", exc_info=True)
            self._total = len(docs)

        filter_key = self._filter.value()
        visible: list[tuple[Document, str]] = []
        for doc in docs:
            status_key = STATUS_DONE if doc.id in done_ids else doc.status
            if status_key not in _STATUS_TEXT:
                status_key = "none"
            if filter_key is not None and status_key != filter_key:
                continue
            visible.append((doc, status_key))
        self._shown = len(visible)

        self._list.setUpdatesEnabled(False)
        self._list.clear()
        refs: list[tuple[int, str, str]] = []
        rows_by_doc: dict[int, tuple[Document, str, str]] = {}
        for doc, status_key in visible:
            status_text, tone = _STATUS_TEXT[status_key]
            rows_by_doc[doc.id] = (doc, status_text, tone)
            item = QListWidgetItem()
            item.setData(
                _ROLE_ROW,
                _RowData(
                    doc_id=doc.id,
                    title=doc.title or doc.source_name or "（未命名）",
                    title_zh=doc.title_zh,
                    meta=self._meta_text(doc),
                    status=status_text,
                    tone=tone,
                    progress=self._progress_text(doc),
                ),
            )
            self._list.addItem(item)
            refs.append((doc.id, doc.uid, doc.source_path))
        self._doc_refs = refs
        self._rows_by_doc = rows_by_doc
        self._list.setUpdatesEnabled(True)

        has_rows = self._list.count() > 0
        self._list.setVisible(has_rows)
        self._empty.setVisible(not has_rows)
        # 空态只写事实：书架真空 vs 筛选无结果
        self._empty.set_icon_name("shelf" if self._total == 0 else "search")
        self._empty.set_title("书架还是空的" if self._total == 0 else "没有匹配的文档")
        self._update_stats()
        # 重建列表会清空选中：右侧面板同步回空态（不重建表格，只换一块）
        self._sync_info_panel()

        # 可见行封面排队（等列表完成布局后再取可见范围）
        if has_rows:
            QTimer.singleShot(0, self._request_visible_covers)

    @staticmethod
    def _meta_text(doc: Document) -> str:
        """第三行：作者 · 年份 · 页数（§6.1）。缺字段就少一项，不补占位文字。"""
        bits: list[str] = []
        if doc.authors:
            bits.append(doc.authors)
        if doc.year:
            bits.append(str(doc.year))
        if doc.page_count:
            bits.append(f"{doc.page_count} 页")
        if doc.source_missing:
            bits.append("源文件丢失")
        return " · ".join(bits)

    @staticmethod
    def _progress_text(doc: Document) -> str:
        """徽标左侧的页码（mono）。没有阅读进度就不显示，不造假数据。"""
        if doc.last_page and doc.page_count:
            return f"{doc.last_page + 1}/{doc.page_count}"
        return ""

    def _update_stats(self, selected: int = 0) -> None:
        """右 25% 的只读统计：选中数 / 筛选后篇数 / 总篇数。"""
        if selected:
            self._stats.setText(f"已选 {selected} 篇")
        elif self._shown != self._total:
            self._stats.setText(f"{self._shown} / {self._total} 篇")
        else:
            self._stats.setText(f"{self._total} 篇")

    def refresh_theme(self) -> None:
        # refresh_theme_tree 会回调本控件的 refresh_theme，加标志避免重入
        if self._theme_refreshing:
            return
        self._theme_refreshing = True
        try:
            self._apply_style()
            refresh_theme_tree(self)
            self._list.viewport().update()
        finally:
            self._theme_refreshing = False

    # ── 封面 ───────────────────────────────────────────────

    def _on_scrolled(self, _value: int) -> None:
        """滚动中不排队，停手 _COVER_SCROLL_DELAY 后再按新的可见范围请求。"""
        self._cover_timer.start(_COVER_SCROLL_DELAY)

    def _request_visible_covers(self) -> None:
        """只给「可见行 ± 缓冲」排队渲染——449 篇不一次性铺开线程池。"""
        if not self._doc_refs:
            return
        view = self._list.viewport().rect()
        if view.height() <= 0:
            return
        first = self._list.indexAt(QPoint(view.left(), view.top()))
        last = self._list.indexAt(QPoint(view.left(), view.bottom() - 1))
        start = (first.row() if first.isValid() else 0) - _COVER_BUFFER_ROWS
        end = (last.row() if last.isValid() else len(self._doc_refs) - 1) + _COVER_BUFFER_ROWS
        start = max(0, start)
        end = min(len(self._doc_refs) - 1, end)
        for index in range(start, end + 1):
            doc_id, uid, source_path = self._doc_refs[index]
            self._covers.request(doc_id, uid, source_path)

    def _on_cover_ready(self, doc_id: int) -> None:
        """封面就绪只重绘视口 + 命中右侧面板大图：下一帧自然命中缓存。"""
        self._list.viewport().update()
        if self._info is not None:
            self._info.refresh_cover(doc_id)

    def selected_doc_ids(self) -> list[int]:
        """当前选中的文档 id（可多选）。"""
        ids: list[int] = []
        for item in self._list.selectedItems():
            doc_id = self._doc_id_at(item)
            if doc_id:
                ids.append(doc_id)
        return ids

    def find_by_hash(self, content_hash: str, bytes_hash: str = "") -> LibraryEntry | None:
        """复用检测：按指纹找已登记文档，且必须真有译文产物。"""
        doc = self._lib.documents.find_by_hash(content_hash or "", bytes_hash or "")
        if doc is None:
            return None
        artifacts = self._lib.translations.scan_artifacts(doc.id)
        if "dual" not in artifacts and "mono" not in artifacts:
            return None
        return LibraryEntry(
            doc_id=doc.id,
            display_name=doc.title or doc.source_name,
            dual_pdf=artifacts.get("dual"),
            mono_pdf=artifacts.get("mono"),
            source_path=doc.source_path,
        )

    # ── 交互 ───────────────────────────────────────────────

    def _on_search_changed(self, text: str) -> None:
        self._query = text.strip()
        self._search_timer.start(180)

    def _on_filter_changed(self, _value: object) -> None:
        self.refresh()

    def _on_selection_changed(self) -> None:
        count = len(self.selected_doc_ids())
        self._update_stats(selected=count)
        self._sync_info_panel()
        self.selection_changed.emit(count)

    def _sync_info_panel(self) -> None:
        """右侧面板：单选 → 显示该篇元数据；多选 / 未选 → 克制空态。

        只读 self._rows_by_doc（refresh 时建好），不查库、不重建列表；封面复用
        同一个 CoverLoader 缓存，只在选中时排一次队，paint 里绝不做 IO。
        """
        if self._info is None:
            return
        ids = self.selected_doc_ids()
        if len(ids) == 1:
            entry = self._rows_by_doc.get(ids[0])
            if entry is not None:
                doc, status_text, tone = entry
                self._info.show_document(doc, status_text, tone)
                self._covers.request(doc.id, doc.uid, doc.source_path)
                return
        self._info.show_placeholder(len(ids))

    def _doc_id_at(self, item: QListWidgetItem | None) -> int:
        if item is None:
            return 0
        row = item.data(_ROLE_ROW)
        return int(row.doc_id) if row is not None else 0

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        doc_id = self._doc_id_at(item)
        if doc_id:
            self.result_selected.emit(doc_id)

    def _on_context_menu(self, pos) -> None:
        item = self._list.itemAt(pos)
        doc_id = self._doc_id_at(item)
        if not doc_id:
            return
        doc = self._lib.documents.get(doc_id)
        if doc is None:
            return

        tp = theme()
        menu = QMenu(self)
        # 图标只从图标库取（svg），不用字符符号
        act_open = menu.addAction(svg_icon("reader", tp.text_secondary, ICON_SM), "打开")
        act_reveal = menu.addAction(
            svg_icon("folder-open", tp.text_secondary, ICON_SM), "在文件夹中显示"
        )
        act_reveal.setEnabled(bool(doc.source_path))
        menu.addSeparator()
        act_delete = menu.addAction(
            svg_icon("trash", tp.text_secondary, ICON_SM), "移入回收站"
        )

        chosen = menu.exec(self._list.mapToGlobal(pos))
        if chosen is act_open:
            self.result_selected.emit(doc_id)
        elif chosen is act_reveal:
            self._reveal(doc.source_path)
        elif chosen is act_delete:
            self.about_to_delete.emit(doc_id)

    @staticmethod
    def _reveal(path: str) -> None:
        try:
            import subprocess

            subprocess.Popen(["explorer", "/select,", str(Path(path))])
        except Exception:  # noqa: BLE001 - 打开资源管理器失败不影响主流程
            logger.debug("打开资源管理器失败", exc_info=True)
