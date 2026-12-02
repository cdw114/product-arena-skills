#!/usr/bin/env python3
"""inspect_skeleton.py — inspect extracted sections/tables/figures and locate verbatim quotes.

Pure stdlib helper so the agent can read truncated sections, Markdown tables,
search across blocks, or find exact `pN:bM` anchors for a quote without loading
the entire skeleton.json into context.

Usage:
    python scripts/inspect_skeleton.py inspect WORK [--overview] [--section SID] [--page N] [--tables] [--figures] [--search QUERY]
    python scripts/inspect_skeleton.py locate WORK "QUOTE" [--page N] [--top K]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from build_notes import _norm as norm_tokens, has_quote, quote_text  # noqa: E402
from contract_utils import read_json  # noqa: E402


def _load_skeleton(work_dir: str) -> dict[str, Any]:
    path = work_dir if work_dir.endswith(".json") and os.path.isfile(work_dir) else os.path.join(work_dir, "skeleton.json")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"skeleton.json not found under {work_dir}")
    return read_json(path)


def _block_to_sid_map(skel: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for s in skel.get("sections", []):
        sid = s.get("sid", "")
        for bid in s.get("block_ids", []):
            out[bid] = sid
    return out


def _render_blocks(blocks: list[dict], tables_by_anchor: dict[str, dict], include_noise: bool = False) -> str:
    rendered: list[str] = []
    fig_run: list[dict] = []

    def flush_fig() -> None:
        if not fig_run:
            return
        if len(fig_run) == 1:
            b = fig_run[0]
            rendered.append(f"[{b['bid']}|{b['kind']}] {b['text']}")
        else:
            rendered.append(f"[... {len(fig_run)} figure axis/label blocks omitted: {fig_run[0]['bid']}..{fig_run[-1]['bid']}]")
        fig_run.clear()

    for b in blocks:
        kind = b.get("kind", "paragraph")
        if kind == "artifact" and not include_noise:
            continue
        if kind == "figure_text" and not include_noise:
            fig_run.append(b)
            continue
        flush_fig()
        bid = b.get("bid", "")
        if kind == "table" and bid in tables_by_anchor and tables_by_anchor[bid].get("markdown"):
            rendered.append(f"[{bid}|{kind}]\n{tables_by_anchor[bid]['markdown']}")
        else:
            extra = f" (src:{b['source_para_id']})" if b.get("source_para_id") else ""
            rendered.append(f"[{bid}|{kind}{extra}] {b.get('text', '')}")
    flush_fig()
    return "\n\n".join(rendered)


def search_excerpt(text: str, query: str, pattern: re.Pattern | None = None) -> str | None:
    """Return a consecutive source window containing the first match in the block."""
    if pattern is not None:
        match = pattern.search(text)
        if not match:
            return None
        start, end = match.span()
    else:
        folded_text = text.casefold()
        folded_query = query.casefold()
        start = folded_text.find(folded_query)
        if start < 0:
            return None
        end = start + len(folded_query)
        if len(folded_text) != len(text) and folded_query:
            source_indices = [i for i, char in enumerate(text) for _ in char.casefold()]
            start, end = source_indices[start], source_indices[end - 1] + 1
    width = 400
    left = 0
    if end > width:
        padding = max(0, (width - (end - start)) // 2)
        left = min(max(0, start - padding), max(0, len(text) - width))
    return text[left:left + width]


def cmd_inspect(args: argparse.Namespace) -> int:
    skel = _load_skeleton(args.work)
    blocks_by_id = {b["bid"]: b for b in skel.get("blocks", [])}
    tables_by_anchor = {t["anchor"]: t for t in skel.get("tables", []) if t.get("anchor")}
    block_sid = _block_to_sid_map(skel)

    if args.block:
        target_b = blocks_by_id.get(args.block)
        if target_b is None:
            print(f"Block {args.block!r} not found.", file=sys.stderr)
            return 1
        all_bls = skel.get("blocks", [])
        pos = next((i for i, b in enumerate(all_bls) if b.get("bid") == args.block), None)
        print(f"## Block {args.block} (page {target_b.get('page')}, kind={target_b.get('kind')}, section={block_sid.get(args.block, '?')})")
        if target_b.get("bbox"):
            print(f"bbox: {[round(x, 1) for x in target_b['bbox']]}")
        print()
        window = all_bls[max(0, (pos or 0) - 1) : min(len(all_bls), (pos or 0) + 2)]
        print(_render_blocks(window, tables_by_anchor, include_noise=True))
        return 0

    if args.section:
        target = next((s for s in skel.get("sections", []) if s.get("sid") == args.section), None)
        if target is None:
            valid = [s.get("sid") for s in skel.get("sections", [])]
            print(f"Section {args.section!r} not found. Valid sections: {valid}", file=sys.stderr)
            return 1
        bls = [blocks_by_id[bid] for bid in target.get("block_ids", []) if bid in blocks_by_id]
        num = f"§{target['number']} " if target.get("number") else ""
        print(f"## {target['sid']} {num}{target['title']} (pp.{target['page_start']}–{target['page_end']}, anchor {target['anchor']})\n")
        print(_render_blocks(bls, tables_by_anchor, include_noise=args.include_noise))
        rel_figs = [
            f for f in skel.get("figures", [])
            if f.get("section_sid") == target["sid"] or target["sid"] in (f.get("mentioned_in_sids") or [])
        ]
        if rel_figs:
            print("\n### Related figures & tables")
            for f in rel_figs:
                print(f"- {f['fid']} (p.{f['page']}, anchor {f['anchor']}): {f['caption']}")
        return 0

    if args.page is not None:
        bls = [b for b in skel.get("blocks", []) if b.get("page") == args.page]
        if not bls:
            print(f"No blocks found on page {args.page} (pages=1..{skel.get('pages')}).", file=sys.stderr)
            return 1
        print(f"## Page {args.page} ({len(bls)} raw blocks)\n")
        print(_render_blocks(bls, tables_by_anchor, include_noise=args.include_noise))
        return 0

    if args.tables:
        tabs = skel.get("tables", [])
        if tabs:
            for t in tabs:
                print(f"### {t.get('tid', 'TABLE')} (p.{t.get('page')}, anchor {t.get('anchor')}, section {t.get('section_sid') or '?'})")
                if t.get("caption"):
                    print(t["caption"])
                print()
                print(t.get("markdown") or "")
                print()
        else:
            cap_tabs = [f for f in skel.get("figures", []) if f.get("kind") == "table"]
            if not cap_tabs:
                print("No structured tables or table captions found.")
            for f in cap_tabs:
                print(f"- {f['fid']} (p.{f['page']}, anchor {f['anchor']}, section {f.get('section_sid') or '?'}): {f['caption']}")
        return 0

    if args.figures:
        figs = skel.get("figures", [])
        if not figs:
            print("No figures or tables found.")
            return 0
        for f in figs:
            ment = ", ".join(f.get("mentioned_in_sids") or []) or "-"
            print(f"- {f['fid']} [{f['kind']}] p.{f['page']} anchor={f['anchor']} sec={f.get('section_sid') or '?'} mentioned_in=[{ment}]: {f['caption']}")
        return 0

    if args.search:
        q = args.search
        rx = re.compile(q, re.I) if args.regex else None
        hits = 0
        for b in skel.get("blocks", []):
            if b.get("kind") in ("artifact", "figure_text") and not args.include_noise:
                continue
            txt = b.get("text", "")
            excerpt = search_excerpt(txt, q, rx)
            if excerpt is not None:
                sid = block_sid.get(b["bid"], "?")
                print(f"[{b['bid']}|{b.get('kind')}|{sid}] {excerpt}")
                hits += 1
                if hits >= args.limit:
                    break
        if hits == 0:
            print(f"No matches for {q!r}.")
        return 0

    # Default: --overview
    meta = skel.get("metadata") or {}
    title = meta.get("title") or meta.get("detected_title") or os.path.basename(skel.get("source", ""))
    print(f"Title: {title}")
    print(f"Source: {skel.get('source')} | Pages: {skel.get('pages')} | Heading method: {skel.get('heading_method')} | Body font: {skel.get('body_font_size')}")
    print(f"Figures: {len([f for f in skel.get('figures', []) if f.get('kind') == 'figure'])} | Tables: {len(skel.get('tables', []))} structured / {len([f for f in skel.get('figures', []) if f.get('kind') == 'table'])} captions\n")
    print("| SID | Title | Pages | Chars | Blocks | Truncated |")
    print("|---|---|---|---:|---:|---|")
    stats_by_sid = {st["sid"]: st for st in skel.get("section_stats", [])}
    for s in skel.get("sections", []):
        sid = s["sid"]
        st = stats_by_sid.get(sid, {})
        chars = st.get("chars", 0)
        nblk = st.get("blocks", len(s.get("block_ids", [])))
        trunc = "container" if (s.get("is_container") or st.get("is_container")) else ("yes" if chars > 6000 else "no")
        num = f"§{s['number']} " if s.get("number") else ""
        print(f"| {sid} | {num}{s['title']} | {s['page_start']}–{s['page_end']} | {chars} | {nblk} | {trunc} |")
    return 0


def cmd_locate(args: argparse.Namespace) -> int:
    skel = _load_skeleton(args.work)
    block_sid = _block_to_sid_map(skel)
    q = quote_text(args.quote)
    q_tokens = set(norm_tokens(args.quote).split())
    exact: list[dict] = []
    scored: list[tuple[float, dict]] = []

    for b in skel.get("blocks", []):
        if args.page is not None and b.get("page") != args.page:
            continue
        if b.get("kind") == "artifact":
            continue
        txt = b.get("text", "")
        if q and has_quote(txt, q):
            exact.append({
                "anchor": b["bid"],
                "page": b["page"],
                "sid": block_sid.get(b["bid"], ""),
                "kind": b.get("kind"),
                "excerpt": txt[:260],
            })
        elif q_tokens:
            btoks = set(norm_tokens(txt).split())
            if btoks:
                overlap = len(q_tokens & btoks) / max(len(q_tokens), 1)
                if overlap > 0:
                    scored.append((overlap, b))

    out: dict[str, Any] = {"query": args.quote, "normalized": q, "exact_matches": exact}
    if not exact:
        scored.sort(key=lambda x: x[0], reverse=True)
        out["closest_candidates"] = [
            {
                "anchor": b["bid"],
                "page": b["page"],
                "sid": block_sid.get(b["bid"], ""),
                "score": round(sc, 3),
                "excerpt": b.get("text", "")[:260],
            }
            for sc, b in scored[: args.top]
        ]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_ins = sub.add_parser("inspect", help="inspect skeleton sections, pages, tables, figures, or search")
    p_ins.add_argument("work", help="work directory containing skeleton.json")
    p_ins.add_argument("--overview", action="store_true")
    p_ins.add_argument("--section", default=None)
    p_ins.add_argument("--page", type=int, default=None)
    p_ins.add_argument("--block", default=None)
    p_ins.add_argument("--tables", action="store_true")
    p_ins.add_argument("--figures", action="store_true")
    p_ins.add_argument("--search", default=None)
    p_ins.add_argument("--regex", action="store_true")
    p_ins.add_argument("--include-noise", action="store_true")
    p_ins.add_argument("--limit", type=int, default=30)

    p_loc = sub.add_parser("locate", help="find exact or closest pN:bM anchor for a quote")
    p_loc.add_argument("work", help="work directory containing skeleton.json")
    p_loc.add_argument("quote", help="quote text to locate")
    p_loc.add_argument("--page", type=int, default=None)
    p_loc.add_argument("--top", type=int, default=3)

    a = ap.parse_args(argv)
    if a.cmd == "inspect":
        return cmd_inspect(a)
    if a.cmd == "locate":
        return cmd_locate(a)
    return 2


if __name__ == "__main__":
    sys.exit(main())
