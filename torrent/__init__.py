from __future__ import annotations

import logging
import re
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote


from API.HTTP import PageResponse, PageSession, get_page_session
from PluginCore.base import Plugin, SearchResult
from SYS.logger import debug, log
from SYS.utils import sanitize_filename, unique_path
try:  # Preferred HTML parser
    from lxml import html as lxml_html
except Exception:  # pragma: no cover - optional
    lxml_html = None  # type: ignore

logger = logging.getLogger(__name__)


@dataclass
class TorrentInfo:
    name: str
    url: str
    seeders: int
    leechers: int
    size: str
    source: str
    category: Optional[str] = None
    uploader: Optional[str] = None
    magnet: Optional[str] = None
    torrent_id: Optional[str] = None


@dataclass
class SearchParams:
    name: str
    category: Optional[str] = None
    order_column: Optional[str] = None
    order_ascending: bool = False


_MAGNET_RE = re.compile(r"^magnet", re.IGNORECASE)
_DEFAULT_TRACKERS = (
    "udp://tracker.opentrackr.org:1337/announce",
    "udp://open.stealth.si:80/announce",
    "udp://tracker.torrent.eu.org:451/announce",
    "udp://exodus.desync.com:6969/announce",
    "udp://open.demonii.com:1337/announce",
)


class Scraper:
    def __init__(self, name: str, base_url: str, timeout: float = 10.0) -> None:
        self.name = name
        self.base = base_url.rstrip("/")
        self.timeout = timeout
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36"
            )
        }
        self.params: Optional[SearchParams] = None

    def accepts_category(self, category: Optional[str]) -> bool:
        return not category

    def find(self, params: SearchParams, pages: int = 1) -> List[TorrentInfo]:
        self.params = params
        results: List[TorrentInfo] = []
        for page in range(1, max(1, pages) + 1):
            try:
                results.extend(self._get_page(page))
            except Exception as exc:
                debug(f"[{self.name}] page fetch failed: {exc}")
        return results

    def _get_page(self, page: int) -> List[TorrentInfo]:
        url, payload = self._request_data(page)
        try:
            resp = get_page_session().get(
                url,
                params=payload,
                headers=self.headers,
                timeout=self.timeout,
            )
            resp.raise_for_status()
            return self._parse_search(resp)
        except Exception:
            return []

    def _request_data(self, page: int) -> tuple[str, Dict[str, Any]]:
        return self.base, {}

    def _parse_search(self, response: PageResponse) -> List[TorrentInfo]:  # pragma: no cover - interface
        raise NotImplementedError

    def _parse_detail(self, url: str) -> Optional[str]:  # optional override
        try:
            resp = get_page_session().get(url, headers=self.headers, timeout=self.timeout)
            resp.raise_for_status()
            return self._parse_detail_response(resp)
        except Exception:
            return None

    def _parse_detail_response(self, response: PageResponse) -> Optional[str]:  # pragma: no cover - interface
        return None

    @staticmethod
    def _int_from_text(value: Any) -> int:
        try:
            return int(str(value).strip().replace(",", ""))
        except Exception:
            return 0


class NyaaScraper(Scraper):
    def __init__(self) -> None:
        super().__init__("nyaa.si", "https://nyaa.si")

    def accepts_category(self, category: Optional[str]) -> bool:
        return not category or category == "anime"

    def _request_data(self, page: int) -> tuple[str, Dict[str, Any]]:
        params = self.params or SearchParams(name="")
        payload = {
            "p": page,
            "q": params.name,
            "c": params.category or "0_0",
            "f": "0",
        }
        if params.order_column:
            payload["s"] = params.order_column
            payload["o"] = "asc" if params.order_ascending else "desc"
        return f"{self.base}/", payload

    def _parse_search(self, response: PageResponse) -> List[TorrentInfo]:
        if lxml_html is None:
            return []
        doc = lxml_html.fromstring(response.text)
        rows = doc.xpath("//table//tbody/tr")
        results: List[TorrentInfo] = []
        for row in rows:
            cells = row.xpath("./td")
            if len(cells) < 7:
                continue
            category_cell, name_cell, links_cell, size_cell, _, seed_cell, leech_cell, *_ = cells

            name_links = name_cell.xpath("./a")
            name_tag = name_links[1] if len(name_links) > 1 else (name_links[0] if name_links else None)
            if name_tag is None:
                continue

            name = name_tag.get("title") or (name_tag.text_content() or "").strip()
            url = name_tag.get("href") or ""

            magnet_link = None
            magnet_candidates = links_cell.xpath('.//a[starts-with(@href,"magnet:")]/@href')
            if magnet_candidates:
                magnet_link = magnet_candidates[0]

            category_title = None
            cat_titles = category_cell.xpath(".//a/@title")
            if cat_titles:
                category_title = cat_titles[0]

            results.append(
                TorrentInfo(
                    name=name,
                    url=f"{self.base}{url}",
                    seeders=self._int_from_text(seed_cell.text_content()),
                    leechers=self._int_from_text(leech_cell.text_content()),
                    size=(size_cell.text_content() or "").strip(),
                    source=self.name,
                    category=category_title,
                    magnet=magnet_link,
                )
            )
        return results


class X1337Scraper(Scraper):
    MIRRORS = (
        "https://1337x.to",
        "https://www.1337x.to",
        "https://1337x.st",
        "https://x1337x.ws",
    )

    def __init__(self) -> None:
        super().__init__("1337x.to", self.MIRRORS[0])

    def _get_page(self, page: int) -> List[TorrentInfo]:
        for base in self.MIRRORS:
            self.base = base
            try:
                url, payload = self._request_data(page)
                resp = get_page_session().get(
                    url,
                    params=payload or None,
                    headers=self.headers,
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                parsed = self._parse_search(resp)
                if parsed:
                    return parsed
            except Exception:
                continue
        return []

    def _request_data(self, page: int) -> tuple[str, Dict[str, Any]]:
        params = self.params or SearchParams(name="")
        order = None
        if params.order_column:
            direction = "asc" if params.order_ascending else "desc"
            order = f"{params.order_column}/{direction}"

        category = params.category
        name = quote(params.name)

        if order and category:
            path = f"/sort-category-search/{name}/{category}/{order}"
        elif category:
            path = f"/category-search/{name}/{category}"
        elif order:
            path = f"/sort-search/{name}/{order}"
        else:
            path = f"/search/{name}"

        url = f"{self.base}{path}/{page}/"
        return url, {}

    def _parse_search(self, response: PageResponse) -> List[TorrentInfo]:
        if lxml_html is None:
            return []
        doc = lxml_html.fromstring(response.text)
        rows = doc.xpath("//table//tbody/tr")
        results: List[TorrentInfo] = []
        for row in rows:
            cells = row.xpath("./td")
            if len(cells) < 6:
                continue
            name_cell, seeds_cell, leech_cell, _, size_cell, uploader_cell = cells

            links = name_cell.xpath(".//a")
            if len(links) < 2:
                continue

            torrent_path = links[1].get("href")
            torrent_url = f"{self.base}{torrent_path}" if torrent_path else ""

            info = TorrentInfo(
                name=(links[1].text_content() or "").strip(),
                url=torrent_url,
                seeders=self._int_from_text(seeds_cell.text_content()),
                leechers=self._int_from_text(leech_cell.text_content()),
                size=(size_cell.text_content() or "").strip().replace(",", ""),
                source=self.name,
                uploader=(uploader_cell.text_content() or "").strip() if uploader_cell is not None else None,
            )

            if not info.magnet:
                info.magnet = self._parse_detail(info.url)
            results.append(info)
        return results

    def _parse_detail_response(self, response: PageResponse) -> Optional[str]:
        if lxml_html is None:
            return None
        doc = lxml_html.fromstring(response.text)
        links = doc.xpath("//main//a[starts-with(@href,'magnet:')]/@href")
        return links[0] if links else None


_1337_CATEGORIES = (
    "movies",
    "tv",
    "games",
    "music",
    "apps",
    "anime",
    "documentaries",
    "other",
    "xxx",
)
_CATEGORY_ALIASES = {
    "movie": "movies",
    "movies": "movies",
    "film": "movies",
    "films": "movies",
    "tv": "tv",
    "television": "tv",
    "show": "tv",
    "shows": "tv",
    "game": "games",
    "games": "games",
    "music": "music",
    "audio": "music",
    "app": "apps",
    "apps": "apps",
    "application": "apps",
    "applications": "apps",
    "software": "apps",
    "anime": "anime",
    "documentary": "documentaries",
    "documentaries": "documentaries",
    "xxx": "xxx",
    "adult": "xxx",
    "other": "other",
}


def _normalize_category(value: Any) -> str:
    text = str(value or "").strip().lower()
    return _CATEGORY_ALIASES.get(text, text)


class Py1337xScraper(Scraper):
    """1337x search through the py1337x client, not a separate plugin."""

    MIRRORS = (
        "https://1337x.to",
        "https://www.1337x.to",
        "https://1337x.st",
        "https://1337xx.to",
    )

    def __init__(self) -> None:
        super().__init__("1337x.to", self.MIRRORS[0])

    def accepts_category(self, category: Optional[str]) -> bool:
        if not category:
            return True
        return category in _1337_CATEGORIES

    def find(self, params: SearchParams, pages: int = 1) -> List[TorrentInfo]:
        try:
            from py1337x import Py1337x
        except Exception as exc:
            debug(f"[1337x.to] py1337x unavailable: {exc}")
            return []
        categories = [params.category] if params.category else [
            name for name in _1337_CATEGORIES if name != "xxx"
        ]
        results: List[TorrentInfo] = []
        seen: set[str] = set()
        blocked = False
        for base in self.MIRRORS:
            try:
                client = Py1337x(base_url=base)
                probe = client.requests.get(base, timeout=20)
                text = str(getattr(probe, "text", "") or "")
                if getattr(probe, "status_code", 0) == 403 or "Just a moment" in text:
                    blocked = True
                    continue
                blocked = False
                self.base = base
            except Exception as exc:
                debug(f"[1337x.to] mirror {base} failed: {exc}")
                continue
            for category in categories:
                for page in range(1, max(1, pages) + 1):
                    try:
                        data = client.search(
                            params.name,
                            page=page,
                            category=category,
                            sort_by="seeders",
                            order="desc" if not params.order_ascending else "asc",
                        )
                    except Exception as exc:
                        debug(f"[1337x.to] {category} page {page} failed: {exc}")
                        continue
                for item in getattr(data, "items", None) or []:
                    torrent_id = str(getattr(item, "torrent_id", "") or "").strip()
                    url = str(getattr(item, "url", "") or "").strip()
                    key = torrent_id or url
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    results.append(
                        TorrentInfo(
                            name=str(getattr(item, "name", "") or "").strip(),
                            url=url,
                            seeders=self._int_from_text(getattr(item, "seeders", 0)),
                            leechers=self._int_from_text(getattr(item, "leechers", 0)),
                            size=str(getattr(item, "size", "") or "").strip(),
                            source=self.name,
                            category=category,
                            uploader=str(getattr(item, "uploader", "") or "").strip() or None,
                            torrent_id=torrent_id or None,
                        )
                    )
            if results:
                break
        if not results and blocked:
            log("[torrent] 1337x is blocked by Cloudflare from this machine.", file=sys.stderr)
        return results


class YTSScraper(Scraper):
    TRACKERS = "&tr=".join(
        [
            "udp://open.demonii.com:1337/announce",
            "udp://tracker.opentrackr.org:1337/announce",
            "udp://tracker.leechers-paradise.org:6969",
        ]
    )
    API_BASES = (
        "https://yts.mx/api/v2",
        "https://yts.lt/api/v2",
        "https://yts.ag/api/v2",
    )

    def __init__(self) -> None:
        super().__init__("yts.mx", self.API_BASES[0])
        self.headers = {}

    def accepts_category(self, category: Optional[str]) -> bool:
        return not category or category == "movies"

    def _get_page(self, page: int) -> List[TorrentInfo]:
        params = self.params or SearchParams(name="")
        payload = {
            "limit": 50,
            "page": page,
            "query_term": params.name,
            "sort_by": "seeds",
            "order_by": "desc" if not params.order_ascending else "asc",
        }
        for base in self.API_BASES:
            try:
                resp = get_page_session().get(
                    f"{base}/list_movies.json",
                    params=payload,
                    headers=self.headers,
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                self.base = base
                return self._parse_search(resp)
            except Exception:
                continue
        return []

    def _request_data(self, page: int) -> tuple[str, Dict[str, Any]]:
        params = self.params or SearchParams(name="")
        payload = {
            "limit": 50,
            "page": page,
            "query_term": params.name,
            "sort_by": "seeds",
            "order_by": "desc" if not params.order_ascending else "asc",
        }
        return f"{self.base}/list_movies.json", payload

    def _parse_search(self, response: PageResponse) -> List[TorrentInfo]:
        results: List[TorrentInfo] = []
        data = response.json()
        if data.get("status") != "ok":
            return results
        movies = (data.get("data") or {}).get("movies") or []
        for movie in movies:
            torrents = movie.get("torrents") or []
            if not torrents:
                continue
            tor = max(torrents, key=lambda t: t.get("seeds", 0))
            name = movie.get("title") or "unknown"
            info = TorrentInfo(
                name=name,
                url=str(movie.get("id") or ""),
                seeders=int(tor.get("seeds", 0) or 0),
                leechers=int(tor.get("peers", 0) or 0),
                size=str(tor.get("size") or ""),
                source=self.name,
                category=(movie.get("genres") or [None])[0],
                magnet=self._build_magnet(tor, name),
            )
            results.append(info)
        return results

    def _build_magnet(self, torrent: Dict[str, Any], name: str) -> str:
        return (
            f"magnet:?xt=urn:btih:{torrent.get('hash')}"
            f"&dn={quote(name)}&tr={self.TRACKERS}"
        )


class ApiBayScraper(Scraper):
    """Scraper for apibay.org (The Pirate Bay API clone)."""

    def __init__(self) -> None:
        super().__init__("apibay.org", "https://apibay.org")

    def _request_data(self, page: int) -> tuple[str, Dict[str, Any]]:
        _ = page  # single-page API
        params = self.params or SearchParams(name="")
        return f"{self.base}/q.php", {"q": params.name}

    def _parse_search(self, response: PageResponse) -> List[TorrentInfo]:
        results: List[TorrentInfo] = []
        try:
            data = response.json()
        except Exception:
            return results
        if not isinstance(data, list):
            return results

        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            info_hash = str(item.get("info_hash") or "").strip()
            if not name or not info_hash:
                continue

            magnet = self._build_magnet(info_hash, name)
            seeders = self._int_from_text(item.get("seeders"))
            leechers = self._int_from_text(item.get("leechers"))
            size_raw = str(item.get("size") or "").strip()
            size_fmt = self._format_size(size_raw)

            results.append(
                TorrentInfo(
                    name=name,
                    url=f"{self.base}/description.php?id={item.get('id')}",
                    seeders=seeders,
                    leechers=leechers,
                    size=size_fmt,
                    source=self.name,
                    category=str(item.get("category") or ""),
                    uploader=str(item.get("username") or ""),
                    magnet=magnet,
                )
            )
        return results

    @staticmethod
    def _build_magnet(info_hash: str, name: str) -> str:
        return (
            f"magnet:?xt=urn:btih:{info_hash}"
            f"&dn={quote(name)}"
            f"&tr={'&tr='.join(_DEFAULT_TRACKERS)}"
        )

    @staticmethod
    def _format_size(size_raw: str) -> str:
        try:
            size_int = int(size_raw)
            if size_int <= 0:
                return size_raw
            gb = size_int / (1024 ** 3)
            if gb >= 1:
                return f"{gb:.1f} GB"
            mb = size_int / (1024 ** 2)
            return f"{mb:.1f} MB"
        except Exception:
            return size_raw


class Torrent(Plugin):
    PLUGIN_NAME = "torrent"
    PLUGIN_VERSION = "1.1.1"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Torrent site search and BitTorrent download (The Pirate Bay, YTS, Nyaa, 1337x)."
    PLUGIN_REQUIRES = ("1337x",)
    QUERY_ARG_CHOICES = {
        "category": ["movies", "tv", "games", "music", "apps", "anime", "documentaries", "other", "xxx"],
        "cat": ["movies", "tv", "games", "music", "apps", "anime", "documentaries", "other", "xxx"],
        "source": ["1337x", "nyaa", "yts", "apibay"],
        "site": ["1337x", "nyaa", "yts", "apibay"],
    }
    TABLE_AUTO_STAGES = {"torrent": ["download-file"]}
    SUPPORTED_CMDLETS = frozenset({"search-file", "download-file"})
    prefers_transfer_progress = True
    ITEM_DETAIL_FIELDS = (
        ("Status", "status", "Title"),
        ("Progress", "progress", "Title"),
        ("Down", "down", "Title"),
        ("Up", "up", "Title"),
        ("Seeds", "seeds", "Title"),
        ("Leechers", "leechers", "Title"),
        ("Peers", "peers", "Title"),
        ("Error", "error", "Title"),
    )
    PLUGIN_TOOLS = (
        {
            "id": "torrent-manager",
            "label": "Torrent Downloads",
            "description": "Add magnet links or .torrent URLs and manage local BitTorrent downloads with pause, resume, stop, completed history, and clearing completed records.",
            "submit_label": "Add torrent",
            "ui": "torrent-manager",
            "fields": [
                {
                    "key": "source",
                    "label": "Magnet link, info hash, or .torrent URL",
                    "type": "textarea",
                    "required": False,
                    "placeholder": "magnet:?xt=urn:btih:…",
                    "help": "Paste a magnet link or .torrent URL, then use Add torrent below.",
                },
                {
                    "key": "title",
                    "label": "Title (optional)",
                    "type": "text",
                    "required": False,
                    "placeholder": "Optional display name",
                    "help": "Used for the job name before torrent metadata arrives.",
                },
                {
                    "key": "download_dir",
                    "label": "Download folder (optional)",
                    "type": "path",
                    "required": False,
                    "placeholder": "e.g. C:\\Users\\You\\Downloads",
                    "help": "Folder where this torrent is saved. Leave blank to use the plugin's configured incomplete/complete folders.",
                },
            ],
        },
    )

    @classmethod
    def config_schema(cls) -> List[Dict[str, Any]]:
        return [
            {
                "key": "downloader",
                "label": "Downloader",
                "type": "enum",
                "choices": ["alldebrid", "aria2", "libtorrent"],
                "default": "aria2",
                "help": "alldebrid sends magnets to AllDebrid. aria2-next downloads locally with resume/pause support (libtorrent is kept as a legacy alias for the local engine).",
            },
            {
                "key": "incomplete_dir",
                "label": "Incomplete folder",
                "type": "path",
                "default": "",
                "help": "In-progress torrents. Empty = plugins/torrent/incomplete",
            },
            {
                "key": "complete_dir",
                "label": "Completed folder",
                "type": "path",
                "default": "",
                "help": "Finished torrents. Empty = plugins/torrent/complete",
            },
            {
                "key": "aria2_path",
                "label": "aria2c path (optional)",
                "type": "path",
                "default": "",
                "help": "Optional path to an aria2-next/aria2c executable. Empty uses the bundled aria2-next binary or PATH (auto-downloaded on Windows if missing).",
            },
            {
                "key": "auto_resume",
                "label": "Resume downloads on startup",
                "type": "boolean",
                "default": False,
                "help": "If off, torrents stay paused after restart until you resume them.",
            },
        ]

    def config_helper_text(self) -> str:
        return (
            "Choose AllDebrid or aria2. "
            "aria2-next runs a local BitTorrent engine with pause, resume, stop, and completed job history."
        )

    @staticmethod
    def _job_id_from_item(item: Any) -> str:
        if isinstance(item, dict):
            return str(item.get("id") or item.get("job_id") or "").strip()
        return str(getattr(item, "id", None) or getattr(item, "job_id", None) or "").strip()

    @staticmethod
    def _item_plugin(item: Any) -> str:
        if isinstance(item, dict):
            return str(item.get("plugin") or "").strip().lower()
        return str(getattr(item, "plugin", "") or "").strip().lower()

    @staticmethod
    def _item_table(item: Any) -> str:
        if isinstance(item, dict):
            return str(item.get("table") or "").strip().lower()
        return str(getattr(item, "table", "") or "").strip().lower()

    @staticmethod
    def _progress_is_complete(item: Any, job: Any = None) -> bool:
        if job is not None:
            try:
                if float(getattr(job, "progress", 0) or 0) >= 0.999:
                    return True
            except Exception:
                pass
            if str(getattr(job, "status", "") or "").strip().lower() in {"done", "finished", "seeding"}:
                return True
        raw = ""
        if isinstance(item, dict):
            raw = str(item.get("progress") or "")
            status = str(item.get("status") or "").strip().lower()
        else:
            raw = str(getattr(item, "progress", "") or "")
            status = str(getattr(item, "status", "") or "").strip().lower()
        if status in {"done", "finished", "seeding"}:
            return True
        text = raw.strip().lower().replace(" ", "")
        if text.endswith("%"):
            try:
                return float(text[:-1]) >= 99.9
            except Exception:
                return False
        return False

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
        plugin_name = self._item_plugin(item)
        table_kind = self._item_table(item)
        if plugin_name not in {"", "torrent"}:
            return False
        if table_kind and table_kind not in {"", "plugin.jobs", "torrent.jobs", "torrent"}:
            return False
        job_id = self._job_id_from_item(item)
        if not job_id:
            return False
        try:
            from .engine import get_engine

            engine = get_engine()
            job = engine.get(job_id)
        except Exception:
            return False
        if not self._progress_is_complete(item, job):
            return False
        files = engine.list_files(job_id) if job is not None else []
        try:
            from SYS.rich_display import prepare_result_table, present_selector_table
        except Exception:
            return True
        title = str((job.title if job is not None else None) or (item.get("title") if isinstance(item, dict) else "") or job_id)
        table = prepare_result_table(
            f"Torrent files: {title}",
            "torrent.files",
            metadata={"plugin": "torrent", "view": "files", "job_id": job_id},
        )
        payloads: List[Dict[str, Any]] = []
        if not files:
            files = [
                {
                    "title": "(no files found)",
                    "name": "(no files found)",
                    "path": str(getattr(job, "save_path", "") or ""),
                    "size": "",
                    "progress": "",
                    "plugin": "torrent",
                    "table": "torrent.files",
                    "job_id": job_id,
                }
            ]
        for row in files:
            payload = {
                **row,
                "columns": [
                    ("Name", row.get("title") or row.get("name") or ""),
                    ("Size", row.get("size") or ""),
                    ("Progress", row.get("progress") or ""),
                    ("Path", row.get("path") or ""),
                ],
            }
            table.add_result(payload)
            payloads.append(payload)
        present_selector_table(
            ctx,
            table,
            payloads,
            subject={"plugin": "torrent", "job_id": job_id, "view": "files"},
        )
        return True

    def _downloader_mode(self) -> str:
        mode = str(self.plugin_setting("downloader", default="") or "").strip().lower()
        if mode in {"libtorrent", "aria2", "local", "internal", "bittorrent"}:
            return "aria2"
        return "alldebrid"

    def _storage_dirs(self) -> tuple[Path, Path]:
        from .engine import default_dirs

        incomplete, complete, _state = default_dirs()
        inc = str(self.plugin_setting("incomplete_dir", "Incomplete folder", default="") or "").strip()
        com = str(self.plugin_setting("complete_dir", "Completed folder", default="") or "").strip()
        if inc:
            incomplete = Path(inc).expanduser()
        if com:
            complete = Path(com).expanduser()
        incomplete.mkdir(parents=True, exist_ok=True)
        complete.mkdir(parents=True, exist_ok=True)
        return incomplete, complete

    def _auto_resume(self) -> bool:
        from SYS.utils import coerce_bool

        return coerce_bool(
            self.plugin_setting("auto_resume", "Resume downloads on startup", default=False),
            False,
        )

    @property
    def preserve_order(self) -> bool:
        return True

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        super().__init__(config)
        self.scrapers: List[Scraper] = []
        # JSON APIs (no lxml dependency)
        self.scrapers.append(Py1337xScraper())
        self.scrapers.append(ApiBayScraper())
        self.scrapers.append(YTSScraper())
        if lxml_html is not None:
            self.scrapers.append(NyaaScraper())
            try:
                import py1337x  # noqa: F401
            except Exception:
                self.scrapers.append(X1337Scraper())
        else:
            log("[torrent] lxml not installed; skipping Nyaa scraper", file=None)

    def validate(self) -> bool:
        return bool(self.scrapers)

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **_kwargs: Any,
    ) -> List[SearchResult]:
        q = str(query or "").strip()
        if not q:
            return []

        filters = filters or {}
        category = _normalize_category(filters.get("category") or filters.get("cat"))
        source = str(filters.get("source") or filters.get("site") or "").strip().lower()
        params = SearchParams(
            name=q,
            category=category or None,
            order_column="seeders",
            order_ascending=False,
        )
        results: List[TorrentInfo] = []

        for scraper in self.scrapers:
            if source and source not in scraper.name.lower() and source not in scraper.name.replace(".", ""):
                if not (source in {"1337x", "1337"} and "1337x" in scraper.name):
                    continue
            if not scraper.accepts_category(category or None):
                continue
            try:
                scraped = scraper.find(params, pages=1)
                log(f"[torrent] {scraper.name}: {len(scraped)} result(s)")
                results.extend(scraped)
            except Exception as exc:
                log(f"[torrent] {scraper.name} failed: {exc}", file=sys.stderr)
                continue

        results = sorted(results, key=lambda r: r.seeders, reverse=True)
        if limit and limit > 0:
            results = results[:limit]

        out: List[SearchResult] = []
        for item in results:
            path = item.magnet or item.url
            columns = [
                ("TITLE", item.name),
                ("Seeds", str(item.seeders)),
                ("Leechers", str(item.leechers)),
                ("Size", item.size or ""),
                ("Source", item.source),
                ("Category", item.category or ""),
            ]
            if item.uploader:
                columns.append(("Uploader", item.uploader))

            md = {
                "magnet": item.magnet,
                "url": item.url,
                "source": item.source,
                "seeders": item.seeders,
                "leechers": item.leechers,
                "size": item.size,
                "category": item.category,
                "torrent_id": item.torrent_id,
            }
            if item.uploader:
                md["uploader"] = item.uploader

            out.append(
                SearchResult(
                    table="torrent",
                    title=item.name,
                    path=path,
                    detail=f"Seeds:{item.seeders} | Size:{item.size}",
                    annotations=[item.source],
                    media_kind="other",
                    columns=columns,
                    full_metadata=md,
                    tag={"torrent"},
                )
            )
        return out

    @staticmethod
    def _magnet_from_result(result: SearchResult) -> str:
        path = str(getattr(result, "path", "") or "").strip()
        if path.lower().startswith("magnet:"):
            return path
        md = getattr(result, "full_metadata", None) or {}
        if isinstance(md, dict):
            magnet = str(md.get("magnet") or "").strip()
            if magnet.lower().startswith("magnet:"):
                return magnet
        return ""

    @staticmethod
    def _with_trackers(magnet: str) -> str:
        text = str(magnet or "").strip()
        if not text.lower().startswith("magnet:"):
            return text
        if "&tr=" in text or "?tr=" in text:
            return text
        extra = "&".join(f"tr={quote(tr, safe='')}" for tr in _DEFAULT_TRACKERS)
        sep = "&" if "?" in text else "?"
        return f"{text}{sep}{extra}"

    def _ensure_magnet(self, result: SearchResult) -> str:
        magnet = self._with_trackers(self._magnet_from_result(result))
        if magnet:
            return magnet
        md = getattr(result, "full_metadata", None)
        if not isinstance(md, dict):
            return ""
        source = str(md.get("source") or "")
        torrent_id = str(md.get("torrent_id") or "").strip()
        url = str(md.get("url") or getattr(result, "path", "") or "").strip()
        if "1337x" not in source and "1337x" not in url and not torrent_id:
            return ""
        try:
            from py1337x import Py1337x
        except Exception:
            return ""
        try:
            info = Py1337x().info(torrent_id=torrent_id) if torrent_id else Py1337x().info(link=url)
        except Exception as exc:
            debug(f"[1337x.to] info failed: {exc}")
            return ""
        magnet = self._with_trackers(str(getattr(info, "magnet_link", "") or ""))
        if not magnet.lower().startswith("magnet:"):
            return ""
        md["magnet"] = magnet
        try:
            result.path = magnet
        except Exception:
            pass
        return magnet

    def _engine(self):
        from . import engine as engine_mod

        engine = engine_mod._ENGINE
        if engine is None:
            engine = engine_mod.TorrentEngine()
            engine_mod._ENGINE = engine
        incomplete, complete = self._storage_dirs()
        engine.set_dirs(incomplete, complete)
        engine.set_auto_resume(self._auto_resume())
        try:
            aria2_path = str(self.plugin_setting("aria2_path", "aria2c path", default="") or "").strip()
        except Exception:
            aria2_path = ""
        if aria2_path:
            engine.set_aria2_path(aria2_path)
        engine.ensure()
        return engine

    @staticmethod
    def _tool_job_id(inputs: Dict[str, Any]) -> str:
        return str((inputs or {}).get("job_id") or (inputs or {}).get("id") or "").strip()

    def _tool_payload(self, engine: Any, message: str = "", added_job_id: str = "") -> Dict[str, Any]:
        jobs = [job.snapshot() for job in engine.jobs()]
        counts = {
            "total": len(jobs),
            "active": sum(1 for item in jobs if item.get("status") in {"downloading", "metadata", "queued", "waiting"}),
            "paused": sum(1 for item in jobs if item.get("status") == "paused"),
            "completed": sum(1 for item in jobs if item.get("completed")),
            "error": sum(1 for item in jobs if item.get("status") == "error"),
        }
        if not message:
            message = (
                f"{counts['total']} torrent(s): {counts['active']} active, "
                f"{counts['paused']} paused, {counts['completed']} completed."
            )
        data: Dict[str, Any] = {
            "jobs": jobs,
            "counts": counts,
            "backend": engine.backend_info(),
        }
        if added_job_id:
            data["added_job_id"] = added_job_id
        return {"ok": True, "message": message, "data": data}

    def run_tool(self, tool_id: str, inputs: Dict[str, Any]) -> Dict[str, Any]:
        tool = str(tool_id or "").strip()
        if tool not in {"torrent-manager", "downloads"}:
            raise ValueError(f"Unknown Torrent tool: {tool_id}")
        values = inputs if isinstance(inputs, dict) else {}
        action = str(values.get("action") or "list").strip().lower()
        try:
            engine = self._engine()
            engine.require_ready()
        except Exception as exc:
            raise ValueError(str(exc)) from exc
        if action in {"list", "jobs", "refresh", "status"}:
            return self._tool_payload(engine)
        if action in {"add", "download", "start"}:
            source = str(values.get("source") or "").strip()
            if not source:
                raise ValueError("Paste a magnet link or .torrent URL.")
            title = str(values.get("title") or "").strip()
            download_dir = str(
                values.get("download_dir")
                or values.get("destination_dir")
                or values.get("folder")
                or ""
            ).strip()
            incomplete, _complete = self._storage_dirs()
            try:
                job = engine.add_source(source, incomplete, title, destination_dir=download_dir or None)
            except Exception as exc:
                raise ValueError(str(exc)) from exc
            location = f" → {job.save_path}" if job.custom_destination else ""
            return self._tool_payload(engine, f"Added torrent: {job.title}{location}", job.job_id)
        if action in {"pause"}:
            job_id = self._tool_job_id(values)
            if not job_id:
                raise ValueError("Missing torrent job id.")
            if not engine.pause(job_id):
                raise ValueError(f"Could not pause torrent {job_id}.")
            return self._tool_payload(engine, f"Paused torrent {job_id}.")
        if action in {"resume", "unpause"}:
            job_id = self._tool_job_id(values)
            if not job_id:
                raise ValueError("Missing torrent job id.")
            if not engine.resume(job_id):
                raise ValueError(f"Could not resume torrent {job_id}.")
            return self._tool_payload(engine, f"Resumed torrent {job_id}.")
        if action in {"stop", "remove", "cancel", "delete"}:
            job_id = self._tool_job_id(values)
            if not job_id:
                raise ValueError("Missing torrent job id.")
            from SYS import plugin_jobs

            ok = plugin_jobs.cancel(job_id)
            if not ok:
                ok = engine.remove(job_id)
            if not ok:
                raise ValueError(f"Could not stop torrent {job_id}.")
            return self._tool_payload(engine, f"Stopped torrent {job_id}.")
        if action in {"clear_completed", "clear-completed"}:
            count = engine.clear_completed()
            return self._tool_payload(engine, f"Cleared {count} completed torrent record(s).")
        raise ValueError(f"Unknown torrent action: {action}")

    def download(self, result: SearchResult, output_dir: Path) -> Optional[Path]:
        self._libtorrent_queued = False
        magnet = self._ensure_magnet(result)
        if self._downloader_mode() == "alldebrid":
            return None
        if not magnet:
            return None
        title = str(getattr(result, "title", "") or "torrent").strip() or "torrent"
        try:
            engine = self._engine()
            incomplete, complete = self._storage_dirs()
            job = engine.add(magnet, incomplete, title)
        except Exception as exc:
            log(f"[torrent] local engine unavailable: {exc}", file=sys.stderr)
            self._libtorrent_queued = True
            return None
        self._libtorrent_queued = True
        try:
            from SYS import pipeline as ctx
            from SYS.result_publication import publish_result_table
            from SYS.result_table import Table

            table = Table("Torrent downloads")
            table.set_table("torrent.jobs")
            for item in get_engine().jobs():
                snap = item.snapshot()
                table.add_result(
                    {
                        **snap,
                        "columns": [
                            ("Title", snap["title"]),
                            ("Status", snap["status"]),
                            ("Progress", snap["progress"]),
                            ("Down", snap.get("down") or ""),
                            ("Up", snap.get("up") or ""),
                            ("Seeds", snap.get("seeds") or ""),
                            ("Leechers", snap.get("leechers") or ""),
                            ("Size", snap.get("size") or ""),
                        ],
                    }
                )
            publish_result_table(ctx, table, [j.snapshot() for j in get_engine().jobs()], overlay=False)
        except Exception as exc:
            debug(f"[torrent] status table failed: {exc}")
        return None


def _download_with_libtorrent(
    magnet: str,
    output_dir: Path,
    *,
    title: str,
    progress: Any = None,
    metadata_timeout: int = 90,
    stall_timeout: int = 120,
    overall_timeout: int = 1800,
) -> Optional[Path]:
    try:
        import libtorrent as lt
    except Exception:
        return None

    output_dir.mkdir(parents=True, exist_ok=True)
    save_dir = unique_path(output_dir / sanitize_filename(title or "torrent"))
    save_dir.mkdir(parents=True, exist_ok=True)

    ses = lt.session()
    try:
        settings = {
            "listen_interfaces": "0.0.0.0:6881,[::]:6881",
            "enable_dht": True,
            "enable_lsd": True,
            "enable_upnp": True,
            "enable_natpmp": True,
            "alert_mask": 0,
        }
        apply_settings = getattr(ses, "apply_settings", None)
        if callable(apply_settings):
            apply_settings(settings)
        else:
            ses.set_settings(settings)
    except Exception:
        pass
    for host, port in (
        ("router.bittorrent.com", 6881),
        ("dht.transmissionbt.com", 6881),
        ("router.utorrent.com", 6881),
    ):
        try:
            ses.add_dht_router(host, port)
        except Exception:
            continue
    try:
        ses.start_dht()
    except Exception:
        pass

    handle = None
    try:
        if hasattr(lt, "parse_magnet_uri") and hasattr(ses, "add_torrent"):
            params = lt.parse_magnet_uri(magnet)
            params.save_path = str(save_dir)
            handle = ses.add_torrent(params)
        else:
            handle = lt.add_magnet_uri(ses, magnet, {"save_path": str(save_dir)})
    except Exception as exc:
        debug(f"[torrent] add magnet failed: {exc}")
        return None

    def _status():
        return handle.status()

    def _has_metadata() -> bool:
        try:
            if hasattr(handle, "has_metadata"):
                return bool(handle.has_metadata())
            return bool(_status().has_metadata)
        except Exception:
            return False

    def _is_done() -> bool:
        try:
            st = _status()
            if bool(getattr(st, "is_seeding", False)):
                return True
            if float(getattr(st, "progress", 0) or 0) >= 0.999:
                return True
            state = getattr(st, "state", None)
            finished = getattr(lt.torrent_status, "finished", None)
            seeding = getattr(lt.torrent_status, "seeding", None)
            return state in {finished, seeding} and state is not None
        except Exception:
            return False

    started = time.monotonic()
    last_progress = 0.0
    last_change = started
    got_metadata = False
    transfer_started = False
    label = title or "torrent"
    try:
        while time.monotonic() - started < overall_timeout:
            now = time.monotonic()
            if not got_metadata:
                if _has_metadata():
                    got_metadata = True
                    last_change = now
                elif now - started > metadata_timeout:
                    return None
            elif _is_done():
                break
            else:
                st = _status()
                pct = float(getattr(st, "progress", 0) or 0)
                if pct > last_progress + 0.001:
                    last_progress = pct
                    last_change = now
                elif now - last_change > stall_timeout:
                    return None
                total = int(getattr(st, "total_wanted", 0) or 0) or None
                completed = int(round((pct * total))) if total else None
                if progress is not None:
                    try:
                        if not transfer_started and hasattr(progress, "begin_transfer"):
                            progress.begin_transfer(label=label, total=total)
                            transfer_started = True
                        if hasattr(progress, "update_transfer"):
                            progress.update_transfer(
                                label=label,
                                completed=completed,
                                total=total,
                            )
                    except Exception:
                        pass
            time.sleep(0.5)
        else:
            return None

        files: List[Path] = []
        try:
            info = handle.torrent_file() if hasattr(handle, "torrent_file") else handle.get_torrent_info()
            storage = getattr(info, "files", None)
            fs = storage() if callable(storage) else info.files()
            count = fs.num_files() if hasattr(fs, "num_files") else len(fs)
            for idx in range(int(count)):
                name = fs.file_path(idx) if hasattr(fs, "file_path") else fs[idx].path
                candidate = save_dir / str(name)
                if candidate.is_file():
                    files.append(candidate)
        except Exception:
            files = [p for p in save_dir.rglob("*") if p.is_file()]

        if not files:
            files = [p for p in save_dir.rglob("*") if p.is_file()]
        if not files:
            return None
        if len(files) == 1:
            return files[0]
        return max(files, key=lambda p: p.stat().st_size if p.exists() else 0)
    finally:
        if progress is not None and transfer_started and hasattr(progress, "finish_transfer"):
            try:
                progress.finish_transfer(label=label)
            except Exception:
                pass
        try:
            if handle is not None:
                ses.remove_torrent(handle)
        except Exception:
            pass
        try:
            ses.pause()
        except Exception:
            pass


_RESTART_AFTER_UPDATE = False


def before_update() -> None:
    """Save torrent jobs and sessions and stop aria2 before replacing plugin files."""
    global _RESTART_AFTER_UPDATE
    from . import engine as engine_mod

    engine = engine_mod._ENGINE
    if engine is None:
        return
    process = engine._process
    thread = engine._thread
    running = bool(
        (process is not None and process.poll() is None)
        or (thread is not None and thread.is_alive())
    )
    from PluginCore.plugin_update_lifecycle import stop_torrent_engine

    stop_torrent_engine(engine_mod)
    _RESTART_AFTER_UPDATE = _RESTART_AFTER_UPDATE or running
    # Keep the restart state available if the in-memory module is reused.
    engine_mod._RESTART_AFTER_UPDATE = _RESTART_AFTER_UPDATE


def after_update() -> None:
    global _RESTART_AFTER_UPDATE
    from . import engine as engine_mod

    restart = _RESTART_AFTER_UPDATE or bool(getattr(engine_mod, "_RESTART_AFTER_UPDATE", False))
    _RESTART_AFTER_UPDATE = False
    engine_mod._RESTART_AFTER_UPDATE = False
    if restart:
        engine_mod.get_engine()
