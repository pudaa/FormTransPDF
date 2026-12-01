"""分段并行下载器单测 — 用本地 HTTP 服务器，不起外网请求。"""

from __future__ import annotations

import hashlib
import http.server
import threading

import pytest

from src.core import downloader


class _RangeHandler(http.server.BaseHTTPRequestHandler):
    """支持/不支持 Range 两种模式，可注入断流。"""

    payload = b""
    support_range = True
    cut_once = False
    _cut_done = False
    _lock = threading.Lock()

    def log_message(self, *args):
        pass

    def do_GET(self):
        data = self.payload
        if self.support_range:
            rng = self.headers.get("Range")
            if rng and rng.startswith("bytes="):
                spec = rng.split("=", 1)[1]
                a, _, b = spec.partition("-")
                start = int(a or 0)
                end = int(b) if b else len(data) - 1
                end = min(end, len(data) - 1)
                if start > end:
                    self.send_response(416)
                    self.end_headers()
                    return
                chunk = data[start:end + 1]
                # 模拟一次断流：只发一半就关连接（带 Range 续传应能补上）
                with self._lock:
                    cut = self.cut_once and not self._cut_done
                    if cut:
                        self._cut_done = True
                if cut and len(chunk) > 100:
                    chunk = chunk[:len(chunk) // 2]
                self.send_response(206)
                self.send_header("Content-Length", str(len(chunk)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                self.wfile.write(chunk)
                return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def http_server():
    handler = type("_BoundHandler", (_RangeHandler,), {
        "payload": bytes(range(256)) * 400,   # 102400 bytes, ~100 KB
    })
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield srv, handler
    srv.shutdown()
    srv.server_close()
    t.join(timeout=3)


def _url(srv, path="/model.gguf"):
    return f"http://127.0.0.1:{srv.server_port}{path}"


def test_split_ranges_exact():
    spans = downloader.split_ranges(100, 4)
    assert spans == [(0, 24), (25, 49), (50, 74), (75, 99)]
    assert sum(e - s + 1 for s, e in spans) == 100


def test_split_ranges_uneven():
    spans = downloader.split_ranges(10, 3)
    assert sum(e - s + 1 for s, e in spans) == 10
    assert spans[0][0] == 0 and spans[-1][1] == 9


def test_worker_count_respects_env(monkeypatch, tmp_path):
    monkeypatch.setenv(downloader.WORKERS_ENV, "3")
    assert downloader.worker_count(1) == 3
    monkeypatch.setenv(downloader.WORKERS_ENV, "1")
    assert downloader.worker_count(10 * 1024 * 1024) == 1
    monkeypatch.delenv(downloader.WORKERS_ENV)
    assert downloader.worker_count(1024) == 1   # 小文件不必并行


def test_unknown_size_forces_single_even_with_env(monkeypatch):
    """回归：total=0 时并行会 truncate 成空文件，环境变量不能覆盖这条。"""
    monkeypatch.setenv(downloader.WORKERS_ENV, "4")
    assert downloader.worker_count(0) == 1
    assert downloader.worker_count(-1) == 1


def test_download_single_and_digest(http_server, tmp_path):
    srv, handler = http_server
    dest = str(tmp_path / "single.bin")
    ret = downloader.download_file(
        _url(srv), dest, total=0, min_bytes=1000,
    )
    assert ret == dest
    assert len(handler.payload) >= 1000
    with open(dest, "rb") as f:
        assert f.read() == handler.payload

    digest = "sha256:" + hashlib.sha256(handler.payload).hexdigest()
    downloader.verify_digest(dest, digest)   # 不抛 = 通过
    with pytest.raises(downloader.DownloadError):
        downloader.verify_digest(dest, "sha256:" + "0" * 64)


def test_download_parallel(http_server, tmp_path, monkeypatch):
    srv, handler = http_server
    monkeypatch.setenv(downloader.WORKERS_ENV, "4")
    dest = str(tmp_path / "parallel.bin")
    downloader.download_file(_url(srv), dest, total=len(handler.payload))
    with open(dest, "rb") as f:
        assert f.read() == handler.payload


def test_fallback_when_no_range(http_server, tmp_path, monkeypatch):
    srv, handler = http_server
    handler.support_range = False
    monkeypatch.setenv(downloader.WORKERS_ENV, "4")
    dest = str(tmp_path / "norange.bin")
    # 服务端忽略 Range → 应安静退回单连接，内容仍完整
    downloader.download_file(_url(srv), dest, total=0)
    with open(dest, "rb") as f:
        assert f.read() == handler.payload


def test_progress_throttling(http_server, tmp_path, monkeypatch):
    srv, handler = http_server
    monkeypatch.setenv(downloader.WORKERS_ENV, "2")
    calls = []
    dest = str(tmp_path / "progress.bin")
    downloader.download_file(
        _url(srv), dest, total=len(handler.payload),
        on_progress=lambda got, total: calls.append((got, total)),
    )
    assert calls
    assert calls[-1][0] == len(handler.payload)
    assert calls[-1][1] == len(handler.payload)
    # 节流后回调次数应远少于按 64KB 一块回调的次数
    assert len(calls) <= 4


def test_size_mismatch_rejected(http_server, tmp_path):
    srv, handler = http_server
    dest = str(tmp_path / "bad.bin")
    with pytest.raises(downloader.DownloadError):
        downloader.download_file(_url(srv), dest, total=len(handler.payload) + 1)


def test_prefix_check_rejected(http_server, tmp_path):
    srv, handler = http_server
    dest = str(tmp_path / "bad.exe")
    with pytest.raises(downloader.DownloadError):
        downloader.download_file(_url(srv), dest, expect_prefix=b"MZ")
