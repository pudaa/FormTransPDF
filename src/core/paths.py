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
# 旧数据目录归档后的名字（存在即表示已完成一次性迁移）
LEGACY_ARCHIVE_DIR = "legacy_imported"


def is_frozen() -> bool:
    """是否为打包（冻结）模式：PyInstaller 的 sys.frozen / Nuitka 的 sys.__compiled__。"""
    return bool(getattr(sys, "frozen", False) or hasattr(sys, "__compiled__"))


DATA_DIR_ENV = "FORMTRANS_DATA_DIR"


def app_data_dir() -> Path:
    """应用数据根目录。

    优先级：FORMTRANS_DATA_DIR 环境变量 > %LOCALAPPDATA%/FormTransPDF。

    开发态与打包态**共用同一目录**：调试运行时必须能看到真实书架，
    否则同一台机器上并存两个库，"书架为空"会变成常态（本机就踩过）。
    测试通过 FORMTRANS_DATA_DIR 指向临时目录做隔离。
    """
    override = (os.environ.get(DATA_DIR_ENV) or "").strip()
    if override:
        return Path(override)

    local = (os.environ.get("LOCALAPPDATA") or "").strip()
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / APP_DIR_NAME


def output_dir() -> Path:
    """翻译产物 / 历史记录目录。"""
    d = app_data_dir() / "output"
    d.mkdir(parents=True, exist_ok=True)
    return d


def models_dir() -> Path:
    """内置引擎模型目录。"""
    d = app_data_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def resource_root() -> Path:
    """含 resources/ 子目录的那一级根（图标、app.ico 等随包资源）。

    探测顺序（所有运行形态统一，不依赖 frozen 标志）：
      1. PyInstaller: sys._MEIPASS
      2. 编译模块 __file__ 向上探测（Nuitka onefile 官方推荐方式；
         开发模式下同样命中到 src/）
      3. exe 同级（Nuitka standalone 布局）
      4. 兜底：开发模式项目 src/
    """
    meipass = getattr(sys, "_MEIPASS", "")
    if meipass and (Path(meipass) / "resources").is_dir():
        return Path(meipass)

    probe = Path(__file__).resolve().parent
    for _ in range(6):
        if (probe / "resources").is_dir():
            return probe
        if probe.parent == probe:
            break
        probe = probe.parent

    try:
        exe_dir = Path(sys.executable).parent
        if (exe_dir / "resources").is_dir():
            return exe_dir
    except Exception:  # noqa: BLE001 - 探测失败不应影响启动
        pass

    return Path(__file__).resolve().parents[2]


def library_root() -> Path:
    """文档库根目录（library.db + documents/ 所在）。"""
    d = app_data_dir() / "library"
    d.mkdir(parents=True, exist_ok=True)
    return d


def logs_dir() -> Path:
    """日志目录。打包=应用数据目录下 logs/；开发=项目根。"""
    d = app_data_dir() / "logs" if is_frozen() else app_data_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def find_bundled(rel: str) -> Path | None:
    """查找随包携带的文件或目录（如 llama-bin/llama-server.exe）。

    探测顺序：PyInstaller 解包目录 → exe 同级 → exe/_internal →
    项目根 → 项目根/_probe（开发态把二进制放在 _probe 下）。
    """
    rel = rel.strip("/")
    candidates: list[Path] = []

    meipass = getattr(sys, "_MEIPASS", "")
    if meipass:
        candidates.append(Path(meipass) / rel)

    if is_frozen():
        base = Path(sys.executable).parent
        candidates += [base / rel, base / "_internal" / rel]

    # 开发态：资源在 src/ 下，二进制在项目根/_probe/ 下
    candidates.append(resource_root() / rel)
    root = Path(__file__).resolve().parents[2]
    candidates += [root / rel, root / "_probe" / rel]

    for p in candidates:
        if p.exists():
            return p
    return None


def legacy_data_dir() -> Path:
    """旧版数据目录（1.1.0 及更早）。"""
    return Path.home() / APP_DIR_NAME


def migrate_legacy_data() -> None:
    """把旧目录下的 output/ 与 models/ 搬到新位置。

    目标目录已存在时（例如 output_dir() 提前 mkdir 出了空目录），
    改为逐项合并、不覆盖同名文件——之前用 "dst.exists() 就跳过" 的写法，
    导致空目录把整次迁移挡掉，用户历史记录一直是空的。
    合并用 move 而不是 copy：复制不删源会让用户已删除的记录"复活"。
    整次迁移结束后把旧目录改名为 legacy_imported/ 作为一次性标记。
    """
    if not is_frozen():
        return
    old = legacy_data_dir()
    new = app_data_dir()
    if not old.exists() or old == new:
        return

    archive = new / LEGACY_ARCHIVE_DIR
    if archive.exists():
        # 已经归档过一次：绝不再搬。否则用户在新目录里删掉的记录会被旧目录"复活"回来
        return

    new.mkdir(parents=True, exist_ok=True)

    for sub in ("output", "models"):
        src = old / sub
        dst = new / sub
        if not src.exists():
            continue
        try:
            # 目标不存在：整目录搬过去最快（同盘 rename 几乎瞬时）
            if not dst.exists():
                try:
                    src.rename(dst)
                except OSError:
                    shutil.move(str(src), str(dst))
                logger.info("已迁移旧数据：%s -> %s", src, dst)
                continue

            # 目标已存在：逐项"搬"过去（不是复制），不覆盖同名文件
            moved = 0
            for item in src.iterdir():
                target = dst / item.name
                if target.exists():
                    continue
                try:
                    shutil.move(str(item), str(target))
                    moved += 1
                except Exception as exc:  # noqa: BLE001
                    logger.warning("迁移单项失败（%s）：%s", item, exc)
            if moved:
                logger.info("合并旧数据到 %s：搬入 %d 项", dst, moved)
        except Exception as exc:  # noqa: BLE001 - 迁移失败不应阻止启动
            logger.warning("迁移旧数据失败（%s）：%s", src, exc)

    # 归档旧目录：改名收场。留着原目录会让每次启动都重新扫描一遍，
    # 而"复制不删源"的旧实现正是用户已删除记录反复复活的根因。
    try:
        if old.exists():
            shutil.move(str(old), str(archive))
            logger.info("旧数据目录已归档：%s -> %s", old, archive)
    except Exception as exc:  # noqa: BLE001
        logger.warning("旧数据目录归档失败（不影响使用）：%s", exc)
