"""文档库底座测试：建表、版本、事务、目录布局。"""

from __future__ import annotations

import sqlite3

import pytest

from src.core.library import db as libdb
from src.core.library.db import Library, initialize, schema_version, transaction


def test_initialize_creates_schema_and_sets_version(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    assert schema_version(conn) == 0

    assert initialize(conn) == libdb.SCHEMA_VERSION
    assert schema_version(conn) == libdb.SCHEMA_VERSION

    names = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"documents", "translations", "tags", "doc_tags", "tasks", "open_tabs",
            "app_meta", "app_settings"} <= names
    conn.close()


def test_initialize_is_idempotent(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    initialize(conn)
    initialize(conn)          # 第二次不应报错也不应重复建表
    assert schema_version(conn) == libdb.SCHEMA_VERSION
    conn.close()


def test_newer_schema_is_rejected(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    conn.execute(f"PRAGMA user_version = {libdb.SCHEMA_VERSION + 1}")
    with pytest.raises(RuntimeError, match="高于本程序支持"):
        initialize(conn)
    conn.close()


def test_transaction_rolls_back_on_error(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    initialize(conn)
    with pytest.raises(ValueError):
        with transaction(conn):
            conn.execute(
                "INSERT INTO app_meta(key, value) VALUES('k', 'v')"
            )
            raise ValueError("boom")
    assert conn.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0] == 0
    conn.close()


def test_transaction_commits(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    initialize(conn)
    with transaction(conn):
        conn.execute("INSERT INTO app_meta(key, value) VALUES('k', 'v')")
    assert conn.execute("SELECT COUNT(*) FROM app_meta").fetchone()[0] == 1
    conn.close()


def test_foreign_keys_cascade(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    initialize(conn)
    with transaction(conn):
        conn.execute(
            "INSERT INTO documents(uid, title, created_at, updated_at)"
            " VALUES('abc', 'T', 1.0, 1.0)"
        )
        doc_id = conn.execute("SELECT id FROM documents").fetchone()[0]
        conn.execute(
            "INSERT INTO translations(doc_id, rel_dir, created_at) VALUES(?, 'x', 1.0)",
            (doc_id,),
        )
    with transaction(conn):
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
    assert conn.execute("SELECT COUNT(*) FROM translations").fetchone()[0] == 0
    conn.close()


def test_unique_content_hash_ignores_soft_deleted(tmp_path):
    conn = libdb.connect(tmp_path / "library.db")
    initialize(conn)
    with transaction(conn):
        conn.execute(
            "INSERT INTO documents(uid, title, content_hash, created_at, updated_at)"
            " VALUES('a', 'T', 'h1', 1.0, 1.0)"
        )
    # 未软删时重复 hash 违反约束
    with pytest.raises(sqlite3.IntegrityError):
        with transaction(conn):
            conn.execute(
                "INSERT INTO documents(uid, title, content_hash, created_at, updated_at)"
                " VALUES('b', 'T', 'h1', 2.0, 2.0)"
            )
    # 软删后可以重新登记同一内容
    with transaction(conn):
        conn.execute("UPDATE documents SET deleted_at = 9.0 WHERE uid = 'a'")
        conn.execute(
            "INSERT INTO documents(uid, title, content_hash, created_at, updated_at)"
            " VALUES('b', 'T', 'h1', 2.0, 2.0)"
        )
    conn.close()


def test_library_creates_layout_and_closes(tmp_path):
    root = tmp_path / "appdata"
    lib = Library(root)
    try:
        assert (root / "library.db").is_file()
        assert (root / "documents").is_dir()
        d = lib.document_dir("abcd1234")
        assert d.is_dir() and d.parent.name == "documents"
    finally:
        lib.close()


def test_library_context_manager(tmp_path):
    with Library(tmp_path) as lib:
        assert lib.conn.execute("SELECT 1").fetchone()[0] == 1
