"""数据目录统一管理测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

import src.core.paths as paths


@pytest.fixture(autouse=True)
def _raw_paths(monkeypatch):
    """本文件的用例要看真实规则：去掉会话级隔离用的环境变量。"""
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)


def test_dev_mode_uses_localappdata(monkeypatch, tmp_path):
    """开发态与打包态共用用户数据目录：调试运行才能看到真实书架。"""
    monkeypatch.setattr(paths, "is_frozen", lambda: False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    assert paths.app_data_dir() == tmp_path / "Local" / "FormTransPDF"


def test_env_override_wins(monkeypatch, tmp_path):
    monkeypatch.setenv(paths.DATA_DIR_ENV, str(tmp_path / "custom"))
    assert paths.app_data_dir() == tmp_path / "custom"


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

    # 同名冲突时保留新位置原件，同时把不冲突的旧文件合并过来
    assert (local / "FormTransPDF" / "output" / "new.pdf").read_bytes() == b"new"
    assert (local / "FormTransPDF" / "output" / "old.pdf").read_bytes() == b"old"


def test_migrate_into_existing_empty_dir(tmp_path, monkeypatch):
    """回归测试：目标目录已被 mkdir 出来（空目录）时，迁移仍须生效。

    旧实现用 "dst.exists() 就跳过"，导致 output_dir() 提前建出的空目录
    把整次迁移挡掉，用户历史记录一直为空。
    """
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    legacy = tmp_path / "legacy_home"
    local = tmp_path / "Local"
    monkeypatch.setattr(paths, "legacy_data_dir", lambda: legacy)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    (legacy / "output").mkdir(parents=True)
    (legacy / "output" / "a.zh.dual.pdf").write_bytes(b"x")
    (legacy / "output" / "a.zh.mono.pdf").write_bytes(b"y")
    # 模拟 output_dir() 已经把目标目录建出来（空）
    (local / "FormTransPDF" / "output").mkdir(parents=True)

    paths.migrate_legacy_data()

    dst = local / "FormTransPDF" / "output"
    assert (dst / "a.zh.dual.pdf").exists()
    assert (dst / "a.zh.mono.pdf").exists()


def test_migrate_merges_subdirectory(tmp_path, monkeypatch):
    """rough_cache 这类子目录也要合并过去。"""
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    legacy = tmp_path / "legacy_home"
    local = tmp_path / "Local"
    monkeypatch.setattr(paths, "legacy_data_dir", lambda: legacy)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    (legacy / "output" / "rough_cache").mkdir(parents=True)
    (legacy / "output" / "rough_cache" / "x.rough.json").write_text("{}", encoding="utf-8")
    (local / "FormTransPDF" / "output").mkdir(parents=True)

    paths.migrate_legacy_data()

    assert (local / "FormTransPDF" / "output" / "rough_cache" / "x.rough.json").exists()


def test_migrate_archives_legacy_dir(tmp_path, monkeypatch):
    """迁移完成后旧目录必须改名归档，否则每次启动都会重扫一遍。"""
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    legacy = tmp_path / "legacy_home"
    local = tmp_path / "Local"
    monkeypatch.setattr(paths, "legacy_data_dir", lambda: legacy)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    (legacy / "output").mkdir(parents=True)
    (legacy / "output" / "a.zh.dual.pdf").write_bytes(b"x")

    paths.migrate_legacy_data()

    assert not legacy.exists()
    assert (local / "FormTransPDF" / "legacy_imported").is_dir()


def test_second_migration_does_not_resurrect_deleted(tmp_path, monkeypatch):
    """回归：归档标记存在时不再迁移——已删除的记录不能被旧目录搬回来。"""
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    legacy = tmp_path / "legacy_home"
    local = tmp_path / "Local"
    monkeypatch.setattr(paths, "legacy_data_dir", lambda: legacy)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    (local / "FormTransPDF" / "legacy_imported").mkdir(parents=True)
    (legacy / "output").mkdir(parents=True)
    (legacy / "output" / "resurrect.pdf").write_bytes(b"x")

    paths.migrate_legacy_data()

    assert not (local / "FormTransPDF" / "output" / "resurrect.pdf").exists()


def test_resource_root_points_to_src_in_dev():
    root = paths.resource_root()
    assert (root / "resources" / "icons").is_dir()
    assert root.name == "src"


def test_find_bundled_hits_and_misses():
    assert paths.find_bundled("resources/icons") is not None
    assert paths.find_bundled("definitely/not/here") is None


def test_library_root_under_app_data_when_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    d = paths.library_root()
    assert d.is_dir() and d.name == "library"
    assert d.parent.name == "FormTransPDF"


def test_logs_dir_under_app_data_when_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "is_frozen", lambda: True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    d = paths.logs_dir()
    assert d.is_dir() and d.name == "logs"
    assert d.parent.name == "FormTransPDF"
