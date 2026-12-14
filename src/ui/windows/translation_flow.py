"""
翻译流程 — 引擎后台加载、翻译编排、即时翻译弹窗管理。

以 mixin 形式注入 MainWindow（windows/main_window.py），
依赖 self._settings / self._viewer / self._progress / self._set_active_view /
self._engine / self._signals 等由 MainWindow.__init__ 初始化的状态。
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from src.core.events import TranslationEvent, TranslationTask
from src.core.library import STATUS_DONE, STATUS_RUNNING
from src.core.translation.engine import EngineNotReadyError, TranslationEngine
from src.ui.dialogs.quick_translate import QuickTranslateDialog

logger = logging.getLogger(__name__)


class _EngineLoader(QObject):
    """在后台线程中加载翻译引擎，完成后通过信号通知主线程。"""

    loaded = Signal()
    failed = Signal(str)

    def __init__(self, engine: TranslationEngine) -> None:
        super().__init__()
        self._engine = engine

    def run(self) -> None:
        try:
            self._engine.load()
        except Exception as exc:
            logger.exception("Translation engine load failed")
            self._safe_emit(self.failed, str(exc))
        else:
            self._safe_emit(self.loaded)

    def _safe_emit(self, signal, *args) -> None:
        """主窗口可能已销毁（用户提前关闭应用），此时静默忽略信号。"""
        try:
            signal.emit(*args)
        except RuntimeError:
            pass


class _TranslationFlowMixin:
    """翻译编排：引擎就绪门控、进度/完成/错误处理、下载、即时翻译。"""

    def _on_translate(self) -> None:
        if not self._current_pdf:
            QMessageBox.information(self, "提示", "请先选择 PDF 文件")
            return

        # ── 复用检测：源文件指纹命中已有翻译结果 → 免翻译直接复用 ──
        batch = bool(getattr(self, "_batch_active", False))
        reuse = None
        content_hash = getattr(self, "_current_pdf_hash", None)
        bytes_hash = getattr(self, "_current_pdf_bytes_hash", None)
        if content_hash or bytes_hash:
            reuse = self._history.find_by_hash(content_hash or "", bytes_hash or "")
        if reuse is not None and not batch:
            reply = QMessageBox.question(
                self,
                "检测到已有翻译结果",
                f"文件「{Path(self._current_pdf).name}」已翻译过"
                f"（历史记录：{reuse.display_name}）。\n\n"
                "是否直接复用已有结果，跳过翻译？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if reply == QMessageBox.StandardButton.Yes and self._apply_library_result(reuse):
                return

        # 先持久化设置：即使引擎未就绪/加载失败，用户的选择也必须保存
        self._settings.save_settings()

        if not self._engine.is_ready:
            if self._engine.load_error:
                self._settings.set_status(
                    f"翻译引擎不可用：{self._engine.load_error}", is_error=True
                )
                return
            # 引擎仍在后台加载：挂起请求，就绪后自动开始
            self._pending_translate = True
            self._settings.set_status("翻译引擎加载中，就绪后自动开始…")
            return

        task = self._settings.build_task(str(self._current_pdf))

        if (
            not batch
            and task.api_key == ""
            and task.translator not in ("ollama", "xinference", "qwenmt")
        ):
            reply = QMessageBox.question(
                self, "缺少 API Key",
                f"翻译服务「{task.translator}」需要 API Key。\n\n"
                "是否继续？（可能使用环境变量中的 Key）",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        self._settings.set_translating(True)
        self._settings.setStyleSheet(f"background: transparent;")
        self._progress.setVisible(True)
        self._progress.setValue(0)

        # 书架状态：翻译中（失败/完成会再刷新）
        tab = self._active_doc_tab()
        if tab is not None and tab.doc_id:
            try:
                self._library.documents.set_status(tab.doc_id, STATUS_RUNNING)
                self._history.refresh()
            except Exception:
                logger.debug("标记翻译中失败", exc_info=True)

        # 任务记录：从这一刻起这次翻译在 tasks 表里有据可查（崩溃后标中断）
        self._begin_task()

        asyncio.ensure_future(self._run_translate(task, self._translate_output_dir()))

    def _start_engine_load(self) -> None:
        """后台线程加载翻译引擎（重型 pdf2zh_next/babeldoc 导入），不阻塞启动。"""
        worker = _EngineLoader(self._engine)
        worker.loaded.connect(self._on_engine_loaded)
        worker.failed.connect(self._on_engine_load_failed)
        self._engine_worker = worker
        self._engine_thread = threading.Thread(
            target=worker.run, name="engine-loader", daemon=True
        )
        self._settings.set_status("正在后台加载翻译引擎…")
        self._set_engine_state("loading")
        self._engine_thread.start()

    def _on_engine_loaded(self) -> None:
        """翻译引擎加载完成：更新状态，若有挂起请求则自动开始翻译。"""
        logger.info("Translation engine ready")
        self._settings.set_status("翻译引擎就绪")
        self._set_engine_state("ready")
        # 引擎能用了：后台补一批标题译文（书架的小字行）
        self._translate_pending_titles()
        if self._pending_translate:
            self._pending_translate = False
            self._on_translate()

    def _on_engine_load_failed(self, message: str) -> None:
        """翻译引擎加载失败：提示用户，翻译功能不可用。"""
        logger.error("Translation engine failed to load: %s", message)
        self._settings.set_status(f"翻译引擎加载失败：{message}", is_error=True)
        self._set_engine_state("failed", message[:80])

    def _translate_output_dir(self) -> Path:
        """译文输出目录：已入库文档写自己的目录，未入库退化为旧 output/。"""
        tab = self._active_doc_tab()
        if tab is not None and getattr(tab, "doc_id", 0):
            doc = self._library.documents.get(tab.doc_id)
            if doc is not None:
                return self._library.document_dir(doc.uid)
        return self._output_dir

    async def _run_translate(self, task: TranslationTask, output_dir: Path) -> None:
        ok = True
        error = ""
        try:
            async for event in self._engine.run(task, self._signals, output_dir=output_dir):
                pass
        except EngineNotReadyError as exc:
            ok, error = False, str(exc)
            self._settings.set_status(str(exc), is_error=True)
        except Exception as exc:
            ok, error = False, str(exc)
            logger.exception("Translation failed")
            QMessageBox.critical(self, "翻译异常", str(exc))
        finally:
            self._settings.set_translating(False)
            self._progress.setVisible(False)
            # 任务中心：记录本篇结果（失败进清单，不阻塞后续）
            self._mark_batch_result(ok, error)
            self._finish_task(ok, error)
            # 批量翻译：一篇结束（成功或失败）就排下一篇，避免队列卡死
            if getattr(self, "_batch_active", False):
                from PySide6.QtCore import QTimer

                QTimer.singleShot(0, self._advance_batch)

    def _record_translation(self, event: TranslationEvent) -> None:
        """把译文产物登记进文档库（替代旧版 sidecar 文件）。

        同一文档换引擎/换模型重译会各留一条 translations 记录（不覆盖）。
        """
        tab = self._active_doc_tab()
        doc_id = getattr(tab, "doc_id", 0) if tab is not None else 0
        if not doc_id or not self._current_pdf:
            return
        try:
            task = self._settings.build_task(str(self._current_pdf))
            self._library.translations.upsert(
                doc_id,
                lang_in=task.lang_in,
                lang_out=task.lang_out,
                translator=task.translator,
                model=task.model,
                output_mode=task.output_mode,
                status="done",
            )
            self._library.documents.set_status(doc_id, STATUS_DONE)
        except Exception:
            logger.exception("登记译文产物失败")

    def _on_progress(self, event: TranslationEvent) -> None:
        self._progress.setMaximum(event.total)
        self._progress.setValue(event.current)
        self._settings.set_status(event.message)

    def _on_auto_translate_toggled(self, checked: bool) -> None:
        """划词自动弹出即时翻译开关（持久化保存 + 更新提示）"""
        self._auto_popup_quick = checked
        self._config.set("quick_translate_auto_popup", checked)
        self._config.sync()
        self._auto_translate_switch.setToolTip(
            "划词时自动弹出即时翻译（开）" if checked else "划词时自动弹出即时翻译（关）"
        )

    def _open_quick_translate(self) -> None:
        if self._quick_translate_dialog is None:
            self._quick_translate_dialog = QuickTranslateDialog(self)
        self._quick_translate_dialog.set_profile(self._settings.translation_profile())
        self._quick_translate_dialog.refresh_theme()
        self._quick_translate_dialog._position_bottom_right()
        self._quick_translate_dialog.show()
        self._quick_translate_dialog.raise_()
        self._quick_translate_dialog.activateWindow()

    def _on_text_selected(self, text: str) -> None:
        if not text.strip():
            return
        if not self._auto_popup_quick:
            # 用户关闭了划词自动弹出（仅用于阅读/高亮，不打扰浏览）
            return
        self._open_quick_translate()
        if self._quick_translate_dialog:
            self._quick_translate_dialog.set_profile(self._settings.translation_profile())
            self._quick_translate_dialog.set_source_text(text, auto_translate=True)

    def _on_viewer_translate_requested(self, text: str) -> None:
        """浮动工具栏「翻译」→ 打开即时翻译并自动翻译（不受划词自动弹出开关影响）"""
        if not text.strip():
            return
        self._open_quick_translate()
        if self._quick_translate_dialog:
            self._quick_translate_dialog.set_profile(self._settings.translation_profile())
            self._quick_translate_dialog.set_source_text(text, auto_translate=True)

    def _on_finished(self, event: TranslationEvent) -> None:
        self._progress.setValue(self._progress.maximum())
        self._settings.set_status(f"翻译完成 — 耗时 {event.elapsed_seconds:.1f}s")
        self._notify_tray("翻译完成", f"耗时 {event.elapsed_seconds:.1f}s")

        self._dual_path = event.dual_pdf_path
        self._mono_path = event.mono_pdf_path

        # 记录「源文件指纹 → 结果」映射，供后续重复提交复用检测
        self._record_translation(event)
        # 这篇已经译完，顺手把它标题也译掉（书架立刻有中文名）
        self._translate_active_title()

        # 根据用户选择决定展示哪个
        task = self._settings.build_task(str(self._current_pdf))
        if task.output_mode == "mono":
            target = self._mono_path
        else:
            target = self._dual_path or self._mono_path

        if target and target.exists():
            # 当前文档标签页切到「译文」视图并加载结果（_apply_doc_view 内同步下载按钮）
            self._set_active_view("result")
            self._update_zoom_label()
            # 刷新历史记录（含新写入的 sidecar）
            self._history.refresh()
        else:
            QMessageBox.warning(self, "结果缺失", "翻译流程已完成，但未生成输出文件。")

    def _on_error(self, event: TranslationEvent) -> None:
        self._settings.set_status(f"{event.message}", is_error=True)
        self._notify_tray("翻译失败", event.message)
        QMessageBox.critical(self, "翻译错误", f"{event.message}\n\n{event.error_details}")

    def _notify_tray(self, title: str, message: str) -> None:
        """系统通知只用于自动事件；手动操作的结果留在应用内。"""
        app = QApplication.instance()
        tray = getattr(app, "tray", None)
        if tray is not None:
            tray.notify(title, message)

    def _on_download(self) -> None:
        """下载翻译结果：BabelDoc 结果优先；无 BabelDoc 结果但有粗糙翻译时导出译文文本。"""
        target = self._dual_path or self._mono_path
        if target and target.exists():
            dest, _ = QFileDialog.getSaveFileName(
                self, "保存翻译结果", target.name, "PDF 文件 (*.pdf)"
            )
            if dest:
                try:
                    shutil.copy2(str(target), str(dest))
                    self._settings.set_status(f"已保存: {Path(dest).name}")
                except Exception as exc:
                    QMessageBox.critical(self, "保存失败", str(exc))
            return

        # 无 BabelDoc 结果 → 导出粗糙翻译（内存译文，纯文本）
        if self._viewer.has_rough_translations():
            self._export_rough_text()
            return

        QMessageBox.information(self, "提示", "没有可下载的翻译结果")

    def _export_rough_text(self) -> None:
        """把粗糙翻译结果导出为纯文本（按页分段，未译段回退原文）。"""
        text = self._viewer.rough_export_text()
        if not text:
            return
        name = (self._current_pdf.name if self._current_pdf else "rough")
        base = str(Path(name).stem)
        dest, _ = QFileDialog.getSaveFileName(
            self, "保存粗糙翻译结果", f"{base}.rough.txt", "文本文件 (*.txt)"
        )
        if not dest:
            return
        try:
            Path(dest).write_text(text, encoding="utf-8")
            self._settings.set_status(f"已保存粗糙翻译: {Path(dest).name}")
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))
