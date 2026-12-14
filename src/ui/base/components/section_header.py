"""
SectionHeader —— 分区标题。

文档应用的分区标题只需要三件事：**一个克制的标题、一行可选说明、右侧动作区**。
不用图标装饰、不用背景块；说明文字只写"这是什么"，不写"点击此处"。

用法：
    head = SectionHeader("在读", "6 篇")
    head.add_action(import_btn)
    head.set_rule(True)      # 标题下加一条 1px 细线（列表型分区）
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from src.ui.base.theme import (
    SPACE_MD, SPACE_SM, SPACE_XS, TYPE_META, TYPE_SUBTITLE, WEIGHT_SEMIBOLD,
    create_body_font,
)
from ._base import theme
from .divider import Divider


class SectionHeader(QWidget):
    """分区标题：标题 + 可选说明 + 右侧动作区 + 可选下划线。"""

    def __init__(
        self,
        title: str = "",
        caption: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsSectionHeader")
        self._title = title
        self._caption = caption
        self._actions: list[QWidget] = []
        self._rule: Divider | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(SPACE_SM)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE_SM)

        self._title_label = QLabel(title)
        self._title_label.setObjectName("dsSectionTitle")
        self._title_label.setFont(create_body_font(TYPE_SUBTITLE, WEIGHT_SEMIBOLD))
        row.addWidget(self._title_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self._caption_label = QLabel(caption)
        self._caption_label.setObjectName("dsSectionCaption")
        self._caption_label.setVisible(bool(caption))
        row.addWidget(self._caption_label, 0, Qt.AlignmentFlag.AlignVCenter)

        row.addStretch(1)

        self._action_layout = QHBoxLayout()
        self._action_layout.setContentsMargins(0, 0, 0, 0)
        self._action_layout.setSpacing(SPACE_XS)
        row.addLayout(self._action_layout)

        root.addLayout(row)

        self._divider_host = QVBoxLayout()
        self._divider_host.setContentsMargins(0, 0, 0, 0)
        self._divider_host.setSpacing(0)
        root.addLayout(self._divider_host)

    # ── 公开 API ────────────────────────────────────────────

    def add_action(self, widget: QWidget) -> QWidget:
        """在右侧动作区追加一个控件（ToolbarButton / QPushButton）。"""
        self._actions.append(widget)
        self._action_layout.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        return widget

    def set_title(self, text: str) -> None:
        self._title = text
        self._title_label.setText(text)

    def set_caption(self, text: str) -> None:
        self._caption = text
        self._caption_label.setText(text)
        self._caption_label.setVisible(bool(text))

    def set_rule(self, visible: bool = True) -> None:
        """标题下加 1px 细线——用于"标题 + 列表"型分区，把标题和内容分开。"""
        if visible and self._rule is None:
            self._rule = Divider("horizontal")
            self._divider_host.addWidget(self._rule)
        elif not visible and self._rule is not None:
            self._rule.setParent(None)
            self._rule.deleteLater()
            self._rule = None

    def title_label(self) -> QLabel:
        return self._title_label

    def caption_label(self) -> QLabel:
        return self._caption_label

    # ── 主题 ────────────────────────────────────────────────

    def refresh_theme(self) -> None:
        self._title_label.setFont(create_body_font(TYPE_SUBTITLE, WEIGHT_SEMIBOLD))
        self._caption_label.setFont(create_body_font(TYPE_META))
        if self._rule is not None:
            self._rule.refresh_theme()
