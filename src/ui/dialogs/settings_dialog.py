"""
设置窗口 —— 左侧分页导航 + 右侧内容（翻译引擎 / 阅读 / 外观 / 存储）。

配置从此不进侧栏：阅读区需要宽度，低频设置放独立窗口。
非模态，配置即改即存；「翻译引擎」页复用 SettingsPanel（主窗口持有其逻辑）。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.core.config import default_for
from src.ui.base.theme import SPACE_LG, SPACE_MD, SPACE_SM, theme_manager
from src.ui.panels.settings import SettingsPanel
from src.ui.services.config_store import ConfigStore

logger = logging.getLogger(__name__)

_NAV_WIDTH = 132


class _ReadingPage(QWidget):
    """阅读页：阅读连续性的开关。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = ConfigStore()

        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE_LG, SPACE_MD, SPACE_LG, SPACE_MD)
        layout.setSpacing(SPACE_MD)

        self._restore_session = QCheckBox("启动时恢复上次打开的文档")
        self._restore_session.setChecked(self._store.get_bool("restore_session"))
        self._restore_session.toggled.connect(
            lambda on: self._save("restore_session", bool(on))
        )
        layout.addWidget(self._restore_session)

        self._restore_page = QCheckBox("打开文档时回到上次读到的那一页")
        self._restore_page.setChecked(self._store.get_bool("restore_page"))
        self._restore_page.toggled.connect(
            lambda on: self._save("restore_page", bool(on))
        )
        layout.addWidget(self._restore_page)

        layout.addStretch(1)

    def _save(self, key: str, value: bool) -> None:
        store = ConfigStore()
        store.set(key, value)
        store.sync()

    def refresh_theme(self) -> None:
        return None


class _AppearancePage(QWidget):
    """外观页：亮/暗主题（立即生效，无需重启）。"""

    theme_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE_LG, SPACE_MD, SPACE_LG, SPACE_MD)
        layout.setSpacing(SPACE_MD)

        form = QFormLayout()
        form.setSpacing(SPACE_SM)
        self._theme = QComboBox()
        self._theme.addItem("亮色（Vellum）", "light")
        self._theme.addItem("暗色（Gilded Ink）", "dark")
        current = str(ConfigStore().get_str("theme") or default_for("theme"))
        self._theme.setCurrentIndex(0 if current != "dark" else 1)
        self._theme.currentIndexChanged.connect(self._on_theme_changed)
        form.addRow("主题", self._theme)
        layout.addLayout(form)
        layout.addStretch(1)

    def _on_theme_changed(self, _index: int) -> None:
        self.theme_requested.emit(str(self._theme.currentData()))

    def sync_from_theme(self) -> None:
        """主题被其它入口切换后回填下拉（不触发信号）。"""
        want = 1 if theme_manager.is_dark else 0
        if self._theme.currentIndex() != want:
            self._theme.blockSignals(True)
            self._theme.setCurrentIndex(want)
            self._theme.blockSignals(False)

    def refresh_theme(self) -> None:
        return None


class _StoragePage(QWidget):
    """存储页：数据位置 + 统计 + 重新导入 Zotero。"""

    zotero_reimport_requested = Signal()

    def __init__(self, library=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lib = library

        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACE_LG, SPACE_MD, SPACE_LG, SPACE_MD)
        layout.setSpacing(SPACE_MD)

        form = QFormLayout()
        form.setSpacing(SPACE_SM)
        self._data_path = self._path_label()
        self._library_path = self._path_label()
        form.addRow("数据目录", self._data_path)
        form.addRow("书架目录", self._library_path)
        layout.addLayout(form)

        self._stats = QLabel("—")
        self._stats.setWordWrap(True)
        layout.addWidget(self._stats)

        buttons = QHBoxLayout()
        buttons.setSpacing(SPACE_SM)
        self._open_data = QPushButton("打开数据目录")
        self._open_data.clicked.connect(lambda: self._open(self._data_dir()))
        self._open_library = QPushButton("打开书架目录")
        self._open_library.clicked.connect(lambda: self._open(self._book_dir()))
        buttons.addWidget(self._open_data)
        buttons.addWidget(self._open_library)
        layout.addLayout(buttons)

        self._zotero = QPushButton("从 Zotero 重新导入")
        self._zotero.setToolTip("扫描 Zotero 数据目录，把尚未登记进书架的 PDF 加进来")
        self._zotero.clicked.connect(self.zotero_reimport_requested)
        layout.addWidget(self._zotero)

        layout.addStretch(1)
        self.refresh_stats()

    # ── 内部 ────────────────────────────────────────────────

    @staticmethod
    def _path_label() -> QLabel:
        label = QLabel("")
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    @staticmethod
    def _data_dir() -> Path:
        from src.core.paths import app_data_dir

        return Path(app_data_dir())

    @staticmethod
    def _book_dir() -> Path:
        from src.core.paths import library_root

        return Path(library_root())

    def _open(self, path: Path) -> None:
        import subprocess

        try:
            path.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["explorer", str(path)])
        except Exception:  # noqa: BLE001 - 打开资源管理器失败不影响使用
            logger.debug("打开目录失败：%s", path, exc_info=True)

    def refresh_stats(self) -> None:
        self._data_path.setText(str(self._data_dir()))
        self._library_path.setText(str(self._book_dir()))
        if self._lib is None:
            self._stats.setText("书架未连接")
            return
        try:
            total = self._lib.documents.count()
            done = self._lib.count_translated_documents()
            self._stats.setText(f"书架共 {total} 篇文档，其中 {done} 篇有译文。")
        except Exception:  # noqa: BLE001 - 统计失败不应影响窗口
            self._stats.setText("统计读取失败")

    def refresh_theme(self) -> None:
        return None


class SettingsDialog(QDialog):
    """设置（分页）。"""

    def __init__(
        self,
        panel: SettingsPanel,
        library=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setModal(False)
        self.resize(760, 560)
        self._panel = panel

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self._nav = QListWidget()
        self._nav.setFixedWidth(_NAV_WIDTH)
        self._nav.setObjectName("settingsNav")
        row.addWidget(self._nav)

        self._stack = QStackedWidget()
        row.addWidget(self._stack, 1)

        self._appearance = _AppearancePage(self)
        self._appearance.theme_requested.connect(self.theme_requested)
        self._storage = _StoragePage(library, self)
        self._storage.zotero_reimport_requested.connect(self.zotero_reimport_requested)

        self._add_page("翻译引擎", panel)
        self._add_page("阅读", _ReadingPage(self))
        self._add_page("外观", self._appearance)
        self._add_page("存储", self._storage)

        self._nav.currentRowChanged.connect(self._stack.setCurrentIndex)
        self._nav.setCurrentRow(0)
        self._apply_theme()

        # 面板本来由主窗口持有并隐藏；进窗口后成为对话框的子控件
        panel.setVisible(True)

    # ── 事件信号（转给主窗口）────────────────────────────────
    theme_requested = Signal(str)
    zotero_reimport_requested = Signal()

    # ── 内部 ────────────────────────────────────────────────

    def _add_page(self, title: str, widget: QWidget) -> None:
        self._nav.addItem(title)
        self._stack.addWidget(widget)

    def _apply_theme(self) -> None:
        tp = theme_manager.palette
        self.setStyleSheet(
            "QDialog { background-color: " + tp.background.name() + "; }"
            "QListWidget#settingsNav {"
            "  background: transparent; border: none;"
            "  border-right: 1px solid " + tp.divider.name() + ";"
            "  padding: 6px 4px; outline: none; }"
            "QListWidget#settingsNav::item {"
            "  padding: 7px 10px; border-radius: 4px; color: "
            + tp.text_secondary.name() + "; }"
            "QListWidget#settingsNav::item:selected {"
            "  background: " + tp.surface_hover.name() + "; color: "
            + tp.text_primary.name() + "; }"
        )

    def refresh_theme(self) -> None:
        self._apply_theme()
        self._appearance.sync_from_theme()
        self._storage.refresh_stats()
        self._panel.refresh_theme()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._appearance.sync_from_theme()
        self._storage.refresh_stats()
