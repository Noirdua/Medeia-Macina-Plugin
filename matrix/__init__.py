from __future__ import annotations

import json
import mimetypes
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

from API.HTTP import PageResponse, PageSession, get_page_session, upload_with_content_length
from SYS.utils import ffprobe as probe_media_metadata

from PluginCore.base import Plugin, SearchResult
from SYS.plugin_helpers import TablePluginMixin
from SYS.logger import log

_MATRIX_INIT_CHECK_CACHE: Dict[str,
                               Tuple[bool,
                                     Optional[str]]] = {}


def _sniff_mime_from_header(path: Path) -> Optional[str]:
    """Best-effort MIME sniffing from file headers.

    Used when the file has no/unknown extension (common for exported/temp files).
    Keeps dependencies to stdlib only.
    """
    try:
        if not path.exists() or not path.is_file():
            return None
        with open(path, "rb") as handle:
            header = handle.read(512)
        if not header:
            return None

        # Images
        if header.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        if header.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png"
        if header.startswith(b"GIF87a") or header.startswith(b"GIF89a"):
            return "image/gif"
        if header.startswith(b"BM"):
            return "image/bmp"
        if header.startswith(b"RIFF") and len(header) >= 12 and header[8:12] == b"WEBP":
            return "image/webp"

        # Audio
        if header.startswith(b"fLaC"):
            return "audio/flac"
        if header.startswith(b"OggS"):
            # Could be audio or video; treat as audio unless extension suggests video.
            return "audio/ogg"
        if header.startswith(b"ID3"):
            return "audio/mpeg"
        if len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0:
            return "audio/mpeg"
        if header.startswith(b"RIFF") and len(header) >= 12 and header[8:12] == b"WAVE":
            return "audio/wav"

        # Video
        if header.startswith(b"RIFF") and len(header) >= 12 and header[8:12] == b"AVI ":
            return "video/x-msvideo"
        if header.startswith(b"\x1a\x45\xdf\xa3"):
            # EBML container: Matroska/WebM.
            return "video/x-matroska"
        if len(header) >= 12 and header[4:8] == b"ftyp":
            # ISO BMFF: mp4/mov/m4a. Default to mp4; extension can refine.
            return "video/mp4"
        # MPEG-TS / M2TS (sync byte every 188 bytes)
        try:
            if path.stat().st_size >= 188 * 2 and header[0] == 0x47:
                with open(path, "rb") as handle:
                    handle.seek(188)
                    b = handle.read(1)
                    if b == b"\x47":
                        return "video/mp2t"
        except Exception:
            pass

        return None
    except Exception:
        return None


def _classify_matrix_upload(path: Path,
                            *,
                            explicit_mime_type: Optional[str] = None) -> Tuple[str,
                                                                               str]:
    """Return (mime_type, msgtype) for Matrix uploads."""
    mime_type = str(explicit_mime_type or "").strip() or None

    if not mime_type:
        # `mimetypes.guess_type` expects a string/URL; Path can return None on some platforms.
        mime_type, _ = mimetypes.guess_type(str(path))

    if not mime_type:
        mime_type = _sniff_mime_from_header(path)

    # Refinements based on extension for ambiguous containers.
    ext = path.suffix.lower()
    if ext in {".m4a",
               ".aac"}:
        mime_type = mime_type or "audio/mp4"
    if ext in {".mkv",
               ".webm"}:
        mime_type = mime_type or "video/x-matroska"
    if ext in {".ogv"}:
        mime_type = mime_type or "video/ogg"

    msgtype = "m.file"
    if mime_type:
        mt = mime_type.casefold()
        if mt.startswith("image/"):
            msgtype = "m.image"
        elif mt.startswith("audio/"):
            msgtype = "m.audio"
        elif mt.startswith("video/"):
            msgtype = "m.video"

    # Final fallback for unknown MIME types.
    if msgtype == "m.file":
        audio_exts = {
            ".mp3",
            ".flac",
            ".wav",
            ".m4a",
            ".aac",
            ".ogg",
            ".opus",
            ".wma",
            ".mka",
            ".alac",
        }
        video_exts = {
            ".mp4",
            ".mkv",
            ".webm",
            ".mov",
            ".avi",
            ".flv",
            ".mpg",
            ".mpeg",
            ".ts",
            ".m4v",
            ".wmv",
            ".m2ts",
            ".mts",
            ".3gp",
            ".ogv",
        }
        image_exts = {".jpg",
                      ".jpeg",
                      ".png",
                      ".gif",
                      ".webp",
                      ".bmp",
                      ".tiff"}
        if ext in audio_exts:
            msgtype = "m.audio"
        elif ext in video_exts:
            msgtype = "m.video"
        elif ext in image_exts:
            msgtype = "m.image"

    return (mime_type or "application/octet-stream"), msgtype


def _build_matrix_media_info(path: Path, *, mime_type: str, msgtype: str) -> Dict[str, Any]:
    """Build Matrix `info` payload with dimensions/duration when available.

    Matrix clients use `info.w`/`info.h` to size image/video placeholders. Supplying
    these fields keeps the preview aspect ratio aligned with the actual media.
    """
    info: Dict[str, Any] = {
        "mimetype": str(mime_type or "application/octet-stream"),
        "size": int(path.stat().st_size),
    }

    metadata: Dict[str, Any] = {}
    try:
        metadata = probe_media_metadata(str(path)) or {}
    except Exception:
        metadata = {}

    width: Optional[int] = None
    height: Optional[int] = None

    try:
        raw_w = metadata.get("width") if isinstance(metadata, dict) else None
        if isinstance(raw_w, (int, float)) and raw_w > 0:
            width = int(raw_w)
    except Exception:
        width = None

    try:
        raw_h = metadata.get("height") if isinstance(metadata, dict) else None
        if isinstance(raw_h, (int, float)) and raw_h > 0:
            height = int(raw_h)
    except Exception:
        height = None

    # Fallback for images when ffprobe metadata is unavailable.
    if msgtype == "m.image" and (width is None or height is None):
        try:
            from PIL import Image  # type: ignore

            with Image.open(path) as img:
                iw, ih = img.size
            if isinstance(iw, int) and iw > 0:
                width = iw
            if isinstance(ih, int) and ih > 0:
                height = ih
        except Exception:
            pass

    if msgtype in {"m.image", "m.video"}:
        if width is not None:
            info["w"] = width
        if height is not None:
            info["h"] = height

    if msgtype in {"m.video", "m.audio"}:
        try:
            raw_duration = metadata.get("duration") if isinstance(metadata, dict) else None
            if isinstance(raw_duration, (int, float)) and raw_duration > 0:
                info["duration"] = int(round(float(raw_duration) * 1000.0))
        except Exception:
            pass

    return info


def _normalize_homeserver(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if not text.startswith("http"):
        text = f"https://{text}"
    return text.rstrip("/")


def _matrix_health_check(*,
                         homeserver: str,
                         access_token: Optional[str]) -> Tuple[bool,
                                                               Optional[str]]:
    """Lightweight Matrix reachability/auth validation.

    - Always checks `/versions` (no auth).
    - If `access_token` is present, also checks `/whoami`.
    """
    try:
        base = _normalize_homeserver(homeserver)
        if not base:
            return False, "Matrix homeserver missing"

        resp = get_page_session().get(f"{base}/_matrix/client/versions", timeout=5)
        if resp.status_code != 200:
            return False, f"Homeserver returned {resp.status_code}"

        if access_token:
            headers = {
                "Authorization": f"Bearer {access_token}"
            }
            resp = get_page_session().get(
                f"{base}/_matrix/client/v3/account/whoami",
                headers=headers,
                timeout=5
            )
            if resp.status_code != 200:
                return False, f"Authentication failed: {resp.status_code}"

        return True, None
    except Exception as exc:
        return False, str(exc)


class Matrix(TablePluginMixin, Plugin):
    """Matrix (Element) room provider with file uploads and selection.
    
    This provider uses the new table system (strict ResultTable adapter pattern) for
    consistent room listing and selection. It exposes Matrix joined rooms as selectable
    rows with metadata enrichment for:
    - room_id: Unique Matrix room identifier
    - room_name: Human-readable room display name
    - _selection_args: For @N expansion control and upload routing
    
    KEY FEATURES:
    - Table system: Using ResultTable adapter for strict column/metadata handling
    - Room discovery: search() or list_rooms() to enumerate joined rooms
    - Selection integration: @N selection triggers upload_to_room() via selector()
    - Deferred uploads: Files can be queued for upload to multiple rooms
    - MIME detection: Automatic content type classification for Matrix msgtype
    
    SELECTION FLOW:
    1. User runs: search-file -plugin matrix "room" (or .matrix -list-rooms)
    2. Results show available joined rooms
    3. User selects rooms: @1 @2 (or @1,2)
    4. Selection triggers upload of pending files to selected rooms
    """

    EXPOSE_AS_FILE_PROVIDER = False
    MULTI_INSTANCE = True
    PLUGIN_NAME = "matrix"
    PLUGIN_DEPENDS = ("hydrusnetwork",)
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Matrix homeserver file search and upload."

    UPLOAD_TARGET_FIELDS = (
        {
            "key": "room",
            "label": "Room",
            "type": "text",
            "required": True,
            "placeholder": "!roomid:server or cached room name",
            "help": "Matrix room to upload into. Pick a cached room name or paste a room ID (!…:server). Run .matrix -refresh to cache room names.",
        },
    )

    def upload_target_options(self, instance_name: Optional[str] = None) -> Dict[str, List[str]]:
        try:
            return {"room": self.room_choice_names(instance_name)}
        except Exception:
            return {"room": []}
    SUPPORTED_CMDLETS = frozenset({"add-file", "search-file"})
    QUERY_ARG_CHOICES = {
        "instance": [],
        "room": [],
        "kind": ["dm", "group"],
        "visibility": ["private", "public"],
    }
    INLINE_QUERY_FIELD_CHOICES = QUERY_ARG_CHOICES

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": "homeserver",
                "label": "Homeserver URL",
                "default": "https://matrix.org",
                "required": True
            },
            {
                "key": "access_token",
                "label": "Access Token",
                "default": "",
                "secret": True
            },
        ]

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        super().__init__(config)
        self._init_ok: Optional[bool] = None
        self._init_reason: Optional[str] = None

    def _active_instance_config(self, instance_name: Optional[str] = None) -> Dict[str, Any]:
        _resolved, cfg = self.resolve_plugin_instance(instance_name)
        return cfg if isinstance(cfg, dict) else {}

    def extract_query_arguments(self, query: str) -> Tuple[str, Dict[str, Any]]:
        from PluginCore.base import parse_inline_query_arguments

        leftover, fields = parse_inline_query_arguments(query)
        return leftover, fields

    def query_field_choices(self) -> Dict[str, List[Any]]:
        return {
            "instance": list(self.configured_instances() or []),
            "room": self.room_choice_names(),
            "kind": ["dm", "group"],
            "visibility": ["private", "public"],
        }

    @staticmethod
    def _normalize_kind(value: Any) -> str:
        text = str(value or "").strip().lower()
        if text in {"dm", "direct", "pm"}:
            return "dm"
        if text in {"group", "room", "channel"}:
            return "group"
        return ""

    @staticmethod
    def _normalize_visibility(value: Any) -> str:
        text = str(value or "").strip().lower()
        if text in {"public", "pub"}:
            return "public"
        if text in {"private", "priv", "invite"}:
            return "private"
        return ""

    @classmethod
    def _kind_label(cls, room: Dict[str, Any]) -> str:
        kind = cls._normalize_kind(room.get("kind"))
        if not kind and room.get("direct") is True:
            kind = "dm"
        return "DM" if kind == "dm" else "Group"

    @classmethod
    def _visibility_label(cls, room: Dict[str, Any]) -> str:
        visibility = cls._normalize_visibility(room.get("visibility"))
        return "Public" if visibility == "public" else "Private"

    @staticmethod
    def _normalize_cached_rooms(raw: Any) -> List[Dict[str, str]]:
        rows: List[Dict[str, str]] = []
        if not isinstance(raw, (list, tuple)):
            return rows
        seen: set[str] = set()
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            room_id = str(entry.get("room_id") or entry.get("id") or "").strip()
            name = str(entry.get("name") or "").strip() or room_id
            if not room_id:
                continue
            key = room_id.casefold()
            if key in seen:
                continue
            seen.add(key)
            kind = Matrix._normalize_kind(entry.get("kind"))
            if not kind:
                kind = "dm" if entry.get("direct") is True else "group"
            visibility = Matrix._normalize_visibility(entry.get("visibility")) or "private"
            rows.append({
                "room_id": room_id,
                "name": name,
                "kind": kind,
                "visibility": visibility,
            })
        return rows

    def cached_named_rooms(self, instance_name: Optional[str] = None) -> List[Dict[str, str]]:
        if instance_name:
            cfg = self._active_instance_config(instance_name)
            return self._normalize_cached_rooms(cfg.get("cached_rooms"))
        out: List[Dict[str, str]] = []
        seen: set[str] = set()
        for name, cfg in (self.plugin_instance_configs() or {}).items():
            for row in self._normalize_cached_rooms((cfg or {}).get("cached_rooms")):
                key = row["room_id"].casefold()
                if key in seen:
                    continue
                seen.add(key)
                out.append(row)
        if out:
            return out
        cfg = self._active_instance_config(None)
        return self._normalize_cached_rooms(cfg.get("cached_rooms"))

    def room_choice_names(self, instance_name: Optional[str] = None) -> List[str]:
        names: List[str] = []
        seen: set[str] = set()
        for row in self.cached_named_rooms(instance_name):
            name = str(row.get("name") or "").strip()
            key = name.casefold()
            if not name or key in seen:
                continue
            seen.add(key)
            names.append(name)
        return names

    def resolve_cached_room(self, value: str, instance_name: Optional[str] = None) -> Optional[str]:
        cand = str(value or "").strip()
        if not cand:
            return None
        if cand.startswith("!"):
            return cand
        needle = cand.casefold()
        exact = ""
        partial = ""
        for row in self.cached_named_rooms(instance_name):
            name = str(row.get("name") or "").strip()
            rid = str(row.get("room_id") or "").strip()
            if not name or not rid:
                continue
            lowered = name.casefold()
            if lowered == needle:
                exact = rid
                break
            if not partial and needle in lowered:
                partial = rid
        return exact or partial or None

    def persist_cached_rooms(
        self,
        rooms: List[Dict[str, str]],
        instance_name: Optional[str] = None,
    ) -> bool:
        try:
            from SYS.config import load_config, save_config
        except Exception:
            return False
        payload = self._normalize_cached_rooms(rooms)
        resolved_name, _cfg = self.resolve_plugin_instance(instance_name)
        try:
            current = load_config() or {}
            plugins = current.setdefault("plugin", {})
            if not isinstance(plugins, dict):
                plugins = {}
                current["plugin"] = plugins
            matrix = plugins.setdefault("matrix", {})
            if not isinstance(matrix, dict):
                matrix = {}
                plugins["matrix"] = matrix
            instances = self.plugin_instance_configs()
            key = str(resolved_name or "").strip() or "default"
            if set(instances.keys()) == {"default"}:
                target = matrix
            else:
                target = matrix.get(key)
                if not isinstance(target, dict):
                    target = {}
                    matrix[key] = target
            target["cached_rooms"] = payload
            target["cached_rooms_at"] = int(time.time())
            save_config(current)
            live_root = (self.config or {}).get("plugin")
            if isinstance(live_root, dict):
                live_matrix = live_root.get("matrix")
                if isinstance(live_matrix, dict):
                    if set(instances.keys()) == {"default"}:
                        live_matrix["cached_rooms"] = payload
                        live_matrix["cached_rooms_at"] = int(time.time())
                    else:
                        live_block = live_matrix.get(key)
                        if isinstance(live_block, dict):
                            live_block["cached_rooms"] = payload
                            live_block["cached_rooms_at"] = int(time.time())
                        else:
                            live_matrix[key] = {
                                "cached_rooms": payload,
                                "cached_rooms_at": int(time.time()),
                            }
            return True
        except Exception:
            return False

    def _merge_cached_rooms(
        self,
        rooms: List[Dict[str, Any]],
        instance_name: Optional[str] = None,
    ) -> bool:
        merged: Dict[str, Dict[str, str]] = {}
        for row in self.cached_named_rooms(instance_name):
            merged[row["room_id"].casefold()] = row
        for row in self._normalize_cached_rooms(rooms):
            merged[row["room_id"].casefold()] = row
        return self.persist_cached_rooms(list(merged.values()), instance_name=instance_name)

    def refresh_room_cache(self, instance_name: Optional[str] = None) -> List[Dict[str, str]]:
        rooms = self.list_rooms(instance_name=instance_name)
        return self._normalize_cached_rooms(rooms)

    @staticmethod
    def _instance_has_credentials(cfg: Dict[str, Any]) -> bool:
        homeserver = str((cfg or {}).get("homeserver") or "").strip()
        access_token = str((cfg or {}).get("access_token") or "").strip()
        return bool(homeserver and access_token)

    def validate(self) -> bool:
        if not self.config:
            return False
        for cfg in self.plugin_instance_configs().values():
            if self._instance_has_credentials(cfg):
                return True
        return False

    def _probe_matrix_instance(
        self,
        name: str,
        homeserver: str,
        access_token: str,
        *,
        timeout: float = 8.0,
    ) -> Dict[str, Any]:
        base = _normalize_homeserver(homeserver)
        if not base:
            return {"instance": name, "ok": False, "detail": "Matrix homeserver is missing."}
        if not str(access_token or "").strip():
            return {"instance": name, "ok": False, "detail": "Matrix access token is missing."}
        headers = {"Authorization": f"Bearer {access_token}"}
        try:
            versions = get_page_session().get(
                f"{base}/_matrix/client/versions",
                timeout=timeout,
            )
            if versions.status_code != 200:
                return {
                    "instance": name,
                    "ok": False,
                    "detail": f"Homeserver returned HTTP {versions.status_code}.",
                }
            whoami = get_page_session().get(
                f"{base}/_matrix/client/v3/account/whoami",
                headers=headers,
                timeout=timeout,
            )
            if whoami.status_code != 200:
                detail = f"Authentication failed (HTTP {whoami.status_code})."
                try:
                    err = (whoami.json() or {})
                    if isinstance(err, dict) and err.get("error"):
                        detail = f"Authentication failed: {err.get('error')}"
                except Exception:
                    pass
                return {"instance": name, "ok": False, "detail": detail}
            data = whoami.json() or {}
            user_id = str(data.get("user_id") or "").strip()
            rooms_detail = ""
            try:
                joined = get_page_session().get(
                    f"{base}/_matrix/client/v3/joined_rooms",
                    headers=headers,
                    timeout=timeout,
                )
                if joined.status_code == 200:
                    count = len((joined.json() or {}).get("joined_rooms") or [])
                    rooms_detail = f", {count} joined rooms"
            except Exception:
                pass
            who = user_id or "Matrix user"
            return {
                "instance": name,
                "ok": True,
                "detail": f"Connected as {who}{rooms_detail}.",
                "user_id": user_id,
                "homeserver": base,
            }
        except Exception as exc:
            return {
                "instance": name,
                "ok": False,
                "detail": f"Matrix connection failed: {exc}",
            }

    def test_connection(
        self,
        *,
        instance: Optional[str] = None,
        values: Optional[Dict[str, Any]] = None,
        timeout: float = 8.0,
    ) -> Dict[str, Any]:
        configured = self.plugin_instance_configs()
        values_map = {}
        if isinstance(values, dict):
            values_map = {str(k or "").strip().lower(): v for k, v in values.items()}
        values_homeserver = str(values_map.get("homeserver") or "").strip()
        values_token = str(values_map.get("access_token") or "").strip()
        wanted = str(instance or "").strip()

        def merge_cfg(base_cfg: Dict[str, Any]) -> Tuple[str, str]:
            cfg = base_cfg if isinstance(base_cfg, dict) else {}
            homeserver = values_homeserver or str(cfg.get("homeserver") or "").strip()
            token = values_token or str(cfg.get("access_token") or "").strip()
            return homeserver, token

        targets: List[Tuple[str, Dict[str, Any]]] = []
        if wanted:
            existing_key = next(
                (name for name in configured if str(name).lower() == wanted.lower()),
                None,
            )
            target_name = existing_key or wanted
            targets.append((target_name, configured.get(existing_key or target_name) or {}))
        else:
            targets = [(str(name), cfg) for name, cfg in configured.items()]
            if not targets and (values_homeserver or values_token):
                targets = [("default", {})]

        if not targets:
            return {
                "ok": False,
                "plugin": "matrix",
                "status": "missing",
                "detail": "No Matrix instances are configured.",
                "instances": [],
            }

        results: List[Dict[str, Any]] = []
        for name, cfg in targets:
            homeserver, token = merge_cfg(cfg)
            results.append(
                self._probe_matrix_instance(
                    name,
                    homeserver,
                    token,
                    timeout=timeout,
                )
            )
        ok = all(bool(item.get("ok")) for item in results)
        if len(results) == 1:
            detail = str(results[0].get("detail") or "")
        elif ok:
            detail = f"All {len(results)} Matrix instances connected."
        else:
            detail = "; ".join(
                f"{item.get('instance')}: {item.get('detail')}"
                for item in results
                if not item.get("ok")
            )
        return {
            "ok": ok,
            "plugin": "matrix",
            "status": "ok" if ok else "error",
            "detail": detail,
            "instances": results,
        }

    def status_summary(self) -> Dict[str, Any]:
        instances = self.plugin_instance_configs()
        ready: List[str] = []
        homeserver = ""
        for name, cfg in instances.items():
            if not self._instance_has_credentials(cfg):
                continue
            label = str(name or "").strip() or "default"
            ready.append(label)
            if not homeserver:
                homeserver = str(cfg.get("homeserver") or "").strip()
        enabled = bool(ready)
        detail = homeserver
        if ready:
            detail = (detail + (" " if detail else "")) + ",".join(ready)
        return {
            "status": "ENABLED" if enabled else "DISABLED",
            "name": self.label,
            "plugin": self.name,
            "instance": ", ".join(ready),
            "detail": detail or ("Connected" if enabled else "Not configured"),
        }

    @classmethod
    def config_header_lines(cls, *, instance_name: Optional[str] = None) -> List[str]:
        if instance_name:
            return [
                "Homeserver is the https:// URL (example: https://matrix.example).",
                "Access token: Element → Settings → Help & About → Access Token.",
                "After both are set this instance enables. List rooms with .matrix, or file -add -plugin matrix -query \"instance:%s\"."
                % (instance_name,),
            ]
        return [
            "Each Matrix instance is one homeserver + access token (and optional default rooms).",
            "Open an instance with @N. Add one with @N | .config <name> on Add Instance.",
        ]

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> List[SearchResult]:
        """Search/list joined Matrix rooms.

        If query is empty or "*", returns all joined rooms.
        Otherwise, filters rooms by name/ID matching the query.
        kind:dm|group and visibility:private|public narrow the cache pull.
        """
        filt = filters if isinstance(filters, dict) else {}
        instance_name = str(filt.get("instance") or "").strip()
        kind_filter = self._normalize_kind(filt.get("kind"))
        visibility_filter = self._normalize_visibility(
            filt.get("visibility") or filt.get("access")
        )
        room_filter = str(filt.get("room") or "").strip().lower()
        if instance_name:
            targets: List[Optional[str]] = [instance_name]
        else:
            targets = [
                name
                for name, cfg in self.plugin_instance_configs().items()
                if self._instance_has_credentials(cfg)
            ] or [None]

        rooms: List[Dict[str, Any]] = []
        errors: List[str] = []
        seen_ids: set[str] = set()
        for target in targets:
            try:
                listed = self.list_rooms(instance_name=target)
            except Exception as exc:
                errors.append(str(exc))
                continue
            for room in listed:
                room_id = str(room.get("room_id") or "").strip()
                key = room_id.casefold()
                if not room_id or key in seen_ids:
                    continue
                seen_ids.add(key)
                rooms.append(room)
        if not rooms and errors:
            log(f"[matrix] Failed to list rooms: {errors[0]}", file=sys.stderr)
            return []

        q = (query or "").strip().lower()
        needle = "" if q in {"*", "all", "list"} else q

        results: List[SearchResult] = []
        for room in rooms:
            if len(results) >= limit:
                break

            room_id = str(room.get("room_id") or "").strip()
            room_name = str(room.get("name") or "").strip()
            if not room_id:
                continue
            kind = self._normalize_kind(room.get("kind")) or (
                "dm" if room.get("direct") else "group"
            )
            visibility = self._normalize_visibility(room.get("visibility")) or "private"
            if kind_filter and kind != kind_filter:
                continue
            if visibility_filter and visibility != visibility_filter:
                continue
            if room_filter and room_filter not in f"{room_name} {room_id}".lower():
                continue
            if needle:
                match_text = f"{room_name} {room_id} {kind} {visibility}".lower()
                if needle not in match_text:
                    continue

            display_name = room_name or room_id
            kind_label = "DM" if kind == "dm" else "Group"
            visibility_label = "Public" if visibility == "public" else "Private"
            results.append(
                SearchResult(
                    table="matrix",
                    title=display_name,
                    path=f"matrix:room:{room_id}",
                    detail=f"{kind_label} · {visibility_label}",
                    annotations=[kind, visibility],
                    media_kind="folder",
                    columns=[
                        ("Room", display_name),
                        ("Kind", kind_label),
                        ("Visibility", visibility_label),
                        ("ID", room_id),
                    ],
                    full_metadata={
                        "room_id": room_id,
                        "room_name": room_name,
                        "kind": kind,
                        "visibility": visibility,
                        "direct": kind == "dm",
                        "plugin": "matrix",
                        "_selection_args": ["-room-id", room_id],
                    },
                )
            )

        return results


    def _get_homeserver_and_token(self, instance_name: Optional[str] = None) -> Tuple[str, str]:
        matrix_conf = self._active_instance_config(instance_name)
        homeserver = matrix_conf.get("homeserver")
        access_token = matrix_conf.get("access_token")
        if not homeserver:
            raise Exception("Matrix homeserver missing")
        if not access_token:
            raise Exception("Matrix access_token missing")
        base = _normalize_homeserver(str(homeserver))
        if not base:
            raise Exception("Matrix homeserver missing")
        return base, str(access_token)

    def list_joined_room_ids(self, instance_name: Optional[str] = None) -> List[str]:
        """Return joined room IDs for the current user.

        Uses `GET /_matrix/client/v3/joined_rooms`.
        """
        base, token = self._get_homeserver_and_token(instance_name)
        headers = {
            "Authorization": f"Bearer {token}"
        }
        resp = get_page_session().get(
            f"{base}/_matrix/client/v3/joined_rooms",
            headers=headers,
            timeout=10
        )
        if resp.status_code != 200:
            raise Exception(f"Matrix joined_rooms failed: {resp.text}")
        data = resp.json() or {}
        rooms = data.get("joined_rooms") or []
        out: List[str] = []
        for rid in rooms:
            if not isinstance(rid, str) or not rid.strip():
                continue
            out.append(rid.strip())
        return out

    def list_rooms(
        self,
        *,
        room_ids: Optional[List[str]] = None,
        instance_name: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return joined rooms, optionally limited to a subset.

        Performance note: room names require additional per-room HTTP requests.
        If `room_ids` is provided, only those rooms will have name lookups.
        """
        base, token = self._get_homeserver_and_token(instance_name)
        joined = self.list_joined_room_ids(instance_name)
        headers = {
            "Authorization": f"Bearer {token}"
        }

        if room_ids:
            allowed = {str(v).strip().casefold()
                       for v in room_ids if str(v).strip()}
            if allowed:
                # Accept either full IDs (!id:hs) or short IDs (!id).
                def _is_allowed(rid: str) -> bool:
                    r = str(rid or "").strip()
                    if not r:
                        return False
                    rc = r.casefold()
                    if rc in allowed:
                        return True
                    short = r.split(":", 1)[0].strip().casefold()
                    return bool(short) and short in allowed

                joined = [rid for rid in joined if _is_allowed(rid)]

        user_id = self._matrix_user_id(base, headers)
        direct_rooms = self._direct_room_partners(base, headers, user_id)
        out: List[Dict[str, Any]] = []
        for room_id in joined:
            explicit_name = self._state_room_name(base, headers, room_id)
            partners = list(direct_rooms.get(room_id) or [])
            is_direct = bool(partners)
            if not explicit_name and not partners:
                partners = self._other_member_names(base, headers, room_id, user_id)
                is_direct = len(partners) == 1
            name = explicit_name or ", ".join(partner for partner in partners if partner)
            join_rule = self._join_rule(base, headers, room_id)
            out.append({
                "room_id": room_id,
                "name": name,
                "direct": is_direct,
                "kind": "dm" if is_direct else "group",
                "visibility": "public" if join_rule == "public" else "private",
            })
        try:
            if room_ids:
                self._merge_cached_rooms(out, instance_name)
            else:
                self.persist_cached_rooms(out, instance_name)
        except Exception:
            pass
        return out

    def _matrix_user_id(self, base: str, headers: Dict[str, str]) -> str:
        try:
            resp = get_page_session().get(
                f"{base}/_matrix/client/v3/account/whoami",
                headers=headers,
                timeout=10,
            )
            if resp.status_code == 200:
                user_id = (resp.json() or {}).get("user_id")
                if isinstance(user_id, str):
                    return user_id.strip()
        except Exception:
            pass
        return ""

    def _direct_room_partners(self, base: str, headers: Dict[str, str], user_id: str) -> Dict[str, List[str]]:
        if not user_id:
            return {}
        try:
            encoded = quote(user_id, safe="")
            resp = get_page_session().get(
                f"{base}/_matrix/client/v3/user/{encoded}/account_data/m.direct",
                headers=headers,
                timeout=10,
            )
            if resp.status_code != 200:
                return {}
            data = resp.json() or {}
        except Exception:
            return {}
        rooms: Dict[str, List[str]] = {}
        if not isinstance(data, dict):
            return rooms
        for partner_id, room_ids in data.items():
            if not isinstance(room_ids, list):
                continue
            label = self._profile_display_name(base, headers, str(partner_id)) or str(partner_id)
            for room_id in room_ids:
                if isinstance(room_id, str) and room_id.strip():
                    rooms.setdefault(room_id.strip(), []).append(label)
        return rooms

    def _profile_display_name(self, base: str, headers: Dict[str, str], user_id: str) -> str:
        if not user_id:
            return ""
        try:
            encoded = quote(user_id, safe="")
            resp = get_page_session().get(
                f"{base}/_matrix/client/v3/profile/{encoded}/displayname",
                headers=headers,
                timeout=5,
            )
            if resp.status_code != 200:
                return ""
            name = (resp.json() or {}).get("displayname")
            return name.strip() if isinstance(name, str) else ""
        except Exception:
            return ""

    def _join_rule(self, base: str, headers: Dict[str, str], room_id: str) -> str:
        try:
            encoded = quote(room_id, safe="")
            resp = get_page_session().get(
                f"{base}/_matrix/client/v3/rooms/{encoded}/state/m.room.join_rules",
                headers=headers,
                timeout=5,
            )
            if resp.status_code != 200:
                return ""
            rule = (resp.json() or {}).get("join_rule")
            return rule.strip().lower() if isinstance(rule, str) else ""
        except Exception:
            return ""

    def _state_room_name(self, base: str, headers: Dict[str, str], room_id: str) -> str:
        try:
            encoded = quote(room_id, safe="")
            name_resp = get_page_session().get(
                f"{base}/_matrix/client/v3/rooms/{encoded}/state/m.room.name",
                headers=headers,
                timeout=5,
            )
            if name_resp.status_code == 200:
                maybe = (name_resp.json() or {}).get("name")
                if isinstance(maybe, str):
                    return maybe.strip()
        except Exception:
            pass
        return ""

    def _other_member_names(
        self,
        base: str,
        headers: Dict[str, str],
        room_id: str,
        self_id: str,
    ) -> List[str]:
        try:
            encoded = quote(room_id, safe="")
            resp = get_page_session().get(
                f"{base}/_matrix/client/v3/rooms/{encoded}/joined_members",
                headers=headers,
                timeout=5,
            )
            if resp.status_code != 200:
                return []
            joined = (resp.json() or {}).get("joined") or {}
        except Exception:
            return []
        names: List[str] = []
        if not isinstance(joined, dict):
            return names
        for user_id, info in joined.items():
            if self_id and str(user_id) == self_id:
                continue
            display = ""
            if isinstance(info, dict):
                display = str(info.get("display_name") or "").strip()
            names.append(display or str(user_id))
        return names

    def upload_to_room(self, file_path: str, room_id: str, **kwargs: Any) -> str:
        """Upload a file and send it to a specific room."""
        from urllib.parse import urlencode

        from SYS.utils import require_existing_file

        path = require_existing_file(file_path)
        if not room_id:
            raise Exception("Matrix room_id missing")

        instance_name = str(kwargs.get("instance") or "").strip() or None
        base, token = self._get_homeserver_and_token(instance_name)
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/octet-stream",
        }

        mime_type, msgtype = _classify_matrix_upload(
            path, explicit_mime_type=kwargs.get("mime_type")
        )
        headers["Content-Type"] = mime_type

        filename = path.name
        total_bytes = int(path.stat().st_size)
        headers["Content-Length"] = str(total_bytes)
        pipeline_progress = kwargs.get("pipeline_progress")
        use_pipeline = False
        if pipeline_progress is not None:
            try:
                ui, _ = pipeline_progress.ui_and_pipe_index()
                use_pipeline = ui is not None
            except Exception:
                use_pipeline = False

        def _on_progress(completed: int, total: Optional[int]) -> None:
            if pipeline_progress is None:
                return
            try:
                pipeline_progress.update_transfer(
                    label=filename,
                    completed=int(completed),
                    total=int(total or total_bytes),
                )
            except Exception:
                pass

        if use_pipeline:
            try:
                pipeline_progress.begin_transfer(label=filename, total=total_bytes)
            except Exception:
                use_pipeline = False

        # Upload media with explicit Content-Length (http.client streaming).
        upload_url = f"{base}/_matrix/media/v3/upload?{urlencode({'filename': filename})}"
        status_code = 0
        body_text = ""

        def _upload_progress(sent: int, final: bool = False) -> None:
            if not use_pipeline or pipeline_progress is None:
                return
            try:
                pipeline_progress.update_transfer(
                    label=filename,
                    completed=int(sent),
                    total=total_bytes,
                )
            except Exception:
                pass

        try:
            status_code, _reason, raw_body, _content_type = upload_with_content_length(
                method="POST",
                url=upload_url,
                headers=headers,
                file_path=path,
                file_size=total_bytes,
                timeout=120.0,
                on_progress=_upload_progress if use_pipeline else None,
            )
            body_text = (raw_body or b"").decode("utf-8", errors="replace")
        finally:
            if use_pipeline:
                try:
                    pipeline_progress.finish_transfer(label=filename)
                except Exception:
                    pass
        if status_code != 200:
            raise Exception(f"Matrix upload failed: {body_text}")
        try:
            parsed_upload = json.loads(body_text or "{}")
        except Exception:
            parsed_upload = {}
        content_uri = (parsed_upload or {}).get("content_uri")
        if not content_uri:
            raise Exception(f"No content_uri returned (status {status_code}, body: {body_text[:300]})")

        # Build a fragment-free URL suitable for storage backends.
        # `matrix.to` links use fragments (`#/...`) which some backends normalize away.
        download_url_for_store = ""
        try:
            curi = str(content_uri or "").strip()
            if curi.startswith("mxc://"):
                rest = curi[len("mxc://"):]
                if "/" in rest:
                    server_name, media_id = rest.split("/", 1)
                    server_name = str(server_name).strip()
                    media_id = str(media_id).strip()
                    if server_name and media_id:
                        download_url_for_store = f"{base}/_matrix/media/v3/download/{quote(server_name, safe='')}/{quote(media_id, safe='')}"
        except Exception:
            download_url_for_store = ""

        info = _build_matrix_media_info(path, mime_type=mime_type, msgtype=msgtype)
        payload = {
            "msgtype": msgtype,
            "body": filename,
            "url": content_uri,
            "info": info
        }

        # Correct Matrix client API send endpoint requires a transaction ID.
        txn_id = f"mm_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        encoded_room = quote(str(room_id), safe="")
        send_url = f"{base}/_matrix/client/v3/rooms/{encoded_room}/send/m.room.message/{txn_id}"
        send_headers = {
            "Authorization": f"Bearer {token}"
        }
        send_resp = get_page_session().put(send_url, headers=send_headers, json=payload)
        if send_resp.status_code != 200:
            raise Exception(f"Matrix send message failed: {send_resp.text}")

        event_id = (send_resp.json() or {}).get("event_id")
        link = (
            f"https://matrix.to/#/{room_id}/{event_id}"
            if event_id else f"https://matrix.to/#/{room_id}"
        )

        # Optional: if a PipeObject is provided and it already has store+hash,
        # attach the uploaded URL back to the stored file.
        from PluginCore.backend_registry import remember_uploaded_url

        remember_uploaded_url(self.config, kwargs.get("pipe_obj"), download_url_for_store or link)

        return link

    def send_text_to_room(self, text: str, room_id: str) -> str:
        """Send a plain text message to a specific room."""
        message = str(text or "").strip()
        if not message:
            return ""
        if not room_id:
            raise Exception("Matrix room_id missing")

        base, token = self._get_homeserver_and_token()
        encoded_room = quote(str(room_id), safe="")
        txn_id = f"mm_{int(time.time())}_{uuid.uuid4().hex[:8]}"
        send_url = f"{base}/_matrix/client/v3/rooms/{encoded_room}/send/m.room.message/{txn_id}"
        send_headers = {
            "Authorization": f"Bearer {token}"
        }
        payload = {
            "msgtype": "m.text",
            "body": message
        }
        send_resp = get_page_session().put(send_url, headers=send_headers, json=payload)
        if send_resp.status_code != 200:
            raise Exception(f"Matrix send text failed: {send_resp.text}")

        event_id = (send_resp.json() or {}).get("event_id")
        return (
            f"https://matrix.to/#/{room_id}/{event_id}"
            if event_id else f"https://matrix.to/#/{room_id}"
        )

    def upload(self, file_path: str, **kwargs: Any) -> str:
        instance_name = self.requested_instance_name(
            kwargs.get("filters") if isinstance(kwargs.get("filters"), dict) else None,
            **kwargs,
        )
        room_raw = str(
            kwargs.get("room")
            or kwargs.get("room_id")
            or ""
        ).strip()
        filters = kwargs.get("filters")
        if not room_raw and isinstance(filters, dict):
            room_raw = str(filters.get("room") or filters.get("room_id") or "").strip()
        room_id = ""
        if room_raw:
            resolved = self.resolve_cached_room(room_raw, instance_name)
            room_id = str(resolved or (room_raw if room_raw.startswith("!") else "")).strip()
        if not room_id:
            cfg = self._active_instance_config(instance_name)
            fallback = str(cfg.get("room_id") or cfg.get("room") or "").strip()
            if fallback:
                resolved = self.resolve_cached_room(fallback, instance_name)
                room_id = str(resolved or fallback).strip()
        if not room_id:
            raise Exception(
                'Matrix room missing. Use -query "instance:NAME,room:Room" '
                "after .matrix -refresh, or set a default room."
            )
        return self.upload_to_room(
            file_path,
            room_id,
            instance=instance_name,
            pipe_obj=kwargs.get("pipe_obj"),
            mime_type=kwargs.get("mime_type"),
            pipeline_progress=kwargs.get("pipeline_progress"),
        )

    def selector(
        self,
        selected_items: List[Any],
        *,
        ctx: Any,
        stage_is_last: bool = True,
        **_kwargs: Any
    ) -> bool:
        """Handle Matrix room selection via `@N`.

        If the CLI has a pending upload stash, selecting a room triggers an upload.
        """
        if not stage_is_last:
            return False

        pending = None
        try:
            pending = ctx.load_value("matrix_pending_uploads", default=None)
        except Exception:
            pending = None

        pending_list = list(pending) if isinstance(pending, list) else []
        if not pending_list:
            return False

        room_ids: List[str] = []
        for item in selected_items or []:
            rid = None
            if isinstance(item, dict):
                rid = item.get("room_id") or item.get("id")
            else:
                rid = getattr(item, "room_id", None) or getattr(item, "id", None)
            if rid and str(rid).strip():
                room_ids.append(str(rid).strip())

        if not room_ids:
            print("No Matrix room selected\n")
            return True

        any_failed = False
        for room_id in room_ids:
            for payload in pending_list:
                try:
                    file_path = ""
                    delete_after = False
                    pipe_obj = None
                    if isinstance(payload, dict):
                        file_path = str(payload.get("path") or "")
                        delete_after = bool(payload.get("delete_after", False))
                        pipe_obj = payload.get("pipe_obj")
                    else:
                        file_path = str(getattr(payload, "path", "") or "")
                    if not file_path:
                        any_failed = True
                        continue

                    media_path = Path(file_path)
                    if not media_path.exists():
                        any_failed = True
                        print(f"Matrix upload file missing: {file_path}")
                        continue

                    link = self.upload_to_room(
                        str(media_path),
                        str(room_id),
                        pipe_obj=pipe_obj
                    )
                    if link:
                        print(link)

                    if delete_after:
                        try:
                            media_path.unlink(missing_ok=True)  # type: ignore[arg-type]
                        except TypeError:
                            try:
                                if media_path.exists():
                                    media_path.unlink()
                            except Exception:
                                pass
                except Exception as exc:
                    any_failed = True
                    print(f"Matrix upload failed: {exc}")

        try:
            ctx.store_value("matrix_pending_uploads", [])
        except Exception:
            pass

        if any_failed:
            print("\nOne or more Matrix uploads failed\n")
        return True
