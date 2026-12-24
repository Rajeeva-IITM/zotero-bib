"""BibLaTeX/BibTeX entry splitting, deduplication, metadata, and updating."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

_ENTRY_START_RE = re.compile(r"@([A-Za-z][A-Za-z0-9_-]*)\s*([{(])")
METADATA_PREFIX = "% zotero-bib: "
VALID_FORMATS = ("biblatex", "bibtex")


@dataclass(frozen=True)
class BibEntry:
    entry_type: str
    key: str
    raw: str
    body_normalized: str


@dataclass(frozen=True)
class BibMetadata:
    export_all: bool
    collections: tuple[str, ...] = ()
    fmt: str = "biblatex"
    recursive: bool = False


@dataclass(frozen=True)
class UpdateResult:
    bib_text: str
    total: int
    added: int
    updated: int
    unchanged: int
    preserved: int


def format_metadata_header(metadata: BibMetadata) -> str:
    """Serialize export source metadata as a BibLaTeX/BibTeX comment header."""
    payload = {
        "version": 1,
        "format": metadata.fmt,
        "all": metadata.export_all,
        "collections": [] if metadata.export_all else list(metadata.collections),
        "recursive": metadata.recursive,
    }
    return f"{METADATA_PREFIX}{json.dumps(payload)}"


def parse_metadata(bib_text: str) -> BibMetadata | None:
    """Parse the `% zotero-bib: {...}` metadata header from an existing .bib file."""
    for line in bib_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith(METADATA_PREFIX.strip()):
            raw_json = stripped[len(METADATA_PREFIX.strip()) :].strip()
            if not raw_json:
                return None
            try:
                data = json.loads(raw_json)
            except ValueError:
                return None
            if not isinstance(data, dict):
                return None

            export_all = data.get("all")
            if not isinstance(export_all, bool):
                return None

            raw_cols = data.get("collections", [])
            if not isinstance(raw_cols, list) or not all(
                isinstance(c, str) and c.strip() for c in raw_cols
            ):
                return None

            fmt = data.get("format", "biblatex")
            if fmt not in VALID_FORMATS:
                fmt = "biblatex"

            recursive = data.get("recursive", False)
            if not isinstance(recursive, bool):
                recursive = False

            collections = () if export_all else tuple(dict.fromkeys(c.strip() for c in raw_cols))
            if not export_all and not collections:
                return None

            return BibMetadata(
                export_all=export_all,
                collections=collections,
                fmt=fmt,
                recursive=recursive,
            )
        if stripped.startswith("@"):
            break
    return None


def merge_metadata(existing: BibMetadata | None, incoming: BibMetadata) -> BibMetadata:
    """Combine remembered metadata from an existing .bib file with a newly merged export."""
    if existing is None:
        return incoming
    export_all = existing.export_all or incoming.export_all
    if export_all:
        collections: tuple[str, ...] = ()
    else:
        collections = tuple(dict.fromkeys((*existing.collections, *incoming.collections)))
    return BibMetadata(
        export_all=export_all,
        collections=collections,
        fmt=incoming.fmt,
        recursive=existing.recursive or incoming.recursive,
    )


def with_metadata_header(bib_text: str, metadata: BibMetadata | None) -> str:
    """Prepend a metadata header to BibLaTeX/BibTeX text when metadata is provided."""
    if metadata is None or not bib_text.strip():
        return bib_text
    return f"{format_metadata_header(metadata)}\n\n{bib_text.lstrip()}"


def _strip_metadata_lines(bib_text: str) -> str:
    prefix = METADATA_PREFIX.strip()
    return "\n".join(
        line for line in bib_text.splitlines() if not line.strip().startswith(prefix)
    )


def _extract_directives(bib_text: str) -> list[str]:
    """Extract top-level @preamble and @string blocks so updates preserve them."""
    directives: list[str] = []
    cleaned = _strip_metadata_lines(bib_text)
    pos = 0
    length = len(cleaned)

    while pos < length:
        match = _ENTRY_START_RE.search(cleaned, pos)
        if match is None:
            break
        entry_type = match.group(1).lower()
        open_delim = match.group(2)
        close_delim = "}" if open_delim == "{" else ")"
        start_idx = match.start()
        body_start = match.end()

        end_idx = _find_matching_delimiter(cleaned, body_start, open_delim, close_delim)
        if end_idx is None:
            break
        pos = end_idx + 1
        if entry_type in ("preamble", "string"):
            directives.append(cleaned[start_idx : end_idx + 1].strip())

    return directives


def split_entries(bib_text: str) -> list[BibEntry]:
    """Split a BibLaTeX/BibTeX string into individual top-level entries."""
    cleaned = _strip_metadata_lines(bib_text)
    entries: list[BibEntry] = []
    pos = 0
    length = len(cleaned)

    while pos < length:
        match = _ENTRY_START_RE.search(cleaned, pos)
        if match is None:
            break

        entry_type = match.group(1).lower()
        open_delim = match.group(2)
        close_delim = "}" if open_delim == "{" else ")"
        start_idx = match.start()
        body_start = match.end()

        end_idx = _find_matching_delimiter(cleaned, body_start, open_delim, close_delim)
        if end_idx is None:
            break

        raw = cleaned[start_idx : end_idx + 1].strip()
        pos = end_idx + 1

        if entry_type in ("comment", "preamble", "string"):
            continue

        inner = cleaned[body_start:end_idx]
        comma_idx = inner.find(",")
        if comma_idx == -1:
            continue

        key = inner[:comma_idx].strip()
        if not key:
            continue

        body_norm = " ".join(inner[comma_idx + 1 :].split())
        entries.append(
            BibEntry(
                entry_type=entry_type,
                key=key,
                raw=raw,
                body_normalized=body_norm,
            )
        )

    return entries


def _deduplicate_entries(chunks: list[str]) -> list[BibEntry]:
    """Deduplicate entries across chunks and disambiguate colliding citation keys."""
    result: list[BibEntry] = []
    seen_exact: set[tuple[str, str]] = set()
    used_keys: set[str] = set()

    for chunk in chunks:
        for entry in split_entries(chunk):
            fingerprint = (entry.key, entry.body_normalized)
            if fingerprint in seen_exact:
                continue
            seen_exact.add(fingerprint)

            if entry.key in used_keys:
                new_key = _next_unique_key(entry.key, used_keys)
                raw = _replace_entry_key(entry.raw, entry.key, new_key)
                used_keys.add(new_key)
                result.append(
                    BibEntry(
                        entry_type=entry.entry_type,
                        key=new_key,
                        raw=raw,
                        body_normalized=entry.body_normalized,
                    )
                )
            else:
                used_keys.add(entry.key)
                result.append(entry)

    return result


def merge_biblatex(chunks: list[str]) -> tuple[str, int]:
    """Merge BibLaTeX chunks, dropping duplicates and disambiguating key collisions."""
    entries = _deduplicate_entries(chunks)
    if not entries:
        return "", 0
    return "\n\n".join(entry.raw for entry in entries) + "\n", len(entries)


def update_biblatex(
    existing_text: str,
    incoming_chunks: list[str],
    *,
    metadata: BibMetadata | None = None,
) -> UpdateResult:
    """Update an existing .bib file with fetched Zotero chunks.

    - Matching citation keys are updated in place when their type or body changed.
    - New citation keys are appended.
    - Existing entries not present in the incoming chunks (e.g. manual entries) are preserved.
    """
    existing_directives = _extract_directives(existing_text)
    existing_entries = split_entries(existing_text)
    incoming_entries = _deduplicate_entries(incoming_chunks)

    merged_entries: list[BibEntry] = list(existing_entries)
    index_by_key: dict[str, int] = {}
    for idx, entry in enumerate(merged_entries):
        index_by_key.setdefault(entry.key, idx)

    matched_indices: set[int] = set()
    added = 0
    updated = 0
    unchanged = 0

    for entry in incoming_entries:
        if entry.key in index_by_key:
            idx = index_by_key[entry.key]
            prev = merged_entries[idx]
            matched_indices.add(idx)
            if (prev.entry_type, prev.body_normalized) != (
                entry.entry_type,
                entry.body_normalized,
            ):
                merged_entries[idx] = entry
                updated += 1
            else:
                unchanged += 1
        else:
            index_by_key[entry.key] = len(merged_entries)
            merged_entries.append(entry)
            added += 1

    preserved = len(existing_entries) - len(matched_indices)

    sections: list[str] = []
    if metadata is not None and (merged_entries or existing_directives):
        sections.append(format_metadata_header(metadata))
    sections.extend(existing_directives)
    sections.extend(entry.raw for entry in merged_entries)

    bib_text = "\n\n".join(sections) + "\n" if sections else ""
    return UpdateResult(
        bib_text=bib_text,
        total=len(merged_entries),
        added=added,
        updated=updated,
        unchanged=unchanged,
        preserved=preserved,
    )


def _find_matching_delimiter(
    text: str,
    start: int,
    open_delim: str,
    close_delim: str,
) -> int | None:
    depth = 1
    i = start
    length = len(text)
    in_quotes = False

    while i < length:
        ch = text[i]
        if ch == "\\" and i + 1 < length:
            i += 2
            continue
        if ch == '"' and depth == 1:
            in_quotes = not in_quotes
        elif not in_quotes:
            if ch == open_delim:
                depth += 1
            elif ch == close_delim:
                depth -= 1
                if depth == 0:
                    return i
        i += 1
    return None


def _next_unique_key(base_key: str, used_keys: set[str]) -> str:
    suffix = 2
    while f"{base_key}_{suffix}" in used_keys:
        suffix += 1
    return f"{base_key}_{suffix}"


def _replace_entry_key(raw: str, old_key: str, new_key: str) -> str:
    match = _ENTRY_START_RE.match(raw)
    if match is None:
        return raw
    prefix = raw[: match.end()]
    rest = raw[match.end() :]
    return prefix + rest.replace(old_key, new_key, 1)
