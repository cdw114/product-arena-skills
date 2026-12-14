# SUBMISSION｜S06 科研绘图：规范导出与文件检查

## 好任务

本 Skill（`sci-artwork-export-preflight`）面向“科研绘图·规范导出与文件检查”中的**已有科研作图脚本到期刊投稿级交付物的自动化导出与真实文件预检**任务。

- **适用对象与场景**：面向使用 Python（`matplotlib`）生成科研插图的研究者与 AI Agent，在向学术期刊或出版系统投稿前，需要将同一份作图脚本按不同期刊或版面的技术规范导出为合规的 `TIFF`、`PDF` 或 `EPS` 文件，并逐项核验最终磁盘文件是否真正达标。
- **典型输入与期望产出**：
  - 输入为技术要求配置文件（JSON，涵盖目标文件名 `file_name`、格式、物理尺寸、分辨率 DPI、色彩空间、压缩方式、字体与嵌入、透明度、最小线宽、矢量保留与文件体积上限等）以及提供 `make_figure()`（返回 `matplotlib.figure.Figure`）的 Python 作图脚本。
  - 产出为写入指定输出目录的 3 类产物：按 `file_name` 命名的真实导出图文件（TIFF/PDF/EPS）、基于真实文件实测读取的预检报告 `preflight.json`（每项指标含 `required`、`measured`、`pass` 及汇总 `all_pass`），以及对齐平台约定与 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不新增或修改科研数据分析流程、不改动实验数据或重绘科研结论内容；不伪造分辨率（不将修改文件头 DPI 标签或插值放大谎称为“恢复原生高分辨率细节”）；不虚报未实际运行过的外部商业软件（如 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW）的兼容性。
- **为什么值得做**：科研图在交互窗口中看似正常，导出投稿文件时却高频出现“用 `bbox_inches='tight'` 导致物理尺寸偏离期刊单/双栏毫米要求、不用 tight 又导致外置图例或旋转刻度被裁切、默认 Type 3 字体或半透明图元被期刊拒稿、细线低于 0.5 pt 印刷断线、EPS 透明退化为不透明遮挡数据、预检脚本只回显配置而未核查真实文件”等顽疾。将导出规范化与磁盘级实测预检沉淀为可复用 Skill，能显著降低投稿返工风险并保证交付真实可验。

## 好作品

本 Skill 采用“精炼入口说明 + 职责清晰的可执行脚本套件 + 技术参考文档”的模块化设计，全包均为纯文本文件（无二进制与图片文件，无任何凭证信息）：

- **目录与分工**：
  - `SKILL.md`：Skill 主入口（含有效 `name`、`description` YAML frontmatter），向 AI 说明标准命令、四步执行流程、失败项诊断与诚实汇报边界。
  - `export_artwork.py` 与 `scripts/export_artwork.py`：运行时主入口，严格支持题面要求的 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>`（并可选支持 `--case-json`、`--no-reflow`、`--strict`）。
  - `scripts/spec_parser.py`：兼容扁平与嵌套字段的技术要求 JSON 解析器，统一 mm/cm/in/pt 物理尺寸、DPI、色彩模式、TIFF 压缩、字体/字号、透明度、线宽与文件大小约束。
  - `scripts/artwork_prep.py`：以无头 `Agg` 后端与可编辑 TrueType 字体设置（`pdf.fonttype=42`、`ps.fonttype=42`）安全调用 `make_figure()`；执行 `FT2Font` 字符表级缺字检测与自动回退、字号与全图元线宽加固（覆盖曲线、坐标轴边框、刻度 `markeredgewidth`、图例框、Patch/Collection/箭头）、透明度展平（含背景混色与消除 PDF `/CA 0` 及 EPS 透明告警）、内嵌 `AxesImage` 原生有效 DPI 审计，以及**锁定精确物理画幅前提下的迭代仿射内缩防裁切排版**（避免 `bbox_inches='tight'` 破坏物理尺寸）。
  - `scripts/exporter.py`：多格式导出引擎。TIFF 支持精确整数像素渲染、透明底合成、GCR（纯黑单 K 通道）或系统 ICC 的 CMYK/Grayscale 转换及 LZW/Deflate/PackBits/无压缩导出；PDF 与 EPS 在保留矢量路径与嵌入式字体的基础上，支持 Ghostscript（存在时）以及无外部依赖的**纯 Python PDF/EPS `DeviceCMYK` 与 `DeviceGray` 色彩空间转换**（同步更新间接 `/Length` 与调色板/图像流并重建精确 `xref`）。
  - `scripts/preflight_checks.py`：严格重新打开磁盘上实际生成的图文件进行实测：TIFF 读取魔数、IFD 标签（`259`/`262`/`277`/`282`/`283`/`296`/`338`）及像素非空白/四边 1px 边界裁切；PDF 解压内容流追踪图形状态栈（`q`/`Q`/`cm`/`w`/`gs`）实测描边线宽、矢量路径计数、`/ExtGState`/`/SMask` 透明度、`/Type /Font` 嵌入与 Type 3 检测，并在环境具备 `PyMuPDF`/`pypdf`/`pdftoppm` 时执行真实渲染校验与 MuPDF 流警告拦截；EPS 解析 `%%HiResBoundingBox`、Prolog 嵌入 `/FontType`、正文色彩算子与 `setlinewidth+stroke` 线宽，并在存在 Ghostscript 时执行真实渲染。
  - `scripts/result_builder.py`：生成平台统一约定的 `result.json`，自动探测并按 `case.json` 中的 `output_contract` 对齐必填字段与必需产物路径。
  - `references/export-specs-and-checks.md`：字段映射、实测口径与能力边界参考文档。

- **复用方式**：面对任意新案例，AI 只需运行 `python -B "$SKILL_DIR/export_artwork.py" <要求.json> <作图脚本.py> <输出目录>`，随后审阅生成的 `preflight.json` 与 `result.json`，针对可修复问题定位调整、对不可满足的输入硬约束诚实保留 `pass: false` 即可复用。

## 好效果

由于当前本地 WSL 环境的 `bohr` CLI 尚未登录（缺少 `~/.vouch/state.json`），题目附带的 Wenyon 公开数据集（`paper2arm-task-challenge-aa714625-3216da71@1`）尚未拉取。因此，以下验证全部基于自建的 10 组端到端与对抗样例（在 WSL Ubuntu-24.04、Python 3.11.15、`matplotlib 3.11.2`、`Pillow 13.0.0`、`numpy 2.4.6`、`pypdf 7.4.0`、`PyMuPDF 2.2` 隔离环境中实际执行，且未安装 `gs`/`pdffonts`/`pdftoppm`），不含任何编造分数或未执行的检查：

| 验证案例 | 目标配置要点 | 实测结果摘要 | 预期 vs 实际 `all_pass` |
|---|---|---|---|
| `case1_tiff_cmyk` | TIFF，89×65 mm，300 DPI，CMYK，LZW，禁透明，最小线宽 0.5 pt，含外置图例、旋转刻度与希腊/数学符号（α/β/Δ/μ/±/°/⁻²） | 实测 88.985×65.024 mm（1051×768 px @ 300 DPI）、CMYK、LZW、无透明通道、min_lw=0.5 pt、129.8 KB、0 裁切、0 缺字 | `true` / `true`（通过） |
| `case2_pdf_rgb` | PDF，174×85 mm，RGB，可编辑嵌入字体、禁 Type 3、展平透明、min_lw=0.5 pt，并附 `case.json` `output_contract` | 实测 174.0×85.0 mm、RGB、`CIDFontType2` 全嵌入、0 半透明/0 `/CA 0`、408 矢量路径算子、min_lw=0.5 pt、PyMuPDF 渲染 0 警告 0 裁切、`output_contract` 8/8 字段与 3/3 产物全齐 | `true` / `true`（通过） |
| `case3_pdf_cmyk` | PDF，140×80 mm，CMYK（无 Ghostscript 纯 Python 转换），含双面板与 `imshow` 热图 | 实测 140.0×80.0 mm、纯 `CMYK`（内容流与 Indexed 调色板全转换）、`pypdf` 与 `PyMuPDF` 均 0 警告打开并完整渲染双面板、min_lw=0.5 pt | `true` / `true`（通过） |
| `case4a_eps_rgb` | EPS，89×65 mm，RGB，嵌入字体，含半透明误差带与默认半透明图例 | 实测 89.0×65.0 mm（`EPSF-3.0`）、RGB、嵌入 `/FontType 42` 字体、展平 19 个透明图元实现 0 PostScript 透明告警、770 矢量算子、min_lw=0.5 pt | `true` / `true`（通过） |
| `case4b_eps_cmyk` | EPS，140×80 mm，CMYK，含双面板与 `imshow` 图像（约 2.66 MB） | 实测 140.0×80.0 mm、纯 `CMYK`（`setcmykcolor` + `4 colorimage`）、线性流式转换与解析秒级完成、min_lw=0.5 pt | `true` / `true`（通过） |
| `case5_tiff_gray600` | TIFF，85×55 mm，600 DPI，Grayscale，Deflate | 实测 85.005×54.991 mm、600 DPI、`GRAYSCALE`、Deflate（99.5 KB）、min_lw=0.5 pt、0 裁切 | `true` / `true`（通过） |
| `case6a_lowres_honest_fail` | 对抗测试：内嵌 120×90 px RGB 低分辨率照片但要求 `embedded_image_min_dpi: 300` | 如实检测原生有效分辨率 40.9 DPI < 300 DPI，`resolution_dpi.pass=false`、`all_pass=false`、`result.status="partial"`，并明确告警画布高 DPI 不能恢复原生细节 | `false` / `false`（诚实检出） |
| `case6b_size_honest_fail` | 对抗测试：无压缩 600 DPI TIFF 但设置极小上限 `max_file_size_kb: 50` | 未私自降 DPI 或改压缩，实测 8.14 MB 超限，如实输出 `file_size_bytes.pass=false`、`all_pass=false` | `false` / `false`（诚实检出） |
| `case7_mindep_pdf_cmyk` | 最小依赖测试：屏蔽 `pymupdf`/`fitz`/`pypdf` 仅保留 `matplotlib`+`Pillow`+`numpy` 跑 CMYK PDF | 纯 Python 导出与预检全部正常完成，`color_mode="CMYK"`、`all_pass=true`，且在 `not_tested_externally` 中诚实注明缺少外部 PDF 光栅化器 | `true` / `true`（通过） |
| `case8_nested_pdf_gray` | 嵌套 JSON 结构 + Grayscale PDF（120×75 mm）+ 指定 `Arial` 字体 | 正确解析嵌套字段，实测 120.0×75.0 mm、纯 `GRAYSCALE`、嵌入 `ArialMT`、`PyMuPDF` 完整渲染无警告 | `true` / `true`（通过） |

在真实测试与对导出 TIFF/PDF 渲染图的逐张人工视觉核查中，脚本还实际暴露并修复了 4 类隐患：多兆 EPS 十六进制像素块的正则回溯卡顿、matplotlib 3.11 EPS 末尾使用 `showpage` 而非 `%%EOF`、matplotlib 隐藏越界刻度标签（如热图 `-5`）造成的假重叠告警，以及纯 Python 重写 PDF 内容流时未替换间接对象 `/Length N 0 R` 导致 MuPDF 截断后半页画面（现已同步在预检中接入 MuPDF 流警告拦截）。

- **已知限制与可能失败的场景**：
  1. **外部商业软件兼容性未实测**：本环境未安装 Adobe Illustrator、Adobe Acrobat Pro、Photoshop、CorelDRAW 等软件，预检报告固定在 `not_tested_externally` 中声明未做此类验证。
  2. **字体转曲（`outline_fonts: true`）依赖 Ghostscript**：若运行容器未安装 `gs`，无法将 PDF/EPS 字体转为轮廓路径，此时会保留嵌入 TrueType 字体并如实判定该项不通过。
  3. **缺少商业字体或系统 CMYK ICC 配置时的回退**：容器缺少指定商业字体时会回退到度量兼容字体并在 `warnings` 中披露；缺少 CMYK ICC 配置文件时采用纯黑单 K（GCR）数学映射而非 ICC 软打样。
  4. **无 Ghostscript 时重叠半透明矢量展平**：预混单色展平能 100% 保留矢量与无透明合规性，但当多个大面积半透明填充彼此重叠时，交叠区色彩与真实 Alpha 混合会有轻微差异。
  5. **尚未针对官方 Wenyon 公开数据集复测**：待本地 `bohr` 完成登录后，需拉取 `paper2arm-task-challenge-aa714625-3216da71@1` 并核对其中的 `environment/resources.yaml` 与可能包含的样例配置字段，进一步确认无遗漏键名。
