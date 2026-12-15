# 学术 PPT 模板与格式适配 · academic-template-fit 2.0

## 好任务

科研组改用学院或期刊模板时，最耗时的是确认每一页在换用真实母版后仍讲得清原来的结论。旧稿标题过长、模板版心变窄、暗底主题表格字色失效、页脚压盖模板底栏占位符、图片被裁掉坐标或误差线，都会改变观众读到的信息。本作品聚焦可复核的学术 PPT 模板迁移：将旧稿与论文证据迁入真实目标 `.pptx`/`.potx` 母版，保持母版/版式/主题字节级继承，并把新版页面、图表、交付契约与原始出处逐项对齐。

## 好作品

入口为 `SKILL.md`，内含最小输入、调用命令（统一 `python3 -B`）、非 PNG/JPEG 图像本地转换指引、示意输出与失败处理。Agent 读取实际任务和全文并编排 `plan.json`，由同目录纯 Python 3.9+ 标准库脚本（无需 pip 依赖）完成确定性执行：

- `deck.py inspect`：解析目标模板与起始稿的画布尺寸、主题字体配色、各母版/版式 `bg1`/`tx1`/`is_dark` 暗亮判定、无碰撞占位符 `idx` 与边界，以及起始稿的逐页文本、原生 `<a:tbl>` 表格二维结构、形状坐标/字号、备注、图片部件与图表路径。
- `deck.py build`：以目标模板为底包按真实关系重组页面（支持 `.potx` 自动转 `.pptx`、缺 `notesMaster` 自动补建、自定义交付文件名 `--name`/`--case`/`deliverable_filename`）；优先绑定或避让模板真实 `ftr`/`sldNum` 占位符；按主题暗/亮底自动生成高对比度（WCAG ≥4.5:1）原生比例列宽表格，且在宽表（≥7 列）下自动收紧单元格水平内边距并对无空格表头/数值单元格施加单行不破词水平宽度约束；多行图注自适应高度并在极小 `box` 边界安全外置/钳制而不崩溃；通过可达性裁剪剔除模板残留样页与媒体，并重开包校验母版/版式/主题字节一致，输出可编辑 PPTX、`evidence.json`、`replay.json` 与 `speaker.md`。
- `deck.py render`：以独立 LibreOffice 配置目录导出 PDF，配合 Poppler（缺 `pdftoppm`/`pdftotext` 时自动尝试 PyMuPDF 回退）生成逐页 PNG 并核对页数、文本、图数与字体表；缺导出器时诚实记录 `status="partial"` 与原因（退出码 `2`）。
- `deck.py finalize`：按 `case.json` 的 `output_contract` 自动映射顶层字段与诚实状态，装配 `result.json`（支持 `--patch` 补充特有字段与 `additionalProperties: false` 裁剪）。
- `verify.py`：完整解包 `required`/`required_keys`/`required_fields`/`fields`/`properties`、`expected_files`/`deliverable_filename`、`status_enum` 与 `additionalProperties`，分层输出阻断项（`errors`）与建议/降级项（`warnings`），区分诚实环境降级（`partial`）与伪报完成、缺文件或哈希篡改。

运行建议：核心脚本仅需 Python 3.9+ 标准库；Linux 渲染环境建议使用发行版提供的 LibreOffice Impress 7.4+、Poppler 工具、Fontconfig 及合规中英文字体（如 `fonts-noto-cjk`）。未支持的嵌入对象、原生动态图表与需原位保留的动画须按 `SKILL.md` 扩展路径单独处理。

## 好效果

1. **v1.0 本地合成与 PowerPoint 导出验证**：使用相同四页计划分别写入 4:3 与 16:9 模板，确认 PowerPoint 可正常打开并导出 PDF 与 8 张 PNG，母版/版式/主题字节一致、表格值与图片宽高比准确，压力用例 4/4 触发对应告警。
2. **v2.0 跨模型盲测与真论文压测加固（本地纯标准库 6 套件回归验证，Windows Python 3.14.6，`python -B`）**：
   - **Suite 1（暗底 16:9 模板 + `ftr`/`sldNum` + 缺省 `idx` + 两行图注）**：`inspect` 准确检出 `is_dark=true` 并为缺省 `idx` 的 `body` 分配无碰撞 `idx=1`；暗底表格改用深色高对比底纹（零 `<a:tint>`、WCAG 对比度 ≥4.5）；页脚自动绑定 `sldNum (idx=11)`（含文本+页码时双绑定 `ftr idx=10` + `sldNum idx=11`）且零压盖；两行中英图注 0 溢出；`changes`/`uncertainty` 在 `build` 与 `verify.py` 统一归类为建议/告警；伪报 `status="completed"` 被 `verify.py` 准确拦截（`rc=1`）。
   - **Suite 2（`.potx` 迁移 + 起始稿原生表解析 + 自定义契约）**：`inspect` 完整提取 `starting.pptx` 原生表格二维数组与形状坐标；`build --case` 自动生成 `presentation_final.pptx` 并完成 `.potx → .pptx` 主类型转换；`finalize` + `verify.py` 完整解包 `required_keys`/`expected_files`/`deliverable_filename`/`additionalProperties: false`/`status_enum`（零元键误报），缺预期文件或多余顶层键均准确阻断（`rc=1`）。
   - **Suite 3（极小 `box` + 非 PNG/JPEG 格式 + 无渲染器降级）**：`box=[40, 420, 200, 20]` 及底部/负尺寸极端框均不再崩溃（`rc=0`），安全外置图注并写入 `flags`；`.svg`/`.webp`/`.tif` 输出明确本地转换指引并优雅占位；无 LibreOffice 下 `render` 诚实返回 `rc=2`，诚实 `partial` 经 `verify.py` 返回 `status="partial"`（`rc=0`），`--strict-render` 严格阻断（`rc=1`）。
   - **Suite 4（原 4:3 正常 + 16:9 压力回归）**：原 4 页用例零 `flags`、亮底表格对比度 ≥4.5、母版/版式/主题字节不变，压力用例 4/4 告警零回归。
   - **Suite 5（完整渲染哈希与防篡改校验）**：模拟完整 PDF/PNG 导出后 `finalize` 输出 `status="completed"`、`verify.py --strict-render` 返回 `status="pass"`（`rc=0`），篡改 PDF/PNG/PPTX 任意 1 字节均被 `verify.py` 拦截（`rc=1`）。
   - **Suite 6（7×10 GLUE 超宽表头防破词回归）**：在 4:3 `.potx` 与暗底 16:9 双模板下，10 列 GLUE 基准表自动收紧水平内边距至 `2.5 pt` 并按无空格表头 token 预留列宽，`"Average"`、`"STS-B"`、`"MRPC"`、`"MNLI-(m/mm)"` 等全部单行不破词（`header_single_line_ok=true`, `flags=[]`, `advisories=[]`, WCAG ≥7.14:1）；对 12 列极端长表头安全降至 `12 pt` 并输出非阻断 `advisories`。

上述本地测试在无 LibreOffice 的 Windows 纯标准库沙箱完成，仅验证 OOXML 结构、对比度、契约解包、异常处理与防篡改逻辑，不替代平台 Linux 渲染环境实测；未获得组织方固定案例，不虚构官方评测分数或对比提分，正式效果以平台同条件评测为准。
