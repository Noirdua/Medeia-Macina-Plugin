from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

_SERVER: Optional[ThreadingHTTPServer] = None
_LAST_ACTIONS: List[Dict[str, Any]] = []
_LAST_ITEMS: List[Any] = []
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


def _action_label(tokens: List[str]) -> str:
    if not tokens:
        return ""
    name = str(tokens[0] or "").strip().lstrip(".").lower()
    labels = {
        "get-metadata": "Details",
        "metadata": "Details",
        "download-file": "Download",
        "add-file": "Add",
        "search-file": "Search",
        "file": "Open",
    }
    if name in labels:
        return labels[name]
    return name.replace("-", " ").replace("_", " ").title()


def _plugin_profile(name: str) -> Dict[str, Any]:
    fallback = {"select": "command", "tags": False}
    if not name:
        return fallback
    try:
        from PluginCore.registry import get_plugin
        from SYS.config import load_config

        plugin = get_plugin(name, load_config())
        profile = getattr(plugin, "api_profile", None)
        data = profile() if callable(profile) else None
        if isinstance(data, dict):
            return {"select": str(data.get("select") or "command"), "tags": bool(data.get("tags"))}
    except Exception:
        return fallback
    return fallback


def _row_plugin(row: Any, table: Any) -> str:
    payload = getattr(row, "payload", None)
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if isinstance(data, dict):
        meta = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
        plugin = str(data.get("plugin") or data.get("table") or meta.get("plugin") or "").strip()
        if plugin:
            return plugin
    return str(getattr(table, "table", "") or "").split(".", 1)[0]


def _row_action(table: Any, row: Any, index: int) -> Dict[str, Any]:
    tokens: List[str] = []
    action = getattr(row, "selection_action", None)
    if isinstance(action, (list, tuple)) and action:
        tokens = [str(part) for part in action if part is not None]
    if not tokens:
        try:
            from PluginCore.registry import selection_auto_stage_for_table

            auto = selection_auto_stage_for_table(str(getattr(table, "table", "") or ""))
            if isinstance(auto, (list, tuple)) and auto:
                tokens = [str(part) for part in auto if part is not None]
        except Exception:
            tokens = []
    plugin = _row_plugin(row, table)
    profile = _plugin_profile(plugin)
    if profile.get("select") == "item":
        label = "Details"
        command = f"@{index}"
    else:
        label = _action_label(tokens) or "Open"
        command = " ".join(tokens) if tokens else f"@{index}"
    return {
        "label": label,
        "command": command,
        "tokens": tokens,
        "view": profile.get("select") or "command",
        "tags": bool(profile.get("tags")),
        "plugin": plugin,
    }


def _url_list(value: Any) -> List[str]:
    import ast
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    raw_items: List[str] = []
    if isinstance(value, (list, tuple)):
        raw_items = [str(item).strip() for item in value if str(item or "").strip()]
    else:
        text = str(value or "").strip()
        if text.startswith("[") and text.endswith("]"):
            try:
                parsed = ast.literal_eval(text)
            except Exception:
                parsed = None
            if isinstance(parsed, (list, tuple)):
                raw_items = [str(item).strip() for item in parsed if str(item or "").strip()]
        elif text:
            raw_items = [text]
    cleaned = []
    for item in raw_items:
        if not item.lower().startswith(("http://", "https://")):
            continue
        parsed = urlparse(item)
        query = [
            (key, val)
            for key, val in parse_qsl(parsed.query, keep_blank_values=True)
            if key.lower() not in {"hydrus-client-api-access-key", "access_key", "api_key"}
        ]
        cleaned.append(urlunparse(parsed._replace(query=urlencode(query))))
    return cleaned


def _details_from_metadata(meta: Dict[str, Any], title: str = "Item Details") -> Dict[str, Any]:
    fields = []
    links = []
    for label in ("Plugin", "Instance", "Path", "Hash", "Title", "Url", "Size", "Ext"):
        value = None
        for key, candidate in meta.items():
            if str(key).lower() == label.lower() and candidate not in (None, ""):
                value = candidate
                break
        if value is None:
            continue
        if label.lower() == "url":
            links = [{"href": href, "label": href} for href in _url_list(value)]
            continue
        if label.lower() == "path" and str(value).startswith("hydrus://"):
            continue
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(part) for part in value if str(part or "").strip())
        fields.append({"label": label, "value": str(value)})
    if links:
        fields.append({"label": "Url", "value": links[0]["href"], "href": links[0]["href"], "links": links})
    tags = meta.get("Tags") or meta.get("tags") or meta.get("tag") or []
    namespace_tags: List[str] = []
    freeform_tags: List[str] = []
    try:
        from SYS.result_table import _partition_detail_tags

        namespace_tags, freeform_tags = _partition_detail_tags(tags)
    except Exception:
        if isinstance(tags, (list, tuple)):
            freeform_tags = [str(tag) for tag in tags]
    grouped: Dict[str, List[str]] = {}
    for tag in namespace_tags:
        namespace, _sep, value = str(tag).partition(":")
        grouped.setdefault(namespace, []).append(value)
    return {
        "title": title,
        "fields": fields,
        "links": links,
        "tag_groups": [{"namespace": key, "values": values} for key, values in grouped.items()],
        "tags": freeform_tags,
        "namespace_tags": [],
        "freeform_tags": [],
        "target": {
            "hash": str(meta.get("Hash") or meta.get("hash") or meta.get("hash_hex") or ""),
            "instance": str(meta.get("Instance") or meta.get("instance") or meta.get("store") or ""),
        },
        "capabilities": {"tags": True, "select": "item"},
    }


def _detail_payload(table: Any, items: Optional[List[Any]] = None) -> Dict[str, Any]:
    meta = getattr(table, "item_metadata", None) if table is not None else None
    if isinstance(meta, dict) and meta:
        return _details_from_metadata(meta, str(getattr(table, "detail_title", "") or "Item Details"))
    for item in items or []:
        try:
            from SYS.result_table import extract_item_metadata

            extracted = extract_item_metadata(item)
        except Exception:
            extracted = {}
        if extracted:
            return _details_from_metadata(extracted, "Item Details")
    return {}


def _table_payload() -> Dict[str, Any]:
    from SYS.pipeline_state import get_last_result_table

    from SYS.pipeline_state import get_last_result_items

    global _LAST_ITEMS
    items = list(get_last_result_items() or [])
    stored_items: List[Any] = []
    table = get_last_result_table()
    global _LAST_ACTIONS
    columns: List[str] = []
    rows: List[List[str]] = []
    actions: List[Dict[str, Any]] = []
    title = ""
    if table is None:
        return {"title": "", "columns": columns, "rows": rows, "actions": actions}
    title = str(getattr(table, "title", "") or "")
    for index, row in enumerate(getattr(table, "rows", []) or [], 1):
        pairs = row.to_list() if hasattr(row, "to_list") else None
        if pairs is None and isinstance(row, dict):
            pairs = row.get("columns")
        if not isinstance(pairs, list):
            continue
        if not columns:
            columns = [str(pair[0]) for pair in pairs if isinstance(pair, (list, tuple)) and pair]
        rows.append([str(pair[1] if isinstance(pair, (list, tuple)) and len(pair) > 1 else "") for pair in pairs])
        actions.append(_row_action(table, row, index))
        payload = getattr(row, "payload", None)
        if payload is not None:
            stored_items.append(payload)
        if len(rows) >= 100:
            break
    _LAST_ITEMS = stored_items or items
    _LAST_ACTIONS = actions
    public = []
    for action in actions:
        public.append({"label": action.get("label") or "Open", "command": action.get("command") or ""})
    return {
        "title": title,
        "columns": columns,
        "rows": rows,
        "actions": public,
        "details": {"capabilities": {"tags": False, "select": "command"}},
    }


_ACTIONS = (
    {"id": "search", "flag": "-search", "label": "Search", "needs": ["query"]},
    {"id": "download", "flag": "-download", "label": "Download", "needs": ["url"]},
    {"id": "add", "flag": "-add", "label": "Add to store", "needs": ["url", "plugin"]},
)


def _quote(value: str) -> str:
    return '"' + str(value or "").replace('"', "") + '"'


def _plugin_instances(config: Dict[str, Any], name: str) -> List[str]:
    plugin = config.get("plugin") if isinstance(config, dict) else {}
    block = plugin.get(name) if isinstance(plugin, dict) else {}
    if not isinstance(block, dict):
        return []
    names = []
    for key, value in block.items():
        if isinstance(value, dict):
            names.append(str(value.get("NAME") or key))
    return names


def catalog(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from PluginCore.registry import REGISTRY
    from SYS.config import load_config

    if config is None:
        config = load_config()
    plugins = []
    seen = set()
    for info in REGISTRY.iter_plugins():
        name = str(getattr(info, "canonical_name", "") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        cls = info.plugin_class
        plugins.append({
            "name": name,
            "label": str(getattr(cls, "PLUGIN_DESCRIPTION", "") or name),
            "cmdlets": sorted(getattr(info, "supported_cmdlets", []) or []),
            "instances": _plugin_instances(config, name),
        })
    plugins.sort(key=lambda item: item["name"])
    return {"ok": True, "actions": list(_ACTIONS), "plugins": plugins}


def build_command(body: Dict[str, Any]) -> str:
    action = str(body.get("action") or "").strip().lower()
    plugin = str(body.get("plugin") or "").strip()
    instance = str(body.get("instance") or "").strip()
    query = str(body.get("query") or "").strip()
    url = str(body.get("url") or "").strip()
    known = {item["id"] for item in _ACTIONS}
    if action not in known:
        raise ValueError("Choose search, download, or add.")
    if action == "search" and not query:
        raise ValueError("Search needs a query.")
    if action in {"download", "add"} and not url.lower().startswith(("http://", "https://")):
        raise ValueError("Download and add need an http(s) URL.")
    if action == "search":
        command = "file -search " + _quote(query)
    elif action == "download":
        command = "file -download -url " + _quote(url)
    else:
        command = "file -download -url " + _quote(url) + " | file -add"
    if plugin and action != "add":
        command += " -plugin " + plugin
    elif action == "add":
        command += " -plugin " + (plugin or "hydrusnetwork")
    if instance:
        command += " -instance " + _quote(instance)
    return command


def run_pipeline(command: str) -> Dict[str, Any]:
    from CLI import CLI
    from SYS.cli_syntax import split_shell_tokens

    text = str(command or "").strip()
    head = text.split()[0].lstrip(".") if text else ""
    if not (head.startswith("@") or head in {"file", "metadata", "search-file", "download-file", "add-file", "get-metadata"}):
        raise ValueError("Command must start with file, metadata, search-file, download-file, or add-file.")
    cli = CLI()
    code = int(cli._run_tokens(split_shell_tokens(text)) or 0)
    from SYS.pipeline_state import get_last_execution_result

    result = get_last_execution_result()
    payload = {"ok": code == 0, "code": code, "command": text, "error": str(result.get("error") or ""), **_table_payload()}
    if not payload["ok"] and not payload["error"]:
        payload["error"] = f"Command failed ({code})"
    return payload


def _show_item(item: Any, index: int) -> Dict[str, Any]:
    from SYS.result_table import extract_item_metadata

    payload = item if isinstance(item, dict) else {}
    to_dict = getattr(item, "to_dict", None)
    if not payload and callable(to_dict):
        try:
            maybe = to_dict()
            if isinstance(maybe, dict):
                payload = maybe
        except Exception:
            payload = {}
    enriched = dict(payload)
    nested = enriched.get("full_metadata") or enriched.get("metadata")
    if isinstance(nested, dict):
        for key, value in nested.items():
            enriched.setdefault(key, value)
    file_hash = str(enriched.get("hash") or enriched.get("hash_hex") or "").strip()
    instance = str(enriched.get("instance") or enriched.get("store") or "").strip()
    if file_hash and instance:
        try:
            from SYS.config import load_config
            from cmdlet import _shared as sh

            backend, _registry, _exc = sh.get_preferred_store_backend(load_config(), instance, suppress_debug=True)
            if backend is not None:
                metadata = backend.get_metadata(file_hash) or {}
                if isinstance(metadata, dict):
                    if metadata.get("path"):
                        enriched["path"] = metadata.get("path")
                    if metadata.get("url"):
                        enriched["url"] = metadata.get("url")
                    if metadata.get("ext"):
                        enriched["ext"] = metadata.get("ext")
                    if metadata.get("size_bytes") or metadata.get("size"):
                        enriched["size_bytes"] = metadata.get("size_bytes") or metadata.get("size")
                get_tag = getattr(backend, "get_tag", None)
                if callable(get_tag):
                    backend_tags, _source = get_tag(file_hash, config=load_config())
                    tags = [str(tag) for tag in (backend_tags or []) if str(tag or "").strip()]
                    if tags:
                        enriched["tag"] = tags
                enriched["plugin"] = str(getattr(backend, "STORE_TYPE", "") or enriched.get("plugin") or "")
                enriched["instance"] = instance
        except Exception:
            pass
    details = _details_from_metadata(extract_item_metadata(enriched), f"#{index} Item Details")
    return {
        "ok": True,
        "code": 0,
        "command": f"@{index}",
        "error": "",
        "title": details.get("title") or "Item Details",
        "columns": [],
        "rows": [],
        "actions": [],
        "details": details,
    }


def edit_tags(body: Dict[str, Any]) -> Dict[str, Any]:
    action = str(body.get("action") or "").strip().lower()
    file_hash = str(body.get("hash") or "").strip()
    instance = str(body.get("instance") or "").strip()
    raw_tags = body.get("tags") if body.get("tags") is not None else body.get("tag")
    tags = raw_tags if isinstance(raw_tags, list) else [raw_tags]
    clean = [str(tag).strip() for tag in tags if str(tag or "").strip()]
    if action not in {"add", "delete", "replace"}:
        raise ValueError("Tag action must be add, delete, or replace.")
    if not file_hash or not instance:
        raise ValueError("Tag edit needs a hash and instance.")
    if action == "replace":
        old = str(body.get("old") or "").strip()
        new = str(body.get("new") or (clean[0] if clean else "")).strip()
        if not old or not new:
            raise ValueError("Replace needs the old tag and the new tag.")
        removed = edit_tags({"action": "delete", "hash": file_hash, "instance": instance, "tags": [old]})
        if not removed.get("ok"):
            return removed
        return edit_tags({"action": "add", "hash": file_hash, "instance": instance, "tags": [new]})
    if not clean:
        raise ValueError("Enter a tag.")
    flag = "-add" if action == "add" else "-delete"
    command = "metadata %s -instance %s -query %s %s" % (
        flag,
        _quote(instance),
        _quote("hash:%s" % file_hash),
        _quote(",".join(clean)),
    )
    result = run_pipeline(command)
    if not result.get("ok"):
        return result
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": "hydrusnetwork"}, 1)
    shown["command"] = command
    return shown


def select_row(index: int) -> Dict[str, Any]:
    if index < 1 or index > max(len(_LAST_ACTIONS), len(_LAST_ITEMS)):
        raise ValueError("Choose a row from the current table.")
    action = _LAST_ACTIONS[index - 1] if index <= len(_LAST_ACTIONS) else {}
    tokens = list(action.get("tokens") or []) if isinstance(action, dict) else list(action or [])
    item = _LAST_ITEMS[index - 1] if index <= len(_LAST_ITEMS) else None
    view = str(action.get("view") or "") if isinstance(action, dict) else ""
    if item is not None and view == "item":
        return _show_item(item, index)
    if tokens:
        from CLI import CLI
        from SYS.pipeline_state import get_last_execution_result

        cli = CLI()
        code = int(cli._run_tokens(list(tokens)) or 0)
        result = get_last_execution_result()
        command = " ".join(tokens)
        payload = {"ok": code == 0, "code": code, "command": command, "error": str(result.get("error") or ""), **_table_payload()}
        if not payload["ok"] and not payload["error"]:
            payload["error"] = f"Command failed ({code})"
        return payload
    raise ValueError("That row has no follow-up action.")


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
        path = urlparse(self.path).path
        if path == "/catalog":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, catalog())
            return
        if path != "/status":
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
            "pid": os.getpid(),
            "instance": self.settings.get("instance") or "rpi",
            "instances": _instances(config),
        })

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/probe", "/run", "/select", "/tags"}:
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
            if path == "/tags":
                self._send(200, edit_tags(body))
                return
            if path == "/select":
                self._send(200, select_row(int(body.get("index") or 0)))
                return
            command = str(body.get("command") or "").strip()
            if not command:
                command = build_command(body)
            self._send(200, run_pipeline(command))
        except Exception as exc:
            self._send(502, {"ok": False, "error": str(exc)})


def _api_already_running(port: int) -> bool:
    import socket

    sock = socket.socket()
    sock.settimeout(0.3)
    try:
        sock.connect(("127.0.0.1", int(port)))
    except Exception:
        return False
    finally:
        sock.close()
    return True


def owns_listener() -> bool:
    return _SERVER is not None


def ensure_started(config: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """Start the API unless this port already has one.

    A second ``mm`` window or ``python -m plugins.api`` must not bind another
    server. The first listener keeps the result tables the page selects from.
    """
    global _SERVER
    settings = read_settings(config)
    if not settings["enabled"]:
        return None
    port = int(settings["port"])
    address = f"http://127.0.0.1:{port}"
    with _LOCK:
        if _SERVER is not None:
            return address
        if _api_already_running(port):
            return address
        try:
            httpd = ThreadingHTTPServer((settings["host"], port), Handler)
        except OSError as exc:
            if _api_already_running(port):
                return address
            raise RuntimeError("API bind failed: %s" % exc) from exc
        Handler.settings = settings
        thread = threading.Thread(target=httpd.serve_forever, name="medeia-api", daemon=True)
        thread.start()
        _SERVER = httpd
    return address
