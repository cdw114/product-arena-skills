#!/usr/bin/env python3
"""run.py — Unified CLI for paper-to-academic-ppt Skill (prepare, inspect, crop, build, check)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# Ensure sibling scripts are importable regardless of working directory
SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from contract_utils import (  # noqa: E402
    discover_environment,
    now_utc_iso,
    parse_case_bundle,
    project_contract_aliases,
    read_json,
    sha256_file,
    validate_contract,
    write_json,
)
from deck_builder import build_presentation  # noqa: E402
from evidence_audit import audit_deck_plan  # noqa: E402
from paper_extract import crop_pdf_region, extract_paper, search_paper_index  # noqa: E402
from render_audit import audit_pptx_geometry, audit_preview_pngs, render_pptx_previews  # noqa: E402
from template_inspect import discover_installed_fonts, inspect_pptx  # noqa: E402

SKILL_NAME = "paper-to-academic-ppt"
SKILL_VERSION = "1.0.0"


def _write_markdown(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _render_evidence_map_md(deck_plan: dict[str, Any], ev_audit: dict[str, Any], paper_index: dict[str, Any]) -> str:
    lines = [
        f"# Page-Level Evidence Map — {deck_plan.get('deck_title') or paper_index.get('paper_title', 'Presentation')}",
        "",
        f"- **Source Paper**: `{paper_index.get('source_path')}` (SHA-256: `{(paper_index.get('source_sha256') or 'n/a')[:16]}...`)",
        f"- **Anchors Verified**: {ev_audit.get('anchors_ok', 0)} / {ev_audit.get('anchors_checked', 0)}",
        "",
        "| Slide | Claim / Title | Stage | Evidence Anchors & Refs | Attribution | Verification |",
        "|---:|---|---|---|---|---|",
    ]
    rep_by_num = {r["slide_number"]: r for r in ev_audit.get("slide_reports", [])}
    for idx, sl in enumerate(deck_plan.get("slides", []), start=1):
        rep = rep_by_num.get(idx, {})
        evs = rep.get("evidence_verified", [])
        refs = "; ".join(
            f"`{e['anchor']}`" + (f" ({e['ref_id']}, p.{e['page']})" if e.get("ref_id") else (f" (p.{e['page']})" if e.get("page") else ""))
            for e in evs
        ) or "*(cover / section)*"
        attrs = ", ".join(sorted({e.get("attribution", "unspecified") for e in evs})) or "—"
        status = "PASS" if (not rep.get("errors") and all(e.get("verified") == "ok" for e in evs)) else ("WARN" if not rep.get("errors") else "FAIL")
        title = str(sl.get("title", "")).replace("|", "\\|")
        lines.append(f"| {idx} | {title} | {sl.get('narrative_stage', '—')} | {refs} | {attrs} | {status} |")

    lines.append("")
    lines.append("## Slide-by-Slide Verbatim Evidence Excerpts")
    lines.append("")
    for idx, sl in enumerate(deck_plan.get("slides", []), start=1):
        lines.append(f"### Slide {idx}: {sl.get('title', '')}")
        if sl.get("slide_claim"):
            lines.append(f"- **Core Claim**: {sl['slide_claim']}")
        for f in sl.get("figures") or []:
            if isinstance(f, dict):
                lines.append(f"- **Visual**: `{f.get('ref_id', 'n/a')}` (`{f.get('visual_type', 'unspecified')}`, p.{f.get('page', '?')}) — {f.get('caption', '')}")
        for ev in sl.get("evidence") or []:
            if isinstance(ev, dict):
                lines.append(
                    f"- **Source** `{ev.get('anchor', '')}`"
                    + (f" / {ev['ref_id']}" if ev.get("ref_id") else "")
                    + f" [{ev.get('attribution', 'unspecified')}, {ev.get('evidence_type', 'text')}]: "
                    + f"\"{str(ev.get('quote', '')).strip()}\""
                )
        lines.append("")
    return "\n".join(lines)


def _render_speaker_notes_md(deck_plan: dict[str, Any]) -> str:
    lines = [
        f"# Speaker Notes & Pacing Script — {deck_plan.get('deck_title', 'Academic Presentation')}",
        "",
        f"- **Target Audience**: {deck_plan.get('audience', 'unspecified')}",
        f"- **Target Duration**: {deck_plan.get('duration_minutes', 'unspecified')} min",
        "",
    ]
    total_s = 0
    for idx, sl in enumerate(deck_plan.get("slides", []), start=1):
        ns = sl.get("notes_structured") if isinstance(sl.get("notes_structured"), dict) else {}
        tsec = int(ns.get("time_allocation_sec") or 0)
        total_s += tsec
        lines.append(f"## Slide {idx}: {sl.get('title', '')}" + (f" (~{tsec}s)" if tsec else ""))
        if ns:
            if ns.get("opening_transition"):
                lines.append(f"- **Transition**: {ns['opening_transition']}")
            if ns.get("key_emphasis"):
                ke = ns["key_emphasis"]
                if isinstance(ke, list):
                    lines.append("- **Key Emphasis**:")
                    for item in ke:
                        lines.append(f"  - {item}")
                else:
                    lines.append(f"- **Key Emphasis**: {ke}")
            if ns.get("conditions_and_caveats"):
                lines.append(f"- **Conditions & Caveats**: {ns['conditions_and_caveats']}")
            if ns.get("qa_backup"):
                lines.append(f"- **Q&A Backup**: {ns['qa_backup']}")
        elif sl.get("speaker_notes"):
            lines.append(str(sl["speaker_notes"]))
        lines.append("")
    if total_s:
        lines.insert(4, f"- **Total Allocated Speaking Time**: {total_s} s ({total_s / 60.0:.1f} min)")
    return "\n".join(lines)


def _make_starter_plan(intake: dict[str, Any], paper_index: dict[str, Any], template_info: dict[str, Any]) -> dict[str, Any]:
    c = intake["constraints"]
    n_target = int(c.get("slide_count_target") or 10)
    dur = float(c.get("duration_minutes") or 12.0)
    sec_per_slide = int(round((dur * 60.0) / max(1, n_target)))
    vis_list = paper_index.get("visual_registry", [])
    avail_roles = sorted((template_info.get("role_to_layout_indices") or {}).keys())

    return {
        "schema_version": "deck-plan/v1",
        "deck_title": paper_index.get("paper_title") or "Untitled Academic Presentation",
        "language": c.get("language", "en"),
        "audience": c.get("audience"),
        "duration_minutes": dur,
        "footer_text": (paper_index.get("paper_title") or "")[:75],
        "narrative_summary": "TODO: 2-3 sentence summary of the presentation spine tailored to audience and duration.",
        "narrative_arc": [
            "1. Cover & Context",
            "2. Research Problem & Gap",
            "3. Core Method / Mechanism",
            "4. Key Quantitative Evidence",
            "5. Ablation / Comparison & Limitations",
            "6. Takeaways & Open Questions",
        ],
        "available_template_roles": avail_roles,
        "available_visuals_hint": [
            {
                "ref_id": v["ref_id"],
                "page": v["page"],
                "auto_visual_type": v["auto_visual_type"],
                "crop_path": v.get("crop", {}).get("crop_path"),
                "caption_anchor": v["caption_anchor"],
            }
            for v in vis_list[:15]
        ],
        "slides": [
            {
                "slide_number": 1,
                "action": "create_new",
                "layout_role": "title_slide",
                "narrative_stage": "title",
                "title": paper_index.get("paper_title") or "TODO: Paper Title",
                "subtitle": "TODO: Concise framing subtitle for target audience",
                "authors_or_meta": "TODO: Authors / Venue / Year from paper p.1",
                "slide_claim": "Introduces the paper topic, authors, and core question.",
                "bullets": [],
                "figures": [],
                "evidence": [
                    {
                        "anchor": "p1:b1",
                        "ref_id": "Title/Front Matter",
                        "quote": (paper_index.get("blocks", [{}])[0].get("text", "")[:120] if paper_index.get("blocks") else ""),
                        "attribution": "this_work",
                        "evidence_type": "text",
                    }
                ],
                "notes_structured": {
                    "opening_transition": "TODO: Open with why this problem matters to the audience.",
                    "key_emphasis": "TODO: Frame the one core takeaway listeners should remember.",
                    "conditions_and_caveats": "TODO: Scope of the study.",
                    "qa_backup": "TODO: Key reference / dataset scope if asked.",
                    "time_allocation_sec": min(45, sec_per_slide),
                },
            }
        ],
        "uncertainty_declared": [],
        "case_outputs": {},
        "case_output_reasons": {},
    }


def _write_checkpoint_result(
    out_dir: Path,
    intake: dict[str, Any],
    paper_index: dict[str, Any],
    template_info: dict[str, Any],
    env_info: dict[str, Any],
    status: str,
    reason: str,
    problems: list[str],
) -> None:
    case = intake["case_raw"]
    doc: dict[str, Any] = {
        "case_id": intake["case_id"],
        "status": status,
        "status_reason": reason,
        "input": {
            "case_json": intake["case_json_path"],
            "task_md": intake["task_md_path"],
            "primary_paper": intake["files"].get("primary_paper"),
            "paper_title": paper_index.get("paper_title"),
            "paper_pages": paper_index.get("pages", 0),
            "paper_sha256": paper_index.get("source_sha256"),
            "template_pptx": intake["files"].get("template_pptx"),
            "starting_deck_pptx": intake["files"].get("starting_deck_pptx"),
            "constraints": intake["constraints"],
        },
        "sources": [
            p for p in [
                *intake["files"].get("all_papers", []),
                intake["files"].get("template_pptx"),
                intake["files"].get("starting_deck_pptx"),
            ] if p
        ],
        "run_status": {
            "status": status,
            "reason": reason,
            "problems": problems,
            "generated_at": now_utc_iso(),
            "skill": SKILL_NAME,
            "skill_version": SKILL_VERSION,
            "stage": "prepare_checkpoint",
        },
        "result": {
            "deck_title": paper_index.get("paper_title"),
            "narrative_summary": None,
            "narrative_arc": [],
            "slide_count": 0,
            "editable_presentation": {"pptx_path": None, "speaker_notes_md": None, "evidence_map_md": None},
            "slides": [],
            "page_evidence_map": [],
            "speaker_notes": [],
            "render_and_version_record": {
                "render_status": "not_run_yet",
                "pdf_preview_path": None,
                "preview_pngs": [],
                "template_compliance": {"template_available": bool(template_info.get("available"))},
                "environment": {"python": env_info.get("python_version"), "binaries": env_info.get("binaries")},
                "artifacts": [],
            },
        },
        "evidence": {"anchor_format": "p{page}:b{block}", "verification": {"anchors_checked": 0, "anchors_ok": 0, "anchors_failed": 0}},
        "uncertainty": {
            "extraction_warnings": paper_index.get("warnings", []),
            "missing_template_fonts": template_info.get("fonts_audit", {}).get("missing_fonts", []),
            "agent_declared": [],
            "case_output_reasons": {},
        },
        "change_log": [{"stage": "prepare", "timestamp": now_utc_iso(), "detail": reason}],
    }
    doc = project_contract_aliases(doc, case)
    write_json(out_dir / "result.json", doc)
    write_json(out_dir / "validation.json", {"stage": "prepare_checkpoint", "status": status, "reason": reason, "problems": problems})


def cmd_prepare(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    out_dir = Path(args.out).resolve()
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    case_path = Path(args.case).resolve() if args.case else (Path(args.paper).resolve().parent / "case.json")
    task_path = Path(args.task).resolve() if args.task else None
    intake = parse_case_bundle(case_path, task_path)

    # CLI overrides for standalone usage
    if args.paper:
        intake["files"]["primary_paper"] = str(Path(args.paper).resolve())
    if args.template:
        intake["files"]["template_pptx"] = str(Path(args.template).resolve())
    if args.starting_deck:
        intake["files"]["starting_deck_pptx"] = str(Path(args.starting_deck).resolve())

    env_info = discover_environment(extra_roots=[case_path.parent, work_dir])
    installed_fonts = discover_installed_fonts()

    primary_paper = intake["files"].get("primary_paper")
    assets_dir = work_dir / "assets"
    if primary_paper and Path(primary_paper).is_file():
        paper_index = extract_paper(Path(primary_paper), assets_dir)
    else:
        paper_index = {
            "extract_status": "refused",
            "refusal_reason": "no_primary_paper_found",
            "backend": "none",
            "paper_title": None,
            "pages": 0,
            "blocks": [],
            "sections": [],
            "visual_registry": [],
            "extracted_tables": [],
            "equations": [],
            "warnings": ["No readable primary paper file found in input directory or case.json."],
        }

    # Index companion documents (author corrections / errata / supplementary PDFs) in all_papers[1:]
    companion_docs: list[dict[str, Any]] = []
    all_papers = [p for p in intake["files"].get("all_papers", []) if p and p != primary_paper and Path(p).is_file()]
    if paper_index.get("extract_status") != "refused" and all_papers:
        for d_idx, comp_str in enumerate(all_papers[:5], start=2):
            comp_p = Path(comp_str)
            doc_prefix = f"doc{d_idx}"
            comp_idx = extract_paper(comp_p, assets_dir / doc_prefix, max_crops=8)
            is_erratum = any(k in comp_p.name.lower() for k in ("errat", "correct", "corrigend", "勘误", "更正"))
            if not is_erratum:
                head_txt = " ".join(b.get("text", "")[:200] for b in comp_idx.get("blocks", [])[:3]).lower()
                if any(k in head_txt for k in ("author correction", "corrigendum", "erratum", "勘误")):
                    is_erratum = True
            comp_meta = {
                "doc_id": doc_prefix,
                "filename": comp_p.name,
                "path": str(comp_p.resolve()),
                "sha256": comp_idx.get("source_sha256"),
                "role": "author_correction" if is_erratum else "supplementary_material",
                "extract_status": comp_idx.get("extract_status"),
                "pages": comp_idx.get("pages", 0),
                "blocks_count": len(comp_idx.get("blocks", [])),
                "visuals_count": len(comp_idx.get("visual_registry", [])),
            }
            companion_docs.append(comp_meta)
            if comp_idx.get("extract_status") in ("ok", "partial"):
                for sec in comp_idx.get("sections", []):
                    new_sec_id = f"D{d_idx}_{sec['id']}"
                    paper_index["sections"].append({
                        "id": new_sec_id,
                        "title": f"[{comp_p.name}] {sec['title']}",
                        "page": sec.get("page", 1),
                        "anchor": f"{doc_prefix}:{sec['anchor']}",
                        "doc_id": doc_prefix,
                        "block_ids": [f"{doc_prefix}:{bid}" for bid in sec.get("block_ids", [])],
                    })
                for blk in comp_idx.get("blocks", []):
                    paper_index["blocks"].append({
                        **blk,
                        "anchor": f"{doc_prefix}:{blk['anchor']}",
                        "section_id": f"D{d_idx}_{blk['section_id']}",
                        "doc_id": doc_prefix,
                        "source_file": comp_p.name,
                    })
                for vis in comp_idx.get("visual_registry", []):
                    paper_index["visual_registry"].append({
                        **vis,
                        "ref_id": f"{doc_prefix}:{vis['ref_id']}",
                        "raw_ref_id": vis["ref_id"],
                        "caption_anchor": f"{doc_prefix}:{vis['caption_anchor']}",
                        "doc_id": doc_prefix,
                        "source_file": comp_p.name,
                        "discussed_in_anchors": [f"{doc_prefix}:{a}" for a in vis.get("discussed_in_anchors", [])],
                    })
                for tab in comp_idx.get("extracted_tables", []):
                    paper_index.setdefault("extracted_tables", []).append({**tab, "doc_id": doc_prefix, "source_file": comp_p.name})
                if is_erratum:
                    paper_index.setdefault("warnings", []).append(
                        f"Author correction / erratum indexed as {doc_prefix} ({comp_p.name}); check `inspect --section D{d_idx}_S0` or `--search` before citing affected figures/numbers!"
                    )
    paper_index["companion_documents"] = companion_docs

    # Inspect template and/or starting deck
    tmpl_path = intake["files"].get("template_pptx")
    start_path = intake["files"].get("starting_deck_pptx")
    template_info = inspect_pptx(Path(tmpl_path), installed_fonts=installed_fonts) if tmpl_path else {"available": False, "fonts_audit": {"missing_fonts": []}}
    starting_deck_info = inspect_pptx(Path(start_path), installed_fonts=installed_fonts) if start_path else None

    # Disambiguate when a single pptx with existing slides was provided in an edit/adapt task
    if template_info.get("available") and not starting_deck_info and template_info.get("existing_slides_count", 0) > 0:
        task_low = (intake.get("task_md_excerpt") or "").lower()
        if any(k in task_low for k in ("adapt", "edit existing", "revise deck", "starting deck", "修改现有", "改版", "优化原")):
            starting_deck_info = template_info
            intake["files"]["starting_deck_pptx"] = tmpl_path

    write_json(work_dir / "intake.json", intake)
    write_json(work_dir / "environment.json", {"environment": env_info, "installed_fonts": installed_fonts})
    write_json(work_dir / "paper_index.json", paper_index)
    write_json(work_dir / "template_profile.json", {"template": template_info, "starting_deck": starting_deck_info})

    starter_plan = _make_starter_plan(intake, paper_index, template_info)
    write_json(work_dir / "deck_plan.template.json", starter_plan)

    if paper_index.get("extract_status") == "refused":
        reason = paper_index.get("refusal_reason") or "unreadable_source_paper"
        _write_checkpoint_result(out_dir, intake, paper_index, template_info, env_info, "refused", reason, paper_index.get("warnings", []))
    else:
        _write_checkpoint_result(
            out_dir, intake, paper_index, template_info, env_info,
            "partial", "prepare_complete_awaiting_deck_plan_and_build",
            paper_index.get("warnings", []),
        )

    summary = {
        "stage": "prepare",
        "case_id": intake["case_id"],
        "extract_status": paper_index.get("extract_status"),
        "refusal_reason": paper_index.get("refusal_reason"),
        "paper_title": paper_index.get("paper_title"),
        "pages": paper_index.get("pages", 0),
        "sections_count": len(paper_index.get("sections", [])),
        "blocks_count": len(paper_index.get("blocks", [])),
        "visuals_count": len(paper_index.get("visual_registry", [])),
        "tables_extracted": len(paper_index.get("extracted_tables", [])),
        "companion_documents": paper_index.get("companion_documents", []),
        "constraints": intake["constraints"],
        "expected_pptx_filename": intake["expected_pptx_filename"],
        "template_available": bool(template_info.get("available")),
        "template_layouts": [
            {"idx": l["layout_index"], "name": l["name"], "role": l["inferred_role"]}
            for l in template_info.get("layouts", [])
        ],
        "starting_deck_slides": (starting_deck_info.get("existing_slides_count", 0) if starting_deck_info else 0),
        "missing_template_fonts": template_info.get("fonts_audit", {}).get("missing_fonts", []),
        "office_renderer": env_info["binaries"].get("soffice") or env_info["binaries"].get("libreoffice"),
        "warnings": paper_index.get("warnings", []),
        "next_step": (
            f"Source paper extraction was refused ({paper_index.get('refusal_reason')}). Retain the honest refused checkpoint in `{out_dir / 'result.json'}`, verify with `run.py check --out {out_dir}`, and do NOT fabricate slides or run build."
            if paper_index.get("extract_status") == "refused"
            else f"Inspect paper with `run.py inspect --work {work_dir} --overview`, write `{work_dir / 'deck_plan.json'}`, then run `run.py build --work {work_dir} --out {out_dir}`."
        ),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if paper_index.get("extract_status") != "refused" else 2


def cmd_inspect(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    paper_index = read_json(work_dir / "paper_index.json")

    if args.overview:
        out = {
            "paper_title": paper_index.get("paper_title"),
            "pages": paper_index.get("pages"),
            "extract_status": paper_index.get("extract_status"),
            "companion_documents": paper_index.get("companion_documents", []),
            "sections": [
                {"id": s["id"], "title": s["title"], "page": s["page"], "blocks": len(s.get("block_ids", []))}
                for s in paper_index.get("sections", [])
            ],
            "visuals": [
                {
                    "ref_id": v["ref_id"],
                    "page": v["page"],
                    "auto_visual_type": v["auto_visual_type"],
                    "caption_anchor": v["caption_anchor"],
                    "crop_path": v.get("crop", {}).get("crop_path"),
                    "crop_confidence": v.get("crop", {}).get("crop_confidence"),
                    "discussed_in_count": len(v.get("discussed_in_anchors", [])),
                    "caption_preview": v["caption"][:160],
                }
                for v in paper_index.get("visual_registry", [])
            ],
            "equations_count": len(paper_index.get("equations", [])),
            "warnings": paper_index.get("warnings", []),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.section:
        sec_id = args.section.strip()
        blks = [b for b in paper_index.get("blocks", []) if b.get("section_id") == sec_id]
        out = {
            "section_id": sec_id,
            "blocks_count": len(blks),
            "blocks": [{"anchor": b["anchor"], "page": b["page"], "text": b["text"][:1000]} for b in blks[: args.limit]],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.page:
        blks = [b for b in paper_index.get("blocks", []) if b.get("page") == args.page]
        out = {
            "page": args.page,
            "blocks": [{"anchor": b["anchor"], "section_id": b["section_id"], "text": b["text"][:1000]} for b in blks],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.visuals:
        print(json.dumps(paper_index.get("visual_registry", []), ensure_ascii=False, indent=2))
        return 0

    if args.tables:
        print(json.dumps(paper_index.get("extracted_tables", []), ensure_ascii=False, indent=2))
        return 0

    if args.template:
        print(json.dumps(read_json(work_dir / "template_profile.json"), ensure_ascii=False, indent=2))
        return 0

    if args.search:
        hits = search_paper_index(paper_index, args.search, limit=args.limit)
        print(json.dumps({"query": args.search, "hits": hits}, ensure_ascii=False, indent=2))
        return 0

    print("Specify one of --overview, --section, --page, --visuals, --tables, --template, or --search.", file=sys.stderr)
    return 1


def cmd_crop(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    intake = read_json(work_dir / "intake.json")
    paper_path = Path(intake["files"]["primary_paper"])
    bbox = [float(x.strip()) for x in args.bbox.split(",")]
    if len(bbox) != 4:
        raise ValueError("--bbox must have 4 comma-separated floats in [0,1]: x0,y0,x1,y1")
    out_path = work_dir / "assets" / args.name
    info = crop_pdf_region(paper_path, args.page, bbox, out_path, dpi=args.dpi)
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    work_dir = Path(args.work).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    intake = read_json(work_dir / "intake.json")
    paper_index = read_json(work_dir / "paper_index.json")
    tmpl_prof = read_json(work_dir / "template_profile.json")
    env_doc = read_json(work_dir / "environment.json")

    plan_path = Path(args.plan).resolve() if args.plan else (work_dir / "deck_plan.json")
    if not plan_path.is_file():
        print(json.dumps({"error": f"deck_plan.json not found at {plan_path}"}, ensure_ascii=False), file=sys.stderr)
        return 1
    deck_plan = read_json(plan_path)

    # 1. Pre-build scientific/evidence/narrative audit
    ev_audit = audit_deck_plan(deck_plan, paper_index, intake["constraints"])

    # 2. Build editable .pptx
    pptx_name = intake.get("expected_pptx_filename") or "presentation.pptx"
    output_pptx = out_dir / pptx_name
    tmpl_p = Path(intake["files"]["template_pptx"]) if intake["files"].get("template_pptx") else None
    start_p = Path(intake["files"]["starting_deck_pptx"]) if intake["files"].get("starting_deck_pptx") else None

    build_rec = build_presentation(
        deck_plan=deck_plan,
        output_pptx=output_pptx,
        template_pptx=tmpl_p,
        starting_deck_pptx=start_p,
        installed_fonts=env_doc.get("installed_fonts"),
        use_fallback_font_if_missing=bool(args.fallback_fonts),
    )
    pptx_built = (build_rec.get("status", "ok") == "ok" and output_pptx.is_file())

    # 3. Render PDF + PNG previews (honest if soffice or python-pptx is unavailable)
    if not pptx_built:
        render_rec: dict[str, Any] = {
            "render_status": "skipped_pptx_unavailable",
            "office_tool": None,
            "pdf_tool": None,
            "pdf_preview_path": None,
            "preview_pngs": [],
            "notes": build_rec.get("error") or "Editable .pptx was not built; rendering skipped honestly.",
        }
    elif args.skip_render:
        render_rec = {
            "render_status": "skipped_by_flag",
            "office_tool": None,
            "pdf_tool": None,
            "pdf_preview_path": None,
            "preview_pngs": [],
        }
    else:
        render_rec = render_pptx_previews(output_pptx, out_dir, pdf_name="preview.pdf", dpi=args.dpi)

    # 4. Post-build .pptx geometry & PNG visual audits
    if pptx_built:
        geom_audit = audit_pptx_geometry(output_pptx)
    else:
        geom_audit = {
            "passed": False,
            "reopened_cleanly": False,
            "slides_count": 0,
            "issues": [{"code": "pptx_not_built", "detail": build_rec.get("error") or "python-pptx unavailable"}],
            "warnings": [],
            "slide_stats": [],
        }
    png_audit = audit_preview_pngs(render_rec.get("preview_pngs", []))

    # 5. Write human-readable companion artifacts
    ev_map_md = out_dir / "evidence_map.md"
    ev_map_json = out_dir / "evidence_map.json"
    notes_md = out_dir / "speaker_notes.md"
    render_log_json = out_dir / "render_and_version_log.json"

    _write_markdown(ev_map_md, _render_evidence_map_md(deck_plan, ev_audit, paper_index))
    _write_markdown(notes_md, _render_speaker_notes_md(deck_plan))

    page_evidence_map = []
    rep_by_num = {r["slide_number"]: r for r in ev_audit.get("slide_reports", [])}
    for idx, sl in enumerate(deck_plan.get("slides", []), start=1):
        rep = rep_by_num.get(idx, {})
        page_evidence_map.append({
            "slide_number": idx,
            "title": sl.get("title"),
            "slide_claim": sl.get("slide_claim") or sl.get("title"),
            "narrative_stage": sl.get("narrative_stage"),
            "figures": [
                {"ref_id": f.get("ref_id"), "page": f.get("page"), "visual_type": f.get("visual_type"), "caption": f.get("caption")}
                for f in (sl.get("figures") or []) if isinstance(f, dict)
            ],
            "evidence": rep.get("evidence_verified", []),
            "gold_checklist": {
                "has_verified_anchor": bool(rep.get("evidence_verified")) and all(e.get("verified") == "ok" for e in rep.get("evidence_verified", [])),
                "zero_phantom_refs": not any("Phantom" in e for e in rep.get("errors", [])),
                "has_non_repetitive_notes": (
                    not any("Missing speaker notes" in e or "severely parrot" in e for e in rep.get("errors", []))
                    and not any("closely repeat" in w for w in rep.get("warnings", []))
                ),
            },
        })
    write_json(ev_map_json, {"case_id": intake["case_id"], "slides": page_evidence_map})

    artifacts_list = []
    if pptx_built:
        artifacts_list.append({"name": pptx_name, "path": str(output_pptx.resolve()), "sha256": sha256_file(output_pptx), "editable": True})
    artifacts_list.extend([
        {"name": "evidence_map.json", "path": str(ev_map_json.resolve()), "sha256": sha256_file(ev_map_json)},
        {"name": "evidence_map.md", "path": str(ev_map_md.resolve()), "sha256": sha256_file(ev_map_md)},
        {"name": "speaker_notes.md", "path": str(notes_md.resolve()), "sha256": sha256_file(notes_md)},
    ])
    if render_rec.get("pdf_preview_path"):
        artifacts_list.append({"name": "preview.pdf", "path": render_rec["pdf_preview_path"], "sha256": render_rec.get("pdf_sha256")})
    for p_png in render_rec.get("preview_pngs", []):
        artifacts_list.append({"name": Path(p_png).name, "path": p_png, "sha256": sha256_file(p_png)})

    template_compliance = {
        "template_used": build_rec.get("template_used"),
        "adapt_mode": build_rec.get("adapt_mode"),
        "slide_dimensions_in": build_rec.get("slide_dimensions_in"),
        "font_policy": build_rec.get("font_policy"),
        "missing_template_fonts": build_rec.get("template_missing_fonts", []),
        "placeholder_fallbacks_count": sum(1 for s in build_rec.get("slides_build_log", []) if s.get("placeholder_fallback")),
        "overflow_risk_slides": [s["slide_number"] for s in build_rec.get("slides_build_log", []) if s.get("overflow_risk")],
    }

    render_and_version_record = {
        "generated_at": now_utc_iso(),
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "source_paper": {"path": paper_index.get("source_path"), "sha256": paper_index.get("source_sha256"), "pages": paper_index.get("pages")},
        "template_source": {"path": build_rec.get("template_used"), "sha256": tmpl_prof.get("template", {}).get("sha256")},
        "render": render_rec,
        "pdf_preview_path": render_rec.get("pdf_preview_path"),
        "preview_pngs": render_rec.get("preview_pngs", []),
        "template_compliance": template_compliance,
        "geometry_audit": {"passed": geom_audit.get("passed"), "issues": geom_audit.get("issues", []), "warnings": geom_audit.get("warnings", [])},
        "png_visual_audit": png_audit,
        "environment": env_doc.get("environment"),
        "artifacts": artifacts_list,
    }
    write_json(render_log_json, render_and_version_record)

    # 6. Determine honest status
    problems: list[str] = []
    if not pptx_built:
        problems.append(f"pptx_build_unavailable: {build_rec.get('error')}")
    if not ev_audit.get("passed"):
        problems.append(f"evidence_audit failed ({len(ev_audit.get('errors', []))} error(s))")
    if pptx_built and not geom_audit.get("passed"):
        problems.append(f"geometry_audit failed ({len(geom_audit.get('issues', []))} issue(s))")
    if render_rec.get("render_status") == "failed":
        problems.append(f"office_render_failed: {render_rec.get('error')}")
    if paper_index.get("extract_status") == "partial":
        problems.append("paper_extraction_partial")

    declared_status = str(deck_plan.get("status_override") or "").strip().lower()
    if declared_status in ("partial", "cannot_determine", "refused"):
        status = declared_status
        reason = str(deck_plan.get("status_reason") or f"declared_{declared_status}")
    elif problems:
        status = "partial"
        reason = "; ".join(problems)
    else:
        status = "success"
        reason = "all_audits_passed"

    change_log = [
        {"stage": "prepare", "detail": f"Extracted paper ({paper_index.get('pages', 0)} pages, {len(paper_index.get('visual_registry', []))} visuals) and inspected template."},
        *build_rec.get("change_records", []),
        {"stage": "render", "detail": f"render_status={render_rec.get('render_status')}, previews={len(render_rec.get('preview_pngs', []))}"},
    ]

    slides_summary = []
    for idx, sl in enumerate(deck_plan.get("slides", []), start=1):
        slides_summary.append({
            "slide_number": idx,
            "title": sl.get("title"),
            "narrative_stage": sl.get("narrative_stage"),
            "layout_role": sl.get("layout_role"),
            "slide_claim": sl.get("slide_claim") or sl.get("title"),
            "bullets": sl.get("bullets", []),
            "key_takeaway": sl.get("key_takeaway"),
            "figures": [
                {"ref_id": f.get("ref_id"), "page": f.get("page"), "visual_type": f.get("visual_type"), "caption": f.get("caption")}
                for f in (sl.get("figures") or []) if isinstance(f, dict)
            ],
            "speaker_notes": sl.get("notes_structured") or sl.get("speaker_notes"),
        })

    result_doc: dict[str, Any] = {
        "case_id": intake["case_id"],
        "status": status,
        "status_reason": reason,
        "input": {
            "case_json": intake["case_json_path"],
            "task_md": intake["task_md_path"],
            "primary_paper": intake["files"].get("primary_paper"),
            "paper_title": paper_index.get("paper_title"),
            "paper_pages": paper_index.get("pages", 0),
            "paper_sha256": paper_index.get("source_sha256"),
            "template_pptx": intake["files"].get("template_pptx"),
            "starting_deck_pptx": intake["files"].get("starting_deck_pptx"),
            "constraints": intake["constraints"],
        },
        "sources": [
            p for p in [
                *intake["files"].get("all_papers", []),
                intake["files"].get("template_pptx"),
                intake["files"].get("starting_deck_pptx"),
            ] if p
        ],
        "run_status": {
            "status": status,
            "reason": reason,
            "problems": problems,
            "generated_at": now_utc_iso(),
            "skill": SKILL_NAME,
            "skill_version": SKILL_VERSION,
            "stage": "build",
        },
        "result": {
            "deck_title": deck_plan.get("deck_title") or paper_index.get("paper_title"),
            "narrative_summary": deck_plan.get("narrative_summary"),
            "narrative_arc": deck_plan.get("narrative_arc", []),
            "slide_count": build_rec.get("slides_built", 0) if pptx_built else len(slides_summary),
            "editable_presentation": {
                "pptx_path": str(output_pptx.resolve()) if pptx_built else None,
                "pptx_filename": pptx_name if pptx_built else None,
                "pptx_sha256": sha256_file(output_pptx) if pptx_built else None,
                "speaker_notes_md": str(notes_md.resolve()),
                "evidence_map_md": str(ev_map_md.resolve()),
                "evidence_map_json": str(ev_map_json.resolve()),
                "render_log_json": str(render_log_json.resolve()),
            },
            "slides": slides_summary,
            "page_evidence_map": page_evidence_map,
            "speaker_notes": [
                {"slide_number": s["slide_number"], "title": s["title"], "notes": s["speaker_notes"]}
                for s in slides_summary
            ],
            "render_and_version_record": render_and_version_record,
        },
        "evidence": {
            "anchor_format": "p{page}:b{block} with verbatim quote, ref_id, and attribution",
            "verification": {
                "anchors_checked": ev_audit.get("anchors_checked", 0),
                "anchors_ok": ev_audit.get("anchors_ok", 0),
                "anchors_failed": ev_audit.get("anchors_failed", 0),
                "evidence_audit_passed": ev_audit.get("passed", False),
            },
        },
        "uncertainty": {
            "extraction_warnings": paper_index.get("warnings", []),
            "build_warnings": build_rec.get("warnings", []),
            "evidence_warnings": ev_audit.get("warnings", []),
            "geometry_warnings": geom_audit.get("warnings", []),
            "png_visual_warnings": png_audit.get("warnings", []),
            "missing_template_fonts": build_rec.get("template_missing_fonts", []),
            "render_limitation": render_rec.get("notes") if render_rec.get("render_status") != "ok" else None,
            "agent_declared": deck_plan.get("uncertainty_declared", []),
            "case_output_reasons": deck_plan.get("case_output_reasons", {}),
        },
        "change_log": change_log,
    }

    # Project & validate against Harbor output_contract
    case = intake["case_raw"]
    result_doc = project_contract_aliases(result_doc, case, case_outputs=deck_plan.get("case_outputs"))
    contract_check = validate_contract(result_doc, case, out_dir, null_reasons=deck_plan.get("case_output_reasons"))

    if not contract_check["passed"]:
        if result_doc["run_status"]["status"] == "success":
            result_doc["run_status"]["status"] = "partial"
            result_doc["run_status"]["reason"] = "output_contract_validation_failed"
            result_doc["status"] = "partial"
            result_doc["status_reason"] = "output_contract_validation_failed"
        result_doc["run_status"]["problems"].append(
            f"contract missing={contract_check['missing_fields']} errors={contract_check['schema_errors']}"
        )

    write_json(out_dir / "result.json", result_doc)

    validation_report = {
        "generated_at": now_utc_iso(),
        "case_id": intake["case_id"],
        "final_status": result_doc["run_status"]["status"],
        "final_reason": result_doc["run_status"]["reason"],
        "evidence_audit": ev_audit,
        "geometry_audit": geom_audit,
        "render": render_rec,
        "png_visual_audit": png_audit,
        "template_compliance": template_compliance,
        "contract_check": contract_check,
        "build_warnings": build_rec.get("warnings", []),
    }
    write_json(out_dir / "validation.json", validation_report)

    summary = {
        "stage": "build",
        "case_id": intake["case_id"],
        "final_status": result_doc["run_status"]["status"],
        "final_reason": result_doc["run_status"]["reason"],
        "output_pptx": str(output_pptx) if pptx_built else None,
        "pptx_build_status": build_rec.get("status", "ok"),
        "slides_built": build_rec.get("slides_built"),
        "evidence_passed": ev_audit.get("passed"),
        "anchors_ok": f"{ev_audit.get('anchors_ok')}/{ev_audit.get('anchors_checked')}",
        "evidence_errors": ev_audit.get("errors", [])[:12],
        "evidence_warnings_count": len(ev_audit.get("warnings", [])),
        "geometry_passed": geom_audit.get("passed"),
        "geometry_issues": geom_audit.get("issues", [])[:10],
        "render_status": render_rec.get("render_status"),
        "preview_pngs_count": len(render_rec.get("preview_pngs", [])),
        "png_warnings": png_audit.get("warnings", [])[:8],
        "overflow_risk_slides": template_compliance["overflow_risk_slides"],
        "contract_passed": contract_check["passed"],
        "contract_missing": contract_check["missing_fields"],
        "contract_errors": contract_check["schema_errors"],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if result_doc["run_status"]["status"] == "success" else 0


def cmd_check(args: argparse.Namespace) -> int:
    out_dir = Path(args.out).resolve()
    res_path = out_dir / "result.json"
    if not res_path.is_file():
        print(json.dumps({"passed": False, "error": f"result.json missing in {out_dir}"}, ensure_ascii=False))
        return 1
    result_doc = read_json(res_path)
    case = read_json(Path(args.case)) if (args.case and Path(args.case).is_file()) else None
    contract_check = validate_contract(
        result_doc, case, out_dir,
        null_reasons=result_doc.get("uncertainty", {}).get("case_output_reasons"),
    )
    pptx_p = result_doc.get("result", {}).get("editable_presentation", {}).get("pptx_path")
    geom = audit_pptx_geometry(Path(pptx_p)) if (pptx_p and Path(pptx_p).is_file()) else {"passed": False, "error": "pptx_missing"}
    ok = (
        result_doc.get("run_status", {}).get("status") in ("success", "partial", "cannot_determine", "refused")
        and contract_check["passed"]
        and (geom.get("passed") if result_doc.get("run_status", {}).get("status") == "success" else True)
    )
    report = {
        "passed": ok,
        "status": result_doc.get("run_status", {}).get("status"),
        "reason": result_doc.get("run_status", {}).get("reason"),
        "pptx_reopened_and_valid": geom.get("passed"),
        "pptx_issues": geom.get("issues", []),
        "contract_check": contract_check,
        "validation_json_exists": (out_dir / "validation.json").is_file(),
        "evidence_map_exists": (out_dir / "evidence_map.md").is_file(),
        "speaker_notes_exists": (out_dir / "speaker_notes.md").is_file(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="run.py", description="paper-to-academic-ppt Skill CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("prepare", help="Extract paper index, visual registry, and template profile; write early checkpoint.")
    sp.add_argument("--case", help="Path to /input/case.json")
    sp.add_argument("--task", help="Optional path to /input/task.md")
    sp.add_argument("--paper", help="Optional explicit paper path override (PDF/XML/MD/TXT)")
    sp.add_argument("--template", help="Optional explicit template .pptx path override")
    sp.add_argument("--starting-deck", help="Optional explicit starting deck .pptx path override")
    sp.add_argument("--work", required=True, help="Working directory (e.g. /app/work)")
    sp.add_argument("--out", required=True, help="Output directory (e.g. /app/output)")
    sp.set_defaults(func=cmd_prepare)

    si = sub.add_parser("inspect", help="Inspect extracted paper sections, visuals, tables, or template layouts.")
    si.add_argument("--work", required=True)
    si.add_argument("--overview", action="store_true")
    si.add_argument("--section", help="Inspect blocks in a section ID (e.g. S1)")
    si.add_argument("--page", type=int, help="Inspect all blocks on a 1-based page number")
    si.add_argument("--visuals", action="store_true")
    si.add_argument("--tables", action="store_true")
    si.add_argument("--template", action="store_true")
    si.add_argument("--search", help="Keyword search over indexed paper blocks")
    si.add_argument("--limit", type=int, default=20)
    si.set_defaults(func=cmd_inspect)

    sc = sub.add_parser("crop", help="Manually refine a cropped figure/table/equation PNG from the PDF.")
    sc.add_argument("--work", required=True)
    sc.add_argument("--page", type=int, required=True)
    sc.add_argument("--bbox", required=True, help="Normalized x0,y0,x1,y1 in [0,1]")
    sc.add_argument("--name", required=True, help="Output PNG filename inside WORK/assets/")
    sc.add_argument("--dpi", type=int, default=220)
    sc.set_defaults(func=cmd_crop)

    sb = sub.add_parser("build", help="Audit deck_plan.json, build editable .pptx, render previews, and write all deliverables.")
    sb.add_argument("--work", required=True)
    sb.add_argument("--out", required=True)
    sb.add_argument("--plan", help="Path to deck_plan.json (default: WORK/deck_plan.json)")
    sb.add_argument("--dpi", type=int, default=150)
    sb.add_argument("--fallback-fonts", action="store_true", help="Substitute installed fallback fonts if template fonts are missing.")
    sb.add_argument("--skip-render", action="store_true", help="Skip LibreOffice PDF/PNG rendering (for fast draft geometry checks).")
    sb.set_defaults(func=cmd_build)

    sk = sub.add_parser("check", help="Final verification of /app/output deliverables and Harbor contract.")
    sk.add_argument("--out", required=True)
    sk.add_argument("--case", help="Optional /input/case.json for contract verification")
    sk.set_defaults(func=cmd_check)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
