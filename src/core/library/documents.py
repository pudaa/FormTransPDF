"""
文档仓储：导入（引用模式）、去重、查询、状态、软删/恢复、阅读进度。

身份判定只依据**内容指纹**，与文件名无关 —— 这正是旧实现「同名 PDF 互相覆盖」的病根。
本模块不依赖 Qt。
"""

from __future__ import annotations

import json
import logging
import secrets
import shutil
import time
from pathlib import Path
from collections.abc import Iterable
from typing import Callable

from .db import Library, transaction
from .models import (
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_RUNNING,
    Document,
)

logger = logging.getLogger(__name__)

SNAPSHOT_NAME = "info.json"

# 指纹与页数都允许注入，测试不必依赖真实 PDF
FingerprintFn = Callable[[Path], "tuple[str, str]"]
PageCountFn = Callable[[Path], int]


def _default_fingerprint(path: Path) -> tuple[str, str]:
    """复用既有实现（records.compute_source_fingerprint），避免两套指纹算法并存。"""
    from src.core.translation.records import compute_source_fingerprint

    return compute_source_fingerprint(path)


def _default_page_count(path: Path) -> int:
    try:
        import fitz  # PyMuPDF

        with fitz.open(str(path)) as doc:
            return int(doc.page_count)
    except Exception:  # noqa: BLE001 - 页数只是展示信息，读不到不影响导入
        return 0


def _now() -> float:
    return time.time()


class DocumentRepository:
    """documents 表 + 每篇文档目录的读写入口。"""

    def __init__(self, lib: Library) -> None:
        self._lib = lib

    # ── 导入 ────────────────────────────────────────────────

    def import_file(
        self,
        path: Path | str,
        *,
        title: str | None = None,
        authors: str = "",
        year: int | None = None,
        fingerprint_fn: FingerprintFn | None = None,
        page_count_fn: PageCountFn | None = None,
    ) -> tuple[Document, bool]:
        """以**引用**方式登记一个 PDF。

        返回 (文档, 是否新建)。内容指纹命中已有文档时直接返回既有记录，
        不复制原文件、不建新目录。
        """
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"文件不存在：{path}")

        fingerprint = (fingerprint_fn or _default_fingerprint)(path)
        content_hash, bytes_hash = fingerprint if isinstance(fingerprint, tuple) else ("", "")
        content_hash = content_hash or ""
        bytes_hash = bytes_hash or ""

        existing = self.find_by_hash(content_hash, bytes_hash)
        if existing is not None:
            return existing, False

        # 路径兜底：Zotero/批量登记过的文档没有指纹，此时按路径认领并补指纹。
        # 批量导入存的是 glob 出来的原始绝对路径，打开时用 resolve 后的路径，
        # 两者可能差在大小写/短名，所以要双查。
        by_path = (
            self.find_by_source_path(str(path.resolve()))
            or self.find_by_source_path(str(path))
        )
        if by_path is not None:
            page_count = (page_count_fn or _default_page_count)(path)
            self._fill_fingerprint(by_path, content_hash, bytes_hash, path, page_count)
            return self.get(by_path.id) or by_path, False

        page_count = (page_count_fn or _default_page_count)(path)
        ts = _now()
        uid = self._new_uid()
        doc = Document(
            id=0,
            uid=uid,
            title=(title or path.stem).strip() or path.stem,
            authors=authors,
            year=year,
            source_name=path.name,
            source_path=str(path.resolve()),
            source_missing=False,
            content_hash=content_hash,
            bytes_hash=bytes_hash,
            page_count=page_count,
            status=STATUS_NONE,
            created_at=ts,
            updated_at=ts,
        )
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                """
                INSERT INTO documents(
                    uid, title, authors, year, source_name, source_path,
                    source_missing, content_hash, bytes_hash, page_count,
                    status, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,0,?,?,?,?,?,?)
                """,
                (
                    doc.uid, doc.title, doc.authors, doc.year, doc.source_name,
                    doc.source_path, doc.content_hash, doc.bytes_hash,
                    doc.page_count, doc.status, doc.created_at, doc.updated_at,
                ),
            )
            doc.id = int(cur.lastrowid or 0)
        self.write_snapshot(doc)
        logger.info("导入文档 #%d %s（pages=%d）", doc.id, doc.title[:40], doc.page_count)
        return doc, True

    def add_reference(
        self,
        *,
        title: str,
        source_path: str = "",
        source_name: str = "",
        content_hash: str = "",
        bytes_hash: str = "",
        page_count: int = 0,
        status: str = STATUS_DONE,
    ) -> tuple[Document, bool]:
        """登记一条没有源文件可读的文档（旧数据迁移用）。"""
        existing = self.find_by_hash(content_hash, bytes_hash) if content_hash or bytes_hash else None
        if existing is not None:
            return existing, False

        ts = _now()
        doc = Document(
            id=0, uid=self._new_uid(), title=title.strip() or "（未命名）",
            source_name=source_name, source_path=source_path,
            source_missing=not bool(source_path and Path(source_path).is_file()),
            content_hash=content_hash, bytes_hash=bytes_hash,
            page_count=page_count, status=status, created_at=ts, updated_at=ts,
        )
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                """
                INSERT INTO documents(
                    uid, title, source_name, source_path, source_missing,
                    content_hash, bytes_hash, page_count, status, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """,
                (doc.uid, doc.title, doc.source_name, doc.source_path,
                 int(doc.source_missing), doc.content_hash, doc.bytes_hash,
                 doc.page_count, doc.status, doc.created_at, doc.updated_at),
            )
            doc.id = int(cur.lastrowid or 0)
        self.write_snapshot(doc)
        return doc, True

    def find_by_source_path(self, source_path: str) -> Document | None:
        """按源文件路径查重 —— Zotero 批量登记的文档还没有指纹，只能靠路径。"""
        if not source_path:
            return None
        row = self._lib.conn.execute(
            "SELECT * FROM documents WHERE deleted_at IS NULL AND source_path = ?",
            (source_path,),
        ).fetchone()
        return Document.from_row(row) if row else None

    def add_references_bulk(self, rows: Iterable[dict]) -> tuple[int, int]:
        """批量登记引用（单事务），返回 (新增数, 已存在跳过数)。

        Zotero 这类成百上千篇的导入如果逐条提交事务，会被 fsync 拖到几十秒。
        """
        existing = {
            str(r["source_path"])
            for r in self._lib.conn.execute(
                "SELECT source_path FROM documents WHERE deleted_at IS NULL"
            )
        }
        created: list[Document] = []
        skipped = 0
        ts = _now()
        with transaction(self._lib.conn) as conn:
            for row in rows:
                raw_path = row.get("source_path") or ""
                source_path = str(Path(raw_path).resolve()) if raw_path else ""
                if source_path and source_path in existing:
                    skipped += 1
                    continue
                uid = self._new_uid()
                doc = Document(
                    id=0,
                    uid=uid,
                    title=str(row.get("title") or "（未命名）"),
                    title_zh=str(row.get("title_zh") or ""),
                    title_zh_source="zotero" if row.get("title_zh") else "",
                    authors=str(row.get("authors") or ""),
                    year=row.get("year"),
                    source_name=str(row.get("source_name") or ""),
                    source_path=source_path,
                    source_missing=False,
                    content_hash=str(row.get("content_hash") or ""),
                    bytes_hash=str(row.get("bytes_hash") or ""),
                    page_count=int(row.get("page_count") or 0),
                    status=str(row.get("status") or STATUS_NONE),
                    created_at=ts,
                    updated_at=ts,
                )
                cur = conn.execute(
                    """
                    INSERT INTO documents(
                        uid, title, title_zh, title_zh_source, authors, year,
                        source_name, source_path, source_missing, content_hash,
                        bytes_hash, page_count, status, created_at, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,0,?,?,?,?,?,?)
                    """,
                    (doc.uid, doc.title, doc.title_zh, doc.title_zh_source,
                     doc.authors, doc.year, doc.source_name, doc.source_path,
                     doc.content_hash, doc.bytes_hash, doc.page_count,
                     doc.status, doc.created_at, doc.updated_at),
                )
                doc.id = int(cur.lastrowid or 0)
                created.append(doc)
                if source_path:
                    existing.add(source_path)
        for doc in created:
            self.write_snapshot(doc)
        return len(created), skipped

    def _fill_fingerprint(
        self, doc: Document, content_hash: str, bytes_hash: str, path: Path,
        page_count: int = 0,
    ) -> None:
        """给已存在（但缺指纹）的文档补上指纹、页数与源文件名。"""
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET content_hash = ?, bytes_hash = ?, page_count = ?,"
                " source_name = ?, updated_at = ? WHERE id = ?",
                (content_hash, bytes_hash, int(page_count) or doc.page_count,
                 path.name, _now(), doc.id),
            )
        refreshed = self.get(doc.id)
        if refreshed is not None:
            self.write_snapshot(refreshed)

    # ── 查询 ────────────────────────────────────────────────

    def get(self, doc_id: int, *, include_deleted: bool = False) -> Document | None:
        sql = "SELECT * FROM documents WHERE id = ?"
        row = self._lib.conn.execute(sql, (doc_id,)).fetchone()
        if row is None:
            return None
        doc = Document.from_row(row)
        if doc.is_deleted and not include_deleted:
            return None
        return doc

    def get_by_uid(self, uid: str) -> Document | None:
        row = self._lib.conn.execute("SELECT * FROM documents WHERE uid = ?", (uid,)).fetchone()
        return Document.from_row(row) if row else None

    def find_by_hash(self, content_hash: str, bytes_hash: str = "") -> Document | None:
        """内容指纹优先，其次字节指纹；只匹配未删除记录。"""
        conn = self._lib.conn
        if content_hash:
            row = conn.execute(
                "SELECT * FROM documents WHERE deleted_at IS NULL AND content_hash = ?",
                (content_hash,),
            ).fetchone()
            if row is not None:
                return Document.from_row(row)
        if bytes_hash:
            row = conn.execute(
                "SELECT * FROM documents WHERE deleted_at IS NULL AND bytes_hash = ?",
                (bytes_hash,),
            ).fetchone()
            if row is not None:
                return Document.from_row(row)
        return None

    def list(
        self,
        *,
        query: str = "",
        status: str | None = None,
        starred: bool | None = None,
        sort: str = "recent",
        include_deleted: bool = False,
        limit: int = 200,
        offset: int = 0,
        collection_id: int | None = None,
        tag: str = "",
        uncategorized: bool = False,
    ) -> list[Document]:
        """书架列表查询（一次索引扫描，不再全量 stat 目录）。

        collection_id / tag / uncategorized 是 Zotero 分类筛选（v4）：
        集合归属由 taxonomy.py 投影进 collection_documents / doc_tags。
        """
        where: list[str] = []
        params: list[object] = []
        if not include_deleted:
            where.append("deleted_at IS NULL")
        if query:
            where.append("(title LIKE ? OR authors LIKE ? OR source_name LIKE ?)")
            like = f"%{query}%"
            params += [like, like, like]
        if status:
            where.append("status = ?")
            params.append(status)
        if starred is not None:
            where.append("starred = ?")
            params.append(int(starred))
        if collection_id is not None:
            # 集合本身 + 它的所有子集合（点父节点要能看到子节点的文档）
            where.append(
                "id IN (WITH RECURSIVE sub(zotero_id) AS ("
                "  SELECT zotero_id FROM collections WHERE id = ?"
                "  UNION ALL"
                "  SELECT c.zotero_id FROM collections c"
                "  JOIN sub s ON c.parent_zotero_id = s.zotero_id"
                ") SELECT cd.doc_id FROM collection_documents cd"
                "  JOIN collections c2 ON c2.id = cd.collection_id"
                "  WHERE c2.zotero_id IN (SELECT zotero_id FROM sub))"
            )
            params.append(int(collection_id))
        if tag:
            where.append(
                "id IN (SELECT dt.doc_id FROM doc_tags dt"
                " JOIN tags t ON t.id = dt.tag_id WHERE t.name = ?)"
            )
            params.append(tag)
        if uncategorized:
            where.append("id NOT IN (SELECT doc_id FROM collection_documents)")

        # 默认排序的分层："最近在读" > "已译但没读" > "未译"，
        # 否则批量导入（Zotero 几百篇）会把已译的文档压到列表底部。
        order = {
            "recent": (
                "COALESCE(last_read_at, 0) DESC, (status = 'done') DESC,"
                " updated_at DESC, id DESC"
            ),
            "added": "created_at DESC, id DESC",
            "title": "title COLLATE NOCASE ASC",
        }.get(
            sort,
            "COALESCE(last_read_at, 0) DESC, (status = 'done') DESC,"
            " updated_at DESC, id DESC",
        )

        # 带上变体数：书架据此判断「这条论文有没有译文」，不用二次查询
        sql = (
            "SELECT documents.*,"
            " (SELECT COUNT(*) FROM document_variants v WHERE v.doc_id = documents.id)"
            " AS variant_count FROM documents"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += f" ORDER BY {order} LIMIT ? OFFSET ?"
        params += [int(limit), int(offset)]
        return [Document.from_row(r) for r in self._lib.conn.execute(sql, params)]

    # ── 变体（一个条目下的译文 / 附件）──────────────────────

    def add_variant(
        self,
        doc_id: int,
        *,
        kind: str = "translation",
        label: str = "",
        path: str,
        zotero_key: str = "",
    ) -> bool:
        """给文档挂一个变体（译文 PDF 等）。同一路径只记一次。"""
        if not path:
            return False
        with transaction(self._lib.conn) as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO document_variants"
                "(doc_id, kind, label, path, zotero_key, created_at)"
                " VALUES(?,?,?,?,?,?)",
                (int(doc_id), kind, label, path, zotero_key, _now()),
            )
            return cur.rowcount > 0

    def list_variants(self, doc_id: int) -> list[dict]:
        """该文档的所有变体（译文优先、按标签排序）。"""
        return [
            {
                "id": int(row["id"]),
                "kind": str(row["kind"]),
                "label": str(row["label"]),
                "path": str(row["path"]),
                "zotero_key": str(row["zotero_key"]),
            }
            for row in self._lib.conn.execute(
                "SELECT id, kind, label, path, zotero_key FROM document_variants"
                " WHERE doc_id = ?"
                " ORDER BY (kind = 'translation') DESC, label COLLATE NOCASE, id",
                (int(doc_id),),
            )
        ]

    def has_translation_variant(self, doc_id: int) -> bool:
        row = self._lib.conn.execute(
            "SELECT 1 FROM document_variants"
            " WHERE doc_id = ? AND kind = 'translation' LIMIT 1",
            (int(doc_id),),
        ).fetchone()
        return row is not None

    def count(self, *, include_deleted: bool = False) -> int:
        sql = "SELECT COUNT(*) FROM documents"
        if not include_deleted:
            sql += " WHERE deleted_at IS NULL"
        return int(self._lib.conn.execute(sql).fetchone()[0])

    # ── 状态与阅读进度 ──────────────────────────────────────

    def set_status(self, doc_id: int, status: str, error: str = "") -> None:
        if status not in (STATUS_NONE, STATUS_RUNNING, STATUS_DONE, STATUS_FAILED):
            raise ValueError(f"未知状态：{status}")
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET status = ?, updated_at = ? WHERE id = ?",
                (status, _now(), doc_id),
            )

    def set_title_zh(self, doc_id: int, text: str, source: str = "engine") -> None:
        """写入标题译文（空文本表示清除）。source: zotero | engine | manual。"""
        text = (text or "").strip()
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET title_zh=?, title_zh_source=?, updated_at=?"
                " WHERE id=?",
                (text, (source or "engine") if text else "", _now(), int(doc_id)),
            )

    def update_bibliographic(
        self,
        doc_id: int,
        *,
        title: str | None = None,
        authors: str | None = None,
        year: int | None = None,
        title_zh: str | None = None,
        title_zh_source: str = "zotero",
        publication: str | None = None,
        doi: str | None = None,
        abstract_note: str | None = None,
        pages_range: str | None = None,
    ) -> bool:
        """补全书目信息（Zotero 元数据 / 文件名解析）。None 表示不改该字段。"""
        doc = self.get(doc_id)
        if doc is None:
            return False
        new_title = doc.title if title is None else (title.strip() or doc.title)
        new_authors = doc.authors if authors is None else authors.strip()
        new_year = doc.year if year is None else year
        new_zh = doc.title_zh if title_zh is None else title_zh.strip()
        new_src = doc.title_zh_source if title_zh is None else (
            title_zh_source if new_zh else ""
        )
        new_pub = doc.publication if publication is None else publication.strip()
        new_doi = doc.doi if doi is None else doi.strip()
        new_abs = doc.abstract_note if abstract_note is None else abstract_note.strip()
        new_pages = doc.pages_range if pages_range is None else pages_range.strip()
        if (
            new_title == doc.title
            and new_authors == doc.authors
            and new_year == doc.year
            and new_zh == doc.title_zh
            and new_pub == doc.publication
            and new_doi == doc.doi
            and new_abs == doc.abstract_note
            and new_pages == doc.pages_range
        ):
            return False
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET title=?, authors=?, year=?, title_zh=?,"
                " title_zh_source=?, publication=?, doi=?, abstract_note=?,"
                " pages_range=?, updated_at=? WHERE id=?",
                (
                    new_title, new_authors, new_year, new_zh, new_src,
                    new_pub, new_doi, new_abs, new_pages, _now(), int(doc_id),
                ),
            )
        return True

    def set_starred(self, doc_id: int, starred: bool) -> None:
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET starred = ?, updated_at = ? WHERE id = ?",
                (int(starred), _now(), doc_id),
            )

    def update_reading(self, doc_id: int, page: int) -> None:
        """记录阅读位置（页码 0 基），并刷新最近阅读时间。"""
        ts = _now()
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET last_page = ?, last_read_at = ?, updated_at = ?"
                " WHERE id = ?",
                (max(0, int(page)), ts, ts, doc_id),
            )

    def touch_opened(self, doc_id: int) -> None:
        ts = _now()
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE documents SET last_read_at = ?, updated_at = ? WHERE id = ?",
                (ts, ts, doc_id),
            )

    def refresh_source_state(self, doc_id: int) -> bool:
        """重新检查源文件是否还在（引用模式的必要维护）。"""
        doc = self.get(doc_id)
        if doc is None:
            return False
        missing = not (doc.source_path and Path(doc.source_path).is_file())
        if missing != doc.source_missing:
            with transaction(self._lib.conn) as conn:
                conn.execute(
                    "UPDATE documents SET source_missing = ?, updated_at = ? WHERE id = ?",
                    (int(missing), _now(), doc_id),
                )
        return missing

    # ── 软删除 / 恢复 / 彻底删除 ────────────────────────────

    def soft_delete(self, doc_id: int) -> bool:
        """移入回收站：目录搬到 .trash/<uid>，行标记 deleted_at。"""
        doc = self.get(doc_id)
        if doc is None:
            return False
        src = self._lib.documents_dir / doc.uid
        dst = self._lib.trash_dir / doc.uid
        self._lib.trash_dir.mkdir(exist_ok=True)
        if src.is_dir():
            try:
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.move(str(src), str(dst))
            except OSError:
                logger.warning("移动文档目录到回收站失败：%s", doc.uid, exc_info=True)
        with transaction(self._lib.conn) as conn:
            conn.execute("UPDATE documents SET deleted_at = ? WHERE id = ?", (_now(), doc_id))
        return True

    def restore(self, doc_id: int) -> bool:
        doc = self.get(doc_id, include_deleted=True)
        if doc is None or not doc.is_deleted:
            return False
        src = self._lib.trash_dir / doc.uid
        dst = self._lib.documents_dir / doc.uid
        if src.is_dir():
            try:
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.move(str(src), str(dst))
            except OSError:
                logger.warning("从回收站恢复目录失败：%s", doc.uid, exc_info=True)
        with transaction(self._lib.conn) as conn:
            conn.execute("UPDATE documents SET deleted_at = NULL WHERE id = ?", (doc_id,))
        return True

    def purge(self, doc_id: int) -> bool:
        """彻底删除：连目录一起删（不可恢复）。"""
        doc = self.get(doc_id, include_deleted=True)
        if doc is None:
            return False
        for base in (self._lib.documents_dir, self._lib.trash_dir):
            d = base / doc.uid
            if d.is_dir():
                shutil.rmtree(d, ignore_errors=True)
        with transaction(self._lib.conn) as conn:
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        return True

    # ── 快照（DB 丢失后可重建）──────────────────────────────

    def write_snapshot(self, doc: Document) -> None:
        """把文档元数据写成 documents/<uid>/info.json。"""
        try:
            d = self._lib.document_dir(doc.uid)
            payload = {
                "uid": doc.uid,
                "title": doc.title,
                "authors": doc.authors,
                "year": doc.year,
                "source_name": doc.source_name,
                "source_path": doc.source_path,
                "content_hash": doc.content_hash,
                "bytes_hash": doc.bytes_hash,
                "page_count": doc.page_count,
                "status": doc.status,
                "created_at": doc.created_at,
                "schema": 1,
            }
            (d / SNAPSHOT_NAME).write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError:
            logger.warning("写入 info.json 失败：%s", doc.uid, exc_info=True)

    # ── 内部 ────────────────────────────────────────────────

    def _new_uid(self) -> str:
        conn = self._lib.conn
        for _ in range(20):
            uid = secrets.token_hex(4)
            if conn.execute("SELECT 1 FROM documents WHERE uid = ?", (uid,)).fetchone() is None:
                return uid
        raise RuntimeError("无法生成唯一的文档 uid")
