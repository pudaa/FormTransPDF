"""
Zotero 论文排版复杂度普查 — 为粗糙翻译覆盖层挑选真实压力测试样本。

只读：扫描 Zotero 数据目录下所有 PDF，对前 N 页提取排版特征并打分。
目的是找出「简单 / 标准双栏 / 表格密集 / 图多 / 小字密集 / 极端混合」的
真实论文，避免只用 output/ 里的构造截图做验证。

输出：output/cover_validation/complexity_survey.json
用法：python scripts/survey_pdf_complexity.py [--root D:/AppData/ZoteroData] [--limit 0]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import fitz

OUT_DIR = Path(r"D:/Codes/FormTransPDF/output/cover_validation")


def _font_bucket(sizes: list[float]) -> dict:
    if not sizes:
        return {"kinds": 0, "min": 0.0, "max": 0.0, "small_ratio": 0.0}
    return {
        "kinds": len({round(s, 1) for s in sizes}),
        "min": round(min(sizes), 2),
        "max": round(max(sizes), 2),
        "small_ratio": round(sum(1 for s in sizes if s < 7.0) / len(sizes), 3),
    }


def analyze(path: str, max_pages: int = 3) -> dict | None:
    """对单篇 PDF 的前 max_pages 页做轻量排版特征统计。"""
    try:
        doc = fitz.open(path)
    except Exception as exc:
        return {"path": path, "error": f"{type(exc).__name__}: {exc}"}

    n_pages = len(doc)
    if n_pages == 0:
        doc.close()
        return {"path": path, "error": "empty pdf"}

    span_count = 0
    line_count = 0
    block_count = 0
    image_blocks = 0
    rotated_lines = 0
    drawings = 0
    sizes: list[float] = []
    left_lines = 0
    right_lines = 0
    full_lines = 0
    page_w = 1.0
    narrow_lines = 0

    scanned = min(max_pages, n_pages)
    for pi in range(scanned):
        page = doc[pi]
        page_w = float(page.rect.width) or 1.0
        try:
            d = page.get_text("dict")
        except Exception:
            continue
        for block in d.get("blocks", []):
            if block.get("type") != 0:
                image_blocks += 1
                continue
            block_count += 1
            for line in block.get("lines", []):
                line_count += 1
                if tuple(line.get("dir", (1, 0))) != (1, 0):
                    rotated_lines += 1
                lb = line.get("bbox")
                if lb:
                    # 行级左右栏分类：窄行靠左 / 靠右 / 全宽
                    w_ratio = (lb[2] - lb[0]) / page_w
                    if w_ratio < 0.48:
                        narrow_lines += 1
                        if lb[2] < page_w * 0.52:
                            left_lines += 1
                        elif lb[0] > page_w * 0.48:
                            right_lines += 1
                    elif w_ratio > 0.75:
                        full_lines += 1
                for sp in line.get("spans", []):
                    span_count += 1
                    sz = sp.get("size")
                    if isinstance(sz, (int, float)) and sz > 0:
                        sizes.append(float(sz))
        try:
            drawings += len(page.get_drawings())
        except Exception:
            pass

    doc.close()

    per_page = scanned
    two_col_ratio = (
        min(left_lines, right_lines) / max(1, left_lines + right_lines)
    )
    # 双栏判据：左右窄行都占相当比例
    two_col = two_col_ratio > 0.22 and (left_lines + right_lines) > 0.3 * line_count
    font = _font_bucket(sizes)

    # 复杂度：文本密度 + 双栏 + 字号种类 + 小字 + 图片 + 矢量绘图 + 旋转
    score = (
        0.22 * min(1.0, (span_count / per_page) / 350)
        + 0.24 * (1.0 if two_col else 0.0)
        + 0.14 * min(1.0, font["kinds"] / 12)
        + 0.12 * min(1.0, font["small_ratio"] / 0.35)
        + 0.10 * min(1.0, (image_blocks / per_page) / 8)
        + 0.12 * min(1.0, (drawings / per_page) / 120)
        + 0.06 * (1.0 if rotated_lines else 0.0)
    )

    return {
        "path": path,
        "name": os.path.basename(path),
        "size_mb": round(os.path.getsize(path) / 1024 / 1024, 2),
        "pages": n_pages,
        "scanned_pages": scanned,
        "spans_per_page": round(span_count / per_page, 1),
        "lines_per_page": round(line_count / per_page, 1),
        "image_blocks": image_blocks,
        "drawings": drawings,
        "rotated_lines": rotated_lines,
        "font": font,
        "left_lines": left_lines,
        "right_lines": right_lines,
        "full_lines": full_lines,
        "two_col_ratio": round(two_col_ratio, 3),
        "two_col": bool(two_col),
        "score": round(score, 4),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=r"D:/AppData/ZoteroData/storage")
    ap.add_argument("--limit", type=int, default=0, help="0 = 全部")
    ap.add_argument("--pages", type=int, default=3)
    args = ap.parse_args()

    import glob
    pdfs = sorted(glob.glob(os.path.join(args.root, "**", "*.pdf"), recursive=True))
    if args.limit:
        pdfs = pdfs[: args.limit]
    print(f"扫描 {len(pdfs)} 篇论文（前 {args.pages} 页）…")

    rows = []
    for i, p in enumerate(pdfs, 1):
        r = analyze(p, args.pages)
        if r:
            rows.append(r)
        if i % 50 == 0:
            print(f"  … {i}/{len(pdfs)}")

    ok = [r for r in rows if "error" not in r]
    bad = [r for r in rows if "error" in r]
    ok.sort(key=lambda r: r["score"], reverse=True)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / "complexity_survey.json"
    out.write_text(
        json.dumps({"total": len(rows), "failed": len(bad), "papers": ok},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(f"\n成功 {len(ok)} / 失败 {len(bad)}，报告：{out}")
    print("\n=== 复杂度 Top 20 ===")
    for r in ok[:20]:
        print(
            f"{r['score']:.3f} {'双栏' if r['two_col'] else '单栏'} "
            f"spans/p={r['spans_per_page']:5.0f} 字号{r['font']['kinds']:2d}种 "
            f"min={r['font']['min']:.1f}pt 小字={r['font']['small_ratio']:.2f} "
            f"图{r['image_blocks']:2d} 绘图{r['drawings']:4d} 旋转{r['rotated_lines']:3d} "
            f"| {r['name'][:66]}"
        )
    print("\n=== 最简单 8 篇 ===")
    for r in ok[-8:]:
        print(
            f"{r['score']:.3f} {'双栏' if r['two_col'] else '单栏'} "
            f"spans/p={r['spans_per_page']:5.0f} 绘图{r['drawings']:4d} | {r['name'][:70]}"
        )
    if bad:
        print("\n=== 打开失败 ===")
        for r in bad[:8]:
            print(" ", r["name"][:70], r["error"][:80])
    return 0


if __name__ == "__main__":
    sys.exit(main())
