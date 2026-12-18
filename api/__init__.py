from __future__ import annotations

from typing import Any, Dict, List

from PluginCore.base import Plugin


class Api(Plugin):
    PLUGIN_NAME = "api"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "HTTP API for probe and pipeline calls."
    SUPPORTED_CMDLETS = frozenset()

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [
            {"key": "enabled", "label": "Enabled", "type": "bool", "default": False},
            {"key": "host", "label": "Bind host", "type": "string", "default": "0.0.0.0"},
            {"key": "port", "label": "Port", "type": "int", "default": 8765},
            {"key": "token", "label": "Token", "type": "string", "default": ""},
            {"key": "instance", "label": "Default Hydrus instance", "type": "string", "default": "rpi"},
            {"key": "frontend", "label": "CLI executes through API", "type": "bool", "default": True},
        ]

    def validate(self) -> bool:
        return True
