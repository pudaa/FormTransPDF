"""
主窗口 — "Gilded Ink / Vellum" 双主题布局

┌──────────────────────────────────────────────────────────────────┐
│ ☰ FormTransPDF  适应 [+] [-] [⟲] [缩略图] │ [BabelDoc 翻译 ▾] [─][□][✕] │ ← 标题栏
├────────┬─────────────────────────────────────────────────────────┤
│ 可收起 │  [文档标签页 ...]   12 / 48   下载译文  [原文│译文]      │ ← 标签行
│ 侧边栏 │  ┌──────────────────────────────────────────────────┐   │
│ 280px  │  │           PDFViewer（多标签页）                    │   │
│        │  └──────────────────────────────────────────────────┘   │
├────────┴─────────────────────────────────────────────────────────┤
│ 状态文字 ...                       [即时翻译] [划词开关] │ [任务中心] │ ← 状态栏
└──────────────────────────────────────────────────────────────────┘

分工：顶栏只放页面级动作（视图/缩放/翻译模式）；即时翻译与划词开关属于
阅读辅助，落在底部信息栏；译文下载与原文/译文切换属于"当前文档"，
落在标签行且与文档绑定。
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

try:
    from PySide6 import shiboken6  # pip 安装的 PySide6 通常在此
except ImportError:  # conda 安装的 PySide6 把 shiboken6 作为顶层包
    import shiboken6
from PySide6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    QThread,
    QTimer,
    Qt,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QStackedWidget,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from src.core.library import STATUS_DONE, open_library
from src.core.library.migrate import migrate_once
from src.core.library.zotero import import_once as import_zotero_once
from src.core.library.titles import needs_title_zh
from src.core.library.zotero import (
    backfill_metadata,
    collapse_translation_duplicates,
    relink_missing_sources,
)
from src.core.paths import output_dir
from src.ui.services.signals import TranslationSignals
from src.core.translation.engine import TranslationEngine
from src.core.translation.records import (
    load_rough_sidecar,
    rough_sources_from_sidecar,
    rough_translations_from_sidecar,
    save_rough_sidecar,
)
from src.ui.base.components import Divider, ToolbarButton
from src.ui.base.icon_factory import svg_pixmap
from src.ui.base.theme import (
    CONTROL_HEIGHT_SM,
    HAIRLINE,
    ICON_SM,
    ICON_XS,
    RADIUS_MD,
    RADIUS_SM,
    SPACE_LG,
    SPACE_MD,
    SPACE_SM,
    SPACE_XL,
    SPACE_XS,
    STATUSBAR_HEIGHT,
    TOOLBAR_HEIGHT,
    TYPE_MICRO,
    WEIGHT_MEDIUM,
    ThemePalette,
    create_body_font,
    create_mono_font,
    hairline,
    theme_manager,
)
from src.ui.dialogs.quick_translate import QuickTranslateDialog
from src.ui.panels.settings import SettingsPanel
from src.ui.services.config_store import ConfigStore
from src.ui.pdf.cover import COVER_TRANSLATED, COVER_TRANSPARENT
from src.ui.pdf.viewer import PDFViewer
from src.ui.windows.history_flow import _HistoryFlowMixin
from src.ui.windows.minimap_controller import _MinimapControllerMixin
from src.ui.windows.sidebar_behavior import _SidebarBehaviorMixin
from src.ui.windows.translation_flow import _EngineLoader, _TranslationFlowMixin
from src.ui.windows.window_chrome import _WindowChromeMixin, TitleBar
from src.ui.widgets.document_tab_bar import DocumentTab, DocumentTabBar, _adjust_index
from src.ui.widgets.drop_zone import DropZone
from src.ui.widgets.library_panel import LibraryPanel
from src.ui.widgets.minimap import MinimapPanel
from src.ui.services.title_worker import TitleWorker
from src.ui.widgets.task_panel import TaskPanel
from src.ui.widgets.switch import Switch

logger = logging.getLogger(__name__)


# ═══════════════════════════════════════════════════════════════
# 输出目录（打包兼容）
# ═══════════════════════════════════════════════════════════════

class _UpdateCheckThread(QThread):
    """后台检查 GitHub 新版本，避免阻塞界面启动。"""

    found = Signal(object)   # ReleaseInfo | None
    failed = Signal(str)

    def run(self) -> None:  # noqa: D102
        try:
            from src import __version__
            from src.core.updater import check_update

            self.found.emit(check_update(__version__))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))





# ═══════════════════════════════════════════════════════════════
# 一体分段开关（阅读器顶栏 / 标签行专用，仅本文件使用）
# ═══════════════════════════════════════════════════════════════

class _SegmentSpec:
    """分段控件的一段：键 + 图标 + 文案（文案为空时只画图标）。"""

    __slots__ = ("key", "icon", "label")

    def __init__(self, key: str, icon: str = "", label: str = "") -> None:
        self.key = key
        self.icon = icon
        self.label = label


class _SegmentHandle:
    """单个分段的「按钮把手」——旧调用点按按钮语义读可用态。

    转发布局期外部脚本（_probe/smoke_ui.py）的 btn.isEnabled() 语义，
    不引入第二套公开 API。
    """

    def __init__(self, switch: "_SegmentedSwitch | _TranslateModeButton", key: str) -> None:
        self._switch = switch
        self._key = key

    def isEnabled(self) -> bool:  # noqa: N802 - 对齐 Qt 命名
        return self._switch.is_segment_enabled(self._key)

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802 - 对齐 Qt 命名
        self._switch.set_segment_enabled(self._key, bool(enabled))


class _SegmentedSwitch(QWidget):
    """一体分段开关：两段等宽、共用一条外框、中间没有分隔线。

    为什么自绘（与组件库 `_TabItem` 同一理由）：QSS 无法表达「两段共用外框、
    段间距为 0、只有选中段抬起」——分成两个 QToolButton 必然出现两道边框和一
    道缝，看起来仍是两个独立按钮。

    两个变体：

    - `VIEW`（原文 / 译文）：外层 surface_sunken + 1px hairline + RADIUS_SM；
      选中段 surface + 顶部 1px 内亮边（rgba 提亮，不是投影），未选中段沉底
      （与容器同色）——形态上是「一个开关的两档」。
    - `MODE`（BabelDoc 翻译 / 粗糙翻译）：同一容器形态，但选中段用 accent
      实心 + 反色文字，即「金色主行动语义只给当前选中项」。

    `clicked(str)` 只发段键，业务语义（执行任务 / 切换视图）由 MainWindow 决定。
    """

    clicked = Signal(str)

    VIEW = "view"
    MODE = "mode"

    _PAD_X = SPACE_SM      # 段内横向内距
    _GAP = SPACE_XS + 2    # 图标与文字间距

    def __init__(
        self,
        segments: list[_SegmentSpec],
        variant: str = VIEW,
        height: int = 26,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsSegmentSwitch")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # 无焦点矩形
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._segments = list(segments)
        self._variant = variant if variant in (self.VIEW, self.MODE) else self.VIEW
        self._mode = self._segments[0].key if self._segments else ""
        self._enabled = {seg.key: True for seg in self._segments}
        self._tips: dict[str, str] = {}
        self._hover = ""
        self._pressed = ""
        self._font = create_body_font(TYPE_MICRO, WEIGHT_MEDIUM)

    # ── 公开 API（仅本文件调用）──────────────────────────────

    def mode(self) -> str:
        return self._mode

    def set_mode(self, key: str) -> None:
        """只改显示态，不发 clicked —— 状态同步用，绝不触发业务。"""
        if key in self._enabled and key != self._mode:
            self._mode = key
            self.update()

    def is_segment_enabled(self, key: str) -> bool:
        return bool(self._enabled.get(key, False))

    def set_segment_enabled(self, key: str, enabled: bool) -> None:
        if key in self._enabled and self._enabled[key] != bool(enabled):
            self._enabled[key] = bool(enabled)
            self.update()

    def set_segment_tooltip(self, key: str, text: str) -> None:
        self._tips[key] = text
        if self._hover == key:
            self.setToolTip(text)

    def refresh_theme(self) -> None:
        self.update()

    # ── 几何 ────────────────────────────────────────────────

    def _segment_width(self) -> int:
        fm = QFontMetrics(self._font)
        widest = 0
        for seg in self._segments:
            width = self._PAD_X * 2
            if seg.icon:
                width += ICON_SM
            if seg.label:
                width += (self._GAP if seg.icon else 0) + fm.horizontalAdvance(seg.label)
            widest = max(widest, width)
        return widest

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        count = max(1, len(self._segments))
        return QSize(self._segment_width() * count + HAIRLINE * 2, self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        """窄窗口下允许压缩（文案改用省略号），但不低于"图标 + 内距"。"""
        count = max(1, len(self._segments))
        return QSize((ICON_SM + SPACE_XS * 2) * count + HAIRLINE * 2, self.height())

    def _segment_rect(self, index: int) -> QRectF:
        count = max(1, len(self._segments))
        width = self.width() / count
        return QRectF(index * width, 0.0, width, float(self.height()))

    def _key_at(self, x: float) -> str:
        if not self._segments:
            return ""
        count = len(self._segments)
        slot = max(1.0, self.width() / count)
        index = int(max(0.0, min(x, self.width() - 1)) // slot)
        return self._segments[min(index, count - 1)].key

    def _sync_tooltip(self) -> None:
        self.setToolTip(self._tips.get(self._hover, "") if self._hover else "")

    # ── 事件 ────────────────────────────────────────────────

    def leaveEvent(self, event) -> None:
        self._hover = ""
        self._pressed = ""
        self._sync_tooltip()
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:
        key = self._key_at(event.position().x())
        if key != self._hover:
            self._hover = key
            self._sync_tooltip()
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._key_at(event.position().x())
            self.update()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pressed, self._pressed = self._pressed, ""
            key = self._key_at(event.position().x())
            self.update()
            # 分段是开关不是按钮组：只认同一段内按下并抬起、且该段可用
            if key and key == pressed and self.is_segment_enabled(key):
                self.clicked.emit(key)
            return
        super().mouseReleaseEvent(event)

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:
        tp = theme_manager.palette
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        outer_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = float(RADIUS_SM)
        outer = QPainterPath()
        outer.addRoundedRect(outer_rect, radius, radius)

        # 1) 容器底：下沉井底（两段共用同一块底 → 一体感的来源）
        painter.fillPath(outer, tp.surface_sunken)

        # 2) 段内填色：裁到容器圆角内，段间距为 0、段间无分隔线
        painter.save()
        painter.setClipPath(outer)
        for index, seg in enumerate(self._segments):
            rect = self._segment_rect(index)
            selected = seg.key == self._mode
            enabled = self.is_segment_enabled(seg.key)
            hovered = enabled and self._hover == seg.key
            pressed = enabled and self._pressed == seg.key
            if selected:
                if self._variant == self.MODE:
                    fill = (
                        tp.accent_press if pressed
                        else (tp.accent_hover if hovered else tp.accent)
                    )
                else:
                    fill = tp.surface
                painter.fillRect(rect, fill)
                if self._variant == self.VIEW:
                    self._paint_top_sheen(painter, rect)
            elif hovered:
                painter.fillRect(rect, tp.surface_hover)
        painter.restore()

        # 3) 外框最后描：一条连续的 1px 线框住两段（不被选中段填色盖断）
        painter.setPen(QPen(hairline(tp), HAIRLINE))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(outer)

        # 4) 图标与文字：最后画，保证不被描边压住
        for index, seg in enumerate(self._segments):
            self._paint_segment_content(
                painter,
                seg,
                self._segment_rect(index),
                seg.key == self._mode,
                self.is_segment_enabled(seg.key),
                tp,
            )
        painter.end()

    def _paint_top_sheen(self, painter: QPainter, rect: QRectF) -> None:
        """选中段顶部 1px 内亮边：rgba 提亮造「抬起」，不用投影（卡片无投影）。"""
        light = (
            QColor(255, 255, 255, 34)
            if theme_manager.is_dark
            else QColor(255, 255, 255, 235)
        )
        painter.fillRect(
            QRectF(rect.left() + HAIRLINE, 1.0, rect.width() - HAIRLINE * 2, float(HAIRLINE)),
            light,
        )

    def _paint_segment_content(
        self,
        painter: QPainter,
        seg: _SegmentSpec,
        rect: QRectF,
        selected: bool,
        enabled: bool,
        tp: ThemePalette,
    ) -> None:
        if not enabled:
            color = tp.text_disabled
        elif self._variant == self.MODE and selected:
            color = tp.text_inverse
        elif selected or self._hover == seg.key:
            color = tp.text_primary
        else:
            color = tp.text_secondary

        fm = QFontMetrics(self._font)
        painter.setFont(self._font)
        icon_w = ICON_SM if seg.icon else 0
        gap = self._GAP if (seg.icon and seg.label) else 0
        # 窗口压窄时按可用宽度省略文案（宁可出省略号，也不让文字画出段外）
        available = int(rect.width() - self._PAD_X * 2 - icon_w - gap)
        label = seg.label
        if label and available > 0:
            label = fm.elidedText(label, Qt.TextElideMode.ElideRight, available)
        elif label:
            label = ""
        text_w = fm.horizontalAdvance(label) if label else 0
        x = rect.center().x() - (icon_w + gap + text_w) / 2.0

        if seg.icon:
            painter.drawPixmap(
                int(round(x)),
                int(round(rect.center().y() - ICON_SM / 2.0)),
                svg_pixmap(seg.icon, color, ICON_SM),
            )
            x += icon_w + gap
        if label:
            painter.setPen(QPen(color))
            baseline = rect.center().y() + (fm.ascent() - fm.descent()) / 2.0
            painter.drawText(QPointF(x, baseline), label)


# ═══════════════════════════════════════════════════════════════
# 翻译主行动按钮（一体：主体=执行当前模式 / 右侧窄下拉=选模式）
# ═══════════════════════════════════════════════════════════════

class _TranslateModePopup(QWidget):
    """翻译模式列表浮层（自绘）。

    为什么不用 QMenu：列表要「行尾打勾」（QMenu 的图标只能贴左边，非当前项还得
    塞透明占位来对齐），且 Qt 6.10+ 的 Win11 样式会给 QMenu 挂投影、圆角被窗口
    边缘裁成硬边 —— 与「卡片不投影 / 小圆角」的规范冲突。这里用 Qt.Popup 拿到
    「点外部自动关闭」，配色 / 圆角 / 字号全部取 theme 令牌。

    浮层只负责「选一个模式」：chosen(key) 由按钮接走，绝不碰业务。
    """

    chosen = Signal(str)

    _PAD = SPACE_XS + 2          # 浮层内距（与 QMenu 的 6px 同一档）
    _ROW_H = CONTROL_HEIGHT_SM   # 行高与控件高度同一档
    _ROW_PAD = SPACE_SM          # 行内横向内距
    _GAP = SPACE_XS + 2          # 图标与文字间距

    def __init__(
        self,
        segments: list[_SegmentSpec],
        current: str,
        font: QFont,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        # 独立浮窗：无系统边框、无投影（NoDropShadowWindowHint 挡住 Win11 阴影）
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)  # 关掉即回收
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # 无焦点矩形
        self.setMouseTracking(True)
        self._segments = list(segments)
        self._current = current
        self._font = QFont(font)
        self._hover = -1
        self.resize(self.sizeHint())

    # ── 几何 ────────────────────────────────────────────────

    def _label_width(self) -> int:
        fm = QFontMetrics(self._font)
        return max(
            (fm.horizontalAdvance(seg.label) for seg in self._segments), default=0
        )

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        width = (
            self._PAD * 2
            + self._ROW_PAD * 2
            + ICON_SM
            + self._GAP
            + self._label_width()
            + SPACE_LG
            + ICON_SM
        )
        rows = max(1, len(self._segments))
        return QSize(width, self._PAD * 2 + self._ROW_H * rows)

    def _row_rect(self, index: int) -> QRectF:
        return QRectF(
            float(self._PAD),
            float(self._PAD + index * self._ROW_H),
            float(self.width() - self._PAD * 2),
            float(self._ROW_H),
        )

    def _index_at(self, position) -> int:
        if not self._segments:
            return -1
        x = position.x()
        if x < self._PAD or x > self.width() - self._PAD:
            return -1
        y = position.y() - self._PAD
        if y < 0 or y >= self._ROW_H * len(self._segments):
            return -1
        return min(int(y // self._ROW_H), len(self._segments) - 1)

    # ── 事件 ────────────────────────────────────────────────

    def leaveEvent(self, event) -> None:
        if self._hover != -1:
            self._hover = -1
            self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:
        index = self._index_at(event.position())
        if index != self._hover:
            self._hover = index
            self.update()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        index = self._index_at(event.position())
        self._hover = -1
        if 0 <= index < len(self._segments):
            key = self._segments[index].key
            self.chosen.emit(key)   # 先发信号（选模式），再关浮层
            self.close()
            return
        self.update()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:
        tp = theme_manager.palette
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        outer_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = float(RADIUS_MD)
        outer = QPainterPath()
        outer.addRoundedRect(outer_rect, radius, radius)

        # 1) 面板底 + 1px 外框（与 QMenu 同一档：surface_elevated + outline）
        painter.fillPath(outer, tp.surface_elevated)
        painter.setPen(QPen(tp.outline, HAIRLINE))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(outer)

        # 2) 悬停行：surface_hover（与全局 hover 语义一致）
        painter.save()
        painter.setClipPath(outer)
        if 0 <= self._hover < len(self._segments):
            row = self._row_rect(self._hover)
            hover_path = QPainterPath()
            hover_path.addRoundedRect(row, float(RADIUS_SM), float(RADIUS_SM))
            painter.fillPath(hover_path, tp.surface_hover)
        painter.restore()

        # 3) 行内容：图标 + 文案 + 当前项行尾勾选
        fm = QFontMetrics(self._font)
        painter.setFont(self._font)
        for index, seg in enumerate(self._segments):
            row = self._row_rect(index)
            selected = seg.key == self._current
            color = tp.text_primary
            icon_y = int(round(row.center().y() - ICON_SM / 2.0))
            x = row.left() + self._ROW_PAD
            painter.drawPixmap(int(round(x)), icon_y, svg_pixmap(seg.icon, color, ICON_SM))
            x += ICON_SM + self._GAP
            baseline = row.center().y() + (fm.ascent() - fm.descent()) / 2.0
            painter.setPen(QPen(color))
            painter.drawText(QPointF(x, baseline), seg.label)
            if selected:
                painter.drawPixmap(
                    int(round(row.right() - self._ROW_PAD - ICON_SM)),
                    icon_y,
                    svg_pixmap("check", tp.accent, ICON_SM),
                )
        painter.end()


class _TranslateModeButton(QWidget):
    """翻译主行动按钮：一体容器 = 主体（执行当前模式）+ 右侧窄下拉（换模式）。

    为什么自绘：主体与下拉必须落在同一个 RADIUS_SM 圆角容器里、中间只有一条
    1px 半透明分隔线，且下拉区宽度固定 —— 拼两个 QToolButton 必然出现两道边框和
    一条缝（与 _SegmentedSwitch 分成两段就露馅是同一个理由）。

    语义分离（避免误触发整篇翻译）：

    - 点主体 → clicked(当前模式)：执行，业务语义由 MainWindow 决定；
    - 点下拉 → 浮层列表，选中只发 mode_selected(新模式)，绝不执行。

    兼容旧调用点：保留 set_mode / set_segment_enabled / is_segment_enabled /
    set_segment_tooltip 这组与分段开关同名的方法，_sync_* 无需分叉。
    """

    clicked = Signal(str)          # 主体：执行当前模式
    mode_selected = Signal(str)    # 下拉：只换模式

    _PAD_X = SPACE_SM        # 主体内横向内距
    _GAP = SPACE_XS + 2      # 图标与文字间距
    _CHEV_W = SPACE_XL       # 下拉区固定宽度（约 24px）

    def __init__(
        self,
        segments: list[_SegmentSpec],
        height: int = 28,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("dsTranslateModeButton")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # 无焦点矩形
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

        self._segments = list(segments)
        self._mode = self._segments[0].key if self._segments else ""
        self._enabled = {seg.key: True for seg in self._segments}
        self._tips: dict[str, str] = {}
        self._hover = ""      # "body" | "chev" | ""
        self._pressed = ""    # 同上
        self._open = False    # 下拉浮层展开时，下拉区保持按下色
        self._popup: _TranslateModePopup | None = None
        self._font = create_body_font(TYPE_MICRO, WEIGHT_MEDIUM)

    # ── 公开 API（与 _SegmentedSwitch 同名，调用点无需分叉）────────

    def mode(self) -> str:
        return self._mode

    def set_mode(self, key: str) -> None:
        """只改显示态，不发 clicked —— 状态同步用，绝不触发业务。"""
        if key in self._enabled and key != self._mode:
            self._mode = key
            self.updateGeometry()   # 主体宽度跟当前模式名走
            self.update()

    def is_segment_enabled(self, key: str) -> bool:
        return bool(self._enabled.get(key, False))

    def set_segment_enabled(self, key: str, enabled: bool) -> None:
        if key in self._enabled and self._enabled[key] != bool(enabled):
            self._enabled[key] = bool(enabled)
            self.update()

    def set_segment_tooltip(self, key: str, text: str) -> None:
        self._tips[key] = text
        if self._hover == "body" and key == self._mode:
            self.setToolTip(text)

    def refresh_theme(self) -> None:
        if self._popup is not None:
            self._popup.update()
        self.update()

    # ── 几何 ────────────────────────────────────────────────

    def _spec(self, key: str) -> _SegmentSpec | None:
        for seg in self._segments:
            if seg.key == key:
                return seg
        return None

    def _label(self) -> str:
        seg = self._spec(self._mode)
        return seg.label if seg is not None else ""

    def _icon(self) -> str:
        seg = self._spec(self._mode)
        return seg.icon if seg is not None else ""

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        fm = QFontMetrics(self._font)
        icon = self._icon()
        label = self._label()
        width = self._PAD_X * 2 + (ICON_SM if icon else 0)
        if icon and label:
            width += self._GAP
        if label:
            width += fm.horizontalAdvance(label)
        width += HAIRLINE + self._CHEV_W   # 分隔线 + 下拉区
        return QSize(width, self.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        """窄窗口下允许压缩（文案出省略号），但不低于「图标 + 下拉区」。"""
        return QSize(ICON_SM + self._PAD_X * 2 + HAIRLINE + self._CHEV_W, self.height())

    def _body_rect(self) -> QRectF:
        return QRectF(
            0.0,
            0.0,
            float(self.width() - self._CHEV_W - HAIRLINE),
            float(self.height()),
        )

    def _chev_rect(self) -> QRectF:
        return QRectF(
            float(self.width() - self._CHEV_W),
            0.0,
            float(self._CHEV_W),
            float(self.height()),
        )

    def _zone_at(self, position) -> str:
        return "chev" if position.x() >= self.width() - self._CHEV_W else "body"

    def _chevron_enabled(self) -> bool:
        """下拉是否可点：任一模式可用即可换（全不可用 = 无文档 / 未就绪）。"""
        return any(self._enabled.values())

    def _body_enabled(self) -> bool:
        return self.is_segment_enabled(self._mode)

    # ── 事件 ────────────────────────────────────────────────

    def _sync_tooltip(self) -> None:
        if self._hover == "chev":
            self.setToolTip("选择翻译模式")
        elif self._hover == "body":
            self.setToolTip(self._tips.get(self._mode, ""))
        else:
            self.setToolTip("")

    def leaveEvent(self, event) -> None:
        self._hover = ""
        self._pressed = ""
        self._sync_tooltip()
        self.update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event) -> None:
        zone = self._zone_at(event.position())
        if zone != self._hover:
            self._hover = zone
            self._sync_tooltip()
            self.update()
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._zone_at(event.position())
            self.update()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        pressed, self._pressed = self._pressed, ""
        zone = self._zone_at(event.position())
        self.update()
        if not zone or zone != pressed:   # 同一区域按下并抬起才算点击
            return
        if zone == "chev":
            if self._chevron_enabled():
                self._toggle_popup()
            return
        if self._body_enabled():
            self.clicked.emit(self._mode)

    # ── 下拉浮层 ────────────────────────────────────────────

    def build_popup(self) -> _TranslateModePopup:
        """构造下拉列表（不显示）：交互走 _toggle_popup，截图探针直接渲染它。"""
        self._close_popup()
        popup = _TranslateModePopup(self._segments, self._mode, self._font, self)
        popup.chosen.connect(self._on_popup_chosen)
        popup.destroyed.connect(self._on_popup_destroyed)
        self._popup = popup
        return popup

    def _toggle_popup(self) -> None:
        if self._popup is not None and self._popup.isVisible():
            self._close_popup()
            return
        popup = self.build_popup()
        self._open = True
        self.update()
        # 右对齐按钮右缘（落在下拉区正下方），间距一个 SPACE_XS
        anchor_x = self.mapToGlobal(QPoint(self.width(), 0)).x() - popup.width()
        anchor_y = self.mapToGlobal(QPoint(0, self.height())).y() + SPACE_XS
        popup.move(anchor_x, anchor_y)
        popup.show()

    def _close_popup(self) -> None:
        popup, self._popup = self._popup, None
        self._open = False
        self.update()
        if popup is not None:
            popup.close()

    def _on_popup_chosen(self, key: str) -> None:
        """列表选中：只切模式（不执行翻译，避免误触发整篇翻译）。"""
        self._popup = None
        self._open = False
        self.set_mode(key)
        self.update()
        self.mode_selected.emit(key)

    def _on_popup_destroyed(self, *_args) -> None:
        try:
            self._popup = None
            self._open = False
            self.update()
        except RuntimeError:   # C++ 对象已随窗口销毁
            pass

    # ── 绘制 ────────────────────────────────────────────────

    def paintEvent(self, event) -> None:
        tp = theme_manager.palette
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        outer_rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = float(RADIUS_SM)
        outer = QPainterPath()
        outer.addRoundedRect(outer_rect, radius, radius)

        body_on = self._body_enabled()
        chev_on = self._chevron_enabled()
        active = body_on or chev_on

        # 1) 容器底：金 = 每页唯一主行动位；全不可用退 accent_muted（同 QSS:disabled）
        painter.fillPath(outer, tp.accent if active else tp.accent_muted)

        # 2) 分区 hover / press：裁到圆角内，下拉区不越出容器圆角
        painter.save()
        painter.setClipPath(outer)
        for zone, rect, on in (
            ("body", self._body_rect(), body_on),
            ("chev", self._chev_rect(), chev_on),
        ):
            if not on:
                continue
            if self._pressed == zone:
                painter.fillRect(rect, tp.accent_press)
            elif self._hover == zone or (zone == "chev" and self._open):
                painter.fillRect(rect, tp.accent_hover)
        painter.restore()

        # 3) 主体与下拉之间的 1px 半透明分隔（不是第二条边框）
        sep = QColor(tp.text_inverse if active else tp.text_disabled)
        sep.setAlphaF(0.28 if active else 0.5)
        painter.fillRect(
            QRectF(
                float(self.width() - self._CHEV_W - HAIRLINE),
                0.0,
                float(HAIRLINE),
                float(self.height()),
            ),
            sep,
        )

        # 4) 内容最后画，保证不被填色 / 分隔线压住
        self._paint_body(painter, self._body_rect(), body_on, tp)
        self._paint_chevron(painter, self._chev_rect(), chev_on, tp)
        painter.end()

    def _paint_body(
        self, painter: QPainter, rect: QRectF, enabled: bool, tp: ThemePalette
    ) -> None:
        color = tp.text_inverse if enabled else tp.text_disabled
        fm = QFontMetrics(self._font)
        painter.setFont(self._font)
        icon = self._icon()
        icon_w = ICON_SM if icon else 0
        gap = self._GAP if (icon and self._label()) else 0
        # 窗口压窄时按可用宽度省略文案（宁可出省略号，也不让文字画出按钮外）
        available = int(rect.width() - self._PAD_X * 2 - icon_w - gap)
        label = self._label()
        if label and available > 0:
            label = fm.elidedText(label, Qt.TextElideMode.ElideRight, available)
        elif label:
            label = ""
        text_w = fm.horizontalAdvance(label) if label else 0
        x = rect.center().x() - (icon_w + gap + text_w) / 2.0
        if icon:
            painter.drawPixmap(
                int(round(x)),
                int(round(rect.center().y() - ICON_SM / 2.0)),
                svg_pixmap(icon, color, ICON_SM),
            )
            x += icon_w + gap
        if label:
            painter.setPen(QPen(color))
            baseline = rect.center().y() + (fm.ascent() - fm.descent()) / 2.0
            painter.drawText(QPointF(x, baseline), label)

    def _paint_chevron(
        self, painter: QPainter, rect: QRectF, enabled: bool, tp: ThemePalette
    ) -> None:
        color = tp.text_inverse if enabled else tp.text_disabled
        painter.drawPixmap(
            int(round(rect.center().x() - ICON_XS / 2.0)),
            int(round(rect.center().y() - ICON_XS / 2.0)),
            svg_pixmap("chevron-down", color, ICON_XS),
        )


# ═══════════════════════════════════════════════════════════════
# 主窗口
# ═══════════════════════════════════════════════════════════════

class MainWindow(
    _TranslationFlowMixin,
    _HistoryFlowMixin,
    _MinimapControllerMixin,
    _SidebarBehaviorMixin,
    _WindowChromeMixin,
    QMainWindow,
):
    """FormTransPDF 主窗口

    将各功能域 mixin 组合为完整主窗口：
    - _SidebarBehaviorMixin   侧边栏动画 / 缩放标签
    - _TranslationFlowMixin   翻译编排 / 即时翻译弹窗
    - _HistoryFlowMixin       历史记录回放
    - _MinimapControllerMixin 缩略图导航
    - _WindowChromeMixin      无边框窗口装饰（标题栏/缩放/圆角）
    """

    SIDEBAR_WIDTH = 280
    MIN_WINDOW_W = 900
    MIN_WINDOW_H = 600
    DEFAULT_W = 1400
    DEFAULT_H = 850

    def __init__(self, library=None) -> None:
        """library 可注入（测试用临时库）；默认打开应用数据目录下的文档库。"""
        super().__init__()
        self.setWindowTitle("FormTransPDF — PDF 论文翻译")
        self.setMinimumSize(self.MIN_WINDOW_W, self.MIN_WINDOW_H)
        self.resize(self.DEFAULT_W, self.DEFAULT_H)

        self._output_dir = output_dir()  # 旧版平铺输出目录（仅用于一次性迁移）
        self._library = library if library is not None else open_library()

        # 划词自动弹出即时翻译开关（工具栏可切换，持久化保存）
        self._config = ConfigStore()
        self._auto_popup_quick = self._config.get_bool("quick_translate_auto_popup")

        # 窗口图标已在 app.py 中通过 QApplication.setWindowIcon 统一设置，
        # Windows 任务栏图标需要 QApplication 级别的图标，此处不再重复设置。

        self._doc_tabs: list[DocumentTab] = []
        self._active_doc_index = -1
        # viewer 高度缓存（minimap 跟随重定位时避免重复重算面板）
        self._last_viewer_h: int | None = None
        self._sidebar_visible = True
        self._sidebar_anim: QVariantAnimation | None = None

        self._signals = TranslationSignals()
        self._engine = TranslationEngine()
        self._pending_translate = False  # 引擎就绪后自动续跑
        # 批量翻译队列（书架多选 → 顺序执行）
        self._batch_queue: list[int] = []
        self._batch_active = False
        self._batch_total = 0
        # 任务中心：批量队列的可视状态（第几篇 / 剩几篇 / 失败清单）
        self._batch_items: list[dict] = []
        self._batch_failures: list[dict] = []
        self._active_task_id = 0   # tasks 表里正在跑的那条记录
        self._engine_thread: threading.Thread | None = None
        self._engine_worker: _EngineLoader | None = None
        self._minimap: MinimapPanel | None = None  # 在 _build_ui 中创建
        self._minimap_synced = False  # 滚动条信号是否已连接
        # 跨 viewer 实例的文档会话共享池（布局 mono↔dual 重建时迁移，避免重新提取/翻译）
        self._rough_sessions: dict[str, dict] = {}
        self._quick_translate_dialog: QuickTranslateDialog | None = None
        self._settings_dialog = None
        self._translating_active = False
        # 顶栏翻译按钮当前模式（下拉里选定的执行目标；主体点下去就按它执行）
        self._translate_mode = "babel"
        # 工具栏 / 标签行的图标按钮：ToolbarButton 自管图标取色，主题切换时统一刷新
        self._tool_buttons: list = []

        self._build_ui()
        self._setup_window_chrome()
        self._connect_signals()
        self._migrate_legacy_history()  # 旧版平铺输出一次性入库（幂等）
        self._maintain_tasks()          # 上次崩溃残留的任务标记中断 + 清理过期历史
        self._reading_timer = QTimer(self)
        self._reading_timer.setSingleShot(True)
        self._reading_timer.timeout.connect(self._save_reading_state)

        # 标题译文：引擎就绪后后台补一批，完成即刷新书架（不阻塞启动/阅读）
        self._title_worker = TitleWorker(
            self._library, self._title_profile, parent=self
        )
        self._title_worker.finished.connect(self._on_titles_translated)

        # 页码标签：滚动时 120ms 防抖刷新（只读统计，不进阅读态持久化）
        self._page_label_synced = False
        self._page_timer = QTimer(self)
        self._page_timer.setSingleShot(True)
        self._page_timer.setInterval(120)
        self._page_timer.timeout.connect(self._update_page_label)

        self._import_zotero()           # 首次启动把 Zotero 库登记进书架
        self._show_page(self.LIBRARY_PAGE)
        self._refresh_library_caption()
        self._restore_session()         # 恢复上次打开的标签（可配置关闭）
        self._history.refresh()
        self.setAcceptDrops(True)
        self._start_engine_load()
        self._schedule_update_check()

    def closeEvent(self, event) -> None:
        """窗口关闭前清理：断开 PDF 查看器的视口跟踪信号并卸载文档。

        避免窗口销毁过程中 QPdfView 触发 resize/滚动等信号时，
        _on_viewport_changed 访问到已被 Qt 删除的 QPdfDocument，
        抛出 RuntimeError: Internal C++ object already deleted。

        同时关闭内置翻译引擎：确保 llama-server 子进程被回收，
        不留孤儿进程占显存（老大需求：不翻译时显存占用为零）。
        """
        self._save_reading_state()      # 关窗前落一次阅读位置
        if hasattr(self, "_viewer"):
            self._viewer.shutdown()
        try:
            from src.core.local_engine import get_local_engine
            get_local_engine().shutdown()
        except Exception:  # noqa: BLE001 - 退出清理失败不应阻止窗口关闭
            pass
        super().closeEvent(event)

    # ═══════════════════════════════════════════════════════════
    # UI 构建
    # ═══════════════════════════════════════════════════════════

    @property
    def _tp(self) -> ThemePalette:
        return theme_manager.palette

    def _create_viewer(self, kind: str = "mono"):
        """按查看器类型创建：dual=双视口（DualRoughViewer），mono=单视口（PDFViewer）。

        「输出模式」配置到查看器类型的映射由 _required_viewer_kind 决定 ——
        同一配置对粗糙翻译（原文视图）意味着左右双视口，对 BabelDoc 结果
        （译文视图）则意味着单视口渲染"已含双栏内容"的 PDF 文件。
        """
        if kind == "dual":
            from src.ui.pdf.dual_viewer import DualRoughViewer
            return DualRoughViewer()
        return PDFViewer()

    def _output_mode_config(self) -> str:
        """读取输出模式配置（"dual" | "mono"）。"""
        try:
            return str(self._settings.output_mode_combo.currentData() or "dual")
        except Exception:
            return str(
                self._config.get_str("output_mode") or "dual"
            )

    def _required_viewer_kind(self) -> str:
        """当前活动视图所需的查看器类型（"dual"=双视口 / "mono"=单视口）。

        同一「输出模式」配置映射为两种不同的呈现实现（配置合并但语义分流）：
        - 粗糙翻译（原文视图）：dual 配置 → 左右双视口（左原文透明层、右粗译覆盖）；
        - BabelDoc（译文视图）：无论 dual/mono，结果都是单个 PDF 文件 ——
          dual 结果本身已把原文+译文排成双栏同一页内，单视口渲染即可，
          不需要（也不应该）创建两个视口重复呈现同一文件。
        因此译文视图一律返回 mono；仅原文视图跟随输出模式配置。
        """
        tab = self._active_doc_tab()
        if tab is not None and tab.view == "result":
            return "mono"
        return self._output_mode_config()

    # ═══════════════════════════════════════════════════════════
    # 文档标签页状态（属性路由到活动标签，兼容既有代码读写）
    # ═══════════════════════════════════════════════════════════

    def _active_doc_tab(self) -> DocumentTab | None:
        """返回活动文档标签；无标签时返回 None。"""
        if 0 <= self._active_doc_index < len(self._doc_tabs):
            return self._doc_tabs[self._active_doc_index]
        return None

    @property
    def _current_pdf(self) -> Path | None:
        tab = self._active_doc_tab()
        return tab.source_pdf if tab else None

    @_current_pdf.setter
    def _current_pdf(self, value: Path | None) -> None:
        tab = self._active_doc_tab()
        if tab:
            tab.source_pdf = value

    @property
    def _mono_path(self) -> Path | None:
        tab = self._active_doc_tab()
        return tab.mono_pdf if tab else None

    @_mono_path.setter
    def _mono_path(self, value: Path | None) -> None:
        tab = self._active_doc_tab()
        if tab:
            tab.mono_pdf = value

    @property
    def _dual_path(self) -> Path | None:
        tab = self._active_doc_tab()
        return tab.dual_pdf if tab else None

    @_dual_path.setter
    def _dual_path(self, value: Path | None) -> None:
        tab = self._active_doc_tab()
        if tab:
            tab.dual_pdf = value

    @property
    def _current_pdf_hash(self) -> str | None:
        tab = self._active_doc_tab()
        return tab.source_hash if tab else None

    @_current_pdf_hash.setter
    def _current_pdf_hash(self, value: str | None) -> None:
        tab = self._active_doc_tab()
        if tab:
            tab.source_hash = value or ""

    @property
    def _current_pdf_bytes_hash(self) -> str | None:
        tab = self._active_doc_tab()
        return tab.source_bytes_hash if tab else None

    @_current_pdf_bytes_hash.setter
    def _current_pdf_bytes_hash(self, value: str | None) -> None:
        tab = self._active_doc_tab()
        if tab:
            tab.source_bytes_hash = value or ""

    def _build_ui(self) -> None:
        tp = self._tp

        # 配置面板不再进侧栏：作为设置窗口的内容，主窗口只持有它的逻辑
        self._settings = SettingsPanel()
        self._settings.setVisible(False)

        central = QWidget()
        central.setObjectName("dsCanvas")   # 画布底色由全局 QSS 令牌决定
        central.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ── 标题栏（全宽，兼作工具栏：品牌/操作 + 窗口控制）──
        self._toolbar = self._build_toolbar()
        root.addWidget(self._toolbar)

        # ── 页面栈：书架页 / 阅读器页 ─────────────────────────
        self._stack = QStackedWidget()
        root.addWidget(self._stack, stretch=1)

        # 书架页：页头（标题/计数/导入）+ 书架主体
        self._sidebar = self._build_library_body()
        from src.ui.pages import LibraryPage, ReaderPage

        self._library_page = LibraryPage(self._sidebar)
        self._library_page.import_requested.connect(self._on_select_file)
        self._stack.addWidget(self._library_page)

        # 阅读器页：标签行 + 视口
        self._reader_page = ReaderPage()
        self._tab_row = self._build_tab_row()
        self._reader_page.attach(self._tab_row, 0)

        self._viewer_kind = self._required_viewer_kind()
        self._viewer = self._create_viewer(self._viewer_kind)
        self._viewer.text_selected.connect(self._on_text_selected)
        self._viewer.translate_requested.connect(self._on_viewer_translate_requested)
        self._viewer.installEventFilter(self)
        self._reader_page.attach(self._viewer, 1)
        self._main_layout = self._reader_page.body_layout()

        # 缩略图导航（覆盖在 PDF 查看器右上角）
        self._create_minimap()
        self._stack.addWidget(self._reader_page)

        # 任务中心浮层：默认隐藏，状态条任务按钮 / Ctrl+J 唤起
        self._task_panel = TaskPanel(central)
        self._task_panel.hide()
        self._tasks_visible = False

        # ── 底部信息栏：状态文字 + 翻译进度 + 阅读辅助（即时翻译/划词开关）──
        self._status_bar_widget = self._build_status_bar()
        root.addWidget(self._status_bar_widget)

        # 任务中心快捷键（抽屉式：随时唤起，不打断阅读）
        QShortcut(QKeySequence("Ctrl+J"), self, activated=self._toggle_tasks)

    def _create_minimap(self) -> None:
        """为当前 viewer 创建缩略图导航面板（viewer 重建后必须重新创建）。"""
        self._minimap = MinimapPanel(self._viewer)  # 缩略图导航
        self._minimap.page_clicked.connect(self._on_minimap_page_clicked)
        self._minimap.viewport_dragged.connect(self._on_minimap_dragged)
        # 新面板无数据：清除文档键，_setup_minimap 将重新异步生成缩略图
        self._mm_doc_key = None

    def _destroy_minimap(self) -> None:
        """销毁当前 minimap（viewer 重建前调用，避免残留指向已删对象的引用）。"""
        # 先停止进行中的缩略图分批生成（其回调持有旧面板引用）
        gen = getattr(self, "_thumb_gen", None)
        if gen is not None:
            try:
                gen.stop()
            except RuntimeError:
                pass
            self._thumb_gen = None
        self._mm_doc_key = None
        mm = self._minimap
        was_synced = self._minimap_synced
        self._minimap = None
        self._minimap_synced = False
        self._page_label_synced = False   # viewer 重建 → 滚动条是新的，页码需重新接线
        # 断开旧 viewer scrollbar 的视口同步连接：重建窗口期其 valueChanged
        # 仍会触发 _update_minimap_viewport（minimap 已置 None → 已防御，但断开更干净）
        if was_synced:
            try:
                if shiboken6.isValid(self._viewer):
                    bar = self._viewer.verticalScrollBar()
                    if shiboken6.isValid(bar):
                        bar.valueChanged.disconnect(self._update_minimap_viewport)
            except (RuntimeError, TypeError, AttributeError):
                pass
        if mm is None or not shiboken6.isValid(mm):
            return
        try:
            mm.page_clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            mm.viewport_dragged.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            mm.deleteLater()
        except RuntimeError:
            pass  # C++ 对象已随旧 viewer 销毁

    # ── 侧边栏 ───────────────────────────────────────────────

    def _build_library_body(self) -> QWidget:
        """书架主体：搜索 + 筛选 + 列表（原侧栏，现在占满整页宽度）。"""
        body = QWidget()
        body.setObjectName("dsShelfHost")   # 底色/分隔由全局 QSS 负责
        body.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._history = LibraryPanel(self._library)
        layout.addWidget(self._history, stretch=1)
        return body

    # ── 顶栏 ─────────────────────────────────────────────────

    def _build_toolbar(self) -> QWidget:
        """标题栏（全宽第一笔）：品牌签章 + 当前页工具 + 翻译主行动 + 窗口控制。

        按钮一律走 ToolbarButton（§6.6）：透明底、hover 浅底、checked 用
        accent_muted；金只留给品牌字标与每页唯一主行动，不再给每个按钮画金边。

        主行动位是「翻译」按钮（一键执行 + 右侧窄下拉选模式）：金实心只给这一个
        按钮 —— 同屏只有一处金，不再有两个金按钮抢焦点。
        """
        bar = TitleBar(self)  # 标题栏：支持拖拽移动 / 双击最大化还原
        bar.setObjectName("dsTitleBar")
        bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        bar.setFixedHeight(TOOLBAR_HEIGHT)
        self._toolbar_widget = bar  # for theme refresh

        layout = QHBoxLayout(bar)
        layout.setContentsMargins(SPACE_SM, 0, SPACE_SM, 0)
        layout.setSpacing(SPACE_XS)

        # 返回书架（仅在阅读器页显示）
        self._nav_btn = self._tool_button("shelf", "返回书架")
        self._nav_btn.setVisible(False)
        self._nav_btn.clicked.connect(self._go_library)
        self._toggle_btn = self._nav_btn   # 兼容旧引用
        layout.addWidget(self._nav_btn)

        # 品牌字标：金 + 衬线 = 签章位（全项目仅此与启动页）
        brand = QLabel("FormTransPDF")
        brand.setObjectName("dsBrandLabel")
        brand_font = QFont()
        brand_font.setFamilies(["Cormorant Garamond", "Microsoft YaHei", "serif"])
        brand_font.setPointSize(16)
        brand_font.setWeight(QFont.Weight.DemiBold)
        brand_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.4)
        brand.setFont(brand_font)
        layout.addWidget(brand)

        # 更新提示按钮：默认隐藏，自动检查到新版本才出现
        self._update_btn = self._tool_button("update", "发现新版本")
        self._update_btn.setVisible(False)
        self._update_btn.clicked.connect(self._show_update_dialog)
        layout.addWidget(self._update_btn)
        self._latest_release = None

        layout.addStretch()

        # 缩放：只读比例 + 缩小 / 放大 / 重置（图标一律取图标库，不用字符符号）
        self._zoom_label = QLabel("适应")
        self._zoom_label.setObjectName("dsZoomLabel")
        self._zoom_label.setFixedWidth(46)
        self._zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._zoom_label)

        self._zoom_btns: list = []
        for icon_name, tip, slot in [
            ("zoom-out", "缩小（Ctrl+滚轮）", lambda: self._viewer.zoom_out() or self._update_zoom_label()),
            ("zoom-in", "放大（Ctrl+滚轮）", lambda: self._viewer.zoom_in() or self._update_zoom_label()),
            ("reload", "重置缩放", lambda: self._viewer.zoom_reset() or self._update_zoom_label()),
        ]:
            btn = self._tool_button(icon_name, tip)
            btn.clicked.connect(slot)
            self._zoom_btns.append(btn)
            layout.addWidget(btn)

        # 缩略图导航（仅阅读器页显示）。
        # 即时翻译窗口与划词开关不在这里 —— 它们是阅读辅助而非页面动作，
        # 已下放到窗口底部信息栏（见 _build_status_bar），顶栏因此减重。
        self._minimap_btn = self._tool_button("thumbnail", "缩略图导航")
        self._minimap_btn.clicked.connect(lambda: self._minimap and self._minimap.toggle())
        layout.addWidget(self._minimap_btn)

        # 分组细线：阅读工具与全局动作之间唯一的分层手段
        layout.addWidget(Divider("vertical"))

        # 主题切换（暗色主题显示 sun，亮色主题显示 moon）
        self._theme_btn = self._tool_button(
            "sun" if theme_manager.is_dark else "moon", "切换亮色/暗色主题"
        )
        self._theme_btn.clicked.connect(self._on_toggle_theme)
        layout.addWidget(self._theme_btn)

        # 次要动作：打开 PDF（书架页由页头「导入」承担，见 _apply_page_context）
        self._open_btn = self._tool_button("file", "打开 PDF")
        layout.addWidget(self._open_btn)

        self._settings_btn = self._tool_button("settings", "设置")
        layout.addWidget(self._settings_btn)

        # ── 每页唯一主行动位：翻译（一键执行 + 下拉选模式）──
        # 「两个翻译」合并成一个按钮：主体 = 用当前模式开跑（BabelDoc 走整篇翻
        # 译、粗糙走粗译视图），右侧窄下拉 = 只换模式（换模式不自动开跑，避免误
        # 触发整篇翻译）；金色主行动语义只给这一个按钮。
        self._translate_mode_btn = _TranslateModeButton(
            [
                # 文案刻意短：工具栏空间紧张时 sizeHint 会被压（145 vs 195），
                # 长文案会被省略成「BabelDoc 翻…」。完整语义交给 tooltip 与下拉列表。
                _SegmentSpec("babel", "generate", "BabelDoc"),
                _SegmentSpec("rough", "rough", "粗糙"),
            ],
            height=28,
        )
        self._translate_mode_btn.set_segment_tooltip(
            "babel", "翻译整篇文档（BabelDoc 排版）"
        )
        self._translate_mode_btn.set_segment_tooltip(
            "rough", "切到粗糙翻译视图；首次点击开始翻译"
        )
        self._translate_mode_btn.set_segment_enabled("babel", False)
        self._translate_mode_btn.set_segment_enabled("rough", False)
        self._translate_mode_btn.clicked.connect(self._on_translate_mode_clicked)
        self._translate_mode_btn.mode_selected.connect(
            self._on_translate_mode_selected
        )
        layout.addWidget(self._translate_mode_btn)
        # 兼容旧引用（外部脚本按「翻译按钮可用态」读取）：转发到 babel 模式
        self._translate_toolbar_btn = _SegmentHandle(self._translate_mode_btn, "babel")

        # 窗口控制按钮（最小化 / 最大化·还原 / 关闭）
        layout.addWidget(self._build_window_controls())

        self._apply_toolbar_styles()
        return bar



    # ── 版本更新检查 ─────────────────────────────────────────

    def _schedule_update_check(self) -> None:
        """启动 3 秒后静默检查更新，不打扰启动过程。"""
        QTimer.singleShot(3000, self._check_update_quiet)

    def _check_update_quiet(self) -> None:
        self._update_thread = _UpdateCheckThread(self)
        self._update_thread.found.connect(self._on_update_found)
        self._update_thread.failed.connect(
            lambda msg: logger.debug("检查更新失败：%s", msg)
        )
        self._update_thread.start()

    def _on_update_found(self, rel) -> None:
        """有更新才显示按钮；没有就保持隐藏。"""
        self._latest_release = rel
        if rel is None:
            self._update_btn.setVisible(False)
            return
        self._update_btn.setVisible(True)
        self._update_btn.setToolTip(f"发现新版本 v{rel.version}，点击查看")

    def _show_update_dialog(self) -> None:
        rel = getattr(self, "_latest_release", None)
        if rel is None:
            return
        from src import __version__

        notes = (rel.notes or "").strip()
        if len(notes) > 600:
            notes = notes[:600] + "…"
        box = QMessageBox(self)
        box.setWindowTitle("发现新版本")
        box.setIcon(QMessageBox.Icon.Information)
        box.setText(f"<b>v{rel.version}</b> 可用（当前 v{__version__}）")
        box.setInformativeText(notes or "该版本没有提供更新说明。")
        download_btn = box.addButton("前往下载", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("稍后", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is download_btn:
            self._open_release_page(rel)

    def _open_release_page(self, rel) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        url = rel.asset_url.rsplit("/", 1)[0] if rel.asset_url else ""
        QDesktopServices.openUrl(
            QUrl(url or "https://github.com/pudaa/FormTransPDF/releases/latest")
        )

    # ── 工具栏 / 标签行按钮工厂 ──────────────────────────────

    def _tool_button(
        self,
        icon_name: str,
        tooltip: str = "",
        text: str = "",
        role: str = "secondary",
    ) -> ToolbarButton:
        """标题栏按钮（§6.6）：图标取色/悬停/选中态由组件与全局 QSS 负责。"""
        btn = ToolbarButton(icon_name, text, tooltip=tooltip, role=role)
        btn.setFixedHeight(28)
        self._tool_buttons.append(btn)
        return btn

    def _apply_toolbar_styles(self) -> None:
        """刷新标题栏：底色/分隔线由全局 QSS（objectName）负责，这里只同步图标。"""
        for btn in getattr(self, "_tool_buttons", []):
            btn.refresh_theme()
        mode_btn = getattr(self, "_translate_mode_btn", None)
        if mode_btn is not None:
            mode_btn.refresh_theme()
        if hasattr(self, "_win_controls"):
            self._win_controls.refresh_theme()

    # ── 标签行（文档标签页 + 原文/译文切换，单行合并）────────

    def _build_tab_row(self) -> QWidget:
        """阅读器次级条（§7.2 ②）：文档标签 + 页码 + 视图切换，高 36px。"""
        row = QWidget()
        row.setObjectName("dsTabRow")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row.setFixedHeight(36)
        self._tab_row_widget = row

        layout = QHBoxLayout(row)
        layout.setContentsMargins(SPACE_SM, 0, SPACE_SM, 0)
        layout.setSpacing(SPACE_XS)

        # 多文档标签页（浏览器式，可关闭）
        self._doc_tab_bar = DocumentTabBar()
        self._doc_tab_bar.tab_activated.connect(self._on_doc_tab_activated)
        self._doc_tab_bar.tab_close_requested.connect(self._on_doc_tab_close_requested)
        self._doc_tab_bar.tabs_reordered.connect(self._on_doc_tabs_reordered)
        layout.addWidget(self._doc_tab_bar, stretch=1)

        # 页码：右 25% 只读统计区（等宽数字，不做按钮）
        self._page_label = QLabel("")
        self._page_label.setObjectName("dsPageIndicator")
        self._page_label.setFont(create_mono_font(TYPE_MICRO))
        self._page_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._page_label.setFixedWidth(60)
        layout.addWidget(self._page_label)

        # 下载译文：放在原文/译文开关左侧；没有译文的文档里它根本不该出现，
        # 所以可见性与可用性都绑在「这篇有没有译文」上（setVisible 隐藏不留空位）。
        self._download_btn = self._tool_button("download", "将翻译结果另存", text="下载译文")
        self._download_btn.setFixedHeight(26)
        self._download_btn.setEnabled(False)
        self._download_btn.setVisible(False)
        self._download_btn.clicked.connect(self._on_download)
        layout.addWidget(self._download_btn)

        # 原文 / 译文：一体分段开关（作用域是当前文档标签页，各标签独立记忆）。
        # 两段等宽、共用一个下沉容器、中间没有分隔线 —— 形态上是「一个开关的
        # 两档」，而不是两个各自带边框、各自高亮的按钮。
        self._view_switch = _SegmentedSwitch(
            [
                _SegmentSpec("source", "document", "原文"),
                _SegmentSpec("result", "translate", "译文"),
            ],
            variant=_SegmentedSwitch.VIEW,
            height=26,
        )
        self._view_switch.set_segment_tooltip("source", "查看原始文档")
        self._view_switch.set_segment_tooltip("result", "查看翻译结果")
        self._view_switch.clicked.connect(self._on_view_mode_clicked)
        layout.addWidget(self._view_switch)

        # 粗糙翻译已并入顶栏「翻译模式选择」，标签行不再放第二个翻译入口。
        self._sync_view_toggle_ui()
        return row



    def _on_view_source(self) -> None:
        self._set_active_view("source")

    def _on_view_result(self) -> None:
        self._set_active_view("result")

    def _on_view_mode_clicked(self, key: str) -> None:
        """分段开关的点击入口：只把段键翻译成既有的两个公开方法。"""
        if key == "result":
            self._on_view_result()
        else:
            self._on_view_source()

    def _set_active_view(self, view: str) -> None:
        """设置当前文档标签页的视图（原文/译文）并加载。"""
        tab = self._active_doc_tab()
        if not tab:
            return
        tab.view = view
        self._apply_doc_view(tab)

    def _result_target(self, tab: DocumentTab) -> Path | None:
        """按输出模式返回应展示的译文文件（dual 优先 / mono）。"""
        mode = "dual"
        try:
            if tab.source_pdf:
                mode = self._settings.build_task(str(tab.source_pdf)).output_mode
        except Exception:
            pass
        if mode == "mono":
            return tab.mono_pdf or tab.dual_pdf
        return tab.dual_pdf or tab.mono_pdf

    def _apply_doc_view(self, tab: DocumentTab) -> None:
        """按标签页的视图状态把对应文档加载到 viewer。"""
        # 视图所需查看器类型与当前不符时先重建（dual 配置下 原文⇄译文 切换
        # 会在 双栏 ⇄ 单栏 间转换；译文视图一律单栏）。重建完成后会再次
        # 进入本方法完成文档加载（_viewer_kind 已更新，不会无限递归）。
        required = self._required_viewer_kind()
        if getattr(self, "_viewer_kind", None) != required:
            self._rebuild_viewer(required)
            return
        if tab.view == "result":
            target = self._result_target(tab)
        else:
            target = tab.source_pdf if tab.has_source else None
        if target and target.exists():
            self._viewer.load_pdf(str(target))
        else:
            self._viewer.clear()
        self._setup_minimap()
        self._sync_page_label_scroll()
        self._update_page_label()
        self._update_zoom_label()
        self._sync_view_toggle_ui()
        self._sync_download_btn()
        self._sync_rough_ui()

    def _sync_view_toggle_ui(self) -> None:
        """刷新原文/译文分段开关的可用性与选中态。"""
        tab = self._active_doc_tab()
        has_source = bool(tab and tab.has_source and tab.source_pdf and tab.source_pdf.exists())
        result = self._result_target(tab) if tab else None
        has_result = bool(result and result.exists())
        switch = getattr(self, "_view_switch", None)
        if switch is not None:
            switch.set_segment_enabled("source", has_source)
            switch.set_segment_enabled("result", has_result)
            view = tab.view if tab else "source"
            switch.set_mode("result" if view == "result" else "source")
        # 关键：选中态变化后必须立即重刷，否则分段视觉不随状态更新（无保持态）
        self._apply_tab_row_styles()

    def _sync_download_btn(self) -> None:
        """「下载译文」的可用性与可见性都绑在「当前文档有没有译文」上。

        没有译文时 setVisible(False)：标签行不留空位，也不出现灰按钮。
        """
        tab = self._active_doc_tab()
        target = self._result_target(tab) if tab else None
        has_babel = bool(target and target.exists())
        has_rough = bool(self._viewer.has_rough_translations())
        has_any = has_babel or has_rough
        self._download_btn.setEnabled(has_any)
        self._download_btn.setVisible(has_any)

    # ── 页码（阅读器次级条的只读统计）───────────────────────

    def _sync_page_label_scroll(self) -> None:
        """把页码刷新挂到滚动条；viewer 重建后由 _destroy_minimap 复位重连。"""
        if getattr(self, "_page_label_synced", False):
            return
        try:
            self._viewer.verticalScrollBar().valueChanged.connect(
                self._on_scroll_page_changed
            )
        except Exception:  # noqa: BLE001 - viewer 尚未就绪
            return
        self._page_label_synced = True

    def _on_scroll_page_changed(self, _value: int) -> None:
        """滚动中不逐帧读页码，停手 120ms 后再刷新一次。"""
        timer = getattr(self, "_page_timer", None)
        if timer is not None and not timer.isActive():
            timer.start()

    def _update_page_label(self) -> None:
        """标签行页码：当前页 / 总页数（等宽数字，只读）。"""
        label = getattr(self, "_page_label", None)
        if label is None:
            return
        try:
            total = int(self._viewer.page_count or 0)
        except Exception:  # noqa: BLE001 - 无文档时退化为空
            total = 0
        if total <= 0:
            label.setText("")
            return
        current = min(max(self._current_reader_page(), 0), total - 1)
        label.setText(f"{current + 1} / {total}")

    def _apply_tab_row_styles(self) -> None:
        """标签行样式由全局 QSS（dsTabRow / dsToolbarBtn）与自绘分段开关自管。"""
        if not hasattr(self, "_tab_row_widget"):
            return
        switch = getattr(self, "_view_switch", None)
        if switch is not None:
            switch.refresh_theme()
        download = getattr(self, "_download_btn", None)
        if download is not None:
            download.refresh_theme()

    def _on_doc_tab_activated(self, index: int) -> None:
        if index == self._active_doc_index:
            return
        self._activate_doc_tab(index)

    def _on_doc_tab_close_requested(self, index: int) -> None:
        self._close_doc_tab(index)

    def _on_doc_tabs_reordered(self, from_index: int, to_index: int) -> None:
        """标签拖拽重排：同步文档数据列表与活动索引。"""
        if from_index == to_index:
            return
        if not (0 <= from_index < len(self._doc_tabs)) or not (0 <= to_index < len(self._doc_tabs)):
            return
        tab = self._doc_tabs.pop(from_index)
        self._doc_tabs.insert(to_index, tab)
        self._active_doc_index = _adjust_index(self._active_doc_index, from_index, to_index)

    def _activate_doc_tab(self, index: int) -> None:
        """激活指定文档标签页：切换状态并把其视图加载到 viewer。"""
        if not (0 <= index < len(self._doc_tabs)):
            return
        self._active_doc_index = index
        self._doc_tab_bar.set_active(index)
        tab = self._doc_tabs[index]
        self._apply_doc_view(tab)
        self._settings.set_pdf_loaded(
            str(tab.source_pdf) if tab.source_pdf else "",
            loaded=tab.has_source,  # 历史结果标签（无源文件）不可翻译
        )
        self._settings.set_status(f"文档: {tab.title}")
        self._sync_rough_ui()
        self._sync_translate_btn()
        self._maybe_hint_resume_rough()

    def _maybe_hint_resume_rough(self) -> None:
        """切回存在部分粗译的文档时提示一键续译（不自动消耗 API）。"""
        try:
            tab = self._active_doc_tab()
            if not tab or not tab.has_source:
                return
            viewer = self._viewer
            if viewer.rough_is_running() or not viewer.has_rough_segments():
                return
            done_n, total_n = viewer.rough_progress_counts()
            if 0 < done_n < total_n:
                self._settings.set_status(
                    f"点击继续翻译（已有 {done_n}/{total_n} 段）"
                )
        except Exception:
            logger.debug("rough resume hint failed", exc_info=True)

    def _close_doc_tab(self, index: int) -> None:
        """关闭文档标签页；关闭最后一个后显示空状态。"""
        if not (0 <= index < len(self._doc_tabs)):
            return
        self._doc_tabs.pop(index)
        self._doc_tab_bar.remove_tab(index)
        self._save_reading_state()

        if not self._doc_tabs:
            self._active_doc_index = -1
            self._doc_tab_bar.set_active(-1)
            self._show_empty_state()
            return

        # 相邻激活：关闭活动标签时优先右侧、其次左侧
        active = self._active_doc_index
        if active == index:
            active = index if index < len(self._doc_tabs) else len(self._doc_tabs) - 1
        elif active > index:
            active -= 1
        self._active_doc_index = active
        self._doc_tab_bar.set_active(active)
        tab = self._doc_tabs[active]
        self._apply_doc_view(tab)
        self._settings.set_pdf_loaded(
            str(tab.source_pdf) if tab.source_pdf else "",
            loaded=tab.has_source,
        )

    def _show_empty_state(self) -> None:
        """无打开文档：显示空状态占位。"""
        self._viewer.clear()
        self._sync_download_btn()       # 无译文 → 按钮隐藏（不留空位）
        self._sync_view_toggle_ui()     # 两段均不可用，选中段回到「原文」
        self._settings.set_pdf_loaded("", loaded=False)
        self._settings.set_status("就绪 — 请载入 PDF")
        self._translate_mode = "babel"   # 无文档 = 没有模式可选，回到默认
        self._sync_rough_ui()
        self._sync_translate_btn()
        self._go_library()

    # ═══════════════════════════════════════════════════════════
    # 翻译模式（BabelDoc 翻译 / 粗糙翻译，顶栏唯一主行动位）
    # ═══════════════════════════════════════════════════════════

    def _rough_view_active(self) -> bool:
        """粗译视图是否正被展示或正在后台翻译（模式选择的当前段判据）。"""
        try:
            viewer = self._viewer
            return bool(
                viewer.cover_mode == COVER_TRANSLATED or viewer.rough_is_running()
            )
        except Exception:  # noqa: BLE001 - viewer 未就绪按「未开启」处理
            return False

    def _on_translate_mode_clicked(self, key: str) -> None:
        """「翻译」按钮主体的点击入口（key = 当前选定的模式）。

        两种模式的执行语义不同，必须分开处理 —— 绝不许把「BabelDoc 翻译」当视图
        切换：

        - babel：发起整篇翻译（原 _on_translate）；先收起粗译视图（模式互斥），
          已完成粗译段落保留；
        - rough：切到粗译视图（原粗译按钮行为：首译 / 复用内存译文 / 运行中
          再点即停止）。
        """
        self._translate_mode = key
        if key == "babel":
            if self._rough_view_active():
                self._on_rough_toggled(False)   # 收起粗译视图（内部会同步模式态）
            else:
                self._sync_rough_ui()           # 按钮保持在当前模式
            self._on_translate()
            return
        if key == "rough":
            self._on_rough_toggled(not self._rough_view_active())

    def _on_translate_mode_selected(self, key: str) -> None:
        """下拉列表里换模式：只改显示与下一次执行的目标，绝不自动开跑。"""
        self._translate_mode = key
        btn = getattr(self, "_translate_mode_btn", None)
        if btn is not None:
            btn.set_mode(key)
        self._sync_rough_ui()   # 可用态 / tooltip 跟上新模式

    # ═══════════════════════════════════════════════════════════
    # 粗糙翻译（两态：原文视图 ⇄ 粗译视图；首点开始翻译）
    # ═══════════════════════════════════════════════════════════

    def _on_rough_toggled(self, checked: bool) -> None:
        """粗糙翻译视图开关（由顶栏「粗糙翻译」模式段驱动）。

        - checked（切到译文）：首次点击 → 启动翻译；已有内存译文 → 直接复用呈现（不重译）；
        - unchecked（切回原文）：若后台仍在翻译则**真正停止**（已完成段保留，
          再次点击可续译）；仅切视图不停译的操作不存在 —— 运行中再点即「停止」。
        """
        tab = self._active_doc_tab()

        if not checked:
            # 停止 / 离开粗译：按钮选中态回落 BabelDoc（下次点主体仍是整篇翻译）
            self._translate_mode = "babel"
            viewer = self._viewer
            if viewer.rough_is_running():
                viewer.cancel_rough_translation()
                done_n, total_n = viewer.rough_progress_counts()
                self._settings.set_status(
                    f"已停止粗糙翻译（已有 {done_n}/{total_n} 段）— 再次点击可续译剩余段"
                )
            viewer.set_cover_mode(COVER_TRANSPARENT)
            self._sync_rough_ui()
            return

        if not tab or not (tab.has_source and tab.source_pdf):
            self._settings.set_status("请先加载 PDF 文件", is_error=True)
            self._on_rough_toggled(False)
            return
        # (b) 防护：粗糙翻译永远基于「原文」文本层 —— 若正在查看译文视图，先切回原文。
        # 注意：dual 输出模式下该切换会把查看器从单栏重建为双栏（_apply_doc_view
        # 的类型守卫），因此必须在切换之后重新获取 self._viewer，严禁沿用旧引用。
        if tab.view != "source":
            self._set_active_view("source")
            self._settings.set_status("粗糙翻译基于原文执行 — 已切换回原文视图")
        viewer = self._viewer

        if not viewer.text_layer_done:
            self._settings.set_status("文本层提取中，请稍候再点「粗糙翻译」…")
            self._on_rough_toggled(False)
            return

        if viewer.rough_is_running():
            # 翻译仍在后台进行：直接呈现译文（不打断任务，未译段继续累积）
            viewer.set_cover_mode(COVER_TRANSLATED)
            self._settings.set_status("译文呈现中…（后台翻译仍在进行）")
        else:
            # 未在运行（含「翻译被布局切换暂停」的情况）：
            # start_rough_translation 内部自动分派 ——
            #   全部已译 → 复用内存译文（不重新翻译）；
            #   部分已译 → 续传剩余未译段（暂停后点按钮即恢复翻译）；
            #   无译文   → 全量启动。
            profile = self._settings.translation_profile()
            ok = viewer.start_rough_translation(
                profile,
                str(profile.get("lang_in") or "en"),
                str(profile.get("lang_out") or "zh"),
            )
            if not ok:
                self._settings.set_status(
                    "没有可翻译的文本层（文档可能为扫描件）", is_error=True
                )
                self._on_rough_toggled(False)
        self._sync_rough_ui()

    def _rebuild_viewer(self, kind: str | None = None) -> None:
        """用新查看器替换当前 viewer（断开信号/卸载/重建/重载当前文档）。

        :param kind: 目标查看器类型；None 时按 _required_viewer_kind 自动决定。

        minimap 是旧 viewer 的子对象，会随旧 viewer 一并销毁 —— 必须
        先置空引用再重建，否则残留的 self._minimap 指向已删除的 C++ 对象，
        resize/事件过滤路径访问它即抛 RuntimeError（全屏/布局切换崩溃根因）。
        """
        self._destroy_minimap()

        old = self._viewer
        # 粗糙翻译进行中切换查看器：后台任务随旧 viewer 销毁必须停止，
        # 已完成段保留在会话池中，切回后可一键续译
        try:
            if old.rough_is_running():
                old.cancel_rough_translation()
                done_n, total_n = old.rough_progress_counts()
                self._settings.set_status(
                    f"查看器已切换 — 粗糙翻译已停止（已有 {done_n}/{total_n} 段，可续译）"
                )
        except Exception:
            logger.debug("rough cancel on rebuild failed", exc_info=True)
        # 迁移旧 viewer 的文档会话缓存到共享池（shutdown 会清空其内部缓存；
        # 翻译结果随会话保留，新 viewer 复用后不再重新提取/翻译已完成段落）
        try:
            for k, v in old.export_sessions().items():
                self._rough_sessions[k] = v
        except Exception:
            logger.debug("Failed to export sessions", exc_info=True)
        # 会话池上限：超出按插入序淘汰最旧（销毁 QPdfDocument 归还句柄），
        # 防止长期使用中池无界增长；被淘汰文档重开时由粗译 sidecar 兜底恢复译文
        while len(self._rough_sessions) > 8:
            key = next(iter(self._rough_sessions))
            sess = self._rough_sessions.pop(key)
            doc = sess.get("doc")
            if doc is not None:
                try:
                    if shiboken6.isValid(doc):
                        shiboken6.delete(doc)
                except Exception:
                    logger.debug("Evict pooled session failed: %s", key, exc_info=True)
        for sig in (
            old.text_selected,
            old.translate_requested,
            old.rough_status,
            old.rough_ready,
            old.rough_progress,
            old.rough_stats,
            old.text_layer_ready,
        ):
            try:
                sig.disconnect()
            except (RuntimeError, TypeError):
                pass
        try:
            old.removeEventFilter(self)
        except Exception:
            pass
        old.shutdown()

        if kind is None:
            kind = self._required_viewer_kind()
        self._viewer_kind = kind
        self._viewer = self._create_viewer(kind)
        # 注入共享会话池：同一 PDF 的 doc/spans/segments/译文直接复用
        self._viewer.inject_sessions(self._rough_sessions)
        self._viewer.text_selected.connect(self._on_text_selected)
        self._viewer.translate_requested.connect(self._on_viewer_translate_requested)
        self._viewer.rough_status.connect(self._on_rough_status)
        self._viewer.rough_ready.connect(self._on_rough_ready)
        self._viewer.rough_progress.connect(self._on_rough_progress)
        self._viewer.rough_stats.connect(self._on_rough_stats)
        self._viewer.text_layer_ready.connect(self._on_text_layer_ready)
        self._viewer.installEventFilter(self)
        self._main_layout.replaceWidget(old, self._viewer)
        old.deleteLater()

        # 新 viewer 必须配套新 minimap（旧 minimap 已随旧 viewer 销毁）
        self._create_minimap()

        # 重载当前文档视图
        tab = self._active_doc_tab()
        if tab is not None:
            self._apply_doc_view(tab)
        else:
            self._show_empty_state()

    def _on_rough_status(self, message: str) -> None:
        self._settings.set_status(message)

    def _on_rough_progress(self, done: int, total: int) -> None:
        """粗糙翻译进度：驱动侧边栏进度条（done 含成功 + 最终失败段）。"""
        if total <= 0:
            self._progress.hide()
            return
        self._progress.setRange(0, total)
        self._progress.setValue(min(done, total))
        self._progress.setVisible(True)

    def _on_rough_stats(self, ok: int, failed: int) -> None:
        """粗糙翻译结束统计：收起进度条、给出成败明细并落盘缓存。

        失败段没有写入译文缓存 → 再次点击「粗译」会自动只补译这些段（续传）。
        """
        self._progress.hide()
        if failed > 0:
            self._settings.set_status(
                f"粗糙翻译完成 · 成功 {ok} 段 · 失败 {failed} 段",
                is_error=True,
            )
        else:
            self._settings.set_status(f"粗糙翻译完成：{ok} 段全部成功")
        self._save_rough_sidecar()

    # ── 粗译持久化（output/rough_cache/<指纹>.rough.json）────

    def _save_rough_sidecar(self) -> None:
        """把当前文档的粗译结果写入 sidecar（失败静默，不影响主流程）。"""
        try:
            tab = self._active_doc_tab()
            if not tab or not tab.source_pdf:
                return
            result = self._viewer.collect_rough_result()
            if not result:
                return
            profile = self._settings.translation_profile()
            path = self._rough_sidecar_path(tab)
            save_rough_sidecar(
                path,
                source_hash=tab.source_hash or "",
                bytes_hash=tab.source_bytes_hash or "",
                lang_in=str(profile.get("lang_in", "en")),
                lang_out=str(profile.get("lang_out", "zh")),
                translator=str(profile.get("translator", "")),
                model=str(profile.get("model", "")),
                pages=result,
                source_name=tab.source_pdf.name,
                source_path=str(tab.source_pdf),
            )
            logger.info("粗译已缓存: %s", path.name)
            self._history.refresh()  # 历史面板立即出现「粗译」记录
        except Exception:
            logger.debug("保存粗译缓存失败", exc_info=True)

    def _load_rough_sidecar(self) -> int:
        """文本层就绪后尝试命中历史粗译；返回采纳的段数。"""
        try:
            tab = self._active_doc_tab()
            if not tab or not tab.source_pdf:
                return 0
            if not (tab.source_hash or tab.source_bytes_hash):
                return 0
            path = self._rough_sidecar_path(tab)
            data = load_rough_sidecar(path)
            if not data:
                return 0
            translations = rough_translations_from_sidecar(data)
            if not translations:
                return 0
            # 分段/列切分变化会让 (page, idx) 指向别的段：带上原文逐段校验，
            # 不一致就跳过（宁可重译，不把译文贴错段）。
            sources = rough_sources_from_sidecar(data)
            applied = self._viewer.apply_rough_translations(translations, sources)
            if applied:
                logger.info("命中历史粗译: %d 段", applied)
            return applied
        except Exception:
            logger.debug("载入粗译缓存失败", exc_info=True)
            return 0

    def _on_rough_ready(self) -> None:
        self._sync_rough_ui()

    def _on_text_layer_ready(self) -> None:
        """文本层提取完成：同步按钮态、尝试命中历史粗译并提示。"""
        self._sync_rough_ui()
        applied = self._load_rough_sidecar()
        if applied > 0:
            self._settings.set_status(
                f"文本层就绪 · 已载入历史粗译 {applied} 段"
            )
        else:
            self._settings.set_status("文本层就绪")

    def _sync_rough_ui(self) -> None:
        """按 viewer 当前状态同步「翻译」按钮的粗糙翻译可用态与 tooltip。

        按钮文案 = 当前选定的模式名，运行中不换文案（模式名必须稳定，否则一半
        叫模式一半叫动作会很乱），只用 tooltip 说明「再点即停止」。选中态只按
        用户的模式选择走（_translate_mode）；停止粗译时 _on_rough_toggled(False)
        会把它回落 babel。
        """
        try:
            viewer = self._viewer
            has_doc = self._current_pdf is not None or viewer.document is not None
            has_layer = viewer.has_rough_segments()
            translated = viewer.cover_mode == COVER_TRANSLATED
            running = viewer.rough_is_running()

            btn = getattr(self, "_translate_mode_btn", None)
            if btn is not None:
                btn.set_segment_enabled("rough", has_doc and has_layer)
                btn.set_mode(self._translate_mode)
                if running:
                    btn.set_segment_tooltip("rough", "正在后台翻译 — 点击停止")
                elif translated:
                    btn.set_segment_tooltip("rough", "再点一次切回原文视图")
                else:
                    btn.set_segment_tooltip(
                        "rough", "切到粗糙翻译视图；首次点击开始翻译"
                    )
            # 翻译不在后台进行时收起进度条（切标签/取消/完成后均会走到这里）
            if not running:
                self._progress.hide()
        except Exception:
            import traceback
            traceback.print_exc()

    # ═══════════════════════════════════════════════════════════
    # 主题切换
    # ═══════════════════════════════════════════════════════════

    def _on_toggle_theme(self) -> None:
        app = QApplication.instance()
        toggle = getattr(app, "toggle_theme", None)
        if toggle is not None:
            toggle()
            self._refresh_theme()

    def _refresh_theme(self) -> None:
        """主题切换：配色一律走全局 QSS，这里只重刷图标与动态属性。"""
        self._apply_toolbar_styles()
        self._apply_tab_row_styles()
        self._refresh_icons()
        if self._quick_translate_dialog:
            self._quick_translate_dialog.refresh_theme()
        # PDF 容器背景
        self._viewer.refresh_theme()

    def _refresh_icons(self) -> None:
        """主题切换后按新主题重建所有 SVG 图标颜色。"""
        if hasattr(self, "_doc_tab_bar"):
            self._doc_tab_bar.refresh_theme()
        theme_btn = getattr(self, "_theme_btn", None)
        if theme_btn is not None:
            theme_btn.set_icon_name("sun" if theme_manager.is_dark else "moon")
        for btn in getattr(self, "_tool_buttons", []):
            btn.refresh_theme()
        if hasattr(self, "_auto_translate_switch"):
            self._auto_translate_switch.refresh_theme()
        if hasattr(self, "_settings"):
            self._settings.refresh_theme()
        if hasattr(self, "_history"):
            self._history.refresh_theme()
        if getattr(self, "_settings_dialog", None) is not None:
            self._settings_dialog.refresh_theme()
        if getattr(self, "_task_panel", None) is not None:
            self._task_panel.refresh_theme()

    # ═══════════════════════════════════════════════════════════
    # 信号
    # ═══════════════════════════════════════════════════════════

    def _connect_signals(self) -> None:
        # self._drop_zone.pdf_dropped.connect(self._on_pdf_received)
        self._settings.select_btn.clicked.connect(self._on_select_file)
        self._settings.translate_btn.clicked.connect(self._on_translate)
        # 工具栏主操作
        self._open_btn.clicked.connect(self._on_select_file)
        # 翻译模式选择的 clicked 在 _build_toolbar 内就地接线（与标签行分段开关一致）
        self._settings_btn.clicked.connect(self._open_settings_dialog)
        # 书架页：多选批量翻译
        try:
            self._library_page.batch_requested.connect(
                lambda: self._start_batch_translate(self._history.selected_doc_ids())
            )
            self._history.selection_changed.connect(
                lambda count: self._library_page.set_batch_enabled(count > 0)
            )
            # 条目变体（Zotero 里的译文 PDF）：点信息面板里的变体行就打开它
            self._history.variants_requested.connect(self._open_document_variant)
        except Exception:  # noqa: BLE001 - 书架页缺失时不影响其它功能
            logger.debug("批量翻译接线失败", exc_info=True)

        # 滚动空闲 1.2s 后记一次阅读位置（避免每次像素滚动都写库）
        try:
            self._viewer.verticalScrollBar().valueChanged.connect(
                lambda *_: self._reading_timer.start(1200)
            )
        except Exception:  # noqa: BLE001 - 视口未就绪则忽略
            logger.debug("阅读位置跟踪未接上", exc_info=True)

        # 面板状态 → 底部状态条（30 处 set_status 调用无需改动）
        self._settings.status_changed.connect(self._on_status_text)
        self._settings.translating_changed.connect(self._on_translating_changed)
        self._signals.progress.connect(self._on_progress)
        self._signals.finished.connect(self._on_finished)
        self._signals.error_occurred.connect(self._on_error)
        # 书架：双击打开 / 删除前释放句柄
        self._history.result_selected.connect(self._on_library_open)
        self._history.about_to_delete.connect(self._on_library_delete)
        # 输出模式变更（单/双栏）：重建 viewer —— BabelDoc 结果与粗糙翻译布局统一生效
        self._settings.output_mode_combo.currentIndexChanged.connect(
            self._on_output_mode_changed
        )
        # ── 粗糙翻译 ──
        self._viewer.rough_status.connect(self._on_rough_status)
        self._viewer.rough_ready.connect(self._on_rough_ready)
        self._viewer.rough_progress.connect(self._on_rough_progress)
        self._viewer.rough_stats.connect(self._on_rough_stats)
        self._viewer.text_layer_ready.connect(self._on_text_layer_ready)

    # ═══════════════════════════════════════════════════════════
    # PDF 加载
    # ═══════════════════════════════════════════════════════════

    # ═══════════════════════════════════════════════════════════
    # 状态条 / 设置窗口 / 主操作
    # ═══════════════════════════════════════════════════════════

    # ═══════════════════════════════════════════════════════════
    # 页面切换（书架 ⇄ 阅读器）
    # ═══════════════════════════════════════════════════════════

    LIBRARY_PAGE = 0
    READER_PAGE = 1

    def _show_page(self, index: int) -> None:
        if not hasattr(self, "_stack"):
            return
        self._stack.setCurrentIndex(index)
        self._apply_page_context()

    def _go_library(self) -> None:
        """回到书架页（不关闭标签，阅读状态原样保留）。"""
        self._show_page(self.LIBRARY_PAGE)
        self._refresh_library_caption()

    def _go_reader(self) -> None:
        self._show_page(self.READER_PAGE)

    def _is_reader_page(self) -> bool:
        return bool(hasattr(self, "_stack")) and self._stack.currentIndex() == self.READER_PAGE

    def _apply_page_context(self) -> None:
        """按当前页决定工具栏可见性：书架页只留全局动作，阅读器页才出现阅读控件。"""
        reader = self._is_reader_page()
        nav = getattr(self, "_nav_btn", None)
        if nav is not None:
            nav.setVisible(reader)
        for attr in (
            "_zoom_label",
            "_minimap_btn",
            "_translate_mode_btn",      # 翻译主行动：阅读器页才出现
            "_open_btn",     # 书架页的导入入口在页头，顶栏不再重复
            # 底部信息栏里的阅读辅助（按页显隐，与顶栏同一套上下文规则）
            "_translate_quick_btn",
            "_auto_translate_switch",
        ):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setVisible(reader)
        for btn in getattr(self, "_zoom_btns", []):
            btn.setVisible(reader)

    def _refresh_library_caption(self) -> None:
        """页头计数的**基准态**：总篇数 · 已译篇数。

        筛选态（当前/总数）由 LibraryPage 自己叠加：它把这里的文案存成基准，
        再把侧栏 counts_changed 给的「当前 / 总数」叠上去。所以这里只报事实，
        不要掺筛选数字 —— 否则清掉筛选后会把旧的筛选数当成基准留在页头上。
        """
        page = getattr(self, "_library_page", None)
        if page is None:
            return
        try:
            total = self._library.documents.count()
            done = self._library.count_translated_documents()
        except Exception:  # noqa: BLE001 - 计数失败不应影响界面
            return
        page.set_caption(f"{total} 篇 · 已译 {done} 篇")

    # ═══════════════════════════════════════════════════════════
    # 阅读态持久化（页码 + 打开的标签）
    # ═══════════════════════════════════════════════════════════

    def _current_reader_page(self) -> int:
        """当前阅读页（0 基）。双视口/单视口都取第一个能拿到导航器的视口。"""
        viewer = getattr(self, "_viewer", None)
        if viewer is None:
            return 0
        getter = getattr(viewer, "current_page", None)
        if callable(getter):
            try:
                return int(getter())
            except Exception:  # noqa: BLE001 - 退回到逐个视口探测
                pass
        holders = [
            viewer,
            getattr(viewer, "_pdf_view", None),
            getattr(viewer, "_source_view", None),
            getattr(viewer, "_result_view", None),
        ]
        for holder in holders:
            if holder is None:
                continue
            navigator = getattr(holder, "pageNavigator", None)
            if not callable(navigator):
                continue
            try:
                return int(navigator().currentPage())
            except Exception:  # noqa: BLE001 - 文档未就绪时跳过
                continue
        return 0

    def _save_reading_state(self) -> None:
        """把当前标签集合与页码写回书架（关闭/切标签/滚动空闲时调用）。"""
        if getattr(self, "_library", None) is None:
            return
        try:
            from src.core.library.session import OpenTab

            page = self._current_reader_page()
            active = self._active_doc_tab()
            tabs: list[OpenTab] = []
            for idx, tab in enumerate(self._doc_tabs):
                if not tab.doc_id:
                    continue
                tabs.append(
                    OpenTab(
                        idx=idx,
                        doc_id=tab.doc_id,
                        view=tab.view,
                        page=page if tab is active else 0,
                    )
                )
            self._library.session.save_tabs(tabs)
            if active is not None and active.doc_id and page > 0:
                self._library.documents.update_reading(active.doc_id, page)
        except Exception:  # noqa: BLE001 - 保存失败不应影响阅读
            logger.debug("保存阅读态失败", exc_info=True)

    def _restore_session(self) -> None:
        """启动恢复上次打开的标签（受 restore_session / restore_page 配置控制）。"""
        if getattr(self, "_library", None) is None:
            return
        try:
            from src.ui.services.config_store import ConfigStore

            store = ConfigStore()
            if not store.get_bool("restore_session"):
                return
            self._suppress_page_restore = not store.get_bool("restore_page")
            saved = self._library.session.load_tabs()
        except Exception:  # noqa: BLE001 - 恢复失败就从空书架开始
            logger.debug("恢复会话失败", exc_info=True)
            return
        finally:
            self._suppress_page_restore = False

        if not saved:
            return
        opened = 0
        for tab in saved:
            try:
                self._open_document(tab.doc_id)
                opened += 1
            except Exception:  # noqa: BLE001 - 单篇失败不影响其它
                logger.debug("恢复标签失败：doc_id=%s", tab.doc_id, exc_info=True)
        if opened:
            logger.info("恢复上次会话：%d 个标签", opened)
            self._go_reader()

    def _build_status_bar(self) -> QWidget:
        """底部信息栏：1px 细线 + TYPE_META 状态文字 + 进度 + 阅读辅助（高 26，§6.3）。

        即时翻译窗口与划词自动弹出开关从顶栏下放到这里：它们是阅读时的辅助
        工具，不是页面级动作。栏高不变、图标一律 16px、与状态文字同一视觉中线，
        不额外占一行（老大要求：底部栏要克制）。
        """
        bar = QWidget()
        bar.setFixedHeight(STATUSBAR_HEIGHT)

        outer = QVBoxLayout(bar)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(Divider())          # 上边线：文档界面唯一的分层手段

        inner = QWidget()
        inner.setObjectName("dsStatusBar")
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        row = QHBoxLayout(inner)
        row.setContentsMargins(SPACE_MD, 0, SPACE_MD, 0)
        row.setSpacing(SPACE_SM)

        self._status_label = QLabel("就绪")
        self._status_label.setObjectName("dsStatusLabel")
        row.addWidget(self._status_label, 1)

        self._progress = QProgressBar()
        self._progress.setFixedWidth(160)
        self._progress.setFixedHeight(4)
        self._progress.setTextVisible(False)
        self._progress.setVisible(False)
        row.addWidget(self._progress)

        # 即时翻译窗口：图标按钮（16px 图标 + 4px 内距 = 24px 高，居中落在 26px 栏内）
        self._translate_quick_btn = self._tool_button(
            "quick-translate", "即时翻译选中文本"
        )
        self._translate_quick_btn.setFixedHeight(STATUSBAR_HEIGHT - 2)
        self._translate_quick_btn.clicked.connect(self._open_quick_translate)
        row.addWidget(self._translate_quick_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        # 划词自动弹出即时翻译开关（关闭后划词仅高亮不弹窗）
        self._auto_translate_switch = Switch()
        self._auto_translate_switch.setToolTip(
            "划词时自动弹出即时翻译（开）" if self._auto_popup_quick else "划词时自动弹出即时翻译（关）"
        )
        self._auto_translate_switch.setChecked(self._auto_popup_quick)
        self._auto_translate_switch.toggled.connect(self._on_auto_translate_toggled)
        row.addWidget(self._auto_translate_switch, 0, Qt.AlignmentFlag.AlignVCenter)

        # 细线分隔阅读辅助与任务中心（与顶栏同一种分层手段）
        row.addWidget(Divider("vertical"))

        # 任务中心入口：图标按钮，不占位（面板才是内容）
        self._tasks_btn = self._tool_button("task", "任务中心（Ctrl+J）")
        self._tasks_btn.setFixedHeight(STATUSBAR_HEIGHT - 2)
        self._tasks_btn.clicked.connect(self._toggle_tasks)
        row.addWidget(self._tasks_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        outer.addWidget(inner, 1)
        return bar

    # ═══════════════════════════════════════════════════════════
    # 任务中心（浮层）
    # ═══════════════════════════════════════════════════════════

    def _toggle_tasks(self) -> None:
        """显示/隐藏任务中心浮层。

        用显式标记而不是 panel.isVisible()：窗口尚未显示时子控件 isVisible()
        恒为 False，会让"切换"退化成"永远打开"。
        """
        panel = getattr(self, "_task_panel", None)
        if panel is None:
            return
        if getattr(self, "_tasks_visible", False):
            panel.hide()
            self._tasks_visible = False
            return
        self._refresh_tasks()
        panel.adjustSize()
        panel.show()
        self._tasks_visible = True
        self._position_task_panel()

    def _position_task_panel(self) -> None:
        """浮层贴在窗口右下象限（状态条之上）——F 型布局里最低优先级的角落。"""
        panel = getattr(self, "_task_panel", None)
        if panel is None:
            return
        panel.adjustSize()
        x = max(SPACE_LG, self.width() - panel.width() - SPACE_LG)
        y = max(SPACE_LG, self.height() - STATUSBAR_HEIGHT - panel.height() - SPACE_LG)
        panel.move(x, y)
        panel.raise_()

    def _refresh_tasks(self) -> None:
        """把批量队列与失败清单同步到浮层。"""
        panel = getattr(self, "_task_panel", None)
        if panel is None:
            return
        items = getattr(self, "_batch_items", [])
        if items:
            panel.set_batch(items)
        else:
            panel.reset()
        panel.set_failures(getattr(self, "_batch_failures", []))
        panel.set_history(self._task_history())
        if getattr(self, "_tasks_visible", False):
            self._position_task_panel()

    # ── 任务记录（tasks 表）：崩溃后仍能看见做过什么 ──────────

    def _begin_task(self) -> int:
        """为这次翻译开一条任务记录（批量里每篇各一条）。"""
        tab = self._active_doc_tab()
        doc_id = int(getattr(tab, "doc_id", 0) or 0) if tab is not None else 0
        self._active_task_id = 0
        try:
            task = self._library.tasks.create(doc_id or None, kind="translate", total=1)
            self._library.tasks.set_status(task.id, "running")
            self._active_task_id = int(task.id)
        except Exception:  # noqa: BLE001 - 任务记录失败不影响翻译本身
            logger.debug("创建任务记录失败", exc_info=True)
        self._refresh_tasks()
        return self._active_task_id

    def _finish_task(self, ok: bool, error: str = "") -> None:
        """结算当前任务（成功/失败都落库，失败原因留着可查）。"""
        task_id = int(getattr(self, "_active_task_id", 0) or 0)
        self._active_task_id = 0
        if not task_id:
            return
        try:
            self._library.tasks.set_progress(task_id, 1 if ok else 0, total=1)
            self._library.tasks.set_status(
                task_id,
                "done" if ok else "failed",
                error="" if ok else ((error or "翻译失败")[:200]),
            )
        except Exception:  # noqa: BLE001
            logger.debug("结算任务记录失败", exc_info=True)
        self._refresh_tasks()

    def _sync_zotero_taxonomy(self) -> None:
        """把 Zotero 的集合树与标签同步进库（幂等；Zotero 不可读时静默跳过）。"""
        try:
            report = self._library.taxonomy.sync_from_zotero()
        except Exception:  # noqa: BLE001 - 同步失败不该影响启动
            logger.debug("同步 Zotero 集合/标签失败", exc_info=True)
            return
        if report.get("collections") or report.get("tags"):
            logger.info(
                "Zotero 导航同步：集合 %d、条目归属 %d、标签 %d",
                report["collections"],
                report.get("links", 0),
                report.get("tags", 0),
            )

    def _maintain_tasks(self) -> None:
        """启动整理：上次退出时还在跑的任务标记中断，30 天前的历史清掉。"""
        try:
            interrupted = self._library.tasks.mark_interrupted()
            if interrupted:
                logger.info("上次退出时有 %d 个翻译任务未完成，已标记中断", interrupted)
            self._library.tasks.prune(days=30)
        except Exception:  # noqa: BLE001 - 整理失败不该阻塞启动
            logger.debug("整理任务表失败", exc_info=True)

    def _task_history(self, limit: int = 5) -> list[dict]:
        """最近完成/失败的任务（面板底部一行一条）。"""
        try:
            tasks = self._library.tasks.list_recent(limit=limit * 2)
        except Exception:  # noqa: BLE001
            return []
        items: list[dict] = []
        for task in tasks:
            if task.status not in ("done", "failed", "interrupted", "cancelled"):
                continue
            items.append(
                {
                    "title": task.doc_title or task.doc_title_zh or f"任务 #{task.id}",
                    "status": task.status,
                    "error": task.error,
                }
            )
            if len(items) >= limit:
                break
        return items

    def _set_engine_state(self, state: str, detail: str = "") -> None:
        """引擎状态（idle / loading / ready / failed）→ 任务中心。"""
        panel = getattr(self, "_task_panel", None)
        if panel is not None:
            panel.set_engine(state, detail)

    def _mark_batch_result(self, ok: bool, error: str = "") -> None:
        """记录当前批量篇目的结果（由 _run_translate 的 finally 调用）。"""
        if not getattr(self, "_batch_active", False):
            return
        for item in getattr(self, "_batch_items", []):
            if item.get("state") == "running":
                item["state"] = "done" if ok else "failed"
                item["error"] = "" if ok else (error or "翻译失败")
                if not ok:
                    self._batch_failures.append(
                        {"title": item.get("title", ""), "error": item["error"]}
                    )
                break
        self._refresh_tasks()

    def _on_status_text(self, text: str, is_error: bool = False) -> None:
        """把设置面板的状态镜像到底部状态条（配色走全局 QSS，错误态换 objectName）。"""
        if not hasattr(self, "_status_label"):
            return
        name = "dsStatusError" if is_error else "dsStatusLabel"
        label = self._status_label
        if label.objectName() != name:
            label.setObjectName(name)
            label.style().unpolish(label)
            label.style().polish(label)
        label.setText(text)

    def _on_translating_changed(self, active: bool) -> None:
        self._translating_active = bool(active)
        self._sync_translate_btn()

    def task_status_text(self) -> str:
        """托盘状态行的唯一口径（翻译中 62% / 批量 2/5 / 空闲）。

        托盘在窗口未提供本方法时会自行推导；提供后以本方法为准，
        口径变更只改这一处。
        """
        if getattr(self, "_translating_active", False):
            total = int(self._progress.maximum())
            if total > 0:
                pct = min(100, round(100 * int(self._progress.value()) / total))
                if getattr(self, "_batch_active", False) and self._batch_total:
                    done = self._batch_total - len(self._batch_queue)
                    return f"翻译中 {pct}% · 批量 {done}/{self._batch_total}"
                return f"翻译中 {pct}%"
            return "翻译中"
        if getattr(self, "_batch_active", False) and self._batch_total:
            done = self._batch_total - len(self._batch_queue)
            return f"批量翻译 {done}/{self._batch_total}"
        return "空闲"

    def _sync_translate_btn(self) -> None:
        """翻译按钮里 babel 模式的可用态：有源文件可译，且不在翻译中。"""
        btn = getattr(self, "_translate_mode_btn", None)
        if btn is None:
            return
        tab = self._active_doc_tab()
        can = (
            tab is not None
            and bool(tab.source_pdf)
            and getattr(tab, "has_source", True)
            and not getattr(self, "_translating_active", False)
        )
        btn.set_segment_enabled("babel", can)

    def _on_theme_requested(self, mode: str) -> None:
        """设置窗口切主题：走应用级 set_theme（会写回配置）。"""
        app = QApplication.instance()
        setter = getattr(app, "set_theme", None)
        if setter is not None:
            setter(mode)
        self._refresh_theme()

    def _on_tray_close_changed(self) -> None:
        """托盘开关变化：重新应用关窗语义（setQuitOnLastWindowClosed 同步）。"""
        app = QApplication.instance()
        apply_settings = getattr(app, "apply_tray_settings", None)
        if apply_settings is not None:
            apply_settings()

    # ═══════════════════════════════════════════════════════════
    # 批量翻译（书架多选 → 顺序排队，复用单篇翻译流程）
    # ═══════════════════════════════════════════════════════════

    def _start_batch_translate(self, doc_ids: list[int]) -> None:
        """把选中文档里"有源文件且还没有译文"的排进队列。"""
        if not doc_ids:
            return
        pending: list[int] = []
        skipped = 0
        done_ids = self._library.translations.doc_ids_with_output()
        for doc_id in doc_ids:
            doc = self._library.documents.get(doc_id)
            if doc is None:
                continue
            has_source = bool(doc.source_path and Path(doc.source_path).is_file())
            has_result = doc.status == STATUS_DONE or doc_id in done_ids
            if has_source and not has_result:
                pending.append(doc_id)
            else:
                skipped += 1
        if not pending:
            self._settings.set_status(
                f"选中的 {len(doc_ids)} 篇都已有译文或缺少源文件，无需翻译"
            )
            return

        self._batch_queue = list(pending)
        self._batch_total = len(pending) + skipped
        self._batch_active = True
        # 任务中心：排队项带标题，供面板显示「第几篇 / 剩几篇」
        self._batch_items = []
        self._batch_failures = []
        for doc_id in pending:
            doc = self._library.documents.get(doc_id)
            self._batch_items.append(
                {
                    "doc_id": doc_id,
                    "title": (doc.title if doc else "") or f"#{doc_id}",
                    "state": "queued",
                    "error": "",
                }
            )
        self._refresh_tasks()
        self._settings.set_status(
            f"批量翻译：{len(pending)} 篇排队" + (f"（跳过 {skipped} 篇）" if skipped else "")
        )
        self._advance_batch()

    def _advance_batch(self) -> None:
        """取队列下一篇：打开它并开始翻译。"""
        queue = getattr(self, "_batch_queue", [])
        if not queue:
            self._batch_active = False
            total = getattr(self, "_batch_total", 0)
            self._settings.set_status(f"批量翻译完成 — 共处理 {total} 篇")
            self._history.refresh()
            self._refresh_library_caption()
            return

        doc_id = queue.pop(0)
        remaining = len(queue)
        for item in getattr(self, "_batch_items", []):
            if item.get("doc_id") == doc_id:
                item["state"] = "running"
        self._refresh_tasks()
        self._open_document(doc_id)
        self._go_reader()   # 批量执行时也停在阅读器页，能看到每篇的翻译进度
        doc = self._library.documents.get(doc_id)
        title = (doc.title if doc else "") or ""
        self._settings.set_status(
            f"批量翻译：{title[:40]}（剩 {remaining} 篇）"
        )
        Qt_single = __import__("PySide6.QtCore", fromlist=["QTimer"]).QTimer
        Qt_single.singleShot(0, self._on_translate)

    # ═══════════════════════════════════════════════════════════
    # 标题译文（书架小字行）
    # ═══════════════════════════════════════════════════════════

    def _title_profile(self):
        """标题翻译用的当前配置（取不到返回 None，调用方跳过）。"""
        try:
            return self._settings.translation_profile()
        except Exception:  # noqa: BLE001 - 配置未就绪时静默跳过
            return None

    def _title_mode(self) -> str:
        """标题译文策略（设置里可改）：off / manual / done_only / auto。

        缺键时按 auto 处理（老版本配置没有这个键）。
        """
        try:
            mode = (self._config.get_str("title_translate_mode") or "").strip().lower()
        except Exception:  # noqa: BLE001 - 配置读取失败按默认策略
            mode = ""
        return mode if mode in ("off", "manual", "done_only", "auto") else "auto"

    def _translate_pending_titles(self, limit: int = 24) -> None:
        """后台补一批标题译文（引擎就绪后调用；已有任务在跑就跳过）。

        - off：完全不补
        - manual：不批量补（只在打开/译完单篇时补那一篇）
        - done_only：只给已有译文的论文补标题
        - auto：按批补
        """
        mode = self._title_mode()
        if mode in ("off", "manual"):
            return
        worker = getattr(self, "_title_worker", None)
        if worker is not None:
            worker.start(limit=limit, only_translated=(mode == "done_only"))

    def _translate_active_title(self) -> None:
        """单篇：打开文档 / 翻译完成后补这一篇的标题译文（manual 也允许）。"""
        if self._title_mode() == "off":
            return
        tab = self._active_doc_tab()
        doc_id = int(getattr(tab, "doc_id", 0) or 0) if tab is not None else 0
        if not doc_id:
            return
        doc = self._library.documents.get(doc_id)
        if doc is None or not needs_title_zh(doc):
            return
        worker = getattr(self, "_title_worker", None)
        if worker is not None:
            worker.start(docs=[doc])

    def _on_titles_translated(self, count: int) -> None:
        """标题译文写完 → 刷新书架（列表直接读 DB）。"""
        if count and hasattr(self, "_history"):
            self._history.refresh()

    def _on_zotero_reimport(self) -> None:
        """从 Zotero 重新导入（只补新文档，不重复登记）。"""
        from src.core.library import zotero

        try:
            report = zotero.import_from_zotero(self._library)
        except Exception:  # noqa: BLE001 - 导入失败不应让窗口崩溃
            logger.warning("Zotero 重新导入失败", exc_info=True)
            return
        logger.info("Zotero 重新导入：%s", report.summary())
        relinked = zotero.relink_missing_sources(self._library)
        self._history.refresh()
        self._refresh_library_caption()
        logger.info("重新关联源文件：%d 篇", relinked)

    def _open_settings_dialog(self) -> None:
        """打开设置窗口（非模态：调参时阅读器仍可用，配置即改即存）。"""
        if getattr(self, "_settings_dialog", None) is None:
            from src.ui.dialogs.settings_dialog import SettingsDialog

            self._settings_dialog = SettingsDialog(self._settings, self._library, self)
            self._settings_dialog.theme_requested.connect(self._on_theme_requested)
            self._settings_dialog.zotero_reimport_requested.connect(
                self._on_zotero_reimport
            )
            self._settings_dialog.tray_close_changed.connect(
                lambda _on: self._on_tray_close_changed()
            )
        self._settings_dialog.show()
        self._settings_dialog.raise_()
        self._settings_dialog.activateWindow()

    def _on_pdf_received(self, path: str) -> None:
        self._load_pdf(path)

    def _on_select_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 PDF 文件", "", "PDF 文件 (*.pdf)")
        if path:
            self._load_pdf(path)

    # ═══════════════════════════════════════════════════════════
    # 书架接线
    # ═══════════════════════════════════════════════════════════

    def _open_document_variant(self, doc_id: int, path: str) -> None:
        """打开某个条目下的译文变体（同一个 Zotero 条目里的另一份 PDF）。

        关键：**不走 import_file** —— 变体不是独立论文，重新入库会把 v5 刚合并掉的
        重复条目又造回来。标签页直接挂父文档的 doc_id，标题用变体文件名。
        """
        variant = Path(str(path or ""))
        if not variant.is_file():
            QMessageBox.warning(self, "文件不存在", f"找不到文件:\n{path}")
            return
        for index, tab in enumerate(self._doc_tabs):
            if tab.source_pdf and tab.source_pdf.resolve() == variant.resolve():
                self._activate_doc_tab(index)
                return
        tab = DocumentTab(
            title=variant.stem[:40],
            doc_id=int(doc_id or 0),
            source_pdf=variant,
            view="source",
            has_source=True,
            source_hash="",
            source_bytes_hash="",
        )
        self._doc_tabs.append(tab)
        self._doc_tab_bar.add_tab(tab.title)
        try:
            self._activate_doc_tab(len(self._doc_tabs) - 1)
        except Exception as exc:  # noqa: BLE001
            QMessageBox.critical(self, "PDF 加载失败", str(exc))
            return
        self._sync_download_btn()
        self._go_reader()

    def _on_library_open(self, doc_id: int) -> None:
        """书架双击 → 打开文档并切到阅读器页。"""
        self._open_document(doc_id)
        if self._active_doc_tab() is not None:
            self._go_reader()
        # 打开即顺手补这一篇的标题译文（manual 策略下也生效，见 _translate_active_title）
        self._translate_active_title()

    def _rough_sidecar_path(self, tab) -> Path:
        """粗译缓存落位：已入库文档放自己的目录，未入库退化为旧 output 布局。"""
        base = self._output_dir
        if getattr(tab, "doc_id", 0):
            doc = self._library.documents.get(tab.doc_id)
            if doc is not None:
                return self._library.document_dir(doc.uid) / (
                    f"{(tab.source_hash or 'nohash')[:32]}.rough.json"
                )
        from src.core.translation.records import rough_cache_path

        return rough_cache_path(base, tab.source_hash or "", tab.source_bytes_hash or "")

    def _migrate_legacy_history(self) -> None:
        """一次性把旧版平铺 output/ 导入文档库（只移动不删除，幂等）。

        只在打包态执行：开发模式的"旧目录"是项目根 output/（开发产物），
        不该被自动搬走；开发态需要迁移时用 _probe/migrate_real.py。
        """
        try:
            from src.core.paths import is_frozen

            if not is_frozen():
                return
            report = migrate_once(self._library, self._output_dir)
            if report is None:
                return
            logger.info("旧历史迁移：%s", report.summary())
            if report.leftovers:
                logger.info("未识别文件 %d 个，保留在原目录", len(report.leftovers))
            if report.errors:
                logger.warning("迁移中有 %d 项失败：%s", len(report.errors), report.errors[:3])
            self._history.refresh()
        except Exception:
            logger.exception("旧历史迁移失败（不影响启动）")

    def _import_zotero(self) -> None:
        """首次启动把 Zotero 里的 PDF 登记进书架（引用模式，不复制、不算指纹）。

        用户没有 Zotero 时静默跳过；测试通过 FORMTRANS_DISABLE_ZOTERO 关闭。
        """
        try:
            report = import_zotero_once(self._library)
            if report is not None:
                logger.info("Zotero 导入：%s", report.summary())

            # Zotero 目录搬过家会让旧记录的绝对路径失效，按文件名补一次关联
            relinked = relink_missing_sources(self._library)
            if relinked:
                logger.info("重新关联源文件：%d 篇", relinked)

            # 补书目信息：把「作者 - 年份 - 标题」拆开，并复用 Zotero 里已有的中文标题。
            # import_once 只跑一次，历史记录拿不到元数据，所以每次启动都补（幂等）。
            enriched = backfill_metadata(self._library)
            if enriched:
                logger.info("补全书目信息：%d 篇", enriched)

            # 存量修复：旧版本把「译文附件」也当成独立论文导入过，这里合并回一条
            # （幂等：第二次跑时那批文档已经软删除了）
            merged = collapse_translation_duplicates(self._library)
            if merged.get("merged"):
                logger.info(
                    "合并重复条目：%d 条并入 %d 个条目（译文转为变体）",
                    merged["merged"],
                    merged.get("groups", 0),
                )

            # Zotero 集合/标签：书架左侧导航的数据源（Zotero 里改过集合后这里跟着变）
            self._sync_zotero_taxonomy()

            if (report is not None and report.imported) or relinked or enriched:
                self._history.refresh()
        except Exception:
            logger.exception("Zotero 导入失败（不影响启动）")

    def _load_pdf(self, path: str) -> None:
        pdf_path = Path(path)
        if not pdf_path.exists():
            QMessageBox.warning(self, "文件不存在", f"找不到文件:\n{path}")
            return

        # 去重：同一文件已作为标签打开 → 切换到已有标签页
        for i, tab in enumerate(self._doc_tabs):
            if tab.source_pdf and tab.source_pdf.resolve() == pdf_path.resolve():
                self._activate_doc_tab(i)
                return

        # ── 登记进文档库（引用模式：只记路径+指纹，不复制原件）──
        # 指纹与页数在 core 层算好；失败则退化为"仅本次会话可见的标签"。
        doc_id = 0
        content_hash = ""
        bytes_hash = ""
        try:
            doc, created = self._library.documents.import_file(pdf_path)
            doc_id = doc.id
            content_hash = doc.content_hash
            bytes_hash = doc.bytes_hash
            logger.info("文档入库 #%d（新建=%s）", doc.id, created)
        except Exception:
            logger.exception("文档入库失败（退化为临时标签）")

        # ── 新建文档标签页并激活（_activate_doc_tab 内部加载到 viewer）──
        tab = DocumentTab(
            title=pdf_path.stem,
            doc_id=doc_id,
            source_pdf=pdf_path,
            view="source",
            has_source=True,
            source_hash=content_hash,
            source_bytes_hash=bytes_hash,
        )
        self._doc_tabs.append(tab)
        self._doc_tab_bar.add_tab(tab.title)
        try:
            self._activate_doc_tab(len(self._doc_tabs) - 1)
        except Exception as exc:
            QMessageBox.critical(self, "PDF 加载失败", str(exc))
            return

        self._sync_download_btn()   # 新文档没有译文 → 下载按钮不出现
        self._history.refresh()  # 新文档立即出现在书架
        self._refresh_library_caption()
        self._go_reader()

        # 若该文件已翻译过，给出可复用提示（真正复用发生在点击「翻译」时）
        if content_hash or bytes_hash:
            reuse = self._history.find_by_hash(content_hash or "", bytes_hash or "")
            if reuse is not None:
                self._settings.set_status(
                    f"已找到该文件的翻译记录（{reuse.display_name}），点击「翻译」可直接复用"
                )

    # ═══════════════════════════════════════════════════════════
    # 拖拽
    # ═══════════════════════════════════════════════════════════

    def dragEnterEvent(self, event: QDragEnterEvent | None) -> None:
        if event is None:
            return
        if any(Path(u.toLocalFile()).suffix.lower() == ".pdf" for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent | None) -> None:
        if event is None:
            return
        for url in event.mimeData().urls():
            path = Path(url.toLocalFile())
            if path.suffix.lower() == ".pdf" and path.exists():
                self._load_pdf(str(path.resolve()))
                event.acceptProposedAction()
                return

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._minimap and self._minimap.isVisible():
            self._position_minimap()
        if getattr(self, "_tasks_visible", False):
            self._position_task_panel()

    # ═══════════════════════════════════════════════════════════
    # 事件过滤器（viewer 尺寸变化 → minimap 跟随）
    # ═══════════════════════════════════════════════════════════

    def eventFilter(self, watched, event) -> bool:
        """窗口事件分发：无边框边缘缩放 + viewer 尺寸变化 → minimap 跟随。

        边缘缩放：无边框窗口没有原生缩放边框，通过应用级事件过滤器在
        窗口边缘检测鼠标按下/拖动实现跨平台缩放。
        """
        # 无边框窗口边缘缩放（跨平台）；防御性捕获——应用级过滤器会收到
        # 各类事件（含 QWindow 等原生对象），单个异常不得拖垮整个应用
        try:
            if self._chrome_handle_event(watched, event):
                return True
        except Exception:
            logger.debug("Window chrome event error", exc_info=True)
        # 监听 viewer 的 Resize，实时重定位 minimap（侧边栏动画期间 viewer 逐帧变宽）
        if watched is self._viewer and event.type() == QEvent.Type.Resize:
            self._on_viewer_resized()
        return super().eventFilter(watched, event)

    def _on_viewer_resized(self) -> None:
        """viewer 尺寸变化时重定位 minimap（高度变化才重算面板几何）。"""
        if self._minimap is None or not self._minimap.isVisible():
            return
        h = self._viewer.height()
        if self._last_viewer_h != h:
            self._last_viewer_h = h
            self._minimap.refresh_geometry()  # 面板高度随 viewer 高度封顶
        x = self._viewer.width() - self._minimap.width() - 8
        y = 8
        self._minimap.move(x, y)
        self._minimap.raise_()

