# 规范导出与文件检查技术参考

## 1. 模块分工

| 文件 | 职责 |
|---|---|
| `export_artwork.py` | 根目录 CLI 薄入口，转发至 `scripts/export_artwork.py`，保证两种路径调用完全一致 |
| `scripts/export_artwork.py` | 主入口，串联配置解析、作图加载、图稿预处理、格式导出、实测预检与 `result.json` 生成 |
| `scripts/spec_parser.py` | 兼容扁平/嵌套 JSON 结构的规范解析器，统一长度单位（mm/cm/in/pt）、DPI、色彩、压缩、字体、透明度、线宽与大小限制 |
| `scripts/artwork_prep.py` | `MPLCONFIGDIR` 兜底、无头安全加载 `make_figure()`、主字体与 MathTeX 逐字符缺字审计/按需 CJK 回退提升与运行期日志告警拦截、线宽下限加固、透明度展平、内嵌位图原生 DPI 审计、固定画幅防裁切与防碰撞联合排版求解 |
| `scripts/exporter.py` | TIFF / PDF / EPS 多格式导出引擎，含纯 Python PDF/EPS `DeviceCMYK` 与 `DeviceGray` 转换器 |
| `scripts/preflight_checks.py` | 严格基于磁盘真实文件的预检器（TIFF IFD/像素、PDF 流/字体/ExtGState/线宽/矢量、EPS DSC/PostScript 算子，可选 PyMuPDF/pypdf/Ghostscript 交叉渲染验证） |
| `scripts/result_builder.py` | 生成平台统一约定的 `result.json`，并自动解析对齐 `case.json` 中的 `output_contract` |

## 2. 支持的技术要求 JSON 字段

`spec_parser.py` 支持顶层字段，也支持包裹在 `requirements`、`spec`、`export_spec`、`export`、`target`、`output`、`figure`、`constraints` 等常见子对象中：

- **文件与格式**：`file_name` / `filename` / `output_file`（自动清理前导 `/` 与 `..` 路径穿越）；`format` / `file_format`（`TIFF`/`PDF`/`EPS`，未提供时按扩展名推断）。
- **物理尺寸**：`width_mm`、`height_mm`、`width_cm`、`height_cm`、`width_in`、`height_in`、`width_pt`、`height_pt`、`size_mm: [w, h]` 或 `{width, height}`、`size: "89x65 mm"`、`size_in: [w, h]`、`dimensions: {width, height, unit}`、`min_width_mm`、`max_width_mm`、`min_height_mm`、`max_height_mm`、`size_tolerance_mm`（默认 `0.5` mm）、`size_tolerance_pct`。**解析优先级**：显式成对数组/字符串 > 带单位单边键 > 通用 `width`/`height`。仅给出单边尺寸时，保持原图宽高比推导另一边。
- **分辨率**：`dpi`、`target_dpi`、`resolution_dpi`、`resolution: {min, max, target}`（支持 `">= 300 dpi"` 比较前缀）、`min_dpi`、`max_dpi`、`dpi_tolerance`（默认 `1.0`）、`embedded_image_min_dpi`（未显式指定时，若存在非热图内嵌位图且 `target_dpi >= 150` 或设置了 `min_dpi`，默认以 `min(target_or_min_dpi, 300)` 作为原生有效 DPI 阻断下限，离散 2D 数据矩阵热图即使含透明度展平仍保留原始 2D 分类不误杀）。
- **颜色模式**：`color_mode` / `color_space` / `colorspace`（`RGB`、`sRGB`、`AdobeRGB`、`RGBA`、`CMYK`、`Grayscale`/`Gray`/`L`/`B&W`/`黑白`/`灰度`；嵌套 `color: {mode}` 严格限定在子对象内解析，避免与顶层 `"mode"` 键冲突）、`background_color`（默认 `#FFFFFF`）。
- **压缩方式**：`compression` / `tiff_compression`（支持字符串、允许列表或嵌套对象 `{"method": "lzw"}`：`lzw`、`deflate`/`zip`/`adobe_deflate`、`packbits`、`none`/`raw`/`uncompressed`、`lossless`）。
- **字体**：`font_family` / `preferred_fonts`、`embed_fonts`、`editable_text`、`allow_type3_fonts`、`outline_fonts`、`min_font_size_pt`、`max_font_size_pt`（支持 `make_figure()` 内部调用 `plt.rcdefaults()` 后自动重申 Type 42 设置）。
- **透明度**：`transparency`（`flatten`/`none`/`preserve` 或布尔）、`allow_transparency`、`flatten_transparency`（完整展平 `Line2D` 含 marker RGBA、`Spine`、`Patch`、`Collection` 含 colormap 混色 `ListedColormap` 与 `colorbar.solids`、`Axes3D` 半透明面板、`AxesImage`、`Text` RGBA 色与 `bbox`、`Legend`）。
- **线宽**：`min_line_width_pt` / `min_linewidth_pt` / `min_stroke_width_pt`、`max_line_width_pt`，也兼容标量写法（如 `"line_width": 0.5` 或 `">= 0.5 pt"` / `"0.2 mm"`），覆盖全部子图、`inset_axes`、`Axes3D`、colorbar 与 reflow 后新生成刻度。
- **矢量与体积**：`preserve_vector`、`disallow_full_page_raster`、`max_file_size`（支持 `"5 MB"` / `"<= 10 MB"`）/ `max_file_size_mb` / `max_file_size_kb` / `max_file_size_bytes`。

## 3. `preflight.json` 结构与实测口径

每项检查均位于 `checks.<name>`，包含：
- `required`：规范要求值
- `measured`：从磁盘实际生成文件读取到的实测值
- `pass`：布尔单项通过状态
- `method`：实测所用的真实解析器或检查手段
- `details`：诊断说明

顶层字段包括 `file_name`、`file_path`、`format`、`checked_at`、`all_pass`（所有适用项全部通过时才为 `true`）、`summary`（`total_checks`/`passed_count`/`failed_count`/`failed_checks`）、`warnings`、`inspection_tools_used` 与 `not_tested_externally`。

### 关键实测规则
1. **TIFF**：通过魔数 + `PIL.Image.open().load()` 验证可读；从 IFD 标签 `282`/`283`/`296` 读取真实 DPI 并结合真实像素宽高换算物理毫米尺寸；从标签 `262`/`277`/`258`/`338` 读取颜色模式与通道；从标签 `259` 读取压缩编码；直接检查像素非空白率与四边 1px 边界裁切。
2. **PDF**：验证 `%PDF-` 与 `%%EOF`；以流感知扫描解析间接对象；解析 `/MediaBox`/`/CropBox` 换算毫米尺寸；解压页面内容流追踪图形状态栈（`q`/`Q`/`cm`/`w`/`gs`）并在实际执行描边算子（`S`/`s`/`B`/`B*`）时记录真实描边线宽（包括检测真正 `0 w` 极细线描边）；解析 `/Resources /ColorSpace`（支持 `/DeviceRGB`/`/DeviceCMYK`/`/DeviceGray`、`/ICCBased` `/N`、`/CalRGB`/`/CalGray`、`/Indexed` 及 `/Shading` 色彩空间，排除 `/SMask` 灰度通道干扰）；统计矢量路径与文字对象排除整页位图伪装；**逐条扫描全部内联与间接 `/ExtGState` 字典的 `/CA`/`/ca`（杜绝被首个 `/a0 << /CA 1 /ca 1 >>` 遮蔽）**、`/SMask` 与 `/Group /S /Transparency`；以空格容错语法检查全部 `/Type /Font`（兼容 Ghostscript 紧凑 `/Type/Font` 与 PDF 1.5+ `/ObjStm` 下 `PyMuPDF` 交叉回退）确认嵌入状态及无 Type 3/`LastResort` 字体。若环境安装了 `PyMuPDF`（`fitz`）或 `pdftoppm`，会额外实际渲染 PDF 检查像素完整度与边缘裁切。
3. **EPS**：验证 `%!PS-Adobe-` `EPSF` 头与 `%%EOF`；解析 `%%HiResBoundingBox`（回退 `%%BoundingBox`）；从 `%%BeginProlog` 提取嵌入字体与 `/FontType`；在 `%%EndProlog` 后的正文扫描 `setrgbcolor`/`setcmykcolor`/`setgray`/`colorimage` 及 `setlinewidth`+`stroke` 实测线宽。若环境安装了 Ghostscript（`gs`），会实际渲染 EPS 验证可渲染性与像素边界。

## 4. `result.json` 与 `output_contract` 对齐及状态联动

- `result_builder.py` 自动识别 `case.json` 中的 `output_contract`（支持 `required`/`required_keys`/`required_fields`/`fields`/`properties` 及 `artifacts`/`expected_artifacts`/`expected_files`/`output_files`/`files`），自动规范化 `/app/output/`、`output/`、`./` 产物路径前缀，自动对齐 `status` JSON Schema `enum`（如 `completed` vs `success`）与 `artifacts` 类型（`array` vs `object`），自动填充 `sources`、`uncertainty`、`change_records` 及高频实测指标，并支持通过 `--extra-fields` 安全注入特定业务补充字段。
- **状态硬联动**：若 `output_contract_check.missing` 非空或 `artifact_errors` 非空（排除即将落盘的 `result.json` 本身），即使图稿预检通过，`result.json` 也会将 `status` 从 `"success"` 自动降级为 `"partial"`，在 `status_reason` 明确列出缺失项，并置 `contract_satisfied: false`。
- **缺依赖优雅降级**：若运行环境缺少 `matplotlib`、`Pillow` 或 `numpy`，`export_artwork.py` 不会在顶层导入阶段直接裸崩，而是输出结构化 JSON 错误并写出 `preflight.json`（`all_pass: false`）与 `result.json`（`status: "failed"`、`missing_dependencies`），退出码 `2`。

## 5. 已知限制与诚实原则

- **字体替换与 CJK+MathTeX 审计**：若规范要求的商业字体（如 `Arial`、`Helvetica`、`Times New Roman`）在容器中未安装，脚本会自动回退到度量兼容字体；若已安装的主字体（如 `Arial`）缺少中文或特殊符号字形（含 MathTeX `$...$` 之外的中文段），会自动为该文本节点提升已安装的 CJK/Unicode 回退字体并在 `warnings` 如实披露；若仍存在任何缺字（或运行期触发 `matplotlib` 缺字日志/警告或 PDF 出现 `LastResort` 字体），则直接记入 `missing_glyphs` 并令 `fonts.pass`、`visual_integrity.pass` 与 `all_pass` 均判 `false`。
- **字体转曲（`outline_fonts: true`）**：需要环境提供 Ghostscript（`gs -dNoOutputFonts`）；无 `gs` 时无法将 PDF/EPS 字体转为纯路径，脚本会保留嵌入 TrueType 字体并如实将 `fonts.pass` 标为 `false`。
- **CMYK 色彩管理**：无系统 CMYK ICC 配置文件时采用纯黑单 K 通道（GCR）的数学 RGB→CMYK 转换，并在报告中注明方法，不宣称经过印刷机 ICC 软打样。
- **重叠半透明矢量展平**：在无 Ghostscript 的纯 Python 环境下，将半透明图元与局部背景预混为不透明纯色以保留 100% 矢量；若多块半透明填充区域彼此大面积重叠，交叠处的混合视觉与真正 Alpha 混合可能存在轻微色差。
