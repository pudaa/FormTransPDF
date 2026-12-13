"""
配置读写适配层 —— QSettings 落地的唯一入口。

键名与默认值在 src/core/config.py 声明，本模块只负责读写与类型归一，
避免 "output_mode" 这类字符串散落在各处、默认值各写一份。
"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QSettings

from src.core.config import DEFAULTS, LEGACY_ALIASES, SETTINGS_APP, SETTINGS_ORG, default_for

logger = logging.getLogger(__name__)

_MISSING = object()


class ConfigStore:
    """QSettings 之上的薄封装：默认值、旧键回退、类型归一都收敛在这里。"""

    def __init__(self, org: str = SETTINGS_ORG, app: str = SETTINGS_APP) -> None:
        self._qs = QSettings(org, app)

    # ── 读取 ────────────────────────────────────────────────

    def get(self, key: str, default: Any = _MISSING) -> Any:
        fallback = default_for(key) if default is _MISSING else default
        value = self._qs.value(key, None)
        if value is None:
            legacy = LEGACY_ALIASES.get(key)
            if legacy:
                value = self._qs.value(legacy, None)
        return fallback if value is None else value

    def get_str(self, key: str) -> str:
        value = self.get(key)
        return "" if value is None else str(value)

    def get_bool(self, key: str) -> bool:
        value = self.get(key)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    # ── 写入 ────────────────────────────────────────────────

    def set(self, key: str, value: Any) -> None:
        if key not in DEFAULTS:
            logger.warning("写入未声明的配置键：%s", key)
        self._qs.setValue(key, value)

    def set_many(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            self.set(key, value)

    def sync(self) -> None:
        self._qs.sync()

    # ── 动态键（模型列表缓存等，不进 DEFAULTS）──────────────

    def raw_get(self, key: str, default: Any = None) -> Any:
        return self._qs.value(key, default)

    def raw_set(self, key: str, value: Any) -> None:
        self._qs.setValue(key, value)
