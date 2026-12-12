#!/usr/bin/env python3
"""Open media in the Medeia mpv player without the REPL.

Point another app at this script instead of mpv. Same file on Windows and Linux:

    python3 mpv/launch.py <url-or-file> [more...]

If the shared player is already running, the target is loaded into it.
Otherwise mpv starts with the same config directory, Lua UI, and IPC pipe.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Sequence


def _repo_candidates() -> List[Path]:
    here = Path(__file__).resolve()
    found: List[Path] = []
    for key in ("MEDEIA_ROOT", "MM_ROOT"):
        raw = str(os.environ.get(key) or "").strip()
        if raw:
            found.append(Path(raw))
    found.append(here.parents[2])
    sibling_root = here.parents[1].parent
    for name in ("Medios-Macina", "Medeia-Macina"):
        found.append(sibling_root / name)
    return found


def _ensure_repo_on_path() -> None:
    for root in _repo_candidates():
        try:
            if (root / "SYS" / "logger.py").is_file():
                text = str(root)
                if text not in sys.path:
                    sys.path.insert(0, text)
                return
        except Exception:
            continue


def _hide_windows_console() -> None:
    if os.name != "nt":
        return
    exe_name = Path(sys.executable).name.lower()
    if exe_name.startswith("pythonw"):
        return
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if pythonw.is_file() and os.environ.get("MEDEIA_MPV_SILENT") != "1":
        os.environ["MEDEIA_MPV_SILENT"] = "1"
        flags = 0x00000008 | 0x08000000
        subprocess.Popen(
            [str(pythonw), str(Path(__file__).resolve()), *sys.argv[1:]],
            close_fds=True,
            creationflags=flags,
        )
        raise SystemExit(0)
    try:
        import ctypes

        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:
        pass


def _is_url(text: str) -> bool:
    lowered = text.lower()
    return lowered.startswith(("http://", "https://", "file://", "ytdl://"))


def _is_media_target(text: str) -> bool:
    if _is_url(text):
        return True
    try:
        return Path(text).expanduser().exists()
    except Exception:
        return False


def _split_launch_args(args: Sequence[str]) -> tuple[List[str], List[str], List[str]]:
    media: List[str] = []
    options: List[str] = []
    titles: List[str] = []
    items = [str(item).strip() for item in args if str(item).strip()]
    index = 0
    while index < len(items):
        item = items[index]
        if item.startswith("-") and not _is_url(item):
            options.append(item)
            if "=" not in item and index + 1 < len(items):
                nxt = items[index + 1]
                if not nxt.startswith("-") and not _is_media_target(nxt):
                    options.append(nxt)
                    index += 2
                    continue
            index += 1
            continue
        if _is_media_target(item):
            key = item.lower()
            if key not in {entry.lower() for entry in media}:
                media.append(item)
        else:
            titles.append(item)
        index += 1
    return media, options, titles


def _playlist_filenames(client: object) -> List[str]:
    try:
        response = client.send_command(["get_property", "playlist"])
    except Exception:
        return []
    data = response.get("data") if isinstance(response, dict) else None
    if not isinstance(data, list):
        return []
    names: List[str] = []
    for entry in data:
        if isinstance(entry, dict):
            names.append(str(entry.get("filename") or ""))
        else:
            names.append("")
    return names


def _drop_unplayable_playlist_entries(player: object, timeout: float = 3.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        client = player.client(silent=True)
        try:
            if not client.connect():
                time.sleep(0.15)
                continue
            names = _playlist_filenames(client)
            playable = [name for name in names if _is_media_target(name)]
            if len(names) > 1 and playable and len(playable) < len(names):
                for index in range(len(names) - 1, -1, -1):
                    if _is_media_target(names[index]):
                        continue
                    client.send_command(["playlist-remove", index])
                return
            if playable and len(names) == len(playable):
                return
        except Exception:
            return
        finally:
            client.disconnect()
        time.sleep(0.2)


def open_targets(targets: Sequence[str]) -> int:
    _ensure_repo_on_path()
    try:
        from mpv_ipc import MPV
    except ImportError:
        from plugins.mpv.mpv_ipc import MPV

    media, options, titles = _split_launch_args(targets)
    if titles and media and not any(
        item.startswith("--force-media-title") or item.startswith("--title")
        for item in options
    ):
        title = titles[0]
        if title and "," not in title and "\n" not in title:
            options.append(f"--force-media-title={title}")
    player = MPV(check_mpv=True)
    if player.is_running():
        client = player.client(silent=True)
        try:
            if client.connect() and media:
                first = True
                for target in media:
                    mode = "replace" if first else "append-play"
                    client.send_command(["loadfile", target, mode])
                    first = False
                if titles:
                    client.send_command(["set_property", "force-media-title", titles[0]])
        finally:
            client.disconnect()
        if media:
            _drop_unplayable_playlist_entries(player)
            return 0
    player.start(extra_args=[*options, *media] or None)
    if media:
        _drop_unplayable_playlist_entries(player)
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in {"-h", "--help"}:
        print(
            "Usage: python3 launch.py [url-or-file ...]\n"
            "Starts the Medeia mpv player, or loads into the one already running."
        )
        return 0
    try:
        return open_targets(args)
    except Exception as exc:
        print(f"mpv launch failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    _hide_windows_console()
    raise SystemExit(main())
