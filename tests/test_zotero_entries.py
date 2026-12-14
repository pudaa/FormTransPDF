"""按 Zotero 条目分组导入（v5）的集成测试。

用最小可用的假 Zotero 库验证：同一父条目下的「原文 PDF + 【译文】PDF」
只生成**一条文档**，译文登记成一个变体，而不是两条并列文档。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import fitz
import pytest

from src.core.library import db as library_db
from src.core.library import zotero


def _make_pdf(path: Path, text: str = "sample") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()


def _build_zotero(root: Path, entries: list[dict]) -> None:
    """entries: [{"parent_title", "parent_item", "attachments": [(key, title, filename)]}]"""
    root.mkdir(parents=True, exist_ok=True)
    db = root / "zotero.sqlite"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        """
        CREATE TABLE items(itemID INTEGER PRIMARY KEY, key TEXT, itemTypeID INTEGER);
        CREATE TABLE itemAttachments(itemID INTEGER, parentItemID INTEGER,
                                     contentType TEXT, path TEXT);
        CREATE TABLE itemData(itemID INTEGER, fieldID INTEGER, valueID INTEGER);
        CREATE TABLE itemDataValues(valueID INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE fields(fieldID INTEGER PRIMARY KEY, fieldName TEXT);
        CREATE TABLE creators(creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT);
        CREATE TABLE itemCreators(itemID INTEGER, creatorID INTEGER, orderIndex INTEGER);
        CREATE TABLE collections(collectionID INTEGER PRIMARY KEY, collectionName TEXT,
                                 parentCollectionID INTEGER);
        CREATE TABLE collectionItems(collectionID INTEGER, itemID INTEGER);
        CREATE TABLE tags(tagID INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE itemTags(itemID INTEGER, tagID INTEGER);
        """
    )
    conn.execute("INSERT INTO fields(fieldID, fieldName) VALUES(1, 'title')")
    conn.execute("INSERT INTO fields(fieldID, fieldName) VALUES(2, 'date')")
    next_item = 1
    next_value = 1
    for entry in entries:
        parent = int(entry["parent_item"])
        conn.execute("INSERT INTO items(itemID, key, itemTypeID) VALUES(?,?,2)", (parent, f"PARENT{parent}"))
        conn.execute(
            "INSERT INTO itemDataValues(valueID, value) VALUES(?,?)",
            (next_value, entry["parent_title"]),
        )
        conn.execute(
            "INSERT INTO itemData(itemID, fieldID, valueID) VALUES(?,1,?)", (parent, next_value)
        )
        next_value += 1
        for key, title, filename in entry["attachments"]:
            att = next_item + 1000
            next_item += 1
            conn.execute("INSERT INTO items(itemID, key, itemTypeID) VALUES(?,?,3)", (att, key))
            conn.execute(
                "INSERT INTO itemAttachments(itemID, parentItemID, contentType, path)"
                " VALUES(?,?,'application/pdf',?)",
                (att, parent, f"storage:{filename}"),
            )
            conn.execute(
                "INSERT INTO itemDataValues(valueID, value) VALUES(?,?)", (next_value, title)
            )
            conn.execute(
                "INSERT INTO itemData(itemID, fieldID, valueID) VALUES(?,1,?)", (att, next_value)
            )
            next_value += 1
            _make_pdf(root / "storage" / key / filename, title)
    conn.commit()
    conn.close()


@pytest.fixture
def zotero_dir(tmp_path):
    root = tmp_path / "zotero"
    _build_zotero(
        root,
        [
            {
                "parent_item": 1,
                "parent_title": "The Role of Tutoring in Problem Solving",
                "attachments": [
                    ("KEYAAA", "PDF", "Wood 等 - 1976 - The Role of Tutoring.pdf"),
                    ("KEYBBB", "The Role of Tutoring 【译文】", "The Role of Tutoring 【译文】.pdf"),
                ],
            },
            {
                "parent_item": 2,
                "parent_title": "Solo Paper",
                "attachments": [("KEYCCC", "PDF", "Solo Paper.pdf")],
            },
        ],
    )
    return root


def test_import_groups_entry_and_registers_variant(tmp_path, zotero_dir):
    lib = library_db.Library(tmp_path / "library")
    try:
        report = zotero.import_from_zotero(lib, zotero_dir)
        assert report.imported == 2, "一个条目只能生成一条文档"
        docs = {d.title: d for d in lib.documents.list(limit=50)}
        assert "The Role of Tutoring in Problem Solving" in docs
        entry = docs["The Role of Tutoring in Problem Solving"]
        variants = lib.documents.list_variants(entry.id)
        assert len(variants) == 1
        assert variants[0]["kind"] == "translation"
        assert "译文" in variants[0]["label"]
        assert variants[0]["path"].endswith("【译文】.pdf")
        # 只有原文的那条没有变体
        solo = docs["Solo Paper"]
        assert lib.documents.list_variants(solo.id) == []
        assert lib.documents.count() == 2
    finally:
        lib.close()


def test_collapse_merges_existing_duplicates(tmp_path, zotero_dir):
    """模拟旧库：两个附件都被当成独立文档导入 → 升级时应合并成一条。"""
    lib = library_db.Library(tmp_path / "library")
    try:
        for key, title in (
            ("KEYAAA", "The Role of Tutoring in Problem Solving"),
            ("KEYBBB", "The Role of Tutoring 【译文】"),
        ):
            lib.documents.add_reference(
                title=title,
                source_path=str(zotero_dir / "storage" / key / f"{title}.pdf"),
                status="done",
            )
        assert lib.documents.count() == 2
        report = zotero.collapse_translation_duplicates(lib, zotero_dir)
        assert report["merged"] == 1
        assert lib.documents.count() == 1
        kept = lib.documents.list(limit=10)[0]
        assert "【译文】" not in kept.title
        assert len(lib.documents.list_variants(kept.id)) == 1
    finally:
        lib.close()
