---
name: figure-text-bilingual-layout
description: 指导 AI 调用生图/图像编辑模型修正科研图片中的文字拼写、数字、科学符号与单位错误，并完成短标签改长标签及中文、英文或中英双语排版；通过语言锁定、不可拆分科学单元换行、空间锚定、3x 局部放大核验与非目标图形保真检测确保文字准确与图形逻辑不变。Use for scientific figure text correction, symbol/unit fidelity, and Chinese/English/bilingual typography layout.
---

# 科研绘图：文字修正与中英双语排版（G04）

你负责读懂案例输入、核对文字与科学符号、规划防遮挡排版、调用运行环境提供的生图/图像编辑模型实际生成图片、逐标签放大目检并交付符合契约的产物。同目录 `scripts/` 中的脚本不调用外部大模型、无需联网、仅依赖 Python 3.9+ 标准库（若容器装有 Pillow / tesseract / fc-match 则自动启用像素裁切、差异热图、网格锚定与辅助 OCR）。

## 不可违背的 5 条铁律

1. **原文给定优先**：严格使用 `/input/case.json` 与 `task.md` 给定的准确替换文本和已确认中英对照表；**不得自行翻译专业术语**，**不得为了缩短文字而删减括号条件、单位、样本量或科学限定语**（如 `(n = 6, mean ± SD)`、`77 K`、`pH 7.4`、`in vitro`）。
2. **语言版本硬锁定**：严格只生成案例要求的语言版本（`en` / `zh` / `zh-en` / `en-zh` / `bilingual`）。**绝不因为 `task.md` 是中文提问就擅自把要求保持英文的图稿改成中文**，也**不额外生成未要求的语言版本图片**。
3. **非目标图形与逻辑锁死**：除目标文字标签外，原有曲线、数据点、误差条、分子/结构画法、配色、图例、坐标轴、刻度、箭头指向及非目标文字必须保持原样。
4. **必须实际调用生图模型**：按照 `environment/resources.yaml` 声明的真实生图/图像编辑接口传入原图并生成实际结果图，不能只给修改建议；若模型不可用或失败，须如实报告 `failed`/`partial`，禁止伪造检查或捏造通过。
5. **先实读再放行**：禁止仅凭缩略全图判定成功；每个目标标签均须对照 3× 放大前后对比裁切图真实读出 `observed_text`，并与 `expected_text` 逐字比对。

---

## Stage 0 — 锁定输入契约与探测运行环境

前 1–2 轮工具调用先完整读取 `/input/case.json`、`task.md`（同步检查 `/input/task.md`）、`/input` 下所有附件及 `environment/resources.yaml`（记录可用生图模型、工具命令、参数与环境变量名——**严禁打印或写入任何凭据/API Key 值**）。

以下假定平台默认挂载路径 `S=/skills/weekly-skill`；非平台环境改为本文件所在绝对目录。不要把脚本复制到 `/app/output`。

```bash
S=/skills/weekly-skill
mkdir -p /app/work /app/output
cd /app/work
python3 "$S/scripts/env_discover.py" \
  --case /input/case.json \
  --out-manifest /app/work/case_manifest.json \
  --init-result /app/output/result.json
```

核查 `/app/work/case_manifest.json`，明确抄录并锁定以下 6 项后再动工：
- 原始 `case_id` 与 `output_contract` 全部必填字段及精确产物文件名；
- 锁定输出语言 `target_language`（`en` / `zh` / `zh-en` / `en-zh` / `bilingual`）；
- 原图路径、像素尺寸、纵横比与格式；
- 明确指定的字体/字号/双语主副顺序要求（核对 `font_matches`）；
- 待修正或双语化的目标标签清单、位置/对应对象说明及非目标保护清单；
- `resources.yaml` 中实际可用的生图/图像编辑模型及调用方式。

---

## Stage 1 — 核对标签、科学符号与空间锚定规划

1. 若 `case.json` 已含结构化标签字段，可先用 `--bootstrap-from-case` 生成初稿，再人工逐条对照 `task.md` 和附表补全；否则直接新建 `/app/work/edits_spec.json`。
2. 如容器有 Pillow，先生成带 0–1000 归一化坐标网格的参考图，结合原图目视定位每个目标标签的精确 `bbox_1000: [x1, y1, x2, y2]` 及安全留白扩展方向（`up` / `down` / `left` / `right` / `auto_whitespace`）：

```bash
python3 "$S/scripts/image_tools.py" grid /input/<source_image> /app/work/grid_reference.png --step 100
```

> 注意：`grid_reference.png` **仅供你读取坐标定位，绝不可作为底图发给生图模型**。

`/app/work/edits_spec.json` 最小结构示例（须替换为真实案例数据）：

```json
{
  "case_id": "<exact case_id>",
  "source_image": "/input/<source_image>",
  "output_image_name": "<contract_required_filename.png>",
  "target_language": "zh-en",
  "bilingual_style": "stacked",
  "font_spec": {
    "latin_family": "Arial",
    "cjk_family": "Noto Sans CJK SC",
    "color": "match_original"
  },
  "protected_non_target": [
    "All curves, arrows, panel letters (a, b), legends, and axes outside target labels"
  ],
  "labels": [
    {
      "id": "L01",
      "region_hint": "Panel a top-right callout above blue arrow",
      "anchor_object": "blue reaction arrow",
      "bbox_1000": [520, 140, 740, 210],
      "safe_expansion_direction": "up",
      "error_types": ["typo", "missing_symbol", "bilingual"],
      "original_text": "Catalyst (10 um, 25 oC)",
      "target_zh": "催化剂（10 μm，25 °C）",
      "target_en": "Catalyst (10 μm, 25 °C)"
    }
  ]
}
```

运行标签审计与排版规划器（详细科学符号、避头尾换行与双语层级规则见 `references/typography_rules.md`）：

```bash
python3 "$S/scripts/label_planner.py" \
  --spec /app/work/edits_spec.json \
  --out /app/work/label_plan.json
```

- 若返回退出码 `2`（存在 `LANGUAGE_LOCK_VIOLATION`、`INCONSISTENT_BILINGUAL_ORDER`、`QUALIFIER_DROPPED`、`VERBATIM_MISMATCH` 等阻断错误），必须先修正 `edits_spec.json` 直至 `blocking_error_count == 0`。
- 关注 `expansion_ratio > 2.2` 和 `proximity_risks` 警告：优先通过语义均衡折行、向空白侧微移并保持清晰引线锚点，以及同级兄弟标签统一微调字号解决，严禁删减限定语或压成不可读微字。

---

## Stage 2 — 编译锁 canvas 提示词并调用生图模型

运行提示词编译器（含画布锁定、语言锁、字体层级、逐标签坐标与难字/科学符号单点强调；策略细节见 `references/prompt_templates.md`）：

```bash
python3 "$S/scripts/prompt_builder.py" \
  --plan /app/work/label_plan.json \
  --mode edit \
  --out /app/work/edit_prompt_r1.txt
```

- **高密度分阶段策略**：当 `label_plan.json` 提示 `multi_pass_recommended: true`（如 > 8 处修改或高密度双语改造），可用 `--subset L01,L02,L03,L04` 分区先改第一批，复核通过后再以 `rev1` 为底图改剩余标签。
- 按 `environment/resources.yaml` 声明的方式调用生图/图像编辑模型：**传入原始未加网格图 + `/app/work/edit_prompt_r1.txt`**，显式保持原图纵横比与无损格式（优先 PNG 或契约要求格式），结果写入 `/app/work/rev1/<output_image_name>`。每轮重生成使用独立目录 `rev1/`、`rev2/`、`rev3/`。

---

## Stage 3 — 四维放大核验与有界迭代修复

对每次生成的结果图，立即运行像素差异分析与 3× 放大局部前后对比裁切（验收细则见 `references/verification_rubric.md`）：

```bash
R=/app/work/rev1
python3 "$S/scripts/image_tools.py" diff \
  /input/<source_image> "$R/<output_image_name>" \
  /app/work/label_plan.json \
  --out-json "$R/diff_metrics.json" \
  --out-heatmap "$R/diff_heatmap.png"

python3 "$S/scripts/image_tools.py" crops \
  /input/<source_image> "$R/<output_image_name>" \
  /app/work/label_plan.json "$R/crops" \
  --scale 3 --pad 18 --run-ocr
```

逐项核验：
1. **查看全图与 `diff_heatmap.png`**：确认纵横比一致、曲线/结构/配色/箭头无异常变化（`outside_roi_changed_pct ≤ 3.5%`、`outside_roi_luma_corr ≥ 0.96`），非目标区无紫红色大面积篡改斑块。
2. **逐一查看 `$R/crops/crops_sheet.png` 及各 `$R/crops/<id>_compare.png`**：独立读出实际渲染文本写入 `$R/observations.json`（**严禁把期望文本直接复制为实测文本**）：

```json
{
  "labels": [
    {
      "id": "L01",
      "observed_text": "催化剂（10 μm，25 °C）\nCatalyst (10 μm, 25 °C)",
      "verification_method": "visual_crop_inspection",
      "symbol_unit_ok": true,
      "language_ok": true,
      "layout_readability_ok": true,
      "non_target_preserved": true,
      "notes": "Strokes crisp; mu and degree symbols accurate; clean margin above blue arrow."
    }
  ]
}
```

3. **定向修复循环（建议最多 3–4 轮，严控在 64 次调用 / 900 秒预算内）**：
   - 若任一标签出现错字、缺笔/粘连汉字、符号退化、语言违规、重叠或压线，把具体视觉缺陷写入 `$R/observations.json`，生成定向修复提示词（自动锁定已通过标签，仅修失败项），重新调用生图模型输出到 `/app/work/rev2/` 并复验：

```bash
python3 "$S/scripts/prompt_builder.py" \
  --plan /app/work/label_plan.json \
  --mode repair \
  --observations /app/work/rev1/observations.json \
  --out /app/work/edit_prompt_r2.txt
```

4. **可选非目标像素保真恢复（谨慎使用）**：仅当生图结果中所有目标标签文字与排版均已 100% 准确且画布几何严格对齐，但 `diff_metrics.json` 报告 `NON_TARGET_DRIFT_HIGH`（如非目标区被轻度模糊或整体偏色）时，可运行羽化恢复并再次目检边缘无缝衔接：

```bash
python3 "$S/scripts/image_tools.py" guard-composite \
  /input/<source_image> /app/work/rev2/<output_image_name> \
  /app/work/label_plan.json /app/work/rev3/<output_image_name> \
  --pad 20 --feather 6
```

---

## Stage 4 — 组装交付产物与最终验收

确认最终胜出轮次 `$WIN` 后：
1. 仅将案例要求的最终图片（**严格对应锁定语言版本，清理任何中间草稿或多余语言版本**）复制到 `/app/output/<output_image_name>`。
2. 生成标签核对结果（`label_verification.json` 与 `label_verification.md`，或按 `output_contract` 指定文件名）及符合 `output_contract` 的 `/app/output/result.json`：

```bash
cp "$WIN/<output_image_name>" /app/output/<output_image_name>

python3 "$S/scripts/contract_io.py" \
  --case /input/case.json \
  --plan /app/work/label_plan.json \
  --observations "$WIN/observations.json" \
  --diff "$WIN/diff_metrics.json" \
  --output-dir /app/output \
  --output-image <output_image_name> \
  --model-used "<actual_model_from_resources_yaml>" \
  --iterations 2
```

   - 若 `output_contract` 含案例特有嵌套字段或自定义文件名，使用 `--overrides /app/work/result_overrides.json`、`--verification-json-name`、`--verification-md-name` 精确对齐。
   - 若使用了 `guard-composite`，追加 `--composite-used` 如实留痕。
3. 运行最终交付核查，确保无阻断错误、无 `HONESTY_CONFLICT`、无额外语言图稿、无凭据泄露：

```bash
python3 "$S/scripts/verify_delivery.py" \
  --case /input/case.json \
  --output-dir /app/output \
  --plan /app/work/label_plan.json \
  --orig-image /input/<source_image>
```

4. **失败与降级诚实原则**：若生图模型不可用或超出重试预算后仍存在未消除的局部瑕疵，交付当前最佳真实产物，将 `status` 如实置为 `partial` 或 `failed`，并在 `label_verification.json` 与 `result.json` 中精确记录问题标签 ID、观察到的偏差及限制说明。
