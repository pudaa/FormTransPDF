"""
真实论文覆盖层校验 — 「拿到译文后，该处原文必须完全不可见」。

不调 LLM、不联网：用本机 Zotero 真实学术 PDF，注入可控长度的中文译文，
跑项目真实的 build_segments + TextOverlay._render_page_pixmap，然后做
**像素级白底覆盖校验**：

    覆盖层 QPixmap 初始全透明；白底 fillRect / 译文 drawText 都是不透明的。
    因此某个原文行的 bbox 内，只要存在 alpha < 250 的像素，就说明该处
    覆盖层没有画到东西 —— 原文会透出来。这个判据与译文内容无关，可量化。

场景（不按栏数分策略，全部统一）：
    partial_*   : 只有部分段有译文 → 有译文段必须遮盖，无译文段允许露出原文
    complete_*  : 全部段都有译文（翻译完成态）→ 每个原文行都必须被遮盖
    short/normal/long/extreme : 译文长度 ×0.25 / ×0.55 / ×1.4 / ×3.0，压极端情况

产出：
    output/cover_validation/validation_report.json   逐段量化结果
    output/cover_validation/*.png                    真实 PDF 页 + 覆盖层合成图

用法：
    python scripts/validate_cover_real_papers.py
    python scripts/validate_cover_real_papers.py --quick      # 只跑 3 篇样本
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fitz
import numpy as np
from PySide6.QtCore import QRectF
from PySide6.QtGui import QFontDatabase, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

sys.path.insert(0, r"D:/Codes/FormTransPDF")

from src.ui.pdf.cover import build_segments, COVER_TRANSLATED  # noqa: E402
from src.ui.pdf.text_overlay import TextOverlay, _rect_overlap_ratio  # noqa: E402

ROOT = r"D:/AppData/ZoteroData/storage"
OUT = Path(r"D:/Codes/FormTransPDF/output/cover_validation")
VIEW_W = 1109.0          # 与 repro_brown_layout / repro_real_paper 一致
ALPHA_OK = 250           # 不透明阈值
COVER_MIN_FONT_PX = 6.5  # 与 text_overlay 常量一致
SEG_MIN_WIDTH = 6.0
SEG_GAP = 4.0

# ── 样本：按 survey_pdf_complexity.py 的复杂度梯度挑选（均为真实论文）──
# 标签 / 文件 glob / 说明
SAMPLES = [
    ("simple_wood",       "**/Wood 等 - 1976 - The Role of Tutoring in Problem Solving.pdf", "最简单单栏 59spans/页"),
    ("simple_springer",   "**/s11409-022-09314-x.pdf",                                   "现代单栏期刊"),
    ("classic_brown",     "**/Brown 等 - 1989 - Situated Cognition and the Culture of Learning.pdf", "经典英文双栏"),
    ("greeno_1993",       "**/Greeno和Moore - 1993 - Situativity and Symbols*.pdf",      "双栏 + 大字号标题"),
    ("cnki_tiny_font",    "**/教育强国视角下教育公平的时空演变规律*.pdf",                  "CNKI 双栏 / min2.6pt / 52%小字 / 577绘图"),
    ("dense_cn",          "**/基于会话代理的协作问题解决能力测评工具设计与效果验证_吴忭.pdf", "1263 spans/页 + 12图"),
    ("weird_fonts",       "**/面向智能时代的中小学在线教学_*.pdf",                        "96种字号 / min0.3pt"),
    ("table_heavy",       "**/ISM框架下区域中小学人工*.pdf",                              "975 绘图（表格线）"),
    ("vector_heavy",      "**/刘智 等 - 2019 - SPOC论坛*.pdf",                            "2419 绘图 / 1279 spans"),
    ("image_heavy",       "**/Ozkan和Koseler - 2009 - Multi-dimensional*.pdf",            "889 图片块"),
    ("scanned_no_text",   "**/The_Role_of_Tutoring_in_Problem_Solving.pdf",               "0 spans 纯扫描件（无文本层）"),
    ("rotated_text",      "**/Evaluating metacognitive self-reports*.zh.dual.pdf",        "242 旋转行（BabelDOC 产物，仅测极端几何）"),
]

# 译文长度档位 → 目标字符数倍率
MODES = {
    "partial_normal":  (0.55, False),   # 仅偶数段有译文
    "complete_short":  (0.25, True),
    "complete_normal": (0.55, True),
    "complete_extreme": (3.00, True),
}

ZH = (
    "本研究考察了学习者在协作问题解决过程中的认知投入与交互行为，并结合多模态数据"
    "对学习成效进行分析；结果表明，引导时机与反馈方式对知识建构具有显著影响，"
    "且该效应在不同学段与任务难度下存在差异，需要进一步结合课堂情境加以解释。"
)


def make_translation(src: str, ratio: float, idx: int) -> str:
    """生成可控长度的中英混排译文（含数字，用于压换行 / 断词逻辑）。"""
    target = max(8, int(len(src.strip()) * ratio))
    # 注意：不要加「第N段」之类的前缀 —— 那是测试夹具的痕迹，真实译文没有，
    # 会干扰视觉判断（老大 2026-11-05 指出）。
    head = ""
    body = ""
    while len(head) + len(body) < target:
        body += ZH
    text = (head + body)[:target]
    # 注入数字与英文术语，触发 WordWrap 的按词不拆逻辑
    if len(text) > 20:
        cut = len(text) // 2
        text = text[:cut] + " (Smith, 2020) 1993 " + text[cut:]
    return text.lstrip("：: ")


def extract_spans(page, page_idx: int) -> list:
    """与 src/ui/pdf/text_extractor.py 完全一致的 span 提取。"""
    spans = []
    for block_idx, block in enumerate(page.get_text("dict")["blocks"]):
        if block.get("type") != 0:
            continue
        for line in block["lines"]:
            for sp in line["spans"]:
                x0, y0, x1, y1 = sp["bbox"]
                fname = sp.get("font", "") or ""
                flags = int(sp.get("flags", 0) or 0)
                low = fname.lower()
                spans.append(SimpleNamespace(
                    page=page_idx, text=sp["text"],
                    pdf_x=x0, pdf_y=y0,
                    pdf_width=x1 - x0, pdf_height=y1 - y0,
                    font_size=sp.get("size", 10.0),
                    block_id=block_idx, content_rect=None,
                    font_name=fname,
                    bold=bool(flags & 16) or "bold" in low,
                    italic=bool(flags & 2) or "italic" in low or "oblique" in low,
                    serif=bool(flags & 4),
                    color=int(sp.get("color", 0) or 0),
                ))
    return spans


def extract_obstacles(page) -> list:
    """图片块 + 矢量图（表格线）区域，供极小字合并避让。PDF 坐标。"""
    out = []
    for block in page.get_text("dict")["blocks"]:
        if block.get("type") != 1:
            continue
        bb = block.get("bbox")
        if bb and (bb[2] - bb[0]) * (bb[3] - bb[1]) > 400:
            out.append(tuple(bb))
    try:
        for d in page.get_drawings():
            r = d.get("rect")
            if r is None:
                continue
            if max(r.width, r.height) < 8 and r.width * r.height < 100:
                continue
            out.append((r.x0, r.y0, r.x1, r.y1))
    except Exception:
        pass
    return out


def qimage_alpha(pix: QPixmap) -> tuple[np.ndarray, float]:
    """QPixmap → (alpha 矩阵, dpr)。按 bytesPerLine 处理行尾 padding。"""
    img = pix.toImage().convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    ptr = img.constBits()
    buf = np.frombuffer(ptr, dtype=np.uint8, count=img.bytesPerLine() * h)
    buf = buf.reshape(h, img.bytesPerLine())[:, : w * 4].reshape(h, w, 4)
    return buf[:, :, 3].copy(), pix.devicePixelRatioF()


def rect_coverage(alpha: np.ndarray, rect: tuple[float, float, float, float],
                  dpr: float) -> float:
    """矩形内 alpha >= ALPHA_OK 的像素占比；越界部分按未覆盖计。"""
    x, y, w, h = [v * dpr for v in rect]
    x0, y0 = int(max(0, x)), int(max(0, y))
    x1, y1 = int(min(alpha.shape[1], x + w)), int(min(alpha.shape[0], y + h))
    if x1 <= x0 or y1 <= y0:
        return 0.0
    sub = alpha[y0:y1, x0:x1]
    return float(np.count_nonzero(sub >= ALPHA_OK)) / sub.size


def line_rects_local(seg, scale: float, origin_x: float, origin_y: float) -> list:
    """复现 _render_page_pixmap 里 line_rects → 页面局部坐标的换算。"""
    r = seg.content_rect.translated(-origin_x, -origin_y)
    out = []
    for (x0_p, y0_p, x1_p, y1_p) in (seg.line_rects or []):
        out.append((
            r.x() + (x0_p - seg.pdf_x) * scale,
            r.y() + (y0_p - seg.pdf_y) * scale,
            (x1_p - x0_p) * scale,
            (y1_p - y0_p) * scale,
        ))
    if not out:
        out = [(r.x(), r.y(), r.width(), r.height())]
    return out


def build_composite(fitz_page, overlay_pix: QPixmap, scale: float) -> QPixmap:
    """真实 PDF 页 + 覆盖层 → 合成图（用于人工目视确认）。"""
    pm = fitz_page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    qimg = QImage(pm.samples, pm.width, pm.height, pm.stride, QImage.Format_RGB888).copy()
    base = QPixmap.fromImage(qimg)
    p = QPainter(base)
    p.drawPixmap(0, 0, overlay_pix)
    p.end()
    return base


def run_one(pdf_path: str, tag: str, page_idx: int, mode: str,
            overlay: TextOverlay, save_image: bool) -> dict:
    ratio, all_translated = MODES[mode]
    doc = fitz.open(pdf_path)
    if page_idx >= len(doc):
        doc.close()
        return {}
    page = doc[page_idx]
    page_w, page_h = float(page.rect.width), float(page.rect.height)
    scale = VIEW_W / page_w
    W, H = VIEW_W, page_h * scale
    L = SimpleNamespace(page_num=page_idx, rect=QRectF(0, 0, W, H), scale=scale)

    spans = extract_spans(page, page_idx)
    segs = build_segments(spans)
    for idx, seg in enumerate(segs):
        seg.content_rect = QRectF(
            seg.pdf_x * scale, seg.pdf_y * scale,
            seg.pdf_width * scale, seg.pdf_height * scale,
        )
        has = all_translated or (idx % 2 == 0)
        if not has:
            seg.display_text = None
        elif getattr(seg, "is_heading", False):
            # 标题用真实长度的短译（按字符比例生成会把大字号标题撑爆，
            # 产生"标题被砍一半"的假象，干扰视觉判断）
            seg.display_text = "教学在问题解决中的作用"
        else:
            seg.display_text = make_translation(seg.text, ratio, idx)

    pix = overlay._render_page_pixmap(page_idx, L, segs, spans)
    alpha, dpr = qimage_alpha(pix)

    # 字号 / 跳过段统计（复现渲染里的前置判断）
    next_x = overlay._compute_next_x(segs, float(W), L.rect.topLeft())
    # 修复后：只有「段本身窄到无法绘制」才会跳过；字号/可用宽度不足改为
    # 放大到可读下限 / 给最小行宽，不再留无字白块。
    skipped = 0
    tiny_font = 0
    for seg in segs:
        r = seg.content_rect
        base_px = seg.font_size * scale
        if r.width() < SEG_MIN_WIDTH:
            skipped += 1
        if base_px < 10.0:
            tiny_font += 1  # 原始字号不足、被放大到 _FIT_MIN_FONT_PX 绘制的段

    per_seg = []
    for idx, seg in enumerate(segs):
        if seg.display_text is None:
            continue
        rects = line_rects_local(seg, scale, L.rect.x(), L.rect.y())
        covs = [rect_coverage(alpha, r, dpr) for r in rects]
        per_seg.append({
            "idx": idx,
            "lines": len(rects),
            "min_line_cover": round(min(covs), 4) if covs else 0.0,
            "mean_line_cover": round(sum(covs) / len(covs), 4) if covs else 0.0,
            "leaked_lines": sum(1 for c in covs if c < 0.995),
            "font_px": round(seg.font_size * scale, 1),
        })

    # ── 游离 span：紧邻有译文段的必须被盖（2026-11-05 约束）──
    seg_boxes = [
        seg.content_rect.translated(-L.rect.x(), -L.rect.y()) for seg in segs
    ]
    translated_boxes = [
        seg.content_rect.translated(-L.rect.x(), -L.rect.y())
        for seg in segs if seg.display_text is not None
    ]
    orphan_total = orphan_should = orphan_leaked = 0
    for sp in spans:
        if not (getattr(sp, "text", "") or "").strip():
            continue
        sr = QRectF(sp.pdf_x * scale, sp.pdf_y * scale,
                    sp.pdf_width * scale, sp.pdf_height * scale)
        if any(sr.intersects(b) and _rect_overlap_ratio(sr, b) > 0.95
               for b in seg_boxes):
            continue  # 已落在段框内
        orphan_total += 1
        if not overlay._is_adjacent_to_translated(sr, translated_boxes):
            continue
        orphan_should += 1
        if rect_coverage(alpha, (sr.x(), sr.y(), sr.width(), sr.height()), dpr) < 0.99:
            orphan_leaked += 1

    result = {
        "tag": tag, "pdf": os.path.basename(pdf_path), "page": page_idx,
        "mode": mode, "page_pt": [round(page_w, 1), round(page_h, 1)],
        "scale": round(scale, 3),
        "spans": len(spans), "segments": len(segs),
        "translated_segments": len(per_seg),
        "skipped_segments": skipped,
        "tiny_font_segments": tiny_font,
        "orphan_spans": orphan_total,
        "orphan_should_cover": orphan_should,
        "orphan_leaked": orphan_leaked,
        "leaked_segments": sum(1 for s in per_seg if s["min_line_cover"] < 0.995),
        "leaked_lines": sum(s["leaked_lines"] for s in per_seg),
        "worst_cover": round(min((s["min_line_cover"] for s in per_seg), default=1.0), 4),
        "per_seg": per_seg,
    }

    if save_image:
        img = build_composite(page, pix, scale)
        name = f"{tag}_p{page_idx}_{mode}.png"
        img.save(str(OUT / name))
        result["image"] = name

    doc.close()
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true", help="只跑前 3 篇样本")
    ap.add_argument("--pages", type=int, default=2, help="每篇取前 N 页")
    ap.add_argument("--view-width", type=float, default=1109.0,
                    help="模拟视口宽度（改变 scale，压缩放敏感性；默认 1109）")
    args = ap.parse_args()

    global VIEW_W
    VIEW_W = args.view_width
    suffix = "" if args.view_width == 1109.0 else f"_w{int(args.view_width)}"

    OUT.mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication(sys.argv)
    for fp in (glob.glob("C:/Windows/Fonts/msyh*.ttc") +
               glob.glob("C:/Windows/Fonts/segoeui.ttf") +
               glob.glob("C:/Windows/Fonts/arial.ttf")):
        QFontDatabase.addApplicationFont(fp)

    samples = SAMPLES[:3] if args.quick else SAMPLES
    overlay = TextOverlay()
    overlay.set_cover_mode(COVER_TRANSLATED)

    results = []
    resolved = 0
    for tag, pattern, desc in samples:
        hits = sorted(glob.glob(os.path.join(ROOT, pattern), recursive=True))
        if not hits:
            print(f"[MISS] {tag}: {pattern}")
            continue
        pdf = hits[0]
        resolved += 1
        eff_tag = f"{tag}{suffix}"
        doc = fitz.open(pdf)
        n_pages = len(doc)
        doc.close()
        page_list = list(range(min(args.pages, n_pages)))
        print(f"\n== {eff_tag} | {desc} | {os.path.basename(pdf)[:64]} ({n_pages}页) ==")
        for pi in page_list:
            for mode in MODES:
                try:
                    r = run_one(pdf, eff_tag, pi, mode, overlay,
                                save_image=(pi == 0 and mode in (
                                    "partial_normal", "complete_short",
                                    "complete_normal", "complete_extreme")))
                except Exception as exc:
                    print(f"  p{pi} {mode:<18} ERROR {type(exc).__name__}: {exc}")
                    r = {"tag": eff_tag, "page": pi, "mode": mode, "error": str(exc)}
                if r:
                    results.append(r)
                    if "error" not in r:
                        print(
                            f"  p{pi} {mode:<18} seg={r['segments']:4d} 译={r['translated_segments']:4d} "
                            f"漏段={r['leaked_segments']:3d} 漏行={r['leaked_lines']:4d} "
                            f"最差覆盖={r['worst_cover']:.3f} 跳过={r['skipped_segments']:3d} "
                            f"小字={r['tiny_font_segments']:3d} 游离={r['orphan_spans']:4d} "
                            f"该盖={r['orphan_should_cover']:4d} 游离漏={r['orphan_leaked']:3d}"
                        )

    ok = [r for r in results if "error" not in r]
    report = {
        "samples_resolved": resolved,
        "cases": len(ok),
        "summary": {
            "cases_with_leak": sum(1 for r in ok if r["leaked_segments"] > 0),
            "total_leaked_lines": sum(r["leaked_lines"] for r in ok),
            "total_translated_segments": sum(r["translated_segments"] for r in ok),
            "worst_cover_overall": round(min((r["worst_cover"] for r in ok), default=1.0), 4),
        },
        "by_mode": {},
        "results": results,
    }
    for mode in MODES:
        sub = [r for r in ok if r["mode"] == mode]
        if sub:
            report["by_mode"][mode] = {
                "cases": len(sub),
                "leaked_lines": sum(r["leaked_lines"] for r in sub),
                "leaked_segments": sum(r["leaked_segments"] for r in sub),
                "worst_cover": round(min(r["worst_cover"] for r in sub), 4),
            }
    out = OUT / (f"validation_report{suffix}.json" if suffix else "validation_report.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n=== 汇总 ===")
    print(f"样本 {resolved}/{len(samples)}，用例 {len(ok)}，有漏出的用例 {report['summary']['cases_with_leak']}")
    print(f"累计漏出行 {report['summary']['total_leaked_lines']}，全局最差覆盖 {report['summary']['worst_cover_overall']}")
    for mode, s in report["by_mode"].items():
        print(f"  {mode:<18} 漏段={s['leaked_segments']:4d} 漏行={s['leaked_lines']:5d} 最差覆盖={s['worst_cover']:.3f}")
    print("报告:", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
