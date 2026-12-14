"""
主题系统 — 双主题：Gilded Ink（鎏金墨韵·暗）+ Vellum（羊皮纸·亮）

美术方向 v1.0（docs/ART_DIRECTION.md）：Notion 结构 + 鎏金签章。
纸取中性暖白（Notion 骨），金只做「签章」：品牌字标 / 主行动 / 选中金条 / 进度评分。

Design Direction
----------------
- **Dark**:  Warm Industrial + Scholarly Editorial  → "Darkroom for Documents"
- **Light**: Warm Academic + Manuscript             → "Reading Room by Daylight"
- **DFII**:  13 (dark) / 12 (light)
- **Anchor**: 暗色主题为琥珀色强调 / 亮色主题为青铜色强调

设计令牌（Design Tokens）
------------------------
本模块是**唯一**的视觉真相来源：颜色、间距、圆角、字阶、字重、行高、图标尺寸、
控件高度、层级投影全部在此声明。业务页面只允许引用令牌，不允许写裸数值 / 裸颜色。

    from src.ui.base.theme import (
        theme_manager, build_stylesheet, build_palette,
        create_display_font, create_body_font, create_mono_font,
        SPACE_MD, RADIUS_MD, ICON_MD, TYPE_BODY, WEIGHT_SEMIBOLD,
        alpha, rgba, mix, hairline, elevation,
    )

公开名与签名保持向后兼容（20+ 文件在 import 它们），**只新增、不删改**。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from PySide6.QtCore import Qt  # noqa: F401  （兼容旧代码 from theme import Qt 的用法）
from PySide6.QtGui import QColor, QFont, QFontDatabase, QFontMetrics, QPalette


# ═══════════════════════════════════════════════════════════════
# Typography（双主题共用）
# ═══════════════════════════════════════════════════════════════

FONT_DISPLAY = "Cormorant Garamond"
FONT_BODY = "IBM Plex Sans"
FONT_MONO = "JetBrains Mono"
FONT_CJK = "Microsoft YaHei"


def _resolve_font(family: str, fallback: str) -> str:
    families = QFontDatabase.families()
    return family if family in families else fallback


def create_display_font(size: int = 28, weight: int = 600) -> QFont:
    family = _resolve_font(FONT_DISPLAY, FONT_CJK)
    font = QFont(family, size)
    font.setWeight(QFont.Weight(weight))
    font.setStyleHint(QFont.StyleHint.Serif)
    return font


def create_body_font(size: int = 11, weight: int = 400) -> QFont:
    family = _resolve_font(FONT_BODY, FONT_CJK)
    font = QFont(family, size)
    font.setWeight(QFont.Weight(weight))
    font.setStyleHint(QFont.StyleHint.SansSerif)
    return font


def create_mono_font(size: int = 10) -> QFont:
    family = _resolve_font(FONT_MONO, "Consolas")
    font = QFont(family, size)
    font.setStyleHint(QFont.StyleHint.Monospace)
    return font


# ═══════════════════════════════════════════════════════════════
# 设计令牌 · 字阶（Type Scale）
# ═══════════════════════════════════════════════════════════════
# 文档型应用的字阶是"小步长、多层级"：阅读界面大量使用 9~13pt，
# 只有页标题才上到 22/28pt，避免出现营销页式的大字标题。

TYPE_DISPLAY = 26      # 空态页 / 欢迎页主标题
TYPE_TITLE = 20        # 页面主标题（书架、设置分区）
TYPE_HEADLINE = 16     # 阅读器文档名 / 卡片区标题
TYPE_SUBTITLE = 14     # 分区标题
TYPE_BODY_LG = 12      # 卡片标题、正文强调
TYPE_BODY = 11         # 正文 / 表单值
TYPE_META = 10         # 次要信息、状态、说明
TYPE_MICRO = 9         # 徽标、极小注记、mono 数字

TYPE_SCALE: tuple[int, ...] = (
    TYPE_MICRO, TYPE_META, TYPE_BODY, TYPE_BODY_LG,
    TYPE_SUBTITLE, TYPE_HEADLINE, TYPE_TITLE, TYPE_DISPLAY,
)

# 字重 — 文档界面用 400/500/600 三档，避免 700 的网页感
WEIGHT_REGULAR = 400
WEIGHT_MEDIUM = 500
WEIGHT_SEMIBOLD = 600
WEIGHT_BOLD = 700

# 行高倍率 — QSS 不支持 line-height，这里给 QFontMetrics 与富文本排版使用
LINE_HEIGHT_TIGHT = 1.20
LINE_HEIGHT_SNUG = 1.35
LINE_HEIGHT_NORMAL = 1.50
LINE_HEIGHT_RELAXED = 1.70   # 阅读正文默认


def line_spacing(font: QFont, ratio: float = LINE_HEIGHT_NORMAL) -> int:
    """按字体的行高给出行距（px）= 字体行高 x 倍率。"""
    return int(round(QFontMetrics(font).height() * ratio))


# ═══════════════════════════════════════════════════════════════
# 设计令牌 · 间距阶梯（4px 基准）
# ═══════════════════════════════════════════════════════════════

SPACE_NONE = 0
SPACE_XXS = 2      # 图标与文字的贴边微调
SPACE_XS = 4       # 紧密元素（徽标内距、图标间距）
SPACE_SM = 8       # 控件内部纵向内距
SPACE_MD = 12      # 控件横向内距 / 卡片内元素间隔
SPACE_LG = 16      # 卡片内距 / 分区左内距
SPACE_XL = 24      # 分区之间
SPACE_XXL = 32     # 页面级留白
SPACE_XXXL = 48    # 阅读区最大留白

SPACE_HUGE = 64    # 空状态上下留白 / 设置页大间距

SPACE_SCALE: tuple[int, ...] = (
    SPACE_NONE, SPACE_XXS, SPACE_XS, SPACE_SM, SPACE_MD,
    SPACE_LG, SPACE_XL, SPACE_XXL, SPACE_XXXL, SPACE_HUGE,
)


def space(step: int) -> int:
    """取第 step 级间距（0..9）。越界夹到两端，杜绝魔法数。"""
    return SPACE_SCALE[max(0, min(len(SPACE_SCALE) - 1, step))]


# ═══════════════════════════════════════════════════════════════
# 设计令牌 · 圆角 / 描边
# ═══════════════════════════════════════════════════════════════
# 文档应用的"高级感"来自细线 + 小圆角，不是大圆角卡片。
# 控件 3~6px，卡片 6px，胶囊只用于状态徽标。

RADIUS_NONE = 0
RADIUS_SM = 3       # 输入框、小按钮、树行
RADIUS_MD = 4       # 普通按钮、菜单、卡片
RADIUS_LG = 8      # 面板、抽屉
RADIUS_PILL = 999   # 状态徽标

HAIRLINE = 1        # 唯一的描边宽度：1px
BORDER_WIDTH = HAIRLINE

# 控件高度 —— 文档应用要"密"，不要网页式 40px 大按钮
CONTROL_HEIGHT_SM = 26
CONTROL_HEIGHT = 32
CONTROL_HEIGHT_LG = 38
TOOLBAR_HEIGHT = 44
STATUSBAR_HEIGHT = 26
SIDEBAR_WIDTH = 248

# ── 行高（列表 / 表单）──────────────────────────────────────
# 书架列表行是 F 型第三笔的锚点，高度由「主键 + 次要信息」两行决定。
ROW_HEIGHT_SM = 32     # 设置项、侧栏导航行、标签页内行
ROW_HEIGHT = 44        # 紧凑单行（无封面、无译文的历史形态）
ROW_HEIGHT_LG = 56     # 带封面缩略图的书架行（两行文字）
# 书架定稿行高：上内距 8 + 封面 56 + 下内距 8。
# 行内三行文字（书名 / 译文 / 元信息）由这一高度承载，全仓只允许这一个书架行高来源。
ROW_HEIGHT_SHELF = 72

# ── 动效时长（ms）───────────────────────────────────────────
# 文档型应用禁止位移与缩放跳变，只允许颜色过渡；上限 200ms。
MOTION_FAST = 120      # hover 出入
MOTION_BASE = 150      # 默认过渡（Notion 基准）
MOTION_CAP = 200       # 动效上限，超过即违反美术方向

# ── 层级投影（Qt 侧用 QGraphicsDropShadowEffect，QSS 无 box-shadow）──
ELEVATION_CARD_BLUR = 0        # 卡片无投影：只靠 1px 描边分层
ELEVATION_POPOVER_Y = 8        # 菜单 / 下拉 / Tooltip / 划词浮条
ELEVATION_POPOVER_BLUR = 24
ELEVATION_MODAL_Y = 12         # 对话框 / 确认框
ELEVATION_MODAL_BLUR = 40

# ── 字距（px，QSS letter-spacing / QFont.setLetterSpacing）──
TRACKING_DISPLAY = -0.2        # 大标题收紧，避免松散
TRACKING_LABEL = 0.4           # 眉标 / 徽标全大写时放开

# ── 阅读区 ─────────────────────────────────────────────────

READING_MEASURE_MAX = 760   # 正文单栏最大行宽，可读性上限


# ═══════════════════════════════════════════════════════════════
# 设计令牌 · 图标尺寸
# ═══════════════════════════════════════════════════════════════
# 图标库标准为 16 / 20 / 24 三档；14 用于划词浮条这类密集工具条，
# 32 只用于空状态（EmptyState）的单体图标。

ICON_XS = 14
ICON_SM = 16
ICON_MD = 20
ICON_LG = 24
ICON_XL = 32

ICON_SIZES: tuple[int, ...] = (ICON_XS, ICON_SM, ICON_MD, ICON_LG, ICON_XL)


# ═══════════════════════════════════════════════════════════════
# 颜色工具
# ═══════════════════════════════════════════════════════════════

def alpha(color: QColor | str, value: float) -> QColor:
    """返回带透明度的颜色副本。value 取 0.0~1.0。"""
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, value)))
    return c


def rgba(color: QColor | str, value: float = 1.0) -> str:
    """返回 QSS 可用的 rgba() 字符串（QSS 的 .name() 会丢掉 alpha）。"""
    c = alpha(color, value)
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"


def mix(a: QColor | str, b: QColor | str, t: float) -> QColor:
    """线性混色：t=0 返回 a，t=1 返回 b。用于 hover 态与层级叠加。"""
    ca, cb = QColor(a), QColor(b)
    t = max(0.0, min(1.0, t))
    return QColor(
        int(round(ca.red() + (cb.red() - ca.red()) * t)),
        int(round(ca.green() + (cb.green() - ca.green()) * t)),
        int(round(ca.blue() + (cb.blue() - ca.blue()) * t)),
    )


def hairline(tp: "ThemePalette", strong: bool = False) -> QColor:
    """1px 分隔线颜色。

    暗色主题的 divider 容易被背景吃掉；这里在对比不足时自动退到 outline 档，
    强分隔退到 divider_strong —— 暗色下分隔线必须看得见。
    """
    if strong:
        return tp.divider_strong
    if abs(tp.divider.value() - tp.background.value()) < 12:
        return tp.outline
    return tp.divider


def elevation(tp: "ThemePalette", level: int = 1) -> QColor:
    """层级投影色。level 1=卡片 2=浮层 3=模态。"""
    c = QColor(tp.shadow)
    c.setAlpha(min(255, int(c.alpha() * (0.6 + 0.4 * max(1, level)))))
    return c


# ═══════════════════════════════════════════════════════════════
# Theme Palette
# ═══════════════════════════════════════════════════════════════

class ThemeMode(Enum):
    DARK = auto()
    LIGHT = auto()


@dataclass
class ThemePalette:
    """一组主题色板——所有颜色均通过实例属性访问"""

    # 背景层级
    canvas: QColor       # 最深/最亮画布底色
    background: QColor   # 主背景
    surface: QColor      # 面板/卡片
    surface_hover: QColor  # 悬浮态面板

    # 强调色
    accent: QColor        # 主强调
    accent_hover: QColor
    accent_press: QColor
    accent_muted: QColor  # 低对比度强调背景

    # 文字层级
    text_primary: QColor
    text_secondary: QColor
    text_disabled: QColor

    # 语义色
    error: QColor
    success: QColor
    warning: QColor

    # 边框/分割
    divider: QColor

    # 主题名
    name: str = ""
    mode: ThemeMode = ThemeMode.LIGHT  # 主题模式默认亮色

    # ── 以下为新增令牌（均有默认值，旧构造方式不破）──────────

    # 表面层级：凹陷（输入框井底）与抬升（浮层/卡片）
    surface_sunken: QColor = None      # type: ignore[assignment]
    surface_elevated: QColor = None    # type: ignore[assignment]

    # 描边层级：outline=常态细线，outline_strong=激活/悬浮，divider_strong=强分隔
    outline: QColor = None             # type: ignore[assignment]
    outline_strong: QColor = None      # type: ignore[assignment]
    divider_strong: QColor = None      # type: ignore[assignment]

    # 补充语义
    info: QColor = None                # type: ignore[assignment]
    accent_soft: QColor = None         # type: ignore[assignment]  强调色的极淡洗色
    text_inverse: QColor = None        # type: ignore[assignment]  强调色底上的文字

    # 语义底色（徽标/提示条）
    error_muted: QColor = None         # type: ignore[assignment]
    success_muted: QColor = None       # type: ignore[assignment]
    warning_muted: QColor = None       # type: ignore[assignment]
    info_muted: QColor = None          # type: ignore[assignment]

    # 覆盖层与投影
    scrim: QColor = None               # type: ignore[assignment]
    shadow: QColor = None              # type: ignore[assignment]

    # 链接（论文 DOI / URL / 引用跳转）——与 accent 语义分离
    link: QColor = None                # type: ignore[assignment]
    link_hover: QColor = None          # type: ignore[assignment]

    def __post_init__(self) -> None:
        """补齐新增令牌的默认值——只依赖既有字段，旧构造点无需修改。"""
        if self.surface_sunken is None:
            self.surface_sunken = mix(self.background, self.canvas, 0.6)
        if self.surface_elevated is None:
            self.surface_elevated = mix(self.surface, self.background, 0.35)
        if self.outline is None:
            self.outline = mix(self.divider, self.surface, 0.5)
        if self.outline_strong is None:
            self.outline_strong = mix(self.divider, self.text_secondary, 0.4)
        if self.divider_strong is None:
            self.divider_strong = mix(self.divider, self.text_secondary, 0.45)
        if self.info is None:
            self.info = QColor("#7899bb") if self.mode == ThemeMode.DARK else QColor("#3f6b8f")
        if self.accent_soft is None:
            self.accent_soft = mix(self.surface, self.accent, 0.12)
        if self.text_inverse is None:
            self.text_inverse = _contrast_text(self.accent)
        if self.error_muted is None:
            self.error_muted = mix(self.surface, self.error, 0.16)
        if self.success_muted is None:
            self.success_muted = mix(self.surface, self.success, 0.16)
        if self.warning_muted is None:
            self.warning_muted = mix(self.surface, self.warning, 0.16)
        if self.info_muted is None:
            self.info_muted = mix(self.surface, self.info, 0.16)
        if self.scrim is None:
            self.scrim = alpha("#000000", 0.62 if self.mode == ThemeMode.DARK else 0.34)
        if self.link is None:
            self.link = self.info
        if self.link_hover is None:
            self.link_hover = mix(self.link, self.text_primary, 0.22)
        if self.shadow is None:
            self.shadow = alpha("#000000", 0.55 if self.mode == ThemeMode.DARK else 0.16)


# ═══════════════════════════════════════════════════════════════
# 暗色主题 — Gilded Ink（鎏金墨韵）
# ═══════════════════════════════════════════════════════════════

DARK_PALETTE = ThemePalette(
    name="Gilded Ink · 鎏金墨韵",
    mode=ThemeMode.DARK,

    canvas=QColor("#0c0c0b"),
    background=QColor("#151514"),
    surface=QColor("#1d1d1b"),
    surface_hover=QColor("#262624"),

    accent=QColor("#d6ae63"),
    accent_hover=QColor("#e8c887"),
    accent_press=QColor("#b8933f"),
    accent_muted=QColor("#3a321f"),

    text_primary=QColor("#e6e3dc"),
    text_secondary=QColor("#9c978c"),
    text_disabled=QColor("#6a665e"),

    error=QColor("#d0705f"),
    success=QColor("#6fae83"),
    warning=QColor("#d99a45"),

    divider=QColor("#2c2c29"),

    # ── 新增令牌：暗色需要比亮色更"抬"一档，否则细线消失 ──
    surface_sunken=QColor("#101010"),
    surface_elevated=QColor("#232320"),
    outline=QColor("#383834"),
    outline_strong=QColor("#4e4e48"),
    divider_strong=QColor("#40403b"),
    info=QColor("#7fa3c4"),
    link=QColor("#6fa8c8"),
    link_hover=QColor("#8dbfdb"),
    accent_soft=QColor("#262116"),
    text_inverse=QColor("#14140f"),
    error_muted=QColor("#2f1e1c"),
    success_muted=QColor("#1b2a22"),
    warning_muted=QColor("#2f2418"),
    info_muted=QColor("#1c2429"),
    scrim=QColor(0, 0, 0, 168),
    shadow=QColor(0, 0, 0, 153),
)


# ═══════════════════════════════════════════════════════════════
# 亮色主题 — Vellum（羊皮纸）
# ═══════════════════════════════════════════════════════════════

LIGHT_PALETTE = ThemePalette(
    name="Vellum · 羊皮纸",
    mode=ThemeMode.LIGHT,

    canvas=QColor("#edeae3"),          # 暖象牙底
    background=QColor("#f7f6f3"),      # 浅羊皮纸
    surface=QColor("#fffdf9"),         # 白卡片
    surface_hover=QColor("#efedea"),   # 悬浮

    accent=QColor("#7f5f0d"),          # 深青铜
    accent_hover=QColor("#6f530c"),
    accent_press=QColor("#5c4509"),
    accent_muted=QColor("#f1ead6"),    # 淡金背景

    text_primary=QColor("#37352f"),    # 深墨色
    text_secondary=QColor("#6f6a61"),  # 灰褐色
    text_disabled=QColor("#97938a"),

    error=QColor("#a3352a"),
    success=QColor("#2f6f45"),
    warning=QColor("#9c5f12"),

    divider=QColor("#e9e7e4"),

    # ── 新增令牌 ──
    surface_sunken=QColor("#f2f0eb"),
    surface_elevated=QColor("#ffffff"),
    outline=QColor("#e3dfd7"),
    outline_strong=QColor("#cdc9c0"),
    divider_strong=QColor("#c8c3b9"),
    info=QColor("#2b6d8f"),
    link=QColor("#2b6d8f"),
    link_hover=QColor("#236b8d"),
    accent_soft=QColor("#f8f4e8"),
    text_inverse=QColor("#fffdf7"),
    error_muted=QColor("#f6e1dc"),
    success_muted=QColor("#e3efe6"),
    warning_muted=QColor("#f6ead2"),
    info_muted=QColor("#e6edf2"),
    scrim=QColor(44, 40, 32, 92),
    shadow=QColor(55, 53, 47, 26),
)


# ═══════════════════════════════════════════════════════════════
# Backward-compat Colors alias（指向当前主题）
# ═══════════════════════════════════════════════════════════════

class _ColorsProxy:
    """代理类：访问 Colors.XXX 时自动转发到当前主题的 palette"""
    _palette: ThemePalette = DARK_PALETTE

    def __getattr__(self, name: str):
        upper = name.upper()
        mapping = {
            "INK": "canvas", "VELVET": "background", "SLATE": "surface",
            "CHARCOAL": "surface_hover", "GOLD": "accent", "GOLD_HOVER": "accent_hover",
            "GOLD_PRESS": "accent_press", "GOLD_MUTED": "accent_muted",
            "PARCHMENT": "text_primary", "ASH": "text_secondary", "CHAR": "text_disabled",
            "EMBER": "error", "MOSS": "success", "AMBER": "warning",
            "DIVIDER": "divider", "GOLDEN_SPINE": "accent",
            # 新增语义别名（新代码优先用这些）
            "SURFACE_SUNKEN": "surface_sunken", "SURFACE_ELEVATED": "surface_elevated",
            "OUTLINE": "outline", "OUTLINE_STRONG": "outline_strong",
            "HAIRLINE": "divider", "DIVIDER_STRONG": "divider_strong",
            "ACCENT_SOFT": "accent_soft", "TEXT_INVERSE": "text_inverse",
            "INFO": "info", "SCRIM": "scrim", "SHADOW": "shadow",
            "LINK": "link", "LINK_HOVER": "link_hover",
        }
        attr_name = mapping.get(upper, name.lower())
        return getattr(self._palette, attr_name, None)

    @classmethod
    def set_palette(cls, p: ThemePalette) -> None:
        cls._palette = p


Colors = _ColorsProxy()


# ═══════════════════════════════════════════════════════════════
# Theme Manager
# ═══════════════════════════════════════════════════════════════

class ThemeManager:
    """单例主题管理器——负责全局主题切换"""

    _instance: "ThemeManager | None" = None

    def __new__(cls) -> "ThemeManager":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._mode = ThemeMode.LIGHT
            cls._instance._palette = LIGHT_PALETTE
            _ColorsProxy.set_palette(cls._instance._palette)  # ← 同步代理
        return cls._instance

    @property
    def mode(self) -> ThemeMode:
        return self._mode

    @property
    def palette(self) -> ThemePalette:
        return self._palette

    @property
    def is_dark(self) -> bool:
        return self._mode == ThemeMode.DARK

    def toggle(self) -> ThemePalette:
        """切换主题并返回新 palette"""
        if self._mode == ThemeMode.DARK:
            self._mode = ThemeMode.LIGHT
            self._palette = LIGHT_PALETTE
        else:
            self._mode = ThemeMode.DARK
            self._palette = DARK_PALETTE

        _ColorsProxy.set_palette(self._palette)
        return self._palette

    def set_mode(self, mode: ThemeMode) -> ThemePalette:
        self._mode = mode
        self._palette = DARK_PALETTE if mode == ThemeMode.DARK else LIGHT_PALETTE
        _ColorsProxy.set_palette(self._palette)
        return self._palette

    @staticmethod
    def get_toggle_icon() -> str:
        """返回主题切换按钮图标"""
        return "亮色主题" if theme_manager.is_dark else "暗色主题"


theme_manager = ThemeManager()


# ═══════════════════════════════════════════════════════════════
# Palette Builder
# ═══════════════════════════════════════════════════════════════

def build_palette(tp: ThemePalette) -> QPalette:
    """从 ThemePalette 构建 QPalette"""
    p = QPalette()
    p.setColor(QPalette.ColorRole.Window, tp.background)
    p.setColor(QPalette.ColorRole.WindowText, tp.text_primary)
    p.setColor(QPalette.ColorRole.Base, tp.surface)
    p.setColor(QPalette.ColorRole.AlternateBase, tp.surface_hover)
    p.setColor(QPalette.ColorRole.Text, tp.text_primary)
    p.setColor(QPalette.ColorRole.Button, tp.surface)
    p.setColor(QPalette.ColorRole.ButtonText, tp.text_primary)
    p.setColor(QPalette.ColorRole.Highlight, tp.accent)
    p.setColor(QPalette.ColorRole.HighlightedText, _contrast_text(tp.accent))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, tp.text_disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, tp.text_disabled)
    p.setColor(QPalette.ColorRole.ToolTipBase, tp.surface_elevated)
    p.setColor(QPalette.ColorRole.ToolTipText, tp.text_primary)
    p.setColor(QPalette.ColorRole.Link, tp.link)
    p.setColor(QPalette.ColorRole.LinkVisited, tp.link_hover)

    # ── 新增：让 palette(role) 型 QSS 与原生控件（滑块/表头/滚动条）跟随主题 ──
    p.setColor(QPalette.ColorRole.Mid, tp.divider)          # QSS palette(mid) → 细线
    p.setColor(QPalette.ColorRole.Midlight, tp.outline)
    p.setColor(QPalette.ColorRole.Dark, tp.divider_strong)
    p.setColor(QPalette.ColorRole.Light, tp.surface_elevated)
    p.setColor(QPalette.ColorRole.Shadow, tp.divider_strong)
    p.setColor(QPalette.ColorRole.BrightText, tp.text_inverse)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, tp.text_disabled)
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Base, tp.surface_sunken)
    return p


def _contrast_text(bg: QColor) -> QColor:
    """根据背景亮度返回黑/白文字色"""
    luminance = 0.299 * bg.red() + 0.587 * bg.green() + 0.114 * bg.blue()
    return QColor("#0d0d0d") if luminance > 128 else QColor("#ffffff")


# ═══════════════════════════════════════════════════════════════
# Stylesheet Builder
# ═══════════════════════════════════════════════════════════════
def build_stylesheet(tp: ThemePalette) -> str:
    """生成全局样式表。

    视觉原则（文档型应用）：
    1. **细线优先**：层次用 1px 描边与留白表达，不用大面积色块；
    2. **无焦点矩形**：可聚焦控件显式给出 border，杜绝原生虚线焦点框；
    3. **只用令牌**：颜色全部来自 ThemePalette，禁止裸色值；
    4. **原生优先**：只调外观属性，不改控件行为与绘制结构。
    """
    c = tp
    hair = hairline(tp)
    hair_strong = hairline(tp, strong=True)
    on_accent = _contrast_text(c.accent)

    return f"""
/* ── 全局重置 ─────────────────────────────── */
QWidget {{
    background-color: {c.background.name()};
    color: {c.text_primary.name()};
    font-family: "IBM Plex Sans", "Microsoft YaHei", sans-serif;
    font-size: {TYPE_BODY}pt;
    selection-background-color: {rgba(c.accent, 0.28)};
    selection-color: {c.text_primary.name()};
}}

/* 焦点只保留描边提示，不画焦点矩形 */
QAbstractItemView:focus, QAbstractButton:focus, QComboBox:focus,
QLineEdit:focus, QSpinBox:focus, QTextEdit:focus, QPlainTextEdit:focus {{
    outline: none;
}}
QAbstractSpinBox {{
    background: {c.surface_sunken.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_SM}px;
    padding-right: 2px;
}}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {{
    width: 13px; border: none; background: transparent;
}}
QAbstractSpinBox::up-arrow {{
    image: none;
    border-left: 3px solid transparent;
    border-right: 3px solid transparent;
    border-bottom: 4px solid {c.text_secondary.name()};
    width: 0; height: 0;
}}
QAbstractSpinBox::down-arrow {{
    image: none;
    border-left: 3px solid transparent;
    border-right: 3px solid transparent;
    border-top: 4px solid {c.text_secondary.name()};
    width: 0; height: 0;
}}

/* ── 滚动条：无轨道、细手柄 ───────────────── */
QScrollBar:vertical {{
    background: transparent;
    width: 10px; margin: 0; border: none;
}}
QScrollBar::handle:vertical {{
    background: {rgba(c.outline_strong, 0.8)};
    min-height: 32px; border-radius: 3px; margin: 2px;
}}
QScrollBar::handle:vertical:hover {{ background: {rgba(c.accent, 0.85)}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

QScrollBar:horizontal {{
    background: transparent;
    height: 10px; margin: 0; border: none;
}}
QScrollBar::handle:horizontal {{
    background: {rgba(c.outline_strong, 0.8)};
    min-width: 32px; border-radius: 3px; margin: 2px;
}}
QScrollBar::handle:horizontal:hover {{ background: {rgba(c.accent, 0.85)}; }}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{ background: transparent; }}

/* ── 进度条：细、无边框、无渐变 ───────────── */
QProgressBar {{
    background: {c.surface_sunken.name()};
    border: none;
    border-radius: 2px; height: 5px; max-height: 5px;
    text-align: center; font-size: {TYPE_MICRO}pt;
    color: {c.text_secondary.name()};
}}
QProgressBar::chunk {{
    background: {c.accent.name()};
    border-radius: 2px;
}}

/* ── 按钮：默认=次级（细线），#primaryBtn=主行动 ───────── */
QPushButton {{
    background: {c.surface.name()};
    color: {c.text_primary.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
    padding: 6px 14px;
    min-height: 20px;
    font-weight: {WEIGHT_MEDIUM};
    letter-spacing: 0.2px;
}}
QPushButton:hover {{
    background: {c.surface_hover.name()};
    border-color: {c.outline_strong.name()};
}}
QPushButton:pressed {{
    background: {c.surface_sunken.name()};
    border-color: {c.accent_press.name()};
}}
QPushButton:disabled {{
    background: {c.surface.name()};
    color: {c.text_disabled.name()};
    border-color: {c.outline.name()};
}}
QPushButton::menu-indicator {{ image: none; width: 0; }}

QPushButton#primaryBtn {{
    background: {c.accent.name()};
    color: {on_accent.name()};
    border: 1px solid {c.accent.name()};
    font-weight: {WEIGHT_SEMIBOLD};
    padding: 7px 18px;
}}
QPushButton#primaryBtn:hover {{
    background: {c.accent_hover.name()};
    border-color: {c.accent_hover.name()};
}}
QPushButton#primaryBtn:pressed {{
    background: {c.accent_press.name()};
    border-color: {c.accent_press.name()};
}}
QPushButton#primaryBtn:disabled {{
    background: {c.accent_muted.name()};
    color: {c.text_disabled.name()};
    border-color: {c.accent_muted.name()};
}}

/* 幽灵按钮：无底无边，用于工具栏 / 列表行内动作 */
QPushButton#ghostBtn {{
    background: transparent;
    border: 1px solid transparent;
    color: {c.text_secondary.name()};
    padding: 5px 10px;
}}
QPushButton#ghostBtn:hover {{
    background: {c.surface_hover.name()};
    color: {c.text_primary.name()};
}}
QPushButton#ghostBtn:pressed {{ background: {c.surface_sunken.name()}; }}
QPushButton#ghostBtn:checked {{
    background: {c.accent_muted.name()};
    color: {c.accent_press.name()};
    border-color: {c.accent_soft.name()};
}}

/* 危险动作：默认低调，hover 才着色 */
QPushButton#dangerBtn {{
    background: transparent;
    border: 1px solid {hair.name()};
    color: {c.error.name()};
}}
QPushButton#dangerBtn:hover {{
    background: {c.error_muted.name()};
    border-color: {c.error.name()};
}}

/* ── 工具按钮 ─────────────────────────────── */
QToolButton {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {RADIUS_SM}px;
    padding: 4px 6px;
    color: {c.text_secondary.name()};
}}
QToolButton:hover {{
    background: {c.surface_hover.name()};
    color: {c.text_primary.name()};
}}
QToolButton:pressed {{ background: {c.surface_sunken.name()}; }}
QToolButton:checked {{
    background: {c.accent_muted.name()};
    color: {c.accent_press.name()};
}}
QToolButton::menu-indicator {{ image: none; width: 0; }}

/* ── 输入框 ───────────────────────────────── */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {{
    background: {c.surface_sunken.name()};
    color: {c.text_primary.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_SM}px;
    padding: 5px 9px;
    min-height: 20px;
    font-family: "IBM Plex Sans", "Microsoft YaHei", sans-serif;
    font-size: {TYPE_BODY}pt;
}}
QLineEdit:hover, QComboBox:hover {{ border-color: {c.outline_strong.name()}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus,
QComboBox:focus, QDateEdit:focus {{
    border-color: {c.accent.name()};
    background: {c.surface.name()};
}}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
    background: {c.surface.name()};
    color: {c.text_disabled.name()};
    border-color: {c.outline.name()};
}}
QLineEdit[readOnly="true"] {{
    background: transparent;
    border-color: transparent;
}}
QTextEdit, QPlainTextEdit {{
    background: {c.surface_sunken.name()};
    color: {c.text_primary.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
    padding: 8px 10px;
}}
QTextEdit:focus, QPlainTextEdit:focus {{ border-color: {c.accent.name()}; }}

QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox::down-arrow {{
    image: none;
    border-left: 4px solid transparent;
    border-right: 4px solid transparent;
    border-top: 4px solid {c.text_secondary.name()};
    margin-right: 8px;
}}
QComboBox QAbstractItemView {{
    background: {c.surface_elevated.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
    padding: 4px;
    selection-background-color: {c.accent_muted.name()};
    selection-color: {c.accent_press.name()};
    outline: none;
}}

/* ── 标签页 ───────────────────────────────── */
QTabWidget::pane {{
    background: {c.background.name()};
    border: none;
    border-top: 1px solid {hair.name()};
}}
QTabBar::tab {{
    background: transparent;
    color: {c.text_secondary.name()};
    border: none; padding: 9px 18px; margin-right: 2px;
    font-size: {TYPE_BODY}pt;
    border-bottom: 2px solid transparent;
}}
QTabBar::tab:selected {{
    color: {c.accent.name()};
    background: transparent;
    border-bottom: 2px solid {c.accent.name()};
}}
QTabBar::tab:hover:!selected {{
    color: {c.text_primary.name()};
    background: {c.surface_hover.name()};
}}

/* ── 分组框（细线，不用色块）──────────────── */
QGroupBox {{
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
    margin-top: 12px; padding: 12px 10px 8px 10px;
    font-weight: {WEIGHT_SEMIBOLD};
    color: {c.accent.name()};
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 12px; padding: 0 6px;
    background: transparent;
}}

/* ── 列表 / 树 / 表格 ─────────────────────── */
QListView, QTreeView, QTableView, QListWidget, QTreeWidget, QTableWidget {{
    background: transparent;
    border: none;
    outline: none;
    alternate-background-color: {rgba(c.surface_hover, 0.6)};
}}
QListView::item, QTreeView::item, QListWidget::item, QTreeWidget::item {{
    padding: 5px 8px;
    border-radius: {RADIUS_SM}px;
    color: {c.text_primary.name()};
}}
QListView::item:hover, QTreeView::item:hover,
QListWidget::item:hover, QTreeWidget::item:hover {{
    background: {c.surface_hover.name()};
}}
QListView::item:selected, QTreeView::item:selected,
QListWidget::item:selected, QTreeWidget::item:selected {{
    background: {c.accent_muted.name()};
    color: {c.text_primary.name()};
}}
QHeaderView {{ background: transparent; border: none; }}
QHeaderView::section {{
    background: transparent;
    color: {c.text_secondary.name()};
    border: none;
    border-bottom: 1px solid {hair.name()};
    padding: 6px 8px;
    font-size: {TYPE_META}pt;
    font-weight: {WEIGHT_MEDIUM};
}}
QTableView {{ gridline-color: {rgba(hair, 0.7)}; }}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* ── 分隔线 ───────────────────────────────── */
QSplitter::handle {{ background: {hair.name()}; }}
QSplitter::handle:hover {{ background: {c.accent.name()}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}

/* ── 滑块 ─────────────────────────────────── */
QSlider::groove:horizontal {{
    background: {c.surface_sunken.name()};
    height: 3px; border-radius: 1px;
}}
QSlider::sub-page:horizontal {{ background: {c.accent.name()}; border-radius: 1px; }}
QSlider::handle:horizontal {{
    background: {c.accent.name()};
    border: none; width: 11px; height: 11px;
    margin: -4px 0; border-radius: 5px;
}}
QSlider::handle:horizontal:hover {{ background: {c.accent_hover.name()}; }}

/* ── 菜单 / 弹层 ──────────────────────────── */
QMenu {{
    background: {c.surface_elevated.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
    padding: 6px;
}}
QMenu::item {{
    padding: 6px 18px 6px 12px;
    border-radius: {RADIUS_SM}px;
    color: {c.text_primary.name()};
}}
QMenu::item:selected {{ background: {c.accent_muted.name()}; color: {c.accent_press.name()}; }}
QMenu::item:disabled {{ color: {c.text_disabled.name()}; }}
QMenu::separator {{ height: 1px; background: {hair.name()}; margin: 5px 8px; }}
QMenuBar {{ background: transparent; }}
QMenuBar::item {{ background: transparent; padding: 5px 10px; border-radius: {RADIUS_SM}px; }}
QMenuBar::item:selected {{ background: {c.surface_hover.name()}; }}

/* ── 工具提示 ─────────────────────────────── */
QToolTip {{
    background: {c.surface_elevated.name()};
    color: {c.text_primary.name()};
    border: 1px solid {c.outline_strong.name()};
    padding: 5px 9px;
    border-radius: {RADIUS_SM}px;
    font-size: {TYPE_META}pt;
}}

/* ── 状态栏 / 对话框 / 滚动区 ─────────────── */
QStatusBar {{
    background: {c.background.name()};
    border-top: 1px solid {hair_strong.name()};
    color: {c.text_secondary.name()};
    font-size: {TYPE_META}pt;
}}
QStatusBar::item {{ border: none; }}
QDialog {{ background: {c.background.name()}; }}
QMessageBox {{ background: {c.background.name()}; }}
QMessageBox QLabel {{ background: transparent; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}

/* ── 标签（保留旧 id，新增语义 id）─────────── */
QLabel {{ background: transparent; }}
QLabel#statusLabel {{
    color: {c.text_secondary.name()};
    font-size: {TYPE_META}pt;
}}
QLabel#brandLabel {{
    font-family: "Cormorant Garamond", "Microsoft YaHei", serif;
    font-size: {TYPE_TITLE}pt; font-weight: {WEIGHT_SEMIBOLD};
    color: {c.accent.name()}; letter-spacing: 1px;
    background: transparent;
}}
QLabel#fileLabel {{
    color: {c.text_secondary.name()};
    font-size: {TYPE_META}pt; padding: 6px 0;
}}
/* 新语义标签 —— 供 components/ 与业务页面复用 */
QLabel#pageTitle {{
    font-family: "Cormorant Garamond", "Microsoft YaHei", serif;
    font-size: {TYPE_TITLE}pt; font-weight: {WEIGHT_SEMIBOLD};
    color: {c.text_primary.name()};
    background: transparent;
}}
QLabel#sectionTitle {{
    font-size: {TYPE_SUBTITLE}pt; font-weight: {WEIGHT_SEMIBOLD};
    color: {c.text_primary.name()};
    background: transparent;
}}
QLabel#cardTitle {{
    font-size: {TYPE_BODY_LG}pt; font-weight: {WEIGHT_MEDIUM};
    color: {c.text_primary.name()};
    background: transparent;
}}
QLabel#metaLabel {{
    font-size: {TYPE_META}pt; color: {c.text_secondary.name()};
    background: transparent;
}}
QLabel#captionLabel {{
    font-size: {TYPE_MICRO}pt; color: {c.text_disabled.name()};
    background: transparent;
}}
QLabel#dangerLabel {{ color: {c.error.name()}; background: transparent; }}
QLabel#successLabel {{ color: {c.success.name()}; background: transparent; }}
QLabel#warningLabel {{ color: {c.warning.name()}; background: transparent; }}

/* ═══════════════════════════════════════════════════════════════
   组件库（src/ui/base/components/）—— 页面只放控件，不写样式
   ═══════════════════════════════════════════════════════════════ */

/* ── Card：1px 细线 + 小圆角，无重投影 ─────── */
QFrame#dsCard {{
    background: {c.surface.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
}}
QFrame#dsCard[hovered="true"] {{
    border-color: {c.outline_strong.name()};
    background: {c.surface_hover.name()};
}}
QFrame#dsCard[tone="sunken"] {{
    background: {c.surface_sunken.name()};
    border-color: {c.outline.name()};
}}
QFrame#dsCard[tone="plain"] {{
    background: transparent;
    border-color: transparent;
}}

/* ── SectionHeader ────────────────────────── */
QLabel#dsSectionTitle {{
    font-size: {TYPE_SUBTITLE}pt;
    font-weight: {WEIGHT_SEMIBOLD};
    color: {c.text_primary.name()};
    background: transparent;
}}
QLabel#dsSectionCaption {{
    font-size: {TYPE_META}pt;
    color: {c.text_secondary.name()};
    background: transparent;
}}
QLabel#dsSectionEyebrow {{
    font-size: {TYPE_MICRO}pt;
    font-weight: {WEIGHT_MEDIUM};
    color: {c.accent.name()};
    letter-spacing: 1px;
    background: transparent;
}}

/* ── StatusBadge：胶囊 + 6px 语义圆点 ─────── */
QWidget#dsBadge {{
    border-radius: 9px;
    border: 1px solid {hair.name()};
    background: {c.surface_hover.name()};
}}
QWidget#dsBadge[tone="neutral"] {{
    background: {c.surface_hover.name()};
    border-color: {hair.name()};
}}
QWidget#dsBadge[tone="accent"] {{
    background: {c.accent_muted.name()};
    border-color: {rgba(c.accent, 0.26)};
}}
QWidget#dsBadge[tone="success"] {{
    background: {c.success_muted.name()};
    border-color: {rgba(c.success, 0.28)};
}}
QWidget#dsBadge[tone="warning"] {{
    background: {c.warning_muted.name()};
    border-color: {rgba(c.warning, 0.30)};
}}
QWidget#dsBadge[tone="error"] {{
    background: {c.error_muted.name()};
    border-color: {rgba(c.error, 0.30)};
}}
QWidget#dsBadge[tone="info"] {{
    background: {c.info_muted.name()};
    border-color: {rgba(c.info, 0.28)};
}}
QLabel#dsBadgeText {{
    background: transparent;
    font-size: {TYPE_MICRO}pt;
    font-weight: {WEIGHT_MEDIUM};
    color: {c.text_secondary.name()};
}}
QWidget#dsBadge[tone="accent"] QLabel#dsBadgeText {{ color: {c.accent_press.name()}; }}
QWidget#dsBadge[tone="success"] QLabel#dsBadgeText {{ color: {c.success.name()}; }}
QWidget#dsBadge[tone="warning"] QLabel#dsBadgeText {{ color: {c.warning.name()}; }}
QWidget#dsBadge[tone="error"] QLabel#dsBadgeText {{ color: {c.error.name()}; }}
QWidget#dsBadge[tone="info"] QLabel#dsBadgeText {{ color: {c.info.name()}; }}

/* ── EmptyState：图标 + 标题 + 一句话 + 动作 ─ */
QLabel#dsEmptyIcon {{ background: transparent; }}
QLabel#dsEmptyTitle {{
    font-size: {TYPE_BODY_LG}pt;
    font-weight: {WEIGHT_SEMIBOLD};
    color: {c.text_secondary.name()};
    background: transparent;
}}
QLabel#dsEmptyText {{
    font-size: {TYPE_META}pt;
    color: {c.text_disabled.name()};
    background: transparent;
}}

/* ── SearchField：原生 QLineEdit 套壳，无自绘 ─ */
QFrame#dsSearchField {{
    background: {c.surface_sunken.name()};
    border: 1px solid {hair.name()};
    border-radius: {RADIUS_MD}px;
}}
QFrame#dsSearchField[focused="true"] {{
    border-color: {c.accent.name()};
    background: {c.surface.name()};
}}
QLineEdit#dsSearchInput {{
    background: transparent;
    border: none;
    padding: 0;
    min-height: 18px;
    color: {c.text_primary.name()};
    font-size: {TYPE_BODY}pt;
    selection-background-color: {rgba(c.accent, 0.28)};
}}
QLineEdit#dsSearchInput:focus {{ border: none; background: transparent; }}
QToolButton#dsSearchClear {{
    background: transparent;
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 2px;
}}
QToolButton#dsSearchClear:hover {{ background: {c.surface_hover.name()}; }}

/* ── ToolbarButton：图标/图标+文字，有 hover 与 checked ─ */
QToolButton#dsToolbarBtn {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: {RADIUS_SM}px;
    padding: 4px 6px;
    color: {c.text_secondary.name()};
    font-size: {TYPE_META}pt;
}}
QToolButton#dsToolbarBtn:hover {{
    background: {c.surface_hover.name()};
    color: {c.text_primary.name()};
}}
QToolButton#dsToolbarBtn:pressed {{ background: {c.surface_sunken.name()}; }}
QToolButton#dsToolbarBtn:checked {{
    background: {c.accent_muted.name()};
    color: {c.accent_press.name()};
    border-color: {rgba(c.accent, 0.22)};
}}
QToolButton#dsToolbarBtn:disabled {{ color: {c.text_disabled.name()}; }}
QToolButton#dsToolbarBtn::menu-indicator {{ image: none; width: 0; }}

/* primary 角色：实心强调底（主行动，如「翻译」），文字用对比色 */
QToolButton#dsToolbarBtn[role="primary"] {{
    background: {c.accent.name()};
    color: {c.text_inverse.name()};
    border-color: {c.accent.name()};
}}
QToolButton#dsToolbarBtn[role="primary"]:hover {{
    background: {c.accent_hover.name()};
    border-color: {c.accent_hover.name()};
    color: {c.text_inverse.name()};
}}
QToolButton#dsToolbarBtn[role="primary"]:pressed {{
    background: {c.accent_press.name()};
    border-color: {c.accent_press.name()};
}}
QToolButton#dsToolbarBtn[role="primary"]:disabled {{
    background: {c.accent_muted.name()};
    border-color: transparent;
    color: {c.text_disabled.name()};
}}

/* ═══════════════════════════════════════════════════════════════
   页面骨架（标题栏 / 标签行 / 状态条 / 画布）
   业务页面只设 objectName，不写内联 QSS —— 主题切换时无需逐控件重刷
   ═══════════════════════════════════════════════════════════════ */

/* 窗口画布：最外层，比页面底色深一档（分层靠明度不靠投影） */
QWidget#dsCanvas {{ background: {c.canvas.name()}; }}

/* 标题栏（全宽第一笔）：底色同页面，底边 1px 强分隔（§6.3） */
QWidget#dsTitleBar {{
    background: {c.background.name()};
    border-bottom: 1px solid {hair_strong.name()};
}}
/* 品牌字标：全项目仅此与启动页使用「金 + 衬线」签章 */
QLabel#dsBrandLabel {{
    color: {c.accent.name()};
    background: transparent;
    padding: 0 {SPACE_SM}px;
}}
/* 缩放比例：等宽只读数字，不做按钮 */
QLabel#dsZoomLabel {{
    color: {c.text_secondary.name()};
    font-size: {TYPE_MICRO}pt;
    background: transparent;
}}

/* 书架主体容器 */
QWidget#dsShelfHost {{ background: {c.background.name()}; }}

/* 阅读器次级条（标签行）：底边 1px 细线（§6.8 标签页） */
QWidget#dsTabRow {{
    background: {c.background.name()};
    border-bottom: 1px solid {hair.name()};
}}
/* 页码：右 25% 只读统计区，等宽数字 */
QLabel#dsPageIndicator {{
    color: {c.text_secondary.name()};
    font-size: {TYPE_MICRO}pt;
    background: transparent;
    padding-right: {SPACE_XS}px;
}}

/* 底部状态条：文字 + 进度，上边线由 Divider 组件绘制 */
QWidget#dsStatusBar {{ background: {c.background.name()}; }}
QLabel#dsStatusLabel {{
    color: {c.text_secondary.name()};
    font-size: {TYPE_META}pt;
    background: transparent;
}}
QLabel#dsStatusError {{
    color: {c.error.name()};
    font-size: {TYPE_META}pt;
    background: transparent;
}}

/* 任务历史行状态：语义色只出现在这行小字上（§3.2 铁律 6） */
QLabel#dsTaskOk {{
    font-size: {TYPE_MICRO}pt;
    color: {c.success.name()};
    background: transparent;
}}
QLabel#dsTaskFail {{
    font-size: {TYPE_MICRO}pt;
    color: {c.error.name()};
    background: transparent;
}}
QLabel#dsTaskWarn {{
    font-size: {TYPE_MICRO}pt;
    color: {c.warning.name()};
    background: transparent;
}}
QLabel#dsTaskMuted {{
    font-size: {TYPE_MICRO}pt;
    color: {c.text_disabled.name()};
    background: transparent;
}}

/* ── 文档标签页（§6.8）：选中 = surface 底 + 底边 2px accent（唯一允许的粗线）── */
QFrame#dsDocTab {{
    background: transparent;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0;
}}
QFrame#dsDocTab:hover {{ background: {c.surface_hover.name()}; }}
QFrame#dsDocTab[active="true"] {{
    background: {c.surface.name()};
    border-bottom: 2px solid {c.accent.name()};
}}
QLabel#dsDocTabLabel {{
    background: transparent;
    color: {c.text_secondary.name()};
}}
QFrame#dsDocTab[active="true"] QLabel#dsDocTabLabel {{
    color: {c.text_primary.name()};
    font-weight: {WEIGHT_MEDIUM};
}}

/* 标签溢出滚动按钮：图标来自图标库，不用字符符号 */
QToolButton#dsTabScrollBtn {{
    background: transparent;
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 0;
}}
QToolButton#dsTabScrollBtn:hover {{ background: {c.surface_hover.name()}; }}
QToolButton#dsTabScrollBtn:disabled {{ background: transparent; }}

/* 标签关闭按钮：无边框 ghost，hover 才出浅底 */
QPushButton#dsTabClose {{
    background: transparent;
    border: none;
    border-radius: {RADIUS_SM}px;
    padding: 0;
}}
QPushButton#dsTabClose:hover {{ background: {c.surface_hover.name()}; }}

/* ── 任务中心浮层（任务抽屉）：浮层底 + 1px 强描边，投影由 effect 给 ── */
QFrame#dsTaskPanel {{
    background: {c.canvas.name()};
    border: 1px solid {c.outline_strong.name()};
    border-radius: {RADIUS_LG}px;
}}
QLabel#dsTaskTitle {{
    font-size: {TYPE_SUBTITLE}pt;
    font-weight: {WEIGHT_SEMIBOLD};
    color: {c.text_primary.name()};
    background: transparent;
}}
QLabel#dsTaskSubtitle {{
    font-size: {TYPE_BODY_LG}pt;
    font-weight: {WEIGHT_MEDIUM};
    color: {c.text_secondary.name()};
    background: transparent;
}}
QLabel#dsTaskMeta {{
    font-size: {TYPE_META}pt;
    color: {c.text_secondary.name()};
    background: transparent;
}}
QLabel#dsTaskDoc {{
    font-size: {TYPE_BODY_LG}pt;
    font-weight: {WEIGHT_MEDIUM};
    color: {c.text_primary.name()};
    background: transparent;
}}
QLabel#dsTaskError {{
    font-size: {TYPE_META}pt;
    color: {c.error.name()};
    background: transparent;
}}
QLabel#dsTaskEmpty {{
    font-size: {TYPE_META}pt;
    color: {c.text_disabled.name()};
    background: transparent;
}}
"""


# ═══════════════════════════════════════════════════════════════
# 便捷函数（兼容旧代码）
# ═══════════════════════════════════════════════════════════════

def build_dark_palette() -> QPalette:
    return build_palette(DARK_PALETTE)


def build_light_palette() -> QPalette:
    return build_palette(LIGHT_PALETTE)


# 全局样式表别名（初始为暗色，由 App 启动时覆盖）
GLOBAL_STYLESHEET = build_stylesheet(DARK_PALETTE)

# 旧版引用兼容
GOLDEN_SPINE_STYLE = """
QFrame#goldenSpine {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1,
        stop: 0 rgba(180, 148, 61, 0),
        stop: 0.2 rgba(212, 168, 83, 255),
        stop: 0.8 rgba(212, 168, 83, 255),
        stop: 1 rgba(180, 148, 61, 0));
    border: none;
    min-width: 3px;
    max-width: 3px;
}
"""

# 分隔线样式（兼容旧代码）
# 这里用 palette(mid) 而不是写死色值：build_palette 已把 Mid 设为当前主题的 divider，
# 因此同一个常量在亮/暗主题下都会自动取到正确的细线颜色（旧实现写死 #2a2a30，
# 在羊皮纸主题下会变成一条突兀的深灰线）。
DIVIDER_STYLE = """
QFrame#sectionDivider, QLabel#sectionDivider {
    background: palette(mid);
    border: none;
    min-height: 1px;
    max-height: 1px;
}
"""
