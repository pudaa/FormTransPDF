"""配置层测试：core/config.py 声明 + ui/services/config_store.py 读写。"""

from __future__ import annotations

import pytest

from src.core.config import DEFAULTS, default_for
from src.ui.services.config_store import ConfigStore

ORG = "FormTransPDFTests"
APP = "ConfigStore"


@pytest.fixture
def store():
    s = ConfigStore(ORG, APP)
    s._qs.clear()          # 每个测试从空配置开始
    yield s
    s._qs.clear()


def test_returns_declared_defaults(store):
    assert store.get_str("translator") == "openai"
    assert store.get_str("lang_in") == "en"
    assert store.get("output_mode") == "dual"
    assert store.get_bool("quick_translate_auto_popup") is True


def test_round_trip_persists_across_instances(store):
    store.set_many({"translator": "deepseek", "model": "deepseek-chat"})
    store.sync()

    again = ConfigStore(ORG, APP)
    assert again.get_str("translator") == "deepseek"
    assert again.get_str("model") == "deepseek-chat"


def test_legacy_alias_used_when_new_key_absent(store):
    """老版本的 rough_layout 键仍能被 output_mode 读到。"""
    store.raw_set("rough_layout", "mono")
    assert store.get("output_mode") == "mono"


def test_new_key_wins_over_legacy(store):
    store.raw_set("rough_layout", "mono")
    store.set("output_mode", "dual")
    assert store.get("output_mode") == "dual"


def test_bool_coercion_from_string(store):
    store.raw_set("quick_translate_auto_popup", "false")
    assert store.get_bool("quick_translate_auto_popup") is False
    store.raw_set("quick_translate_auto_popup", "1")
    assert store.get_bool("quick_translate_auto_popup") is True


def test_unknown_key_raises_when_reading_default():
    with pytest.raises(KeyError):
        default_for("not_a_real_key")


def test_dynamic_keys_bypass_declaration(store):
    """模型列表缓存这类动态键不进 DEFAULTS，走 raw_get/raw_set。"""
    store.raw_set("model_cache_openai", '["gpt-4o"]')
    assert store.raw_get("model_cache_openai") == '["gpt-4o"]'
    assert "model_cache_openai" not in DEFAULTS
