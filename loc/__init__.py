from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from API.HTTP import download_direct_file
from plugins.loc.api import LOCClient
from PluginCore.base import Plugin, SearchResult
from SYS.cli_syntax import get_free_text, parse_query
from SYS.logger import log
from SYS.utils import format_bytes, sanitize_filename

_COLLECTION_ALIASES = {
    "chroniclingamerica": "chronicling-america",
    "chronicling-america": "chronicling-america",
    "chronicling_america": "chronicling-america",
    "newspapers": "chronicling-america",
    "newspaper": "chronicling-america",
    "catalog": "",
    "loc": "",
    "all": "",
}
_API_PARAMS = {"fa", "dates", "sb", "st", "op", "or"}
_INTERNAL_FIELDS = {"instance", "all", "plugin", "view", "limit", "q", "collection"}
_FILE_SUFFIXES = {
    ".pdf", ".jpg", ".jpeg", ".jp2", ".tif", ".tiff", ".png", ".gif",
    ".mp3", ".mp4", ".zip", ".txt",
}


def _abs_url(value: Any) -> str:
    text = str(value or "").strip()
    if text.startswith("//"):
        return "https:" + text
    return text


def _joined(value: Any) -> str:
    if isinstance(value, list):
        return ", ".join(str(part).strip() for part in value if str(part or "").strip())
    return str(value or "").strip()


def _file_url(item: Dict[str, Any]) -> str:
    resources = item.get("resources")
    if not isinstance(resources, list):
        return ""
    for resource in resources:
        if not isinstance(resource, dict):
            continue
        for key in ("pdf", "mp3", "audio", "video", "download"):
            url = _abs_url(resource.get(key))
            if url.startswith(("http://", "https://")):
                return url
    return ""


def _is_direct_file_url(url: str) -> bool:
    path = str(urlparse(str(url or "")).path or "").lower()
    return any(path.endswith(suffix) for suffix in _FILE_SUFFIXES)


def _item_page_url(item: Any, fallback: str = "") -> str:
    metas: List[Dict[str, Any]] = []
    if isinstance(item, dict):
        metas.append(item)
        for key in ("full_metadata", "metadata", "extra"):
            nested = item.get(key)
            if isinstance(nested, dict):
                metas.append(nested)
    else:
        for key in ("full_metadata", "metadata", "extra"):
            nested = getattr(item, key, None)
            if isinstance(nested, dict):
                metas.append(nested)
    for meta in metas:
        for key in ("item_url", "id", "url", "path"):
            candidate = _abs_url(meta.get(key))
            if "/item/" in candidate or "/resource/" in candidate:
                return candidate
    for candidate in (
        fallback,
        getattr(item, "url", None) if not isinstance(item, dict) else item.get("url"),
        getattr(item, "path", None) if not isinstance(item, dict) else item.get("path"),
    ):
        text = _abs_url(candidate)
        if "/item/" in text or "/resource/" in text:
            return text
    return ""


def _format_label(mime: str, url: str) -> str:
    text = str(mime or "").split(";", 1)[0].strip().lower()
    path = str(urlparse(url).path or "").lower()
    if text == "application/pdf" or path.endswith(".pdf"):
        return "PDF"
    if text == "image/jp2" or path.endswith(".jp2"):
        return "JP2"
    if text in {"image/jpeg", "image/jpg"} or path.endswith((".jpg", ".jpeg")):
        return "JPEG"
    if text == "image/tiff" or path.endswith((".tif", ".tiff")):
        return "TIFF"
    if text.startswith("audio/") or path.endswith(".mp3"):
        return "Audio"
    if text.startswith("video/") or path.endswith(".mp4"):
        return "Video"
    suffix = Path(path).suffix.lstrip(".").upper()
    return suffix or "File"


def _keep_variant(variant: Dict[str, Any]) -> bool:
    url = _abs_url(variant.get("url")).lower()
    if not url.startswith(("http://", "https://")):
        return False
    if "pct:" in url and "pct:100" not in url:
        return False
    return True


def _download_options(payload: Dict[str, Any], *, title: str = "") -> List[Dict[str, Any]]:
    resources = payload.get("resources") if isinstance(payload, dict) else None
    if not isinstance(resources, list):
        return []
    options: List[Dict[str, Any]] = []
    seen: set[str] = set()

    def _add(url: str, fmt: str, name: str, size: Any = None, page: str = "") -> None:
        target = _abs_url(url)
        if not target.startswith(("http://", "https://")) or target in seen:
            return
        seen.add(target)
        size_text = ""
        try:
            if size not in (None, ""):
                size_text = format_bytes(int(size))
        except (TypeError, ValueError):
            size_text = ""
        options.append({
            "url": target,
            "format": fmt,
            "name": name or Path(urlparse(target).path).name or fmt,
            "size": size_text,
            "page": page,
        })

    for resource in resources:
        if not isinstance(resource, dict):
            continue
        pdf = _abs_url(resource.get("pdf"))
        if pdf:
            pdf_name = Path(urlparse(pdf).path).name or "download.pdf"
            if title:
                pdf_name = f"{sanitize_filename(title)}.pdf"
            _add(pdf, "PDF", pdf_name)
        files = resource.get("files")
        if not isinstance(files, list):
            continue
        groups = []
        for entry in files:
            if isinstance(entry, list):
                groups.append(entry)
            elif isinstance(entry, dict):
                groups.append([entry])
        for index, group in enumerate(groups, 1):
            variants = [node for node in group if isinstance(node, dict) and _keep_variant(node)]
            page = ""
            for node in variants:
                other = str(node.get("other_name") or "").strip()
                if other:
                    page = Path(other).stem
                    break
            page = page or f"{index:04d}"
            for node in variants:
                url = _abs_url(node.get("url"))
                fmt = _format_label(str(node.get("mimetype") or ""), url)
                suffix = {
                    "PDF": "pdf",
                    "JPEG": "jpg",
                    "JP2": "jp2",
                    "TIFF": "tif",
                }.get(fmt, Path(urlparse(url).path).suffix.lstrip("."))
                name = f"{page}.{suffix}" if suffix else page
                _add(url, fmt, name, node.get("size"), page)
    return options


def _media_kind(item: Dict[str, Any]) -> str:
    formats = item.get("original_format")
    text = _joined(formats).lower()
    if "book" in text:
        return "book"
    if "newspaper" in text:
        return "newspaper"
    if "audio" in text or "sound" in text:
        return "audio"
    if "photo" in text or "image" in text:
        return "image"
    if "film" in text or "video" in text or "moving" in text:
        return "video"
    return "document"


def _collection_slug(value: Any) -> str:
    text = str(value or "").strip().lower().replace(" ", "-")
    if not text:
        return ""
    if text in _COLLECTION_ALIASES:
        return _COLLECTION_ALIASES[text]
    return text


class LOC(Plugin):
    """Library of Congress search.

    Catalog items and Chronicling America share one JSON API. The default
    query hits site search so books are not dropped by the newspaper collection.
    ``collection:chronicling-america`` still scopes to that collection.
    """

    PLUGIN_NAME = "loc"
    PLUGIN_VERSION = "1.1.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Library of Congress catalog and Chronicling America search."
    PLUGIN_ALIASES = ("libraryofcongress", "chroniclingamerica", "chronicling-america")
    SUPPORTED_CMDLETS = frozenset({"search-file", "download-file"})
    TABLE_AUTO_STAGES = {
        "loc": ["download-file"],
        "loc.format": ["download-file"],
    }
    URL_DOMAINS = ["www.loc.gov", "loc.gov", "tile.loc.gov"]
    URL = URL_DOMAINS

    @property
    def preserve_order(self) -> bool:
        return True

    def validate(self) -> bool:
        return True

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> List[SearchResult]:
        _ = kwargs
        parsed = parse_query(query or "")
        text = get_free_text(parsed).strip()
        fields = parsed.get("fields", {}) if isinstance(parsed, dict) else {}
        if not isinstance(fields, dict):
            fields = {}

        q = str(fields.get("q") or text or "").strip()
        if not q:
            return []

        extra: Dict[str, Any] = {}
        collection = ""
        for source in (filters, fields):
            if not isinstance(source, dict):
                continue
            for key, value in source.items():
                name = str(key or "").strip().lower()
                if name in _INTERNAL_FIELDS or value is None:
                    if name == "collection":
                        collection = _collection_slug(value)
                    continue
                if name in _API_PARAMS:
                    extra[name] = value
                elif name not in {"q"}:
                    q = f"{q} {name}:{value}".strip()
        if not collection and isinstance(filters, dict):
            collection = _collection_slug(filters.get("collection"))

        client = LOCClient()
        results: List[SearchResult] = []
        start = 1
        page_size = 25
        try:
            wanted = max(1, int(limit or 25))
        except (TypeError, ValueError):
            wanted = 25
        page_size = max(1, min(wanted, 50))

        try:
            while len(results) < wanted:
                payload = self._search_payload(
                    client,
                    q,
                    collection=collection,
                    start=start,
                    count=page_size,
                    extra=extra,
                )
                items = payload.get("results") if isinstance(payload, dict) else payload
                if not isinstance(items, list) or not items:
                    break
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    row = self._result_from_item(item)
                    if row is None:
                        continue
                    results.append(row)
                    if len(results) >= wanted:
                        break
                if len(items) < page_size:
                    break
                start += len(items)
        except Exception as exc:
            log(f"[loc] search failed: {exc}", file=sys.stderr)
            return results
        return results

    def selector(
        self,
        selected_items: List[Any],
        *,
        ctx: Any,
        stage_is_last: bool = True,
        **_kwargs: Any,
    ) -> bool:
        if not stage_is_last or len(selected_items or []) != 1:
            return False
        item = selected_items[0]
        page_url = _item_page_url(item)
        target = _abs_url(
            getattr(item, "url", None)
            or getattr(item, "path", None)
            or (item.get("url") if isinstance(item, dict) else "")
            or (item.get("path") if isinstance(item, dict) else "")
        )
        if _is_direct_file_url(target) or _is_direct_file_url(page_url):
            return False
        if not page_url:
            page_url = target if ("/item/" in target or "/resource/" in target) else ""
        if not page_url:
            return False
        title = str(getattr(item, "title", "") or (item.get("title") if isinstance(item, dict) else "") or "").strip()
        try:
            payload = LOCClient().fetch_json(page_url)
        except Exception as exc:
            log(f"[loc] could not list downloads for {page_url}: {exc}", file=sys.stderr)
            return True
        options = _download_options(payload, title=title)
        if not options:
            log("[loc] item has no downloadable files", file=sys.stderr)
            return True
        self._show_download_table(options, title=title or page_url, parsed={}, subject=item)
        return True

    def maybe_show_picker(
        self,
        *,
        url: str,
        item: Optional[Any] = None,
        parsed: Optional[Dict[str, Any]] = None,
        config: Optional[Dict[str, Any]] = None,
        quiet_mode: bool = False,
    ) -> Optional[int]:
        _ = config
        _ = quiet_mode
        target = _abs_url(url)
        if _is_direct_file_url(target):
            return None
        page_url = _item_page_url(item, target)
        if not page_url:
            return None
        title = ""
        try:
            title = str(getattr(item, "title", "") or (item.get("title") if isinstance(item, dict) else "") or "").strip()
        except Exception:
            title = ""
        try:
            payload = LOCClient().fetch_json(page_url)
        except Exception as exc:
            log(f"[loc] could not list downloads for {page_url}: {exc}", file=sys.stderr)
            return 1
        options = _download_options(payload, title=title)
        if not options:
            log("[loc] item has no downloadable files", file=sys.stderr)
            return 1
        return self._show_download_table(options, title=title or page_url, parsed=parsed or {}, subject=item)

    def _show_download_table(
        self,
        options: List[Dict[str, Any]],
        *,
        title: str,
        parsed: Dict[str, Any],
        subject: Any,
    ) -> int:
        from SYS.rich_display import prepare_result_table, present_selector_table
        from SYS import pipeline as pipeline_context

        base_args: List[str] = []
        out_arg = parsed.get("path")
        if out_arg:
            base_args.extend(["-path", str(out_arg)])
        table = prepare_result_table(
            f"Library of Congress: {title}",
            "loc.format",
            source_command="download-file",
            source_args=base_args,
        )
        rows: List[Dict[str, Any]] = []
        for option in options:
            direct_url = str(option.get("url") or "").strip()
            fmt = str(option.get("format") or "File")
            name = str(option.get("name") or fmt)
            row = {
                "table": "loc",
                "title": name,
                "path": direct_url,
                "url": direct_url,
                "columns": [
                    ("Format", fmt),
                    ("Name", name),
                    ("Size", option.get("size") or ""),
                    ("Page", option.get("page") or ""),
                ],
                "_selection_args": [direct_url],
                "_selection_action": ["download-file", direct_url],
                "full_metadata": dict(option),
            }
            rows.append(row)
            table.add_result(row)
        try:
            present_selector_table(pipeline_context, table, rows, subject=subject)
            setattr(table, "_rendered_by_cmdlet", True)
        except Exception:
            pass
        log("Library of Congress item: select a file with @N to download", file=sys.stderr)
        return 0

    def download_url(self, url: str, output_dir: Path, **_kwargs: Any) -> Optional[Path]:
        target = _abs_url(url)
        if not _is_direct_file_url(target):
            return None
        name = sanitize_filename(Path(urlparse(target).path).name or "download")
        return self.download(
            SearchResult(table="loc", title=name, path=target, media_kind="file"),
            Path(output_dir),
        )

    def download(self, result: SearchResult, output_dir: Path) -> Optional[Path]:
        url = _abs_url(getattr(result, "path", "") or getattr(result, "url", ""))
        if not _is_direct_file_url(url):
            log(f"[loc] download skipped: select a file from the item table ({url})", file=sys.stderr)
            return None
        if not url.startswith(("http://", "https://")):
            log(f"[loc] download skipped: no file URL for {getattr(result, 'title', '')}", file=sys.stderr)
            return None
        title = sanitize_filename(str(getattr(result, "title", "") or "").strip())
        suggested = title if title and Path(title).suffix else ""
        if suggested and not Path(suggested).suffix and url.lower().split("?", 1)[0].endswith(".pdf"):
            suggested = f"{suggested}.pdf"
        try:
            downloaded = download_direct_file(
                url,
                Path(output_dir),
                suggested_filename=suggested or None,
            )
        except Exception as exc:
            log(f"[loc] download failed: {exc}", file=sys.stderr)
            return None
        path = getattr(downloaded, "path", None)
        return Path(path) if path else None

    def _search_payload(
        self,
        client: LOCClient,
        query: str,
        *,
        collection: str,
        start: int,
        count: int,
        extra: Dict[str, Any],
    ) -> Dict[str, Any]:
        if not collection:
            return client.search(query, start=start, count=count, extra_params=extra)
        try:
            return client.search(
                query,
                collection=collection,
                start=start,
                count=count,
                extra_params=extra,
            )
        except Exception as exc:
            log(
                f"[loc] collection '{collection}' failed ({exc}); falling back to site search",
                file=sys.stderr,
            )
            return client.search(query, start=start, count=count, extra_params=extra)

    @staticmethod
    def _result_from_item(item: Dict[str, Any]) -> Optional[SearchResult]:
        title = str(item.get("title") or "").strip() or "(untitled)"
        date = str(item.get("date") or "").strip()
        item_url = _abs_url(item.get("url") or item.get("id") or "")
        file_url = _file_url(item)
        target = item_url or file_url
        if not target:
            return None
        fmt = _joined(item.get("original_format")) or _joined(item.get("online_format"))
        contributor = _joined(item.get("contributor"))
        partof = item.get("partof")
        source = ""
        if isinstance(partof, list) and partof:
            source = str(partof[-1] or "").strip()
        detail = " — ".join(part for part in (date, fmt, source) if part)
        metadata = dict(item)
        metadata["item_url"] = item_url
        metadata.pop("download_url", None)
        return SearchResult(
            table="loc",
            title=title,
            path=target,
            detail=detail,
            annotations=[part for part in (date, fmt) if part],
            media_kind=_media_kind(item),
            columns=[
                ("Title", title),
                ("Date", date),
                ("Format", fmt),
                ("Contributor", contributor),
            ],
            full_metadata=metadata,
        )
