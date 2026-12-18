from __future__ import annotations

import http.client
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

_SERVER: Optional[ThreadingHTTPServer] = None
_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_JOB_RUN_LOCK = threading.RLock()
_CLI_INSTANCE: Any = None
_CLI_LOCK = threading.Lock()
_PROFILE_CACHE: Dict[str, Dict[str, Any]] = {}
_SHARED_PIPELINE_STATE: Any = None
_PIPELINE_STATE_LOCK = threading.Lock()


class _JobLogStream:
    """Bounded per-job log capture stream that also mirrors to the server log."""

    def __init__(self, limit: int = 24000, mirror: Any = None) -> None:
        self._limit = limit
        self._mirror = mirror
        self._chunks: List[str] = []
        self._size = 0
        self._lock = threading.Lock()

    def write(self, text: Any) -> int:
        value = str(text or "")
        if not value:
            return 0
        if self._mirror is not None:
            try:
                self._mirror.write(value)
            except Exception:
                pass
        with self._lock:
            self._chunks.append(value)
            self._size += len(value)
            while self._size > self._limit and len(self._chunks) > 1:
                removed = self._chunks.pop(0)
                self._size -= len(removed)
            if self._size > self._limit:
                self._chunks = [self._chunks[-1][-self._limit:]]
                self._size = len(self._chunks[0])
        return len(value)

    def flush(self) -> None:
        if self._mirror is not None:
            try:
                self._mirror.flush()
            except Exception:
                pass

    def isatty(self) -> bool:
        return False

    def text(self) -> str:
        with self._lock:
            return "".join(self._chunks)


def _clean_job_logs(text: str) -> str:
    import re

    cleaned = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(text or ""))
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned.strip()


def _tail_log_line(text: str) -> str:
    border = "│┃┌┐└┘─━┏┓┗┛┣┫┳┻╋ "
    for raw in reversed(str(text or "").splitlines()):
        line = raw.strip()
        if not line:
            continue
        if line[0] in border:
            line = line.strip(border)
            if not line:
                continue
        return line[:240]
    return ""


def _pipeline_context():
    from contextlib import contextmanager

    @contextmanager
    def _ctx():
        global _SHARED_PIPELINE_STATE
        from SYS import pipeline_state

        with _PIPELINE_STATE_LOCK:
            if _SHARED_PIPELINE_STATE is None:
                _SHARED_PIPELINE_STATE = pipeline_state.get_pipeline_state()
            state = _SHARED_PIPELINE_STATE
        with pipeline_state.use_pipeline_state(state) as active:
            yield active

    return _ctx()


def read_settings(config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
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
    frontend = str(block.get("frontend", "true")).strip().lower()
    return {
        "enabled": enabled in {"1", "true", "yes", "on"},
        "host": host,
        "port": port,
        "token": str(block.get("token") or os.environ.get("MEDEIA_API_TOKEN") or "").strip(),
        "instance": str(block.get("instance") or "rpi").strip() or "rpi",
        "frontend": frontend in {"1", "true", "yes", "on"},
    }


_DEPENDENCY_PACKAGES = (
    ("yt-dlp", "yt_dlp"),
    ("yt-dlp-ejs", "yt_dlp_ejs"),
    ("httpx", "httpx"),
    ("requests", "requests"),
    ("urllib3", "urllib3"),
    ("certifi", "certifi"),
    ("rich", "rich"),
    ("typer", "typer"),
    ("prompt-toolkit", "prompt_toolkit"),
    ("textual", "textual"),
    ("pypdf", "pypdf"),
    ("mutagen", "mutagen"),
    ("Pillow", "PIL"),
    ("lxml", "lxml"),
    ("tqdm", "tqdm"),
    ("python-dateutil", "dateutil"),
    ("pycryptodome", "Crypto"),
    ("zstandard", "zstandard"),
    ("ffmpeg-python", "ffmpeg"),
    ("curl-cffi", "curl_cffi"),
    ("playwright", "playwright"),
    ("beautifulsoup4", "bs4"),
    ("cloudscraper", "cloudscraper"),
    ("aiohttp", "aiohttp"),
    ("cbor2", "cbor2"),
)


def _dependency_versions() -> Dict[str, str]:
    import importlib.metadata
    import platform

    versions: Dict[str, str] = {
        "python": platform.python_version(),
        "medeia-api": "1.0.0",
    }
    try:
        versions["medeia-macina"] = importlib.metadata.version("medeia-macina")
    except Exception:
        pass
    for distribution, module_name in _DEPENDENCY_PACKAGES:
        value = ""
        try:
            value = str(importlib.metadata.version(distribution))
        except Exception:
            value = ""
        if not value:
            try:
                module = __import__(module_name)
                value = str(getattr(module, "__version__", "") or "")
            except Exception:
                value = ""
        if value:
            versions[distribution] = value
    try:
        from PluginCore.registry import REGISTRY

        for info in REGISTRY.iter_plugins():
            name = str(getattr(info, "canonical_name", "") or "").strip()
            version = str(getattr(info.plugin_class, "PLUGIN_VERSION", "") or "").strip()
            if name and version:
                versions[f"plugin:{name}"] = version
    except Exception:
        pass
    return versions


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
    from plugins.ytdlp.tooling import get_selection_format_id, is_browseable_format, list_formats

    formats = list_formats(url, no_playlist=True, timeout_seconds=25) or []
    rows: List[Dict[str, Any]] = []
    for item in formats:
        if not isinstance(item, dict):
            continue
        if not is_browseable_format(item, include_audio_only=True):
            continue
        format_id = str(item.get("format_id") or "")
        selector_id = get_selection_format_id(item) or format_id
        vcodec = str(item.get("vcodec") or "none")
        acodec = str(item.get("acodec") or "none")
        if vcodec == "none" and acodec != "none":
            kind = "audio"
        elif vcodec != "none" and acodec != "none":
            kind = "muxed"
        elif vcodec != "none":
            kind = "video"
        else:
            kind = "other"
        height = item.get("height")
        if not isinstance(height, (int, float)):
            resolution_text = str(item.get("resolution") or item.get("format_note") or "")
            import re

            match = re.search(r"(\d{3,5})x(\d{3,5})", resolution_text)
            height = int(match.group(2)) if match else 0
        rows.append({
            "id": selector_id,
            "ext": str(item.get("ext") or ""),
            "resolution": str(item.get("resolution") or item.get("format_note") or ""),
            "size": int(item.get("filesize") or item.get("filesize_approx") or 0),
            "vcodec": vcodec,
            "acodec": acodec,
            "kind": kind,
            "height": int(height or 0),
            "abr": float(item.get("abr") or 0),
        })
        if len(rows) >= 200:
            break
    return rows


def probe(url: str) -> Dict[str, Any]:
    from plugins.ytdlp.tooling import probe_url

    formats_state: Dict[str, Any] = {"rows": [], "error": ""}

    def _formats_worker() -> None:
        try:
            formats_state["rows"] = _format_rows(url)
        except Exception as exc:
            formats_state["error"] = str(exc)

    worker = threading.Thread(target=_formats_worker, daemon=True, name="medeia-probe-formats")
    worker.start()
    info = probe_url(url, no_playlist=True, timeout_seconds=40) or {}
    worker.join(timeout=30)
    if not info.get("title") and not info.get("extractor"):
        try:
            retry = probe_url(url, no_playlist=True, timeout_seconds=15) or {}
            if retry.get("title") or retry.get("extractor"):
                info = retry
        except Exception:
            pass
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
        "formats": formats_state["rows"],
        "warning": formats_state["error"],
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
    cached = _PROFILE_CACHE.get(name)
    if cached is not None:
        return cached
    try:
        from PluginCore.registry import get_plugin
        from SYS.config import load_config

        plugin = get_plugin(name, load_config())
        profile = getattr(plugin, "api_profile", None)
        data = profile() if callable(profile) else None
        if isinstance(data, dict):
            result = {
                "select": str(data.get("select") or "command"),
                "tags": bool(data.get("tags")),
            }
            _PROFILE_CACHE[name] = result
            return result
    except Exception:
        return fallback
    return fallback


def _plugin_for_store(store: Any) -> str:
    text = str(store or "").strip()
    if not text:
        return ""
    if text.lower() == "local":
        return "local"
    try:
        from SYS.config import load_config

        plugin_cfg = load_config().get("plugin")
        if isinstance(plugin_cfg, dict):
            for name, block in plugin_cfg.items():
                if not isinstance(block, dict):
                    continue
                for key, value in block.items():
                    if not isinstance(value, dict):
                        continue
                    names = {
                        str(value.get("NAME") or key).strip().lower(),
                        str(key).strip().lower(),
                    }
                    if text.lower() in names:
                        return str(name)
    except Exception:
        pass
    return ""


def _row_plugin(row: Any, table: Any, fallback_item: Any = None) -> str:
    payload = getattr(row, "payload", None)
    if payload is None:
        payload = fallback_item
    data = payload.to_dict() if hasattr(payload, "to_dict") else payload
    if isinstance(data, dict):
        meta = data.get("full_metadata") if isinstance(data.get("full_metadata"), dict) else {}
        extra = data.get("extra") if isinstance(data.get("extra"), dict) else {}
        plugin = str(
            data.get("plugin")
            or data.get("prov")
            or data.get("source")
            or data.get("table")
            or meta.get("plugin")
            or extra.get("plugin")
            or extra.get("source")
            or ""
        ).strip()
        if plugin:
            return plugin
        for store_value in (
            data.get("store"),
            data.get("instance"),
            meta.get("store"),
            meta.get("instance"),
            extra.get("store"),
            extra.get("instance"),
        ):
            mapped = _plugin_for_store(store_value)
            if mapped:
                return mapped
    return str(getattr(table, "table", "") or "").split(".", 1)[0]


def _row_action(table: Any, row: Any, index: int, fallback_item: Any = None) -> Dict[str, Any]:
    explicit_tokens: List[str] = []
    action = getattr(row, "selection_action", None)
    if isinstance(action, (list, tuple)) and action:
        explicit_tokens = [str(part) for part in action if part is not None]
    if not explicit_tokens:
        payload = getattr(row, "payload", None)
        data = payload.to_dict() if hasattr(payload, "to_dict") else payload
        if isinstance(data, dict):
            candidate = data.get("_selection_action")
            if isinstance(candidate, (list, tuple)) and candidate:
                explicit_tokens = [str(part) for part in candidate if part is not None]
    auto_tokens: List[str] = []
    if not explicit_tokens:
        try:
            from PluginCore.registry import selection_auto_stage_for_table

            auto = selection_auto_stage_for_table(str(getattr(table, "table", "") or ""))
            if isinstance(auto, (list, tuple)) and auto:
                auto_tokens = [str(part) for part in auto if part is not None]
        except Exception:
            auto_tokens = []
    tokens = explicit_tokens or auto_tokens
    plugin = _row_plugin(row, table, fallback_item)
    profile = _plugin_profile(plugin)
    pipe = False
    auto_stage = False
    needs_destination = False
    if profile.get("select") == "item":
        label = "Details"
        command = f"@{index}"
    elif tokens:
        label = _action_label(tokens) or "Open"
        command = " ".join(tokens)
        auto_stage = not explicit_tokens
        head = str(tokens[0]).replace("_", "-").strip().lower()
        flags = {str(part).strip().lower() for part in tokens[1:]}
        needs_destination = head == "download-file" or (
            head == "file" and ("-download" in flags or "--download" in flags)
        )
        if needs_destination:
            label = "Download…"
    else:
        pipe = True
        label = "Add…"
        command = f"@{index}"
    return {
        "label": label,
        "command": command,
        "tokens": tokens,
        "view": profile.get("select") or "command",
        "tags": bool(profile.get("tags")),
        "plugin": plugin,
        "pipe": pipe,
        "auto_stage": auto_stage,
        "needs_destination": needs_destination,
    }


_HYDRUS_SESSION_CACHE: Dict[tuple[str, str], tuple[str, float]] = {}


def _raw_url_items(value: Any) -> List[str]:
    import ast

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
    return [item for item in raw_items if item.lower().startswith(("http://", "https://"))]


def _strip_url_keys(url: str) -> str:
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(url)
    query = [
        (key, val)
        for key, val in parse_qsl(parsed.query, keep_blank_values=True)
        if key.lower() not in {"hydrus-client-api-access-key", "access_key", "api_key"}
    ]
    return urlunparse(parsed._replace(query=urlencode(query)))


def _hydrus_session_url(raw_url: str) -> str:
    """Swap a Hydrus access key in a URL for a short-lived session key."""
    import ssl
    from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

    parsed = urlparse(raw_url)
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    access_key = ""
    clean_pairs = []
    for key, value in pairs:
        if key.lower() in {"hydrus-client-api-access-key", "access_key", "api_key"}:
            access_key = access_key or str(value or "")
        else:
            clean_pairs.append((key, value))
    clean_url = urlunparse(parsed._replace(query=urlencode(clean_pairs)))
    if not access_key or parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return clean_url
    base = f"{parsed.scheme}://{parsed.netloc}"
    cache_key = (base, access_key)
    now = time.time()
    cached = _HYDRUS_SESSION_CACHE.get(cache_key)
    session_key = ""
    if cached and cached[1] > now:
        session_key = cached[0]
    else:
        try:
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if parsed.scheme == "https":
                conn = http.client.HTTPSConnection(
                    parsed.hostname, port, timeout=2.0, context=ssl._create_unverified_context()
                )
            else:
                conn = http.client.HTTPConnection(parsed.hostname, port, timeout=2.0)
            try:
                conn.request("GET", "/session_key", headers={"Hydrus-Client-API-Access-Key": access_key})
                response = conn.getresponse()
                raw = response.read()
                status = response.status
            finally:
                conn.close()
            if status == 200:
                data = json.loads(raw.decode("utf-8", errors="replace") or "{}")
                if isinstance(data, dict):
                    session_key = str(data.get("session_key") or "")
        except Exception:
            session_key = ""
        if session_key:
            _HYDRUS_SESSION_CACHE[cache_key] = (session_key, now + 1800)
    if session_key:
        clean_pairs.append(("Hydrus-Client-API-Session-Key", session_key))
        return urlunparse(parsed._replace(query=urlencode(clean_pairs)))
    clean_pairs.append(("Hydrus-Client-API-Access-Key", access_key))
    return urlunparse(parsed._replace(query=urlencode(clean_pairs)))


def _url_list(value: Any) -> List[str]:
    return [_strip_url_keys(item) for item in _raw_url_items(value)]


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
            links = [
                {"href": _hydrus_session_url(raw), "label": _strip_url_keys(raw)}
                for raw in _raw_url_items(value)
            ]
            continue
        if label.lower() == "path" and str(value).startswith("hydrus://"):
            continue
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(part) for part in value if str(part or "").strip())
        if label.lower() == "path" and str(value).lower().startswith(("http://", "https://")):
            raw_path = str(value)
            fields.append({
                "label": label,
                "value": _strip_url_keys(raw_path),
                "href": _hydrus_session_url(raw_path),
            })
            continue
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
    from SYS.pipeline_state import get_last_result_items, get_last_result_table

    items = list(get_last_result_items() or [])
    stored_items: List[Any] = []
    table = get_last_result_table()
    columns: List[str] = []
    rows: List[List[str]] = []
    actions: List[Dict[str, Any]] = []
    title = ""
    if table is None:
        return {
            "title": "",
            "columns": columns,
            "rows": rows,
            "actions": actions,
            "details": {"capabilities": {"tags": False, "select": "command"}},
        }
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
        fallback_item = items[index - 1] if index - 1 < len(items) else None
        actions.append(_row_action(table, row, index, fallback_item))
        payload = getattr(row, "payload", None)
        if payload is None and index - 1 < len(items):
            payload = items[index - 1]
        stored_items.append(payload)
        if len(rows) >= 100:
            break
    public = []
    for action in actions:
        public.append({
            "label": action.get("label") or "Open",
            "command": action.get("command") or "",
            "pipe": bool(action.get("pipe")),
            "view": action.get("view") or "command",
            "auto_stage": bool(action.get("auto_stage")),
            "needs_destination": bool(action.get("needs_destination")),
        })
    details: Dict[str, Any] = {"capabilities": {"tags": False, "select": "command"}}
    view_item = any(action.get("view") == "item" for action in actions)
    if view_item and len(stored_items) == 1:
        candidate = _detail_payload(table, items[:1])
        if not candidate.get("fields") and stored_items[0] is not None:
            try:
                candidate = _show_item(stored_items[0], 1).get("details") or candidate
            except Exception:
                pass
        if candidate:
            details = candidate
    return {
        "title": title,
        "columns": columns,
        "rows": rows,
        "actions": public,
        "details": details,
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


def _allowed_media_roots() -> List[Path]:
    roots: List[Path] = []
    try:
        from SYS.config import expand_path, get_local_storage_path, load_config, resolve_output_dir

        config = load_config()
        try:
            roots.append(Path(resolve_output_dir(config)).resolve())
        except Exception:
            pass
        try:
            local_root = get_local_storage_path(config)
            if local_root:
                roots.append(Path(local_root).resolve())
        except Exception:
            pass
        plugin_section = config.get("plugin") if isinstance(config, dict) else {}
        local_block = plugin_section.get("local") if isinstance(plugin_section, dict) else {}
        if isinstance(local_block, dict):
            for key, value in local_block.items():
                if isinstance(value, dict):
                    raw_path = value.get("path") or value.get("PATH")
                    if raw_path:
                        try:
                            roots.append(Path(expand_path(str(raw_path))).resolve())
                        except Exception:
                            pass
                elif str(key).lower() in {"path", "dir"} and isinstance(value, str):
                    try:
                        roots.append(Path(expand_path(value)).resolve())
                    except Exception:
                        pass
    except Exception:
        pass
    unique: List[Path] = []
    for root in roots:
        if root not in unique:
            unique.append(root)
    return unique


def resolve_view_file(raw_path: Any) -> Optional[Path]:
    text = str(raw_path or "").strip().strip('"')
    if not text:
        return None
    try:
        target = Path(text).expanduser().resolve()
    except Exception:
        return None
    if not target.is_file():
        return None
    for root in _allowed_media_roots():
        try:
            if target == root or root in target.parents:
                return target
        except Exception:
            continue
    return None


def _plugin_query_fields(name: str, config: Dict[str, Any]) -> List[Dict[str, Any]]:
    try:
        from PluginCore.registry import plugin_query_field_map

        mapping = plugin_query_field_map(name, config) or {}
    except Exception:
        return []
    fields = []
    for key, choices in sorted(mapping.items(), key=lambda item: str(item[0]).lower()):
        if not isinstance(choices, (list, tuple)):
            choices = []
        fields.append({
            "key": str(key),
            "choices": [str(choice) for choice in choices if str(choice or "").strip()],
        })
    return fields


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
            "query_fields": _plugin_query_fields(name, config),
            "supports_tags": bool(_plugin_profile(name).get("tags")),
        })
    plugins.sort(key=lambda item: item["name"])
    commands: List[Dict[str, Any]] = []
    try:
        from cmdnat.help import build_command_catalog

        commands = build_command_catalog()
    except Exception:
        commands = []
    return {"ok": True, "actions": list(_ACTIONS), "plugins": plugins, "commands": commands}


_SENSITIVE_CONFIG_KEYS = {
    "api",
    "api_key",
    "password",
    "token",
    "access_token",
    "secret_key",
}


def _config_case_get(mapping: Any, key: str, default: Any = None) -> Any:
    if not isinstance(mapping, dict):
        return default
    wanted = str(key or "").strip().lower()
    for existing, value in mapping.items():
        if str(existing or "").strip().lower() == wanted:
            return value
    return default


def _config_case_set(mapping: Dict[str, Any], key: str, value: Any) -> None:
    wanted = str(key or "").strip().lower()
    for existing in list(mapping.keys()):
        if str(existing or "").strip().lower() == wanted:
            mapping[existing] = value
            return
    mapping[key] = value


def _schema_field_is_secret(field: Dict[str, Any]) -> bool:
    key = str(field.get("key") or "").strip().lower()
    kind = str(field.get("type") or "").strip().lower()
    return bool(field.get("secret")) or kind == "secret" or key in _SENSITIVE_CONFIG_KEYS


def _plugin_config_names(info: Any) -> List[str]:
    cls = info.plugin_class
    names = [str(info.canonical_name or "").strip()]
    names.append(str(getattr(cls, "PLUGIN_NAME", "") or "").strip())
    names.extend(str(alias or "").strip() for alias in (getattr(cls, "PLUGIN_ALIASES", ()) or ()))
    names.extend(str(alias or "").strip() for alias in (getattr(info, "alias_names", ()) or ()))
    seen = set()
    result = []
    for name in names:
        low = name.lower()
        if not name or low in seen:
            continue
        seen.add(low)
        result.append(name)
    return result


def _plugin_config_block(plugin_section: Dict[str, Any], names: List[str]) -> Tuple[Optional[str], Dict[str, Any]]:
    folded = {str(key).lower(): key for key in plugin_section.keys()}
    for name in names:
        key = folded.get(name.lower())
        if key is not None and isinstance(plugin_section.get(key), dict):
            return key, dict(plugin_section[key])
    for name in names:
        key = folded.get(name.lower())
        if key is not None:
            return key, {}
    return None, {}


def _json_schema(schema: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    fields: List[Dict[str, Any]] = []
    for field in schema or []:
        if not isinstance(field, dict):
            continue
        cleaned: Dict[str, Any] = {}
        for key in (
            "key", "label", "type", "default", "required", "secret",
            "choices", "placeholder", "help", "group",
        ):
            if key not in field or field.get(key) is None:
                continue
            value = field[key]
            if key == "choices":
                if isinstance(value, (list, tuple)):
                    cleaned[key] = [
                        str(item) for item in value
                        if isinstance(item, (str, int, float, bool))
                    ]
                elif isinstance(value, (str, int, float, bool)):
                    cleaned[key] = [str(value)]
                continue
            if key == "default" and not isinstance(value, (str, int, float, bool, list, dict)):
                continue
            if isinstance(value, (str, int, float, bool)):
                cleaned[key] = value
            elif key == "default" and isinstance(value, list):
                cleaned[key] = [str(item) for item in value]
        fields.append(cleaned)
    return fields


def _plugin_config_entry(info: Any, config: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    from SYS.plugin_config import get_plugin_schema
    from SYS.config import normalize_multi_instance_plugin_block

    name = str(info.canonical_name or "").strip()
    schema = _json_schema(get_plugin_schema(name))
    if not name or not schema:
        return None
    multi = bool(getattr(info, "is_multi_instance", False))
    plugin_section = config.get("plugin") if isinstance(config, dict) else {}
    if not isinstance(plugin_section, dict):
        plugin_section = {}
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    label = name
    helper = ""
    description = str(getattr(info.plugin_class, "PLUGIN_DESCRIPTION", "") or "")
    try:
        plugin_obj = info.plugin_class(config)
        label = str(getattr(plugin_obj, "label", label) or label)
        helper_fn = getattr(plugin_obj, "config_helper_text", None)
        if callable(helper_fn):
            helper = str(helper_fn() or "")
    except Exception:
        pass

    def values_from(source: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, bool]]:
        values: Dict[str, Any] = {}
        secret_set: Dict[str, bool] = {}
        for field in schema:
            key = str(field.get("key") or "")
            raw = _config_case_get(source, key, None)
            if raw is None:
                raw = field.get("default", "")
            if _schema_field_is_secret(field):
                secret_set[key] = bool(raw not in (None, ""))
                values[key] = ""
            else:
                values[key] = raw if raw is not None else ""
        return values, secret_set

    if multi:
        schema_keys = {str(field.get("key") or "").strip().lower() for field in schema}
        try:
            normalized = normalize_multi_instance_plugin_block(name, raw_block, schema_keys=schema_keys)
        except Exception:
            normalized = {}
        instances = []
        for instance_name in sorted(normalized, key=lambda value: str(value).lower()):
            source = normalized.get(instance_name)
            if not isinstance(source, dict):
                continue
            values, secret_set = values_from(source)
            instances.append({
                "name": str(instance_name),
                "values": values,
                "secret_set": secret_set,
            })
        return {
            "name": name,
            "label": label,
            "description": description,
            "helper": helper,
            "multi_instance": True,
            "schema": schema,
            "instances": instances,
            "config_key": str(block_key or ""),
        }
    values, secret_set = values_from(raw_block)
    return {
        "name": name,
        "label": label,
        "description": description,
        "helper": helper,
        "multi_instance": False,
        "schema": schema,
        "values": values,
        "secret_set": secret_set,
        "config_key": str(block_key or ""),
    }


def plugin_config_catalog() -> Dict[str, Any]:
    from SYS.config import load_config
    from PluginCore.registry import REGISTRY

    config = load_config()
    entries = []
    for info in REGISTRY.iter_plugins():
        try:
            entry = _plugin_config_entry(info, config)
        except Exception:
            entry = None
        if entry:
            entries.append(entry)
    entries.sort(key=lambda item: str(item.get("name") or "").lower())
    return {"ok": True, "plugins": entries}


def save_plugin_config(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import (
        load_config,
        normalize_multi_instance_plugin_block,
        save_config,
    )
    from SYS.plugin_config import get_plugin_schema
    from PluginCore.registry import REGISTRY

    action = str(body.get("action") or "save").strip().lower()
    if action not in {"save", "delete_instance"}:
        raise ValueError("Unknown plugin config action.")
    plugin_name = str(body.get("plugin") or "").strip()
    if not plugin_name:
        raise ValueError("Plugin name is required.")
    info = REGISTRY.get(plugin_name)
    if info is None:
        raise ValueError(f"Unknown plugin: {plugin_name}")
    schema = _json_schema(get_plugin_schema(info.canonical_name))
    if not schema:
        raise ValueError(f"Plugin '{info.canonical_name}' has no configurable settings.")
    schema_by_key = {str(field.get("key") or "").strip().lower(): field for field in schema}
    schema_keys = set(schema_by_key)
    multi = bool(getattr(info, "is_multi_instance", False))
    instance_name = str(body.get("instance") or "").strip()

    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    block_key, raw_block = _plugin_config_block(plugin_section, _plugin_config_names(info))
    block_key = block_key or str(info.canonical_name).lower()
    if not isinstance(raw_block, dict):
        raw_block = {}

    if action == "delete_instance":
        if not multi:
            raise ValueError("This plugin does not use instances.")
        if not instance_name:
            raise ValueError("Instance name is required.")
        normalized = normalize_multi_instance_plugin_block(
            info.canonical_name, raw_block, schema_keys=schema_keys
        )
        existing_key = next(
            (key for key in normalized if str(key).lower() == instance_name.lower()),
            None,
        )
        if existing_key is None:
            raise ValueError(f"Instance '{instance_name}' was not found.")
        normalized.pop(existing_key, None)
        if normalized:
            plugin_section[block_key] = normalized
        else:
            plugin_section.pop(block_key, None)
        save_config(config)
        try:
            if str(info.canonical_name or "").lower() == "api":
                _refresh_handler_settings()
        except Exception:
            pass
        return {"ok": True, "plugin": _plugin_config_entry(info, load_config())}

    values = body.get("values") if isinstance(body.get("values"), dict) else {}

    def apply_values(target: Dict[str, Any]) -> None:
        for raw_key, raw_value in values.items():
            field = schema_by_key.get(str(raw_key or "").strip().lower())
            if not field:
                continue
            key = str(field.get("key") or "")
            if _schema_field_is_secret(field):
                if raw_value is None or str(raw_value) == "":
                    continue
                _config_case_set(target, key, str(raw_value))
                continue
            kind = str(field.get("type") or "text").strip().lower()
            if kind == "boolean":
                if isinstance(raw_value, bool):
                    value: Any = raw_value
                else:
                    value = str(raw_value or "").strip().lower() in {"1", "true", "yes", "on"}
            elif kind in {"integer", "int"}:
                if raw_value in (None, ""):
                    value = field.get("default", "") or ""
                else:
                    try:
                        value = int(raw_value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{field.get('label') or key} must be a whole number.") from exc
            elif kind == "float":
                if raw_value in (None, ""):
                    value = ""
                else:
                    try:
                        value = float(raw_value)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(f"{field.get('label') or key} must be a number.") from exc
            else:
                value = "" if raw_value is None else str(raw_value)
            if field.get("required") and (value is None or str(value).strip() == ""):
                raise ValueError(f"{field.get('label') or key} is required.")
            _config_case_set(target, key, value)

    if multi:
        if not instance_name:
            raise ValueError("Instance name is required.")
        normalized = normalize_multi_instance_plugin_block(
            info.canonical_name, raw_block, schema_keys=schema_keys
        )
        existing_key = next(
            (key for key in normalized if str(key).lower() == instance_name.lower()),
            None,
        )
        target_name = existing_key or instance_name
        target = dict(normalized.get(target_name) or {})
        apply_values(target)
        if _config_case_get(target, "NAME") in (None, ""):
            _config_case_set(target, "NAME", target_name)
        normalized[target_name] = target
        plugin_section[block_key] = normalized
    else:
        target = dict(raw_block)
        apply_values(target)
        plugin_section[block_key] = target

    save_config(config)
    try:
        if str(info.canonical_name or "").lower() == "api":
            _refresh_handler_settings()
    except Exception:
        pass
    return {"ok": True, "plugin": _plugin_config_entry(info, load_config())}


def update_api_token(body: Dict[str, Any]) -> Dict[str, Any]:
    from SYS.config import load_config, save_config

    raw_token = str(body.get("token") or "").strip()
    if "\n" in raw_token or "\r" in raw_token:
        raise ValueError("Token must be a single line.")
    if len(raw_token) > 512:
        raise ValueError("Token is too long.")
    config = load_config()
    plugin_section = config.get("plugin")
    if not isinstance(plugin_section, dict):
        plugin_section = {}
        config["plugin"] = plugin_section
    api_block = plugin_section.get("api")
    if not isinstance(api_block, dict):
        api_block = {}
    _config_case_set(api_block, "token", raw_token)
    plugin_section["api"] = api_block
    save_config(config)
    _refresh_handler_settings()
    return {"ok": True, "token": raw_token, "auth": bool(raw_token)}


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


def _preview_pipe_labels(tokens: List[str]) -> List[str]:
    from SYS.pipeline_executor import PipelineExecutor

    groups: List[List[str]] = []
    current: List[str] = []
    for token in tokens or []:
        if str(token) == "|":
            if current:
                groups.append(current)
                current = []
            continue
        current.append(str(token))
    if current:
        groups.append(current)
    labels: List[str] = []
    for group in groups:
        if not group:
            continue
        name = group[0].replace("_", "-").lstrip(".").lower()
        if name == "@" or name.startswith("@"):
            continue
        try:
            label = PipelineExecutor._stage_progress_label(group) or name
        except Exception:
            label = name
        labels.append(str(label))
    return labels


def _get_cli() -> Any:
    global _CLI_INSTANCE
    if _CLI_INSTANCE is not None:
        return _CLI_INSTANCE
    with _CLI_LOCK:
        if _CLI_INSTANCE is None:
            from CLI import CLI

            _CLI_INSTANCE = CLI()
    return _CLI_INSTANCE


def warm_runtime() -> None:
    """Load the CLI and cmdlet modules ahead of the first request."""
    try:
        _get_cli()
    except Exception:
        pass
    try:
        import cmdlet

        cmdlet.ensure_cmdlet_modules_loaded()
    except Exception:
        pass
    try:
        from PluginCore.registry import REGISTRY

        REGISTRY.discover()
    except Exception:
        pass


def _is_search_command(tokens: List[str]) -> bool:
    if not tokens:
        return False
    head = str(tokens[0]).replace("_", "-").strip().lower()
    if head == "search-file":
        return True
    if head == "file":
        flags = {str(token).strip().lower() for token in tokens[1:]}
        return "-search" in flags or "--search" in flags
    return False


def _execute_tokens_payload(tokens: List[str], command_text: str) -> Dict[str, Any]:
    from SYS.pipeline_state import (
        get_display_table,
        get_last_execution_result,
        get_last_result_table,
    )

    with _JOB_RUN_LOCK:
        with _pipeline_context():
            before_table = get_last_result_table()
            before_display = get_display_table()
            cli = _get_cli()
            try:
                code = int(cli._pipeline_executor.execute_tokens(list(tokens)) or 0)
            except SystemExit as exc:
                code = int(exc.code or 0) if isinstance(exc.code, int) else 1
            result = get_last_execution_result()
            changed = (
                get_last_result_table() is not before_table
                or get_display_table() is not before_display
            )
            if code == 0 and not changed:
                payload = {
                    "ok": True,
                    "code": 0,
                    "command": command_text,
                    "error": "",
                    "title": "",
                    "columns": [],
                    "rows": [],
                    "actions": [],
                    "details": {"capabilities": {"tags": False, "select": "command"}},
                    "empty": True,
                    "message": "No results found." if _is_search_command(tokens) else "",
                }
            else:
                payload = {
                    "ok": code == 0,
                    "code": code,
                    "command": command_text,
                    "error": str(result.get("error") or ""),
                    **_table_payload(),
                }
    if not payload["ok"] and not payload["error"]:
        payload["error"] = f"Command failed ({code})"
    return payload


def _job_snapshot(job_id: str, *, since: int = 0) -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        job = _JOBS.get(job_id)
        if not job:
            return None
        stages = [dict(stage) for stage in job.get("stages", []) if isinstance(stage, dict)]
        transfers = [
            dict(item)
            for item in (job.get("transfers") or {}).values()
            if isinstance(item, dict)
        ]
        events = [
            dict(item)
            for item in job.get("events", [])
            if isinstance(item, dict) and int(item.get("seq") or 0) > since
        ]
        log_text = str(job.get("logs") or "")
        stream = job.get("log_stream")
        if stream is not None:
            try:
                live = _clean_job_logs(stream.text())
                if live:
                    log_text = live
            except Exception:
                pass
        return {
            "ok": True,
            "job_id": job["id"],
            "status": job["status"],
            "command": job.get("command") or "",
            "error": job.get("error") or "",
            "percent": int(job.get("percent") or 0),
            "status_text": job.get("status_text") or "",
            "stages": stages,
            "transfers": transfers,
            "events": events,
            "event_seq": int(job.get("event_seq") or 0),
            "created": job.get("created"),
            "updated": job.get("updated"),
            "result": job.get("result"),
            "logs": log_text,
        }


def _update_job_from_event(job: Dict[str, Any], payload: Dict[str, Any]) -> None:
    if not isinstance(payload, dict):
        return
    event = str(payload.get("event") or "")
    stages = job.setdefault("stages", [])
    label = str(payload.get("pipe_label") or "")
    index: Optional[int] = None
    raw_index = payload.get("pipe_index")
    if raw_index is not None:
        try:
            index = int(raw_index)
        except (TypeError, ValueError):
            index = None
    if index is None and len(stages) == 1 and event in {
        "pipe-begin", "pipe-percent", "pipe-emit", "pipe-finish", "status"
    }:
        index = 0
    if index is not None:
        while len(stages) <= index:
            stages.append({
                "index": len(stages),
                "label": label or f"Stage {len(stages) + 1}",
                "status": "",
                "percent": 0,
                "done": 0,
                "total": 0,
                "state": "queued",
            })
        stage = stages[index]
        if label:
            stage["label"] = label
        if event == "pipe-begin":
            stage["state"] = "running"
            stage["percent"] = 0
            stage["done"] = 0
            stage["total"] = int(payload.get("total_items") or 1)
            job["status_text"] = stage["label"]
        elif event == "pipe-percent":
            pct = max(0, min(100, int(payload.get("percent") or 0)))
            stage["percent"] = pct
            stage["state"] = "done" if pct >= 100 else "running"
        elif event == "status":
            text = str(payload.get("text") or "").strip()
            stage["status"] = text
            stage["state"] = "running"
            if text:
                job["status_text"] = text
        elif event == "pipe-emit":
            done = int(payload.get("completed") or (int(stage.get("done") or 0) + 1))
            total = int(payload.get("total") or stage.get("total") or 1)
            stage["done"] = done
            stage["total"] = total
            stage["percent"] = max(0, min(100, int(round(done * 100 / max(1, total)))))
        elif event == "pipe-finish":
            stage["state"] = "done"
            stage["percent"] = 100
            stage["status"] = ""
    if event in {"transfer-begin", "transfer", "transfer-finish"}:
        key = str(payload.get("label") or "transfer")
        transfers = job.setdefault("transfers", {})
        if event == "transfer-begin":
            transfers[key] = {
                "label": key,
                "completed": 0,
                "total": int(payload.get("total") or 0),
                "percent": 0,
                "state": "running",
            }
        else:
            item = transfers.setdefault(key, {
                "label": key,
                "completed": 0,
                "total": 0,
                "percent": 0,
                "state": "running",
            })
            if payload.get("completed") is not None:
                item["completed"] = int(payload.get("completed") or 0)
            if payload.get("total"):
                item["total"] = int(payload.get("total") or 0)
            if item.get("total"):
                item["percent"] = max(0, min(100, int(round(item["completed"] * 100 / item["total"]))))
            elif payload.get("percent") is not None:
                item["percent"] = max(0, min(100, int(payload.get("percent") or 0)))
            if event == "transfer-finish":
                item["state"] = "done"
                item["percent"] = 100
    if stages:
        job["percent"] = int(round(sum(float(stage.get("percent") or 0) for stage in stages) / len(stages)))
    elif payload.get("percent") is not None:
        job["percent"] = max(0, min(100, int(payload.get("percent") or 0)))
    job["updated"] = time.time()


def _run_job(job_id: str, tokens: List[str], command_text: str, seed_items: Optional[List[Any]]) -> None:
    with _JOB_RUN_LOCK:
        with _JOBS_LOCK:
            job = _JOBS.get(job_id)
            if not job:
                return
            job["status"] = "running"
            job["started"] = time.time()
            job["updated"] = job["started"]
            if str(job.get("status_text") or "") in {"", "Queued"}:
                job["status_text"] = "Starting…"
        from SYS import pipeline as pipeline_ctx
        from SYS import logger as sys_logger

        log_stream = _JobLogStream(mirror=sys.stdout)
        previous_log_stream = sys_logger.get_thread_stream()
        sys_logger.set_thread_stream(log_stream)
        with _JOBS_LOCK:
            target = _JOBS.get(job_id)
            if target is not None:
                target["log_stream"] = log_stream

        def on_event(payload: Dict[str, Any]) -> None:
            with _JOBS_LOCK:
                target = _JOBS.get(job_id)
                if target is not None:
                    event = dict(payload) if isinstance(payload, dict) else {"event": "event"}
                    seq = int(target.get("event_seq") or 0) + 1
                    target["event_seq"] = seq
                    event["seq"] = seq
                    _update_job_from_event(target, event)
                    events = target.setdefault("events", [])
                    events.append(event)
                    if len(events) > 200:
                        del events[:-200]
                    target["result"] = None

        with _pipeline_context():
            try:
                if hasattr(pipeline_ctx, "set_progress_event_callback"):
                    pipeline_ctx.set_progress_event_callback(on_event)
                if seed_items is not None:
                    try:
                        pipeline_ctx.set_last_result_items_only(list(seed_items))
                    except Exception:
                        pass
                payload = _execute_tokens_payload(tokens, command_text)
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["logs"] = _clean_job_logs(log_stream.text())
                        target.pop("log_stream", None)
                        target["result"] = payload
                        ok = bool(payload.get("ok"))
                        target["status"] = "completed" if ok else "failed"
                        error_text = "" if ok else str(payload.get("error") or "Command failed")
                        if not ok:
                            tail_line = _tail_log_line(target.get("logs") or "")
                            if tail_line and tail_line.lower() not in error_text.lower():
                                error_text = f"{error_text}: {tail_line}"
                        target["error"] = error_text
                        target["status_text"] = "Completed" if ok else (target["error"] or "Failed")
                        stages = target.get("stages", [])
                        if ok:
                            target["percent"] = 100
                            for stage in stages:
                                stage["state"] = "done"
                                stage["percent"] = 100
                                stage["status"] = ""
                        else:
                            target["percent"] = min(99, int(target.get("percent") or 0))
                            for stage in stages:
                                if stage.get("state") != "done":
                                    stage["state"] = "failed"
                            if stages and stages[-1].get("state") == "done":
                                stages[-1]["state"] = "failed"
                        target["finished"] = time.time()
                        target["updated"] = target["finished"]
            except Exception as exc:
                with _JOBS_LOCK:
                    target = _JOBS.get(job_id)
                    if target is not None:
                        target["logs"] = _clean_job_logs(log_stream.text())
                        target.pop("log_stream", None)
                        target["status"] = "failed"
                        target["error"] = str(exc)
                        target["status_text"] = str(exc)
                        target["finished"] = time.time()
                        target["updated"] = target["finished"]
            finally:
                try:
                    if hasattr(pipeline_ctx, "set_progress_event_callback"):
                        pipeline_ctx.set_progress_event_callback(None)
                except Exception:
                    pass
                try:
                    with _JOBS_LOCK:
                        target = _JOBS.get(job_id)
                        if target is not None:
                            if not target.get("logs"):
                                target["logs"] = _clean_job_logs(log_stream.text())
                            target.pop("log_stream", None)
                except Exception:
                    pass
                try:
                    sys_logger.set_thread_stream(previous_log_stream)
                except Exception:
                    pass


def _start_job(
    command_text: str,
    tokens: List[str],
    *,
    seed_items: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    labels = _preview_pipe_labels(tokens)
    now = time.time()
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "status": "queued",
        "command": command_text,
        "error": "",
        "percent": 0,
        "status_text": "Queued",
        "created": now,
        "updated": now,
        "started": None,
        "finished": None,
        "stages": [
            {
                "index": index,
                "label": label,
                "status": "",
                "percent": 0,
                "done": 0,
                "total": 0,
                "state": "queued",
            }
            for index, label in enumerate(labels)
        ],
        "transfers": {},
        "events": [],
        "event_seq": 0,
        "result": None,
        "logs": "",
    }
    with _JOBS_LOCK:
        done_jobs = [key for key, value in _JOBS.items() if value.get("status") in {"completed", "failed"}]
        if len(done_jobs) > 20:
            for key in sorted(done_jobs, key=lambda k: _JOBS[k].get("updated") or 0)[: len(done_jobs) - 20]:
                _JOBS.pop(key, None)
        _JOBS[job_id] = job
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, list(tokens), command_text, list(seed_items) if seed_items is not None else None),
        daemon=True,
        name=f"medeia-job-{job_id}",
    )
    thread.start()
    snapshot = _job_snapshot(job_id) or {"ok": True, "job_id": job_id}
    return snapshot


def _allowed_command_heads() -> set[str]:
    import cmdlet

    try:
        cmdlet.ensure_cmdlet_modules_loaded()
    except Exception:
        pass
    return {str(name).replace("_", "-").lower() for name in cmdlet.REGISTRY.keys()}


def _validate_tokens_head(tokens: List[str]) -> None:
    head = str(tokens[0]) if tokens else ""
    if not head:
        raise ValueError("Empty command.")
    normalized = head.replace("_", "-").lower()
    bare = normalized.lstrip(".")
    if not head.startswith("@") and normalized not in _allowed_command_heads() and bare not in _allowed_command_heads():
        raise ValueError(f"Unknown Medeia command: {head}")


def run_pipeline(command: str = "", *, tokens: Optional[List[str]] = None) -> Dict[str, Any]:
    from SYS.cli_syntax import tokenize_command

    if tokens is not None:
        token_list = [str(token) for token in tokens if token is not None and str(token) != ""]
        _validate_tokens_head(token_list)
        text = str(command or "").strip() or " ".join(token_list)
        return _start_job(text, token_list)
    text = str(command or "").strip()
    head = text.split()[0] if text else ""
    _validate_tokens_head([head] if head else [])
    return _start_job(text, tokenize_command(text))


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
    from SYS.cli_syntax import tokenize_command

    result = _execute_tokens_payload(tokenize_command(command), command)
    if not result.get("ok"):
        return result
    shown = _show_item({"hash": file_hash, "hash_hex": file_hash, "instance": instance, "plugin": "hydrusnetwork"}, 1)
    shown["command"] = command
    return shown


def pipe_row(
    index: Optional[int],
    action: str,
    plugin: str,
    instance: str,
    indices: Optional[List[Any]] = None,
    tags: Optional[Any] = None,
) -> Dict[str, Any]:
    act = str(action or "add").strip().lower()
    if act != "add":
        raise ValueError("Only add is supported as a pipe follow-up.")
    raw_indices = indices if isinstance(indices, list) and indices else [index]
    selected: List[int] = []
    for raw in raw_indices:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            continue
        if value >= 1 and value not in selected:
            selected.append(value)
    if not selected:
        raise ValueError("Choose at least one row from the current table.")
    selected.sort()
    seed_items: Optional[List[Any]] = None
    with _JOB_RUN_LOCK:
        with _pipeline_context():
            from SYS.pipeline_state import get_last_result_items, get_last_result_table

            table = get_last_result_table()
            items = list(get_last_result_items() or [])
            row_count = len(getattr(table, "rows", []) or []) if table is not None else 0
            max_rows = max(row_count, len(items))
            if any(value > max_rows for value in selected):
                raise ValueError("Choose rows from the current table.")
            seed_items = items[:] if items else None
    target_plugin = str(plugin or "").strip()
    instance_name = str(instance or "").strip()
    if not target_plugin:
        raise ValueError("Choose a destination plugin.")
    configured_instances: List[str] = []
    try:
        from SYS.config import load_config

        configured_instances = _plugin_instances(load_config(), target_plugin)
    except Exception:
        configured_instances = []
    if configured_instances and not instance_name:
        raise ValueError("Choose a destination instance.")
    tag_values: List[str] = []
    raw_tags = tags if isinstance(tags, list) else (str(tags or "").split(",") if tags else [])
    for raw_tag in raw_tags:
        for part in str(raw_tag or "").split(","):
            cleaned = part.strip()
            if cleaned and cleaned not in tag_values:
                tag_values.append(cleaned)
    if tag_values and not _plugin_profile(target_plugin).get("tags"):
        raise ValueError(f"Plugin '{target_plugin}' does not support tags.")
    if len(selected) == 1:
        selection_token = f"@{selected[0]}"
    else:
        selection_token = "@{" + ",".join(str(value) for value in selected) + "}"
    tokens = [selection_token, "|", "file", "-add", "-plugin", target_plugin]
    if instance_name:
        tokens.extend(["-instance", instance_name])
    if tag_values:
        metadata_tokens = ["|", "metadata", "-add"]
        if instance_name:
            metadata_tokens.extend(["-instance", instance_name])
        metadata_tokens.extend(["-tag", ",".join(tag_values)])
        tokens.extend(metadata_tokens)
    return _start_job(" ".join(tokens), tokens, seed_items=seed_items)


def select_row(index: int) -> Dict[str, Any]:
    with _JOB_RUN_LOCK:
        with _pipeline_context():
            from SYS.pipeline_state import get_last_result_items, get_last_result_table

            table = get_last_result_table()
            items = list(get_last_result_items() or [])
            rows = getattr(table, "rows", []) or [] if table is not None else []
            if index < 1 or index > max(len(rows), len(items)):
                raise ValueError("Choose a row from the current table.")
            row = rows[index - 1] if index <= len(rows) else None
            item = getattr(row, "payload", None) if row is not None else None
            if item is None and index - 1 < len(items):
                item = items[index - 1]
            action = _row_action(table, row, index, item) if table is not None and row is not None else {}
            tokens = list(action.get("tokens") or []) if isinstance(action, dict) else []
            view = str(action.get("view") or "") if isinstance(action, dict) else ""
            if item is not None and view == "item":
                return _show_item(item, index)
            if tokens:
                if bool(action.get("needs_destination")):
                    raise ValueError("Choose a destination plugin and instance before downloading.")
                command = str(action.get("command") or f"@{index}")
                return _start_job(command, [f"@{index}"])
            raise ValueError("That row has no follow-up action.")


def _refresh_handler_settings() -> Dict[str, Any]:
    settings = read_settings()
    Handler.settings = settings
    return settings


class Handler(BaseHTTPRequestHandler):
    settings: Dict[str, Any] = {}
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = b"" if status == 204 else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        if status != 204:
            self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-medeia-token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _authorized(self) -> bool:
        token = str(self.settings.get("token") or "")
        if not token:
            return True
        if self.headers.get("X-Medeia-Token", "") == token:
            return True
        try:
            from urllib.parse import parse_qs

            query_token = (parse_qs(urlparse(self.path).query).get("token") or [""])[0]
            return query_token == token
        except Exception:
            return False

    def _send_file(self, target: Path) -> None:
        import mimetypes
        from urllib.parse import quote

        size = target.stat().st_size
        start = 0
        end = max(0, size - 1)
        status = 200
        range_header = str(self.headers.get("Range") or "").strip()
        if range_header.lower().startswith("bytes=") and size > 0:
            spec = range_header.split("=", 1)[1].split(",", 1)[0].strip()
            try:
                if spec.startswith("-"):
                    suffix = int(spec[1:])
                    start = max(0, size - suffix)
                else:
                    parts = spec.split("-", 1)
                    start = int(parts[0] or 0)
                    if len(parts) > 1 and parts[1]:
                        end = min(size - 1, int(parts[1]))
                if start <= end < size:
                    status = 206
                else:
                    start = 0
                    end = max(0, size - 1)
            except Exception:
                start = 0
                end = max(0, size - 1)
        length = (end - start + 1) if size > 0 else 0
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header(
            "Content-Disposition",
            f"inline; filename*=UTF-8''{quote(target.name)}",
        )
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "content-type, x-medeia-token")
        self.end_headers()
        with open(target, "rb") as handle:
            handle.seek(start)
            remaining = length
            while remaining > 0:
                chunk = handle.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def do_OPTIONS(self) -> None:
        self._send(204, {})

    def do_GET(self) -> None:
        parsed_url = urlparse(self.path)
        path = parsed_url.path
        if path.startswith("/job/"):
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            since = 0
            try:
                from urllib.parse import parse_qs

                raw_since = (parse_qs(parsed_url.query).get("since") or ["0"])[0]
                since = max(0, int(raw_since or 0))
            except Exception:
                since = 0
            snapshot = _job_snapshot(path.split("/", 2)[2], since=since)
            if snapshot is None:
                self._send(404, {"ok": False, "error": "Unknown job."})
                return
            self._send(200, snapshot)
            return
        if path == "/catalog":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, catalog())
            return
        if path == "/plugins/config":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            self._send(200, plugin_config_catalog())
            return
        if path == "/file":
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            from urllib.parse import parse_qs

            raw_path = (parse_qs(parsed_url.query).get("path") or [""])[0]
            target = resolve_view_file(raw_path)
            if target is None:
                self._send(404, {"ok": False, "error": "File not found or outside allowed media folders."})
                return
            self._send_file(target)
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
            "auth": bool(str(self.settings.get("token") or "")),
            "versions": _dependency_versions(),
        })

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/probe", "/run", "/select", "/tags", "/pipe", "/shutdown", "/history", "/plugins/config", "/token"}:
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
            if path == "/history":
                direction = str(body.get("direction") or "").strip().lower()
                if direction not in {"previous", "prev", "next"}:
                    raise ValueError("History direction must be previous or next.")
                with _JOB_RUN_LOCK:
                    with _pipeline_context():
                        from SYS import pipeline as pipeline_ctx

                        if direction == "next":
                            found = bool(pipeline_ctx.restore_next_result_table())
                        else:
                            found = bool(pipeline_ctx.restore_previous_result_table())
                        if not found:
                            self._send(200, {"ok": True, "found": False})
                            return
                        self._send(200, {"ok": True, "found": True, **_table_payload()})
                        return
            if path == "/plugins/config":
                self._send(200, save_plugin_config(body))
                return
            if path == "/token":
                self._send(200, update_api_token(body))
                return
            if path == "/shutdown":
                self.close_connection = True
                self._send(200, {"ok": True, "status": "shutting_down"})
                request_shutdown()
                return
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
            if path == "/pipe":
                indices_value = body.get("indices") if isinstance(body.get("indices"), list) else None
                index_value = body.get("index")
                self._send(200, pipe_row(
                    int(index_value) if index_value not in (None, "") else None,
                    str(body.get("action") or "add"),
                    str(body.get("plugin") or ""),
                    str(body.get("instance") or ""),
                    indices=indices_value,
                    tags=body.get("tags"),
                ))
                return
            if path == "/select":
                self._send(200, select_row(int(body.get("index") or 0)))
                return
            tokens = body.get("tokens") if isinstance(body.get("tokens"), list) else None
            command = str(body.get("command") or "").strip()
            if not command and tokens is None:
                command = build_command(body)
            self._send(200, run_pipeline(command, tokens=tokens))
        except ValueError as exc:
            self._send(400, {"ok": False, "error": str(exc)})
        except Exception as exc:
            self._send(500, {"ok": False, "error": str(exc)})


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


_SHUTDOWN_EVENT = threading.Event()
_SHUTDOWN_LOCK = threading.Lock()
_SHUTTING_DOWN = False


def wait_for_shutdown(timeout: Optional[float] = None) -> bool:
    return _SHUTDOWN_EVENT.wait(timeout)


def _perform_shutdown() -> None:
    global _SERVER, _SHUTTING_DOWN
    httpd = _SERVER
    _SERVER = None
    if httpd is not None:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass
    _SHUTDOWN_EVENT.set()
    with _SHUTDOWN_LOCK:
        _SHUTTING_DOWN = False


def request_shutdown() -> None:
    global _SHUTTING_DOWN
    with _SHUTDOWN_LOCK:
        if _SHUTTING_DOWN:
            return
        _SHUTTING_DOWN = True

    def _worker() -> None:
        time.sleep(0.05)
        _perform_shutdown()

    threading.Thread(target=_worker, name="medeia-api-shutdown", daemon=True).start()


def _install_hidden_subprocesses() -> None:
    """Keep console child processes hidden when the API runs under pythonw on Windows."""
    if os.name != "nt":
        return
    import subprocess

    if getattr(subprocess, "_medeia_hidden_popen", False):
        return
    create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
    original_popen = subprocess.Popen

    class HiddenPopen(original_popen):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            flags = int(kwargs.get("creationflags") or 0)
            if not (flags & (detached | new_console)):
                flags |= create_no_window
            kwargs["creationflags"] = flags
            if "startupinfo" not in kwargs:
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = 0
                kwargs["startupinfo"] = startupinfo
            super().__init__(*args, **kwargs)

    subprocess.Popen = HiddenPopen
    subprocess._medeia_hidden_popen = True


def _local_host(settings: Dict[str, Any]) -> str:
    host = str(settings.get("host") or "").strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    return host


def running_status(timeout: float = 2.0) -> Optional[Dict[str, Any]]:
    import http.client

    settings = read_settings()
    host = _local_host(settings)
    port = int(settings.get("port") or 8765)
    headers: Dict[str, str] = {}
    token = str(settings.get("token") or "")
    if token:
        headers["X-Medeia-Token"] = token
    try:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conn.request("GET", "/status", headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
    except Exception:
        return None
    if response.status != 200:
        return None
    try:
        data = json.loads(raw.decode("utf-8") or "{}")
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def stop_running() -> int:
    import http.client

    settings = read_settings()
    host = _local_host(settings)
    port = int(settings.get("port") or 8765)
    headers = {"Content-Type": "application/json"}
    token = str(settings.get("token") or "")
    if token:
        headers["X-Medeia-Token"] = token
    try:
        conn = http.client.HTTPConnection(host, port, timeout=3)
        conn.request("POST", "/shutdown", body=b"{}", headers=headers)
        response = conn.getresponse()
        raw = response.read()
        conn.close()
    except Exception as exc:
        print(f"No Medeia API is listening on {host}:{port} ({exc})")
        return 1
    if response.status != 200:
        detail = raw.decode("utf-8", errors="replace")
        print(f"Stop failed ({response.status}): {detail}")
        return 1
    print(f"Medeia API on {host}:{port} stopped.")
    return 0


def start_background(*, quiet: bool = False) -> int:
    """Launch ``python -m plugins.api`` detached, without a console window."""
    import subprocess
    import sys

    settings = read_settings()
    if not settings.get("enabled"):
        if not quiet:
            print("Medeia API plugin is disabled. Set plugin.api.enabled true first (.config).")
        return 1
    existing = running_status()
    if existing:
        if not quiet:
            host = _local_host(settings)
            port = int(settings.get("port") or 8765)
            print(f"Medeia API already running at http://{host}:{port} (pid {existing.get('pid', '?')})")
        return 0
    root = Path(__file__).resolve().parents[2]
    log_dir = root / "Log"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "medeia-api.log"
    env = os.environ.copy()
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(root) + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    log_file = open(log_path, "a", encoding="utf-8")
    try:
        log_file.write(f"\n--- starting {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n")
        log_file.flush()
        launcher = sys.executable
        if os.name == "nt":
            pythonw = Path(launcher).with_name("pythonw.exe")
            if pythonw.exists():
                launcher = str(pythonw)
        kwargs: Dict[str, Any] = {
            "cwd": str(root),
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": log_file,
            "stderr": log_file,
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000 | 0x00000200
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0
            kwargs["startupinfo"] = startupinfo
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen([launcher, "-m", "plugins.api"], **kwargs)
    except Exception as exc:
        if not quiet:
            print(f"Could not start Medeia API: {exc}")
        return 1
    finally:
        try:
            log_file.close()
        except Exception:
            pass
    deadline = time.time() + 15.0
    data: Optional[Dict[str, Any]] = None
    while time.time() < deadline:
        time.sleep(0.25)
        data = running_status(timeout=0.5)
        if data:
            break
        if proc.poll() is not None:
            data = running_status(timeout=0.5)
            break
    if data:
        if not quiet:
            host = _local_host(settings)
            port = int(settings.get("port") or 8765)
            print(f"Medeia API started at http://{host}:{port} (pid {data.get('pid', proc.pid)})")
            print(f"Log: {log_path}")
        return 0
    if not quiet:
        print(f"Medeia API did not start. See {log_path}")
        try:
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1000:]
            if tail.strip():
                print(tail.strip())
        except Exception:
            pass
    return 1


_WARMUP_STARTED = False
_WARMUP_LOCK = threading.Lock()


def _mark_warmup_started() -> None:
    global _WARMUP_STARTED
    with _WARMUP_LOCK:
        if _WARMUP_STARTED:
            return
        _WARMUP_STARTED = True
    threading.Thread(target=warm_runtime, name="medeia-warmup", daemon=True).start()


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
        _SHUTDOWN_EVENT.clear()
        _install_hidden_subprocesses()
        Handler.settings = settings
        thread = threading.Thread(target=httpd.serve_forever, name="medeia-api", daemon=True)
        thread.start()
        _SERVER = httpd
    return address
