from __future__ import annotations

import http.client
import json
import sys
import threading
import time
from typing import Any, Dict, List, Optional


_LOCAL = threading.local()
_LOCAL_HEADS = {".config", "config", ".worker", "worker", "workers"}


class local_execution:
    """Run CLI execution locally for the current thread (server/worker bypass)."""

    def __enter__(self) -> "local_execution":
        self._previous = bool(getattr(_LOCAL, "bypass", False))
        _LOCAL.bypass = True
        return self

    def __exit__(self, *args: Any) -> bool:
        _LOCAL.bypass = self._previous
        return False


def _settings() -> Dict[str, Any]:
    from plugins.api import server

    return server.read_settings()


def _request(
    settings: Dict[str, Any],
    method: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    *,
    timeout: float = 5.0,
) -> tuple[int, Dict[str, Any]]:
    from plugins.api import server

    host = server._local_host(settings)
    port = int(settings.get("port") or 8765)
    headers: Dict[str, str] = {}
    token = str(settings.get("token") or "")
    if token:
        headers["X-Medeia-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.request(method, path, body=data, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        status = response.status
    finally:
        conn.close()
    try:
        parsed = json.loads(raw.decode("utf-8", errors="replace") or "{}") if raw else {}
    except Exception:
        parsed = {}
    return status, parsed if isinstance(parsed, dict) else {}


def _should_route(tokens: List[str]) -> Optional[Dict[str, Any]]:
    if getattr(_LOCAL, "bypass", False):
        return None
    if not tokens:
        return None
    head = str(tokens[0]).replace("_", "-").strip().lower()
    if head in _LOCAL_HEADS:
        return None
    try:
        settings = _settings()
    except Exception:
        return None
    if not settings.get("enabled") or not settings.get("frontend", True):
        return None
    return settings


def _ensure_api(settings: Dict[str, Any]) -> bool:
    from plugins.api import server

    if server.running_status(timeout=0.8):
        return True
    try:
        if server.start_background(quiet=True) == 0:
            return bool(server.running_status(timeout=1.0))
    except Exception:
        pass
    return False


class _ApiProgress:
    def __init__(self, labels: List[str]) -> None:
        self.ui: Any = None
        self.labels = [str(label or f"Stage {index + 1}") for index, label in enumerate(labels)]
        self.states: List[Optional[str]] = [None for _ in self.labels]
        self.percents: List[Optional[int]] = [None for _ in self.labels]
        self.statuses: List[Optional[str]] = [None for _ in self.labels]
        self.finished: List[bool] = [False for _ in self.labels]
        if not self.labels:
            return
        try:
            from SYS.models import PipelineLiveProgress

            self.ui = PipelineLiveProgress(self.labels, enabled=True)
            self.ui.start()
        except Exception:
            self.ui = None

    def update(self, snapshot: Dict[str, Any]) -> None:
        if self.ui is None:
            return
        stages = snapshot.get("stages") or []
        for index, stage in enumerate(stages):
            if index >= len(self.labels) or not isinstance(stage, dict):
                continue
            state = str(stage.get("state") or "")
            try:
                percent = int(stage.get("percent") or 0)
            except (TypeError, ValueError):
                percent = 0
            status = str(stage.get("status") or "")
            previous = self.states[index]
            if state == "running" and previous in (None, "queued"):
                try:
                    self.ui.begin_pipe(index, total_items=1, items_preview=None)
                except Exception:
                    pass
            if previous is not None or state == "running":
                if self.percents[index] != percent:
                    try:
                        self.ui.set_pipe_percent(index, percent)
                    except Exception:
                        pass
                    self.percents[index] = percent
                if status != self.statuses[index]:
                    try:
                        if status:
                            self.ui.set_pipe_status_text(index, status)
                        else:
                            self.ui.clear_pipe_status_text(index)
                    except Exception:
                        pass
                    self.statuses[index] = status
            if state in {"done", "failed"} and not self.finished[index]:
                try:
                    if percent < 100 and state == "done":
                        self.ui.set_pipe_percent(index, 100)
                    self.ui.finish_pipe(index, force_complete=(state == "done"))
                except Exception:
                    pass
                self.finished[index] = True
            self.states[index] = state
        transfers = [item for item in (snapshot.get("transfers") or []) if isinstance(item, dict)]
        if transfers:
            transfer = transfers[-1]
            text = f"{transfer.get('label') or 'transfer'} {int(transfer.get('percent') or 0)}%"
            for index, state in enumerate(self.states):
                if state == "running":
                    if self.statuses[index] != text:
                        try:
                            self.ui.set_pipe_status_text(index, text)
                        except Exception:
                            pass
                        self.statuses[index] = text
                    break

    def stop(self) -> None:
        if self.ui is not None:
            try:
                self.ui.stop()
            except Exception:
                pass


def _render_result(payload: Dict[str, Any]) -> None:
    try:
        from SYS.rich_display import stdout_console, suspend_live_output
    except Exception:
        return
    console = stdout_console()
    columns = payload.get("columns") if isinstance(payload.get("columns"), list) else []
    rows = payload.get("rows") if isinstance(payload.get("rows"), list) else []
    details = payload.get("details") if isinstance(payload.get("details"), dict) else {}
    fields = details.get("fields") if isinstance(details.get("fields"), list) else []
    tag_groups = details.get("tag_groups") if isinstance(details.get("tag_groups"), list) else []
    tags = details.get("tags") if isinstance(details.get("tags"), list) else []
    title = str(payload.get("title") or "")
    if columns and not fields:
        from SYS.result_table import Table as ResultTable

        result_table = ResultTable(title=title)
        for row in rows:
            cells = [str(cell) for cell in (row or [])]
            while len(cells) < len(columns):
                cells.append("")
            result_row = result_table.add_row()
            for column, cell in zip(columns, cells[: len(columns)]):
                result_row.add_column(str(column), cell)
        with suspend_live_output():
            console.print()
            console.print(result_table.to_rich())
    if fields or tag_groups or tags:
        from SYS.result_table import ItemDetailView

        meta: Dict[str, Any] = {}
        for field in fields:
            if not isinstance(field, dict):
                continue
            label = str(field.get("label") or "")
            links = field.get("links") if isinstance(field.get("links"), list) else []
            if links:
                value = ", ".join(
                    str(link.get("href") or link.get("label") or "")
                    for link in links
                    if isinstance(link, dict)
                )
            else:
                value = str(field.get("value") or "")
            meta[label] = value
        tag_values: List[str] = []
        for group in tag_groups:
            if not isinstance(group, dict):
                continue
            namespace = str(group.get("namespace") or "")
            for value in group.get("values") or []:
                tag_values.append(f"{namespace}:{value}" if namespace else str(value))
        tag_values.extend(str(tag) for tag in tags)
        if tag_values:
            meta["Tags"] = tag_values
        view = ItemDetailView(
            title="",
            item_metadata=meta,
            detail_title=str(details.get("title") or "Item Details"),
        )
        with suspend_live_output():
            console.print()
            console.print(view.to_rich())


def navigate_history_via_api(direction: str, *, quiet: bool = False) -> Optional[bool]:
    """Move through server result-table history. None means API is unavailable."""
    settings = None
    if not getattr(_LOCAL, "bypass", False):
        try:
            settings = _settings()
        except Exception:
            settings = None
    if not settings or not settings.get("enabled") or not settings.get("frontend", True):
        return None
    if not _ensure_api(settings):
        return None
    try:
        status, data = _request(
            settings,
            "POST",
            "/history",
            {"direction": "next" if direction == "next" else "previous"},
            timeout=10.0,
        )
    except Exception:
        return None
    if status != 200 or not data.get("ok"):
        if not quiet:
            error = str(data.get("error") or f"History request failed ({status})")
            print(error, file=sys.stderr)
        return False
    if not data.get("found"):
        return False
    if not quiet:
        _render_result(data)
    return True


def run_tokens_via_api(
    tokens: Optional[List[str]],
    *,
    command_text: str = "",
    quiet: bool = False,
) -> Optional[int]:
    """Execute tokens or a command string through the Medeia API.

    Returns None when local fallback is needed.
    """
    if tokens is None:
        if not str(command_text or "").strip():
            return None
        settings = _should_route(["pipeline"])
        payload: Dict[str, Any] = {"command": str(command_text)}
        display_text = str(command_text)
    else:
        settings = _should_route(tokens)
        payload = {"tokens": list(tokens), "command": command_text}
        display_text = command_text
    if settings is None:
        return None
    if not _ensure_api(settings):
        return None
    try:
        status, start = _request(settings, "POST", "/run", payload, timeout=10.0)
    except Exception:
        return None
    if status != 200 or not start.get("ok"):
        error = str(start.get("error") or f"API request failed ({status})")
        if not quiet:
            print(error, file=sys.stderr)
        return 1
    job_id = str(start.get("job_id") or "")
    if not job_id:
        return None
    local_callback = None
    try:
        from SYS import pipeline as pipeline_ctx

        getter = getattr(pipeline_ctx, "get_progress_event_callback", None)
        if callable(getter):
            local_callback = getter()
    except Exception:
        local_callback = None
    progress = None
    if not quiet:
        try:
            from SYS.rich_display import terminal_supports_live_progress

            if terminal_supports_live_progress():
                labels = [
                    str(stage.get("label") or "")
                    for stage in (start.get("stages") or [])
                    if isinstance(stage, dict)
                ]
                progress = _ApiProgress(labels)
        except Exception:
            progress = None
    snapshot = start
    last_seq = 0
    try:
        while True:
            events = snapshot.get("events") if isinstance(snapshot.get("events"), list) else []
            for event in events:
                if not isinstance(event, dict):
                    continue
                seq = int(event.get("seq") or 0)
                if seq <= last_seq:
                    continue
                last_seq = seq
                if callable(local_callback):
                    try:
                        local_callback(event)
                    except Exception:
                        pass
            if progress is not None:
                try:
                    progress.update(snapshot)
                except Exception:
                    pass
            job_status = str(snapshot.get("status") or "")
            if job_status in {"completed", "failed"}:
                break
            time.sleep(0.15)
            try:
                req_status, next_snapshot = _request(settings, "GET", f"/job/{job_id}?since={last_seq}", timeout=5.0)
            except Exception:
                next_snapshot = {}
                req_status = 0
            if req_status != 200 or not next_snapshot.get("ok"):
                break
            snapshot = next_snapshot
    finally:
        if progress is not None:
            progress.stop()
    result = snapshot.get("result") if isinstance(snapshot.get("result"), dict) else {}
    ok = str(snapshot.get("status") or "") == "completed" and bool(result.get("ok", True))
    error = str(snapshot.get("error") or result.get("error") or "")
    try:
        from SYS import pipeline_state

        pipeline_state.set_last_execution_result(
            status="completed" if ok else "failed",
            error="" if ok else (error or "Pipeline failed"),
            command_text=str(snapshot.get("command") or display_text or ""),
        )
    except Exception:
        pass
    if not quiet:
        if result:
            message = str(result.get("message") or "").strip()
            if message:
                print(message, file=sys.stderr)
            _render_result(result)
        if not ok:
            print(error or "Pipeline failed", file=sys.stderr)
    return 0 if ok else 1


def run_command_via_api(command_text: str, *, quiet: bool = False) -> Optional[int]:
    return run_tokens_via_api(None, command_text=command_text, quiet=quiet)
