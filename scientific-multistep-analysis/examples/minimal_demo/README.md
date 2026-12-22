# Minimal Synthetic Demo (`examples/minimal_demo`)

Illustrative synthetic 18-row cohort (`sample_data.csv`, non-benchmark) demonstrating:
- Identifier exclusion (`sample_id` excluded from descriptive means and statistical tests)
- 10-class value separation (true `0`, `<0.05` censored bound, `ND`, `-999` sentinel, mojibake `Âµg/L`)
- Keyless exact duplicate preservation with deduplication sensitivity
- Outlier direction-flip sensitivity check + same-source PNG/SVG figures + `{{M:...}}` backfill + portable `/tmp` replay

Run end-to-end (cold run + `HHHHR` checkpoint reuse + external replay verification):

```bash
python3 -B examples/smoke_run.py
```
