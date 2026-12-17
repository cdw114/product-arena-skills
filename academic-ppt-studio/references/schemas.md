# Schemas Reference (`academic-ppt-studio`)

All coordinates in JSON specs use **points (`pt`)** where `1 pt = 12700 EMU`. Relative paths in specs resolve relative to the spec JSON file's directory; absolute paths are recommended for clean replay.

---

## 1. `evidence_ledger.json` (Source-Verified Fact & Calculation Ledger)

Built in Phase 1 before authoring slides so `audit` can verify every numeric claim and figure/table citation.

```json
{
  "case_id": "<exact case_id from /input/case.json>",
  "sources": [
    {
      "id": "S1",
      "file": "/input/paper.pdf",
      "page": 4,
      "section": "Section 3.2 / Table 1",
      "quote": "GELU achieves 7.89% test error on CIFAR-10 compared to 8.42% for ReLU.",
      "values": ["7.89%", "8.42%"],
      "units": "% error",
      "conditions": "Wide ResNet-40-4, 5-run median",
      "uncertainty": "Std not reported in main table"
    }
  ],
  "figures": [
    {
      "label": "Fig. 1",
      "page": 2,
      "policy": "cite_original",
      "rationale": "Activation curve diagram with annotated stochastic gating; crop at 300 DPI.",
      "asset_path": "/app/work/figs/fig1.png"
    },
    {
      "label": "Table 1",
      "page": 5,
      "policy": "native_table",
      "rationale": "Exact numeric benchmark results suitable for editable PPTX table."
    }
  ],
  "derived_calculations": [
    {
      "id": "D1",
      "formula": "8.42 - 7.89",
      "inputs": {"relu": 8.42, "gelu": 7.89},
      "result": "0.53",
      "rounded": "0.53",
      "unit": "percentage points",
      "source_ids": ["S1"]
    }
  ],
  "locked_terms": ["GELU", "ReLU", "ELU", "CIFAR-10"],
  "locked_symbols": ["Φ(x)", "erf"]
}
```

---

## 2. `deck_spec.json` (Greenfield / Template-Bound Generation)

```json
{
  "case_id": "<exact case_id>",
  "template": "/input/template.pptx",
  "starting": "/input/starting.pptx",
  "materials": ["/input/paper.pdf"],
  "audience": "同行评审",
  "language": "zh-CN",
  "count": 8,
  "seconds": 300,
  "style": {
    "latin": "DejaVu Sans",
    "ea": "Noto Sans CJK SC",
    "lang": "zh-CN",
    "title_pt": 26,
    "min_title": 20,
    "body_pt": 18,
    "min_body": 14,
    "table_pt": 14,
    "min_table": 11,
    "caption_pt": 12,
    "footer_pt": 11,
    "footer": "{page} / {total}",
    "bottom": 0.90,
    "text_fraction": 0.43
  },
  "omissions": [
    {"item": "Appendix B proof", "reason": "Excluded to fit 5-minute budget; key bound stated in Slide 4 notes."}
  ],
  "slides": [
    {
      "role": "cover | motivation | problem | method | result | ablation | limitation | conclusion | section",
      "layout": "Title and Content",
      "title": "主结果：GELU 在多基准上稳定优于 ReLU",
      "claim": "固定网络结构下，GELU 在 CIFAR-10 与 MNIST 上实现更低误差（Table 1）",
      "body": [
        "**核心对比**：CIFAR-10 测试误差 7.89% vs ReLU 8.42%（降低 0.53 pp）",
        "**跨任务一致**：在视觉、语音与 NLP 分类基准均保持正向增益"
      ],
      "visuals": [
        {
          "policy": "native_table",
          "table": [
            ["Activation", "CIFAR-10 Err (%)", "MNIST Err (%)"],
            ["ReLU", "8.42", "1.65"],
            ["GELU", "7.89", "1.48"]
          ],
          "caption": "Table 1 · CIFAR-10 与 MNIST 测试误差（单位：%）",
          "source": "paper.pdf p.5 Table 1"
        }
      ],
      "seconds": 45,
      "from": [3],
      "sources": ["paper.pdf p.5 Section 3.2, Table 1"],
      "notes": "先看左侧核心结论，再对照右侧 Table 1 第一行与第二行；强调两者仅更换激活函数，训练超参一致。下一页转入消融与局限。",
      "uncertainty": "原文未报告部分实验的标准差，口头说明为单次/中位数结果。",
      "changes": "将原文大段实验描述压缩为 2 条主张 + 可编辑原生表。"
    }
  ]
}
```

### Visual Item Variants (`slides[].visuals[]`)
1. **Original image (`cite_original`)**: `{"policy": "cite_original", "file": "/app/work/figs/fig1.png", "caption": "...", "source": "paper.pdf p.2 Fig. 1"}`
2. **Reuse starting deck media (`cite_original`)**: `{"policy": "cite_original", "part": "ppt/media/image2.png", "caption": "...", "source": "starting.pptx slide 3 / paper.pdf Fig. 2"}`
3. **Native editable table (`native_table`)**: `{"policy": "native_table", "table": [["ColA","ColB"],["x","1.2"]], "caption": "...", "source": "paper.pdf p.4 Table 1"}`
4. **Data-bound chart redraw (`redraw_from_data`)**:
   ```json
   {
     "policy": "redraw_from_data",
     "chart": {
       "kind": "bar | grouped_bar | line | scatter",
       "title": "Test Error Comparison",
       "xlabel": "Dataset",
       "ylabel": "Error (%)",
       "categories": ["MNIST", "CIFAR-10"],
       "series": [
         {"name": "ReLU", "values": [1.65, 8.42], "errors": [0.04, 0.12]},
         {"name": "GELU", "values": [1.48, 7.89], "errors": [0.03, 0.10]}
       ]
     },
     "caption": "Fig. 2 (data-redrawn from Table 1) · Error (%)",
     "source": "paper.pdf p.5 Table 1"
   }
   ```
5. Optional positioning overrides: `"box": [left_pt, top_pt, width_pt, height_pt]`, `"caption_h": 26.0`; slide-level `"cols": 2` for side-by-side visuals, `"boxes": {"title": [...], "body": [...], "visual": [...], "footer": [...]}`.

---

## 3. `edit_patch.json` (Surgical In-Place Editing)

Edits ONLY specified slides/notes; all untouched slides, masters, layouts, themes, charts, and media remain byte-identical.

```json
{
  "case_id": "<exact case_id>",
  "summary": "Compress slide 2 for reviewer audience, fix Table 1 value on slide 3, refresh slide 3 notes",
  "audience": "项目评审专家",
  "language": "zh-CN",
  "locked_terms": ["GELU", "CIFAR-10"],
  "locked_symbols": ["Φ(x)"],
  "operations": [
    {
      "op": "update_title",
      "slide": 2,
      "text": "方法机制：高斯累积分布平滑门控",
      "reason": "Clarify core mechanism in title"
    },
    {
      "op": "replace_body",
      "slide": 2,
      "paragraphs": [
        "**定义**：GELU(x) = x·Φ(x)，按输入幅值概率加权而非硬截断",
        "**优势**：零点附近平滑可微，缓解负区梯度消失"
      ],
      "bullet_style": true,
      "min_pt": 14,
      "reason": "Compress 7 verbose lines to 2 high-signal claims"
    },
    {
      "op": "patch_table_cells",
      "slide": 3,
      "table_index": 0,
      "cells": [{"row": 2, "col": 1, "value": "7.89"}],
      "reason": "Correct rounding error 7.9 -> 7.89 per paper Table 1"
    },
    {
      "op": "update_notes",
      "slide": 3,
      "mode": "replace",
      "notes": "重点提醒评审：此处 7.89% 为 5 次运行中位数，详见原文 Table 1。",
      "reason": "Add statistical caveat for reviewers"
    }
  ],
  "slide_evidence_updates": {
    "2": {
      "claim": "GELU 以高斯 CDF 实现平滑随机门控",
      "sources": ["paper.pdf p.2 Eq. (1)"],
      "changes": "压缩正文并保留符号 Φ(x)"
    },
    "3": {
      "sources": ["paper.pdf p.5 Table 1"],
      "changes": "修正表值 7.9 -> 7.89 并补充评审口径备注"
    }
  }
}
```

### All Supported `operations[].op` Actions
- `update_title`: `slide` (or `slides`), `text`, optional `shape_id`/`shape_name`/`font_pt`/`min_pt`.
- `replace_body` / `update_bullets`: `slide`, `paragraphs` (string list), optional `bullet_style` (`true`/`false`), `shape_id`/`ph_idx`/`font_pt`/`min_pt`/`fit_font`.
- `update_shape`: `slide`, `shape_id` or `shape_name`, `paragraphs` or `text`.
- `replace_text`: optional `slides` (defaults to all), `find`, `replace`, optional `regex: true`.
- `patch_table_cells`: `slide`, `table_index` (0-based), `cells: [{"row": r, "col": c, "value": "..."}]`.
- `replace_table`: `slide`, `table_index`, `rows: [[...], ...]`.
- `replace_image`: `slide`, `file`, optional `image_index`/`shape_id`/`preserve_aspect`/`caption`/`update_caption`/`source`/`policy` (syncs `evidence_map.json` `visuals[]` and sibling caption textbox automatically).
- `insert_visual`: `slide`, `box: [x,y,w,h]`, plus `file` or `table` or `chart`, optional `caption`/`source`/`policy` (syncs `evidence_map.json` `visuals[]` and `sources[]` automatically).
- `update_notes`: `slide`, `notes`, `mode: "replace" | "append"` (touches only `notesSlideN.xml` if it already exists).
- `add_slide`: `insert_at` (1-based), `slide_spec: {layout, title, body, visuals, notes}`.
- `delete_slides`: `slides: [4, 7]`.
- `reorder_slides`: `order: [1, 3, 2, 4]`.

---

## 4. `/app/output/result.json` Alignment Rule

Always copy ALL required top-level fields, nesting, enums, and exact `case_id` from `/input/case.json`'s `output_contract` (supporting official list-style `["case_id","status","editable_source","export_artifact","content_map","compliance_checks","exceptions"]`, flat dicts, and JSON Schema contracts). Key root fields:
- `case_id`: exact verbatim match with `/input/case.json`
- `status`: `"completed" | "partial" | "failed"` (honest; mark `"completed"` when PPTX build/edit and all structural/factual/contract audits pass with `error_count == 0`, recording `renderer_unavailable` honestly in `export_artifact`/`render_status`/`uncertainty` without downgrading `status` to `"partial"`; mark `"partial"` only if critical required source inputs are missing, or `"failed"` if audit/build failed)
- `editable_source`: verified path to promoted `/app/output/presentation.pptx` (or contract-specified `.pptx`)
- `export_artifact`: verified PDF export object (`{"pdf_path": "/app/output/presentation.pdf", "preview_pngs": [...], "render_status": "ok"}`) when LibreOffice succeeds, or honest non-empty fallback `{"pdf_path": null, "preview_pngs": [], "render_status": "renderer_unavailable", "reason": "..."}`
- `content_map`: per-slide mapping (role, layout, title, claim, verified sources, visuals, seconds, changes)
- `compliance_checks`: structured verification summary (template inheritance, slide count & time, factual/evidence audit, visual render audit, output contract compliance)
- `exceptions`: list of blocking exceptions (`[]` when clean — valid empty list!)
- `deliverables` / `change_records` / `uncertainty`: promoted artifact paths, revision/blast-radius records, and explicit limitations/caveats
