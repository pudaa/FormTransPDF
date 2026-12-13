"""
从磁盘重建文档库索引：DB 丢失时可自愈（便携用户换机器、库文件损坏）。

每篇文档的 info.json 是自描述快照，重建只需扫描 documents/*/info.json。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from .db import Library, transaction
from .documents import SNAPSHOT_NAME

logger = logging.getLogger(__name__)


def rebuild_from_disk(library: Library) -> int:
    """扫描 info.json 补回缺失的 documents 行；返回新增条数。"""
    root = library.documents_dir
    if not root.is_dir():
        return 0

    existing = {str(r["uid"]) for r in library.conn.execute("SELECT uid FROM documents")}
    added = 0

    for doc_dir in sorted(root.iterdir()):
        if not doc_dir.is_dir() or doc_dir.name in existing:
            continue
        snap = doc_dir / SNAPSHOT_NAME
        if not snap.is_file():
            continue
        try:
            info = json.loads(snap.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001 - 坏快照跳过
            logger.warning("跳过损坏的 info.json：%s", snap)
            continue

        ts = time.time()
        try:
            with transaction(library.conn) as conn:
                conn.execute(
                    """
                    INSERT INTO documents(
                        uid, title, authors, year, source_name, source_path,
                        source_missing, content_hash, bytes_hash, page_count,
                        status, created_at, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        doc_dir.name,
                        str(info.get("title") or doc_dir.name),
                        str(info.get("authors") or ""),
                        info.get("year"),
                        str(info.get("source_name") or ""),
                        str(info.get("source_path") or ""),
                        int(not info.get("source_path")),
                        str(info.get("content_hash") or ""),
                        str(info.get("bytes_hash") or ""),
                        int(info.get("page_count") or 0),
                        str(info.get("status") or "done"),
                        float(info.get("created_at") or ts),
                        ts,
                    ),
                )
            added += 1
        except Exception:  # noqa: BLE001 - 单条失败不中断重建
            logger.warning("重建文档失败：%s", doc_dir.name, exc_info=True)

    if added:
        logger.info("从磁盘重建文档库：新增 %d 篇", added)
    return added
