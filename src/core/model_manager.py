"""
内置翻译模型管理 — 定位/下载 Hy-MT3 GGUF，供 llama-server 加载。

设计要点（2026-11-30 实测）：
- 模型优先复用本机 Ollama 已下载的 blob（同一份文件，SHA256 一致），
  避免用户重复下载 1.35 GB。
- 否则从 ModelScope 分段下载到 `%USERPROFILE%\\FormTransPDF\\models\\`，
  用 downloader.py 的 8 连接加速（实测比单连接快 15 倍）。
- 下载校验 SHA256（ModelScope API 提供的官方摘要）。

本模块不依赖 Qt，可在无显示环境直接 pytest。
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .downloader import DownloadError, download_file

logger = logging.getLogger(__name__)

ProgressFn = Callable[[int, int], None]


@dataclass(frozen=True)
class ModelSpec:
    """一个可下载的 GGUF 模型。"""

    key: str
    label: str
    filename: str
    size: int
    sha256: str
    modelscope_url: str
    hf_url: str


# ModelScope 官方元数据（2026-11-30 查询）
# Sha256 = bae6e591...942 与 Ollama blob 文件名一致 → 同一文件
HY_MT3_1_8B_Q4_K_M = ModelSpec(
    key="hy-mt3-1.8b-q4",
    label="Hy-MT3 1.8B (Q4_K_M) — 推荐",
    filename="Hy-MT3-1.8B-Q4_K_M.gguf",
    size=1348432160,
    sha256="bae6e591103654ff43ef0de7d1492f6e6df1f955505f6bb2cc52e86fc399a942",
    modelscope_url=(
        "https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT3-1.8B-GGUF/"
        "resolve/master/Hy-MT3-1.8B-Q4_K_M.gguf"
    ),
    hf_url=(
        "https://huggingface.co/tencent/Hy-MT3-1.8B-GGUF/"
        "resolve/main/Hy-MT3-1.8B-Q4_K_M.gguf"
    ),
)

MODELS: dict[str, ModelSpec] = {HY_MT3_1_8B_Q4_K_M.key: HY_MT3_1_8B_Q4_K_M}
DEFAULT_MODEL_KEY = HY_MT3_1_8B_Q4_K_M.key


def models_dir() -> Path:
    """模型存放目录：环境变量优先，否则应用数据目录。

    与应用译文/历史数据同住 %LOCALAPPDATA%\\FormTransPDF，卸载时可一并清理。
    """
    custom = (os.environ.get("FORMTRANS_MODELS_DIR") or "").strip()
    if custom:
        return Path(custom).expanduser()
    from .paths import models_dir as _app_models_dir

    return _app_models_dir()


def target_path(spec: ModelSpec) -> Path:
    return models_dir() / spec.filename


def _ollama_blobs() -> Path:
    custom = (os.environ.get("OLLAMA_MODELS") or "").strip()
    if custom:
        return Path(custom) / "blobs"
    return Path.home() / ".ollama" / "models" / "blobs"


def find_ollama_blob(spec: ModelSpec) -> Path | None:
    """找 Ollama 已下载的同一份 GGUF（按 sha256 文件名匹配）。

    Ollama 把 blob 存为 `sha256-<完整摘要>`，与 ModelScope 给的一致。
    """
    blob = _ollama_blobs() / f"sha256-{spec.sha256}"
    if blob.exists() and blob.stat().st_size == spec.size:
        return blob
    return None


def verify_model(path: Path, spec: ModelSpec) -> bool:
    """校验体积 + SHA256（同 downloade r.verify_digest，这里独立便于测试）。"""
    import hashlib

    if not path.exists() or path.stat().st_size != spec.size:
        return False
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest() == spec.sha256


class ModelNotReadyError(RuntimeError):
    """模型既不在本机、也无法下载。"""


def ensure_model(
    spec: ModelSpec | None = None,
    *,
    on_progress: ProgressFn | None = None,
    allow_download: bool = True,
) -> Path:
    """返回可用的 GGUF 路径；必要时从 Ollama 复用或下载。

    :param allow_download: 为 False 时只找本机已有文件（UI 探测用）
    """
    spec = spec or HY_MT3_1_8B_Q4_K_M

    # 1) 应用自己的模型目录
    target = target_path(spec)
    if verify_model(target, spec):
        logger.info("模型已就绪：%s", target)
        return target

    # 2) 复用 Ollama blob（同 SHA256，省 1.35GB 下载）
    blob = find_ollama_blob(spec)
    if blob is not None:
        logger.info("复用 Ollama 已有模型：%s", blob)
        return blob

    if not allow_download:
        raise ModelNotReadyError(
            f"模型未就绪：{spec.label}。请先下载，或安装同名 Ollama 模型。"
        )

    # 3) 从 ModelScope 分段下载（国内快），HF 作为备选
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = f"sha256:{spec.sha256}"
    errors = []
    for name, url in (("ModelScope", spec.modelscope_url), ("HuggingFace", spec.hf_url)):
        try:
            logger.info("从 %s 下载模型：%s", name, spec.filename)
            download_file(
                url, str(target), total=spec.size, digest=digest,
                min_bytes=spec.size // 2, on_progress=on_progress, timeout=120,
            )
            return target
        except DownloadError as exc:
            errors.append(f"{name}: {exc}")
            logger.warning("%s 下载失败：%s", name, exc)
            continue
    raise ModelNotReadyError("模型下载失败：" + "; ".join(errors))
