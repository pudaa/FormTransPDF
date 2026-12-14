"""
StatusBadge —— 语义状态徽标（胶囊 + 6px 圆点 + 文字）。

为什么要有圆点：文档列表里状态是**扫读**信息（已译 / 未译 / 排队中），
纯文字颜色在密集列表里几乎不可辨；一个 6px 的圆点能让状态在余光里就被区分，
而胶囊底只用到语义色的 16% 洗色，不会在版面上形成色块噪声。

用法：
    StatusBadge("已译", "success")
    StatusBadge("排队中", "warning")
    StatusBadge("未译", "neutral")
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QWidget

from src.ui.base.theme import SPACE_MD, SPACE_XS, TYPE_MICRO, WEIGHT_MEDIUM, create_body_font
from ._base import set_flag, theme

# 语义档位 —— 与 theme.ThemePalette 的语义色一一对应
TONES = ("neutral", "accent", "success", "warning", "error", "info")


class _Dot(QWidget):
    """6px 语义圆点。纯装饰（不承载交互），颜色随 tone 变化。"""

    def __init__(self, tone: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._tone = tone
        self.setFixedSize(QSize(6, 6))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_tone(self, tone: str) -> None:
        self._tone = tone
        self.update()

    def tone_color(self) -> QColor:
        tp = theme()
        mapping = {
            "accent": tp.accent,
            "success": tp.success,
            "warning": tp.warning,
            "error": tp.error,
            "info": tp.info,
            "neutral": tp.text_secondary,
        }
        return mapping.get(self._tone, tp.text_secondary)

    def paintEvent(self, event: QPaintEvent | None) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.tone_color())
        painter.drawEllipse(0, 0, 6, 6)
        painter.end()


class StatusBadge(QWidget):
    """语义状态徽标。tone ∈ TONES。"""

    def __init__(
        self,
        text: str = "",
        tone: str = "neutral",
        parent: QWidget | None = None,
        show_dot: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsBadge")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        tone = tone if tone in TONES else "neutral"
        self.setProperty("tone", tone)

        row = QHBoxLayout(self)
        row.setContentsMargins(SPACE_MD, 2, SPACE_MD, 2)
        row.setSpacing(SPACE_XS)

        self._dot = _Dot(tone, self)
        self._dot.setVisible(show_dot)
        row.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self._label = QLabel(text, self)
        self._label.setObjectName("dsBadgeText")
        self._label.setFont(create_body_font(TYPE_MICRO, WEIGHT_MEDIUM))
        row.addWidget(self._label, 0, Qt.AlignmentFlag.AlignVCenter)

    # ── 公开 API ────────────────────────────────────────────

    def set_text(self, text: str) -> None:
        self._label.setText(text)

    def text(self) -> str:
        return self._label.text()

    def set_tone(self, tone: str) -> None:
        tone = tone if tone in TONES else "neutral"
        self._dot.set_tone(tone)
        set_flag(self, "tone", tone)

    def tone(self) -> str:
        return str(self.property("tone") or "neutral")

    def set_dot_visible(self, visible: bool) -> None:
        self._dot.setVisible(visible)

    # ── 主题 ────────────────────────────────────────────────

    def refresh_theme(self) -> None:
        self._label.setFont(create_body_font(TYPE_MICRO, WEIGHT_MEDIUM))
        self._dot.update()
        set_flag(self, "tone", self.tone())

