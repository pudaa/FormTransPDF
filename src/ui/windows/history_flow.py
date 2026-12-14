"""
文档流程 — 从书架打开文档、删除前释放句柄、输出模式切换。

以 mixin 形式注入 MainWindow（windows/main_window.py），依赖
self._viewer / self._doc_tabs / self._doc_tab_bar / self._library 等。
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtWidgets import QMessageBox

from src.ui.widgets.document_tab_bar import DocumentTab

logger = logging.getLogger(__name__)


class _HistoryFlowMixin:
    """书架 → 阅读器的打开流程与删除保护。"""

    # ── 删除保护 ────────────────────────────────────────────

    def _on_library_delete(self, doc_id: int) -> None:
        """移入回收站前：释放 viewer 缓存的文档句柄，关闭引用它的标签页。

        QPdfDocument 在 Windows 上持有文件句柄且被 viewer 会话缓存长期引用，
        直接删目录会失败；所以先 release_sessions 再让仓储搬目录。
        """
        doc = self._library.documents.get(doc_id)
        if doc is None:
            return

        paths: set[str] = set()
        for artifact in self._library.translations.scan_artifacts(doc_id).values():
            try:
                paths.add(str(Path(artifact).resolve()))
            except OSError:
                paths.add(str(artifact))
        if doc.source_path:
            try:
                paths.add(str(Path(doc.source_path).resolve()))
            except OSError:
                paths.add(doc.source_path)

        try:
            self._viewer.release_sessions(paths)
        except Exception:  # noqa: BLE001 - 释放失败不应阻止删除
            logger.debug("release_sessions failed", exc_info=True)

        for i in range(len(self._doc_tabs) - 1, -1, -1):
            tab = self._doc_tabs[i]
            if tab.doc_id == doc_id:
                self._close_doc_tab(i)
                continue
            refs = [p for p in (tab.dual_pdf, tab.mono_pdf, tab.source_pdf) if p]
            try:
                if any(str(p.resolve()) in paths for p in refs):
                    self._close_doc_tab(i)
            except OSError:
                continue

        if self._library.documents.soft_delete(doc_id):
            self._history.refresh()
            self._settings.set_status("已移入回收站")

    # ── 打开 ────────────────────────────────────────────────

    def _open_document(self, doc_id: int) -> None:
        """从书架打开一篇文档：有译文进译文视图，无译文进原文视图。"""
        doc = self._library.documents.get(doc_id)
        if doc is None:
            QMessageBox.warning(self, "文档不存在", "该文档记录已失效。")
            self._history.refresh()
            return

        for i, tab in enumerate(self._doc_tabs):
            if tab.doc_id == doc_id:
                self._activate_doc_tab(i)
                self._restore_reading_position(doc.last_page)
                return

        artifacts = self._library.translations.scan_artifacts(doc_id)
        dual = artifacts.get("dual")
        mono = artifacts.get("mono")

        source: Path | None = None
        if doc.source_path and Path(doc.source_path).is_file():
            source = Path(doc.source_path)
        elif doc.source_missing is False and doc.source_path:
            self._library.documents.refresh_source_state(doc_id)

        if source is None and dual is None and mono is None:
            QMessageBox.information(
                self, "无法打开",
                "源文件已不在原位置，且这篇文档还没有译文。\n"
                "把 PDF 拖回来即可重新关联（按内容指纹自动匹配）。",
            )
            return

        tab = DocumentTab(
            title=doc.title or doc.source_name or "（未命名）",
            doc_id=doc_id,
            source_pdf=source if source is not None else (dual or mono),
            dual_pdf=dual,
            mono_pdf=mono,
            view="result" if (dual or mono) else "source",
            has_source=source is not None,
            source_hash=doc.content_hash,
            source_bytes_hash=doc.bytes_hash,
        )
        self._doc_tabs.append(tab)
        self._doc_tab_bar.add_tab(tab.title)
        self._activate_doc_tab(len(self._doc_tabs) - 1)

        self._download_btn.setEnabled(bool(dual or mono))
        self._settings.set_pdf_loaded(doc.title, loaded=source is not None)
        self._settings.set_status(f"{doc.title}" + ("（已有译文）" if (dual or mono) else ""))

        self._library.documents.touch_opened(doc_id)
        self._restore_reading_position(doc.last_page)
        self._history.refresh()

    def _restore_reading_position(self, page: int) -> None:
        """回到上次阅读页（0 基；0 表示从头开始，不必跳转）。"""
        if getattr(self, "_suppress_page_restore", False):
            return
        if page and page > 0:
            try:
                self._viewer.goto_page(page)
            except Exception:  # noqa: BLE001 - 文档未就绪时静默跳过
                logger.debug("恢复阅读位置失败", exc_info=True)

    def _apply_library_result(self, entry) -> bool:
        """复用检测命中后，把已有译文挂到当前标签页。"""
        tab = self._active_doc_tab()
        if tab is None:
            return False
        tab.dual_pdf = entry.dual_pdf
        tab.mono_pdf = entry.mono_pdf
        tab.doc_id = getattr(entry, "doc_id", 0) or tab.doc_id
        tab.view = "result"

        target = self._result_target(tab)
        if target and target.exists():
            self._apply_doc_view(tab)
            self._settings.set_status(f"已复用翻译结果：{entry.display_name}")
            return True

        QMessageBox.warning(self, "结果缺失", "已有翻译结果文件缺失，无法复用。")
        return False

    # ── 输出模式 ────────────────────────────────────────────

    def _on_output_mode_changed(self) -> None:
        """输出模式变更：按新配置刷新当前文档视图（单/双栏切换）。"""
        tab = self._active_doc_tab()
        if tab is not None:
            self._apply_doc_view(tab)
        else:
            self._show_empty_state()
        mode = self._settings.output_mode_combo.currentData()
        label = "双语对照（原文+译文双栏）" if mode == "dual" else "纯译文（译文单栏）"
        self._settings.set_status(f"输出模式已切换为{label}")
