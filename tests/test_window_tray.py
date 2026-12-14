"""系统托盘（Phase 2.5）回归测试。

全部离屏执行：不创建真实托盘图标、不弹窗口、不写用户配置（close_to_tray 等
值通过构造参数注入），也不碰真实文档库（conftest 已隔离数据目录）。
"""

from __future__ import annotations

import sys
import time
import uuid

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QProgressBar, QSystemTrayIcon, QWidget

from src.core.config import DEFAULTS, default_for
from src.ui.base.theme import ThemeMode, theme_manager
from src.ui.window_tray import (
    IDLE_TEXT,
    MENU_LIBRARY,
    MENU_QUIT,
    MENU_SETTINGS,
    MENU_SHOW,
    TRAY_ICON_SIZES,
    TrayController,
    activate_window,
    build_tray_icon,
    menu_stylesheet,
    strip_menu_shadow,
    task_status_text,
)


# ═══════════════════════════════════════════════════════════════
# 夹具
# ═══════════════════════════════════════════════════════════════

@pytest.fixture(autouse=True)
def _restore_theme():
    """主题是进程级单例：测试改过之后必须还原，避免污染其它测试。"""
    original = theme_manager.mode
    yield
    theme_manager.set_mode(original)


class FakeWindow(QWidget):
    """主窗口替身：记录 closeEvent 与阅读态保存是否被调用。"""

    def __init__(self) -> None:
        super().__init__()
        self.cleanup_calls = 0
        self.reading_saved = 0

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self.cleanup_calls += 1
        super().closeEvent(event)

    def _save_reading_state(self) -> None:
        self.reading_saved += 1


@pytest.fixture
def window(qapp):
    w = FakeWindow()
    yield w
    w.close()
    w.deleteLater()


def _tray(qapp, window, **kwargs):
    """构造托盘控制器（默认走「托盘可用」分支；退出回调不真退事件循环）。"""
    kwargs.setdefault("tray_available", True)
    kwargs.setdefault("close_to_tray", True)
    kwargs.setdefault("quit_hook", lambda: None)
    return TrayController(window, qapp, **kwargs)


def _dominant_color(pixmap) -> str:
    """取占比最高的不透明像素色（托盘字形是实心填充）。"""
    image = pixmap.toImage()
    tally: dict[str, int] = {}
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() >= 128:
                tally[color.name()] = tally.get(color.name(), 0) + 1
    return max(tally.items(), key=lambda kv: kv[1])[0] if tally else ""


# ═══════════════════════════════════════════════════════════════
# 配置声明
# ═══════════════════════════════════════════════════════════════

def test_config_declares_tray_keys():
    assert DEFAULTS["close_to_tray"] is True
    assert default_for("close_to_tray") is True
    assert int(default_for("tray_message_timeout")) > 0


# ═══════════════════════════════════════════════════════════════
# 平台降级
# ═══════════════════════════════════════════════════════════════

def test_degrades_when_system_tray_unavailable(qapp, window, caplog):
    """无托盘环境（离屏/无任务栏）：不建图标、不收托盘、留日志。"""
    assert QSystemTrayIcon.isSystemTrayAvailable() is False, "离屏平台应无托盘"

    with caplog.at_level("INFO", logger="src.ui.window_tray"):
        tray = TrayController(window, qapp, quit_hook=lambda: None)

    assert tray.available is False
    assert tray.hide_on_close is False, "托盘不可用时必须降级为关闭即退出"
    assert tray.tray_icon is None
    assert "系统托盘不可用" in caplog.text
    tray.shutdown()


def test_close_is_real_close_when_degraded(qapp, window):
    tray = TrayController(window, qapp, quit_hook=lambda: None)
    window.show()
    assert window.close() is True
    assert window.cleanup_calls == 1
    tray.shutdown()


# ═══════════════════════════════════════════════════════════════
# 菜单
# ═══════════════════════════════════════════════════════════════

def test_menu_items_and_readonly_status(qapp, window):
    tray = _tray(qapp, window)
    labels = [a.text() for a in tray.menu.actions() if not a.isSeparator()]

    assert labels == [MENU_SHOW, IDLE_TEXT, MENU_LIBRARY, MENU_SETTINGS, MENU_QUIT]
    status = tray.status_action
    assert status.isEnabled() is False, "任务状态行必须只读"
    assert status.icon().isNull(), "状态行不挂图标（不是动作）"
    tray.shutdown()


def test_menu_labels_use_no_symbol_glyphs(qapp, window):
    """硬约束：图标只用 SVG，菜单文案里不允许出现字符符号（叉、展开箭头、竖排省略号等）。"""
    tray = _tray(qapp, window)
    # 关窗叉、展开箭头、竖排省略号、勾选记号、警示等字符符号的码位
    banned = {chr(code) for code in (
        0x2715, 0x2716, 0x2717, 0x25BE, 0x25B8, 0x22EE, 0x22EF, 0x2026,
        0x2192, 0x2190, 0x2191, 0x2193, 0x25CF, 0x25CB, 0x25C6,
        0x2605, 0x2606, 0x2713, 0x2714, 0x26A0,
    )}
    for action in tray.menu.actions():
        if action.isSeparator():
            continue
        text = action.text()
        assert text, "菜单项不能为空"
        assert not (set(text) & banned), f"菜单项出现字符符号：{text}"
        assert not any(ord(ch) > 0x1F000 for ch in text), f"菜单项出现 emoji：{text}"
    tray.shutdown()


def test_menu_icons_come_from_svg_library(qapp, window):
    tray = _tray(qapp, window)
    for action in (tray._act_show, tray._act_library, tray._act_settings, tray._act_quit):
        assert not action.icon().isNull(), f"{action.text()} 缺图标"
        assert action.icon().availableSizes(), "图标应带多尺寸位图"
    tray.shutdown()


# ═══════════════════════════════════════════════════════════════
# 图标
# ═══════════════════════════════════════════════════════════════

def test_tray_icon_is_multisize(qapp):
    icon = build_tray_icon()
    sizes = {(s.width(), s.height()) for s in icon.availableSizes()}
    for px in TRAY_ICON_SIZES:
        assert (px, px) in sizes, f"缺少 {px}px 尺寸（DPI 一变就糊）"
    assert not icon.isNull()


def test_tray_icon_follows_theme_tokens(qapp):
    """亮/暗主题各取 palette.accent 渲染 —— 颜色不硬编码。"""
    theme_manager.set_mode(ThemeMode.LIGHT)
    light_expected = theme_manager.palette.accent.name()
    light = _dominant_color(build_tray_icon().pixmap(32))
    assert light == light_expected

    theme_manager.set_mode(ThemeMode.DARK)
    dark_expected = theme_manager.palette.accent.name()
    dark = _dominant_color(build_tray_icon().pixmap(32))
    assert dark == dark_expected
    assert light != dark, "两套主题的颜色必须不同"


def test_theme_switch_repaints_tray_icon_and_menu(qapp, window):
    theme_manager.set_mode(ThemeMode.LIGHT)
    tray = _tray(qapp, window)
    before_icon = _dominant_color(tray.tray_icon.icon().pixmap(32))
    before_qss = menu_stylesheet()

    theme_manager.set_mode(ThemeMode.DARK)
    tray.refresh_theme()

    after_icon = _dominant_color(tray.tray_icon.icon().pixmap(32))
    assert after_icon == theme_manager.palette.accent.name()
    assert after_icon != before_icon
    # 菜单是独立弹窗：必须随主题重套（QSS 里出现新的强调色）
    assert tray.menu.styleSheet() == menu_stylesheet()
    assert tray.menu.styleSheet() != before_qss
    tray.shutdown()


def test_menu_shadow_stripped_idempotently(qapp, window):
    """Win11 下 QMenu 自带投影会裁出硬边：清一次即可，反复调用不重建窗口。"""
    tray = _tray(qapp, window)
    assert tray.menu.graphicsEffect() is None

    flags = tray.menu.windowFlags()
    strip_menu_shadow(tray.menu)
    strip_menu_shadow(tray.menu)
    assert tray.menu.windowFlags() == flags, "重复清理不应改写窗口标志"
    assert flags & Qt.WindowType.NoDropShadowWindowHint
    tray.shutdown()


# ═══════════════════════════════════════════════════════════════
# 关窗语义
# ═══════════════════════════════════════════════════════════════

def test_close_hides_to_tray_without_running_cleanup(qapp, window):
    tray = _tray(qapp, window)
    window.show()
    assert window.isVisible() is True

    closed = window.close()

    assert closed is False, "Close 事件被忽略 → close() 返回 False"
    assert window.isVisible() is False
    assert tray.hide_count == 1
    assert window.cleanup_calls == 0, "隐藏不得释放引擎/显存"
    assert window.reading_saved == 1, "收起前落一次阅读态"
    tray.shutdown()


def test_close_quits_when_preference_disabled(qapp, window):
    tray = _tray(qapp, window, close_to_tray=False)
    assert tray.hide_on_close is False

    window.show()
    assert window.close() is True
    assert window.cleanup_calls == 1
    assert tray.hide_count == 0
    tray.shutdown()


def test_close_quits_after_shutdown(qapp, window):
    """退出流程 shutdown 之后不再拦截关窗（否则关不掉）。"""
    tray = _tray(qapp, window)
    tray.shutdown()
    window.show()

    assert window.close() is True
    assert window.cleanup_calls == 1


def test_tray_quit_runs_cleanup_then_hides_icon(qapp, window):
    calls: list[str] = []
    tray = _tray(
        qapp,
        window,
        quit_hook=lambda: calls.append("quit"),
    )
    window.show()
    window.close()                      # 先收进托盘
    assert window.reading_saved == 1

    tray.quit()

    assert window.cleanup_calls == 1, "真退出必须走主窗口既有清理入口"
    assert tray.tray_icon is None, "图标要先隐藏再退出，避免任务栏残留"
    assert calls == ["quit"]
    tray.shutdown()


def test_double_quit_is_idempotent(qapp, window):
    calls: list[str] = []
    tray = _tray(qapp, window, quit_hook=lambda: calls.append("quit"))
    tray.quit()
    tray.quit()
    assert calls == ["quit"]
    assert window.cleanup_calls == 1


def test_refresh_close_semantics_follows_config(qapp, window, monkeypatch):
    tray = _tray(qapp, window, close_to_tray=False)
    monkeypatch.setattr(
        "src.ui.window_tray.close_to_tray_preference", lambda: True
    )
    assert tray.refresh_close_semantics() is True

    monkeypatch.setattr(
        "src.ui.window_tray.close_to_tray_preference", lambda: False
    )
    assert tray.refresh_close_semantics() is False
    tray.shutdown()


# ═══════════════════════════════════════════════════════════════
# 任务状态（只读一行）
# ═══════════════════════════════════════════════════════════════

class StatusWindow:
    """状态推导用的极简窗口替身（不依赖 Qt 窗口生命周期）。"""


def test_status_idle_by_default():
    assert task_status_text(StatusWindow()) == IDLE_TEXT
    assert task_status_text(None) == IDLE_TEXT


def test_status_translating_percent():
    win = StatusWindow()
    win._translating_active = True
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setValue(62)
    win._progress = bar
    assert task_status_text(win) == "翻译中 62%"


def test_status_translating_without_progress_bar():
    win = StatusWindow()
    win._translating_active = True
    assert task_status_text(win) == "翻译中"


def test_status_batch_queue():
    win = StatusWindow()
    win._batch_active = True
    win._batch_total = 5
    win._batch_queue = [3, 4, 5]
    assert task_status_text(win) == "批量翻译 2/5"


def test_status_prefers_window_hook():
    """主窗口若提供 task_status_text()，托盘直接采用它的口径。"""
    class HookWindow:
        def task_status_text(self) -> str:
            return "翻译中 88%"

    assert task_status_text(HookWindow()) == "翻译中 88%"


def test_status_rough_progress():
    win = StatusWindow()

    class Viewer:
        @staticmethod
        def rough_is_running() -> bool:
            return True

        @staticmethod
        def rough_progress_counts():
            return (9, 12)

    win._viewer = Viewer()
    assert task_status_text(win) == "粗译 75%"


def test_menu_status_line_updates(qapp, window):
    tray = _tray(qapp, window)
    assert tray.status_action.text() == IDLE_TEXT

    window._translating_active = True
    bar = QProgressBar()
    bar.setRange(0, 100)
    bar.setValue(40)
    window._progress = bar
    tray.show_main()                     # 任何动作后刷新状态行
    assert tray.status_action.text() == "翻译中 40%"
    tray.shutdown()


# ═══════════════════════════════════════════════════════════════
# 窗口唤起
# ═══════════════════════════════════════════════════════════════

def test_activate_window_clears_minimized(qapp, window):
    window.show()
    window.setWindowState(Qt.WindowState.WindowMinimized)
    qapp.processEvents()

    activate_window(window)
    qapp.processEvents()

    assert window.isVisible() is True
    assert not (window.windowState() & Qt.WindowState.WindowMinimized)


def test_activate_window_handles_none():
    activate_window(None)   # 不应抛异常


def test_menu_actions_call_window_entries(qapp, window):
    calls: list[str] = []
    window._go_library = lambda: calls.append("library")
    window._open_settings_dialog = lambda: calls.append("settings")

    tray = _tray(qapp, window)
    tray._act_library.trigger()
    tray._act_settings.trigger()
    assert calls == ["library", "settings"]
    tray.shutdown()


# ═══════════════════════════════════════════════════════════════
# Explorer 重启恢复（TaskbarCreated 消息分发）
# ═══════════════════════════════════════════════════════════════

@pytest.mark.skipif(sys.platform != "win32", reason="TaskbarCreated 只在 Windows 存在")
def test_taskbar_created_message_triggers_restore(qapp, window):
    """收到任务栏创建消息才重建图标；其它原生消息不误触发。"""
    import ctypes
    from ctypes import wintypes

    from src.ui.window_tray import _TaskbarCreatedFilter

    hits: list[int] = []
    watcher = _TaskbarCreatedFilter(lambda: hits.append(1))
    assert watcher._message_id, "应注册到 TaskbarCreated 消息号"

    msg = wintypes.MSG()
    msg.message = watcher._message_id
    handled = watcher.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(msg))
    assert hits == [1]
    assert handled == (False, 0), "不得吞掉原生消息"

    other = wintypes.MSG()
    other.message = 0x0001
    watcher.nativeEventFilter(b"windows_generic_MSG", ctypes.addressof(other))
    assert hits == [1], "无关消息不应触发重建"

    watcher.nativeEventFilter(b"xcb_generic_event_t", ctypes.addressof(other))
    assert hits == [1], "非 Windows 事件类型应直接忽略"


def test_restore_tray_icon_scoped_to_platform(qapp, window, monkeypatch):
    """平台无托盘时不尝试重建（离屏环境下必须静默）。"""
    tray = _tray(qapp, window)
    monkeypatch.setattr(tray, "_platform_available", False)
    tray.restore_tray_icon()     # 不应抛异常、不应改状态
    assert tray.tray_icon is not None
    tray.shutdown()

# ═══════════════════════════════════════════════════════════════
# 单实例
# ═══════════════════════════════════════════════════════════════

def _wait_for(qapp, predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_single_instance_roundtrip(qapp):
    from src.main import SingleInstanceServer, notify_running_instance

    key = f"FormTransPDF-test-{uuid.uuid4().hex[:10]}"
    activated: list[int] = []
    server = SingleInstanceServer(key, lambda: activated.append(1))
    assert server.is_listening is True

    assert notify_running_instance(key) is True
    assert _wait_for(qapp, lambda: bool(activated)), "第二次启动应唤起已有窗口"

    assert notify_running_instance(key + "-absent") is False
    server.close()


def test_single_instance_key_is_user_scoped():
    from src.main import instance_key

    key = instance_key()
    assert key.startswith("FormTransPDF-")
    assert " " not in key


def test_single_instance_can_relisten_after_close(qapp):
    """崩溃/中断后残留的套接字不得让新进程永远 listen 失败。"""
    from src.main import SingleInstanceServer

    key = f"FormTransPDF-test-{uuid.uuid4().hex[:10]}"
    first = SingleInstanceServer(key, lambda: None)
    assert first.is_listening is True
    first.close()

    second = SingleInstanceServer(key, lambda: None)
    assert second.is_listening is True
    second.close()
