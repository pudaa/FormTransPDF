"""
分段并行下载器 — 从 dsh-launcher 的 dsh_host/selfupdate.py 移植。

用途：GGUF 模型下载、安装包更新下载。设计目标是把"单连接 40 KB/s"
的链路用连接数换带宽，并让断流只补失败的那一段。

核心策略（均为实测调优值，见 dsh-launcher 2026-10-20 记录）：
- 小于 4 MB 不值得开线程（建连含 302 + TLS 握手有成本）；
- 12 MB/段，最多 8 条连接（GitHub 资产域名上 8 条约 0.42 MB/s，
  单条约 0.04 MB/s）；
- 服务端不支持 Range（非 206）时安静退回单连接：宁可慢，不能下不到；
- 单段断流按已收到字节续传，最多 3 次，不整包重下。

本模块不依赖 Qt，可在无显示环境直接 pytest。
"""

from __future__ import annotations

import hashlib
import os
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable

logger = None  # 延迟取 logging，避免顶层导入开销（与本包其他模块风格一致）

# ── 可调参数 ──────────────────────────────────────────────

#: 小于此体积走单连接
PARALLEL_MIN_BYTES = 4 * 1024 * 1024
#: 每段目标体积
PARALLEL_SEGMENT_BYTES = 12 * 1024 * 1024
#: 最多同时几条连接
PARALLEL_MAX_WORKERS = 8
#: 单段失败后的最多重试次数（每次带 Range 续传）
PART_RETRIES = 3
#: 覆盖连接数的环境变量（沙箱/慢网时手工试）
WORKERS_ENV = "FORMTRANS_DL_WORKERS"
#: 进度回调节流：512 KB 或 120 ms
PROGRESS_BYTES = 512 * 1024
PROGRESS_SECONDS = 0.12
#: 读取块大小
READ_CHUNK = 65536
#: User-Agent
UA = "FormTransPDF-Downloader/1.0"


class DownloadError(RuntimeError):
    """下载失败（含校验失败、取消）。"""


class NoRangeSupport(Exception):
    """服务端没按段返回（Range 不可用）。内部信号，不外泄给调用方。"""


ProgressFn = Callable[[int, int], None]


def _log():
    global logger
    if logger is None:
        import logging
        logger = logging.getLogger(__name__)
    return logger


def _request(url: str, extra: dict[str, str] | None = None) -> urllib.request.Request:
    headers = {"User-Agent": UA}
    if extra:
        headers.update(extra)
    return urllib.request.Request(url, headers=headers)


def _ssl_contexts() -> tuple:
    """先按可信 CA 校验，失败再退回不校验（应对代理换证书链）。

    本机 Windows 证书库里有 OpenSSL 解析不了的证书，直接用
    ssl.create_default_context() 会抛 [ASN1: NOT_ENOUGH_DATA]。
    与 text.py 的 _create_ssl_context 保持一致：优先 certifi 的 CA 包，
    绕开系统证书库；再不行就只留不校验的上下文（慢且不安全，但能下载）。
    """
    contexts = []
    try:
        cafile = None
        try:
            import certifi
            cafile = certifi.where()
        except Exception:  # noqa: BLE001 - certifi 缺失就用系统库
            pass
        contexts.append(
            ssl.create_default_context(cafile=cafile) if cafile
            else ssl.create_default_context()
        )
    except (ssl.SSLError, OSError):
        _log().warning("系统证书库不可用（含损坏证书），跳过 CA 校验")
    contexts.append(ssl._create_unverified_context())
    return tuple(contexts)


class _Progress:
    """跨线程汇总已下载字节，并节流回调。

    并行时多条线程同时触发回调，故在锁内调用：串行化这点开销（每次几微秒）
    远小于让每个调用方自己防重入的麻烦。
    """

    def __init__(self, on_progress: ProgressFn | None, total: int) -> None:
        self._cb = on_progress
        self._total = int(total or 0)
        self._done = 0
        self._lock = threading.Lock()
        self._last_emit = 0
        self._last_at = time.monotonic()

    def add(self, n: int) -> None:
        with self._lock:
            self._done += n
            if not self._cb:
                return
            now = time.monotonic()
            if (self._done - self._last_emit >= PROGRESS_BYTES
                    or now - self._last_at >= PROGRESS_SECONDS):
                self._last_emit, self._last_at = self._done, now
                self._cb(self._done, self._total)

    def finish(self) -> None:
        with self._lock:
            if self._cb:
                self._cb(self._done, self._total or self._done)

    @property
    def done(self) -> int:
        with self._lock:
            return self._done


def worker_count(total: int) -> int:
    """按体积决定开几条连接；环境变量可覆盖（1 = 强制单连接）。

    total <= 0（未知体积）时**必须**单连接：分段要先 truncate 到最终大小，
    total=0 会把文件清成空；而且没有体积也算不出段边界。
    """
    if total <= 0:
        return 1
    env = (os.environ.get(WORKERS_ENV) or "").strip()
    if env.isdigit():
        return max(1, min(int(env), 16))
    if total < PARALLEL_MIN_BYTES:
        return 1
    segments = -(-total // PARALLEL_SEGMENT_BYTES)
    return max(2, min(PARALLEL_MAX_WORKERS, segments))


def split_ranges(total: int, workers: int) -> list[tuple[int, int]]:
    """把 [0, total) 均分成 workers 段，返回闭区间 (start, end)。"""
    part = -(-total // workers)
    spans = []
    for i in range(workers):
        start = i * part
        end = min(total, start + part) - 1
        if start <= end:
            spans.append((start, end))
    return spans


def download_single(
    url: str,
    dest: str,
    on_progress: ProgressFn | None = None,
    timeout: float = 60,
    total: int = 0,
) -> int:
    """单连接整包下载，返回落盘字节数。失败抛 DownloadError。"""
    ok = False
    got = 0
    for ctx in _ssl_contexts():
        got = 0
        try:
            with urllib.request.urlopen(_request(url), timeout=timeout, context=ctx) as r, \
                    open(dest, "wb") as f:
                expected = int(r.headers.get("Content-Length") or 0) or total
                progress = _Progress(on_progress, expected)
                while True:
                    chunk = r.read(READ_CHUNK)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    progress.add(len(chunk))
                progress.finish()
            ok = True
            break
        except (urllib.error.URLError, OSError) as e:
            if got:
                # 已经下了一部分还失败 → 换证书上下文重来也没意义
                raise DownloadError(f"下载中断：{e}") from e
            _log().debug("单连接下载失败，换 TLS 上下文重试：%s", e)
            continue
    if not ok:
        raise DownloadError("下载失败，请检查网络连接。")
    return got


def _fetch_part(
    url: str,
    dest: str,
    start: int,
    end: int,
    progress: _Progress,
    stop: threading.Event,
    timeout: float,
) -> int:
    """把 [start, end] 写到 dest 的对应偏移处，返回字节数。

    每条线程开自己的文件句柄、只写自己那一段：共享句柄会牵扯文件位置指针，
    而不同句柄写同一文件的不相交区间在 Windows 上是安全的。
    """
    want = end - start + 1
    got = 0
    attempt = 0
    last_err = ""
    while got < want:
        if stop.is_set():
            raise DownloadError("已取消")
        attempt += 1
        for ctx in _ssl_contexts():
            try:
                req = _request(url, {"Range": "bytes=%d-%d" % (start + got, end)})
                with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
                    if r.status != 206:
                        raise NoRangeSupport("status=%s" % r.status)
                    with open(dest, "r+b") as f:
                        f.seek(start + got)
                        while got < want:
                            chunk = r.read(READ_CHUNK)
                            if not chunk:
                                break
                            f.write(chunk)
                            got += len(chunk)
                            progress.add(len(chunk))
                break
            except NoRangeSupport:
                raise
            except (urllib.error.URLError, OSError) as e:
                last_err = "%s: %s" % (type(e).__name__, e)
                if got:
                    # 已写进去一部分 → 续传比换上下文更划算
                    break
                _log().debug("分段起手失败，换 TLS 上下文重试：%s", e)
                continue
        if got >= want:
            return got
        if attempt > PART_RETRIES:
            raise DownloadError(
                "下载中断（这段已重试 %d 次）：%s"
                % (PART_RETRIES, last_err or "连接提前结束")
            )
        time.sleep(min(1.5 * attempt, 5.0))
    return got


def download_parallel(
    url: str,
    dest: str,
    total: int,
    workers: int,
    on_progress: ProgressFn | None = None,
    timeout: float = 60,
) -> int:
    """分段并行下载到 dest（同一文件，各写各的区间）。

    先把文件 truncate 到最终大小，无需事后拼接（省一次 100MB 级读写）。
    任一段失败就设 stop 让其他段收手，然后整包作废。
    """
    spans = split_ranges(total, workers)
    with open(dest, "wb") as f:
        f.truncate(total)

    progress = _Progress(on_progress, total)
    stop = threading.Event()
    errors: list[str] = []
    got_parts = [0] * len(spans)
    lock = threading.Lock()

    def one(idx: int, start: int, end: int) -> None:
        try:
            got_parts[idx] = _fetch_part(url, dest, start, end, progress, stop, timeout)
        except NoRangeSupport:
            with lock:
                errors.append("\x00norange")
            stop.set()
        except Exception as e:  # noqa: BLE001
            with lock:
                errors.append(str(e) or type(e).__name__)
            stop.set()

    threads = [
        threading.Thread(target=one, args=(i, s, e), daemon=True,
                         name="ft-dl-%d" % i)
        for i, (s, e) in enumerate(spans)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    if errors and errors[0] == "\x00norange":
        raise NoRangeSupport("服务端不支持分段下载")
    if errors:
        raise DownloadError(errors[0])

    done = sum(got_parts)
    if done != total:
        raise DownloadError("下载不完整：收到 %d 字节，应为 %d 字节，已放弃。" % (done, total))
    progress.finish()
    return done


def verify_digest(path: str, digest: str) -> None:
    """比对 `sha256:...` 摘要；字段缺失或算法不认识时跳过（不挡更新）。"""
    algo, _, want = (digest or "").partition(":")
    algo, want = algo.strip().lower(), want.strip().lower()
    if algo != "sha256" or len(want) != 64:
        return
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    if h.hexdigest() != want:
        raise DownloadError("下载到的文件与官方校验值不符，已放弃。")


def download_file(
    url: str,
    dest: str,
    *,
    total: int = 0,
    digest: str = "",
    min_bytes: int = 0,
    expect_prefix: bytes | None = None,
    on_progress: ProgressFn | None = None,
    timeout: float = 60,
) -> str:
    """下载到目标路径并校验，返回路径。

    :param total: 远端体积（API 给的 size）；为 0 时不切段。
    :param digest: `sha256:...` 摘要，缺失则跳过校验。
    :param min_bytes: 低于此体积视为无效（GGUF 可传 1 MB）。
    :param expect_prefix: 期望的文件头（安装包传 b"MZ"）。
    """
    workers = worker_count(total)
    if workers > 1:
        try:
            download_parallel(url, dest, total, workers, on_progress, timeout)
        except NoRangeSupport:
            _log().info("服务端不支持 Range，退回单连接下载")
            download_single(url, dest, on_progress, timeout, total)
    else:
        download_single(url, dest, on_progress, timeout, total)

    size = os.path.getsize(dest)
    if total and size != total:
        raise DownloadError("下载不完整：收到 %d 字节，应为 %d 字节，已放弃。" % (size, total))
    if min_bytes and size < min_bytes:
        raise DownloadError("下载到的文件只有 %d 字节，明显不完整，已放弃。" % size)
    if expect_prefix:
        with open(dest, "rb") as f:
            if f.read(len(expect_prefix)) != expect_prefix:
                raise DownloadError("下载到的内容不是有效的程序文件，已放弃。")
    verify_digest(dest, digest)
    return dest


def download_to_temp(
    url: str,
    *,
    prefix: str = "FormTransPDF-dl-",
    suffix: str = ".tmp",
    **kwargs,
) -> tuple[str, str]:
    """下载到临时文件，返回 (临时路径, 调用方最终目标路径标记)。

    校验通过前不落到目标路径，避免写进去一个坏文件。
    调用方负责 os.replace(tmp, final)。
    """
    fd, tmp = tempfile.mkstemp(prefix=prefix, suffix=suffix)
    os.close(fd)
    try:
        download_file(url, tmp, **kwargs)
        return tmp, ""
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
