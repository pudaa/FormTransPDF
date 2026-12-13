"""旧数据迁移与重建测试。"""

from __future__ import annotations

import json

import pytest

from src.core.library.db import Library
from src.core.library.migrate import MARKER_KEY, import_legacy_output, migrate_once
from src.core.library.rebuild import rebuild_from_disk
from src.core.library.documents import SNAPSHOT_NAME


@pytest.fixture
def lib(tmp_path):
    library = Library(tmp_path / "appdata")
    try:
        yield library
    finally:
        library.close()


def _write(path, content=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


def test_imports_grouped_results(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "Paper A.zh.dual.pdf")
    _write(out / "Paper A.zh.mono.pdf")
    _write(out / "Paper A.zh.glossary.csv")
    (out / "Paper A.zh.srcinfo.json").write_text(json.dumps({
        "source_hash": "hash-a", "source_bytes_hash": "bytes-a",
        "source_name": "Paper A.pdf", "source_path": str(tmp_path / "Paper A.pdf"),
    }), encoding="utf-8")

    report = import_legacy_output(lib, out)

    assert report.groups == 1
    assert report.imported == 1
    assert report.files_moved == 4
    assert report.without_sidecar == 0

    doc = lib.documents.list()[0]
    assert doc.title == "Paper A"
    assert doc.content_hash == "hash-a"
    assert doc.status == "done"
    artifacts = lib.translations.scan_artifacts(doc.id)
    assert {"dual", "mono", "glossary"} <= set(artifacts)


def test_migration_is_idempotent(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "P.zh.dual.pdf")
    (out / "P.zh.srcinfo.json").write_text(json.dumps({"source_hash": "h"}), encoding="utf-8")

    first = import_legacy_output(lib, out)
    assert first.imported == 1

    # 再跑一次（目录已空）不应报错、不应重复导入
    second = import_legacy_output(lib, out)
    assert second.groups == 0
    assert lib.documents.count() == 1


def test_group_without_sidecar_is_flagged(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "No Sidecar.zh.dual.pdf")
    report = import_legacy_output(lib, out)
    assert report.without_sidecar == 1
    doc = lib.documents.list()[0]
    assert doc.content_hash == ""
    assert doc.status == "done"


def test_no_watermark_suffix_is_stripped(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "Brown.no_watermark.zh.dual.pdf")
    _write(out / "Brown.no_watermark.zh.mono.pdf")
    report = import_legacy_output(lib, out)
    assert report.groups == 1
    assert lib.documents.list()[0].title == "Brown"


def test_unknown_files_stay_as_leftovers(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "notes.txt")
    _write(out / "P.zh.dual.pdf")
    report = import_legacy_output(lib, out)
    assert "notes.txt" in report.leftovers
    assert (out / "notes.txt").exists()      # 未识别文件不动


def test_rough_cache_is_moved_into_doc_dir(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "P.zh.dual.pdf")
    (out / "P.zh.srcinfo.json").write_text(json.dumps({"source_hash": "abcdef0123456789"}), encoding="utf-8")
    _write(out / "rough_cache" / "abcdef0123456789aabbccddeeff0011.rough.json", b"{}")

    report = import_legacy_output(lib, out)

    assert report.rough_moved == 1
    doc = lib.documents.list()[0]
    assert (lib.documents_dir / doc.uid / "abcdef0123456789aabbccddeeff0011.rough.json").is_file()


def test_missing_dir_returns_error(lib, tmp_path):
    report = import_legacy_output(lib, tmp_path / "nope")
    assert not report.ok


def test_migrate_once_marks_and_skips_second_run(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "P.zh.dual.pdf")
    (out / "P.zh.srcinfo.json").write_text(json.dumps({"source_hash": "hh"}), encoding="utf-8")

    first = migrate_once(lib, out)
    assert first is not None and first.imported == 1
    marker = lib.conn.execute(
        "SELECT value FROM app_meta WHERE key = ?", (MARKER_KEY,)
    ).fetchone()
    assert marker is not None

    second = migrate_once(lib, out)
    assert second is None
    assert lib.documents.count() == 1


def test_migrate_once_without_marker_when_empty(lib, tmp_path):
    out = tmp_path / "output"
    out.mkdir()
    report = migrate_once(lib, out)
    assert report is not None and report.groups == 0
    assert lib.conn.execute(
        "SELECT 1 FROM app_meta WHERE key = ?", (MARKER_KEY,)
    ).fetchone() is None


def test_migrate_once_no_marker_on_error(lib, tmp_path):
    report = migrate_once(lib, tmp_path / "missing")
    assert report is not None and not report.ok
    assert lib.conn.execute(
        "SELECT 1 FROM app_meta WHERE key = ?", (MARKER_KEY,)
    ).fetchone() is None


def test_rebuild_from_disk_restores_rows(lib, tmp_path):
    out = tmp_path / "output"
    _write(out / "P.zh.dual.pdf")
    (out / "P.zh.srcinfo.json").write_text(json.dumps({"source_hash": "hh", "source_name": "P.pdf"}), encoding="utf-8")
    import_legacy_output(lib, out)
    doc = lib.documents.list()[0]

    # 模拟 DB 丢失：清空 documents 表（目录与 info.json 仍在）
    with lib.transaction() as conn:
        conn.execute("DELETE FROM documents")
    assert lib.documents.count() == 0

    added = rebuild_from_disk(lib)
    assert added == 1
    restored = lib.documents.get_by_uid(doc.uid)
    assert restored is not None
    assert restored.content_hash == "hh"
    assert (lib.documents_dir / doc.uid / SNAPSHOT_NAME).is_file()
