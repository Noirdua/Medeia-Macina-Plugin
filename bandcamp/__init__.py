from __future__ import annotations

import html
import json
import re
import sys
from urllib.parse import quote_plus, urljoin, urlparse
from typing import Any, Dict, List, Optional, Tuple

from PluginCore.base import Plugin, SearchResult
from SYS.logger import log, debug, debug_panel

class Bandcamp(Plugin):
    """Search provider for Bandcamp."""

    PLUGIN_NAME = "bandcamp"
    PLUGIN_VERSION = "1.0.0"
    PLUGIN_AUTHOR = "Medeia"
    PLUGIN_DESCRIPTION = "Search and download Bandcamp music."
    PLUGIN_DEPENDS = ("playwright",)
    SUPPORTED_CMDLETS = frozenset({"search-file"})
    TABLE_AUTO_STAGES = {
        "bandcamp": ["download-file"],
    }
    AUTO_STAGE_USE_SELECTION_ARGS = True
    QUERY_ARG_CHOICES = {
        "artist": (),
        "album": (),
        "track": (),
    }
    INLINE_QUERY_FIELD_CHOICES = QUERY_ARG_CHOICES

    @staticmethod
    def _is_browsable_kind(media_type: str) -> bool:
        kind = str(media_type or "").strip().lower()
        return kind in {"artist", "album"}

    @classmethod
    def _download_selection_args(cls, target_url: str, media_type: str) -> Optional[List[str]]:
        target = str(target_url or "").strip()
        kind = str(media_type or "").strip().lower()
        if not target or cls._is_browsable_kind(kind):
            return None
        return ["-url", target]

    @staticmethod
    def _base_url(raw_url: str) -> str:
        """Normalize a Bandcamp URL down to scheme://netloc."""
        text = str(raw_url or "").strip()
        if not text:
            return ""
        try:
            parsed = urlparse(text)
            if not parsed.scheme or not parsed.netloc:
                return text
            return f"{parsed.scheme}://{parsed.netloc}"
        except Exception:
            return text

    @classmethod
    def _discography_url(cls, raw_url: str) -> str:
        base = cls._base_url(raw_url)
        if not base:
            return ""
        # Bandcamp discography lives under /music.
        return base.rstrip("/") + "/music"

    def _scrape_artist_page(self,
                            page: Any,
                            artist_url: str,
                            limit: int = 50) -> List[SearchResult]:
        """Scrape an artist page for albums/tracks (discography)."""
        base = self._base_url(artist_url)
        discography_url = self._discography_url(artist_url)
        if not base or not discography_url:
            return []

        debug_panel(
            "bandcamp artist scrape",
            [
                ("url", discography_url),
                ("limit", limit),
            ],
            border_style="cyan",
        )
        page.goto(discography_url)
        page.wait_for_load_state("domcontentloaded")

        results: List[SearchResult] = []
        cards = page.query_selector_all("li.music-grid-item") or []
        if not cards:
            # Fallback selector
            cards = page.query_selector_all(".music-grid-item") or []

        for item in cards[:limit]:
            try:
                link = item.query_selector("a")
                if not link:
                    continue

                href = link.get_attribute("href") or ""
                href = str(href).strip()
                if not href:
                    continue

                if href.startswith("/"):
                    target = base.rstrip("/") + href
                elif href.startswith("http://") or href.startswith("https://"):
                    target = href
                else:
                    target = base.rstrip("/") + "/" + href

                title_node = item.query_selector("p.title"
                                                 ) or item.query_selector(".title")
                title = title_node.inner_text().strip() if title_node else ""
                if title:
                    title = " ".join(title.split())
                if not title:
                    title = target.rsplit("/", 1)[-1]

                kind = (
                    "album" if "/album/" in target else
                    ("track" if "/track/" in target else "item")
                )
                selection_args = self._download_selection_args(target, kind)
                selection_action = (["download-file"] + selection_args) if selection_args else None

                results.append(
                    SearchResult(
                        table="bandcamp",
                        title=title,
                        path=target,
                        detail="",
                        annotations=[kind],
                        media_kind="audio",
                        columns=[
                            ("Title",
                             title),
                            ("Type",
                             kind),
                            ("Url",
                             target),
                        ],
                        full_metadata={
                            "type": kind,
                            "url": target,
                            "artist_url": base,
                            "browse": self._is_browsable_kind(kind),
                        },
                        selection_args=selection_args,
                        selection_action=selection_action,
                    )
                )
            except Exception as exc:
                debug(f"[bandcamp] Error parsing artist item: {exc}")

        return results

    def _scrape_artist_page_http(self, artist_url: str, limit: int = 50) -> List[SearchResult]:
        """Scrape an artist's /music page over HTTP without needing a browser."""
        url = self._discography_url(artist_url)
        base = self._base_url(artist_url)
        if not url or not base:
            return []
        from API.HTTP import HTTPClient

        debug_panel(
            "bandcamp artist scrape",
            [("url", url), ("limit", limit)],
            border_style="cyan",
        )
        try:
            with HTTPClient(timeout=20.0) as client:
                response = client.get(
                    url,
                    headers={
                        "User-Agent": "Mozilla/5.0",
                        "Accept": "text/html,application/xhtml+xml",
                    },
                )
                text = str(getattr(response, "text", "") or "")
        except Exception as exc:
            debug(f"[bandcamp] Artist page fetch failed: {exc}")
            return []

        entries: List[Dict[str, Any]] = []
        client_items_match = re.search(r'data-client-items="([^"]+)"', text)
        if client_items_match:
            try:
                parsed = json.loads(html.unescape(client_items_match.group(1)))
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict):
                            entries.append({
                                "title": str(item.get("title") or "").strip(),
                                "href": str(item.get("page_url") or item.get("item_url_path") or "").strip(),
                                "type": str(item.get("type") or "").strip().lower(),
                                "artist": str(item.get("artist") or "").strip(),
                            })
            except Exception as exc:
                debug(f"[bandcamp] Artist client-items parse failed: {exc}")

        if not entries:
            for block in re.findall(r'<li[^>]*music-grid-item[^>]*>.*?</li>', text, re.S | re.I):
                href_match = re.search(r'<a[^>]+href="([^"]+)"', block, re.I)
                title_match = re.search(r'<p[^>]*class="[^"]*title[^"]*"[^>]*>(.*?)</p>', block, re.S | re.I)
                if not href_match:
                    continue
                href = html.unescape(href_match.group(1)).strip()
                title = ""
                if title_match:
                    title = re.sub(r'<[^>]+>', ' ', html.unescape(title_match.group(1)))
                    title = " ".join(title.split())
                entries.append({"title": title, "href": href, "type": "", "artist": ""})

        results: List[SearchResult] = []
        for entry in entries[:limit]:
            href = str(entry.get("href") or "").strip()
            title = str(entry.get("title") or "").strip()
            if not href:
                continue
            target = urljoin(base.rstrip("/") + "/", href.lstrip("/"))
            kind = str(entry.get("type") or "").strip().lower()
            if kind not in {"album", "track"}:
                kind = "album" if "/album/" in target else ("track" if "/track/" in target else "item")
            if not title:
                title = target.rstrip("/").rsplit("/", 1)[-1]
            selection_args = self._download_selection_args(target, kind)
            selection_action = (["download-file"] + selection_args) if selection_args else None
            results.append(
                SearchResult(
                    table="bandcamp",
                    title=title,
                    path=target,
                    detail="",
                    annotations=[kind],
                    media_kind="audio",
                    columns=[
                        ("Title", title),
                        ("Type", kind),
                        ("Url", target),
                    ],
                    full_metadata={
                        "artist": str(entry.get("artist") or "").strip(),
                        "type": kind,
                        "url": target,
                        "artist_url": base,
                        "browse": self._is_browsable_kind(kind),
                    },
                    selection_args=selection_args,
                    selection_action=selection_action,
                )
            )
        return results

    def _scrape_album_page(self, album_url: str, limit: int = 200) -> List[SearchResult]:
        """Extract tracks from a Bandcamp album page's server-rendered data."""
        url = str(album_url or "").strip()
        if not url:
            return []
        from API.HTTP import HTTPClient

        debug_panel(
            "bandcamp album scrape",
            [("url", url), ("limit", limit)],
            border_style="cyan",
        )
        try:
            with HTTPClient(timeout=20.0) as client:
                response = client.get(
                    url,
                    headers={
                        "User-Agent": "Mozilla/5.0",
                        "Accept": "text/html,application/xhtml+xml",
                    },
                )
                text = str(getattr(response, "text", "") or "")
        except Exception as exc:
            debug(f"[bandcamp] Album page fetch failed: {exc}")
            return []
        match = re.search(r'data-tralbum="([^"]+)"', text)
        if not match:
            debug("[bandcamp] Album page missing data-tralbum payload")
            return []
        try:
            data = json.loads(html.unescape(match.group(1)))
        except Exception as exc:
            debug(f"[bandcamp] Album data-tralbum parse failed: {exc}")
            return []
        if not isinstance(data, dict):
            return []
        trackinfo = data.get("trackinfo")
        if not isinstance(trackinfo, list):
            return []
        current = data.get("current") if isinstance(data.get("current"), dict) else {}
        album_title = str(current.get("title") or "").strip() or url.rstrip("/").rsplit("/", 1)[-1]
        artist = str(data.get("artist") or current.get("artist") or "").strip()
        base = self._base_url(url)

        results: List[SearchResult] = []
        for index, track in enumerate(trackinfo[:limit], 1):
            if not isinstance(track, dict):
                continue
            title = str(track.get("title") or "").strip() or f"Track {index}"
            track_num = track.get("track_num") or index
            title_link = str(track.get("title_link") or "").strip()
            track_url = urljoin(url, title_link) if title_link else url
            duration_raw = track.get("duration")
            try:
                duration_seconds = float(duration_raw) if duration_raw is not None else 0.0
            except Exception:
                duration_seconds = 0.0
            duration_text = (
                f"{int(duration_seconds // 60)}:{int(duration_seconds % 60):02d}"
                if duration_seconds > 0 else ""
            )
            selection_args = ["-url", track_url]
            selection_action = ["download-file", *selection_args]
            results.append(
                SearchResult(
                    table="bandcamp",
                    title=title,
                    path=track_url,
                    detail=f"By: {artist}" if artist else "",
                    annotations=["track"],
                    media_kind="audio",
                    columns=[
                        ("Title", title),
                        ("Track", str(track_num)),
                        ("Artist", artist),
                        ("Duration", duration_text),
                        ("Url", track_url),
                    ],
                    full_metadata={
                        "artist": artist,
                        "type": "track",
                        "url": track_url,
                        "artist_url": base,
                        "album_url": url,
                        "album": album_title,
                        "track_num": track_num,
                        "duration_ms": int(round(duration_seconds * 1000)),
                        "browse": False,
                    },
                    selection_args=selection_args,
                    selection_action=selection_action,
                )
            )
        return results

    def selector(
        self,
        selected_items: List[Any],
        *,
        ctx: Any,
        stage_is_last: bool = True,
        **_kwargs: Any
    ) -> bool:
        """Handle Bandcamp `@N` selection.

        If the selected item is an ARTIST result, selecting it auto-expands into
        a discography table by scraping the artist URL.
        """
        if not stage_is_last:
            return False

        from SYS.rich_display import result_payload

        artists: List[Dict[str, Any]] = []
        albums: List[Dict[str, Any]] = []
        for item in selected_items or []:
            payload = result_payload(item)
            meta = payload.get("metadata") or payload.get("full_metadata") or {}
            if not isinstance(meta, dict):
                meta = {}
            extra = payload.get("extra")
            if isinstance(extra, dict):
                meta = {**meta, **extra}

            title = str(payload.get("title") or "").strip()
            url_val = str(
                payload.get("url") or payload.get("path") or meta.get("url") or ""
            ).strip()
            type_val = str(meta.get("type") or "").strip().lower()
            if not type_val:
                annotations = payload.get("annotations") or []
                if isinstance(annotations, list) and annotations:
                    type_val = str(annotations[0]).strip().lower()
            if not type_val and url_val:
                if "/album/" in url_val:
                    type_val = "album"
                elif "/track/" in url_val:
                    type_val = "track"
                else:
                    type_val = "artist"

            if type_val == "artist":
                base = self._base_url(url_val)
                if base:
                    artists.append({
                        "title": title,
                        "url": base,
                        "location": str(meta.get("artist") or "").strip(),
                    })
            elif type_val == "album":
                if url_val:
                    albums.append({
                        "title": title,
                        "url": url_val,
                        "artist": str(meta.get("artist") or "").strip(),
                    })

        if not artists and not albums:
            return False

        try:
            from SYS.rich_display import add_result_rows, prepare_result_table, present_selector_table
        except Exception:
            return False

        rows: List[SearchResult] = []
        table_title = ""
        if artists:
            artist_title = artists[0].get("title") or "artist"
            artist_url = artists[0].get("url") or ""
            table_title = f"Bandcamp: artist:{artist_title}"
            rows = self._scrape_artist_page_http(artist_url, limit=50)
            if not rows:
                try:
                    from PluginCore.registry import plugin_attr

                    PlaywrightTool = plugin_attr("playwright", "PlaywrightTool")
                    if PlaywrightTool is not None:
                        tool = PlaywrightTool({})
                        tool.require()
                        with tool.open_page(headless=True) as page:
                            rows = self._scrape_artist_page(page, artist_url, limit=50)
                except Exception as exc:
                    print(f"bandcamp artist lookup failed: {exc}\n")
        else:
            album = albums[0]
            album_title = album.get("title") or "album"
            table_title = f"Bandcamp: album:{album_title}"
            rows = self._scrape_album_page(str(album.get("url") or ""), limit=200)

        table = prepare_result_table(
            table_title or "Bandcamp",
            "bandcamp",
            value_case="preserve",
        )
        present_selector_table(ctx, table, add_result_rows(table, rows, fallback_table="bandcamp"))
        return True

    @staticmethod
    def _split_search_query(query: str) -> Tuple[str, str]:
        text = str(query or "").strip()
        lowered = text.lower()
        if lowered.startswith("artist:"):
            return text.split(":", 1)[1].strip().strip('"'), "b"
        if lowered.startswith("album:"):
            return text.split(":", 1)[1].strip().strip('"'), "a"
        if lowered.startswith("track:"):
            return text.split(":", 1)[1].strip().strip('"'), "t"
        return text, "a"

    def _result_from_api_hit(self, hit: Dict[str, Any]) -> Optional[SearchResult]:
        kind_code = str(hit.get("type") or "").strip().lower()
        kind = {"b": "artist", "a": "album", "t": "track"}.get(kind_code, "item")
        title = str(hit.get("name") or "").strip()
        artist = str(hit.get("band_name") or hit.get("location") or "").strip() or "Unknown"
        target = str(hit.get("item_url_path") or hit.get("item_url_root") or "").strip()
        if not title or not target:
            return None
        base_url = self._base_url(str(hit.get("item_url_root") or target))
        if target.startswith("/") and base_url:
            target = base_url.rstrip("/") + target
        selection_args = self._download_selection_args(target, kind)
        selection_action = (["download-file"] + selection_args) if selection_args else None
        return SearchResult(
            table="bandcamp",
            title=title,
            path=target,
            detail=f"By: {artist}" if kind != "artist" else str(hit.get("location") or ""),
            annotations=[kind],
            media_kind="audio",
            columns=[
                ("Title", title),
                ("Location", artist if kind != "artist" else str(hit.get("location") or artist)),
                ("Type", kind),
                ("Url", target),
            ],
            full_metadata={
                "artist": artist if kind != "artist" else title,
                "type": kind,
                "url": target,
                "artist_url": base_url,
                "browse": self._is_browsable_kind(kind),
            },
            selection_args=selection_args,
            selection_action=selection_action,
        )

    def _search_api(self, query: str, search_filter: str, limit: int) -> List[SearchResult]:
        from API.HTTP import HTTPClient

        payload = {
            "search_text": query,
            "search_filter": search_filter,
            "full_page": True,
            "fan_id": None,
        }
        debug_panel(
            "bandcamp search",
            [("query", query), ("filter", search_filter), ("limit", limit)],
            border_style="cyan",
        )
        with HTTPClient(timeout=20.0) as client:
            response = client.post(
                "https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic",
                json=payload,
                headers={
                    "Accept": "application/json",
                    "Origin": "https://bandcamp.com",
                    "Referer": "https://bandcamp.com/search",
                },
            )
            data = response.json() if response is not None else None
        hits = ((data or {}).get("auto") or {}).get("results") or []
        results: List[SearchResult] = []
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            item = self._result_from_api_hit(hit)
            if item is None:
                continue
            results.append(item)
            if len(results) >= max(1, int(limit)):
                break
        return results

    def search(
        self,
        query: str,
        limit: int = 50,
        filters: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> List[SearchResult]:
        text, search_filter = self._split_search_query(query)
        if not text:
            return []
        try:
            results = self._search_api(text, search_filter, limit)
            if results:
                return results
        except Exception as exc:
            debug(f"[bandcamp] API search failed: {exc}")

        try:
            from PluginCore.registry import plugin_attr

            PlaywrightTool = plugin_attr("playwright", "PlaywrightTool")
            if PlaywrightTool is None:
                raise RuntimeError(
                    "bandcamp requires the playwright plugin. Install with .plugin -add playwright"
                )

            tool = PlaywrightTool({})
            tool.require()
            item_type = search_filter if search_filter in {"a", "b", "t"} else "a"
            search_url = (
                f"https://bandcamp.com/search?q={quote_plus(text)}&item_type={item_type}"
            )
            with tool.open_page(headless=True) as page:
                return self._scrape_url(page, search_url, limit)
        except Exception as exc:
            log(f"[bandcamp] Search error: {exc}", file=sys.stderr)
            return []

    def _scrape_url(self, page: Any, url: str, limit: int) -> List[SearchResult]:
        debug_panel(
            "bandcamp search",
            [
                ("url", url),
                ("limit", limit),
            ],
            border_style="cyan",
        )

        page.goto(url)
        page.wait_for_load_state("domcontentloaded")
        try:
            page.wait_for_selector(".searchresult", timeout=15_000)
        except Exception:
            title = ""
            try:
                title = str(page.title() or "")
            except Exception:
                title = ""
            if "challenge" in title.lower() or "just a moment" in title.lower():
                log("[bandcamp] Search page blocked by a browser challenge", file=sys.stderr)
            return []

        results: List[SearchResult] = []

        search_results = page.query_selector_all(".searchresult")
        if not search_results:
            return results

        for item in search_results[:limit]:
            try:
                heading = item.query_selector(".heading")
                if not heading:
                    continue

                link = heading.query_selector("a")
                if not link:
                    continue

                title = link.inner_text().strip()
                target_url = link.get_attribute("href")
                base_url = self._base_url(str(target_url or ""))

                subhead = item.query_selector(".subhead")
                artist = subhead.inner_text().strip() if subhead else "Unknown"

                itemtype = item.query_selector(".itemtype")
                media_type = itemtype.inner_text().strip().lower() if itemtype else "album"
                if media_type in {"band", "b", "artist"}:
                    media_type = "artist"
                elif "album" in media_type or media_type == "a":
                    media_type = "album"
                elif "track" in media_type or media_type == "t":
                    media_type = "track"
                target_text = str(target_url or "")
                if target_text.startswith("/") and base_url:
                    target_text = base_url.rstrip("/") + target_text
                selection_args = self._download_selection_args(target_text, media_type)
                selection_action = (["download-file"] + selection_args) if selection_args else None

                results.append(
                    SearchResult(
                        table="bandcamp",
                        title=title,
                        path=target_text,
                        detail=f"By: {artist}",
                        annotations=[media_type],
                        media_kind="audio",
                        columns=[
                            ("Title",
                             title),
                            ("Location",
                             artist),
                            ("Type",
                             media_type),
                            ("Url",
                             target_text),
                        ],
                        full_metadata={
                            "artist": artist,
                            "type": media_type,
                            "url": target_text,
                            "artist_url": base_url,
                            "browse": self._is_browsable_kind(media_type),
                        },
                        selection_args=selection_args,
                        selection_action=selection_action,
                    )
                )

            except Exception as exc:
                debug(f"[bandcamp] Error parsing result: {exc}")

        return results

    def validate(self) -> bool:
        return super().validate()
