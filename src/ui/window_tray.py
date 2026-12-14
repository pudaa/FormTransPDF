"""
系统托盘驻留 —— QSystemTrayIcon 封装（Phase 2.5）。

职责边界：只解决两件事 —— 「窗口收起来之后怎么回来」与「怎么看进度」，
不含业务逻辑。菜单固定为 4 个动作 + 1 行只读状态。

设计结论（docs/PLAN_tray.md，逐条对应）：

- **关窗 ≠ 退出**：在 Close 事件阶段换成隐藏，并与
  ``QApplication.setQuitOnLastWindowClosed(False)`` 成对修改（只改一处就会出现
  「关窗后进程还在但托盘没了」）。隐藏时不释放引擎 —— 引擎/显存只在真正退出时
  回收，避免「收进托盘省心」变成「显存一直占着」。
- **退出只有一条路径**：``quit()`` 调主窗口 ``close()``，复用其 closeEvent 里
  已有的清理入口（停翻译引擎、卸载 PDF、保存阅读态），再退出事件循环；
  托盘图标在 quit 之前隐藏，否则任务栏留下幽灵图标。
- **图标**：``icon_factory`` 渲染 icons/ 下的单色 SVG（模板色替换为当前主题
  accent），一次生成 16/24/32/48 多尺寸 QIcon，系统按 DPI 自取；切主题重绘。
  不用固定 px 的单个 pixmap —— DPI 一变就糊。
- **菜单**：QMenu 是独立弹窗，主题切换后必须重新套色；Win11 下 QMenu 自带
  投影会在窗口内部被裁出 3~6px 硬边，需整组重设 windowFlags 清掉（幂等）。
- **Explorer 重启**：监听任务栏创建消息（TaskbarCreated）重建图标，另有低频
  自检兜底。

平台降级：``QSystemTrayIcon.isSystemTrayAvailable()`` 为假（离屏测试 / 无托盘
桌面）时不创建托盘图标，只记录日志并让调用方保持「关闭即退出」。
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from PySide6.QtCore import (
    QAbstractNativeEventFilter,
    QEvent,
    QObject,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from src.core.config import default_for
from src.ui.base.icon_factory import svg_pixmap
from src.ui.base.theme import RADIUS_MD, RADIUS_SM, theme_manager

logger = logging.getLogger(__name__)

# ── 图标 ───────────────────────────────────────────────────
# 托盘图标取 icons/ 下的书架字形：24 网格实心轮廓，16px 下仍可辨认。
TRAY_ICON_NAME = "shelf"
# 多尺寸：系统按当前缩放挑最接近的一档（125%→24、200%→32）
TRAY_ICON_SIZES: tuple[int, ...] = (16, 24, 32, 48)
# 4x 缩放的补充档位，避免高 DPI 下放大插值
TRAY_ICON_EXTRA_SIZES: tuple[int, ...] = (64, 96)

# ── 菜单文案（名词短语，不写解释性文案）──────────────────
MENU_SHOW = "显示主窗口"
MENU_LIBRARY = "打开书架"
MENU_SETTINGS = "设置"
MENU_QUIT = "退出"

IDLE_TEXT = "空闲"
_TRAY_NOTICE = "已最小化到托盘"

# ── 配置键 ─────────────────────────────────────────────────
_CLOSE_TO_TRAY_KEY = "close_to_tray"
_MESSAGE_TIMEOUT_KEY = "tray_message_timeout"

# Explorer 重启兜底自检间隔（消息是主路径）
_WATCHDOG_MS = 15000


# ═══════════════════════════════════════════════════════════════
# 图标渲染
# ═══════════════════════════════════════════════════════════════

def build_tray_icon(
    color: QColor | str | None = None,
    sizes: tuple[int, ...] | None = None,
    name: str = TRAY_ICON_NAME,
) -> QIcon:
    """按当前主题强调色渲染多尺寸托盘 QIcon。

    颜色不硬编码：亮色主题取 palette.accent（青铜），暗色主题同样取 accent（金），
    模板色替换与缓存由 icon_factory 负责。
    """
    tint = QColor(color) if color is not None else QColor(theme_manager.palette.accent)
    scale = sizes if sizes is not None else TRAY_ICON_SIZES + TRAY_ICON_EXTRA_SIZES
    icon = QIcon()
    for px in scale:
        icon.addPixmap(svg_pixmap(name, tint, int(px)))
    return icon


def _menu_action_icon(name: str) -> QIcon:
    """菜单项图标：次要文字色，比正文安静（菜单不是工具栏）。"""
    color = theme_manager.palette.text_secondary
    icon = QIcon()
    for px in (16, 32):
        icon.addPixmap(svg_pixmap(name, color, px))
    return icon


# ═══════════════════════════════════════════════════════════════
# 窗口唤起（无边框窗口需要补一次延时激活）
# ═══════════════════════════════════════════════════════════════

def activate_window(window) -> None:
    """把主窗口从托盘唤回：清最小化 → show → raise/activate。

    无边框窗口（window_chrome）从托盘唤回时首帧可能拿不到前台焦点，
    必须在事件循环下一拍再 activateWindow 一次。
    """
    if window is None:
        return
    try:
        state = window.windowState()
        window.setWindowState(
            (state & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
        )
        window.show()
        window.raise_()
        window.activateWindow()
    except Exception:  # noqa: BLE001 - 唤起失败不应打断托盘交互
        logger.debug("唤起主窗口失败", exc_info=True)
        return
    QTimer.singleShot(0, window.activateWindow)


# ═══════════════════════════════════════════════════════════════
# 只读任务状态（菜单第二行）
# ═══════════════════════════════════════════════════════════════

def _progress_percent(bar) -> int | None:
    """从进度条读百分比；无有效区间时返回 None（调用方退化为纯文字）。"""
    if bar is None:
        return None
    try:
        maximum = int(bar.maximum())
        value = int(bar.value())
    except Exception:  # noqa: BLE001 - 控件已销毁
        return None
    if maximum <= 0:
        return None
    return max(0, min(100, round(100 * value / maximum)))


def task_status_text(window) -> str:
    """托盘状态行：翻译中 62% / 批量翻译 2/5 / 粗译 45% / 空闲。

    优先调用主窗口的 ``task_status_text()``（若其提供该接口）；否则从既有状态
    （_translating_active / _progress / 批量队列 / viewer 粗译进度）推导，
    无需新增信号即可反映进度。
    """
    if window is None:
        return IDLE_TEXT

    hook = getattr(window, "task_status_text", None)
    if callable(hook):
        try:
            text = str(hook() or "").strip()
        except Exception:  # noqa: BLE001 - 状态读取失败退回推导
            logger.debug("读取主窗口任务状态失败", exc_info=True)
            text = ""
        if text:
            return text

    translating = bool(getattr(window, "_translating_active", False))
    percent = _progress_percent(getattr(window, "_progress", None))

    batch_active = bool(getattr(window, "_batch_active", False))
    batch_total = int(getattr(window, "_batch_total", 0) or 0)
    batch_index = 0
    if batch_active:
        queue = getattr(window, "_batch_queue", None) or []
        batch_index = max(0, batch_total - len(queue))

    if translating:
        head = f"翻译中 {percent}%" if percent is not None else "翻译中"
        if batch_active and batch_total:
            return f"{head} · 批量 {batch_index}/{batch_total}"
        return head

    if batch_active and batch_total:
        return f"批量翻译 {batch_index}/{batch_total}"

    viewer = getattr(window, "_viewer", None)
    is_running = getattr(viewer, "rough_is_running", None)
    if callable(is_running):
        try:
            if is_running():
                counts = getattr(viewer, "rough_progress_counts", None)
                done_n, total_n = counts() if callable(counts) else (0, 0)
                if total_n:
                    return f"粗译 {round(100 * done_n / total_n)}%"
                return "粗译中"
        except Exception:  # noqa: BLE001 - 视口未就绪
            logger.debug("读取粗译进度失败", exc_info=True)

    return IDLE_TEXT


# ═══════════════════════════════════════════════════════════════
# 配置读取（失败一律回落声明式默认值）
# ═══════════════════════════════════════════════════════════════

def close_to_tray_preference() -> bool:
    """读取「关窗是否收进托盘」；读不到就用 core.config 的默认值。"""
    try:
        from src.ui.services.config_store import ConfigStore

        return bool(ConfigStore().get_bool(_CLOSE_TO_TRAY_KEY))
    except Exception:  # noqa: BLE001 - 配置层异常不应影响托盘
        logger.debug("读取 %s 失败，使用默认值", _CLOSE_TO_TRAY_KEY, exc_info=True)
        return bool(default_for(_CLOSE_TO_TRAY_KEY))


def message_timeout() -> int:
    """托盘气泡停留时长（毫秒，夹在 1~10 秒之间）。"""
    try:
        from src.ui.services.config_store import ConfigStore

        value = int(ConfigStore().get(_MESSAGE_TIMEOUT_KEY))
    except Exception:  # noqa: BLE001 - 同上
        value = int(default_for(_MESSAGE_TIMEOUT_KEY))
    return max(1000, min(10000, value))


# ═══════════════════════════════════════════════════════════════
# 菜单样式与 Win11 投影清理
# ═══════════════════════════════════════════════════════════════

def menu_stylesheet() -> str:
    """托盘菜单专用样式：QMenu 是独立弹窗，必须显式给色（不继承窗口样式表）。"""
    tp = theme_manager.palette
    return f"""
QMenu {{
    background: {tp.surface_elevated.name()};
    color: {tp.text_primary.name()};
    border: 1px solid {tp.outline.name()};
    border-radius: {RADIUS_MD}px;
    padding: 6px;
}}
QMenu::item {{
    padding: 6px 18px 6px 8px;
    border-radius: {RADIUS_SM}px;
    color: {tp.text_primary.name()};
}}
QMenu::item:selected {{ background: {tp.accent_muted.name()}; color: {tp.accent_press.name()}; }}
QMenu::item:disabled {{ color: {tp.text_disabled.name()}; }}
QMenu::separator {{ height: 1px; background: {tp.divider.name()}; margin: 5px 8px; }}
"""


def strip_menu_shadow(menu: QMenu) -> None:
    """清掉 QMenu 的投影效果与 Win11 硬边（幂等，可反复调用）。

    Qt 6.10+ 的 QWindows11Style 给 QMenu 装了 QGraphicsDropShadowEffect，
    阴影画在窗口内部、被边缘裁掉，表现为右下角 3~6px 硬边。
    NoDropShadowWindowHint 对 QMenu 无效 —— 必须整组重设 windowFlags；
    且只在缺标志时写：重复设置会重建窗口，菜单开着时切主题会把它关掉。
    """
    if menu.graphicsEffect() is not None:
        menu.setGraphicsEffect(None)
    wanted = (
        menu.windowFlags()
        | Qt.WindowType.NoDropShadowWindowHint
        | Qt.WindowType.FramelessWindowHint
    )
    if menu.windowFlags() != wanted:
        menu.setWindowFlags(wanted)


# ═══════════════════════════════════════════════════════════════
# Explorer 重启（TaskbarCreated 消息）
# ═══════════════════════════════════════════════════════════════

class _TaskbarCreatedFilter(QAbstractNativeEventFilter):
    """监听任务栏创建消息：Explorer 重启后托盘图标随旧任务栏消失，收到即重建。"""

    def __init__(self, on_taskbar_created: Callable[[], None]) -> None:
        super().__init__()
        self._callback = on_taskbar_created
        self._message_id = 0
        try:
            import ctypes

            self._message_id = int(
                ctypes.windll.user32.RegisterWindowMessageW("TaskbarCreated")
            )
        except Exception:  # noqa: BLE001 - 非 Windows / 调用失败：只靠自检兜底
            self._message_id = 0

    def nativeEventFilter(self, event_type, message):  # noqa: N802 - Qt 命名
        if not self._message_id:
            return False, 0
        try:
            if hasattr(event_type, "data"):
                kind = bytes(event_type.data())
            else:
                kind = bytes(event_type)
        except Exception:  # noqa: BLE001 - 事件类型不可解析
            return False, 0
        if kind not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return False, 0
        try:
            from ctypes import wintypes

            msg = wintypes.MSG.from_address(int(message))
            if msg.message == self._message_id:
                self._callback()
        except Exception:  # noqa: BLE001 - 消息解析失败不影响其它原生消息
            logger.debug("处理 TaskbarCreated 消息失败", exc_info=True)
        return False, 0


# ═══════════════════════════════════════════════════════════════
# 托盘控制器
# ═══════════════════════════════════════════════════════════════

class TrayController(QObject):
    """托盘图标 + 菜单 + 关窗语义 + Explorer 重启恢复。

    :param window: 主窗口（只用到 show/hide/close 与已有清理入口）
    :param app: QApplication；默认取当前实例
    :param tray_available: 覆盖平台探测结果（离屏测试注入）
    :param close_to_tray: 覆盖配置值（测试注入；生产不传，读配置）
    :param intercept_close: 是否由本控制器在 Close 事件阶段改为隐藏；
        主窗口 closeEvent 若已内置分支，可传 False 避免双重处理
    :param quit_hook: 退出收尾回调，默认 ``QApplication.quit()``（测试注入记录器）
    """

    def __init__(
        self,
        window,
        app: QApplication | None = None,
        *,
        tray_available: bool | None = None,
        close_to_tray: bool | None = None,
        intercept_close: bool = True,
        quit_hook: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self._window = window
        self._app = app if app is not None else QApplication.instance()
        self._platform_available = bool(QSystemTrayIcon.isSystemTrayAvailable())
        self.available = (
            self._platform_available if tray_available is None else bool(tray_available)
        )
        self._close_to_tray_pref = (
            close_to_tray_preference() if close_to_tray is None else bool(close_to_tray)
        )
        self._intercept_close = bool(intercept_close)
        self._quit_hook = quit_hook
        self._quitting = False
        self._hide_count = 0
        self._notice_shown = False
        self._icon: QSystemTrayIcon | None = None
        self._menu: QMenu | None = None
        self._taskbar_filter: _TaskbarCreatedFilter | None = None
        self._watchdog: QTimer | None = None

        self._build_menu()
        if self.available:
            self._build_icon()
        else:
            logger.info(
                "系统托盘不可用（isSystemTrayAvailable=False）：关闭窗口即退出，不驻留"
            )
        if self._intercept_close and window is not None:
            window.installEventFilter(self)

    # ── 只读状态 ───────────────────────────────────────────

    @property
    def hide_on_close(self) -> bool:
        """关窗是否收进托盘 = 托盘可用 且 配置开启 且 由本控制器拦截。"""
        return bool(self.available and self._close_to_tray_pref and self._intercept_close)

    @property
    def menu(self) -> QMenu | None:
        return self._menu

    @property
    def tray_icon(self) -> QSystemTrayIcon | None:
        return self._icon

    @property
    def status_action(self):
        return self._act_status

    @property
    def hide_count(self) -> int:
        """收进托盘的次数（测试与诊断用）。"""
        return self._hide_count

    def status_text(self) -> str:
        return task_status_text(self._window)

    # ── 构建 ───────────────────────────────────────────────

    def _build_menu(self) -> None:
        menu = QMenu()
        menu.setObjectName("trayMenu")
        self._menu = menu     # 与菜单同生命周期的唯一引用，防止被 Python GC 连带删除

        self._act_show = menu.addAction(MENU_SHOW)
        self._act_show.triggered.connect(self.show_main)

        # 只读状态行：不承载动作，永远禁用（避免出现点不动的可点项）
        self._act_status = menu.addAction(IDLE_TEXT)
        self._act_status.setEnabled(False)

        menu.addSeparator()
        self._act_library = menu.addAction(MENU_LIBRARY)
        self._act_library.triggered.connect(self.open_library)
        self._act_settings = menu.addAction(MENU_SETTINGS)
        self._act_settings.triggered.connect(self.open_settings)

        menu.addSeparator()
        self._act_quit = menu.addAction(MENU_QUIT)
        self._act_quit.triggered.connect(self.quit)

        menu.aboutToShow.connect(self._on_about_to_show)
        self._apply_action_icons()
        self._style_menu()
        self._sync_status()

    def _build_icon(self) -> None:
        icon = QSystemTrayIcon(self)
        icon.setIcon(build_tray_icon())
        icon.setToolTip(self._tooltip_text())
        if self._menu is not None:
            icon.setContextMenu(self._menu)
        icon.activated.connect(self._on_activated)
        self._icon = icon
        if self._platform_available:
            icon.show()
        self._install_taskbar_watch()
        self._start_watchdog()

    def _install_taskbar_watch(self) -> None:
        """Windows 专用：监听 Explorer 重启消息。"""
        if sys.platform != "win32" or self._app is None:
            return
        try:
            watcher = _TaskbarCreatedFilter(self.restore_tray_icon)
            self._app.installNativeEventFilter(watcher)
            self._taskbar_filter = watcher
        except Exception:  # noqa: BLE001 - 装不上就只靠自检
            logger.debug("安装 TaskbarCreated 监听失败", exc_info=True)

    def _start_watchdog(self) -> None:
        timer = QTimer(self)
        timer.setInterval(_WATCHDOG_MS)
        timer.timeout.connect(self._on_watchdog)
        timer.start()
        self._watchdog = timer

    # ── 主题 ───────────────────────────────────────────────

    def refresh_theme(self) -> None:
        """主题切换后重绘图标、菜单项图标与菜单底色。"""
        self._style_menu()
        self._apply_action_icons()
        if self._icon is not None:
            self._icon.setIcon(build_tray_icon())
            self._icon.setToolTip(self._tooltip_text())

    def _apply_action_icons(self) -> None:
        for action, name in (
            (self._act_show, "restore"),
            (self._act_library, "shelf"),
            (self._act_settings, "settings"),
            (self._act_quit, "close"),
        ):
            action.setIcon(_menu_action_icon(name))

    def _style_menu(self) -> None:
        if self._menu is None:
            return
        self._menu.setStyleSheet(menu_stylesheet())
        strip_menu_shadow(self._menu)

    # ── 菜单动作 ───────────────────────────────────────────

    def show_main(self) -> None:
        activate_window(self._window)
        self._sync_status()

    def open_library(self) -> None:
        """唤起窗口并切到书架页。"""
        activate_window(self._window)
        go_library = getattr(self._window, "_go_library", None)
        if callable(go_library):
            try:
                go_library()
            except Exception:  # noqa: BLE001 - 页面切换失败不影响唤起
                logger.debug("切换到书架页失败", exc_info=True)
        self._sync_status()

    def open_settings(self) -> None:
        """唤起窗口并打开设置窗口。"""
        activate_window(self._window)
        opener = getattr(self._window, "_open_settings_dialog", None)
        if callable(opener):
            try:
                opener()
            except Exception:  # noqa: BLE001 - 设置窗口失败不影响唤起
                logger.debug("打开设置窗口失败", exc_info=True)
        self._sync_status()

    def quit(self) -> None:
        """托盘「退出」：先走主窗口既有清理，再退出事件循环。

        清理逻辑不在本模块重新实现 —— ``window.close()`` 会走主窗口 closeEvent 里
        已有的入口：保存阅读态 → 卸载 PDF（viewer.shutdown）→ 停内置引擎
        （回收 llama-server 子进程）。托盘图标必须在 quit 之前隐藏。
        """
        if self._quitting:
            return
        self._quitting = True
        logger.info("托盘退出：先执行主窗口清理，再退出应用")
        try:
            if self._window is not None:
                self._window.close()
        except Exception:  # noqa: BLE001 - 清理失败也必须退出，否则进程残留
            logger.exception("退出前清理主窗口失败")
        self.shutdown()
        hook = self._quit_hook
        if hook is not None:
            hook()
            return
        app = self._app if self._app is not None else QApplication.instance()
        if app is not None:
            app.quit()

    def hide_to_tray(self) -> None:
        """收进托盘：先落一次阅读态，再隐藏窗口；**不关引擎**。"""
        saver = getattr(self._window, "_save_reading_state", None)
        if callable(saver):
            try:
                saver()
            except Exception:  # noqa: BLE001 - 保存失败不应阻止收起
                logger.debug("保存阅读态失败", exc_info=True)
        self._hide_count += 1
        try:
            self._window.hide()
        except Exception:  # noqa: BLE001 - 窗口已销毁
            logger.debug("隐藏主窗口失败", exc_info=True)
        self._sync_status()
        if not self._notice_shown:
            self._notice_shown = True
            self.notify("FormTransPDF", _TRAY_NOTICE)

    def notify(self, title: str, message: str) -> bool:
        """系统通知（只用于自动事件；手动操作结果必须落在应用内）。"""
        icon = self._icon
        if icon is None:
            return False
        try:
            icon.showMessage(
                title,
                message,
                QSystemTrayIcon.MessageIcon.Information,
                message_timeout(),
            )
            return True
        except Exception:  # noqa: BLE001 - 通知失败静默
            logger.debug("托盘通知失败", exc_info=True)
            return False

    # ── 关窗语义 ───────────────────────────────────────────

    def set_close_to_tray(self, enabled: bool) -> None:
        """配置变化后更新关窗语义（调用方负责同步 setQuitOnLastWindowClosed）。"""
        self._close_to_tray_pref = bool(enabled)

    def refresh_close_semantics(self) -> bool:
        """重新读配置并返回最新的 hide_on_close。"""
        self._close_to_tray_pref = close_to_tray_preference()
        return self.hide_on_close

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if (
            watched is self._window
            and event.type() == QEvent.Type.Close
            and self.hide_on_close
            and not self._quitting
        ):
            # 关窗 ≠ 退出：吞掉 Close 事件换成隐藏。
            # 隐藏路径不跑 closeEvent，因此引擎/显存保持占用（只在真退出时回收）。
            event.ignore()
            self.hide_to_tray()
            return True
        return False

    # ── Explorer 重启恢复 ─────────────────────────────────

    def restore_tray_icon(self) -> None:
        """任务栏重建后重新挂载托盘图标（hide→show 会重新注册图标）。"""
        if self._icon is None or not self._platform_available:
            return
        logger.info("任务栏重建：重新挂载托盘图标")
        try:
            self._icon.hide()
            self._icon.show()
        except Exception:  # noqa: BLE001 - 图标已失效
            logger.debug("恢复托盘图标失败", exc_info=True)

    def _on_watchdog(self) -> None:
        """低频自检：状态文字 + 图标可见性（TaskbarCreated 之外的兜底）。"""
        self._sync_status()
        icon = self._icon
        if icon is not None and self._platform_available and not icon.isVisible():
            self.restore_tray_icon()

    # ── 事件 ───────────────────────────────────────────────

    def _on_activated(self, reason) -> None:
        """单击无动作（避免误触），双击显示主窗口。"""
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.show_main()

    def _on_about_to_show(self) -> None:
        self._sync_status()
        if self._menu is not None:
            strip_menu_shadow(self._menu)

    # ── 内部 ───────────────────────────────────────────────

    def _sync_status(self) -> None:
        text = task_status_text(self._window)
        action = getattr(self, "_act_status", None)
        if action is not None:
            action.setText(text)
        if self._icon is not None:
            self._icon.setToolTip(f"FormTransPDF · {text}")

    def _tooltip_text(self) -> str:
        return f"FormTransPDF · {task_status_text(self._window)}"

    def shutdown(self) -> None:
        """隐藏并释放托盘资源（退出前必须调用，否则任务栏残留图标）。"""
        if self._watchdog is not None:
            self._watchdog.stop()
            self._watchdog = None
        if self._taskbar_filter is not None and self._app is not None:
            try:
                self._app.removeNativeEventFilter(self._taskbar_filter)
            except Exception:  # noqa: BLE001 - 已移除
                logger.debug("移除 TaskbarCreated 监听失败", exc_info=True)
            self._taskbar_filter = None
        icon = self._icon
        if icon is not None:
            try:
                icon.hide()
            except Exception:  # noqa: BLE001 - 图标已销毁
                logger.debug("隐藏托盘图标失败", exc_info=True)
            self._icon = None
        if self._window is not None and self._intercept_close:
            try:
                self._window.removeEventFilter(self)
            except Exception:  # noqa: BLE001 - 窗口已销毁
                logger.debug("移除关窗拦截失败", exc_info=True)
