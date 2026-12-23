# Academic PPT Studio (`academic-ppt-studio` v4.0)

Dual-track scientific presentation generation, surgical in-place editing, and versioned iteration skill (pure Python 3.9+ stdlib OOXML core, optional `pymupdf`/`Pillow`/`matplotlib`/`libreoffice`).

## Capabilities
- **One-call intelligence probe (`scripts/studio_probe.py`)**: Extracts PDF physical pages, 300-DPI caption-excluded paper figures (with aspect-ratio & visual-type tags), JATS XML, LaTeX, DOCX, CSV, template palettes/slots, and starting-deck slide inventories (plus automatic `rev000_baseline/` snapshot).
- **Track A — Publication-grade generation (`scripts/studio_deck.py` + `scripts/studio_visuals.py`)**: 9 native OOXML layouts (`cover`, `kpi_cards`, `two_col_cards`, `three_col_cards`, `stacked_rows`, `process_flow`, `figure_split`, `two_figures`, `table_split`), 300-DPI `redraw_from_data` `matplotlib` charts with native-table fallback, WCAG AA academic 3-line tables, zero-drop composite layouts, non-repetitive structured speaker notes, and byte-exact template master/layout/theme inheritance.
- **Track B — Surgical in-place editing & iteration (`scripts/studio_edit.py` + `scripts/deck_editor.py`)**: Localized edits on `starting-deck.pptx` (`update_title`, `replace_body`, `update_notes`, `replace_image`, `insert_table`, `insert_chart`, `reorder_slides`, `delete_slides`, `insert_slide`) with SHA-256 verification that untouched slides, slideMasters, slideLayouts, and themes are byte-identical, plus `slide_diff.md/json`, `versions.json`, and lossless `rollback`.
- **Independent verification (`scripts/studio_verify.py` + `scripts/selfcheck.py`)**: Validates `result.json` contract compliance, ECMA-376 OOXML structure, template fidelity, surgical blast-radius isolation, speaker-notes presence, and render/PDF parity.

## Quick Verification
```bash
python3 -B scripts/selfcheck.py /tmp/academic_ppt_studio_check
```
