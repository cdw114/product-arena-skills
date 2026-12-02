#!/usr/bin/env python3
"""
papertrans.translate — Build per-batch translation requests and render the prompt.

Each batch file (batches/B01.json) contains:
  {
    "batch_id": "B01", "target_lang": "zh", "glossary": {term_id: {source, target, abbr}},
    "segments": [{"id": "S001", "role": "body", "page": 1, "context": "...", "masked": "...",
                  "marks": [{"surface": "⟦NUM#0001⟧", "kind": "NUM", "original": "3.5 mg"}], ...}]
  }
The agent translates `masked` → target language, copying every ⟦..⟧ token verbatim, and writes
  translations.json = {"S001": "...", "S002": "..."}
`render_prompt` produces the exact instruction text (so the agent's prompt is deterministic and
auditable rather than improvised).

Placeholder IDs are unique across the WHOLE document (idx_offset accumulates), so a placeholder
from one segment appearing in another is detected as "unexpected".
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .protect import protect_text, marks_to_json
from .review import source_checks

PROMPT_TEMPLATE = """You are translating a scientific paper into {lang_name}. The text has been pre-processed:
every number+unit, citation, figure/table/equation reference, inline math expression and glossary-locked
term is replaced by an opaque token like ⟦NUM#0012⟧. These tokens MUST be copied verbatim into the
translation at the position where the original span belongs (respecting {lang_name} word order).
Do NOT translate, transliterate, split, merge, renumber or delete any ⟦..⟧ token.
REF tokens already include the reference label and any protected panel letters. NUM tokens already
include all units or percentage signs shown in their original spans. Read the batch item's marks
before adding words or symbols next to a token. For example, an original span of "95%" needs no "%"
after its NUM token, and a span of "3.5 days" needs no extra duration unit in the translation.

Glossary (locked; already masked as ⟦TERM#..⟧ — just copy the token):
{glossary_block}

Rules:
1. Translate each segment separately. Output ONLY a JSON object {{"segment_id": "translation", ...}}
   with one entry per input segment id. No commentary, no markdown fences. Check that the whole
   response parses as one JSON object, including the final closing brace. Remove dangling keys
   or extra closing braces before returning it.
2. Keep the register of scientific prose; do not add, omit, summarize or explain content.
3. Translate what the text means, not word-for-word; keep negation, quantifiers, hedging
   (may, suggest, significantly) and logical connectives (however, therefore, whereas) exact.
4. `context` is the end of the previous segment for continuity only — do NOT translate or repeat it.
5. If a span is genuinely untranslatable or ambiguous, keep the source wording and append
   the marker [待确认: 原因] / [UNSURE: reason] right after it. Never silently guess.
6. Keep list-item line breaks (one line per bullet), table row breaks and tabs between cells,
   and heading brevity. In JSON, escape line breaks and tabs inside strings.
7. Before submitting, compare each segment against its own marks list. Every NUM, MATH, REF, CITE
   and TERM token must appear exactly once, including years and terms at the start of captions.
   Keep each token attached to the same quantity, entity or predicate as in the source.
8. Pay particular attention to the entity paired with each value in respectively constructions, and to
   the direction of comparisons and scope of negation or conditions. When a time window applies to
   multiple coordinated outcomes, put the window before the outcomes or explicitly say it applies to
   all of them. Read the sentence with the locked term inserted and avoid duplicating its suffix.
   Preserve the difference between standalone and combined labels. Expand a label only when
   the paper's definition supports it, and keep that definition tied to the exact label.
9. When source_issue is present, translate only the visible text. Preserve the fragment, mark it as
   uncertain, and use the source locators to check the PDF before claiming that the formula is complete.
10. Read the provided review_focus beside masked and marks. In process_linkage passages identify
    which operation uses which intermediate result. Check the relevant source and target clauses
    after restoring marks. Glossary entries may use a canonical term; verify that its sense and
    actual target wording agree, including coordinated or inflected terms.
"""


def lang_name(code: str) -> str:
    return {"zh": "Simplified Chinese", "en": "English", "ja": "Japanese", "ko": "Korean",
            "de": "German", "fr": "French", "es": "Spanish"}.get(code, code)


def build_batches(seg: dict[str, Any], glossary: dict[str, Any], out_dir: Path, target_lang: str = "zh",
                  kinds=("TERM", "CITE", "REF", "NUM", "MATH")) -> dict[str, Any]:
    from .glossary import active_terms

    out_dir.mkdir(parents=True, exist_ok=True)
    terms = active_terms(glossary)
    segs_by_id = {s["id"]: s for s in seg["segments"]}
    idx = 0
    batches_out = []
    all_marks: dict[str, list[dict[str, Any]]] = {}
    masked_texts: dict[str, str] = {}
    for b in seg["batches"]:
        items = []
        gids_used: set[str] = set()
        for sid in b["segment_ids"]:
            s = segs_by_id[sid]
            res = protect_text(s["text"], terms, idx_offset=idx, kinds=kinds)
            idx += len(res.marks)
            masked_texts[sid] = res.masked
            all_marks[sid] = marks_to_json(res.marks)
            gids_used.update(m.term_id for m in res.marks if m.kind == "TERM")
            items.append({
                "id": sid, "role": s["role"], "page": s["page"], "pages": s.get("pages"),
                "context": s.get("context", "")[:240],
                "locators": s.get("locators", []),
                "source_issue": s.get("flags", {}).get("source_formula_incomplete"),
                "source_boundary": s.get("flags", {}).get("source_boundary"),
                "masked": res.masked,
                "marks": [{"surface": m.surface, "kind": m.kind, "original": m.original} for m in res.marks],
                "review_focus": source_checks(s),
            })
        gl_subset = {tid: {k: glossary[tid].get(k) for k in ("source", "target", "abbr", "status")}
                     for tid in sorted(gids_used)}
        gl_lines = []
        for tid, t in gl_subset.items():
            gl_lines.append(f"- {t['source']}  →  {t['target'] or '(keep)'}" + (f"  [{t['abbr']}]" if t.get("abbr") else ""))
        glossary_block = "\n".join(gl_lines) if gl_lines else "(no locked terms in this batch)"
        doc = {
            "batch_id": b["id"], "target_lang": target_lang, "n_segments": len(items),
            "est_tokens": b["est_tokens"], "glossary": gl_subset, "segments": items,
            "prompt": PROMPT_TEMPLATE.format(lang_name=lang_name(target_lang), glossary_block=glossary_block),
        }
        (out_dir / f"{b['id']}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        (out_dir / f"{b['id']}.masked.txt").write_text(
            "\n\n".join(f"[{it['id']}|{it['role']}|p{it['page']}]\n{it['masked']}" for it in items), encoding="utf-8")
        batches_out.append({"id": b["id"], "n_segments": len(items), "est_tokens": b["est_tokens"],
                            "segment_ids": b["segment_ids"], "n_placeholders": sum(len(it["marks"]) for it in items)})
    (out_dir / "marks.json").write_text(json.dumps(all_marks, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "masked.json").write_text(json.dumps(masked_texts, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "PROMPT.txt").write_text(
        PROMPT_TEMPLATE.format(lang_name=lang_name(target_lang), glossary_block="<see batch file glossary>"),
        encoding="utf-8")
    return {"n_batches": len(batches_out), "batches": batches_out, "total_placeholders": idx}


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="papertrans.translate")
    ap.add_argument("segments_json")
    ap.add_argument("glossary_json")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--lang", default="zh")
    a = ap.parse_args(argv)
    seg = json.loads(Path(a.segments_json).read_text(encoding="utf-8"))
    gl = json.loads(Path(a.glossary_json).read_text(encoding="utf-8"))
    info = build_batches(seg, gl, Path(a.out_dir), a.lang)
    print(f"[translate] batches={info['n_batches']} placeholders={info['total_placeholders']} → {a.out_dir}")
    for b in info["batches"]:
        print(f"  {b['id']}: {b['n_segments']} segs, ~{b['est_tokens']} tok, {b['n_placeholders']} placeholders")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
