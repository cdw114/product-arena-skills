# Schema Reference (`deck_spec.json` & `edit_patch.json`)

## 1. Track A — `deck_spec.json`

Top-level keys:
- `template` (string, optional): Absolute or input-relative path to `.pptx` or `.potx` template. `.potx` templates are converted cleanly to `.pptx` while preserving all masters, layouts, themes, and footers.
- `title` (string): Overall presentation title.
- `language` (string): `"zh"` or `"en"` (selects CJK vs Latin Linux font cleanly).
- `footer` (string, optional): Custom footer text (omitted automatically when the template master already renders a footer).
- `missing_materials` / `cannot_determine` / `execution_failures` (list of strings, optional): Honest exception records projected directly into `result.json`.
- `slides` (list of slide objects, required):

Each slide object:
- `role`: `"cover"` | `"content"` | `"conclusion"` (defaults to `"cover"` on slide 1, `"content"` otherwise).
- `title` (string): Crisp slide headline. Font size auto-fits to prevent single-character orphan wraps.
- `subtitle` (string, cover only): Concise subtitle below the accent rule.
- `meta` (string, cover only): Venue / citation / slide count & duration metadata line.
- `claim` (string, content/conclusion): One-sentence assertion displayed in the subtle accent banner.
- `bullets` (or alias `body`, list of strings): Concise points (`**Bold lead**: detail...`). Aim for 3–5 bullets per slide.
- `cards` (list of `{title, bullets}`, optional, for text-only slides): Renders 2–3 clean bordered academic cards.
- `visuals` (list of visual objects, optional — prefer 0 or 1 per slide):
  - **Image** (`type: "image"` or alias `policy: "cite_original"`):
    `{"type": "image", "path": "/app/work/figs/...", "caption": "Fig. 2 ...", "source": "paper.pdf p.3 Fig. 2", "dark_card": true}`
    (`dark_card` auto-activates on dark templates for light-background figures; `.pdf` vector figure paths are auto-rasterized at 300 DPI PNG).
  - **Native editable table** (`type: "table"` or alias `policy: "native_table"`):
    `{"type": "table", "headers": ["System", "FE (%)", "KIE"], "rows": [["CoPc", "60±3", "1.0±0.2"]], "caption": "Table 1 ...", "source": "paper.pdf p.5"}`
    (also accepts 2D array `table: [[headers...], [row1...]]`).
  - **Native editable OOXML chart** (`type: "chart"` or alias `policy: "redraw_from_data"`):
    `{"type": "chart", "chart_type": "bar|grouped_bar|hbar|line|scatter", "title": "...", "categories": [...], "series": [{"name": "...", "values": [...], "errors": [...]}], "xlabel": "...", "ylabel": "...", "caption": "...", "source": "..."}`
    (creates a true vector, data-bound PowerPoint `<c:chart>` with light/dark theme styling and optional OOXML error bars — zero `matplotlib` dependency).
- `notes` (string): Non-repetitive spoken delivery notes, figure guidance, caveats, and transition.
- `seconds` (integer): Planned speaking time for this slide.
- `sources` (list of strings): Grounding references (`paper.pdf p.X Fig. Y`, `manuscript.xml Table 1`, etc.).
- `from_slide` (integer/string, optional): Source slide index when migrating from `starting-deck.pptx`.
- `changes` (string, optional): Summary of changes relative to the starting draft.

---

## 2. Track B — `edit_patch.json`

Top-level keys:
- `locked_terms` (list of strings, optional): Scientific terms/symbols that must remain intact on any modified slide.
- `forbidden_values` (list of strings, optional): Erroneous old numbers/strings that must not remain on any modified slide.
- `operations` (list of operation objects, required):
  - `{"op": "replace_text", "slide": 2, "old": "8.99%", "new": "7.89%", "shape_name": "<optional>", "shape_id": null}`
    Handles matches split across multiple XML `<a:r>` runs while preserving original run styling.
  - `{"op": "set_title", "slide": 2, "text": "New concise assertion title"}`
  - `{"op": "set_shape_text", "slide": 2, "shape_name": "Body", "lines": ["Line 1", "Line 2"]}` (also accepts `shape_id`, `text`, or `bullets`).
  - `{"op": "patch_table", "slide": 2, "table_index": 0, "updates": [{"row": 1, "col": 2, "text": "7.89%"}]}`
  - `{"op": "set_notes", "slide": 2, "text": "Updated spoken delivery cues..."}` (notes-only edits leave `slideN.xml` byte-identical).
  - `{"op": "replace_image", "slide": 3, "image_path": "/app/work/figs/new.png", "caption": "Fig. 3 (Updated) ..."}` (writes a dedicated media part so shared images on untouched slides are never mutated, preserves natural aspect ratio, auto-rasterizes `.pdf` figures, and syncs nearby caption text).
  - `{"op": "add_slide", "clone_from": 2, "insert_after": 3, "title": "Additional Analysis", "bullets": ["Point 1", "Point 2"], "notes": "Spoken cues..."}` (clones layout into a fresh slide part while keeping all existing slides SHA-256 byte-identical).
  - `{"op": "delete_slides", "slides": [4]}`
  - `{"op": "reorder_slides", "order": [1, 3, 2, 4]}`
- `slide_sources` (dict mapping `"slide_number"` string to `{claim, sources, changes}`): Populates `evidence_map.json` and `result.json` cleanly.
