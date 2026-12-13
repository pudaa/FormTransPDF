"""
翻译过程的 Qt 信号集合 —— core 事件的 Qt 适配层。

纯数据（TranslationEvent / TranslationTask）在 src/core/events.py，
本模块只做 QObject + Signal 的包装。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from src.core.events import TranslationEvent


class TranslationSignals(QObject):
    """翻译过程的 Qt 信号集合。

    usage::

        signals = TranslationSignals()
        signals.progress.connect(my_slot)
        signals.finished.connect(my_slot)
        signals.error_occurred.connect(my_slot)
    """

    progress = Signal(TranslationEvent)
    finished = Signal(TranslationEvent)
    error_occurred = Signal(TranslationEvent)
