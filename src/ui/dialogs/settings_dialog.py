"""
设置窗口 —— 左侧分组导航 + 右侧表单（翻译引擎 / 阅读 / 外观 / 存储）。

配置从此不进侧栏：阅读区需要宽度，低频设置放独立窗口。
非模态，配置即改即存；「翻译引擎」页复用 SettingsPanel（主窗口持有其逻辑）。

视觉规范见 docs/ART_DIRECTION.md §6.9 / §7.3：
左导航 200（竖排 TYPE_BODY/500，行高 32，选中 accent_soft + 左缘 2px 金条）、
右表单区 surface 内距 24、分组标题 TYPE_SUBTITLE/500 + 下 1px 线、
表单行高 32 / 标签列 160、危险区 1px error 边 + error_muted 底。
颜色与尺寸全部取自 theme 令牌，本文件只拼结构。
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from PySide6.QtCore import QSize, QStandardPaths, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from src.core.config import default_for
from src.ui.base.components import Divider, set_flag
from src.ui.base.icon_factory import svg_icon, svg_pixmap
from src.ui.base.theme import (
    CONTROL_HEIGHT_SM,
    HAIRLINE,
    ICON_MD,
    ICON_SM,
    RADIUS_MD,
    RADIUS_SM,
    ROW_HEIGHT_SM,
    SPACE_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XL,
    SPACE_XS,
    SPACE_XXS,
    SPACE_XXL,
    TOOLBAR_HEIGHT,
    TYPE_BODY,
    TYPE_META,
    TYPE_SUBTITLE,
    TYPE_TITLE,
    WEIGHT_MEDIUM,
    WEIGHT_SEMIBOLD,
    _contrast_text,
    create_mono_font,
    rgba,
    theme_manager,
)
from src.ui.panels.settings import (
    FORM_LABEL_WIDTH,
    SettingsPanel,
    action_row,
    form_group,
    form_row,
    indent_row,
    toggle_row,
)
from src.ui.services.config_store import ConfigStore

logger = logging.getLogger(__name__)

_NAV_WIDTH = 200        # 左分组导航宽（§6.9）
_SELECT_BAR = 2         # 选中左缘金条：规范唯一允许的 2px 线（§6.2）
_CHECK_SIZE = 16        # 勾选记号外框尺寸


def _icon_png(name: str, color: QColor, size: int) -> str:
    """把 icons/ 下的 SVG 渲染成主题色 PNG，供 QSS 的 image 引用。

    QSS 只能吃位图，图标仍走 icon_factory（模板色 → 主题色）；
    文件名带颜色，主题切换后按新色重新生成，避免复用旧像素。
    """
    cache_root = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.CacheLocation
    )
    base = Path(cache_root) if cache_root else Path(tempfile.gettempdir())
    path = base / "settings-icons" / f"{name}-{color.name().lstrip('#')}-{size}.png"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        svg_pixmap(name, color, size).save(str(path), "PNG")
    return path.as_posix()


def _build_stylesheet() -> str:
    """设置窗口样式表：全部取自当前主题令牌（§8）。"""
    tp = theme_manager.palette
    on_accent = _contrast_text(tp.accent)
    check = _icon_png("check", on_accent, 14)
    chevron = _icon_png("chevron-down", tp.text_secondary, ICON_MD)

    return f"""
/* ── 窗口与页头 ─────────────────────────── */
QDialog#settingsDialog {{ background: {tp.background.name()}; }}
QFrame#settingsHeader {{
    background: {tp.background.name()};
    border: none;
    border-bottom: {HAIRLINE}px solid {tp.divider_strong.name()};
}}
QLabel#settingsTitle {{
    color: {tp.text_primary.name()};
    font-size: {TYPE_TITLE}pt;
    font-weight: {WEIGHT_SEMIBOLD};
    background: transparent;
}}

/* ── 左分组导航（§6.2 / §6.9）───────────── */
QListWidget#settingsNav {{
    background: transparent;
    border: none;
    outline: none;
    padding: {SPACE_LG}px {SPACE_SM}px {SPACE_SM}px {SPACE_SM}px;
    font-size: {TYPE_BODY}pt;
    font-weight: {WEIGHT_MEDIUM};
}}
QListWidget#settingsNav::item {{
    border: none;
    border-left: {_SELECT_BAR}px solid transparent;
    padding-left: {SPACE_MD - _SELECT_BAR}px;
    padding-right: {SPACE_MD}px;
    border-radius: {RADIUS_SM}px;
    color: {tp.text_secondary.name()};
}}
QListWidget#settingsNav::item:hover {{
    background: {tp.surface_hover.name()};
    color: {tp.text_primary.name()};
}}
QListWidget#settingsNav::item:selected {{
    background: {tp.accent_soft.name()};
    border-left: {_SELECT_BAR}px solid {tp.accent.name()};
    color: {tp.text_primary.name()};
}}
QListWidget#settingsNav:focus {{ outline: none; }}

/* ── 右表单区（§6.9）────────────────────── */
QStackedWidget#settingsStack {{ background: {tp.surface.name()}; }}
QScrollArea#settingsScroll {{ background: transparent; border: none; }}
QScrollArea#settingsScroll > QWidget > QWidget {{ background: transparent; }}
QFrame#settingsPage, QWidget#settingsGroup, QWidget#settingsRow,
QWidget#settingsControlLine {{ background: transparent; }}

QLabel#settingsGroupTitle {{
    color: {tp.text_primary.name()};
    font-size: {TYPE_SUBTITLE}pt;
    font-weight: {WEIGHT_MEDIUM};
    background: transparent;
}}
QLabel#settingsRowLabel {{
    color: {tp.text_secondary.name()};
    font-size: {TYPE_BODY}pt;
    background: transparent;
}}
QLabel#settingsValue {{
    color: {tp.text_primary.name()};
    font-size: {TYPE_BODY}pt;
    background: transparent;
}}
QLabel#settingsDesc {{
    color: {tp.text_disabled.name()};
    font-size: {TYPE_META}pt;
    background: transparent;
}}
QLabel#settingsHint {{
    color: {tp.text_secondary.name()};
    font-size: {TYPE_META}pt;
    background: transparent;
}}

/* 路径值：只读、无框，等宽字便于比对目录 */
QLineEdit#settingsPath {{
    background: transparent;
    border: none;
    padding: 0;
    color: {tp.text_secondary.name()};
    selection-background-color: {rgba(tp.accent, 0.28)};
}}
QLineEdit#settingsPath:focus {{ background: transparent; border: none; }}

/* 下拉箭头：icons/chevron-down.svg（主题色），替代全局的方块箭头。
   全局 QSS 用 border 三角形画箭头，属性会与本层 image 合并 ——
   必须显式归零边框，否则三角形底板会留在 SVG 上方成为一条多余横杠。 */
QComboBox::down-arrow {{
    image: url("{chevron}");
    border: none;
    width: {ICON_MD}px;
    height: {ICON_MD}px;
    margin-right: {SPACE_XS}px;
    margin-top: 0;
}}
QComboBox::drop-down {{ border: none; width: {SPACE_XL}px; }}

/* ── 勾选 / 单选：只用边框与底色，聚焦不加粗（§5.3）── */
QCheckBox, QRadioButton {{
    background: transparent;
    color: {tp.text_primary.name()};
    font-size: {TYPE_BODY}pt;
    spacing: {SPACE_SM}px;
}}
QCheckBox::indicator, QRadioButton::indicator {{
    width: {_CHECK_SIZE}px;
    height: {_CHECK_SIZE}px;
    border: {HAIRLINE}px solid {tp.outline_strong.name()};
    border-radius: {RADIUS_SM}px;
    background: {tp.surface_sunken.name()};
}}
QRadioButton::indicator {{ border-radius: {_CHECK_SIZE // 2}px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover {{
    border-color: {tp.accent.name()};
}}
QCheckBox::indicator:checked {{
    background: {tp.accent.name()};
    border-color: {tp.accent.name()};
    image: url("{check}");
}}
QRadioButton::indicator:checked {{
    background: {tp.accent.name()};
    border-color: {tp.accent.name()};
}}
QCheckBox:disabled, QRadioButton:disabled {{ color: {tp.text_disabled.name()}; }}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background: {tp.surface_sunken.name()};
    border-color: {tp.outline.name()};
}}
QCheckBox:focus, QRadioButton:focus {{ outline: none; }}

/* ── 页脚状态与动作 ─────────────────────── */
QLabel#settingsStatus {{
    color: {tp.text_secondary.name()};
    font-size: {TYPE_META}pt;
    background: transparent;
}}
QLabel#settingsStatus[tone="success"] {{ color: {tp.success.name()}; }}
QLabel#settingsStatus[tone="error"] {{ color: {tp.error.name()}; }}

QPushButton#settingsSecondaryBtn, QPushButton#primaryBtn {{
    padding: {SPACE_XS}px {SPACE_MD}px;
    min-height: 20px;
    font-size: {TYPE_BODY}pt;
}}

/* ── 危险区（§6.9）：1px error 边 + error_muted 底 ── */
QFrame#settingsDanger {{
    background: {tp.error_muted.name()};
    border: {HAIRLINE}px solid {tp.error.name()};
    border-radius: {RADIUS_MD}px;
}}
QLabel#settingsDangerTitle {{
    color: {tp.text_primary.name()};
    font-size: {TYPE_BODY}pt;
    font-weight: {WEIGHT_MEDIUM};
    background: transparent;
}}
QPushButton#dangerBtn {{
    background: transparent;
    border: {HAIRLINE}px solid {tp.error.name()};
    color: {tp.error.name()};
    padding: {SPACE_XS}px {SPACE_MD}px;
    font-size: {TYPE_BODY}pt;
}}
QPushButton#dangerBtn:hover {{ background: {tp.surface.name()}; }}
QPushButton#dangerBtn:disabled {{
    border-color: {tp.outline.name()};
    color: {tp.text_disabled.name()};
}}
"""


class _Page(QFrame):
    """设置页容器：surface 上的竖排表单区（内距 24，分区间距 32）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsPage")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(SPACE_XL, SPACE_XL, SPACE_XL, SPACE_XL)
        self.body.setSpacing(SPACE_XXL)

    def refresh_theme(self) -> None:
        self.update()


class _ReadingPage(_Page):
    """阅读页：译文展示 + 标题译文策略 + 阅读位置。

    输出模式的真实状态载体仍归 SettingsPanel（主窗口按它取当前值、
    按它的变化重建查看器），本页只承载可见控件：单选组一变就通过
    set_output_mode() 驱动那个载体，所以改了立刻生效、不需要重启。
    """

    def __init__(self, panel: SettingsPanel, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = ConfigStore()
        self._panel = panel

        # ── 译文展示：输出模式（两个互斥选项）──
        self._output_dual = QRadioButton("双语对照（原文 + 译文双栏）")
        self._output_mono = QRadioButton("纯译文（译文单栏）")
        self._output_group = QButtonGroup(self)
        self._output_group.addButton(self._output_dual, 0)
        self._output_group.addButton(self._output_mono, 1)

        modes = QWidget()
        modes.setObjectName("settingsControlLine")
        modes_layout = QVBoxLayout(modes)
        modes_layout.setContentsMargins(0, 0, 0, 0)
        modes_layout.setSpacing(SPACE_XS)
        modes_layout.addWidget(self._output_dual)
        modes_layout.addWidget(self._output_mono)

        # ── 标题译文策略 ──
        self._title_mode = QComboBox()
        for mode, label in (
            ("off", "关闭"),
            ("manual", "仅手动"),
            ("done_only", "只补已译过的论文"),
            ("auto", "随时自动补"),
        ):
            self._title_mode.addItem(label, mode)

        self._restore_session = QCheckBox("启动时恢复上次打开的文档")
        self._restore_page = QCheckBox("打开文档时回到上次读到的那一页")

        self.body.addWidget(form_group("译文展示", form_row("输出模式", modes)))
        self.body.addWidget(form_group(
            "标题译文",
            form_row("论文标题自动翻译", self._title_mode),
        ))
        self.body.addWidget(form_group(
            "阅读位置",
            toggle_row(self._restore_session),
            toggle_row(self._restore_page),
        ))
        self.body.addStretch(1)

        # 先按配置回填、后接线：初始化阶段不落盘，也不惊动主窗口
        self.sync_from_config()
        self._restore_session.toggled.connect(
            lambda on: self._save("restore_session", bool(on))
        )
        self._restore_page.toggled.connect(
            lambda on: self._save("restore_page", bool(on))
        )
        self._output_dual.toggled.connect(self._on_output_dual_toggled)
        self._title_mode.currentIndexChanged.connect(self._on_title_mode_changed)

    # ── 输出模式 ────────────────────────────────────────────

    def _on_output_dual_toggled(self, checked: bool) -> None:
        """互斥组只有两个成员，监听其中一个即足以表达整组状态。"""
        self._apply_output_mode("dual" if checked else "mono")

    def _apply_output_mode(self, mode: str) -> None:
        """立即落盘（set + sync），再驱动面板状态载体。

        主窗口 _required_viewer_kind() 读 SettingsPanel.build_task().output_mode；
        载体组合框一变，主窗口就重建查看器 —— 切换后无需重启。
        """
        store = ConfigStore()
        store.set("output_mode", mode)
        store.sync()
        self._panel.set_output_mode(mode)

    # ── 标题译文策略 ────────────────────────────────────────

    def _on_title_mode_changed(self, _index: int) -> None:
        mode = str(
            self._title_mode.currentData() or default_for("title_translate_mode")
        )
        self._save("title_translate_mode", mode)

    # ── 状态同步 ────────────────────────────────────────────

    def sync_from_config(self) -> None:
        """按配置回填控件（回填不算用户修改，故屏蔽信号）。"""
        mode = self._store.get_str("output_mode") or default_for("output_mode")
        target = self._output_mono if mode == "mono" else self._output_dual
        if not target.isChecked():
            target.blockSignals(True)
            target.setChecked(True)
            target.blockSignals(False)

        title_mode = (
            self._store.get_str("title_translate_mode")
            or default_for("title_translate_mode")
        )
        index = self._title_mode.findData(title_mode)
        if index >= 0 and index != self._title_mode.currentIndex():
            self._title_mode.blockSignals(True)
            self._title_mode.setCurrentIndex(index)
            self._title_mode.blockSignals(False)

        self._restore_session.setChecked(self._store.get_bool("restore_session"))
        self._restore_page.setChecked(self._store.get_bool("restore_page"))

    def refresh_theme(self) -> None:
        self.sync_from_config()
        self.update()

    def _save(self, key: str, value: object) -> None:
        store = ConfigStore()
        store.set(key, value)
        store.sync()


class _TrayPage(_Page):
    """托盘页：关窗语义（收进托盘 / 关闭即退出）。"""

    close_to_tray_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._store = ConfigStore()

        self._close_to_tray = QCheckBox("关闭窗口时最小化到托盘")
        self._close_to_tray.setChecked(self._store.get_bool("close_to_tray"))
        self._close_to_tray.toggled.connect(self._on_close_to_tray)

        self.body.addWidget(form_group(
            "窗口",
            toggle_row(self._close_to_tray),
        ))
        self.body.addStretch(1)

    def _on_close_to_tray(self, enabled: bool) -> None:
        store = ConfigStore()
        store.set("close_to_tray", bool(enabled))
        store.sync()
        self.close_to_tray_changed.emit(bool(enabled))


class _AppearancePage(_Page):
    """外观页：亮/暗主题（立即生效，无需重启）。"""

    theme_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._theme_light = QRadioButton("亮色（Vellum）")
        self._theme_dark = QRadioButton("暗色（Gilded Ink）")
        self._theme_group = QButtonGroup(self)
        self._theme_group.addButton(self._theme_light, 0)
        self._theme_group.addButton(self._theme_dark, 1)

        current = str(ConfigStore().get_str("theme") or default_for("theme"))
        (self._theme_dark if current == "dark" else self._theme_light).setChecked(True)
        self._theme_light.toggled.connect(self._on_theme_toggled)

        modes = QWidget()
        modes.setObjectName("settingsControlLine")
        modes_layout = QHBoxLayout(modes)
        modes_layout.setContentsMargins(0, 0, 0, 0)
        modes_layout.setSpacing(SPACE_XL)
        modes_layout.addWidget(self._theme_light)
        modes_layout.addWidget(self._theme_dark)
        modes_layout.addStretch(1)

        self.body.addWidget(form_group("主题", form_row("模式", modes)))
        self.body.addStretch(1)

    def _on_theme_toggled(self, _checked: bool) -> None:
        self.theme_requested.emit("light" if self._theme_light.isChecked() else "dark")

    def sync_from_theme(self) -> None:
        """主题被其它入口切换后回填单选（不触发信号）。"""
        target = self._theme_dark if theme_manager.is_dark else self._theme_light
        if not target.isChecked():
            target.blockSignals(True)
            target.setChecked(True)
            target.blockSignals(False)


class _StoragePage(_Page):
    """存储页：数据位置 + 统计 + 重新导入 Zotero + 危险区。"""

    zotero_reimport_requested = Signal()

    def __init__(self, library=None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lib = library

        self._data_path = self._path_value()
        self._library_path = self._path_value()

        self._open_data = self._button("打开数据目录", "folder-open")
        self._open_data.clicked.connect(lambda: self._open(self._data_dir()))
        self._open_library = self._button("打开书架目录", "folder-open")
        self._open_library.clicked.connect(lambda: self._open(self._book_dir()))

        self.body.addWidget(form_group(
            "数据位置",
            form_row("数据目录", self._data_path),
            form_row("书架目录", self._library_path),
            action_row(self._open_data, self._open_library),
        ))

        self._stats = QLabel("—")
        self._stats.setObjectName("settingsValue")

        self._zotero = self._button("从 Zotero 重新导入", "import")
        self._zotero.setToolTip("扫描 Zotero 数据目录，把尚未登记进书架的 PDF 加进来")
        self._zotero.clicked.connect(self.zotero_reimport_requested)

        self.body.addWidget(form_group(
            "书架",
            form_row("文档", self._stats),
            action_row(self._zotero),
        ))

        # ── 危险区：清理回收站（不可恢复）────────────────────
        self._danger = QFrame()
        self._danger.setObjectName("settingsDanger")
        self._danger.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        danger_layout = QVBoxLayout(self._danger)
        danger_layout.setContentsMargins(SPACE_LG, SPACE_MD, SPACE_LG, SPACE_LG)
        danger_layout.setSpacing(SPACE_SM)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(SPACE_SM)
        title = QLabel("回收站")
        title.setObjectName("settingsDangerTitle")
        head.addWidget(title)
        head.addStretch(1)
        self._clean_trash = QPushButton("清理回收站")
        self._clean_trash.setObjectName("dangerBtn")
        self._clean_trash.setFixedHeight(CONTROL_HEIGHT_SM)
        self._clean_trash.setCursor(Qt.CursorShape.PointingHandCursor)
        self._clean_trash.clicked.connect(self._on_clean_trash)
        head.addWidget(self._clean_trash, 0)
        danger_layout.addLayout(head)

        self._trash_note = QLabel("")
        self._trash_note.setObjectName("settingsDesc")
        self._trash_note.setWordWrap(True)
        danger_layout.addWidget(self._trash_note)

        self.body.addWidget(self._danger)
        self.body.addStretch(1)
        self.refresh_stats()

    # ── 内部 ────────────────────────────────────────────────

    @staticmethod
    def _path_value() -> QLineEdit:
        edit = QLineEdit()
        edit.setObjectName("settingsPath")
        edit.setReadOnly(True)
        edit.setFixedHeight(ROW_HEIGHT_SM)
        edit.setFont(create_mono_font(TYPE_META))
        return edit

    def _button(self, text: str, icon: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("settingsSecondaryBtn")
        button.setFixedHeight(CONTROL_HEIGHT_SM)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._refresh_button_icon(button, icon)
        button.setProperty("iconName", icon)
        return button

    @staticmethod
    def _refresh_button_icon(button: QPushButton, icon: str) -> None:
        color = theme_manager.palette.text_secondary
        button.setIcon(svg_icon(icon, color, ICON_SM))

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

    def _trashed_documents(self) -> list:
        if self._lib is None:
            return []
        docs = self._lib.documents.list(include_deleted=True, limit=1000)
        return [doc for doc in docs if doc.is_deleted]

    def _on_clean_trash(self) -> None:
        docs = self._trashed_documents()
        if not docs:
            return
        box = QMessageBox(self)
        box.setWindowTitle("清理回收站")
        box.setIcon(QMessageBox.Icon.Warning)
        box.setText(f"永久删除回收站中的 {len(docs)} 篇文档？")
        box.setInformativeText("文档目录会连同 PDF 一起删除，无法撤销。")
        confirm = box.addButton("永久删除", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not confirm:
            return
        removed = self._purge_trash(docs)
        logger.info("清理回收站：删除 %s 篇", removed)
        self.refresh_stats()

    def _purge_trash(self, docs: list) -> int:
        """彻底删除给定文档（连同目录）。单篇失败不中断整批。"""
        removed = 0
        for doc in docs:
            try:
                if self._lib.documents.purge(doc.id):
                    removed += 1
            except Exception:  # noqa: BLE001 - 单篇失败不中断整批
                logger.warning("彻底删除文档失败：%s", doc.uid, exc_info=True)
        return removed

    def refresh_stats(self) -> None:
        data_dir = self._data_dir()
        book_dir = self._book_dir()
        self._data_path.setText(str(data_dir))
        self._data_path.setToolTip(str(data_dir))
        self._data_path.setCursorPosition(0)
        self._library_path.setText(str(book_dir))
        self._library_path.setToolTip(str(book_dir))
        self._library_path.setCursorPosition(0)

        if self._lib is None:
            self._stats.setText("书架未连接")
            self._trash_note.setText("书架未连接")
            self._clean_trash.setEnabled(False)
            return
        try:
            total = self._lib.documents.count()
            done = self._lib.count_translated_documents()
            self._stats.setText(f"{total} 篇，其中 {done} 篇有译文")
        except Exception:  # noqa: BLE001 - 统计失败不应影响窗口
            self._stats.setText("统计读取失败")
        try:
            trashed = len(self._trashed_documents())
        except Exception:  # noqa: BLE001 - 回收站统计失败只影响提示
            trashed = 0
        self._clean_trash.setEnabled(trashed > 0)
        if trashed:
            self._trash_note.setText(f"回收站内的 {trashed} 篇文档会连同 PDF 一起被永久删除。")
        else:
            self._trash_note.setText("回收站为空。")

    def refresh_theme(self) -> None:
        for button in (self._open_data, self._open_library, self._zotero):
            icon = button.property("iconName")
            if icon:
                self._refresh_button_icon(button, str(icon))
        self.update()


class SettingsDialog(QDialog):
    """设置（分页）。"""

    theme_requested = Signal(str)
    zotero_reimport_requested = Signal()
    tray_close_changed = Signal(bool)

    def __init__(
        self,
        panel: SettingsPanel,
        library=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settingsDialog")
        self.setWindowTitle("设置")
        self.setModal(False)
        self.resize(880, 640)
        self.setMinimumSize(720, 520)
        self._panel = panel

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_header())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._nav = self._build_nav()
        body.addWidget(self._nav)
        body.addWidget(Divider("vertical"))

        self._stack = QStackedWidget()
        self._stack.setObjectName("settingsStack")
        body.addWidget(self._stack, 1)
        outer.addLayout(body, 1)

        self._reading = _ReadingPage(panel, self)
        self._appearance = _AppearancePage(self)
        self._appearance.theme_requested.connect(self.theme_requested)
        self._tray_page = _TrayPage(self)
        self._tray_page.close_to_tray_changed.connect(self.tray_close_changed)
        self._storage = _StoragePage(library, self)
        self._storage.zotero_reimport_requested.connect(self.zotero_reimport_requested)

        # 设置里只放配置：面板自带的「选择 PDF / 翻译」动作条留在窗口状态条那边
        panel.set_footer_visible(False)
        self._add_page("翻译引擎", panel)
        self._add_page("阅读", self._reading)
        self._add_page("托盘", self._tray_page)
        self._add_page("外观", self._appearance)
        self._add_page("存储", self._storage)

        self._nav.currentRowChanged.connect(self._stack.setCurrentIndex)
        self._nav.setCurrentRow(0)
        self._apply_theme()

        # 面板本来由主窗口持有并隐藏；进窗口后成为对话框的子控件
        panel.setVisible(True)

    # ── 事件信号（转给主窗口）────────────────────────────────

    # ── 内部 ────────────────────────────────────────────────

    def _build_header(self) -> QWidget:
        header = QFrame()
        header.setObjectName("settingsHeader")
        header.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        header.setFixedHeight(TOOLBAR_HEIGHT)
        layout = QHBoxLayout(header)
        layout.setContentsMargins(SPACE_XL, 0, SPACE_XL, 0)
        layout.setSpacing(SPACE_SM)
        title = QLabel("设置")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)
        layout.addStretch(1)
        return header

    @staticmethod
    def _build_nav() -> QListWidget:
        nav = QListWidget()
        nav.setObjectName("settingsNav")
        nav.setFixedWidth(_NAV_WIDTH)
        nav.setFrameShape(QFrame.Shape.NoFrame)
        nav.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        nav.setUniformItemSizes(True)
        nav.setSpacing(SPACE_XXS)
        return nav

    def _add_page(self, title: str, widget: QWidget) -> None:
        item = QListWidgetItem(title)
        item.setSizeHint(QSize(0, ROW_HEIGHT_SM))
        self._nav.addItem(item)
        self._stack.addWidget(self._wrap_scroll(widget))

    @staticmethod
    def _wrap_scroll(page: QWidget) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.viewport().setAutoFillBackground(False)
        scroll.setWidget(page)
        return scroll

    def _apply_theme(self) -> None:
        self.setStyleSheet(_build_stylesheet())

    def refresh_theme(self) -> None:
        self._apply_theme()
        self._appearance.sync_from_theme()
        self._tray_page.refresh_theme()
        self._storage.refresh_theme()
        self._reading.refresh_theme()
        self._panel.refresh_theme()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._appearance.sync_from_theme()
        self._reading.sync_from_config()
        self._storage.refresh_stats()
