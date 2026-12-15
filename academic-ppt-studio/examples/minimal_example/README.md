# Minimal Runnable Example (Illustrative Only)

> **IMPORTANT**: Everything in this directory is a **synthetic minimal example** solely for illustrating the CLI interface, JSON schemas, and generation/editing/rollback/audit workflow. It is NOT a formal evaluation case or prepared test answer.

## End-to-End Example Commands

```bash
S=/skills/weekly-skill
WORK=/tmp/academic-ppt-demo
mkdir -p "$WORK"

# 1. Build initial 3-slide revision (rev001) from synthetic paper excerpt
python3 "$S/scripts/ppt_studio.py" build \
  --spec "$S/examples/minimal_example/deck_spec.example.json" \
  --out "$WORK/rev001" --work-root "$WORK" --rev rev001 \
  --summary "Illustrative initial build"

# 2. Surgically edit Slide 2 (leave Slides 1 & 3 and master byte-identical)
python3 "$S/scripts/ppt_studio.py" edit \
  --source "$WORK/rev001/deck.pptx" \
  --patch "$S/examples/minimal_example/edit_patch.example.json" \
  --out "$WORK/rev002" --work-root "$WORK" --rev rev002 --parent rev001 \
  --summary "Illustrative surgical edit on Slide 2"

# 3. Render PDF/PNG previews (if LibreOffice/Poppler installed) & run audit
python3 "$S/scripts/ppt_studio.py" render --rev-dir "$WORK/rev002" --work-root "$WORK" --rev rev002
python3 "$S/scripts/ppt_studio.py" audit  --rev-dir "$WORK/rev002" --sources "$S/examples/minimal_example" --work-root "$WORK" --rev rev002

# 4. Inspect blast-radius diff & optionally test non-destructive rollback
cat "$WORK/rev002/diff_from_prev.json"
python3 "$S/scripts/ppt_studio.py" rollback --work-root "$WORK" --to rev001 --as-rev rev003 --reason "Illustrative rollback test"

# 5. Promote chosen revision to output directory
python3 "$S/scripts/ppt_studio.py" promote --work-root "$WORK" --rev rev002 --out "$WORK/output"
```
