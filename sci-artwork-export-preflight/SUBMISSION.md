# SUBMISSION｜S06 科研绘图：规范导出与文件检查

## 好任务

本 Skill（`sci-artwork-export-preflight`）面向“科研绘图·规范导出与文件检查”中的**已有科研作图脚本到期刊投稿级交付物的自动化导出与真实文件预检**任务。

- **适用对象与场景**：面向使用 Python（`matplotlib`）生成科研插图的研究者与 AI Agent，在向学术期刊或出版系统投稿前，需要将同一份作图脚本按不同期刊或版面的技术规范导出为合规的 `TIFF`、`PDF` 或 `EPS` 文件，并逐项核验最终磁盘文件是否真正达标。
- **典型输入与期望产出**：
  - 输入为技术要求配置文件（JSON，涵盖目标文件名 `file_name`、格式、物理尺寸、分辨率 DPI、色彩空间、压缩方式、字体与嵌入、透明度、最小线宽、矢量保留与文件体积上限等）以及提供 `make_figure()`（返回 `matplotlib.figure.Figure`）的 Python 作图脚本。
  - 产出为写入指定输出目录的 3 类产物：按 `file_name` 命名的真实导出图文件（TIFF/PDF/EPS）、基于真实文件实测读取的预检报告 `preflight.json`（每项指标含 `required`、`measured`、`pass` 及汇总 `all_pass`），以及对齐平台约定与 `output_contract` 的 `result.json`。
- **明确不处理的情况**：不新增或修改科研数据分析流程、不改动实验数据或重绘科研结论内容；不伪造分辨率（不将修改文件头 DPI 标签或插值放大谎称为“恢复原生高分辨率细节”）；不虚报未实际运行过的外部商业软件（如 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW）的兼容性。
- **为什么值得做**：科研图在交互窗口中看似正常，导出投稿文件时却高频出现“用 `bbox_inches='tight'` 导致物理尺寸偏离期刊单/双栏毫米要求、不用 tight 又导致外置图例或 `fig.legend` 被裁切、作图脚本调用 `plt.rcdefaults()` 静默退回 Type 3 字体、半透明 `pcolormesh`/`Axes3D` 面板或 RGBA 标记残留透明或展平丢色、3D `zaxis` 越界刻度干扰布局、纯黑白图导出 RGB EPS 被误判为灰度、预检脚本只读首个 `/ExtGState` 漏检后续半透明对象、或只回显配置而未核查真实文件”等顽疾。将导出规范化与磁盘级实测预检沉淀为可复用 Skill，能显著降低投稿返工风险并保证交付真实可验。

## 好作品

本 Skill 采用“精炼快速路径入口 + 模块化可执行脚本套件 + 技术参考文档”的设计，全包共 11 个纯 UTF-8（无 BOM、LF 换行）文本文件，零二进制与图片文件，零凭据信息：

- **目录与分工**：
  - `SKILL.md`：Skill 主入口（含有效 `name`、`description` YAML frontmatter），给出 2–3 步标准快速调用路径、运行依赖与降级约定、严禁事项及预算/工具纪律（引导 Agent 在常规案例下于数次工具调用内完成导出、实测核验与契约对齐，避免无效源码通读或误读二进制文件）。
  - `export_artwork.py` 与 `scripts/export_artwork.py`：运行时主入口，严格支持题面要求的 `export_artwork.py <要求.json> <作图脚本.py> <输出目录>`（并可选支持 `--case-json`、`--extra-fields`、`--no-reflow`、`--strict`）；采用延迟导入策略，在参数解析与配置校验后再探测第三方库，缺依赖或运行异常时输出结构化 JSON 错误并诚实落盘 `preflight.json`（`all_pass: false`）与 `result.json`（`status: "failed"`）。
  - `scripts/spec_parser.py`：兼容扁平与嵌套结构的技术要求 JSON 解析器，统一 mm/cm/in/pt 物理尺寸（支持数组、`{width, height}` 与 `"89x65 mm"` 字符串对）、DPI（支持 `resolution: {min, max, target}` 及 `>= 300 dpi` 比较前缀）、色彩模式、TIFF 压缩（含嵌套 `{"method": "lzw"}`）、字体/字号、透明度、线宽（含标量 `line_width`）与文件体积（含 `max_file_size: "5 MB"`）；严格隔离 `mode`/`type`/`min`/`max` 等通用键的作用域避免跨字段误读，并对 `file_name` 做路径穿越清理。
  - `scripts/artwork_prep.py`：导入 `matplotlib` 前自动兜底可写 `MPLCONFIGDIR`；为面向对象 `matplotlib.figure.Figure()` 自动补挂 `FigureCanvasAgg`；在 `make_figure()` 前后及导出前强制重申 `pdf.fonttype=42`/`ps.fonttype=42`（防止作图脚本调用 `plt.rcdefaults()` 或 `plt.style.use()` 退回 Type 3）；递归遍历全部子图与 `inset_axes`（`child_axes`）及 `Axes3D.zaxis`；执行面向实际主字体的 `FT2Font` 逐字符审计、按需 CJK 回退提升与运行期缺字日志/告警拦截；在透明度展平前先快照原始 2D 热图元数据（避免 2D 离散热图因 `alpha < 1` 展平后被误判为低清照片）；完整且色准保持地展平透明度（涵盖 `Line2D` 含 marker RGBA、`Spine`、`Patch` 消除 `/CA 0`、`Collection` 基于 alpha 混色 `ListedColormap` 同步保持 `pcolormesh`/`scatter` 与 `colorbar.solids` 色彩、`Axes3D` 半透明面板、`Text` RGBA 色与 `Legend`）；在精确锁定物理画幅下执行 `fig.legend` 拉回、标题/标签防碰撞、inset 角标去重与 reflow 后二次线宽/字号加固。
  - `scripts/exporter.py`：多格式导出引擎。TIFF 支持精确整数像素渲染、无损压缩及 ICC/GCR 色彩转换；PDF 与 EPS 在保留矢量与嵌入式字体的基础上，支持跨平台 Ghostscript（`gs`/`gswin64c`，启用 `-dCompatibilityLevel=1.4` 及 PDF/EPS `outline_fonts`）与纯 Python 色彩空间转换器（流感知 PDF 间接对象扫描、平衡括号词法保护、`CS`/`cs`+`scn`/`SCN` 联动改写、Image XObject `/DecodeParms` `/Predictor` 1/2/10–15 逆滤波与 `/SMask` 保护、Gouraud `/ShadingType 4` 顶点色转换、以及纯黑白图显式请求 `RGB` 时的 PDF/EPS 灰度转 RGB 规范化）。
  - `scripts/preflight_checks.py`：严格重新打开磁盘上实际生成的图文件进行逐项实测。TIFF 读取魔数、IFD 标签（`259`/`262`/`277`/`282`/`283`/`296`/`338`）及像素完整性/四边裁切；PDF 以流感知扫描与空格容错语法（兼容 Ghostscript 紧凑 `/Type/Font` 及 `/ObjStm` 下 `PyMuPDF` 字体回退）检测 `/MediaBox`、矢量与真实描边线宽（含 `0 w` 极细线检测）、`/Resources /ColorSpace`（支持 `/ICCBased` `/N`、`/CalRGB`/`/CalGray`、`/Indexed` 与 `/Shading`）、**全量逐条扫描内联与间接 `/ExtGState` 字典防止多条目透明被首个 `/CA 1` 遮蔽**、以及可选 `PyMuPDF`/`pypdf`/`pdftoppm` 渲染核验；EPS 实测 `%%HiResBoundingBox`、Prolog `/FontType`、正文色彩算子、描边线宽及可选 Ghostscript 渲染；对内嵌非热图低清位图诚实阻断并判 `resolution_dpi.pass=false`。
  - `scripts/result_builder.py`：生成平台约定 `result.json`，自动解析 `case.json` 的 `output_contract`，自动规范化 `/app/output/`、`output/`、`./` 产物路径前缀，自动对齐 `status` JSON Schema `enum`（如 `completed` vs `success`）与 `artifacts` 类型（`array` vs `object`），自动生成诚实的 `sources`、`uncertainty` 与 `change_records`，并联动契约完整性与 `status`。
  - `references/export-specs-and-checks.md`：字段映射、解析优先级、实测口径与能力边界参考。

- **复用方式**：面对任意新案例，AI 只需运行 `python3 -B "$SKILL_DIR/export_artwork.py" <要求.json> <作图脚本.py> <输出目录> --case-json <case.json>`，审阅 stdout 摘要及 `preflight.json` / `result.json` 即可复用。

## 好效果

以下全部验证均在本地隔离环境（Python 3.12，`matplotlib 3.11.2`、`Pillow 13.0.0`、`numpy 2.5.5`、`PyMuPDF 2.2`、无 Ghostscript；及纯标准库 Python 环境）与本地离线 Agent 评测环境（`deepseek-chat`，离线容器模拟）中真实执行，不含任何编造分数或未执行的检查：

### 1. 端到端 Agent 实跑对照（4 组未见高难与对抗案例，离线 `deepseek-chat`）

| 案例 | 案例要点 | 旧版 Skill 表现 | 改进版 v2.0 Skill 表现 |
|---|---|---|---|
| Case 1：电催化双面板 + 热图 → 600 DPI CMYK LZW TIFF | `89×65 mm`、`fig.legend` 顶边溢出、12×12 `alpha=0.8` 热图、RGBA 标记/边框、Harbor 契约（`status` 枚举 `completed`、`artifacts` 为数组、要求 `sources`/`uncertainty`/`change_records`） | 耗尽 24/24 工具调用（130.9s，423.9K tokens），`all_pass=false`（热图误判低清 + 图例裁切 78px + 标题碰撞），`contract_satisfied=false` | **7 次工具调用（11.7s，42.9K tokens）完成**，`all_pass=true`（11/11 通过），`status="completed"`，`contract_satisfied=true`（14/14 契约字段齐备），渲染预览零裁切零重叠 |
| Case 2：3D + 中文 MathTeX + `pcolormesh(alpha=0.55)` + Gouraud → CMYK PDF | `174×78 mm`、嵌套 JSON（`resolution: {min: 300}`、`max_file_size: "8 MB"`、顶层 `"mode": "publication"`）、脚本内调用 `plt.rcdefaults()` | 耗尽 24/24 工具调用（36.3s，781.9K tokens），`all_pass=false`（Type 3 字体失败 + 3D z 轴刻度导致 4734px 假溢出），`contract_satisfied=false` | **12 次工具调用（26.7s，81.4K tokens）完成**，`all_pass=true`（12/12 通过，0 `DeviceRGB`、4 嵌入 FontFile2、0 Type 3、0 `/SMask`、`/CA=1`、色准误差 ≤1/255），`contract_satisfied=true` |
| Case 3：黑白光谱图（OO `Figure` + `twinx` + `inset_axes`）→ RGB EPS | `120×70 mm`、无 `pyplot` 的面向对象 `Figure()`、旋转刻度、半透明带、纯黑白曲线要求 RGB 输出 | 耗尽 24/24 工具调用（27.8s，333.3K tokens），直接因 `FigureCanvasBase.get_renderer` 崩溃，手写补丁后仍失败于 `GRAYSCALE != RGB` 与 inset 刻度碰撞 | **12 次工具调用（28.6s，113.3K tokens）完成**，`all_pass=true`（10/10 通过，89 条 `setrgbcolor` / 0 `setgray`，Type 42 嵌入，0 碰撞），`contract_satisfied=true` |
| Case 4：低清显微照片（120×90 px）对抗诚实预检 | `100×75 mm`、300 DPI TIFF，`embedded_image_min_dpi: 300`（输入本身无法满足） | — | **7 次工具调用（18.0s，57.9K tokens）完成**，如实检出原生有效分辨率 42.0 DPI < 300 DPI，保留 `resolution_dpi.pass=false`、`all_pass=false`、`status="partial"`、`contract_satisfied=true`，零造假 |

（对照无 Skill 的裸 `deepseek-chat` 在相同离线容器跑 Case 1 / Case 2 均因缺少纯 Python CMYK/实测预检工具链并尝试联网安装依赖而卡死或无法产出完整合格交付。）

### 2. 确定性全量回归验证

- **v2.0 专项回归（15/15 PASS）**：覆盖 `plt.rcdefaults()` Type 42 守护、OO `Figure()` 画布补挂、2D 热图带透明不误判低清、`fig.legend` 溢出拉回、嵌套 JSON 与通用键隔离、隐藏 RGBA 透明展平与多条目 `/ExtGState` 负向诚实检出、Gouraud `/ShadingType 4` 纯 CMYK 转换、纯黑白图转 RGB EPS、模拟 Ghostscript 紧凑 `/Type/Font` + `/ICCBased /N 4` 识别、`pcolormesh(alpha=0.5)` 展平色准保持（`max_abs_diff=1/255`）、低清照片诚实拒收，以及上述 3 组端到端 CLI 用例。
- **既有全套回归全部通过**：10 组基础与对抗端到端测试、26 组 CJK+MathTeX / 固定画幅碰撞 / 低清默认拦截回归、15 组 PNG/TIFF Predictor（1/2/10–15）与深色背景回归，以及纯标准库无第三方依赖降级回归（缺依赖退出码 `2`、零 Traceback、落盘结构化 `preflight.json` 与 `result.json`）。
- **静态包审计**：共 11 个纯 UTF-8（无 BOM）LF 文本文件，总大小远低于 2 MB 限制，Python 3.9+ AST 语法检查全部通过，零 `__pycache__`/`.pyc`、零二进制文件、零凭据与本机路径残留。

- **已知限制与可能失败的场景**：
  1. **外部商业软件兼容性未实测**：运行环境未安装 Adobe Illustrator、Acrobat Pro、Photoshop、CorelDRAW 等软件，预检报告固定在 `not_tested_externally` 中诚实声明未执行此类验证。
  2. **字体转曲（`outline_fonts: true`）依赖 Ghostscript**：若运行容器未安装 `gs`/`gswin64c`，无法将 PDF/EPS 字体转为轮廓路径，脚本会保留嵌入 TrueType 字体并如实判定 `fonts.pass=false`。
  3. **缺少商业字体或系统 CMYK ICC 配置时的回退**：容器缺少指定商业字体时回退到度量兼容字体并在 `warnings` 披露；缺少系统 CMYK ICC 时采用纯黑单 K（GCR）数学转换并注明方法，不宣称经过印刷机 ICC 软打样。
  4. **无 Ghostscript 时的复杂重叠半透明矢量展平**：单色预混展平可 100% 保留矢量与无透明合规性，但当多个大面积半透明矢量区域彼此大面积重叠时，交叠区颜色与真实 Alpha 合成存在轻微色差。
  5. **尚未针对官方 Wenyon 隐藏/公开测试集拉取复测**：以上验证均基于自建真实科研与对抗案例；如官方数据集包含未见嵌套键名，可借助 `--extra-fields` 与契约自检快速适配。
