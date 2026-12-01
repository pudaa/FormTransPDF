"""
内置翻译引擎（单例）— 把 llama-server 进程 + 生命周期 + 模型管理串起来。

使用方式（两条翻译链路共用）::

    from src.core.local_engine import get_local_engine
    mgr = get_local_engine()
    url = mgr.acquire()          # 翻译前：按需启动，返回 base_url
    try:
        ...                      # 请求 OpenAI 兼容接口
    finally:
        mgr.release()            # 翻译后：开始空闲计时，超时杀进程释放显存

应用退出时调 ``get_local_engine().shutdown()``，确保不留孤儿进程占显存。

本模块不依赖 Qt（用 subprocess.Popen），可在无显示环境直接 pytest。
"""

from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
from pathlib import Path

from .engine_lifecycle import EngineConfig, EngineLifecycle, LifecycleError, ProcessHandle
from .model_manager import ModelSpec, ensure_model

logger = logging.getLogger(__name__)


def find_server_binary() -> Path | None:
    """定位随包携带的 llama-server 二进制。

    查找顺序：
    1. 环境变量 FORMTRANS_LLAMA_SERVER（测试/自定义）
    2. 打包后的 `_internal/llama-bin/` 或应用目录下的 `llama-bin/`
    3. 开发态项目根目录的 `_probe/llama-bin/`
    """
    candidates = []

    custom = (os.environ.get("FORMTRANS_LLAMA_SERVER") or "").strip()
    if custom:
        candidates.append(Path(custom))

    name = "llama-server.exe" if sys.platform == "win32" else "llama-server"
    # PyInstaller/Nuitka onefile: exe 同目录；standalone: _internal 子目录
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).parent
        candidates += [base / "llama-bin" / name, base / "_internal" / "llama-bin" / name]
    # 开发态：项目根
    candidates.append(Path(__file__).resolve().parents[2] / "_probe" / "llama-bin" / name)

    for p in candidates:
        if p.exists():
            return p
    return None


class ServerProcess(ProcessHandle):
    """真实 llama-server 子进程句柄。"""

    def __init__(self, proc: subprocess.Popen, port: int) -> None:
        super().__init__(pid=proc.pid, port=port, base_url=f"http://127.0.0.1:{port}/v1")
        self._proc = proc

    def is_running(self) -> bool:
        return self._proc.poll() is None

    def stop(self, timeout: float = 5.0) -> bool:
        if self._proc.poll() is not None:
            return True
        self._proc.terminate()
        try:
            self._proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._proc.kill()
            self._proc.wait(timeout=timeout)
        return True


def _free_port() -> int:
    """让系统分配一个空闲端口（动态端口，避免固定端口冲突）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_launcher(server: Path | None = None, spec: ModelSpec | None = None):
    """构造启动器函数（注入到 EngineLifecycle）。

    返回的 launcher 接受 EngineConfig，返回 ServerProcess。
    """

    def launch(cfg: EngineConfig) -> ProcessHandle:
        exe = server or find_server_binary()
        if exe is None:
            raise LifecycleError(
                "找不到 llama-server 二进制。请确认安装包完整，"
                "或设置 FORMTRANS_LLAMA_SERVER 环境变量。"
            )
        model = ensure_model(spec)
        # 把模型路径写进 cfg —— server_args() 用的是 cfg.model_path
        cfg.model_path = str(model)
        # 每次启动动态分配端口，避免多点同时运行冲突
        cfg.port = _free_port()
        args = cfg.server_args(str(exe))
        logger.info("启动内置翻译引擎：%s", " ".join(args[:6]) + " ...")
        # Windows 下 CREATE_NO_WINDOW 避免弹出黑色控制台窗口
        creationflags = 0
        if sys.platform == "win32":
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.Popen(
            args,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
        handle = ServerProcess(proc, cfg.port)
        # 等端口就绪（最多 30 秒，模型 1.35GB 加载需要几秒）
        _wait_ready(handle, timeout=30)
        return handle

    return launch


def _wait_ready(handle: ServerProcess, timeout: float = 60.0) -> None:
    """轮询直到模型真正加载完成。

    不能只看 /health：llama-server 在模型还在加载时就返回 ok，此时
    /v1/models 还是空的，发翻译请求会 400 "model not found"。
    必须等 /v1/models 列出模型才算就绪。
    """
    import time
    import urllib.request

    deadline = time.monotonic() + timeout
    models_url = f"http://127.0.0.1:{handle.port}/v1/models"
    while time.monotonic() < deadline:
        if not handle.is_running():
            raise LifecycleError("llama-server 启动后立即退出，请查看日志")
        try:
            with urllib.request.urlopen(models_url, timeout=1) as r:
                data = json.loads(r.read().decode("utf-8"))
                if data.get("data"):   # 模型已注册，可以接受推理请求
                    return
        except Exception:  # noqa: BLE001 - 端口未就绪时连接失败是正常现象
            pass
        time.sleep(0.1)
    raise LifecycleError("等待 llama-server 加载模型超时（/v1/models 仍为空）")


# ── 单例 ──────────────────────────────────────────────────

_instance: EngineLifecycle | None = None


def get_local_engine() -> EngineLifecycle:
    """获取全局引擎单例（首次调用时构造，不启动进程）。"""
    global _instance
    if _instance is None:
        cfg = EngineConfig()
        _instance = EngineLifecycle(cfg, launcher=make_launcher())
    return _instance


def reset_local_engine() -> None:
    """重置单例（测试用；生产不要调用）。"""
    global _instance
    if _instance is not None:
        _instance.shutdown()
    _instance = None


def _atexit_shutdown() -> None:
    """进程退出兜底：确保 llama-server 子进程被回收，不留孤儿占显存。"""
    global _instance
    if _instance is not None and _instance.is_loaded:
        try:
            _instance.shutdown(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass


import atexit as _atexit
_atexit.register(_atexit_shutdown)
