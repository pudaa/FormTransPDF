"""
Application 类 — QApplication + 主题管理 + 事件循环
"""

from __future__ import annotations

import sys
import asyncio
import logging
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QIcon, QPalette
from PySide6.QtWidgets import QApplication

import qasync

from src import __app_name__, __version__
from src.ui.base.theme import (
    ThemeManager,
    ThemeMode,
    _ColorsProxy,
    build_palette,
    build_stylesheet,
    create_body_font,
)

logger = logging.getLogger(__name__)


class FormTransPDFApp(QApplication):
    """FormTransPDF 应用实例"""

    def __init__(self, argv: list[str] | None = None) -> None:
        if argv is None:
            argv = sys.argv

        # ── Windows 任务栏图标：必须在 QApplication 创建之前设置 AppUserModelID ──
        if sys.platform == "win32":
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "FormTransPDF.FormTransPDF"
                )
            except Exception:
                pass

        super().__init__(argv)

        self.setApplicationName(__app_name__)
        self.setApplicationVersion(__version__)
        self.setOrganizationName("FormTransPDF")

        # ── 旧版数据迁移：%USERPROFILE%\FormTransPDF → %LOCALAPPDATA%\FormTransPDF ──
        # 必须在任何 output_dir()/models_dir() 调用之前执行，否则历史记录会是空的。
        try:
            from src.core.paths import migrate_legacy_data
            migrate_legacy_data()
        except Exception:  # noqa: BLE001 - 迁移失败不应阻止启动
            pass

        # 托盘与主窗口在 run() 里装配（MainWindow 构造较慢，放到启动画面之后）
        self._tray = None
        self._window = None

        # ── 应用图标 ──
        self._set_app_icon()

        self._theme_manager = ThemeManager()
        self._load_saved_theme()
        self._apply_theme()





    def _set_app_icon(self) -> None:
        """设置应用图标 — 必须在窗口创建之前调用，Windows 任务栏才生效"""
        from src.core.paths import resource_root

        icon_path = resource_root() / "resources" / "icons" / "app.ico"
        if icon_path.exists():
            self.setWindowIcon(QIcon(str(icon_path)))

    # ── 主题 ────────────────────────────────────────────────

    def _apply_theme(self) -> None:
        """应用当前主题"""
        tp = self._theme_manager.palette # 获取当前主题
        _ColorsProxy.set_palette(tp)  # ← 同步代理，确保 Colors.XXX 即时生效
        logger.info(f"Applying theme: {tp.name} ({tp.mode})")
        self.setPalette(build_palette(tp))
        self.setFont(create_body_font(11))
        self.setStyleSheet(build_stylesheet(tp))
        self._refresh_tray_theme()   # 托盘图标 / 菜单跟随主题重绘

    def _load_saved_theme(self) -> None:
        """按配置恢复上次的主题（配置读取失败就用默认亮色）。"""
        try:
            from src.ui.services.config_store import ConfigStore

            if ConfigStore().get_str("theme") == "dark":
                self._theme_manager.set_mode(ThemeMode.DARK)
        except Exception:  # noqa: BLE001 - 主题读取失败不应影响启动
            pass

    def _save_theme(self) -> None:
        try:
            from src.ui.services.config_store import ConfigStore

            ConfigStore().set("theme", "dark" if self._theme_manager.is_dark else "light")
        except Exception:  # noqa: BLE001 - 写配置失败不影响使用
            pass

    def set_theme(self, mode: str) -> None:
        """按名字设置主题（设置窗口用），并写回配置。"""
        self._theme_manager.set_mode(
            ThemeMode.DARK if str(mode).lower() == "dark" else ThemeMode.LIGHT
        )
        self._apply_theme()
        self._save_theme()

    def toggle_theme(self) -> None:
        """切换亮/暗主题并刷新 UI"""
        self._theme_manager.toggle()
        self._apply_theme()
        self._save_theme()

    @property
    def theme_manager(self) -> ThemeManager:
        return self._theme_manager

    # ── 系统托盘（Phase 2.5）────────────────────────────────

    def attach_tray(self, window):
        """挂上系统托盘；返回托盘控制器（不可用时 None）。

        关闭语义与「最后一个窗口关闭即退出」在这里一次改完 —— 两处必须成对，
        否则会出现「关窗后进程还在、托盘图标没了」。
        """
        from src.ui.window_tray import TrayController

        try:
            self._tray = TrayController(window, self)
        except Exception:  # noqa: BLE001 - 托盘失败不应阻止应用启动
            logger.exception("托盘初始化失败，降级为关闭即退出")
            self._tray = None
            self.setQuitOnLastWindowClosed(True)
            return None
        self.apply_tray_settings()
        return self._tray

    def apply_tray_settings(self) -> None:
        """按配置重新应用关窗语义（设置窗口改完开关后调用）。"""
        tray = getattr(self, "_tray", None)
        if tray is not None:
            tray.refresh_close_semantics()   # 设置窗口可能刚改过配置
        hide_on_close = bool(tray is not None and tray.hide_on_close)
        self.setQuitOnLastWindowClosed(not hide_on_close)
        logger.info("关窗语义：%s", "最小化到托盘" if hide_on_close else "退出应用")

    @property
    def tray(self):
        """当前托盘控制器（未启用时为 None）。"""
        return self._tray

    def _refresh_tray_theme(self) -> None:
        tray = getattr(self, "_tray", None)
        if tray is not None:
            tray.refresh_theme()

    def _detach_tray(self) -> None:
        """退出前收起托盘图标（否则任务栏留下幽灵图标）。"""
        tray = self._tray
        self._tray = None
        if tray is None:
            return
        try:
            tray.shutdown()
        except Exception:  # noqa: BLE001 - 退出路径上的清理失败不致命
            logger.debug("关闭托盘失败", exc_info=True)

    def show_main_window(self) -> None:
        """唤起主窗口（单实例消息与托盘菜单共用同一入口）。"""
        window = getattr(self, "_window", None)
        if window is None:
            return
        from src.ui.window_tray import activate_window

        activate_window(window)

    # ── 启动 ────────────────────────────────────────────────

    def run(self) -> int:
        # ── 启动画面（在慢速 babeldoc 导入前展示）──
        from src.ui.windows.splash import StartupSplash
        splash = StartupSplash()
        splash.show()
        self.processEvents()  # 强制绘制启动画面

        from src.ui.windows.main_window import MainWindow

        loop = qasync.QEventLoop(self)
        asyncio.set_event_loop(loop)

        window = MainWindow()
        self._window = window
        # 托盘必须在 show 之前挂上：关窗语义从第一帧就生效
        self.attach_tray(window)
        window.show()

        splash.finish(window)  # 关闭启动画面

        try:
            with loop:
                loop.run_forever()
        finally:
            self._detach_tray()   # 图标先隐藏再退出，避免任务栏残留

        return 0
