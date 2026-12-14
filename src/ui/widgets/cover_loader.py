"""
封面异步加载 —— 后台线程渲染首页，主线程缓存 QPixmap 供 delegate 自绘。

书架是 QStyledItemDelegate 自绘的，paint 里绝对不能做 IO：
paint 只查内存缓存，未命中就 request() 排队一次，渲染完成后发信号重绘列表。
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal
from PySide6.QtGui import QPixmap

from src.core.library.covers import cover_path, ensure_cover


class _CoverSignals(QObject):
    ready = Signal(int, str)  # doc_id, 封面文件路径


class _CoverTask(QRunnable):
    """一次封面渲染；只在后台线程里碰文件。"""

    def __init__(self, doc_id: int, source: str, dest: Path, signals: _CoverSignals) -> None:
        super().__init__()
        self._doc_id = doc_id
        self._source = source
        self._dest = dest
        self._signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            if ensure_cover(self._source, self._dest):
                self._signals.ready.emit(self._doc_id, str(self._dest))
        except Exception:  # noqa: BLE001 - 后台线程异常不该打死线程池
            return


class CoverLoader(QObject):
    """封面缓存门面：request() 排队、cover() 取图、cover_ready 通知重绘。"""

    cover_ready = Signal(int)  # doc_id

    def __init__(self, library, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._library = library
        self._cache: dict[int, QPixmap] = {}
        self._pending: set[int] = set()
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(2)
        self._signals = _CoverSignals(self)
        self._signals.ready.connect(self._on_ready)

    # ── 公开 API ────────────────────────────────────────────

    def cover(self, doc_id: int) -> QPixmap | None:
        """已就绪的封面（未就绪返回 None，paint 里按无封面处理）。"""
        return self._cache.get(doc_id)

    def request(self, doc_id: int, uid: str, source_path: str) -> bool:
        """确保该文档的封面已缓存或已排队；返回当前是否已经可画。"""
        cached = self._cache.get(doc_id)
        if cached is not None:
            return True
        if doc_id in self._pending or not uid:
            return False
        dest = cover_path(self._library, uid)
        if dest.is_file() and dest.stat().st_size > 0:
            pixmap = QPixmap(str(dest))
            if not pixmap.isNull():
                self._cache[doc_id] = pixmap
                return True
        if not source_path:
            return False
        self._pending.add(doc_id)
        self._pool.start(_CoverTask(doc_id, source_path, dest, self._signals))
        return False

    def clear(self) -> None:
        self._cache.clear()
        self._pending.clear()

    def is_pending(self, doc_id: int) -> bool:
        return doc_id in self._pending

    # ── 内部 ────────────────────────────────────────────────

    def _on_ready(self, doc_id: int, path: str) -> None:
        self._pending.discard(doc_id)
        pixmap = QPixmap(path)
        if pixmap.isNull():
            return
        self._cache[doc_id] = pixmap
        self.cover_ready.emit(doc_id)
