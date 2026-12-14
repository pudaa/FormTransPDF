"""文档库元数据与标题译文的测试（schema v2 / 回填 / 标题翻译 / 封面缓存）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from src.core.library import db as library_db
from src.core.library import covers, titles, zotero


@pytest.fixture
def lib(tmp_path):
    library = library_db.Library(tmp_path / "library")
    yield library
    library.close()


def _add_doc(lib, path: Path, *, title: str, status: str = "none") -> int:
    """按「原始文件名当标题」的方式登记（模拟老数据）。"""
    doc, _ = lib.documents.add_reference(
        title=title,
        source_path=str(path),
        source_name=path.name,
        status=status,
    )
    return doc.id


def test_schema_v2_has_title_columns(lib):
    """标题译文列从 v2 起存在（版本号断言跟随 SCHEMA_VERSION，避免每升一级就改测试）。"""
    assert library_db.SCHEMA_VERSION >= 2
    cols = {row["name"] for row in lib.conn.execute("PRAGMA table_info(documents)")}
    assert {"title_zh", "title_zh_source"} <= cols
    assert library_db.schema_version(lib.conn) == library_db.SCHEMA_VERSION


def test_upgrade_from_v1_keeps_data(tmp_path):
    """老库（v1）升级到 v2：数据不丢，新列默认空串。"""
    path = tmp_path / "legacy" / library_db.DB_FILENAME
    conn = library_db.connect(path)
    with library_db.transaction(conn):
        for stmt in library_db._SCHEMA_V1:
            conn.execute(stmt)
        conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO documents(uid, title, created_at, updated_at)"
        " VALUES('u1', '旧标题', 1.0, 1.0)"
    )
    conn.close()

    upgraded = library_db.Library(tmp_path / "legacy")
    try:
        assert library_db.schema_version(upgraded.conn) == library_db.SCHEMA_VERSION
        doc = upgraded.documents.get(1)
        assert doc is not None and doc.title == "旧标题"
        assert doc.title_zh == "" and doc.title_zh_source == ""
    finally:
        upgraded.close()


def test_set_title_zh_roundtrip_and_clear(lib):
    doc, _ = lib.documents.add_reference(title="Assistance Dilemma")
    lib.documents.set_title_zh(doc.id, "援助困境", source="engine")
    refreshed = lib.documents.get(doc.id)
    assert refreshed.title_zh == "援助困境"
    assert refreshed.title_zh_source == "engine"

    lib.documents.set_title_zh(doc.id, "")
    cleared = lib.documents.get(doc.id)
    assert cleared.title_zh == "" and cleared.title_zh_source == ""


def test_update_bibliographic_is_idempotent(lib):
    doc, _ = lib.documents.add_reference(title="Koedinger - 2007 - Assistance Dilemma")
    assert lib.documents.update_bibliographic(
        doc.id, title="Assistance Dilemma", authors="Koedinger", year=2007
    )
    # 第二次同样内容 → 不写库
    assert not lib.documents.update_bibliographic(
        doc.id, title="Assistance Dilemma", authors="Koedinger", year=2007
    )


def test_backfill_normalizes_filename_titles(tmp_path, lib):
    """没有 Zotero 数据库时，也要把整串文件名拆成「标题/作者/年份」。"""
    data = tmp_path / "ZoteroData"
    pdf = data / "storage" / "AAAA" / "Wood 等 - 1976 - The Role of Tutoring.pdf"
    pdf.parent.mkdir(parents=True)
    pdf.write_bytes(b"%PDF-1.4 fake")
    doc_id = _add_doc(lib, pdf, title=pdf.stem)

    updated = zotero.backfill_metadata(lib, data)
    assert updated >= 1
    doc = lib.documents.get(doc_id)
    assert doc.title == "The Role of Tutoring"
    assert doc.authors == "Wood"
    assert doc.year == 1976


def test_titles_pending_and_translate(lib):
    english, _ = lib.documents.add_reference(title="Situated Cognition")
    chinese, _ = lib.documents.add_reference(title="教育公平研究")

    pending = [d.id for d in titles.pending_titles(lib, limit=10)]
    assert english.id in pending
    assert chinese.id not in pending           # 中文标题不需要译

    count = titles.translate_titles(lib, lambda text: f"译文：{text}", limit=10)
    assert count == 1
    assert lib.documents.get(english.id).title_zh == "译文：Situated Cognition"

    # 已经译过的不再进队列
    assert english.id not in [d.id for d in titles.pending_titles(lib, limit=10)]


def test_pending_titles_only_translated(lib):
    """done_only 策略：只挑已有译文的文档补标题，不替整库花额度。"""
    # add_reference 的 status 默认就是 done（迁移旧结果用），未译的要显式传 none
    done, _ = lib.documents.add_reference(title="Done Paper")
    untouched, _ = lib.documents.add_reference(title="Untranslated Paper", status="none")
    ids = [d.id for d in titles.pending_titles(lib, limit=10, only_translated=True)]
    assert done.id in ids
    assert untouched.id not in ids
    # 不传 only_translated 时两篇都在队列里
    all_ids = [d.id for d in titles.pending_titles(lib, limit=10)]
    assert {done.id, untouched.id} <= set(all_ids)


def test_translate_titles_survives_failures(lib):
    """单条翻译抛异常只跳过这一条，不影响后续（引擎未就绪时就是这种路径）。"""
    first, _ = lib.documents.add_reference(title="First Paper")
    second, _ = lib.documents.add_reference(title="Second Paper")

    def flaky(text: str) -> str:
        if "First" in text:
            raise RuntimeError("engine not ready")
        return f"译文：{text}"

    count = titles.translate_titles(lib, flaky, limit=10)
    assert count == 1
    assert lib.documents.get(second.id).title_zh.endswith("Second Paper")


def test_schema_v3_fields_and_chain_upgrade(tmp_path):
    """v1 老库直接升到最新版（逐级跑），新列存在且默认空串。"""
    path = tmp_path / "legacy" / library_db.DB_FILENAME
    conn = library_db.connect(path)
    with library_db.transaction(conn):
        for stmt in library_db._SCHEMA_V1:
            conn.execute(stmt)
        conn.execute("PRAGMA user_version = 1")
    conn.execute(
        "INSERT INTO documents(uid, title, created_at, updated_at)"
        " VALUES('u1', '旧标题', 1.0, 1.0)"
    )
    conn.close()

    lib2 = library_db.Library(tmp_path / "legacy")
    try:
        assert library_db.SCHEMA_VERSION >= 3
        assert library_db.schema_version(lib2.conn) == library_db.SCHEMA_VERSION
        cols = {r["name"] for r in lib2.conn.execute("PRAGMA table_info(documents)")}
        assert {"publication", "doi", "abstract_note", "pages_range"} <= cols
        doc = lib2.documents.get(1)
        assert doc is not None and doc.title == "旧标题"
        assert doc.publication == "" and doc.doi == ""
        assert doc.abstract_note == "" and doc.pages_range == ""
    finally:
        lib2.close()


def test_update_bibliographic_v3_fields(lib):
    """期刊 / DOI / 摘要 / 期刊页码 能写入并幂等。"""
    doc, _ = lib.documents.add_reference(title="Situated Cognition")
    assert lib.documents.update_bibliographic(
        doc.id,
        publication="Educational Researcher",
        doi="10.3102/0013189X018001032",
        abstract_note="A theory of situated cognition.",
        pages_range="32-42",
    )
    refreshed = lib.documents.get(doc.id)
    assert refreshed.publication == "Educational Researcher"
    assert refreshed.doi == "10.3102/0013189X018001032"
    assert refreshed.abstract_note.startswith("A theory")
    assert refreshed.pages_range == "32-42"
    # 同内容再写一次不应更新（幂等）
    assert not lib.documents.update_bibliographic(
        doc.id,
        publication="Educational Researcher",
        doi="10.3102/0013189X018001032",
        abstract_note="A theory of situated cognition.",
        pages_range="32-42",
    )


def test_merge_meta_carries_v3_fields():
    """Zotero 元数据里的出处/DOI/摘要/页码要透传进合并结果。"""
    base = {"title": "Paper", "authors": "", "year": None, "title_zh": ""}
    extra = {
        "title": "Paper",
        "publication": "现代远距离教育",
        "doi": "10.13927/j.cnki.yuan.20250319.001",
        "abstract_note": "摘要正文",
        "pages_range": "1-18",
    }
    merged = zotero._merge_meta(base, extra)
    assert merged["publication"] == "现代远距离教育"
    assert merged["doi"].startswith("10.13927/")
    assert merged["abstract_note"] == "摘要正文"
    assert merged["pages_range"] == "1-18"


def test_cover_renders_first_page(tmp_path, lib):
    """封面：PDF 首页渲染成 PNG 缓存；源文件缺失时安全返回 False。"""
    fitz = pytest.importorskip("fitz")
    pdf = tmp_path / "paper.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 100), "Hello cover")
    doc.save(str(pdf))
    doc.close()

    dest = covers.cover_path(lib, "abc12345")
    assert covers.ensure_cover(pdf, dest) is True
    assert dest.is_file() and dest.stat().st_size > 0
    # 第二次走缓存，不再渲染
    assert covers.ensure_cover(pdf, dest) is True
    # 源文件不存在 → 不炸，返回 False
    assert covers.ensure_cover(tmp_path / "missing.pdf", dest.parent / "other.png") is False
