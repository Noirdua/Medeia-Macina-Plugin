from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

_SERVER: Optional[ThreadingHTTPServer] = None
_LOCK = threading.Lock()


def read_settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    import os

    if config is None:
        from SYS.config import load_config

        config = load_config()
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    block = plugin.get("api") if isinstance(plugin, dict) else {}
    if not isinstance(block, dict):
        block = {}
    enabled = str(block.get("enabled", os.environ.get("MEDEIA_API", ""))).strip().lower()
    host = str(block.get("host") or os.environ.get("MEDEIA_API_HOST") or "0.0.0.0").strip() or "0.0.0.0"
    try:
        port = int(block.get("port") or os.environ.get("MEDEIA_API_PORT") or 8765)
    except (TypeError, ValueError):
        port = 8765
    return {
        "enabled": enabled in {"1", "true", "yes", "on"},
        "host": host,
        "port": port,
        "token": str(block.get("token") or "").strip(),
        "instance": str(block.get("instance") or "rpi").strip() or "rpi",
    }


def _instances(config: Dict[str, Any]) -> List[str]:
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    hydrus = plugin.get("hydrusnetwork") if isinstance(plugin, dict) else {}
    if not isinstance(hydrus, dict):
        return []
    names = []
    for key, value in hydrus.items():
        if isinstance(value, dict):
            names.append(str(value.get("NAME") or key))
    return names


def _format_rows(url: str) -> List[Dict[str, Any]]:
    from plugins.ytdlp.tooling import list_formats

    formats = list_formats(url, no_playlist=True, timeout_seconds=25) or []
    rows: List[Dict[str, Any]] = []
    for item in formats:
        if not isinstance(item, dict):
            continue
        rows.append({
            "id": str(item.get("format_id") or ""),
            "ext": str(item.get("ext") or ""),
            "resolution": str(item.get("resolution") or item.get("format_note") or ""),
            "size": int(item.get("filesize") or item.get("filesize_approx") or 0),
            "vcodec": str(item.get("vcodec") or ""),
            "acodec": str(item.get("acodec") or ""),
        })
        if len(rows) >= 40:
            break
    return rows


def probe(url: str) -> Dict[str, Any]:
    from plugins.ytdlp.tooling import probe_url

    info = probe_url(url, no_playlist=True, timeout_seconds=40) or {}
    entries = info.get("entries") if isinstance(info.get("entries"), list) else []
    return {
        "ok": True,
        "title": info.get("title") or "",
        "extractor": info.get("extractor") or "",
        "uploader": info.get("uploader") or "",
        "duration": info.get("duration") or 0,
        "url": info.get("webpage_url") or url,
        "playlist": bool(entries),
        "entries": len(entries),
        "formats": _format_rows(url),
    }


def _table_payload() -> Dict[str, Any]:
    from SYS.pipeline_state import get_last_result_table

    table = get_last_result_table()
    columns: List[str] = []
    rows: List[List[str]] = []
    title = ""
    if table is None:
        return {"title": "", "columns": columns, "rows": rows}
    title = str(getattr(table, "title", "") or "")
    for row in getattr(table, "rows", []) or []:
        pairs = row.get("columns") if isinstance(row, dict) else None
        if not isinstance(pairs, list):
            continue
        if not columns:
            columns = [str(pair[0]) for pair in pairs if isinstance(pair, (list, tuple)) and pair]
        rows.append([str(pair[1] if isinstance(pair, (list, tuple)) and len(pair) > 1 else "") for pair in pairs])
        if len(rows) >= 100:
            break
    return {"title": title, "columns": columns, "rows": rows}


def run_pipeline(command: str) -> Dict[str, Any]:
    from CLI import MedeiaCLI
    from SYS.cli_syntax import split_shell_tokens

    text = str(command or "").strip()
    head = text.split()[0].lstrip(".") if text else ""
    if head not in {"file", "metadata", "search-file", "download-file", "add-file"}:
        raise ValueError("Command must start with file, metadata, search-file, download-file, or add-file.")
    cli = MedeiaCLI()
    code = int(cli._run_tokens(split_shell_tokens(text)) or 0)
    return {"ok": code == 0, "code": code, "command": text, **_table_payload()}


class Handler(BaseHTTPRequestHandler):
    settings: Dict[str, Any] = {}

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-medeia-token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        token = str(self.settings.get("token") or "")
        if not token:
            return True
        return self.headers.get("X-Medeia-Token", "") == token

    def do_OPTIONS(self) -> None:
        self._send(204, {})

    def do_GET(self) -> None:
        if urlparse(self.path).path != "/status":
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "Bad token"})
            return
        from SYS.config import load_config

        config = load_config()
        self._send(200, {
            "ok": True,
            "configured": True,
            "instance": self.settings.get("instance") or "rpi",
            "instances": _instances(config),
        })

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/probe", "/run"}:
            self._send(404, {"ok": False, "error": "Not found"})
            return
        if not self._authorized():
            self._send(401, {"ok": False, "error": "Bad token"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception as exc:
            self._send(400, {"ok": False, "error": str(exc)})
            return
        try:
            if path == "/probe":
                url = str(body.get("url") or "").strip()
                if not url.lower().startswith(("http://", "https://")):
                    self._send(400, {"ok": False, "error": "URL must be http(s)."})
                    return
                self._send(200, probe(url))
                return
            self._send(200, run_pipeline(str(body.get("command") or "")))
        except Exception as exc:
            self._send(502, {"ok": False, "error": str(exc)})


def ensure_started(config: Optional[Dict[str, Any]] = None) -> Optional[str]:
    global _SERVER
    settings = read_settings(config)
    if not settings["enabled"]:
        return None
    with _LOCK:
        if _SERVER is not None:
            return f"http://{settings['host']}:{settings['port']}"
        httpd = ThreadingHTTPServer((settings["host"], int(settings["port"])), Handler)
        Handler.settings = settings
        thread = threading.Thread(target=httpd.serve_forever, name="medeia-api", daemon=True)
        thread.start()
        _SERVER = httpd
    return f"http://{settings['host']}:{settings['port']}"
