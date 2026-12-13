"""
翻译领域事件与任务参数 —— 纯数据，无 Qt 依赖。

core 层只认这里的 dataclass 与 EventSink 协议；
Qt 信号实现放在 src/ui/services/signals.py（适配层）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass
class TranslationEvent:
    """翻译过程中产生的事件"""
    event_type: str  # "progress" | "finish" | "error"
    current: int = 0
    total: int = 0
    message: str = ""
    mono_pdf_path: Path | None = None
    dual_pdf_path: Path | None = None
    elapsed_seconds: float = 0.0
    error_details: str = ""


@dataclass
class TranslationTask:
    """一次翻译任务的完整参数"""
    input_pdf: Path
    lang_in: str = "en"
    lang_out: str = "zh"
    translator: str = "openai"
    api_key: str = ""
    model: str = "gpt-4o-mini"
    base_url: str = ""
    output_mode: str = "dual"  # "dual" = 双语对照, "mono" = 仅译文


class _Emitter(Protocol):
    """Qt 信号的最小结构：只要求有 emit 方法。"""

    def emit(self, event: TranslationEvent) -> None: ...


class EventSink(Protocol):
    """翻译事件出口。

    core 只依赖本协议；ui 层用 QObject 实现（src/ui/services/signals.py），
    测试可以传入任意鸭子类型对象。
    """

    progress: _Emitter
    finished: _Emitter
    error_occurred: _Emitter
