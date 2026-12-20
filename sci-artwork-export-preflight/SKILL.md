---
name: sci-artwork-export-preflight
description: 按给定 JSON 技术规范（TIFF/PDF/EPS 格式、物理尺寸、分辨率、色彩模式、压缩、字体嵌入或纯 Python 转曲、透明度白底拼合、最小线宽与文件大小）调用提供 make_figure() 的 matplotlib 作图脚本导出科研图稿，并对磁盘实际生成的文件执行逐项真实预检，输出目标图文件、preflight.json 与 result.json。
---

# 科研绘图：规范导出与文件检查 (`sci-artwork-export-preflight`)

在不改动科学数据与图稿内容的前提下，读取技术要求 JSON，安全调用提供 `make_figure()` 的 Python（`matplotlib`）作图脚本，按规范导出 `TIFF` / `PDF` / `EPS`，并对**磁盘上实际生成的文件**执行逐项实测预检，交付 `<file_name>`、`preflight.json` 与 `result.json`。全流程离线、零外部程序依赖（不依赖 Ghostscript / Inkscape），仅使用标准库及预装的 `matplotlib`、`numpy`、`Pillow`、`pymupdf`（`fitz`）、`pypdf`。

## 1. 标准调用

根目录 `export_artwork.py` 为唯一主入口，自动加载同级 `scripts/` 辅助模块，支持直接由自动化评测器或 Agent 调用：

```bash
python -X utf8 export_artwork.py <要求.json> <作图脚本.py> <输出目录>
```

可选参数（交互或容器带 `case.json` 时使用）：
- `--case-json <case.json>`：对齐平台 `output_contract` 并输出 `result.json`。
- `--extra-fields <JSON串或JSON文件路径>`：向 `result.json` 安全补充领域字段（禁止覆写 `all_pass`/`checks`/`summary`）。
- `--no-reflow`：关闭固定画幅防裁切/防重叠排版微调（默认开启，仅在检测到溢出、碰撞或图例越界时介入）。
- `--strict`：当 `preflight.json` 的 `all_pass` 为 `false` 时以退出码 `2` 结束。

## 2. 执行流程与核心规则

单次调用自动完成全部规范化导出与真实磁盘预检：

1. **规范解析（`scripts/spec_parser.py`）**：
   - 完整支持 12 字段官方要求 JSON：`journal`、`file_name`、`format`（`TIFF`/`PDF`/`EPS`）、`width_mm`（`±0.5 mm`）、`max_height_mm`、`dpi`（300–1200）、`color_mode`（TIFF：`RGB`/`CMYK`/`Grayscale`）、`compression`（TIFF：`LZW`/`null`）、`transparency_allowed`（布尔）、`fonts`（PDF/EPS：`"embed"` 或 `"outline"`；TIFF 为 `null`）、`min_line_width_pt`（PDF/EPS；TIFF 为 `null`）、`max_file_size_mb`（`1 MB = 1024×1024` 字节）。
   - 同时兼容嵌套及变体键名，并对 `file_name` 执行路径穿越清理。
2. **安全加载与规范化预处理（`scripts/artwork_prep.py`）**：
   - 导入 `matplotlib` 前自动兜底可写 `MPLCONFIGDIR`；加载作图脚本并调用 `make_figure()` 后立即重申导出参数（隔离 import 期对 `savefig.bbox='tight'`、`savefig.dpi`、`pdf.fonttype=3`、`ps.fonttype=3`、细线默认值的篡改），并为面向对象 `Figure()` 补挂 `Agg` 画布。
   - **物理尺寸与防裁切排版**：按 `width_mm` 与原图纵横比计算目标画幅（高度不超过 `max_height_mm`），严禁 `bbox_inches='tight'`；大画幅缩至单栏时平滑缩放字号并自动收敛越界多列图例、拉回 `fig.legend`、消除标题/刻度碰撞，确保文字、图例与坐标轴标题完整留在图幅内。
   - **字体与字形审计**：全图（含 `inset_axes`、`Axes3D`、MathTeX 非数学段）执行 `FT2Font` 逐字符覆盖检查，按需提升已安装 CJK/Unicode 回退字体，并拦截运行期缺字日志与告警。
   - **全图元最小线宽加固**：覆盖坐标轴边框、主/次刻度、网格、曲线、误差棒杆与端帽、柱状图与箱线图边框、等高线、散点描边、颜色条边框、图例框与图例句柄、`Annotation.arrow_patch` 及 `Text.bbox_patch`，并在排版后二次复检新生成刻度。
   - **白底等效透明度拼合**：`transparency_allowed: false` 时，TIFF 在白底上原生 Alpha 合成后输出无 Alpha 通道的 `RGB`/`CMYK`/`L` 像素；PDF/EPS 按 `c_out = alpha * c + (1 - alpha) * 1.0` 准确展平所有半透明图元（避免重复乘算 `alpha²`，对 `pcolormesh`/`scatter`/`contourf` 烘焙混色 `ListedColormap` 并同步颜色条），且消除空心标记和无边填充产生的 `/CA 0`/`/ca 0`。
   - **PDF/EPS 内嵌位图分辨率保障**：对 `AxesImage`/`FigureImage`（含热图与颜色条）启用矢量后端重采样（`interpolation='none'` 自动切为 `'nearest'` 保持像素块锐利），确保落盘内嵌位图有效 DPI 不低于要求。
3. **离线多格式导出（`scripts/exporter.py`）**：
   - **TIFF**：按目标 DPI 精确整数像素原生渲染，支持 `RGB`/`CMYK`（系统 ICC 或纯黑单 K GCR）/ `Grayscale`（BT.601 亮度）及 `LZW` 无损压缩，正确写入 DPI/色彩/压缩 IFD 标签。
   - **PDF / EPS**：保留真实矢量图元与单页结构；`fonts: "embed"` 强制嵌入非 Type 3 TrueType 字体（`fonttype=42`）保持文字可选中可搜索；`fonts: "outline"` 通过纯 Python `matplotlib.textpath.TextToPath` 将全部普通文本、MathTeX 公式、旋转标签与 Unicode/CJK 文字转为纯填充 Bezier 曲线（0 字体对象、0 可提取文字、0 Ghostscript 依赖、不引入细于下限的描边）。
4. **磁盘实测预检与报告（`scripts/preflight_checks.py`、`scripts/result_builder.py`）**：
   - 重新打开磁盘实际生成的图文件量测并写入 `preflight.json`，顶层包含 `file`、`checks`、`all_pass`（及 `summary`/`diagnostics`/`warnings`）：
     - 所有格式必含：`format`、`width_mm`（mm 数值）、`height_mm`（mm 数值）、`file_size_mb`（MB 数值）。
     - `TIFF` 必含：`dpi`（数值）、`color_mode`（`RGB`/`CMYK`/`Grayscale`）；要求 `LZW` 时含 `compression`。
     - `PDF`/`EPS` 必含：`fonts`（`embed`/`outline` 实测）、`min_line_width_pt`（pt 数值，融合内容流与 `PyMuPDF get_drawings`）；含嵌入位图时必含 `dpi`（位图有效分辨率数值）。
     - `transparency_allowed: false` 时必含：`transparency`（合规为 `"none"`）。
   - 同时输出 `result.json` 对齐平台约定与 `output_contract`。

## 3. 运行依赖与严禁事项

- **依赖与降级**：需 Python 3.9+ 及预装的 `matplotlib`、`numpy`、`Pillow`、`pymupdf`（`fitz`）、`pypdf`。缺失核心依赖时脚本不抛出未捕获异常，而是诚实写出 `preflight.json`（`all_pass: false`）与 `result.json`（`status: "failed"`），退出码 `2`。
- **禁止造假预检**：所有 `measured` 与 `pass` 必须来自磁盘实际文件的真实读取；导出未达标时必须诚实报告 `pass: false` 与 `all_pass: false`。
- **禁止伪造分辨率**：不得将改写文件头 DPI 标签或插值放大谎称为“恢复原生高分辨率摄影细节”。
- **禁止虚报外部软件兼容**：未实际运行 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等软件时，绝不声称已验证其兼容。
- **不改科学内容**：不新增科学数据分析，不修改作图脚本源文件与数据结果。

详细字段映射、预检口径与能力边界见 [references/export-specs-and-checks.md](references/export-specs-and-checks.md)。
