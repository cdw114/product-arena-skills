# `sci-stats-interpreter` (v3.1.2) — Evidence-First Statistical Analysis & Result Interpretation Skill

An end-to-end, assumption-gated scientific statistical analysis and calibrated interpretation Skill for research tables (`CSV`, `TSV`, `JSON`, inline JSON) and read-only `SQLite` databases.

---

## 1. Problem Scope & Boundaries

Scientific tables rarely arrive ready for textbook tests: missing cells, undeclared numeric sentinels (`-999`), mixed SI units (`mg/L` vs `ug/L`), SQLite columns mixing `TEXT` into `REAL` storage, and ID-free duplicate rows routinely silently distort $p$-values when analyzed with ad-hoc scripts.

`sci-stats-interpreter` enforces a verifiable pipeline from raw input provenance to guarded scientific conclusions:
- **In scope**: Input & SQLite `typeof()` schema auditing, row-level data-quality ledgers, declarative derived/binned variables, descriptive statistics with exact estimator definitions, assumption-gated group/paired/correlation/multiple-OLS/contingency inference, matched effect sizes and confidence intervals, 300-DPI CJK-safe diagnostic charts, and strict Harbor `output_contract` completion.
- **Out of scope**: Prospective experimental design, a priori sample-size / power calculations, causal claims from observational data, and full manuscript writing.

---

## 2. Core Capabilities (v3.1.2)

1. **Manifest Plan & Derived-Feature Compiler (`scripts/auto_suite.py`)**
   - Compiles explicit `analysis_plan` operations embedded in `case.json`, `material.json`, or `--plan` (`confirmatory` mode, honoring `requested_method` and `group_order`, while standalone `group_order` without an `analysis_plan` orders contrasts in `exploratory` mode), or executes a full schema-adapted battery across up to 25 outcomes (`exploratory` mode with full-precision familywise Holm and BH-FDR multiplicity adjustments).
   - Computes declarative `derive` columns (interval/quantile `bin` cuts with integer `quantiles: 4` or probability lists, ratios, differences, logarithms, z-scores, and AST-whitelisted arithmetic expressions) and discovers companion/inline tables (with cell-level SQLite-vs-CSV parity verification) and read-only SQL queries.
2. **Transparent Cleaning & 0-Based Row-Level Provenance (`scripts/data_audit.py` + `scripts/sqlite_audit.py`)**
   - Saves untouched `evidence/raw_snapshot.csv` and per-row `audit/row_quality_audit.csv` sharing 0-based `_raw_row_index` alignment across missing cells, dirty numeric strings, domain-range violations, exact duplicates, dual outliers (`1.5×IQR` + `MAD > 3.5`), and OLS Cook's $D$.
   - Strictly forbids zero-imputation; connects to SQLite with `?mode=ro` + `PRAGMA query_only = ON` and audits per-column `SELECT typeof(col)` affinity anomalies.
3. **Assumption-First Inference & Effect-Size CIs (`scripts/stats_engine.py` + `scripts/math_core.py`)**
   - Pre-tests per-group Shapiro–Wilk + D'Agostino–Pearson $K^2$ and Brown–Forsythe Levene + Fligner–Killeen dispersion before routing Welch/Student $t$, Mann–Whitney $U$ (exact DP for small untied $n$), Paired $t$ / exact Wilcoxon signed-rank, Classic ANOVA + Tukey–Kramer HSD, Welch ANOVA + Games–Howell, or Kruskal–Wallis + Dunn (Holm & BH-FDR).
   - Computes Hedges' $g$ with noncentral-$t$ numerical inversion CIs under SciPy (Johnson–Welch analytical approximation under pure-stdlib fallback), Hodges–Lehmann shifts with exact untied Mann–Whitney $U$ order-statistic CIs for $N \le 28$ (asymptotic normal rank approximation when $N > 28$ or ties exist) plus stratified bootstrap CIs, Cliff's $\delta$, $\omega^2$, $\epsilon^2$, Cramér's $V$, pairwise Spearman/Pearson matrices, and multivariable OLS with **Breusch–Pagan $\to$ HC3 robust SEs, VIF, and Cook's $D$**.
   - Runs three-way sensitivity checks (alternative parametric/non-parametric test, outliers excluded, exact duplicates removed), explicitly distinguishing evaluated vs. untriggered perturbations.
4. **Dual-Track Evidence & Rollback-Safe Contract `finalize` (`scripts/contract_io.py` + `scripts/run_stat_audit.py`)**
   - Preserves `analysis_evidence.json` untouched during `finalize`, emits a compact (`< 8 KB` target, wide-table indexed to `stats_summary.json`) `/app/work/evidence_digest.json` summary, auto-maps only unambiguous type-checked contract fields, lists any custom or schema-colliding non-core keys in `pending_contract_keys`, and provides `finalize` + `verify` (validating `analysis_evidence.json` schema/3-way `case_id`/core artifact manifest and candidate output before two-file replacement with rollback on failure, locking computed statistical scalars/status/artifact manifests against tampering, checking report key-number parity, and reproducing identical statistical summaries, contract values, and verification status via `reproduce_analysis.py` when re-run from another working directory on the same host).

---

## 3. Quick Start

```bash
PY="$(command -v python3 || command -v python)"
SKILL_DIR="/skills/weekly-skill"   # or path to this repository root

# 1. Run end-to-end audit, statistical battery, figures, report & evidence bundle
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" auto-suite \
  --input-dir /input \
  --out /app/output \
  --work /app/work \
  --alpha 0.05 \
  --seed 42

# 2. If pending_contract_keys is non-empty, map computed values from analysis_evidence.json
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" finalize \
  --out /app/output \
  --values /app/work/contract_values.json \
  --case-json /input/case.json

# 3. Verify RFC-8259 JSON, schema types, artifact SHA-256s & report zero-drift
"$PY" -B "$SKILL_DIR/scripts/run_stat_audit.py" verify \
  --out /app/output \
  --case-json /input/case.json
```

---

## 4. Repository Layout

- `SKILL.md` — Agent operating rules and 3-step CLI workflow.
- `SUBMISSION.md` — Competition task, architecture, and local benchmark verification summary.
- `requirements.txt` — Scientific Python dependencies (`numpy`, `scipy`, `matplotlib`, with built-in stdlib fallback).
- `scripts/` — Modular Python engine (`run_stat_audit.py`, `auto_suite.py`, `stats_engine.py`, `data_audit.py`, `sqlite_audit.py`, `chart_engine.py`, `contract_io.py`, `math_core.py`).
- `references/` — Statistical decision rules, calibrated interpretation & pitfall guards, and Harbor contract guide.
- `templates/` — Declarative `analysis_plan_template.json`, `contract_values_template.json`, and `analysis_report_template.md`.
- `examples/minimal_demo/` — Self-contained **synthetic** input and CLI-generated illustrative output bundle (not an official evaluation case).
