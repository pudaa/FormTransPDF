"""
内置翻译引擎生命周期 — 按需启动、空闲释放、崩溃重启。

设计动机（老大 2026-11-30 需求 2）
----------------------------------
阅读论文时不能让 llama-server 常驻：哪怕空闲，模型权重也会占着
1–5 GB 显存/内存，用户体验很差。所以引擎默认 STOPPED，只在真正
发起翻译时启动；一批翻译结束后进入空闲计时，超时就杀进程、彻底
释放显存。

状态机：
    STOPPED → STARTING → READY ⇄ BUSY
       ↑                         │
       └──── STOPPING ←──── IDLE ┘

- BUSY：活跃请求计数 > 0，此状态下禁止判定为空闲（否则会边翻译边杀进程）。
- IDLE：活跃请求归零后开始计时；期间来了新请求就回到 BUSY 并重置计时。
- 空闲计时用 threading.Event.wait(timeout)，不用 time.sleep——退出时能立刻醒，
  避免"线程晚退导致 Qt abort"（dsh-launcher 有同类教训）。

本模块不依赖 Qt / 不 import PySide6，可在无显示环境直接 pytest。
进程启动器通过构造器注入，测试用假进程验证状态机，不需要真的 llama-server。
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

logger = logging.getLogger(__name__)


class EngineState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    BUSY = "busy"
    IDLE = "idle"
    STOPPING = "stopping"


class LifecycleError(RuntimeError):
    """引擎生命周期操作失败。"""


# ── 可注入的进程句柄协议 ──────────────────────────────────

@dataclass
class ProcessHandle:
    """被管理的引擎进程。生产由 QProcess/子进程模块适配，测试用假体。"""

    pid: int = 0
    port: int = 0
    base_url: str = ""

    def is_running(self) -> bool:
        """进程是否还活着。"""
        return True

    def stop(self, timeout: float = 5.0) -> bool:
        """停止进程，返回是否已停止。"""
        return True


@dataclass
class EngineConfig:
    """引擎启动配置。"""

    model_path: str = ""
    host: str = "127.0.0.1"
    port: int = 0                 # 0 = 由启动器动态分配
    idle_timeout: float = 240.0   # 空闲多少秒后释放（默认 4 分钟）
    n_gpu_layers: int = -1        # -1 = 全部卸载到 GPU
    context: int = 8192           # Hy-MT3 官方 max_context
    batch: int = 512
    parallel: int = 1             # 并发槽位；论文翻译不需要多路，省显存
    extra_args: tuple[str, ...] = field(default_factory=tuple)

    @property
    def poll_interval(self) -> float:
        """空闲计时器的唤醒间隔；取超时值的 1/10，但不超过 1 秒。"""
        return max(0.05, min(1.0, self.idle_timeout / 10.0))

    def server_args(self, server_path: str) -> list[str]:
        """生成 llama-server 命令行参数（纯逻辑，可单测）。

        关键参数均为实测结论（2026-11-30）：
        - ``--jinja``：Hy-MT3 的 GGUF 内置 Jinja 模板必须启用，否则模板变量
          不渲染（Ollama 就是栽在这里）。
        - ``--parallel 1``：不显式指定时 llama-server 默认开 4 个槽位，
          每槽 8192 上下文，显存占用翻几倍。论文翻译是串行请求，1 槽足够。
        """
        args = [
            server_path,
            "-m", self.model_path,
            "--host", self.host,
            "--port", str(self.port),
            "--jinja",
            "-ngl", str(self.n_gpu_layers),
            "-c", str(self.context),
            "-b", str(self.batch),
            "--parallel", str(max(1, self.parallel)),
            # OpenAI 兼容接口要求请求里的 model 字段能匹配到已加载模型；
            # 给一个固定别名，client 统一填 "local-model" 即可。
            "--alias", "local-model",
        ]
        args.extend(self.extra_args)
        return args


# 启动器签名：(config) -> ProcessHandle；抛异常视为启动失败
LauncherFn = Callable[[EngineConfig], ProcessHandle]


class EngineLifecycle:
    """按需启动 / 空闲释放的引擎管理器（纯逻辑，无 Qt 依赖）。

    usage::

        mgr = EngineLifecycle(cfg, launcher=my_launcher)
        url = mgr.acquire()        # 翻译前调用：必要时启动引擎
        try:
            translate_via(url)
        finally:
            mgr.release()          # 翻译后调用：活跃计数归零，开始空闲计时
        mgr.shutdown()             # 应用退出时：停计时器 + 杀进程
    """

    def __init__(self, config: EngineConfig, launcher: LauncherFn) -> None:
        self._cfg = config
        self._launcher = launcher
        self._state = EngineState.STOPPED
        self._handle: ProcessHandle | None = None
        self._active = 0                       # 活跃请求数
        self._active_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._wake = threading.Event()         # 唤醒空闲计时器
        self._shutdown_flag = threading.Event()  # 应用退出 / 手动卸载：计时器必须退出
        self._idle_thread: threading.Thread | None = None
        self._last_error = ""

    # ── 状态查询 ──────────────────────────────────────────

    @property
    def state(self) -> EngineState:
        with self._state_lock:
            return self._state

    @property
    def base_url(self) -> str:
        with self._state_lock:
            return self._handle.base_url if self._handle else ""

    @property
    def active_requests(self) -> int:
        with self._active_lock:
            return self._active

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def is_loaded(self) -> bool:
        """模型是否已加载（占着显存）。"""
        return self.state in (
            EngineState.READY, EngineState.BUSY, EngineState.IDLE
        )

    # ── 核心 API ──────────────────────────────────────────

    def acquire(self) -> str:
        """取得引擎的 base_url；必要时启动引擎并等待就绪。

        可重入：同一个翻译任务里多次 acquire 不会重复启动进程。
        返回 base_url 供翻译链路设置。
        """
        with self._active_lock:
            self._active += 1
        try:
            with self._state_lock:
                state = self._state
            if state in (EngineState.READY, EngineState.BUSY, EngineState.IDLE):
                self._set_state(EngineState.BUSY)
                self._wake.set()          # 打断正在跑的空闲计时
                return self._require_url()

            if state == EngineState.STARTING:
                # 另一个线程正在启动：等它完成（最长 60 秒）
                return self._wait_ready()

            self._start_locked()
            return self._require_url()
        except Exception:
            with self._active_lock:
                self._active -= 1
            raise

    def release(self) -> None:
        """归还一次请求；活跃计数归零时进入空闲计时。"""
        with self._active_lock:
            self._active = max(0, self._active - 1)
            if self._active > 0:
                return
        if self.state in (EngineState.BUSY, EngineState.READY):
            self._set_state(EngineState.IDLE)
            self._ensure_idle_thread()

    def shutdown(self, timeout: float = 5.0) -> None:
        """应用退出：停计时器并杀进程，确保不留孤儿占显存。"""
        self._shutdown_flag.set()
        self._wake.set()
        thread = self._idle_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._stop_engine(timeout=timeout)
        self._shutdown_flag.clear()

    def force_stop(self) -> None:
        """立即释放引擎（设置里手动"卸载模型"用）。"""
        self._shutdown_flag.set()
        self._wake.set()
        self._stop_engine()
        self._shutdown_flag.clear()

    def __del__(self) -> None:
        """兜底：对象被回收时也要杀掉进程，避免孤儿占显存。"""
        try:
            if self._handle is not None:
                self._stop_engine(timeout=1.0)
        except Exception:  # noqa: BLE001 - 析构里绝不能抛异常
            pass

    # ── 内部：启动 / 停止 ─────────────────────────────────

    def _start_locked(self) -> None:
        self._set_state(EngineState.STARTING)
        self._last_error = ""
        try:
            handle = self._launcher(self._cfg)
            if handle is None:
                raise LifecycleError("启动器没有返回进程句柄")
            with self._state_lock:
                self._handle = handle
            self._set_state(EngineState.BUSY)
            logger.info("内置翻译引擎已启动：%s", handle.base_url)
        except Exception as exc:  # noqa: BLE001
            self._last_error = f"{type(exc).__name__}: {exc}"
            self._set_state(EngineState.STOPPED)
            raise LifecycleError(f"内置翻译引擎启动失败：{exc}") from exc

    def _wait_ready(self, timeout: float = 60.0) -> str:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = self.state
            if state in (EngineState.READY, EngineState.BUSY, EngineState.IDLE):
                return self._require_url()
            if state == EngineState.STOPPED:
                raise LifecycleError(self._last_error or "内置翻译引擎启动失败")
            time.sleep(0.05)
        raise LifecycleError("等待内置翻译引擎就绪超时")

    def _require_url(self) -> str:
        with self._state_lock:
            url = self._handle.base_url if self._handle else ""
        if not url:
            raise LifecycleError("内置翻译引擎没有提供 base_url")
        return url

    def _stop_engine(self, timeout: float = 5.0) -> None:
        # 注意：不能在这里调 _set_state()——它会再拿 _state_lock，
        # 而本方法已持有同一把非重入锁，会死锁。直接赋值。
        with self._state_lock:
            self._state = EngineState.STOPPING
            handle = self._handle
            self._handle = None
        if handle is not None:
            try:
                handle.stop(timeout=timeout)
                logger.info("内置翻译引擎已释放，显存/内存已回收")
            except Exception as exc:  # noqa: BLE001
                logger.warning("停止内置翻译引擎失败：%s", exc)
        self._set_state(EngineState.STOPPED)
        self._wake.clear()

    def _set_state(self, state: EngineState) -> None:
        with self._state_lock:
            self._state = state
        logger.debug("引擎状态：%s", state.value)

    # ── 空闲计时 ──────────────────────────────────────────

    def _ensure_idle_thread(self) -> None:
        if self._shutdown_flag.is_set():
            return
        thread = self._idle_thread
        if thread is not None and thread.is_alive():
            return
        self._wake.clear()
        thread = threading.Thread(
            target=self._idle_loop, name="ft-engine-idle", daemon=True
        )
        self._idle_thread = thread
        thread.start()

    def _idle_loop(self) -> None:
        """空闲计时器：分段 wait，每次醒来检查是否该释放。"""
        deadline = time.monotonic() + self._cfg.idle_timeout
        while not self._shutdown_flag.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                # 到点了再看一眼活跃计数，防止竞态
                if self.active_requests == 0 and self.state == EngineState.IDLE:
                    self._stop_engine()
                return
            if self._wake.wait(timeout=min(remaining, self._cfg.poll_interval)):
                if self._shutdown_flag.is_set():
                    return
                # 被 acquire() 唤醒：说明来了新请求，本轮计时作废。
                # acquire 已把状态置为 BUSY，这边直接退出，让 release 再起新计时。
                if self.state != EngineState.IDLE:
                    return
                self._wake.clear()
                deadline = time.monotonic() + self._cfg.idle_timeout
