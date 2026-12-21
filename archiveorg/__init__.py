from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from PluginCore.base import Plugin
from plugins.archiveorg._common import plugin_config_entry
from plugins.archiveorg.ia import (
    InternetArchiveOps,
    extract_identifier,
    is_details_url,
    is_download_file_url,
    list_download_files,
    maybe_show_formats_table,
)
from plugins.archiveorg.openlibrary import (
    OpenLibraryOps,
    _create_archive_session,
    _looks_like_isbn,
)

_OL_SEARCH_NAMES = {
    "openlibrary",
    "ol",
}
_OL_VIEWS = {
    "openlibrary",
    "ol",
    "book",
    "books",
    "edition",
    "editions",
    "borrowable-editions",
    "borrowable_editions",
    "work",
}


class ArchiveOrg(OpenLibraryOps, InternetArchiveOps, Plugin):
    PLUGIN_NAME = "archiveorg"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Internet Archive and Open Library search, borrow, and download."
    PLUGIN_ALIASES = (
        "archive.org",
        "openlibrary",
        "internetarchive",
        "ia",
    )
    URL = (
        "archive.org",
        "openlibrary.org",
    )
    URL_DOMAINS = URL
    SUPPORTED_CMDLETS = frozenset({"add-file", "download-file", "search-file"})
    TABLE_AUTO_STAGES = {
        "openlibrary.edition": ["download-file"],
        "internetarchive": ["download-file"],
        "internetarchive.folder": ["download-file"],
        "internetarchive.format": ["download-file"],
        "internetarchive.formats": ["download-file"],
    }
    QUERY_ARG_CHOICES = {
        "book": (),
        "author": (),
        "quality": ["high", "medium", "low"],
        "language": [
            "english",
            "spanish",
            "french",
            "german",
            "italian",
            "portuguese",
            "polish",
            "russian",
            "chinese",
            "japanese",
        ],
    }
    INLINE_QUERY_FIELD_CHOICES = QUERY_ARG_CHOICES

    _QUERY_DELIMITERS_RE = re.compile(r"[;,]")
    _QUERY_SEGMENT_RE = re.compile(r"(?=\b\w+\s*:)")

    @property
    def label(self) -> str:
        return "Archive.org"

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        Plugin.__init__(self, config)
        conf = plugin_config_entry(self.config)
        self._session = _create_archive_session()
        self._access_key = conf.get("access_key")
        self._secret_key = conf.get("secret_key")
        self._collection = conf.get("collection") or conf.get("default_collection")
        self._mediatype = conf.get("mediatype") or conf.get("default_mediatype")
        self.requested_name = str(getattr(self, "name", "") or self.PLUGIN_NAME).strip().lower()

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": "email",
                "label": "Archive.org Email",
                "default": "",
            },
            {
                "key": "password",
                "label": "Archive.org Password",
                "default": "",
                "secret": True,
            },
            {
                "key": "quality",
                "label": "OpenLibrary Image Quality",
                "default": "medium",
                "choices": ["high", "medium", "low"],
            },
            {
                "key": "preferred_language",
                "label": "OpenLibrary Preferred Edition Language",
                "default": "English",
                "choices": [
                    "English",
                    "Spanish",
                    "French",
                    "German",
                    "Italian",
                    "Portuguese",
                    "Polish",
                    "Russian",
                    "Chinese",
                    "Japanese",
                ],
            },
            {
                "key": "access_key",
                "label": "Access Key (for uploads)",
                "default": "",
                "secret": True,
            },
            {
                "key": "secret_key",
                "label": "Secret Key (for uploads)",
                "default": "",
                "secret": True,
            },
            {
                "key": "collection",
                "label": "Default Collection",
                "default": "",
            },
            {
                "key": "mediatype",
                "label": "Default Mediatype",
                "default": "",
            },
        ]

    def extract_query_arguments(self, query: str) -> Tuple[str, Dict[str, Any]]:
        cleaned = str(query or "").strip()
        if not cleaned:
            return "", {}

        segments: List[str] = []
        for chunk in self._QUERY_DELIMITERS_RE.split(cleaned):
            chunk = chunk.strip()
            if not chunk:
                continue
            if ":" in chunk:
                for sub in self._QUERY_SEGMENT_RE.split(chunk):
                    part = sub.strip()
                    if part:
                        segments.append(part)
            else:
                segments.append(chunk)

        parsed_args: Dict[str, Any] = {}
        free_text: List[str] = []
        for segment in segments:
            sep_index = segment.find(":")
            if sep_index < 0:
                sep_index = segment.find("=")
            if sep_index <= 0:
                free_text.append(segment)
                continue
            key = segment[:sep_index].strip().lower()
            value = segment[sep_index + 1:].strip().strip('"').strip("'")
            if not key or not value:
                free_text.append(segment)
                continue
            if key in {"author", "authors"}:
                parsed_args["author"] = value
            elif key in self.QUERY_ARG_CHOICES:
                parsed_args[key] = value
            else:
                free_text.append(segment)

        normalized = " ".join(part for part in free_text if part).strip()
        if not normalized:
            book = str(parsed_args.get("book") or "").strip()
            author = str(parsed_args.get("author") or "").strip()
            if book and author:
                normalized = f"{book} {author}"
            else:
                normalized = book or author
        return normalized, parsed_args

    @staticmethod
    def _strip_ol_prefix(query: str) -> str:
        text = str(query or "").strip()
        low = text.lower()
        for prefix in ("openlibrary:", "ol:", "book:", "author:", "authors:"):
            if low.startswith(prefix):
                return text[len(prefix):].strip().strip('"').strip("'")
        return text

    def _requested_plugin_name(self) -> str:
        return str(getattr(self, "requested_name", "") or self.name or "").strip().lower()

    def _use_openlibrary_search(
        self,
        query: str,
        filters: Optional[Dict[str, Any]] = None,
    ) -> bool:
        requested = self._requested_plugin_name()
        if requested in _OL_SEARCH_NAMES:
            return True
        filters = filters or {}
        if str(filters.get("book") or "").strip():
            return True
        if str(filters.get("author") or filters.get("authors") or "").strip():
            return True
        view = str(filters.get("view") or filters.get("source") or "").strip().lower()
        if view in _OL_VIEWS:
            return True
        q = str(query or "").strip()
        low = q.lower()
        if low.startswith("openlibrary:") or low.startswith("ol:") or low.startswith("book:"):
            return True
        if low.startswith("author:") or low.startswith("authors:"):
            return True
        if _looks_like_isbn(q):
            return True
        if "openlibrary.org" in low:
            return True
        return False

    @staticmethod
    def _is_openlibrary_url(url: str) -> bool:
        raw = str(url or "").strip()
        if not raw:
            return False
        try:
            parsed = urlparse(raw)
            host = (parsed.hostname or "").strip().lower()
            path = (parsed.path or "").strip().lower()
        except Exception:
            return False
        if host.startswith("www."):
            host = host[4:]
        if host == "openlibrary.org" or host.endswith(".openlibrary.org"):
            return True
        if host == "archive.org" or host.endswith(".archive.org"):
            return (
                path.startswith("/borrow/")
                or path.startswith("/stream/")
                or path.startswith("/services/loans/")
                or "/services/loans/" in path
            )
        return False

    def get_table_type(self, query: str, filters: Optional[Dict[str, Any]] = None) -> str:
        if self._use_openlibrary_search(query, filters):
            return OpenLibraryOps.get_table_type(self, query, filters)
        return InternetArchiveOps.get_table_type(self, query, filters)

    def validate(self) -> bool:
        return True

    def test_connection(
        self,
        *,
        instance: Optional[str] = None,
        values: Optional[Dict[str, Any]] = None,
        timeout: float = 10.0,
    ) -> Dict[str, Any]:
        _ = instance
        conf = dict(plugin_config_entry(self.config or {}) or {})
        if isinstance(values, dict):
            vmap = {str(k or "").strip().lower(): v for k, v in values.items()}
            if str(vmap.get("email") or "").strip():
                conf["email"] = str(vmap.get("email") or "").strip()
            if str(vmap.get("password") or "").strip():
                conf["password"] = str(vmap.get("password") or "").strip()
        email = str(conf.get("email") or conf.get("username") or conf.get("user") or "").strip()
        password = str(conf.get("password") or "").strip()
        if bool(email) != bool(password):
            return {
                "ok": False,
                "plugin": "archiveorg",
                "status": "invalid",
                "detail": "Set both Archive.org email and password for login, or leave both blank for public access.",
            }
        try:
            session = _create_archive_session()
            response = session.get("https://archive.org/metadata/nasa", timeout=timeout)
            if response.status_code != 200:
                return {
                    "ok": False,
                    "plugin": "archiveorg",
                    "status": "error",
                    "detail": f"Archive.org returned HTTP {response.status_code}.",
                }
            try:
                payload = response.json()
            except Exception:
                payload = {}
            if not isinstance(payload, dict):
                payload = {}
        except Exception as exc:
            return {
                "ok": False,
                "plugin": "archiveorg",
                "status": "error",
                "detail": f"Archive.org connection failed: {exc}",
            }
        if email and password:
            try:
                logged = self._archive_login(email, password)
                try:
                    logged_ok = bool(self._archive_logged_in(logged))
                except Exception:
                    logged_ok = True
                if not logged_ok:
                    raise RuntimeError("login cookie was not accepted")
            except Exception as exc:
                return {
                    "ok": False,
                    "plugin": "archiveorg",
                    "status": "error",
                    "detail": f"Archive.org reachable, but login failed: {exc}",
                    "reachable": True,
                    "authenticated": False,
                }
            return {
                "ok": True,
                "plugin": "archiveorg",
                "status": "ok",
                "detail": f"Archive.org reachable and signed in as {email}.",
                "reachable": True,
                "authenticated": True,
                "email": email,
            }
        return {
            "ok": True,
            "plugin": "archiveorg",
            "status": "ok",
            "detail": "Archive.org reachable (public access; no login configured).",
            "reachable": True,
            "authenticated": False,
        }

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> List[Any]:
        filters = dict(filters or {})
        raw_query = str(query or "").strip()
        book = str(filters.get("book") or "").strip()
        author = str(filters.get("author") or filters.get("authors") or "").strip()
        if author:
            filters["author"] = author
        if book and (not raw_query or raw_query == "*"):
            raw_query = book
        elif author and (not raw_query or raw_query == "*"):
            raw_query = author
        if self._use_openlibrary_search(raw_query, filters):
            if str(filters.get("view") or "").strip().lower() not in _OL_VIEWS:
                filters["view"] = "openlibrary"
            ol_query = book or author or self._strip_ol_prefix(raw_query)
            return OpenLibraryOps.search(
                self,
                ol_query,
                limit,
                filters,
                **kwargs,
            )
        return InternetArchiveOps.search(self, raw_query, limit, filters, **kwargs)

    def _probe_openlibrary_edition(self, session: Any, edition_id: str, raw_url: str) -> Dict[str, Any]:
        from plugins.archiveorg.openlibrary import (
            _check_lendable,
            _extract_archive_candidates,
            _resolve_archive_id,
        )

        def _join(value: Any) -> str:
            if isinstance(value, (list, tuple)):
                return ", ".join(str(item).strip() for item in value if str(item or "").strip())
            return str(value or "").strip()

        try:
            response = session.get(
                f"https://openlibrary.org/books/{edition_id}.json",
                timeout=12,
            )
            if response.status_code == 404:
                return {
                    "ok": True,
                    "plugin": self.name,
                    "title": edition_id,
                    "extractor": "Open Library",
                    "uploader": "",
                    "duration": 0,
                    "url": raw_url,
                    "playlist": False,
                    "entries": 0,
                    "formats": [],
                    "fields": [{"label": "Open Library", "value": edition_id}],
                    "warning": f"Open Library edition {edition_id} was not found.",
                }
            response.raise_for_status()
            data = response.json() if hasattr(response, "json") else {}
        except Exception as exc:
            return {
                "ok": True,
                "plugin": self.name,
                "title": edition_id,
                "extractor": "Open Library",
                "uploader": "",
                "duration": 0,
                "url": raw_url,
                "playlist": False,
                "entries": 0,
                "formats": [],
                "fields": [{"label": "Open Library", "value": edition_id}],
                "warning": f"Open Library metadata lookup failed: {exc}",
            }
        if not isinstance(data, dict):
            data = {}

        author_refs: List[str] = []
        for author in data.get("authors") or []:
            if isinstance(author, dict):
                key = str(author.get("key") or "").strip()
                if key:
                    author_refs.append(key)
                elif author.get("name"):
                    author_refs.append(str(author.get("name")))
            elif author:
                author_refs.append(str(author))
        author_names: List[str] = []
        for ref in author_refs[:3]:
            if ref.startswith("/authors/"):
                try:
                    author_resp = session.get(f"https://openlibrary.org{ref}.json", timeout=8)
                    if author_resp.status_code == 200:
                        author_data = author_resp.json() if hasattr(author_resp, "json") else {}
                        if isinstance(author_data, dict) and author_data.get("name"):
                            author_names.append(str(author_data.get("name")))
                except Exception:
                    continue
            else:
                author_names.append(ref)
        if not author_names:
            author_names = author_refs[:3]
        author_display = ", ".join(dict.fromkeys(author_names))

        archive_id = ""
        candidates = _extract_archive_candidates(data)
        if candidates:
            archive_id = candidates[0]
        else:
            try:
                archive_id = _resolve_archive_id(session, edition_id, [])
            except Exception:
                archive_id = ""
        lendable = False
        lend_status = ""
        try:
            lendable, lend_status = _check_lendable(session, edition_id)
        except Exception:
            lendable, lend_status = False, ""

        fields: List[Dict[str, str]] = []

        def _add_field(label: str, value: Any) -> None:
            text = value if isinstance(value, str) else _join(value)
            if text:
                fields.append({"label": label, "value": text})

        language_codes: List[str] = []
        for language in data.get("languages") or []:
            if isinstance(language, dict):
                code = str(language.get("key") or "").rsplit("/", 1)[-1]
                if code:
                    language_codes.append(code)
            elif language:
                language_codes.append(str(language))
        works_keys = [
            str(work.get("key"))
            for work in (data.get("works") or [])
            if isinstance(work, dict) and work.get("key")
        ]
        subjects = data.get("subjects")
        if isinstance(subjects, list):
            subjects = subjects[:10]

        _add_field("Open Library", edition_id)
        _add_field("Author", author_display)
        _add_field("Published", data.get("publish_date"))
        _add_field("Publisher", data.get("publishers") or data.get("publisher"))
        _add_field("Pages", data.get("number_of_pages"))
        _add_field("Language", language_codes)
        _add_field("ISBN-10", data.get("isbn_10"))
        _add_field("ISBN-13", data.get("isbn_13"))
        _add_field("Physical format", data.get("physical_format"))
        _add_field("Lending", "Borrowable" if lendable else (lend_status or "Not lendable"))
        if archive_id:
            _add_field("Archive ID", archive_id)
        _add_field("Works", works_keys)
        _add_field("Subjects", subjects)

        base: Optional[Dict[str, Any]] = None
        if archive_id:
            try:
                base = InternetArchiveOps.probe_url(self, f"https://archive.org/details/{archive_id}")
            except Exception:
                base = None
        formats = list(base.get("formats") or []) if isinstance(base, dict) else []
        extra_fields: List[Dict[str, Any]] = []
        if isinstance(base, dict):
            present = {str(field.get("label") or "").lower() for field in fields}
            for field in base.get("fields") or []:
                if isinstance(field, dict) and str(field.get("label") or "").lower() not in present:
                    extra_fields.append(field)
        warnings: List[str] = []
        borrowable = bool(lendable or (isinstance(base, dict) and base.get("borrowable")))
        if borrowable:
            warnings.append("Borrowable item: use an Archive.org/OpenLibrary login in Medeia to borrow and download.")
        if isinstance(base, dict) and base.get("warning"):
            base_warning = str(base.get("warning") or "").strip()
            skip_base_warning = borrowable and base_warning.lower().startswith("borrowable item")
            if base_warning and not skip_base_warning and base_warning not in warnings:
                warnings.append(base_warning)
        if not archive_id:
            warnings.append("No Archive.org copy identifier was found for this Open Library edition.")
        elif not formats and borrowable:
            warnings.append("No freely downloadable files are available; use the Borrow row to access this item.")
        elif not formats:
            warnings.append("Archive.org item has no downloadable files listed.")

        title = _join(data.get("title")) or edition_id
        subtitle = _join(data.get("subtitle"))
        if subtitle and subtitle.lower() not in title.lower():
            title = f"{title}: {subtitle}"
        read_url = ""
        borrow_url = ""
        if archive_id:
            read_url = f"https://archive.org/details/{archive_id}"
            borrow_url = f"https://archive.org/borrow/{archive_id}"
        elif isinstance(base, dict):
            read_url = str(base.get("read_url") or base.get("url") or "")
            borrow_url = str(base.get("borrow_url") or "")
        editions_list: List[Dict[str, Any]] = []
        try:
            from concurrent import futures as _futures
            from plugins.archiveorg.openlibrary import _LANGUAGE_CODE_TO_NAME, _fetch_work_editions

            raw_editions: Dict[str, Dict[str, Any]] = {}
            if works_keys:
                for entry in _fetch_work_editions(session, works_keys[0], limit=100):
                    eid = str(entry.get("edition_id") or "").strip()
                    if not eid:
                        continue
                    raw = entry.get("raw") if isinstance(entry.get("raw"), dict) else {}
                    raw_editions[eid] = {
                        "edition_id": eid,
                        "raw": raw,
                        "language_codes": list(entry.get("language_codes") or []),
                        "archive_candidates": list(entry.get("archive_candidates") or []),
                    }
            if edition_id and edition_id not in raw_editions:
                raw_editions[edition_id] = {
                    "edition_id": edition_id,
                    "raw": dict(data),
                    "language_codes": list(language_codes),
                    "archive_candidates": [archive_id] if archive_id else [],
                }

            def _archive_collections(book_id: str) -> set[str]:
                try:
                    meta_resp = session.get(
                        f"https://archive.org/metadata/{book_id}",
                        timeout=5,
                    )
                    if meta_resp.status_code != 200:
                        return set()
                    payload_meta = (meta_resp.json() or {}).get("metadata") or {}
                    collections = payload_meta.get("collection") or []
                    if isinstance(collections, str):
                        collections = [collections]
                    return {str(item).strip().lower() for item in collections if str(item or "").strip()}
                except Exception:
                    return set()

            candidate_entries = [
                item for item in raw_editions.values()
                if item.get("archive_candidates") or item.get("edition_id") == edition_id
            ]
            archive_id_to_collections: Dict[str, set[str]] = {}
            ids_to_fetch = list({
                str(item["archive_candidates"][0])
                for item in candidate_entries
                if item.get("archive_candidates")
            })
            if ids_to_fetch:
                with _futures.ThreadPoolExecutor(max_workers=min(8, len(ids_to_fetch))) as executor:
                    for book_id, collections in zip(
                        ids_to_fetch,
                        executor.map(_archive_collections, ids_to_fetch),
                    ):
                        archive_id_to_collections[book_id] = collections

            for item in candidate_entries:
                eid = str(item.get("edition_id") or "").strip()
                if not eid:
                    continue
                raw = item.get("raw") if isinstance(item.get("raw"), dict) else {}
                candidates = item.get("archive_candidates") or []
                edition_archive_id = str(candidates[0]).strip() if candidates else ""
                collections = archive_id_to_collections.get(edition_archive_id, set())
                edition_borrowable = bool(collections & {"inlibrary", "lendinglibrary"}) or any(
                    "lending" in value for value in collections
                )
                if edition_borrowable:
                    status_text = "Borrowable"
                elif "printdisabled" in collections:
                    status_text = "Print disabled only"
                elif collections:
                    status_text = "Archive copy"
                else:
                    status_text = "Unknown"
                raw_languages = item.get("language_codes") or []
                language_names = [
                    _LANGUAGE_CODE_TO_NAME.get(str(code).lower(), str(code))
                    for code in raw_languages
                    if str(code or "").strip()
                ]
                edition_title = _join(raw.get("title")) or (title if eid == edition_id else "")
                editions_list.append({
                    "edition_id": eid,
                    "title": edition_title or eid,
                    "publish_date": _join(raw.get("publish_date")),
                    "publishers": _join(raw.get("publishers") or raw.get("publisher")),
                    "languages": ", ".join(dict.fromkeys(language_names)),
                    "isbn_10": _join(raw.get("isbn_10")),
                    "isbn_13": _join(raw.get("isbn_13")),
                    "archive_id": edition_archive_id,
                    "borrowable": edition_borrowable,
                    "status": status_text,
                    "current": eid == edition_id,
                    "url": f"https://openlibrary.org/books/{eid}",
                    "read_url": f"https://archive.org/details/{edition_archive_id}" if edition_archive_id else "",
                    "borrow_url": f"https://archive.org/borrow/{edition_archive_id}" if edition_archive_id else "",
                })
            editions_list.sort(key=lambda item: (
                0 if item.get("borrowable") else 1,
                0 if item.get("current") else 1,
                str(item.get("publish_date") or ""),
            ))
            editions_list = editions_list[:30]
        except Exception:
            editions_list = []

        options = list(base.get("options") or []) if isinstance(base, dict) and borrowable else []
        if borrowable and not options:
            default_quality = "medium"
            try:
                cfg = self.config if isinstance(self.config, dict) else {}
                plugin_cfg = cfg.get("plugin") if isinstance(cfg.get("plugin"), dict) else {}
                entry = plugin_cfg.get("archiveorg") if isinstance(plugin_cfg.get("archiveorg"), dict) else {}
                configured = str(entry.get("quality") or "").strip().lower()
                if configured in {"high", "medium", "low"}:
                    default_quality = configured
            except Exception:
                default_quality = "medium"
            options = [{
                "key": "quality",
                "label": "Image quality",
                "type": "select",
                "choices": ["high", "medium", "low"],
                "default": default_quality,
            }]
        return {
            "ok": True,
            "plugin": self.name,
            "title": title,
            "extractor": "Open Library",
            "uploader": author_display,
            "duration": 0,
            "url": raw_url,
            "read_url": read_url,
            "borrow_url": borrow_url,
            "playlist": False,
            "entries": 0,
            "formats": formats,
            "fields": fields + extra_fields,
            "options": options,
            "editions": editions_list,
            "borrowable": borrowable,
            "media_type": "book",
            "warning": " ".join(warnings),
        }

    def _probe_openlibrary_work(self, session: Any, work_id: str, raw_url: str) -> Dict[str, Any]:
        from plugins.archiveorg.openlibrary import _fetch_work_editions

        try:
            response = session.get(f"https://openlibrary.org/works/{work_id}.json", timeout=12)
            response.raise_for_status()
            data = response.json() if hasattr(response, "json") else {}
        except Exception as exc:
            return {
                "ok": True,
                "plugin": self.name,
                "title": work_id,
                "extractor": "Open Library",
                "uploader": "",
                "duration": 0,
                "url": raw_url,
                "playlist": False,
                "entries": 0,
                "formats": [],
                "fields": [{"label": "Open Library Work", "value": work_id}],
                "warning": f"Open Library work lookup failed: {exc}",
            }
        editions = _fetch_work_editions(session, f"/works/{work_id}", limit=50)
        chosen = next((entry for entry in editions if entry.get("archive_candidates")), editions[0] if editions else None)
        if chosen:
            result = self._probe_openlibrary_edition(session, str(chosen.get("edition_id") or ""), raw_url)
            if isinstance(result, dict):
                result["fields"] = [
                    {"label": "Open Library Work", "value": work_id},
                    *(result.get("fields") or []),
                ]
                return result
        title = str((data or {}).get("title") or work_id) if isinstance(data, dict) else work_id
        fields = [{"label": "Open Library Work", "value": work_id}]
        if isinstance(data, dict):
            if data.get("subjects"):
                fields.append({"label": "Subjects", "value": _join(data.get("subjects"))})
        return {
            "ok": True,
            "plugin": self.name,
            "title": title,
            "extractor": "Open Library",
            "uploader": "",
            "duration": 0,
            "url": raw_url,
            "playlist": False,
            "entries": 0,
            "formats": [],
            "fields": fields,
            "warning": "No borrowable or downloadable Open Library edition was found for this work.",
        }

    def probe_url(self, url: str) -> Optional[Dict[str, Any]]:
        raw = str(url or "").strip()
        if not raw:
            return None
        try:
            parsed = urlparse(raw)
            host = (parsed.hostname or "").lower()
            low_path = (parsed.path or "").lower()
            parts = [part for part in (parsed.path or "").split("/") if part]
        except Exception:
            host = ""
            low_path = ""
            parts = []
        borrowish = (
            low_path.startswith("/borrow/")
            or low_path.startswith("/stream/")
            or low_path.startswith("/services/loans/")
            or "/services/loans/" in low_path
        )
        if self._is_openlibrary_url(raw) or host.endswith("openlibrary.org"):
            from plugins.archiveorg.openlibrary import edition_id_from_url

            edition_id = edition_id_from_url(raw)
            if not edition_id and len(parts) >= 2 and parts[0].lower() in {"books", "borrow"}:
                edition_id = parts[1]
            work_id = parts[1] if len(parts) >= 2 and parts[0].lower() == "works" else ""
            session = _create_archive_session()
            try:
                if edition_id:
                    return self._probe_openlibrary_edition(session, edition_id, raw)
                if work_id:
                    return self._probe_openlibrary_work(session, work_id, raw)
            finally:
                try:
                    session.close()
                except Exception:
                    pass
        if borrowish or self._is_openlibrary_url(raw):
            try:
                from plugins.archiveorg.openlibrary import _archive_id_from_url

                archive_id = _archive_id_from_url(raw)
            except Exception:
                archive_id = ""
            if archive_id:
                data = InternetArchiveOps.probe_url(self, f"https://archive.org/details/{archive_id}")
                if isinstance(data, dict):
                    data["url"] = raw
                    data["borrowable"] = True
                    warning = str(data.get("warning") or "").strip()
                    borrow_note = "Borrowable item: use an Archive.org/OpenLibrary login in Medeia to borrow and download."
                    data["warning"] = f"{warning} {borrow_note}".strip() if warning else borrow_note
                    return data
        return InternetArchiveOps.probe_url(self, raw)

    def download(
        self,
        result: Any,
        output_dir: Path,
        progress_callback: Optional[Callable[[str, int, Optional[int], str], None]] = None,
    ) -> Optional[Path]:
        table = str(getattr(result, "table", "") or "").strip().lower()
        if table.startswith("openlibrary"):
            return OpenLibraryOps.download(self, result, output_dir, progress_callback)
        path = str(getattr(result, "path", "") or "").strip()
        if self._is_openlibrary_url(path) or self._should_delegate_borrow(path):
            return OpenLibraryOps.download(self, result, output_dir, progress_callback)
        return InternetArchiveOps.download(self, result, output_dir)

    def _archive_quality_override_from_parsed(self, parsed: Any) -> Optional[int]:
        from plugins.archiveorg.openlibrary import _QUALITY_TO_ARCHIVE_SCALE

        query = ""
        if isinstance(parsed, dict):
            query = str(parsed.get("query") or "")
        for raw_token in re.split(r"[,;]", query):
            token = raw_token.strip()
            if not token or ":" not in token:
                continue
            key, _sep, value = token.partition(":")
            key = key.strip().lower()
            value = value.strip().lower()
            if key == "quality":
                mapped = _QUALITY_TO_ARCHIVE_SCALE.get(value)
                if isinstance(mapped, int) and mapped > 0:
                    return mapped
                if value.isdigit() and int(value) > 0:
                    return int(value)
            elif key == "scale" and value.isdigit() and int(value) > 0:
                return int(value)
        return None

    def download_url(
        self,
        url: str,
        output_dir: Path,
        progress_callback: Optional[Callable[[str, int, Optional[int], str], None]] = None,
        *,
        parsed: Optional[Dict[str, Any]] = None,
        args: Optional[list] = None,
        progress: Optional[Any] = None,
        quiet_mode: bool = False,
        context_items: Optional[list] = None,
    ) -> Optional[Any]:
        _ = args, quiet_mode, context_items
        raw = str(url or "").strip()
        if progress_callback is None and progress is not None:
            try:
                from plugins.archiveorg.openlibrary import _build_pipeline_progress_callback

                label = extract_identifier(raw) or "archive.org"
                progress_callback = _build_pipeline_progress_callback(progress, label)
            except Exception:
                progress_callback = None
        scale_override = self._archive_quality_override_from_parsed(parsed)
        self._archive_scale_override = scale_override
        try:
            if self._is_openlibrary_url(raw) or self._should_delegate_borrow(raw):
                return OpenLibraryOps.download_url(self, raw, output_dir, progress_callback)
            return InternetArchiveOps.download_url(self, raw, output_dir)
        finally:
            self._archive_scale_override = None


OpenLibrary = ArchiveOrg
InternetArchive = ArchiveOrg

__all__ = [
    "ArchiveOrg",
    "OpenLibrary",
    "InternetArchive",
    "extract_identifier",
    "is_details_url",
    "is_download_file_url",
    "list_download_files",
    "maybe_show_formats_table",
]
