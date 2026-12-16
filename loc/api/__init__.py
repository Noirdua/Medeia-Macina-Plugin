"""Library of Congress JSON API.

Catalog search and Chronicling America use the same public JSON API.
Site search is ``/search/``; a named collection is ``/collections/<slug>/``.
Both take ``q``, ``fo=json``, ``c``, ``sp``, and ``at=results``.

Docs: https://www.loc.gov/apis/json-and-yaml/
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from API.HTTP import HTTPClient
from API.base import API, ApiError


class LOCError(ApiError):
    pass


class LOCClient(API):
    """Client for the public LoC JSON API. No API key."""

    def __init__(self, *, base_url: str = "https://www.loc.gov", timeout: float = 25.0):
        super().__init__(base_url=base_url, timeout=timeout)

    def _get_http_client(self) -> HTTPClient:
        client = self._http_client
        if client is not None and getattr(client, "_client", None) is not None:
            return client
        with self._http_client_lock:
            client = self._http_client
            if client is None:
                client = HTTPClient(timeout=self.timeout, retries=1)
                self._http_client = client
            if getattr(client, "_client", None) is None:
                client.__enter__()
            return client

    def search(
        self,
        query: str,
        *,
        collection: str = "",
        start: int = 1,
        count: int = 25,
        extra_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Search the shared LoC JSON API.

        ``at=results`` keeps the payload to result rows. The collection
        endpoint otherwise returns a multi-megabyte facet document and times out.
        """

        q = str(query or "").strip()
        if not q:
            return {"results": []}

        slug = str(collection or "").strip().strip("/")
        path = f"/collections/{slug}/" if slug else "/search/"
        params: Dict[str, Any] = {
            "q": q,
            "fo": "json",
            "at": "results",
            "c": int(count) if int(count) > 0 else 25,
            "sp": int(start) if int(start) > 0 else 1,
        }
        if extra_params:
            for key, value in extra_params.items():
                if value is None or str(key) in {"q", "fo", "at", "c", "sp"}:
                    continue
                params[str(key)] = value
        return self._get_json(path, params)

    def fetch_json(self, url: str) -> Dict[str, Any]:
        target = str(url or "").strip()
        if target.startswith("//"):
            target = "https:" + target
        if not target.startswith(("http://", "https://")):
            raise LOCError(f"not a URL: {target}")
        if "fo=" not in target:
            target += "&fo=json" if "?" in target else "?fo=json"
        client = self._get_http_client()
        response = client.get(target, allow_redirects=True)
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else {}
