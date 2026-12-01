"""内置引擎启动器单测 — 不真启动 llama-server。"""

from __future__ import annotations

import subprocess

import pytest

from src.core import local_engine
from src.core.engine_lifecycle import EngineConfig, LifecycleError, ProcessHandle


def test_free_port_is_usable():
    port = local_engine._free_port()
    assert 1024 < port < 65536


def test_find_server_binary_env_override(tmp_path, monkeypatch):
    fake = tmp_path / "llama-server.exe"
    fake.write_bytes(b"fake")
    monkeypatch.setenv("FORMTRANS_LLAMA_SERVER", str(fake))
    assert local_engine.find_server_binary() == fake


def test_server_process_stop(tmp_path):
    """用真的 sleep 进程验证 stop() 能杀掉进程。"""
    proc = subprocess.Popen(
        ["cmd", "/c", "ping", "-n", "30", "127.0.0.1"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    handle = local_engine.ServerProcess(proc, 18080)
    assert handle.is_running()
    assert handle.base_url == "http://127.0.0.1:18080/v1"
    assert handle.stop(timeout=2)
    assert not handle.is_running()


def test_launcher_reports_missing_binary(monkeypatch):
    monkeypatch.setattr(local_engine, "find_server_binary", lambda: None)
    launch = local_engine.make_launcher()
    with pytest.raises(LifecycleError, match="找不到 llama-server"):
        launch(EngineConfig())
