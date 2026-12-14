"""
封面缩略图 —— PDF 首页渲染成小图，缓存进文档目录。

放 core 的理由：渲染只依赖 PyMuPDF，与 Qt 无关，可脱离显示环境单测；
异步调度留在 ui（QThreadPool），core 只负责「把首页画进文件」。
"""

from __future__ import annotations

import logging
from pathlib import Path

from .db import Library

logger = logging.getLogger(__name__)

COVER_FILENAME = "cover.png"
# 书架封面画 40x56；按 2x 渲染保证高 DPI 不发虚
COVER_WIDTH = 96


def cover_path(library: Library, uid: str) -> Path:
    """封面缓存路径：library/documents/<uid>/cover.png（与译文产物同目录）。"""
    return library.documents_dir / uid / COVER_FILENAME


def ensure_cover(source_pdf: str | Path, dest: Path, width: int = COVER_WIDTH) -> bool:
    """渲染 PDF 首页到 dest（PNG）；已有缓存直接复用。

    只读源文件、只写缓存文件，失败返回 False（封面是装饰性资源，不该响主流程）。
    """
    dest = Path(dest)
    if dest.is_file() and dest.stat().st_size > 0:
        return True
    src = Path(str(source_pdf))
    if not src.is_file():
        return False
    try:
        import fitz  # PyMuPDF：随 pdf2zh-next 一起安装

        doc = fitz.open(str(src))
        try:
            if doc.page_count <= 0:
                return False
            page = doc.load_page(0)
            rect = page.rect
            if rect.width <= 0 or rect.height <= 0:
                return False
            zoom = float(width) / float(rect.width)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            dest.parent.mkdir(parents=True, exist_ok=True)
            # 先写临时文件再原子替换：中途退出不会留下半张图。
            # 临时名必须保留 .png 后缀 —— PyMuPDF 靠扩展名决定编码格式。
            tmp = dest.with_name(dest.stem + ".tmp.png")
            try:
                pix.save(str(tmp))
                tmp.replace(dest)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            return True
        finally:
            doc.close()
    except Exception:  # noqa: BLE001 - 缺字体/加密 PDF/损坏文件都退化为无封面
        logger.debug("生成封面失败：%s", src, exc_info=True)
        return False
