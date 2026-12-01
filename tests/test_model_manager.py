"""模型管理器单测 — 只测定位逻辑，不下载真模型。"""

from __future__ import annotations

import hashlib

import pytest

from src.core import model_manager


def test_find_ollama_blob_by_sha256(tmp_path, monkeypatch):
    spec = model_manager.HY_MT3_1_8B_Q4_K_M
    fake_blobs = tmp_path / "blobs"
    fake_blobs.mkdir()
    blob = fake_blobs / f"sha256-{spec.sha256}"
    # 只写 5 字节，模拟"文件名对但体积不对" → 不应误认
    blob.write_bytes(b"fake")
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path))
    assert model_manager.find_ollama_blob(spec) is None

    # 写满正确体积 → 应认出
    with open(blob, "wb") as f:
        f.truncate(spec.size)
    assert model_manager.find_ollama_blob(spec) == blob


def test_models_dir_respects_env(tmp_path, monkeypatch):
    monkeypatch.setenv("FORMTRANS_MODELS_DIR", str(tmp_path / "custom"))
    assert model_manager.models_dir() == tmp_path / "custom"
    assert model_manager.target_path(model_manager.HY_MT3_1_8B_Q4_K_M).parent == tmp_path / "custom"


def test_verify_model_checks_size_and_digest(tmp_path):
    spec = model_manager.HY_MT3_1_8B_Q4_K_M
    path = tmp_path / spec.filename
    # 内容小但声称体积对 → 失败
    path.write_bytes(b"hello")
    assert not model_manager.verify_model(path, spec)


def test_ensure_model_reuses_local_without_download(tmp_path, monkeypatch):
    """已下载好的模型应直接返回，不触发下载。"""
    spec = model_manager.HY_MT3_1_8B_Q4_K_M
    monkeypatch.setenv("FORMTRANS_MODELS_DIR", str(tmp_path))

    def fake_download(*args, **kwargs):
        pytest.fail("不应触发下载")

    monkeypatch.setattr(model_manager, "download_file", fake_download)

    # 构造一个"已就绪"的文件：体积对、摘要对（用稀疏文件 + 直接写摘要不现实，
    # 这里改为 patch verify_model 来验证分支）
    monkeypatch.setattr(model_manager, "verify_model", lambda p, s: True)
    target = model_manager.target_path(spec)
    target.touch()
    assert model_manager.ensure_model(spec) == target


def test_ensure_model_no_local_raises(tmp_path, monkeypatch):
    spec = model_manager.HY_MT3_1_8B_Q4_K_M
    monkeypatch.setenv("FORMTRANS_MODELS_DIR", str(tmp_path / "empty"))
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "no-ollama"))
    with pytest.raises(model_manager.ModelNotReadyError):
        model_manager.ensure_model(spec, allow_download=False)
