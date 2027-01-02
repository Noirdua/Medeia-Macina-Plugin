from __future__ import annotations

import contextvars
import sys
import random
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, quote, unquote, urlparse

from PluginCore.base import Plugin, SearchResult
from .store_backend import HydrusStoreOperations
from SYS.selection_builder import build_hash_store_selection
from SYS.utils import format_bytes


_SHA256_RE = re.compile(r"\b[a-fA-F0-9]{64}\b")


def _normalize_hash(value: Any) -> str:
    from SYS.utils import normalize_sha256_hex

    return normalize_sha256_hex(value) or ""


def get_store_backend_classes() -> Dict[str, Any]:
    """Expose Hydrus store backends through the plugin package.

    Store discovery should flow through this plugin-owned hook so the backend can
    stay inside the Hydrus plugin package while older import paths remain available
    through compatibility shims.
    """
    from .store_proxy import HydrusStoreProxy

    return {"hydrusnetwork": HydrusStoreProxy}


_LAST_SEARCH_TOTAL: contextvars.ContextVar[int] = contextvars.ContextVar(
    "medeia_hydrus_last_search_total", default=0
)


class HydrusNetwork(Plugin):
    @property
    def last_search_total(self) -> int:
        return int(_LAST_SEARCH_TOTAL.get() or 0)

    @last_search_total.setter
    def last_search_total(self, value: Any) -> None:
        try:
            _LAST_SEARCH_TOTAL.set(max(0, int(value or 0)))
        except Exception:
            _LAST_SEARCH_TOTAL.set(0)

    PLUGIN_NAME = "hydrusnetwork"

    def api_profile(self) -> Dict[str, Any]:
        return {"select": "item", "tags": True, "urls": True, "delete": True}
    PLUGIN_ALIASES = ("hydrus",)
    PLUGIN_DESCRIPTION = "Connects to HydrusNetwork API enabled servers."
    PLUGIN_AUTHOR = "medeia"
    PLUGIN_VERSION = "1.1.0"
    URL = ("hydrus://",)
    EXPOSE_AS_FILE_PROVIDER = True
    MULTI_INSTANCE = True
    ITEM_DETAIL_FIELDS = (
        ("File ID", "file_id", "Hash"),
        ("MIME", "mime", "Hash"),
    )
    SUPPORTED_CMDLETS = frozenset({
        "add-file", "delete-file", "download-file", "get-file", "get-metadata",
        "tag",
        "get-url", "add-url", "delete-url",
        "get-note", "set-note", "delete-note",
        "search-file",
    })

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        from .store_backend import HydrusStoreOperations
        return HydrusStoreOperations.config_schema()

    @property
    def label(self) -> str:
        return "Hydrus Network"

    def validate(self) -> bool:
        return bool(self._configured_store_names())

    def config_helper_text(self) -> str:
        return "Hydrus uses plugin.hydrusnetwork instances. This plugin delegates to those configured Hydrus instances."

    def item_detail_fields(self, item: Any) -> List[Tuple[str, Any, str]]:
        rows = list(super().item_detail_fields(item))
        metadata = self.item_metadata(item)
        width = metadata.get("width")
        height = metadata.get("height")
        if width and height:
            rows.append(("Dimensions", f"{width}×{height}", "Hash"))
        return rows

    def _probe_hydrus_instance(
        self,
        instance_name: str,
        url: str,
        api_key: str,
        *,
        timeout: float = 5.0,
    ) -> Dict[str, Any]:
        import httpx
        from API.httpx_shared import get_shared_httpx_client

        name = str(instance_name or "default").strip() or "default"
        raw_url = str(url or "").strip()
        key = str(api_key or "").strip()
        if not raw_url:
            return {"instance": name, "ok": False, "detail": "URL is required."}
        if not key:
            return {"instance": name, "ok": False, "detail": "API key is required."}
        base_url = raw_url if "://" in raw_url else f"http://{raw_url}"
        base_url = base_url.rstrip("/")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return {"instance": name, "ok": False, "detail": f"Invalid URL: {raw_url}"}

        def _error_text(response: Any) -> str:
            try:
                payload = response.json()
                if isinstance(payload, dict):
                    for field in ("error", "message"):
                        value = payload.get(field)
                        if value:
                            return str(value)
            except Exception:
                pass
            try:
                text = str(response.text or "").strip()
            except Exception:
                text = ""
            return text[:300]

        try:
            client = get_shared_httpx_client(timeout=max(1.0, float(timeout)), verify_ssl=False)
        except Exception:
            client = httpx.Client(timeout=max(1.0, float(timeout)), verify=False, follow_redirects=True)
        try:
            version_resp = client.get(f"{base_url}/api_version", follow_redirects=True)
        except Exception as exc:
            return {"instance": name, "ok": False, "url": base_url, "detail": f"Could not connect to {base_url}: {exc}"}
        if version_resp.status_code >= 400:
            extra = _error_text(version_resp)
            suffix = f" — {extra}" if extra else ""
            return {
                "instance": name,
                "ok": False,
                "url": base_url,
                "detail": f"Hydrus /api_version returned HTTP {version_resp.status_code}{suffix}",
            }
        try:
            version_payload = version_resp.json()
        except Exception:
            return {"instance": name, "ok": False, "url": base_url, "detail": "Hydrus /api_version returned invalid JSON."}
        if not isinstance(version_payload, dict):
            return {
                "instance": name,
                "ok": False,
                "url": base_url,
                "detail": "Hydrus /api_version returned an unexpected response.",
            }

        try:
            verify_resp = client.get(
                f"{base_url}/verify_access_key",
                headers={"Hydrus-Client-API-Access-Key": key},
                follow_redirects=True,
            )
        except Exception as exc:
            return {"instance": name, "ok": False, "url": base_url, "detail": f"Could not verify API key at {base_url}: {exc}"}
        if verify_resp.status_code in {400, 401, 403}:
            extra = _error_text(verify_resp)
            suffix = f" — {extra}" if extra else ""
            return {
                "instance": name,
                "ok": False,
                "url": base_url,
                "detail": f"API key was rejected (HTTP {verify_resp.status_code}){suffix}",
            }
        if verify_resp.status_code >= 400:
            extra = _error_text(verify_resp)
            suffix = f" — {extra}" if extra else ""
            return {
                "instance": name,
                "ok": False,
                "url": base_url,
                "detail": f"Hydrus /verify_access_key returned HTTP {verify_resp.status_code}{suffix}",
            }
        try:
            verify_payload = verify_resp.json()
        except Exception:
            return {"instance": name, "ok": False, "url": base_url, "detail": "Hydrus /verify_access_key returned invalid JSON."}
        if not isinstance(verify_payload, dict):
            return {
                "instance": name,
                "ok": False,
                "url": base_url,
                "detail": "Hydrus /verify_access_key returned an unexpected response.",
            }

        api_version = version_payload.get("version") or version_payload.get("api_version") or ""
        hydrus_version = version_payload.get("hydrus_version") or ""
        if hydrus_version and api_version:
            detail = f"Connected — Hydrus {hydrus_version} (API v{api_version})"
        elif api_version:
            detail = f"Connected — Hydrus API v{api_version}"
        elif hydrus_version:
            detail = f"Connected — Hydrus {hydrus_version}"
        else:
            detail = "Connected — API key verified."

        # Verify that the key can actually search files. /verify_access_key alone
        # succeeds even when the key is missing GET /get_files/search_files permission,
        # which otherwise leads to empty results with no visible error.
        search_detail = ""
        try:
            import json as _json

            search_resp = client.get(
                f"{base_url}/get_files/search_files",
                params={
                    "tags": _json.dumps(["system:everything"]),
                    "return_hashes": "false",
                    "return_file_ids": "true",
                    "return_file_count": "true",
                },
                headers={
                    "Hydrus-Client-API-Access-Key": key,
                    "Accept": "application/json",
                },
                follow_redirects=True,
            )
            if search_resp.status_code in {401, 403}:
                extra = _error_text(search_resp)
                suffix = f" — {extra}" if extra else ""
                return {
                    "instance": name,
                    "ok": False,
                    "url": base_url,
                    "detail": (
                        f"API key verified, but file search is not permitted "
                        f"(HTTP {search_resp.status_code}){suffix}. "
                        "Enable GET /get_files/search_files for this Hydrus API key."
                    ),
                    "api_version": api_version,
                    "hydrus_version": hydrus_version,
                }
            if search_resp.status_code >= 400:
                extra = _error_text(search_resp)
                suffix = f" — {extra}" if extra else ""
                return {
                    "instance": name,
                    "ok": False,
                    "url": base_url,
                    "detail": f"API key verified, but file search failed (HTTP {search_resp.status_code}){suffix}",
                    "api_version": api_version,
                    "hydrus_version": hydrus_version,
                }
            try:
                search_payload = search_resp.json()
            except Exception:
                search_payload = {}
            file_count = None
            if isinstance(search_payload, dict):
                for count_key in ("file_count", "file_count_inclusive", "num_files"):
                    if isinstance(search_payload.get(count_key), int):
                        file_count = int(search_payload[count_key])
                        break
                if file_count is None and isinstance(search_payload.get("file_ids"), list):
                    file_count = len(search_payload["file_ids"])
            if isinstance(file_count, int):
                search_detail = f"; search OK ({file_count} file{'s' if file_count != 1 else ''})"
            else:
                search_detail = "; search OK"
        except Exception as exc:
            return {
                "instance": name,
                "ok": False,
                "url": base_url,
                "detail": f"API key verified, but file search check failed: {exc}",
                "api_version": api_version,
                "hydrus_version": hydrus_version,
            }
        return {
            "instance": name,
            "ok": True,
            "url": base_url,
            "detail": detail + search_detail,
            "api_version": api_version,
            "hydrus_version": hydrus_version,
        }

    def test_connection(
        self,
        *,
        instance: Optional[str] = None,
        values: Optional[Dict[str, Any]] = None,
        timeout: float = 5.0,
    ) -> Dict[str, Any]:
        values_map: Dict[str, Any] = {}
        if isinstance(values, dict):
            for raw_key, raw_value in values.items():
                values_map[str(raw_key or "").strip().lower()] = raw_value
        url_provided = "url" in values_map
        api_provided = "api" in values_map
        configured = self._configured_store_entries()
        wanted = str(instance or "").strip()
        targets: List[Tuple[str, str, str]] = []
        if wanted:
            match = next(
                (dict(entry) for name, entry in configured if str(name).lower() == wanted.lower()),
                None,
            )
            entry = match or {}
            url_val = values_map.get("url") if url_provided else entry.get("URL")
            api_raw = values_map.get("api") if api_provided else None
            api_val = str(api_raw or "").strip() or str(entry.get("API") or "").strip()
            targets.append((wanted, str(url_val or "").strip(), api_val))
        else:
            for name, entry in configured:
                targets.append((
                    name,
                    str(entry.get("URL") or "").strip(),
                    str(entry.get("API") or "").strip(),
                ))
            if not targets and (url_provided or api_provided):
                targets.append((
                    "default",
                    str(values_map.get("url") or "").strip(),
                    str(values_map.get("api") or "").strip(),
                ))
        if not targets:
            return {
                "ok": False,
                "plugin": self.name,
                "status": "missing",
                "detail": "No Hydrus instances are configured.",
                "instances": [],
            }
        results = [
            self._probe_hydrus_instance(name, url, api_key, timeout=timeout)
            for name, url, api_key in targets
        ]
        ok = all(bool(item.get("ok")) for item in results)
        if len(results) == 1:
            detail = str(results[0].get("detail") or "")
        elif ok:
            detail = f"All {len(results)} Hydrus instances connected."
        else:
            detail = "; ".join(
                f"{item.get('instance')}: {item.get('detail')}"
                for item in results
                if not item.get("ok")
            )
        return {
            "ok": ok,
            "plugin": self.name,
            "status": "ok" if ok else "error",
            "detail": detail,
            "instances": results,
        }

    def status_summary(self) -> Dict[str, Any]:
        result = self.test_connection(timeout=2.5)
        raw_instances = result.get("instances")
        instances = raw_instances if isinstance(raw_instances, list) else []
        names = [
            str(item.get("instance") or "").strip()
            for item in instances
            if isinstance(item, dict) and str(item.get("instance") or "").strip()
        ]
        if not instances:
            return {
                "status": "DISABLED",
                "name": self.label,
                "plugin": self.name,
                "detail": "Not configured",
                "instances": [],
            }
        ok = bool(result.get("ok"))
        return {
            "status": "ENABLED" if ok else "DISABLED",
            "name": self.label,
            "plugin": self.name,
            "detail": str(result.get("detail") or ("Connected" if ok else "Connection failed")),
            "instances": names,
            "instance": names[0] if len(names) == 1 else "",
        }

    def extract_query_arguments(self, query: str) -> Tuple[str, Dict[str, Any]]:
        import re

        from SYS.utils import split_instance_names

        query_text = str(query or "").strip()
        if not query_text:
            return "", {}

        # Split only on top-level commas so predicate values keep their spaces
        # and commas between clauses remain intact for the search parser.
        segments: List[str] = []
        current: List[str] = []
        depth = 0
        quote = ""
        for ch in query_text:
            if quote:
                current.append(ch)
                if ch == quote:
                    quote = ""
                continue
            if ch in {"'", '"'}:
                quote = ch
                current.append(ch)
                continue
            if ch == "[":
                depth += 1
                current.append(ch)
                continue
            if ch == "]":
                depth = max(0, depth - 1)
                current.append(ch)
                continue
            if ch == "," and depth == 0:
                segments.append("".join(current).strip())
                current = []
                continue
            current.append(ch)
        if current or segments:
            segments.append("".join(current).strip())

        instances: List[str] = []
        kept_segments: List[str] = []
        instance_token_re = re.compile(r"^(instance|store)\s*[:=]\s*(.+)$", re.IGNORECASE)
        for segment in segments:
            if not segment:
                continue
            direct_match = instance_token_re.match(segment)
            if direct_match:
                instances.extend(split_instance_names(direct_match.group(2).strip()))
                continue
            kept_tokens: List[str] = []
            for token in segment.split():
                token_match = instance_token_re.match(token)
                if token_match:
                    instances.extend(split_instance_names(token_match.group(2).strip()))
                    continue
                kept_tokens.append(token)
            cleaned = " ".join(kept_tokens).strip()
            if cleaned:
                kept_segments.append(cleaned)

        text = ", ".join(kept_segments).strip()
        filters: Dict[str, Any] = {}
        if instances:
            names = split_instance_names(",".join(instances))
            joined = ",".join(names)
            filters["instance"] = joined
            filters["store"] = joined
        return text, filters

    def get_table_title(self, query: str, filters: Optional[Dict[str, Any]] = None) -> str:
        store_name = str((filters or {}).get("instance") or (filters or {}).get("store") or "").strip()
        query_text = str(query or "").strip() or "*"
        if store_name:
            return f"Hydrus: {query_text} @ {store_name}"
        if bool((filters or {}).get("all_instances")):
            return f"Hydrus: {query_text} @ *"
        return f"Hydrus: {query_text}"

    def get_table_metadata(self, query: str, filters: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        meta = super().get_table_metadata(query, filters)
        meta.update({
            "stores": self._configured_store_names(),
            "instance": str((filters or {}).get("instance") or (filters or {}).get("store") or "").strip(),
            "store": str((filters or {}).get("instance") or (filters or {}).get("store") or "").strip(),
        })
        return meta

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        offset: int = 0,
        **kwargs: Any,
    ) -> List[SearchResult]:
        _ = kwargs
        max_results = max(0, int(limit or 0))
        try:
            start_offset = max(0, int(offset or (filters or {}).get("offset") or 0))
        except Exception:
            start_offset = 0
        self.last_search_total = 0
        if max_results <= 0:
            return []

        target_store = str((filters or {}).get("instance") or (filters or {}).get("store") or "").strip()
        if target_store.lower() in {"*", "all"}:
            target_store = ""
        results: List[SearchResult] = []
        total_matches = 0
        skip_remaining = start_offset
        errors: List[str] = []
        successful_backends = 0
        for store_name, backend in self.iter_backends(target_store or None):
            remaining = max_results - len(results)
            if remaining <= 0:
                # Results are full, but keep counting other stores for the total.
                try:
                    backend.search(query, limit=1)
                except Exception as exc:
                    print(f"[hydrusnetwork] search failed for {store_name}: {exc}", file=sys.stderr)
                    errors.append(f"{store_name}: {exc}")
                    continue
                successful_backends += 1
                backend_total = getattr(backend, "_last_search_total", None)
                if isinstance(backend_total, (int, float)):
                    total_matches += int(backend_total)
                continue
            try:
                if skip_remaining > 0:
                    try:
                        rows = backend.search(query, limit=remaining, offset=skip_remaining) or []
                    except TypeError:
                        all_rows = backend.search(query, limit=remaining + skip_remaining) or []
                        rows = all_rows[skip_remaining : skip_remaining + remaining]
                else:
                    rows = backend.search(query, limit=remaining) or []
            except Exception as exc:
                print(f"[hydrusnetwork] search failed for {store_name}: {exc}", file=sys.stderr)
                errors.append(f"{store_name}: {exc}")
                continue
            successful_backends += 1
            backend_total = getattr(backend, "_last_search_total", None)
            if isinstance(backend_total, (int, float)):
                store_total = int(backend_total)
            else:
                store_total = len(rows)
            total_matches += store_total
            if skip_remaining > 0:
                skip_remaining = max(0, skip_remaining - store_total)
            for row in rows:
                if len(results) >= max_results:
                    break
                converted = self._search_result_from_backend_row(store_name, row)
                if converted is not None:
                    results.append(converted)
        self.last_search_total = max(total_matches, len(results))
        if not results and errors and successful_backends == 0:
            raise RuntimeError("Hydrus search failed: " + "; ".join(errors))
        if successful_backends == 0 and not errors:
            # No usable backend ran at all (e.g. missing API key). Say why instead
            # of silently returning an empty result list.
            unavailable = self._no_search_backend_error(target_store)
            if unavailable:
                raise RuntimeError(unavailable)
        return results

    def upload(self, file_path: str, **kwargs: Any) -> str:
        store_name = str(kwargs.get("instance") or kwargs.get("store") or "").strip()
        _, backend = self.resolve_backend(store_name or None, require_explicit=bool(store_name))
        if backend is None:
            if store_name:
                raise RuntimeError(f"Hydrus store '{store_name}' is unavailable")
            raise RuntimeError("No configured Hydrus store is available")
        file_hash = backend.add_file(Path(str(file_path or "")).expanduser(), **kwargs)
        file_url = self.build_file_url(str(file_hash or ""), store_name=backend.get_name())
        return file_url or str(file_hash or "")

    def download_url(self, url: str, output_dir: Path, **_kwargs: Any) -> Optional[Path]:
        store_name, file_hash = self.parse_hydrus_url(url)
        if not file_hash:
            return None
        return self.download_hash_to_temp(file_hash, store_name=store_name, temp_root=output_dir)

    def resolve_pipe_result_download(
        self,
        result: Any,
        pipe_obj: Any,
    ) -> Tuple[Optional[Path], Optional[str], Optional[Path]]:
        metadata = self.item_metadata(result, pipe_obj=pipe_obj)
        file_hash = _normalize_hash(metadata.get("hash") or metadata.get("hash_hex") or metadata.get("path"))
        store_name = str(metadata.get("store") or "").strip() or None
        if not file_hash:
            return None, None, None

        temp_dir = Path(tempfile.mkdtemp(prefix="hydrus-add-file-"))
        downloaded = self.download_hash_to_temp(file_hash, store_name=store_name, temp_root=temp_dir)
        if downloaded is None:
            try:
                temp_dir.rmdir()
            except Exception:
                pass
            return None, None, None
        try:
            if pipe_obj is not None:
                pipe_obj.is_temp = True
        except Exception:
            pass
        return downloaded, file_hash, temp_dir

    def resolve_url(self, url: str, **_kwargs: Any) -> str:
        store_name, file_hash = self.parse_hydrus_url(url)
        if not file_hash:
            return str(url or "")
        resolved = self.build_file_url(file_hash, store_name=store_name)
        return resolved or str(url or "")

    def resolve_playback_path(self, item: Any, **_kwargs: Any) -> Optional[str]:
        metadata = self.item_metadata(item)
        file_hash = _normalize_hash(metadata.get("hash") or metadata.get("hash_hex") or metadata.get("path"))
        store_name = str(metadata.get("store") or "").strip() or None
        if file_hash:
            return self.build_file_url(file_hash, store_name=store_name)
        path_value = metadata.get("path") or metadata.get("url")
        if isinstance(path_value, str) and path_value.strip():
            return self.resolve_url(path_value)
        return None

    def resolve_pipe_item_context(
        self,
        item: Any,
        *,
        metadata: Optional[Dict[str, Any]] = None,
        store: Optional[str] = None,
        file_hash: Optional[str] = None,
        targets: Optional[Sequence[str]] = None,
    ) -> Optional[Tuple[Optional[str], Optional[str]]]:
        _ = item, metadata
        resolved_store = str(store).strip() if store else None
        resolved_hash = _normalize_hash(file_hash)
        matched = False

        try:
            if resolved_store and self.is_store_name(resolved_store):
                matched = True
        except Exception:
            pass

        for target in targets or ():
            try:
                parsed_store, parsed_hash = self.parse_hydrus_url(str(target or ""))
            except Exception:
                parsed_store, parsed_hash = None, ""
            if parsed_hash:
                matched = True
                if not resolved_hash:
                    resolved_hash = parsed_hash
            if parsed_store:
                matched = True
                resolved_store = parsed_store

        if not matched:
            return None

        if resolved_store and resolved_store.upper() in {"PATH", "LOCAL", "UNKNOWN"}:
            resolved_store = None

        return resolved_store, resolved_hash or None

    def infer_playlist_store(
        self,
        item: Any,
        *,
        target: str,
        file_storage: Any = None,
    ) -> Optional[str]:
        _ = item, file_storage
        raw_target = str(target or "").strip()
        if not raw_target:
            return None

        normalized_hash = _normalize_hash(raw_target)
        if normalized_hash:
            matched_store = self._find_store_name_for_hash(normalized_hash)
            return matched_store or "hydrus"

        parsed_store, parsed_hash = self.parse_hydrus_url(raw_target)
        if parsed_hash:
            matched_store = self._find_store_name_for_hash(parsed_hash)
            return matched_store or parsed_store or "hydrus"

        matched_store = self.match_store_name_for_url(raw_target)
        if matched_store:
            return matched_store

        parsed = urlparse(raw_target)
        scheme = str(parsed.scheme or "").lower()
        host = str(parsed.hostname or "").strip().lower()
        path = str(parsed.path or "")
        if scheme == "hydrus":
            return parsed_store or "hydrus"
        if host in {"127.0.0.1", "localhost"} and "get_files" in path:
            return "hydrus"
        if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host) and "get_files" in path:
            return "hydrus"
        return None

    def show_selection_details(
        self,
        selected_items: List[Any],
        *,
        ctx: Any,
        stage_is_last: bool = True,
        source_command: str = "",
        table_type: str = "",
        table_metadata: Optional[Dict[str, Any]] = None,
        **_kwargs: Any,
    ) -> bool:
        item, _payload, _meta = self.resolve_selection_detail_subject(
            selected_items,
            stage_is_last=stage_is_last,
            source_command=source_command,
            require_media_kind="file",
        )
        if item is None:
            return False

        metadata = self.item_metadata(item)
        file_hash = _normalize_hash(metadata.get("hash") or metadata.get("hash_hex") or metadata.get("path"))
        store_name = str(metadata.get("store") or (table_metadata or {}).get("store") or (table_metadata or {}).get("instance") or "").strip()
        title = str(metadata.get("title") or metadata.get("name") or "").strip()
        if file_hash and not title:
            title = self.get_title(file_hash, store_name=store_name or None)
        if not title:
            title = "Hydrus Item"

        try:
            from SYS.detail_view_helpers import prepare_detail_metadata, render_selection_detail_view
        except Exception:
            return super().show_selection_details(
                selected_items,
                ctx=ctx,
                stage_is_last=stage_is_last,
                source_command=source_command,
                table_type=table_type,
                table_metadata=table_metadata,
            )

        direct_url = str(metadata.get("hydrus_url") or metadata.get("url") or "").strip()
        if not direct_url and file_hash:
            direct_url = str(self.build_file_url(file_hash, store_name=store_name or None) or "").strip()
        selection_url = str(metadata.get("selection_url") or metadata.get("path") or "").strip()
        tag_value = metadata.get("tag") or metadata.get("tags") or metadata.get("tags_flat")

        detail_metadata = prepare_detail_metadata(
            item,
            title=title,
            hash_value=file_hash or None,
            store=store_name or None,
            path=direct_url or selection_url or None,
            tags=tag_value,
            extra_fields={
                "Plugin": self.name,
                "Selection Url": selection_url or None,
                "Hydrus Url": direct_url or None,
                "Ext": str(metadata.get("ext") or "").strip() or None,
            },
        )

        return render_selection_detail_view(
            ctx=ctx,
            item=item,
            title=f"Hydrus Item: {title}",
            metadata=detail_metadata,
            table_name=self.name,
            detail_order=["Title", "Instance", "Hash", "Path", "Ext", "Plugin", "Selection URL", "Hydrus URL"],
            value_case="preserve",
        )

    def status_summary(self) -> Dict[str, Any]:
        configured = self._configured_store_names()
        if not configured:
            return {
                "status": "DISABLED",
                "name": self.label,
                "plugin": self.name,
                "detail": "No Hydrus stores configured",
            }

        available: List[str] = []
        unavailable: List[str] = []
        for store_name in configured:
            try:
                resolved_name, backend = self.resolve_backend(store_name, require_explicit=True)
                if backend is not None and resolved_name is not None:
                    available.append(resolved_name)
                else:
                    unavailable.append(store_name)
            except Exception:
                unavailable.append(store_name)

        if available:
            detail = ", ".join(available)
            if unavailable:
                detail = f"available: {detail}; unavailable: {', '.join(unavailable)}"
            return {
                "status": "ENABLED",
                "name": self.label,
                "plugin": self.name,
                "detail": detail,
                "files": None,
            }

        return {
            "status": "DISABLED",
            "name": self.label,
            "plugin": self.name,
            "detail": ", ".join(unavailable) or "Unavailable",
        }

    def is_backend(self, backend: Any, store_name: Optional[str] = None) -> bool:
        if backend is None:
            return False
        backend_type = str(getattr(backend, "STORE_TYPE", "") or "").strip().lower()
        if backend_type == self.name:
            return True
        class_name = type(backend).__name__.strip().lower()
        if class_name == self.name:
            return True
        candidate_name = str(store_name or getattr(backend, "NAME", "") or getattr(backend, "name", "") or "").strip()
        return bool(candidate_name and candidate_name.lower() in {name.lower() for name in self._configured_store_names()})

    def is_store_name(self, store_name: str) -> bool:
        text = str(store_name or "").strip().lower()
        if not text:
            return False
        configured = {name.lower() for name in self._configured_store_names()}
        return text in configured or text in {self.name, "hydrus"}

    def get_client(self, store_name: Optional[str] = None, *, allow_default: bool = True) -> Any:
        _, backend = self.resolve_backend(store_name, require_explicit=not allow_default and bool(store_name))
        if backend is None and store_name and not allow_default:
            return None
        if backend is None:
            return None
        return getattr(backend, "_client", None)

    def hash_exists(self, file_hash: str, *, store_name: Optional[str] = None) -> bool:
        return self.fetch_metadata(file_hash, store_name=store_name) is not None

    def fetch_metadata(self, file_hash: str, *, store_name: Optional[str] = None, **kwargs: Any) -> Optional[Dict[str, Any]]:
        normalized = _normalize_hash(file_hash)
        if not normalized:
            return None
        _, backend = self.resolve_backend(store_name)
        if backend is None:
            return None
        fetcher = getattr(backend, "fetch_file_metadata", None)
        if callable(fetcher):
            try:
                payload = fetcher(normalized, **kwargs)
            except Exception:
                payload = None
            if isinstance(payload, dict):
                items = payload.get("metadata")
                if isinstance(items, list) and items and isinstance(items[0], dict):
                    return items[0]
            if isinstance(payload, dict):
                return payload
        getter = getattr(backend, "get_metadata", None)
        if callable(getter):
            try:
                metadata = getter(normalized)
            except Exception:
                metadata = None
            if isinstance(metadata, dict):
                return metadata
        return None

    def find_hashes_by_url(self, url_value: str, *, store_name: Optional[str] = None) -> List[str]:
        normalized_url = str(url_value or "").strip()
        if not normalized_url:
            return []
        seen: set[str] = set()
        out: List[str] = []
        for _store_name, backend in self.iter_backends(store_name):
            try:
                finder = getattr(backend, "find_hashes_by_url", None)
            except Exception:
                finder = None
            if not callable(finder):
                continue
            try:
                hashes = finder(normalized_url) or []
            except Exception:
                continue
            for item in hashes:
                normalized = _normalize_hash(item)
                if normalized and normalized not in seen:
                    seen.add(normalized)
                    out.append(normalized)
        return out

    def delete_hash(self, file_hash: str, *, store_name: Optional[str] = None, reason: Optional[str] = None, delete_clips: bool = False) -> bool:
        return self.delete_hashes([file_hash], store_name=store_name, reason=reason, delete_clips=delete_clips)

    def delete_hashes(
        self,
        file_hashes: Sequence[str],
        *,
        store_name: Optional[str] = None,
        reason: Optional[str] = None,
        delete_clips: bool = False,
    ) -> bool:
        normalized: List[str] = []
        seen: set[str] = set()
        for raw in file_hashes or []:
            item = _normalize_hash(raw)
            if item and item not in seen:
                seen.add(item)
                normalized.append(item)
        if not normalized:
            return False
        _, backend = self.resolve_backend(store_name)
        if backend is None:
            return False
        # Remove note links (clip entries in a book's bookmarks note, and so on)
        # before the files go away. A cleanup failure never blocks the delete.
        try:
            from foliate.delete_cleanup import cleanup_before_delete
            cleanup_before_delete(normalized, store_name or "", delete_clips=bool(delete_clips), backend=backend)
        except Exception:
            pass
        bulk = getattr(backend, "delete_files_bulk", None)
        if callable(bulk):
            try:
                if bool(bulk(normalized, reason=reason)):
                    return True
            except Exception:
                pass
        deleter = getattr(backend, "delete_file", None)
        if not callable(deleter):
            return False
        any_ok = False
        for item in normalized:
            try:
                if bool(deleter(item, reason=reason)):
                    any_ok = True
            except Exception:
                continue
        return any_ok

    def set_relationship(
        self,
        alt_hash: str,
        king_hash: str,
        kind: str = "alt",
        *,
        store_name: Optional[str] = None,
    ) -> bool:
        alt_norm = _normalize_hash(alt_hash)
        king_norm = _normalize_hash(king_hash)
        if not alt_norm or not king_norm:
            return False
        _, backend = self.resolve_backend(store_name)
        if backend is None:
            return False
        setter = getattr(backend, "set_relationship", None)
        if callable(setter):
            try:
                return bool(setter(alt_norm, king_norm, str(kind or "alt")))
            except Exception:
                return False
        client = getattr(backend, "_client", None)
        if client is None or not hasattr(client, "set_relationship"):
            return False
        try:
            client.set_relationship(alt_norm, king_norm, str(kind or "alt"))
            return True
        except Exception:
            return False

    def get_relationships(self, file_hash: str, *, store_name: Optional[str] = None) -> Optional[Dict[str, Any]]:
        normalized = _normalize_hash(file_hash)
        if not normalized:
            return None
        _, backend = self.resolve_backend(store_name)
        if backend is None:
            return None
        getter = getattr(backend, "get_relationships", None)
        if callable(getter):
            try:
                payload = getter(normalized)
            except Exception:
                payload = None
            if isinstance(payload, dict):
                return payload
        client = getattr(backend, "_client", None)
        if client is None or not hasattr(client, "get_file_relationships"):
            return None
        try:
            payload = client.get_file_relationships(normalized)
        except Exception:
            payload = None
        return payload if isinstance(payload, dict) else None

    def get_title(self, file_hash: str, *, store_name: Optional[str] = None) -> str:
        metadata = self.fetch_metadata(file_hash, store_name=store_name)
        if not isinstance(metadata, dict):
            normalized = _normalize_hash(file_hash)
            return normalized[:16] + "..." if normalized else str(file_hash or "")

        for key in ("title", "name"):
            value = metadata.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()

        tags = metadata.get("tags_flat")
        if isinstance(tags, list):
            for item in tags:
                tag_text = str(item or "").strip()
                if tag_text.lower().startswith("title:"):
                    value = tag_text.split(":", 1)[1].strip()
                    if value:
                        return value

        normalized = _normalize_hash(file_hash)
        return normalized[:16] + "..." if normalized else str(file_hash or "")

    def build_file_url(self, file_hash: str, *, store_name: Optional[str] = None) -> Optional[str]:
        normalized = _normalize_hash(file_hash)
        if not normalized:
            return None
        resolved_store, backend = self.resolve_backend(store_name)
        if backend is None:
            return None
        builder = getattr(backend, "build_file_url", None)
        if callable(builder):
            try:
                url = builder(normalized)
            except Exception:
                url = None
            if isinstance(url, str) and url.strip():
                return url.strip()
        base_url = str(getattr(backend, "URL", "") or "").rstrip("/")
        api_key = str(getattr(backend, "API", "") or "").strip()
        if not base_url:
            return None
        url = f"{base_url}/get_files/file?hash={quote(normalized)}"
        if api_key:
            url = f"{url}&Hydrus-Client-API-Access-Key={quote(api_key)}"
        return url

    def download_hash_to_temp(
        self,
        file_hash: str,
        *,
        store_name: Optional[str] = None,
        temp_root: Optional[Path] = None,
    ) -> Optional[Path]:
        normalized = _normalize_hash(file_hash)
        if not normalized:
            return None
        _, backend = self.resolve_backend(store_name)
        if backend is None:
            return None
        downloader = getattr(backend, "download_to_temp", None)
        if not callable(downloader):
            return None
        try:
            return downloader(normalized, temp_root=temp_root)
        except Exception:
            return None

    def parse_hydrus_url(self, url: str) -> Tuple[Optional[str], str]:
        text = str(url or "").strip()
        if not text:
            return None, ""
        parsed = urlparse(text)
        scheme = str(parsed.scheme or "").lower()
        if scheme == "hydrus":
            store_name = str(parsed.netloc or "").strip() or None
            path_hash = _normalize_hash(unquote(parsed.path or "").strip("/"))
            if path_hash:
                return store_name, path_hash
            query_hash = _normalize_hash(parse_qs(parsed.query).get("hash", [""])[0])
            return store_name, query_hash

        query_hash = _normalize_hash(parse_qs(parsed.query).get("hash", [""])[0])
        if query_hash:
            matched_store = self.match_store_name_for_url(text)
            return matched_store, query_hash

        direct_hash = _normalize_hash(text)
        if direct_hash:
            return None, direct_hash
        return None, ""

    def match_store_name_for_url(self, url: str) -> Optional[str]:
        target = str(url or "").strip().lower()
        if not target:
            return None
        for store_name, backend in self.iter_backends():
            base_url = str(getattr(backend, "URL", "") or "").strip().rstrip("/").lower()
            if base_url and target.startswith(base_url):
                return store_name
        return None

    def item_metadata(self, item: Any, *, pipe_obj: Any = None) -> Dict[str, Any]:
        metadata: Dict[str, Any] = {}
        for source in (item, pipe_obj):
            if isinstance(source, dict):
                metadata.update({k: v for k, v in source.items() if v is not None})
                nested = source.get("full_metadata") or source.get("metadata")
                if isinstance(nested, dict):
                    metadata.update(nested)
            elif source is not None:
                for attr in ("title", "path", "url", "store", "hash", "hash_hex"):
                    try:
                        value = getattr(source, attr, None)
                    except Exception:
                        value = None
                    if value is not None:
                        metadata.setdefault(attr, value)
                try:
                    nested = getattr(source, "full_metadata", None) or getattr(source, "metadata", None)
                except Exception:
                    nested = None
                if isinstance(nested, dict):
                    metadata.update(nested)
        return metadata

    def _find_store_name_for_hash(self, file_hash: str) -> Optional[str]:
        normalized = _normalize_hash(file_hash)
        if not normalized:
            return None
        try:
            for store_name, _backend in self.iter_backends():
                try:
                    if self.hash_exists(normalized, store_name=str(store_name)):
                        return str(store_name)
                except Exception:
                    continue
        except Exception:
            return None
        return None

    def _no_search_backend_error(self, target_store: str) -> Optional[str]:
        """Explain why a search found no usable Hydrus backend, or None if unknown."""
        from SYS.utils import split_instance_names

        entries = dict(self._configured_store_entries())
        lookup = self._configured_store_lookup()
        target = str(target_store or "").strip()
        requested = split_instance_names(target) if target else []
        plugin_aliases = {str(self.name or "").strip().lower(), "hydrus", "hydrusnetwork"}
        if requested and all(name.lower() in plugin_aliases for name in requested):
            requested = []

        def _missing_key(entry: Dict[str, Any]) -> bool:
            return bool(str(entry.get("URL") or "").strip()) and not str(entry.get("API") or "").strip()

        def _usable(entry: Dict[str, Any]) -> bool:
            return bool(str(entry.get("URL") or "").strip()) and bool(str(entry.get("API") or "").strip())

        def _key_message(names: List[str]) -> str:
            if len(names) == 1:
                return f"Hydrus instance '{names[0]}' is missing an API key. Add it in Plugin Settings."
            return (
                f"Hydrus instances ({', '.join(names)}) are missing API keys. "
                "Add them in Plugin Settings."
            )

        if requested:
            unknown: List[str] = []
            known: List[Tuple[str, Dict[str, Any]]] = []
            for name in requested:
                hit = lookup.get(name.lower())
                if hit is None:
                    unknown.append(name)
                else:
                    known.append(hit)
            if unknown:
                if len(unknown) == 1:
                    return (
                        f"Unknown Hydrus instance '{unknown[0]}'. "
                        "Check your configured instances in Plugin Settings."
                    )
                return (
                    f"Unknown Hydrus instances ({', '.join(unknown)}). "
                    "Check your configured instances in Plugin Settings."
                )
            if any(_usable(entry) for _name, entry in known):
                return None
            keyless = [name for name, entry in known if _missing_key(entry)]
            if keyless:
                return _key_message(keyless)
            names = [name for name, _entry in known]
            if len(names) == 1:
                return f"Hydrus instance '{names[0]}' is missing a URL. Add it in Plugin Settings."
            return f"Hydrus instances ({', '.join(names)}) are missing a URL. Add them in Plugin Settings."

        if not entries:
            return "No Hydrus Network instances are configured. Add one in Plugin Settings."
        if any(_usable(entry) for entry in entries.values()):
            return None
        keyless = [name for name, entry in entries.items() if _missing_key(entry)]
        if keyless:
            return _key_message(keyless)
        names = list(entries)
        if len(names) == 1:
            return f"Hydrus instance '{names[0]}' is missing a URL. Add it in Plugin Settings."
        return f"Hydrus instances ({', '.join(names)}) are missing a URL. Add them in Plugin Settings."

    def iter_backends(self, store_name: Optional[str] = None) -> Iterable[Tuple[str, Any]]:
        from SYS.utils import split_instance_names

        target = str(store_name or "").strip()
        if target.lower() in {"*", "all"}:
            target = ""
        names = split_instance_names(target) if target else []
        if names:
            seen: set[str] = set()
            for name in names:
                resolved_name, backend = self.resolve_backend(name, require_explicit=True)
                if backend is None or resolved_name is None:
                    continue
                key = str(resolved_name).strip().lower()
                if key in seen:
                    continue
                seen.add(key)
                yield resolved_name, backend
            return

        for configured_name in self._configured_store_names():
            resolved_name, backend = self.resolve_backend(configured_name, require_explicit=True)
            if backend is not None and resolved_name is not None:
                yield resolved_name, backend

    def resolve_backend(
        self,
        store_name: Optional[str] = None,
        *,
        storage: Optional[Any] = None,
        require_explicit: bool = False,
    ) -> Tuple[Optional[str], Any]:
        _ = storage
        configured = self._configured_store_names()
        target = str(store_name or "").strip()
        candidates: List[str]
        if target:
            if self.is_store_name(target) and target.lower() in {self.name, "hydrus"}:
                candidates = configured
            else:
                candidates = [target]
        else:
            candidates = configured[:1]

        for candidate in candidates:
            try:
                resolved_name, backend = self._get_backend_instance(candidate)
                if backend is not None and self.is_backend(backend, resolved_name):
                    return resolved_name, backend
            except Exception:
                continue

        if require_explicit:
            return None, None
        return None, None

    def availability_error(self, store_name: Optional[str] = None) -> Optional[str]:
        target = str(store_name or "").strip()
        if not target:
            return "Hydrus instance is missing"
        try:
            _name, backend = self._get_backend_instance(target)
        except Exception as exc:
            return str(exc)
        if backend is None:
            return f"Hydrus store '{target}' is unavailable"
        return None

    def _configured_store_entries(self) -> List[Tuple[str, Dict[str, Any]]]:
        """Return (display_name, entry_dict) pairs for all configured Hydrus instances.

        Uses plugin/provider config only.
        """
        entries: List[Tuple[str, Dict[str, Any]]] = []
        seen_keys: set[str] = set()

        def _add_from_dict(source: Dict[str, Any]) -> None:
            for instance_name, entry in source.items():
                if not isinstance(entry, dict):
                    continue
                display_name = str(entry.get("NAME") or instance_name or "").strip()
                if not display_name:
                    continue
                key = display_name.lower()
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                seen_keys.add(str(instance_name or "").strip().lower())
                normalized_entry = dict(entry)
                normalized_entry["NAME"] = display_name
                entries.append((display_name, normalized_entry))

        # New format: plugin/provider section (config["plugin"]["hydrusnetwork"])
        plugin_instances = self.plugin_instance_configs()
        # plugin_instance_configs returns {"default": {...}} for single-instance config.
        # For hydrusnetwork we only want true named instances.
        if plugin_instances and set(plugin_instances.keys()) != {"default"}:
            _add_from_dict(plugin_instances)

        return entries

    def _configured_store_lookup(self) -> Dict[str, Tuple[str, Dict[str, Any]]]:
        """Build a case-insensitive lookup dict from all configured Hydrus instances."""
        lookup: Dict[str, Tuple[str, Dict[str, Any]]] = {}
        for display_name, entry in self._configured_store_entries():
            # Index by display name and by the raw instance key (may differ if NAME overrides)
            for key in (display_name.lower(), str(entry.get("_instance_key") or "").strip().lower()):
                if key:
                    lookup.setdefault(key, (display_name, entry))
        return lookup

    def _instance_cache(self) -> Dict[str, Any]:
        cache = getattr(self, "_hydrus_instance_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            setattr(self, "_hydrus_instance_cache", cache)
        return cache

    def _instance_error_cache(self) -> Dict[str, str]:
        cache = getattr(self, "_hydrus_instance_error_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            setattr(self, "_hydrus_instance_error_cache", cache)
        return cache

    def _get_backend_instance(self, store_name: str) -> Tuple[str, Any]:
        lookup = self._configured_store_lookup()
        display_name, entry = lookup.get(str(store_name or "").strip().lower(), ("", {}))
        if not display_name or not isinstance(entry, dict):
            raise KeyError(store_name)

        cache = self._instance_cache()
        if display_name in cache:
            return display_name, cache[display_name]

        error_cache = self._instance_error_cache()
        cached_error = error_cache.get(display_name)
        if cached_error and "missing URL or API" in cached_error:
            raise RuntimeError(cached_error)
        error_cache.pop(display_name, None)

        url = str(entry.get("URL") or "").strip()
        api_key = str(entry.get("API") or "").strip()
        if not url or not api_key:
            message = f"Hydrus instance '{display_name}' is missing URL or API"
            error_cache[display_name] = message
            raise RuntimeError(message)

        try:
            backend = HydrusStoreOperations(NAME=display_name, API=api_key, URL=url)
        except Exception:
            raise

        cache[display_name] = backend
        return display_name, backend

    def _configured_store_names(self) -> List[str]:
        return [display_name for display_name, _entry in self._configured_store_entries()]

    def _resolve_backend_for_kwargs(self, kwargs: Dict[str, Any]) -> Tuple[str, Any]:
        """Resolve a backend instance from kwargs containing 'instance' or 'store' keys."""
        instance_name = (
            str(kwargs.pop("instance", "") or "").strip()
            or str(kwargs.pop("store", "") or "").strip()
            or None
        )
        _, backend = self.resolve_backend(instance_name)
        if backend is None:
            configured = self._configured_store_names()
            desc = f"'{instance_name}'" if instance_name else "any"
            raise RuntimeError(
                f"No Hydrus instance found for {desc}. "
                f"Configured instances: {configured or 'none'}"
            )
        return instance_name or "", backend

    @property
    def is_remote(self) -> bool:
        return True

    @property
    def prefer_defer_tags(self) -> bool:
        return True

    @property
    def supports_url_association(self) -> bool:
        return True

    @property
    def supports_note_association(self) -> bool:
        return True

    @property
    def supports_relationship_association(self) -> bool:
        return True

    def __getattr__(self, name: str) -> Any:
        if name in {
            "add_file",
            "delete_file",
            "get_file",
            "get_metadata",
            "get_tag",
            "add_tag",
            "delete_tag",
            "get_url",
            "add_url",
            "delete_url",
            "get_note",
            "set_note",
            "delete_note",
        }:
            def _forward(*args: Any, **kwargs: Any) -> Any:
                _n, backend = self._resolve_backend_for_kwargs(kwargs)
                return getattr(backend, name)(*args, **kwargs)

            return _forward
        raise AttributeError(name)

    @staticmethod
    def _is_metatag_namespace(ns_norm: str) -> bool:
        namespace = str(ns_norm or "").strip().lower()
        if not namespace:
            return True
        exact = {
            "title",
            "url",
            "source",
            "source url",
            "hash",
            "md5",
            "sha1",
            "sha256",
            "filename",
            "file name",
            "filetype",
            "file type",
            "mime",
            "filesize",
            "file size",
            "dimensions",
            "duration",
            "width",
            "height",
            "date",
            "system",
            "meta",
            "file id",
            "ext",
            "extension",
        }
        if namespace in exact:
            return True
        prefixes = (
            "isbn",
            "musicbrainz",
            "openlibrary",
            "oclc",
            "lccn",
            "asin",
            "goodreads",
            "douban",
            "googlebooks",
            "archive.",
        )
        return any(namespace.startswith(prefix) for prefix in prefixes)

    @staticmethod
    def _build_tag_column_text(tags: Sequence[Any]) -> str:
        namespace_tags: List[str] = []
        loose_tags: List[str] = []
        seen: set[str] = set()
        for raw in tags or []:
            text = str(raw or "").strip()
            if not text:
                continue
            if ":" in text:
                ns, value = text.split(":", 1)
                ns_norm = ns.strip().lower()
                value_norm = value.strip()
                if not value_norm or HydrusNetwork._is_metatag_namespace(ns_norm):
                    continue
                normalized = f"{ns_norm}:{value_norm}"
                key = normalized.lower()
                if key in seen:
                    continue
                seen.add(key)
                namespace_tags.append(normalized)
            else:
                normalized = text
                key = normalized.lower()
                if key in seen:
                    continue
                seen.add(key)
                loose_tags.append(normalized)
        total = len(namespace_tags) + len(loose_tags)
        if total == 0:
            return ""
        target = min(total, random.randint(3, 5))
        chosen: List[str] = []
        if namespace_tags:
            max_namespace = target
            if loose_tags:
                max_namespace = max(1, target - 1)
            namespace_pool = list(namespace_tags)
            random.shuffle(namespace_pool)
            chosen.extend(namespace_pool[:max_namespace])
        remaining = target - len(chosen)
        if remaining > 0 and loose_tags:
            loose_pool = list(loose_tags)
            random.shuffle(loose_pool)
            chosen.extend(loose_pool[:remaining])
        if len(chosen) < target:
            extra_pool = [tag for tag in namespace_tags if tag not in chosen] + [
                tag for tag in loose_tags if tag not in chosen
            ]
            random.shuffle(extra_pool)
            chosen.extend(extra_pool[: target - len(chosen)])
        return ", ".join(chosen)

    @staticmethod
    def _format_size_column(size_value: Optional[int]) -> str:
        return format_bytes(size_value)

    def _search_result_from_backend_row(self, store_name: str, row: Any) -> Optional[SearchResult]:
        if not isinstance(row, dict):
            return None
        file_hash = _normalize_hash(row.get("hash") or row.get("hash_hex"))
        if not file_hash:
            return None
        title = str(row.get("title") or row.get("name") or f"Hydrus_{file_hash[:12]}").strip()
        size_value = row.get("size_bytes")
        if size_value is None:
            size_value = row.get("size")
        try:
            size_int = int(size_value) if size_value is not None else None
        except Exception:
            size_int = None
        tags = row.get("tag") or row.get("tags") or []
        tag_list = [str(item) for item in tags if isinstance(item, str)] if isinstance(tags, list) else []
        tag_text = self._build_tag_column_text(tag_list)
        raw_known_urls = row.get("known_urls")
        if raw_known_urls is None:
            raw_url = row.get("url")
            if isinstance(raw_url, list):
                source_urls = [str(item).strip() for item in raw_url if str(item or "").strip()]
            elif (
                isinstance(raw_url, str)
                and raw_url.strip()
                and "/view_file" not in raw_url
                and "/get_files/" not in raw_url
            ):
                source_urls = [raw_url.strip()]
            else:
                source_urls = []
        elif isinstance(raw_known_urls, list):
            source_urls = [str(item).strip() for item in raw_known_urls if str(item or "").strip()]
        else:
            source_urls = [str(raw_known_urls).strip()] if str(raw_known_urls or "").strip() else []
        playable_url = self.build_file_url(file_hash, store_name=store_name) or ""
        selection_url = f"hydrus://{store_name}/{file_hash}"
        result_path = playable_url or selection_url
        selection_args, selection_action = build_hash_store_selection(file_hash, store_name)
        metadata = {
            "provider": self.name,
            "store": store_name,
            "hash": file_hash,
            "hash_hex": file_hash,
            "path": result_path,
            "hydrus_url": playable_url,
            "selection_url": selection_url,
            "title": title,
            "tag": list(tag_list),
            "ext": str(row.get("ext") or "").strip(),
            "url": source_urls,
            "name": str(row.get("name") or title),
            "mime": row.get("mime"),
            "file_id": row.get("file_id"),
            "size": size_int,
            "size_bytes": size_int,
        }
        result = SearchResult(
            table=self.name,
            title=title,
            path=result_path,
            detail=store_name,
            annotations=[store_name],
            media_kind="file",
            size_bytes=size_int,
            tag={"hydrusnetwork", store_name, *tag_list},
            columns=[
                ("Title", title),
                ("Tag", tag_text),
                ("Instance", store_name),
                ("Plugin", self.name),
                ("Size", self._format_size_column(size_int)),
                ("Ext", str(row.get("ext") or "")),
            ],
            selection_action=selection_action,
            selection_args=selection_args,
            full_metadata=metadata,
        )
        result.url = source_urls or None
        result.hash = file_hash
        result.hash_hex = file_hash
        result.store = store_name
        result.name = str(row.get("name") or title)
        result.mime = row.get("mime")
        result.file_id = row.get("file_id")
        result.ext = str(row.get("ext") or "").strip()
        result.size = size_int
        return result