# Minimal Runnable Example / 最小可运行示例（合成示意示例，非正式案例结果）

> **重要声明 / IMPORTANT**：本目录下全部文件均为**合成示意示例（Synthetic Illustrative Example）**，仅用于演示 CLI 接口、`plan_patch.json` 防 16K 截断局部精修、外科式编辑、回退与契约校验流程，**绝非正式评测案例或预制测试答案**。

## Recommended Fast Path / 推荐极速主干（`auto-build --plan-patch` + `quick-edit`）

```bash
S=/skills/weekly-skill
WORK=/tmp/academic-ppt-demo
mkdir -p "$WORK"

# 1. Auto-build from synthetic example spec -> /tmp/academic-ppt-demo/output/presentation.pptx + result.json
python3 -B "$S/scripts/ppt_studio.py" auto-build \
  --input "$S/examples/minimal_example" \
  --plan "$S/examples/minimal_example/deck_spec.example.json" \
  --work "$WORK" --out "$WORK/output"

# 2. Surgically edit Slide 2 via quick-edit (leaves Slides 1 & 3 and master byte-identical)
python3 -B "$S/scripts/ppt_studio.py" quick-edit \
  --source "$WORK/output/presentation.pptx" \
  --patch "$S/examples/minimal_example/edit_patch.example.json" \
  --sources "$S/examples/minimal_example" \
  --work "$WORK" --out "$WORK/output"
```

## Atomic Subcommand Replay / 11 步原子子命令回放示例

```bash
S=/skills/weekly-skill
WORK=/tmp/academic-ppt-atomic
mkdir -p "$WORK"

# 1. Build initial 3-slide revision (rev001) from synthetic paper excerpt
python3 -B "$S/scripts/ppt_studio.py" build \
  --spec "$S/examples/minimal_example/deck_spec.example.json" \
  --out "$WORK/rev001" --work-root "$WORK" --rev rev001 \
  --summary "Illustrative initial build"

# 2. Surgically edit Slide 2 (leave Slides 1 & 3 and master byte-identical)
python3 -B "$S/scripts/ppt_studio.py" edit \
  --source "$WORK/rev001/deck.pptx" \
  --patch "$S/examples/minimal_example/edit_patch.example.json" \
  --out "$WORK/rev002" --work-root "$WORK" --rev rev002 --parent rev001 \
  --summary "Illustrative surgical edit on Slide 2"

# 3. Render PDF/PNG previews (if LibreOffice/Poppler installed) & run audit
python3 -B "$S/scripts/ppt_studio.py" render --rev-dir "$WORK/rev002" --work-root "$WORK" --rev rev002
python3 -B "$S/scripts/ppt_studio.py" audit  --rev-dir "$WORK/rev002" --sources "$S/examples/minimal_example" --work-root "$WORK" --rev rev002

# 4. Inspect blast-radius diff & test non-destructive rollback
cat "$WORK/rev002/diff_from_prev.json"
python3 -B "$S/scripts/ppt_studio.py" rollback --work-root "$WORK" --to rev001 --as-rev rev003 --reason "Illustrative rollback test"

# 5. Promote chosen revision to output directory
python3 -B "$S/scripts/ppt_studio.py" promote --work-root "$WORK" --rev rev002 --out "$WORK/output" --deck-name presentation.pptx --pdf-name presentation.pdf
```
