"""
旧数据迁移：把平铺的 output/ 目录导成「一文档一目录」的文档库。

旧命名约定（沿用，不破坏）：
    {base}.zh.dual.pdf / {base}.zh.mono.pdf / {base}.zh.glossary.csv
    {base}.zh.srcinfo.json            ← sidecar，含源文件指纹与路径
    rough_cache/<指纹前32位>.rough.json
关水印后 BabelDoc 会在 {base} 后插入 .no_watermark，需要剥离后再分组。

迁移原则：只移动不删除；识别不了的残留文件留在原目录并写进报告。
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .db import Library, transaction

logger = logging.getLogger(__name__)

# app_meta 里的"已导入"标记：保证旧数据只搬一次
MARKER_KEY = "legacy_output_imported"

SIDECAR_SUFFIX = ".zh.srcinfo.json"
KNOWN_SUFFIXES = (
    ".zh.dual.pdf",
    ".zh.mono.pdf",
    ".zh.glossary.csv",
    SIDECAR_SUFFIX,
)
NO_WATERMARK = ".no_watermark"
ROUGH_CACHE_DIR = "rough_cache"


@dataclass
class MigrationReport:
    """迁移结果摘要（用于 UI 提示与日志）。"""

    groups: int = 0
    imported: int = 0
    reused: int = 0
    files_moved: int = 0
    without_sidecar: int = 0
    rough_moved: int = 0
    leftovers: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors

    def summary(self) -> str:
        return (
            f"发现 {self.groups} 组结果，导入 {self.imported} 篇，"
            f"复用已有 {self.reused} 篇，移动 {self.files_moved} 个文件"
            + (f"，其中 {self.without_sidecar} 组缺 sidecar（指纹待补全）" if self.without_sidecar else "")
            + (f"，粗糙缓存 {self.rough_moved} 个" if self.rough_moved else "")
        )


def _split_base(filename: str) -> tuple[str, str] | None:
    """从文件名解析 (base, kind)；不认识返回 None。"""
    for suffix in KNOWN_SUFFIXES:
        if filename.endswith(suffix):
            base = filename[: -len(suffix)]
            if base.endswith(NO_WATERMARK):
                base = base[: -len(NO_WATERMARK)]
            return base, suffix
    return None


def _read_sidecar(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - sidecar 损坏不应中断迁移
        logger.warning("sidecar 解析失败：%s", path, exc_info=True)
        return {}


def migrate_once(library: Library, output_dir: Path | str) -> MigrationReport | None:
    """只把旧 output/ 导一次：已标记过直接返回 None。

    成功后写 app_meta 标记，避免每次启动重扫，也避免"用户已删除的记录被旧目录搬回"。
    什么也没搬到时不留标记（下次启动再检查一次）。
    """
    row = library.conn.execute(
        "SELECT value FROM app_meta WHERE key = ?", (MARKER_KEY,)
    ).fetchone()
    if row is not None:
        return None

    report = import_legacy_output(library, output_dir)
    if report.ok and (report.groups or report.rough_moved):
        import time

        with transaction(library.conn) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_meta(key, value) VALUES(?, ?)",
                (MARKER_KEY, str(time.time())),
            )
    return report


def import_legacy_output(library: Library, output_dir: Path | str) -> MigrationReport:
    """把 output/ 里的历史结果导入文档库（幂等：同一内容只会登记一次）。"""
    output_dir = Path(output_dir)
    report = MigrationReport()
    if not output_dir.is_dir():
        report.errors.append(f"目录不存在：{output_dir}")
        return report

    # ── 1. 按 base 分组 ────────────────────────────────────
    groups: dict[str, dict[str, Path]] = {}
    for path in sorted(output_dir.iterdir()):
        if not path.is_file():
            continue
        parsed = _split_base(path.name)
        if parsed is None:
            report.leftovers.append(path.name)
            continue
        base, suffix = parsed
        groups.setdefault(base, {})[suffix] = path

    report.groups = len(groups)
    docs = library.documents

    # ── 2. 逐组导入 ────────────────────────────────────────
    for base, files in groups.items():
        sidecar_path = files.get(SIDECAR_SUFFIX)
        info = _read_sidecar(sidecar_path) if sidecar_path else {}
        if not info:
            report.without_sidecar += 1

        try:
            doc, created = docs.add_reference(
                title=base,
                source_path=str(info.get("source_path", "") or ""),
                source_name=str(info.get("source_name", "") or f"{base}.pdf"),
                content_hash=str(info.get("source_hash", "") or ""),
                bytes_hash=str(info.get("source_bytes_hash", "") or ""),
                status="done",
            )
        except Exception as exc:  # noqa: BLE001 - 单组失败不中断整体迁移
            report.errors.append(f"{base}: {exc}")
            continue

        if created:
            report.imported += 1
        else:
            report.reused += 1

        target_dir = library.document_dir(doc.uid)
        for suffix, src in files.items():
            dst = target_dir / src.name
            try:
                if dst.exists():
                    dst.unlink()
                shutil.move(str(src), str(dst))
                report.files_moved += 1
            except OSError as exc:
                report.errors.append(f"{src.name}: {exc}")

    # ── 3. 粗糙翻译缓存 ────────────────────────────────────
    report.rough_moved = _migrate_rough_cache(library, output_dir / ROUGH_CACHE_DIR)

    logger.info("旧数据迁移：%s", report.summary())
    return report


def _doc_hashes(library: Library) -> list[tuple[str, str]]:
    """未删除且有指纹的文档：(uid, content_hash)。"""
    rows = library.conn.execute(
        "SELECT uid, content_hash FROM documents"
        " WHERE deleted_at IS NULL AND content_hash <> ''"
    )
    return [(str(r["uid"]), str(r["content_hash"])) for r in rows]


def _migrate_rough_cache(library: Library, cache_dir: Path) -> int:
    """把 rough_cache/<指纹前32位>.rough.json 归入对应文档目录。"""
    if not cache_dir.is_dir():
        return 0
    moved = 0
    for path in sorted(cache_dir.iterdir()):
        if not path.is_file() or not path.name.endswith(".rough.json"):
            continue
        prefix = path.name[: -len(".rough.json")]
        # 缓存文件名 = 内容指纹前 32 位。正常是 hash 以 prefix 开头；
        # 也兼容 hash 本身较短（旧数据/测试）的情形，故双向判断。
        uid = None
        for cand_uid, cand_hash in _doc_hashes(library):
            if cand_hash and (cand_hash.startswith(prefix) or prefix.startswith(cand_hash)):
                uid = cand_uid
                break
        if uid is None:
            continue
        target_dir = library.document_dir(uid)
        dst = target_dir / path.name
        try:
            if dst.exists():
                dst.unlink()
            shutil.move(str(path), str(dst))
            moved += 1
        except OSError:
            logger.warning("移动粗糙缓存失败：%s", path, exc_info=True)
    try:
        cache_dir.rmdir()      # 空了就删，非空则留着
    except OSError:
        pass
    return moved
