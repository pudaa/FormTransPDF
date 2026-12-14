"""
文档库：SQLite 元数据 + 一文档一目录的产物布局。

对外只需 open_library()；内部 db / documents / translations / session / migrate / rebuild
各自职责单一，都可在无显示环境直接 pytest。
"""

from __future__ import annotations

from pathlib import Path

from .db import DB_FILENAME, DOCUMENTS_DIRNAME, SCHEMA_VERSION, Library, connect, initialize
from .documents import SNAPSHOT_NAME, DocumentRepository
from .migrate import MigrationReport, import_legacy_output, migrate_once
from .models import (
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_NONE,
    STATUS_RUNNING,
    Document,
    Translation,
)
from .rebuild import rebuild_from_disk
from .covers import COVER_FILENAME, cover_path, ensure_cover
from .tasks import ALL_STATUSES, Task, TaskRepository
from .taxonomy import TaxonomyRepository, storage_key
from .titles import needs_title_zh, pending_titles, translate_titles
from .zotero import (
    import_taxonomy,
    load_zotero_taxonomy,
    ZoteroReport,
    find_data_dir,
    import_from_zotero,
    import_once,
    backfill_metadata,
    relink_missing_sources,
)
from .session import OpenTab, SessionRepository
from .translations import TranslationRepository

__all__ = [
    "DB_FILENAME",
    "DOCUMENTS_DIRNAME",
    "SCHEMA_VERSION",
    "DocumentRepository",
    "Document",
    "Library",
    "MigrationReport",
    "OpenTab",
    "SNAPSHOT_NAME",
    "STATUS_DONE",
    "STATUS_FAILED",
    "STATUS_NONE",
    "STATUS_RUNNING",
    "SessionRepository",
    "Translation",
    "TranslationRepository",
    "connect",
    "import_legacy_output",
    "migrate_once",
    "initialize",
    "open_library",
    "ZoteroReport",
    "find_data_dir",
    "import_from_zotero",
    "import_once",
    "relink_missing_sources",
    "backfill_metadata",
    "COVER_FILENAME",
    "cover_path",
    "ensure_cover",
    "Task",
    "TaskRepository",
    "TaxonomyRepository",
    "storage_key",
    "import_taxonomy",
    "load_zotero_taxonomy",
    "ALL_STATUSES",
    "needs_title_zh",
    "pending_titles",
    "translate_titles",
    "rebuild_from_disk",
]


def open_library(root: Path | None = None) -> Library:
    """打开（必要时创建）文档库；默认落在应用数据目录的 library/ 下。"""
    if root is None:
        from src.core.paths import library_root

        root = library_root()
    return Library(root)
