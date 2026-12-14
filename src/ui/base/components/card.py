"""
Card —— 细线卡片容器。

它是**布局容器**而不是"卡片组件"：只负责 1px 描边、6px 圆角、统一内距，
内容由调用方塞入任意原生控件。文档应用不要阴影堆叠，投影只在浮层用。

用法：
    card = Card()                    # 默认：surface 底 + 细线
    card.add_widget(title_label)
    card.add_layout(row)
    card.set_tone("sunken")          # 凹陷：输入区/代码块
    card.set_interactive(True)       # 可点击卡片：hover 时描边提亮
    card.clicked.connect(fn)         # 仅在 interactive 时可用
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QFrame, QLayout, QSizePolicy, QVBoxLayout, QWidget

from src.ui.base.theme import SPACE_LG, RADIUS_MD
from ._base import set_flag


class Card(QFrame):
    """细线卡片：1px 描边 + 6px 圆角 + 16px 内距。"""

    clicked = Signal()

    def __init__(
        self,
        parent: QWidget | None = None,
        padding: int = SPACE_LG,
        tone: str = "surface",
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsCard")
        self.setProperty("tone", tone)
        self.setProperty("hovered", False)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self._body = QVBoxLayout(self)
        self._body.setContentsMargins(padding, padding, padding, padding)
        self._body.setSpacing(RADIUS_MD)
        self._interactive = False

    # ── 内容 ────────────────────────────────────────────────

    @property
    def body(self) -> QVBoxLayout:
        """卡片内部布局，调用方可以直接摆控件。"""
        return self._body

    def add_widget(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self._body.addWidget(widget, stretch)
        return widget

    def add_layout(self, layout: QLayout, stretch: int = 0) -> QLayout:
        self._body.addLayout(layout, stretch)
        return layout

    def set_padding(self, padding: int) -> None:
        self._body.setContentsMargins(padding, padding, padding, padding)

    def set_spacing(self, spacing: int) -> None:
        self._body.setSpacing(spacing)

    # ── 风格 ────────────────────────────────────────────────

    def set_tone(self, tone: str) -> None:
        """surface（默认）| sunken（凹陷）| plain（无底无边，只做分组）。"""
        set_flag(self, "tone", tone)

    def set_interactive(self, interactive: bool = True) -> None:
        """可点击卡片：Enter/Leave 切 hovered 属性，点击发 clicked 信号。"""
        self._interactive = interactive
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if interactive
            else Qt.CursorShape.ArrowCursor
        )
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, interactive)
        if not interactive:
            set_flag(self, "hovered", False)

    def is_interactive(self) -> bool:
        return self._interactive

    # ── 事件 ────────────────────────────────────────────────

    def enterEvent(self, event) -> None:
        if self._interactive:
            set_flag(self, "hovered", True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._interactive:
            set_flag(self, "hovered", False)
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if (
            self._interactive
            and event is not None
            and event.button() == Qt.MouseButton.LeftButton
            and self.rect().contains(event.position().toPoint())
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def changeEvent(self, event) -> None:
        # 运行时切换主题：QSS 由 app 重建，这里保证动态属性仍然被求值
        if event is not None and event.type() == QEvent.Type.StyleChange:
            self.setProperty("hovered", self.property("hovered"))
        super().changeEvent(event)

    def refresh_theme(self) -> None:
        self.update()
