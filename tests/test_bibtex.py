"""Tests for BibLaTeX entry splitting, deduplication, metadata, and updating."""

from __future__ import annotations

from zotero_bib.bibtex import (
    BibMetadata,
    format_metadata_header,
    merge_biblatex,
    merge_metadata,
    parse_metadata,
    split_entries,
    update_biblatex,
    with_metadata_header,
)

ENTRY_A = """@article{smith2024,
  title = {A {Genomic} Language Model},
  author = {Smith, Jane},
  date = {2024},
}"""

ENTRY_A_UPDATED = """@article{smith2024,
  title = {A {Genomic} Language Model (Revised)},
  author = {Smith, Jane},
  date = {2024},
  doi = {10.1000/xyz},
}"""

ENTRY_B = """@inproceedings{doe2025,
  title = {Sparse Autoencoders for {DNA}},
  author = {Doe, Alex},
  date = {2025},
}"""

ENTRY_MANUAL = """@misc{manual2023,
  title = {Hand-Written Reference},
  author = {Author, Local},
  date = {2023},
}"""

ENTRY_A_COLLISION = """@article{smith2024,
  title = {A Different Paper by {Smith}},
  author = {Smith, Jane},
  date = {2024},
}"""


def test_split_entries_handles_nested_braces_and_comments() -> None:
    text = f"@comment{{ignored}}\n\n{ENTRY_A}\n\n{ENTRY_B}\n"
    entries = split_entries(text)
    assert [e.key for e in entries] == ["smith2024", "doe2025"]
    assert [e.entry_type for e in entries] == ["article", "inproceedings"]


def test_merge_biblatex_deduplicates_exact_matches() -> None:
    merged, count = merge_biblatex([f"{ENTRY_A}\n\n{ENTRY_B}", ENTRY_A])
    assert count == 2
    assert merged.count("@article{smith2024,") == 1
    assert merged.count("@inproceedings{doe2025,") == 1


def test_merge_biblatex_disambiguates_colliding_keys() -> None:
    merged, count = merge_biblatex([ENTRY_A, ENTRY_A_COLLISION])
    assert count == 2
    assert "@article{smith2024," in merged
    assert "@article{smith2024_2," in merged


def test_merge_biblatex_empty() -> None:
    assert merge_biblatex(["", "   \n"]) == ("", 0)


def test_metadata_roundtrip_and_invalid_cases() -> None:
    meta = BibMetadata(export_all=False, collections=("COL1", "COL2"), fmt="bibtex", recursive=True)
    header = format_metadata_header(meta)
    text = with_metadata_header(f"{ENTRY_A}\n", meta)

    assert text.startswith(header)
    assert parse_metadata(text) == meta

    all_meta = BibMetadata(export_all=True, collections=(), fmt="biblatex", recursive=False)
    assert parse_metadata(with_metadata_header(f"{ENTRY_A}\n", all_meta)) == all_meta

    assert parse_metadata(ENTRY_A) is None
    assert parse_metadata("% zotero-bib: {bad json\n" + ENTRY_A) is None
    assert parse_metadata('% zotero-bib: {"all": false, "collections": []}\n' + ENTRY_A) is None


def test_merge_metadata_unions_collections_and_flags() -> None:
    m1 = BibMetadata(export_all=False, collections=("COL1",), fmt="biblatex", recursive=False)
    m2 = BibMetadata(export_all=False, collections=("COL2", "COL1"), fmt="bibtex", recursive=True)
    merged = merge_metadata(m1, m2)
    assert merged == BibMetadata(
        export_all=False,
        collections=("COL1", "COL2"),
        fmt="bibtex",
        recursive=True,
    )

    m_all = BibMetadata(export_all=True, collections=(), fmt="biblatex", recursive=False)
    assert merge_metadata(m1, m_all).export_all is True
    assert merge_metadata(m1, m_all).collections == ()


def test_update_biblatex_updates_adds_and_preserves_manual_entries() -> None:
    existing = (
        '@string{JMLR = "Journal of Machine Learning Research"}\n\n'
        f"{ENTRY_MANUAL}\n\n{ENTRY_A}\n"
    )
    meta = BibMetadata(export_all=False, collections=("COL1",), fmt="biblatex", recursive=False)

    result = update_biblatex(
        existing,
        [f"{ENTRY_A_UPDATED}\n\n{ENTRY_B}"],
        metadata=meta,
    )

    assert result.total == 3
    assert result.added == 1
    assert result.updated == 1
    assert result.unchanged == 0
    assert result.preserved == 1
    assert '@string{JMLR = "Journal of Machine Learning Research"}' in result.bib_text
    assert parse_metadata(result.bib_text) == meta

    # Verify ordering: manual stays first, updated smith2024 stays in place, new doe2025 appended.
    entries = split_entries(result.bib_text)
    assert [e.key for e in entries] == ["manual2023", "smith2024", "doe2025"]
    assert "Revised" in result.bib_text
    assert "10.1000/xyz" in result.bib_text


def test_update_biblatex_reports_unchanged_when_identical() -> None:
    existing = f"{ENTRY_A}\n\n{ENTRY_MANUAL}\n"
    result = update_biblatex(existing, [ENTRY_A])
    assert result.total == 2
    assert result.added == 0
    assert result.updated == 0
    assert result.unchanged == 1
    assert result.preserved == 1
