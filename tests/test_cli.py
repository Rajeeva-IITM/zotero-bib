"""End-to-end CLI flow tests with mocked Zotero client and prompts."""

from __future__ import annotations

from pathlib import Path

from zotero_bib import cli
from zotero_bib.bibtex import BibMetadata, parse_metadata, split_entries
from zotero_bib.zotero import Collection, UserInfo


class FakeZoteroClient:
    col1_bib = "@article{shared2024, title={Shared}}\n@article{gen2024, title={Genomics}}"
    col2_bib = "@article{shared2024, title={Shared}}\n@article{sae2025, title={SAE}}"
    all_bib = "@article{all2024, title={Everything}}"
    last_instance: FakeZoteroClient | None = None

    def __init__(self, api_key: str) -> None:
        self.api_key = api_key
        self.fetched: list[tuple[int, str | None, str]] = []
        FakeZoteroClient.last_instance = self

    def get_key_info(self) -> UserInfo:
        return UserInfo(user_id=123, username="alice", has_library_access=True)

    def list_collections(self, user_id: int) -> list[Collection]:
        return [
            Collection(key="COL1", name="Genomics", parent_key=None, num_items=2, depth=0),
            Collection(key="COL2", name="SAEs", parent_key="COL1", num_items=1, depth=1),
        ]

    def fetch_bibliography(
        self,
        user_id: int,
        collection_key: str | None = None,
        *,
        fmt: str = "biblatex",
        on_progress=None,
    ) -> str:
        self.fetched.append((user_id, collection_key, fmt))
        if collection_key == "COL1":
            return self.col1_bib
        if collection_key == "COL2":
            return self.col2_bib
        return self.all_bib

    def close(self) -> None:
        pass


def test_cli_export_all_non_interactive(tmp_path: Path) -> None:
    out_file = tmp_path / "refs.bib"
    code = cli.run(
        ["--api-key", "abc", "--all", "-o", str(out_file)],
        client_factory=FakeZoteroClient,
    )
    assert code == 0
    content = out_file.read_text(encoding="utf-8")
    assert "@article{all2024," in content
    assert parse_metadata(content) == BibMetadata(
        export_all=True,
        collections=(),
        fmt="biblatex",
        recursive=False,
    )


def test_cli_interactive_multi_collection_deduplicates(tmp_path: Path, monkeypatch) -> None:
    out_file = tmp_path / "presentation.bib"
    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL1", "COL2"])
    monkeypatch.setattr(cli, "prompt_output_path", lambda default="references.bib": out_file)

    code = cli.run(["--api-key", "abc"], client_factory=FakeZoteroClient)
    assert code == 0
    content = out_file.read_text(encoding="utf-8")
    assert content.count("@article{shared2024,") == 1
    assert "@article{gen2024," in content
    assert "@article{sae2025," in content
    assert parse_metadata(content) == BibMetadata(
        export_all=False,
        collections=("COL1", "COL2"),
        fmt="biblatex",
        recursive=False,
    )


def test_cli_prompts_and_saves_key_when_missing(tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "config.toml"
    out_file = tmp_path / "out.bib"
    monkeypatch.delenv("ZOTERO_API_KEY", raising=False)
    monkeypatch.setattr(cli, "resolve_api_key", lambda cli_key: (None, None))
    monkeypatch.setattr(cli, "prompt_api_key", lambda: "fresh-key")
    monkeypatch.setattr(
        cli,
        "save_api_key",
        lambda key: cfg.write_text(f'api_key = "{key}"\n', encoding="utf-8") or cfg,
    )

    code = cli.run(["--all", "-o", str(out_file)], client_factory=FakeZoteroClient)
    assert code == 0
    assert 'api_key = "fresh-key"' in cfg.read_text(encoding="utf-8")
    assert out_file.is_file()


def test_cli_update_reuses_saved_metadata_and_preserves_manual_entries(
    tmp_path: Path,
    monkeypatch,
) -> None:
    out_file = tmp_path / "references.bib"
    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL1"])
    monkeypatch.setattr(cli, "prompt_output_path", lambda default="references.bib": out_file)

    # Initial export with bibtex format.
    code = cli.run(["--api-key", "abc", "--format", "bibtex"], client_factory=FakeZoteroClient)
    assert code == 0

    # User adds a manual entry to the exported file.
    original = out_file.read_text(encoding="utf-8")
    out_file.write_text(
        original + "\n@misc{manual2023, title={Local Note}}\n",
        encoding="utf-8",
    )

    # Zotero collection COL1 gets an updated entry and a brand-new entry.
    class UpdatedClient(FakeZoteroClient):
        col1_bib = (
            "@article{shared2024, title={Shared}}\n"
            "@article{gen2024, title={Genomics Revised}}\n"
            "@article{new2026, title={Brand New}}"
        )

    # Refresh with one command without needing any prompts.
    monkeypatch.setattr(
        cli,
        "prompt_collections",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("should not prompt")),
    )
    code = cli.run(["--api-key", "abc", "-u", str(out_file)], client_factory=UpdatedClient)
    assert code == 0

    updated_content = out_file.read_text(encoding="utf-8")
    assert UpdatedClient.last_instance is not None
    assert UpdatedClient.last_instance.fetched == [(123, "COL1", "bibtex")]

    entries = split_entries(updated_content)
    assert [e.key for e in entries] == ["shared2024", "gen2024", "manual2023", "new2026"]
    assert "Genomics Revised" in updated_content
    assert "Local Note" in updated_content
    assert "Brand New" in updated_content
    assert parse_metadata(updated_content) == BibMetadata(
        export_all=False,
        collections=("COL1",),
        fmt="bibtex",
        recursive=False,
    )


def test_cli_update_defaults_to_references_bib_in_cwd(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    out_file = tmp_path / "references.bib"
    assert cli.run(["--api-key", "abc", "--all"], client_factory=FakeZoteroClient) == 0

    class UpdatedAllClient(FakeZoteroClient):
        all_bib = "@article{all2024, title={Everything v2}}\n@article{extra2026, title={Extra}}"

    assert cli.run(["--api-key", "abc", "--update"], client_factory=UpdatedAllClient) == 0
    content = out_file.read_text(encoding="utf-8")
    assert "Everything v2" in content
    assert "@article{extra2026," in content


def test_cli_update_without_metadata_prompts_and_saves_metadata(
    tmp_path: Path,
    monkeypatch,
) -> None:
    out_file = tmp_path / "legacy.bib"
    out_file.write_text("@misc{manual2020, title={Legacy Manual}}\n", encoding="utf-8")
    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL2"])

    code = cli.run(["--api-key", "abc", "-u", str(out_file)], client_factory=FakeZoteroClient)
    assert code == 0
    content = out_file.read_text(encoding="utf-8")
    assert "@misc{manual2020," in content
    assert "@article{sae2025," in content
    assert parse_metadata(content) == BibMetadata(
        export_all=False,
        collections=("COL2",),
        fmt="biblatex",
        recursive=False,
    )


def test_cli_update_with_select_preselects_remembered_collections(
    tmp_path: Path,
    monkeypatch,
) -> None:
    out_file = tmp_path / "refs.bib"
    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL1"])
    assert cli.run(["--api-key", "abc", "-o", str(out_file)], client_factory=FakeZoteroClient) == 0

    seen_preselected: list[set[str]] = []

    def fake_prompt(cols, *, preselected=None):
        seen_preselected.append(set(preselected or ()))
        return ["COL1", "COL2"]

    monkeypatch.setattr(cli, "prompt_collections", fake_prompt)
    code = cli.run(
        ["--api-key", "abc", "-u", str(out_file), "--select"],
        client_factory=FakeZoteroClient,
    )
    assert code == 0
    assert seen_preselected == [{"COL1"}]
    content = out_file.read_text(encoding="utf-8")
    assert "@article{gen2024," in content
    assert "@article{sae2025," in content
    assert parse_metadata(content) == BibMetadata(
        export_all=False,
        collections=("COL1", "COL2"),
        fmt="biblatex",
        recursive=False,
    )


def test_cli_interactive_merge_into_existing_file_unions_metadata(
    tmp_path: Path,
    monkeypatch,
) -> None:
    out_file = tmp_path / "refs.bib"
    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL1"])
    assert cli.run(["--api-key", "abc", "-o", str(out_file)], client_factory=FakeZoteroClient) == 0

    # Run normal interactive mode again, select COL2, and choose "update" when file exists.
    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL2"])
    monkeypatch.setattr(cli, "prompt_existing_file_action", lambda path: "update")

    code = cli.run(["--api-key", "abc", "-o", str(out_file)], client_factory=FakeZoteroClient)
    assert code == 0
    content = out_file.read_text(encoding="utf-8")
    assert "@article{gen2024," in content
    assert "@article{sae2025," in content
    assert parse_metadata(content) == BibMetadata(
        export_all=False,
        collections=("COL1", "COL2"),
        fmt="biblatex",
        recursive=False,
    )


def test_cli_update_missing_file_returns_error(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.bib"
    code = cli.run(["--api-key", "abc", "-u", str(missing)], client_factory=FakeZoteroClient)
    assert code == 1


def test_cli_update_skips_deleted_collection_and_refreshes_remaining(
    tmp_path: Path,
    monkeypatch,
) -> None:
    out_file = tmp_path / "refs.bib"
    out_file.write_text(
        '% zotero-bib: {"version": 1, "format": "biblatex", "all": false, '
        '"collections": ["DELETED_COL", "COL2"], "recursive": false}\n\n'
        "@misc{manual2021, title={Keep Me}}\n",
        encoding="utf-8",
    )
    code = cli.run(["--api-key", "abc", "-u", str(out_file)], client_factory=FakeZoteroClient)
    assert code == 0
    content = out_file.read_text(encoding="utf-8")
    assert "@misc{manual2021," in content
    assert "@article{sae2025," in content
    assert parse_metadata(content) == BibMetadata(
        export_all=False,
        collections=("COL2",),
        fmt="biblatex",
        recursive=False,
    )


def test_cli_update_auto_detects_single_bib_file_in_cwd(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    out_file = tmp_path / "thesis.bib"
    assert (
        cli.run(
            ["--api-key", "abc", "--all", "-o", str(out_file)],
            client_factory=FakeZoteroClient,
        )
        == 0
    )

    class UpdatedAllClient(FakeZoteroClient):
        all_bib = "@article{all2024, title={Updated Thesis Ref}}"

    assert cli.run(["--api-key", "abc", "-u"], client_factory=UpdatedAllClient) == 0
    assert "Updated Thesis Ref" in out_file.read_text(encoding="utf-8")


def test_cli_interactive_cancel_leaves_existing_file_untouched(
    tmp_path: Path,
    monkeypatch,
) -> None:
    out_file = tmp_path / "refs.bib"
    original = "@misc{keep, title={Untouched}}\n"
    out_file.write_text(original, encoding="utf-8")

    monkeypatch.setattr(cli, "prompt_collections", lambda cols: ["COL1"])
    monkeypatch.setattr(cli, "prompt_existing_file_action", lambda path: "cancel")

    code = cli.run(["--api-key", "abc", "-o", str(out_file)], client_factory=FakeZoteroClient)
    assert code == 0
    assert out_file.read_text(encoding="utf-8") == original
