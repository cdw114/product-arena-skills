# Minimal Synthetic Interface Demo (`examples/minimal_demo/`)

> **IMPORTANT NOTICE**: Every file under `examples/minimal_demo/` is a **synthetic interface example only**. It is **not** one of the platform's official evaluation cases and contains **no** real experimental measurements.

---

## 1. What This Example Demonstrates

- **`input/synthetic_catalyst_study.csv`** — 18 synthetic batch observations across `control` and `catalyst_A`, intentionally including 1 invalid numeric text token (`sensor_err`, recoded transparently to `NA` without zero-imputation) and 1 ID-free exact duplicate row (retained in primary table + exported to `cleaned_data_deduplicated.csv` for sensitivity verification).
- **`input/data_dictionary.json`** — Explicit variable units (`mg`, `degC`) and domain range bounds.
- **`input/case.json`** — Demonstrates:
  1. Declarative `derive` ratio (`yield_ratio = reaction_yield_mg / feed_mass_mg`);
  2. Embedded `analysis_plan` (`confirmatory` mode) with explicit `group_order: ["catalyst_A", "control"]`;
  3. Typed JSON-Schema `output_contract` mixing unambiguously auto-mapped fields (`primary_p_value`, `hedges_g`, `mean_difference_ci`, `cleaned_rows`) with a custom domain field (`primary_conclusion`) completed via `finalize`.

---

## 2. Commands Used to Generate `expected_illustrative/`

From the repository root (`$SKILL_DIR`):

```bash
PY="$(command -v python3 || command -v python)"

# Step 1: Execute evidence engine (auto-compiles case.json analysis_plan + derive)
"$PY" -B scripts/run_stat_audit.py auto-suite \
  --input-dir examples/minimal_demo/input \
  --out /tmp/demo_out \
  --work /tmp/demo_work \
  --no-plots --seed 42 --alpha 0.05

# Step 2: Overlay custom pending_contract_keys ("primary_conclusion") from analysis_evidence.json
"$PY" -B scripts/run_stat_audit.py finalize \
  --out /tmp/demo_out \
  --values examples/minimal_demo/expected_illustrative/contract_values.json \
  --case-json examples/minimal_demo/input/case.json

# Step 3: Verify RFC-8259 JSON, schema types, artifact SHA-256s & report zero-drift
"$PY" -B scripts/run_stat_audit.py verify \
  --out /tmp/demo_out \
  --case-json examples/minimal_demo/input/case.json
```

> **Sanitization Note**: The tracked files under `expected_illustrative/` are a host-redacted excerpt of `/tmp/demo_out` (host paths and OS build fingerprints are normalized to generic illustrative `/tmp/demo_out` placeholders, and host-bound `environment_snapshot.json` / `reproduce_analysis.py` are omitted from the repository tree while all 9 tracked artifact SHA-256 digests match verbatim).
