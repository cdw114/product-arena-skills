#!/usr/bin/env python3
"""Find paragraphs by regex / keyword — read only what you need (budget-friendly).

Usage:
  python3 scripts/find_paragraphs.py --overview                              # corpus summary + opening passages
  python3 scripts/find_paragraphs.py --sections                              # section paths per source with counts
  python3 scripts/find_paragraphs.py --tables [--source ID] [--json] [--out WORK/tables.json]
  python3 scripts/find_paragraphs.py --pattern "fine-tun|learning rate" [--source ID] [--section "Methods"] [--max 40] [--width 220]
  python3 scripts/find_paragraphs.py --section "Abstract" --source ID [--full]
  python3 scripts/find_paragraphs.py --dump [--source ID] [--start 0] [--limit 0] [--out WORK/paper.txt]
  python3 "$SKILL_DIR/scripts/find_paragraphs.py" --id pa-12[,pa-15] [--source ID]  # print full text for 1+ IDs (no truncation)
"""
from __future__ import annotations

import argparse
from html.parser import HTMLParser
import json
import re
import sys
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from kg_common import load_paragraphs, WORK  # noqa: E402


class _HTMLTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[dict]] = []
        self._in_tr = False
        self._in_cell = False
        self._cur_row: list[dict] = []
        self._cur_cell: dict | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        attr_d = dict(attrs)
        if t == "tr":
            self._in_tr = True
            self._cur_row = []
        elif t in ("td", "th") and self._in_tr:
            self._in_cell = True
            self._buf = []
            try:
                rs = max(1, int(attr_d.get("rowspan") or 1))
            except ValueError:
                rs = 1
            try:
                cs = max(1, int(attr_d.get("colspan") or 1))
            except ValueError:
                cs = 1
            self._cur_cell = {"tag": t, "rowspan": rs, "colspan": cs}
        elif t == "br" and self._in_cell:
            self._buf.append(" ")

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in ("td", "th") and self._in_cell and self._cur_cell is not None:
            txt = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self._cur_cell["text"] = txt
            self._cur_row.append(self._cur_cell)
            self._in_cell = False
            self._cur_cell = None
            self._buf = []
        elif t == "tr" and self._in_tr:
            if self._cur_row:
                self.rows.append(self._cur_row)
            self._in_tr = False
            self._cur_row = []

    def handle_data(self, data):
        if self._in_cell:
            self._buf.append(data)


def _parse_html_tables(text: str) -> list[dict]:
    tables = []
    for tm in re.finditer(r"<table\b[^>]*>.*?</table>", text, flags=re.I | re.S):
        t_html = tm.group(0)
        parser = _HTMLTableParser()
        parser.feed(t_html)
        parser.close()
        raw_rows = parser.rows
        tr_slices = [m.group(0) for m in re.finditer(r"<tr\b[^>]*>.*?</tr>", t_html, flags=re.I | re.S)]
        if not raw_rows:
            continue

        grid: list[list[str]] = []
        meta_rows: list[list[dict]] = []
        occupied: dict[tuple[int, int], tuple[str, dict]] = {}
        max_cols = 0
        for r_idx, r_cells in enumerate(raw_rows):
            row_vals: list[str] = []
            row_meta: list[dict] = []
            c_idx = 0
            for cell in r_cells:
                while (r_idx, c_idx) in occupied:
                    val, m_info = occupied[(r_idx, c_idx)]
                    row_vals.append(val)
                    row_meta.append(m_info)
                    c_idx += 1
                rs, cs = cell["rowspan"], cell["colspan"]
                val = cell["text"]
                m_info = {"tag": cell["tag"], "rowspan": rs, "colspan": cs}
                for dr in range(rs):
                    for dc in range(cs):
                        if dr == 0 and dc == 0:
                            continue
                        occupied[(r_idx + dr, c_idx + dc)] = (val, {"tag": cell["tag"], "rowspan": 1, "colspan": 1})
                row_vals.append(val)
                row_meta.append(m_info)
                c_idx += 1
            while (r_idx, c_idx) in occupied:
                val, m_info = occupied[(r_idx, c_idx)]
                row_vals.append(val)
                row_meta.append(m_info)
                c_idx += 1
            max_cols = max(max_cols, len(row_vals))
            grid.append(row_vals)
            meta_rows.append(row_meta)

        for row in grid:
            if len(row) < max_cols:
                row.extend([""] * (max_cols - len(row)))

        header_count = 0
        span_end = 0
        for r_idx, m_row in enumerate(meta_rows):
            for m in m_row:
                if m["rowspan"] > 1:
                    span_end = max(span_end, r_idx + m["rowspan"] - 1)
            has_th = any(m["tag"] == "th" for m in m_row)
            has_span = any(m["rowspan"] > 1 or m["colspan"] > 1 for m in m_row)
            has_num_cell = any(re.search(r"\d", c) for c in grid[r_idx][1:])
            if r_idx == 0 or r_idx <= span_end or has_th or (has_span and not has_num_cell):
                header_count = r_idx + 1
            else:
                break
        if header_count >= len(grid):
            header_count = 1

        headers = []
        for c_idx in range(max_cols):
            parts = []
            for r_idx in range(header_count):
                lbl = grid[r_idx][c_idx].strip()
                if lbl and (not parts or parts[-1] != lbl):
                    parts.append(lbl)
            headers.append(" / ".join(parts) if parts else f"col_{c_idx + 1}")

        data_rows = []
        for r_idx in range(header_count, len(grid)):
            cells = grid[r_idx]
            values = {headers[c]: cells[c] for c in range(max_cols)}
            v_row = tr_slices[r_idx] if r_idx < len(tr_slices) else ""
            data_rows.append({
                "row_index": len(data_rows),
                "cells": cells,
                "values": values,
                "verbatim_row": v_row,
            })
        tables.append({"format": "html", "headers": headers, "rows": data_rows})
    return tables


def _parse_md_tables(text: str) -> list[dict]:
    lines = text.splitlines()
    tables = []
    i = 0
    while i < len(lines) - 1:
        if lines[i].strip().startswith("|") and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            hdr_cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            j = i + 2
            data_rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                raw_line = lines[j]
                cells = [c.strip() for c in raw_line.strip().strip("|").split("|")]
                while len(cells) < len(hdr_cells):
                    cells.append("")
                data_rows.append({
                    "row_index": len(data_rows),
                    "cells": cells[: len(hdr_cells)],
                    "values": {hdr_cells[c]: cells[c] for c in range(len(hdr_cells))},
                    "verbatim_row": raw_line,
                })
                j += 1
            if data_rows:
                tables.append({"format": "markdown", "headers": hdr_cells, "rows": data_rows})
            i = j
            continue
        i += 1
    return tables


def extract_tables_from_paragraph(p: dict) -> list[dict]:
    txt = p.get("text") or ""
    out = []
    if "<table" in txt.lower():
        out.extend(_parse_html_tables(txt))
    if "|" in txt:
        out.extend(_parse_md_tables(txt))
    return out


def _header(p):
    page_part = f"  page={p['page']}" if p.get("page") is not None else ""
    return f"[{p['source_id']} / {p['paragraph_id']}] § {p.get('section_path') or '-'}{page_part}"


def _emit(lines: list[str], out_path: str | None, selected_count: int, total_matched: int):
    payload = "\n".join(lines)
    if out_path:
        dest = Path(out_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        text = payload + ("\n" if payload and not payload.endswith("\n") else "")
        dest.write_text(text, encoding="utf-8", newline="\n")
        print(json.dumps({
            "written": str(dest),
            "paragraphs": selected_count,
            "total_matched": total_matched,
            "chars": len(text),
        }, ensure_ascii=False))
    elif payload:
        print(payload)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pattern")
    ap.add_argument("--id", action="append", default=[], help="paragraph ID(s), repeatable or comma-separated")
    ap.add_argument("--section")
    ap.add_argument("--source")
    ap.add_argument("--max", type=int, default=40)
    ap.add_argument("--width", type=int, default=220)
    ap.add_argument("--sections", action="store_true")
    ap.add_argument("--overview", action="store_true")
    ap.add_argument("--tables", action="store_true", help="extract structured HTML/Markdown tables with verbatim_row")
    ap.add_argument("--json", action="store_true", help="emit JSON output (used with --tables)")
    ap.add_argument("--full", action="store_true", help="print full paragraph text without truncation")
    ap.add_argument("--dump", action="store_true", help="dump full untruncated paragraphs in sequential reading order")
    ap.add_argument("--start", type=int, default=0, help="0-based start offset over filtered paragraphs")
    ap.add_argument("--limit", type=int, default=0, help="max paragraphs to output (0 = all when --dump is set)")
    ap.add_argument("--out", default=None, help="optional output file path for rendered text")
    ap.add_argument("--para-dir", default=None)
    a = ap.parse_args()
    paras = load_paragraphs(a.para_dir or WORK / "paragraphs")

    if a.overview:
        by_src = {}
        for (_, _), p in paras.items():
            by_src.setdefault(p["source_id"], []).append(p)
        if not by_src:
            print("(empty paragraph store)")
            return
        for sid, rows in by_src.items():
            secs = {}
            tbl_cnt = 0
            for p in rows:
                sec = p.get("section_path") or "(none)"
                secs[sec] = secs.get(sec, 0) + 1
                tbl_cnt += len(extract_tables_from_paragraph(p))
            tbl_note = f", tables={tbl_cnt}" if tbl_cnt else ""
            print(f"== {sid} ({len(rows)} paragraph(s){tbl_note})")
            for sec, cnt in secs.items():
                print(f"   {cnt:>3}  {sec}")
            if len(secs) == 1 and "(none)" in secs:
                print("   hint: section_path is empty; use --dump --source ... --out and --tables")
            for p in rows[:2]:
                preview = p["text"][:260].replace("\n", " ") + (" ..." if len(p["text"]) > 260 else "")
                print(f"   > [{p['paragraph_id']}] {preview}")
        return

    if a.sections:
        agg = {}
        for (_, _), p in paras.items():
            agg.setdefault(p["source_id"], {}).setdefault(p.get("section_path") or "(none)", 0)
            agg[p["source_id"]][p.get("section_path") or "(none)"] += 1
        for sid, secs in agg.items():
            print(f"== {sid}")
            for s, c in secs.items():
                print(f"   {c:>3}  {s}")
        return

    rows = list(paras.values())
    if a.source:
        rows = [p for p in rows if p["source_id"] == a.source]
    if a.id:
        wanted = {tok.strip() for raw in a.id for tok in raw.split(",") if tok.strip()}
        rows = [p for p in rows if p["paragraph_id"] in wanted]
    if a.section:
        rx = re.compile(a.section, re.I)
        rows = [p for p in rows if rx.search(p.get("section_path") or "")]

    if a.tables:
        found_tables = []
        for p in rows:
            for idx_t, tbl in enumerate(extract_tables_from_paragraph(p), 1):
                found_tables.append({
                    "source_id": p["source_id"],
                    "paragraph_id": p["paragraph_id"],
                    "page": p.get("page"),
                    "table_index": idx_t,
                    **tbl,
                })
        total_rows = sum(len(t["rows"]) for t in found_tables)
        as_json = a.json or (a.out and str(a.out).lower().endswith(".json"))
        if as_json:
            payload = json.dumps({"tables": found_tables}, ensure_ascii=False, indent=2)
            if a.out:
                dest = Path(a.out)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(payload + "\n", encoding="utf-8", newline="\n")
                print(json.dumps({"written": str(dest), "tables": len(found_tables), "total_rows": total_rows}, ensure_ascii=False))
            else:
                print(payload)
            return
        lines = [f"{len(found_tables)} table(s), {total_rows} data row(s)"]
        for t in found_tables:
            pg = f" page={t['page']}" if t.get("page") is not None else ""
            lines.append(f"\n=== [{t['source_id']} / {t['paragraph_id']}] table #{t['table_index']} ({t['format']}{pg}) ===")
            lines.append("Headers: " + " | ".join(t["headers"]))
            for r in t["rows"]:
                vals = "; ".join(f"{k}={v}" for k, v in r["values"].items() if v)
                lines.append(f"  [{r['row_index']}] {vals}")
                if r.get("verbatim_row"):
                    lines.append(f"      verbatim_row: {r['verbatim_row'][:140]}")
        _emit(lines, a.out, len(found_tables), len(found_tables))
        return

    start = max(0, a.start)
    if a.dump:
        if a.pattern:
            rx = re.compile(a.pattern, re.I)
            rows = [p for p in rows if rx.search(p["text"])]
        total = len(rows)
        end = start + a.limit if a.limit > 0 else total
        selected = rows[start:end]
        lines = []
        for p in selected:
            lines.append(f"=== {_header(p)} ===")
            lines.append(p["text"])
            lines.append("")
        _emit(lines, a.out, len(selected), total)
        return

    limit = a.limit if a.limit > 0 else a.max
    if a.pattern:
        rx = re.compile(a.pattern, re.I)
        hits = []
        for p in rows:
            m = rx.search(p["text"])
            if m:
                if a.full:
                    hits.append((p, p["text"]))
                else:
                    s = max(0, m.start() - a.width // 2)
                    hits.append((p, p["text"][s:s + a.width]))
        selected = hits[start:start + limit]
        lines = [f"{len(hits)} hit(s)"]
        for p, snip in selected:
            lines.append(f"\n{_header(p)}")
            if a.full:
                lines.append(snip)
            else:
                lines.append("   ..." + snip.replace("\n", " ") + "...")
        _emit(lines, a.out, len(selected), len(hits))
    else:
        selected = rows[start:start + limit]
        lines = [f"{len(rows)} paragraph(s)"]
        show_full = a.full or bool(a.id)
        for p in selected:
            lines.append(f"\n{_header(p)}  ({len(p['text'])} chars)")
            if show_full:
                lines.append(p["text"])
            else:
                lines.append("   " + p["text"][: a.width * 3].replace("\n", " ") + (" ..." if len(p["text"]) > a.width * 3 else ""))
        _emit(lines, a.out, len(selected), len(rows))


if __name__ == "__main__":
    main()
