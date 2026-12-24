"""Interactive terminal CLI for exporting Zotero collections to BibLaTeX."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Collection as AbstractCollection
from collections.abc import Sequence
from pathlib import Path

import questionary
from rich.console import Console

from . import __version__
from .bibtex import (
    BibMetadata,
    UpdateResult,
    merge_biblatex,
    merge_metadata,
    parse_metadata,
    update_biblatex,
    with_metadata_header,
)
from .config import get_config_path, resolve_api_key, save_api_key
from .zotero import (
    Collection,
    UserInfo,
    ZoteroClient,
    ZoteroError,
    expand_with_subcollections,
)

ALL_LIBRARY = "__ALL_LIBRARY__"
DEFAULT_OUTPUT = "references.bib"
_UPDATE_DEFAULT = "__UPDATE_DEFAULT__"

console = Console()
err_console = Console(stderr=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zotero-bib",
        description="Query Zotero collections and generate or update a BibLaTeX bibliography for Typst.",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help=f"Output .bib file path (default: prompt, or {DEFAULT_OUTPUT} with --all).",
    )
    parser.add_argument(
        "-u",
        "--update",
        nargs="?",
        const=_UPDATE_DEFAULT,
        default=None,
        metavar="FILE",
        help=(
            "Update an existing .bib file in place (updates matching keys, adds new entries, "
            "and preserves other existing entries). Reuses saved collection metadata when available."
        ),
    )
    parser.add_argument(
        "--select",
        action="store_true",
        help="With --update, open the collection picker (pre-selecting saved collections).",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="Zotero API key for this run (overrides ZOTERO_API_KEY and saved config).",
    )
    parser.add_argument(
        "--reset-key",
        action="store_true",
        help="Prompt for a new Zotero API key and overwrite the saved config.",
    )
    parser.add_argument(
        "--format",
        choices=("biblatex", "bibtex"),
        default=None,
        help="Bibliography export format (default: biblatex, or remembered format with --update).",
    )
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Also include nested subcollections of any selected collection.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="export_all",
        help="Export the entire library without showing the interactive picker.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def format_collection_label(collection: Collection) -> str:
    item_word = "item" if collection.num_items == 1 else "items"
    if collection.depth == 0:
        return f"{collection.name} ({collection.num_items} {item_word})"
    indent = "  " * (collection.depth - 1)
    return f"{indent}↳ {collection.name} ({collection.num_items} {item_word})"


def prompt_api_key() -> str:
    key = questionary.password(
        "Enter your Zotero API key:",
        validate=lambda text: True if text.strip() else "API key cannot be empty.",
    ).ask()
    if key is None:
        raise KeyboardInterrupt
    return key.strip()


def prompt_collections(
    collections: list[Collection],
    *,
    preselected: AbstractCollection[str] | None = None,
) -> list[str]:
    selected_set = set(preselected) if preselected else set()
    choices = [
        questionary.Choice(
            title="★ All Library (entire personal library)",
            value=ALL_LIBRARY,
            checked=ALL_LIBRARY in selected_set,
        ),
        *[
            questionary.Choice(
                title=format_collection_label(col),
                value=col.key,
                checked=col.key in selected_set,
            )
            for col in collections
        ],
    ]
    selected = questionary.checkbox(
        "Select collection(s) to export:",
        choices=choices,
        instruction="(↑/↓ move, Space select, Enter confirm)",
        validate=lambda sel: True if sel else "Press Space to select at least one option.",
    ).ask()
    if selected is None:
        raise KeyboardInterrupt
    return selected


def prompt_output_path(default: str = DEFAULT_OUTPUT) -> Path:
    answer = questionary.text(
        "Output bibliography file:",
        default=default,
        validate=lambda text: True if text.strip() else "Output path cannot be empty.",
    ).ask()
    if answer is None:
        raise KeyboardInterrupt
    return Path(answer.strip())


def prompt_existing_bib_file(candidates: list[Path]) -> Path:
    choices = [
        questionary.Choice(title=path.name, value=path)
        for path in candidates
    ]
    selected = questionary.select(
        "Select bibliography file to update:",
        choices=choices,
    ).ask()
    if selected is None:
        raise KeyboardInterrupt
    return selected


def prompt_existing_file_action(output_path: Path) -> str:
    action = questionary.select(
        f"{output_path} already exists. How would you like to proceed?",
        choices=[
            questionary.Choice(
                title="Update / merge (update matching keys, add new entries, keep other existing entries)",
                value="update",
            ),
            questionary.Choice(
                title="Overwrite (replace the entire file)",
                value="overwrite",
            ),
            questionary.Choice(
                title="Cancel",
                value="cancel",
            ),
        ],
    ).ask()
    if action is None:
        raise KeyboardInterrupt
    return action


def _resolve_update_target(
    args: argparse.Namespace,
    parser: argparse.ArgumentParser,
) -> Path | None:
    """Resolve the target .bib path for --update mode, or return None on error."""
    explicit_update = None if args.update == _UPDATE_DEFAULT else Path(args.update)
    if explicit_update is not None and args.output is not None:
        if explicit_update != args.output:
            parser.error("Specify the target file with either --update FILE or -o/--output, not both.")
        target = explicit_update
    elif args.output is not None:
        target = args.output
    elif explicit_update is not None:
        target = explicit_update
    else:
        default_path = Path(DEFAULT_OUTPUT)
        if default_path.is_file():
            target = default_path
        else:
            candidates = sorted(p for p in Path.cwd().glob("*.bib") if p.is_file())
            if not candidates:
                err_console.print(
                    "[bold red]Error:[/bold red] No .bib file found in the current directory. "
                    "Pass a path with `zotero-bib -u <file.bib>`."
                )
                return None
            if len(candidates) == 1:
                target = candidates[0]
            elif args.export_all:
                err_console.print(
                    "[bold red]Error:[/bold red] Multiple .bib files found. "
                    "Specify which one to update with `zotero-bib -u <file.bib>`."
                )
                return None
            else:
                target = prompt_existing_bib_file(candidates)

    if not target.is_file():
        err_console.print(
            f"[bold red]Error:[/bold red] Bibliography file [bold]{target}[/bold] does not exist."
        )
        return None
    return target


def _connect_and_verify(
    api_key: str,
    *,
    client_factory: type[ZoteroClient] = ZoteroClient,
) -> tuple[ZoteroClient, UserInfo]:
    client = client_factory(api_key)
    try:
        user_info = client.get_key_info()
    except Exception:
        client.close()
        raise
    if not user_info.has_library_access:
        client.close()
        raise ZoteroError(
            "This Zotero API key does not have personal library read access. "
            "Enable 'Allow library access' in your Zotero key settings."
        )
    return client, user_info


def _fetch_chunks(
    client: ZoteroClient,
    user_info: UserInfo,
    *,
    export_all: bool,
    selected: list[str],
    collections: list[Collection],
    fmt: str,
    recursive: bool,
) -> list[str]:
    chunks: list[str] = []
    if export_all:
        with console.status(f"Fetching All Library ({fmt})...") as status:
            def _on_progress(fetched: int, total: int | None) -> None:
                if total is not None:
                    status.update(f"Fetching All Library ({fetched}/{total} items)...")

            chunks.append(
                client.fetch_bibliography(
                    user_info.user_id,
                    collection_key=None,
                    fmt=fmt,
                    on_progress=_on_progress,
                )
            )
    else:
        keys_to_fetch = (
            expand_with_subcollections(collections, selected)
            if recursive
            else selected
        )
        name_by_key = {col.key: col.name for col in collections}
        with console.status("Fetching bibliography...") as status:
            for idx, key in enumerate(keys_to_fetch, start=1):
                col_name = name_by_key.get(key, key)
                status.update(
                    f"Fetching [{idx}/{len(keys_to_fetch)}] {col_name}..."
                )
                chunks.append(
                    client.fetch_bibliography(
                        user_info.user_id,
                        collection_key=key,
                        fmt=fmt,
                    )
                )
    return chunks


def _format_update_summary(result: UpdateResult) -> str:
    parts: list[str] = []
    if result.added:
        parts.append(f"{result.added} added")
    if result.updated:
        parts.append(f"{result.updated} updated")
    if result.unchanged:
        parts.append(f"{result.unchanged} unchanged")
    if result.preserved:
        parts.append(f"{result.preserved} preserved")
    return ", ".join(parts)


def _write_update_result(
    output_path: Path,
    existing_text: str,
    chunks: list[str],
    metadata: BibMetadata,
) -> int:
    result = update_biblatex(existing_text, chunks, metadata=metadata)
    fetched_count = result.added + result.updated + result.unchanged
    if fetched_count == 0:
        console.print(
            f"[yellow]No bibliography entries found in Zotero for the selection; "
            f"leaving {output_path} unchanged.[/yellow]"
        )
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(result.bib_text, encoding="utf-8")

    summary = _format_update_summary(result)
    if result.added == 0 and result.updated == 0:
        console.print(
            f"[bold green]{output_path} is up to date[/bold green] "
            f"({result.total} entries: {summary})"
        )
    else:
        console.print(
            f"[bold green]Updated {output_path}[/bold green] "
            f"({result.total} total: {summary})"
        )
    return 0


def run(
    argv: Sequence[str] | None = None,
    *,
    client_factory: type[ZoteroClient] = ZoteroClient,
) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.select and args.export_all:
        parser.error("--select cannot be used together with --all.")

    is_update_mode = args.update is not None
    existing_text: str | None = None
    existing_meta: BibMetadata | None = None
    target_path: Path | None = None

    if is_update_mode:
        target_path = _resolve_update_target(args, parser)
        if target_path is None:
            return 1
        existing_text = target_path.read_text(encoding="utf-8")
        existing_meta = parse_metadata(existing_text)

    should_save_key = False
    if args.reset_key:
        api_key = prompt_api_key()
        should_save_key = True
    else:
        api_key, _source = resolve_api_key(args.api_key)
        if api_key is None:
            api_key = prompt_api_key()
            should_save_key = True

    with console.status("Connecting to Zotero..."):
        client, user_info = _connect_and_verify(api_key, client_factory=client_factory)

    try:
        if should_save_key:
            cfg_path = save_api_key(api_key)
            console.print(f"[dim]Saved API key to {cfg_path}[/dim]")

        user_label = user_info.username or str(user_info.user_id)
        console.print(f"[green]Connected[/green] as [bold]{user_label}[/bold]")

        collections: list[Collection] = []

        if is_update_mode:
            assert target_path is not None
            assert existing_text is not None
            output_path = target_path
            fmt = args.format or (existing_meta.fmt if existing_meta else "biblatex")
            recursive = args.recursive or (existing_meta.recursive if existing_meta else False)

            if args.export_all:
                selected = [ALL_LIBRARY]
            elif existing_meta is not None and not args.select:
                if existing_meta.export_all:
                    selected = [ALL_LIBRARY]
                    console.print(
                        f"[dim]Updating {output_path} from remembered source: All Library ({fmt})[/dim]"
                    )
                else:
                    with console.status("Fetching collections..."):
                        collections = client.list_collections(user_info.user_id)
                    available_keys = {col.key for col in collections}
                    valid_keys = [k for k in existing_meta.collections if k in available_keys]
                    for missing in existing_meta.collections:
                        if missing not in available_keys:
                            console.print(
                                f"[yellow]Warning:[/yellow] Saved collection '{missing}' "
                                "no longer exists in Zotero; skipping."
                            )
                    if valid_keys:
                        selected = valid_keys
                        name_by_key = {col.key: col.name for col in collections}
                        labels = ", ".join(name_by_key.get(k, k) for k in valid_keys)
                        console.print(
                            f"[dim]Updating {output_path} from remembered collection(s): "
                            f"{labels} ({fmt})[/dim]"
                        )
                    elif not collections:
                        console.print(
                            "[yellow]No collections found in your library; updating from All Library.[/yellow]"
                        )
                        selected = [ALL_LIBRARY]
                    else:
                        console.print(
                            "[yellow]None of the saved collections still exist in Zotero; "
                            "select collection(s) to update from.[/yellow]"
                        )
                        selected = prompt_collections(collections)
            else:
                with console.status("Fetching collections..."):
                    collections = client.list_collections(user_info.user_id)
                if existing_meta is None:
                    console.print(
                        f"[dim]No saved Zotero metadata found in {output_path}; "
                        "select collection(s) to merge.[/dim]"
                    )
                if not collections:
                    console.print(
                        "[yellow]No collections found in your library; updating from All Library.[/yellow]"
                    )
                    selected = [ALL_LIBRARY]
                elif existing_meta is not None:
                    preselected = (
                        {ALL_LIBRARY}
                        if existing_meta.export_all
                        else set(existing_meta.collections)
                    )
                    selected = prompt_collections(collections, preselected=preselected)
                else:
                    selected = prompt_collections(collections)

            export_all = ALL_LIBRARY in selected
            next_meta = BibMetadata(
                export_all=export_all,
                collections=() if export_all else tuple(selected),
                fmt=fmt,
                recursive=recursive,
            )
            chunks = _fetch_chunks(
                client,
                user_info,
                export_all=export_all,
                selected=selected,
                collections=collections,
                fmt=fmt,
                recursive=recursive,
            )
            return _write_update_result(output_path, existing_text, chunks, next_meta)

        # Normal export mode (may still merge into an existing file interactively).
        fmt = args.format or "biblatex"
        recursive = args.recursive

        if args.export_all:
            selected = [ALL_LIBRARY]
        else:
            with console.status("Fetching collections..."):
                collections = client.list_collections(user_info.user_id)

            if not collections:
                console.print(
                    "[yellow]No collections found in your library; exporting All Library.[/yellow]"
                )
                selected = [ALL_LIBRARY]
            else:
                selected = prompt_collections(collections)

        if args.output is not None:
            output_path = args.output
        elif args.export_all:
            output_path = Path(DEFAULT_OUTPUT)
        else:
            output_path = prompt_output_path(DEFAULT_OUTPUT)

        export_all = ALL_LIBRARY in selected
        incoming_meta = BibMetadata(
            export_all=export_all,
            collections=() if export_all else tuple(selected),
            fmt=fmt,
            recursive=recursive,
        )

        merge_into_existing = False
        if not args.export_all and output_path.is_file():
            action = prompt_existing_file_action(output_path)
            if action == "cancel":
                console.print("[dim]Cancelled.[/dim]")
                return 0
            if action == "update":
                merge_into_existing = True
                existing_text = output_path.read_text(encoding="utf-8")
                existing_meta = parse_metadata(existing_text)

        chunks = _fetch_chunks(
            client,
            user_info,
            export_all=export_all,
            selected=selected,
            collections=collections,
            fmt=fmt,
            recursive=recursive,
        )
    finally:
        client.close()

    if merge_into_existing:
        assert existing_text is not None
        merged_meta = merge_metadata(existing_meta, incoming_meta)
        return _write_update_result(output_path, existing_text, chunks, merged_meta)

    bib_text, entry_count = merge_biblatex(chunks)

    if entry_count == 0:
        console.print("[yellow]No bibliography entries found for the selection.[/yellow]")
        return 0

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(with_metadata_header(bib_text, incoming_meta), encoding="utf-8")

    console.print(
        f"[bold green]Wrote {entry_count} entries[/bold green] to [bold]{output_path}[/bold]"
    )
    console.print(f'[dim]Typst snippet:[/dim] #bibliography("{output_path.as_posix()}")')
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    try:
        code = run(argv)
    except KeyboardInterrupt:
        err_console.print("\n[dim]Cancelled.[/dim]")
        sys.exit(130)
    except ZoteroError as exc:
        err_console.print(f"[bold red]Error:[/bold red] {exc}")
        cfg = get_config_path()
        if cfg.is_file():
            err_console.print(
                "[dim]Tip: run `zotero-bib --reset-key` if your saved API key needs updating.[/dim]"
            )
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
