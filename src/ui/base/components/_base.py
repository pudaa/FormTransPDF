"""
组件库公共基座 —— 主题接入、重绘刷新、投影与图标辅助。

设计约束
--------
- 纯 PySide6，无第三方依赖；
- 只包原生控件，不自绘假控件（开关、复选框等仍用 QCheckBox/QToolButton）；
- 所有组件提供 refresh_theme()：主题切换后重建图标 / 重刷动态样式，
  页面只需调用 refresh_theme_tree(self) 即可整树刷新。
"""

from __future__ import annotations

from typing import Callable, Iterable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QWidget

from src.ui.base.theme import ThemeMode, ThemePalette, build_palette, build_stylesheet, theme_manager


def theme() -> ThemePalette:
    """当前主题色板。"""
    return theme_manager.palette


def icon_color(name: str = "accent") -> QColor:
    """语义色 → 具体颜色。图标颜色只允许从这里取，禁止硬编码。"""
    tp = theme_manager.palette
    return getattr(tp, name, tp.accent)


def _repolish(widget: QWidget) -> None:
    """动态属性变化后重新求值 QSS 选择器（不触发样式表重建）。"""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_flag(widget: QWidget, name: str, value: bool | str) -> None:
    """设置动态属性并重新 polish，让 QSS 的 [attr="..."] 立即生效。"""
    current = widget.property(name)
    if current == value:
        return
    widget.setProperty(name, value)
    _repolish(widget)


def make_shadow(widget: QWidget, level: int = 1) -> QGraphicsDropShadowEffect:
    """给浮层加层级投影。level 1=卡片 2=浮层 3=模态。

    文档应用的投影必须"轻"：大模糊、低透明度、**无纵向位移**，
    否则会变成网页卡片的悬浮感。这里用 0 位移 + 冷色透明，仅为区分层级。
    """
    from src.ui.base.theme import elevation

    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(12.0 + 8.0 * level)
    effect.setOffset(0.0, 1.0)
    effect.setColor(elevation(theme_manager.palette, level))
    return effect


def apply_theme(mode: ThemeMode | None = None) -> ThemePalette:
    """把当前主题应用到整个应用（palette + stylesheet），返回新色板。

    窗口在主题切换后调用它，然后 refresh_theme_tree(self)。
    """
    app = QApplication.instance()
    if mode is not None:
        theme_manager.set_mode(mode)
    pal = theme_manager.palette
    if app is not None:
        app.setPalette(build_palette(pal))
        app.setStyleSheet(build_stylesheet(pal))
    return pal


def refresh_theme_tree(root: QWidget) -> int:
    """递归调用 root 及其子控件里所有定义了 refresh_theme() 的控件。

    返回被刷新的控件数量（便于测试断言"页面确实刷新了"）。
    """
    count = 0
    for widget in _walk(root):
        fn = getattr(widget, "refresh_theme", None)
        if callable(fn):
            try:
                fn()
                count += 1
            except RuntimeError:
                # C++ 对象已销毁（布局重建时的孤儿控件）——跳过而不是拖垮界面
                continue
    return count


def _walk(root: QWidget) -> Iterable[QWidget]:
    yield root
    for child in root.findChildren(QWidget):
        yield child


class ThemedMixin:
    """给自定义组件补一个统一的 refresh_theme 入口。"""

    def refresh_theme(self) -> None:  # pragma: no cover - 由子类覆盖
        widget = self  # type: ignore[assignment]
        update = getattr(widget, "update", None)
        if callable(update):
            update()


def connect_theme_changed(handler: Callable[[], None]) -> None:
    """预留的统一主题信号入口。

    当前 ThemeManager 没有信号（保持公开 API 不变），页面切换主题时应显式调用
    apply_theme() + refresh_theme_tree()。此函数让后续给 ThemeManager 加信号时
    组件层无需改动。
    """
    _ = handler
