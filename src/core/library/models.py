"""
文档库的数据模型 —— 纯 dataclass，无 Qt / 无 sqlite3 依赖。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass

# 文档级翻译状态
STATUS_NONE = "none"        # 未翻译
STATUS_RUNNING = "running"  # 翻译中/排队
STATUS_DONE = "done"        # 已有译文
STATUS_FAILED = "failed"    # 上次翻译失败


@dataclass
class Document:
    """一篇论文（本应用的实体）。"""

    id: int
    uid: str
    title: str
    title_zh: str = ""            # 标题译文（书架小字行）
    title_zh_source: str = ""     # zotero | engine | manual
    publication: str = ""         # 期刊/会议/出版社（书架右侧信息面板）
    doi: str = ""
    abstract_note: str = ""       # 摘要原文（面板截断显示）
    pages_range: str = ""         # 期刊页码范围，如 "1-18"
    variant_count: int = 0        # 附带的译文/附件数量（0 = 只有原文）
    authors: str = ""
    year: int | None = None
    source_name: str = ""
    source_path: str = ""
    source_missing: bool = False
    content_hash: str = ""
    bytes_hash: str = ""
    page_count: int = 0
    status: str = STATUS_NONE
    starred: bool = False
    last_page: int = 0
    last_read_at: float | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    deleted_at: float | None = None

    @property
    def is_translated(self) -> bool:
        return self.status == STATUS_DONE

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None

    @classmethod
    def from_row(cls, row: sqlite3.Row | Mapping) -> "Document":
        data = dict(row)
        return cls(
            id=int(data["id"]),
            uid=str(data["uid"]),
            title=str(data["title"]),
            title_zh=str(data.get("title_zh") or ""),
            title_zh_source=str(data.get("title_zh_source") or ""),
            publication=str(data.get("publication") or ""),
            doi=str(data.get("doi") or ""),
            abstract_note=str(data.get("abstract_note") or ""),
            pages_range=str(data.get("pages_range") or ""),
            variant_count=int(data.get("variant_count") or 0),
            authors=str(data["authors"]),
            year=data["year"],
            source_name=str(data["source_name"]),
            source_path=str(data["source_path"]),
            source_missing=bool(data["source_missing"]),
            content_hash=str(data["content_hash"]),
            bytes_hash=str(data["bytes_hash"]),
            page_count=int(data["page_count"]),
            status=str(data["status"]),
            starred=bool(data["starred"]),
            last_page=int(data["last_page"]),
            last_read_at=data["last_read_at"],
            created_at=float(data["created_at"]),
            updated_at=float(data["updated_at"]),
            deleted_at=data["deleted_at"],
        )


@dataclass
class Translation:
    """一篇文档的一次翻译产物（换引擎/换语言可有多条）。"""

    id: int
    doc_id: int
    lang_in: str
    lang_out: str
    translator: str
    model: str
    output_mode: str
    rel_dir: str
    status: str
    error: str
    created_at: float

    @classmethod
    def from_row(cls, row: sqlite3.Row | Mapping) -> "Translation":
        data = dict(row)
        return cls(
            id=int(data["id"]),
            doc_id=int(data["doc_id"]),
            lang_in=str(data["lang_in"]),
            lang_out=str(data["lang_out"]),
            translator=str(data["translator"]),
            model=str(data["model"]),
            output_mode=str(data["output_mode"]),
            rel_dir=str(data["rel_dir"]),
            status=str(data["status"]),
            error=str(data["error"]),
            created_at=float(data["created_at"]),
        )
