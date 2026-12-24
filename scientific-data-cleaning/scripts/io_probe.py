"""Non-destructive multi-format input inspection, fail-closed UTF-16/CJK encoding audit, and bounded intake summary."""

from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import io
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SKILL_NAME = "scientific-data-cleaning"
SKILL_VERSION = "3.1.3"

# Only unambiguous multi-byte scientific mojibake pairs (never strip legitimate 'Â ' in IDs!)
_MOJIBAKE_PAIRS: List[Tuple[str, str]] = [
    ("Âµ", "μ"),
    ("Î¼", "μ"),
    ("Â°", "°"),
    ("Â±", "±"),
    ("Ã—", "×"),
    ("âˆ’", "-"),
    ("â€“", "-"),
    ("â€”", "-"),
    ("â‰¤", "≤"),
    ("â‰¥", "≥"),
    ("â€˜", "'"),
    ("â€™", "'"),
    ("â€œ", '"'),
    ("â€\x9d", '"'),
]
_MIDDOT_DEC_RE = re.compile(r"(?<=\d)\u00b7(?=\d)")
_FOOTER_RE = re.compile(r"^\s*(?:note|notes|footnote|source|legend|abbreviations?|table\s+note|注|备注|说明|来源|footer)\s*[:：\-]", re.IGNORECASE)
_TABLE_EXTS = {".csv", ".tsv", ".txt", ".json", ".jsonl", ".xlsx", ".xlsm", ".xls", ".sqlite", ".sqlite3", ".db"}
_DOC_SHEET_RE = re.compile(
    r"(?:^|[\s_\-.])(?:readme|read_me|index|cover|notes?|legend|info|about|dict|dictionary|codebook|metadata|instructions?|guide)(?:$|[\s_\-.])|(?:说明|目录|备注)",
    re.IGNORECASE,
)
_SAFE_TAG_RE = re.compile(r"^[A-Za-z0-9_-]{1,60}$")


def require(ok: Any, msg: str) -> None:
    if not ok:
        raise ValueError(msg)


def validate_source_tag(tag: str) -> str:
    require(isinstance(tag, str) and bool(_SAFE_TAG_RE.fullmatch(tag)), f"Invalid source tag (must match [A-Za-z0-9_-]{{1,60}}): {tag!r}")
    return tag


def _unique_pairs(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in pairs:
        require(k not in out, f"Duplicate JSON key: {k}")
        out[k] = v
    return out


def loads_strict(text: str, *, preserve_decimal: bool = False) -> Any:
    def _bad_const(tok: str) -> Any:
        raise ValueError(f"Non-finite JSON number: {tok}")

    kw: Dict[str, Any] = {"object_pairs_hook": _unique_pairs, "parse_constant": _bad_const}
    if preserve_decimal:
        kw["parse_float"] = Decimal
    return json.loads(text, **kw)


def read_json(path: Path, *, preserve_decimal: bool = False) -> Any:
    return loads_strict(path.read_text(encoding="utf-8-sig"), preserve_decimal=preserve_decimal)


def read_yaml_or_json(path: Path) -> Any:
    raw = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() in (".yaml", ".yml"):
        try:
            import yaml  # type: ignore

            return yaml.safe_load(raw)
        except ImportError as exc:
            try:
                return loads_strict(raw)
            except Exception:
                raise ValueError(f"PyYAML not installed and {path.name} is not valid JSON.") from exc
    return loads_strict(raw)


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def encode_canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"), default=_json_default)


def write_json(path: Path, obj: Any, *, indent: Optional[int] = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    txt = json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=indent, default=_json_default) + "\n"
    path.write_bytes(txt.encode("utf-8"))


def write_csv(path: Path, headers: List[str], rows: List[List[Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    writer.writerows(rows)
    path.write_bytes(buf.getvalue().encode("utf-8"))


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def safe_rel_path(root: Path, rel: str) -> Path:
    require(isinstance(rel, str) and rel.strip() and not Path(rel).is_absolute(), f"Invalid relative path: {rel!r}")
    p = (root / rel).resolve(strict=True)
    require(p.is_relative_to(root.resolve()) and p.is_file(), f"Path escapes input root or is missing: {rel}")
    return p


def repair_mojibake_text(text: str) -> Tuple[str, int]:
    cur = text
    fixes = 0
    for bad, good in _MOJIBAKE_PAIRS:
        if bad in cur:
            cnt = cur.count(bad)
            cur = cur.replace(bad, good)
            fixes += cnt
    return cur, fixes


def has_residual_mojibake(text: str) -> List[str]:
    return [bad for bad, _ in _MOJIBAKE_PAIRS if bad in text]


def has_bad_control_or_replacement(text: str) -> Dict[str, int]:
    return {
        "nul": text.count("\x00"),
        "replacement": text.count("\ufffd"),
        "control": sum(1 for ch in text if ord(ch) < 0x20 and ch not in "\r\n\t"),
    }


def normalize_middledot_decimal(text: str) -> Tuple[str, bool]:
    new = _MIDDOT_DEC_RE.sub(".", text)
    return new, new != text


def _score_decoded_text(text: str, enc: str) -> float:
    sample = text[:8000]
    if not sample:
        return 0.0
    score = 0.0
    kana = cjk = 0
    for ch in sample:
        cp = ord(ch)
        if ch in "\r\n\t":
            score += 0.2
        elif 0x20 <= cp <= 0x7E:
            score += 1.0
        elif 0x3040 <= cp <= 0x30FF:
            kana += 1
            score += 5.0 if enc == "cp932" else -4.0
        elif 0x4E00 <= cp <= 0x9FFF:
            cjk += 1
            if enc == "gb18030":
                try:
                    gb = ch.encode("gb2312")
                    score += 3.0 if (len(gb) == 2 and 0xB0 <= gb[0] <= 0xD7) else 0.5
                except UnicodeEncodeError:
                    score += 0.2
            else:
                score += 1.5
        elif ch in "μµ°±×÷≤≥−–—·αβγδσΩ％℃℉，。（）：；、":
            score += 4.0
        elif 0x00C0 <= cp <= 0x024F:
            score += 3.5
        elif 0xE000 <= cp <= 0xF8FF or cp == 0xFFFD:
            score -= 25.0
        elif cp < 0x20 or (0x7F <= cp <= 0x9F):
            score -= 15.0
        else:
            cat = unicodedata.category(ch)
            score += -8.0 if cat.startswith("C") else 0.2
    cjk_runs = re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]{2,}", sample)
    score += sum(len(r) * 2.5 for r in cjk_runs)
    isolated_in_latin = re.findall(r"(?:[A-Za-z][\u4e00-\u9fff][A-Za-z/]|[\u4e00-\u9fff]/[A-Za-z])", sample)
    score -= len(isolated_in_latin) * 14.0
    latin_hi_runs = re.findall(r"[\u00a0-\u024f]{2,}", sample)
    score -= sum(len(r) * 10.0 for r in latin_hi_runs)
    if enc == "cp932":
        half_kana = sum(1 for c in sample if 0xFF61 <= ord(c) <= 0xFF9F)
        score += kana * 4.0 - half_kana * 8.0
    if enc == "gb18030" and cjk >= 2 and kana == 0 and cjk_runs:
        score += 3.0
    if any(bad in sample for bad, _ in _MOJIBAKE_PAIRS[:5]):
        score -= 12.0
    return score


def decode_bytes_audited(raw: bytes, forced_encoding: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    """Fail-closed byte decoder with UTF-16 LE/BE detection, multi-encoding scoring, ambiguity reporting, and post-decode audit."""
    if not raw:
        return "", {
            "encoding": forced_encoding or "utf-8",
            "bom": None,
            "byte_size": 0,
            "post_decode_nul_chars": 0,
            "post_decode_replacement_chars": 0,
            "post_decode_control_chars": 0,
            "mixed_line_endings": False,
            "mojibake_signatures": [],
            "encoding_ambiguous": False,
            "candidate_scores": [],
        }

    bom_name: Optional[str] = None
    if raw.startswith(b"\xef\xbb\xbf"):
        bom_name = "utf-8-sig"
    elif raw.startswith(b"\xff\xfe"):
        bom_name = "utf-16-le"
    elif raw.startswith(b"\xfe\xff"):
        bom_name = "utf-16-be"

    chosen_enc = forced_encoding
    text = ""
    cand_scores: List[Dict[str, Any]] = []
    ambiguous = False

    if chosen_enc:
        text = raw.decode(chosen_enc)
        if text.startswith("\ufeff"):
            text = text[1:]
    elif bom_name:
        chosen_enc = bom_name
        text = raw.decode("utf-16" if bom_name.startswith("utf-16") else "utf-8-sig")
    else:
        probe = raw[:4096]
        if len(probe) >= 4 and (len(probe) % 2 == 0):
            even_nuls = sum(1 for i in range(0, len(probe), 2) if probe[i] == 0)
            odd_nuls = sum(1 for i in range(1, len(probe), 2) if probe[i] == 0)
            half = len(probe) / 2.0
            if odd_nuls / half > 0.30 and even_nuls / half < 0.05:
                try:
                    text = raw.decode("utf-16-le")
                    chosen_enc = "utf-16-le"
                except UnicodeDecodeError:
                    chosen_enc = None
            elif even_nuls / half > 0.30 and odd_nuls / half < 0.05:
                try:
                    text = raw.decode("utf-16-be")
                    chosen_enc = "utf-16-be"
                except UnicodeDecodeError:
                    chosen_enc = None

        if not chosen_enc:
            try:
                text = raw.decode("utf-8")
                chosen_enc = "utf-8"
            except UnicodeDecodeError as utf_err:
                scored: List[Tuple[float, str, str]] = []
                errors: Dict[str, str] = {"utf-8": str(utf_err)}
                for cand in ("gb18030", "cp932", "big5", "euc_kr", "cp1252"):
                    try:
                        dec = raw.decode(cand)
                    except UnicodeDecodeError as exc:
                        errors[cand] = str(exc)
                        continue
                    sc = _score_decoded_text(dec, cand)
                    scored.append((sc, cand, dec))
                # Fail closed when NO encoding decodes the non-empty bytes!
                require(bool(scored), f"All candidate encodings failed to decode {len(raw)} bytes: {errors}")
                scored.sort(key=lambda x: -x[0])
                chosen_enc, text = scored[0][1], scored[0][2]
                cand_scores = [{"encoding": e, "score": round(s, 2)} for s, e, _ in scored[:3]]
                if len(scored) >= 2 and abs(scored[0][0] - scored[1][0]) < 8.0:
                    ambiguous = True

    bad_ctrl = has_bad_control_or_replacement(text)
    mixed_eol = ("\r\n" in text) and ("\n" in text.replace("\r\n", ""))
    mojibake_hits = has_residual_mojibake(text)
    audit = {
        "encoding": chosen_enc,
        "bom": bom_name,
        "byte_size": len(raw),
        "post_decode_nul_chars": bad_ctrl["nul"],
        "post_decode_replacement_chars": bad_ctrl["replacement"],
        "post_decode_control_chars": bad_ctrl["control"],
        "mixed_line_endings": mixed_eol,
        "mojibake_signatures": mojibake_hits,
        "encoding_ambiguous": ambiguous,
        "candidate_scores": cand_scores,
    }
    return text, audit


def _sniff_delimiter(lines: List[str], ext: str) -> str:
    if ext == ".tsv":
        return "\t"
    non_empty = [ln for ln in lines[:40] if ln.strip()]
    if not non_empty:
        return ","
    best_d, best_score = ",", -1.0
    for d in (",", ";", "\t", "|"):
        counts: List[int] = []
        for ln in non_empty[:20]:
            try:
                row = next(csv.reader([ln], delimiter=d, strict=True))
                counts.append(len(row))
            except Exception:
                pass
        multi = [c for c in counts if c >= 2]
        if not multi:
            continue
        mode_c, freq = Counter(multi).most_common(1)[0]
        sc = freq * 3.0 + min(mode_c, 20) * 0.5
        if d == ";" and mode_c >= 3 and freq >= max(2, len(multi) // 2):
            sc += 4.0
        if sc > best_score:
            best_score = sc
            best_d = d
    return best_d


_HEADER_PREAMBLE_RE = re.compile(r"^\s*(?:table|fig(?:ure)?|note|source|supplement|appendix|panel)\b", re.IGNORECASE)
_PURE_NUM_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?$")


def _looks_like_header_row(cells: List[str]) -> bool:
    non_blank = [c.strip() for c in cells if c.strip()]
    if len(non_blank) < 2:
        return False
    if _HEADER_PREAMBLE_RE.match(non_blank[0]):
        return False
    if any(_PURE_NUM_RE.fullmatch(c) for c in non_blank):
        return False
    if any(len(c) > 48 for c in non_blank):
        return False
    return True


def _detect_header_and_footers(
    raw_rows: List[Tuple[int, int, List[str]]],
    *,
    auto_strip: bool,
    expected_headers: Optional[set] = None,
) -> Tuple[int, int, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Identify header row and trailing footer rows conservatively (matching declared columns first, never letting overflow data rows hijack an identifier header X17)."""
    if not auto_strip or len(raw_rows) <= 1:
        return 0, len(raw_rows), [], []

    # Target table width = modal width >= 2 across rows
    widths = [len(r) for _, _, r in raw_rows if len(r) >= 2]
    if widths:
        w_cnt = Counter(widths)
        target_w = max(w_cnt.keys(), key=lambda w: (w_cnt[w], w))
    else:
        target_w = len(raw_rows[0][2])

    header_idx = 0
    preamble: List[Dict[str, Any]] = []
    matched_by_plan = False
    if expected_headers:
        exp_low = {h.strip().lower() for h in expected_headers if str(h).strip()}
        need = min(2, len(exp_low))
        for i, (ls, le, cells) in enumerate(raw_rows[:12]):
            row_low = {c.strip().lower() for c in cells if c.strip()}
            if need >= 1 and len(row_low & exp_low) >= need:
                header_idx = i
                matched_by_plan = True
                break
            non_blank = [c.strip() for c in cells if c.strip()]
            preamble.append({"line_start": ls, "line_end": le, "text": " | ".join(non_blank)[:200]})
    if not matched_by_plan:
        preamble = []
        # If row 0 is a clean identifier header (e.g. `id,x`) followed by numeric/data rows with overflow (`A,3,s`), keep row 0 as header (X17)!
        if _looks_like_header_row(raw_rows[0][2]) and not _looks_like_header_row(raw_rows[1][2]):
            header_idx = 0
        else:
            for i, (ls, le, cells) in enumerate(raw_rows[:12]):
                non_blank = [c.strip() for c in cells if c.strip()]
                min_w = target_w if target_w >= 3 else max(2, target_w)
                if len(cells) >= min_w and len(non_blank) >= max(2, min(target_w, 2)):
                    header_idx = i
                    break
                preamble.append({"line_start": ls, "line_end": le, "text": " | ".join(non_blank)[:200]})
            else:
                preamble = []
                header_idx = 0

    end_idx = len(raw_rows)
    footers: List[Dict[str, Any]] = []
    while end_idx - 1 > header_idx:
        ls, le, cells = raw_rows[end_idx - 1]
        non_blank = [c.strip() for c in cells if c.strip()]
        joined = " ".join(non_blank)
        is_explicit_footer = bool(_FOOTER_RE.match(joined)) and (len(non_blank) <= 2 or len(cells) < target_w)
        # Single-cell trailing line is only a footer if prose-like (>= 15 chars with whitespace), NEVER a short data cell like 'B'
        is_prose_note = len(non_blank) == 1 and len(cells) < target_w and len(joined) >= 15 and (" " in joined or "：" in joined or ":" in joined)
        if is_explicit_footer or is_prose_note:
            footers.append({"line_start": ls, "line_end": le, "text": joined[:200]})
            end_idx -= 1
        else:
            break
    footers.reverse()
    return header_idx, end_idx, preamble, footers


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _iter_csv_with_phys_lines(text: str, delimiter: str) -> Tuple[List[Tuple[int, int, List[str]]], List[int]]:
    """Parse strict CSV rows while tracking accurate 1-based physical line_start/line_end and blank delimiter rows."""
    rows_out: List[Tuple[int, int, List[str]]] = []
    blank_delim_lines: List[int] = []
    sio = io.StringIO(text, newline="")
    reader = csv.reader(sio, delimiter=delimiter, strict=True)
    prev_line = 0
    while True:
        start_line = reader.line_num + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            raise ValueError(f"Malformed CSV near line {start_line}: {exc}") from exc
        end_line = max(start_line, reader.line_num)
        prev_line = end_line
        if not row:
            continue
        if not any(c.strip() for c in row):
            if len(row) >= 2:
                blank_delim_lines.append(start_line)
            continue
        rows_out.append((start_line, end_line, row))
    _ = prev_line
    return rows_out, blank_delim_lines


def _normalize_raw_headers(
    raw_headers: List[str],
    data_rows: List[Tuple[int, int, List[str]]],
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Strip all-blank trailing header cells and disambiguate empty/duplicate headers deterministically."""
    hdrs = list(raw_headers)
    fixes: List[Dict[str, Any]] = []
    while len(hdrs) > 1 and not hdrs[-1].strip():
        idx_last = len(hdrs) - 1
        if all(len(r) <= idx_last or not str(r[idx_last]).strip() for _, _, r in data_rows):
            hdrs.pop()
            fixes.append({"index": idx_last, "raw": "", "normalized": None, "reason": "trailing_empty_header_stripped"})
        else:
            break
    out: List[str] = []
    seen: Dict[str, bool] = {}
    for idx, raw_h in enumerate(hdrs):
        base = raw_h.strip()
        if not base:
            cand = f"unnamed_{idx + 1}"
            k = 2
            while cand in seen:
                cand = f"unnamed_{idx + 1}_{k}"
                k += 1
            fixes.append({"index": idx, "raw": raw_h, "normalized": cand, "reason": "empty_header"})
            out.append(cand)
            seen[cand] = True
        elif base in seen:
            k = 2
            cand = f"{base}__{k}"
            while cand in seen:
                k += 1
                cand = f"{base}__{k}"
            fixes.append({"index": idx, "raw": raw_h, "normalized": cand, "reason": "duplicate_header"})
            out.append(cand)
            seen[cand] = True
        else:
            out.append(base)
            seen[base] = True
    return out, fixes


def load_source(root: Path, spec: Dict[str, Any], *, peek: bool = False) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """Read CSV/TSV/JSON/JSONL/XLSX/XLS/SQLite without mutating inputs, preserving physical lines, NULLs, and fault metadata."""
    path = safe_rel_path(root, spec["file"])
    ext = path.suffix.lower()
    sha = digest_file(path)
    meta: Dict[str, Any] = {"file": spec["file"], "sha256": sha, "format": ext.lstrip(".") or "txt"}

    # Read ONLY 16 header bytes (never load whole huge file just for magic check!)
    with path.open("rb") as fh:
        raw_head = fh.read(16)
    is_sqlite = raw_head == b"SQLite format 3\x00" or ext in (".sqlite", ".sqlite3", ".db")

    headers: List[str] = []
    records: List[Dict[str, Any]] = []
    preamble: List[Dict[str, Any]] = []
    footers: List[Dict[str, Any]] = []
    ragged_rows: List[Dict[str, Any]] = []
    blank_delim_lines: List[int] = []
    header_fixes: List[Dict[str, Any]] = []

    if is_sqlite:
        require(raw_head == b"SQLite format 3\x00", f"Invalid or empty SQLite database: {spec['file']}")
        require(not Path(str(path) + "-wal").exists(), f"Active SQLite WAL detected for {spec['file']}; require consistent snapshot.")
        con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            con.execute("PRAGMA query_only=ON")
            con.execute("PRAGMA trusted_schema=OFF")
            selected_table = spec.get("table")
            tables_info: Dict[str, Any] = {}
            table_errors: Dict[str, str] = {}
            objs = list(
                con.execute(
                    "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
            )
            for tname, ttype in objs:
                # Fault-isolate unrelated tables/views (M04): broken view never aborts selected table ingest!
                audit_deep = peek or (selected_table == tname)
                try:
                    cols_meta = [
                        dict(zip(("cid", "name", "sql_type", "notnull", "default", "pk"), row))
                        for row in con.execute(f"PRAGMA table_info({_quote_ident(tname)})")
                    ]
                    info_entry: Dict[str, Any] = {"object_type": ttype, "columns": cols_meta}
                    if audit_deep:
                        rcnt = con.execute(f"SELECT COUNT(*) FROM {_quote_ident(tname)}").fetchone()[0]
                        typeof_audit: Dict[str, Dict[str, int]] = {}
                        mixed_cols: List[str] = []
                        for cm in cols_meta:
                            cn = cm["name"]
                            tmap = {
                                str(t): int(cnt)
                                for t, cnt in con.execute(
                                    f"SELECT typeof({_quote_ident(cn)}), COUNT(*) FROM {_quote_ident(tname)} GROUP BY typeof({_quote_ident(cn)})"
                                )
                            }
                            typeof_audit[cn] = tmap
                            non_null_types = {k for k in tmap if k != "null"}
                            if "text" in non_null_types and ({"integer", "real"} & non_null_types):
                                mixed_cols.append(cn)
                        info_entry["row_count"] = int(rcnt)
                        info_entry["typeof_audit"] = typeof_audit
                        info_entry["mixed_typeof_columns"] = mixed_cols
                    tables_info[tname] = info_entry
                except sqlite3.Error as exc:
                    table_errors[tname] = str(exc)
            meta["sqlite_version"] = sqlite3.sqlite_version
            meta["tables"] = tables_info
            if table_errors:
                meta["table_inspection_errors"] = table_errors

            sql = spec.get("query")
            if not sql:
                tname = selected_table
                if not tname and peek:
                    return meta, []
                require(tname in tables_info, f"Select valid SQLite table or read-only query; available: {list(tables_info)}")
                pks = sorted((c["pk"], c["name"]) for c in tables_info[tname]["columns"] if c["pk"])
                sql = f"SELECT * FROM {_quote_ident(tname)}"
                if pks:
                    sql += " ORDER BY " + ", ".join(_quote_ident(c) for _, c in pks)
            require(bool(re.match(r"^\s*(?:SELECT|WITH)\b", sql, re.IGNORECASE)), "SQLite queries must be read-only SELECT/WITH.")
            params = spec.get("params", [])
            meta["sql"] = sql
            # Check outer ORDER BY (not buried inside parenthesized subquery)
            stripped_sub = re.sub(r"\([^()]*\)", "", sql)
            meta["ordered"] = bool(re.search(r"\border\s+by\b", stripped_sub, re.IGNORECASE))
            cur = con.execute(sql, params)
            headers = [d[0] for d in cur.description]
            for idx, tup in enumerate(cur.fetchall(), 1):
                cells: Dict[str, str] = {}
                null_cols: List[str] = []
                blob_cols: List[str] = []
                for h, v in zip(headers, tup):
                    if v is None:
                        cells[h] = ""
                        null_cols.append(h)
                    elif isinstance(v, (bytes, bytearray)):
                        cells[h] = f"<BLOB:{len(v)}B>"
                        blob_cols.append(h)
                    elif isinstance(v, datetime.date):
                        cells[h] = v.isoformat()
                    else:
                        cells[h] = str(v)
                records.append({"_line": idx, "_line_end": idx, "cells": cells, "_null_cols": null_cols, "_blob_cols": blob_cols, "_overflow": []})
        finally:
            con.close()

    elif ext in (".xlsx", ".xlsm", ".xls"):
        if ext in (".xlsx", ".xlsm"):
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
            wb_f = openpyxl.load_workbook(path, read_only=True, data_only=False)
            uncached_formulas: List[Dict[str, Any]] = []
            try:
                sheet_names = list(wb.sheetnames)
                meta["sheets"] = sheet_names
                if peek and "sheet" not in spec:
                    summaries = {}
                    for sn in sheet_names:
                        ws = wb[sn]
                        first_non_empty: List[str] = []
                        non_empty_count = 0
                        for r_i, row_vals in enumerate(ws.iter_rows(values_only=True)):
                            vals = ["" if v is None else str(v) for v in row_vals]
                            if any(c.strip() for c in vals):
                                non_empty_count += 1
                                if not first_non_empty:
                                    first_non_empty = vals[:12]
                            if r_i >= 200 and non_empty_count > 0:
                                break
                            if r_i >= 500:
                                break
                        summaries[sn] = {
                            "non_empty_preview_rows": non_empty_count,
                            "likely_doc_sheet": bool(_DOC_SHEET_RE.search(sn)) and len(sheet_names) > 1,
                            "first_row": first_non_empty,
                        }
                    meta["sheet_summaries"] = summaries
                    return meta, []
                sh_name = spec.get("sheet")
                if not sh_name:
                    require(len(sheet_names) == 1, f"Specify `sheet` for multi-sheet workbook {spec['file']}; available: {sheet_names}")
                    sh_name = sheet_names[0]
                require(sh_name in sheet_names, f"Sheet {sh_name!r} not in {sheet_names}")
                raw_grid = []
                ws_v = wb[sh_name]
                ws_f = wb_f[sh_name]
                for r_i, (row_v, row_f) in enumerate(zip(ws_v.iter_rows(values_only=False), ws_f.iter_rows(values_only=False)), start=1):
                    out_row: List[str] = []
                    for c_i, (cv, cf) in enumerate(zip(row_v, row_f), start=1):
                        v = cv.value
                        fv = cf.value
                        nf = getattr(cv, "number_format", None)
                        if v is None and isinstance(fv, str) and fv.startswith("="):
                            uncached_formulas.append({"line": r_i, "col_index": c_i, "formula": fv})
                            out_row.append("")
                        elif v is None:
                            out_row.append("")
                        elif isinstance(v, (datetime.date, datetime.datetime)):
                            out_row.append(v.isoformat())
                        elif not isinstance(v, bool) and (isinstance(v, int) or (isinstance(v, float) and v.is_integer())) and int(v) >= 0 and isinstance(nf, str) and re.fullmatch(r"0+", nf.strip()):
                            # Preserve Excel leading-zero integer display format like "000" -> "001" (I15)
                            out_row.append(f"{int(v):0{len(nf.strip())}d}")
                        else:
                            out_row.append(str(v))
                    raw_grid.append((r_i, r_i, out_row))
                meta["sheet"] = sh_name
                if uncached_formulas:
                    meta["xlsx_uncached_formulas"] = uncached_formulas
            finally:
                wb.close()
                wb_f.close()
        else:
            import xlrd  # type: ignore

            wb = xlrd.open_workbook(str(path))
            sheet_names = list(wb.sheet_names())
            meta["sheets"] = sheet_names
            if peek and "sheet" not in spec:
                return meta, []
            sh_name = spec.get("sheet")
            if not sh_name:
                require(len(sheet_names) == 1, f"Specify `sheet` for multi-sheet workbook {spec['file']}; available: {sheet_names}")
                sh_name = sheet_names[0]
            require(sh_name in sheet_names, f"Sheet {sh_name!r} not in {sheet_names}")
            sh = wb.sheet_by_name(sh_name)
            raw_grid = [(i + 1, i + 1, ["" if v is None else str(v) for v in sh.row_values(i)]) for i in range(sh.nrows)]
            meta["sheet"] = sh_name

        non_blank_grid = [(ls, le, r) for ls, le, r in raw_grid if any(c.strip() for c in r)]
        skip_n = int(spec.get("skip_rows", 0))
        if skip_n > 0:
            preamble = [{"line_start": ls, "line_end": le, "text": " | ".join(c for c in r if c.strip())[:200]} for ls, le, r in non_blank_grid[:skip_n]]
            non_blank_grid = non_blank_grid[skip_n:]
        footer_n = int(spec.get("footer_rows", 0))
        if footer_n > 0 and footer_n < len(non_blank_grid):
            footers = [{"line_start": ls, "line_end": le, "text": " | ".join(c for c in r if c.strip())[:200]} for ls, le, r in non_blank_grid[-footer_n:]]
            non_blank_grid = non_blank_grid[:-footer_n]
        h_idx, e_idx, pre2, fts = _detect_header_and_footers(
            non_blank_grid,
            auto_strip=bool(spec.get("auto_strip_preamble_footer", True)),
            expected_headers=spec.get("_expected_headers"),
        )
        preamble.extend(pre2)
        footers = fts + footers
        if non_blank_grid:
            raw_hdrs = [repair_mojibake_text(c.strip())[0] for c in non_blank_grid[h_idx][2]]
            sheet_data = non_blank_grid[h_idx + 1 : e_idx]
            headers, header_fixes = _normalize_raw_headers(raw_hdrs, sheet_data)
            for ls, le, r in sheet_data:
                cells = {h: (r[j] if j < len(r) else "") for j, h in enumerate(headers)}
                ov = [c for c in r[len(headers) :] if c.strip()]
                if ov:
                    ragged_rows.append({"line": ls, "kind": "overflow", "extra_cells": ov})
                records.append({"_line": ls, "_line_end": le, "cells": cells, "_null_cols": [], "_blob_cols": [], "_overflow": ov})

    elif ext in (".json", ".jsonl"):
        raw_bytes = path.read_bytes()
        if not raw_bytes:
            meta.update({"empty_status": "empty_file", "headers": [], "row_count": 0, "preamble_lines": [], "footer_lines": [], "ragged_rows": []})
            return meta, []
        text, enc_audit = decode_bytes_audited(raw_bytes, spec.get("encoding"))
        meta["encoding_audit"] = enc_audit
        if ext == ".json":
            obj = loads_strict(text, preserve_decimal=True)
            if "array_key" in spec:
                obj = obj[spec["array_key"]]
            elif isinstance(obj, dict):
                list_keys = [k for k, v in obj.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
                require(len(list_keys) == 1, f"Specify `array_key` for wrapped JSON object in {spec['file']}")
                obj = obj[list_keys[0]]
            require(isinstance(obj, list) and all(isinstance(x, dict) for x in obj), f"JSON source {spec['file']} must be a list of objects.")
            indexed_items = [(idx, item) for idx, item in enumerate(obj, 1)]
        else:
            indexed_items = []
            for phys_ln, ln in enumerate(text.splitlines(), 1):
                if ln.strip():
                    item = loads_strict(ln, preserve_decimal=True)
                    require(isinstance(item, dict), f"JSONL line {phys_ln} is not an object.")
                    indexed_items.append((phys_ln, item))
        seen_h: List[str] = []
        for _, item in indexed_items:
            for k in item:
                if k not in seen_h:
                    seen_h.append(str(k))
        headers = seen_h
        for phys_ln, item in indexed_items:
            null_cols = [h for h in headers if item.get(h) is None]
            cells = {h: ("" if item.get(h) is None else str(item.get(h))) for h in headers}
            records.append({"_line": phys_ln, "_line_end": phys_ln, "cells": cells, "_null_cols": null_cols, "_blob_cols": [], "_overflow": []})

    else:
        raw_bytes = path.read_bytes()
        if not raw_bytes:
            meta.update({"empty_status": "empty_file", "headers": [], "row_count": 0, "preamble_lines": [], "footer_lines": [], "ragged_rows": []})
            return meta, []
        text, enc_audit = decode_bytes_audited(raw_bytes, spec.get("encoding"))
        meta["encoding_audit"] = enc_audit
        delim = spec.get("delimiter") or _sniff_delimiter(text.splitlines(), ext)
        meta["delimiter"] = delim
        parsed_rows, blank_delim_lines = _iter_csv_with_phys_lines(text, delim)
        skip_n = int(spec.get("skip_rows", 0))
        if skip_n > 0:
            preamble = [{"line_start": ls, "line_end": le, "text": " | ".join(c for c in r if c.strip())[:200]} for ls, le, r in parsed_rows[:skip_n]]
            parsed_rows = parsed_rows[skip_n:]
        footer_n = int(spec.get("footer_rows", 0))
        if footer_n > 0 and footer_n < len(parsed_rows):
            footers = [{"line_start": ls, "line_end": le, "text": " | ".join(c for c in r if c.strip())[:200]} for ls, le, r in parsed_rows[-footer_n:]]
            parsed_rows = parsed_rows[:-footer_n]
        if parsed_rows:
            if "headers" in spec:
                headers = [str(h) for h in spec["headers"]]
                data_slice = parsed_rows
            else:
                h_idx, e_idx, pre2, fts = _detect_header_and_footers(
                    parsed_rows,
                    auto_strip=bool(spec.get("auto_strip_preamble_footer", True)),
                    expected_headers=spec.get("_expected_headers"),
                )
                preamble.extend(pre2)
                footers = fts + footers
                raw_hdrs = [repair_mojibake_text(c.strip())[0] for c in parsed_rows[h_idx][2]]
                data_slice = parsed_rows[h_idx + 1 : e_idx]
                headers, header_fixes = _normalize_raw_headers(raw_hdrs, data_slice)
            for ls, le, r in data_slice:
                if len(r) == len(headers) + 1 and not r[-1].strip():
                    ragged_rows.append({"line": ls, "kind": "trailing_delimiter", "raw_width": len(r)})
                    r = r[:-1]
                ov: List[str] = []
                if len(r) > len(headers):
                    ov = r[len(headers) :]
                    ragged_rows.append({"line": ls, "kind": "overflow", "raw_width": len(r), "extra_cells": ov})
                elif len(r) < len(headers):
                    ragged_rows.append({"line": ls, "kind": "short", "raw_width": len(r), "expected_width": len(headers)})
                cells = {h: (r[j] if j < len(r) else "") for j, h in enumerate(headers)}
                records.append({"_line": ls, "_line_end": le, "cells": cells, "_null_cols": [], "_blob_cols": [], "_overflow": ov, "_is_short": len(r) < len(headers)})

    if headers:
        require(len(set(headers)) == len(headers) and all(h.strip() for h in headers), f"Empty or duplicate headers in {spec['file']}: {headers}")

    meta.update(
        {
            "headers": headers,
            "row_count": len(records),
            "empty_status": "non_empty" if records else ("header_only" if headers else "empty_file"),
            "preamble_lines": preamble,
            "footer_lines": footers,
            "ragged_rows": ragged_rows,
            "blank_delimiter_lines": blank_delim_lines,
        }
    )
    if header_fixes:
        meta["header_fixes"] = header_fixes
    if peek and records:
        col_prof: Dict[str, Any] = {}
        for h in headers:
            vals = [r["cells"].get(h, "") for r in records]
            non_blank = [v.strip() for v in vals if v.strip()]
            col_prof[h] = {
                "blank": len(vals) - len(non_blank),
                "distinct": len(set(non_blank)),
                "samples": list(dict.fromkeys(non_blank))[:4],
                "mojibake_count": sum(1 for v in non_blank if has_residual_mojibake(v)),
            }
        meta["column_profile"] = col_prof
    return meta, records


def _compact_probe_for_stdout(probe: Dict[str, Any]) -> Dict[str, Any]:
    """Bound stdout probe size (E02): cap ragged/preamble/footer arrays to 5 samples while preserving exact totals."""
    out = dict(probe)
    for k in ("ragged_rows", "preamble_lines", "footer_lines", "blank_delimiter_lines"):
        if isinstance(out.get(k), list):
            lst = out[k]
            out[f"{k}_count"] = len(lst)
            out[k] = lst[:5]
    return out


def inspect_directory(input_dir: Path) -> Dict[str, Any]:
    """One-call read-only inventory of /input: case.json, task.md, dictionaries/workorders, and all tabular/SQLite files."""
    files_info: List[Dict[str, Any]] = []
    case_summary: Dict[str, Any] = {}
    small_docs: Dict[str, Any] = {}
    doc_status: Dict[str, str] = {}
    table_probes: Dict[str, Any] = {}

    for p in sorted(input_dir.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(input_dir).as_posix()
        sz = p.stat().st_size
        sha = digest_file(p)
        ext = p.suffix.lower()
        files_info.append({"path": rel, "size_bytes": sz, "sha256": sha})

        if rel == "case.json":
            try:
                case_summary = read_json(p)
            except Exception as exc:
                case_summary = {"parse_error": str(exc)}
        elif ext in (".json", ".yaml", ".yml"):
            if sz <= 24576:
                try:
                    obj = read_yaml_or_json(p)
                    if isinstance(obj, dict):
                        small_docs[rel] = obj
                        doc_status[rel] = "loaded"
                    else:
                        meta, _ = load_source(input_dir, {"file": rel}, peek=True)
                        table_probes[rel] = meta
                except Exception as exc:
                    small_docs[rel] = {"parse_error": str(exc)}
                    doc_status[rel] = f"error: {exc}"
            else:
                doc_status[rel] = f"not_previewed_over_24kb ({sz} B; read directly)"
                if ext == ".json":
                    try:
                        meta, _ = load_source(input_dir, {"file": rel}, peek=True)
                        table_probes[rel] = meta
                    except Exception:
                        pass
        elif ext in _TABLE_EXTS:
            try:
                meta, _ = load_source(input_dir, {"file": rel}, peek=True)
                table_probes[rel] = meta
            except Exception as exc:
                table_probes[rel] = {"load_error": str(exc)}
        elif ext in (".md", ".markdown", ".txt"):
            if sz <= 32768:
                txt = p.read_text(encoding="utf-8", errors="replace")
                small_docs[rel] = txt[:8000]
                doc_status[rel] = "truncated_8000_chars" if len(txt) > 8000 else "loaded"
            else:
                doc_status[rel] = f"not_previewed_over_32kb ({sz} B; read directly)"

    return {
        "skill": {"name": SKILL_NAME, "version": SKILL_VERSION},
        "input_dir": str(input_dir.resolve()),
        "file_count": len(files_info),
        "files": files_info,
        "case_json": case_summary,
        "table_probes": table_probes,
        "config_and_doc_previews": small_docs,
        "config_and_doc_status": doc_status,
    }


def build_unreviewed_draft_plan(rep: Dict[str, Any]) -> Dict[str, Any]:
    """Generate an editable, un-executed starter plan_draft.json from physical probes (NEVER guessing rules or blind-stacking tables)."""
    case_obj = rep.get("case_json") if isinstance(rep.get("case_json"), dict) else {}
    case_id = str(case_obj.get("case_id") or Path(rep.get("input_dir", "case")).name)
    contract = case_obj.get("output_contract") if isinstance(case_obj.get("output_contract"), dict) else {}

    out_fn = "cleaned_data.csv"
    if isinstance(contract.get("output_filename"), str) and contract["output_filename"].strip().lower().endswith(".csv"):
        out_fn = Path(contract["output_filename"].strip()).name
    else:
        for ef in contract.get("expected_files") or []:
            ef_name = Path(str(ef).strip()).name
            if ef_name.lower().endswith(".csv") and ef_name.lower() not in {"conflicts.csv", "quarantine.csv", "row_decisions.csv", "field_catalog.csv"}:
                out_fn = ef_name
                break

    rule_sources = sorted(
        f["path"]
        for f in (rep.get("files") or [])
        if f["path"] not in (rep.get("table_probes") or {})
        and Path(f["path"]).suffix.lower() in (".json", ".yaml", ".yml", ".md", ".markdown", ".txt")
    )

    sources_draft: Dict[str, Dict[str, Any]] = {}
    used_tags: set = set()
    all_headers: List[str] = []
    for rel, pr in sorted((rep.get("table_probes") or {}).items()):
        if not isinstance(pr, dict) or "load_error" in pr:
            continue
        stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(rel).stem).strip("_-")[:48] or "source"
        tag = stem
        k = 2
        while tag in used_tags:
            tag = f"{stem}_{k}"
            k += 1
        used_tags.add(tag)
        spec: Dict[str, Any] = {"file": rel}
        fmt = str(pr.get("format") or "").lower()
        if fmt in ("sqlite", "sqlite3", "db") and isinstance(pr.get("tables"), dict):
            tbls = [tn for tn, ti in pr["tables"].items() if str(ti.get("object_type") or ti.get("type") or "table").lower() == "table"]
            if len(tbls) == 1:
                spec["table"] = tbls[0]
                for c in pr["tables"][tbls[0]].get("columns") or []:
                    cn = str(c.get("name") or "")
                    if cn and cn not in all_headers:
                        all_headers.append(cn)
            elif tbls:
                spec["table"] = f"TODO_CHOOSE_TABLE_FROM_{tbls}"
        elif fmt in ("xlsx", "xlsm", "xls") and pr.get("sheets") and not pr.get("headers"):
            sheets = list(pr.get("sheets") or [])
            if len(sheets) == 1:
                spec["sheet"] = sheets[0]
            elif sheets:
                spec["sheet"] = f"TODO_CHOOSE_SHEET_FROM_{sheets}"
        for h in pr.get("headers") or []:
            hs = str(h)
            if hs and hs not in all_headers:
                all_headers.append(hs)
        sources_draft[tag] = spec

    # Only pre-fill stack when there is a single unambiguous table; with multiple files, require explicit Agent classification!
    sole_stack = list(sources_draft.keys()) if len(sources_draft) == 1 else []
    task_preview = str((rep.get("config_and_doc_previews") or {}).get("task.md") or "")
    lang = "zh" if any("\u4e00" <= ch <= "\u9fff" for ch in task_preview) else "en"

    return {
        "_draft_requires_review": True,
        "case_id": case_id,
        "basis": "TODO: cite exact data dictionary, QC rules, and workorder clauses after reading /input/ files",
        "rule_sources": rule_sources,
        "output_filename": out_fn,
        "guardrails": {
            "data_granularity": "published_aggregate_table",
            "allow_imputation": False,
            "allow_population_inference": False,
        },
        "sources": sources_draft,
        "stack": sole_stack,
        "mirrors": [],
        "sentinels": [],
        "columns": {h: {"type": "string", "meaning": "", "basis": ""} for h in all_headers},
        "deduplication": {
            "mode": "retain",
            "primary_key": [],
            "normalize_key": True,
            "keep_policy": "conflict_isolate",
            "on_conflict": "flag_and_isolate",
        },
        "report_options": {
            "language": lang,
            "title": "",
            "executive_findings": [],
            "downstream_notes": [],
            "visual_audit": {
                "enabled": True,
                "domain_plot": None,
            },
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only input & fault inspector for scientific-data-cleaning.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_in = sub.add_parser("inspect", help="Inspect all files, encodings, SQLite typeof(), and contracts in input_dir.")
    p_in.add_argument("input_dir", type=Path)
    p_in.add_argument("--out", type=Path, default=None, help="Optional JSON file path to save full intake report.")
    p_in.add_argument("--draft", type=Path, default=None, help="Optional path to write an unreviewed starter plan_draft.json.")
    args = ap.parse_args(argv)

    rep = inspect_directory(args.input_dir)
    if args.out:
        write_json(args.out, rep)
    if args.draft:
        write_json(args.draft, build_unreviewed_draft_plan(rep))
    compact = {
        "file_count": rep["file_count"],
        "files": [{"path": f["path"], "size_bytes": f["size_bytes"]} for f in rep["files"]],
        "case_id": rep["case_json"].get("case_id") if isinstance(rep["case_json"], dict) else None,
        "output_contract": rep["case_json"].get("output_contract") if isinstance(rep["case_json"], dict) else None,
        "table_probes": {k: _compact_probe_for_stdout(v) for k, v in rep["table_probes"].items()},
        "config_files": rep["config_and_doc_status"],
        "draft_plan_written": str(args.draft) if args.draft else None,
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
