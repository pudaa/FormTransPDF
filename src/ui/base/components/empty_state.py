"""
EmptyState —— 空状态。

规则：**只给事实和下一步，不写解释文案**。
标题说清"这里为什么是空的"，一句话说明系统做了什么（可选），
再给一个真实的动作按钮（可选）。禁止出现"点击此处""请先…然后…"这类教学句。

用法：
    empty = EmptyState("shelf", "书架还是空的", "导入 PDF 后会在这里按阅读进度排列")
    empty.set_action(import_btn)
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from src.ui.base.icon_factory import svg_pixmap
from src.ui.base.theme import (
    ICON_XL, SPACE_LG, SPACE_MD, SPACE_SM, TYPE_BODY_LG, TYPE_META,
    WEIGHT_SEMIBOLD, create_body_font,
)
from ._base import theme


class EmptyState(QWidget):
    """图标 + 标题 + 一句话 + 可选动作。"""

    def __init__(
        self,
        icon_name: str = "document",
        title: str = "",
        text: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsEmptyState")
        self._icon_name = icon_name
        self._action: QWidget | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(SPACE_LG, SPACE_LG, SPACE_LG, SPACE_LG)
        root.setSpacing(SPACE_MD)
        root.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # 图标：单色、禁用色（空状态不该抢注意力）
        self._icon = QLabel(self)
        self._icon.setObjectName("dsEmptyIcon")
        self._icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignHCenter)

        self._title = QLabel(title, self)
        self._title.setObjectName("dsEmptyTitle")
        self._title.setFont(create_body_font(TYPE_BODY_LG, WEIGHT_SEMIBOLD))
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title.setVisible(bool(title))
        root.addWidget(self._title, 0, Qt.AlignmentFlag.AlignHCenter)

        self._text = QLabel(text, self)
        self._text.setObjectName("dsEmptyText")
        self._text.setFont(create_body_font(TYPE_META))
        self._text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._text.setWordWrap(True)
        self._text.setVisible(bool(text))
        root.addWidget(self._text, 0, Qt.AlignmentFlag.AlignHCenter)

        self._action_row = QVBoxLayout()
        self._action_row.setContentsMargins(0, SPACE_SM, 0, 0)
        self._action_row.setSpacing(0)
        self._action_row.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addLayout(self._action_row)

        self._apply_icon()

    # ── 公开 API ────────────────────────────────────────────

    def set_icon_name(self, name: str) -> None:
        self._icon_name = name
        self._apply_icon()

    def set_title(self, text: str) -> None:
        self._title.setText(text)
        self._title.setVisible(bool(text))

    def set_text(self, text: str) -> None:
        self._text.setText(text)
        self._text.setVisible(bool(text))

    def set_action(self, widget: QWidget | None) -> None:
        """挂一个真实动作（通常是 QPushButton#primaryBtn 或 ToolbarButton）。"""
        if self._action is not None:
            self._action_row.removeWidget(self._action)
            self._action.setParent(None)
        self._action = widget
        if widget is not None:
            self._action_row.addWidget(widget, 0, Qt.AlignmentFlag.AlignHCenter)

    # ── 内部 ────────────────────────────────────────────────

    def _apply_icon(self) -> None:
        # 空状态图标用禁用色：它是"占位"而不是"按钮"
        pixmap = svg_pixmap(self._icon_name, theme().text_disabled, ICON_XL)
        self._icon.setPixmap(pixmap)
        self._icon.setFixedSize(pixmap.size())

    # ── 主题 ────────────────────────────────────────────────

    def refresh_theme(self) -> None:
        self._apply_icon()
        self._title.setFont(create_body_font(TYPE_BODY_LG, WEIGHT_SEMIBOLD))
        self._text.setFont(create_body_font(TYPE_META))
