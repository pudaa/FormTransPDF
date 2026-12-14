"""
应用配置的唯一声明处 —— 纯数据，无 Qt 依赖。

键名、默认值、旧键别名都在这里声明；真正的读写由
src/ui/services/config_store.py（QSettings 适配）落地。
将来迁到 app_settings 表时只换 store 实现，本文件不动。
"""

from __future__ import annotations

from typing import Any

SETTINGS_ORG = "FormTransPDF"
SETTINGS_APP = "FormTransPDF"

# 动态键前缀：服务端模型列表缓存（model_cache_<translator>）
MODEL_CACHE_PREFIX = "model_cache_"

# 标题译文策略的全部合法取值（顺序即设置页建档顺序）
TITLE_TRANSLATE_MODES: tuple[str, ...] = ("off", "manual", "done_only", "auto")

DEFAULTS: dict[str, Any] = {
    "translator": "openai",
    "api_key": "",
    "model": "",
    "base_url": "",
    "lang_in": "en",
    "lang_out": "zh",
    "output_mode": "dual",
    "quick_translate_auto_popup": True,
    # 标题译文策略（设置 › 阅读 › 论文标题自动翻译）
    # off=关闭 / manual=仅手动 / done_only=只补已译过的论文 / auto=随时自动补（默认，保持旧行为）
    "title_translate_mode": "auto",
    # 外观
    "theme": "light",              # light | dark
    # 阅读连续性
    "restore_session": True,       # 启动时恢复上次打开的标签
    "restore_page": True,          # 打开文档时回到上次页码
    # 系统托盘（Phase 2.5）
    "close_to_tray": True,         # 关窗 = 最小化到托盘（False 时关窗即退出）
    "tray_message_timeout": 3000,  # 托盘气泡停留时长（毫秒）
}

# 旧键兼容：新键缺失时回退读取（只读不写）
LEGACY_ALIASES: dict[str, str] = {
    # 粗糙翻译布局曾独立存储，现统一归并到「输出模式」
    "output_mode": "rough_layout",
}


def default_for(key: str) -> Any:
    """取某配置键的默认值；未声明的键直接报错，避免拼错的键静默生效。"""
    if key not in DEFAULTS:
        raise KeyError(f"未在 core.config.DEFAULTS 声明的配置键：{key}")
    return DEFAULTS[key]
