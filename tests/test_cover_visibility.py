"""覆盖层可见性不变量（2026-11-05 硬约束）。

口径：以「该段有没有译文」为界 ——
- 有译文：该段原文的每个行 bbox 必须被不透明白底 100% 覆盖；
- 无译文：完全不画（原 PDF 透出），不得出现白底或英文补绘；
- 游离 span（未进入段落）：紧邻有译文段的必须被盖，远离的保持原样。

判据用像素 alpha：覆盖层初始全透明，白底/译文都不透明，
所以原文行 bbox 内出现 alpha < 250 即视为原文会透出。

夹具直接构造 CoverSegment，不经过 build_segments —— 本测试锁的是渲染层
不变量，避免分段算法的过滤/合并行为把几何带偏。
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QImage

from src.ui.pdf.cover import CoverSegment
from src.ui.pdf.text_overlay import TextOverlay

SCALE = 1.5
W, H = 900.0, 1200.0
ALPHA_OK = 250


def _seg(y: float, h: float, text: str) -> CoverSegment:
    seg = CoverSegment(
        page=0, text=text,
        pdf_x=72.0, pdf_y=y / SCALE,
        pdf_width=450.0, pdf_height=h / SCALE,
        font_size=10.0,
        line_rects=[
            (72.0, (y) / SCALE, 522.0, (y + 12) / SCALE),
            (72.0, (y + 16) / SCALE, 522.0, (y + 28) / SCALE),
        ],
        line_texts=[text, text],
    )
    seg.content_rect = QRectF(72.0 * SCALE, y, 450.0 * SCALE, h)
    return seg


def _fixture(translated: bool = True):
    layout = SimpleNamespace(page_num=0, rect=QRectF(0, 0, W, H), scale=SCALE)
    segs = [_seg(120.0, 42.0, "First paragraph of the paper."),
            _seg(360.0, 42.0, "Second paragraph of the paper.")]
    for i, seg in enumerate(segs):
        seg.display_text = f"第{i}段译文" if translated else None
    near = SimpleNamespace(text="(12)", pdf_x=290.0 / SCALE, pdf_y=345.0 / SCALE,
                           pdf_width=24.0 / SCALE, pdf_height=12.0 / SCALE)
    far = SimpleNamespace(text="Page 1", pdf_x=72.0 / SCALE, pdf_y=1100.0 / SCALE,
                          pdf_width=40.0 / SCALE, pdf_height=12.0 / SCALE)
    return layout, segs, [near, far]


def _alpha_of(pix) -> tuple[np.ndarray, float]:
    img = pix.toImage().convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    buf = np.frombuffer(img.constBits(), dtype=np.uint8,
                        count=img.bytesPerLine() * h)
    buf = buf.reshape(h, img.bytesPerLine())[:, : w * 4].reshape(h, w, 4)
    return buf[:, :, 3].copy(), pix.devicePixelRatioF()


def _cover(alpha: np.ndarray, rect: tuple, dpr: float) -> float:
    x, y, w, h = [v * dpr for v in rect]
    x0, y0 = int(max(0, x)), int(max(0, y))
    x1, y1 = int(min(alpha.shape[1], x + w)), int(min(alpha.shape[0], y + h))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    return float((alpha[y0:y1, x0:x1] >= ALPHA_OK).mean())


def _line_rects_local(seg: CoverSegment) -> list[tuple]:
    r = seg.content_rect
    return [
        (r.x() + (x0 - seg.pdf_x) * SCALE,
         r.y() + (y0 - seg.pdf_y) * SCALE,
         (x1 - x0) * SCALE, (y1 - y0) * SCALE)
        for (x0, y0, x1, y1) in seg.line_rects
    ]


def test_translated_segment_hides_every_original_line(qapp):
    """有译文的段：每条原文行 bbox 的 alpha 覆盖率必须为 1.0。"""
    layout, segs, spans = _fixture(translated=True)
    ov = TextOverlay()
    ov.set_cover_mode("translated")
    pix = ov._render_page_pixmap(0, layout, segs, spans)
    alpha, dpr = _alpha_of(pix)

    for seg in segs:
        for lr in _line_rects_local(seg):
            assert _cover(alpha, lr, dpr) >= 0.999, (
                f"原文行未被完全遮盖：{seg.text[:40]!r} rect={lr}"
            )


def test_untranslated_segment_is_fully_transparent(qapp):
    """未译段：完全不画，原 PDF 透出（流式期间允许看到原文）。"""
    layout, segs, spans = _fixture(translated=False)
    ov = TextOverlay()
    ov.set_cover_mode("translated")
    pix = ov._render_page_pixmap(0, layout, segs, spans)
    alpha, dpr = _alpha_of(pix)

    for seg in segs:
        r = seg.content_rect
        assert _cover(alpha, (r.x(), r.y(), r.width(), r.height()), dpr) == 0.0, (
            f"未译段不应绘制任何内容：{seg.text[:40]!r}"
        )


def test_orphan_near_translated_is_covered_far_orphan_is_not(qapp):
    """游离 span：紧邻有译文段的必须盖，远离正文的保持原样。"""
    layout, segs, spans = _fixture(translated=True)
    near, far = spans

    ov = TextOverlay()
    ov.set_cover_mode("translated")
    pix = ov._render_page_pixmap(0, layout, segs, spans)
    alpha, dpr = _alpha_of(pix)

    near_rect = (near.pdf_x * SCALE, near.pdf_y * SCALE,
                 near.pdf_width * SCALE, near.pdf_height * SCALE)
    far_rect = (far.pdf_x * SCALE, far.pdf_y * SCALE,
                far.pdf_width * SCALE, far.pdf_height * SCALE)

    assert _cover(alpha, near_rect, dpr) >= 0.999, "紧邻有译文段的游离 span 未被遮盖"
    assert _cover(alpha, far_rect, dpr) == 0.0, "远离正文的页脚不应被白底覆盖"
