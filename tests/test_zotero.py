"""Tests for the Zotero Web API v3 client using httpx.MockTransport."""

from __future__ import annotations

import json

import httpx
import pytest

from zotero_bib.zotero import (
    Collection,
    ZoteroClient,
    ZoteroError,
    expand_with_subcollections,
)


def _make_client(handler) -> ZoteroClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(base_url="https://api.zotero.org", transport=transport)
    return ZoteroClient("test-api-key", client=http_client)


def test_get_key_info_success() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/keys/current"
        assert request.headers["Zotero-API-Version"] == "3"
        assert request.headers["Zotero-API-Key"] == "test-api-key"
        return httpx.Response(
            200,
            json={
                "key": "test-api-key",
                "userID": 424242,
                "username": "rajeeva",
                "access": {"user": {"library": True}},
            },
        )

    client = _make_client(handler)
    info = client.get_key_info()
    assert info.user_id == 424242
    assert info.username == "rajeeva"
    assert info.has_library_access is True


def test_get_key_info_forbidden() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Invalid key")

    client = _make_client(handler)
    with pytest.raises(ZoteroError, match="403 Forbidden"):
        client.get_key_info()


def test_list_collections_pagination_and_hierarchy() -> None:
    page1 = [
        {"key": "C_CHILD", "data": {"name": "Coding", "parentCollection": "C_GEN"}, "meta": {"numItems": 5}},
        {"key": "C_Z", "data": {"name": "Zebra", "parentCollection": False}, "meta": {"numItems": 2}},
    ]
    page2 = [
        {"key": "C_GEN", "data": {"name": "Genomics", "parentCollection": False}, "meta": {"numItems": 10}},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/users/7/collections"
        start = int(request.url.params["start"])
        if start == 0:
            return httpx.Response(
                200,
                content=json.dumps(page1),
                headers={"Total-Results": "3", "Content-Type": "application/json"},
            )
        return httpx.Response(
            200,
            content=json.dumps(page2),
            headers={"Total-Results": "3", "Content-Type": "application/json"},
        )

    # Temporarily exercise multi-page by simulating PAGE_LIMIT=2
    import zotero_bib.zotero as zmod

    orig_limit = zmod.PAGE_LIMIT
    zmod.PAGE_LIMIT = 2
    try:
        client = _make_client(handler)
        cols = client.list_collections(7)
    finally:
        zmod.PAGE_LIMIT = orig_limit

    assert [(c.key, c.name, c.depth, c.num_items) for c in cols] == [
        ("C_GEN", "Genomics", 0, 10),
        ("C_CHILD", "Coding", 1, 5),
        ("C_Z", "Zebra", 0, 2),
    ]


def test_fetch_bibliography_paginated_all_and_collection() -> None:
    calls: list[tuple[str, int, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params["start"])
        fmt = request.url.params["format"]
        calls.append((request.url.path, start, fmt))
        if start == 0:
            return httpx.Response(
                200,
                text="@article{a2024, title={Paper A}}",
                headers={"Total-Results": "150"},
            )
        return httpx.Response(
            200,
            text="@article{b2024, title={Paper B}}",
            headers={"Total-Results": "150"},
        )

    client = _make_client(handler)
    progress: list[tuple[int, int | None]] = []
    bib = client.fetch_bibliography(
        99,
        collection_key=None,
        fmt="biblatex",
        on_progress=lambda fetched, total: progress.append((fetched, total)),
    )
    assert "Paper A" in bib and "Paper B" in bib
    assert calls == [
        ("/users/99/items/top", 0, "biblatex"),
        ("/users/99/items/top", 100, "biblatex"),
    ]
    assert progress == [(100, 150), (150, 150)]


def test_expand_with_subcollections() -> None:
    cols = [
        Collection(key="A", name="A", parent_key=None, num_items=1, depth=0),
        Collection(key="A1", name="A1", parent_key="A", num_items=2, depth=1),
        Collection(key="A1a", name="A1a", parent_key="A1", num_items=3, depth=2),
        Collection(key="B", name="B", parent_key=None, num_items=4, depth=0),
    ]
    assert expand_with_subcollections(cols, ["A"]) == ["A", "A1", "A1a"]
    assert expand_with_subcollections(cols, ["A", "A1", "B"]) == ["A", "A1", "A1a", "B"]
