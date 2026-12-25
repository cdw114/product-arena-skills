# Minimal Illustrative Example (Synthetic Demo Only)

> **Notice**: All files in this folder are synthetic demonstrations showing the CLI workflow and schema only. They are NOT official benchmark cases or pre-computed answers.

```bash
S=/path/to/paper-to-academic-ppt
python3 -B "$S/probe.py" "$S/examples/minimal_example" /tmp/demo_work --out /tmp/demo_out
python3 -B "$S/deck.py" deliver "$S/examples/minimal_example/deck_spec_sample.json" "$S/examples/minimal_example/case_sample.json" /tmp/demo_work/rev1 /tmp/demo_out
```

Expected verified artifacts inside `/tmp/demo_out/`:
- `presentation.pptx` (built-in 16:9 academic theme, zero duplicate ZIP entries, WCAG AA native table preserving `0.0`)
- `evidence_map.md`
- `speaker_notes.md`
- `render_and_version_log.json`
- `result.json` (100% schema-compliant with `case_sample.json`)
