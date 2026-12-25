# Output Contract, Deliverables & 3-Way Exception Taxonomy

## 1. Authoritative Files Delivered to `OUTPUT_DIR`
| File | Description |
|---|---|
| `presentation.pptx` (or contract-declared `.pptx`) | Natively editable PowerPoint presentation preserving target master/layouts/theme and embedded speaker notes |
| `result.json` | Slim, duplicate-free, contract-projected structured result matching all required keys, types, enums, and nested `additionalProperties: false` schemas |
| `evidence_map.md` | Page-level traceability table mapping each slide's claim, stage, visuals (`visual_type`), paper anchors, and attribution |
| `speaker_notes.md` | Standalone presenter coaching script with transitions, emphasis, caveats, Q&A backups, and speaking time totals |
| `render_and_version_log.json` | Source/template/PPTX/PDF/PNG SHA-256 hashes, template fidelity, font audit, blank-page visual audit, and 3-way issue classification |
| `presentation.pdf` & `preview-001.png ..` | Real LibreOffice PDF + raster previews (emitted only when `soffice` succeeds; never fabricated) |
| Custom `expected_files` / `extra_files` | Any additional contract-required deliverables (e.g., `talk_outline.md`, `evidence_map.json`, `validation.json`) emitted atomically via `deck_spec.json` `extra_files` or contract matching |

Internal build telemetry (`evidence.json`, `replay.json`, `render.json`, `validation.json`, `evidence_map.json`) is retained cleanly in `WORK_DIR/revN/` and verified via `verify.py --work-dir`.

## 2. Explicit 3-Way Limitation Classification
Every run separates issues cleanly into three distinct buckets inside `result.json`, `evidence_map.md`, and `render_and_version_log.json`:
- **`missing_materials`**: Absent external `.pptx`/`.potx` template (built-in 16:9 academic template applied), missing optional figures/fonts, or omitted source slides.
- **`cannot_determine`**: Companion `Author Correction / Erratum` notices, scanned/low-text PDF pages, `renderer_unavailable` when `soffice` is absent (never fabricates PDF/PNG and never falsely downgrades valid PPTX), text-only visual inspection limits, and experimental scope caveats.
- **`execution_failures`**: Encrypted/corrupt/unreadable primary PDF refusal (zero fabricated slides), real LibreOffice conversion error, broken template chain, or hard quality-gate failures.

## 3. Honest Status Semantics
- `completed` / `success` / `ok` / `ready` (matched to declared `status_enum`): All scientific, template, content-completeness, WCAG, and contract checks pass with zero blocking flags.
- `partial`: Usable presentation produced, but blocking flags, missing required PDF, or partial source extraction remain.
- `refused` (or custom contract refusal enum such as `cannot_deliver` / `failed` / `rejected`): Primary source is encrypted, corrupt, truncated, or missing; `probe.py --out` writes an honest contract-compliant refusal `result.json` + `evidence_map.md` with zero fabricated `.pptx` files.
