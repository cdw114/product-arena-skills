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
  - `SKILL.md`：Skill 主入口（含有效 `name`、`description` YAML frontmatter），显式声明运行依赖（`matplotlib`/`Pillow`/`numpy` 及可选增强库）、Harbor 容器标准路径约定（`/skills/weekly-skill`、`/input/`、`/app/output`）、标准命令、执行流程与诚实汇报边界。
  - `export_artwork.py` 与 `scripts/export_artwork.py`：运行时主入口，严格支持题面要求的 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>`（并可选支持 `--case-json`、`--no-reflow`、`--strict`）；采用延迟导入策略，先完成参数解析、配置解析与依赖探测，在缺少第三方库或运行异常时不裸抛 Traceback，而是输出结构化 JSON 错误并诚实落盘 `preflight.json`（`all_pass: false`）与 `result.json`（`status: "failed"`），同时根目录入口具备 `/skills/weekly-skill/scripts` 路径回退。
  - `scripts/spec_parser.py`：兼容扁平与嵌套字段的技术要求 JSON 解析器，统一 mm/cm/in/pt 物理尺寸（明确成对数组 > 带单位单边键 > 通用 `width`/`height` 优先级）、DPI、色彩模式、TIFF 压缩、字体/字号、透明度、线宽（含标量 `line_width` 如 `0.5` / `"0.5 pt"` / `"0.2 mm"` 自动映射为 `min_line_width_pt` 并记录 `parse_notes`）与文件大小约束。
  - `scripts/artwork_prep.py`：导入 `matplotlib` 前自动兜底可写 `MPLCONFIGDIR`（消除受限沙箱 `[WinError 5]` 缓存告警），以无头 `Agg` 后端与可编辑 TrueType 字体设置（`pdf.fonttype=42`、`ps.fonttype=42`）安全调用 `make_figure()`；对全部可见文本（含 MathTeX `$...$` 之外的纯文本段）执行面向实际主字体的 `FT2Font` 逐字符审计、按需为含 CJK/特殊字符的文本节点提升已安装回退字体（如 `Noto Sans SC`/`Microsoft YaHei`/`SimHei`，并在 `warnings` 如实披露，同时保持纯拉丁文本仍用请求的 `Arial` 等主字体）、全程捕获 `matplotlib` logger 与 Python warnings 缺字事件（彻底杜绝 CJK+MathTeX 豆腐块漏检）；执行字号与全图元线宽加固（曲线、坐标轴边框、刻度 `markeredgewidth`、图例框、Patch/Collection/箭头）、透明度展平（含背景混色与消除 PDF `/CA 0` 及 EPS 透明告警）、内嵌 `AxesImage` 原生有效 DPI 审计，以及**锁定精确物理画幅前提下的防裁切与防碰撞联合排版求解**（修复 `ax.title` 的 `clip_box=None` 纳入边界检查、采用 DPI 无关字号阈值 + 2D OBB SAT 避免斜体旋转刻度误报、对同行子图标题碰撞/过密自动等比微调字号或在触及 `min_font_size_pt` 下限时按非数学区空格安全换行，再配合迭代仿射内缩彻底消除越界裁切）。
  - `scripts/exporter.py`：多格式导出引擎。TIFF 支持精确整数像素渲染、透明底合成、GCR（纯黑单 K 通道）或系统 ICC 的 CMYK/Grayscale 转换及 LZW/Deflate/PackBits/无压缩导出；PDF 与 EPS 在保留矢量路径与嵌入式字体的基础上，支持 Ghostscript（存在时）以及无外部依赖的**纯 Python PDF/EPS `DeviceCMYK` 与 `DeviceGray` 色彩空间转换**（使用平衡括号词法扫描器保护 PDF 嵌套括号字面串、转义括号、十六进制串与 `%` 注释，同步更新间接 `/Length` 与调色板/图像流并重建精确 `xref`），并在所有导出绘制调用期间全程捕获 `matplotlib` 运行时缺字告警与日志事件。
  - `scripts/preflight_checks.py`：严格重新打开磁盘上实际生成的图文件进行实测：TIFF 读取魔数、IFD 标签（`259`/`262`/`277`/`282`/`283`/`296`/`338`）及像素非空白/四边 1px 边界裁切；PDF 使用同样的平衡括号词法扫描剔除字面串后解压内容流追踪图形状态栈（`q`/`Q`/`cm`/`w`/`gs`）实测描边线宽、矢量路径计数、`/ExtGState`/`/SMask` 透明度、`/Type /Font` 嵌入与 Type 3 / `LastResort` 缺字回退检测，并在环境具备 `PyMuPDF`/`pypdf`/`pdftoppm` 时执行真实渲染校验与 MuPDF 流警告拦截；EPS 解析 `%%HiResBoundingBox`、Prolog 嵌入 `/FontType`、正文色彩算子与 `setlinewidth+stroke` 线宽；对内嵌非热图位图（`not likely_data_matrix_heatmap`）在高分辨率目标下即使未显式指定 `embedded_image_min_dpi` 也默认以 `min(target_dpi, 300)` 作为原生有效 DPI 阻断下限（同时保留离散数据矩阵热图白名单不误杀）；将文本碰撞（`overlapping_text_pair_count > 0`）与全部静态/运行时/`LastResort` 缺字事件严格纳入 `visual_integrity.pass` 与 `fonts.pass` 硬判定。
  - `scripts/result_builder.py`：生成平台统一约定的 `result.json`，自动探测并按 `case.json` 中的 `output_contract`（支持 `required`/`required_keys`/`required_fields`/`fields`/`properties` 及 `artifacts`/`expected_artifacts`/`expected_files`/`output_files`/`files`）映射高频字段（含 `target_dpi`、`measured_dpi`、`physical_size_mm`、`validation_passed`、`export_summary` 等），当存在缺失字段或缺失必需产物时自动将 `status` 降级为 `"partial"` 并在 `status_reason` 如实披露。
  - `references/export-specs-and-checks.md`：字段映射、尺寸优先级、契约联动、实测口径与能力边界参考文档。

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

在真实测试与对导出 TIFF/PDF 渲染图的逐张人工视觉核查中，脚本已实际暴露并修复了 4 类渲染/解析隐患：多兆 EPS 十六进制像素块的正则回溯卡顿、matplotlib 3.11 EPS 末尾使用 `showpage` 而非 `%%EOF`、matplotlib 隐藏越界刻度标签（如热图 `-5`）造成的假重叠告警，以及纯 Python 重写 PDF 内容流时未替换间接对象 `/Length N 0 R` 导致 MuPDF 截断后半页画面（现已同步在预检中接入 MuPDF 流警告拦截）。

此外，针对多轮独立盲测与真数据压测（Track A 真实电催化双面板数据 + Track B 中文 MathTeX/极端长宽比/内嵌高低清图片对抗样例）检出的缺陷，已在 Windows 本地双环境（全栈虚拟环境 `matplotlib 3.11.2`/`Pillow 13.0.0`/`numpy 2.5.5`/`PyMuPDF 2.2`/`pypdf 7.4.0` 与纯标准库 Python 3.14.6，全程 `python -B` 沙箱执行）完成全量回归与逐图人工目检：
1. **纯标准库回归（`local_tests/run_windows_regression.py` 5/5 PASS + Track A Case 4）**：`--help` 退出码 `0`；缺依赖调用无 Traceback、退出码 `2` 并落盘结构化 `preflight.json`（`all_pass=false`）与 `result.json`（`status="failed"`）；`output_contract` 8/8 映射且缺项精准降级为 `"partial"`；标量 `line_width` 与平衡嵌套括号 PDF 词法扫描零回归。
2. **全栈真数据与对抗回归（`local_tests/run_v3_regression.py` 26/26 PASS）**：
   - **CJK + MathTeX 混合渲染与审计（P0）**：在 `font_family: "Arial"` 下导出中文+公式 PDF 与 TIFF，纯拉丁刻度保持 `ArialMT`，混合中文节点自动提升已安装 CJK 字体（`NotoSansSC-Regular` / `Microsoft YaHei`）并实测零 `LastResort`、零豆腐块（已人工目检 PDF/TIFF 渲染预览）且在 `warnings` 如实披露字体回退；对不可渲染的 PUA 字符与公式内中文 `$\mathrm{电催化}$` 负向测试精准检出 `missing_glyph_count=4`、`fonts.pass=false`、`visual_integrity.pass=false`、`all_pass=false`、`--strict` 退出码 `2`。
   - **固定画幅防碰撞排版与严格检测（P1-1）**：真实电催化双面板（85×65 mm，600 DPI CMYK LZW TIFF）自动微调同行子图标题字号（8.5→7.0/7.5 pt）消除标题碰撞并留出清晰间距（已人工目检 `v3_case1_tiff.png`），锁定 `min_font_size_pt: 8.0` 时自动安全双行换行并满足字号下限（已目检 `v3_case1_wrap.png`）；关闭 `--no-reflow` 时精准检出标题重叠与边缘裁切并判 `visual_integrity.pass=false`；180×45 mm 极端长宽比外置图例+32° 旋转刻度经 2D OBB SAT 判定零误报并全部通过（已目检 `v3_b2_wide.png`）；CMYK/Gray PDF 与 EPS+`case.json` 契约全通过。
   - **内嵌低清位图默认拦截（P1-2）**：600 DPI 目标下即使未显式指定 `embedded_image_min_dpi`，高分辨率内嵌图（`1559.8 DPI >= 300`）正常通过，低分辨率非热图位图（`150×100 px`，`57.8 DPI < 300`）直接触发 `resolution_dpi.pass=false`、`all_pass=false`、`--strict` 退出码 `2`，且不误杀离散数据矩阵热图。
   - **`MPLCONFIGDIR` 受限沙箱兜底（P2）**：未设置或故意指向不可写路径的 `MPLCONFIGDIR` 下，全部子进程 `stderr` 均零 `[WinError 5]` / `mkdir -p failed` 缓存告警。
   - **其他诚实拒收**：极小体积上限（`--strict` 退出码 `2`）与无 Ghostscript 时 `outline_fonts: true`（PDF/EPS 均 `fonts.pass=false`、`all_pass=false`）均如实判失败。
3. **提交包静态合规**：全包共 11 个纯 UTF-8（无 BOM）LF 文本文件，零 `__pycache__`/`.pyc`、零二进制、零凭据，全部 `.py` 语法编译通过。

- **已知限制与可能失败的场景**：
  1. **外部商业软件兼容性未实测**：本环境未安装 Adobe Illustrator、Adobe Acrobat Pro、Photoshop、CorelDRAW 等软件，预检报告固定在 `not_tested_externally` 中声明未做此类验证。
  2. **字体转曲（`outline_fonts: true`）依赖 Ghostscript**：若运行容器未安装 `gs`，无法将 PDF/EPS 字体转为轮廓路径，此时会保留嵌入 TrueType 字体并如实判定该项不通过。
  3. **缺少商业字体或系统 CMYK ICC 配置时的回退**：容器缺少指定商业字体时会回退到度量兼容字体并在 `warnings` 中披露；缺少 CMYK ICC 配置文件时采用纯黑单 K（GCR）数学映射而非 ICC 软打样。
  4. **无 Ghostscript 时重叠半透明矢量展平**：预混单色展平能 100% 保留矢量与无透明合规性，但当多个大面积半透明填充彼此重叠时，交叠区色彩与真实 Alpha 混合会有轻微差异。
  5. **尚未针对官方 Wenyon 公开数据集复测**：待本地 `bohr` 完成登录后，需拉取 `paper2arm-task-challenge-aa714625-3216da71@1` 并核对其中的 `environment/resources.yaml` 与可能包含的样例配置字段，进一步确认无遗漏键名。
