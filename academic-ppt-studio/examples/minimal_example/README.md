# Illustrative Minimal Example (Synthetic — Not a Formal Benchmark Case)

All values in this directory (`sample_paper.md`, `case.json`, `deck_spec.example.json`, `edit_patch.example.json`) are synthetic illustrative fixtures showing the Track A generation and Track B surgical edit interfaces.

## Run Locally
```bash
# Track A — Generate from spec
python3 -B ../../scripts/studio_probe.py . /tmp/ppt_demo_work --out /tmp/ppt_demo_out
python3 -B ../../scripts/studio_deck.py build deck_spec.example.json /tmp/ppt_demo_work/rev001 --case case.json
python3 -B ../../scripts/studio_deck.py finalize case.json /tmp/ppt_demo_work/rev001 --render --deliver /tmp/ppt_demo_out
python3 -B ../../scripts/studio_verify.py case.json /tmp/ppt_demo_out

# Track B — Surgical in-place edit preserving untouched slides & slideMasters byte-for-byte
python3 -B ../../scripts/studio_edit.py quick-edit \
  --source /tmp/ppt_demo_out/presentation.pptx \
  --patch edit_patch.example.json \
  --input . --work /tmp/ppt_demo_work --out /tmp/ppt_demo_out_edited
python3 -B ../../scripts/studio_verify.py case.json /tmp/ppt_demo_out_edited --template /tmp/ppt_demo_out/presentation.pptx

# Executable end-to-end selfcheck (Track A + Track B + Rollback)
python3 -B ../../scripts/selfcheck.py /tmp/ppt_studio_selfcheck
```
