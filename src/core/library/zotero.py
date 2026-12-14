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
    """从 Zotero 文件名解析标题与年份（习惯命名：作者 - 年份 - 标题）。"""
    stem = pdf.stem.strip()
    match = _YEAR_RE.search(stem)
    year = int(match.group(0)) if match else None
    return {"title": stem or pdf.name, "year": year, "authors": ""}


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

    rows = []
    for pdf in pdfs:
        meta = parse_metadata(pdf)
        rows.append(
            {
                "title": meta["title"],
                "authors": meta["authors"],
                "year": meta["year"],
                "source_name": pdf.name,
                "source_path": str(pdf),
                "status": STATUS_NONE,
            }
        )

    imported, skipped = library.documents.add_references_bulk(rows)
    report.imported = imported
    report.skipped = skipped
    logger.info("Zotero 导入：%s", report.summary())
    return report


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
