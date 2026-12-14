"""
文档库 SQLite 底座：连接、建表、事务、schema 版本。

设计约束：
- 只用标准库 sqlite3，不引 ORM（便携 exe 不多带依赖）；
- WAL + foreign_keys：读不阻塞写，删文档时关联行自动级联；
- schema 演进靠 PRAGMA user_version 递增，升级逻辑集中在 _MIGRATIONS；
- 本模块不依赖 Qt，可在无显示环境直接 pytest。
"""

from __future__ import annotations

import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 5
DB_FILENAME = "library.db"
DOCUMENTS_DIRNAME = "documents"
TRASH_DIRNAME = ".trash"

# ── v1 schema ────────────────────────────────────────────────────────────
_SCHEMA_V1: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS documents(
        id INTEGER PRIMARY KEY,
        uid TEXT NOT NULL UNIQUE,
        title TEXT NOT NULL DEFAULT '',
        authors TEXT NOT NULL DEFAULT '',
        year INTEGER,
        source_name TEXT NOT NULL DEFAULT '',
        source_path TEXT NOT NULL DEFAULT '',
        source_missing INTEGER NOT NULL DEFAULT 0,
        content_hash TEXT NOT NULL DEFAULT '',
        bytes_hash TEXT NOT NULL DEFAULT '',
        page_count INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'none',
        starred INTEGER NOT NULL DEFAULT 0,
        last_page INTEGER NOT NULL DEFAULT 0,
        last_read_at REAL,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        deleted_at REAL
    )
    """,
    # 同一份内容只登记一次（软删的记录不参与唯一约束）
    """
    CREATE UNIQUE INDEX IF NOT EXISTS ux_doc_content ON documents(content_hash)
        WHERE deleted_at IS NULL AND content_hash <> ''
    """,
    "CREATE INDEX IF NOT EXISTS ix_doc_list ON documents(deleted_at, last_read_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_doc_updated ON documents(deleted_at, updated_at DESC)",
    """
    CREATE TABLE IF NOT EXISTS translations(
        id INTEGER PRIMARY KEY,
        doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        lang_in TEXT NOT NULL DEFAULT 'en',
        lang_out TEXT NOT NULL DEFAULT 'zh',
        translator TEXT NOT NULL DEFAULT '',
        model TEXT NOT NULL DEFAULT '',
        output_mode TEXT NOT NULL DEFAULT 'dual',
        rel_dir TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'done',
        error TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        UNIQUE(doc_id, lang_in, lang_out, translator, model)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_translations_doc ON translations(doc_id)",
    """
    CREATE TABLE IF NOT EXISTS tags(
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        color TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS doc_tags(
        doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
        PRIMARY KEY(doc_id, tag_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_doctag_tag ON doc_tags(tag_id)",
    """
    CREATE TABLE IF NOT EXISTS tasks(
        id INTEGER PRIMARY KEY,
        doc_id INTEGER REFERENCES documents(id) ON DELETE CASCADE,
        kind TEXT NOT NULL DEFAULT 'translate',
        status TEXT NOT NULL DEFAULT 'queued',
        progress REAL NOT NULL DEFAULT 0,
        total REAL NOT NULL DEFAULT 0,
        started_at REAL,
        finished_at REAL,
        error TEXT NOT NULL DEFAULT '',
        payload_json TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_tasks_status ON tasks(status, id)",
    """
    CREATE TABLE IF NOT EXISTS open_tabs(
        idx INTEGER PRIMARY KEY,
        doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        view TEXT NOT NULL DEFAULT 'source',
        page INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')",
    "CREATE TABLE IF NOT EXISTS app_settings(key TEXT PRIMARY KEY, value TEXT NOT NULL DEFAULT '')",
)

# ── v2：标题译文 ─────────────────────────────────────────────────────
# title_zh：论文标题的译文（书架用淡色小字展示）；
# title_zh_source：来源标记 zotero（复用 Zotero 元数据）/ engine（引擎翻译）/ manual。
# 有了来源标记，才能在换引擎后判断哪些标题值得重译。
_SCHEMA_V2: tuple[str, ...] = (
    "ALTER TABLE documents ADD COLUMN title_zh TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE documents ADD COLUMN title_zh_source TEXT NOT NULL DEFAULT ''",
)

# ── v3：书目详情（书架右侧「论文信息」面板用）─────────────────────────
# publication  期刊/会议/出版社名（Zotero publicationTitle）
# doi          DOI 标识
# abstract_note 摘要原文
# pages_range  期刊页码范围（如 "1-18"，与 PDF 页数无关）
_SCHEMA_V3: tuple[str, ...] = (
    "ALTER TABLE documents ADD COLUMN publication TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE documents ADD COLUMN doi TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE documents ADD COLUMN abstract_note TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE documents ADD COLUMN pages_range TEXT NOT NULL DEFAULT ''",
)

# ── v4：Zotero 集合（分类）体系 ───────────────────────────────────────
# 书架原先只按「翻译状态」筛选；老大的 Zotero 有 60 个集合 / 485 个标签，
# 不搬过来的话几百篇只能靠搜标题找。tags / doc_tags 在 v1 已存在，这里复用。
_SCHEMA_V4: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS collections(
        id INTEGER PRIMARY KEY,
        zotero_id INTEGER NOT NULL UNIQUE,
        name TEXT NOT NULL DEFAULT '',
        parent_zotero_id INTEGER,
        updated_at REAL NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS collection_documents(
        collection_id INTEGER NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
        doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        PRIMARY KEY(collection_id, doc_id)
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_coll_doc_doc ON collection_documents(doc_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_tags_name ON tags(name)",
)

# ── v5：一个条目 = 一条文档，译文/附件作为「变体」挂在同一文档下 ──────
# Zotero 是「父条目 + 子附件」模型：父条目存书目，子附件才是 PDF（原文一份、
# 译文可能多份）。旧实现把每个 PDF 附件都拍平成独立文档，于是同一篇论文在书架上
# 出现两三条（原文 / 【译文】 / 【译文2】），还能对译文再翻译 —— 查找更混乱。
# v5 把附件收进变体表，书架上一条论文只占一行。
_SCHEMA_V5: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS document_variants(
        id INTEGER PRIMARY KEY,
        doc_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        kind TEXT NOT NULL DEFAULT 'translation',
        label TEXT NOT NULL DEFAULT '',
        path TEXT NOT NULL DEFAULT '',
        zotero_key TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS ix_variant_doc ON document_variants(doc_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS ix_variant_path ON document_variants(path)",
)

_MIGRATIONS: dict[int, tuple[str, ...]] = {
    1: _SCHEMA_V1,
    2: _SCHEMA_V2,
    3: _SCHEMA_V3,
    4: _SCHEMA_V4,
    5: _SCHEMA_V5,
}


# ── 连接与初始化 ─────────────────────────────────────────────────────────

def connect(db_path: Path) -> sqlite3.Connection:
    """打开连接并设置 PRAGMA（WAL / 外键 / 行工厂）。"""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def initialize(conn: sqlite3.Connection) -> int:
    """确保库结构为当前版本；返回初始化后的版本号。"""
    current = schema_version(conn)
    if current > SCHEMA_VERSION:
        raise RuntimeError(
            f"数据库版本 {current} 高于本程序支持的 {SCHEMA_VERSION}，"
            "请升级 FormTransPDF（或换用较新的版本打开）"
        )
    if current == SCHEMA_VERSION:
        return current

    # 逐级升级：空库从 v0 依次跑到最新版，老库只补缺失的那几级。
    # 旧实现只执行「最新版」的语句，一旦有 v2 的 ALTER 就会在空库上炸掉。
    with transaction(conn):
        for version in range(current + 1, SCHEMA_VERSION + 1):
            for stmt in _MIGRATIONS[version]:
                conn.execute(stmt)
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    logger.info("文档库 schema：v%d -> v%d", current, SCHEMA_VERSION)
    return SCHEMA_VERSION


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """显式事务；异常时回滚。"""
    conn.execute("BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


class Library:
    """文档库门面：持有连接、目录与各仓储。

    root 目录布局：
        root/library.db
        root/documents/<uid>/...
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.documents_dir = self.root / DOCUMENTS_DIRNAME
        self.documents_dir.mkdir(exist_ok=True)
        self.trash_dir = self.root / TRASH_DIRNAME
        self.db_path = self.root / DB_FILENAME
        self._conn = connect(self.db_path)
        initialize(self._conn)
        self._documents = None
        self._translations = None
        self._session = None
        self._tasks = None
        self._taxonomy = None

    # ── 访问器 ─────────────────────────────────────────────
    @property
    def conn(self) -> sqlite3.Connection:
        return self._conn

    def document_dir(self, uid: str) -> Path:
        """某篇文档的产物目录（懒创建）。"""
        d = self.documents_dir / uid
        d.mkdir(parents=True, exist_ok=True)
        return d

    def transaction(self):
        return transaction(self._conn)

    # ── 仓储（懒加载，避免模块间循环导入）───────────────
    @property
    def documents(self):
        if self._documents is None:
            from .documents import DocumentRepository

            self._documents = DocumentRepository(self)
        return self._documents

    @property
    def translations(self):
        if self._translations is None:
            from .translations import TranslationRepository

            self._translations = TranslationRepository(self)
        return self._translations

    @property
    def session(self):
        if self._session is None:
            from .session import SessionRepository

            self._session = SessionRepository(self)
        return self._session

    @property
    def tasks(self):
        if self._tasks is None:
            from .tasks import TaskRepository

            self._tasks = TaskRepository(self)
        return self._tasks

    @property
    def taxonomy(self):
        """Zotero 集合树 + 标签（书架侧栏筛选用）。"""
        if self._taxonomy is None:
            from .taxonomy import TaxonomyRepository

            self._taxonomy = TaxonomyRepository(self)
        return self._taxonomy

    def count_translated_documents(self) -> int:
        """有译文的文档数 —— 全应用唯一口径。

        两种来源并存：迁移/老结果只有 documents.status='done'（没有 translations 行），
        新翻译会同时写 translations。只查任何一边都会漏，取两者的较大值。
        """
        try:
            by_status = int(
                self.conn.execute(
                    "SELECT COUNT(*) FROM documents"
                    " WHERE deleted_at IS NULL AND status = 'done'"
                ).fetchone()[0]
            )
        except Exception:  # noqa: BLE001 - 库未就绪时按 0 计
            by_status = 0
        try:
            by_output = len(self.translations.doc_ids_with_output())
        except Exception:  # noqa: BLE001
            by_output = 0
        return max(by_status, by_output)

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001 - 关闭失败不阻塞退出
            logger.warning("关闭文档库连接失败", exc_info=True)

    def __enter__(self) -> "Library":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
