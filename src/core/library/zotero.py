"""
Zotero 数据目录探测与批量登记。

策略：只登记**引用**（source_path + 标题），不复制原件、导入时不算指纹 ——
419 篇逐个算指纹要几分钟；等用户真正打开某篇时再由 import_file 补指纹。

探测顺序：
1. FORMTRANS_ZOTERO_DIR 环境变量（手动指定）
2. Zotero prefs.js 的 extensions.zotero.dataDir（权威：Zotero 允许把库放任意位置，
   本机就在 D:/AppData/ZoteroData，而 %USERPROFILE%/Zotero 只是空壳）
3. %USERPROFILE%/Zotero（仅当其中确有 storage/ 时才采用）
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import time
from difflib import SequenceMatcher
from dataclasses import dataclass
from pathlib import Path

from .db import Library, transaction
from .models import STATUS_NONE

logger = logging.getLogger(__name__)

MARKER_KEY = "zotero_imported_at"
DISABLE_ENV = "FORMTRANS_DISABLE_ZOTERO"
DIR_ENV = "FORMTRANS_ZOTERO_DIR"
_BS = chr(92)  # 反斜杠（避免在源码里写转义序列）

_PREF_RE = re.compile(
    r'user_pref\(\s*"extensions\.zotero\.dataDir"\s*,\s*"((?:[^"\\]|\\.)*)"\s*\)'
)
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
# Zotero 常见命名：「作者 等 - 2007 - 标题」；作者段可能带 "等"/"et al."
_NAME_SPLIT_RE = re.compile(
    r"^(?P<authors>.+?)\s*[-–—]\s*(?P<year>(?:19|20)\d{2})\s*[-–—]\s*(?P<title>.+)$"
)
_ETAL_RE = re.compile(r"\s*(?:等|et\s+al\.?)\s*$", re.IGNORECASE)


# Zotero 里从知网/万方抓来的条目标题常带网站后缀，书架不需要它
_SITE_SUFFIX_RE = re.compile(
    r"\s*[-–—]\s*(?:中国知网|知网|CNKI|万方数据|万方|维普网|百度学术)\s*$",
    re.IGNORECASE,
)


def _has_cjk(text: str) -> bool:
    """是否含汉字。"""
    return any("\u4e00" <= ch <= "\u9fff" for ch in (text or ""))


def _clean_zotero_title(value: str) -> str:
    """清掉条目标题里的网站后缀。"""
    return _SITE_SUFFIX_RE.sub("", (value or "").strip()).strip()


@dataclass
class ZoteroReport:
    """Zotero 导入结果摘要。"""

    data_dir: str = ""
    found: int = 0
    imported: int = 0
    skipped: int = 0

    def summary(self) -> str:
        if not self.found:
            return "未发现 Zotero 库"
        return (
            f"Zotero 库 {self.data_dir}：发现 {self.found} 篇，"
            f"新登记 {self.imported} 篇，已存在 {self.skipped} 篇"
        )


def _decode_js_string(raw: str) -> str:
    """把 prefs.js 里的 JS 字符串值还原成真实路径。"""
    text = raw.replace(_BS + _BS, _BS)
    return text.replace(_BS + '"', '"')


def _profiles_root() -> Path:
    appdata = (os.environ.get("APPDATA") or "").strip()
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / "Zotero" / "Zotero" / "Profiles"


def _read_data_dir_from_prefs() -> Path | None:
    root = _profiles_root()
    if not root.is_dir():
        return None
    for prefs in sorted(root.glob("*/prefs.js")):
        try:
            text = prefs.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        match = _PREF_RE.search(text)
        if match is None:
            continue
        raw = _decode_js_string(match.group(1)).strip()
        if not raw:
            continue
        candidate = Path(raw)
        if (candidate / "storage").is_dir():
            return candidate
    return None


def find_data_dir() -> Path | None:
    """定位 Zotero 数据目录（含 storage/ 的那一级）；找不到返回 None。"""
    override = (os.environ.get(DIR_ENV) or "").strip()
    if override:
        candidate = Path(override)
        if (candidate / "storage").is_dir():
            return candidate

    from_prefs = _read_data_dir_from_prefs()
    if from_prefs is not None:
        return from_prefs

    legacy = Path.home() / "Zotero"
    if (legacy / "storage").is_dir():
        return legacy
    return None


def iter_pdf_files(data_dir: Path) -> list[Path]:
    storage = data_dir / "storage"
    if not storage.is_dir():
        return []
    return sorted(p for p in storage.glob("*/*.pdf") if p.is_file())


def parse_metadata(pdf: Path) -> dict:
    """解析书目信息：先按「作者 - 年份 - 标题」拆，拆不动再把整个 stem 当标题。

    文件名本身是中文时直接当标题译文（title_zh），免得再花一次翻译。
    """
    stem = (pdf.stem or "").strip()
    title, authors, year = stem, "", None
    match = _NAME_SPLIT_RE.match(stem)
    if match:
        authors = _ETAL_RE.sub("", match.group("authors").strip()).strip()
        year = int(match.group("year"))
        title = match.group("title").strip()
    else:
        found = _YEAR_RE.search(stem)
        year = int(found.group(0)) if found else None
    title = title or pdf.name
    # 主标题本身就是中文 → 不需要「标题译文」，否则书架会把同一句话显示两遍
    return {"title": title, "authors": authors, "year": year, "title_zh": ""}


def _merge_meta(base: dict, extra: dict | None) -> dict:
    """文件名解析为主、Zotero 库元数据补位（中英标题按语种分派）。"""
    if not extra:
        return base
    title = base.get("title") or ""
    title_zh = base.get("title_zh") or ""
    zotero_title = _clean_zotero_title(extra.get("title") or "")
    title_is_cjk = _has_cjk(title)
    if zotero_title:
        if _has_cjk(zotero_title):
            if title_is_cjk:
                # 中英文都指向同一篇中文论文：用 Zotero 的更规范标题当主标题
                title = zotero_title
            else:
                # Zotero 里已经存了中文名 → 直接当标题译文复用，不再花额度翻译
                title_zh = title_zh or zotero_title
        elif not title_is_cjk:
            title = zotero_title
    merged = {
        "title": title,
        "authors": (extra.get("authors") or "").strip() or base.get("authors") or "",
        "year": extra.get("year") or base.get("year"),
        "title_zh": title_zh,
    }
    for field in ("publication", "doi", "abstract_note", "pages_range"):
        merged[field] = (extra.get(field) or "").strip() or (base.get(field) or "")
    return merged


def load_zotero_metadata(data_dir: Path) -> dict[str, dict]:
    """只读 Zotero 库，取每个附件（storage key）对应的条目元数据。

    返回 {附件 key: {title, authors, year, title_zh}}。Zotero 运行时库被锁，
    读失败返回空表 —— 调用方必须能容忍（退化到文件名解析）。
    """
    db_path = Path(data_dir) / "zotero.sqlite"
    if not db_path.is_file():
        return {}
    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5.0
        )
        conn.row_factory = sqlite3.Row
        # 附件 key 存在 items 表里（itemAttachments 只有 itemID/parentItemID），
        # storage 目录名用的正是 items.key。
        attachments = conn.execute(
            "SELECT ia.itemID AS itemID, it.key AS key, ia.parentItemID AS parentItemID"
            " FROM itemAttachments ia JOIN items it ON it.itemID = ia.itemID"
            " WHERE ia.parentItemID IS NOT NULL"
        ).fetchall()
        if not attachments:
            return {}
        fields: dict[int, dict[str, str]] = {}
        for row in conn.execute(
            "SELECT d.itemID AS itemID, f.fieldName AS name, v.value AS value"
            " FROM itemData d"
            " JOIN fields f ON f.fieldID = d.fieldID"
            " JOIN itemDataValues v ON v.valueID = d.valueID"
            " WHERE f.fieldName IN ("
            "'title', 'date', 'publicationTitle', 'DOI', 'abstractNote', 'pages',"
            "'conferenceName', 'publisher', 'university')"
        ):
            fields.setdefault(int(row["itemID"]), {})[str(row["name"])] = str(
                row["value"] or ""
            )
        creators: dict[int, list[str]] = {}
        for row in conn.execute(
            "SELECT ic.itemID AS itemID, c.firstName AS firstName, c.lastName AS lastName"
            " FROM itemCreators ic JOIN creators c ON c.creatorID = ic.creatorID"
            " ORDER BY ic.itemID, ic.orderIndex"
        ):
            name = " ".join(
                part
                for part in ((row["firstName"] or "").strip(), (row["lastName"] or "").strip())
                if part
            ).strip()
            if name:
                creators.setdefault(int(row["itemID"]), []).append(name)
    except Exception:  # noqa: BLE001 - 库被占用/版本差异都不该影响启动
        logger.debug("读取 Zotero 元数据失败（库被占用或结构不兼容）", exc_info=True)
        return {}
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    result: dict[str, dict] = {}
    for row in attachments:
        key = str(row["key"] or "")
        if not key:
            continue
        parent = int(row["parentItemID"])
        data = fields.get(parent, {})
        # 知网/万方抓来的标题带网站后缀，先去干净再入库
        title = _clean_zotero_title(data.get("title") or "")
        date = (data.get("date") or "").strip()
        found = _YEAR_RE.search(date)
        # 出处：期刊 > 会议 > 出版社 > 学位授予单位（Zotero 里三者互斥出现）
        publication = (
            (data.get("publicationTitle") or "").strip()
            or (data.get("conferenceName") or "").strip()
            or (data.get("publisher") or "").strip()
            or (data.get("university") or "").strip()
        )
        result[key] = {
            "title": title,
            "authors": "; ".join(creators.get(parent, [])[:8]),
            "year": int(found.group(0)) if found else None,
            "title_zh": title if title and _has_cjk(title) else "",
            "publication": publication,
            "doi": (data.get("DOI") or "").strip(),
            "abstract_note": (data.get("abstractNote") or "").strip(),
            "pages_range": (data.get("pages") or "").strip(),
        }
    logger.info("Zotero 元数据：读到 %d 个条目", len(result))
    return result


def load_zotero_taxonomy(data_dir: Path | None = None) -> dict:
    """只读 Zotero 库，取集合树与「附件 key → 集合 / 标签」映射。

    返回
        {
          "collections": [{"zotero_id", "name", "parent"}],
          "key_collections": {附件 key: [collectionID, ...]},
          "key_tags": {附件 key: ["标签名", ...]},
        }

    注意：集合归属与标签挂在**父条目**（普通文献条目）上，不在附件条目上，
    所以要用 itemAttachments.parentItemID 换算出 attachment key 对应的父条目。
    读失败返回全空结构（书架退化到「无分类」）。
    """
    empty = {"collections": [], "key_collections": {}, "key_tags": {}}
    root = Path(data_dir) if data_dir is not None else find_data_dir()
    if root is None:
        return empty
    db_path = root / "zotero.sqlite"
    if not db_path.is_file():
        return empty
    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5.0
        )
        conn.row_factory = sqlite3.Row
        collections = [
            {
                "zotero_id": int(row["collectionID"]),
                "name": str(row["collectionName"] or ""),
                "parent": (
                    int(row["parentCollectionID"])
                    if row["parentCollectionID"] is not None
                    else None
                ),
            }
            for row in conn.execute(
                "SELECT collectionID, collectionName, parentCollectionID FROM collections"
            )
        ]
        # 父条目 → 集合 / 标签
        item_collections: dict[int, list[int]] = {}
        for row in conn.execute("SELECT collectionID, itemID FROM collectionItems"):
            item_collections.setdefault(int(row["itemID"]), []).append(
                int(row["collectionID"])
            )
        item_tags: dict[int, list[str]] = {}
        for row in conn.execute(
            "SELECT it.itemID AS itemID, t.name AS name"
            " FROM itemTags it JOIN tags t ON t.tagID = it.tagID"
        ):
            name = str(row["name"] or "").strip()
            if name:
                item_tags.setdefault(int(row["itemID"]), []).append(name)
        # 附件 key → 父条目
        attachments = conn.execute(
            "SELECT ia.parentItemID AS parentItemID, it.key AS key"
            " FROM itemAttachments ia JOIN items it ON it.itemID = ia.itemID"
            " WHERE ia.parentItemID IS NOT NULL"
        ).fetchall()
    except Exception:  # noqa: BLE001 - 库被占用/结构差异都不该影响书架
        logger.debug("读取 Zotero 集合/标签失败", exc_info=True)
        return empty
    finally:
        if conn is not None:
            conn.close()

    key_collections: dict[str, list[int]] = {}
    key_tags: dict[str, list[str]] = {}
    for row in attachments:
        key = str(row["key"] or "")
        if not key:
            continue
        parent = int(row["parentItemID"])
        key_collections[key] = item_collections.get(parent, [])
        key_tags[key] = item_tags.get(parent, [])
    return {
        "collections": collections,
        "key_collections": key_collections,
        "key_tags": key_tags,
    }


def import_taxonomy(library: Library, data_dir: Path | None = None) -> dict[str, int]:
    """把 Zotero 集合/标签同步进文档库（幂等）。"""
    return library.taxonomy.sync_from_zotero(data_dir)


def import_from_zotero(library: Library, data_dir: Path | None = None) -> ZoteroReport:
    """把 Zotero storage 下的 PDF 批量登记进文档库（幂等：按路径去重）。"""
    report = ZoteroReport()
    target = data_dir or find_data_dir()
    if target is None:
        return report

    report.data_dir = str(target)
    pdfs = iter_pdf_files(target)
    report.found = len(pdfs)
    if not pdfs:
        return report

    # 优先用 Zotero 库里的真实元数据（含用户已改好的中文标题），失败才退回文件名
    meta_map = load_zotero_metadata(target)
    attachments = load_zotero_attachments(target)

    # 按「父条目」分组：一个条目只生成一条文档，其余附件登记成译文变体，
    # 这样同一篇论文在书架上只占一行（v5 的核心目的）。
    groups: dict[object, list[Path]] = {}
    for pdf in pdfs:
        info = attachments.get(pdf.parent.name)
        group_key = ("entry", info["parent"]) if info else ("file", pdf.parent.name)
        groups.setdefault(group_key, []).append(pdf)

    rows = []
    planned: list[tuple[str, list[Path]]] = []
    for files in groups.values():
        if len(files) == 1:
            primary, others = files[0], []
        else:
            keys = [f.parent.name for f in files]
            primary_key, other_keys = plan_entry(keys, attachments)
            primary = next((f for f in files if f.parent.name == primary_key), files[0])
            others = [f for f in files if f.parent.name in other_keys]
        meta = _merge_meta(parse_metadata(primary), meta_map.get(primary.parent.name))
        rows.append(
            {
                "title": meta["title"],
                "title_zh": meta["title_zh"],
                "authors": meta["authors"],
                "year": meta["year"],
                "source_name": primary.name,
                "source_path": str(primary),
                "status": STATUS_NONE,
            }
        )
        if others:
            planned.append((str(primary), others))

    imported, skipped = library.documents.add_references_bulk(rows)

    # 变体登记（只在新建/已存在的文档上补，幂等）
    variant_count = 0
    for primary_path, others in planned:
        doc = library.documents.find_by_source_path(primary_path)
        if doc is None:
            continue
        for other in others:
            key = other.parent.name
            label = str((attachments.get(key) or {}).get("title") or "").strip()
            if not label or label.lower() in ("pdf", "译文", "translation"):
                label = other.stem[:60] or "译文"
            if library.documents.add_variant(
                doc.id,
                kind="translation",
                label=label,
                path=str(other),
                zotero_key=key,
            ):
                variant_count += 1
    if variant_count:
        logger.info("Zotero 译文变体登记：%d 个", variant_count)
    report.imported = imported
    report.skipped = skipped
    logger.info("Zotero 导入：%s", report.summary())
    return report


# ── 条目 / 附件模型（v5）────────────────────────────────────────
# Zotero：父条目存书目，子附件才是 PDF。译文是父条目下的另一个附件。
# 旧实现把每个 PDF 附件拍平成独立文档 → 同一篇论文在书架上出现 2~3 行
# （原文 / 【译文】 / 【译文2】），还能对译文再翻译。

_TRANSLATION_HINTS = ("译文", "翻译", "中文版", "translated", "translate")


def looks_translated(title: str) -> bool:
    """附件标题看起来是译文（Zotero 里用户常把译文命名为「xxx 【译文】」）。"""
    lowered = (title or "").strip().lower()
    return any(h in lowered for h in _TRANSLATION_HINTS)


def load_zotero_attachments(data_dir: Path | None = None) -> dict[str, dict]:
    """{storage key: {"parent": 父条目ID, "title": 附件标题, "translated": bool}}。

    读失败返回空表（调用方退化成「每个 PDF 一条文档」的旧行为）。
    """
    root = Path(data_dir) if data_dir is not None else find_data_dir()
    if root is None:
        return {}
    db_path = root / "zotero.sqlite"
    if not db_path.is_file():
        return {}
    conn = None
    try:
        conn = sqlite3.connect(
            f"file:{db_path.as_posix()}?mode=ro&immutable=1", uri=True, timeout=5.0
        )
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT ia.itemID AS itemID, ia.parentItemID AS parent, i.key AS key,"
            " (SELECT v.value FROM itemData d"
            "   JOIN fields f ON f.fieldID = d.fieldID"
            "   JOIN itemDataValues v ON v.valueID = d.valueID"
            "  WHERE d.itemID = ia.itemID AND f.fieldName = 'title') AS att_title"
            " FROM itemAttachments ia JOIN items i ON i.itemID = ia.itemID"
            " WHERE ia.parentItemID IS NOT NULL"
        ).fetchall()
    except Exception:  # noqa: BLE001 - 库被占用/结构差异都退化成旧行为
        logger.debug("读取 Zotero 附件失败", exc_info=True)
        return {}
    finally:
        if conn is not None:
            conn.close()

    out: dict[str, dict] = {}
    for row in rows:
        key = str(row["key"] or "")
        if not key:
            continue
        title = str(row["att_title"] or "")
        out[key] = {
            "parent": int(row["parent"]),
            "title": title,
            "translated": looks_translated(title),
        }
    return out


def plan_entry(keys: list[str], attachments: dict[str, dict]) -> tuple[str, list[str]]:
    """同一个父条目下的多个附件 → (主附件 key, 其它附件 key 列表)。

    主附件优先取「不像译文」的那个；标题就是 "PDF" 的最优先（Zotero 默认命名）。
    """
    if not keys:
        return "", []
    def rank(key: str) -> tuple:
        info = attachments.get(key) or {}
        title = str(info.get("title") or "").strip().lower()
        return (bool(info.get("translated")), title != "pdf", key)

    ordered = sorted(keys, key=rank)
    return ordered[0], ordered[1:]


def collapse_translation_duplicates(
    library: Library, data_dir: Path | None = None
) -> dict[str, int]:
    """存量修复：把「同一父条目被拆成的多条文档」合并成一条（译文转为变体）。

    对每条被合并掉的文档：把它的 PDF 记成主文档的 translation 变体，然后软删除。
    幂等：第二次跑时它们已经不在 deleted_at IS NULL 里了。
    """
    attachments = load_zotero_attachments(data_dir)
    if not attachments:
        return {"groups": 0, "merged": 0, "variants": 0}

    rows = list(
        library.conn.execute(
            "SELECT id, source_path, title FROM documents"
            " WHERE deleted_at IS NULL AND source_path <> ''"
        )
    )
    by_parent: dict[int, list[dict]] = {}
    for row in rows:
        path = Path(str(row["source_path"] or ""))
        key = path.parent.name if path.parent.parent.name.lower() == "storage" else ""
        info = attachments.get(key)
        if not info:
            continue
        by_parent.setdefault(int(info["parent"]), []).append(
            {"id": int(row["id"]), "path": str(row["source_path"]), "key": key,
             "title": str(row["title"] or "")}
        )

    merged = 0
    variants = 0
    groups = 0
    for _parent, docs in by_parent.items():
        if len(docs) < 2:
            continue
        groups += 1
        # 主文档必须排除「我们自己的译文产物」（.zh.dual / rough 之类）：
        # 老大的 Zotero 里存过 BabelDoc 的输出，选错主文档会把原文降级成变体。
        candidates = [
            doc for doc in docs if not _is_our_output(Path(doc["path"]).name)
        ] or docs
        primary_key, _others = plan_entry([d["key"] for d in candidates], attachments)
        primary = next(
            (d for d in candidates if d["key"] == primary_key), candidates[0]
        )
        for doc in docs:
            if doc["id"] == primary["id"]:
                continue
            label = str((attachments.get(doc["key"]) or {}).get("title") or "").strip()
            # 附件标题常常就是 "PDF"（Zotero 默认命名），这种没信息量的用文件名代替
            if not label or label.lower() in ("pdf", "译文", "translation"):
                label = Path(doc["path"]).stem[:60] or "译文"
            if library.documents.add_variant(
                primary["id"],
                kind="translation",
                label=label,
                path=doc["path"],
                zotero_key=doc["key"],
            ):
                variants += 1
            library.documents.soft_delete(doc["id"])
            merged += 1

    if merged:
        logger.info("合并重复条目：%d 组、%d 条并入、%d 个译文变体", groups, merged, variants)
    return {"groups": groups, "merged": merged, "variants": variants}


def _normalize(text: str) -> str:
    """归一化文件名用于模糊比较：小写、去掉扩展名与所有非字母数字字符。"""
    stem = text.strip()
    lowered = stem.lower()
    for suffix in (".pdf", ".pdf.pdf"):
        if lowered.endswith(suffix):
            stem = stem[: -len(suffix)]
            lowered = stem.lower()
            break
    return "".join(ch for ch in lowered if ch.isalnum())


def _is_our_output(name: str) -> bool:
    """排除我们自己的译文产物（.zh.dual.pdf / .zh.mono.pdf 等）。"""
    lowered = name.lower()
    return ".zh." in lowered or lowered.startswith("rough")


def _candidate_keys(name: str) -> list[str]:
    """候选文件名可能带 Zotero 的「作者 - 年份 - 标题」前缀，且标题被截断，
    所以除了整体归一化，还要拆出各段单独参与匹配。"""
    keys = [_normalize(name)]
    for part in name.rsplit(".pdf", 1)[0].split(" - "):
        key = _normalize(part)
        if len(key) >= 8:
            keys.append(key)
    return [k for k in keys if k]


def _match_score(doc_key: str, cand_name: str) -> float:
    """返回 0~1 的匹配分；0 表示不像。"""
    best = 0.0
    for cand_key in _candidate_keys(cand_name):
        if doc_key.startswith(cand_key) or cand_key.startswith(doc_key):
            # 前缀关系：短的一方至少 12 个字符才可信，避免「a」「the」这类误配
            if min(len(doc_key), len(cand_key)) >= 12:
                return 1.0
        ratio = SequenceMatcher(None, doc_key, cand_key).ratio()
        if ratio > best:
            best = ratio
    return best


def _pick_candidate(doc_name: str, candidates: list[Path]) -> Path | None:
    """在候选里挑最匹配的一个：优先同名，其次归一化后互为子串。"""
    for pdf in candidates:
        if pdf.name == doc_name:
            return pdf

    key = _normalize(doc_name)
    if len(key) < 8:
        return None

    best: tuple[float, Path] | None = None
    for pdf in candidates:
        if _is_our_output(pdf.name):
            continue
        score = _match_score(key, pdf.name)
        if score < 0.85:
            continue
        if best is None or score > best[0]:
            best = (score, pdf)
    return best[1] if best else None


def relink_missing_sources(
    library: Library, data_dir: Path | None = None
) -> int:
    """把"源文件丢失"的文档重新关联到 Zotero storage 里的 PDF。

    典型场景：Zotero 数据目录整体搬过家（本机从 C:/Users/.../Zotero 搬到
    D:/AppData/ZoteroData），旧记录里的绝对路径全部失效；而且 Zotero 入库时
    会把文件重命名成「作者 - 年份 - 标题」，所以除了同名，还要能按归一化标题模糊匹配。
    """
    target = data_dir or find_data_dir()
    if target is None:
        return 0

    candidates = iter_pdf_files(target)
    if not candidates:
        return 0

    rows = library.conn.execute(
        "SELECT id, source_name FROM documents"
        " WHERE deleted_at IS NULL AND source_missing = 1 AND source_name <> ''"
    ).fetchall()

    relinked = 0
    for row in rows:
        doc_name = str(row["source_name"])
        candidate = _pick_candidate(doc_name, candidates)
        if candidate is None:
            continue
        with transaction(library.conn) as conn:
            conn.execute(
                "UPDATE documents SET source_path = ?, source_name = ?,"
                " source_missing = 0, updated_at = ? WHERE id = ?",
                (str(candidate), candidate.name, time.time(), int(row["id"])),
            )
        relinked += 1

    if relinked:
        logger.info("重新关联源文件：%d 篇", relinked)
    return relinked


def backfill_metadata(library: Library, data_dir: Path | None = None) -> int:
    """给已登记的文档补书目信息（含 Zotero 里已存在的中文标题）。

    import_once 只跑一次，历史记录永远拿不到元数据；启动时调用本函数补齐。
    标题会被重新拆成「标题 / 作者 / 年份」，所以书架不再显示
    「作者 等 - 2007 - 标题」这种整串文件名。
    """
    target = data_dir or find_data_dir()
    if target is None:
        return 0
    # 拿不到 Zotero 库（Zotero 没开过 / 结构变了）也要继续：文件名本身就能拆出
    # 「作者 - 年份 - 标题」，这比书架显示整串文件名好得多。
    meta_map = load_zotero_metadata(target)
    storage = target / "storage"
    rows = library.conn.execute(
        "SELECT id, source_path, title, title_zh FROM documents"
        " WHERE deleted_at IS NULL AND source_path <> ''"
    ).fetchall()
    updated = 0
    for row in rows:
        path = Path(str(row["source_path"]))
        parsed = parse_metadata(path)
        try:
            under_storage = True
            path.relative_to(storage)
        except ValueError:
            under_storage = False
        extra = meta_map.get(path.parent.name) if under_storage else None
        meta = _merge_meta(parsed, extra)
        existing_zh = str(row["title_zh"] or "")
        title_zh = existing_zh or meta["title_zh"] or None
        changed = library.documents.update_bibliographic(
            int(row["id"]),
            # 只有「标题仍然是原始文件名」时才替换，避免覆盖迁移过来的中文标题
            title=meta["title"] if str(row["title"] or "") == path.stem else None,
            authors=meta["authors"] or None,
            year=meta["year"] or None,
            title_zh=title_zh,
            title_zh_source="zotero" if (extra and meta["title_zh"]) else "filename",
            publication=meta.get("publication") or None,
            doi=meta.get("doi") or None,
            abstract_note=meta.get("abstract_note") or None,
            pages_range=meta.get("pages_range") or None,
        )
        if changed:
            updated += 1
    if updated:
        logger.info("补全书目信息：%d 篇", updated)
    return updated


def import_once(library: Library) -> ZoteroReport | None:
    """只导一次；已标记过、未找到库、或测试禁用时返回 None。"""
    flag = (os.environ.get(DISABLE_ENV) or "").strip().lower()
    if flag not in ("", "0", "false"):
        return None
    row = library.conn.execute(
        "SELECT value FROM app_meta WHERE key = ?", (MARKER_KEY,)
    ).fetchone()
    if row is not None:
        return None

    data_dir = find_data_dir()
    if data_dir is None:
        return None
    report = import_from_zotero(library, data_dir)
    if report.found:
        with transaction(library.conn) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_meta(key, value) VALUES(?, ?)",
                (MARKER_KEY, str(report.imported)),
            )
    return report
