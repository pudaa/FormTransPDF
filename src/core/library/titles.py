"""
标题译文 —— 把论文标题译成中文，供书架用淡色小字展示。

为什么单独一层：
- 标题是短文本，走文本翻译通道（core/translation/text.py），不经过 BabelDoc；
- 结果落 documents.title_zh + title_zh_source，书架只负责读字段；
- 引擎/网络不可用时静默跳过 —— 书架绝不能因为译文缺失而变慢或报错。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable
from typing import Any

from .db import Library
from .models import Document

logger = logging.getLogger(__name__)

MAX_TITLE_CHARS = 240      # 超长标题先截断（带副标题串的英文名很常见）
DEFAULT_BATCH = 24         # 单批上限：启动时别把额度一次烧光


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))


def needs_title_zh(doc: Document) -> bool:
    """是否需要补标题译文（已有译文、或标题本身是中文，都不需要）。"""
    title = (doc.title or "").strip()
    return bool(title) and not (doc.title_zh or "").strip() and not _has_cjk(title)


def pending_titles(
    library: Library,
    limit: int = DEFAULT_BATCH,
    *,
    only_translated: bool = False,
) -> list[Document]:
    """取待补标题译文的文档：已译过的优先，其次最近打开过的。

    only_translated=True 时只挑已有译文的文档（对应配置 done_only：
    只给真正读过的论文补标题，不替整个库花翻译额度）。
    """
    clause = " AND status = 'done'" if only_translated else ""
    rows = library.conn.execute(
        "SELECT * FROM documents"
        " WHERE deleted_at IS NULL AND title_zh = '' AND title <> ''" + clause +
        " ORDER BY (status = 'done') DESC, COALESCE(last_read_at, 0) DESC, id DESC"
        " LIMIT ?",
        (int(max(limit, 1)) * 2,),   # 多取一些，中文标题要在 Python 侧筛掉
    ).fetchall()
    docs = [Document.from_row(row) for row in rows]
    # SQL 里判断不了汉字，这里用同一套 needs_title_zh 口径过滤（中文标题不需要译文）
    return [doc for doc in docs if needs_title_zh(doc)][: int(max(limit, 1))]


def make_title_translator(profile: Any) -> Callable[[str], str]:
    """把异步文本翻译包成「同步单条翻译」，供后台线程调用。"""
    from src.core.translation.text import normalize_translation_profile, translate_text

    resolved = normalize_translation_profile(profile)

    def _translate(title: str) -> str:
        text = title.strip()[:MAX_TITLE_CHARS]
        return asyncio.run(
            translate_text(
                text,
                resolved,
                resolved.lang_in,
                resolved.lang_out,
                is_heading=True,
            )
        )

    return _translate


def translate_titles(
    library: Library,
    translate_fn: Callable[[str], str] | None = None,
    *,
    limit: int = DEFAULT_BATCH,
    docs: Iterable[Document] | None = None,
    only_translated: bool = False,
) -> int:
    """补一批标题译文，返回成功条数。失败静默跳过（下次再试）。"""
    if translate_fn is None:
        return 0
    candidates = (
        list(docs)
        if docs is not None
        else pending_titles(library, limit, only_translated=only_translated)
    )
    done = 0
    for doc in candidates:
        if not needs_title_zh(doc):
            continue
        try:
            text = (translate_fn(doc.title) or "").strip()
        except Exception:  # noqa: BLE001 - 引擎未就绪/网络失败只跳过这一条
            logger.debug("标题翻译失败：doc=%s", doc.id, exc_info=True)
            continue
        if not text:
            continue
        library.documents.set_title_zh(doc.id, text, source="engine")
        done += 1
    if done:
        logger.info("标题译文：补 %d 条", done)
    return done
