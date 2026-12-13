"""文档库门面测试：默认落点与仓储挂载。"""

from __future__ import annotations

import src.core.paths as paths
from src.core.library import open_library
from src.core.library.documents import DocumentRepository
from src.core.library.session import SessionRepository
from src.core.library.translations import TranslationRepository


def test_open_library_uses_given_root(tmp_path):
    with open_library(tmp_path / "lib") as lib:
        assert (tmp_path / "lib" / "library.db").is_file()
        assert isinstance(lib.documents, DocumentRepository)
        assert isinstance(lib.translations, TranslationRepository)
        assert isinstance(lib.session, SessionRepository)


def test_repositories_are_cached(tmp_path):
    with open_library(tmp_path / "lib") as lib:
        assert lib.documents is lib.documents
        assert lib.translations is lib.translations


def test_open_library_defaults_to_app_data(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(paths, "app_data_dir", lambda: tmp_path / "Local" / "FormTransPDF")
    with open_library() as lib:
        assert lib.root == tmp_path / "Local" / "FormTransPDF" / "library"
