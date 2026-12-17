# Minimal Runnable Example (`academic-template-fit`)

> **仅示意接口，非正式案例结果（Illustrative example only — NOT formal benchmark case outputs）**：本目录全部文件均为纯文本合成示例，仅用于演示输入/输出接口、`intake --draft-plan` + `build --patch` 防截断流程与 4 步验收闭环，严禁冒充正式测试案例或预制答案。

## Files

- `material_sample.txt`: Tiny synthetic source notes with explicit line-level metrics.
- `case_sample.json`: Minimal Harbor-style `case.json` showcasing `required_keys`, `expected_files`, `deliverable_filename`, and strict `additionalProperties: false`.
- `plan_sample.json`: Two-slide plan (Cover + Native Table slide) using a placeholder path `"TEMPLATE_PATH_HERE"` that you replace with any real `.pptx` or `.potx` template.

## Option A: Recommended Anti-16K-Truncation Workflow (`intake --draft-plan` + `build --patch`)

```bash
S=/path/to/academic-template-fit
WORK=/tmp/atf_demo_patch
mkdir -p "$WORK/input"
cp "$S/examples/minimal_example/case_sample.json" "$WORK/input/case.json"
cp "$S/examples/minimal_example/material_sample.txt" "$WORK/input/material_sample.txt"
cp /path/to/your_template.pptx "$WORK/input/target-template.pptx"

# 1. Auto-discover inputs and generate a valid skeleton plan.draft.json (works with or without starting-deck.pptx)
python3 -B "$S/deck.py" intake "$WORK/input" "$WORK/intake.json" --draft-plan "$WORK/plan.draft.json"

# 2. Write only a compact (<2 KB) plan_patch.json overriding claims, tables, visuals, and sources, then build
python3 -B "$S/deck.py" build "$WORK/plan.draft.json" "$WORK/rev1" --patch "$WORK/plan_patch.json" --case "$WORK/input/case.json"

# 3. Render previews (when LibreOffice is available) and assemble result.json
python3 -B "$S/deck.py" finalize "$WORK/input/case.json" "$WORK/rev1" --render

# 4. Verify contract compliance, SHA-256 template fidelity, and structural integrity
python3 -B "$S/verify.py" "$WORK/input/case.json" "$WORK/rev1" --template "$WORK/input/target-template.pptx"
```

## Option B: Direct Replay of `plan_sample.json` (Pure Python 3.9+ Standard Library)

```bash
S=/path/to/academic-template-fit
EX="$S/examples/minimal_example"
WORK=/tmp/atf_demo
mkdir -p "$WORK"

# 1. Inspect your target template (.pptx or .potx)
python3 -B "$S/deck.py" inspect /path/to/your_template.pptx "$WORK/layout.json"

# 2. Copy plan_sample.json, point "template" to your real template, and build
python3 -B -c "
import json
from pathlib import Path
p = json.loads(Path('$EX/plan_sample.json').read_text(encoding='utf-8'))
p['template'] = '/path/to/your_template.pptx'
p['materials'] = ['$EX/material_sample.txt']
Path('$WORK/plan.json').write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding='utf-8')
"
python3 -B "$S/deck.py" build "$WORK/plan.json" "$WORK/rev1" --case "$EX/case_sample.json"

# 3. Render previews (if LibreOffice is available) and assemble strict result.json
python3 -B "$S/deck.py" finalize "$EX/case_sample.json" "$WORK/rev1" --render

# 4. Verify contract compliance, SHA-256 template fidelity, and structural integrity
python3 -B "$S/verify.py" "$EX/case_sample.json" "$WORK/rev1" --template /path/to/your_template.pptx
```

Expected outputs in `$WORK/rev1/` (illustrative structure):
- `minimal_demo.pptx` (or `presentation.pptx` under official `editable_source` contracts) inheriting the target template's exact masters/layouts/themes
- `evidence.json`, `template_mapping_report.json`, `replay.json`, `speaker.md`, `render.json`, `result.json`
- Plus `minimal_demo.pdf` and `preview-001.png` / `preview-002.png` when LibreOffice + Poppler/PyMuPDF are installed.
