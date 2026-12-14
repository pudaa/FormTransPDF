"""
TaskPanel —— 任务中心浮层（引擎状态 / 批量队列 / 失败清单）。

后台任务不能只用一行状态文字表达：用户要一眼看出第几篇、还剩几篇、
哪一篇失败。浮层用「surface_elevated + 1px outline_strong」分层（§5.4），
投影只由 QGraphicsDropShadowEffect 给（浮层允许，卡片禁止）。

用法：
    panel.set_engine("loading")        # idle | loading | ready | failed
    panel.set_engine_detail("模型下载 62%")
    panel.set_batch(items)             # [{"title": str, "state": "queued|running|done|failed"}]
    panel.set_failures(items)          # [{"title": str, "error": str}]
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)

from src.ui.base.components import StatusBadge, ToolbarButton, make_shadow, theme
from src.ui.base.theme import SPACE_LG, SPACE_MD, SPACE_SM, SPACE_XS, elevation

# 失败清单最多显示几条：再多用一行计数收口，避免面板无限长
_MAX_FAILURES = 4
_MAX_HISTORY = 5

_ENGINE_STATES = {
    "idle": ("引擎未加载", "neutral"),
    "loading": ("引擎加载中", "info"),
    "ready": ("引擎就绪", "success"),
    "failed": ("引擎加载失败", "error"),
}


class _FailureRow(QWidget):
    """一条失败记录：文档名 + 错误信息（两行，TYPE_META）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(SPACE_XS)

        self._title = QLabel("")
        self._title.setObjectName("dsTaskDoc")
        col.addWidget(self._title)

        self._error = QLabel("")
        self._error.setObjectName("dsTaskError")
        self._error.setWordWrap(True)
        col.addWidget(self._error)

    def set_data(self, title: str, error: str) -> None:
        self._title.setText(title)
        self._error.setText(error)


class _HistoryRow(QWidget):
    """一条任务历史：文档名 + 状态（语义色只出现在状态小字上）。"""

    _STATUS = {
        "done": ("完成", "dsTaskOk"),
        "failed": ("失败", "dsTaskFail"),
        "interrupted": ("中断", "dsTaskWarn"),
        "cancelled": ("已取消", "dsTaskMuted"),
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(SPACE_SM)

        self._title = QLabel("")
        self._title.setObjectName("dsTaskMeta")
        row.addWidget(self._title, 1)

        self._status = QLabel("")
        self._status.setObjectName("dsTaskMuted")
        row.addWidget(self._status, 0)

    def set_data(self, title: str, status: str) -> None:
        text, object_name = self._STATUS.get(status, ("", "dsTaskMuted"))
        metrics = self._title.fontMetrics()
        self._title.setText(metrics.elidedText(title, Qt.TextElideMode.ElideRight, 230))
        self._status.setText(text)
        if self._status.objectName() != object_name:
            self._status.setObjectName(object_name)
            self._status.style().unpolish(self._status)
            self._status.style().polish(self._status)


class TaskPanel(QFrame):
    """任务中心浮层：只读展示，交互只有「关闭」。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dsTaskPanel")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(348)
        self._shadow = make_shadow(self, level=2)
        self.setGraphicsEffect(self._shadow)

        col = QVBoxLayout(self)
        col.setContentsMargins(SPACE_LG, SPACE_MD, SPACE_LG, SPACE_LG)
        col.setSpacing(SPACE_SM)

        # ── 头部：标题 + 关闭 ────────────────────────────────
        head = QHBoxLayout()
        head.setSpacing(SPACE_SM)
        self._title = QLabel("任务")
        self._title.setObjectName("dsTaskTitle")
        head.addWidget(self._title)
        head.addStretch(1)
        self._close_btn = ToolbarButton("close", tooltip="关闭任务面板")
        self._close_btn.clicked.connect(self.hide)
        head.addWidget(self._close_btn)
        col.addLayout(head)

        # ── 引擎状态 ────────────────────────────────────────
        engine_row = QHBoxLayout()
        engine_row.setSpacing(SPACE_SM)
        self._engine_badge = StatusBadge("引擎未加载", "neutral")
        engine_row.addWidget(self._engine_badge)
        self._engine_detail = QLabel("")
        self._engine_detail.setObjectName("dsTaskMeta")
        engine_row.addWidget(self._engine_detail, 1)
        col.addLayout(engine_row)

        # 空态紧跟引擎行：面板收窄时不留大片空白
        self._empty = QLabel("暂无任务")
        self._empty.setObjectName("dsTaskEmpty")
        col.addWidget(self._empty)

        # ── 队列进度 ────────────────────────────────────────
        self._queue_box = QWidget(self)
        queue = QVBoxLayout(self._queue_box)
        queue.setContentsMargins(0, SPACE_SM, 0, 0)
        queue.setSpacing(SPACE_XS)

        self._queue_count = QLabel("")
        self._queue_count.setObjectName("dsTaskMeta")
        queue.addWidget(self._queue_count)

        self._queue_doc = QLabel("")
        self._queue_doc.setObjectName("dsTaskDoc")
        queue.addWidget(self._queue_doc)

        self._progress = QProgressBar()
        self._progress.setFixedHeight(4)
        self._progress.setTextVisible(False)
        queue.addWidget(self._progress)

        self._queue_box.setVisible(False)
        col.addWidget(self._queue_box)

        # ── 失败清单 ────────────────────────────────────────
        self._fail_box = QWidget(self)
        fail = QVBoxLayout(self._fail_box)
        fail.setContentsMargins(0, SPACE_SM, 0, 0)
        fail.setSpacing(SPACE_SM)

        self._fail_header = QLabel("")
        self._fail_header.setObjectName("dsTaskSubtitle")
        fail.addWidget(self._fail_header)

        self._fail_rows: list[_FailureRow] = []
        for _ in range(_MAX_FAILURES):
            row = _FailureRow(self._fail_box)
            row.setVisible(False)
            self._fail_rows.append(row)
            fail.addWidget(row)

        self._fail_more = QLabel("")
        self._fail_more.setObjectName("dsTaskMeta")
        self._fail_more.setVisible(False)
        fail.addWidget(self._fail_more)

        self._fail_box.setVisible(False)
        col.addWidget(self._fail_box)

        # ── 最近任务（完成/失败历史）────────────────────────
        self._history_box = QWidget(self)
        history = QVBoxLayout(self._history_box)
        history.setContentsMargins(0, SPACE_SM, 0, 0)
        history.setSpacing(SPACE_XS)

        self._history_header = QLabel("最近")
        self._history_header.setObjectName("dsTaskSubtitle")
        history.addWidget(self._history_header)

        self._history_rows: list[_HistoryRow] = []
        for _ in range(_MAX_HISTORY):
            row = _HistoryRow(self._history_box)
            row.setVisible(False)
            self._history_rows.append(row)
            history.addWidget(row)

        self._history_box.setVisible(False)
        col.addWidget(self._history_box)

        self._has_queue = False
        self._has_failures = False
        self._has_history = False
        self.hide()

    # ── 公开 API ────────────────────────────────────────────

    def set_engine(self, state: str, detail: str = "") -> None:
        """引擎状态：idle / loading / ready / failed。"""
        text, tone = _ENGINE_STATES.get(state, _ENGINE_STATES["idle"])
        self._engine_badge.set_text(text)
        self._engine_badge.set_tone(tone)
        self._engine_detail.setText(detail)

    def set_engine_detail(self, detail: str) -> None:
        self._engine_detail.setText(detail)

    def set_batch(self, items: list[dict]) -> None:
        """批量队列：items 里 state ∈ queued/running/done/failed。"""
        total = len(items)
        self._has_queue = total > 0
        if total == 0:
            self._queue_box.setVisible(False)
            self._refresh_empty()
            return

        running_index = -1
        current_title = ""
        done = 0
        for i, item in enumerate(items):
            state = item.get("state", "queued")
            if state == "running" and running_index < 0:
                running_index = i + 1
                current_title = item.get("title", "")
            if state in ("done", "failed"):
                done += 1

        if running_index < 0:
            running_index = min(done + 1, total)
        remaining = max(total - done, 0)
        self._queue_count.setText(
            f"第 {running_index} / {total} 篇 · 剩 {remaining} 篇"
        )
        metrics = self._queue_doc.fontMetrics()
        self._queue_doc.setText(
            metrics.elidedText(current_title or "—", Qt.TextElideMode.ElideRight, 300)
        )
        self._progress.setMaximum(max(total, 1))
        self._progress.setValue(done)
        self._queue_box.setVisible(True)
        self._refresh_empty()

    def set_failures(self, items: list[dict]) -> None:
        """失败清单：items = [{"title": str, "error": str}]。"""
        total = len(items)
        self._has_failures = total > 0
        if total == 0:
            self._fail_box.setVisible(False)
            self._refresh_empty()
            return

        self._fail_header.setText(f"失败 {total} 篇")
        for i, row in enumerate(self._fail_rows):
            if i < min(total, _MAX_FAILURES):
                item = items[i]
                row.set_data(item.get("title", ""), item.get("error", ""))
                row.setVisible(True)
            else:
                row.setVisible(False)
        rest = total - _MAX_FAILURES
        self._fail_more.setText(f"另有 {rest} 篇失败" if rest > 0 else "")
        self._fail_more.setVisible(rest > 0)
        self._fail_box.setVisible(True)
        self._refresh_empty()

    def set_history(self, items: list[dict]) -> None:
        """最近任务历史：items = [{"title", "status", "error"}]。"""
        total = len(items)
        self._has_history = total > 0
        if total == 0:
            self._history_box.setVisible(False)
            self._refresh_empty()
            return
        for i, row in enumerate(self._history_rows):
            if i < min(total, _MAX_HISTORY):
                item = items[i]
                row.set_data(item.get("title", ""), item.get("status", ""))
                row.setVisible(True)
            else:
                row.setVisible(False)
        self._history_box.setVisible(True)
        self._refresh_empty()

    def reset(self) -> None:
        """清空任务信息（不影响引擎状态）。"""
        self._has_queue = False
        self._has_failures = False
        self._queue_box.setVisible(False)
        self._fail_box.setVisible(False)
        self._refresh_empty()

    def refresh_theme(self) -> None:
        """主题切换：投影色与图标跟着换（底色/文字由全局 QSS 负责）。"""
        if self._shadow is not None:
            self._shadow.setColor(elevation(theme(), 2))
        self._close_btn.refresh_theme()
        self.update()

    # ── 内部 ────────────────────────────────────────────────

    def _refresh_empty(self) -> None:
        """空态只由显式状态决定：面板自身隐藏时 isVisible() 全为 False，不可依赖。"""
        self._empty.setVisible(
            not (self._has_queue or self._has_failures or self._has_history)
        )
