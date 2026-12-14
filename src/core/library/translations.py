"""
译文产物仓储（translations 表）+ 文档目录内的产物扫描。

产物命名沿用既有约定，便于兼容旧数据：
    {base}.zh.dual.pdf / {base}.zh.mono.pdf / {base}.zh.glossary.csv
    粗糙翻译缓存：{内容指纹前32位}.rough.json
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from .db import Library, transaction
from .models import Translation

logger = logging.getLogger(__name__)

DUAL_SUFFIX = ".dual.pdf"
MONO_SUFFIX = ".mono.pdf"
GLOSSARY_SUFFIX = ".glossary.csv"
ROUGH_SUFFIX = ".rough.json"

KIND_DUAL = "dual"
KIND_MONO = "mono"
KIND_GLOSSARY = "glossary"
KIND_ROUGH = "rough"


def _now() -> float:
    return time.time()


class TranslationRepository:
    """一篇文档可有多条译文（换引擎 / 换语言 / 重译都保留）。"""

    def __init__(self, lib: Library) -> None:
        self._lib = lib

    def upsert(
        self,
        doc_id: int,
        *,
        lang_in: str = "en",
        lang_out: str = "zh",
        translator: str = "",
        model: str = "",
        output_mode: str = "dual",
        rel_dir: str = "",
        status: str = "done",
        error: str = "",
    ) -> Translation:
        """登记一次翻译；同 (文档, 语言, 引擎, 模型) 覆盖，不同组合各自保留。"""
        with transaction(self._lib.conn) as conn:
            row = conn.execute(
                "SELECT * FROM translations WHERE doc_id = ? AND lang_in = ?"
                " AND lang_out = ? AND translator = ? AND model = ?",
                (doc_id, lang_in, lang_out, translator, model),
            ).fetchone()
            if row is None:
                cur = conn.execute(
                    """
                    INSERT INTO translations(
                        doc_id, lang_in, lang_out, translator, model,
                        output_mode, rel_dir, status, error, created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?)
                    """,
                    (doc_id, lang_in, lang_out, translator, model,
                     output_mode, rel_dir, status, error, _now()),
                )
                new_id = int(cur.lastrowid or 0)
            else:
                new_id = int(row["id"])
                conn.execute(
                    "UPDATE translations SET output_mode = ?, rel_dir = ?,"
                    " status = ?, error = ? WHERE id = ?",
                    (output_mode, rel_dir, status, error, new_id),
                )
            doc_row = conn.execute(
                "SELECT * FROM translations WHERE id = ?", (new_id,)
            ).fetchone()
        return Translation.from_row(doc_row)

    def list_for_doc(self, doc_id: int) -> list[Translation]:
        rows = self._lib.conn.execute(
            "SELECT * FROM translations WHERE doc_id = ? ORDER BY created_at DESC",
            (doc_id,),
        )
        return [Translation.from_row(r) for r in rows]

    def latest(self, doc_id: int, *, lang_out: str = "zh") -> Translation | None:
        """最新的可用译文（优先 status=done）。"""
        rows = self._lib.conn.execute(
            "SELECT * FROM translations WHERE doc_id = ? AND lang_out = ?"
            " ORDER BY (status = 'done') DESC, created_at DESC LIMIT 1",
            (doc_id, lang_out),
        )
        row = rows.fetchone()
        return Translation.from_row(row) if row else None

    def delete_for_doc(self, doc_id: int) -> None:
        with transaction(self._lib.conn) as conn:
            conn.execute("DELETE FROM translations WHERE doc_id = ?", (doc_id,))

    # ── 产物文件 ────────────────────────────────────────────

    def artifact_dir(self, translation: Translation) -> Path:
        doc = self._lib.conn.execute(
            "SELECT uid FROM documents WHERE id = ?", (translation.doc_id,)
        ).fetchone()
        if doc is None:
            raise LookupError(f"文档 #{translation.doc_id} 不存在")
        base = self._lib.documents_dir / str(doc["uid"])
        return base / translation.rel_dir if translation.rel_dir else base

    def scan_artifacts(self, doc_id: int) -> dict[str, Path]:
        """扫描文档目录，返回 {kind: path}；同 kind 多个时取最新。"""
        row = self._lib.conn.execute(
            "SELECT uid FROM documents WHERE id = ?", (doc_id,)
        ).fetchone()
        if row is None:
            return {}
        base = self._lib.documents_dir / str(row["uid"])
        if not base.is_dir():
            return {}

        found: dict[str, Path] = {}
        mapping = (
            (DUAL_SUFFIX, KIND_DUAL),
            (MONO_SUFFIX, KIND_MONO),
            (GLOSSARY_SUFFIX, KIND_GLOSSARY),
            (ROUGH_SUFFIX, KIND_ROUGH),
        )
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            name = path.name
            for suffix, kind in mapping:
                if name.endswith(suffix):
                    prev = found.get(kind)
                    if prev is None or path.stat().st_mtime > prev.stat().st_mtime:
                        found[kind] = path
                    break
        return found

    def doc_ids_with_output(self, *, lang_out: str = "zh") -> set[int]:
        """一次查出"有译文产物"的文档 id 集合。

        列表页不能对每一行都 scan_artifacts（449 行 = 449 次目录遍历），
        这里用一条 SQL 拿到集合，列表直接查表。
        """
        rows = self._lib.conn.execute(
            "SELECT DISTINCT doc_id FROM translations WHERE status = 'done' AND lang_out = ?",
            (lang_out,),
        )
        return {int(r[0]) for r in rows}

    def has_translation(self, doc_id: int) -> bool:
        found = self.scan_artifacts(doc_id)
        return KIND_DUAL in found or KIND_MONO in found
