# 规范导出与文件检查技术参考

## 1. 模块分工

| 文件 | 职责 |
|---|---|
| `export_artwork.py` | 根目录唯一主入口（`python -X utf8 export_artwork.py <要求.json> <作图脚本.py> <输出目录>`），串联配置解析、作图加载、预处理、格式导出、磁盘实测预检与 `result.json` 生成 |
| `scripts/spec_parser.py` | 解析 12 字段官方要求 JSON 及嵌套/变体格式，统一长度（mm/cm/in/pt）、DPI、色彩模式、压缩、字体模式（`embed`/`outline`）、透明度、线宽与文件大小上限 |
| `scripts/artwork_prep.py` | `MPLCONFIGDIR` 兜底、安全加载 `make_figure()` 并隔离 import 期 `rcParams` 篡改、固定画幅尺寸锁定、单栏缩图字号平滑缩放与多列图例重构、防裁切/防重叠排版、`FT2Font` 逐字符审计与 CJK 回退、全图元最小线宽加固、白底等效透明度拼合、PDF/EPS 内嵌位图重采样启用 |
| `scripts/exporter.py` | 纯 Python 离线 TIFF / PDF / EPS 导出引擎（零 Ghostscript/Inkscape 依赖），支持 `TextToPath` 纯曲线转曲、PDF 零透明 `/ExtGState` 净化及纯 Python PDF/EPS 色彩空间转换 |
| `scripts/preflight_checks.py` | 严格重新打开磁盘实际文件执行逐项量测，按官方规范输出 `preflight.json`（含 `file`、`checks`、`all_pass` 与 `diagnostics`） |
| `scripts/result_builder.py` | 生成平台约定 `result.json`，自动解析对齐 `case.json` 中的 `output_contract` |

## 2. 技术要求 `<要求.json>` 字段规范

| 字段 | 含义与处理规则 |
|---|---|
| `journal` | 期刊名称备注（记录于元数据） |
| `file_name` | 目标导出文件名（含扩展名，自动清理前导 `/` 与 `..`） |
| `format` | `"TIFF"`、`"PDF"` 或 `"EPS"`（文件实际格式必须一致且仅单页；PDF/EPS 保持矢量，禁止整页栅格化） |
| `width_mm` | 目标宽度（mm，实测误差需在 `±0.5 mm` 内；禁止 `bbox_inches='tight'`） |
| `max_height_mm` | 高度上限（mm）；优先按原图纵横比由 `width_mm` 推导高度，超出上限时钳制在上限内 |
| `dpi` | 分辨率（300–1200）：TIFF 按该 DPI 真实渲染并写入 IFD DPI 标签；PDF/EPS 对嵌入位图（热图、颜色条等）启用重采样确保落盘有效 DPI 不低于该值 |
| `color_mode` | TIFF 生效：`"RGB"`、`"CMYK"` 或 `"Grayscale"` |
| `compression` | TIFF 生效：`"LZW"` 或 `null`（`null` 时默认采用无损 LZW 控制体积，且预检不强制输出 `compression` 项） |
| `transparency_allowed` | 布尔值；为 `false` 时禁止 Alpha 通道/半透明对象/软蒙版，按白底等效公式 `c_out = alpha * c + (1 - alpha) * 1.0` 拼合 |
| `fonts` | PDF/EPS 生效：`"embed"`（嵌入非 Type 3 TrueType 字体，文字可提取）或 `"outline"`（纯 Python `TextToPath` 全文字转曲，0 字体、0 可提取文字）；TIFF 为 `null` |
| `min_line_width_pt` | PDF/EPS 生效：文件内每条实际描边线宽（坐标轴、刻度、网格、误差棒、图例框与句柄、柱子/箱线边框、等高线、注释箭头与文本框等）均不细于该值（pt）；TIFF 为 `null` |
| `max_file_size_mb` | 文件大小上限（MB，按 `1 MB = 1024 × 1024` 字节计算） |

同时向后兼容嵌套包裹键（`export_spec`/`dimensions`/`resolution`/`compression`/`line_width` 等）及多单位字符串写法。

## 3. `preflight.json` 输出规范与实测口径

顶层包含 `file`、`checks`、`all_pass`（布尔值，仅所有检查项均为 `true` 时为 `true`），并附带 `summary`、`diagnostics`、`warnings`、`inspection_tools_used`、`not_tested_externally`。

每个检查项 `checks.<name>` 均为包含 `required`、`measured`、`pass`（布尔）的对象（附带 `method` 与 `details`）：
- **所有格式必含**：`format`、`width_mm`（mm 数值）、`height_mm`（mm 数值）、`file_size_mb`（MB 数值）。
- **`format == "TIFF"` 必含**：`dpi`（数值）、`color_mode`（`"RGB"`/`"CMYK"`/`"Grayscale"`）；当要求 `compression == "LZW"` 时必含 `compression`。
- **`format` 为 `"PDF"` 或 `"EPS"` 必含**：`fonts`（`"embed"` 或 `"outline"` 实测状态）、`min_line_width_pt`（pt 数值）；当文件内含嵌入位图时必含 `dpi`（位图有效分辨率数值）。
- **当 `transparency_allowed == false` 时必含**：`transparency`（实测无透明为 `"none"`）。

### 磁盘实测手段
1. **TIFF**：校验魔数与 `PIL.Image.open().load()` 单页可读性；读取 IFD 标签 `282`/`283`/`296`（DPI）、`259`（压缩编码）、`262`/`277`/`258`/`338`（色彩空间与 Alpha 通道）；以实际像素除以实测 DPI 换算物理毫米尺寸；检测像素非空白率与四边裁切。
2. **PDF**：校验 `%PDF-` 与 `%%EOF`；结合流感知间接对象解析、`PyMuPDF`（`pymupdf`/`fitz`）与可选 `pypdf` 实测单页 `/MediaBox`、矢量与 `get_drawings()` 真实描边线宽与透明度、全量 `/ExtGState` `/CA`/`/ca`、`/SMask`、`/Group /S /Transparency`、`get_fonts(full=True)` 与 `get_text()` 验证 `embed`（非 Type 3 可提取）或 `outline`（0 字体 0 文本）、以及 `get_image_info(xrefs=True)` 实测落盘嵌入位图有效 DPI。
3. **EPS**：校验 `%!PS-Adobe-` `EPSF` 头与 `%%EOF`；读取 `%%HiResBoundingBox`（回退 `%%BoundingBox`）；扫描 Prolog `/FontType` 与正文 `show`/`glyphshow` 核验 `embed` 或 `outline`；扫描 `setlinewidth`/`scale`/`stroke` 实测最小描边线宽；扫描 `scale` 与 `colorimage`/`image` 实测嵌入位图有效 DPI。

## 4. 能力边界与诚实原则

- **不伪造分辨率**：2D 标量科学数据热图（`ndim == 2`）允许在矢量后端重采样以达到目标位图有效 DPI；对于低像素 3D RGB 摄影位图，脚本不会将插值放大谎称为恢复原生细节，超低于下限时如实预警或判不通过。
- **不虚报外部软件兼容**：未实际运行 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等软件时，固定在 `not_tested_externally` 如实声明。
- **缺依赖优雅降级**：若运行环境缺少 `matplotlib`、`Pillow` 或 `numpy`，脚本捕获依赖缺失并输出结构化 JSON 错误及 `preflight.json`（`all_pass: false`），退出码 `2`。
