"""
Switch — 自定义开关组件（已适配 FormTransPDF 主题）。

开：强调色轨道（签章位，表示「这个开关正让产品做事」）；
关：下沉井底 + 1px 描边，不用大块灰；滑块白，两套主题下都清晰。
颜色实时取自 theme_manager，主题切换后调用 refresh_theme() 重绘。
"""

from __future__ import annotations

from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QWidget

from src.ui.base.theme import HAIRLINE, MOTION_BASE, theme_manager

# 滑块恒为白：落在金色轨道上仍要看得见，不随主题转暗
_KNOB_COLOR = QColor(255, 255, 255)


class Switch(QWidget):
    """自定义开关组件。"""

    toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None,
                 width: int = 36, height: int = 20) -> None:
        super().__init__(parent)
        self.setFixedSize(width, height)
        self._checked = False
        self._hovered = False
        self._slider_position = self._off_position()
        self.setMouseTracking(True)

        self._anim = QPropertyAnimation(self, b"slider_position")
        self._anim.setDuration(MOTION_BASE)   # 动效上限 200ms
        self._anim.setEasingCurve(QEasingCurve.Type.InOutCubic)

    # ── slider_position 属性（由动画驱动）───────────────────

    def _slider_size(self) -> int:
        return self.height() - 8

    def _off_position(self) -> int:
        margin = (self.height() - self._slider_size()) / 2.0
        return int(margin)

    def _on_position(self) -> int:
        return self.width() - self._slider_size() - self._off_position()

    def _get_slider_position(self) -> float:
        return self._slider_position

    def _set_slider_position(self, pos: float) -> None:
        self._slider_position = pos
        self.update()

    slider_position = Property(float, _get_slider_position, _set_slider_position)

    # ── 状态 ──────────────────────────────────────────────

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool) -> None:
        if self._checked == checked:
            return
        self._checked = checked
        self._animate_to(checked)
        self.toggled.emit(checked)

    def toggle(self) -> None:
        self.setChecked(not self._checked)

    def _animate_to(self, checked: bool) -> None:
        end = self._on_position() if checked else self._off_position()
        self._anim.stop()
        self._anim.setStartValue(self._slider_position)
        self._anim.setEndValue(end)
        self._anim.start()

    # ── 主题 / 事件 ───────────────────────────────────────

    def refresh_theme(self) -> None:
        """主题切换后重绘。"""
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        tp = theme_manager.palette

        # 轨道：开=强调色（签章位）；关=下沉井底 + 1px 描边；禁用=细线弱化
        if not self.isEnabled():
            track, border = tp.divider, tp.divider
        elif self._checked:
            track, border = (tp.accent_hover if self._hovered else tp.accent), None
        else:
            track, border = tp.surface_sunken, tp.outline_strong

        radius = (self.height() - HAIRLINE) / 2.0
        painter.setBrush(track)
        if border is None:
            painter.setPen(Qt.PenStyle.NoPen)
        else:
            painter.setPen(QPen(border, HAIRLINE))
        painter.drawRoundedRect(
            0, 0, self.width() - 1, self.height() - 1, radius, radius
        )

        # 滑块：白底；关态轨道很浅，必须给 1px 描边否则滑块看不见
        size = self._slider_size()
        y = (self.height() - size) / 2.0
        if self._checked:
            painter.setPen(Qt.PenStyle.NoPen)
        else:
            painter.setPen(QPen(tp.outline_strong, HAIRLINE))
        painter.setBrush(_KNOB_COLOR)
        painter.drawEllipse(int(self._slider_position), int(y), size, size)
        painter.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.toggle()
        else:
            super().mousePressEvent(event)