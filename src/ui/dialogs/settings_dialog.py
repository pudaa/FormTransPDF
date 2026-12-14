"""
设置窗口 —— 承载 SettingsPanel 的独立对话框。

配置从此不进侧栏：阅读区需要宽度，低频配置放弹出窗口里。
非模态：调参数时不必关掉阅读器；配置本身是即改即存的。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QVBoxLayout, QWidget

from src.ui.base.theme import theme_manager
from src.ui.panels.settings import SettingsPanel


class SettingsDialog(QDialog):
    """设置（当前只有翻译配置页，后续按 Phase 2 增加阅读/外观/存储页）。"""

    def __init__(self, panel: SettingsPanel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setModal(False)
        self.setMinimumWidth(460)
        self.resize(480, 600)
        self._panel = panel

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(panel)
        self._apply_theme()

    def _apply_theme(self) -> None:
        tp = theme_manager.palette
        self.setStyleSheet(
            "QDialog { background-color: " + tp.background.name() + "; }"
        )

    def refresh_theme(self) -> None:
        self._apply_theme()
        self._panel.refresh_theme()
