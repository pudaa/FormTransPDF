"""
标题译文后台任务 —— 在 QThreadPool 里跑短文本翻译，完成后用信号回主线程。

为什么不在主线程做：翻译一次标题要走网络/本地模型，几百毫秒到数秒；
书架加载与阅读不能被它卡住。信号跨线程投递由 Qt 保证线程安全。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from src.core.library.titles import make_title_translator, translate_titles


class _TitleSignals(QObject):
    finished = Signal(int)  # 成功条数


class _TitleTask(QRunnable):
    def __init__(
        self,
        library: Any,
        profile_getter: Callable[[], Any],
        limit: int,
        docs: Iterable[Any] | None,
        only_translated: bool,
        signals: _TitleSignals,
    ) -> None:
        super().__init__()
        self._library = library
        self._profile_getter = profile_getter
        self._limit = limit
        self._docs = list(docs) if docs is not None else None
        self._only_translated = only_translated
        self._signals = signals
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            profile = self._profile_getter()
            translate_fn = make_title_translator(profile)
            count = translate_titles(
                self._library,
                translate_fn,
                limit=self._limit,
                docs=self._docs,
                only_translated=self._only_translated,
            )
        except Exception:  # noqa: BLE001 - 标题译文是锦上添花，失败不冒泡
            count = 0
        finally:
            self._signals.finished.emit(int(count))


class TitleWorker(QObject):
    """标题译文调度器：start() 排队一次，同一时刻只跑一个任务。"""

    finished = Signal(int)

    def __init__(
        self, library: Any, profile_getter: Callable[[], Any], parent: QObject | None = None
    ) -> None:
        super().__init__(parent)
        self._library = library
        self._profile_getter = profile_getter
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._signals = _TitleSignals(self)
        self._signals.finished.connect(self._on_finished)
        self._running = False

    def start(
        self,
        *,
        limit: int = 24,
        docs: Iterable[Any] | None = None,
        only_translated: bool = False,
    ) -> bool:
        """排队一次翻译；已有任务在跑就跳过（避免堆积）。"""
        if self._running:
            return False
        self._running = True
        self._pool.start(
            _TitleTask(
                self._library,
                self._profile_getter,
                limit,
                docs,
                only_translated,
                self._signals,
            )
        )
        return True

    def is_running(self) -> bool:
        return self._running

    def _on_finished(self, count: int) -> None:
        self._running = False
        self.finished.emit(count)
