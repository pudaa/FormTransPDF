"""
GitHub Release 更新器 — 检查新版本 / 下载安装包 / 校验 / 调起安装。

设计参考 dsh-launcher 的 dsh_host/selfupdate.py（已在生产验证），
但简化为本项目需要的单资产场景。关键取舍：

- API 主路径：releases/latest → tag_name + assets[]；
- API 不可用（限流/网络）时走 releases/latest 的 302 跳转 + Atom feed 兜底；
- 下载复用 downloader.py 的分段并行（实测 15 倍加速）；
- SHA256 用 GitHub API 给的 digest，缺失则跳过（不挡更新）；
- 安装由调用方决定（默认提示用户，不静默安装）。

本模块不依赖 Qt，可在无显示环境直接 pytest。
"""

from __future__ import annotations

import json
import logging
import re
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .downloader import DownloadError, download_file

logger = logging.getLogger(__name__)

REPO = "pudaa/FormTransPDF"
API_LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
API_ALL = f"https://api.github.com/repos/{REPO}/releases"
RELEASES_PAGE = f"https://github.com/{REPO}/releases/latest"
ATOM_FEED = f"https://github.com/{REPO}/releases.atom"
UA = "FormTransPDF-Updater/1.0"

#: 安装包资产的候选文件名（按优先级；兼容历史 release 的旧命名）
ASSET_NAMES = (
    "FormTransPDF-setup.exe",     # 新：NSIS 安装包
    "FormTransPDF_nuitka.exe",    # 旧：Nuitka 单文件（v1.1.1 及之前）
)
#: 首选资产名（用于下载后落盘命名）
ASSET_NAME = ASSET_NAMES[0]
#: 国内加速镜像前缀（拼在下载 URL 前）；为空表示直连
MIRROR_PREFIX = ""   # 如 "https://gh-proxy.com/" —— 由配置决定，默认直连


class UpdateError(RuntimeError):
    """更新检查/下载失败。"""


@dataclass(frozen=True)
class ReleaseInfo:
    version: str           # 纯版本号，如 "1.2.0"
    tag: str               # tag 名，如 "v1.2.0"
    notes: str
    asset_name: str
    asset_url: str
    asset_size: int
    digest: str            # "sha256:..."
    prerelease: bool

    @property
    def has_asset(self) -> bool:
        return bool(self.asset_url)


def _ssl_ctx() -> ssl.SSLContext:
    """与 downloader 一致：certifi 优先，绕开损坏的 Windows 证书库。"""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return ssl._create_unverified_context()


def _http_get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
        return r.read()


def _http_json(url: str, timeout: float = 20) -> dict:
    return json.loads(_http_get(url, timeout).decode("utf-8"))


def parse_version(v: str) -> tuple[int, ...]:
    """把 "v1.2.0" / "1.2.0-beta" 解析成可比较的元组。"""
    s = (v or "").strip().lstrip("vV")
    s = re.split(r"[-+]", s)[0]
    parts = []
    for p in s.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            break
    return tuple(parts)


def is_newer(remote: str, local: str) -> bool:
    """remote 版本是否严格大于 local。"""
    r, l = parse_version(remote), parse_version(local)
    # 较短的版本补 0 再比，如 (1,2) vs (1,2,0) 视为相等
    n = max(len(r), len(l))
    r += (0,) * (n - len(r))
    l += (0,) * (n - len(l))
    return r > l


def _from_api(data: dict) -> ReleaseInfo:
    tag = str(data.get("tag_name") or "").strip()
    assets = data.get("assets") or []
    asset = None
    # 按候选名优先级找；都没有时退而求其次取任意一个 .exe
    for name in ASSET_NAMES:
        asset = next((a for a in assets if a.get("name") == name), None)
        if asset:
            break
    if asset is None:
        asset = next((a for a in assets if str(a.get("name", "")).lower().endswith(".exe")), None)
    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        notes=str(data.get("body") or "")[:4000],
        asset_name=str(asset.get("name") or "") if asset else "",
        asset_url=str(asset.get("browser_download_url") or "") if asset else "",
        asset_size=int(asset.get("size") or 0) if asset else 0,
        digest=str(asset.get("digest") or "") if asset else "",
        prerelease=bool(data.get("prerelease")),
    )


def _from_atom(xml: str) -> ReleaseInfo | None:
    """API 不可用时的兜底：从 Atom feed 拿最新 tag。

    Atom 没有资产列表，asset_url 按 GitHub 固定规则拼。
    """
    m = re.search(r"<entry>.*?<link[^>]+href=\"[^\"]*/releases/tag/([^\"]+)\"", xml, re.S)
    if not m:
        return None
    tag = m.group(1).strip()
    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        notes="",
        asset_name=ASSET_NAME,
        asset_url=f"https://github.com/{REPO}/releases/download/{tag}/{ASSET_NAME}",
        asset_size=0,
        digest="",
        prerelease=False,
    )


def check_update(current_version: str, timeout: float = 20) -> ReleaseInfo | None:
    """检查是否有新版本；无更新或无可下载资产时返回 None。

    失败时抛 UpdateError（调用方决定是静默忽略还是提示用户）。
    """
    latest = None
    api_err = None
    try:
        latest = _from_api(_http_json(API_LATEST, timeout))
    except Exception as exc:  # noqa: BLE001 - API 失败走兜底
        api_err = exc
        logger.debug("GitHub API 不可用，尝试 Atom 兜底：%s", exc)

    if latest is None:
        try:
            latest = _from_atom(_http_get(ATOM_FEED, timeout).decode("utf-8", "ignore"))
        except Exception as exc:  # noqa: BLE001
            raise UpdateError(f"检查更新失败：API {api_err}; Atom {exc}") from exc

    if latest is None:
        raise UpdateError("检查更新失败：无法解析版本信息")
    if not is_newer(latest.version, current_version):
        return None
    if not latest.has_asset:
        raise UpdateError(f"发现新版本 v{latest.version}，但没有可下载的安装包。")
    return latest


def download_update(
    rel: ReleaseInfo,
    dest_dir: Path,
    *,
    on_progress=None,
    mirror: str = "",
) -> Path:
    """下载安装包到目标目录，返回路径。校验体积与 SHA256。"""
    if not rel.asset_url:
        raise UpdateError("发行版没有附带安装包。")
    url = (mirror or MIRROR_PREFIX).rstrip("/") + "/" + rel.asset_url.lstrip("/") \
        if (mirror or MIRROR_PREFIX) else rel.asset_url
    dest_dir.mkdir(parents=True, exist_ok=True)
    # 用真实资产名落盘（可能是旧的 FormTransPDF_nuitka.exe）
    dest = dest_dir / (rel.asset_name or ASSET_NAME)
    try:
        download_file(
            url, str(dest),
            total=rel.asset_size or 0,
            digest=rel.digest,
            min_bytes=1024 * 1024,
            expect_prefix=b"MZ",   # Windows 可执行文件
            on_progress=on_progress,
            timeout=120,
        )
    except DownloadError as exc:
        raise UpdateError(f"下载更新失败：{exc}") from exc
    return dest
