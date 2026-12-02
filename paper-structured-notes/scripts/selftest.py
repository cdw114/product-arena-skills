#!/usr/bin/env python3
"""selftest.py — offline self-test for the paper-structured-notes scripts.

Runs without a network, without a real paper, and without PyMuPDF.
Tests extraction helpers, multi-format ingestion (Markdown/JSON/XML),
prepare scaffolding & checkpoints, inspect/locate, anchor & numeric fidelity,
Harbor output_contract projection/schema validation, bilingual rendering, and audit.py.

Usage:
    python scripts/selftest.py [OUT_DIR]     # default: ./_selftest
Exit code 0 = all checks passed, 1 = a check failed.
"""
from __future__ import annotations

from copy import deepcopy
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import build_notes  # noqa: E402
import pdf_extract  # noqa: E402
import prepare  # noqa: E402


def make_skeleton() -> dict:
    """A minimal two-section skeleton shaped exactly like pdf_extract output."""
    blocks = [
        {"bid": "p1:b0", "page": 1, "idx": 0, "kind": "heading", "text": "1 Introduction",
         "bbox": [], "font_size": 12.0, "font": "X", "bold": True, "section_path": [], "column": 0},
        {"bid": "p1:b1", "page": 1, "idx": 1, "kind": "paragraph",
         "text": "Most sequence models rely on recurrence, which prevents parallel training within a sequence. The observed effect was −0.35 units.",
         "bbox": [], "font_size": 10.0, "font": "X", "bold": False, "section_path": ["1"], "column": 0},
        {"bid": "p1:b2", "page": 1, "idx": 2, "kind": "paragraph",
         "text": "We propose a network architecture based solely on attention mechanisms.",
         "bbox": [], "font_size": 10.0, "font": "X", "bold": False, "section_path": ["1"], "column": 0},
        {"bid": "p2:b0", "page": 2, "idx": 0, "kind": "heading", "text": "2 Method",
         "bbox": [], "font_size": 12.0, "font": "X", "bold": True, "section_path": [], "column": 0},
        {"bid": "p2:b1", "page": 2, "idx": 1, "kind": "paragraph",
         "text": "Attention is computed as a softmax over scaled dot products of queries and keys.",
         "bbox": [], "font_size": 10.0, "font": "X", "bold": False, "section_path": ["2"], "column": 0},
        {"bid": "p2:b2", "page": 2, "idx": 2, "kind": "caption",
         "text": "Figure 1: The overall architecture.", "bbox": [], "font_size": 8.5,
         "font": "X", "bold": False, "section_path": ["2"], "column": 0},
    ]
    sections = [
        {"sid": "s0", "number": "", "title": "Preamble", "level": 0, "anchor": "p1:b0",
         "page_start": 1, "page_end": 1, "block_ids": ["p1:b0"], "parent": ""},
        {"sid": "s1", "number": "1", "title": "Introduction", "level": 1, "anchor": "p1:b0",
         "page_start": 1, "page_end": 1, "block_ids": ["p1:b0", "p1:b1", "p1:b2"], "parent": "s0"},
        {"sid": "s2", "number": "2", "title": "Method", "level": 1, "anchor": "p2:b0",
         "page_start": 2, "page_end": 2, "block_ids": ["p2:b0", "p2:b1", "p2:b2"], "parent": "s0"},
    ]
    return {
        "source": "synthetic-selftest.pdf",
        "metadata": {},
        "pages": 2,
        "body_font_size": 10.0,
        "heading_method": "synthetic",
        "sections": sections,
        "section_stats": [{"sid": s["sid"], "title": s["title"], "chars": 100, "blocks": 2,
                           "pages": [s["page_start"], s["page_end"]], "equations": False,
                           "images_nearby": False} for s in sections],
        "blocks": blocks,
        "figures": [{"fid": "F1", "kind": "figure", "number": "1",
                     "caption": "Figure 1: The overall architecture.", "anchor": "p2:b2", "page": 2}],
        "tables": [],
        "page_meta": {},
    }


GOOD_CARD = {
    "research_question": {"value": "Whether attention alone suffices without recurrence.",
                          "source": "reported",
                          "evidence": [{"anchor": "p1:b1", "quote": "Most sequence models rely on recurrence"}]},
    "data": {"value": None, "source": "not_reported"},
    "method": {"value": "Attention over scaled dot products.",
               "source": "reported",
               "evidence": [{"anchor": "p2:b1", "quote": "softmax over scaled dot products"}]},
    "main_findings": {"value": "Architecture needs no recurrence.",
                      "source": "reported",
                      "evidence": [{"anchor": "p1:b2", "quote": "based solely on attention mechanisms"}]},
    "conclusion": {"value": "Attention is sufficient.", "source": "reported",
                   "evidence": [{"anchor": "p1:b2", "quote": "based solely on attention mechanisms"}]},
    "limitations": {"value": None, "source": "not_reported"},
    "scope_conditions": {"value": "Sequence transduction setting.", "source": "uncertain",
                         "evidence": [{"anchor": "p1:b1", "quote": "within a sequence"}]},
    "open_questions": {"value": None, "source": "not_reported"},
}


def run_validate(tmp: str, draft: dict, case: dict | None = None, task_md: str = "", skeleton: dict | None = None, extra_args=()) -> tuple[int, dict]:
    sk = os.path.join(tmp, "skeleton.json")
    dp = os.path.join(tmp, "notes_draft.json")
    out = os.path.join(tmp, "out")
    with open(sk, "w", encoding="utf-8") as f:
        json.dump(skeleton or make_skeleton(), f, ensure_ascii=False)
    with open(dp, "w", encoding="utf-8") as f:
        json.dump(draft, f, ensure_ascii=False)
    case_path = os.path.join(tmp, "case.json")
    task_path = os.path.join(tmp, "task.md")
    with open(case_path, "w", encoding="utf-8") as f:
        json.dump(case or {}, f, ensure_ascii=False)
    with open(task_path, "w", encoding="utf-8") as f:
        f.write(task_md)
    p = subprocess.run([sys.executable, "-B", os.path.join(HERE, "build_notes.py"),
                        "--skeleton", sk, "--draft", dp, "--out", out,
                        "--case-json", case_path, "--task-md", task_path, *extra_args],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        txt = (p.stdout or "").strip()
        start = txt.find("{")
        summary = json.loads(txt[start:]) if start >= 0 else {}
    except json.JSONDecodeError:
        summary = {"_raw": (p.stdout or "")[-500:], "_err": (p.stderr or "")[-500:]}
    return p.returncode, summary


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    out_dir = (argv or sys.argv[1:] or ["_selftest"])[0]
    checks: list[tuple[str, bool, str]] = []
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(os.path.abspath(out_dir), "_tmp")
    os.makedirs(tmp, exist_ok=True)

    # ---- 1. healthy draft verifies
    draft = {
        "run_status": {"status": "success"},
        "required_questions": [{"qid": "Q1", "question": "What replaces recurrence?"}],
        "paper_card": GOOD_CARD,
        "sections": [
            {"sid": "s1", "purpose": "Motivate dropping recurrence.",
             "conclusion": "Recurrence blocks parallelism.", "link_to_previous": "opening section",
             "evidence": [{"anchor": "p1:b1", "quote": "prevents parallel training"}]},
            {"sid": "s2", "purpose": "Define attention.",
             "evidence": [{"anchor": "p2:b1", "quote": "softmax over scaled dot products"},
                          {"anchor": "F1", "quote": None}]},
        ],
        "knowledge_points": [
            {"id": "KP-001", "term": "Self-attention", "aliases": ["intra-attention"], "type": "concept",
             "statement": "Attention within one sequence.", "evidence": [{"anchor": "p1:b2", "quote": "solely on attention"}]},
            {"id": "KP-002", "term": "Scaled dot-product attention", "type": "method",
             "statement": "Softmax over scaled dot products.", "evidence": [{"anchor": "p2:b1", "quote": "scaled dot products"}]},
        ],
        "answers": [{"qid": "Q1", "question": "What replaces recurrence?",
                     "answer": "Attention.", "evidence": [{"anchor": "p1:b2", "quote": "attention mechanisms"}]}],
        "change_log": ["selftest"],
    }
    rc, s = run_validate(tmp, draft)
    checks.append(("healthy draft -> success", s.get("status") == "success", f"status={s.get('status')} problems={s.get('problems')}"))
    checks.append(("healthy draft no failed anchors", s.get("anchors_failed") == 0, f"failed={s.get('anchors_failed')} {s.get('failures')}"))
    checks.append(("healthy draft full section coverage", s.get("coverage", {}).get("body_sections_covered") == 2, str(s.get("coverage", {}).get("body_sections_covered"))))
    checks.append(("healthy draft card complete", s.get("coverage", {}).get("card_fields_filled") == 8, f"filled={s.get('coverage', {}).get('card_fields_filled')}"))

    # ---- 2. a wrong quote is caught
    bad = json.loads(json.dumps(draft))
    bad["sections"][0]["evidence"] = [{"anchor": "p1:b1", "quote": "this sentence is nowhere in the paper"}]
    rc2, s2 = run_validate(tmp, bad)
    checks.append(("wrong quote detected", s2.get("anchors_failed") == 1, f"failed={s2.get('anchors_failed')}"))
    checks.append(("wrong quote downgrades to partial", s2.get("status") == "partial", f"status={s2.get('status')}"))

    # ---- 3. out-of-range page is caught
    bad3 = json.loads(json.dumps(draft))
    bad3["sections"][0]["evidence"] = [{"anchor": "p99:b1", "quote": "anything"}]
    rc3, s3 = run_validate(tmp, bad3)
    checks.append(("out-of-range page detected", s3.get("anchors_failed") == 1, f"failed={s3.get('anchors_failed')}"))

    # ---- 4. duplicate knowledge point terms are flagged
    bad4 = json.loads(json.dumps(draft))
    bad4["knowledge_points"].append({"id": "KP-003", "term": "self-attention", "type": "concept",
                                     "statement": "dup", "evidence": [{"anchor": "p1:b2", "quote": "attention"}]})
    rc4, s4 = run_validate(tmp, bad4)
    checks.append(("duplicate kp term flagged", bool(s4.get("dup_kp_terms")), str(s4.get("dup_kp_terms"))))

    # ---- 5. a refusal is honoured and still emits result.json
    ref = {"run_status": {"status": "refused", "reason": "PDF is a scan and OCR is unavailable"}}
    rc5, s5 = run_validate(tmp, ref)
    out_result = os.path.join(tmp, "out", "result.json")
    emitted = os.path.exists(out_result)
    checks.append(("refusal exits 2", rc5 == 2, f"rc={rc5}"))
    checks.append(("refusal still writes result.json", emitted, f"exists={emitted}"))
    if emitted:
        rj = json.load(open(out_result, encoding="utf-8"))
        checks.append(("refusal reason recorded", (rj.get("run_status", {}).get("reason") or "").startswith("PDF is a scan"), str(rj.get("run_status", {}).get("reason"))[:60]))

    # ---- 6. coverage gap is reported, not hidden
    part = json.loads(json.dumps(draft))
    part["sections"] = part["sections"][:1]
    rc6, s6 = run_validate(tmp, part)
    checks.append(("missing section reported", "s2" in (s6.get("coverage", {}).get("sections_missing") or []), str(s6.get("coverage", {}).get("sections_missing"))))

    for label, evidence, failed, coarse in (
        ("sign changes fail", {"anchor": "p1:b1", "quote": "The observed effect was +0.35 units."}, 1, 0),
        ("unknown figure fails", {"anchor": "F999"}, 1, 0),
        ("unknown section fails", {"anchor": "s99"}, 1, 0),
        ("block location alone cannot support a claim", {"anchor": "p1:b1"}, 0, 1),
    ):
        candidate = deepcopy(draft)
        candidate["sections"][0]["evidence"] = [evidence]
        _, summary = run_validate(tmp, candidate)
        passed = (summary.get("status") == "partial" and summary.get("anchors_failed") == failed
                  and summary.get("anchors_coarse") == coarse + 1)
        checks.append((label, passed, str(summary.get("problems"))))

    candidate = deepcopy(draft)
    candidate["findings"] = [{"statement": "Recurrence enables parallel training.", "review": "uncertain",
                              "reason": "The source says prevents, the direction is reversed.",
                              "evidence": [{"anchor": "p1:b1", "quote": "prevents parallel training"}]}]
    _, review = run_validate(tmp, candidate)
    checks.append(("adverse reading review is retained even with a matching quote",
                   review.get("status") == "partial" and review.get("anchors_failed") == 0,
                   str(review.get("problems"))))

    case = {"questions": [{"qid": "Q1", "question": "What replaces recurrence?"}],
            "output_contract": {"required": ["paper_title", "result"], "properties": {
                "result": {"required": ["scope"]}}}}
    task = "## 必答题\n\n- Q2：报告测试样本量。\n"
    _, gaps = run_validate(tmp, draft, case, task)
    cov = gaps.get("coverage") or {}
    checks.append(("missing question and contract fields detected",
                   gaps.get("status") == "partial" and cov.get("questions_missing") == ["Q2"]
                   and set(cov.get("output_fields_missing", [])) == {"paper_title", "result.scope"}, str(cov)))

    candidate = deepcopy(draft)
    candidate["answers"].append({"qid": "Q2", "status": "not_reported", "reason": "No test set is described."})
    candidate["case_outputs"] = {"paper_title": "Attention", "result": {"scope": "Sequence models."}}
    _, full = run_validate(tmp, candidate, case, task)
    with open(out_result, encoding="utf-8") as f:
        output = json.load(f)
    checks.append(("case fields rendered with exact names and reasoned unavailable answer accepted",
                   full.get("status") == "success" and output.get("paper_title") == "Attention"
                   and output["result"].get("scope") == "Sequence models.", str(full.get("problems"))))
    for status in ("partial", "cannot_determine"):
        candidate["run_status"] = {"status": status, "reason": "The task may require more evidence."}
        _, preserved = run_validate(tmp, candidate, case, task)
        checks.append((f"declared {status} is never promoted", preserved.get("status") == status, str(preserved.get("status"))))

    # ---- 7. Heading & CJK extraction unit checks (pdf_extract)
    checks.append(("CN_HEADING without space (第一章引言)", pdf_extract._parse_cn_heading("第一章引言") == ("第一章", "引言", 1), str(pdf_extract._parse_cn_heading("第一章引言"))))
    checks.append(("CN_HEADING arabic chapter (第3章 方法)", pdf_extract._parse_cn_heading("第3章 方法") == ("第3章", "方法", 1), str(pdf_extract._parse_cn_heading("第3章 方法"))))
    checks.append(("NUM_HEADING lowercase title (2.1 t-SNE projection)", pdf_extract._is_numbered_title("2.1 t-SNE projection") == ("2.1", "t-SNE projection", 2), str(pdf_extract._is_numbered_title("2.1 t-SNE projection"))))
    checks.append(("NUM_HEADING rejects decimal unit (1.5 GHz clock)", pdf_extract._is_numbered_title("1.5 GHz clock") is None, str(pdf_extract._is_numbered_title("1.5 GHz clock"))))
    checks.append(("ROMAN without dot (II RELATED WORK)", pdf_extract._parse_roman_heading("II RELATED WORK") == ("II", "RELATED WORK", 1), str(pdf_extract._parse_roman_heading("II RELATED WORK"))))
    checks.append(("ROMAN rejects first-person I sentence", pdf_extract._parse_roman_heading("I propose a new method") is None, str(pdf_extract._parse_roman_heading("I propose a new method"))))
    checks.append(("CJK _join_lines avoids spurious space", pdf_extract._join_lines([("我们提出了一种", []), ("新方法。", [])]) == "我们提出了一种新方法。", pdf_extract._join_lines([("我们提出了一种", []), ("新方法。", [])])))

    # Outline Abstract does not collide with section 1
    b_abs = pdf_extract.Block(bid="p1:b0", page=1, idx=0, kind="other", text="ABSTRACT", bold=True, font_size=12.0)
    b_int = pdf_extract.Block(bid="p1:b1", page=1, idx=1, kind="other", text="1 INTRODUCTION", bold=True, font_size=12.0)
    mapped = pdf_extract._map_outline_to_blocks(
        [{"level": 1, "title": "Abstract", "page": 1}, {"level": 1, "title": "1 Introduction", "page": 1}],
        {1: [b_abs, b_int]},
    )
    checks.append(("outline Abstract keeps empty number (no s1 collision)", len(mapped) == 2 and mapped[0][1] == "" and mapped[1][1] == "1", str([(m[1], m[2]) for m in mapped])))

    axis_label = pdf_extract.Block("p2:b0", 2, 0, "paragraph", "Proof length", bold=True)
    run_in = pdf_extract.Block("p2:b1", 2, 1, "paragraph", "Evaluation Hard problems and proof length We compared long proofs.")
    mapped = pdf_extract._map_outline_to_blocks(
        [{"level": 1, "title": "Evaluation", "page": 2},
         {"level": 2, "title": "Hard problems and proof length", "page": 2},
         {"level": 2, "title": "Extended Data Fig. 1 Proof length", "page": 2}],
        {2: [axis_label, run_in]},
    )
    checks.append(("outline uses full run-in title and keeps its parent", [(b.bid, t, n) for b, n, t, _ in mapped] ==
                   [("p2:b1", "Evaluation", "1"), ("p2:b1", "Hard problems and proof length", "1.1")], str(mapped)))

    # Noise & figure_text filtering
    nb1 = pdf_extract.Block(bid="p1:b0", page=1, idx=0, kind="other", text="Journal of Demo Vol 1", bbox=[40, 10, 200, 22], font_size=8.0)
    nb2 = pdf_extract.Block(bid="p1:b1", page=1, idx=1, kind="other", text="0.5", bbox=[40, 100, 60, 110], font_size=7.0)
    nb3 = pdf_extract.Block(bid="p1:b2", page=1, idx=2, kind="other", text="Figure 1: Training loss.", bbox=[40, 130, 220, 145], font_size=9.0)
    nb4 = pdf_extract.Block(bid="p1:b3", page=1, idx=3, kind="other", text="1", bbox=[280, 770, 295, 785], font_size=9.0)
    nb_p2 = pdf_extract.Block(bid="p2:b0", page=2, idx=0, kind="other", text="Journal of Demo Vol 1", bbox=[40, 10, 200, 22], font_size=8.0)
    nb_p3 = pdf_extract.Block(bid="p3:b0", page=3, idx=0, kind="other", text="Journal of Demo Vol 1", bbox=[40, 10, 200, 22], font_size=8.0)
    bmap_noise = {1: [nb1, nb2, nb3, nb4], 2: [nb_p2], 3: [nb_p3]}
    pdf_extract._tag_noise_and_figtext(bmap_noise, {1: {"n_drawings": 25}, 2: {}, 3: {}}, 10.0, {1: 800.0, 2: 800.0, 3: 800.0})
    checks.append(("noise & figure_text separated", nb1.kind == "artifact" and nb4.kind == "artifact" and nb2.kind == "figure_text", f"{nb1.kind}/{nb2.kind}/{nb4.kind}"))

    # Three-column body text with embedded font names and a publisher trailer.
    sample_title = "An example paper with small section headings"
    paragraph = "An independently extracted paragraph provides enough model detail to identify it as body text."
    small_blocks = [
        pdf_extract.Block(f"p1:b{i}", 1, i, "other", text, [x, y, x + w, y + 9], size, face)
        for i, (text, x, y, w, size, face) in enumerate([
            ("Second subtopic", 405, 55, 80, 8.5, "Font.I"),
            (paragraph, 405, 69, 155, 9.0, "Body"),
            ("Application results", 220, 60, 95, 8.5, "Font.B"),
            (paragraph, 220, 74, 155, 9.0, "Body"),
            ("First subtopic", 220, 145, 75, 8.5, "Font.I"),
            (paragraph, 220, 159, 155, 9.0, "Body"),
            ("Model evaluation", 35, 180, 85, 8.5, "Font.B"),
            (paragraph, 35, 194, 155, 9.0, "Body"),
        ])
    ]
    ordered_small_blocks = pdf_extract._three_column_order(small_blocks, 600)
    for order_index, block in enumerate(ordered_small_blocks):
        block.idx = order_index
    trailer_blocks = [
        pdf_extract.Block(f"p2:b{i}", 2, i, "other", text, [30, 70 + 70*i, 490, 88 + 70*i], size, "Font.B")
        for i, (text, size) in enumerate([
            (sample_title, 18.0),
            ("Editor's summary: publisher description", 9.0),
            ("View the article online", 9.0),
        ])
    ]
    small_skeleton = pdf_extract._build_skeleton_from_blocks(
        "small-headings-test.pdf", 2, {1: ordered_small_blocks, 2: trailer_blocks}, {},
        {"metadata": {"title": sample_title}, "anomalies": [], "warnings": []},
    )
    small_sections = small_skeleton["skeleton"]["sections"][1:]
    small_titles = [(sec["title"], sec["anchor"], sec["parent"]) for sec in small_sections]
    checks.append(("PDF sub-body-size headings follow three-column order",
                   small_titles == [
                       ("Model evaluation", "p1:b6", "s0"),
                       ("Application results", "p1:b2", "s0"),
                       ("First subtopic", "p1:b4", "h2"),
                       ("Second subtopic", "p1:b0", "h2"),
                   ], str(small_titles)))
    checks.append(("PDF trailer blocks remain addressable outside of article sections",
                   small_skeleton["report"].get("publisher_trailer_pages") == [2]
                   and all(b.kind == "artifact" for b in trailer_blocks)
                   and all(all(bid.startswith("p1:") for bid in sec["block_ids"]) for sec in small_sections),
                   str(small_skeleton["report"])))

    # heading_method == "none" enforces partial
    no_head_skel = make_skeleton()
    no_head_skel["heading_method"] = "none"
    _, nh_sum = run_validate(tmp, draft, skeleton=no_head_skel)
    checks.append(("heading_method=none downgrades success to partial", nh_sum.get("status") == "partial", str(nh_sum.get("problems"))))

    # A repeated paper title on the last page cannot be the entire body.
    trailer_skel = make_skeleton()
    paper_title = "An attention model for example sequence tasks"
    trailer_skel["metadata"]["title"] = paper_title
    trailer_skel["sections"] = [trailer_skel["sections"][0], trailer_skel["sections"][2]]
    trailer_skel["sections"][1]["title"] = paper_title
    trailer_draft = deepcopy(draft)
    trailer_draft["sections"] = trailer_draft["sections"][1:]
    _, trailer_summary = run_validate(tmp, trailer_draft, skeleton=trailer_skel)
    checks.append(("a publisher title page cannot count as the body",
                   trailer_summary.get("status") == "partial"
                   and trailer_summary.get("coverage", {}).get("body_sections_total") == 0
                   and bool(trailer_summary.get("coverage", {}).get("section_alignment_issue")),
                   str(trailer_summary.get("problems"))))

    # Replay a legacy successful result with 1/1 coverage of the publisher title page.
    trailer_out = os.path.join(tmp, "out")
    for filename in ("result.json", "validation.json"):
        path = os.path.join(trailer_out, filename)
        with open(path, encoding="utf-8") as stream:
            report = json.load(stream)
        if filename == "result.json":
            report["run_status"].update(status="success", reason=None, problems=[])
            coverage = report["evidence"]["coverage"]
        else:
            report.update(status="success", problems=[])
            coverage = report["coverage"]
        coverage.update(body_sections_total=1, body_sections_covered=1, section_alignment_issue=None)
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(report, stream)
    trailer_check = subprocess.run([sys.executable, "-B", os.path.join(HERE, "audit.py"), trailer_out],
                                   capture_output=True, text=True, encoding="utf-8")
    checks.append(("audit rejects legacy publisher-only success",
                   trailer_check.returncode == 1 and "no content-bearing body sections" in trailer_check.stdout,
                   trailer_check.stdout))

    grouped_quote = [{"quote_matched": True, "quote": "The experiment sample size was 10,000."}]
    whole_value, _ = build_notes.check_numeric_grounding({"value": 10000, "review": "supported"}, grouped_quote, {})
    prefix_value, _ = build_notes.check_numeric_grounding({"value": 10, "review": "supported"}, grouped_quote, {})
    checks.append(("numeric grounding treats comma-separated thousands as one number",
                   not whole_value and bool(prefix_value), str((whole_value, prefix_value))))

    # ---- 8. Quote normalization, CJK quote length, suggested_anchor, numeric grounding, resilience
    norm_match = build_notes.has_quote("Author’s “micro” 5 µg/mL in 中国 科学", "Author's \"micro\" 5 μg/mL in 中国科学")
    checks.append(("quote_text normalizes curly quotes, µ/μ, and CJK spaces", norm_match, str(norm_match)))

    zh_skel = {
        "source": "demo-zh.pdf",
        "metadata": {"title": "中文测试论文"},
        "pages": 1,
        "body_font_size": 10.0,
        "heading_method": "markdown",
        "sections": [
            {"sid": "s0", "number": "", "title": "Preamble", "level": 0, "anchor": "p1:b0", "page_start": 1, "page_end": 1, "block_ids": ["p1:b0"], "parent": ""},
            {"sid": "s1", "number": "1", "title": "引言与方法", "level": 1, "anchor": "p1:b0", "page_start": 1, "page_end": 1, "block_ids": ["p1:b0", "p1:b1"], "parent": "s0"},
        ],
        "blocks": [
            {"bid": "p1:b0", "page": 1, "idx": 0, "kind": "heading", "text": "1 引言与方法", "bbox": [], "font_size": 12.0, "font": "X", "bold": True, "section_path": [], "column": 0},
            {"bid": "p1:b1", "page": 1, "idx": 1, "kind": "paragraph", "text": "实验表明模型准确率达92.4%，显著高于基线88.1%。", "bbox": [], "font_size": 10.0, "font": "X", "bold": False, "section_path": ["1"], "column": 0},
        ],
        "figures": [], "tables": [], "page_meta": {},
    }
    zh_draft = {
        "run_status": {"status": "success"},
        "paper_card": {
            "research_question": {"value": "新方法能否提升准确率？", "source": "reported", "evidence": [{"anchor": "p1:b1", "quote": "准确率达92.4%"}]},
            "data": {"value": None, "source": "not_reported"},
            "method": {"value": "对比基线模型。", "source": "reported", "evidence": [{"anchor": "p1:b1", "quote": "显著高于基线88.1%"}]},
            "main_findings": {"value": "准确率达92.4%。", "source": "reported", "evidence": [{"anchor": "p1:b1", "quote": "准确率达92.4%"}]},
            "conclusion": {"value": "模型有效。", "source": "reported", "evidence": [{"anchor": "p1:b1", "quote": "准确率达92.4%"}]},
            "limitations": {"value": None, "source": "not_reported"},
            "scope_conditions": {"value": "实验数据集。", "source": "reported", "evidence": [{"anchor": "p1:b1", "quote": "实验表明模型准确率"}]},
            "open_questions": {"value": None, "source": "not_reported"},
        },
        "sections": [{"sid": "s1", "purpose": "验证准确率。", "results": "准确率达92.4%。", "evidence": [{"anchor": "p1:b1", "quote": "准确率达92.4%"}]}],
        "knowledge_points": [{"id": "KP-001", "term": "测试准确率", "type": "metric", "statement": "达到92.4%。", "evidence": [{"anchor": "p1:b1", "quote": "准确率达92.4%"}]}],
        "answers": [{"qid": "Q1", "answer": "92.4%。", "evidence": [{"anchor": "p1:b1", "quote": "准确率达92.4%"}]}],
    }
    zh_draft["answers"][0]["value"] = 92.4
    _, zh_sum = run_validate(tmp, zh_draft, {"questions": [{"qid": "Q1", "question": "准确率是多少？"}]}, "", skeleton=zh_skel)
    zh_md = open(os.path.join(tmp, "out", "notes.md"), encoding="utf-8").read()
    checks.append(("short CJK quote (>=6 chars) passes", zh_sum.get("status") == "success", str(zh_sum.get("problems"))))
    checks.append(("Chinese notes.md renders Chinese headings, backticks, single-page, and quotes",
                   "## 概览" in zh_md and "（第 1 页）" in zh_md and "`p1:b1`" in zh_md and "<code>" not in zh_md and "准确率达92.4%" in zh_md,
                   zh_md[:250]))

    # suggested_anchor on wrong block id
    sug_draft = deepcopy(draft)
    sug_draft["sections"][0]["evidence"] = [{"anchor": "p1:b1", "quote": "based solely on attention mechanisms"}]
    _, sug_sum = run_validate(tmp, sug_draft)
    failures = sug_sum.get("failures") or []
    checks.append(("failed anchor suggests matching block", bool(failures and failures[0].get("suggested_anchor") == "p1:b2"), str(failures)))

    # numeric grounding catches fabricated finding value
    num_bad = deepcopy(draft)
    num_bad["findings"] = [{
        "statement": "Observed effect was 15.8 units.", "value": 15.8, "unit": "units", "review": "supported",
        "evidence": [{"anchor": "p1:b1", "quote": "The observed effect was −0.35 units."}],
    }]
    _, num_sum = run_validate(tmp, num_bad)
    checks.append(("numeric grounding rejects ungrounded finding value", num_sum.get("status") == "partial" and bool(num_sum.get("fidelity_issues")), str(num_sum.get("fidelity_issues"))))

    num_ok = deepcopy(draft)
    num_ok["findings"] = [{
        "statement": "Observed effect was -0.35 units.", "value": -0.35, "unit": "units", "review": "supported",
        "evidence": [{"anchor": "p1:b1", "quote": "The observed effect was −0.35 units."}],
    }]
    _, num_ok_sum = run_validate(tmp, num_ok)
    checks.append(("numeric grounding accepts matching negative value (−0.35 == -0.35)", num_ok_sum.get("status") == "success" and not num_ok_sum.get("fidelity_issues"), str(num_ok_sum.get("problems"))))

    # malformed null/string fields do not crash build_notes
    mal = deepcopy(draft)
    mal["findings"] = None
    mal["sections"][0]["findings"] = None
    mal["sections"][1]["evidence"] = ["p2:b1"]
    rc_mal, mal_sum = run_validate(tmp, mal)
    checks.append(("malformed null findings and string evidence do not crash", rc_mal == 0 and mal_sum.get("status") == "partial", str(mal_sum.get("problems"))))

    # ---- 9. Multi-format extraction, prepare.py, inspect_skeleton.py, Harbor contracts, and audit.py
    case_dir = os.path.join(tmp, "mf_case")
    work_dir = os.path.join(tmp, "mf_work")
    out_mf = os.path.join(tmp, "mf_out")
    os.makedirs(case_dir, exist_ok=True)
    md_paper = os.path.join(case_dir, "main_paper.md")
    app_paper = os.path.join(case_dir, "appendix.md")
    with open(app_paper, "w", encoding="utf-8") as f:
        f.write("# Appendix\n\n## A.1 Extra\nSupplemental note.\n")
    with open(md_paper, "w", encoding="utf-8") as f:
        f.write(
            "# Sample Study\n\n"
            "## 1 Introduction\nWe test attention on N=500 samples.\n\n"
            "## 2 Results\nFigure 1 shows the architecture and Table 1 lists accuracy.\n\n"
            "Figure 1: Model diagram.\n\n"
            "Table 1: Benchmark scores.\n"
            "| Model | Accuracy |\n|---|---|\n| Baseline | 81.0% |\n| Ours | 91.5% |\n"
        )
    case_mf = {
        "case_id": "mf-harbor-test",
        "materials": [
            {"path": "appendix.md", "role": "supplement"},
            {"path": "main_paper.md", "role": "primary"},
        ],
        "output_contract": {
            "required": ["case_id", "status", "changes", "sources", "paper_title", "result"],
            "properties": {
                "paper_title": {"type": "string", "minLength": 3},
                "result": {"type": "object", "required": ["findings"]},
            },
        },
    }
    task_mf = "## 3. 需要回答的问题\n\n- **Q1**：What accuracy does Ours achieve?\n- 问题2：What is the batch size?\n"
    case_mf_path = os.path.join(case_dir, "case.json")
    task_mf_path = os.path.join(case_dir, "task.md")
    with open(case_mf_path, "w", encoding="utf-8") as f:
        json.dump(case_mf, f, ensure_ascii=False)
    with open(task_mf_path, "w", encoding="utf-8") as f:
        f.write(task_mf)

    p_prep = subprocess.run(
        [sys.executable, "-B", os.path.join(HERE, "prepare.py"),
         "--case", case_mf_path, "--work", work_dir, "--checkpoint", out_mf],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    csum = json.load(open(os.path.join(work_dir, "case_summary.json"), encoding="utf-8"))
    chk_res = json.load(open(os.path.join(out_mf, "result.json"), encoding="utf-8"))
    tpl_exists = os.path.exists(os.path.join(work_dir, "notes_draft.template.json"))
    checks.append(("prepare prioritizes primary over supplement", os.path.basename(csum.get("chosen_source") or "") == "main_paper.md", str(csum.get("chosen_source"))))
    checks.append(("questions_from handles Chinese headings, **Q1**：, and 问题2：",
                   [q["qid"] for q in csum.get("questions", [])] == ["Q1", "Q2"], str(csum.get("questions"))))
    checks.append(("prepare writes scaffold template and early partial checkpoint",
                   p_prep.returncode == 0 and tpl_exists and chk_res.get("status") == "partial",
                   f"rc={p_prep.returncode} tpl={tpl_exists} st={chk_res.get('status')}"))

    numbered_task = (
        "# 阅读任务 10　案例 READ-10B\n\n"
        "## 验收步骤\n\n"
        "1. 文件名称是否正确？\n"
        "2. 打开清单。\n\n"
        "阅读论文，然后依次回答三问。\n\n"
        "3. 说明实验目标。它针对哪个问题？补充适用范围。\n"
        "   用表中一项数据作为例子。\n"
        "5. 哪种模型的准确率更高？\n"
        "7. 交代对照条件。\n"
        "补充评价指标。\n\n"
        "交付要求：\n"
        "1. 提交说明。\n"
        "2. JSON 是否可解析？\n"
    )
    expected_questions = [
        {"qid": "Q3", "question": "说明实验目标。它针对哪个问题？补充适用范围。 用表中一项数据作为例子。"},
        {"qid": "Q5", "question": "哪种模型的准确率更高？"},
        {"qid": "Q7", "question": "交代对照条件。 补充评价指标。"},
    ]
    authoritative = {"questions": [{"qid": "Q3", "question": "使用案例清单的题意。"}]}
    checks.append(("case.json wording takes precedence over an inferred list ID",
                   prepare.questions_from(authoritative, numbered_task)
                   == [authoritative["questions"][0], *expected_questions[1:]], ""))
    checks.append(("unscoped question fallback remains available",
                   prepare.questions_from(None, "# Task title?\n\nWhat changed?\n")
                   == [{"qid": "Q1", "question": "What changed?"}], ""))
    checks.append(("explicit QID takes precedence over the inferred list ID",
                   prepare.questions_from(None, "## 必答题\n\n3. 说明方法。\n5. **Q3**：说明实验。\n")
                   == [{"qid": "Q3", "question": "说明实验。"}], ""))
    checks.append(("structured case ID takes precedence over the task header",
                   prepare.case_id_from({"id": "SET-12"}, numbered_task) == "SET-12", ""))
    checks.append(("explicit case metadata accepts an ID without digits",
                   prepare.case_id_from(None, "# Reading notes\n\ncase_id: `coastal-sands`\n\nRead the paper.") == "coastal-sands", ""))
    checks.append(("task case ID ignores a paper number, quote and example",
                   prepare.case_id_from(None, "# 阅读论文 10\n\n> 案例编号：S-91\n案例编号：S-92\n") is None
                   and prepare.case_id_from(None, "# 示例 案例 S-93\n\n# Case S-94\n") is None, ""))

    numbered_case_path = os.path.join(case_dir, "numbered_case.json")
    with open(numbered_case_path, "w", encoding="utf-8") as f:
        json.dump({"materials": case_mf["materials"]}, f)
    with open(task_mf_path, "w", encoding="utf-8") as f:
        f.write(numbered_task)
    numbered_work, numbered_out = os.path.join(tmp, "numbered-work"), os.path.join(tmp, "numbered-out")
    runner = [sys.executable, "-B", os.path.join(HERE, "run.py")]
    p_numbered = subprocess.run(
        [*runner, "prepare", "--case", numbered_case_path, "--work", numbered_work, "--checkpoint", numbered_out],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    with open(os.path.join(numbered_work, "questions.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    with open(os.path.join(numbered_work, "notes_draft.template.json"), encoding="utf-8") as f:
        numbered_draft = json.load(f)
    with open(os.path.join(numbered_work, "case_summary.json"), encoding="utf-8") as f:
        numbered_summary = json.load(f)
    with open(os.path.join(numbered_out, "result.json"), encoding="utf-8") as f:
        numbered_checkpoint = json.load(f)
    checks.append(("prepare and checkpoint retain a case ID declared in the task title",
                   numbered_summary["case_id"] == numbered_checkpoint["case_id"] == "READ-10B",
                   str(numbered_summary["case_id"])))
    checks.append(("prepare retains scoped numbers, complete wording and continuation lines",
                   p_numbered.returncode == 0 and manifest == expected_questions
                   and numbered_draft["required_questions"] == expected_questions
                   and [{k: a[k] for k in ("qid", "question")} for a in numbered_draft["answers"]] == expected_questions,
                   str(manifest)))

    stale_answer = {"qid": "Q3", "question": expected_questions[1]["question"], "answer": "A stale answer."}
    numbered_draft["answers"][1]["question"] = "比较模型准确率。"
    numbered_draft["answers"][2].pop("question")
    numbered_draft["answers"] = [*reversed(numbered_draft["answers"][1:]), stale_answer]
    with open(os.path.join(numbered_work, "notes_draft.json"), "w", encoding="utf-8") as f:
        json.dump(numbered_draft, f, ensure_ascii=False)
    p_numbered = subprocess.run(
        [*runner, "validate", numbered_work, numbered_out, numbered_case_path, task_mf_path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    with open(os.path.join(numbered_out, "result.json"), encoding="utf-8") as f:
        numbered_result = json.load(f)
    with open(os.path.join(numbered_out, "notes.md"), encoding="utf-8") as f:
        numbered_notes = f.read()
    numbered_validation = json.loads(p_numbered.stdout)
    coverage = numbered_validation.get("coverage") or {}
    delivered_questions = [{k: a[k] for k in ("qid", "question")} for a in numbered_result["result"]["answers"]]
    note_labels = [f"- **{q['qid']} · {q['question']}**" for q in expected_questions]
    checks.append(("validation enforces required IDs and delivers complete prompts in list order",
                   p_numbered.returncode == 0 and coverage.get("questions_missing") == ["Q3"]
                   and numbered_result["case_id"] == "READ-10B"
                   and delivered_questions == expected_questions
                   and all(label in numbered_notes for label in note_labels)
                   and [numbered_notes.index(label) for label in note_labels]
                   == sorted(numbered_notes.index(label) for label in note_labels),
                   str(coverage)))
    checks.append(("a stale draft answer matching another question is left unassigned",
                   numbered_validation["status"] == "partial"
                   and any("answer:Q3 has a mismatched question" in p and "Q5" in p
                           for p in numbered_validation["problems"])
                   and numbered_result["result"]["answers"][0]["status"] == "missing"
                   and "A stale answer." not in numbered_notes,
                   str(numbered_validation["problems"])))
    with open(task_mf_path, "w", encoding="utf-8") as f:
        f.write(task_mf)

    # inspect & locate on extracted Markdown skeleton
    mf_skel = json.load(open(os.path.join(work_dir, "skeleton.json"), encoding="utf-8"))
    checks.append(("Markdown extractor captures structured table and figure mentions",
                   len(mf_skel.get("tables", [])) == 1 and "s2" in (mf_skel["figures"][0].get("mentioned_in_sids") or []),
                   str(mf_skel.get("tables"))))
    p_ins = subprocess.run([sys.executable, "-B", os.path.join(HERE, "inspect_skeleton.py"), "inspect", work_dir, "--tables"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    p_loc = subprocess.run([sys.executable, "-B", os.path.join(HERE, "inspect_skeleton.py"), "locate", work_dir, "test attention on N=500"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    loc_json = json.loads(p_loc.stdout or "{}")
    checks.append(("inspect --tables prints Markdown table", "| Model | Accuracy |" in (p_ins.stdout or ""), (p_ins.stdout or "")[:120]))
    checks.append(("locate returns exact block anchor", bool(loc_json.get("exact_matches")), str(loc_json)))

    # Complete Harbor contract test + audit.py pass & fail cases
    harbor_case = {
        "case_id": "harbor-proj",
        "output_contract": {
            "required": ["case_id", "status", "changes", "sources", "result"],
            "summary": "string",
            "properties": {
                "result": {"type": "object", "required": ["findings"]},
            },
        },
    }
    harbor_draft = deepcopy(draft)
    harbor_draft["findings"] = [{
        "statement": "Attention replaces recurrence.", "review": "supported",
        "evidence": [{"anchor": "p1:b2", "quote": "based solely on attention mechanisms"}],
    }]
    _, h_sum = run_validate(tmp, harbor_draft, harbor_case)
    h_res = json.load(open(os.path.join(tmp, "out", "result.json"), encoding="utf-8"))
    p_aud_ok = subprocess.run([sys.executable, "-B", os.path.join(HERE, "audit.py"), os.path.join(tmp, "out")],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
    checks.append(("Harbor auto-projects status/changes/sources/summary -> success",
                   h_sum.get("status") == "success" and h_res.get("status") == "success"
                   and isinstance(h_res.get("sources"), list) and isinstance(h_res.get("summary"), str) and p_aud_ok.returncode == 0,
                   f"st={h_sum.get('status')} probs={h_sum.get('problems')} audit_rc={p_aud_ok.returncode}"))

    # Schema constraint check (minItems violation)
    schema_bad_case = {
        "case_id": "schema-bad",
        "output_contract": {
            "required": ["status", "result"],
            "properties": {"result": {"type": "object", "required": ["findings"], "properties": {"findings": {"type": "array", "minItems": 5}}}},
        },
    }
    _, sb_sum = run_validate(tmp, harbor_draft, schema_bad_case)
    sb_res = json.load(open(os.path.join(tmp, "out", "result.json"), encoding="utf-8"))
    p_aud_bad = subprocess.run([sys.executable, "-B", os.path.join(HERE, "audit.py"), os.path.join(tmp, "out")],
                               capture_output=True, text=True, encoding="utf-8", errors="replace")
    checks.append(("schema minItems violation downgrades & syncs status + fails audit",
                   sb_sum.get("status") == "partial" and sb_res.get("status") == "partial"
                   and bool(sb_sum.get("coverage", {}).get("output_schema_errors")) and p_aud_bad.returncode == 1,
                   f"st={sb_sum.get('status')} errs={sb_sum.get('coverage', {}).get('output_schema_errors')} aud={p_aud_bad.returncode}"))

    # JATS XML ingestion check
    xml_path = os.path.join(tmp, "sample.xml")
    with open(xml_path, "w", encoding="utf-8") as f:
        f.write("<article><front><article-meta><title-group><article-title>XML Paper</article-title></title-group>"
                "<abstract><p>Short abstract text here.</p></abstract></article-meta></front>"
                "<body><sec><title>1 Methods</title><p>We measured 42 samples in triplicate.</p></sec></body></article>")
    xml_res = pdf_extract.extract(xml_path)
    checks.append(("JATS XML extracts into skeleton",
                   xml_res.get("status") == "success" and xml_res["report"].get("heading_method") == "jats-xml"
                   and xml_res["report"].get("sections") == 2, str(xml_res.get("report"))))

    # prepare --checkpoint emits refused when no source exists
    empty_in = os.path.join(tmp, "empty_in")
    empty_work = os.path.join(tmp, "empty_work")
    empty_out = os.path.join(tmp, "empty_out")
    os.makedirs(empty_in, exist_ok=True)
    empty_case = os.path.join(empty_in, "case.json")
    with open(empty_case, "w", encoding="utf-8") as f:
        json.dump({"case_id": "empty-case"}, f)
    p_empty = subprocess.run(
        [sys.executable, "-B", os.path.join(HERE, "prepare.py"), "--case", empty_case, "--work", empty_work, "--checkpoint", empty_out],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    empty_rj = json.load(open(os.path.join(empty_out, "result.json"), encoding="utf-8"))
    checks.append(("prepare --checkpoint with no source exits 2 and emits refused result.json",
                   p_empty.returncode == 2 and (empty_rj.get("run_status") or {}).get("status") == "refused",
                   f"rc={p_empty.returncode} st={(empty_rj.get('run_status') or {}).get('status')}"))

    # Round-2 extraction & rendering regression checks
    # (1) Single-column wide-body page with 2 side-by-side author blocks stays ncols=1; centered spans col=-1
    w_blocks = [
        {"type": 0, "bbox": [90, 80, 270, 120], "lines": [{"spans": [{"text": "Author One, Department of Computer Science, University Alpha, Cityville USA"}]}]},
        {"type": 0, "bbox": [330, 80, 520, 120], "lines": [{"spans": [{"text": "Author Two, Department of Machine Learning, Institute Beta, Metropolis USA"}]}]},
        {"type": 0, "bbox": [90, 200, 520, 300], "lines": [{"spans": [{"text": " ".join(["word"] * 45)}]}]},
        {"type": 0, "bbox": [90, 320, 520, 420], "lines": [{"spans": [{"text": " ".join(["word"] * 45)}]}]},
        {"type": 0, "bbox": [90, 440, 520, 540], "lines": [{"spans": [{"text": " ".join(["word"] * 45)}]}]},
    ]
    checks.append(("_detect_columns keeps wide single-col body with 2 author cols as 1",
                   pdf_extract._detect_columns(w_blocks, 612.0) == 1,
                   str(pdf_extract._detect_columns(w_blocks, 612.0))))
    checks.append(("_column_of returns -1 for centered heading in 2-col page",
                   pdf_extract._column_of(240.0, 372.0, 2, 612.0) == -1,
                   str(pdf_extract._column_of(240.0, 372.0, 2, 612.0))))

    # (2) _is_table_candidate_valid rejects diagram/attention noise grids and keeps real tables
    checks.append(("_is_table_candidate_valid rejects >15-col grid",
                   not pdf_extract._is_table_candidate_valid([["a"] * 16, ["1"] * 16], [50, 50, 500, 200], [], []),
                   "16 cols accepted"))
    checks.append(("_is_table_candidate_valid rejects Figure-caption diagram box",
                   not pdf_extract._is_table_candidate_valid(
                       [["Token", "Val"], ["CLS", "1"]], [80, 100, 320, 260], [270.0], []),
                   "diagram accepted"))
    checks.append(("_is_table_candidate_valid accepts real 2x2 numeric table",
                   pdf_extract._is_table_candidate_valid(
                       [["Model", "Acc"], ["GELU", "92.4%"]], [80, 100, 320, 200], [], [90.0]),
                   "valid table rejected"))
    checks.append(("_is_table_candidate_valid rejects sparse 3x3 diagram on figure-only page",
                   not pdf_extract._is_table_candidate_valid(
                       [["T1", "...", "TN"], ["BERT", "", ""], ["E1", "", ""]], [350, 90, 470, 165], [450.0], []),
                   "diagram-like 3x3 accepted"))

    # (3) _reconstruct_borderless_tables handles caption-above multi-block & caption-below tables
    b_cap_above = pdf_extract.Block("p1:b0", 1, 0, "caption", "Table 1: Caption above.", [80, 100, 420, 114], 10.0, "F", False, ["1"], 0)
    b_hdr_above = pdf_extract.Block("p1:b1", 1, 1, "paragraph", "Model Acc", [80, 118, 340, 132], 10.0, "F", False, ["1"], 0)
    b_dat_above = pdf_extract.Block("p1:b2", 1, 2, "paragraph", "GELU 92.4", [80, 136, 340, 152], 10.0, "F", False, ["1"], 0)
    b_prose_after = pdf_extract.Block("p1:b3", 1, 3, "paragraph", "Residual Dropout We apply dropout to the output of each sub-layer before residual addition.", [80, 165, 500, 195], 10.0, "F", False, ["1"], 0)
    b_head_after = pdf_extract.Block("p1:b4", 1, 4, "paragraph", "3.5 Positional Encoding", [80, 200, 260, 214], 10.0, "F", True, ["1"], 0)
    b_dat_below = pdf_extract.Block("p2:b0", 2, 0, "paragraph", "Base 84.5", [80, 200, 340, 216], 10.0, "F", False, ["2"], 0)
    b_cap_below = pdf_extract.Block("p2:b1", 2, 1, "caption", "Table 2: Caption below.", [80, 224, 420, 238], 10.0, "F", False, ["2"], 0)
    b_hdr_below = pdf_extract.Block("p2:b2", 2, 2, "paragraph", "Sys Score", [80, 182, 340, 196], 10.0, "F", False, ["2"], 0)
    item_lkp = {
        id(b_hdr_above): {"raw_lines": [{"bbox": [80, 118, 340, 132], "spans": [{"bbox": [80, 118, 150, 132], "text": "Model"}, {"bbox": [240, 118, 310, 132], "text": "Acc"}]}]},
        id(b_dat_above): {"raw_lines": [{"bbox": [80, 136, 340, 152], "spans": [{"bbox": [80, 136, 150, 152], "text": "GELU"}, {"bbox": [240, 136, 310, 152], "text": "92.4"}]}]},
        id(b_prose_after): {"raw_lines": [{"bbox": [80, 165, 500, 180], "spans": [{"bbox": [80, 165, 160, 180], "text": "Residual Dropout"}, {"bbox": [175, 165, 500, 180], "text": "We apply dropout to the output of each sub-layer before residual addition."}]}]},
        id(b_head_after): {"raw_lines": [{"bbox": [80, 200, 260, 214], "spans": [{"bbox": [80, 200, 100, 214], "text": "3.5"}, {"bbox": [115, 200, 260, 214], "text": "Positional Encoding"}]}]},
        id(b_hdr_below): {"raw_lines": [{"bbox": [80, 182, 340, 196], "spans": [{"bbox": [80, 182, 150, 196], "text": "Sys"}, {"bbox": [240, 182, 310, 196], "text": "Score"}]}]},
        id(b_dat_below): {"raw_lines": [{"bbox": [80, 200, 340, 216], "spans": [{"bbox": [80, 200, 150, 216], "text": "Base"}, {"bbox": [240, 200, 310, 216], "text": "84.5"}]}]},
    }
    ordered_bl, recon_tbls = pdf_extract._reconstruct_borderless_tables(
        [b_cap_above, b_hdr_above, b_dat_above, b_prose_after, b_head_after, b_hdr_below, b_dat_below, b_cap_below],
        item_lkp, [], 612.0,
    )
    tbl_blocks = [b for b in ordered_bl if b.kind == "table"]
    checks.append(("_reconstruct_borderless_tables handles caption-above & caption-below without swallowing prose/headings",
                   len(recon_tbls) == 2 and len(tbl_blocks) == 2
                   and "92.4" in tbl_blocks[0].text and "Residual Dropout" not in tbl_blocks[0].text
                   and "3.5" not in tbl_blocks[0].text and "84.5" in tbl_blocks[1].text,
                   f"tbls={len(recon_tbls)} blk_kinds={[b.kind for b in ordered_bl]}"))

    # (4) _tag_noise_and_figtext tags venue footer, footnote, and drawing-cluster figure_text
    bbp = {
        1: [
            pdf_extract.Block("p1:b0", 1, 0, "paragraph", "Body sentence with regular text size.", [72, 100, 500, 120], 10.0, "F", False, [], 0),
            pdf_extract.Block("p1:b1", 1, 1, "paragraph", "1Equal contribution during internship.", [72, 700, 480, 712], 8.0, "F", False, [], 0),
            pdf_extract.Block("p1:b2", 1, 2, "paragraph", "Proceedings of NAACL-HLT 2019, pages 4171-4186", [72, 750, 480, 762], 8.0, "F", False, [], 0),
        ],
        2: [
            pdf_extract.Block("p2:b0", 2, 0, "paragraph", "0.5", [100, 120, 120, 130], 7.0, "F", False, [], 0),
            pdf_extract.Block("p2:b1", 2, 1, "paragraph", "Prose paragraph between graphic boxes should stay paragraph.", [72, 300, 520, 340], 10.0, "F", False, [], 0),
        ],
    }
    pdf_extract._tag_noise_and_figtext(
        bbp, {1: {}, 2: {}}, 10.0, {1: 792.0, 2: 792.0},
        drawing_clusters_by_page={1: [], 2: [[80.0, 90.0, 300.0, 240.0]]},
    )
    checks.append(("_tag_noise_and_figtext tags footnote, venue footer artifact, and cluster figure_text",
                   bbp[1][1].kind == "footnote" and bbp[1][2].kind == "artifact"
                   and bbp[2][0].kind == "figure_text" and bbp[2][1].kind == "paragraph",
                   f"kinds={[b.kind for b in bbp[1] + bbp[2]]}"))

    # (5) empty is_container section is excluded from mandatory body coverage, zh formatting, and --block selector
    c_skel = make_skeleton()
    c_skel["blocks"][1]["text"] = "The observed effect reached 12.57% over baseline."
    c_skel["sections"] = [
        {"sid": "s0", "number": "", "title": "Preamble", "level": 0, "anchor": "p1:b0",
         "page_start": 1, "page_end": 1, "block_ids": ["p1:b0"], "parent": ""},
        {"sid": "s1", "number": "1", "title": "Introduction", "level": 1, "anchor": "p1:b0",
         "page_start": 1, "page_end": 1, "block_ids": ["p1:b0", "p1:b1", "p1:b2"], "parent": "s0"},
        {"sid": "s2", "number": "2", "title": "Method", "level": 1, "anchor": "p2:b0",
         "page_start": 2, "page_end": 2, "block_ids": ["p2:b0"], "parent": "s0", "is_container": True},
        {"sid": "s2.1", "number": "2.1", "title": "Scaled Attention", "level": 2, "anchor": "p2:b1",
         "page_start": 2, "page_end": 2, "block_ids": ["p2:b1", "p2:b2"], "parent": "s2"},
    ]
    c_skel["section_stats"].append({"sid": "s2.1", "title": "Scaled Attention", "chars": 80, "blocks": 2,
                                    "pages": [2, 2], "equations": False, "images_nearby": False})
    c_draft = deepcopy(draft)
    c_draft["paper_card"]["research_question"]["evidence"] = [{"anchor": "p1:b1", "quote": "12.57% over baseline"}]
    c_draft["paper_card"]["scope_conditions"]["evidence"] = [{"anchor": "p1:b2", "quote": "based solely on attention"}]
    c_draft["sections"] = [
        {"sid": "s1", "purpose": "Intro.", "evidence": [{"anchor": "p1:b1", "quote": "12.57% over baseline"}]},
        {"sid": "s2.1", "purpose": "Scaled dot products.", "evidence": [{"anchor": "p2:b1", "quote": "softmax over scaled dot products"}]},
    ]
    c_draft["findings"] = [{
        "statement": "Accuracy improved by 12.57%", "value": "12.57", "unit": "%", "review": "supported",
        "evidence": [{"anchor": "p1:b1", "quote": "12.57% over baseline"}],
    }]
    c_draft["answers"] = [{"qid": "Q1", "status": "not_reported", "reason": "论文未披露代码仓库。"}]
    _, c_sum = run_validate(tmp, c_draft, task_md="请阅读论文并输出中文结构化笔记。\n## 任务问题\n1. Q1：是否开源代码？\n", skeleton=c_skel)
    c_md = open(os.path.join(tmp, "out", "notes.md"), encoding="utf-8").read()
    checks.append(("is_container parent excluded from missing sections & zh notes format cleanly",
                   c_sum.get("status") == "success" and not (c_sum.get("coverage") or {}).get("sections_missing")
                   and "12.57%" in c_md and "12.57 %" not in c_md and "**未报告**" in c_md,
                   f"st={c_sum.get('status')} miss={c_sum.get('coverage', {}).get('sections_missing')} probs={c_sum.get('problems')}"))

    p_blk = subprocess.run([sys.executable, "-B", os.path.join(HERE, "inspect_skeleton.py"), "inspect", work_dir, "--block", "p1:b0"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
    checks.append(("inspect --block selector prints target block",
                   p_blk.returncode == 0 and "p1:b0" in (p_blk.stdout or ""), (p_blk.stdout or "")[:120]))

    # Round-3 DeepSeek blind-test regression checks
    # (1) _expand_multiline_row splits aligned booktabs cells & _norm_table_cell collapses decimal spaces
    exp_rows = pdf_extract._expand_multiline_row([
        "(A)",
        "1 512 512\n4 128 128",
        "5.29 24.9\n5.00 25.5",
    ])
    checks.append(("_expand_multiline_row expands aligned multi-line booktabs cells",
                   exp_rows == [["(A)", "1 512 512", "5.29 24.9"], ["", "4 128 128", "5.00 25.5"]],
                   str(exp_rows)))
    checks.append(("_norm_table_cell collapses spaced decimals (3 . 3 -> 3.3)",
                   pdf_extract._norm_table_cell("3 . 3 · 10 18") == "3.3 · 10 18",
                   pdf_extract._norm_table_cell("3 . 3 · 10 18")))

    # (2) Case-insensitive has_quote, Markdown --tables quote normalization, and same-block hint
    checks.append(("has_quote matches case-insensitively",
                   build_notes.has_quote("The shorter these paths between positions.", "the shorter these paths"),
                   "case-insensitive failed"))
    checks.append(("has_quote accepts Markdown --tables excerpt against raw table block",
                   build_notes.has_quote(
                       "Model | EN-DE | EN-FR ; Transformer (base) | 27.3 | 38.1",
                       "| Transformer (base) | 27.3 | 38.1 |",
                   ),
                   "markdown table excerpt failed"))
    hint_res = build_notes.validate_anchor(
        "p1:b1", "most sequence models rely on convolution",
        {b["bid"]: b for b in make_skeleton()["blocks"]}, 2,
    )
    checks.append(("validate_anchor emits closest same-block hint when quote fails in block",
                   not hint_res["ok"] and "closest in p1:b1" in " ".join(hint_res["issues"]),
                   str(hint_res["issues"])))

    # (3) Scientific notation numeric grounding against PDF-spaced exponent text
    sci_blocks = {"p8:b1": {"bid": "p8:b1", "page": 8, "text": "Transformer (base) | 27.3 | 38.1 | 3 . 3 · 10 18"}}
    sci_ev = [{"anchor": "p8:b1", "quote": "Transformer (base) | 27.3 | 38.1 | 3 . 3 · 10 18", "quote_matched": True}]
    sci_issues_1, _ = build_notes.check_numeric_grounding({"review": "supported", "value": "3.3e18"}, sci_ev, sci_blocks)
    sci_issues_2, _ = build_notes.check_numeric_grounding({"review": "supported", "value": "3.3×10^18"}, sci_ev, sci_blocks)
    sci_issues_bad, _ = build_notes.check_numeric_grounding({"review": "supported", "value": "9.9e18"}, sci_ev, sci_blocks)
    checks.append(("check_numeric_grounding accepts 3.3e18 & 3.3×10^18 against '3 . 3 · 10 18' and rejects 9.9e18",
                   not sci_issues_1 and not sci_issues_2 and bool(sci_issues_bad),
                   f"e={sci_issues_1} x={sci_issues_2} bad={sci_issues_bad}"))

    # (4) run.py validate accepts flag-based invocation and prepare reports body_sections_expected
    prep_stdout_json = json.loads((p_prep.stdout or "{}").strip())
    checks.append(("prepare stdout reports sections_total and body_sections_expected",
                   isinstance(prep_stdout_json.get("sections_total"), int)
                   and isinstance(prep_stdout_json.get("body_sections_expected"), int),
                   str(prep_stdout_json)))
    flag_work = os.path.join(tmp, "flag_work")
    flag_out = os.path.join(tmp, "flag_out")
    os.makedirs(flag_work, exist_ok=True)
    with open(os.path.join(flag_work, "skeleton.json"), "w", encoding="utf-8") as f:
        json.dump(make_skeleton(), f, ensure_ascii=False)
    with open(os.path.join(flag_work, "notes_draft.json"), "w", encoding="utf-8") as f:
        json.dump(draft, f, ensure_ascii=False)
    p_run_flag = subprocess.run(
        [sys.executable, "-B", os.path.join(HERE, "run.py"), "validate", "--work", flag_work, "--out", flag_out],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    checks.append(("run.py validate accepts --work/--out flags",
                   p_run_flag.returncode == 0 and os.path.exists(os.path.join(flag_out, "result.json")),
                   f"rc={p_run_flag.returncode} err={(p_run_flag.stderr or '')[:120]}"))
    checks.append(("Chinese notes.md localizes paper card labels (研究问题 / 论文报告)",
                   "| 研究问题 |" in c_md and "| 论文报告 |" in c_md,
                   "missing localized card labels"))


    # Regression cases from multi-paper runs.
    from quality import asset_index
    checks.append(("PDF space near plus-minus matches full quote",
                   build_notes.has_quote("radius 41\uf0a0±\uf0a02 μas", "radius 41 ± 2 μas"), ""))
    checks.append(("unknown private glyph remains significant",
                   not build_notes.has_quote("radius 41\ue1232", "radius 412"), ""))
    checks.append(("middle-dot decimal keeps structured value",
                   not build_notes.check_numeric_grounding({"review":"supported","value":1.59},
                   [{"quote_matched":True,"quote":"rate ratio 1·59","anchor":"p1:b1"}], {})[0], ""))
    checks.append(("a number in another sentence cannot support the quoted claim",
                   bool(build_notes.check_numeric_grounding({"review":"supported","value":42},
                   [{"quote_matched":True,"quote":"Group A rate was 8","anchor":"p1:b1"}],
                   {"p1:b1":{"text":"Group A rate was 8. Group B had 42 participants."}})[0]), ""))
    checks.append(("clearing value cannot skip a quantitative finding",
                   bool(build_notes.check_numeric_grounding({"review":"supported","value":None,
                   "statement":"The rate ratio was 1.59"}, [], {})[0]), ""))
    checks.append(("plural figure prose is not a caption",
                   pdf_extract._match_caption("Figures 12 and 13 compare images") is None, ""))
    checks.append(("table registry accepts captionless table",
                   "TAB-1" in asset_index({"tables":[{"tid":"TAB-1","page":6,"anchor":"p6:b7"}]}), ""))
    missing = json.loads(json.dumps(draft))
    missing["answers"] = []
    _, missing_summary = run_validate(tmp, missing)
    checks.append(("missing task answer cannot become success",
                   missing_summary.get("coverage",{}).get("questions_missing")==["Q1"], str(missing_summary)))
    no_manifest = json.loads(json.dumps(draft))
    no_manifest.pop("required_questions", None)
    _, manifest_summary = run_validate(tmp, no_manifest)
    checks.append(("answers without task manifest are partial",
                   manifest_summary.get("status")=="partial", str(manifest_summary)))
    review_issue = __import__("quality").review_checks({"formula_checks":[
        {"anchor":"p1:b1","source_transcription":"N/g ≫ 1","used_transcription":"N/g > 1",
         "review":"confirmed","image_path":__file__}]}, {"p1:b1":{"text":"condition"}}, build_notes.has_quote, build_notes.quote_text)
    checks.append(("visual transcription keeps strict inequality strength", bool(review_issue), str(review_issue)))


    from quality import table_quantity_issues
    table_source = {"tables":[{"tid":"T2","anchor":"p1:b1","rows":[
        ["Endpoint", "Higher dose", "Usual care", "RR"],
        ["Mortality", "123", "75", "1·59"],
        ["Ventilation", "119", "85", "1·30"]]}]}
    table_evidence = [{"anchor":"p1:b1","quote_matched":True,"quote":"Mortality | 123 | 75 | 1·59"}]
    table_good = {"value":123, "source_row":"Mortality", "source_column":"Higher dose"}
    table_bad = {**table_good,"source_column":"Usual care"}
    checks.append(("table value stays in the correct group column",
                   not table_quantity_issues(table_good, table_source, table_evidence, build_notes.quote_text, build_notes.check_numeric_grounding)
                   and bool(table_quantity_issues(table_bad, table_source, table_evidence, build_notes.quote_text, build_notes.check_numeric_grounding)), ""))

    def positioned_line(x, y, text):
        return {"bbox": (x, y, x + len(text), y + 8), "spans": [{"text": text}]}

    grouped_rows = pdf_extract._rows_from_aligned_blocks([
        [positioned_line(0, 0, "Method"), positioned_line(80, 0, "Solved"), positioned_line(80, 9, "(out of 30)")],
        [positioned_line(0, 24, "Category A"), positioned_line(30, 24, "Wrapped method"),
         positioned_line(30, 32, "with description"), positioned_line(80, 24, "10")],
        [positioned_line(30, 45, "Another method"), positioned_line(80, 45, "4")],
    ])
    grouped_source = {"tables": [{"tid": "T1", "anchor": "p5:b2", "rows": grouped_rows}]}
    grouped_evidence = [{"anchor": "p5:b2", "quote_matched": True, "quote": "Another method | 4"}]
    grouped_value = {"value": 4, "source_row": "Another method", "source_column": "Solved (out of 30)"}
    checks.append(("borderless table preserves wrapped labels and grouped row binding",
                   grouped_rows == [["Method", "", "Solved (out of 30)"],
                                    ["Category A", "Wrapped method with description", "10"],
                                    ["", "Another method", "4"]]
                   and not table_quantity_issues(grouped_value, grouped_source, grouped_evidence, build_notes.quote_text, build_notes.check_numeric_grounding)
                   and bool(table_quantity_issues({**grouped_value, "source_row": "Wrapped method with description"}, grouped_source,
                                                    grouped_evidence, build_notes.quote_text, build_notes.check_numeric_grounding)), ""))

    checks.append(("scientific notation equals ordinary numeric value",
                   not build_notes.check_numeric_grounding({"review":"supported","value":160000000},
                   [{"quote_matched":True,"quote":"brightness 1.6 × 10^8 K"}], {})[0], ""))
    count_quote = "1.5M configurations covered 150k unique MP structures."
    for label, value, unit, quote, expected in [
        ("expanded count binds to configurations",1500000,"构型",count_quote,True),
        ("expanded count binds to structures",150000,"structures",count_quote,True),
        ("neighboring count uses another noun",150000,"构型",count_quote,False),
        ("mantissa is not the count",1.5,"构型",count_quote,False),
        ("molar concentration supplies no count",1500000,"构型","solution at 1.5 M",False),
        ("model size identifier supplies no count",1500000,"构型","Model-1.5M generated configurations",False),
    ]:
        issues, _ = build_notes.check_numeric_grounding({"review":"supported","value":value,"unit":unit},
                          [{"quote_matched":True,"quote":quote}], {})
        checks.append((label, bool(issues) != expected, str(issues)))
    for label, value, unit, metric, quote, expected in [
        ("spelled solver count",10,"题（共30题）","解题数","Our previous method only solves ten problems.",True),
        ("wrong spelled count",8,"题","解题数","Our previous method only solves ten problems.",False),
        ("negated solved count",10,"题","解题数","The method never solved ten problems.",False),
        ("spelled DFT count",5,"个","单点DFT计算数","Fine-tuning with just five single-point DFT calculation.",True),
        ("classification count is not a DFT count",5,"个","分类模型数","With five single-point DFT calculations.",False),
        ("bare one is not an observed problem count",1,"题","解题数","One method was considered.",False),
    ]:
        issues, _ = build_notes.check_numeric_grounding({"review":"supported","value":value,"unit":unit,"metric":metric},
                          [{"quote_matched":True,"quote":quote}], {})
        checks.append((label, bool(issues) != expected, str(issues)))

    measurements = "Mean drift for glass was 0.8 mm. Mean drift for steel was 2.4 mm."
    checks.append(("parallel group measurements retain their own values",
                   build_notes.measurement_pair_matches(measurements, "glass", "0.8 mm")
                   and build_notes.measurement_pair_matches(measurements, "steel", "2.4 mm")
                   and not build_notes.measurement_pair_matches(measurements, "glass", "2.4 mm")
                   and not build_notes.measurement_pair_matches(measurements, "steel", "0.8 mm"), ""))
    checks.append(("a following explanatory sentence can carry the measurement",
                   build_notes.measurement_pair_matches("The strip was tested at night. Its drift was 1.2 mm.",
                                                        "strip", "1.2 mm"), ""))

    heading_draft = deepcopy(draft)
    heading_draft["answers"][0]["evidence"][0]["anchor"] = "p1:b0"
    _, strict_heading = run_validate(tmp, heading_draft)
    proposals = strict_heading.get("heading_anchor_repairs", [])
    checks.append(("heading repair is only proposed on the strict path",
                   strict_heading.get("anchors_failed") == 1 and proposals and not proposals[0]["applied"], ""))
    _, repaired_heading = run_validate(tmp, heading_draft, extra_args=["--repair-heading-anchors"])
    with open(os.path.join(tmp, "out", "result.json"), encoding="utf-8") as stream:
        fixed_ev = json.load(stream)["result"]["answers"][0]["evidence"][0]
    with open(os.path.join(tmp, "out", "notes.md"), encoding="utf-8") as stream:
        rendered = stream.read()
    checks.append(("explicit heading repair updates delivered answer and rendered citation",
                   repaired_heading.get("anchors_failed") == 0 and fixed_ev["anchor"] == "p1:b2"
                   and fixed_ev.get("submitted_anchor") == "p1:b0" and fixed_ev["quote"] == "attention mechanisms"
                   and "`p1:b2`" in rendered and "`p1:b0`" not in rendered, ""))
    body = {"page": 1, "kind": "paragraph", "text": "The effect was 12.5 units."}
    heading = {"page": 1, "kind": "heading", "text": "Results"}
    blocks = {"p1:b0": heading, "p1:b1": body}
    repair = build_notes.unique_heading_repair
    checks.append(("heading repair rejects ambiguous blocks and cross-page matches",
                   repair("p1:b0", body["text"], {**blocks, "p1:b2": body}) is None
                   and repair("p1:b0", body["text"], {"p1:b0": heading, "p2:b1": {**body, "page": 2}}) is None, ""))
    checks.append(("heading repair rejects changed and truncated values",
                   repair("p1:b0", "The effect was 12.7 units.", blocks) is None
                   and repair("p1:b0", "The effect was 12", blocks) is None, ""))

    from quality import answer_quantity_issues
    def bound(value, unit, metric, quote):
        return {"value":value,"unit":unit,"metric":metric,"evidence":[{"quote":quote,"quote_matched":True}]}
    measures = [bound(12,"ms","latency","latency 12 ms"),bound(4,"%","accuracy","accuracy 4%")]
    for title, sentence, rows, expected in [
        ("complete independent measures", "Latency 12 ms; accuracy 4%.", measures, False),
        ("unbound second measure", "Latency 12 ms; accuracy 7%.", measures, True),
        ("percentage points differ from percent", "准确率提高4个百分点。", measures, True),
        ("same value on wrong outcome", "死亡率4%。", [bound(4,"%","pneumonia","pneumonia 4%")], True),
        ("CI endpoints in distinct outcomes", "死亡：95% CI 1.2–1.8；肺炎：95% CI 1.2–1.7。",
         [bound(1.2,"","mortality","mortality CI 1.2–1.8"),bound(1.8,"","mortality","mortality CI 1.2–1.8"),
          bound(1.7,"","pneumonia","pneumonia CI 1.2–1.7")], True),
        ("mislabeled source unit", "Latency 12 ms.", [bound(12,"ms","latency","latency 12 s")], True),
        ("range-valued record", "7 to 14%",[bound("7 to 14","%","gain","gain 7 to 14%")],False),
        ("paper and model identifiers", "Fig. 3.2, MACE-MP-0b3, 2018, sequence length 2K.",[],False),
    ]:
        errors=answer_quantity_issues({"answer":sentence,"quantities":rows})
        checks.append((title,bool(errors)==expected,str(errors)))
    from inspect_skeleton import search_excerpt
    import re as search_re
    prefix = "Introductory text. " * 50
    passage = prefix + "Straße sample (Source, 2015) reported a value of 12." + prefix
    for title, query, pattern, expected in [
        ("late literal search shows contiguous attributed source", "STRASSE SAMPLE", None, "Straße sample (Source, 2015)"),
        ("late regex search shows the matched quantity", "", search_re.compile(r"value of \d+"), "value of 12"),
        ("initial match retains the original leading context", "introductory", None, passage[:400]),
    ]:
        excerpt = search_excerpt(passage, query, pattern)
        checks.append((title, bool(excerpt and expected in excerpt and excerpt in passage), ""))
    checks.append(("missing term returns no search hit", search_excerpt(passage, "not present") is None, ""))

    # ---- report
    os.makedirs(out_dir, exist_ok=True)
    lines = []
    ok = 0
    for name, passed, detail in checks:
        ok += bool(passed)
        lines.append(f"[{'PASS' if passed else 'FAIL'}] {name}" + ("" if passed else f"  ({detail})"))
    report = {"passed": ok, "total": len(checks), "checks": [{"name": n, "passed": bool(p), "detail": d} for n, p, d in checks]}
    with open(os.path.join(out_dir, "selftest_report.json"), "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("\n".join(lines))
    print(f"\n{ok}/{len(checks)} checks passed")
    return 0 if ok == len(checks) else 1


if __name__ == "__main__":
    sys.exit(main())
