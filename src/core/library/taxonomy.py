"""Zotero 集合（分类）与标签 → 书架筛选项。

书架原先只有「搜索 + 翻译状态」两种筛选。老大的 Zotero 有 60 个集合、485 个标签，
不搬过来，449 篇只能靠回忆标题去找。这里负责两件事：

1. 把 Zotero 的集合树与「条目 → 集合 / 标签」关系同步进库（幂等，可反复跑）；
2. 给书架侧栏提供 facets()（集合树 + 标签计数 + 未归类数量）。

只读 Zotero 库（immutable + read-only），绝不写入它的 sqlite。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from .db import Library, transaction

logger = logging.getLogger(__name__)


def _now() -> float:
    return time.time()


def storage_key(source_path: str) -> str:
    """从 PDF 路径取 Zotero storage 的 key（<storage>/<KEY>/<file>.pdf）。

    不是 storage 下的文件返回空串（原始翻译目录导入的文档没有 Zotero 归属）。
    """
    if not source_path:
        return ""
    path = Path(source_path)
    parent = path.parent
    if parent.parent.name.lower() != "storage":
        return ""
    return parent.name


class TaxonomyRepository:
    """集合树 + 标签；数据全部来自 Zotero，不做用户侧编辑。"""

    def __init__(self, library: Library) -> None:
        self._lib = library

    # ── 同步 ────────────────────────────────────────────────

    def sync_from_zotero(self, data_dir: Path | None = None) -> dict[str, int]:
        """把 Zotero 集合/标签同步进库。返回各项数量（失败不抛，返回 0）。"""
        from .zotero import load_zotero_taxonomy

        try:
            tax = load_zotero_taxonomy(data_dir)
        except Exception:  # noqa: BLE001 - Zotero 不可读时不影响书架
            logger.debug("读取 Zotero 集合/标签失败", exc_info=True)
            return {"collections": 0, "links": 0, "tags": 0}

        collections = tax.get("collections") or []
        key_collections = tax.get("key_collections") or {}
        key_tags = tax.get("key_tags") or {}
        if not collections and not key_collections and not key_tags:
            return {"collections": 0, "links": 0, "tags": 0}

        # 1) 集合树（按 zotero_id upsert，重命名/移动都能跟上）
        with transaction(self._lib.conn) as conn:
            for item in collections:
                conn.execute(
                    "INSERT INTO collections(zotero_id, name, parent_zotero_id, updated_at)"
                    " VALUES(?,?,?,?)"
                    " ON CONFLICT(zotero_id) DO UPDATE SET"
                    "   name=excluded.name,"
                    "   parent_zotero_id=excluded.parent_zotero_id,"
                    "   updated_at=excluded.updated_at",
                    (
                        int(item["zotero_id"]),
                        item.get("name") or "",
                        item.get("parent"),
                        _now(),
                    ),
                )
        by_zid = {
            int(row["zotero_id"]): int(row["id"])
            for row in self._lib.conn.execute("SELECT id, zotero_id FROM collections")
        }

        # 2) 文档 → 集合 / 标签（按 storage key 对回文档）
        links: list[tuple[int, int]] = []
        tag_pairs: list[tuple[int, str]] = []
        for row in self._lib.conn.execute(
            "SELECT id, source_path FROM documents"
            " WHERE deleted_at IS NULL AND source_path <> ''"
        ):
            key = storage_key(str(row["source_path"] or ""))
            if not key:
                continue
            doc_id = int(row["id"])
            for zid in key_collections.get(key, []):
                coll_id = by_zid.get(int(zid))
                if coll_id is not None:
                    links.append((coll_id, doc_id))
            for name in key_tags.get(key, []):
                clean = str(name).strip()
                if clean:
                    tag_pairs.append((doc_id, clean))

        # 3) 落库：这两张表是 Zotero 的投影，整体替换（不做增量 diff）
        with transaction(self._lib.conn) as conn:
            conn.execute("DELETE FROM collection_documents")
            conn.executemany(
                "INSERT OR IGNORE INTO collection_documents(collection_id, doc_id)"
                " VALUES(?,?)",
                links,
            )
            conn.executemany(
                "INSERT OR IGNORE INTO tags(name) VALUES(?)",
                [(name,) for _doc, name in tag_pairs],
            )
            conn.execute("DELETE FROM doc_tags")
            conn.executemany(
                "INSERT OR IGNORE INTO doc_tags(doc_id, tag_id)"
                " SELECT ?, id FROM tags WHERE name = ?",
                tag_pairs,
            )

        report = {
            "collections": len(collections),
            "links": len(links),
            "tags": len({name for _doc, name in tag_pairs}),
        }
        logger.info(
            "Zotero 集合/标签同步：集合 %d、条目归属 %d、标签 %d",
            report["collections"],
            report["links"],
            report["tags"],
        )
        return report

    # ── 查询 ────────────────────────────────────────────────

    def collection_counts(self) -> dict[int, int]:
        return {
            int(row["collection_id"]): int(row["n"])
            for row in self._lib.conn.execute(
                "SELECT collection_id, COUNT(*) AS n FROM collection_documents"
                " GROUP BY collection_id"
            )
        }

    def facets(self) -> dict[str, Any]:
        """书架侧栏数据：集合树（含子集合合计）、标签计数、未归类数量。"""
        counts = self.collection_counts()
        rows = [
            {
                "id": int(row["id"]),
                "zotero_id": int(row["zotero_id"]),
                "name": str(row["name"] or ""),
                "parent": (
                    int(row["parent_zotero_id"])
                    if row["parent_zotero_id"] is not None
                    else None
                ),
            }
            for row in self._lib.conn.execute(
                "SELECT id, zotero_id, name, parent_zotero_id FROM collections"
            )
        ]
        children: dict[int | None, list[dict]] = {}
        for node in rows:
            children.setdefault(node["parent"], []).append(node)

        def build(parent: int | None) -> list[dict]:
            out: list[dict] = []
            for node in sorted(
                children.get(parent, []), key=lambda n: n["name"].lower()
            ):
                kids = build(node["zotero_id"])
                # 父集合显示「含子集合」的总数，否则点父节点会像空的
                total = counts.get(node["id"], 0) + sum(k["count"] for k in kids)
                out.append({**node, "count": total, "children": kids})
            return out

        tree = build(None)
        total_docs = int(
            self._lib.conn.execute(
                "SELECT COUNT(*) AS n FROM documents WHERE deleted_at IS NULL"
            ).fetchone()["n"]
        )
        assigned = int(
            self._lib.conn.execute(
                "SELECT COUNT(DISTINCT doc_id) AS n FROM collection_documents"
            ).fetchone()["n"]
        )
        tags = [
            {"name": str(row["name"]), "count": int(row["n"])}
            for row in self._lib.conn.execute(
                "SELECT t.name AS name, COUNT(*) AS n FROM tags t"
                " JOIN doc_tags dt ON dt.tag_id = t.id"
                " GROUP BY t.id ORDER BY n DESC, t.name COLLATE NOCASE"
            )
        ]
        return {
            "tree": tree,
            "tags": tags,
            "total": total_docs,
            "assigned": assigned,
            "unsorted": max(0, total_docs - assigned),
        }

    def has_data(self) -> bool:
        row = self._lib.conn.execute("SELECT COUNT(*) AS n FROM collections").fetchone()
        return bool(row and int(row["n"]) > 0)
