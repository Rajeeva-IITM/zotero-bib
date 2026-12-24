# zotero-bib

A small CLI tool to export and update BibLaTeX/BibTeX (`.bib`) bibliographies from your Zotero library (great for Typst or LaTeX).

## Setup

```bash
pixi install
pixi run link-bin   # optional: symlink zotero-bib into ~/.local/bin
```

## Usage

```bash
zotero-bib                  # interactive picker -> export (or merge into existing .bib)
zotero-bib -o refs.bib      # export to a specific file
zotero-bib -u               # refresh references.bib (or the only .bib file in cwd)
zotero-bib -u refs.bib      # refresh a specific .bib file using its saved collections
zotero-bib -u --select      # update an existing .bib file and edit selected collections
zotero-bib --all            # export the entire library non-interactively
zotero-bib --recursive      # include nested subcollections
zotero-bib --format bibtex  # export BibTeX instead of BibLaTeX
zotero-bib --reset-key      # replace the saved Zotero API key
```

- **Auth:** Prompts for a read-only Zotero API key on first run and saves it to `~/.config/zotero-bib/config.toml` (`0600`). You can also pass `--api-key` or set `ZOTERO_API_KEY`.
- **Updating:** Exported `.bib` files store a `% zotero-bib: {...}` header remembering the selected collections and options. Running `-u` refreshes matching citation keys, appends new entries, and preserves manual or other existing entries.

## Tests

```bash
pixi run -e dev test
```
