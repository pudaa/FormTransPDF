"""页面层：书架页 / 阅读器页（由主窗口用 QStackedWidget 组织）。"""

from .library_page import LibraryPage
from .reader_page import ReaderPage

__all__ = ["LibraryPage", "ReaderPage"]
