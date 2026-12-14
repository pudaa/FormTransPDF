"""
Divider —— 1px 细线分隔。

文档型界面用**细线**建立层次，而不是色块或间距翻倍。整个组件库只有这一种
分隔手段：横向 1px / 纵向 1px，颜色取自主题 hairline（暗色下自动提亮，
保证看得见）。

用法：
    Divider()                  # 横向，通栏
    Divider("vertical")        # 纵向（用于工具栏分组）
    Divider("horizontal", "strong")   # 强分隔（如页脚之上）
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QFrame, QSizePolicy

from src.ui.base.theme import theme_manager
from ._base import theme


class Divider(QFrame):
    """1px 分隔线。orientation: "horizontal" | "vertical"。"""

    def __init__(
        self,
        orientation: str = "horizontal",
        tone: str = "normal",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._orientation = "vertical" if orientation.startswith("v") else "horizontal"
        self._tone = tone
        self.setObjectName("dsDivider")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._sync_size()

    # ── 尺寸 ────────────────────────────────────────────────

    def _sync_size(self) -> None:
        """横线只占 1px 高，竖线只占 1px 宽 —— 不做"看起来像 1px"的 2px 边框。"""
        if self._orientation == "vertical":
            self.setFixedWidth(1)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        else:
            self.setFixedHeight(1)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_tone(self, tone: str) -> None:
        self._tone = tone
        self.update()

    # ── 主题 ────────────────────────────────────────────────

    def refresh_theme(self) -> None:
        self.update()

    def _line_color(self) -> QColor:
        from src.ui.base.theme import hairline

        tp = theme()
        strong = self._tone == "strong"
        color = hairline(tp, strong=strong)
        if self._tone == "subtle":
            color = QColor(color)
            color.setAlpha(140)
        return color

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event: QPaintEvent | None) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(self.rect(), self._line_color())
        painter.end()
