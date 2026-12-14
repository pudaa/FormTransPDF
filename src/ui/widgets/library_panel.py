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
- 「已译」口径：我们自己的 BabelDoc 结果（translations 有输出）**或**该条目本来就
  挂着译文变体（variant_count > 0）都算已译；多个变体时徽标补「· N」（1 个是常态，
  不补数字）；变体不并列成行，只进右侧面板的变体区 —— 一条论文一行；
- 三栏：分类侧栏（集合树 + 标签，自绘画布）｜列表｜论文信息面板，只用 1px 竖线分隔；
  外壳框按窗口宽分档（shelf_frame），页头内缩让出侧栏宽，书名与页头标题仍同一竖轴；
- 右侧 25%：固定宽 300 的「论文信息」面板（1px 竖线分隔、只读、不新增查询；
  书目字段按重要性排「出处 → DOI → 摘要」，缺项整行不占位）；条目有变体时，
  状态徽标下方多一块变体区（每条一行、整行可点），没有变体就整块不占位；
- 侧栏与列表之间是**可拖拽**的分隔条（视觉仍是 1px 竖线，命中区 6px、左右箭头、
  双击复位）：宽度 180~420 记在 ConfigStore 动态键里；列表可视宽 _LIST_MIN_W 仍是
  硬下限，挤不下时先压信息面板、再从侧栏里抠；
- 行分隔：hairline 的 subtle 档（同 Divider(tone="subtle") 的 140 alpha），末行无；
- 选中 accent_soft ＋ 左缘 2px accent 金条；hover surface_hover；金只做签章（§3.2 铁律 3）。

封面异步加载：paint 里**只读** CoverLoader.cover()，绝不碰 IO；未命中时由面板在
refresh 后与滚动停手时按可见行范围批量 request()，就绪后只重绘视口。

公开接口与旧实现兼容，主窗口只需接新信号：
    refresh() / refresh_theme() / find_by_hash(...) / sidebar_width() / 七个信号
"""

from __future__ import annotations

import bisect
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
from src.ui.base.icon_factory import svg_icon, svg_pixmap
from src.ui.base.theme import (
    CONTROL_HEIGHT_SM,
    HAIRLINE,
    ICON_SM,
    ICON_XS,
    LINE_HEIGHT_NORMAL,
    LINE_HEIGHT_SNUG,
    RADIUS_SM,
    ROW_HEIGHT_SHELF,
    ROW_HEIGHT_SM,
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

# ── 书架外壳框（侧栏 | 列表 | 论文信息 三栏）─────────────────
# 书架从「单栏书单」变成 Zotero 式三栏之后，内容框不再是 1120 的阅读栏：
# 232 侧栏 ＋ 弹性列表 ＋ 300 信息面板 各司其职，硬压到 1120 只会把列表挤到
# 590（比改造前更窄，正是老大抱怨「找不到那篇论文」的反面）。所以外壳框按宽度
# 分档，优先保列表可用宽（_LIST_MIN_W），其次才压信息面板。
_SHELF_INSET_WIDE = SPACE_LG     # ≥1200：页边 16（1440 下列表可视 865）
_SHELF_INSET_NARROW = SPACE_SM   # <1000：页边 8（900 最小窗口下列表可视 423）
_SHELF_WIDE_MIN_W = 1200         # 宽屏分界（232 侧栏 + 300 信息面板）
_SHELF_MID_MIN_W = 1000          # 中屏分界（200 侧栏 + 300 信息面板）
_SIDEBAR_W = 232                 # 侧栏宽（含内部滚动条，不含右侧 1px 竖线）
_SIDEBAR_W_MIN = 200             # 中/窄屏把侧栏收窄
_SIDEBAR_DRAG_MIN = 180          # 侧栏可拖到的最窄（长标题至少要能多露几个字）
_SIDEBAR_DRAG_MAX = 420          # 侧栏可拖到的最宽（再宽就开始吃列表了）
_SIDEBAR_PREF_KEY = "shelf_sidebar_width"  # ConfigStore 动态键（不进 core.config.DEFAULTS）
_GRIP_W = 6                      # 侧栏可变宽分隔条：命中区 6px、视觉仍是居中的 1px 竖线
_INFO_W_MIN = 250                # 窄屏信息面板收窄（仍放得下 120 封面 + 内距 24）
_LIST_MIN_W = 420                # 列表「可视宽」硬下限（不含滚动条）
_LIST_SCROLLBAR_W = 10           # 全局 QSS 的滚动条宽：算可用宽时必须扣掉


def shelf_frame(
    total_width: int, sidebar_width: int | None = None
) -> tuple[int, int, int]:
    """书架的 (内容框内缩, 侧栏宽, 论文信息面板宽)。

    三档决定内缩与面板宽：≥1200 页边 16 / 面板 300；1000~1199 页边 16 / 面板 300；
    <1000（900 最小窗口）页边 8、面板收 250。侧栏宽**优先取用户拖出来的宽度**
    （sidebar_width，180~420），没有用户值时才用档位默认（232 → 200）。

    列表「可视宽」始终是硬约束：先把信息面板压到 _INFO_W_MIN，还挤不下才从侧栏
    里抠（侧栏也有 _SIDEBAR_DRAG_MIN 兜底），最后才交给窗口最小宽度。
    """
    width = int(total_width)
    if width >= _SHELF_WIDE_MIN_W:
        inset, sidebar, info = _SHELF_INSET_WIDE, _SIDEBAR_W, _INFO_W
    elif width >= _SHELF_MID_MIN_W:
        inset, sidebar, info = _SHELF_INSET_WIDE, _SIDEBAR_W_MIN, _INFO_W
    else:
        inset, sidebar, info = _SHELF_INSET_NARROW, _SIDEBAR_W_MIN, _INFO_W_MIN
    if sidebar_width:
        sidebar = max(_SIDEBAR_DRAG_MIN, min(int(sidebar_width), _SIDEBAR_DRAG_MAX))
    # 面板先让路：拖宽侧栏时面板可以压到 _INFO_W_MIN（不再有第二档）
    room = (
        width
        - 2 * inset
        - sidebar
        - _GRIP_W
        - HAIRLINE
        - _LIST_MIN_W
        - _LIST_SCROLLBAR_W
    )
    if width > 0 and room < info:
        info = max(_INFO_W_MIN, room)
    # 面板已到下限、列表仍不够宽：才从侧栏里抠（不越过 _SIDEBAR_DRAG_MIN）
    spare = (
        width
        - 2 * inset
        - _GRIP_W
        - HAIRLINE
        - info
        - _LIST_SCROLLBAR_W
        - _LIST_MIN_W
    )
    if width > 0 and spare < sidebar:
        sidebar = max(_SIDEBAR_DRAG_MIN, spare)
    return inset, sidebar, info


def shelf_sidebar_span(sidebar_width: int) -> int:
    """侧栏在页头排版里占的横向跨度 = 侧栏宽 ＋ 可拖拽分隔条宽。

    页头标题让出这一段、与书名落在同一条竖轴上；分隔条是 6px（不是 1px），
    所以这里必须取 _GRIP_W，否则标题会比书名偏 5px。
    """
    return int(sidebar_width) + _GRIP_W


def shelf_inset(total_width: int) -> int:
    """书架内容框左右内缩量（页头与侧栏左缘共用同一条竖轴）。"""
    return shelf_frame(total_width)[0]


def content_inset(total_width: int) -> int:
    """兼容旧名：改造前的调用点仍拿到同一个内缩量（书架外壳框的第一项）。"""
    return shelf_inset(total_width)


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
# 变体区（一个条目下挂的译文 PDF / 附件）：每条一行。
# 图标只从图标库取（src/resources/icons 的 document.svg），严禁字符符号 / Emoji。
_VARIANT_ROW_H = CONTROL_HEIGHT_SM   # 26：变体行高与控件高度同一档
_VARIANT_ICON = "document"           # 「另一份文档」语义，与 cover 大图的角色不同
_VARIANT_ICON_GAP = SPACE_SM         # 图标 → 变体名 8
_VARIANT_PAD_X = SPACE_XS            # 行内横向内距 4：悬停底色留一口气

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
    """一行书架的绘制数据（书名 / 译文名 / 元信息 / 状态 / 页码 / 变体数）。"""

    doc_id: int
    title: str
    title_zh: str
    meta: str
    status: str
    tone: str
    progress: str
    variants: int = 0          # 该条目挂着的译文变体数（0 = 只有原文）

    def badge_text(self) -> str:
        """徽标文案：多个变体时补数量。

        1 个变体是常态（真实库 91 个条目里绝大多数只有 1 个），补成「已译 · 1」只
        增加噪音；≥2 才补，让「这一条下面挂了不止一份译文」一眼可见。
        """
        if self.variants > 1:
            return f"{self.status} · {self.variants}"
        return self.status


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

        # 状态徽标：右缘对齐、与书名同行（文案含变体数量，见 _RowData.badge_text）
        badge_text = row.badge_text()
        badge_w = min(self._badge_width(badge_text), text_w)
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
        self._paint_badge(painter, badge_rect, badge_text, row.tone)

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


class _VariantRow(QWidget):
    """变体区一行：图标 ＋ 变体名（单行省略号），整行可点。

    只在「单选一篇、且这篇挂着变体」时存在，最多几条，所以直接上控件 —— 449 行的
    「零控件」约束只针对列表行，这里不适用。悬停 surface_hover、无 focus 矩形、
    不投影、不写「点击打开」这类说明文字（图标 ＋ 名字本身就是全部信息）。
    """

    activated = Signal(int, str)      # (doc_id, 变体路径)：打开由主窗口接线

    def __init__(
        self, doc_id: int, path: str, label: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._doc_id = int(doc_id)
        self._path = path
        self._label = label or "译文"
        self._hover = False
        self._font = create_body_font(TYPE_META, WEIGHT_REGULAR)
        self._fm = QFontMetrics(self._font)
        self.setFixedHeight(_VARIANT_ROW_H)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        # 名字被省略号截断时，完整名字走 tooltip（只放名字，不写操作说明）
        self.setToolTip(self._label)

    # ── 只读属性（探针 / 自检）───────────────────────────────

    def doc_id(self) -> int:
        return self._doc_id

    def path(self) -> str:
        return self._path

    def label(self) -> str:
        return self._label

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        tp = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        rect = self.rect()
        if self._hover:
            shape = QPainterPath()
            shape.addRoundedRect(QRectF(rect), RADIUS_SM, RADIUS_SM)
            painter.fillPath(shape, tp.surface_hover)
        # 图标与名字各自取主题色：图标退一档，名字用正文的次级色（与作者行同色）
        painter.drawPixmap(
            QRect(
                _VARIANT_PAD_X,
                (rect.height() - ICON_SM) // 2,
                ICON_SM,
                ICON_SM,
            ),
            svg_pixmap(_VARIANT_ICON, tp.text_secondary, ICON_SM),
        )
        text_left = _VARIANT_PAD_X + ICON_SM + _VARIANT_ICON_GAP
        text_w = rect.width() - text_left - _VARIANT_PAD_X
        if text_w > 0:
            painter.setFont(self._font)
            painter.setPen(tp.text_secondary)
            painter.drawText(
                QRect(text_left, 0, text_w, rect.height()),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._fm.elidedText(
                    self._label, Qt.TextElideMode.ElideRight, text_w
                ),
            )
        painter.end()

    # ── 交互 ────────────────────────────────────────────────

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().enterEvent(event)
        if not self._hover:
            self._hover = True
            self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().leaveEvent(event)
        if self._hover:
            self._hover = False
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.activated.emit(self._doc_id, self._path)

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

    变体区（schema v5，一个条目 = 原文 ＋ 若干译文/附件）：条目挂着变体时，状态徽标
    下方多一块变体区，每条一行（图标 ＋ 变体名、整行可点，点击只发 variant_activated
    信号，真正加载 PDF 是主窗口的事）；没有变体就整块 hide —— 不留空位、不写
    「无译文」这类说明文字。
    """

    variant_activated = Signal(int, str)   # (doc_id, 变体路径)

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

        # 变体区紧贴状态徽标下方：没有变体时整块不占位（hide，不是留空白）
        self._variant_rows: list[_VariantRow] = []
        self._variants = QWidget(content)
        self._variants_layout = QVBoxLayout(self._variants)
        self._variants_layout.setContentsMargins(0, 0, 0, 0)
        self._variants_layout.setSpacing(0)
        self._variants.setVisible(False)
        body.addWidget(self._variants)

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

    def set_panel_width(self, width: int) -> None:
        """窄窗口下整体收窄：内容仍是同一套排版，只是可用宽度变小。"""
        width = max(_INFO_W_MIN, int(width))
        if width != self.width():
            self.setFixedWidth(width)

    def doc_id(self) -> int:
        return self._doc_id

    # ── 内容 ────────────────────────────────────────────────

    def show_document(
        self,
        doc: Document,
        status_text: str,
        tone: str,
        variants: list[dict] | None = None,
    ) -> None:
        """渲染一篇文档；缺字段的块直接隐藏（不补「未知」这类占位文字）。

        variants 由面板在「单选 ＋ 该条目确有变体」时查一次给进来（0 变体不查库）；
        传空列表就等于这条没有变体，变体区整块收起。
        """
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
        self._set_variants(self._doc_id, variants or [])
        self._abstract.set_text(doc.abstract_note)
        self.refresh_cover()
        self._scroll.verticalScrollBar().setValue(0)

    def show_placeholder(self, selected: int = 0) -> None:
        """空态：一行克制的灰字，不写操作说明。"""
        self._doc_id = 0
        for widget in self._detail:
            widget.setVisible(False)
        self._set_variants(0, [])
        self._empty.setText("未选择文档" if selected <= 0 else f"已选择 {selected} 篇")
        self._empty.setVisible(True)
        self._scroll.verticalScrollBar().setValue(0)

    def variant_rows(self) -> list["_VariantRow"]:
        """当前显示的变体行（探针 / 自检用）。"""
        return list(self._variant_rows)

    def _set_variants(self, doc_id: int, variants: list[dict]) -> None:
        """重建变体区：没有变体整块收起，不留空位、不写占位文字。"""
        while self._variants_layout.count():
            item = self._variants_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._variant_rows.clear()
        if doc_id and variants:
            for variant in variants:
                row = _VariantRow(
                    doc_id,
                    str(variant.get("path") or ""),
                    str(variant.get("label") or ""),
                    self._variants,
                )
                row.activated.connect(self._on_variant_activated)
                self._variants_layout.addWidget(row)
                self._variant_rows.append(row)
        self._variants.setVisible(bool(self._variant_rows))

    def _on_variant_activated(self, doc_id: int, path: str) -> None:
        """变体行被点：只转发信号，不在这里加载 PDF。"""
        self.variant_activated.emit(doc_id, path)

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
QWidget#dsFacetSidebar {{
    background: transparent;
}}
QWidget#dsFacetCanvas {{
    background: transparent;
}}
QScrollArea#dsFacetScroll {{
    background: transparent;
    border: none;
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


# ═══════════════════════════════════════════════════════════════
# 左侧分类侧栏（Zotero 集合树 + 标签）
# ═══════════════════════════════════════════════════════════════
# 为什么自绘：真实 Zotero 库有 60 个集合 / 455 个标签，按「一行一个控件」建树
# 就是 500+ 个 QWidget，创建要几十毫秒，refresh 必然掉出 20ms 预算；而且侧栏要
# 随窗口宽度重算省略号，控件方案还得逐行 setText。这里与列表同一套做法：**一个
# 画布画所有行**，行数据是轻量 _FacetRow，折叠/展开只是重算行表（60 行 <0.1ms）。
# 标签默认只渲染前 _TAG_PREVIEW 条（facets 已按 count 降序）＋「显示全部」一行，
# 展开也不建控件，只是把 455 行一起画出来 —— 滚动交给外层 QScrollArea。

_SIDEBAR_ROW_H = ROW_HEIGHT_SM      # 32：主题里就是「侧栏导航行」
_SIDEBAR_GROUP_H = SPACE_XL         # 24：分组标题行（「集合」「标签」）
_SIDEBAR_INDENT = SPACE_MD          # 集合每级缩进 12
_SIDEBAR_PAD_X = SPACE_MD           # 行内左右内距 12
_SIDEBAR_PAD_TOP = SPACE_SM         # 首行上方留白 8
_SIDEBAR_PAD_BOTTOM = SPACE_LG      # 末行下方留白 16
_SIDEBAR_CHEVRON = ICON_XS          # 展开符号 14（icon_factory 渲染的 chevron）
_SIDEBAR_CHEVRON_GAP = SPACE_XS     # 符号 → 文字 4
_SIDEBAR_COUNT_GAP = SPACE_MD       # 文字 → 计数 12（省略号后要留出呼吸）
_TAG_PREVIEW = 60                   # 标签首屏最多渲染条数（455 条全画也能滚）

_SELECTION_ALL: tuple = ("all",)            # 全部 = 清空分类筛选
_SELECTION_UNSORTED: tuple = ("unsorted",)  # 未归类 = 没进任何集合


@dataclass(slots=True)
class _FacetRow:
    """侧栏一行：分组标题 / 固定入口 / 集合节点 / 标签 / 「显示全部」。

    行只是绘制数据，不是控件 —— 60 行与 500 行的构造成本都在微秒级，
    这就是 refresh 能守住 20ms 的原因（delegate 之于列表，同理）。
    """

    kind: str                  # group | entry | collection | tag | more
    label: str
    count: int = -1            # <0 表示不显示计数（分组标题 / 疑似「收起」行）
    depth: int = 0             # 集合层级（每级缩进 12）
    key: tuple | None = None   # 选中主键：("all",)/("unsorted",)/("collection",id)/("tag",name)
    expandable: bool = False   # 有子集合才有展开符号
    expanded: bool = False
    height: int = _SIDEBAR_ROW_H


class _FacetCanvas(QWidget):
    """侧栏画布：一次画完所有行，点击 / hover 自己算命中行（不建控件）。"""

    row_pressed = Signal(object)     # 行主键（选中）
    toggle_pressed = Signal(object)  # 集合主键（展开 / 折叠）
    more_pressed = Signal()          # 「显示全部 / 收起」

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dsFacetCanvas")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)     # 无 focus 矩形
        self.setMouseTracking(True)                    # hover 态
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        self._rows: list[_FacetRow] = []
        self._tops: list[int] = []
        self._selection: tuple | None = _SELECTION_ALL
        self._hover = -1
        self._font_label = create_body_font(TYPE_META, WEIGHT_REGULAR)
        self._font_label_on = create_body_font(TYPE_META, WEIGHT_MEDIUM)
        self._font_group = create_body_font(TYPE_MICRO, WEIGHT_MEDIUM)
        self._font_count = create_body_font(TYPE_MICRO, WEIGHT_REGULAR)
        self._fm_label = QFontMetrics(self._font_label)
        self._fm_label_on = QFontMetrics(self._font_label_on)
        self._fm_count = QFontMetrics(self._font_count)

    # ── 数据 ────────────────────────────────────────────────

    def set_rows(self, rows: list[_FacetRow]) -> None:
        """换行表（facets 变化 / 折叠展开时）：几十条轻量对象，不碰控件。"""
        self._rows = rows
        tops: list[int] = []
        y = _SIDEBAR_PAD_TOP
        for row in rows:
            tops.append(y)
            y += row.height
        self._tops = tops
        self._hover = min(self._hover, len(rows) - 1)
        total = (y + _SIDEBAR_PAD_BOTTOM) if rows else 0
        if self.minimumHeight() != total:
            self.setMinimumHeight(total)
            self.updateGeometry()
        self.update()

    def set_selection(self, selection: tuple | None) -> None:
        if selection == self._selection:
            return
        self._selection = selection
        self.update()

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._rows:
            return
        tp = theme()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        width = self.width()
        top_edge = event.rect().top()
        bottom_edge = event.rect().bottom()
        start = max(0, self._row_index_at(top_edge))
        for index in range(start, len(self._rows)):
            top = self._tops[index]
            if top > bottom_edge:
                break
            self._paint_row(painter, index, top, width, tp)
        painter.end()

    def _paint_row(self, painter: QPainter, index: int, top: int, width: int, tp) -> None:
        row = self._rows[index]
        height = row.height

        # 分组标题：TYPE_MICRO / text_disabled，只做分区标签，不可点
        if row.kind == "group":
            painter.setFont(self._font_group)
            painter.setPen(tp.text_disabled)
            painter.drawText(
                QRect(
                    _SIDEBAR_PAD_X,
                    top + SPACE_XS,
                    max(0, width - 2 * _SIDEBAR_PAD_X),
                    max(0, height - SPACE_XS),
                ),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                row.label,
            )
            return

        selected = row.key is not None and row.key == self._selection
        if selected:
            # 与列表行同一套选中语义：accent_soft 底 ＋ 左缘 2px 金条（不做整块金底）
            painter.fillRect(QRect(0, top, width, height), tp.accent_soft)
            painter.fillRect(QRect(0, top, _BAR_W, height), tp.accent)
        elif index == self._hover:
            painter.fillRect(QRect(0, top, width, height), tp.surface_hover)

        left = _SIDEBAR_PAD_X
        if row.kind == "collection":
            left += row.depth * _SIDEBAR_INDENT
            if row.expandable:
                name = "chevron-down" if row.expanded else "chevron-right"
                painter.drawPixmap(
                    QRect(
                        left,
                        top + (height - _SIDEBAR_CHEVRON) // 2,
                        _SIDEBAR_CHEVRON,
                        _SIDEBAR_CHEVRON,
                    ),
                    svg_pixmap(name, tp.text_secondary, _SIDEBAR_CHEVRON),
                )
            # 叶子集合也占同样的符号位：同层文字左缘必须对齐（树的基本契约）
            left += _SIDEBAR_CHEVRON + _SIDEBAR_CHEVRON_GAP

        right = width - _SIDEBAR_PAD_X
        if row.count >= 0:
            text = str(row.count)
            count_w = self._fm_count.horizontalAdvance(text)
            painter.setFont(self._font_count)
            painter.setPen(tp.text_disabled)
            painter.drawText(
                QRect(right - count_w, top, count_w, height),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                text,
            )
            right -= count_w + _SIDEBAR_COUNT_GAP

        avail = right - left
        if avail <= 0:
            return
        painter.setFont(self._font_label_on if selected else self._font_label)
        painter.setPen(tp.text_primary if selected else tp.text_secondary)
        metrics = self._fm_label_on if selected else self._fm_label
        painter.drawText(
            QRect(left, top, avail, height),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            metrics.elidedText(row.label, Qt.TextElideMode.ElideRight, avail),
        )

    # ── 命中与交互 ──────────────────────────────────────────

    def _row_index_at(self, y: int) -> int:
        """命中行：行表 y 递增，二分定位（即使 455 条标签展开也不线性扫）。"""
        if not self._rows:
            return -1
        index = bisect.bisect_right(self._tops, y) - 1
        if index < 0 or index >= len(self._rows):
            return -1
        if y >= self._tops[index] + self._rows[index].height:
            return -1
        return index

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() != Qt.MouseButton.LeftButton:
            return
        point = event.position().toPoint()
        index = self._row_index_at(point.y())
        if index < 0:
            return
        row = self._rows[index]
        if row.kind == "group":
            return
        if row.kind == "more":
            self.more_pressed.emit()
            return
        if row.kind == "collection" and row.expandable and row.key is not None:
            # 只有展开符号那一小段是折叠/展开，行其余区域仍然是「选中该集合」
            chevron_left = _SIDEBAR_PAD_X + row.depth * _SIDEBAR_INDENT
            span = _SIDEBAR_CHEVRON + _SIDEBAR_CHEVRON_GAP
            if chevron_left <= point.x() <= chevron_left + span:
                self.toggle_pressed.emit(row.key)
                return
        if row.key is not None:
            self.row_pressed.emit(row.key)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        index = self._row_index_at(event.position().toPoint().y())
        if index != self._hover:
            self._hover = index
            self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().leaveEvent(event)
        if self._hover != -1:
            self._hover = -1
            self.update()

    def refresh_theme(self) -> None:
        self.update()


class _FacetSidebar(QWidget):
    """左侧分类栏：集合树（可折叠）＋ 标签（默认前 60 条，可展开全部）。

    只读、无输入框；整块在一个 QScrollArea 里滚动（滚动条样式走全局 QSS）。
    选中态与列表行同一套语义：accent_soft 底 ＋ 左缘 2px 金条。
    对外只暴露三件事：set_facets() 灌数据、selection()/query_args() 给列表用、
    selection_changed 通知面板重建列表（侧栏自身不重建）。
    """

    selection_changed = Signal(object)   # 选中主键（tuple）

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dsFacetSidebar")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFixedWidth(_SIDEBAR_W)
        self._facets: dict = {}
        self._selection: tuple = _SELECTION_ALL
        self._expanded: set[int] = set()   # 展开的集合 id
        self._tags_expanded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._scroll = QScrollArea(self)
        self._scroll.setObjectName("dsFacetScroll")
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self._scroll, 1)

        self._canvas = _FacetCanvas()
        self._canvas.row_pressed.connect(self._on_row_pressed)
        self._canvas.toggle_pressed.connect(self._on_toggle)
        self._canvas.more_pressed.connect(self._on_more)
        self._scroll.setWidget(self._canvas)

    # ── 数据 ────────────────────────────────────────────────

    def set_facets(self, facets: dict) -> None:
        """灌入 facets()（面板一次算好）：保留展开状态与选中态后重算行表。"""
        self._facets = facets or {}
        self._prune_expanded()
        self._rebuild()

    def selection(self) -> tuple:
        return self._selection

    def set_selection(self, selection: tuple, *, notify: bool = False) -> None:
        if selection == self._selection:
            return
        self._selection = selection
        self._canvas.set_selection(selection)
        self._rebuild()          # 选中集合时它可能藏在折叠分支里，得先铺开
        self._ensure_selection_visible()
        if notify:
            self.selection_changed.emit(selection)

    def query_args(self) -> dict[str, object]:
        """选中项 → documents.list 参数（「全部」= 空字典，即清空分类筛选）。"""
        kind = self._selection[0] if self._selection else "all"
        if kind == "collection" and len(self._selection) > 1:
            return {"collection_id": int(self._selection[1])}
        if kind == "tag" and len(self._selection) > 1:
            return {"tag": str(self._selection[1])}
        if kind == "unsorted":
            return {"uncategorized": True}
        return {}

    def refresh_theme(self) -> None:
        self._canvas.refresh_theme()

    # ── 行表 ────────────────────────────────────────────────

    @staticmethod
    def _walk(nodes):
        for node in nodes:
            yield node
            yield from _FacetSidebar._walk(node.get("children") or [])

    def _prune_expanded(self) -> None:
        """默认展开顶层：只在还没有任何展开记录时自动铺开 7 个顶层集合。"""
        alive = {int(node["id"]) for node in self._walk(self._facets.get("tree") or [])}
        self._expanded &= alive
        if not self._expanded:
            for node in self._facets.get("tree") or []:
                if node.get("children"):
                    self._expanded.add(int(node["id"]))

    def _expand_ancestors(self, target: int) -> None:
        """选中的集合若在折叠分支里，把它的祖先逐级展开（点完要看得见自己在哪）。"""

        def find(nodes, trail: list[int]) -> list[int] | None:
            for node in nodes:
                if int(node["id"]) == target:
                    return trail
                found = find(node.get("children") or [], trail + [int(node["id"])])
                if found is not None:
                    return found
            return None

        path = find(self._facets.get("tree") or [], [])
        if path:
            self._expanded.update(path)

    def _rebuild(self) -> None:
        tree = self._facets.get("tree") or []
        tags = self._facets.get("tags") or []
        if not self._selection_exists(tree, tags):
            # 选中的集合/标签已不在库里（重新同步后）：退回「全部」，不留悬空筛选态
            self._selection = _SELECTION_ALL
        if self._selection[0] == "collection":
            self._expand_ancestors(int(self._selection[1]))

        rows: list[_FacetRow] = [
            _FacetRow("entry", "全部", int(self._facets.get("total", 0)), key=_SELECTION_ALL),
            _FacetRow(
                "entry", "未归类", int(self._facets.get("unsorted", 0)),
                key=_SELECTION_UNSORTED,
            ),
        ]
        if tree:
            rows.append(_FacetRow("group", "集合", height=_SIDEBAR_GROUP_H))
            self._append_tree(rows, tree, 0)
        if tags:
            rows.append(_FacetRow("group", "标签", height=_SIDEBAR_GROUP_H))
            shown = list(tags if self._tags_expanded else tags[:_TAG_PREVIEW])
            if self._selection[0] == "tag":
                name = str(self._selection[1])
                if all(str(tag.get("name")) != name for tag in shown):
                    extra = next(
                        (tag for tag in tags if str(tag.get("name")) == name), None
                    )
                    if extra is not None:
                        shown.append(extra)
            for tag in shown:
                name = str(tag.get("name") or "")
                rows.append(
                    _FacetRow("tag", name, int(tag.get("count", 0)), key=("tag", name))
                )
            if len(tags) > _TAG_PREVIEW:
                rows.append(
                    _FacetRow(
                        "more",
                        "收起" if self._tags_expanded else "显示全部",
                        -1 if self._tags_expanded else len(tags),
                    )
                )
        self._canvas.set_selection(self._selection)
        self._canvas.set_rows(rows)
        self._ensure_selection_visible()

    def _ensure_selection_visible(self) -> None:
        """选中行不在视野内时最小滚动把它带进来（在视野内就一动不动）。

        场景：用户滚到标签区点了某个标签，再点回上面的集合 —— 不滚的话选中态
        虽然在，但看不见，「点完不知道自己在哪」。只在真正越界时才滚，所以点
        可见行不会跳。
        """
        canvas = self._canvas
        top_of_row = -1
        height = 0
        for index, row in enumerate(canvas._rows):
            if row.key == self._selection:
                top_of_row = canvas._tops[index]
                height = row.height
                break
        if top_of_row < 0:
            return
        bar = self._scroll.verticalScrollBar()
        view_h = self._scroll.viewport().height()
        if view_h <= 0:            # 尚未布局，等下一次
            return
        view_top = bar.value()
        if top_of_row < view_top:
            bar.setValue(top_of_row)
        elif top_of_row + height > view_top + view_h:
            bar.setValue(min(top_of_row + height - view_h, bar.maximum()))

    def _selection_exists(self, tree: list, tags: list) -> bool:
        kind = self._selection[0] if self._selection else "all"
        if kind == "collection":
            target = int(self._selection[1])
            return any(int(node["id"]) == target for node in self._walk(tree))
        if kind == "tag":
            name = str(self._selection[1])
            return any(str(tag.get("name")) == name for tag in tags)
        return kind in ("all", "unsorted")

    def _append_tree(self, rows: list[_FacetRow], nodes: list, depth: int) -> None:
        for node in nodes:
            collection_id = int(node["id"])
            kids = node.get("children") or []
            expanded = collection_id in self._expanded
            rows.append(
                _FacetRow(
                    "collection",
                    str(node.get("name") or ""),
                    int(node.get("count", 0)),
                    depth=depth,
                    key=("collection", collection_id),
                    expandable=bool(kids),
                    expanded=expanded,
                )
            )
            if kids and expanded:
                self._append_tree(rows, kids, depth + 1)

    # ── 交互 ────────────────────────────────────────────────

    def _on_row_pressed(self, key: object) -> None:
        if isinstance(key, tuple):
            self.set_selection(key, notify=True)

    def _on_toggle(self, key: object) -> None:
        if not isinstance(key, tuple) or len(key) < 2:
            return
        collection_id = int(key[1])
        if collection_id in self._expanded:
            self._expanded.discard(collection_id)
        else:
            self._expanded.add(collection_id)
        self._rebuild()

    def _on_more(self) -> None:
        self._tags_expanded = not self._tags_expanded
        self._rebuild()


class _SidebarGrip(QWidget):
    """侧栏与列表之间那条 1px 竖线 —— 可以左右拖动改侧栏宽。

    视觉仍是 1px 竖线（居中绘制、与 Divider 同色，hover/拖拽时用强档），命中区放宽
    到 _GRIP_W（6px）：1px 的线直接拖动是点不中的，「可发现」靠的就是这 5px。
    左右箭头光标、双击复位。拖拽只改侧栏 fixedWidth，不重建任何行表，所以既不闪
    也不卡；落盘只发生在松手那一下（见 LibraryPanel._on_sidebar_released）。
    """

    dragged = Signal(int)          # 拖拽中的目标宽（实时生效、不落盘）
    released = Signal(int)         # 松手：落盘一次
    reset_requested = Signal()     # 双击：恢复默认宽

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(_GRIP_W)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)     # 无 focus 矩形
        self.setCursor(Qt.CursorShape.SplitHCursor)     # 左右箭头
        self._current = _SIDEBAR_W      # 侧栏当前宽（面板每次应用宽度时同步）
        self._min = _SIDEBAR_DRAG_MIN
        self._max = _SIDEBAR_DRAG_MAX
        self._press_x = 0
        self._press_w = 0
        self._dragging = False
        self._hover = False

    # ── 面板注入 ────────────────────────────────────────────

    def set_current_width(self, width: int) -> None:
        self._current = max(0, int(width))

    def set_bounds(self, min_w: int, max_w: int) -> None:
        self._min = max(1, int(min_w))
        self._max = max(self._min, int(max_w))

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        tp = theme()
        painter = QPainter(self)
        painter.fillRect(
            QRect((self.width() - 1) // 2, 0, 1, self.height()),
            hairline(tp, strong=self._hover or self._dragging),
        )
        painter.end()

    def refresh_theme(self) -> None:
        self.update()

    # ── 交互 ────────────────────────────────────────────────

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().enterEvent(event)
        if not self._hover:
            self._hover = True
            self.update()

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().leaveEvent(event)
        if self._hover and not self._dragging:
            self._hover = False
            self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._dragging = True
        self._press_x = int(event.globalPosition().x())
        self._press_w = self._current
        self.update()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._dragging:
            return
        delta = int(event.globalPosition().x()) - self._press_x
        width = max(self._min, min(self._max, self._press_w + delta))
        if width != self._current:
            self.dragged.emit(width)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() != Qt.MouseButton.LeftButton or not self._dragging:
            return
        self._dragging = False
        self.update()
        self.released.emit(self._current)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self.reset_requested.emit()


class LibraryPanel(QWidget):
    """书架：读 documents 表，双击打开，右键移入回收站。"""

    result_selected = Signal(int)        # doc_id
    selection_changed = Signal(int)      # 当前选中篇数（批量操作按钮的可用态）
    rough_selected = Signal(int)         # doc_id
    about_to_delete = Signal(int)        # doc_id（删除前先释放 viewer 句柄）
    counts_changed = Signal(int, int)    # (显示篇数, 总篇数)：页头计数跟着筛选走
    variants_requested = Signal(int, str)  # (doc_id, 变体路径)：打开该条目的某个译文变体
    sidebar_width_changed = Signal(int)    # 侧栏被拖宽 / 复位后的新宽度（页头跟着走）

    def __init__(self, library: Library, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lib = library
        self._query = ""
        self._total = 0
        self._shown = 0
        self._theme_refreshing = False
        self._inset = shelf_inset(0)
        # 用户拖出来的侧栏宽（0 = 没拖过 → 走 shelf_frame 的档位默认 232/200）
        self._sidebar_pref = self._load_sidebar_pref()
        self._bar_layout: QHBoxLayout | None = None
        self._content_layout: QHBoxLayout | None = None
        # facets() 一次算好缓存：列表刷新（切分类 / 搜索 / 状态）不再碰数据层
        self._facets: dict = {}
        self._facets_signature = -1
        self._sidebar: _FacetSidebar | None = None
        self._grip: _SidebarGrip | None = None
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

        # ── 第三笔：左 = 分类侧栏／中 = 列表（纵向滑读）／右 = 论文信息 ──
        list_host = QVBoxLayout()
        list_host.setContentsMargins(0, 0, 0, 0)
        list_host.setSpacing(0)
        list_host.addWidget(self._list, 1)
        list_host.addWidget(self._empty, 1)

        # 侧栏是 Zotero 集合/标签入口；没有分类数据时整条收起（不留空壳）
        self._sidebar = _FacetSidebar(self)
        self._sidebar.selection_changed.connect(self._on_facet_changed)

        # 侧栏宽度可拖：分隔条自己只报「想变多宽」，落盘与应用都归面板管
        self._grip = _SidebarGrip(self)
        self._grip.dragged.connect(self._on_sidebar_dragged)
        self._grip.released.connect(self._on_sidebar_released)
        self._grip.reset_requested.connect(self._on_sidebar_reset)

        content = QHBoxLayout()
        content.setContentsMargins(self._inset, 0, self._inset, 0)
        content.setSpacing(0)
        self._content_layout = content
        content.addWidget(self._sidebar, 0)
        # 三栏只用 1px 线分隔，不用色块（§5.3 描边是唯一的层次手段）；
        # 侧栏那条线现在是可拖拽的分隔条（视觉仍 1px、命中区 6px）
        content.addWidget(self._grip, 0)
        content.addLayout(list_host, 1)
        content.addWidget(Divider("vertical"), 0)

        self._info = _DocumentInfoPanel(self)
        self._info.set_cover_loader(self._covers)
        # 变体行被点 → 面板只转发信号；真正打开 PDF 是主窗口的事
        self._info.variant_activated.connect(self.variants_requested.emit)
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
        inset, sidebar_w, info_w = shelf_frame(
            self.width(), self._sidebar_pref or None
        )
        if inset != self._inset:
            self._inset = inset
            self._bar_layout.setContentsMargins(inset, 0, inset, 0)
            if self._content_layout is not None:
                self._content_layout.setContentsMargins(inset, 0, inset, 0)
            self._delegate.set_content_inset(0)
            self._list.viewport().update()
        # 三栏宽度随窗口重算：侧栏（用户拖过的宽 / 档位默认）、信息面板、列表吃剩下的
        if self._sidebar is not None and self._sidebar.width() != sidebar_w:
            self._sidebar.setFixedWidth(sidebar_w)
            self.sidebar_width_changed.emit(sidebar_w)
        if self._grip is not None:
            self._grip.set_current_width(sidebar_w)
            self._grip.set_bounds(_SIDEBAR_DRAG_MIN, self._drag_max_sidebar_w(inset))
        if self._info is not None:
            self._info.set_panel_width(info_w)
        # 尺寸变化会改变可见行范围：每次都重新排队一次封面（已缓存的直接跳过）
        QTimer.singleShot(0, self._request_visible_covers)

    # ── 侧栏宽度（可拖 + 记住）──────────────────────────────

    def sidebar_width(self) -> int | None:
        """用户拖出来的侧栏宽；没拖过返回 None（页头与外壳框走档位默认）。"""
        return self._sidebar_pref or None

    def _drag_max_sidebar_w(self, inset: int) -> int:
        """拖拽上限：不超过设计上限，并且要给列表留出 _LIST_MIN_W。

        这里按信息面板的**下限**算，不看它当前被压到多少 —— 否则拖拽中途信息面板
        一变，可拖上限就跟着跳，手感会发飘。
        """
        room = (
            self.width()
            - 2 * int(inset)
            - _GRIP_W
            - HAIRLINE
            - _INFO_W_MIN
            - _LIST_SCROLLBAR_W
            - _LIST_MIN_W
        )
        return max(_SIDEBAR_DRAG_MIN, min(_SIDEBAR_DRAG_MAX, room))

    def _on_sidebar_dragged(self, width: int) -> None:
        """拖拽中：只改布局，不落盘（松手才写一次偏好）。"""
        width = max(_SIDEBAR_DRAG_MIN, min(_SIDEBAR_DRAG_MAX, int(width)))
        if width == self._sidebar_pref:
            return
        self._sidebar_pref = width
        self._sync_content_frame()

    def _on_sidebar_released(self, width: int) -> None:
        self._save_sidebar_pref(int(width))

    def _on_sidebar_reset(self) -> None:
        """双击复位：清掉偏好，回到档位默认宽（宽屏 232）。"""
        self._sidebar_pref = 0
        self._save_sidebar_pref(0)
        self._sync_content_frame()

    @staticmethod
    def _load_sidebar_pref() -> int:
        """读用户拖过的侧栏宽；没拖过 / 读不到 / 越界都返回 0（= 未设置）。"""
        try:
            from src.ui.services.config_store import ConfigStore

            value = int(ConfigStore().raw_get(_SIDEBAR_PREF_KEY, 0) or 0)
        except Exception:  # noqa: BLE001 - 偏好读不到不该拖垮书架
            logger.debug("读取侧栏宽度失败", exc_info=True)
            return 0
        if _SIDEBAR_DRAG_MIN <= value <= _SIDEBAR_DRAG_MAX:
            return value
        return 0

    @staticmethod
    def _save_sidebar_pref(width: int) -> None:
        """写一次偏好（0 = 复位成档位默认）。用动态键，不进 core.config.DEFAULTS。"""
        try:
            from src.ui.services.config_store import ConfigStore

            store = ConfigStore()
            store.raw_set(_SIDEBAR_PREF_KEY, int(width))
            store.sync()
        except Exception:  # noqa: BLE001 - 写偏好失败不影响本次会话
            logger.debug("保存侧栏宽度失败", exc_info=True)

    # ── 数据 ───────────────────────────────────────────────

    def refresh(self) -> None:
        """重新查询文档库：facets 与列表各一次 SQL（449 篇下仍 <20ms）。"""
        self._refresh_facets()
        self._refresh_rows()

    def _refresh_facets(self, *, force: bool = False) -> None:
        """侧栏数据：facets() 算一次就缓存，列表刷新不重复查。

        缓存键是文档总数：只有书架增删（导入 / 回收站）才需要重算集合树与标签
        计数，切分类 / 搜索 / 状态都不碰它。侧栏只在这一步重建行表；切分类走
        _refresh_rows，侧栏的滚动位置、展开状态、选中态都不动 —— 这正是
        「点完还知道自己在哪」的实现基础。
        """
        if self._sidebar is None:
            return
        try:
            signature = self._lib.documents.count()
        except Exception:  # noqa: BLE001 - 取不到就每次都重算
            signature = -1
        if not force and self._facets and signature == self._facets_signature:
            return
        try:
            facets = self._lib.taxonomy.facets()
        except Exception:  # noqa: BLE001 - 分类读不到不该拖垮书架
            logger.debug("读取集合/标签失败", exc_info=True)
            facets = {
                "tree": [],
                "tags": [],
                "total": 0,
                "assigned": 0,
                "unsorted": 0,
            }
            signature = -1          # 失败不写缓存键：下一次 refresh 再试
        self._facets = facets
        self._facets_signature = signature
        has_facets = self.has_facets()
        self._sidebar.set_facets(facets)
        self._sidebar.setVisible(has_facets)
        if self._grip is not None:
            self._grip.setVisible(has_facets)
        if not has_facets:
            # 非 Zotero 书架：无分类可筛，清掉可能残留的悬空选中
            self._sidebar.set_selection(_SELECTION_ALL)

    def _refresh_rows(self) -> None:
        """按「搜索 ＋ 状态 ＋ 分类」重建列表项（切分类只走这里）。"""
        docs = self._lib.documents.list(
            query=self._query, sort="recent", limit=_LIST_LIMIT, **self._facet_query()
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
            # 「已译」不只等于我们自己的 BabelDoc 结果：Zotero 条目本来就挂着译文
            # 变体时同样是已译（list() 的子查询已带回 variant_count，不二次查库）
            translated = doc.id in done_ids or int(doc.variant_count or 0) > 0
            status_key = STATUS_DONE if translated else doc.status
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
                    variants=int(doc.variant_count or 0),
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

        # 页头计数跟着分类/搜索/状态一起变（LibraryPage 负责显示，面板不碰页头）
        self.counts_changed.emit(self._shown, self._total)

        # 可见行封面排队（等列表完成布局后再取可见范围）
        if has_rows:
            QTimer.singleShot(0, self._request_visible_covers)

    def _facet_query(self) -> dict[str, object]:
        """侧栏当前选中 → documents.list 的分类参数（侧栏隐藏时不过滤）。"""
        if self._sidebar is None or self._sidebar.isHidden():
            return {}
        return self._sidebar.query_args()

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

    def refresh_taxonomy(self) -> None:
        """强制重算侧栏（Zotero 重新同步后调用：集合/标签变了但篇数没变）。"""
        self._refresh_facets(force=True)
        self._refresh_rows()

    def counts(self) -> tuple[int, int]:
        """(当前显示篇数, 总篇数)：页头计数据此同步。"""
        return self._shown, self._total

    def has_facets(self) -> bool:
        """是否有集合/标签数据：没有就把侧栏整条藏掉，不摆一个空壳。"""
        if not self._facets:
            return False
        return bool(self._facets.get("tree") or self._facets.get("tags"))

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

    def _on_facet_changed(self, _selection: object) -> None:
        """切分类：只重建列表行，侧栏保持原样（滚动位置与展开状态都不动）。"""
        self._refresh_rows()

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
                self._info.show_document(
                    doc, status_text, tone, variants=self._variants_of(doc)
                )
                self._covers.request(doc.id, doc.uid, doc.source_path)
                return
        self._info.show_placeholder(len(ids))

    def _variants_of(self, doc: Document) -> list[dict]:
        """条目挂着的变体列表。

        只在「单选一篇、且 variant_count > 0」时查这一次（0 变体直接返回空 → 不查库），
        所以列表 refresh 的性能一点没动；这里查的是被选中那一篇，最多几行。
        """
        if int(getattr(doc, "variant_count", 0) or 0) <= 0:
            return []
        try:
            return self._lib.documents.list_variants(doc.id)
        except Exception:  # noqa: BLE001 - 变体读不到不该拖垮信息面板
            logger.debug("读取译文变体失败", exc_info=True)
            return []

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
