"""
书架面板 —— 文档库列表（QStyledItemDelegate 自绘，449 行不建控件）。

为什么用 delegate：早先每行塞一个 QWidget + StatusBadge（约 6 个控件/行），
449 行 ≈ 2700 个控件，构造要 1.4s、输入搜索卡顿。改成纯绘制后是毫秒级。
**行内不得改回每行一个控件**，行高固定才能走 setUniformItemSizes 的快速定位。

视觉约定（美术方向 §6.1 书架行 / §7.1 第二笔，颜色与尺寸全部取 theme 令牌）：
- 行高只有一个来源：ROW_HEIGHT_LG；书名左缘 x = SPACE_MD（12）；
- 两行结构：书名 TYPE_BODY_LG/500/text_primary ＋ 作者·年份·页数 TYPE_META/text_secondary；
- 右侧从右往左：状态徽标（高 18 / TYPE_MICRO / 500 / 胶囊，右缘对齐）← 页码（mono 数字）；
- 行底 1px divider（末行无）；选中 accent_soft ＋ 左缘 2px accent 金条；hover surface_hover；
- 第二笔：搜索框（宽 ≤ 320）＋ 状态分类（原生 QPushButton 分段）＋ 右端只读统计。

公开接口与旧实现一致，主窗口无需改动：
    refresh() / refresh_theme() / find_by_hash(...) / 三个信号
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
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
    RADIUS_PILL,
    RADIUS_SM,
    ROW_HEIGHT_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XS,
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
    rgba,
)

logger = logging.getLogger(__name__)

# 行渲染数据一次打包（含 doc_id）：449 行 x 6 次 setData 的 QVariant 往返
# 实测约 3ms，合成一条后 refresh 回到基线水平
_ROLE_ROW = Qt.ItemDataRole.UserRole

# ── 行内几何（§6.1，全部为令牌或其派生） ────────────────────
_ROW_PAD_X = SPACE_MD          # 书名左缘 x = 12
_BADGE_H = 18                  # 状态徽标高（§6.1 唯一值）
_BADGE_DOT = 6                 # 语义圆点，与 StatusBadge 组件一致
_BAR_W = SPACE_XXS             # 选中行左缘金条 2px（§3.2 铁律 3）
_SEARCH_MAX_W = 320            # §6.7 搜索框宽 ≤ 320
_LIST_LIMIT = 500              # 书架一次取够（实测 449 篇）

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
    """徽标三色（底 / 边 / 字）——与 StatusBadge 组件的 QSS 档位一一对应。

    行内徽标是自绘的，但取色必须和组件库一致，否则同一语义在两处颜色不同。
    """
    tp = theme()
    mapping = {
        "accent": (tp.accent_muted, alpha(tp.accent, 0.26), tp.accent_press),
        "success": (tp.success_muted, alpha(tp.success, 0.28), tp.success),
        "warning": (tp.warning_muted, alpha(tp.warning, 0.30), tp.warning),
        "error": (tp.error_muted, alpha(tp.error, 0.30), tp.error),
        "info": (tp.info_muted, alpha(tp.info, 0.28), tp.info),
    }
    return mapping.get(tone, (tp.surface_hover, hairline(tp), tp.text_secondary))


@dataclass(slots=True)
class _RowData:
    """一行书架的绘制数据（书名 / 次要信息 / 状态 / 页码）。"""

    doc_id: int
    title: str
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
    """书架行：书名 ＋ 次要信息 ＋ 页码 ＋ 状态徽标 ＋ 行底细线。"""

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

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt 命名
        # 行高只有一个来源：ROW_HEIGHT_LG。不得在组件里另立第三个数。
        return QSize(0, ROW_HEIGHT_LG)

    def helpEvent(self, event, view, option, index) -> bool:  # noqa: N802 - Qt 命名
        """行级 Tooltip：整行可悬停，省掉 449 次逐项 setToolTip。"""
        row = index.data(_ROLE_ROW)
        if row is None or event is None or view is None:
            return super().helpEvent(event, view, option, index)
        text = f"{row.title}\n{row.meta}" if row.meta else row.title
        QToolTip.showText(event.globalPos(), text, view)
        return True

    # ── 绘制 ────────────────────────────────────────────────

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        tp = theme()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        # 行底：选中 = accent_soft ＋ 左缘金条（§3.2 铁律 3：不做整块金底）；hover = surface_hover
        if selected:
            painter.fillRect(rect, tp.accent_soft)
            painter.fillRect(
                QRect(rect.left(), rect.top(), _BAR_W, rect.height()), tp.accent
            )
        elif hovered:
            painter.fillRect(rect, tp.surface_hover)

        left = rect.left() + _ROW_PAD_X
        right = rect.right() - _ROW_PAD_X
        width = max(0, right - left)

        # 两行块在行内垂直居中：书名行 ＋ SPACE_XS ＋ 徽标行
        title_h = self._fm_title.height()
        block_h = title_h + SPACE_XS + _BADGE_H
        top = rect.top() + max(SPACE_XS, (rect.height() - block_h) // 2)
        line2_top = top + title_h + SPACE_XS

        row = index.data(_ROLE_ROW)
        title = row.title if row is not None else ""
        if title and width > 0:
            painter.setFont(self._f_title)
            painter.setPen(tp.text_primary)
            painter.drawText(
                QRect(left, top, width, title_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._fm_title.elidedText(title, Qt.TextElideMode.ElideRight, width),
            )

        # 右侧自右向左排：徽标（右缘对齐）← 页码 ← 次要信息
        status = row.status if row is not None else ""
        tone = row.tone if row is not None else "neutral"
        badge_w = self._badge_width(status)
        badge_rect = QRect(right - badge_w, line2_top, badge_w, _BADGE_H)
        self._paint_badge(painter, badge_rect, status, tone)

        meta_right = badge_rect.left() - SPACE_SM
        progress = row.progress if row is not None else ""
        if progress:
            page_w = self._fm_page.horizontalAdvance(progress)
            if meta_right - page_w >= left:
                page_rect = QRect(meta_right - page_w, line2_top, page_w, _BADGE_H)
                painter.setFont(self._f_page)
                painter.setPen(tp.text_secondary)
                painter.drawText(
                    page_rect,
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    progress,
                )
                meta_right = page_rect.left() - SPACE_SM

        meta = row.meta if row is not None else ""
        meta_w = max(0, meta_right - left)
        if meta and meta_w > 0:
            painter.setFont(self._f_meta)
            painter.setPen(tp.text_secondary)
            painter.drawText(
                QRect(left, line2_top, meta_w, _BADGE_H),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                self._fm_meta.elidedText(meta, Qt.TextElideMode.ElideRight, meta_w),
            )

        # 行底 1px 细线（末行无）——与书名左缘同栏，不铺到窗口边缘
        if index.row() < index.model().rowCount() - 1:
            painter.fillRect(
                QRect(left, rect.bottom(), width, HAIRLINE), hairline(tp)
            )
        painter.restore()

    # ── 徽标 ────────────────────────────────────────────────

    def _badge_width(self, text: str) -> int:
        """徽标宽 = 横向内距 ＋ 圆点 ＋ 圆点-文字间距 ＋ 文字。"""
        return (
            SPACE_SM
            + _BADGE_DOT
            + SPACE_XS
            + self._fm_badge.horizontalAdvance(text)
            + SPACE_SM
        )

    def _paint_badge(self, painter: QPainter, rect: QRect, text: str, tone: str) -> None:
        bg, border, fg = _badge_colors(tone)
        # 胶囊：淡语义底 ＋ 同色淡描边（暗色下也能看出边界）
        painter.setPen(QPen(border, HAIRLINE))
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, RADIUS_PILL, RADIUS_PILL)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fg)
        cy = rect.center().y()
        painter.drawEllipse(
            QRect(rect.left() + SPACE_SM, cy - _BADGE_DOT // 2, _BADGE_DOT, _BADGE_DOT)
        )

        painter.setPen(fg)
        painter.setFont(self._f_badge)
        painter.drawText(
            rect.adjusted(SPACE_SM + _BADGE_DOT + SPACE_XS, 0, -SPACE_SM, 0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )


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

        # 搜索防抖：449 行没必要每敲一个字都重建
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)

        self._build_ui()
        self.refresh()

    # ── UI ─────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACE_SM, 0, 0)
        root.setSpacing(SPACE_SM)

        # ── 第二笔：左 75% 搜索＋状态分类，右 25% 只读统计（§7.1）──
        bar = QHBoxLayout()
        bar.setContentsMargins(SPACE_MD, 0, SPACE_MD, 0)
        bar.setSpacing(SPACE_SM)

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
        self._list = QListWidget(self)
        self._list.setObjectName("dsShelfList")
        self._list.setItemDelegate(_ShelfDelegate(self._list))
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
        root.addWidget(self._list, 1)

        self._empty = EmptyState("shelf", "书架还是空的")
        self._empty.setVisible(False)
        root.addWidget(self._empty, 1)

        self._apply_style()

    def _apply_style(self) -> None:
        self.setStyleSheet(_panel_qss(theme()))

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
        for doc, status_key in visible:
            status_text, tone = _STATUS_TEXT[status_key]
            item = QListWidgetItem()
            item.setData(
                _ROLE_ROW,
                _RowData(
                    doc_id=doc.id,
                    title=doc.title or doc.source_name or "（未命名）",
                    meta=self._meta_text(doc),
                    status=status_text,
                    tone=tone,
                    progress=self._progress_text(doc),
                ),
            )
            self._list.addItem(item)
        self._list.setUpdatesEnabled(True)

        has_rows = self._list.count() > 0
        self._list.setVisible(has_rows)
        self._empty.setVisible(not has_rows)
        # 空态只写事实：书架真空 vs 筛选无结果
        self._empty.set_icon_name("shelf" if self._total == 0 else "search")
        self._empty.set_title("书架还是空的" if self._total == 0 else "没有匹配的文档")
        self._update_stats()

    @staticmethod
    def _meta_text(doc: Document) -> str:
        """第二行：作者 · 年份 · 页数（§6.1）。缺字段就少一项，不补占位文字。"""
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
        self.selection_changed.emit(count)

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
