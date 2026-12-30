"""Canonical MPV plugin package."""

from PluginCore.base import Plugin

from .mpv_ipc import MPV
from .subtitle_config import SUBTITLE_OPTIONS

__all__ = [
    "MPV",
    "Mpv",
]



def _wants_replace(body: dict) -> bool:
    """True when the request explicitly asks to replace the mpv playlist."""
    value = body.get("replace")
    if isinstance(value, str):
        if value.strip().lower() in ("1", "true", "yes", "on"):
            return True
    elif value:
        return True
    return str(body.get("mode") or "").strip().lower() == "replace"


def _call_play(func, *args, **kwargs):
    """Call an API play helper, tolerating an older API without a replace keyword."""
    try:
        return func(*args, **kwargs)
    except TypeError:
        if "replace" not in kwargs:
            raise
        kwargs.pop("replace", None)
        return func(*args, **kwargs)


class Mpv(Plugin):
    PLUGIN_NAME = "mpv"
    PLUGIN_DEPENDS = ("ytdlp",)
    PLUGIN_VERSION = "2026-12-30.1"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Play media in mpv with Medeia Lua UI, playlists, and pipeline helper."
    PLUGIN_ALIASES = (".mpv", ".pipe")
    EXPOSE_AS_FILE_PROVIDER = False
    HTTP_ROUTES = {
        "POST /play": "http_play",
        "POST /client-link": "http_client_link",
    }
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

    def http_client_link(self, request: dict) -> tuple[int, dict]:
        """Return a link that opens the item in a player on the client device."""
        from .client_links import client_link_payload

        return client_link_payload(request if isinstance(request, dict) else {})

    def http_play(self, request: dict) -> tuple[int, dict]:
        body = request.get("body") if isinstance(request, dict) else {}
        if not isinstance(body, dict):
            body = {}
        from medeia_api.file_access import resolve_view_file
        from medeia_api.media_playback import (
            is_mpv_media_file,
            is_mpv_media_url,
            play_mpv_file,
            play_mpv_url,
        )

        raw_target = str(body.get("path") or "").strip()
        # "Play with mpv" appends to the running mpv playlist (append-play).
        # A caller can still ask for the old behaviour with "replace": true
        # (or "mode": "replace").
        play_kwargs: dict = {}
        if _wants_replace(body):
            play_kwargs["replace"] = True
        if raw_target.lower().startswith(("http://", "https://")):
            if not is_mpv_media_url(raw_target):
                return 400, {"ok": False, "error": "URL is not an mpv-compatible media URL."}
            return 200, _call_play(
                play_mpv_url,
                raw_target,
                title=str(body.get("title") or ""),
                instance=str(body.get("instance") or body.get("store") or ""),
                file_hash=str(body.get("hash") or ""),
                **play_kwargs,
            )
        target = resolve_view_file(raw_target)
        if target is None:
            return 404, {"ok": False, "error": "File not found or outside allowed media folders."}
        if not is_mpv_media_file(target):
            return 400, {"ok": False, "error": "Not an mpv-compatible media file."}
        return 200, _call_play(play_mpv_file, target, title=str(body.get("title") or ""), **play_kwargs)
