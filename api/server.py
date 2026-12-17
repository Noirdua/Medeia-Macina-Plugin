from __future__ import annotations

import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

_SERVER: Optional[ThreadingHTTPServer] = None
_LAST_ACTIONS: List[Dict[str, Any]] = []
_LAST_ITEMS: List[Any] = []
_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_LOCK = threading.Lock()
_JOB_RUN_LOCK = threading.RLock()
_CLI_INSTANCE: Any = None
_CLI_LOCK = threading.Lock()
_PROFILE_CACHE: Dict[str, Dict[str, Any]] = {}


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
    return {
        "enabled": enabled in {"1", "true", "yes", "on"},
        "host": host,
        "port": port,
        "token": str(block.get("token") or os.environ.get("MEDEIA_API_TOKEN") or "").strip(),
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
    pipe = False
    if profile.get("select") == "item":
        label = "Details"
        command = f"@{index}"
    elif tokens:
        label = _action_label(tokens) or "Open"
        command = " ".join(tokens)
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
    from SYS.pipeline_state import get_last_result_items, get_last_result_table

    global _LAST_ITEMS, _LAST_ACTIONS
    items = list(get_last_result_items() or [])
    stored_items: List[Any] = []
    table = get_last_result_table()
    columns: List[str] = []
    rows: List[List[str]] = []
    actions: List[Dict[str, Any]] = []
    title = ""
    if table is None:
        _LAST_ITEMS = []
        _LAST_ACTIONS = []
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
        actions.append(_row_action(table, row, index))
        payload = getattr(row, "payload", None)
        if payload is None and index - 1 < len(items):
            payload = items[index - 1]
        stored_items.append(payload)
        if len(rows) >= 100:
            break
    _LAST_ITEMS = stored_items
    _LAST_ACTIONS = actions
    public = []
    for action in actions:
        public.append({
            "label": action.get("label") or "Open",
            "command": action.get("command") or "",
            "pipe": bool(action.get("pipe")),
        })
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
    commands: List[Dict[str, Any]] = []
    try:
        from cmdnat.help import build_command_catalog

        commands = build_command_catalog()
    except Exception:
        commands = []
    return {"ok": True, "actions": list(_ACTIONS), "plugins": plugins, "commands": commands}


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


def _execute_tokens_payload(tokens: List[str], command_text: str) -> Dict[str, Any]:
    from SYS.pipeline_state import get_last_execution_result

    with _JOB_RUN_LOCK:
        cli = _get_cli()
        code = int(cli._run_tokens(list(tokens)) or 0)
    result = get_last_execution_result()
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


def _job_snapshot(job_id: str) -> Optional[Dict[str, Any]]:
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
            "created": job.get("created"),
            "updated": job.get("updated"),
            "result": job.get("result"),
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


def _run_job(job_id: str, tokens: List[str], command_text: str, rehydrate: bool) -> None:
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

        def on_event(payload: Dict[str, Any]) -> None:
            with _JOBS_LOCK:
                target = _JOBS.get(job_id)
                if target is not None:
                    _update_job_from_event(target, payload)
                    target["result"] = None

        try:
            if hasattr(pipeline_ctx, "set_progress_event_callback"):
                pipeline_ctx.set_progress_event_callback(on_event)
            if rehydrate:
                try:
                    pipeline_ctx.set_last_result_items_only(list(_LAST_ITEMS))
                except Exception:
                    pass
            payload = _execute_tokens_payload(tokens, command_text)
            with _JOBS_LOCK:
                target = _JOBS.get(job_id)
                if target is not None:
                    target["result"] = payload
                    ok = bool(payload.get("ok"))
                    target["status"] = "completed" if ok else "failed"
                    target["error"] = "" if ok else str(payload.get("error") or "Command failed")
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


def _start_job(command_text: str, tokens: List[str], *, rehydrate: bool = False) -> Dict[str, Any]:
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
        "result": None,
    }
    with _JOBS_LOCK:
        done_jobs = [key for key, value in _JOBS.items() if value.get("status") in {"completed", "failed"}]
        if len(done_jobs) > 20:
            for key in sorted(done_jobs, key=lambda k: _JOBS[k].get("updated") or 0)[: len(done_jobs) - 20]:
                _JOBS.pop(key, None)
        _JOBS[job_id] = job
    thread = threading.Thread(
        target=_run_job,
        args=(job_id, list(tokens), command_text, rehydrate),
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


def run_pipeline(command: str) -> Dict[str, Any]:
    from SYS.cli_syntax import tokenize_command

    text = str(command or "").strip()
    head = text.split()[0] if text else ""
    normalized = head.replace("_", "-").lower()
    bare = normalized.lstrip(".")
    if not head.startswith("@") and normalized not in _allowed_command_heads() and bare not in _allowed_command_heads():
        raise ValueError(f"Unknown Medeia command: {head}")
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


def pipe_row(index: int, action: str, plugin: str, instance: str) -> Dict[str, Any]:
    if index < 1 or index > len(_LAST_ITEMS):
        raise ValueError("Choose a row from the current table.")
    act = str(action or "add").strip().lower()
    if act != "add":
        raise ValueError("Only add is supported as a pipe follow-up.")
    target_plugin = str(plugin or "hydrusnetwork").strip() or "hydrusnetwork"
    tokens = [f"@{index}", "|", "file", "-add", "-plugin", target_plugin]
    instance_name = str(instance or "").strip()
    if instance_name:
        tokens.extend(["-instance", instance_name])
    return _start_job(" ".join(tokens), tokens, rehydrate=True)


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
        return _execute_tokens_payload(tokens, " ".join(tokens))
    raise ValueError("That row has no follow-up action.")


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
        return self.headers.get("X-Medeia-Token", "") == token

    def do_OPTIONS(self) -> None:
        self._send(204, {})

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path.startswith("/job/"):
            if not self._authorized():
                self._send(401, {"ok": False, "error": "Bad token"})
                return
            snapshot = _job_snapshot(path.split("/", 2)[2])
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
        })

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if path not in {"/probe", "/run", "/select", "/tags", "/pipe", "/shutdown"}:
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
                self._send(200, pipe_row(
                    int(body.get("index") or 0),
                    str(body.get("action") or "add"),
                    str(body.get("plugin") or ""),
                    str(body.get("instance") or ""),
                ))
                return
            if path == "/select":
                self._send(200, select_row(int(body.get("index") or 0)))
                return
            command = str(body.get("command") or "").strip()
            if not command:
                command = build_command(body)
            self._send(200, run_pipeline(command))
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


def stop_running() -> int:
    import http.client

    settings = read_settings()
    host = str(settings.get("host") or "").strip()
    if host in {"", "0.0.0.0", "::", "[::]"}:
        host = "127.0.0.1"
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
        Handler.settings = settings
        thread = threading.Thread(target=httpd.serve_forever, name="medeia-api", daemon=True)
        thread.start()
        _SERVER = httpd
    return address
