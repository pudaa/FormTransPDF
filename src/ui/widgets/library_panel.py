"""
书架面板 —— 文档库列表（QStyledItemDelegate 自绘，449 行不建控件）。

为什么用 delegate：早先每行塞一个 QWidget + StatusBadge（约 6 个控件/行），
449 行 ≈ 2700 个控件，构造要 1.4s、输入搜索卡顿。改成纯绘制后是毫秒级。

视觉约定（全部取自设计系统，不自造样式）：
- 搜索用 SearchField；空状态用 EmptyState；
- 行内两级信息：标题（中等字重）+ 状态徽标（6px 圆点 + 胶囊）+ 次要信息；
- 行间 1px 细线、hover 浅底、选中用面板色，不加边框块。

公开接口与旧实现一致，主窗口无需改动：
    refresh() / refresh_theme() / find_by_hash(...) / 三个信号
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from src.core.library import STATUS_DONE, STATUS_FAILED, STATUS_RUNNING, Library
from src.ui.base.components import EmptyState, SearchField, refresh_theme_tree
from src.ui.base.theme import (
    RADIUS_PILL,
    RADIUS_SM,
    ROW_HEIGHT_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XS,
    TYPE_BODY_LG,
    TYPE_META,
    WEIGHT_MEDIUM,
    WEIGHT_REGULAR,
    alpha,
    create_body_font,
    hairline,
)
from src.ui.base.components import theme

logger = logging.getLogger(__name__)

_ROLE_DOCID = Qt.ItemDataRole.UserRole
_ROLE_TITLE = Qt.ItemDataRole.UserRole + 1
_ROLE_META = Qt.ItemDataRole.UserRole + 2
_ROLE_STATUS = Qt.ItemDataRole.UserRole + 3
_ROLE_TONE = Qt.ItemDataRole.UserRole + 4

_PAD_X = SPACE_SM
_PAD_Y = SPACE_SM

# 状态 → (文案, 语义档)
_STATUS_TEXT = {
    "none": ("未译", "neutral"),
    STATUS_RUNNING: ("翻译中", "accent"),
    STATUS_DONE: ("已译", "success"),
    STATUS_FAILED: ("失败", "error"),
}

_FILTER_OPTIONS = (("全部", None), ("未译", "none"), ("已译", STATUS_DONE))


@dataclass
class LibraryEntry:
    """列表项对应的文档摘要（供主窗口做复用检测等）。"""

    doc_id: int
    display_name: str
    dual_pdf: Path | None = None
    mono_pdf: Path | None = None
    source_path: str = ""


def _tone_color(tone: str):
    tp = theme()
    return {
        "success": tp.success,
        "warning": tp.warning,
        "error": tp.error,
        "accent": tp.accent,
        "neutral": tp.text_secondary,
    }.get(tone, tp.text_secondary)


class _ShelfDelegate(QStyledItemDelegate):
    """书本行：标题（省略）+ 状态徽标 + 次要信息 + 底部细线。"""

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt 命名
        # 行高统一取设计令牌（美术规范：书架行 56），不在组件里另立一个数
        return QSize(0, ROW_HEIGHT_LG)

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802
        tp = theme()
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        rect = option.rect
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)
        if selected or hovered:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tp.surface_hover if hovered else tp.surface)
            painter.drawRoundedRect(rect.adjusted(2, 1, -2, -1), RADIUS_SM, RADIUS_SM)

        inner = rect.adjusted(_PAD_X, _PAD_Y, -_PAD_X, -_PAD_Y)
        title = str(index.data(_ROLE_TITLE) or "")
        meta = str(index.data(_ROLE_META) or "")
        status = str(index.data(_ROLE_STATUS) or "")

        title_font = create_body_font(TYPE_BODY_LG, WEIGHT_MEDIUM)
        title_fm = QFontMetrics(title_font)
        painter.setFont(title_font)
        painter.setPen(tp.text_primary)
        title_rect = QRect(inner.left(), inner.top(), inner.width(), title_fm.height())
        painter.drawText(
            title_rect,
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title_fm.elidedText(title, Qt.TextElideMode.ElideRight, title_rect.width()),
        )

        meta_font = create_body_font(TYPE_META, WEIGHT_REGULAR)
        fm = QFontMetrics(meta_font)
        painter.setFont(meta_font)
        badge_h = fm.height() + 2
        badge_y = inner.bottom() - badge_h
        badge_w = fm.horizontalAdvance(status) + SPACE_MD * 2 + 10
        badge_rect = QRect(inner.left(), badge_y, badge_w, badge_h)

        tone = _tone_color(str(index.data(_ROLE_TONE) or "neutral"))
        # 胶囊：淡色底 + 同色淡描边，暗色主题下也能看出边界
        painter.setPen(alpha(tone, 0.28))
        painter.setBrush(alpha(tone, 0.18))
        painter.drawRoundedRect(badge_rect, RADIUS_PILL, RADIUS_PILL)

        painter.setBrush(tone)
        painter.drawEllipse(badge_rect.left() + SPACE_SM, badge_rect.center().y() - 3, 6, 6)
        painter.setPen(tone)
        painter.drawText(
            badge_rect.adjusted(SPACE_SM + 6 + SPACE_XS, 0, -SPACE_SM, 0),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            status,
        )

        if meta:
            meta_rect = QRect(
                badge_rect.right() + SPACE_SM,
                badge_y,
                max(0, inner.right() - badge_rect.right() - SPACE_SM),
                badge_h,
            )
            painter.setPen(tp.text_secondary)
            painter.drawText(
                meta_rect,
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                fm.elidedText(meta, Qt.TextElideMode.ElideRight, meta_rect.width()),
            )

        painter.setPen(hairline(tp))
        painter.drawLine(inner.left(), rect.bottom(), inner.right(), rect.bottom())
        painter.restore()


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
        self._status_filter: str | None = None

        # 搜索防抖：449 行没必要每敲一个字都重建
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)

        self._build_ui()
        self.refresh()

    # ── UI ─────────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, SPACE_XS, 0, 0)
        root.setSpacing(SPACE_SM)

        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(SPACE_XS)
        self._search = SearchField("搜索标题或作者")
        self._search.text_changed.connect(self._on_search_changed)
        bar.addWidget(self._search, 1)

        self._filter = QComboBox()
        for label, value in _FILTER_OPTIONS:
            self._filter.addItem(label, value)
        self._filter.setFixedWidth(76)
        self._filter.currentIndexChanged.connect(self._on_filter_changed)
        bar.addWidget(self._filter)
        root.addLayout(bar)

        self._list = QListWidget()
        self._list.setObjectName("dsShelfList")
        self._list.setItemDelegate(_ShelfDelegate(self._list))
        # 支持 Ctrl/Shift 多选：批量翻译要用
        self._list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._list.setUniformItemSizes(True)     # 行高固定 → 列表可做快速定位
        self._list.setStyleSheet("QListWidget#dsShelfList { border: none; }")
        self._list.itemDoubleClicked.connect(self._on_item_activated)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        self._list.itemSelectionChanged.connect(
            lambda: self.selection_changed.emit(len(self.selected_doc_ids()))
        )
        root.addWidget(self._list, 1)

        self._empty = EmptyState(
            "shelf", "书架还是空的", "拖入 PDF，或点击工具栏的打开按钮"
        )
        self._empty.setVisible(False)
        root.addWidget(self._empty, 1)

    # ── 数据 ───────────────────────────────────────────────

    def refresh(self) -> None:
        """重新查询文档库并重建列表（一次索引扫描 + 一次 SQL，不扫目录）。"""
        docs = self._lib.documents.list(
            query=self._query, status=self._status_filter, sort="recent", limit=500
        )
        done_ids = self._lib.translations.doc_ids_with_output()

        self._list.setUpdatesEnabled(False)
        self._list.clear()
        for doc in docs:
            status_key = STATUS_DONE if doc.id in done_ids else doc.status
            if status_key not in _STATUS_TEXT:
                status_key = "none"
            status_text, tone = _STATUS_TEXT[status_key]

            bits = []
            if doc.page_count:
                bits.append(f"{doc.page_count} 页")
            if doc.last_page:
                bits.append(f"读到第 {doc.last_page + 1} 页")
            if doc.source_missing:
                bits.append("源文件丢失")
            if doc.status == STATUS_FAILED:
                bits.append("上次翻译失败")

            item = QListWidgetItem()
            item.setData(_ROLE_DOCID, doc.id)
            item.setData(_ROLE_TITLE, doc.title or doc.source_name or "（未命名）")
            item.setData(_ROLE_META, " · ".join(bits))
            item.setData(_ROLE_STATUS, status_text)
            item.setData(_ROLE_TONE, tone)
            item.setToolTip(str(item.data(_ROLE_TITLE)))
            self._list.addItem(item)
        self._list.setUpdatesEnabled(True)

        has_any = self._list.count() > 0
        self._list.setVisible(has_any)
        self._empty.setVisible(not has_any)

    def refresh_theme(self) -> None:
        refresh_theme_tree(self)
        self._list.viewport().update()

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

    def _on_filter_changed(self, _index: int) -> None:
        self._status_filter = self._filter.currentData()
        self.refresh()

    def _doc_id_at(self, item: QListWidgetItem | None) -> int:
        if item is None:
            return 0
        return int(item.data(_ROLE_DOCID) or 0)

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

        menu = QMenu(self)
        act_open = menu.addAction("打开")
        act_reveal = menu.addAction("在文件夹中显示")
        act_reveal.setEnabled(bool(doc.source_path))
        menu.addSeparator()
        act_delete = menu.addAction("移入回收站")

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
