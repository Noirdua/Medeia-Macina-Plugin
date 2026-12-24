"""Canonical MPV plugin package."""

from PluginCore.base import Plugin

from .mpv_ipc import MPV
from .subtitle_config import SUBTITLE_OPTIONS

__all__ = [
    "MPV",
    "Mpv",
]


class Mpv(Plugin):
    PLUGIN_NAME = "mpv"
    PLUGIN_DEPENDS = ("ytdlp",)
    PLUGIN_VERSION = "2026-12-22.1"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Play media in mpv with Medeia Lua UI, playlists, and pipeline helper."
    PLUGIN_ALIASES = (".mpv", ".pipe")
    EXPOSE_AS_FILE_PROVIDER = False
    PLUGIN_UPLOADS = (
        {
            "dest": "splash.png",
            "label": "Splash image",
            "suffixes": (".png", ".jpg", ".jpeg", ".webp", ".bmp"),
        },
    )
    CONFIG_HELP = (
        "Requires mpv on PATH. Use .mpv to control playback; Load URL in the player uses yt-dlp for YouTube.",
        "Other apps: point them at mpv/launch.py instead of mpv. Works on Windows and Linux. mm does not need to be running.",
        "Idle splash: @N on Splash image, or .config -upload mpv splash.png",
        "Screenshot/download actions queue into the REPL when it is running; otherwise mpv runs them itself with a one-shot `CLI.py pipeline` process. script-opts/medeia.conf: python_path, cli_path, repl_fallback, oneshot_detach.",
        "Subtitle appearance can be configured in Plugin settings (Subtitles) or directly in script-opts/medeia.conf via sub_font, sub_font_size, sub_color, sub_outline_color, etc.",
    )

    @classmethod
    def config_schema(cls):
        return [
            {"key": "subtitle_font", "label": "Subtitle font", "group": "Subtitles", "type": "text", "default": "", "help": "Font family used for subtitles. Leave empty for mpv default."},
            {"key": "subtitle_font_size", "label": "Subtitle font size", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle font size in mpv units (e.g. 48). Leave empty for mpv default."},
            {"key": "subtitle_color", "label": "Subtitle color", "group": "Subtitles", "type": "text", "default": "#ffffff", "help": "Primary subtitle text color (#RRGGBB or #AARRGGBB)."},
            {"key": "subtitle_outline_color", "label": "Outline color", "group": "Subtitles", "type": "text", "default": "#000000", "help": "Subtitle border/outline color (#RRGGBB or #AARRGGBB)."},
            {"key": "subtitle_outline_size", "label": "Outline size", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle border thickness. Leave empty for mpv default."},
            {"key": "subtitle_shadow_offset", "label": "Shadow offset", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle shadow offset. Set 0 to disable shadow."},
            {"key": "subtitle_margin_x", "label": "Horizontal margin", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle horizontal margin in pixels."},
            {"key": "subtitle_margin_y", "label": "Vertical margin", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle vertical margin in pixels."},
            {"key": "subtitle_align_x", "label": "Horizontal alignment", "group": "Subtitles", "type": "enum", "choices": ["left", "center", "right"], "default": "center", "help": "Subtitle horizontal alignment."},
            {"key": "subtitle_align_y", "label": "Vertical alignment", "group": "Subtitles", "type": "enum", "choices": ["top", "center", "bottom"], "default": "bottom", "help": "Subtitle vertical alignment."},
            {"key": "subtitle_bold", "label": "Bold subtitles", "group": "Subtitles", "type": "boolean", "default": False, "help": "Force bold subtitle text."},
            {"key": "subtitle_italic", "label": "Italic subtitles", "group": "Subtitles", "type": "boolean", "default": False, "help": "Force italic subtitle text."},
            {"key": "subtitle_scale", "label": "Subtitle scale", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle font scale multiplier (e.g. 1.1)."},
            {"key": "subtitle_spacing", "label": "Letter spacing", "group": "Subtitles", "type": "text", "default": "", "help": "Additional subtitle letter spacing."},
            {"key": "subtitle_blur", "label": "Subtitle blur", "group": "Subtitles", "type": "text", "default": "", "help": "Subtitle blur radius (0 disables blur)."},
            {"key": "subtitle_ass_override", "label": "ASS style override", "group": "Subtitles", "type": "enum", "choices": ["", "no", "yes", "force", "strip"], "default": "", "help": "How mpv applies subtitle style over ASS styling. Leave empty for mpv default (web subtitles use strip)."},
        ]

    def validate(self) -> bool:
        return True
