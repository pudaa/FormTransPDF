"""更新器单测 — 不访问真实 GitHub。"""

from __future__ import annotations

import pytest

from src.core import updater


def test_parse_version():
    assert updater.parse_version("v1.2.0") == (1, 2, 0)
    assert updater.parse_version("1.2.0-beta") == (1, 2, 0)
    assert updater.parse_version("v2") == (2,)


def test_is_newer():
    assert updater.is_newer("1.2.0", "1.1.0")
    assert updater.is_newer("v1.2.0", "1.1.0")
    assert not updater.is_newer("1.1.0", "1.1.0")
    assert not updater.is_newer("1.0.9", "1.1.0")
    assert not updater.is_newer("1.2", "1.2.0")   # 补零后相等


def test_from_api_with_asset():
    data = {
        "tag_name": "v1.2.0",
        "prerelease": False,
        "body": "release notes",
        "assets": [
            {"name": "other.zip", "browser_download_url": "http://x", "size": 1},
            {
                "name": updater.ASSET_NAME,
                "browser_download_url": "http://github/asset.exe",
                "size": 12345,
                "digest": "sha256:" + "a" * 64,
            },
        ],
    }
    rel = updater._from_api(data)
    assert rel.version == "1.2.0"
    assert rel.has_asset
    assert rel.asset_url == "http://github/asset.exe"
    assert rel.asset_size == 12345
    assert rel.digest.startswith("sha256:")


def test_from_api_without_asset():
    rel = updater._from_api({"tag_name": "v1.3.0", "assets": []})
    assert not rel.has_asset
    assert rel.version == "1.3.0"


def test_from_atom():
    xml = '''<?xml version="1.0"?><feed>
    <entry><link rel="alternate" href="https://github.com/pudaa/FormTransPDF/releases/tag/v1.4.0"/></entry>
    </feed>'''
    rel = updater._from_atom(xml)
    assert rel is not None
    assert rel.version == "1.4.0"
    assert rel.asset_url.endswith(f"{updater.ASSET_NAME}")


def test_check_update_no_new(monkeypatch):
    monkeypatch.setattr(
        updater, "_http_json",
        lambda url, timeout: {"tag_name": "v1.1.0", "assets": []},
    )
    assert updater.check_update("1.1.0") is None


def test_check_update_found(monkeypatch):
    monkeypatch.setattr(
        updater, "_http_json",
        lambda url, timeout: {
            "tag_name": "v1.2.0", "prerelease": False,
            "assets": [{"name": updater.ASSET_NAME,
                        "browser_download_url": "http://x/setup.exe", "size": 100}],
        },
    )
    rel = updater.check_update("1.1.0")
    assert rel is not None and rel.version == "1.2.0"


def test_check_update_fallback_to_atom(monkeypatch):
    def bad_json(url, timeout):
        raise OSError("API down")

    atom = '''<feed><entry><link href="https://github.com/pudaa/FormTransPDF/releases/tag/v1.5.0"/></entry></feed>'''
    monkeypatch.setattr(updater, "_http_json", bad_json)
    monkeypatch.setattr(updater, "_http_get", lambda url, timeout: atom.encode())
    rel = updater.check_update("1.1.0")
    assert rel is not None and rel.version == "1.5.0"
