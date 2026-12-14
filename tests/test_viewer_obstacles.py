"""切标签页时 obstacles 回调崩溃的回归测试。

背景（真实故障）：_text_obstacles 原先只在 load_pdf() 里创建。切标签走的是
_activate_session()（复用会话缓存），该实例从没跑过 load_pdf，于是异步返回的
每页图元回调都在 self._text_obstacles[page] = ... 上抛 AttributeError，
用户看到的是「切换标签页后一下刷出几十个报错框，几乎无法关闭」。

修复：字段在 __init__ 建好 + _activate_session 恢复会话里的同一份 dict +
回调加 doc 有效性/属性缺失防御。
"""

from __future__ import annotations

from pathlib import Path

import fitz
import pytest

from src.ui.pdf.viewer import PDFViewer


def _make_pdf(path: Path, pages: int = 2) -> Path:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 72), f"Page {i} sample text")
    doc.save(str(path))
    doc.close()
    return path


def test_fresh_viewer_has_obstacles_store(qapp):
    """新实例（还没 load 任何文档）就必须有 _text_obstacles。"""
    viewer = PDFViewer()
    assert hasattr(viewer, "_text_obstacles")
    assert viewer._text_obstacles == {}


def test_callback_before_any_load_does_not_raise(qapp):
    """回调先到也不许抛（修复前就是这个 AttributeError）。

    没有文档时丢弃是正确行为：避让矩形只服务于当前文档的译文块排版。
    """
    viewer = PDFViewer()
    viewer._doc_id = 7
    viewer._on_obstacles_ready(3, ["rect"], 7)   # 修复前这里抛 AttributeError
    assert viewer._text_obstacles == {}


def test_stale_doc_id_is_ignored(qapp):
    viewer = PDFViewer()
    viewer._doc_id = 9
    viewer._on_obstacles_ready(1, ["rect"], 8)
    assert viewer._text_obstacles == {}


def test_tab_switch_reuses_session_obstacles(qapp, tmp_path):
    """真实场景：文档 A 打开过 → 新实例用会话缓存激活 → 回调写回同一份 dict。"""
    pdf = _make_pdf(tmp_path / "paper.pdf")
    first = PDFViewer()
    first.load_pdf(str(pdf))
    doc_id = first._doc_id
    session = first._sessions[str(pdf)]
    assert session["obstacles"] is first._text_obstacles

    second = PDFViewer()
    second._activate_session(session)
    assert second._doc_id == doc_id
    assert second._text_obstacles is session["obstacles"]

    # 会话提取被恢复时的回调：修复前这里抛 AttributeError
    second._on_obstacles_ready(0, ["r0"], doc_id)
    assert session["obstacles"][0] == ["r0"]
    first.close() if hasattr(first, "close") else None
