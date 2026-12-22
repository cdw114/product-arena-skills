# Custom Scientific Analysis Summary

- **Raw Rows**: `{{M:clean::raw_rows}}`
- **Cleaned Rows**: `{{M:clean::cleaned_rows}}` (`{{M:clean::retention_pct}}%` retained; `{{M:clean::dropped_rows}}` removed)

All metric placeholders in this template are back-filled deterministically from `metrics_ledger.json` and independently verified by `scripts/verify_replay.py`.
