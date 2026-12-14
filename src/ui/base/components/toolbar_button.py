"""
ToolbarButton —— 工具栏图标按钮（图标 / 图标+文字，含 hover 与 checked）。

文档应用的工具栏要"密而不挤"：26~28px 高、3px 圆角、无边框，hover 才出现
浅底。图标颜色随状态变化（secondary → hover 提亮、checked 用强调色），
禁用态交给 icon_factory 的 Disabled 变体。

用法：
    ToolbarButton("shelf", "书架")
    ToolbarButton("star", role="accent", checkable=True)
    ToolbarButton("translate", "翻译", role="primary")   # 实心强调底上用
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QToolButton, QWidget

from src.ui.base.icon_factory import svg_icon
from src.ui.base.theme import (
    ICON_SM,
    WEIGHT_MEDIUM,
    _contrast_text,
    create_body_font,
)
from ._base import set_flag, theme

ROLES = ("secondary", "accent", "primary")


class ToolbarButton(QToolButton):
    """工具栏按钮：图标必填，文字可选；role 决定图标取哪一档语义色。"""

    def __init__(
        self,
        icon_name: str,
        text: str = "",
        size: int = ICON_SM,
        checkable: bool = False,
        tooltip: str = "",
        role: str = "secondary",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsToolbarBtn")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setCheckable(checkable)
        self.setIconSize(QSize(size, size))
        self.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            if text
            else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._icon_name = icon_name
        self._icon_size = size
        self._role = role if role in ROLES else "secondary"
        self._hovered = False
        # 供 QSS 选择器使用（[role="primary"] 走实心强调底）
        self.setProperty("role", self._role)

        if text:
            self.setText(text)
            self.setFont(create_body_font(size=9, weight=WEIGHT_MEDIUM))
        if tooltip:
            self.setToolTip(tooltip)

        self._sync_icon()

    # ── 公开 API ────────────────────────────────────────────

    def set_icon_name(self, name: str) -> None:
        if name != self._icon_name:
            self._icon_name = name
            self._sync_icon()

    def set_role(self, role: str) -> None:
        self._role = role if role in ROLES else "secondary"
        set_flag(self, "role", self._role)
        self._sync_icon()

    def refresh_theme(self) -> None:
        self._sync_icon()

    # ── 内部 ────────────────────────────────────────────────

    def icon_color(self) -> QColor:
        """按「禁用 > checked > hover > 常态」决定图标颜色。"""
        tp = theme()
        if not self.isEnabled():
            return tp.text_disabled
        if self._role == "primary":
            # 实心强调底上的按钮：图标永远用对比色
            base = tp.accent_press if self.isChecked() else tp.accent
            return _contrast_text(base)
        if self.isChecked():
            return tp.accent_press
        if self._hovered:
            return tp.text_primary if self._role == "secondary" else tp.accent_hover
        return tp.text_secondary if self._role == "secondary" else tp.accent

    def _sync_icon(self) -> None:
        self.setIcon(svg_icon(self._icon_name, self.icon_color(), self._icon_size))

    # ── 事件 ────────────────────────────────────────────────

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._sync_icon()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._sync_icon()
        super().leaveEvent(event)

    def setChecked(self, checked: bool) -> None:  # noqa: N802 - Qt 命名
        super().setChecked(checked)
        self._sync_icon()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange:
            self._sync_icon()
        super().changeEvent(event)
