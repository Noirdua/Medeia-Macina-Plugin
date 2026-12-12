#!/usr/bin/env python3
"""Open media in the Medeia mpv player without the REPL.

Point another app at this script instead of mpv. Same file on Windows and Linux:

    python3 mpv/launch.py <url-or-file> [more...]

If the shared player is already running, the target is loaded into it.
Otherwise mpv starts with the same config directory, Lua UI, and IPC pipe.
"""

from __future__ import annotations

import os
import sys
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


def open_targets(targets: Sequence[str]) -> int:
    _ensure_repo_on_path()
    try:
        from mpv_ipc import MPV
    except ImportError:
        from plugins.mpv.mpv_ipc import MPV

    cleaned = [str(item).strip() for item in targets if str(item).strip()]
    player = MPV(check_mpv=True)
    if player.is_running():
        client = player.client(silent=True)
        try:
            if client.connect() and cleaned:
                first = True
                for target in cleaned:
                    mode = "replace" if first else "append-play"
                    client.send_command(["loadfile", target, mode])
                    first = False
                return 0
        finally:
            client.disconnect()
    player.start(extra_args=cleaned or None)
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
    raise SystemExit(main())
