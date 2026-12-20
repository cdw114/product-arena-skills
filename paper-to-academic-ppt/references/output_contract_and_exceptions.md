# Output Contract, Companion Artifacts & 3-Way Exception Taxonomy

## 1. Files Written to `/app/output`
| File | Description |
|---|---|
| `presentation.pptx` (or contract-declared `.pptx`) | Natively editable PowerPoint presentation preserving target master/layouts/theme and embedded speaker notes |
| `result.json` | Contract-projected structured result matching all required keys, types, enums, and `additionalProperties: false` rules |
| `evidence_map.md` & `evidence_map.json` | Page-level traceability table mapping each slide's claim, stage, visuals (`visual_type`), paper anchors, and attribution |
| `speaker_notes.md` (+ `speaker.md`) | Standalone presenter coaching script with transitions, emphasis, caveats, Q&A backups, and speaking time totals |
| `render_and_version_log.json` (+ `render.json`) | Source/template/PPTX/PDF/PNG SHA-256 hashes, template fidelity, font substitution audit, blank-page visual audit, and PDF text parity |
| `validation.json` & `evidence.json` | Machine-readable quality-gate, geometry, WCAG contrast, content-completeness, and 3-way limitation records |
| `presentation.pdf` & `preview-001.png ..` | Real LibreOffice PDF + `pdftoppm`/PyMuPDF raster previews (emitted only when `soffice` succeeds; never fabricated) |

## 2. Explicit 3-Way Limitation Classification
Every run separates issues cleanly into three distinct buckets inside `result.json`, `evidence_map.md`, and `render_and_version_log.json`:
- **`missing_materials`**: Absent external `.pptx`/`.potx` template (built-in 16:9 academic template applied), missing optional figures/fonts, or omitted source slides.
- **`cannot_determine`**: Companion `Author Correction / Erratum` notices, scanned/low-text PDF pages, `renderer_unavailable` when `soffice` is absent (never fabricates PDF/PNG and never falsely downgrades valid PPTX), and agent-declared experimental scope caveats.
- **`execution_failures`**: Encrypted/corrupt/unreadable primary PDF refusal (`status="refused"`, zero fabricated slides), real LibreOffice conversion error, broken template chain, or hard scientific-gate failures.

## 3. Honest Status Semantics
- `completed` / `success` (matched to declared `status_enum`): All scientific, template, content-completeness, WCAG, and contract checks pass with zero blocking flags.
- `partial`: Usable presentation produced, but blocking flags, missing required PDF, or partial source extraction remain.
- `refused`: Primary source is encrypted, corrupt, or missing; `probe.py --out` writes an honest refusal `result.json` + `evidence_map.md` with zero fabricated `.pptx` files.
