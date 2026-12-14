"""
任务中心仓储（tasks 表）：翻译 / 模型下载 / 重建索引的排队、进度与历史。

为什么要落库：应用重启后，界面得能回答「上次那个任务怎么了」。
启动时先 mark_interrupted() 把残留在 queued/running 的行收尾，用户再 reopen() 重排；
历史记录则喂给「最近任务」列表，不必在内存里留一份易失的状态。

约束：
- 只用标准库 sqlite3，不依赖 Qt（无显示环境可直接 pytest）；
- 所有写入都走 db.transaction()，与其它仓储共享同一连接与事务语义；
- status 只接受白名单值 —— 状态驱动 UI 分支与中断恢复，写错一个字符串就会让
  任务永远卡在「进行中」。kind 不做白名单（种类还会继续加），只做兜底默认值。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from collections.abc import Mapping
from dataclasses import dataclass

from .db import Library, transaction

logger = logging.getLogger(__name__)

# ── 任务种类（tasks.kind）──────────────────────────────────────────────
KIND_TRANSLATE = "translate"
KIND_MODEL_DOWNLOAD = "model_download"
KIND_REINDEX = "reindex"

# ── 任务状态（tasks.status）────────────────────────────────────────────
STATUS_QUEUED = "queued"            # 已入队，还没开始
STATUS_RUNNING = "running"          # 进行中
STATUS_DONE = "done"                # 正常跑完
STATUS_FAILED = "failed"            # 出错结束
STATUS_CANCELLED = "cancelled"      # 用户取消
STATUS_INTERRUPTED = "interrupted"  # 进程退出/崩溃遗留（启动时自动标记）

ACTIVE_STATUSES: tuple[str, ...] = (STATUS_QUEUED, STATUS_RUNNING)
TERMINAL_STATUSES: tuple[str, ...] = (
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_CANCELLED,
    STATUS_INTERRUPTED,
)
ALL_STATUSES: frozenset[str] = frozenset(ACTIVE_STATUSES + TERMINAL_STATUSES)

# 只有「跑完 / 失败」的记录会按时间老化清理；cancelled / interrupted 是待处理历史，
# 交给用户或 clear_finished() 决定，避免悄悄丢掉「上次没跑完」的线索。
PRUNABLE_STATUSES: tuple[str, ...] = (STATUS_DONE, STATUS_FAILED)

# 列表查询统一左连 documents 带出标题，界面不必再为每行查一次文档。
_SELECT_TASK = (
    "SELECT t.*, d.title AS doc_title, d.title_zh AS doc_title_zh"
    " FROM tasks t LEFT JOIN documents d ON d.id = t.doc_id"
)


def _now() -> float:
    return time.time()


@dataclass
class Task:
    """一条任务记录（与 tasks 表一一对应）。"""

    id: int
    doc_id: int | None
    kind: str
    status: str
    progress: float = 0.0
    total: float = 0.0
    started_at: float | None = None
    finished_at: float | None = None
    error: str = ""
    payload_json: str = ""
    # 展示用附加列：list_recent()/list_active() 里 JOIN documents 才有，
    # 单独取一行时也可能为空（doc_id 为 NULL 的全局任务）。
    doc_title: str = ""
    doc_title_zh: str = ""

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @property
    def is_terminal(self) -> bool:
        return self.status in TERMINAL_STATUSES

    @property
    def payload(self) -> dict:
        """payload_json 的反序列化结果；脏数据一律按空 dict 处理。"""
        if not self.payload_json:
            return {}
        try:
            data = json.loads(self.payload_json)
        except (TypeError, ValueError):
            logger.warning("任务 #%s 的 payload_json 无法解析", self.id)
            return {}
        return data if isinstance(data, dict) else {}

    @property
    def ratio(self) -> float:
        """进度比例 0..1（total 未知时按 0 处理），进度条可直接用。"""
        if self.total <= 0:
            return 0.0
        return max(0.0, min(1.0, self.progress / self.total))

    @classmethod
    def from_row(cls, row: sqlite3.Row | Mapping) -> "Task":
        data = dict(row)
        doc_id = data.get("doc_id")
        return cls(
            id=int(data["id"]),
            doc_id=None if doc_id is None else int(doc_id),
            kind=str(data.get("kind") or KIND_TRANSLATE),
            status=str(data.get("status") or STATUS_QUEUED),
            progress=float(data.get("progress") or 0.0),
            total=float(data.get("total") or 0.0),
            started_at=data.get("started_at"),
            finished_at=data.get("finished_at"),
            error=str(data.get("error") or ""),
            payload_json=str(data.get("payload_json") or ""),
            doc_title=str(data.get("doc_title") or ""),
            doc_title_zh=str(data.get("doc_title_zh") or ""),
        )


class TaskRepository:
    """tasks 表的读写入口：排队、推进度、收尾、启动恢复、历史清理。"""

    def __init__(self, lib: Library) -> None:
        self._lib = lib

    # ── 建任务 ──────────────────────────────────────────────

    def create(
        self,
        doc_id: int | None,
        kind: str = KIND_TRANSLATE,
        payload: dict | None = None,
        total: float = 0,
    ) -> Task:
        """登记一条 queued 任务；payload 存 JSON，供重启后重建上下文。"""
        if payload is not None and not isinstance(payload, dict):
            raise TypeError("payload 必须是 dict 或 None")
        kind = (kind or "").strip() or KIND_TRANSLATE
        payload_json = (
            json.dumps(payload, ensure_ascii=False, sort_keys=True) if payload else ""
        )
        total = max(0.0, float(total or 0.0))
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                "INSERT INTO tasks(doc_id, kind, status, progress, total, payload_json)"
                " VALUES(?,?,?,?,?,?)",
                (
                    None if doc_id is None else int(doc_id),
                    kind,
                    STATUS_QUEUED,
                    0.0,
                    total,
                    payload_json,
                ),
            )
            task_id = int(cur.lastrowid or 0)
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return Task.from_row(row)

    def get(self, task_id: int) -> Task | None:
        row = self._lib.conn.execute(
            _SELECT_TASK + " WHERE t.id = ?", (int(task_id),)
        ).fetchone()
        return Task.from_row(row) if row else None

    # ── 状态与进度 ──────────────────────────────────────────

    def set_status(self, task_id: int, status: str, *, error: str = "") -> None:
        """切换状态，并自动维护 started_at / finished_at。

        - running：首次进入才记开始时间，清掉 finished_at（支持原地重跑）；
        - done / failed：补开始时间（可能没经过 running）并记结束时间；
        - queued：回到「未开始」，两个时间都清掉；
        - cancelled / interrupted：只记结束时间，从未真正开始的任务保持 started_at=NULL。
        """
        if status not in ALL_STATUSES:
            raise ValueError(
                f"未知任务状态：{status!r}（允许：{', '.join(sorted(ALL_STATUSES))}）"
            )
        now = _now()
        error = str(error or "")
        with transaction(self._lib.conn) as conn:
            if status == STATUS_RUNNING:
                conn.execute(
                    "UPDATE tasks SET status = ?, error = ?,"
                    " started_at = COALESCE(started_at, ?), finished_at = NULL"
                    " WHERE id = ?",
                    (status, error, now, int(task_id)),
                )
            elif status == STATUS_QUEUED:
                conn.execute(
                    "UPDATE tasks SET status = ?, error = ?,"
                    " started_at = NULL, finished_at = NULL WHERE id = ?",
                    (status, error, int(task_id)),
                )
            elif status in (STATUS_DONE, STATUS_FAILED):
                conn.execute(
                    "UPDATE tasks SET status = ?, error = ?,"
                    " started_at = COALESCE(started_at, ?), finished_at = ?"
                    " WHERE id = ?",
                    (status, error, now, now, int(task_id)),
                )
            else:  # cancelled / interrupted
                conn.execute(
                    "UPDATE tasks SET status = ?, error = ?, finished_at = ?"
                    " WHERE id = ?",
                    (status, error, now, int(task_id)),
                )

    def set_progress(
        self, task_id: int, progress: float, total: float | None = None
    ) -> None:
        """更新进度；total=None 表示不改总量。

        进度夹在 [0, total]：夹下界防止负值，夹上界避免 UI 进度条冲过头。
        """
        value = max(0.0, float(progress))
        with transaction(self._lib.conn) as conn:
            if total is None:
                row = conn.execute(
                    "SELECT total FROM tasks WHERE id = ?", (int(task_id),)
                ).fetchone()
                if row is None:  # 任务不存在：与命中 0 行的 UPDATE 一样静默
                    return
                total_value = max(0.0, float(row["total"] or 0.0))
            else:
                total_value = max(0.0, float(total))
            if total_value > 0:
                value = min(value, total_value)
            if total is None:
                conn.execute(
                    "UPDATE tasks SET progress = ? WHERE id = ?",
                    (value, int(task_id)),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET progress = ?, total = ? WHERE id = ?",
                    (value, total_value, int(task_id)),
                )

    # ── 查询 ────────────────────────────────────────────────

    def list_recent(self, limit: int = 20) -> list[Task]:
        """最近的任务（新 -> 旧），带文档标题供列表直接展示。"""
        limit = int(limit)
        if limit <= 0:
            return []
        rows = self._lib.conn.execute(
            _SELECT_TASK + " ORDER BY t.id DESC LIMIT ?", (limit,)
        )
        return [Task.from_row(r) for r in rows]

    def list_active(self) -> list[Task]:
        """排队中 + 进行中的任务，按入队顺序（id 升序）。"""
        rows = self._lib.conn.execute(
            _SELECT_TASK
            + " WHERE t.status IN (?, ?) ORDER BY t.id ASC",
            ACTIVE_STATUSES,
        )
        return [Task.from_row(r) for r in rows]

    # ── 启动恢复 ────────────────────────────────────────────

    def mark_interrupted(self) -> int:
        """启动时收尾：残留在 queued/running 的任务标为 interrupted，返回条数。"""
        now = _now()
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = ?,"
                " finished_at = COALESCE(finished_at, ?)"
                " WHERE status IN (?, ?)",
                (STATUS_INTERRUPTED, now, *ACTIVE_STATUSES),
            )
            changed = int(cur.rowcount or 0)
        if changed:
            logger.info("启动恢复：%d 个残留任务标记为 interrupted", changed)
        return changed

    def reopen(self, task_id: int) -> bool:
        """把 interrupted / failed 重新排队；返回是否真的改到了行。

        重新排队等于开新一轮：清 error / finished_at / started_at，进度归零，
        这样下一次进入 running 会重新计时，历史那一轮的时间不会被沿用。
        """
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                "UPDATE tasks SET status = ?, error = '', progress = 0,"
                " started_at = NULL, finished_at = NULL"
                " WHERE id = ? AND status IN (?, ?)",
                (
                    STATUS_QUEUED,
                    int(task_id),
                    STATUS_INTERRUPTED,
                    STATUS_FAILED,
                ),
            )
            return int(cur.rowcount or 0) > 0

    # ── 历史清理 ────────────────────────────────────────────

    def prune(self, days: int = 30) -> int:
        """删除 days 天前已结束（done/failed）的记录，返回删除条数。

        没有时间戳的行不猜年龄，一律保留；进行中的行永远不会被清掉。
        """
        days = max(0, int(days))
        cutoff = _now() - days * 86400.0
        placeholders = ", ".join("?" * len(PRUNABLE_STATUSES))
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                f"DELETE FROM tasks WHERE status IN ({placeholders})"
                " AND COALESCE(finished_at, started_at) IS NOT NULL"
                " AND COALESCE(finished_at, started_at) < ?",
                (*PRUNABLE_STATUSES, cutoff),
            )
            return int(cur.rowcount or 0)

    def clear_finished(self) -> int:
        """清空所有已结束记录（含取消/中断），保留排队与进行中的任务。"""
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                "DELETE FROM tasks WHERE status NOT IN (?, ?)", ACTIVE_STATUSES
            )
            return int(cur.rowcount or 0)
