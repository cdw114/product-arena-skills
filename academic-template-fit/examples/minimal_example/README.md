# Minimal Runnable Example (`academic-template-fit` v6)

> **仅示意接口，非正式案例结果（Illustrative example only — NOT formal benchmark case outputs）**：本目录全部文件均为纯文本合成示例，仅用于演示输入/输出接口、`probe.py` + 紧凑组件化 `deck_spec.json` 工作流与一步交付验收闭环，严禁冒充正式测试案例或预制答案。

## Files

- `material_sample.txt`: Tiny synthetic source notes with explicit line-level metrics.
- `case_sample.json`: Minimal Harbor-style `case.json` showcasing `required_keys`, `expected_files`, `deliverable_filename`, and strict `additionalProperties: false`.
- `plan_sample.json`: Two-slide component `deck_spec.json` (`cover` + `table_split` with `kpis` and native editable `table`) using a placeholder path `"TEMPLATE_PATH_HERE"` that you replace with any real `.pptx` or `.potx` template (or omit to exercise the built-in clean 16:9 academic master).

## Option A: Recommended v6 Brain-First Workflow (`probe.py` → `deck_spec.json` → `build && finalize --render --deliver && verify`)

```bash
S=/path/to/academic-template-fit
WORK=/tmp/atf_demo_v6
mkdir -p "$WORK/input" "$WORK/output"
cp "$S/examples/minimal_example/case_sample.json" "$WORK/input/case.json"
cp "$S/examples/minimal_example/material_sample.txt" "$WORK/input/material_sample.txt"
cp /path/to/your_template.pptx "$WORK/input/target-template.pptx"

# 1. Pure Step-1 probe (writes to $WORK/output ONLY on corrupt/encrypted source refusal)
python3 -B "$S/probe.py" "$WORK/input" "$WORK" --out "$WORK/output"

# 2. Author a compact (3-8 KB) component-driven deck_spec.json grounded in source_digest.md, then run in one shot:
python3 -B "$S/deck.py" build "$WORK/deck_spec.json" "$WORK/rev1" --case "$WORK/input/case.json" && \
python3 -B "$S/deck.py" finalize "$WORK/input/case.json" "$WORK/rev1" --render --deliver "$WORK/output" && \
python3 -B "$S/verify.py" "$WORK/input/case.json" "$WORK/output" --template "$WORK/input/target-template.pptx"
```

## Option B: Direct Replay of `plan_sample.json` (Pure Python 3.9+ Standard Library)

```bash
S=/path/to/academic-template-fit
EX="$S/examples/minimal_example"
WORK=/tmp/atf_demo_replay
mkdir -p "$WORK"

python3 -B -c "
import json
from pathlib import Path
p = json.loads(Path('$EX/plan_sample.json').read_text(encoding='utf-8'))
p['template'] = '/path/to/your_template.pptx'
p['materials'] = ['$EX/material_sample.txt']
Path('$WORK/deck_spec.json').write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding='utf-8')
"
python3 -B "$S/deck.py" build "$WORK/deck_spec.json" "$WORK/rev1" --case "$EX/case_sample.json"
python3 -B "$S/deck.py" finalize "$EX/case_sample.json" "$WORK/rev1" --render
python3 -B "$S/verify.py" "$EX/case_sample.json" "$WORK/rev1" --template /path/to/your_template.pptx
```

Expected outputs in `$WORK/output/` (illustrative structure):
- `minimal_demo.pptx` (or `presentation.pptx` under official `editable_source` contracts) inheriting the target template's exact masters/layouts/themes
- `evidence.json`, `evidence_map.md`, `evidence_map.json`, `template_mapping_report.json`, `replay.json`, `speaker_notes.md`, `speaker.md`, `render_and_version_log.json`, `validation.json`, `render.json`, `result.json`
- Plus `minimal_demo.pdf` and `preview-1.png` / `preview-2.png` when LibreOffice + PyMuPDF/Poppler are installed.
