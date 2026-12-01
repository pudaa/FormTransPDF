"""
应用数据目录统一管理。

为什么不用安装目录（Program Files）：
    程序以普通用户权限运行，往 Program Files 写会 PermissionError。
    安装目录需要管理员权限，不能作为运行时数据目录。

统一位置：%LOCALAPPDATA%\\FormTransPDF
    - 应用专属，不是公共数据目录
    - 普通用户可写
    - 卸载时整目录删除，不留垃圾（见 installer/FormTransPDF.nsi）

旧位置：%USERPROFILE%\\FormTransPDF（1.1.0 及更早）
    首次启动时自动迁移（同盘 rename，瞬间完成）。
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

APP_DIR_NAME = "FormTransPDF"


def is_frozen() -> bool:
    """是否为打包（冻结）模式：PyInstaller 的 sys.frozen / Nuitka 的 sys.__compiled__。"""
    return bool(getattr(sys, "frozen", False) or hasattr(sys, "__compiled__"))


def app_data_dir() -> Path:
    """应用数据根目录（打包模式）。

    开发模式返回项目根目录，避免污染用户目录。
    """
    if not is_frozen():
        # src/core/paths.py → 上三级即项目根
        return Path(__file__).resolve().parents[2]

    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / APP_DIR_NAME


def output_dir() -> Path:
    """翻译产物 / 历史记录目录。"""
    if is_frozen():
        d = app_data_dir() / "output"
    else:
        d = app_data_dir() / "output"
    d.mkdir(parents=True, exist_ok=True)
    return d


def models_dir() -> Path:
    """内置引擎模型目录。"""
    d = app_data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def legacy_data_dir() -> Path:
    """旧版数据目录（1.1.0 及更早）。"""
    return Path.home() / APP_DIR_NAME


def migrate_legacy_data() -> None:
    """把旧目录下的 output/ 与 models/ 搬到新位置。

    只在新位置不存在对应子目录时迁移，避免覆盖用户新数据。
    同盘（C:）时 rename 是瞬时的；跨盘自动退化为 copytree。
    """
    if not is_frozen():
        return
    old = legacy_data_dir()
    new = app_data_dir()
    if not old.exists() or old == new:
        return

    for sub in ("output", "models"):
        src = old / sub
        dst = new / sub
        if not src.exists() or dst.exists():
            continue
        try:
            new.mkdir(parents=True, exist_ok=True)
            try:
                src.rename(dst)          # 同盘：瞬间
            except OSError:
                shutil.move(str(src), str(dst))   # 跨盘：复制后删除
            logger.info("已迁移旧数据：%s -> %s", src, dst)
        except Exception as exc:  # noqa: BLE001 - 迁移失败不应阻止启动
            logger.warning("迁移旧数据失败（%s）：%s", src, exc)
