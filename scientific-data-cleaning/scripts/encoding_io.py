"""Robust, non-destructive tabular and structured file I/O with encoding & mojibake diagnostics.

Pure Python 3.9+ standard library core with optional acceleration if PyYAML or openpyxl is installed.
Never modifies input files. Emits full storage/encoding provenance for downstream auditing.
"""

from __future__ import annotations

import codecs
import csv
from functools import lru_cache
import hashlib
import io
import json
import posixpath
import re
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Known UTF-8-decoded-as-Latin1/CP1252 mojibake sequences frequently seen in
# scientific aggregate table transcriptions (units, math operators, typography, BOM).
MOJIBAKE_MAP: List[Tuple[str, str, str]] = [
    ("\u00ef\u00bb\u00bf", "", "utf8_bom_as_latin1"),
    ("\u00c2\u00b5", "\u03bc", "micro_sign_mojibake_to_greek_mu"),
    ("\u00ce\u00bc", "\u03bc", "greek_mu_mojibake"),
    ("\u00c2\u00b1", "\u00b1", "plus_minus_mojibake"),
    ("\u00c2\u00b0", "\u00b0", "degree_mojibake"),
    ("\u00e2\u201e\u0192", "\u00b0C", "degree_celsius_mojibake"),
    ("\u00e2\u02c6\u2019", "\u2212", "unicode_minus_mojibake"),
    ("\u00e2\u20ac\u201c", "\u2013", "en_dash_mojibake"),
    ("\u00e2\u20ac\u201d", "\u2014", "em_dash_mojibake"),
    ("\u00e2\u20ac\u00b0", "\u2030", "per_mille_mojibake"),
    ("\u00e2\u2030\u00a4", "\u2264", "leq_mojibake"),
    ("\u00e2\u2030\u00a5", "\u2265", "geq_mojibake"),
    ("\u00c3\u2014", "\u00d7", "times_mojibake"),
    ("\u00c2\u00b7", "\u00b7", "middle_dot_mojibake"),
    ("\u00c2\u00b2", "\u00b2", "superscript_2_mojibake"),
    ("\u00c2\u00b3", "\u00b3", "superscript_3_mojibake"),
    ("\u00c2\u00b9", "\u00b9", "superscript_1_mojibake"),
    ("\u00e2\u0081\u00bb", "\u207b", "superscript_minus_mojibake"),
    ("\u00c2\u00a0", " ", "nbsp_mojibake"),
    ("\u00e2\u20ac\u00a0", "\u2020", "dagger_mojibake"),
    ("\u00e2\u20ac\u00a1", "\u2021", "double_dagger_mojibake"),
    ("\u00ce\u00b1", "\u03b1", "greek_alpha_mojibake"),
    ("\u00ce\u00b2", "\u03b2", "greek_beta_mojibake"),
    ("\u00ce\u00b3", "\u03b3", "greek_gamma_mojibake"),
    ("\u00ce\u0094", "\u0394", "greek_delta_upper_mojibake"),
    ("\u00c3\u00a9", "\u00e9", "e_acute_mojibake"),
    ("\u00c3\u00a1", "\u00e1", "a_acute_mojibake"),
    ("\u00c3\u00bc", "\u00fc", "u_umlaut_mojibake"),
    ("\u00c3\u00b6", "\u00f6", "o_umlaut_mojibake"),
]

# CP1252/Latin-1 lead markers indicative of double-encoded UTF-8 sequences.
_MOJIBAKE_SUSPECT_RE = re.compile(
    r"(?:\u00c2[\u00a0-\u00bf]|\u00c3[\u0080-\u00bf]|\u00ce[\u0080-\u00bf]|\u00cf[\u0080-\u00bf]|\u00e2[\u0080-\u00bf\u2013-\u203a\u02c6\u20ac\u201e\u2122\u0153\u0161\u0178]{1,2}|\u00ef\u00bb\u00bf)"
)

_PREAMBLE_PREFIX_RE = re.compile(
    r"^(?:#|//|table\s*\d|supplementary\s+table|source\s*:|dataset\s*:|generated\s*:|exported\s*:|表\s*\d|数据来源\s*[：:])",
    re.IGNORECASE,
)
_FOOTER_PREFIX_RE = re.compile(
    r"^(?:notes?\s*[：:.]|abbreviations?\s*[：:.]|source\s*[：:.]|footnote\s*[：:.]|footer\s*[：:.]|legend\s*[：:.]|注\s*[：:]|说明\s*[：:]|\*\s*p\s*[<≤=]|†|‡)",
    re.IGNORECASE,
)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def detect_encoding_and_decode(raw_bytes: bytes, forced_encoding: Optional[str] = None) -> Dict[str, Any]:
    """Decode raw bytes non-destructively and report encoding/BOM/NUL diagnostics."""
    faults: List[Dict[str, Any]] = []
    bom_type: Optional[str] = None
    data = raw_bytes

    if not raw_bytes:
        return {
            "text": "",
            "detected_encoding": "empty",
            "bom": None,
            "nul_bytes_removed": 0,
            "replacement_char_count": 0,
            "faults": [{"type": "empty_file", "detail": "File has 0 bytes."}],
        }

    if forced_encoding:
        enc = forced_encoding
        if enc.lower().replace("_", "-") in ("utf-8-sig", "utf8-sig") and data.startswith(codecs.BOM_UTF8):
            bom_type = "UTF-8-SIG"
        text = data.decode(enc, errors="replace")
        rep_count = text.count("\ufffd")
        if rep_count:
            faults.append({"type": "decode_replacement_chars", "encoding": enc, "count": rep_count})
        return {
            "text": text,
            "detected_encoding": enc,
            "bom": bom_type,
            "nul_bytes_removed": 0,
            "replacement_char_count": rep_count,
            "faults": faults,
        }

    # Check BOM signatures first.
    if data.startswith(codecs.BOM_UTF32_LE) or data.startswith(codecs.BOM_UTF32_BE):
        bom_type = "UTF-32"
        enc = "utf-32"
        text = data.decode(enc)
        faults.append({"type": "bom_detected", "bom": bom_type})
    elif data.startswith(codecs.BOM_UTF8):
        bom_type = "UTF-8-SIG"
        enc = "utf-8-sig"
        text = data.decode("utf-8-sig")
        faults.append({"type": "bom_detected", "bom": bom_type})
    elif data.startswith(codecs.BOM_UTF16_LE) or data.startswith(codecs.BOM_UTF16_BE):
        bom_type = "UTF-16"
        enc = "utf-16"
        text = data.decode("utf-16")
        faults.append({"type": "bom_detected", "bom": bom_type})
    else:
        # Check for BOM-less UTF-16 heuristic (many alternating NUL bytes).
        nul_count = data.count(b"\x00")
        if nul_count > max(4, len(data) // 6):
            even_nuls = sum(1 for i in range(0, min(len(data), 400), 2) if data[i] == 0)
            odd_nuls = sum(1 for i in range(1, min(len(data), 400), 2) if data[i] == 0)
            cand = "utf-16-le" if odd_nuls > even_nuls else "utf-16-be"
            try:
                text = data.decode(cand)
                enc = cand
                faults.append({"type": "utf16_without_bom", "encoding": cand})
            except UnicodeDecodeError:
                text, enc = _decode_fallback_chain(data, faults)
        else:
            text, enc = _decode_fallback_chain(data, faults)

    nul_removed = text.count("\x00")
    if nul_removed:
        text = text.replace("\x00", "")
        faults.append({"type": "nul_bytes_stripped", "count": nul_removed})

    # Strip any lingering BOM char at start of decoded text.
    if text.startswith("\ufeff"):
        text = text.lstrip("\ufeff")
        if bom_type is None:
            bom_type = "UTF-8-BOM-CHAR"
            faults.append({"type": "bom_char_stripped", "bom": bom_type})

    rep_count = text.count("\ufffd")
    if rep_count:
        faults.append({"type": "replacement_char_present", "count": rep_count})

    return {
        "text": text,
        "detected_encoding": enc,
        "bom": bom_type,
        "nul_bytes_removed": nul_removed,
        "replacement_char_count": rep_count,
        "faults": faults,
    }


_SCI_CP1252_CHARS = set("±°µ×÷–—‘’“”•‰€£¥§†‡")


@lru_cache(maxsize=8192)
def _is_in_gb2312(ch: str) -> bool:
    try:
        ch.encode("gb2312")
        return True
    except UnicodeEncodeError:
        return False


@lru_cache(maxsize=8192)
def _cp932_kanji_tier(ch: str) -> int:
    """Return 1 for JIS X 0208 Level-1 common Kanji, 2 for Level-2/other Kanji, 0 if not cp932."""
    try:
        b = ch.encode("cp932")
    except UnicodeEncodeError:
        return 0
    if len(b) == 2:
        code = (b[0] << 8) | b[1]
        if 0x889F <= code <= 0x9872:
            return 1
        return 2
    return 0


@lru_cache(maxsize=8192)
def _big5_tier(ch: str) -> int:
    """Return 1 for Big5 Level-1 common Traditional Chinese, 2 for Level-2, 0 otherwise."""
    try:
        b = ch.encode("big5")
    except UnicodeEncodeError:
        return 0
    if len(b) == 2:
        code = (b[0] << 8) | b[1]
        if 0xA440 <= code <= 0xC67E:
            return 1
        if 0xA140 <= code <= 0xA3FE:
            return 1
        return 2
    return 0


def _score_decoded_candidate(enc: str, text: str) -> float:
    """Score textual naturalness of a non-UTF-8 decoded candidate across non-ASCII chars.

    Strongly separates Simplified Chinese (GB2312/GB18030), Japanese (Shift-JIS/CP932),
    Traditional Chinese (Big5), Korean (EUC-KR), and Western European (CP1252/Latin-1).
    """
    sample = text[:65536]
    non_ascii = [ch for ch in sample if ord(ch) >= 128]
    if not non_ascii:
        return 0.0

    score = 0.0
    if enc in ("cp1252", "latin-1"):
        base_ok = 2.5 if enc == "cp1252" else 2.0
        # Track consecutive non-ASCII runs (multibyte CJK mis-decoded as Latin1 produces dense runs).
        run_len = 0
        for ch in sample:
            o = ord(ch)
            if o < 128:
                run_len = 0
                continue
            run_len += 1
            if 0x80 <= o <= 0x9F or ch == "\ufffd":
                score -= 5.0
            elif ch in _SCI_CP1252_CHARS:
                score += base_ok
            elif 0x00C0 <= o <= 0x00FF or unicodedata.category(ch).startswith("L"):
                score += base_ok - 0.3
            else:
                score -= 1.0
            if run_len >= 3:
                score -= 3.5
            elif run_len == 2 and ch not in _SCI_CP1252_CHARS:
                score -= 1.5
        return score

    for ch in non_ascii:
        o = ord(ch)
        cat = unicodedata.category(ch)
        if ch == "\ufffd" or cat in ("Cc", "Cn", "Co", "Cs"):
            score -= 5.0
            continue

        if enc == "gb18030":
            if _is_in_gb2312(ch):
                # Common Simplified Chinese characters, standard CJK punctuation, and math symbols.
                if 0x3040 <= o <= 0x30FF:
                    # Hiragana/Katakana encoded inside GB2312 table rarely appear in Chinese scientific tables.
                    score -= 1.0
                else:
                    score += 3.0
            elif 0xFF61 <= o <= 0xFF9F:
                score -= 2.5
            elif 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF:
                # Rare/extension CJK character outside GB2312 (hallmark of Shift-JIS/Big5 mis-decoded as GB18030!).
                score -= 2.5
            else:
                score -= 1.5

        elif enc == "cp932":
            if 0x3040 <= o <= 0x309F or 0x30A0 <= o <= 0x30FF or o == 0x30FC:
                # Full-width Japanese Hiragana / Katakana / prolonged sound mark.
                score += 4.0
            elif 0x3000 <= o <= 0x303F or ch in "（）！？：；，．±°×÷≤≥":
                score += 2.5
            elif 0x4E00 <= o <= 0x9FFF:
                tier = _cp932_kanji_tier(ch)
                if tier == 1:
                    score += 3.0
                elif tier == 2:
                    score -= 0.75
                else:
                    score -= 2.0
            elif 0xFF61 <= o <= 0xFF9F:
                # Half-width katakana is the #1 artifact of GBK/CP1252 bytes decoded as Shift-JIS.
                score -= 3.5
            else:
                score -= 2.0

        elif enc == "big5":
            if 0x4E00 <= o <= 0x9FFF or 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFF5E:
                tier = _big5_tier(ch)
                score += 2.8 if tier == 1 else -1.5
            else:
                score -= 2.0

        elif enc == "euc_kr":
            if 0xAC00 <= o <= 0xD7A3:
                score += 3.5
            elif 0x4E00 <= o <= 0x9FFF:
                score += 0.5
            elif 0x3000 <= o <= 0x303F or 0xFF00 <= o <= 0xFF5E:
                score += 1.5
            else:
                score -= 2.0

    return score


def _decode_fallback_chain(data: bytes, faults: List[Dict[str, Any]]) -> Tuple[str, str]:
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass

    # Evaluate multiple candidate encodings with textual naturalness scoring so wide-range
    # gb18030 does not greedily swallow Japanese Shift-JIS (cp932), Big5, EUC-KR, or CP1252.
    candidates_order = ("gb18030", "cp932", "big5", "euc_kr", "cp1252", "latin-1")
    scored: List[Tuple[float, int, str, str]] = []
    for priority_idx, enc in enumerate(candidates_order):
        try:
            cand_text = data.decode(enc)
        except UnicodeDecodeError:
            continue
        sc = _score_decoded_candidate(enc, cand_text)
        # Tie-breaker prefers earlier encoding in candidates_order.
        scored.append((sc, -priority_idx, enc, cand_text))

    if scored:
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        best_score, _, best_enc, best_text = scored[0]
        score_summary = {enc: round(sc, 2) for sc, _, enc, _ in scored}
        faults.append(
            {
                "type": "non_utf8_encoding",
                "detected": best_enc,
                "candidate_scores": score_summary,
            }
        )
        return best_text, best_enc

    cand = data.decode("latin-1")
    faults.append({"type": "non_utf8_encoding", "detected": "latin-1"})
    return cand, "latin-1"


def repair_mojibake_text(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Reversibly repair confirmed UTF-8-as-Latin1/CP1252 mojibake in a string.

    Only applies deterministic dictionary repairs or verified single-round
    cp1252/latin1 -> utf-8 re-decodings that strictly eliminate mojibake markers.
    """
    if not text:
        return text, []

    repairs: List[Dict[str, Any]] = []
    out = text

    # Pass 1: Explicit known scientific mojibake sequences.
    for bad, good, mechanism in MOJIBAKE_MAP:
        if bad in out:
            count = out.count(bad)
            out = out.replace(bad, good)
            repairs.append(
                {
                    "mechanism": mechanism,
                    "before": bad,
                    "after": good,
                    "occurrences": count,
                }
            )

    # Pass 2: General verified UTF-8-decoded-as-CP1252/Latin1 segment repair.
    if _MOJIBAKE_SUSPECT_RE.search(out):
        for source_enc in ("cp1252", "latin-1"):
            try:
                re_encoded = out.encode(source_enc)
                candidate = re_encoded.decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            if candidate != out and "\ufffd" not in candidate:
                before_hits = len(_MOJIBAKE_SUSPECT_RE.findall(out))
                after_hits = len(_MOJIBAKE_SUSPECT_RE.findall(candidate))
                # Ensure no control characters were introduced.
                bad_ctrl = any(ord(ch) < 32 and ch not in ("\t", "\n", "\r") for ch in candidate)
                if after_hits < before_hits and not bad_ctrl:
                    repairs.append(
                        {
                            "mechanism": f"redecode_{source_enc}_to_utf8",
                            "before": out,
                            "after": candidate,
                            "occurrences": 1,
                        }
                    )
                    out = candidate
                    break

    return out, repairs


def detect_line_endings(text: str) -> str:
    crlf = text.count("\r\n")
    cr = text.count("\r") - crlf
    lf = text.count("\n") - crlf
    kinds = [k for k, c in (("CRLF", crlf), ("LF", lf), ("CR", cr)) if c > 0]
    if not kinds:
        return "none"
    if len(kinds) == 1:
        return kinds[0]
    return "mixed:" + "+".join(kinds)


def _split_lines_preserving_numbers(text: str) -> List[Tuple[int, str]]:
    """Normalize line endings to LF while tracking original 1-based physical line numbers."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    # Drop single trailing empty line caused by final newline.
    if lines and lines[-1] == "":
        lines.pop()
    return [(idx + 1, line) for idx, line in enumerate(lines)]


def _parse_csv_records_with_line_numbers(text: str, delimiter: str) -> Tuple[List[Tuple[int, List[str]]], List[Dict[str, Any]]]:
    """Parse CSV/DSV records supporting multiline quoted fields and quote-fault fallback."""
    faults: List[Dict[str, Any]] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    records: List[Tuple[int, List[str]]] = []

    try:
        buf = io.StringIO(normalized)
        reader = csv.reader(buf, delimiter=delimiter)
        line_no = 1
        while True:
            start_line = reader.line_num + 1
            try:
                row = next(reader)
            except StopIteration:
                break
            records.append((start_line, row))
            line_no = reader.line_num + 1
        return records, faults
    except csv.Error as exc:
        faults.append({"type": "csv_quote_parse_fallback", "detail": str(exc)})
        # Fallback: line-by-line tolerant parse so corrupted quotes never abort processing.
        records = []
        for idx, raw_line in _split_lines_preserving_numbers(normalized):
            try:
                parsed = next(csv.reader([raw_line], delimiter=delimiter))
            except csv.Error:
                parsed = raw_line.split(delimiter)
                faults.append({"type": "malformed_quote_line_split", "line_number": idx})
            records.append((idx, parsed))
        return records, faults


def sniff_delimiter(text: str, forced_delimiter: Optional[str] = None) -> Tuple[str, Dict[str, Any]]:
    """Sniff delimiter robustly even with preamble/footer lines, ragged rows, and EU decimal commas."""
    if forced_delimiter:
        return forced_delimiter, {"method": "forced", "delimiter": forced_delimiter}

    candidates = [",", "\t", ";", "|"]
    raw_lines = [ln for _, ln in _split_lines_preserving_numbers(text) if ln.strip()]
    sample_lines = raw_lines[:80]
    if not sample_lines:
        return ",", {"method": "default_empty", "delimiter": ","}

    # Filter obvious leading comments/preamble titles & trailing footers when evaluating candidate header + body.
    core_lines: List[str] = []
    for ln in sample_lines:
        st = ln.strip()
        if st.startswith("#") or st.startswith("//"):
            continue
        if _FOOTER_PREFIX_RE.match(st) and not any(st.count(d) >= 2 for d in candidates):
            continue
        core_lines.append(ln)
    # Also peel single-line non-delimited banner/title lines at the very top (e.g. "Table 1: ...").
    while len(core_lines) >= 2:
        st0 = core_lines[0].strip()
        if _PREAMBLE_PREFIX_RE.match(st0) and max(st0.count(d) for d in candidates) <= 1:
            core_lines.pop(0)
        else:
            break

    eval_lines = core_lines if core_lines else sample_lines
    total_lines = max(len(eval_lines), 1)
    header_line = eval_lines[0]

    best_delim = ","
    best_score = (-1.0, -1, -1)
    scores: Dict[str, Dict[str, Any]] = {}

    for delim in candidates:
        widths: List[int] = []
        for ln in eval_lines:
            try:
                row = next(csv.reader([ln], delimiter=delim))
            except csv.Error:
                row = ln.split(delim)
            widths.append(len(row))

        multi_widths = [w for w in widths if w > 1]
        if not multi_widths:
            scores[delim] = {
                "modal_width": 1,
                "consistent_rows": 0,
                "multi_coverage": 0.0,
                "header_width": widths[0] if widths else 1,
                "score": 0.0,
            }
            continue

        freq: Dict[int, int] = {}
        for w in multi_widths:
            freq[w] = freq.get(w, 0) + 1
        modal_w, modal_c = max(freq.items(), key=lambda kv: (kv[1], kv[0]))

        # Coverage across ALL candidate table lines (not just the subset containing delim!).
        multi_cov = len(multi_widths) / total_lines
        modal_cov = modal_c / total_lines
        near_modal_c = sum(1 for w in multi_widths if abs(w - modal_w) <= 1)
        near_modal_cov = near_modal_c / total_lines
        header_w = widths[0]

        # Strong signal when the first candidate header line splits cleanly into modal_w (or >= 2 cols).
        if header_w >= 2 and header_w == modal_w:
            header_score = 1.0
        elif header_w >= 2 and abs(header_w - modal_w) <= 1:
            header_score = 0.75
        elif header_w >= 2:
            header_score = 0.45
        else:
            header_score = 0.0

        width_bonus = 0.08 if modal_w >= 3 else 0.0
        score = near_modal_cov * 0.40 + modal_cov * 0.25 + multi_cov * 0.15 + header_score * 0.20 + width_bonus

        # Hard penalty for sparse low-coverage delimiters (e.g. 2 rows with EU decimal comma "12,50" in a ';'-table).
        if multi_cov < 0.5:
            score *= multi_cov * 0.5
        if header_w == 1:
            score *= 0.45

        # Extra guard: if delim == "," and every comma in eval_lines is sandwiched between digits (decimal comma),
        # penalize heavily when another delimiter splits the header cleanly.
        if delim == ",":
            comma_total = sum(ln.count(",") for ln in eval_lines)
            digit_comma = sum(len(re.findall(r"\d,\d", ln)) for ln in eval_lines)
            if comma_total > 0 and digit_comma == comma_total and header_w == 1:
                score *= 0.25

        scores[delim] = {
            "modal_width": modal_w,
            "consistent_rows": modal_c,
            "near_modal_rows": near_modal_c,
            "multi_coverage": round(multi_cov, 4),
            "header_width": header_w,
            "score": round(score, 4),
        }
        rank = (score, near_modal_c, modal_w)
        if rank > best_score:
            best_score = rank
            best_delim = delim

    # Warn if header cells under chosen delimiter still contain high counts of another delimiter.
    header_cells = next(csv.reader([header_line], delimiter=best_delim))
    suspicious_other = None
    for other in candidates:
        if other != best_delim and len(header_cells) <= 2 and sum(c.count(other) for c in header_cells) >= 2:
            suspicious_other = other
            break

    info: Dict[str, Any] = {"method": "sniffed", "delimiter": best_delim, "candidates": scores}
    if suspicious_other is not None:
        info["suspected_delimiter_mismatch"] = suspicious_other
    return best_delim, info


def _is_blank_row(row: Sequence[str]) -> bool:
    return all(cell.strip() == "" for cell in row)


def _trim_trailing_empty_for_width(row: List[str], expected_width: int) -> Tuple[List[str], bool]:
    """If row has extra empty trailing cells caused by stray trailing delimiters, trim them."""
    if len(row) <= expected_width:
        return row, False
    extra = row[expected_width:]
    if all(cell.strip() == "" for cell in extra):
        return row[:expected_width], True
    return row, False


def _disambiguate_headers(raw_headers: List[str]) -> Tuple[List[str], List[Dict[str, Any]]]:
    seen: Dict[str, int] = {}
    out: List[str] = []
    changes: List[Dict[str, Any]] = []
    for idx, h in enumerate(raw_headers):
        cleaned = h.strip()
        if not cleaned:
            cleaned = f"unnamed_col_{idx + 1}"
            changes.append({"col_index": idx, "type": "empty_header_named", "raw": h, "assigned": cleaned})
        count = seen.get(cleaned, 0) + 1
        seen[cleaned] = count
        if count > 1:
            new_name = f"{cleaned}__dup{count}"
            changes.append({"col_index": idx, "type": "duplicate_header_disambiguated", "raw": h, "assigned": new_name})
            out.append(new_name)
        else:
            out.append(cleaned)
    return out, changes


def _detect_header_and_footers(
    records: List[Tuple[int, List[str]]],
    skip_preamble: bool = True,
    detect_footers: bool = True,
) -> Tuple[Optional[Tuple[int, List[str]]], List[Tuple[int, List[str]]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Separate preamble lines, header row, data rows, and footer/footnote lines."""
    preamble: List[Dict[str, Any]] = []
    footers: List[Dict[str, Any]] = []

    non_empty = [(ln, r) for ln, r in records if not _is_blank_row(r)]
    if not non_empty:
        return None, [], preamble, footers

    # Estimate typical table width from lines with >= 2 non-empty cells.
    widths = [len(r) for _, r in non_empty[:80] if len(r) >= 2]
    modal_width = max(set(widths), key=lambda w: (widths.count(w), w)) if widths else len(non_empty[0][1])

    header_idx = 0
    if skip_preamble:
        for i, (ln, row) in enumerate(non_empty):
            first = row[0].strip() if row else ""
            non_empty_cells = [c.strip() for c in row if c.strip()]
            is_comment = first.startswith("#") or first.startswith("//")
            is_banner = (
                modal_width >= 2
                and len(non_empty_cells) == 1
                and (len(row) < modal_width or _PREAMBLE_PREFIX_RE.match(first) is not None)
                and i + 1 < len(non_empty)
            )
            if is_comment or is_banner:
                preamble.append({"line_number": ln, "text": " | ".join(non_empty_cells), "reason": "preamble_or_comment"})
                header_idx = i + 1
            else:
                break

    if header_idx >= len(non_empty):
        return None, [], preamble, footers

    header_rec = non_empty[header_idx]
    expected_width = len(header_rec[1])
    data_recs = list(non_empty[header_idx + 1 :])

    # Peel trailing footer / footnote lines from bottom.
    if detect_footers and expected_width >= 2:
        while data_recs:
            ln, row = data_recs[-1]
            non_empty_cells = [c.strip() for c in row if c.strip()]
            first = row[0].strip() if row else ""
            is_footer_prefix = _FOOTER_PREFIX_RE.match(first) is not None
            is_single_note = len(non_empty_cells) == 1 and (is_footer_prefix or (len(row) == 1 and expected_width >= 3))
            if is_single_note or (is_footer_prefix and len(non_empty_cells) <= 2 and expected_width >= 3):
                footers.insert(0, {"line_number": ln, "text": " | ".join(non_empty_cells), "reason": "table_footer_note"})
                data_recs.pop()
            else:
                break

    return header_rec, data_recs, preamble, footers


def _excel_col_to_index(col_ref: str) -> int:
    idx = 0
    for ch in col_ref:
        if ch.isalpha():
            idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
    return idx - 1


def list_xlsx_sheets(path: Path) -> List[str]:
    """List all worksheet names in an XLSX workbook (uses openpyxl if installed, else pure stdlib)."""
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            return list(wb.sheetnames)
        finally:
            wb.close()
    except ImportError:
        pass
    with zipfile.ZipFile(path, "r") as zf:
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        return [sh.attrib.get("name", f"Sheet{idx + 1}") for idx, sh in enumerate(wb_xml.findall(".//main:sheet", ns))]


def read_xlsx_sheet_stdlib(path: Path, sheet_name: Optional[str] = None) -> Tuple[str, List[List[str]], List[str]]:
    """Pure-stdlib XLSX reader supporting sharedStrings, inlineStr, absolute/relative rels, and sparse cells."""
    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        names_low = {n.lower(): n for n in names}
        wb_xml = ET.fromstring(zf.read("xl/workbook.xml"))
        ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        rel_ns = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"

        rels_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_xml = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rels_xml:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "")
                if rid and target:
                    norm_t = target.replace("\\", "/")
                    if norm_t.startswith("/") or norm_t.startswith("xl/"):
                        resolved = norm_t.lstrip("/")
                    else:
                        resolved = posixpath.normpath(posixpath.join("xl", norm_t)).lstrip("/")
                    rels_map[rid] = resolved

        sheets: List[Tuple[str, str]] = []
        for idx, sh in enumerate(wb_xml.findall(".//main:sheet", ns)):
            sname = sh.attrib.get("name", f"Sheet{idx + 1}")
            rid = sh.attrib.get(rel_ns)
            target = rels_map.get(rid or "", f"xl/worksheets/sheet{idx + 1}.xml")
            sheets.append((sname, target))

        if not sheets:
            return "", [], []

        all_sheet_names = [s[0] for s in sheets]
        chosen = sheets[0]
        if sheet_name:
            for s in sheets:
                if s[0] == sheet_name:
                    chosen = s
                    break

        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            sst = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in sst.findall(".//main:si", ns):
                parts = [t.text or "" for t in si.findall(".//main:t", ns)]
                shared_strings.append("".join(parts))

        target_member = chosen[1]
        if target_member not in names:
            target_member = names_low.get(target_member.lower(), target_member)
        ws = ET.fromstring(zf.read(target_member))
        raw_rows: List[Dict[int, str]] = []
        max_col = 0
        for row_el in ws.findall(".//main:sheetData/main:row", ns):
            row_map: Dict[int, str] = {}
            seq_col = 0
            for cell in row_el.findall("main:c", ns):
                ref = cell.attrib.get("r", "")
                col_letters = "".join(ch for ch in ref if ch.isalpha())
                col_idx = _excel_col_to_index(col_letters) if col_letters else seq_col
                seq_col = col_idx + 1
                ctype = cell.attrib.get("t", "")
                val = ""
                if ctype == "s":
                    v_el = cell.find("main:v", ns)
                    if v_el is not None and v_el.text is not None:
                        s_idx = int(v_el.text)
                        val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                elif ctype == "inlineStr":
                    parts = [t.text or "" for t in cell.findall(".//main:t", ns)]
                    val = "".join(parts)
                else:
                    v_el = cell.find("main:v", ns)
                    if v_el is not None and v_el.text is not None:
                        val = v_el.text
                row_map[col_idx] = val
                if col_idx + 1 > max_col:
                    max_col = col_idx + 1
            raw_rows.append(row_map)

        matrix: List[List[str]] = []
        for rm in raw_rows:
            matrix.append([rm.get(c, "") for c in range(max_col)])
        return chosen[0], matrix, all_sheet_names


def load_table(
    path: Path,
    *,
    sheet: Optional[str] = None,
    delimiter: Optional[str] = None,
    encoding: Optional[str] = None,
    repair_mojibake: bool = True,
    skip_preamble: bool = True,
    detect_footers: bool = True,
    sqlite_table: Optional[str] = None,
) -> Dict[str, Any]:
    """Load a tabular dataset from CSV/TSV/TXT/XLSX/JSON/JSONL/SQLite with full fault diagnostics."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Input table not found: {path}")

    file_sha = sha256_file(path)
    file_size = path.stat().st_size
    suffix = path.suffix.lower()

    storage_faults: List[Dict[str, Any]] = []
    mojibake_repairs: List[Dict[str, Any]] = []
    preamble_lines: List[Dict[str, Any]] = []
    footer_lines: List[Dict[str, Any]] = []
    ragged_rows: List[Dict[str, Any]] = []
    header_issues: List[Dict[str, Any]] = []
    encoding_info: Dict[str, Any] = {"detected_encoding": "binary_container", "bom": None}
    delimiter_info: Dict[str, Any] = {"delimiter": None, "method": suffix}
    line_endings = "n/a"

    if suffix in (".xlsx", ".xlsm"):
        chosen_sheet, matrix, sheet_names = _load_xlsx_matrix(path, sheet)
        records = [(i + 1, row) for i, row in enumerate(matrix)]
        encoding_info["sheet_used"] = chosen_sheet
        encoding_info["sheets_available"] = sheet_names
    elif suffix in (".sqlite", ".db", ".sqlite3"):
        headers, rows, db_meta, db_faults = _load_sqlite_table(path, sqlite_table)
        return {
            "source_path": str(path),
            "file_sha256": file_sha,
            "file_size_bytes": file_size,
            "format": "sqlite",
            "encoding_info": {"detected_encoding": "sqlite", "bom": None, **db_meta},
            "delimiter_info": {"delimiter": None, "method": "sqlite"},
            "line_endings": "n/a",
            "raw_headers": headers,
            "headers": headers,
            "header_issues": [],
            "rows": rows,
            "raw_data_row_count": len(rows),
            "preamble_lines": [],
            "footer_lines": [],
            "ragged_rows": [],
            "mojibake_repairs": [],
            "storage_faults": db_faults,
            "empty_status": "empty_rows" if not rows else "non_empty",
        }
    elif suffix in (".json", ".jsonl", ".ndjson"):
        raw_bytes = path.read_bytes()
        dec = detect_encoding_and_decode(raw_bytes, forced_encoding=encoding)
        encoding_info = {k: v for k, v in dec.items() if k != "text"}
        storage_faults.extend(dec["faults"])
        text = dec["text"]
        line_endings = detect_line_endings(text)
        headers, rows = _load_json_table(text, suffix, repair_mojibake, mojibake_repairs)
        return {
            "source_path": str(path),
            "file_sha256": file_sha,
            "file_size_bytes": file_size,
            "format": suffix.lstrip("."),
            "encoding_info": encoding_info,
            "delimiter_info": {"delimiter": None, "method": suffix.lstrip(".")},
            "line_endings": line_endings,
            "raw_headers": headers,
            "headers": headers,
            "header_issues": [],
            "rows": rows,
            "raw_data_row_count": len(rows),
            "preamble_lines": [],
            "footer_lines": [],
            "ragged_rows": [],
            "mojibake_repairs": mojibake_repairs,
            "storage_faults": storage_faults,
            "empty_status": "empty_file" if not text.strip() else ("empty_rows" if not rows else "non_empty"),
        }
    else:
        # CSV / TSV / TXT / delimited text.
        raw_bytes = path.read_bytes()
        dec = detect_encoding_and_decode(raw_bytes, forced_encoding=encoding)
        encoding_info = {k: v for k, v in dec.items() if k != "text"}
        storage_faults.extend(dec["faults"])
        text = dec["text"]
        line_endings = detect_line_endings(text)
        if line_endings.startswith("mixed:") or line_endings == "CR":
            storage_faults.append({"type": "irregular_line_endings", "line_endings": line_endings})

        if not text.strip():
            return {
                "source_path": str(path),
                "file_sha256": file_sha,
                "file_size_bytes": file_size,
                "format": suffix.lstrip(".") or "csv",
                "encoding_info": encoding_info,
                "delimiter_info": {"delimiter": delimiter or ",", "method": "empty"},
                "line_endings": line_endings,
                "raw_headers": [],
                "headers": [],
                "header_issues": [],
                "rows": [],
                "raw_data_row_count": 0,
                "preamble_lines": [],
                "footer_lines": [],
                "ragged_rows": [],
                "mojibake_repairs": [],
                "storage_faults": storage_faults,
                "empty_status": "empty_file",
            }

        delim, delimiter_info = sniff_delimiter(text, forced_delimiter=delimiter)
        records, parse_faults = _parse_csv_records_with_line_numbers(text, delim)
        storage_faults.extend(parse_faults)

    header_rec, data_recs, preamble_lines, footer_lines = _detect_header_and_footers(
        records, skip_preamble=skip_preamble, detect_footers=detect_footers
    )
    if preamble_lines:
        storage_faults.append({"type": "preamble_lines_separated", "count": len(preamble_lines)})
    if footer_lines:
        storage_faults.append({"type": "footer_lines_separated", "count": len(footer_lines)})

    if header_rec is None:
        return {
            "source_path": str(path),
            "file_sha256": file_sha,
            "file_size_bytes": file_size,
            "format": suffix.lstrip(".") or "csv",
            "encoding_info": encoding_info,
            "delimiter_info": delimiter_info,
            "line_endings": line_endings,
            "raw_headers": [],
            "headers": [],
            "header_issues": [],
            "rows": [],
            "raw_data_row_count": 0,
            "preamble_lines": preamble_lines,
            "footer_lines": footer_lines,
            "ragged_rows": [],
            "mojibake_repairs": mojibake_repairs,
            "storage_faults": storage_faults,
            "empty_status": "empty_no_header",
        }

    header_line_no, raw_headers_orig = header_rec
    # Strip trailing empty header cells ONLY if all data rows also lack values there.
    raw_headers = list(raw_headers_orig)
    while len(raw_headers) > 1 and raw_headers[-1].strip() == "":
        idx_last = len(raw_headers) - 1
        if all(len(r) <= idx_last or r[idx_last].strip() == "" for _, r in data_recs):
            raw_headers.pop()
            storage_faults.append({"type": "trailing_empty_column_trimmed", "header_line": header_line_no})
        else:
            break

    repaired_headers: List[str] = []
    for col_i, h in enumerate(raw_headers):
        h_clean = h.lstrip("\ufeff")
        if repair_mojibake:
            h_fixed, reps = repair_mojibake_text(h_clean)
            for rep in reps:
                mojibake_repairs.append({"location": f"header[{col_i}]", "line_number": header_line_no, **rep})
            h_clean = h_fixed
        repaired_headers.append(h_clean)

    headers, header_issues = _disambiguate_headers(repaired_headers)
    if header_issues:
        storage_faults.append({"type": "header_issues", "count": len(header_issues)})

    expected_width = len(headers)
    parsed_rows: List[Dict[str, Any]] = []

    for row_seq, (line_no, raw_row) in enumerate(data_recs, start=1):
        row_vals = list(raw_row)
        row_faults: List[str] = []
        overflow_cells: List[str] = []

        if len(row_vals) > expected_width:
            trimmed, was_trailing_empty = _trim_trailing_empty_for_width(row_vals, expected_width)
            if was_trailing_empty:
                row_vals = trimmed
                row_faults.append("trailing_empty_delimiter_trimmed")
                ragged_rows.append(
                    {
                        "raw_row_id": row_seq,
                        "line_number": line_no,
                        "kind": "trailing_empty_delimiter_trimmed",
                        "raw_width": len(raw_row),
                        "expected_width": expected_width,
                    }
                )
            else:
                overflow_cells = row_vals[expected_width:]
                row_vals = row_vals[:expected_width]
                row_faults.append("ragged_overflow")
                ragged_rows.append(
                    {
                        "raw_row_id": row_seq,
                        "line_number": line_no,
                        "kind": "ragged_overflow",
                        "raw_width": len(raw_row),
                        "expected_width": expected_width,
                        "overflow_cells": overflow_cells,
                    }
                )
        elif len(row_vals) < expected_width:
            row_faults.append("ragged_short")
            ragged_rows.append(
                {
                    "raw_row_id": row_seq,
                    "line_number": line_no,
                    "kind": "ragged_short",
                    "raw_width": len(raw_row),
                    "expected_width": expected_width,
                }
            )
            row_vals.extend([""] * (expected_width - len(row_vals)))

        raw_cell_map: Dict[str, str] = {}
        repaired_cell_map: Dict[str, str] = {}
        row_had_mojibake = False

        for col_name, cell_val in zip(headers, row_vals):
            raw_cell_map[col_name] = cell_val
            if repair_mojibake and cell_val:
                fixed, reps = repair_mojibake_text(cell_val)
                if reps:
                    row_had_mojibake = True
                    for rep in reps:
                        mojibake_repairs.append(
                            {
                                "location": f"row[{row_seq}].{col_name}",
                                "raw_row_id": row_seq,
                                "line_number": line_no,
                                "column": col_name,
                                **rep,
                            }
                        )
                repaired_cell_map[col_name] = fixed
            else:
                repaired_cell_map[col_name] = cell_val

        if row_had_mojibake:
            row_faults.append("mojibake_repaired")

        parsed_rows.append(
            {
                "raw_row_id": row_seq,
                "source_line_number": line_no,
                "raw_cells": raw_cell_map,
                "cells": repaired_cell_map,
                "storage_faults": row_faults,
                "overflow_cells": overflow_cells,
            }
        )

    if ragged_rows:
        storage_faults.append({"type": "ragged_rows_detected", "count": len(ragged_rows)})
    if mojibake_repairs:
        storage_faults.append({"type": "mojibake_repaired", "count": len(mojibake_repairs)})

    empty_status = "header_only" if not parsed_rows else "non_empty"
    return {
        "source_path": str(path),
        "file_sha256": file_sha,
        "file_size_bytes": file_size,
        "format": suffix.lstrip(".") or "csv",
        "encoding_info": encoding_info,
        "delimiter_info": delimiter_info,
        "line_endings": line_endings,
        "raw_headers": raw_headers_orig,
        "headers": headers,
        "header_issues": header_issues,
        "rows": parsed_rows,
        "raw_data_row_count": len(parsed_rows),
        "preamble_lines": preamble_lines,
        "footer_lines": footer_lines,
        "ragged_rows": ragged_rows,
        "mojibake_repairs": mojibake_repairs,
        "storage_faults": storage_faults,
        "empty_status": empty_status,
    }


def _load_xlsx_matrix(path: Path, sheet: Optional[str]) -> Tuple[str, List[List[str]], List[str]]:
    try:
        import openpyxl  # type: ignore

        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        sheet_names = list(wb.sheetnames)
        chosen = sheet if (sheet and sheet in sheet_names) else sheet_names[0]
        ws = wb[chosen]
        matrix: List[List[str]] = []
        for row in ws.iter_rows(values_only=True):
            matrix.append(["" if v is None else str(v) for v in row])
        wb.close()
        return chosen, matrix, sheet_names
    except ImportError:
        return read_xlsx_sheet_stdlib(path, sheet)


def _is_sqlite_numeric_declared(declared_type: str) -> bool:
    t = str(declared_type or "").upper()
    return any(tok in t for tok in ("INT", "REAL", "FLOA", "DOUB", "NUM", "DEC"))


def list_sqlite_tables(path: Path) -> List[str]:
    """Return all user table names in a SQLite database (read-only)."""
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cur = conn.cursor()
        return [
            str(r[0])
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
    finally:
        conn.close()


def _audit_sqlite_typeof_on_conn(
    cur: sqlite3.Cursor,
    table_name: str,
    schema: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """Run SELECT typeof(col), COUNT(*) across all columns of a SQLite table."""
    q_tbl = table_name.replace('"', '""')
    per_column: Dict[str, Dict[str, Any]] = {}
    mixed_columns: List[str] = []
    numeric_with_text_columns: List[str] = []
    total_text_in_numeric = 0
    total_blob_cells = 0

    for col_info in schema:
        cname = str(col_info["name"])
        q_col = cname.replace('"', '""')
        decl = str(col_info.get("type") or "")
        counts: Dict[str, int] = {}
        for tname, cnt in cur.execute(
            f'SELECT typeof("{q_col}"), COUNT(*) FROM "{q_tbl}" GROUP BY typeof("{q_col}")'
        ).fetchall():
            counts[str(tname)] = int(cnt)

        non_null_types = {k for k, v in counts.items() if k != "null" and v > 0}
        has_num = bool(non_null_types & {"integer", "real"})
        has_text = "text" in non_null_types
        has_blob = "blob" in non_null_types
        is_decl_num = _is_sqlite_numeric_declared(decl)

        mixed_numeric_text = (has_num and has_text) or (is_decl_num and has_text) or has_blob
        if mixed_numeric_text:
            mixed_columns.append(cname)
        if has_text and (has_num or is_decl_num):
            numeric_with_text_columns.append(cname)
            total_text_in_numeric += counts.get("text", 0)
        if has_blob:
            total_blob_cells += counts.get("blob", 0)

        per_column[cname] = {
            "declared_type": decl,
            "storage_classes": counts,
            "has_mixed_storage_classes": mixed_numeric_text,
            "numeric_affinity_with_text": bool(has_text and (has_num or is_decl_num)),
        }

    return {
        "table": table_name,
        "columns": per_column,
        "mixed_columns": mixed_columns,
        "numeric_with_text_columns": numeric_with_text_columns,
        "total_text_in_numeric_cells": total_text_in_numeric,
        "total_blob_cells": total_blob_cells,
    }


def audit_sqlite_table_typeof(path: Path, table_name: Optional[str] = None) -> Dict[str, Any]:
    """Read-only SQLite typeof() storage-class audit for a single table."""
    uri = f"file:{Path(path).as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cur = conn.cursor()
        tables = [
            str(r[0])
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        if not tables:
            return {
                "table": None,
                "columns": {},
                "mixed_columns": [],
                "numeric_with_text_columns": [],
                "total_text_in_numeric_cells": 0,
                "total_blob_cells": 0,
            }
        chosen = table_name if (table_name and table_name in tables) else tables[0]
        q_tbl = chosen.replace('"', '""')
        pragma = cur.execute(f'PRAGMA table_info("{q_tbl}")').fetchall()
        schema = [
            {"cid": r[0], "name": r[1], "type": r[2], "notnull": bool(r[3]), "default": r[4], "pk": bool(r[5])}
            for r in pragma
        ]
        return _audit_sqlite_typeof_on_conn(cur, chosen, schema)
    finally:
        conn.close()


def _load_sqlite_table(
    path: Path, table_name: Optional[str]
) -> Tuple[List[str], List[Dict[str, Any]], Dict[str, Any], List[Dict[str, Any]]]:
    uri = f"file:{path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cur = conn.cursor()
        tables = [
            str(r[0])
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        if not tables:
            return [], [], {"tables_available": [], "table_used": None, "sqlite_typeof_audit": {}}, []
        chosen = table_name if (table_name and table_name in tables) else tables[0]
        q_tbl = chosen.replace('"', '""')
        pragma = cur.execute(f'PRAGMA table_info("{q_tbl}")').fetchall()
        schema = [
            {"cid": r[0], "name": r[1], "type": r[2], "notnull": bool(r[3]), "default": r[4], "pk": bool(r[5])}
            for r in pragma
        ]
        typeof_audit = _audit_sqlite_typeof_on_conn(cur, chosen, schema)
        mixed_num_text_set = set(typeof_audit["numeric_with_text_columns"])
        headers = [c["name"] for c in schema]
        rows: List[Dict[str, Any]] = []
        for idx, rec in enumerate(cur.execute(f'SELECT * FROM "{q_tbl}"').fetchall(), start=1):
            cell_map: Dict[str, str] = {}
            row_faults: List[str] = []
            for h, v in zip(headers, rec):
                if v is None:
                    cell_map[h] = ""
                elif isinstance(v, (bytes, bytearray)):
                    cell_map[h] = f"<BLOB:{len(v)}B>"
                    if "sqlite_blob_cell" not in row_faults:
                        row_faults.append("sqlite_blob_cell")
                else:
                    if isinstance(v, str) and h in mixed_num_text_set:
                        if "sqlite_mixed_storage_class" not in row_faults:
                            row_faults.append("sqlite_mixed_storage_class")
                    cell_map[h] = str(v)
            rows.append(
                {
                    "raw_row_id": idx,
                    "source_line_number": idx,
                    "raw_cells": dict(cell_map),
                    "cells": dict(cell_map),
                    "storage_faults": row_faults,
                    "overflow_cells": [],
                }
            )
        db_faults: List[Dict[str, Any]] = []
        if typeof_audit["mixed_columns"]:
            db_faults.append(
                {
                    "type": "sqlite_mixed_storage_classes",
                    "table": chosen,
                    "mixed_columns": typeof_audit["mixed_columns"],
                    "numeric_with_text_columns": typeof_audit["numeric_with_text_columns"],
                    "total_text_in_numeric_cells": typeof_audit["total_text_in_numeric_cells"],
                    "total_blob_cells": typeof_audit["total_blob_cells"],
                }
            )
        db_meta = {
            "tables_available": tables,
            "table_used": chosen,
            "sqlite_schema": schema,
            "sqlite_typeof_audit": typeof_audit,
        }
        return headers, rows, db_meta, db_faults
    finally:
        conn.close()


def _load_json_table(
    text: str,
    suffix: str,
    repair_mojibake: bool,
    mojibake_repairs: List[Dict[str, Any]],
) -> Tuple[List[str], List[Dict[str, Any]]]:
    records_raw: List[Dict[str, Any]] = []
    if suffix in (".jsonl", ".ndjson"):
        for ln, line in _split_lines_preserving_numbers(text):
            if not line.strip():
                continue
            obj = json.loads(line)
            if isinstance(obj, dict):
                records_raw.append(obj)
    else:
        parsed = json.loads(text)
        if isinstance(parsed, list):
            records_raw = [x for x in parsed if isinstance(x, dict)]
        elif isinstance(parsed, dict):
            for key in ("rows", "data", "records", "items"):
                if isinstance(parsed.get(key), list):
                    records_raw = [x for x in parsed[key] if isinstance(x, dict)]
                    break

    headers: List[str] = []
    seen = set()
    for obj in records_raw:
        for k in obj.keys():
            if k not in seen:
                seen.add(k)
                headers.append(str(k))

    rows: List[Dict[str, Any]] = []
    for idx, obj in enumerate(records_raw, start=1):
        raw_map: Dict[str, str] = {}
        clean_map: Dict[str, str] = {}
        row_faults: List[str] = []
        for h in headers:
            v = obj.get(h, "")
            s = "" if v is None else str(v)
            raw_map[h] = s
            if repair_mojibake and s:
                fixed, reps = repair_mojibake_text(s)
                if reps:
                    row_faults.append("mojibake_repaired")
                    for rep in reps:
                        mojibake_repairs.append({"location": f"row[{idx}].{h}", "raw_row_id": idx, "column": h, **rep})
                clean_map[h] = fixed
            else:
                clean_map[h] = s
        rows.append(
            {
                "raw_row_id": idx,
                "source_line_number": idx,
                "raw_cells": raw_map,
                "cells": clean_map,
                "storage_faults": sorted(set(row_faults)),
                "overflow_cells": [],
            }
        )
    return headers, rows


def read_yaml_or_json(path: Path) -> Any:
    """Read JSON or YAML without requiring PyYAML (uses PyYAML if available, else stdlib fallback)."""
    raw_bytes = path.read_bytes()
    dec = detect_encoding_and_decode(raw_bytes)
    text = dec["text"]
    suffix = path.suffix.lower()
    if suffix == ".json":
        return json.loads(text)
    try:
        import yaml  # type: ignore

        return yaml.safe_load(text)
    except ImportError:
        return _parse_simple_yaml(text)


def _parse_yaml_scalar(val: str) -> Any:
    s = val.strip()
    if not s or s in ("null", "Null", "NULL", "~"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if (s.startswith('"') and s.endswith('"')) or (s.startswith("'") and s.endswith("'")):
        return s[1:-1]
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(p) for p in inner.split(",")]
    if s.startswith("{") and s.endswith("}"):
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return s
    try:
        if "." in s or "e" in s.lower():
            return float(s)
        return int(s)
    except ValueError:
        return s


def _parse_simple_yaml(text: str) -> Any:
    """Minimal indentation-based YAML parser for standard mappings, lists, and scalars."""
    raw_lines: List[Tuple[int, str]] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        raw_lines.append((indent, stripped))

    if not raw_lines:
        return {}

    def parse_block(start: int, min_indent: int) -> Tuple[Any, int]:
        if raw_lines[start][1].startswith("- "):
            arr: List[Any] = []
            i = start
            while i < len(raw_lines):
                ind, content = raw_lines[i]
                if ind < min_indent or not content.startswith("- "):
                    break
                if ind > min_indent:
                    break
                item_str = content[2:].strip()
                if ":" in item_str and not item_str.startswith(("'", '"', "{", "[")):
                    k, _, v = item_str.partition(":")
                    obj: Dict[str, Any] = {k.strip(): _parse_yaml_scalar(v) if v.strip() else None}
                    i += 1
                    if i < len(raw_lines) and raw_lines[i][0] > ind:
                        sub, i = parse_block(i, raw_lines[i][0])
                        if isinstance(sub, dict):
                            obj.update(sub)
                    arr.append(obj)
                elif not item_str:
                    i += 1
                    if i < len(raw_lines) and raw_lines[i][0] > ind:
                        sub, i = parse_block(i, raw_lines[i][0])
                        arr.append(sub)
                    else:
                        arr.append(None)
                else:
                    arr.append(_parse_yaml_scalar(item_str))
                    i += 1
            return arr, i
        else:
            mapping: Dict[str, Any] = {}
            i = start
            while i < len(raw_lines):
                ind, content = raw_lines[i]
                if ind < min_indent:
                    break
                if ind > min_indent:
                    break
                if content.startswith("- "):
                    break
                k, sep, v = content.partition(":")
                if not sep:
                    i += 1
                    continue
                key = k.strip().strip('"').strip("'")
                val_str = v.strip()
                i += 1
                if val_str:
                    mapping[key] = _parse_yaml_scalar(val_str)
                elif i < len(raw_lines) and raw_lines[i][0] > ind:
                    sub, i = parse_block(i, raw_lines[i][0])
                    mapping[key] = sub
                else:
                    mapping[key] = None
            return mapping, i

    result, _ = parse_block(0, raw_lines[0][0])
    return result


def write_csv_utf8(path: Path, headers: Sequence[str], rows: Sequence[Dict[str, Any]]) -> str:
    """Write deterministic UTF-8 (no BOM, LF line endings) CSV and return its SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(list(headers))
    for row in rows:
        writer.writerow(["" if row.get(h) is None else str(row.get(h)) for h in headers])
    payload = buf.getvalue().encode("utf-8")
    path.write_bytes(payload)
    return sha256_bytes(payload)


def write_json_utf8(path: Path, obj: Any) -> str:
    """Write deterministic UTF-8 JSON (no BOM, LF line endings) and return its SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.write_bytes(payload)
    return sha256_bytes(payload)


def write_jsonl_utf8(path: Path, records: Sequence[Dict[str, Any]]) -> str:
    """Write deterministic UTF-8 JSONL (no BOM, LF line endings) and return its SHA-256."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(rec, ensure_ascii=False) for rec in records]
    payload = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    path.write_bytes(payload)
    return sha256_bytes(payload)
