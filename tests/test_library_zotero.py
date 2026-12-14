"""Zotero 探测与批量登记测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.core.library import Library
from src.core.library import zotero


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """conftest 全局禁用了 Zotero 导入，本文件要显式打开。"""
    monkeypatch.delenv(zotero.DISABLE_ENV, raising=False)
    monkeypatch.delenv(zotero.DIR_ENV, raising=False)


def _make_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4 fake")
    return path


@pytest.fixture
def fake_zotero(tmp_path, monkeypatch):
    """造一个假 Zotero：prefs.js 指向自定义数据目录（模拟老大的 D:/AppData/ZoteroData）。"""
    appdata = tmp_path / "Roaming"
    data = tmp_path / "ZoteroData"
    _make_pdf(data / "storage" / "AAAA1111" / "Koedinger - 2007 - Assistance Dilemma.pdf")
    _make_pdf(data / "storage" / "BBBB2222" / "Brown - 1989 - Situated Cognition.pdf")

    prefs_dir = appdata / "Zotero" / "Zotero" / "Profiles" / "abc123.default"
    prefs_dir.mkdir(parents=True)
    value = json.dumps(str(data))   # json.dumps 会把反斜杠转义成 \，与 prefs.js 等价
    (prefs_dir / "prefs.js").write_text(
        f'user_pref("extensions.zotero.dataDir", {value});\n', encoding="utf-8"
    )
    monkeypatch.setenv("APPDATA", str(appdata))
    return data


def test_find_data_dir_from_prefs(fake_zotero):
    found = zotero.find_data_dir()
    assert found == fake_zotero
    assert (found / "storage").is_dir()


def test_find_data_dir_missing_returns_none(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "empty"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "nohome"))
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    assert zotero.find_data_dir() is None


def test_env_override_wins(fake_zotero, tmp_path, monkeypatch):
    other = tmp_path / "Other"
    (other / "storage").mkdir(parents=True)
    monkeypatch.setenv(zotero.DIR_ENV, str(other))
    assert zotero.find_data_dir() == other


def test_parse_metadata_splits_author_year_title(fake_zotero):
    """「作者 - 年份 - 标题」要拆开：书名不再带前两段（书架只显示真标题）。"""
    pdf = next(iter(zotero.iter_pdf_files(fake_zotero)))
    meta = zotero.parse_metadata(pdf)
    assert meta["year"] in (2007, 1989)
    assert " - " not in meta["title"]
    assert meta["title"] in ("Assistance Dilemma", "Situated Cognition")
    assert meta["authors"] in ("Koedinger", "Brown")
    assert meta["title_zh"] == ""      # 英文标题没有现成译文


def test_parse_metadata_chinese_title_needs_no_translation(tmp_path):
    """中文文件名：主标题本身就是中文，title_zh 必须留空（否则书架重复显示）。"""
    pdf = _make_pdf(tmp_path / "storage" / "CCCC" / "蔡世钦 - 2025 - 初高中英语词汇教学衔接策略研究.pdf")
    meta = zotero.parse_metadata(pdf)
    assert meta["title"] == "初高中英语词汇教学衔接策略研究"
    assert meta["authors"] == "蔡世钦"
    assert meta["year"] == 2025
    assert meta["title_zh"] == ""


def test_merge_meta_reuses_zotero_chinese_title():
    """Zotero 条目里已有中文标题 → 直接当标题译文复用，并清掉网站后缀。"""
    base = {"title": "Assistance Dilemma", "authors": "", "year": None, "title_zh": ""}
    extra = {"title": "援助困境 - 中国知网", "authors": "K. Koedinger", "year": 2007}
    merged = zotero._merge_meta(base, extra)
    assert merged["title"] == "Assistance Dilemma"        # 英文标题保留为主键
    assert merged["title_zh"] == "援助困境"                # 中文标题复用为译文
    assert merged["authors"] == "K. Koedinger"
    assert merged["year"] == 2007


def test_merge_meta_chinese_paper_prefers_zotero_title():
    """主标题本来就是中文：用 Zotero 的规范标题当主标题，title_zh 仍留空。"""
    base = {"title": "教育公平研究", "authors": "", "year": None, "title_zh": ""}
    extra = {"title": "教育公平研究 - 知网", "authors": "", "year": 2023}
    merged = zotero._merge_meta(base, extra)
    assert merged["title"] == "教育公平研究"
    assert merged["title_zh"] == ""


def test_load_zotero_metadata_without_db_returns_empty(tmp_path):
    assert zotero.load_zotero_metadata(tmp_path) == {}


def test_import_from_zotero_is_idempotent(fake_zotero):
    with Library(fake_zotero.parent / "lib") as lib:
        first = zotero.import_from_zotero(lib)
        assert first.found == 2 and first.imported == 2 and first.skipped == 0
        assert lib.documents.count() == 2

        second = zotero.import_from_zotero(lib)
        assert second.imported == 0 and second.skipped == 2
        assert lib.documents.count() == 2


def test_import_once_marks_and_skips(fake_zotero):
    with Library(fake_zotero.parent / "lib") as lib:
        report = zotero.import_once(lib)
        assert report is not None and report.imported == 2
        assert lib.conn.execute(
            "SELECT 1 FROM app_meta WHERE key = ?", (zotero.MARKER_KEY,)
        ).fetchone() is not None

        assert zotero.import_once(lib) is None
        assert lib.documents.count() == 2


def test_import_once_respects_disable_flag(fake_zotero, monkeypatch):
    monkeypatch.setenv(zotero.DISABLE_ENV, "1")
    with Library(fake_zotero.parent / "lib") as lib:
        assert zotero.import_once(lib) is None
        assert lib.documents.count() == 0


def test_relink_missing_sources_by_filename(fake_zotero):
    """Zotero 搬家后旧记录路径失效，但文件名对得上时应能自动重新关联。"""
    with Library(fake_zotero.parent / "lib") as lib:
        doc, _ = lib.documents.add_reference(
            title="Brown - 1989 - Situated Cognition",
            source_path="C:/Users/someone/Zotero/storage/OLD/Brown - 1989 - Situated Cognition.pdf",
            source_name="Brown - 1989 - Situated Cognition.pdf",
            status="done",
        )
        assert lib.documents.get(doc.id).source_missing is True

        relinked = zotero.relink_missing_sources(lib, fake_zotero)
        assert relinked == 1
        refreshed = lib.documents.get(doc.id)
        assert refreshed.source_missing is False
        assert refreshed.source_path.endswith("Brown - 1989 - Situated Cognition.pdf")
        assert str(fake_zotero) in refreshed.source_path


def test_relink_matches_zotero_renamed_file(fake_zotero):
    """Zotero 入库会重命名成「作者 - 年份 - 标题」，应按归一化标题模糊匹配。"""
    with Library(fake_zotero.parent / "lib") as lib:
        doc, _ = lib.documents.add_reference(
            title="Situated Cognition",
            source_path="C:/gone/Situated Cognition.pdf",
            source_name="Situated Cognition.pdf",
        )
        assert zotero.relink_missing_sources(lib, fake_zotero) == 1
        refreshed = lib.documents.get(doc.id)
        assert refreshed.source_missing is False
        assert "Brown - 1989 - Situated Cognition.pdf" in refreshed.source_path


def test_relink_ignores_our_own_outputs(fake_zotero):
    """不能把 .zh.dual.pdf 这类我们自己的产物当成源文件。"""
    (fake_zotero / "storage" / "CCCC3333").mkdir(parents=True)
    _make_pdf(
        fake_zotero / "storage" / "CCCC3333" / "Situated Cognition.zh.dual.pdf"
    )
    with Library(fake_zotero.parent / "lib") as lib:
        doc, _ = lib.documents.add_reference(
            title="Situated Cognition",
            source_path="C:/gone/Situated Cognition.pdf",
            source_name="Situated Cognition.pdf",
        )
        zotero.relink_missing_sources(lib, fake_zotero)
        refreshed = lib.documents.get(doc.id)
        assert refreshed.source_missing is False
        assert ".zh." not in refreshed.source_path


def test_relink_skips_unmatched(fake_zotero):
    with Library(fake_zotero.parent / "lib") as lib:
        doc, _ = lib.documents.add_reference(
            title="Unknown",
            source_path="C:/gone/unknown.pdf",
            source_name="unknown.pdf",
        )
        assert zotero.relink_missing_sources(lib, fake_zotero) == 0
        assert lib.documents.get(doc.id).source_missing is True


def test_zotero_doc_gets_fingerprint_on_open(fake_zotero, tmp_path):
    """Zotero 登记的文档没有指纹；真正打开时按路径认领并补指纹，不能产生第二条。"""
    with Library(fake_zotero.parent / "lib") as lib:
        zotero.import_from_zotero(lib)
        pdf = next(iter(zotero.iter_pdf_files(fake_zotero)))

        doc, created = lib.documents.import_file(
            pdf, fingerprint_fn=lambda p: ("hash-z", "bytes-z"), page_count_fn=lambda p: 9
        )
        assert created is False
        assert lib.documents.count() == 2
        refreshed = lib.documents.get(doc.id)
        assert refreshed.content_hash == "hash-z"
        assert refreshed.page_count == 9
