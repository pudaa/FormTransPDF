"""
SearchField —— 搜索输入框（放大镜 + 原生 QLineEdit + 清除按钮）。

为什么自己套壳而不是用 setClearButtonEnabled：原生清除按钮的图标来自平台主题，
在我们的配色下会突兀，也没法按主题换色。这里用原生 QLineEdit + 自绘外框，
内部完全原生（输入、选中、快捷键都不改）。

用法：
    field = SearchField("搜索标题或作者")
    field.text_changed.connect(on_search)
    field.submitted.connect(on_enter)
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QToolButton, QWidget

from src.ui.base.icon_factory import svg_icon, svg_pixmap
from src.ui.base.theme import ICON_SM, ICON_XS, SPACE_SM, SPACE_XS
from ._base import set_flag, theme


class SearchField(QFrame):
    """带图标的搜索框；失焦/聚焦切换描边（QSS 的 [focused] 动态属性）。"""

    text_changed = Signal(str)
    submitted = Signal(str)
    cleared = Signal()

    def __init__(
        self, placeholder: str = "搜索", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsSearchField")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setProperty("focused", "false")

        row = QHBoxLayout(self)
        row.setContentsMargins(SPACE_SM, SPACE_XS, SPACE_XS, SPACE_XS)
        row.setSpacing(SPACE_XS)

        self._icon = QLabel(self)
        self._icon.setObjectName("dsSearchIcon")
        self._icon.setStyleSheet("background: transparent;")
        row.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self._input = QLineEdit(self)
        self._input.setObjectName("dsSearchInput")
        self._input.setFrame(False)
        self._input.setClearButtonEnabled(False)
        self._input.setPlaceholderText(placeholder)
        self._input.textChanged.connect(self._on_text_changed)
        self._input.returnPressed.connect(self._on_return)
        self._input.installEventFilter(self)
        row.addWidget(self._input, 1)

        self._clear_btn = QToolButton(self)
        self._clear_btn.setObjectName("dsSearchClear")
        self._clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._clear_btn.setIconSize(QSize(ICON_XS, ICON_XS))
        self._clear_btn.setFixedSize(QSize(18, 18))
        self._clear_btn.setVisible(False)
        self._clear_btn.clicked.connect(self.clear)
        row.addWidget(self._clear_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._sync_icons()

    # ── 公开 API ────────────────────────────────────────────

    def text(self) -> str:
        return self._input.text()

    def set_text(self, text: str) -> None:
        self._input.setText(text)

    def clear(self) -> None:
        if not self._input.text():
            return
        self._input.clear()
        self.cleared.emit()

    def set_placeholder(self, text: str) -> None:
        self._input.setPlaceholderText(text)

    def focus_input(self) -> None:
        self._input.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def refresh_theme(self) -> None:
        self._sync_icons()

    # ── 内部 ────────────────────────────────────────────────

    def _sync_icons(self) -> None:
        tp = theme()
        self._icon.setPixmap(svg_pixmap("search", tp.text_secondary, ICON_SM))
        self._clear_btn.setIcon(svg_icon("close", tp.text_secondary, ICON_XS))

    def _on_text_changed(self, text: str) -> None:
        self._clear_btn.setVisible(bool(text))
        self.text_changed.emit(text)

    def _on_return(self) -> None:
        self.submitted.emit(self._input.text())

    def eventFilter(self, watched, event) -> bool:
        if watched is self._input:
            if event.type() == QEvent.Type.FocusIn:
                set_flag(self, "focused", "true")
            elif event.type() == QEvent.Type.FocusOut:
                set_flag(self, "focused", "false")
        return super().eventFilter(watched, event)
