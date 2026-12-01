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

        # ── 应用图标 ──
        self._set_app_icon()

        self._theme_manager = ThemeManager()
        self._apply_theme()



    @staticmethod
    def _is_frozen() -> bool:
        """检测当前是否为打包（冻结）模式。"""
        if getattr(sys, "frozen", False):
            return True
        if hasattr(sys, "__compiled__"):
            return True
        try:
            exe_dir = Path(sys.executable).parent
            if (exe_dir / "src").is_dir():
                return True
            if "build-nuitka" in exe_dir.parts or "main.dist" in exe_dir.parts:
                return True
        except Exception:
            pass
        return False

    def _get_data_path(self) -> Path:
        """获取打包后的数据文件根目录。

        兼容 PyInstaller (sys._MEIPASS)、Nuitka standalone (exe 同级)
        与 Nuitka onefile (引导程序解压出的临时目录)。
        """
        if getattr(sys, "frozen", False):
            # PyInstaller
            return Path(sys._MEIPASS)
        if self._is_frozen():
            # Nuitka standalone：资源与 exe 同级
            exe_dir = Path(sys.executable).parent
            if (exe_dir / "resources").is_dir():
                return exe_dir
            # Nuitka onefile：数据文件在解压临时目录（官方文档 "Onefile: Finding files"），
            # 编译模块的 __file__ 是该目录下的虚拟路径，向上探测 resources/
            probe = Path(__file__).resolve().parent
            for _ in range(3):
                if (probe / "resources").is_dir():
                    return probe
                if probe.parent == probe:
                    break
                probe = probe.parent
            return exe_dir
        return Path(__file__).resolve().parent

    def _set_app_icon(self) -> None:
        """设置应用图标 — 必须在窗口创建之前调用，Windows 任务栏才生效"""
        icon_path = self._get_data_path() / "resources" / "icons" / "app.ico"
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

    def toggle_theme(self) -> None:
        """切换亮/暗主题并刷新 UI"""
        self._theme_manager.toggle()
        self._apply_theme()

    @property
    def theme_manager(self) -> ThemeManager:
        return self._theme_manager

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
        window.show()

        splash.finish(window)  # 关闭启动画面

        with loop:
            loop.run_forever()

        return 0
