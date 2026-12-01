"""
定位「有译文段仍漏出原文」的根因：未覆盖像素到底集中在哪个边缘。

复用 validate_cover_real_papers.py 的取数与 alpha 判据，对指定论文/页/段
打印逐行覆盖率、未覆盖像素在矩形内的空间分布，并复现渲染器的
next_y / next_x / avail_h / box_h / max_bottom / clip 边界。

用法：python scripts/diagnose_cover_leak.py --tag simple_wood --page 0
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

sys.path.insert(0, r"D:/Codes/FormTransPDF")

import fitz  # noqa: E402
from src.ui.pdf.cover import build_segments, COVER_TRANSLATED  # noqa: E402
from src.ui.pdf.text_overlay import TextOverlay  # noqa: E402
from validate_cover_real_papers import (  # noqa: E402
    SAMPLES, VIEW_W, ALPHA_OK, SEG_GAP, extract_spans,
    qimage_alpha, line_rects_local, make_translation,
)

_COVER_PAD = 2.0
_LINE_GAP = 3.0
_LINE_LEADING = 1.18


def edge_profile(alpha, rect, dpr):
    """返回 (按行未覆盖率列表, 按列未覆盖率列表, 总覆盖率)。"""
    x, y, w, h = [v * dpr for v in rect]
    x0, y0 = int(max(0, x)), int(max(0, y))
    x1, y1 = int(min(alpha.shape[1], x + w)), int(min(alpha.shape[0], y + h))
    if x1 <= x0 or y1 <= y0:
        return [], [], 0.0
    sub = alpha[y0:y1, x0:x1]
    good = sub >= ALPHA_OK
    rows = [round(1.0 - float(np.count_nonzero(good[i])) / good.shape[1], 3)
            for i in range(good.shape[0])]
    cols = [round(1.0 - float(np.count_nonzero(good[:, j])) / good.shape[0], 3)
            for j in range(good.shape[1])]
    return rows, cols, round(float(good.mean()), 4)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="simple_wood")
    ap.add_argument("--page", type=int, default=0)
    ap.add_argument("--top", type=int, default=3, help="打印最差的前 N 段")
    args = ap.parse_args()

    app = QApplication.instance() or QApplication(sys.argv)
    from PySide6.QtGui import QFontDatabase
    for fp in (glob.glob("C:/Windows/Fonts/msyh*.ttc") +
               glob.glob("C:/Windows/Fonts/segoeui.ttf")):
        QFontDatabase.addApplicationFont(fp)

    pattern = next((p for t, p, _ in SAMPLES if t == args.tag), None)
    if not pattern:
        print("unknown tag", args.tag)
        return 1
    pdf = sorted(glob.glob(os.path.join(r"D:/AppData/ZoteroData/storage", pattern),
                           recursive=True))[0]
    doc = fitz.open(pdf)
    page = doc[args.page]
    pw, ph = float(page.rect.width), float(page.rect.height)
    scale = VIEW_W / pw
    W, H = VIEW_W, ph * scale
    L = SimpleNamespace(page_num=args.page, rect=QRectF(0, 0, W, H), scale=scale)

    spans = extract_spans(page, args.page)
    segs = build_segments(spans)
    for idx, seg in enumerate(segs):
        seg.content_rect = QRectF(seg.pdf_x * scale, seg.pdf_y * scale,
                                  seg.pdf_width * scale, seg.pdf_height * scale)
        seg.display_text = make_translation(seg.text, 0.55, idx)

    ov = TextOverlay()
    ov.set_cover_mode(COVER_TRANSLATED)
    pix = ov._render_page_pixmap(args.page, L, segs)
    alpha, dpr = qimage_alpha(pix)

    origin = L.rect.topLeft()
    next_y = ov._compute_next_y(segs, float(H), origin)
    next_x = ov._compute_next_x(segs, float(W), origin)

    print(f"== {args.tag} p{args.page} | {os.path.basename(pdf)[:60]} ==")
    print(f"   page {pw:.0f}x{ph:.0f}pt  scale={scale:.3f}  段数={len(segs)}  dpr={dpr}")

    scored = []
    for idx, seg in enumerate(segs):
        rects = line_rects_local(seg, scale, origin.x(), origin.y())
        covs = [edge_profile(alpha, r, dpr)[2] for r in rects]
        scored.append((min(covs) if covs else 1.0, idx, seg, rects, covs))
    scored.sort(key=lambda t: t[0])

    for rank, (worst, idx, seg, rects, covs) in enumerate(scored[: args.top], 1):
        r = seg.content_rect
        ny = next_y[id(seg)] - origin.y()
        nx = next_x[id(seg)] - origin.x()
        avail_h = max(0.0, ny - r.y() - SEG_GAP)
        avail_w = max(0.0, nx - r.x() - SEG_GAP)
        orig_h = sum(rr[3] for rr in rects)
        # 渲染器的封顶逻辑（text_h 用译文行数粗估，这里只关心上界）
        box_cap = max(r.height(), avail_h)
        max_bottom_cap = min(r.y() + box_cap + 2 * _COVER_PAD, ny)
        print(f"\n── 第 {rank} 差：seg[{idx}] worst={worst:.3f}  base_px={seg.font_size*scale:.1f}")
        print(f"   原文: {seg.text[:74]!r}")
        print(f"   段框 x={r.x():.1f} y={r.y():.1f} w={r.width():.1f} h={r.height():.1f}")
        print(f"   next_y={ny:.1f} next_x={nx:.1f} avail_h={avail_h:.1f} avail_w={avail_w:.1f}")
        print(f"   orig_h(行高和)={orig_h:.1f}  box_h上限={box_cap:.1f} "
              f"max_bottom上限={max_bottom_cap:.1f}  段底={r.y()+r.height():.1f}")
        print(f"   clip: x∈[0,{nx + _COVER_PAD:.1f}]  y∈[0,{max_bottom_cap:.1f}]")
        for li, (lr, cov) in enumerate(zip(rects, covs)):
            rows, cols, _ = edge_profile(alpha, lr, dpr)
            if not rows:
                continue
            n = len(rows)
            head, tail = rows[: max(1, n // 5)], rows[-max(1, n // 5):]
            left, right = cols[: max(1, len(cols) // 10)], cols[-max(1, len(cols) // 10):]
            print(
                f"     行{li}: x={lr[0]:.1f} y={lr[1]:.1f} {lr[2]:.1f}x{lr[3]:.1f} "
                f"cover={cov:.3f} 上沿漏={max(head):.2f} 下沿漏={max(tail):.2f} "
                f"左沿漏={max(left):.2f} 右沿漏={max(right):.2f}"
            )
    doc.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
