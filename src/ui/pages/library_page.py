"""
书架页 —— 页头（标题 + 计数 + 唯一主行动）＋ 书架主体。

F 型布局的第一笔：页头是一行通栏（§6.3），最左是页面标题，最右是**全页唯一**
的实心强调主行动（导入）；批量翻译是次要动作，没有选中项时禁用。
第二笔（搜索 + 状态分类 + 只读统计）与第三笔（列表）都在主体面板里。
页头只写事实，不写操作说明。

页头与书架主体共用**同一个外壳框**（library_panel.shelf_frame）：书架是三栏
（分类侧栏｜列表｜论文信息），页头左缘让出侧栏宽，标题与书名仍落在同一条竖轴上。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from src.ui.base.components import (
    Divider,
    SectionHeader,
    ToolbarButton,
    refresh_theme_tree,
)
from src.ui.base.theme import (
    SPACE_MD,
    TOOLBAR_HEIGHT,
    TYPE_META,
    TYPE_TITLE,
    WEIGHT_REGULAR,
    WEIGHT_SEMIBOLD,
    create_body_font,
)
from src.ui.widgets.library_panel import LibraryPanel, shelf_frame, shelf_sidebar_span


def _find_library_panel(root: QWidget) -> LibraryPanel | None:
    """在注入的书架主体里找 LibraryPanel（主窗口先建主体、再把它交给本页）。"""
    if isinstance(root, LibraryPanel):
        return root
    for child in root.findChildren(QWidget):
        if isinstance(child, LibraryPanel):
            return child
    return None


class LibraryPage(QWidget):
    """书架页容器：页头 + 主体（主体由主窗口构建后注入，搜索与筛选在主体内）。"""

    import_requested = Signal()
    batch_requested = Signal()          # 批量翻译选中文档

    def __init__(
        self, body: QWidget, title: str = "书架", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._theme_refreshing = False
        # 页头计数：基准态由主窗口给（总篇数 · 已译篇数），筛选态由书架面板给
        self._base_caption = ""
        self._shown = 0
        self._total = 0
        self._panel: LibraryPanel | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ① 第一笔：页头通栏 TOOLBAR_HEIGHT，无底色块、无投影（§6.3）
        band = QWidget(self)
        band.setFixedHeight(TOOLBAR_HEIGHT)
        band_layout = QHBoxLayout(band)
        # 左缘 = 内容框内缩 ＋ 侧栏宽 ＋ 1px 竖线（书名左缘与页头标题同一条竖轴），
        # 真实值在 _sync_content_frame 里按窗口宽算，这里先留 0 占位。
        self._band_inset = -1
        band_layout.setContentsMargins(0, 0, 0, 0)
        band_layout.setSpacing(SPACE_MD)
        self._band_layout = band_layout

        self._header = SectionHeader(title, "")
        self._apply_header_type()

        self._batch_btn = ToolbarButton(
            "translate", "批量翻译", tooltip="翻译书架上选中的文档（可多选）"
        )
        self._batch_btn.setEnabled(False)
        self._batch_btn.clicked.connect(self.batch_requested)
        self._header.add_action(self._batch_btn)

        self._import_btn = ToolbarButton(
            "import", "导入", tooltip="导入 PDF 到书架", role="primary"
        )
        self._import_btn.clicked.connect(self.import_requested)
        self._header.add_action(self._import_btn)

        band_layout.addWidget(self._header, 1, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(band)
        # 页头下 1px 强分隔（§6.3）；Divider 自绘，切主题自动跟着重画
        root.addWidget(Divider("horizontal", "strong"))

        # ② 主体：左右不留页面内距 —— 外壳框由主体面板自己算（与页头同一个
        #    shelf_frame），书名的左缘才与页头标题落在同一条竖轴上（§7.1 第三笔锚点）。
        root.addWidget(body, 1)

        # 书架面板自己的计数（分类筛选后 = 当前篇数/总篇数）优先于主窗口的事实计数
        self._panel = _find_library_panel(body)
        if self._panel is not None:
            self._panel.counts_changed.connect(self._on_counts)
            # 侧栏被拖宽 / 复位：页头左缘跟着走，标题与书名仍同一条竖轴
            self._panel.sidebar_width_changed.connect(self._on_sidebar_width_changed)
        self._sync_content_frame()

    # ── 页头排版 ────────────────────────────────────────────

    def _apply_header_type(self) -> None:
        """页头标题按 §6.3 用页面标题字阶（TYPE_TITLE / 600）。

        SectionHeader 默认给分区标题排版，而全局 QSS 的 QWidget font-size 会压住
        setFont —— 所以用控件级样式表声明字阶。字阶与主题无关，不需要随主题重建。
        """
        label = self._header.title_label()
        label.setStyleSheet(
            "QLabel#dsSectionTitle {"
            f" font-size: {TYPE_TITLE}pt;"
            f" font-weight: {WEIGHT_SEMIBOLD};"
            " }"
        )
        label.setFont(create_body_font(TYPE_TITLE, WEIGHT_SEMIBOLD))
        self._header.caption_label().setFont(
            create_body_font(TYPE_META, WEIGHT_REGULAR)
        )

    # ── 内容框（页头与主体共用） ────────────────────────────

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._sync_content_frame()

    def _sync_content_frame(self) -> None:
        """按窗口宽重算页头内距（主体用同一个 shelf_frame，各算各的同一值）。

        左缘让出侧栏宽度：书架有了分类侧栏之后，页头标题与书名仍落在同一条
        竖轴上，标题不会跑到侧栏上方去。侧栏宽优先用用户拖出来的值（分隔条 6px
        也算进跨度），否则与主体各算各的同一套档位默认。
        """
        panel = self._panel
        pref = panel.sidebar_width() if panel is not None else None
        inset, sidebar_w, _info_w = shelf_frame(self.width(), pref)
        span = shelf_sidebar_span(sidebar_w) if self._has_sidebar() else 0
        margin = inset + span
        if margin == self._band_inset:
            return
        self._band_inset = margin
        self._band_layout.setContentsMargins(margin, 0, inset, 0)

    def _on_sidebar_width_changed(self, _width: int) -> None:
        """侧栏宽度变了：只重算页头内距（不重建列表、不碰数据）。"""
        self._sync_content_frame()

    def _has_sidebar(self) -> bool:
        """书架面板有集合/标签数据时才有侧栏（没有就是普通书架，页头回到内缩边）。"""
        panel = self._panel
        return panel is not None and panel.has_facets()

    def _on_counts(self, shown: int, total: int) -> None:
        """分类/搜索/状态变化 → 页头计数跟着变（只改一行文字，不重建任何列表）。"""
        self._shown, self._total = int(shown), int(total)
        self._header.set_caption(self._caption_text())
        self._sync_content_frame()

    def _caption_text(self) -> str:
        """筛选态显示「当前 / 总数」，未筛选时回到主窗口给的事实计数。"""
        if self._shown != self._total:
            return f"{self._shown} / {self._total} 篇"
        return self._base_caption

    # ── 公开 API ────────────────────────────────────────────

    def set_caption(self, text: str) -> None:
        """页头计数（总篇数 · 已译篇数）：存为基准态，筛选时由 _caption_text 叠加。"""
        self._base_caption = text
        self._header.set_caption(self._caption_text())

    def set_title(self, text: str) -> None:
        self._header.set_title(text)

    def header(self) -> SectionHeader:
        return self._header

    def set_batch_enabled(self, enabled: bool) -> None:
        """有选中项时批量翻译才可用（避免点了没反应）。"""
        has = getattr(self, "_batch_btn", None)
        if has is not None:
            has.setEnabled(bool(enabled))

    def refresh_theme(self) -> None:
        if self._theme_refreshing:
            return
        self._theme_refreshing = True
        try:
            refresh_theme_tree(self)
        finally:
            self._theme_refreshing = False
