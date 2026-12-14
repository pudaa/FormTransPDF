"""
书架页 —— 页头（标题 + 计数 + 唯一主行动）＋ 书架主体。

F 型布局的第一笔：页头是一行通栏（§6.3），最左是页面标题，最右是**全页唯一**
的实心强调主行动（导入）；批量翻译是次要动作，没有选中项时禁用。
第二笔（搜索 + 状态分类 + 只读统计）与第三笔（列表）都在主体面板里。
页头只写事实，不写操作说明。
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


class LibraryPage(QWidget):
    """书架页容器：页头 + 主体（主体由主窗口构建后注入，搜索与筛选在主体内）。"""

    import_requested = Signal()
    batch_requested = Signal()          # 批量翻译选中文档

    def __init__(
        self, body: QWidget, title: str = "书架", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._theme_refreshing = False

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ① 第一笔：页头通栏 TOOLBAR_HEIGHT，无底色块、无投影（§6.3）
        band = QWidget(self)
        band.setFixedHeight(TOOLBAR_HEIGHT)
        band_layout = QHBoxLayout(band)
        band_layout.setContentsMargins(SPACE_MD, 0, SPACE_MD, 0)
        band_layout.setSpacing(SPACE_MD)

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

        # ② 主体：左右不留页面内距 —— 书架行内距由 delegate 的 SPACE_MD 提供，
        #    这样书名的左缘才正好落在 x = 12（§6.1 / §7.1 第三笔锚点）。
        root.addWidget(body, 1)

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

    # ── 公开 API ────────────────────────────────────────────

    def set_caption(self, text: str) -> None:
        self._header.set_caption(text)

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
