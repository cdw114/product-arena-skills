# `sci-stats-interpreter` (v3.1.0)

Deterministic scientific statistical analysis, data auditing, design-first & assumption-audited inference, publication-grade visualization, strict contract projection, and `/tmp` reproducible replay.

- **Linux Container Native**: Single-threaded BLAS, headless `Agg`, UID-safe `MPLCONFIGDIR`, Linux `.ttc` CJK font discovery (`FT2Font`), WAL-safe read-only SQLite (`immutable=1`, `trusted_schema=OFF`), and stdlib XML `.xlsx` fallback.
- **Engine**: Multi-encoding/SI-unit/censored/`>50%`-missing guards; explicit `method` lock, `where` filter, wide & long paired designs, small-N permutation $p$, scale-invariant OLS (HC3/VIF/full `Cook's D > 4/n` refit/nested OLS), Bonferroni simultaneous CIs, `direction_flip` & `outside_primary_ci` sensitivity, `$from` JSON Pointer `contract_bindings`, and pure-Chinese/pure-English zero-drift reports.

```bash
python3 -B scripts/run_stat_audit.py auto-suite --input-dir /input --out /app/output --work /app/work --alpha 0.05 --seed 42
cd /tmp && python3 -B /app/output/reproduce_analysis.py --execute
```
