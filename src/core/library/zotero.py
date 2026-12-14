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
