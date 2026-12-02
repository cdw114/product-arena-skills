# Output contract

## 1. Required deliverables

`/app/output/result.json`, `/app/output/notes.md`, and `/app/output/validation.json`.
All three are written on every run, including `refused`, so the output directory
is never empty.

```json
{
  "case_id": "string — from case.json when present, else the output parent dir name",
  "input": {
    "case_json": {},
    "source_pdf": "absolute path",
    "paper_title": "detected or metadata title when available",
    "pages": 15,
    "heading_method": "outline | outline+font | font-size+pattern | markdown | structured-json | jats-xml | none"
  },
  "run_status": {
    "status": "success | partial | cannot_determine | refused",
    "reason": "string or null",
    "problems": ["..."],
    "generated_at": "ISO 8601 UTC",
    "skill": "paper-structured-notes",
    "stage": "build_notes"
  },
  "result": {
    "paper_card": [
      {"field": "research_question", "description": "...", "status": "filled|missing",
       "value": "...", "source": "reported|not_reported|uncertain|conflicting",
       "evidence": [{"anchor": "p2:b1", "quote": "...", "page": 2, "verified": "ok",
                     "location_exists": true, "quote_matched": true}],
       "note": null}
    ],
    "sections": [],
    "knowledge_points": [],
    "answers": [],
    "paper_type": "empirical | theoretical | review | mixed",
    "findings": [],
    "figures_in_paper": [],
    "figures_referenced": []
  },
  "evidence": {
    "anchor_format": "p{page}:b{block}, with a verbatim quote for content verification",
    "verification": {"anchors_checked": 0, "anchors_ok": 0, "anchors_coarse": 0,
                     "anchors_failed": 0, "failures": []},
    "coverage": {
      "body_sections_total": 0, "body_sections_covered": 0,
      "section_alignment_issue": null,
      "sections_missing": [], "unknown_section_ids": [],
      "card_fields_filled": 0, "card_fields_total": 8,
      "figures_total": 0, "figures_referenced": 0,
      "knowledge_points": 0, "required_question_ids": [], "questions_missing": [],
      "answers_incomplete": [], "questions_unresolved": [], "required_output_fields": [],
      "output_fields_missing": [], "output_schema_errors": []
    },
    "section_map": []
  },
  "uncertainty": {
    "not_reported_fields": [], "uncertain_fields": [], "conflicting_fields": [],
    "unverified_items": [], "duplicate_kp_ids": [], "duplicate_kp_terms": [],
    "figures_without_caption_read": [], "fidelity_issues": [],
    "case_output_reasons": {}, "agent_declared": [], "notes_on_extraction": []
  },
  "change_log": []
}
```

## 2. Companion files

| file | role |
|---|---|
| `notes.md` | human-readable version rendered in the task/draft language with verbatim quote excerpts |
| `validation.json` | audit record: anchors, failures (with `suggested_anchor`), coverage, `fidelity_issues`, warnings |
| `work/skeleton.json` | kept in the work dir (not `/app/output`) — holds extracted sections, blocks, figures, and tables |

## 3. Case contracts and Harbor auto-projection

`prepare.py`, `build_notes.py`, and `audit.py` share `contract_utils.py`, which
supports:
- `output_contract` as a list of field names/descriptors;
- JSON Schema (`required`, `required_fields`, `properties`, `schema`, nested `properties`);
- plain field-to-type/description maps (`{"paper_title": "string", ...}`);
- top-level `output_fields`, `required_fields`, `expected_fields`.

When declared in `output_contract` and not overridden via `case_outputs`,
`contract_utils.py` auto-projects standard Harbor aliases at the root:
- `status` / `status_reason` (kept synchronized with finalized `run_status`);
- `changes` (from `change_log`) and `sources` (from `input`);
- `paper_title` / `title`, `summary`, `notes_md`, `artifacts`, `sections`,
  `knowledge_points`, `answers`/`qa`, `findings`/`key_findings`, and `paper_card`
  (converted to a field-keyed dict if the contract specifies `type: "object"`).

Custom contract fields go in `case_outputs` (nested dicts or dotted paths).
Values cannot overwrite reserved diagnostic top-level blocks (`run_status`,
`evidence`, `uncertainty`, `input`), but declared paths under `result.*` or
custom root keys are applied cleanly. A required field may be `null` when its
specific reason is given in `case_output_reasons`.

Both `build_notes.py` and `audit.py` validate `type`, `enum`, `const`, `nullable`,
`minLength`/`maxLength`, `minItems`/`maxItems`, `minProperties`, nested `items`/
`properties`/`required`, and file-path existence under the output directory.

## 4. Status semantics

| Status | Meaning |
|---|---|
| `success` | Body sections and card covered, required questions/fields accounted for, anchors and numeric values verified |
| `partial` | Usable draft with gaps, failed checks, or `heading_method: none` |
| `cannot_determine` | Supplied material cannot answer the task |
| `refused` | No usable material, for example a locked PDF or unreadable scan |

Declared `partial`, `cannot_determine`, and `refused` statuses are never
promoted to `success`.
