#!/usr/bin/env python3
"""
FormTransPDF — PDF 论文翻译查看器

基于 pdf2zh-next（BabelDOC）和 PySide6 构建。
"Gilded Ink" 美学 — 左右分栏 + 金脊线设计。

usage:
    python -m src.main
    # 或
    python src/main.py
"""

from __future__ import annotations

import getpass
import logging
import multiprocessing
import re
import sys
from collections.abc import Callable
from pathlib import Path

# 确保项目根目录在 sys.path 中
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def setup_logging() -> None:
    """配置日志：开发=控制台；打包=控制台 + 日志文件（无控制台时仍可诊断）。"""
    from src.core.paths import is_frozen, logs_dir

    handlers: list = [logging.StreamHandler()]
    if is_frozen():
        try:
            handlers.append(
                logging.FileHandler(
                    logs_dir() / "FormTransPDF.log", encoding="utf-8"
                )
            )
        except OSError:
            pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )


def install_excepthook() -> None:
    """未捕获异常：记录日志；打包窗口程序（无控制台）时弹窗提示，避免静默崩溃。"""

    def _hook(exc_type, exc_value, exc_tb) -> None:
        logging.critical(
            "Uncaught exception", exc_info=(exc_type, exc_value, exc_tb)
        )
        if exc_type is not KeyboardInterrupt:
            try:
                from PySide6.QtWidgets import QApplication, QMessageBox
                if QApplication.instance() is not None:
                    QMessageBox.critical(
                        None,
                        "程序错误",
                        f"发生未预期的错误：\n\n{exc_value}\n\n详情已写入日志文件。",
                    )
            except Exception:
                pass
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    sys.excepthook = _hook


# ═══════════════════════════════════════════════════════════════
# 单实例（QLocalServer / QLocalSocket）
# ═══════════════════════════════════════════════════════════════
#
# 没有单实例时，加了托盘的直接后果是：用户再点一次 exe 就起第二份进程，
# 两个托盘图标、两个翻译引擎。做法（与鲸坞一致）：
#   启动 → connectToServer(id)
#     连上 → 发 "show" 让已有实例唤起主窗口，本进程退出
#     连不上 → removeServer(id) → listen(id) → newConnection 时唤起窗口

_INSTANCE_NAME = "FormTransPDF"
_INSTANCE_PAYLOAD = b"show"


def instance_key() -> str:
    """单实例套接字名。

    按用户隔离：Windows 的命名管道是机器全局的，不加用户名会让同一台机器上
    两个用户的会话互相抢占。
    """
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001 - 取不到用户名时退回公共名字
        user = "default"
    safe = re.sub(r"[^0-9A-Za-z_.-]", "_", str(user or "")) or "default"
    return f"{_INSTANCE_NAME}-{safe}"


def notify_running_instance(key: str | None = None, timeout_ms: int = 500) -> bool:
    """告诉已有实例「请唤起主窗口」；返回 True 表示确实有实例在跑。"""
    from PySide6.QtNetwork import QLocalSocket

    socket = QLocalSocket()
    socket.connectToServer(key or instance_key())
    if not socket.waitForConnected(timeout_ms):
        return False
    try:
        socket.write(_INSTANCE_PAYLOAD)
        socket.flush()
        # 服务端收到连接即唤起并主动断开：等它断开，确认消息确实送达
        # （管道写入不保证落盘，连接本身才是可靠的重信号）
        socket.waitForDisconnected(max(120, timeout_ms))
    finally:
        socket.disconnectFromServer()
    return True


class SingleInstanceServer:
    """第二个实例的唯一职责：把「唤起窗口」的消息转给第一个实例。"""

    def __init__(
        self,
        key: str | None = None,
        on_activate: Callable[[], None] | None = None,
    ) -> None:
        from PySide6.QtNetwork import QLocalServer

        self.key = key or instance_key()
        self._on_activate = on_activate
        self._server = QLocalServer()
        # removeServer 必须在 listen 之前：上次崩溃/中断残留的套接字会让
        # 新进程永远 listen 失败（鲸坞踩过的坑 #8）
        self._server.removeServer(self.key)
        self._server.newConnection.connect(self._accept)
        self.is_listening = bool(self._server.listen(self.key))

    def _accept(self) -> None:
        connection = self._server.nextPendingConnection()
        if connection is None:
            return
        # 连接本身就是「请唤起已有窗口」的信号：管道数据可能来不及落盘，
        # 因此不依赖 payload 判定，收到连接即唤起。
        connection.readyRead.connect(lambda c=connection: self._drain(c))
        connection.disconnected.connect(connection.deleteLater)
        logging.getLogger(__name__).info("收到第二实例的唤起请求")
        if self._on_activate is not None:
            self._on_activate()
        try:
            connection.disconnectFromServer()   # 主动断开，让第二实例尽快退出
        except RuntimeError:                    # 连接已销毁
            pass

    @staticmethod
    def _drain(connection) -> None:
        """排空客户端数据（内容不参与判定，只为让写操作正常结束）。"""
        try:
            connection.readAll()
        except RuntimeError:   # 连接已销毁
            pass

    def close(self) -> None:
        try:
            self._server.close()
            self._server.removeServer(self.key)
        except Exception:  # noqa: BLE001 - 关闭失败不影响进程退出
            logging.getLogger(__name__).debug("关闭单实例服务失败", exc_info=True)


def main() -> int:
    """应用入口"""
    setup_logging()
    install_excepthook()
    logger = logging.getLogger(__name__)
    logger.info("FormTransPDF starting …")

    from src.app import FormTransPDFApp

    app = FormTransPDFApp(sys.argv)

    # ── 单实例：已有实例就唤起它，本进程立即退出（共享同一份托盘/引擎）──
    key = instance_key()
    if notify_running_instance(key):
        logger.info("已有实例在运行，已唤起其主窗口，本进程退出")
        return 0

    server = SingleInstanceServer(key, app.show_main_window)
    if not server.is_listening:
        logger.warning(
            "单实例服务未能监听（%s）；本次仍可运行，但可能出现多个实例", key
        )

    try:
        return app.run()
    finally:
        server.close()


if __name__ == "__main__":
    # Windows + PyInstaller 下 multiprocessing 用 spawn 模式，
    # 子进程会 re-launch EXE 并传入 --multiprocessing-fork。
    # freeze_support() 必须在任何其他代码之前调用，确保子进程正确初始化。
    multiprocessing.freeze_support()
    sys.exit(main())
