"""
书架面板 —— 文档库的列表视图（替代旧的 output 目录扫描面板）。

职责：把 documents 表渲染成可读列表，并把用户动作翻译成信号交给主窗口；
本面板不直接打开 PDF、不碰 viewer。

公开接口刻意与旧 HistoryPanel 对齐，便于主窗口平滑切换：
    refresh() / refresh_theme() / find_by_hash(...) / 三个信号
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from src.core.library import STATUS_DONE, STATUS_FAILED, STATUS_RUNNING, Library
from src.ui.base.theme import theme_manager

logger = logging.getLogger(__name__)

_ROLE_DOC_ID = Qt.ItemDataRole.UserRole

_STATUS_TEXT = {
    "none": "未译",
    STATUS_RUNNING: "翻译中",
    STATUS_DONE: "已译",
    STATUS_FAILED: "失败",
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


class _RowWidget(QWidget):
    """单行：标题 + 次要信息（状态/页数/进度），避免用字符符号当图标。"""

    def __init__(self, title: str, meta: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        tp = theme_manager.palette
        layout = QVBoxLayout(self)
        layout.setContentsMargins(2, 3, 2, 3)
        layout.setSpacing(1)

        self._full_title = title
        self._title = QLabel(title)
        self._title.setStyleSheet(
            f"color: {tp.text_primary.name()}; background: transparent; font-size: 10pt;"
        )
        self._title.setTextFormat(Qt.TextFormat.PlainText)
        self._title.setToolTip(title)   # 完整标题走 hover，列表里用省略号
        layout.addWidget(self._title)

        self._meta = QLabel(meta)
        self._meta.setStyleSheet(
            f"color: {tp.text_secondary.name()}; background: transparent; font-size: 9pt;"
        )
        layout.addWidget(self._meta)
        self._elide(220)   # 构造时先按侧栏典型宽度省略一次，布局后会再按实际宽度刷新

    def _elide(self, avail: int) -> None:
        fm = self._title.fontMetrics()
        self._title.setText(
            fm.elidedText(self._full_title, Qt.TextElideMode.ElideRight, max(48, avail))
        )

    def resizeEvent(self, event) -> None:
        """标题超宽时用省略号，避免半截汉字被硬裁。"""
        super().resizeEvent(event)
        self._elide(self.width() - 6)


class LibraryPanel(QWidget):
    """书架：读 documents 表，双击打开，右键移入回收站。"""

    result_selected = Signal(int)        # doc_id
    rough_selected = Signal(int)         # doc_id（仅有粗译缓存的文档也走同一入口）
    about_to_delete = Signal(int)        # doc_id（删除前先释放 viewer 句柄）

    def __init__(self, library: Library, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lib = library
        self._query = ""
        self._status_filter: str | None = None
        self._build_ui()
        self.refresh()

    # ── UI ─────────────────────────────────────────────────

    def _build_ui(self) -> None:
        tp = theme_manager.palette
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索标题或作者")
        self._search.setClearButtonEnabled(True)
        self._search.textChanged.connect(self._on_search_changed)
        bar.addWidget(self._search, 1)

        self._filter = QComboBox()
        for label, value in _FILTER_OPTIONS:
            self._filter.addItem(label, value)
        self._filter.currentIndexChanged.connect(self._on_filter_changed)
        bar.addWidget(self._filter)
        root.addLayout(bar)

        self._list = QListWidget()
        self._list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._list.setStyleSheet(
            f"QListWidget {{ background: {tp.background.name()}; border: none;"
            " outline: none; }"
            f"QListWidget::item {{ border-bottom: 1px solid {tp.divider.name()}; }}"
            f"QListWidget::item:selected {{ background: {tp.canvas.name()}; }}"
        )
        self._list.itemDoubleClicked.connect(self._on_item_activated)
        self._list.customContextMenuRequested.connect(self._on_context_menu)
        root.addWidget(self._list, 1)

        self._empty = QLabel("书架还是空的 — 拖入 PDF 或点击「选择」")
        self._empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty.setWordWrap(True)
        self._empty.setStyleSheet(
            f"color: {tp.text_secondary.name()}; background: transparent;"
            " font-size: 9pt; padding: 12px;"
        )
        root.addWidget(self._empty)

    # ── 数据 ───────────────────────────────────────────────

    def refresh(self) -> None:
        """重新查询文档库并重建列表（一次索引扫描，不扫目录）。"""
        docs = self._lib.documents.list(
            query=self._query, status=self._status_filter, sort="recent", limit=500
        )
        self._list.clear()
        for doc in docs:
            artifacts = self._lib.translations.scan_artifacts(doc.id)
            has_result = "dual" in artifacts or "mono" in artifacts
            if has_result and doc.status != STATUS_DONE:
                status_text = _STATUS_TEXT[STATUS_DONE]
            else:
                status_text = _STATUS_TEXT.get(doc.status, doc.status)

            bits = [status_text]
            if doc.page_count:
                bits.append(f"{doc.page_count} 页")
            if doc.last_page:
                bits.append(f"读到第 {doc.last_page + 1} 页")
            if doc.source_missing:
                bits.append("源文件丢失")

            item = QListWidgetItem()
            item.setData(_ROLE_DOC_ID, doc.id)
            widget = _RowWidget(doc.title or doc.source_name or "（未命名）", " · ".join(bits))
            item.setSizeHint(widget.sizeHint())
            self._list.addItem(item)
            self._list.setItemWidget(item, widget)

        has_any = self._list.count() > 0
        self._list.setVisible(has_any)
        self._empty.setVisible(not has_any)

    def refresh_theme(self) -> None:
        self._build_ui_refresh()

    def _build_ui_refresh(self) -> None:
        """主题切换：重建内部样式与行样式（列表内容一起刷新）。"""
        tp = theme_manager.palette
        self._list.setStyleSheet(
            f"QListWidget {{ background: {tp.background.name()}; border: none;"
            " outline: none; }"
            f"QListWidget::item {{ border-bottom: 1px solid {tp.divider.name()}; }}"
            f"QListWidget::item:selected {{ background: {tp.canvas.name()}; }}"
        )
        self._empty.setStyleSheet(
            f"color: {tp.text_secondary.name()}; background: transparent;"
            " font-size: 9pt; padding: 12px;"
        )
        self.refresh()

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
        self.refresh()

    def _on_filter_changed(self, _index: int) -> None:
        self._status_filter = self._filter.currentData()
        self.refresh()

    def _doc_id_at(self, item: QListWidgetItem | None) -> int:
        if item is None:
            return 0
        return int(item.data(_ROLE_DOC_ID) or 0)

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
