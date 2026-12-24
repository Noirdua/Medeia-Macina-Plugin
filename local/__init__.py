from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from PluginCore.base import Plugin, SearchResult
from SYS.metadata import (
    _read_sidecar_metadata,
    is_sidecar_filename,
    parse_sidecar_text,
    read_tags_from_file,
    write_merged_sidecar,
)
from SYS.utils import coerce_bool, format_bytes, sanitize_filename, sha256_file, unique_path

_SEARCH_SPLIT = re.compile(r"[^a-z0-9]+")
_HEX_RE = re.compile(r"^[0-9a-f]+$")


def _search_tokens(*parts: str) -> set[str]:
    text = " ".join(str(part or "") for part in parts).lower()
    return {tok for tok in _SEARCH_SPLIT.split(text) if tok}


def _query_matches(tokens: List[str], fields: set[str], hash_value: Optional[str]) -> bool:
    digest = str(hash_value or "").strip().lower()
    for token in tokens:
        if token in fields or any(field.startswith(token) for field in fields):
            continue
        if len(token) >= 3 and any(token in field for field in fields):
            continue
        if digest and len(token) >= 6 and _HEX_RE.fullmatch(token) and digest.startswith(token):
            continue
        return False
    return True


def _copy_sidecars(source_path: Path, target_path: Path) -> None:
    possible_sidecars = [
        source_path.with_suffix(source_path.suffix + ".json"),
        source_path.with_name(source_path.name + ".tag"),
        source_path.with_name(source_path.name + ".metadata"),
        source_path.with_name(source_path.name + ".notes"),
    ]
    for sidecar in possible_sidecars:
        try:
            if not sidecar.exists():
                continue
            suffix_part = sidecar.name.replace(source_path.name, "", 1)
            target_sidecar = target_path.parent / f"{target_path.name}{suffix_part}"
            target_sidecar.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(sidecar), target_sidecar)
        except Exception:
            continue


def _copy_with_progress(
    source_path: Path,
    target_path: Path,
    *,
    pipeline_progress: Any = None,
    label: str = "local export",
    chunk_size: int = 1024 * 1024,
) -> None:
    total_bytes: Optional[int] = None
    try:
        total_bytes = int(source_path.stat().st_size)
    except Exception:
        total_bytes = None

    transfer_started = False
    completed = 0
    transfer_label = str(label or target_path.name or source_path.name)
    try:
        if pipeline_progress is not None and hasattr(pipeline_progress, "begin_transfer"):
            pipeline_progress.begin_transfer(
                label=transfer_label,
                total=total_bytes if isinstance(total_bytes, int) and total_bytes > 0 else None,
            )
            transfer_started = True

        with source_path.open("rb") as src, target_path.open("wb") as dst:
            while True:
                chunk = src.read(max(4096, int(chunk_size or 0) or 1024 * 1024))
                if not chunk:
                    break
                dst.write(chunk)
                completed += len(chunk)
                if pipeline_progress is not None and hasattr(pipeline_progress, "update_transfer"):
                    pipeline_progress.update_transfer(
                        label=transfer_label,
                        completed=completed,
                        total=total_bytes if isinstance(total_bytes, int) and total_bytes > 0 else None,
                    )

        shutil.copystat(str(source_path), str(target_path))
    finally:
        if pipeline_progress is not None and transfer_started and hasattr(pipeline_progress, "finish_transfer"):
            try:
                pipeline_progress.finish_transfer(label=transfer_label)
            except Exception:
                pass


class Local(Plugin):
    PLUGIN_NAME = "local"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Local filesystem store."
    PLUGIN_ALIASES = ("filesystem", "fs")
    MULTI_INSTANCE = True
    SUPPORTED_CMDLETS = frozenset({"add-file", "search-file"})
    QUERY_ARG_CHOICES = {
        "instance": (),
        "all": ("true", "false"),
    }
    INLINE_QUERY_FIELD_CHOICES = QUERY_ARG_CHOICES

    @property
    def label(self) -> str:
        return "Local Filesystem"

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": "path",
                "label": "Destination Path",
                "type": "path",
                "default": "",
                "required": True,
                "placeholder": "~/Downloads",
            },
            {
                "key": "create_dirs",
                "label": "Create Missing Directories",
                "type": "boolean",
                "default": True,
            },
        ]

    def config_helper_text(self) -> str:
        return "Paths are folders on the computer running the API, not the browser. Each API install has its own instances. The GUI remembers which instance this browser last used."

    @staticmethod
    def _looks_like_path(value: Any) -> bool:
        text = str(value or "").strip()
        if not text:
            return False
        if text.startswith((".", "~")):
            return True
        if "\\" in text or "/" in text:
            return True
        if len(text) >= 2 and text[1] == ":":
            return True
        return False

    def _settings_from_config(
        self,
        conf: Optional[Dict[str, Any]],
        *,
        instance_name: Optional[str] = None,
    ) -> Dict[str, Any]:
        entry = dict(conf or {})
        path_value = ""
        for key in ("path", "PATH", "destination", "dest", "destination_path"):
            path_value = str(entry.get(key) or "").strip()
            if path_value:
                break
        if not path_value:
            for raw in entry.values():
                text = str(raw or "").strip()
                if self._looks_like_path(text):
                    path_value = text
                    break
        return {
            "instance": str(instance_name or entry.get("_instance_name") or "").strip() or None,
            "path": path_value,
            "create_dirs": bool(entry.get("create_dirs", entry.get("createDirs", True))),
        }

    def resolve_destination(
        self,
        instance_name: Optional[str] = None,
        *,
        require_explicit: bool = False,
    ) -> Tuple[Optional[str], Dict[str, Any]]:
        requested = str(instance_name or "").strip()
        if requested:
            resolved_name, conf = self.resolve_plugin_instance(requested, require_explicit=True)
            settings = self._settings_from_config(conf, instance_name=resolved_name)
            if settings.get("path"):
                return resolved_name or requested, settings
            if self._looks_like_path(requested):
                return requested, {
                    "instance": requested,
                    "path": requested,
                    "create_dirs": True,
                }
            if require_explicit:
                return None, {}

        resolved_name, conf = self.resolve_plugin_instance(None, require_explicit=False)
        settings = self._settings_from_config(conf, instance_name=resolved_name)
        if settings.get("path"):
            return resolved_name, settings
        return None, {}

    def validate(self) -> bool:
        return True

    def extract_query_arguments(self, query: str) -> Tuple[str, Dict[str, Any]]:
        cleaned = str(query or "").strip()
        if not cleaned or cleaned == "*":
            return cleaned, {}
        parsed: Dict[str, Any] = {}
        free: List[str] = []
        for segment in cleaned.replace(";", ",").split(","):
            part = segment.strip()
            if not part:
                continue
            sep = part.find(":")
            if sep <= 0:
                free.append(part)
                continue
            key = part[:sep].strip().lower()
            value = part[sep + 1:].strip().strip('"').strip("'")
            if key in self.QUERY_ARG_CHOICES and value:
                parsed[key] = value
            else:
                free.append(part)
        return " ".join(free).strip() or "*", parsed

    @staticmethod
    def _sidecar_kind(name: str) -> Optional[str]:
        lower = str(name or "").lower()
        if lower.endswith(".metadata"):
            return "metadata"
        if lower.endswith(".tag"):
            return "tag"
        return None

    @staticmethod
    def _iter_sidecars(root: Path) -> Iterator[os.DirEntry]:
        stack = [str(root)]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                                continue
                        except OSError:
                            continue
                        if Local._sidecar_kind(entry.name):
                            yield entry
            except OSError:
                continue

    def _iter_indexed_media(self, root: Path) -> Iterator[Tuple[Path, Optional[Path], Optional[Path]]]:
        grouped: Dict[str, Dict[str, Path]] = {}
        order: List[str] = []
        for entry in self._iter_sidecars(root):
            kind = self._sidecar_kind(entry.name)
            if not kind:
                continue
            suffix = ".metadata" if kind == "metadata" else ".tag"
            media_name = entry.name[: -len(suffix)]
            if not media_name:
                continue
            media_path = Path(entry.path).parent / media_name
            key = str(media_path)
            slot = grouped.get(key)
            if slot is None:
                slot = {}
                grouped[key] = slot
                order.append(key)
            slot[kind] = Path(entry.path)
        for key in order:
            slot = grouped[key]
            yield Path(key), slot.get("metadata"), slot.get("tag")

    @staticmethod
    def _iter_files(root: Path) -> Iterator[os.DirEntry]:
        stack = [str(root)]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                                continue
                            if not entry.is_file(follow_symlinks=False):
                                continue
                        except OSError:
                            continue
                        if is_sidecar_filename(entry.name):
                            continue
                        yield entry
            except OSError:
                continue

    @staticmethod
    def _infer_media_kind(ext: str) -> str:
        e = str(ext or "").strip().lower().lstrip(".")
        if e in {"mp3", "flac", "wav", "ogg", "opus", "m4a", "aac", "wma", "aiff"}:
            return "audio"
        if e in {"mp4", "mkv", "avi", "mov", "webm", "wmv", "flv", "m4v"}:
            return "video"
        if e in {"pdf", "epub", "mobi", "azw3", "djvu", "cbr", "cbz", "chm"}:
            return "book"
        if e in {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"}:
            return "archive"
        if e in {"exe", "msi", "apk", "deb", "rpm", "appimage", "bin"}:
            return "software"
        if e in {"jpg", "jpeg", "png", "gif", "bmp", "webp", "svg", "tiff", "ico"}:
            return "image"
        return "file"

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> List[SearchResult]:
        q = str(query or "").strip()
        match_all = not q or q == "*"
        query_tokens = [t.lower() for t in q.split()] if not match_all else []
        max_results = max(1, int(limit))

        target_instance = None
        show_all = False
        if filters:
            target_instance = str(filters.get("instance") or filters.get("store") or "").strip() or None
            show_all = coerce_bool(filters.get("all"), False)

        results: List[SearchResult] = []
        instances = self.plugin_instance_configs()

        for inst_name, inst_cfg in instances.items():
            if target_instance and str(inst_name or "").strip().lower() != target_instance.lower():
                continue

            settings = self._settings_from_config(inst_cfg, instance_name=inst_name)
            root_text = str(settings.get("path") or "").strip()
            if not root_text:
                continue

            root = Path(root_text).expanduser()
            if not root.is_dir():
                continue

            try:
                if show_all:
                    media_rows = (
                        (Path(entry.path), None, None)
                        for entry in self._iter_files(root)
                    )
                else:
                    media_rows = self._iter_indexed_media(root)
                for media_path, meta_path, tag_path in media_rows:
                    if len(results) >= max_results:
                        break

                    file_name = media_path.name
                    file_stem = media_path.stem
                    if show_all:
                        tag_path = media_path.parent / (file_name + ".tag")
                        meta_path = media_path.parent / (file_name + ".metadata")
                        has_tag = tag_path.is_file()
                        has_meta = meta_path.is_file()
                    else:
                        has_tag = tag_path is not None
                        has_meta = meta_path is not None
                        if not has_meta and not has_tag:
                            continue
                        try:
                            if not media_path.is_file():
                                continue
                        except OSError:
                            continue

                    tags: List[str] = []
                    hash_value: Optional[str] = None
                    urls: List[str] = []
                    if has_meta:
                        try:
                            hash_value, tags, urls = _read_sidecar_metadata(meta_path)
                        except Exception:
                            tags = []
                    if has_tag:
                        try:
                            legacy = read_tags_from_file(tag_path)
                            for tag in legacy:
                                if tag not in tags:
                                    tags.append(tag)
                        except Exception:
                            pass

                    if not match_all and query_tokens:
                        fields = _search_tokens(file_name, file_stem, *tags, *urls)
                        if not _query_matches(query_tokens, fields, hash_value):
                            continue

                    try:
                        size_bytes = int(media_path.stat().st_size)
                    except Exception:
                        size_bytes = None

                    ext = Path(file_name).suffix.lstrip(".")
                    media_kind = self._infer_media_kind(ext)
                    display_title = file_stem.replace("_", " ").strip() or file_stem
                    for tag in tags:
                        text = str(tag or "").strip()
                        if text.lower().startswith("title:"):
                            titled = text.split(":", 1)[1].strip()
                            if titled:
                                display_title = titled
                                break

                    inst_label = str(inst_name or "").strip()
                    if inst_label.lower() == "default":
                        inst_label = ""

                    store_label = f"local:{inst_label}" if inst_label else "local"
                    tag_text = ", ".join(tags[:8]) if tags else ""

                    metadata: Dict[str, Any] = {
                        "store": "local",
                        "ext": ext,
                        "size": size_bytes,
                    }
                    if inst_label:
                        metadata["instance"] = inst_label
                    if hash_value:
                        metadata["hash"] = hash_value
                    if urls:
                        metadata["url"] = urls

                    sr = SearchResult(
                        table="local",
                        title=display_title,
                        path=str(media_path),
                        detail=inst_label or "local",
                        annotations=[inst_label or "local"],
                        media_kind=media_kind,
                        size_bytes=size_bytes,
                        tag=set(tags),
                        columns=[
                            ("Title", display_title),
                            ("Tag", tag_text),
                            ("Instance", inst_label or "default"),
                            ("Plugin", self.name),
                            ("Size", format_bytes(size_bytes)),
                            ("Ext", ext),
                        ],
                        full_metadata=metadata,
                    )
                    sr.ext = ext
                    sr.size = size_bytes
                    sr.store = "local"
                    if inst_label:
                        sr.instance = inst_label
                    if hash_value:
                        sr.hash = hash_value
                    results.append(sr)

            except Exception:
                continue

        return results[:max_results]

    @staticmethod
    def _folder_name_from_pipe(pipe_obj: Any) -> str:
        metadata = getattr(pipe_obj, "metadata", None)
        extra = getattr(pipe_obj, "extra", None)
        if not isinstance(metadata, dict):
            metadata = {}
        if not isinstance(extra, dict):
            extra = {}

        plugin_name = str(
            getattr(pipe_obj, "plugin", None)
            or metadata.get("plugin")
            or extra.get("plugin")
            or ""
        ).strip().lower()
        has_alldebrid_metadata = any(
            isinstance(source, dict)
            and (source.get("magnet_id") is not None or source.get("plugin") == "alldebrid")
            for source in (metadata, extra)
        )
        if plugin_name != "alldebrid" and not has_alldebrid_metadata:
            return ""

        for source in (metadata, extra):
            for key in ("folder_name", "folder", "magnet_name"):
                value = str(source.get(key) or "").strip()
                if value:
                    return value

            magnet = source.get("magnet")
            if isinstance(magnet, dict):
                for key in ("filename", "name", "hash"):
                    value = str(magnet.get(key) or "").strip()
                    if value:
                        return value
        return ""

    def upload(self, file_path: str, **kwargs: Any) -> Dict[str, Any]:
        from SYS.utils import require_existing_file

        source_path = require_existing_file(file_path)

        pipeline_progress = kwargs.get("pipeline_progress")

        def _set_status(text: str) -> None:
            if pipeline_progress is None or not hasattr(pipeline_progress, "set_status"):
                return
            try:
                pipeline_progress.set_status(f"local: {text}")
            except Exception:
                pass

        def _clear_status() -> None:
            if pipeline_progress is None or not hasattr(pipeline_progress, "clear_status"):
                return
            try:
                pipeline_progress.clear_status()
            except Exception:
                pass

        try:
            requested_instance = str(kwargs.get("instance") or kwargs.get("store") or "").strip() or None
            resolved_name, settings = self.resolve_destination(
                requested_instance,
                require_explicit=bool(requested_instance),
            )
            destination_text = str(settings.get("path") or "").strip()
            if not destination_text:
                requested_label = requested_instance or "<default>"
                raise ValueError(
                    f"Local destination '{requested_label}' is not configured. Use -plugin local -instance <name|path>."
                )

            destination_root = Path(destination_text).expanduser()
            create_dirs = bool(settings.get("create_dirs", True))
            if create_dirs:
                destination_root.mkdir(parents=True, exist_ok=True)
            elif not destination_root.exists():
                raise FileNotFoundError(f"Destination directory does not exist: {destination_root}")
            elif not destination_root.is_dir():
                raise NotADirectoryError(f"Destination is not a directory: {destination_root}")

            direct_export_download = bool(kwargs.get("direct_export_download", False))
            folder_name = str(kwargs.get("folder_name") or "").strip()
            if not folder_name and not direct_export_download:
                folder_name = self._folder_name_from_pipe(kwargs.get("pipe_obj"))
            if not folder_name and not direct_export_download:
                title_hint = str(kwargs.get("title") or "").strip()
                if not title_hint:
                    title_hint = source_path.stem.replace("_", " ").strip()
                if title_hint:
                    folder_name = title_hint

            export_root = destination_root
            if folder_name and not direct_export_download:
                from SYS.utils import display_folder_name

                export_root = destination_root / display_folder_name(folder_name)
                if create_dirs:
                    export_root.mkdir(parents=True, exist_ok=True)
                elif not export_root.is_dir():
                    raise FileNotFoundError(f"Destination directory does not exist: {export_root}")

            title = str(kwargs.get("title") or "").strip()
            if not title:
                title = source_path.stem.replace("_", " ").strip()
            base_name = sanitize_filename(title or source_path.stem)

            file_ext = source_path.suffix
            if file_ext and base_name.lower().endswith(file_ext.lower()):
                target_name = base_name
            else:
                target_name = base_name + file_ext

            target_path = source_path if direct_export_download else export_root / target_name

            if not direct_export_download:
                if target_path.exists():
                    target_path = unique_path(target_path)
                _set_status(f"copying {target_path.name}")
                _copy_with_progress(
                    source_path,
                    target_path,
                    pipeline_progress=pipeline_progress,
                    label=str(target_path.name or source_path.name or "local export"),
                )
                _copy_sidecars(source_path, target_path)
            else:
                _set_status(f"finalizing {target_path.name}")

            tags = list(kwargs.get("tags") or [])
            urls = list(kwargs.get("urls") or [])
            hash_value = str(kwargs.get("hash_value") or "").strip() or None
            if not hash_value:
                try:
                    hash_value = sha256_file(target_path)
                except Exception:
                    hash_value = None

            relationships = kwargs.get("relationships")
            try:
                if coerce_bool(kwargs.get("write_metadata"), True):
                    _set_status(f"writing metadata for {target_path.name}")
                    write_merged_sidecar(
                        target_path,
                        tags=tags,
                        urls=urls,
                        hash_value=hash_value,
                        relationships=relationships or [],
                    )
            except Exception:
                pass

            extra_updates: Dict[str, Any] = {
                "url": urls,
                "export_path": str(destination_root),
            }
            if export_root != destination_root:
                extra_updates["export_folder"] = str(export_root)
            if resolved_name:
                extra_updates["instance"] = resolved_name
            if relationships:
                extra_updates["relationships"] = relationships

            return {
                "hash": hash_value or "unknown",
                "store": "local",
                "plugin": self.name,
                "path": str(target_path),
                "tag": tags,
                "title": title or target_path.name,
                "relationships": relationships,
                "extra": extra_updates,
            }
        finally:
            _clear_status()