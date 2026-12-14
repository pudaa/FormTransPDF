"""文档仓储测试：导入去重、查询、状态、软删恢复、阅读进度、快照。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core.library.db import Library
from src.core.library.documents import DocumentRepository
from src.core.library.models import (
    STATUS_DONE,
    STATUS_NONE,
    STATUS_RUNNING,
    Document,
)


@pytest.fixture
def repo(tmp_path):
    lib = Library(tmp_path / "appdata")
    try:
        yield DocumentRepository(lib)
    finally:
        lib.close()


def _make_pdf(tmp_path, name="paper.pdf", content=b"%PDF-1.4 fake"):
    p = tmp_path / "src" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
    return p


def _fp(content_hash, bytes_hash=""):
    return lambda path: (content_hash, bytes_hash)


def test_import_creates_document_and_snapshot(repo, tmp_path):
    pdf = _make_pdf(tmp_path)
    doc, created = repo.import_file(
        pdf, fingerprint_fn=_fp("hash-1"), page_count_fn=lambda p: 12
    )

    assert created is True
    assert doc.id > 0 and len(doc.uid) == 8
    assert doc.title == "paper"
    assert doc.page_count == 12
    assert doc.status == STATUS_NONE
    assert doc.source_missing is False
    assert Path(doc.source_path) == pdf.resolve()

    snap = repo._lib.documents_dir / doc.uid / "info.json"
    assert snap.is_file()
    data = json.loads(snap.read_text(encoding="utf-8"))
    assert data["content_hash"] == "hash-1" and data["title"] == "paper"


def test_import_same_content_returns_existing(repo, tmp_path):
    pdf1 = _make_pdf(tmp_path, "a.pdf")
    pdf2 = _make_pdf(tmp_path, "b.pdf")

    first, created1 = repo.import_file(pdf1, fingerprint_fn=_fp("same"), page_count_fn=lambda p: 3)
    second, created2 = repo.import_file(pdf2, fingerprint_fn=_fp("same"), page_count_fn=lambda p: 3)

    assert created1 is True and created2 is False
    assert first.id == second.id
    assert repo.count() == 1          # 同一内容只有一条记录（旧实现会出两条）


def test_import_missing_file_raises(repo, tmp_path):
    with pytest.raises(FileNotFoundError):
        repo.import_file(tmp_path / "nope.pdf", fingerprint_fn=_fp("x"))


def test_import_does_not_copy_source(repo, tmp_path):
    pdf = _make_pdf(tmp_path)
    doc, _ = repo.import_file(pdf, fingerprint_fn=_fp("h"), page_count_fn=lambda p: 1)
    assert pdf.exists()                                   # 原文件仍在原处
    assert not (repo._lib.documents_dir / doc.uid / pdf.name).exists()  # 未复制


def test_title_falls_back_to_stem(repo, tmp_path):
    pdf = _make_pdf(tmp_path, "Situated Cognition 1989.pdf")
    doc, _ = repo.import_file(pdf, fingerprint_fn=_fp("h2"), page_count_fn=lambda p: 1)
    assert doc.title == "Situated Cognition 1989"


def test_list_filters_and_sort(repo, tmp_path):
    a, _ = repo.import_file(_make_pdf(tmp_path, "a.pdf"), fingerprint_fn=_fp("ha"), page_count_fn=lambda p: 1)
    b, _ = repo.import_file(_make_pdf(tmp_path, "b.pdf"), fingerprint_fn=_fp("hb"), page_count_fn=lambda p: 1)
    repo.set_status(b.id, STATUS_DONE)
    repo.set_starred(a.id, True)

    assert len(repo.list()) == 2
    assert [d.id for d in repo.list(status=STATUS_DONE)] == [b.id]
    assert [d.id for d in repo.list(starred=True)] == [a.id]
    assert [d.id for d in repo.list(query="b.pdf")] == [b.id]
    titles = [d.title for d in repo.list(sort="title")]
    assert titles == sorted(titles, key=str.lower)


def test_reading_progress_and_recent_sort(repo, tmp_path):
    a, _ = repo.import_file(_make_pdf(tmp_path, "a.pdf"), fingerprint_fn=_fp("ha"), page_count_fn=lambda p: 10)
    b, _ = repo.import_file(_make_pdf(tmp_path, "b.pdf"), fingerprint_fn=_fp("hb"), page_count_fn=lambda p: 10)

    repo.update_reading(a.id, 7)
    refreshed = repo.get(a.id)
    assert refreshed.last_page == 7
    assert refreshed.last_read_at is not None
    assert repo.list()[0].id == a.id          # 最近读过的排最前
    assert repo.list()[1].id == b.id


def test_translated_docs_sort_before_untranslated(repo, tmp_path):
    """批量导入未译论文后，已译文档不应被压到列表底部。"""
    a, _ = repo.import_file(_make_pdf(tmp_path, "a.pdf"), fingerprint_fn=_fp("ha"), page_count_fn=lambda p: 1)
    b, _ = repo.import_file(_make_pdf(tmp_path, "b.pdf"), fingerprint_fn=_fp("hb"), page_count_fn=lambda p: 1)
    repo.set_status(a.id, STATUS_DONE)

    ids = [d.id for d in repo.list()]
    assert ids.index(a.id) < ids.index(b.id)


def test_set_status_rejects_unknown(repo, tmp_path):
    doc, _ = repo.import_file(_make_pdf(tmp_path), fingerprint_fn=_fp("h"), page_count_fn=lambda p: 1)
    with pytest.raises(ValueError):
        repo.set_status(doc.id, "weird")


def test_soft_delete_restore_and_search_excludes_deleted(repo, tmp_path):
    doc, _ = repo.import_file(_make_pdf(tmp_path), fingerprint_fn=_fp("h"), page_count_fn=lambda p: 1)
    doc_dir = repo._lib.documents_dir / doc.uid
    assert doc_dir.is_dir()

    assert repo.soft_delete(doc.id) is True
    assert repo.get(doc.id) is None
    assert repo.get(doc.id, include_deleted=True).is_deleted
    assert (repo._lib.trash_dir / doc.uid).is_dir()
    assert repo.list() == []

    assert repo.restore(doc.id) is True
    assert repo.get(doc.id) is not None
    assert (repo._lib.documents_dir / doc.uid).is_dir()


def test_purge_removes_row_and_dir(repo, tmp_path):
    doc, _ = repo.import_file(_make_pdf(tmp_path), fingerprint_fn=_fp("h"), page_count_fn=lambda p: 1)
    repo.soft_delete(doc.id)
    assert repo.purge(doc.id) is True
    assert repo.get(doc.id, include_deleted=True) is None
    assert not (repo._lib.trash_dir / doc.uid).exists()


def test_deleted_content_can_be_reimported(repo, tmp_path):
    pdf = _make_pdf(tmp_path)
    doc, _ = repo.import_file(pdf, fingerprint_fn=_fp("dup"), page_count_fn=lambda p: 1)
    repo.soft_delete(doc.id)

    again, created = repo.import_file(pdf, fingerprint_fn=_fp("dup"), page_count_fn=lambda p: 1)
    assert created is True and again.id != doc.id


def test_refresh_source_state_marks_missing(repo, tmp_path):
    pdf = _make_pdf(tmp_path)
    doc, _ = repo.import_file(pdf, fingerprint_fn=_fp("h"), page_count_fn=lambda p: 1)
    pdf.unlink()
    assert repo.refresh_source_state(doc.id) is True
    assert repo.get(doc.id).source_missing is True


def test_add_reference_without_source(repo):
    doc, created = repo.add_reference(title="Legacy Paper", content_hash="lh", status=STATUS_DONE)
    assert created is True
    assert doc.source_missing is True
    assert repo.get(doc.id).status == STATUS_DONE


def test_from_row_roundtrip(repo, tmp_path):
    doc, _ = repo.import_file(_make_pdf(tmp_path), fingerprint_fn=_fp("h"), page_count_fn=lambda p: 5)
    again = repo.get(doc.id)
    assert isinstance(again, Document)
    assert again.uid == doc.uid and again.page_count == 5
