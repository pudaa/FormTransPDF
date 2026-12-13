"""
阅读会话仓储：打开的标签页（重启恢复用）。

页码本身存在 documents.last_page；open_tabs 只负责"哪几个标签、什么视图、各自停在第几页"。
"""

from __future__ import annotations

from dataclasses import dataclass

from .db import Library, transaction


@dataclass
class OpenTab:
    idx: int
    doc_id: int
    view: str = "source"
    page: int = 0


class SessionRepository:
    def __init__(self, lib: Library) -> None:
        self._lib = lib

    def save_tabs(self, tabs: list[OpenTab]) -> None:
        with transaction(self._lib.conn) as conn:
            conn.execute("DELETE FROM open_tabs")
            for tab in tabs:
                conn.execute(
                    "INSERT INTO open_tabs(idx, doc_id, view, page) VALUES(?,?,?,?)",
                    (int(tab.idx), int(tab.doc_id), tab.view, max(0, int(tab.page))),
                )

    def load_tabs(self) -> list[OpenTab]:
        rows = self._lib.conn.execute(
            "SELECT idx, doc_id, view, page FROM open_tabs ORDER BY idx"
        )
        return [OpenTab(idx=int(r["idx"]), doc_id=int(r["doc_id"]),
                        view=str(r["view"]), page=int(r["page"])) for r in rows]

    def update_page(self, doc_id: int, page: int) -> None:
        with transaction(self._lib.conn) as conn:
            conn.execute(
                "UPDATE open_tabs SET page = ? WHERE doc_id = ?", (max(0, int(page)), doc_id)
            )

    def clear(self) -> None:
        with transaction(self._lib.conn) as conn:
            conn.execute("DELETE FROM open_tabs")
