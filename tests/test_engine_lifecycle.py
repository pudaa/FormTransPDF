"""引擎生命周期单测 — 假进程验证状态机，不需要真 llama-server。"""

from __future__ import annotations

import threading
import time

import pytest

from src.core.engine_lifecycle import (
    EngineConfig,
    EngineLifecycle,
    EngineState,
    LifecycleError,
    ProcessHandle,
)


class FakeProcess(ProcessHandle):
    def __init__(self, cfg):
        super().__init__(pid=1234, port=18080, base_url="http://127.0.0.1:18080/v1")
        self.stopped = False
        self.stop_lock = threading.Lock()

    def is_running(self):
        return not self.stopped

    def stop(self, timeout=5.0):
        with self.stop_lock:
            self.stopped = True
        return True


@pytest.fixture
def cfg():
    return EngineConfig(model_path="fake.gguf", idle_timeout=0.3)


def test_server_args_contains_critical_flags(cfg):
    """锁定实测得出的关键启动参数：jinja 模板 + 单槽位（省显存）。"""
    cfg.port = 18080
    args = cfg.server_args("llama-server.exe")
    assert args[0] == "llama-server.exe"
    assert "--jinja" in args
    assert args[args.index("--parallel") + 1] == "1"
    assert args[args.index("--port") + 1] == "18080"
    assert args[args.index("-ngl") + 1] == "-1"
    assert args[args.index("-c") + 1] == "8192"


def test_server_args_parallel_never_below_one(cfg):
    cfg.parallel = 0
    args = cfg.server_args("llama-server.exe")
    assert args[args.index("--parallel") + 1] == "1"


def test_starts_lazily(cfg):
    launched = []

    def launcher(c):
        launched.append(c)
        return FakeProcess(c)

    mgr = EngineLifecycle(cfg, launcher)
    assert mgr.state == EngineState.STOPPED
    assert not launched
    assert not mgr.is_loaded

    url = mgr.acquire()
    assert url == "http://127.0.0.1:18080/v1"
    assert len(launched) == 1
    assert mgr.state == EngineState.BUSY
    assert mgr.is_loaded

    mgr.release()
    mgr.shutdown()


def test_acquire_reentrant_no_relaunch(cfg):
    launched = []

    def launcher(c):
        launched.append(c)
        return FakeProcess(c)

    mgr = EngineLifecycle(cfg, launcher)
    mgr.acquire()
    mgr.acquire()
    assert len(launched) == 1
    mgr.release()
    mgr.release()
    assert mgr.active_requests == 0
    mgr.shutdown()


def test_idle_release_frees_process(cfg):
    procs = []

    def launcher(c):
        p = FakeProcess(c)
        procs.append(p)
        return p

    mgr = EngineLifecycle(cfg, launcher)
    mgr.acquire()
    mgr.release()
    assert mgr.state == EngineState.IDLE
    assert not procs[0].stopped

    # 等空闲超时（0.3s）后进程应被杀掉、显存释放
    deadline = time.monotonic() + 2.0
    while mgr.state != EngineState.STOPPED and time.monotonic() < deadline:
        time.sleep(0.02)
    assert mgr.state == EngineState.STOPPED
    assert procs[0].stopped
    assert not mgr.is_loaded
    mgr.shutdown()


def test_new_request_cancels_idle(cfg):
    procs = []

    def launcher(c):
        p = FakeProcess(c)
        procs.append(p)
        return p

    mgr = EngineLifecycle(cfg, launcher)
    mgr.acquire()
    mgr.release()
    assert mgr.state == EngineState.IDLE

    # 在超时前再来一个请求，应打断计时、不杀进程，也不重启
    time.sleep(0.05)
    mgr.acquire()
    assert mgr.state == EngineState.BUSY
    assert not procs[0].stopped
    assert len(procs) == 1
    mgr.release()

    deadline = time.monotonic() + 2.0
    while mgr.state != EngineState.STOPPED and time.monotonic() < deadline:
        time.sleep(0.02)
    assert procs[0].stopped
    mgr.shutdown()


def test_busy_never_idle(cfg):
    """活跃请求未归零时，不能进 IDLE，更不能杀进程。"""
    procs = []

    def launcher(c):
        p = FakeProcess(c)
        procs.append(p)
        return p

    mgr = EngineLifecycle(cfg, launcher)
    mgr.acquire()
    mgr.acquire()
    mgr.release()
    assert mgr.state == EngineState.BUSY
    time.sleep(0.5)          # 远超 idle_timeout
    assert mgr.state == EngineState.BUSY
    assert not procs[0].stopped
    mgr.release()
    mgr.shutdown()


def test_shutdown_kills_process(cfg):
    procs = []

    def launcher(c):
        p = FakeProcess(c)
        procs.append(p)
        return p

    mgr = EngineLifecycle(cfg, launcher)
    mgr.acquire()
    mgr.release()
    mgr.shutdown()
    assert mgr.state == EngineState.STOPPED
    assert procs[0].stopped
    assert not mgr.is_loaded


def test_launch_failure_exposed(cfg):
    def bad_launcher(c):
        raise OSError("llama-server.exe 不存在")

    mgr = EngineLifecycle(cfg, bad_launcher)
    with pytest.raises(LifecycleError, match="llama-server.exe 不存在"):
        mgr.acquire()
    assert mgr.state == EngineState.STOPPED
    assert "llama-server.exe" in mgr.last_error
    assert mgr.active_requests == 0
    mgr.shutdown()


def test_force_stop(cfg):
    procs = []

    def launcher(c):
        p = FakeProcess(c)
        procs.append(p)
        return p

    mgr = EngineLifecycle(cfg, launcher)
    mgr.acquire()
    mgr.force_stop()
    assert mgr.state == EngineState.STOPPED
    assert procs[0].stopped
    mgr.shutdown()
