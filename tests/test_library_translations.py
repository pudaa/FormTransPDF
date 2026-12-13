"""译文产物与阅读会话仓储测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.library.db import Library
from src.core.library.documents import DocumentRepository
from src.core.library.session import OpenTab, SessionRepository
from src.core.library.translations import TranslationRepository


@pytest.fixture
def env(tmp_path):
    lib = Library(tmp_path / "appdata")
    docs = DocumentRepository(lib)
    pdf = tmp_path / "p.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    doc, _ = docs.import_file(pdf, fingerprint_fn=lambda p: ("h1", ""), page_count_fn=lambda p: 4)
    try:
        yield lib, docs, TranslationRepository(lib), SessionRepository(lib), doc
    finally:
        lib.close()


def test_upsert_same_variant_updates_not_duplicates(env):
    lib, docs, trans, session, doc = env
    first = trans.upsert(doc.id, translator="local", model="hy-mt3")
    second = trans.upsert(doc.id, translator="local", model="hy-mt3", status="failed", error="boom")
    assert first.id == second.id
    assert len(trans.list_for_doc(doc.id)) == 1
    assert trans.list_for_doc(doc.id)[0].status == "failed"


def test_different_variants_are_kept(env):
    """换引擎/换模型重译时保留旧产物（老大的决策）。"""
    lib, docs, trans, session, doc = env
    trans.upsert(doc.id, translator="local", model="hy-mt3")
    trans.upsert(doc.id, translator="openai", model="gpt-4o-mini")
    assert len(trans.list_for_doc(doc.id)) == 2


def test_latest_prefers_done(env):
    lib, docs, trans, session, doc = env
    trans.upsert(doc.id, translator="a", model="m1", status="failed")
    done = trans.upsert(doc.id, translator="b", model="m2", status="done")
    assert trans.latest(doc.id).id == done.id


def test_scan_artifacts_finds_files_in_doc_dir(env):
    lib, docs, trans, session, doc = env
    d = lib.document_dir(doc.uid)
    (d / "paper.zh.dual.pdf").write_bytes(b"x")
    (d / "paper.zh.mono.pdf").write_bytes(b"y")
    (d / "paper.zh.glossary.csv").write_text("a,b", encoding="utf-8")
    (d / "deadbeef.rough.json").write_text("{}", encoding="utf-8")

    found = trans.scan_artifacts(doc.id)
    assert set(found) == {"dual", "mono", "glossary", "rough"}
    assert found["dual"].name.endswith(".dual.pdf")
    assert trans.has_translation(doc.id) is True


def test_scan_artifacts_empty_for_plain_doc(env):
    lib, docs, trans, session, doc = env
    assert trans.scan_artifacts(doc.id) == {}
    assert trans.has_translation(doc.id) is False


def test_delete_for_doc_clears_rows(env):
    lib, docs, trans, session, doc = env
    trans.upsert(doc.id, translator="a")
    trans.delete_for_doc(doc.id)
    assert trans.list_for_doc(doc.id) == []


def test_session_tabs_roundtrip(env):
    lib, docs, trans, session, doc = env
    session.save_tabs([OpenTab(idx=0, doc_id=doc.id, view="result", page=12)])
    tabs = session.load_tabs()
    assert len(tabs) == 1
    assert tabs[0].doc_id == doc.id and tabs[0].view == "result" and tabs[0].page == 12

    session.update_page(doc.id, 20)
    assert session.load_tabs()[0].page == 20

    session.clear()
    assert session.load_tabs() == []
