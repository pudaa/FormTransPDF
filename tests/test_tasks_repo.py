"""任务中心仓储测试：排队、推进、收尾、启动恢复、历史清理与级联删除。

全部是纯数据测试（tmp_path 建临时库），不需要 QApplication，
也不碰真实的 %LOCALAPPDATA%/FormTransPDF/library。
"""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.core.library.db import Library
from src.core.library.documents import DocumentRepository
from src.core.library.tasks import (
    ALL_STATUSES,
    KIND_MODEL_DOWNLOAD,
    KIND_REINDEX,
    KIND_TRANSLATE,
    STATUS_CANCELLED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    Task,
    TaskRepository,
)

ROOT = Path(__file__).resolve().parents[1]
DAY = 86400.0


@pytest.fixture
def lib(tmp_path):
    library = Library(tmp_path / "appdata")
    try:
        yield library
    finally:
        library.close()


@pytest.fixture
def repo(lib):
    return lib.tasks


@pytest.fixture
def docs(lib):
    return DocumentRepository(lib)


@pytest.fixture
def doc(docs, tmp_path):
    """一篇真实登记过的文档（导入要读文件，所以给个假 PDF）。"""
    pdf = tmp_path / "src" / "paper.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4 fake")
    document, _ = docs.import_file(
        pdf, fingerprint_fn=lambda p: ("hash-tasks-1", ""), page_count_fn=lambda p: 3
    )
    return document


def _backdate(lib: Library, task_id: int, *, finished_at: float | None = None,
              started_at: float | None = None) -> None:
    """直接改时间戳，模拟「很多天以前」的记录，免得测试真的等 30 天。"""
    with lib.transaction() as conn:
        if finished_at is not None:
            conn.execute("UPDATE tasks SET finished_at = ? WHERE id = ?", (finished_at, task_id))
        if started_at is not None:
            conn.execute("UPDATE tasks SET started_at = ? WHERE id = ?", (started_at, task_id))


# ── 建任务 ──────────────────────────────────────────────────────────────

def test_create_defaults_to_queued_translate(repo, doc):
    task = repo.create(doc.id)

    assert isinstance(task, Task)
    assert task.id > 0
    assert task.doc_id == doc.id
    assert task.kind == KIND_TRANSLATE
    assert task.status == STATUS_QUEUED
    assert task.progress == 0.0 and task.total == 0.0
    assert task.started_at is None and task.finished_at is None
    assert task.error == "" and task.payload_json == ""
    assert task.payload == {}
    assert task.is_active is True and task.is_terminal is False
    assert repo.get(task.id).id == task.id          # 真的落库了


def test_create_keeps_payload_and_total(repo, doc):
    task = repo.create(
        doc.id, kind=KIND_MODEL_DOWNLOAD, payload={"model": "hy-mt3", "files": 2}, total=120
    )

    assert task.kind == KIND_MODEL_DOWNLOAD
    assert task.total == 120.0
    assert task.payload == {"model": "hy-mt3", "files": 2}
    assert json.loads(task.payload_json) == {"model": "hy-mt3", "files": 2}


def test_create_global_task_without_document(repo, lib):
    task = repo.create(None, kind=KIND_REINDEX)

    assert task.doc_id is None
    assert task.doc_title == ""
    assert repo.get(task.id).doc_id is None
    assert [t.id for t in repo.list_recent()] == [task.id]


def test_create_normalizes_blank_kind_and_negative_total(repo, doc):
    task = repo.create(doc.id, kind="   ", total=-5)

    assert task.kind == KIND_TRANSLATE
    assert task.total == 0.0


def test_create_rejects_non_dict_payload(repo, doc):
    with pytest.raises(TypeError):
        repo.create(doc.id, payload=["not", "a", "dict"])  # type: ignore[arg-type]


def test_create_with_unknown_document_respects_foreign_key(repo, doc):
    """不存在的 doc_id 必须被外键拦住，且失败后连接仍可继续用。"""
    with pytest.raises(sqlite3.IntegrityError):
        repo.create(99999)

    task = repo.create(doc.id)
    assert repo.get(task.id).doc_id == doc.id


def test_get_missing_returns_none(repo):
    assert repo.get(4242) is None


# ── 状态与进度 ──────────────────────────────────────────────────────────

def test_set_status_rejects_unknown_values(repo, doc):
    task = repo.create(doc.id)

    for bad in ("", "paused", "DONE", "finished", None):
        with pytest.raises(ValueError):
            repo.set_status(task.id, bad)  # type: ignore[arg-type]

    assert repo.get(task.id).status == STATUS_QUEUED      # 非法值不落库


def test_set_status_accepts_every_whitelisted_value(repo, doc):
    for index, status in enumerate(sorted(ALL_STATUSES)):
        task = repo.create(doc.id)
        repo.set_status(task.id, status)
        assert repo.get(task.id).status == status, f"第 {index} 个状态写入失败"


def test_running_then_done_keeps_start_time(repo, doc):
    task = repo.create(doc.id, total=10)

    repo.set_status(task.id, STATUS_RUNNING)
    running = repo.get(task.id)
    assert running.status == STATUS_RUNNING
    assert running.started_at is not None and running.finished_at is None
    started = running.started_at

    repo.set_status(task.id, STATUS_RUNNING)              # 重复进入不重置开始时间
    assert repo.get(task.id).started_at == started

    repo.set_progress(task.id, 10)
    repo.set_status(task.id, STATUS_DONE)
    done = repo.get(task.id)

    assert done.status == STATUS_DONE and done.is_terminal is True
    assert done.started_at == started
    assert done.finished_at is not None and done.finished_at >= done.started_at
    assert done.progress == 10.0 and done.ratio == 1.0


def test_done_without_running_backfills_start_time(repo, doc):
    task = repo.create(doc.id)
    repo.set_status(task.id, STATUS_DONE)

    done = repo.get(task.id)
    assert done.started_at is not None
    assert done.finished_at is not None and done.finished_at >= done.started_at


def test_failed_records_error_and_clears_on_done(repo, doc):
    task = repo.create(doc.id, total=10)
    repo.set_status(task.id, STATUS_RUNNING)
    repo.set_progress(task.id, 4)

    repo.set_status(task.id, STATUS_FAILED, error="引擎未响应")
    failed = repo.get(task.id)
    assert failed.status == STATUS_FAILED
    assert failed.error == "引擎未响应"
    assert failed.ratio == 0.4

    repo.set_status(task.id, STATUS_DONE)                  # 重跑成功后 reason 不该残留
    assert repo.get(task.id).error == ""


def test_cancelled_never_started_has_no_start_time(repo, doc):
    task = repo.create(doc.id)
    repo.set_status(task.id, STATUS_CANCELLED)

    cancelled = repo.get(task.id)
    assert cancelled.started_at is None                    # 从未真正开始
    assert cancelled.finished_at is not None


def test_set_status_on_missing_task_is_silent(repo):
    repo.set_status(99999, STATUS_DONE)                    # 不抛异常，与 UPDATE 命中 0 行一致


def test_set_progress_clamps_and_keeps_total(repo, doc):
    task = repo.create(doc.id, total=10)

    repo.set_progress(task.id, -3)
    assert repo.get(task.id).progress == 0.0

    repo.set_progress(task.id, 50)                         # 超过总量按总量收口
    assert repo.get(task.id).progress == 10.0

    repo.set_progress(task.id, 5, total=20)                # 同时改总量
    assert repo.get(task.id).progress == 5.0
    assert repo.get(task.id).total == 20.0

    repo.set_progress(task.id, 7)                          # 不传 total 就保持原总量
    assert repo.get(task.id).progress == 7.0
    assert repo.get(task.id).total == 20.0


def test_set_progress_on_missing_task_is_silent(repo):
    repo.set_progress(99999, 5)
    repo.set_progress(99999, 5, total=10)


# ── 查询 ────────────────────────────────────────────────────────────────

def test_list_recent_orders_newest_first_with_doc_title(repo, docs, doc):
    docs.set_title_zh(doc.id, "论文标题译文")
    ids = [repo.create(doc.id).id for _ in range(3)]
    global_id = repo.create(None, kind=KIND_MODEL_DOWNLOAD).id

    recent = repo.list_recent()
    assert [t.id for t in recent] == [global_id, *reversed(ids)]
    assert recent[0].doc_title == ""                       # 全局任务没有文档标题

    bound = recent[1]
    assert bound.doc_title == doc.title
    assert bound.doc_title_zh == "论文标题译文"

    assert [t.id for t in repo.list_recent(limit=2)] == [global_id, ids[-1]]
    assert repo.list_recent(limit=0) == []


def test_list_active_only_queued_and_running(repo, doc):
    queued = repo.create(doc.id)
    running = repo.create(doc.id)
    repo.set_status(running.id, STATUS_RUNNING)
    done = repo.create(doc.id)
    repo.set_status(done.id, STATUS_DONE)
    cancelled = repo.create(doc.id)
    repo.set_status(cancelled.id, STATUS_CANCELLED)

    assert [t.id for t in repo.list_active()] == [queued.id, running.id]

    repo.set_status(queued.id, STATUS_DONE)
    assert [t.id for t in repo.list_active()] == [running.id]


# ── 启动恢复 ────────────────────────────────────────────────────────────

def test_mark_interrupted_finishes_leftovers_only(repo, doc):
    queued = repo.create(doc.id)
    running = repo.create(doc.id)
    repo.set_status(running.id, STATUS_RUNNING)
    done = repo.create(doc.id)
    repo.set_status(done.id, STATUS_DONE)
    failed = repo.create(doc.id)
    repo.set_status(failed.id, STATUS_FAILED, error="x")

    assert repo.mark_interrupted() == 2

    interrupted_queued = repo.get(queued.id)
    assert interrupted_queued.status == STATUS_INTERRUPTED
    assert interrupted_queued.finished_at is not None
    assert interrupted_queued.started_at is None

    interrupted_running = repo.get(running.id)
    assert interrupted_running.status == STATUS_INTERRUPTED
    assert interrupted_running.started_at is not None       # 原来的开始时间保留
    assert interrupted_running.finished_at is not None

    assert repo.get(done.id).status == STATUS_DONE          # 收尾过的记录不动
    assert repo.get(failed.id).status == STATUS_FAILED
    assert repo.mark_interrupted() == 0                     # 幂等


def test_reopen_requeues_interrupted_and_failed(repo, doc):
    interrupted = repo.create(doc.id, total=10)
    repo.set_status(interrupted.id, STATUS_RUNNING)
    repo.set_progress(interrupted.id, 6)
    repo.set_status(interrupted.id, STATUS_INTERRUPTED)

    assert repo.reopen(interrupted.id) is True
    reopened = repo.get(interrupted.id)
    assert reopened.status == STATUS_QUEUED and reopened.is_active is True
    assert reopened.error == ""
    assert reopened.finished_at is None and reopened.started_at is None
    assert reopened.progress == 0.0                          # 新一轮从 0 开始
    assert reopened.total == 10.0                            # 总量不属于「残留状态」，保留

    failed = repo.create(doc.id)
    repo.set_status(failed.id, STATUS_FAILED, error="boom")
    assert repo.reopen(failed.id) is True
    assert repo.get(failed.id).status == STATUS_QUEUED


def test_reopen_refuses_other_states(repo, doc):
    done = repo.create(doc.id)
    repo.set_status(done.id, STATUS_DONE)
    assert repo.reopen(done.id) is False
    assert repo.get(done.id).status == STATUS_DONE

    queued = repo.create(doc.id)
    assert repo.reopen(queued.id) is False                   # 本来就在队列里

    assert repo.reopen(99999) is False                       # 不存在的任务


# ── 历史清理 ────────────────────────────────────────────────────────────

def test_prune_removes_only_old_finished_records(repo, lib, doc):
    old_done = repo.create(doc.id)
    repo.set_status(old_done.id, STATUS_DONE)
    _backdate(lib, old_done.id, finished_at=time.time() - 40 * DAY)

    old_failed = repo.create(doc.id)
    repo.set_status(old_failed.id, STATUS_FAILED, error="x")
    _backdate(lib, old_failed.id, finished_at=time.time() - 40 * DAY)

    fresh_done = repo.create(doc.id)
    repo.set_status(fresh_done.id, STATUS_DONE)

    old_cancelled = repo.create(doc.id)
    repo.set_status(old_cancelled.id, STATUS_CANCELLED)
    _backdate(lib, old_cancelled.id, finished_at=time.time() - 40 * DAY)

    old_interrupted = repo.create(doc.id)
    repo.set_status(old_interrupted.id, STATUS_INTERRUPTED)
    _backdate(lib, old_interrupted.id, finished_at=time.time() - 40 * DAY)

    old_queued = repo.create(doc.id)
    _backdate(lib, old_queued.id, started_at=time.time() - 40 * DAY)

    assert repo.prune(days=30) == 2                          # 只清 done/failed
    remaining = {t.id for t in repo.list_recent()}
    assert remaining == {
        fresh_done.id, old_cancelled.id, old_interrupted.id, old_queued.id
    }
    assert repo.prune(days=30) == 0


def test_prune_keeps_finished_records_without_timestamp(repo, lib, doc):
    """没有时间戳就判断不了年龄，宁可留着也不按 0 当「很久以前」删掉。"""
    task = repo.create(doc.id)
    with lib.transaction() as conn:
        conn.execute(
            "UPDATE tasks SET status = ?, started_at = NULL, finished_at = NULL WHERE id = ?",
            (STATUS_DONE, task.id),
        )

    assert repo.prune(days=0) == 0
    assert repo.get(task.id) is not None


def test_clear_finished_keeps_active_queue(repo, doc):
    for status in (STATUS_DONE, STATUS_FAILED, STATUS_CANCELLED, STATUS_INTERRUPTED):
        task = repo.create(doc.id)
        repo.set_status(task.id, status)

    queued = repo.create(doc.id)
    running = repo.create(doc.id)
    repo.set_status(running.id, STATUS_RUNNING)

    assert repo.clear_finished() == 4
    assert {t.id for t in repo.list_recent()} == {queued.id, running.id}
    assert repo.clear_finished() == 0


# ── 与文档表的联动 ──────────────────────────────────────────────────────

def test_hard_delete_of_document_cascades_tasks(repo, docs, lib, doc):
    assert lib.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    task = repo.create(doc.id)
    other = repo.create(None, kind=KIND_MODEL_DOWNLOAD)

    assert docs.purge(doc.id) is True

    assert repo.get(task.id) is None                        # 外键级联删掉
    assert repo.get(other.id) is not None                   # 全局任务不受影响


def test_soft_delete_keeps_task_history(repo, docs, doc):
    task = repo.create(doc.id)
    assert docs.soft_delete(doc.id) is True

    kept = repo.get(task.id)
    assert kept is not None
    assert kept.doc_title == doc.title                      # 回收站里的标题仍可展示


# ── 门面与依赖 ──────────────────────────────────────────────────────────

def test_library_exposes_cached_task_repository(lib):
    assert isinstance(lib.tasks, TaskRepository)
    assert lib.tasks is lib.tasks


def test_task_from_row_tolerates_minimal_dict():
    task = Task.from_row({"id": 7, "doc_id": None})

    assert task.id == 7 and task.doc_id is None
    assert task.kind == KIND_TRANSLATE and task.status == STATUS_QUEUED
    assert task.progress == 0.0 and task.total == 0.0
    assert task.ratio == 0.0 and task.payload == {}


def test_task_payload_survives_corrupt_json(repo, lib, doc):
    task = repo.create(doc.id)
    with lib.transaction() as conn:
        conn.execute("UPDATE tasks SET payload_json = ? WHERE id = ?", ("{not json", task.id))

    assert repo.get(task.id).payload == {}


def test_tasks_module_does_not_import_qt():
    """仓储层必须保持无 Qt 依赖（离屏 pytest 与后台进程都能直接用）。"""
    code = (
        "import sys\n"
        "import src.core.library.tasks as m\n"
        "assert 'PySide6' not in sys.modules, 'tasks 模块不应依赖 Qt'\n"
        "assert m.TaskRepository and m.ALL_STATUSES\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
