# SUBMISSION｜S06 科研绘图：规范导出与文件检查

## 好任务

本 Skill（`sci-artwork-export-preflight`）面向“科研绘图·规范导出与文件检查”中的**科研作图脚本到期刊投稿级图稿的自动化规范导出与磁盘实测预检**任务。

- **适用对象与场景**：面向使用 Python（`matplotlib`）绘制科研插图的研究者及自动化工作流。科研组通常已有提供 `make_figure()` 的作图脚本（默认按 6–7.5 英寸草图尺寸绘制，可能包含 import 期 `plt.rcParams` 修改、半透明填充与图元、细于下限的网格/刻度/误差棒/等高线/柱子边框、`imshow` 热图与颜色条、MathTeX 公式、多列图例及多子图），在投稿不同学术期刊时需要反复按各自的 TIFF/PDF/EPS 技术规范导出合规文件并逐项核验。
- **典型输入与期望产出**：
  - 输入为 12 字段技术要求 JSON（`journal`、`file_name`、`format`、`width_mm`、`max_height_mm`、`dpi`、`color_mode`、`compression`、`transparency_allowed`、`fonts`、`min_line_width_pt`、`max_file_size_mb`）以及返回 `matplotlib.figure.Figure` 的作图脚本。
  - 产出为写入输出目录的按 `file_name` 命名的真实导出图文件（单页 TIFF/PDF/EPS）、基于真实磁盘文件量测的预检报告 `preflight.json`（含 `file`、各必填 `checks.<k>` 的 `required`/`measured`/`pass` 及汇总 `all_pass`），以及平台约定 `result.json`。
- **明确不处理的情况**：不改动原图科学数据与实验结论，不修改输入作图脚本；不依赖 Ghostscript、Inkscape 或外部网络；不将改写文件头 DPI 或简单插值谎称为“恢复原生高分辨率摄影细节”；不虚报未实际运行过的外部商业软件（Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等）兼容性。
- **为什么值得做**：期刊投稿预检退稿高频源于四类隐蔽缺陷：1）使用 `bbox_inches='tight'` 破坏物理栏宽，或强行缩至单栏 85 mm 后标题、多列图例被裁切/遮挡；2）PDF/EPS 因脚本修改 `rcParams` 退回 Type 3 字体，或在无 Ghostscript 环境下无法实现 `fonts: "outline"` 全文字转曲；3）透明度展平容易遗漏空心标记 `/ca 0`、图例默认 `framealpha=0.8`、热图/颜色条或误乘 `alpha²` 导致置信带失真，细线加固容易漏掉 `Annotation.arrow_patch`、`Text.bbox_patch` 或排版后新生成的刻度；4）预检报告仅回显配置或字段格式不合规，未真正读取磁盘文件。将整套导出规范化与磁盘实测预检封装为离线零外部依赖的确定性 Skill，可稳定复用到任意科研作图脚本与期刊规范。

## 好作品

本 Skill 采用“精炼入口 `SKILL.md` + 根目录单一可执行入口 `export_artwork.py` + 同级模块化 `scripts/` 套件 + 技术参考文档”的清晰结构，全部为纯 UTF-8（无 BOM、LF 换行）文本文件，无二进制或图片文件，无任何凭据与本机路径：

- **目录与分工**：
  - `SKILL.md`：Skill 主入口（含有效 `name`/`description` YAML frontmatter），定义标准调用命令、核心处理与预检规则、降级约定与诚实红线。
  - `export_artwork.py`：根目录唯一运行时入口，直接兼容 `python -X utf8 export_artwork.py <要求.json> <作图脚本.py> <输出目录>`（并可选 `--case-json`/`--extra-fields`/`--no-reflow`/`--strict`）；延迟导入第三方库，缺依赖或运行失败时输出结构化 JSON 并诚实写出 `preflight.json`（`all_pass: false`）与 `result.json`。
  - `scripts/spec_parser.py`：解析并规范化 12 字段官方要求 JSON（包括 `transparency_allowed`、`fonts: "embed"|"outline"`、`color_mode`、`compression`、`min_line_width_pt`、`max_file_size_mb` 等）及常见嵌套变体，统一长度与体积单位并清理 `file_name` 路径。
  - `scripts/artwork_prep.py`：兜底可写 `MPLCONFIGDIR`，安全加载 `make_figure()` 并隔离作图脚本 import 期对 `savefig.bbox`、`savefig.dpi`、`pdf.fonttype`/`ps.fonttype`、细线默认值的修改；按 `width_mm` 与原图纵横比锁定画幅（不超过 `max_height_mm`）；大画幅缩单栏时平滑缩放字号，自动将越界多列图例重构为紧凑列数、拉回 `fig.legend`、消除标题与刻度碰撞；对全图及 MathTeX 非数学段做 `FT2Font` 逐字覆盖检查与按需 CJK 回退提升；对所有描边图元（含坐标轴、刻度、网格、误差棒、柱子与箱线边框、等高线、图例框与句柄、`Annotation.arrow_patch`、`Text.bbox_patch`）执行线宽下限加固及排版后二次复检；针对 `transparency_allowed: false`，TIFF 采用白底原生 Alpha 合成输出无 Alpha 通道像素，PDF/EPS 采用非重复乘算的精确白底混色公式（`c_out = alpha * c + (1 - alpha) * 1.0`）展平全部半透明图元与 colormap 颜色条；为 PDF/EPS 内嵌 `AxesImage`/`FigureImage` 启用重采样（`interpolation='none'` 切 `'nearest'`）以保证有效 DPI 达标。
  - `scripts/exporter.py`：纯 Python 离线多格式导出引擎（零 Ghostscript/Inkscape 依赖）。TIFF 按目标 DPI 精确整数像素原生渲染，支持 RGB、CMYK（系统 ICC 或 GCR 纯黑单 K）、Grayscale 及 LZW 无损压缩；PDF/EPS 保持真实矢量，`fonts: "embed"` 强制 TrueType（`fonttype=42`）嵌入，`fonts: "outline"` 通过 `matplotlib.textpath.TextToPath` 将全部普通文本、MathTeX、旋转标签与 Unicode/CJK 转为纯填充 Bezier 曲线（0 字体、0 可提取文字、0 细线描边）；PDF 在禁止透明模式下钩住 `GraphicsContextPdf.alpha_cmd` 消除空心标记（如 `boxplot` fliers）与无边填充产生的 `/CA 0`/`/ca 0`（同时绝不掩盖任何真实 `0 < alpha < 1` 半透明对象）。
  - `scripts/preflight_checks.py`：严格重新打开磁盘上实际生成的文件进行量测并生成合规 `preflight.json`（顶层 `file`、`checks`、`all_pass` 及 `diagnostics`）。TIFF 实测魔数、IFD 标签（`259`/`262`/`277`/`282`/`283`/`296`/`338`）与像素完整性；PDF 结合纯 Python 流解析与 `PyMuPDF`（`pymupdf`/`fitz`）及可选 `pypdf` 实测 `/MediaBox`、`get_drawings()` 真实描边线宽与透明度、全量 `/ExtGState`、`/SMask`、字体嵌入/转曲及可提取字符数、内嵌位图 `get_image_info` 有效 DPI 与渲染完整性；EPS 实测 `%%HiResBoundingBox`、Prolog `/FontType`、文本与色彩算子、`setlinewidth+stroke` 线宽及 `scale`/`colorimage` 内嵌位图有效 DPI。
  - `scripts/result_builder.py`：生成平台约定 `result.json`，对齐 `case.json` 的 `output_contract` 并联动状态。
  - `references/export-specs-and-checks.md`：字段规范、预检口径与能力边界参考文档。

- **复用方式**：面对任意新的作图脚本与期刊要求 JSON，直接执行 `python -X utf8 export_artwork.py <要求.json> <作图脚本.py> <输出目录>` 即可输出合规图文件与实测 `preflight.json`。

## 好效果

以下全部验证均在本地离线环境（Python 3.12，`matplotlib 3.11.2`、`Pillow 13.0.0`、`numpy 2.5.5`、`pymupdf 2.2`、无 Ghostscript/Inkscape；以及纯标准库 Python 3.14 环境）真实执行，并通过独立脚本与渲染 PNG 人工肉眼复检，无任何编造指标：

### 1. 官方公开样例验证（`fig_example.py` + `要求_示例A.json` / `要求_示例B.json`）

| 样例 | 目标规范 | 实测结果（独立读取磁盘文件 + 渲染预览复核） | 耗时 |
|---|---|---|---|
| 官方示例 A（`Figure2.tif`） | TIFF，85 mm（≤230 mm），600 DPI，RGB，LZW，禁透明，≤20 MB | **8/8 全部通过**（`all_pass=true`）：`85.01×55.80 mm`（2008×1318 px），`600.0 DPI`，`RGB` 无 Alpha 通道，`LZW`，`0.288 MB`，白底置信带颜色与原生合成一致，零裁切零重叠 | 5.10 s |
| 官方示例 B（`Fig2.pdf`） | PDF，89 mm（≤240 mm），300 DPI，禁透明，`fonts: "embed"`，线宽 ≥0.5 pt，≤5 MB | **7/7 全部通过**（`all_pass=true`）：`89.00×58.41 mm`，1 个嵌入式 `CIDFontType2` 字体（0 Type 3，108 可提取字符），PyMuPDF 实测最小描边 `0.5 pt`，0 `/CA<1`、0 `/ca<1`、0 `/SMask`，`0.0234 MB`，渲染图置信带色准与 TIFF 一致，零裁切 | 4.76 s |

### 2. 扩展场景与对抗回归验证（12 项全部通过）

- **PDF 纯 Python 转曲 + import 期 `rcParams` 篡改隔离**：含 `savefig.bbox='tight'`、`pdf.fonttype=3`、`lines.linewidth=0.2`、MathTeX（`$\Delta G$`、`mAh g$^{-1}$`）、希腊字母及中文标题 → 导出 `85.00 mm` PDF，独立 PyMuPDF 实测 `0` 字体、`0` 可提取字符、最小描边 `0.5 pt`、零透明，渲染预览文字曲线锐利完整（4.62 s）。
- **2×2 综合多元素 PDF（`178 mm`、`300 DPI`）**：含 `errorbar(0.25 pt)`、`fill_between(alpha=0.25)`、网格(`0.2 pt`)、双列图例、半透明柱状图、散点、25×25（`interpolation='none'`）与 100×100（`alpha=0.8`）热图及颜色条、等高线(`0.25 pt`)、`annotate` 箭头与文本框(`0.2 pt`) → 全项通过，4 幅内嵌位图独立实测均达 `306.0 DPI ≥ 300`，最小描边 `0.5 pt`，零透明（6.21 s）。
- **EPS `embed`（2×2 综合图，174 mm）与 EPS `outline`（`fig_example.py`，89 mm）**：`embed` 实测 Type 42 嵌入（0 Type 3）、最小描边 `0.5 pt`、内嵌位图 `303.0 DPI`（7.36 s）；`outline` 实测 0 `/FontType`、0 `show`/`glyphshow`、952 条字形 Bezier 曲线、最小描边 `0.5 pt`（4.56 s）。
- **高分辨率 CMYK / Grayscale TIFF**：双栏 `174 mm` 600 DPI CMYK LZW TIFF（4110×3014 px，`4.07 MB`，12.36 s）与单栏 `85 mm` 1200 DPI Grayscale TIFF（4016×2635 px，`0.34 MB`，7.35 s）均全部通过且远低于 120 s 限时。
- **单栏极限缩放（`7.5×4.2 in` 双子图 + 双列图例 → `85 mm` PDF）**：自动重构越界双列图例为紧凑单列并调整标题排版，实测 `85.00 mm`、`0.0 px` 溢出、`0` 文字碰撞，渲染图清晰无遮挡（10.29 s）。
- **复杂图元专项 PDF（`pcolormesh(alpha=0.5)` + `contourf(alpha=0.5)` + `violinplot` + `boxplot` 空心离群点 + `twinx` + 对数坐标次刻度 + 4 列 `fig.legend`）**：全项通过，PyMuPDF 最小描边 `0.5 pt`，0 `/CA<1`、0 `/ca<1`（含空心 `boxplot` fliers 零 `/ca 0`），颜色条与半透明图元同步白底混色。
- **透明度允许模式与对抗诚实拒收**：`transparency_allowed: true` 正常保留 PDF 透明；超小体积上限（`0.01 MB`）诚实判 `file_size_mb.pass=false`、`all_pass=false`；含不可渲染私用区字符（`\ue001`）诚实判 `fonts.pass=false`、`all_pass=false`；纯标准库缺依赖环境返回退出码 `2`、无 Traceback 且写出结构化 `preflight.json`（`all_pass=false`）。

- **已知限制**：
  1. **外部商业软件未实测**：环境未安装 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等软件，报告在 `not_tested_externally` 中诚实声明未执行此类测试。
  2. **无系统 CMYK ICC 时使用数学 GCR 转换**：CMYK 导出在缺少系统 ICC 文件时使用纯黑单 K（GCR）转换并在报告中注明方法，不宣称经过印刷机 ICC 软打样。
  3. **PDF/EPS 多层大面积半透明矢量重叠**：无透明模式下矢量图元按单层白底等效色（`c_out = alpha * c + (1 - alpha) * 1.0`）预混以保持 100% 矢量，多块大面积半透明填充彼此重叠处与像素级多层合成可能存在轻微色差。
  4. **极低原生分辨率摄影位图**：若输入脚本在 TIFF 中嵌入低像素摄影 RGB 图片，脚本不会通过插值放大掩盖原生细节不足，而会诚实预警/阻断。
