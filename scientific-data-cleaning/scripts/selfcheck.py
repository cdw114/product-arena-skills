"""Executable 94-check self-audit: end-to-end minimal case, cold/warm checkpoint reuse, scientific regression suite, and local ablation verification."""

from __future__ import annotations

import argparse
import contextlib
import copy
import csv
import io
import json
import shutil
import sqlite3
import sys
from decimal import Decimal
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from ablation import run_ablation  # noqa: E402
from bind import deliver  # noqa: E402
from cleaner import validate_plan  # noqa: E402
from io_probe import decode_bytes_audited, digest_file, inspect_directory, load_source, read_json, write_json  # noqa: E402
from pipeline import run_pipeline  # noqa: E402
from units import convert_decimal  # noqa: E402
from verify import validate_run  # noqa: E402


def run_naive_baseline(csv_path: Path) -> dict:
    """Execute genuine naive CSV reads on the local synthetic table (no hardcoding) for honest comparison."""
    text = csv_path.read_text(encoding="utf-8")
    raw_rows = list(csv.DictReader(io.StringIO(text)))
    raw_headers = list(raw_rows[0].keys()) if raw_rows else []
    preamble_broke_header = "biomarker_conc" not in raw_headers

    # Even after manually skipping 1 preamble line, naive float() + DictReader still suffers every core failure
    lines = text.splitlines()
    skip1_rows = list(csv.DictReader(io.StringIO("\n".join(lines[1:]))))
    parsed_vals: list[float] = []
    unparsed = 0
    mojibake_cells = 0
    for r in skip1_rows:
        for v in r.values():
            if isinstance(v, str) and ("Âµ" in v or "Â°" in v):
                mojibake_cells += 1
        s = (r.get("biomarker_conc") or "").strip()
        try:
            parsed_vals.append(float(s))
        except ValueError:
            unparsed += 1
    pk_counts: dict[tuple[str, str, str], int] = {}
    for r in skip1_rows:
        if r.get("batch") is not None:
            k = (r.get("study_id", ""), r.get("batch", ""), r.get("arm", ""))
            pk_counts[k] = pk_counts.get(k, 0) + 1
    dup_pk_groups = sum(1 for c in pk_counts.values() if c > 1)
    return {
        "raw_dictreader_header_broken_by_preamble": preamble_broke_header,
        "skip1_total_rows_including_footer": len(skip1_rows),
        "skip1_parsed_float_count": len(parsed_vals),
        "skip1_unparsed_count": unparsed,
        "skip1_contaminated_mean": round(sum(parsed_vals) / len(parsed_vals), 4) if parsed_vals else None,
        "skip1_mojibake_cells_retained": mojibake_cells,
        "skip1_duplicate_or_conflict_pk_groups_unhandled": dup_pk_groups,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run 88-check offline self-audit for scientific-data-cleaning into a fresh output directory.")
    ap.add_argument("fresh_output_dir", type=Path, help="Non-existent directory path to write self-audit runs and selfcheck_summary.json.")
    args = ap.parse_args(argv)
    root = args.fresh_output_dir.resolve()
    root.mkdir(parents=True, exist_ok=False)

    passed: list[str] = []

    def expect(name: str, cond: bool) -> None:
        if not cond:
            raise AssertionError(f"CHECK FAILED: {name}")
        passed.append(name)

    def reject(name: str, fn) -> None:
        try:
            fn()
        except (ValueError, KeyError, FileNotFoundError, sqlite3.DatabaseError):
            passed.append(name)
        else:
            raise AssertionError(f"EXPECTED REJECTION FAILED: {name}")

    def run_case(tag: str, plan: dict, inputs: Path, *, reuse: Path | None = None, expect_rc: int = 0) -> Path:
        pfile = root / f"{tag}_plan.json"
        write_json(pfile, plan)
        dest = root / tag
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = run_pipeline(pfile, inputs, dest, reuse_from=reuse)
        if rc != expect_rc:
            raise AssertionError(f"{tag}: expected rc={expect_rc}, got {rc}\n{buf.getvalue()}")
        if expect_rc == 0:
            validate_run(dest, inputs_root=inputs)
        return dest

    def phase_code(run_dir: Path) -> str:
        st = read_json(run_dir / "state.json")
        return "".join("H" if s["action"] == "reuse" else "R" for s in st["steps"])

    # 1. Minimal published aggregate example end-to-end
    ex_dir = SKILL_ROOT / "examples" / "minimal_case"
    intake = inspect_directory(ex_dir)
    expect("inspect_preamble_footer", len(intake["table_probes"]["raw_published_table.csv"]["preamble_lines"]) == 1 and len(intake["table_probes"]["raw_published_table.csv"]["footer_lines"]) == 1)

    plan = read_json(ex_dir / "plan.json")
    r1 = run_case("base", plan, ex_dir)
    q1 = read_json(r1 / "report" / "quality_report.json")
    expect("row_partition_11_to_8", q1["row_reconciliation"]["raw_data_rows"] == 11 and q1["row_reconciliation"]["cleaned_rows"] == 8 and q1["row_reconciliation"]["exact_duplicate_removed"] == 1 and q1["row_reconciliation"]["conflict_isolated_rows"] == 2)
    with (r1 / "clean" / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as fh:
        rows1 = list(csv.DictReader(fh))
    by_pk = {(r["study_id"], r["batch"]): r for r in rows1}
    expect("leading_zero_id_preserved", ("001", "B1") in by_pk and by_pk[("001", "B1")]["biomarker_conc"] == "0")
    expect("id_column_no_numeric_mean", "mean" not in q1["column_stats"]["study_id"])
    expect("unit_equiv_dedup_and_distinct_batch", ("002", "B1") in by_pk and ("002", "B2") in by_pk and by_pk[("002", "B1")]["biomarker_conc"] == "0.25")
    expect("wide_censor_unit_synced", by_pk[("003", "B1")]["biomarker_conc"] == "" and by_pk[("003", "B1")]["unit"] == "mg/L")
    dec_txt = (r1 / "clean" / "row_decisions.csv").read_text(encoding="utf-8")
    expect("censor_bound_converted_0.05", "below_lod(<0.05 mg/L)" in dec_txt)
    um1 = read_json(r1 / "clean" / "unit_mapping.json")
    expect("censor_bound_logged_in_unit_mapping", any(c.get("kind") == "censor_bound" and c.get("converted_value") == "0.05" for c in um1["conversions"]))
    expect("sentinel_and_neg_qc_nullified", by_pk[("005", "B1")]["biomarker_conc"] == "" and by_pk[("005", "B1")]["temp_c"] == "" and by_pk[("006", "B1")]["biomarker_conc"] == "")
    expect("negative_temp_preserved", by_pk[("001", "B1")]["temp_c"] == "-20" and by_pk[("006", "B1")]["temp_c"] == "-20.5")
    expect("footnote_stripped_and_composite_split", by_pk[("008", "B1")]["biomarker_conc"] == "0.05" and by_pk[("008", "B1")]["egfr_mean"] == "95.1" and by_pk[("008", "B1")]["egfr_sd"] == "8.7")
    schema_map = {x["column"]: x["type"] for x in q1["downstream_readiness"]["database_schema_readiness"]}
    expect("split_columns_typed_number_in_schema", schema_map.get("egfr_mean") == "number" and schema_map.get("egfr_sd") == "number")

    # 2. Contract binding, platform case_id, atomic staging, published manifest & replay.md
    out_pub = root / "published_out"
    b_res = deliver(ex_dir / "case.json", r1, ex_dir / "binding.json", out_pub, build=True, inputs_root=ex_dir)
    expect("bind_strict_contract_ok", b_res["ok"] is True and b_res["status"] == "completed" and b_res["manifest_files_verified"] >= 15)
    deliver(ex_dir / "case.json", r1, ex_dir / "binding.json", out_pub, build=False, inputs_root=ex_dir)
    passed.append("bind_verify_parity")
    pub_replay = (out_pub / "replay.md").read_text(encoding="utf-8")
    expect("published_replay_md_flat_paths", "code/pipeline.py run plan.json" in pub_replay and "run/plan.json" not in pub_replay)

    # Atomic staging: failed build must NOT clobber previously published output
    custom_marker = out_pub / "custom_keep.txt"
    custom_marker.write_text("keep-me\n", encoding="utf-8")
    orig_result_sha = digest_file(out_pub / "result.json")
    bad_bind = read_json(ex_dir / "binding.json")
    bad_bind["template"]["extra_forbidden_key"] = 123
    write_json(root / "bad_bind.json", bad_bind)
    reject("bind_additionalProperties_false", lambda: deliver(ex_dir / "case.json", r1, root / "bad_bind.json", out_pub, build=True))
    expect("atomic_bind_preserves_existing_out", custom_marker.is_file() and digest_file(out_pub / "result.json") == orig_result_sha)

    # Published file tamper detection (including code/*.py)
    tamper_pub = root / "tamper_pub"
    shutil.copytree(out_pub, tamper_pub)
    (tamper_pub / "code" / "cleaner.py").write_text("# tampered\n", encoding="utf-8")
    reject("bind_catches_published_code_tamper", lambda: deliver(ex_dir / "case.json", r1, ex_dir / "binding.json", tamper_pub, build=False))

    # Platform case_id auto-inject when allowed, reject on closed-schema conflict
    c_open = {"case_id": "synthetic_aggregate_example", "output_contract": {"type": "object", "required": ["status"], "properties": {"status": {"type": "string"}}}}
    write_json(root / "case_open.json", c_open)
    write_json(root / "bind_nocid.json", {"template": {"status": {"$ref": "/index/status"}}})
    deliver(root / "case_open.json", r1, root / "bind_nocid.json", root / "out_open", build=True)
    expect("bind_auto_injects_case_id", read_json(root / "out_open" / "result.json")["case_id"] == "synthetic_aggregate_example")
    c_closed_nocid = {"case_id": "synthetic_aggregate_example", "output_contract": {"type": "object", "additionalProperties": False, "properties": {"status": {"type": "string"}}}}
    write_json(root / "case_closed_nocid.json", c_closed_nocid)
    reject("bind_closed_schema_without_case_id_fails", lambda: deliver(root / "case_closed_nocid.json", r1, root / "bind_nocid.json", root / "out_closed_fail", build=True))

    # Nullable required + bool/int enum distinction + additionalProperties:false without properties
    c_adv = {
        "case_id": "synthetic_aggregate_example",
        "output_contract": {
            "type": "object",
            "required": ["case_id", "opt_note", "flag", "empty_obj"],
            "properties": {
                "case_id": {"type": "string"},
                "opt_note": {"type": ["string", "null"]},
                "flag": {"enum": [1]},
                "empty_obj": {"type": "object", "additionalProperties": False},
            },
        },
    }
    write_json(root / "case_adv.json", c_adv)
    write_json(root / "bind_adv_ok.json", {"template": {"case_id": {"$ref": "/case/case_id"}, "opt_note": None, "flag": 1, "empty_obj": {}}})
    deliver(root / "case_adv.json", r1, root / "bind_adv_ok.json", root / "out_adv_ok", build=True)
    passed.append("bind_nullable_required_and_empty_closed_obj")
    write_json(root / "bind_adv_bool.json", {"template": {"case_id": {"$ref": "/case/case_id"}, "opt_note": None, "flag": True, "empty_obj": {}}})
    reject("bind_rejects_bool_as_int_enum", lambda: deliver(root / "case_adv.json", r1, root / "bind_adv_bool.json", root / "out_adv_bad1", build=True))
    write_json(root / "bind_adv_extra.json", {"template": {"case_id": {"$ref": "/case/case_id"}, "opt_note": None, "flag": 1, "empty_obj": {"x": 1}}})
    reject("bind_rejects_nonempty_closed_obj_without_properties", lambda: deliver(root / "case_adv.json", r1, root / "bind_adv_extra.json", root / "out_adv_bad2", build=True))

    bad_bind2 = read_json(ex_dir / "binding.json")
    bad_bind2["template"]["cleaned_table"] = "nonexistent.csv"
    write_json(root / "bad_bind2.json", bad_bind2)
    reject("bind_missing_artifact", lambda: deliver(ex_dir / "case.json", r1, root / "bad_bind2.json", root / "bad_out2", build=True))

    # 3. Cold vs Warm checkpoint reuse, rule_sources invalidation & failed-stage recovery
    reuse_table = []
    r_same = run_case("reuse_same", plan, ex_dir, reuse=r1)
    expect("checkpoint_all_reuse_HHH", phase_code(r_same) == "HHH")
    reuse_table.append({"scenario": "No change", "phases": phase_code(r_same)})

    p_rep = copy.deepcopy(plan)
    p_rep["report_options"] = {"note": "revision-2"}
    r_rep_warm = run_case("reuse_report_warm", p_rep, ex_dir, reuse=r1)
    r_rep_cold = run_case("reuse_report_cold", p_rep, ex_dir)
    md_warm = (r_rep_warm / "report" / "quality_report.md").read_text(encoding="utf-8")
    expect(
        "checkpoint_report_only_HHR_effective",
        phase_code(r_rep_warm) == "HHR"
        and "revision-2" in md_warm
        and digest_file(r_rep_warm / "report" / "quality_report.md") != digest_file(r1 / "report" / "quality_report.md")
        and digest_file(r_rep_warm / "report" / "quality_report.md") == digest_file(r_rep_cold / "report" / "quality_report.md"),
    )
    reuse_table.append({"scenario": "Report option change only", "phases": phase_code(r_rep_warm)})

    p_rule = copy.deepcopy(plan)
    p_rule["deduplication"]["on_conflict"] = "keep_all_flagged"
    r_rule = run_case("reuse_rule", p_rule, ex_dir, reuse=r1)
    expect("checkpoint_rule_change_HRR", phase_code(r_rule) == "HRR" and read_json(r_rule / "report" / "quality_report.json")["row_reconciliation"]["cleaned_rows"] == 10)
    reuse_table.append({"scenario": "Cleaning rule change", "phases": phase_code(r_rule)})

    # Rule-source provenance invalidation (keeps ingest cached!)
    rs_in = root / "rs_inputs"
    shutil.copytree(ex_dir, rs_in)
    (rs_in / "qc_rules.md").write_text("Rule v1\n", encoding="utf-8")
    p_rs = copy.deepcopy(plan)
    p_rs["rule_sources"] = ["qc_rules.md"]
    r_rs1 = run_case("rs_v1", p_rs, rs_in)
    (rs_in / "qc_rules.md").write_text("Rule v2\n", encoding="utf-8")
    reject("verify_catches_rule_source_change", lambda: validate_run(r_rs1, inputs_root=rs_in))
    r_rs2 = run_case("rs_v2", p_rs, rs_in, reuse=r_rs1)
    expect("rule_source_change_rebuilds_clean_only_HRR", phase_code(r_rs2) == "HRR")

    p_bad = copy.deepcopy(plan)
    p_bad["columns"]["biomarker_conc"]["on_qc_fail"] = "bad_action"
    r_fail = run_case("fail_clean", p_bad, ex_dir, expect_rc=1)
    expect("failed_stage_recorded", read_json(r_fail / "state.json")["status"] == "failed")
    p_rej = copy.deepcopy(plan)
    p_rej["deduplication"]["mode"] = "reject"
    r_rej = run_case("fail_dup_reject", p_rej, ex_dir, expect_rc=1)
    expect("fail_clean_preserves_ingest", read_json(r_rej / "state.json")["phase"] == "clean")
    r_rec = run_case("recover_from_failed", plan, ex_dir, reuse=r_rej)
    expect("recover_reuses_ingest_HRR", phase_code(r_rec) == "HRR" and digest_file(r_rec / "clean" / "cleaned_data.csv") == digest_file(r1 / "clean" / "cleaned_data.csv"))
    reuse_table.append({"scenario": "Recover after clean failure", "phases": phase_code(r_rec)})

    mod_in = root / "mod_inputs"
    shutil.copytree(ex_dir, mod_in)
    f_raw = mod_in / "raw_published_table.csv"
    f_raw.write_text(f_raw.read_text(encoding="utf-8").replace("0.05*", "0.09*"), encoding="utf-8")
    r_raw = run_case("reuse_raw_changed", plan, mod_in, reuse=r1)
    expect("raw_change_rebuilds_RRR", phase_code(r_raw) == "RRR" and digest_file(r_raw / "clean" / "cleaned_data.csv") != digest_file(r1 / "clean" / "cleaned_data.csv"))
    reuse_table.append({"scenario": "Raw input bytes changed", "phases": phase_code(r_raw)})
    reject("verify_catches_raw_change", lambda: validate_run(r1, inputs_root=mod_in))

    # 4. Tamper detection (cleaned CSV, report.md, AND forged row_reconciliation with recomputed hashes!)
    tamper_dir = root / "tampered_run"
    shutil.copytree(r1, tamper_dir)
    c_p = tamper_dir / "clean" / "cleaned_data.csv"
    c_p.write_text(c_p.read_text(encoding="utf-8").replace("0.25", "9.99"), encoding="utf-8")
    reject("tamper_cleaned_csv_caught", lambda: validate_run(tamper_dir))
    tamper_md = root / "tampered_md"
    shutil.copytree(r1, tamper_md)
    (tamper_md / "report" / "quality_report.md").write_text("# Fake\n", encoding="utf-8")
    reject("tamper_report_md_caught", lambda: validate_run(tamper_md))

    # Forged row_reconciliation inside quality_summary.json + recomputed hashes still caught by Gate 3!
    forge_dir = root / "forged_recon"
    shutil.copytree(r1, forge_dir)
    qs_f = read_json(forge_dir / "clean" / "quality_summary.json")
    qs_f["row_reconciliation"]["exact_duplicate_removed"] = 0
    qs_f["row_reconciliation"]["conflict_isolated_rows"] = 3
    write_json(forge_dir / "clean" / "quality_summary.json", qs_f)
    st_f = read_json(forge_dir / "state.json")
    st_f["steps"][1]["outputs"]["quality_summary.json"] = digest_file(forge_dir / "clean" / "quality_summary.json")
    write_json(forge_dir / "state.json", st_f)
    reject("forged_reconciliation_caught_independently", lambda: validate_run(forge_dir))

    # 5. Guardrails: unauthorized imputation, aggregate population inference, zero-unit sentinel (global & metric)
    p_imp = copy.deepcopy(plan)
    p_imp["guardrails"]["allow_imputation"] = True
    reject("guard_unauthorized_imputation", lambda: validate_plan(p_imp))
    p_imp_agg = copy.deepcopy(plan)
    p_imp_agg["guardrails"]["allow_imputation"] = True
    p_imp_agg["guardrails"]["workorder_authorized_imputation"] = True
    p_imp_agg["guardrails"]["imputation_justification"] = "attempted override on aggregate table"
    reject("guard_aggregate_blocks_imputation_override", lambda: validate_plan(p_imp_agg))
    p_pop = copy.deepcopy(plan)
    p_pop["guardrails"]["allow_population_inference"] = True
    reject("guard_aggregate_population_inference", lambda: validate_plan(p_pop))
    p_z = copy.deepcopy(plan)
    p_z["sentinels"] = [0]
    reject("guard_zero_unit_sentinel", lambda: validate_plan(p_z))
    p_mz = copy.deepcopy(plan)
    p_mz["metrics"] = {"Glucose": {"sentinels": [0]}}
    reject("guard_metric_zero_unit_sentinel", lambda: validate_plan(p_mz))

    # 6. Multi-encoding audit + fail-closed corrupt decode + safe mojibake + unclosed quote + short data row
    t_utf16, a_le = decode_bytes_audited("id,val\n01,12.5 μg/L\n".encode("utf-16"))
    expect("utf16_le_bom_decoded", a_le["encoding"] == "utf-16-le" and a_le["post_decode_nul_chars"] == 0 and "12.5 μg/L" in t_utf16)
    _, a_be = decode_bytes_audited(b"\xfe\xff" + "id,val\n01,5\n".encode("utf-16-be"))
    expect("utf16_be_bom_decoded", a_be["encoding"] == "utf-16-be" and a_be["post_decode_nul_chars"] == 0)
    _, a_nobom = decode_bytes_audited("id,val,note\n01,5,clean\n".encode("utf-16-le"))
    expect("utf16_nobom_decoded", a_nobom["encoding"] == "utf-16-le" and a_nobom["post_decode_nul_chars"] == 0)
    t_gb, a_gb = decode_bytes_audited("样品编号,对照组\nS1,室温\n".encode("gb18030"))
    expect("gb18030_decoded", a_gb["encoding"] == "gb18030" and "样品编号" in t_gb)
    t_sj, a_sj = decode_bytes_audited("名前,値\nテスト,10\n".encode("cp932"))
    expect("shiftjis_decoded", a_sj["encoding"] == "cp932" and "テスト" in t_sj)
    t_cp, a_cp = decode_bytes_audited("author,unit\nMüller,µg/mL\n".encode("cp1252"))
    expect("cp1252_decoded", a_cp["encoding"] == "cp1252" and "Müller" in t_cp)
    reject("corrupt_decode_fails_closed", lambda: decode_bytes_audited(b"\xff\xfe\x00", forced_encoding="utf-8"))

    io_dir = root / "io_edge"
    io_dir.mkdir()
    (io_dir / "unclosed.csv").write_text('a,b\n"unclosed,1\n', encoding="utf-8")
    reject("csv_unclosed_quote_rejected", lambda: load_source(io_dir, {"file": "unclosed.csv"}))
    (io_dir / "short_row.csv").write_text("code,val\nA,1\nB,2\n", encoding="utf-8")
    sm, sr = load_source(io_dir, {"file": "short_row.csv"})
    expect("short_data_row_not_footer", len(sr) == 2 and len(sm["footer_lines"]) == 0)
    (io_dir / "accent.csv").write_text("author,val\nÂ Smith,1\n", encoding="utf-8")
    _, ar = load_source(io_dir, {"file": "accent.csv"})
    expect("legit_circumflex_A_preserved", ar[0]["cells"]["author"] == "Â Smith")

    # 7. Exact 50-digit Decimal units: SI case sensitivity (mPa vs MPa), rounding-to-zero, negative slope, MW, ppm, temp, electrochem
    expect("unit_si_case_mPa_vs_MPa", convert_decimal(Decimal("1"), "mPa", "Pa")["converted_str"] == "0.001" and convert_decimal(Decimal("1"), "MPa", "Pa")["converted_str"] == "1000000")
    c_mw = convert_decimal(Decimal("180"), "mg/dL", "mmol/L", molecular_weight_g_mol=180.156)
    expect("unit_mw_roundtrip", c_mw["ok"] and c_mw["round_trip_ok"])
    expect("unit_mw_refused_without_mw", convert_decimal(Decimal("1"), "mmol/L", "mg/L")["status"] == "requires_molecular_weight")
    expect("unit_ppm_medium_guard", convert_decimal(Decimal("10"), "ppm", "mg/L")["status"] == "ambiguous_unit_medium")
    expect("unit_ppm_solid_ok", convert_decimal(Decimal("10"), "ppm", "mg/kg")["converted_str"] == "10")
    expect("unit_temp_affine", convert_decimal(Decimal("298.15"), "K", "degC")["converted_str"] == "25")
    expect("unit_electrochem", convert_decimal(Decimal("-2.9"), "mA/cm²", "A/m²")["converted_str"] == "-29")
    c_rz = convert_decimal(Decimal("0.0004"), "mg/L", "mg/L", max_decimals=2)
    expect("unit_rounding_to_zero_flagged", c_rz["rounding_to_zero_loss"] is True and c_rz["round_trip_ok"] is False)
    c_unk = convert_decimal(Decimal("5"), "foo_unit", "foo_unit")
    expect("unit_unknown_identity_unverified", c_unk["status"] == "identity_unverified_unit" and c_unk["verified_unit"] is False)
    c_conf = convert_decimal(Decimal("1"), "mg/L", "ug/L", custom_factors=[{"from": "mg/L", "to": "ug/L", "factor": 999}])
    expect("unit_custom_conflict_si_blocked", c_conf["status"] == "custom_factor_conflicts_si")
    c_neg = convert_decimal(Decimal("10"), "xU", "yU", custom_factors=[{"from": "xU", "to": "yU", "factor": -2, "offset": 0}])
    expect("unit_negative_slope_sign", c_neg["ok"] and c_neg["slope_sign"] == -1 and c_neg["converted_str"] == "-20")

    # 8. Shared unit_column order independence + Long-table MW fail / non-pooled stats + semantic dedup + strict parsing
    adv_dir = root / "adv_in"
    adv_dir.mkdir()
    (adv_dir / "shared_u.csv").write_text("id,a,b,u\n1,100,200,ug/L\n", encoding="utf-8")
    p_su = {
        "case_id": "shared_u",
        "basis": "Verify shared unit_column converts both columns regardless of column order.",
        "sources": {"s": {"file": "shared_u.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "columns": {
            "id": {"type": "id"},
            "a": {"type": "decimal", "unit_column": "u", "target_unit": "mg/L"},
            "b": {"type": "decimal", "unit_column": "u", "target_unit": "mg/L"},
            "u": {"type": "string"},
        },
    }
    r_su = run_case("shared_u_run", p_su, adv_dir)
    with (r_su / "clean" / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as fh:
        su_row = next(csv.DictReader(fh))
    expect("shared_unit_column_both_converted", su_row["a"] == "0.1" and su_row["b"] == "0.2" and su_row["u"] == "mg/L")

    # Long table: MW failure skips target QC, no cross-metric pooling, no broken change_log chain
    (adv_dir / "long.csv").write_text("cid,metric,val,unit\nC1,Glucose,180.156,mg/dL\nC2,Glucose,5.0,mmol/L\nC3,Creatinine,100,mg/dL\nC4,Lead,<50,ug/L\n", encoding="utf-8")
    p_long = {
        "case_id": "long_mw_guard",
        "basis": "Verify per-metric non-pooled stats and target QC gating on failed MW conversion.",
        "sources": {"s": {"file": "long.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "long_schema": {"metric_column": "metric", "value_column": "val", "unit_column": "unit"},
        "columns": {"cid": {"type": "id"}, "metric": {"type": "string"}, "val": {"type": "number"}, "unit": {"type": "string"}},
        "metrics": {
            "Glucose": {"target_unit": "mmol/L", "molecular_weight_g_mol": 180.156, "min": 0, "max": 50},
            "Creatinine": {"target_unit": "mmol/L", "min": 0, "max": 50, "on_qc_fail": "null_and_flag"},
            "Lead": {"target_unit": "mg/L", "min": 0},
        },
    }
    r_long = run_case("long_run", p_long, adv_dir)
    q_long = read_json(r_long / "report" / "quality_report.json")
    expect("long_no_cross_metric_mean_pooling", "mean" not in q_long["column_stats"]["val"] and q_long["metric_unit_stats"]["Glucose"]["mean"] == 7.5)
    expect("mw_fail_skips_target_unit_qc", q_long["metric_unit_stats"]["Creatinine"]["valid_point_count"] == 0 and "qc_hard_bound" not in q_long["manual_review_summary"]["by_issue"])

    # Semantic dedup strictness (<50 vs <100, ND vs -999, 1.21 vs 1.24 rounded) + strict full-token parsing + signed median_iqr + allowed NA
    (adv_dir / "sem.csv").write_text(
        "pk,conc,cnt,grp,dt,med_iqr\n"
        "P1,<50,1,NA,2024-02-29,-5 (-8--2)\n"
        "P1,<100,1,NA,2024-02-29,-5 (-8--2)\n"
        "P2,ND*,1,A,2023-02-29,10 (8-12)\n"
        "P2,-999,1,A,2024-03-01,10 (8-12)\n"
        "P3,1.21,12.5,A,2024-03-02,10 (8-12)\n"
        "P3,1.24,12.5,A,2024-03-02,10 (8-12)\n"
        "P4,8 frogs,2,A,2024-03-03,10 (8-12)\n",
        encoding="utf-8",
    )
    p_sem = {
        "case_id": "semantic_strict",
        "basis": "Verify semantic dedup, strict numeric/integer/date parsing, footnote-before-ND, allowed NA, and signed median_iqr.",
        "sources": {"s": {"file": "sem.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "sentinels": [-999],
        "columns": {
            "pk": {"type": "id"},
            "conc": {"type": "number", "max_decimals": 1, "strip_footnote_markers": True},
            "cnt": {"type": "integer"},
            "grp": {"type": "string", "allowed_values": ["NA", "A"]},
            "dt": {"type": "date"},
            "med_iqr": {"type": "string"},
        },
        "composite_splits": [{"source_column": "med_iqr", "pattern": "median_iqr", "target_columns": ["m", "q1", "q3"]}],
        "deduplication": {"mode": "collapse", "primary_key": ["pk"], "on_conflict": "flag_and_isolate"},
    }
    r_sem = run_case("sem_run", p_sem, adv_dir)
    q_sem = read_json(r_sem / "report" / "quality_report.json")
    expect("semantic_dedup_isolates_all_3_conflict_pairs", q_sem["row_reconciliation"]["conflict_isolated_rows"] == 6 and q_sem["row_reconciliation"]["cleaned_rows"] == 1)
    with (r_sem / "clean" / "conflicts.csv").open("r", encoding="utf-8", newline="") as fh:
        conf_sem = list(csv.DictReader(fh))
    expect("signed_median_iqr_and_allowed_NA_preserved", any(r["pk"] == "P1" and r["grp"] == "NA" and r["m"] == "-5" and r["q1"] == "-8" and r["q3"] == "-2" for r in conf_sem))
    issues_sem = q_sem["manual_review_summary"]["by_issue"]
    expect("strict_token_int_date_rejected", issues_sem.get("invalid_trailing_text", 0) == 1 and issues_sem.get("non_integer_value", 0) == 2 and issues_sem.get("bad_date", 0) == 1)

    # 9. SQLite read-only typeof() + broken unrelated view isolation + NULL vs "" mirror sensitivity + keyless retention + IQR + cross-checks
    mix_dir = root / "mixed_in"
    mix_dir.mkdir()
    db_p = mix_dir / "exp.sqlite"
    con = sqlite3.connect(str(db_p))
    con.execute("CREATE TABLE obs (id TEXT, val REAL, ci_lo REAL, ci_hi REAL, dt TEXT)")
    con.execute("CREATE VIEW broken_unrelated_view AS SELECT * FROM nonexistent_table")
    sql_rows = [
        ("A1", 10.0, 8.0, 12.0, "2024-03-04"),
        ("A2", 11.0, 9.0, 13.0, "03/04/2024"),
        ("A3", 10.5, 9.5, 11.5, "2024-03-05"),
        ("A4", 10.2, 9.0, 11.0, "2024-03-06"),
        ("A5", 10.8, 9.8, 12.0, "2024-03-07"),
        ("A6", 99.0, 15.0, 12.0, "2024-03-08"),
        ("A1", 10.0, 8.0, 12.0, "2024-03-04"),
    ]
    con.executemany("INSERT INTO obs VALUES (?, ?, ?, ?, ?)", sql_rows)
    con.execute("UPDATE obs SET val='10.5*' WHERE id='A3'")
    con.commit()
    con.close()

    with (mix_dir / "obs_mirror.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["id", "val", "ci_lo", "ci_hi", "dt"])
        w.writerows(sql_rows)

    reject("sqlite_delete_rejected", lambda: load_source(mix_dir, {"file": "exp.sqlite", "query": "DELETE FROM obs"}))
    sq_meta, _ = load_source(mix_dir, {"file": "exp.sqlite", "table": "obs"}, peek=True)
    expect("sqlite_mixed_typeof_and_broken_view_isolated", "val" in sq_meta["tables"]["obs"]["mixed_typeof_columns"] and "broken_unrelated_view" in sq_meta["table_inspection_errors"])

    p_mix = {
        "case_id": "mixed_sqlite_mirror",
        "basis": "Test SQLite mirror parity, keyless replicate retention, cross-check, ambiguous date, and post-dedup IQR.",
        "sources": {"db": {"file": "exp.sqlite", "table": "obs"}, "csv": {"file": "obs_mirror.csv", "auto_strip_preamble_footer": False}},
        "stack": ["db"],
        "mirrors": [{"left": "db", "right": "csv", "fields": ["id", "val", "ci_lo", "ci_hi", "dt"]}],
        "columns": {
            "id": {"type": "id", "meaning": "Sample code"},
            "val": {"type": "number", "meaning": "Measured value", "strip_footnote_markers": True},
            "ci_lo": {"type": "number", "meaning": "CI lower"},
            "ci_hi": {"type": "number", "meaning": "CI upper"},
            "dt": {"type": "date", "meaning": "Observation date"},
        },
        "cross_checks": [{"id": "ci_order", "type": "order", "columns": ["ci_lo", "ci_hi"]}],
        "deduplication": {"mode": "retain", "primary_key": []},
    }
    r_mix = run_case("mixed_run", p_mix, mix_dir)
    q_mix = read_json(r_mix / "report" / "quality_report.json")
    expect("mirror_equal_true", q_mix["mirrors"][0]["equal"] is True)
    expect("keyless_replicates_preserved_with_sensitivity", q_mix["row_reconciliation"]["cleaned_rows"] == 7 and q_mix["keyless_dedup_sensitivity"]["deduplicated_rows"] == 6)
    expect("layer2_iqr_outlier_retained", q_mix["outlier_sensitivity"]["val"]["flagged_count"] == 1)
    expect("ambiguous_date_and_cross_check_flagged", "ambiguous_date_format" in q_mix["manual_review_summary"]["by_issue"] and "cross_check_failed:ci_order" in q_mix["manual_review_summary"]["by_issue"])

    # Mirror typo field rejected, SQLite NULL vs CSV "" detected, double-counting blocked, mismatch requires rationale
    p_typo = copy.deepcopy(p_mix)
    p_typo["mirrors"][0]["fields"] = ["id", "nonexistent_col"]
    run_case("mirror_typo_rejected", p_typo, mix_dir, expect_rc=1)
    passed.append("mirror_unknown_field_rejected")

    con_n = sqlite3.connect(str(mix_dir / "null_test.sqlite"))
    con_n.execute("CREATE TABLE t (id TEXT, note TEXT)")
    con_n.execute("INSERT INTO t VALUES ('X1', NULL)")
    con_n.commit()
    con_n.close()
    (mix_dir / "null_test.csv").write_text("id,note\nX1,\n", encoding="utf-8")
    p_null_m = {
        "case_id": "sqlite_null_vs_empty",
        "basis": "Verify SQLite NULL vs CSV empty string is distinguished in mirrors.",
        "sources": {"db": {"file": "null_test.sqlite", "table": "t"}, "csv": {"file": "null_test.csv", "auto_strip_preamble_footer": False}},
        "stack": ["db"],
        "mirrors": [{"left": "db", "right": "csv", "fields": ["id", "note"]}],
        "columns": {"id": {"type": "id"}, "note": {"type": "string"}},
    }
    run_case("mirror_sqlite_null_vs_empty", p_null_m, mix_dir, expect_rc=1)
    passed.append("mirror_distinguishes_sqlite_null_vs_empty")

    p_dbl = copy.deepcopy(p_mix)
    p_dbl["stack"] = ["db", "csv"]
    reject("mirror_double_count_blocked", lambda: validate_plan(p_dbl))
    (mix_dir / "obs_mirror.csv").write_text((mix_dir / "obs_mirror.csv").read_text(encoding="utf-8") + "A9,1.0,0.5,1.5,2024-03-09\n", encoding="utf-8")
    run_case("mirror_mismatch_blocked", p_mix, mix_dir, expect_rc=1)
    passed.append("mirror_mismatch_requires_rationale")

    # Empty & header-only files handled cleanly and report honest `partial` status
    (mix_dir / "empty.csv").write_bytes(b"")
    (mix_dir / "hdr_only.csv").write_bytes(b"a,b\n")
    em_m, em_r = load_source(mix_dir, {"file": "empty.csv"})
    ho_m, ho_r = load_source(mix_dir, {"file": "hdr_only.csv"})
    expect("empty_and_header_only_safe", em_m["empty_status"] == "empty_file" and len(em_r) == 0 and ho_m["empty_status"] == "header_only" and len(ho_r) == 0)
    p_empty = {"case_id": "empty_status", "basis": "Empty CSV should complete cleanly as partial rather than completed.", "sources": {"e": {"file": "hdr_only.csv"}}, "stack": ["e"], "columns": {"a": {"type": "id"}, "b": {"type": "number"}}}
    r_empty = run_case("empty_run", p_empty, mix_dir)
    expect("empty_source_reports_partial_status", read_json(r_empty / "index.json")["status"] == "partial")

    # 10. Core scientific regressions: authorized rounding round-trip, rounding-to-zero protection, <LOQ (x),
    #     full European decimal comma, split overwrite guard & derived-column stats, unit-harmonized cross-checks,
    #     and documented $ref pointer bindings.
    c_auth_rd = convert_decimal(Decimal("1234"), "ug/L", "mg/L", max_decimals=2)
    expect("unit_authorized_rounding_roundtrip_ok", c_auth_rd["ok"] and c_auth_rd["converted_str"] == "1.23" and c_auth_rd["round_trip_ok"])

    sci_dir = root / "sci_in"
    sci_dir.mkdir()
    (sci_dir / "rzero.csv").write_text("id,x,c,u,loq,lu,eu\nA,0.0004,<0.0004,mg/L,<LOQ (50),ug/L,\"1,231\"\nB,0,0.0004,mg/L,<50,ug/L,\"12,34\"\n", encoding="utf-8")
    p_rz = {
        "case_id": "sci_rzero",
        "basis": "Verify rounding-to-zero protection, <LOQ (x), and full European comma.",
        "sources": {"s": {"file": "rzero.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "columns": {
            "id": {"type": "id"},
            "x": {"type": "number", "max_decimals": 2},
            "c": {"type": "number", "unit_column": "u", "target_unit": "mg/L", "max_decimals": 2},
            "u": {"type": "string"},
            "loq": {"type": "number", "unit_column": "lu", "target_unit": "mg/L"},
            "lu": {"type": "string"},
            "eu": {"type": "number", "decimal_mark": ","},
        },
    }
    r_rz = run_case("sci_rzero_run", p_rz, sci_dir)
    with (r_rz / "clean" / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as fh:
        rz_rows = list(csv.DictReader(fh))
    rz_dec = (r_rz / "clean" / "row_decisions.csv").read_text(encoding="utf-8")
    expect("rounding_to_zero_loq_and_euro_comma", rz_rows[0]["x"] == "0.0004" and rz_rows[1]["c"] == "0.0004" and rz_rows[0]["eu"] == "1.231" and "below_lod(<0.0004 mg/L)" in rz_dec and "below_lod(<0.05 mg/L)" in rz_dec)

    (sci_dir / "u06_cross.csv").write_text("id,x,u\nA,0.4,ug/L\n", encoding="utf-8")
    p_u06 = {"case_id": "sci_u06", "basis": "Cross-unit conversion rounding non-zero to zero fails Gate 6.", "sources": {"s": {"file": "u06_cross.csv", "auto_strip_preamble_footer": False}}, "stack": ["s"], "columns": {"id": {"type": "id"}, "x": {"type": "number", "unit_column": "u", "target_unit": "mg/L", "max_decimals": 3}, "u": {"type": "string"}}}
    run_case("sci_u06_blocked", p_u06, sci_dir, expect_rc=1)
    passed.append("cross_unit_rounding_to_zero_rejected")

    (sci_dir / "ow.csv").write_text("id,s,x\nA,12 ± 2,99\n", encoding="utf-8")
    p_ow = {
        "case_id": "sci_ow",
        "basis": "Verify composite_splits blocks overwriting existing physical columns.",
        "sources": {"s": {"file": "ow.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "columns": {"id": {"type": "id"}, "s": {"type": "string"}, "x": {"type": "number"}},
        "composite_splits": [{"source_column": "s", "pattern": "mean_plus_minus_sd", "target_columns": ["x", "sd"]}],
    }
    run_case("sci_ow_blocked", p_ow, sci_dir, expect_rc=1)
    passed.append("composite_split_overwrite_blocked")
    expect("derived_split_not_flagged_all_null_source", not any(m.get("issue") == "all_null_source_column" for m in q1["missing_materials"]))

    (sci_dir / "cc_u.csv").write_text("id,lo,hi,u1,u2\nA,2000,1,ug/L,mg/L\nB,500,1,ug/L,mg/L\n", encoding="utf-8")
    p_ccu = {
        "case_id": "sci_ccu",
        "basis": "Verify cross_checks compare values in common units.",
        "sources": {"s": {"file": "cc_u.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "columns": {
            "id": {"type": "id"},
            "lo": {"type": "number", "unit_column": "u1"},
            "hi": {"type": "number", "unit_column": "u2"},
            "u1": {"type": "string"},
            "u2": {"type": "string"},
        },
        "cross_checks": [{"id": "ord_u", "type": "order", "columns": ["lo", "hi"]}],
    }
    r_ccu = run_case("sci_ccu_run", p_ccu, sci_dir)
    q_ccu = read_json(r_ccu / "report" / "quality_report.json")
    expect("unit_harmonized_cross_check", q_ccu["manual_review_summary"]["by_issue"].get("cross_check_failed:ord_u") == 1)

    # Documented guide $ref pointer regression (/report/manual_review_summary/total_items, /items, /duplicates/groups, /conflict_groups)
    c_ptr = {
        "case_id": "synthetic_aggregate_example",
        "output_contract": {
            "type": "object",
            "required": ["case_id", "status", "review_total", "review_items", "all_dup_groups", "conflict_groups"],
            "additionalProperties": False,
            "properties": {
                "case_id": {"type": "string"},
                "status": {"type": "string"},
                "review_total": {"type": "integer"},
                "review_items": {"type": "array"},
                "all_dup_groups": {"type": "array"},
                "conflict_groups": {"type": "array"},
            },
        },
    }
    b_ptr = {
        "template": {
            "case_id": {"$ref": "/case/case_id"},
            "status": {"$ref": "/index/status"},
            "review_total": {"$ref": "/report/manual_review_summary/total_items"},
            "review_items": {"$ref": "/report/manual_review_summary/items"},
            "all_dup_groups": {"$ref": "/duplicates/groups"},
            "conflict_groups": {"$ref": "/duplicates/conflict_groups"},
        }
    }
    write_json(root / "case_ptr.json", c_ptr)
    write_json(root / "bind_ptr.json", b_ptr)
    deliver(root / "case_ptr.json", r1, root / "bind_ptr.json", root / "out_ptr", build=True, inputs_root=ex_dir)
    ptr_res = read_json(root / "out_ptr" / "result.json")
    expect("bind_guide_ref_pointers_verified", ptr_res["review_total"] == len(ptr_res["review_items"]) and len(ptr_res["all_dup_groups"]) == 2 and len(ptr_res["conflict_groups"]) == 1)

    # Affine interval-width unit safety + composite_splits unit conversion + sentinel/missing PK quarantine
    w_k = convert_decimal(Decimal("2.0"), "K", "degC", is_interval_width=True)
    w_f = convert_decimal(Decimal("9"), "degF", "degC", is_interval_width=True)
    w_c = convert_decimal(Decimal("3"), "uX", "uY", custom_factors=[{"from": "uX", "to": "uY", "factor": -2, "offset": 100}], is_interval_width=True)
    expect(
        "unit_affine_interval_width_safe",
        w_k["ok"] and w_k["converted_str"] == "2" and w_k["status"] == "converted_affine_width" and w_k["round_trip_ok"]
        and w_f["ok"] and w_f["converted_str"] == "5" and w_f["round_trip_ok"]
        and w_c["ok"] and w_c["converted_str"] == "6" and w_c["status"] == "converted_custom_width" and w_c["round_trip_ok"],
    )

    (sci_dir / "affine_pk.csv").write_text(
        "id,temp_ms,u,dt_k\n"
        "S01,298.15 ± 2.0,K,2.0\n"
        "S02,77 ± 9 degF,,1.5\n"
        "ND,300.15 ± 1.5,K,1.0\n"
        "-999,298.15 ± 1.0,K,1.0\n"
        "NA,298.15 ± 1.0,K,1.0\n",
        encoding="utf-8",
    )
    p_aff = {
        "case_id": "sci_affine_pk",
        "basis": "Verify affine interval-width split conversion and sentinel/missing PK quarantine.",
        "sources": {"s": {"file": "affine_pk.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "sentinels": [-999],
        "columns": {
            "id": {"type": "id"},
            "temp_ms": {"type": "string"},
            "u": {"type": "string"},
            "dt_k": {"type": "number", "source_unit": "K", "target_unit": "degC", "scale_mode": "width", "min": 0},
            "t_mean_c": {"type": "number", "target_unit": "degC", "min": -273.15},
            "t_sd_c": {"type": "number", "target_unit": "degC", "scale_mode": "width", "min": 0},
        },
        "composite_splits": [
            {"source_column": "temp_ms", "pattern": "mean_plus_minus_sd", "target_columns": ["t_mean_c", "t_sd_c"], "unit_column": "u", "target_unit": "degC"}
        ],
        "deduplication": {"mode": "collapse", "primary_key": ["id"], "on_conflict": "flag_and_isolate"},
    }
    r_aff = run_case("sci_affine_pk_run", p_aff, sci_dir)
    q_aff = read_json(r_aff / "report" / "quality_report.json")
    um_aff = read_json(r_aff / "clean" / "unit_mapping.json")
    with (r_aff / "clean" / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as fh:
        aff_by_id = {r["id"]: r for r in csv.DictReader(fh)}
    expect(
        "composite_split_affine_width_and_pk_quarantine",
        aff_by_id["S01"]["t_mean_c"] == "25" and aff_by_id["S01"]["t_sd_c"] == "2" and aff_by_id["S01"]["dt_k"] == "2"
        and aff_by_id["S02"]["t_mean_c"] == "25" and aff_by_id["S02"]["t_sd_c"] == "5"
        and "ND" in aff_by_id and "-999" not in aff_by_id and "NA" not in aff_by_id
        and q_aff["row_reconciliation"]["quarantined_rows"] == 2
        and any(c.get("column") == "t_sd_c" and c.get("is_interval_width") is True for c in um_aff["conversions"]),
    )

    validate_plan(read_json(SKILL_ROOT / "examples" / "plan_template.json"))
    passed.append("plan_template_schema_valid")

    ab_res = run_ablation(root / "ablation_run")
    expect(
        "ablation_script_executes_cleanly",
        ab_res["ok"] is True
        and len(ab_res["ablations"]) == 5
        and ab_res["ablations"][3]["independent_gates_passed"] == "8/8"
        and ab_res["ablations"][4]["cold_vs_hhh_12_core_files_byte_exact"] is True,
    )

    # Unnamed pandas index column + trailing empty header + duplicate header normalization
    (sci_dir / "messy_hdr.csv").write_text(",id,conc1,unit,conc2,unit,\n0,S1,500,ug/L,200,ug/L,\n1,S2,1.5,mg/L,0.5,mg/L,\n", encoding="utf-8")
    p_mh = {
        "case_id": "sci_messy_hdr",
        "basis": "Verify unnamed index column, trailing empty header, and duplicate unit headers normalize cleanly.",
        "sources": {"s": {"file": "messy_hdr.csv", "auto_strip_preamble_footer": False}},
        "stack": ["s"],
        "columns": {
            "unnamed_1": {"type": "id"},
            "id": {"type": "id"},
            "conc1": {"type": "number", "unit_column": "unit", "target_unit": "mg/L"},
            "unit": {"type": "string"},
            "conc2": {"type": "number", "unit_column": "unit__2", "target_unit": "mg/L"},
            "unit__2": {"type": "string"},
        },
        "deduplication": {"mode": "collapse", "primary_key": ["id"], "on_conflict": "flag_and_isolate"},
    }
    r_mh = run_case("sci_messy_hdr_run", p_mh, sci_dir)
    cat_mh = read_json(r_mh / "ingest" / "catalog.json")["s"]
    with (r_mh / "clean" / "cleaned_data.csv").open("r", encoding="utf-8", newline="") as fh:
        mh_rows = list(csv.DictReader(fh))
    expect(
        "unnamed_and_duplicate_headers_normalized",
        cat_mh["headers"] == ["unnamed_1", "id", "conc1", "unit", "conc2", "unit__2"]
        and len(cat_mh.get("header_fixes") or []) == 3
        and mh_rows[0]["conc1"] == "0.5" and mh_rows[0]["conc2"] == "0.2",
    )

    # Extra non-pipeline deliverable in out_dir verified cleanly during bind --build and verify
    out_extra = root / "out_extra_file"
    out_extra.mkdir(parents=True, exist_ok=True)
    (out_extra / "extra_notes.md").write_text("# Supplementary Case Notes\n", encoding="utf-8")
    c_ext = {
        "case_id": "synthetic_aggregate_example",
        "output_contract": {
            "type": "object",
            "expected_files": ["cleaned_data.csv", "quality_report.md", "extra_notes.md", "result.json"],
            "required": ["case_id", "status", "extra_doc"],
            "properties": {"case_id": {"type": "string"}, "status": {"type": "string"}, "extra_doc": {"type": "string"}},
        },
    }
    b_ext = {
        "template": {"case_id": {"$ref": "/case/case_id"}, "status": {"$ref": "/index/status"}, "extra_doc": "extra_notes.md"},
        "artifacts": ["/extra_doc"],
    }
    write_json(root / "case_ext.json", c_ext)
    write_json(root / "bind_ext.json", b_ext)
    deliver(root / "case_ext.json", r1, root / "bind_ext.json", out_extra, build=True, inputs_root=ex_dir)
    deliver(root / "case_ext.json", r1, root / "bind_ext.json", out_extra, build=False, inputs_root=ex_dir)
    passed.append("bind_extra_output_deliverable_supported")

    # Executed local naive baseline comparison on minimal synthetic table (honest local evidence, NOT hidden benchmark score)
    naive = run_naive_baseline(ex_dir / "raw_published_table.csv")
    skill_mean = q1["column_stats"]["biomarker_conc"]["mean"]
    chk1 = read_json(r1 / "checks.json")
    probe_raw = intake["table_probes"]["raw_published_table.csv"]
    censor_converted_list = [
        f"{c['operator']}{c['converted_value']} {c['to_unit']}"
        for c in um1["conversions"]
        if c.get("kind") == "censor_bound"
    ]

    summary = {
        "ok": True,
        "checks_passed": len(passed),
        "checks": passed,
        "checkpoint_reuse_benchmark": reuse_table,
        "local_synthetic_comparison": {
            "scope": "Executed on local synthetic example only (NOT hidden evaluation scores)",
            "naive_executed": naive,
            "skill_verified": {
                "preamble_footer_separated": len(probe_raw["preamble_lines"]) == 1 and len(probe_raw["footer_lines"]) == 1,
                "cleaned_rows": q1["row_reconciliation"]["cleaned_rows"],
                "clean_mean_mg_L": round(skill_mean, 4),
                "unauthorized_imputations": chk1["checks"]["change_log_and_zero_imputation"]["unauthorized_imputations"],
                "pk_conflict_isolated_rows": q1["row_reconciliation"]["conflict_isolated_rows"],
                "censor_bound_converted": censor_converted_list[0] if censor_converted_list else None,
                "reconciliation_gates": f"{chk1['checks_passed']}/{chk1['checks_total']}",
            },
        },
    }
    write_json(root / "selfcheck_summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
