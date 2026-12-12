"""Canonical MPV plugin package."""

from PluginCore.base import Plugin

from .mpv_ipc import MPV

__all__ = [
    "MPV",
    "Mpv",
]


class Mpv(Plugin):
    PLUGIN_NAME = "mpv"
    PLUGIN_VERSION = "2026-12-11.3"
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
    )

    def validate(self) -> bool:
        return True
