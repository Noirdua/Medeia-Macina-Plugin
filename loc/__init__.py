from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from API.HTTP import download_direct_file
from plugins.loc.api import LOCClient
from PluginCore.base import Plugin, SearchResult
from SYS.cli_syntax import get_free_text, parse_query
from SYS.logger import log
from SYS.utils import sanitize_filename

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
    URL_DOMAINS = ["www.loc.gov", "loc.gov"]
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

    def download(self, result: SearchResult, output_dir: Path) -> Optional[Path]:
        meta = getattr(result, "full_metadata", None)
        url = ""
        if isinstance(meta, dict):
            url = _abs_url(meta.get("download_url") or meta.get("pdf") or "")
        if not url:
            url = _abs_url(getattr(result, "path", ""))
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
        target = file_url or item_url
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
        metadata["download_url"] = file_url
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
            selection_args=["-url", target] if target.startswith(("http://", "https://")) else None,
        )
