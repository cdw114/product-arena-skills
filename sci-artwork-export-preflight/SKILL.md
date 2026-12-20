---
name: sci-artwork-export-preflight
description: 按给定 JSON 技术规范（TIFF/PDF/EPS 格式、物理尺寸、分辨率、色彩模式、压缩、字体嵌入、透明度、线宽与文件大小）调用提供 make_figure() 的 matplotlib 作图脚本导出科研图稿，并对磁盘实际生成的文件执行逐项真实预检，输出目标图文件、preflight.json 与对齐 output_contract 的 result.json。
---

# 科研绘图：规范导出与文件检查 (`sci-artwork-export-preflight`)

在不改动科学数据与图稿内容的前提下，读取技术要求 JSON，安全调用提供 `make_figure()` 的 Python（`matplotlib`）作图脚本，按规范导出 `TIFF` / `PDF` / `EPS`，并对**磁盘上实际生成的文件**执行逐项实测预检，交付 `<file_name>`、`preflight.json` 与 `result.json`。

## 1. 标准调用（2–3 步快速完成）

优先使用环境提供的路径变量（Harbor 默认 `/skills/weekly-skill`、`/input`、`/app/output`；若环境提供 `$SKILL_DIR`/`$INPUT_DIR`/`$OUTPUT_DIR` 则直接使用对应变量）。Linux/容器用 `python3 -B`，Windows 用 `python -B`。

### 步骤 1：一次命令检查输入与契约
在一个命令中列出输入目录并查看技术要求 JSON 与 `case.json`（确认 `<要求.json>`、`<作图脚本.py>` 文件名及 `output_contract` 约束；**不要读取 `SUBMISSION.md`，不要单独探测 Python 包版本**）：

```bash
ls -la "$INPUT_DIR"
cat "$INPUT_DIR/case.json" 2>/dev/null || true
```

### 步骤 2：运行规范导出与实测预检主入口
直接执行主入口脚本（根目录 `export_artwork.py` 与 `scripts/export_artwork.py` 等价）：

```bash
python3 -B "$SKILL_DIR/export_artwork.py" \
  "$INPUT_DIR/<要求.json>" \
  "$INPUT_DIR/<作图脚本.py>" \
  "$OUTPUT_DIR" \
  --case-json "$INPUT_DIR/case.json"
```

可选参数：
- `--extra-fields <JSON串或JSON文件路径>`：当 `case.json` 的 `output_contract` 要求特定领域补充字段时，安全合并到 `result.json`（禁止覆写 `all_pass`/`checks`/`summary`）。
- `--no-reflow`：关闭固定画幅防裁切/防重叠排版微调（默认开启，仅在检测到溢出或碰撞时介入）。
- `--strict`：当 `preflight.json` 的 `all_pass` 为 `false` 时以退出码 `2` 结束。

脚本在单次调用内自动完成全部规范化处理与真实磁盘预检：
1. **多形态规范解析**：兼容扁平与嵌套要求 JSON（`export_spec`/`dimensions`/`resolution: {min, max}`/`compression: {method}`/`max_file_size: "5 MB"`/标量 `line_width`/字符串尺寸 `"89x65 mm"`），隔离通用键避免跨字段误读。
2. **安全加载与鲁棒预处理**：自动兜底可写 `MPLCONFIGDIR`、为面向对象 `matplotlib.figure.Figure()` 补挂 `Agg` 画布、在 `make_figure()` 前后及导出前重申 `pdf.fonttype=42`/`ps.fonttype=42`（防止作图脚本调用 `plt.rcdefaults()` 退回 Type 3）；对全图（含 `inset_axes`、`Axes3D`、colorbar、MathTeX 非数学段）执行 `FT2Font` 逐字符审计与按需 CJK 回退提升及运行期缺字日志拦截；全图元线宽下限加固（含 reflow 后新生成刻度）；色准保持的透明度展平（含 `Axes3D` 面板、colormap 混色 `pcolormesh`/`scatter`/colorbar solids、RGBA 标记/文字/边框与消除 PDF `/CA 0`）；保留原始 2D 热图分类并在精确锁定物理画幅下执行 `fig.legend` 拉回、标题/标签防碰撞与 inset 角标去重。
3. **多格式真实导出**：TIFF（精确整数像素、无损压缩、ICC/GCR 色彩转换）；PDF/EPS（矢量保留、字体嵌入，支持 Ghostscript `-dCompatibilityLevel=1.4`/字体转曲及纯 Python `DeviceCMYK`/`DeviceGray`/`DeviceRGB` 转换，含 Image XObject PNG/TIFF Predictor 1/2/10–15、Gouraud `/ShadingType 4` 与 `CS`/`cs`+`scn`/`SCN`）。
4. **磁盘实测预检与契约绑定**：重新打开磁盘实际生成的文件逐项核验（TIFF IFD 标签与像素、PDF 全量多条目 `/ExtGState`、`/ICCBased`、`/Shading`、紧凑 `/Type/Font` 与 `PyMuPDF`/`pypdf`/`pdftoppm` 渲染、EPS DSC 与算子/Ghostscript 渲染），写入 `preflight.json`；按 `case.json` 自动对齐 `status` 枚举、`artifacts` 类型（`array`/`object`）、规范化 `/app/output/` 产物路径，并自动填充 `sources`、`uncertainty`、`change_records` 后写入 `result.json`。

### 步骤 3：审阅 stdout 摘要并收尾
- 查看脚本打印的 JSON 摘要：若 `all_pass: true` 且 `output_contract_check.contract_satisfied: true`（或无 `output_contract`），**即可直接验收完成**——确认 `$OUTPUT_DIR` 下 `<file_name>`、`preflight.json`、`result.json` 均非空后直接汇总汇报。
- 若仅因 `case.json` 声明了自定义业务字段导致 `output_contract_check.missing` 非空，用 `--extra-fields` 补齐缺失字段并重跑一次，直至 `contract_satisfied: true`。
- 若 `all_pass: false`，读取 `$OUTPUT_DIR/preflight.json` 中的 `summary.failed_checks` 与对应 `details`：
  - 属于**输入本身不可满足的硬约束**（如内嵌低分辨率照片原生有效 DPI 低于要求、无压缩高 DPI TIFF 超出极小体积上限、环境缺少 `gs` 无法执行 `outline_fonts: true`、含不可渲染 PUA 字符、或环境缺失必需第三方库）时，**必须诚实保留 `all_pass: false` 及 `partial`/`failed` 状态**。
  - 属于可修复的调用或路径问题时，修正后重跑并生成新的真实预检报告。

## 2. 运行依赖与降级约定

- **必需依赖**：Python 3.9+、`matplotlib`、`Pillow`（`PIL`）、`numpy`。若容器缺失必需包，脚本会在参数解析后优雅降级，输出结构化 JSON 错误并诚实写入 `preflight.json`（`all_pass: false`）与 `result.json`（`status: "failed"`，含 `missing_dependencies`），退出码 `2`。
- **可选增强工具**（缺失时自动纯 Python 回退）：`PyMuPDF`（`pymupdf`/`fitz`）、`pypdf`、`pdftoppm`、`Ghostscript`（`gs`/`gswin64c`）。

## 3. 严禁事项、边界与预算纪律

- **禁止造假预检**：所有 `measured` 与 `pass` 必须来自磁盘实际生成文件的真实读取，绝不篡改报告。
- **禁止伪造分辨率**：不得将修改文件头 DPI 标签或插值放大谎称为“恢复原生高分辨率细节”。
- **禁止虚报外部软件兼容**：未实际运行 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等软件时，绝不声称已验证其兼容。
- **不改科学内容**：不新增科学数据分析，不修改原始数据数值，不重绘科研结论。
- **预算与工具纪律**：目标 `<= 5` 次工具调用完成常规案例。命令退出 `0` 且 `all_pass: true` 时**不要**去 grep 或通读 `$SKILL_DIR/scripts/*.py`；**严禁**对 `.tif`/`.pdf`/`.png` 等二进制文件调用 `read_text_file`。

详细字段映射、解析优先级、预检口径与限制见 [references/export-specs-and-checks.md](references/export-specs-and-checks.md)。
