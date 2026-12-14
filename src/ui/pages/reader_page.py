"""
阅读器页 —— 标签行 + PDF 视口（视口由主窗口创建后注入）。

页面本身不持有业务状态：文档、视图模式、粗糙翻译都仍由主窗口管理，
这里只负责把阅读相关的东西摆成一页，便于主窗口用 QStackedWidget 切换。
"""

from __future__ import annotations

from PySide6.QtWidgets import QVBoxLayout, QWidget


class ReaderPage(QWidget):
    """阅读器页容器。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(0, 0, 0, 0)
        self._root.setSpacing(0)

    def attach(self, widget: QWidget, stretch: int = 0) -> None:
        """把标签行 / 视口加进页面（按调用顺序纵向排列）。"""
        self._root.addWidget(widget, stretch)

    def body_layout(self) -> QVBoxLayout:
        """页面纵向布局 —— 主窗口重建视口时用它替换。"""
        return self._root
