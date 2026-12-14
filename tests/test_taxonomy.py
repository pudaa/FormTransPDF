"""Zotero 集合/标签（schema v4）回归测试。

数据来源是 Zotero，测试里不去伪造 zotero.sqlite，而是直接写投影表，
覆盖三件事：建表迁移、facets 的父子合计与计数、文档筛选语义。
"""

from __future__ import annotations

import pytest

from src.core.library import db as library_db


@pytest.fixture
def lib(tmp_path):
    library = library_db.Library(tmp_path / "library")
    yield library
    library.close()


def _seed(lib):
    """造两棵集合树 + 两个标签 + 三篇文档。"""
    with library_db.transaction(lib.conn) as conn:
        conn.execute(
            "INSERT INTO collections(id, zotero_id, name, parent_zotero_id)"
            " VALUES(1, 10, '大学-第6学期', NULL)"
        )
        conn.execute(
            "INSERT INTO collections(id, zotero_id, name, parent_zotero_id)"
            " VALUES(2, 11, '2025-09-27 日本在线教育发展', 10)"
        )
        conn.execute(
            "INSERT INTO collections(id, zotero_id, name, parent_zotero_id)"
            " VALUES(3, 12, '智能体构建理论文献导入', NULL)"
        )
    docs = [
        lib.documents.add_reference(title="Parent Only", status="done"),
        lib.documents.add_reference(title="Child Doc"),
        lib.documents.add_reference(title="Unsorted Doc", status="none"),
    ]
    with library_db.transaction(lib.conn) as conn:
        conn.execute("INSERT INTO collection_documents(collection_id, doc_id) VALUES(1, ?)", (docs[0][0].id,))
        conn.execute("INSERT INTO collection_documents(collection_id, doc_id) VALUES(2, ?)", (docs[1][0].id,))
        # 同一篇同时挂在父集合与子集合（Zotero 允许）：计数必须按文档去重，
        # 否则侧栏会显示比列表更多的篇数（真实库上出现过 219 vs 206）。
        conn.execute("INSERT INTO collection_documents(collection_id, doc_id) VALUES(2, ?)", (docs[0][0].id,))
        conn.execute("INSERT OR IGNORE INTO tags(name) VALUES('生成式人工智能')")
        conn.execute("INSERT OR IGNORE INTO tags(name) VALUES('ChatGPT')")
        conn.execute(
            "INSERT INTO doc_tags(doc_id, tag_id) SELECT ?, id FROM tags WHERE name='生成式人工智能'",
            (docs[0][0].id,),
        )
        conn.execute(
            "INSERT INTO doc_tags(doc_id, tag_id) SELECT ?, id FROM tags WHERE name='生成式人工智能'",
            (docs[1][0].id,),
        )
    return docs


def test_schema_v4_tables(lib):
    assert library_db.SCHEMA_VERSION >= 4
    assert library_db.schema_version(lib.conn) == library_db.SCHEMA_VERSION
    tables = {
        row["name"]
        for row in lib.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"collections", "collection_documents"} <= tables


def test_facets_counts_include_children(lib):
    _seed(lib)
    facets = lib.taxonomy.facets()
    by_name = {node["name"]: node for node in facets["tree"]}
    # 顶层「大学-第6学期」去重后 = 2 篇（父集合 1 + 子集合 1，其中 1 篇两边都有）
    assert by_name["大学-第6学期"]["count"] == 2
    child = by_name["大学-第6学期"]["children"][0]
    assert child["name"] == "2025-09-27 日本在线教育发展"
    assert child["count"] == 2   # 子集合里有两篇（含与父集合重复的那篇）
    # 空集合也在树里（点了会看到空态，而不是像消失）
    assert by_name["智能体构建理论文献导入"]["count"] == 0
    assert facets["total"] == 3
    assert facets["assigned"] == 2
    assert facets["unsorted"] == 1
    # 侧栏计数必须与列表结果一致（这就是修 bug 的判据）
    assert by_name["大学-第6学期"]["count"] == len(lib.documents.list(collection_id=1, limit=200))
    tags = {t["name"]: t["count"] for t in facets["tags"]}
    assert tags["生成式人工智能"] == 2
    # 没有任何文档的标签不进 facets（INNER JOIN）：列表里点开是空的标签没有意义
    assert "ChatGPT" not in tags


def test_document_filters(lib):
    _seed(lib)
    # 父集合要能带出子集合的文档
    parent_docs = lib.documents.list(collection_id=1, limit=50)
    assert {d.title for d in parent_docs} == {"Parent Only", "Child Doc"}
    child_docs = lib.documents.list(collection_id=2, limit=50)
    assert {d.title for d in child_docs} == {"Child Doc", "Parent Only"}
    # 标签筛选
    tag_docs = lib.documents.list(tag="生成式人工智能", limit=50)
    assert {d.title for d in tag_docs} == {"Parent Only", "Child Doc"}
    # 未归类
    unsorted_docs = lib.documents.list(uncategorized=True, limit=50)
    assert [d.title for d in unsorted_docs] == ["Unsorted Doc"]
    # 分类 + 搜索叠加
    combined = lib.documents.list(query="Child", collection_id=1, limit=50)
    assert [d.title for d in combined] == ["Child Doc"]


def test_sync_tolerates_missing_zotero(tmp_path):
    library = library_db.Library(tmp_path / "library")
    try:
        report = library.taxonomy.sync_from_zotero(tmp_path / "not-zotero")
        assert report == {"collections": 0, "links": 0, "tags": 0}
        assert library.taxonomy.facets()["tree"] == []
    finally:
        library.close()
