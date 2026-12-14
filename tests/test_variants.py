"""schema v5：一个条目 = 一条文档，译文作为变体。

背景（老大反馈）：Zotero 是「父条目 + 子附件」模型，译文是同一父条目下的另一个附件。
旧实现把每个 PDF 附件拍平成独立文档，书架上同一篇论文出现 2~3 行（原文 / 【译文】），
还能对译文再翻译 —— 查找更混乱。
"""

from __future__ import annotations

import pytest

from src.core.library import db as library_db
from src.core.library import zotero


@pytest.fixture
def lib(tmp_path):
    library = library_db.Library(tmp_path / "library")
    yield library
    library.close()


def test_schema_v5_has_variants_table(lib):
    assert library_db.SCHEMA_VERSION >= 5
    assert library_db.schema_version(lib.conn) == library_db.SCHEMA_VERSION
    tables = {
        row["name"]
        for row in lib.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "document_variants" in tables


def test_variants_roundtrip_and_count(lib):
    doc, _ = lib.documents.add_reference(title="Paper")
    assert lib.documents.add_variant(
        doc.id, kind="translation", label="译文", path="/tmp/a.pdf"
    )
    # 同路径重复登记不产生第二行
    assert not lib.documents.add_variant(
        doc.id, kind="translation", label="译文2", path="/tmp/a.pdf"
    )
    assert lib.documents.add_variant(
        doc.id, kind="translation", label="zzz 译文", path="/tmp/b.pdf"
    )
    variants = lib.documents.list_variants(doc.id)
    # 顺序按 label 排（给人看的顺序），这里只断言集合与数量
    assert {v["path"] for v in variants} == {"/tmp/a.pdf", "/tmp/b.pdf"}
    assert len(variants) == 2
    assert lib.documents.has_translation_variant(doc.id)
    # list() 带回 variant_count，书架据此显示「已译」
    listed = lib.documents.list(limit=10)[0]
    assert listed.variant_count == 2


def test_counts_and_lists_ignore_soft_deleted_duplicates(lib):
    keep, _ = lib.documents.add_reference(title="Keep")
    dup, _ = lib.documents.add_reference(title="Keep 【译文】")
    lib.documents.soft_delete(dup.id)
    titles = [d.title for d in lib.documents.list(limit=10)]
    assert titles == ["Keep"]
    assert lib.documents.count() == 1
    assert lib.documents.get(keep.id) is not None


def test_plan_entry_prefers_original_over_translation():
    attachments = {
        "AAA": {"parent": 1, "title": "PDF", "translated": False},
        "BBB": {"parent": 1, "title": "某文 【译文】", "translated": True},
    }
    primary, others = zotero.plan_entry(["BBB", "AAA"], attachments)
    assert primary == "AAA"
    assert others == ["BBB"]


def test_plan_entry_without_titles_still_returns_primary():
    primary, others = zotero.plan_entry(["K1", "K2"], {})
    assert primary in {"K1", "K2"}
    assert len(others) == 1


def test_collapse_tolerates_missing_zotero(tmp_path):
    library = library_db.Library(tmp_path / "library")
    try:
        doc, _ = library.documents.add_reference(title="Solo")
        report = zotero.collapse_translation_duplicates(
            library, tmp_path / "no-zotero"
        )
        assert report == {"groups": 0, "merged": 0, "variants": 0}
        assert library.documents.count() == 1
        assert library.documents.list_variants(doc.id) == []
    finally:
        library.close()
