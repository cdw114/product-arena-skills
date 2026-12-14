# Output Contract & Harbor Deliverables

## 1. Files Written to `/app/output`

Every `build` run writes the following auditable files under `/app/output` (and `prepare` writes an early checkpoint `result.json` + `validation.json` so `/app/output` is never empty):

| File | Purpose |
|---|---|
| `presentation.pptx` (or contract-declared `.pptx` name) | Natively editable PowerPoint presentation preserving template master/layouts/theme and embedded speaker notes |
| `result.json` | Canonical structured output + auto-projected Harbor `output_contract` fields |
| `evidence_map.json` / `evidence_map.md` | Page-level traceability table mapping each slide's claim, figures, and verbatim quotes to paper anchors (`p{page}:b{block}`) and gold checklist |
| `speaker_notes.md` | Standalone presenter script with transitions, emphasis cues, caveats, Q&A backups, and pacing budget |
| `render_and_version_log.json` | Source/template SHA-256 hashes, font audit, template compliance, tool versions, geometry/PNG metrics, and artifact manifest |
| `validation.json` | Full audit report (evidence, phantom refs, numbers/units, narrative density, anti-parrot, geometry, PNG visual checks, contract validation) |
| `preview.pdf` & `previews/slide_01.png` ... | Real LibreOffice PDF + `pdftoppm`/PyMuPDF PNG previews (only written when an actual office renderer succeeds; never fabricated) |

## 2. Canonical `result.json` Structure

```json
{
  "case_id": "string",
  "status": "success | partial | cannot_determine | refused",
  "status_reason": "string",
  "input": { "primary_paper": "...", "paper_title": "...", "template_pptx": "...", "constraints": {} },
  "sources": ["..."],
  "run_status": { "status": "...", "reason": "...", "problems": [], "generated_at": "...", "skill": "paper-to-academic-ppt", "stage": "build" },
  "result": {
    "deck_title": "...",
    "narrative_summary": "...",
    "narrative_arc": [],
    "slide_count": 10,
    "editable_presentation": { "pptx_path": "...", "pptx_sha256": "...", "speaker_notes_md": "...", "evidence_map_md": "..." },
    "slides": [],
    "page_evidence_map": [],
    "speaker_notes": [],
    "render_and_version_record": {}
  },
  "evidence": { "anchor_format": "p{page}:b{block} ...", "verification": { "anchors_checked": 0, "anchors_ok": 0, "anchors_failed": 0 } },
  "uncertainty": { "extraction_warnings": [], "build_warnings": [], "evidence_warnings": [], "missing_template_fonts": [], "agent_declared": [] },
  "change_log": []
}
```

## 3. Harbor Contract Auto-Projection

`contract_utils.py` parses `output_contract` (JSON Schema, field lists, plain key-type maps, `output_fields`, `required_fields`, `expected_fields`) from `/input/case.json` and auto-projects matching root keys (`presentation_path`, `pptx_path`, `pdf_preview_path`, `preview_images`, `slides`, `slide_count`, `evidence_map`, `speaker_notes`, `render_record`, `template_compliance`, `artifacts`, `sources`, `changes`, `status`, `status_reason`). Custom case fields can be provided via `deck_plan.json -> case_outputs` (with optional `case_output_reasons` for justified `null` values).

## 4. Honest Status Semantics

- `success`: Paper extracted cleanly, evidence & anchor audit passed with zero errors, `.pptx` reopened cleanly with zero geometry/editability defects, and `output_contract` passed.
- `partial`: Usable presentation built, but one or more audits failed, extraction was partial (e.g., scanned pages without OCR), rendering failed, or contract fields are incomplete.
- `cannot_determine`: Supplied source materials do not contain the information needed to fulfill the core request.
- `refused`: Unreadable/encrypted/missing primary paper; refusal checkpoint written immediately without fabricating slides.
