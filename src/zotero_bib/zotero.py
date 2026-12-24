"""Minimal Zotero Web API v3 client."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx

ZOTERO_API_BASE = "https://api.zotero.org"
PAGE_LIMIT = 100


class ZoteroError(Exception):
    """Raised when a Zotero API request fails or returns invalid data."""


@dataclass(frozen=True)
class UserInfo:
    user_id: int
    username: str
    has_library_access: bool


@dataclass(frozen=True)
class Collection:
    key: str
    name: str
    parent_key: str | None
    num_items: int
    depth: int = 0


class ZoteroClient:
    """Synchronous client for Zotero Web API v3 read operations."""

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.Client | None = None,
        base_url: str = ZOTERO_API_BASE,
        timeout: float = 30.0,
    ) -> None:
        self._owns_client = client is None
        headers = {
            "Zotero-API-Version": "3",
            "Zotero-API-Key": api_key,
        }
        if client is None:
            self._client = httpx.Client(
                base_url=base_url,
                headers=headers,
                timeout=timeout,
            )
        else:
            self._client = client
            self._client.headers.update(headers)

    def __enter__(self) -> ZoteroClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _get(self, path: str, params: dict[str, str | int] | None = None) -> httpx.Response:
        for attempt in range(2):
            try:
                response = self._client.get(path, params=params)
            except httpx.TimeoutException as exc:
                raise ZoteroError("Request to Zotero timed out. Please try again.") from exc
            except httpx.HTTPError as exc:
                raise ZoteroError(f"Network error contacting Zotero: {exc}") from exc

            if response.status_code in (429, 503) and attempt == 0:
                retry_after = response.headers.get("Retry-After") or response.headers.get("Backoff")
                wait = _parse_retry_seconds(retry_after)
                if wait is not None and wait <= 10.0:
                    time.sleep(wait)
                    continue

            if response.status_code == 403:
                raise ZoteroError(
                    "Zotero rejected the API key (403 Forbidden). "
                    "Check that the key is valid and has library read access."
                )
            if response.status_code == 404:
                raise ZoteroError(f"Zotero resource not found (404): {path}")
            if response.status_code >= 400:
                raise ZoteroError(
                    f"Zotero API returned HTTP {response.status_code}: {response.text.strip()[:200]}"
                )
            return response

        raise ZoteroError("Zotero API rate-limited the request. Please retry shortly.")

    def get_key_info(self) -> UserInfo:
        """Fetch user ID and permissions associated with the API key."""
        response = self._get("/keys/current")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ZoteroError("Unexpected non-JSON response from Zotero /keys/current.") from exc

        user_id = payload.get("userID")
        if not isinstance(user_id, int):
            raise ZoteroError("Zotero response did not include a valid userID.")

        username = str(payload.get("username", ""))
        user_access = payload.get("access", {}).get("user", {})
        has_library_access = bool(isinstance(user_access, dict) and user_access.get("library"))
        return UserInfo(
            user_id=user_id,
            username=username,
            has_library_access=has_library_access,
        )

    def list_collections(self, user_id: int) -> list[Collection]:
        """Fetch all personal library collections ordered hierarchically."""
        raw_items: list[dict] = []
        start = 0

        while True:
            response = self._get(
                f"/users/{user_id}/collections",
                params={"limit": PAGE_LIMIT, "start": start},
            )
            try:
                page = response.json()
            except ValueError as exc:
                raise ZoteroError("Unexpected non-JSON response listing collections.") from exc

            if not isinstance(page, list):
                raise ZoteroError("Unexpected collections payload from Zotero.")

            raw_items.extend(page)
            total = _parse_total_results(response.headers.get("Total-Results"))
            start += len(page)
            if not page or (total is not None and start >= total) or len(page) < PAGE_LIMIT:
                break

        return _order_collections(raw_items)

    def fetch_bibliography(
        self,
        user_id: int,
        collection_key: str | None = None,
        *,
        fmt: str = "biblatex",
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> str:
        """Fetch BibLaTeX or BibTeX for the whole library or one collection."""
        if collection_key is None:
            path = f"/users/{user_id}/items/top"
        else:
            path = f"/users/{user_id}/collections/{collection_key}/items/top"

        chunks: list[str] = []
        start = 0

        while True:
            response = self._get(
                path,
                params={"format": fmt, "limit": PAGE_LIMIT, "start": start},
            )
            text = response.text
            if text.strip():
                chunks.append(text)

            total = _parse_total_results(response.headers.get("Total-Results"))
            next_start = start + PAGE_LIMIT
            if on_progress is not None:
                fetched = min(next_start, total) if total is not None else next_start
                on_progress(fetched, total)

            if total is not None:
                if next_start >= total or total == 0:
                    break
            else:
                if not text.strip():
                    break
            start = next_start

        return "\n\n".join(chunks)


def expand_with_subcollections(
    collections: list[Collection],
    selected_keys: list[str],
) -> list[str]:
    """Return selected collection keys plus all nested descendant keys."""
    children_by_parent: dict[str, list[str]] = {}
    for col in collections:
        if col.parent_key is not None:
            children_by_parent.setdefault(col.parent_key, []).append(col.key)

    expanded: list[str] = []
    seen: set[str] = set()

    def _visit(key: str) -> None:
        if key in seen:
            return
        seen.add(key)
        expanded.append(key)
        for child_key in children_by_parent.get(key, ()):
            _visit(child_key)

    for key in selected_keys:
        _visit(key)
    return expanded


def _order_collections(raw_items: list[dict]) -> list[Collection]:
    by_key: dict[str, Collection] = {}
    for item in raw_items:
        key = item.get("key")
        data = item.get("data", {})
        meta = item.get("meta", {})
        if not isinstance(key, str) or not isinstance(data, dict):
            continue
        name = str(data.get("name", key))
        raw_parent = data.get("parentCollection")
        parent_key = raw_parent if isinstance(raw_parent, str) and raw_parent else None
        num_items = int(meta.get("numItems", 0)) if isinstance(meta, dict) else 0
        by_key[key] = Collection(
            key=key,
            name=name,
            parent_key=parent_key,
            num_items=num_items,
        )

    children: dict[str | None, list[Collection]] = {}
    for col in by_key.values():
        parent = col.parent_key if col.parent_key in by_key else None
        children.setdefault(parent, []).append(col)

    for siblings in children.values():
        siblings.sort(key=lambda c: c.name.casefold())

    ordered: list[Collection] = []
    visited: set[str] = set()

    def _dfs(parent_key: str | None, depth: int) -> None:
        for col in children.get(parent_key, ()):
            if col.key in visited:
                continue
            visited.add(col.key)
            ordered.append(
                Collection(
                    key=col.key,
                    name=col.name,
                    parent_key=col.parent_key,
                    num_items=col.num_items,
                    depth=depth,
                )
            )
            _dfs(col.key, depth + 1)

    _dfs(None, 0)

    # Guard against any cyclic parent references in malformed data.
    for col in sorted(by_key.values(), key=lambda c: c.name.casefold()):
        if col.key not in visited:
            visited.add(col.key)
            ordered.append(col)

    return ordered


def _parse_total_results(header_val: str | None) -> int | None:
    if header_val is None:
        return None
    try:
        return int(header_val)
    except ValueError:
        return None


def _parse_retry_seconds(header_val: str | None) -> float | None:
    if header_val is None:
        return None
    try:
        return max(0.0, float(header_val))
    except ValueError:
        return None
