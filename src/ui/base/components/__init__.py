"""
组件库 —— 文档型应用的原子控件集合。

约定
----
- 只用 Qt 原生控件包装，不自绘假控件；
- 每个组件都实现 refresh_theme()，页面调 refresh_theme_tree(self) 整树刷新；
- 颜色/间距/字号一律取 theme 令牌，禁止硬编码；
- 组件本身不写解释性文案（"点击此处"这类），引导靠标题、颜色与图标。

组件
----
SectionHeader  分区标题（标题 + 可选说明 + 右侧动作 + 可选细线）
Card           卡片容器（细线 + 轻投影，不用大圆角色块）
Divider        1px 分隔线（横向/纵向，文档界面唯一的层次手段）
StatusBadge    语义状态徽标（6px 圆点 + 胶囊底）
EmptyState     空状态（图标 + 标题 + 说明 + 可选动作）
ToolbarButton  工具栏图标按钮（hover/checked 态）
SearchField    搜索框（图标 + 原生 QLineEdit + 清除按钮）
"""

from __future__ import annotations

from ._base import (
    apply_theme,
    icon_color,
    make_shadow,
    refresh_theme_tree,
    set_flag,
    theme,
)
from .card import Card
from .divider import Divider
from .empty_state import EmptyState
from .search_field import SearchField
from .section_header import SectionHeader
from .status_badge import StatusBadge
from .toolbar_button import ToolbarButton

__all__ = [
    "Card",
    "Divider",
    "EmptyState",
    "SearchField",
    "SectionHeader",
    "StatusBadge",
    "ToolbarButton",
    "apply_theme",
    "icon_color",
    "make_shadow",
    "refresh_theme_tree",
    "set_flag",
    "theme",
]
