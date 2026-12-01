"""数据目录统一管理测试。"""

from __future__ import annotations

from pathlib import Path

import src.core.paths as paths


def test_dev_mode_returns_project_root(monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    root = paths.app_data_dir()
    assert (root / "src").is_dir()          # 项目根特征
    assert root == Path(paths.__file__).resolve().parents[2]


def test_frozen_uses_localappdata(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    d = paths.app_data_dir()
    assert d == tmp_path / "Local" / "FormTransPDF"


def test_output_dir_created(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    out = paths.output_dir()
    assert out.is_dir()
    assert out.name == "output"


def test_models_dir_under_app_data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    m = paths.models_dir()
    assert m.parent.name == "FormTransPDF"
    assert m.name == "models"


def test_migrate_noop_in_dev(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    # 开发模式不应触碰任何目录
    paths.migrate_legacy_data()


def test_migrate_moves_output(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    legacy = tmp_path / "legacy_home"
    local = tmp_path / "Local"
    monkeypatch.setattr(paths, "legacy_data_dir", lambda: legacy)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    (legacy / "output").mkdir(parents=True)
    (legacy / "output" / "a.zh.dual.pdf").write_bytes(b"x")

    paths.migrate_legacy_data()

    assert (local / "FormTransPDF" / "output" / "a.zh.dual.pdf").exists()
    assert not (legacy / "output").exists()


def test_migrate_does_not_overwrite_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    legacy = tmp_path / "legacy_home"
    local = tmp_path / "Local"
    monkeypatch.setattr(paths, "legacy_data_dir", lambda: legacy)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    (legacy / "output").mkdir(parents=True)
    (legacy / "output" / "old.pdf").write_bytes(b"old")
    (local / "FormTransPDF" / "output").mkdir(parents=True)
    (local / "FormTransPDF" / "output" / "new.pdf").write_bytes(b"new")

    paths.migrate_legacy_data()

    # 新位置已有数据，不应被旧数据覆盖或混合
    assert (local / "FormTransPDF" / "output" / "new.pdf").exists()
    assert not (local / "FormTransPDF" / "output" / "old.pdf").exists()
