# `paper-to-academic-ppt` — Evidence-Mapped Research Paper to Academic Presentation Skill

An executable Agent Skill that converts a research paper (PDF, JATS XML, Markdown, LaTeX, or text) plus concrete presentation constraints (organizer `.pptx` template, optional starting deck, target audience, talk duration, and slide-count bounds) into a **natively editable, template-compliant, page-level evidence-traceable academic presentation** with non-repetitive speaker notes and rendered PDF/PNG previews.

## Core Design Principles

1. **Narrative Restructuring, Not Paragraph Dumping**: Rewrites linear paper prose into an Assertion-Evidence slide arc calibrated to audience and duration (`Cover -> Problem/Gap -> Method/Mechanism -> Quantitative Evidence -> Ablation/Comparison -> Limitations & Takeaway`).
2. **Zero Hallucinated Figures or Altered Numbers**: Extracts an anchored block index (`p{page}:b{block}`), a structured visual registry (`Fig. N` / `Table N` with automatic `schematic_or_diagram` vs `experimental_or_quantitative_plot` vs `table_quantitative` classification), and cropped high-DPI figure PNGs directly from the source paper.
3. **Deterministic Fact, Visual-Type, Attribution & Anti-Parrot Auditing**: Verifies verbatim quotes, blocks phantom figure references, flags schematic-as-experimental-data misuse, checks numeric/unit consistency (`%` vs `pp`, `mV` vs `V`), enforces `this_work` vs `prior_work`/`baseline` attribution, and rejects speaker notes that parrot slide bullets.
4. **Master/Layout-Native `.pptx` Engineering**: Opens organizer templates directly without overwriting SlideMasters, SlideLayouts, theme colors, logos, or footers; supports both create-from-template and edit/adapt starting-deck workflows (`keep_existing`, `update_existing`, `create_new`); prevents OOXML `<a:xfrm>` collapsed placeholders, image aspect-ratio distortion, and invisible auto-shrunk micro-fonts.
5. **Real Rendering & Honest Provenance**: Runs LibreOffice (`soffice`) + `pdftoppm`/PyMuPDF to emit `preview.pdf` and `previews/slide_XX.png`, audits slide geometry and rendered pixels, and records exact tool provenance without ever fabricating unavailable previews or unreadable PDFs.

## Package Directory Layout

```text
.
├── SKILL.md                             # Concise Agent entry point with YAML frontmatter
├── SUBMISSION.md                        # Competition summary (好任务 / 好作品 / 好效果)
├── README.md                            # Full usage, dependency, architecture & maintenance guide
├── requirements.txt                     # Python & optional system renderer dependencies
├── scripts/
│   ├── run.py                           # Unified CLI: prepare | inspect | crop | build | check
│   ├── contract_utils.py                # Harbor case/output_contract parser, projector & validator
│   ├── paper_extract.py                 # Multi-backend PDF/XML/MD/TeX parser & smart figure cropper
│   ├── template_inspect.py              # .pptx master/layout/theme/font & starting-deck analyzer
│   ├── deck_builder.py                  # Template-preserving editable .pptx builder & adapter
│   ├── evidence_audit.py                # Verbatim anchor, phantom ref, numeric/unit & anti-parrot auditor
│   ├── render_audit.py                  # LibreOffice PDF/PNG renderer + geometry & pixel auditor
│   └── make_demo_template.py            # Pure-Python generator for a 16:9 academic demo template
├── references/
│   ├── deck_plan_schema.md              # Full JSON schema for work/deck_plan.json & adapt mode
│   ├── narrative_and_layout_rules.md    # Audience/time pacing, density budgets & note guidelines
│   ├── output_contract.md               # /app/output deliverables, result.json & status semantics
│   └── edge_cases_and_recovery.md       # Encrypted/scanned PDFs, formula images, missing fonts/slots
└── examples/
    ├── minimal_case.json                # Illustrative input case (not a formal benchmark case)
    ├── minimal_deck_plan.json           # Illustrative assertion-evidence deck plan
    ├── minimal_result_example.json      # Illustrative output JSON (marked is_example: true)
    └── minimal_usage.md                 # Step-by-step minimal invocation walkthrough
```

## Dependencies & Installation

- **Python**: 3.10+ (`python-pptx`, `pymupdf`, `pdfplumber`, `pypdf`, `Pillow`, `numpy`, `lxml`, `PyYAML`). Install via:
  ```sh
  pip install -r requirements.txt
  ```
- **Optional System Tools** (auto-discovered from `PATH` and `environment/resources.yaml`; graceful degradation if absent):
  - `soffice` / `libreoffice` — `.pptx -> preview.pdf` rendering
  - `pdftoppm` (or `pymupdf` fallback) — `preview.pdf -> previews/slide_XX.png` rasterization
  - `fc-list` — system font discovery for missing template font detection
  - `tesseract` — OCR fallback for scanned / image-only PDF pages

## Quick Start

```sh
# 1. Extract paper structure, visual registry, cropped figures & template profile
python -B scripts/run.py prepare --case /input/case.json --work /app/work --out /app/output

# 2. Inspect sections, visuals, tables, and template layouts
python -B scripts/run.py inspect --work /app/work --overview
python -B scripts/run.py inspect --work /app/work --visuals
python -B scripts/run.py inspect --work /app/work --template

# 3. Optional manual figure/equation crop refinement
python -B scripts/run.py crop --work /app/work --page 3 --bbox 0.05,0.08,0.95,0.52 --name fig1_clean.png

# 4. Write /app/work/deck_plan.json, then build editable .pptx, render previews & audit
python -B scripts/run.py build --work /app/work --out /app/output

# 5. Final Harbor contract & geometry check
python -B scripts/run.py check --out /app/output --case /input/case.json
```

## Scope, Limitations & Failure Handling

- **In scope**: Paper-to-slide narrative restructuring, slide assertion/density design, exact paper figure/table cropping & citation, template-preserving editable `.pptx` generation & starting-deck adaptation, non-repetitive speaker notes, page-level evidence mapping, and export rendering verification.
- **Out of scope**: Re-drawing or beautifying raw scientific figures from scratch, generating independent deep-reading critiques outside the paper, or polishing manuscript prose.
- **Known limits & honest degradation**:
  - Encrypted PDFs return `status: "refused"` with `refusal_reason: "encrypted_pdf_requires_password"` without fabricating slides.
  - Scanned PDFs without `tesseract` report low-text pages honestly and avoid hallucinating unreadable text.
  - Multi-panel figures with tightly packed subpanels can occasionally need one `run.py crop` refinement call after inspecting auto-crops.
  - Environments without LibreOffice (`soffice`) report `render_status: "renderer_unavailable"` honestly without mocking `preview.pdf` or PNG previews.
  - Proprietary template fonts absent on Linux renderers are flagged via `fc-list`; pass `--fallback-fonts` if deterministic metric-safe substitution is preferred over silent renderer fallback.

## Maintenance

- Skill version: `1.0.0`
- Keep all files under the submission root pure UTF-8 text (no binary `.pptx`/`.pdf`/`.png`/`.pyc` files, no symlinks, no credentials).
- Re-run end-to-end verification (real PDFs, JATS XML, adapt mode, encrypted refusal, adversarial detectors, and real Office rendering) after any change to `scripts/`.
