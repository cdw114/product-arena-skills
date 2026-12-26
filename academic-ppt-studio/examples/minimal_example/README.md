# Minimal Synthetic Example (`academic-ppt-studio`)

> **Notice**: All files in this directory are illustrative synthetic examples demonstrating CLI usage. They do not represent formal benchmark inputs or outputs.

## Run Build → Surgical Edit → Rollback

```bash
S=/skills/weekly-skill
EX="$S/examples/minimal_example"
WORK=/tmp/pptkit_demo_work
OUT=/tmp/pptkit_demo_out
mkdir -p "$WORK" "$OUT"

# 1. Build 3-slide deck from synthetic deck_spec.example.json
python3 -B "$S/scripts/pptkit.py" build \
  --spec "$EX/deck_spec.example.json" --work "$WORK" --rev rev001 \
  --input "$EX" --deliver "$OUT"

# 2. Surgically edit slide 2 only (slides 1 & 3 + masters remain SHA-256 byte-identical)
python3 -B "$S/scripts/pptkit.py" edit \
  --source "$WORK/rev001/deck.pptx" --patch "$EX/edit_patch.example.json" \
  --work "$WORK" --rev rev002 --input "$EX" --deliver "$OUT"

# 3. Lossless rollback to rev001
python3 -B "$S/scripts/pptkit.py" rollback \
  --work "$WORK" --to rev001 --as-rev rev003 --reason "Demonstrate lossless revert"
```
