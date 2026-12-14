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


def test_parse_metadata_year(fake_zotero):
    pdf = next(iter(zotero.iter_pdf_files(fake_zotero)))
    meta = zotero.parse_metadata(pdf)
    assert " - " in meta["title"]
    assert meta["year"] in (2007, 1989)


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
