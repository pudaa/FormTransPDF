"""
书架页 —— 页头（标题 + 计数 + 导入）+ 书架主体。

F 型布局的第一横：页头给出"我在哪、有多少"；主体列表左侧是主键（标题），
右侧是扫读信息（状态、页数、进度）。页头只写事实，不写操作说明。
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from src.ui.base.components import SectionHeader, ToolbarButton, refresh_theme_tree
from src.ui.base.theme import SPACE_LG, SPACE_MD


class LibraryPage(QWidget):
    """书架页容器：主体由主窗口构建后注入（搜索与筛选在主体内）。"""

    import_requested = Signal()
    batch_requested = Signal()          # 批量翻译选中文档

    def __init__(
        self, body: QWidget, title: str = "书架", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE_LG, SPACE_MD, SPACE_LG, SPACE_MD)
        root.setSpacing(SPACE_MD)

        self._header = SectionHeader(title, "")
        self._batch_btn = ToolbarButton(
            "translate", "批量翻译", tooltip="翻译书架上选中的文档（可多选）"
        )
        self._batch_btn.setEnabled(False)
        self._batch_btn.clicked.connect(self.batch_requested)
        self._header.add_action(self._batch_btn)

        import_btn = ToolbarButton("import", "导入", tooltip="导入 PDF 到书架")
        import_btn.clicked.connect(self.import_requested)
        self._header.add_action(import_btn)

        root.addWidget(self._header)
        root.addWidget(body, 1)

    def set_caption(self, text: str) -> None:
        self._header.set_caption(text)

    def set_title(self, text: str) -> None:
        self._header.set_title(text)

    def header(self) -> SectionHeader:
        return self._header

    def set_batch_enabled(self, enabled: bool) -> None:
        """有选中项时批量翻译才可用（避免点了没反应）。"""
        has = getattr(self, "_batch_btn", None)
        if has is not None:
            has.setEnabled(bool(enabled))

    def refresh_theme(self) -> None:
        refresh_theme_tree(self)
