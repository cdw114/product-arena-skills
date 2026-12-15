---
name: sci-artwork-export-preflight
description: 按给定的 JSON 技术规范（TIFF/PDF/EPS 格式、物理尺寸、分辨率、色彩模式、压缩、字体嵌入、透明度、线宽与文件大小）调用提供 make_figure() 的 matplotlib 作图脚本导出科研图稿，并对实际生成的磁盘文件执行逐项真实预检，输出目标图文件、preflight.json 与符合平台约定的 result.json。
---

# 科研绘图：规范导出与文件检查

本 Skill 用于指导 AI 在**不改动科学数据与图稿内容**的前提下，读取技术要求配置文件（JSON），调用提供 `make_figure()` 的 Python（`matplotlib`）作图脚本，规范导出目标格式图稿（`TIFF` / `PDF` / `EPS`），并对**磁盘上实际生成的文件**执行逐项实测预检，交付图文件、`preflight.json` 与 `result.json`。

## 1. 运行前提与依赖声明

- **必需运行依赖**（用于执行 `make_figure()`、渲染导出与 TIFF/字形实测）：Python 3.9+、`matplotlib`、`Pillow`（`PIL`）、`numpy`。
- **可选增强依赖**（缺失时自动使用纯 Python 解析/转换回退，不会报错崩溃）：`PyMuPDF`（`pymupdf`/`fitz`）或 `pdftoppm`（PDF 像素渲染核验）、`pypdf`（PDF 交叉校验）、`Ghostscript`（`gs`，EPS 渲染核验与 `outline_fonts: true` 字体转曲）。
- **缺依赖降级行为**：`export_artwork.py` 采用延迟导入，在参数解析与配置校验之后再探测第三方库；若容器缺少 `matplotlib`/`Pillow`/`numpy`，不会裸抛 `ModuleNotFoundError`，而是诚实输出结构化 JSON 错误、在 `<输出目录>` 写入 `preflight.json`（`all_pass: false`）与 `result.json`（`status: "failed"`，列出 `missing_dependencies`），并以退出码 `2` 结束。

## 2. 标准调用方式与容器路径约定

将 `SKILL_DIR` 设为本 `SKILL.md` 所在目录（在 Harbor 评测容器中默认挂载路径通常为 `/skills/weekly-skill`，测试输入位于 `/input/`，最终交付输出至 `/app/output`）。Linux/容器环境下优先使用 `python3 -B`，Windows 环境下使用 `python -B`：

```bash
SKILL_DIR=/skills/weekly-skill
python3 -B "$SKILL_DIR/export_artwork.py" <要求.json> <作图脚本.py> <输出目录>
```

（`"$SKILL_DIR/scripts/export_artwork.py"` 与根目录 `export_artwork.py` 入口完全等价。）

可选参数：
- `--case-json <case.json>`：显式指定包含 `output_contract` / `case_id` 的任务契约文件（不传时会自动探测 `<要求.json>` 中的 `output_contract`、同级/上级 `case.json` 及 `/input/case.json`）。
- `--no-reflow`：关闭固定画幅防裁切排版微调（默认开启，仅在检测到裁切或重叠时介入）。
- `--strict`：当 `preflight.json` 的 `all_pass` 为 `false` 时以退出码 `2` 结束。

## 3. 执行步骤

1. **核对输入、环境与输出契约**
   - 检查输入目录（Harbor 下为 `/input/`、`task.md`、`case.json` 及 `environment/resources.yaml`），定位技术要求 JSON 与提供 `make_figure()` 的 Python 作图脚本，确认目标输出目录（通常为 `/app/output`）。
   - 读取 `<要求.json>`，确认 `file_name`、目标格式（`TIFF`/`PDF`/`EPS`）、物理尺寸、分辨率（DPI）、颜色模式（`RGB`/`RGBA`/`CMYK`/`Grayscale`）、压缩方式、字体与嵌入、透明度、最小线宽与文件大小限制。不要修改输入脚本中的科学数据与科研结论。
   - 检查 `case.json` 是否声明了 `output_contract`（额外必填字段或必需产物文件）。

2. **运行规范导出与实测预检脚本**
   - 执行 `python3 -B "$SKILL_DIR/export_artwork.py" <要求.json> <作图脚本.py> <输出目录>`（若 `case.json` 不在同级目录则追加 `--case-json /input/case.json`）。
   - 脚本自动完成：
     1. 校验参数、解析扁平/嵌套要求 JSON（含混合单位与标量 `line_width`）并探测运行依赖。
     2. 以无头 `Agg` 后端与可编辑 TrueType 设置（默认 `pdf.fonttype=42`、`ps.fonttype=42`）安全调用 `make_figure()`。
     3. 在**锁定精确物理画幅**下执行字体与 `FT2Font` 逐字符缺字审计、字号边界、全图元线宽下限加固（曲线、坐标轴边框、刻度 `markeredgewidth`、图例框、Patch/Collection/箭头）、透明度展平（混色至背景并消除 PDF `/CA 0` 与 EPS 透明告警）、内嵌位图原生有效 DPI 审计，以及固定画幅仿射内缩防裁切（不使用会破坏精确物理尺寸的 `bbox_inches="tight"`）。
     4. 导出目标格式（TIFF 精确像素与无损压缩及 GCR/ICC 色彩转换；PDF/EPS 保留矢量与嵌入字体，支持 Ghostscript 或纯 Python 平衡括号安全扫描的 `DeviceCMYK`/`DeviceGray` 转换）。
     5. **重新打开磁盘上的实际生成文件**逐项实测读取，写入 `<输出目录>/preflight.json` 与 `<输出目录>/result.json`。

3. **审查 `preflight.json` 与 `result.json`**
   - 核对 `<输出目录>/<file_name>` 是否存在且非空。
   - 逐项核查 `preflight.json` 的 `checks.<metric>.required`、`measured`、`pass`、`method` 以及 `all_pass`、`warnings`、`not_tested_externally`。
   - 核对 `result.json` 的 `status`、`status_reason`、`all_pass`、`artifacts` 以及 `output_contract_check`：当存在未映射的契约字段（`missing` 非空）或缺失必需产物（`artifact_errors` 非空）时，`result.json` 会自动将 `status` 降级为 `"partial"`，需按契约补齐后重新校验，直至 `contract_satisfied: true`。
   - 若存在可修复的技术失败项（如极端图例位置导致边缘溢出），定位修复后重跑并重新生成真实预检报告。

## 4. 严禁事项与能力边界

- **禁止造假预检**：`preflight.json` 中的所有 `measured` 与 `pass` 必须来自对磁盘实际生成文件的真实读取。若输入本身导致指标无法满足（如内嵌低分辨率位图照片导致原生有效 DPI 低于要求、无压缩高 DPI TIFF 超出极小体积上限、或环境缺失必需依赖），**必须如实保留 `pass: false`、`all_pass: false` 及对应的 `partial`/`failed` 状态**，禁止篡改报告。
- **禁止伪造分辨率**：绝不得通过仅改文件头 DPI 标签或插值放大谎称“恢复了原生高分辨率图像细节”。
- **禁止虚报外部软件兼容性**：未实际运行 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等外部商业软件时，绝不得声称“已验证该软件兼容”。
- **边界范围**：本 Skill 从已有作图脚本进入，不新增科学数据分析、不修改原始数据数值，也不重绘科研结论内容。

详细字段映射、优先级规则、格式检查方法与限制说明见 [references/export-specs-and-checks.md](references/export-specs-and-checks.md)。
