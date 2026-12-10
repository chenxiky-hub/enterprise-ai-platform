"""向后兼容层：P0 时代的 `eap.config` 名称。

新代码一律 `from eap.settings import Settings, get_settings`。
本文件在 P0 模块全部迁移完成后删除。
"""

from eap.settings import Settings, get_settings, reset_settings_cache

__all__ = ["Settings", "get_settings", "reset_settings_cache"]
