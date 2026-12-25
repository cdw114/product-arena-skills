# Page-Level Rubric & Recovery Guide

## 1. Core Quality Checklist

| # | Criterion | Requirement | Verified By |
|---|---|---|---|
| 1 | Deliverable & Export | Editable `.pptx` at exact `deliverable_filename` + headless LibreOffice PDF/PNG when available | `verify.py`, `render.json` |
| 2 | Master Inheritance | 100% SHA-256 match across `slideMasters`, `slideLayouts`, `theme` XML & `.rels` | `template_fidelity` |
| 3 | Native Object Retention | Cross-template `adapt_existing_slide` preserves native chart/`.xlsx`/media bytes & emits `comparison.json` | `ooxml_quality.native_parts_verified` |
| 4 | Factual & Visual Grounding | Every metric, unit, sample size, and figure/table ref grounded in source; schematics never labeled as data plots | `evidence.json`, `numeric_grounding` |
| 5 | Layout, Contrast & OOXML | Zero overlap/OOB, zero `normAutofit`/`spAutoFit` (`<a:noAutofit/>`), `<a:fld type="slidenum">`, WCAG `>= 4.5:1` | `ooxml_quality`, `contrast_checks` |
| 6 | Speaker Notes & Timing | Exact slide count & `seconds` budget; non-parrot presenter notes (`<= 82%` overlap unless `allow_verbatim_notes`) | `speaker_notes.md` |
| 7 | Three-Way Disclosure | `missing_materials` (missing source/external template), `cannot_determine` (untested scope, `renderer_unavailable`, text-only env), `execution_failures` (real build/data errors ONLY) | `result.json`, `validation.json` |
| 8 | Strict Contract & Refusal | Honors `additionalProperties: false`, `contract_values.json`, and arbitrary refusal `status_enum` with zero host-path leaks | `verify.py` |

## 2. Recovery Matrix

| Symptom / Flag | Action |
|---|---|
| `table overflow` / `overflow risk` | Condense rows/columns or shorten bullets in `deck_spec.json`; never enable AutoFit |
| `phantom ... reference` | Fix figure/table number or PDF page locator against `paper_digest.md` / `pages.txt` |
| `generic topic-only title` / `parrot` | Write an assertion title and coaching notes, or set `allow_generic_titles` / `allow_verbatim_notes: true` if task requires literal titles/scripts |
| `missing/invalid image ... SVG/WebP/TIFF` | Convert to 300-DPI PNG (`rsvg-convert` / `PIL` / `pdftoppm`) before `build` |
| `unmapped starting pages` | Trace source slides via `from: [n]` (only when `starting-deck` exists) or record dropped pages in `omissions` |
| Custom required contract key | Put verified JSON object in `rev1/contract_values.json` before `finalize` |
| `renderer_unavailable` | Keep normal completed status; record only in `cannot_determine` (never `execution_failures` or fake PDFs) |
