---
name: sci-artwork-export-preflight
description: 按给定的 JSON 技术规范（TIFF/PDF/EPS 格式、物理尺寸、分辨率、色彩模式、压缩、字体嵌入、透明度、线宽与文件大小）调用提供 make_figure() 的 matplotlib 作图脚本导出科研图稿，并对实际生成的磁盘文件执行逐项真实预检，输出目标图文件、preflight.json 与符合平台约定的 result.json。
---

# 科研绘图：规范导出与文件检查

本 Skill 用于指导 AI 在**不改动科学数据与图稿内容**的前提下，读取技术要求配置文件（JSON），调用提供 `make_figure()` 的 Python（matplotlib）作图脚本，规范导出目标格式图稿（`TIFF` / `PDF` / `EPS`），并对**磁盘上实际生成的文件**执行逐项实测预检，交付图文件、`preflight.json` 与 `result.json`。

## 1. 标准调用方式

将 `SKILL_DIR` 替换为本 `SKILL.md` 所在目录，按以下固定接口执行：

```bash
python -B "$SKILL_DIR/export_artwork.py" <要求.json> <作图脚本.py> <输出目录>
```

（`"$SKILL_DIR/scripts/export_artwork.py"` 与根目录 `export_artwork.py` 入口完全等价。）

可选参数：
- `--case-json <case.json>`：显式指定包含 `output_contract` / `case_id` 的任务契约文件（不传时会自动探测 `<要求.json>` 本身、同级/上级 `case.json` 及 `/input/case.json`）。
- `--no-reflow`：关闭固定画幅防裁切排版微调（默认开启，仅在检测到裁切或重叠时介入）。
- `--strict`：当 `preflight.json` 的 `all_pass` 为 `false` 时以退出码 `2` 结束。

## 2. 执行步骤

1. **核对输入与输出契约**
   - 读取 `<要求.json>`，确认目标文件名 `file_name`、目标格式（`TIFF`/`PDF`/`EPS`）、物理尺寸（mm/cm/in/pt 及容差）、分辨率（DPI）、颜色模式（`RGB`/`RGBA`/`CMYK`/`Grayscale`）、压缩方式、字体与字号要求、透明度要求、最小线宽与文件大小限制。
   - 检查是否存在 `case.json` 或 `output_contract`，确认除 `<file_name>`、`preflight.json`、`result.json` 外是否有额外必填字段。
   - 检查 `<作图脚本.py>` 是否提供 `make_figure()`（返回 `matplotlib.figure.Figure`）。不要修改输入脚本中的科学数据与核心科研结论。

2. **运行规范导出与实测预检脚本**
   - 执行 `python -B "$SKILL_DIR/export_artwork.py" <要求.json> <作图脚本.py> <输出目录>`。
   - 脚本会自动完成：
     1. 以无头 `Agg` 后端与安全字体设置（默认 `pdf.fonttype=42`、`ps.fonttype=42` 可编辑 TrueType 嵌入）调用 `make_figure()`。
     2. 在**锁定目标物理画幅**的前提下执行技术规范适配：字体解析与 `FT2Font` 逐字符缺字检测、字号边界、全图元线宽下限（含曲线、坐标轴边框、刻度 `markeredgewidth`、图例框、Patch/Collection/箭头）、透明度展平（混色至背景并消除 PDF `/CA 0` 与 EPS 透明告警）、内嵌位图原生有效 DPI 审计，以及仅在存在边缘溢出或文字重叠时触发的固定画幅等比内缩防裁切（不使用会破坏精确物理尺寸的 `bbox_inches="tight"`）。
     3. 按目标格式导出真实文件：
        - **TIFF**：按精确整数像素（`round(width_in * dpi) × round(height_in * dpi)`）直接渲染，支持 `RGB`/`RGBA`/`CMYK`（优先系统 ICC，缺失时采用纯黑 100% K 的 GCR 转换）/`Grayscale` 与 `lzw`/`deflate`/`packbits`/`none` 压缩。
        - **PDF**：保留矢量图元与嵌入式 TrueType 字体；需要 `CMYK` 或 `Grayscale` 时优先使用 Ghostscript，若环境无 Ghostscript 则自动使用纯 Python PDF 流与图像调色板转换器输出真实 `DeviceCMYK`/`DeviceGray` PDF。
        - **EPS**：输出带 `%%HiResBoundingBox` 的 `EPSF-3.0` 矢量文件并自动展平透明度，支持 `RGB`/`CMYK`/`Grayscale`。
     4. **重新打开磁盘上的实际生成文件**逐项实测读取，写入 `<输出目录>/preflight.json` 与 `<输出目录>/result.json`。

3. **审查 `preflight.json` 与 `result.json`**
   - 核对 `<输出目录>/<file_name>` 是否存在且非空。
   - 逐项阅读 `preflight.json` 中的 `checks.<metric>.required`、`measured`、`pass`、`method` 以及 `all_pass`、`warnings`、`not_tested_externally`。
   - 若存在可修复的技术失败项（如极端图例位置导致仍存在 `strict_canvas_overflow_px > 1`、自定义字体缺字或 `output_contract_check.missing` 存在未填契约字段），根据实测诊断信息修复后重新执行并重新生成真实预检报告。
   - 核对 `result.json` 的 `status`、`all_pass`、`artifacts` 以及 `output_contract_check`（确认 `missing` 与 `artifact_errors` 均为空）。

## 3. 严禁事项与能力边界

- **禁止造假预检**：`preflight.json` 中的所有 `measured` 数值与 `pass` 判定必须来自对实际生成文件的真实读取。若输入本身导致指标无法满足（例如作图脚本内嵌低分辨率位图照片导致原生有效 DPI 低于要求，或无压缩高 DPI TIFF 必然超出极小文件体积上限），**必须如实保留 `pass: false` 与 `all_pass: false`**，禁止手动篡改报告。
- **禁止伪造分辨率**：对于内嵌位图或栅格化图像，绝不得通过只改文件头 DPI 标签或插值放大谎称“恢复了原生高分辨率图像细节”；脚本会自动审计原始 `AxesImage` 像素尺寸与渲染物理尺寸并如实告警。
- **禁止虚报外部软件兼容性**：未在 Adobe Illustrator、Adobe Acrobat Pro、Photoshop、CorelDRAW 等外部软件中实际打开验证时，绝不得在报告中声称“已验证该软件兼容”。
- **边界范围**：本 Skill 从已有作图脚本进入，不新增科学数据分析、不修改原始数据数值，也不重绘科研结论内容。

详细字段映射、格式检查方法与限制说明见 [references/export-specs-and-checks.md](references/export-specs-and-checks.md)。
