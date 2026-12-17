# 页级评分自检表与常见失败反例对照（16 项采分点可复用模板）

本清单与 `ppt-6ad93034` 评分细则 5 大维度 / 16 项核心采分点逐条对齐，供 Agent 在 `auto-build --plan-patch` 与 `quick-edit` 终验前执行页级自查，并可直接复用于科研组会、答辩与评审汇报质检。

---

## 一、16 项采分点逐条自查表

| 维度 | 采分点 | 交付自查标准（全部勾选方可晋级） | 工具/产物证据 |
|---|---|---|---|
| **实际效果** | 1. 任务完成度 | `/app/output/presentation.pptx` 原生可打开编辑；页数、页序、受众、语言、讲解总时长与 `case.json`/`slide-workorder.json` 精确一致；每页有演讲备注与合理秒数 | `presentation.pptx`, `speaker_notes.md`, `content_map` |
| **实际效果** | 2. 结果正确性 | 所有数值、百分比、$p$ 值、单位、不确定度、图号/表号与原文一致；零编造、零按印象取整；派生指标均经 Python 复算入账 | `audit_report.json` (`error_count == 0`), `evidence_ledger.json` |
| **实际效果** | 3. 结果完整性 | 完整覆盖六要素：论文主线、页结构与叙事角色、图表引用、讲解逻辑、模板约束、导出渲染 | `content_map`, `compliance_checks`, `render_report.json` |
| **实际效果** | 4. 结果可核验性 | 保留源文件指纹、页级证据映射、导出件、逐页 diff、版本台账与契约校验报告，支持独立复核与复跑 | `evidence_map.json`, `diff_from_prev.json`, `versions.json`, `replay_manifest.json` |
| **使用增益** | 5. 质量增益 | 每页围绕单一主张展开、≤5 条凝练要点、不堆段、图表原图/重绘边界清晰、深浅底表格 WCAG ≥ 4.5:1 | `visual_render_audit`, `low_table_contrast == 0` |
| **使用增益** | 6. 效率增益 | 新建走 2 步 `auto-build` + `< 1.5 KB` `--plan-patch`（防 16K 截断且保留原图/锚点）；改稿走 1 步 `quick-edit` | `plan_patch.json`, `plan.refined.json` |
| **使用增益** | 7. 增益可验证性 | 所有修改与质量门禁均有确定性 JSON/SHA-256 记录，可对照基线复现 | `diff_from_prev.json`, `audit_report.json` |
| **创新增益** | 8. 新增能力 | 具备纯标准库 OOXML 模板继承、外科式局部编辑零误伤、多源提取（PDF/JATS XML/LaTeX/DOCX/CSV/`material.json`）与像素渲染自检 | `scripts/*.py` |
| **创新增益** | 9. 方法改进 | ECMA-376 `<p:sldIdLst>` 排序、Lancet 中圆点小数+页码窗口防篡改、`< 1.5 KB` 局部无损补丁合并、3 类异常精确分桶 | `ooxml_core.py`, `render_audit.py`, `workflow_runner.py` |
| **创新增益** | 10. 创新证据 | 明确说明相对无 Skill 临时脚本的能力边界与本地真实论文可复跑验证记录（不编造平台分数） | `SUBMISSION.md` |
| **可靠体验** | 11. 调用与易用性 | `SKILL.md` 开篇即 2 条清晰主干（新建 `auto-build --plan-patch` / 改稿 `quick-edit`），参数直观 | `SKILL.md` |
| **可靠体验** | 12. 运行稳定性 | 纯 Python 3.9+ 标准库核心，`MPLCONFIGDIR` 自动兜底、`decimal.Overflow` 免疫、多轮不可变 `revNNN` 与一键 `rollback` | `versions.json`, `rollback_record.json` |
| **可靠体验** | 13. 异常处理 | `result.json` 与 `audit_report.json` 显式区分 `missing_materials`、`cannot_determine`、`execution_failures` 三类异常；无 LibreOffice 时记 `renderer_unavailable` 且绝不误降级 `status` | `exception_breakdown`, `references/exception-playbook.md` |
| **生态贡献** | 14. 文档完整性 | 入口规程、完整 JSON Schema、异常处理手册、页级金标准自检表、最小示例与 `SUBMISSION.md` 齐全且版本一致 | `SKILL.md`, `references/*`, `SUBMISSION.md` |
| **生态贡献** | 15. 资源可复用性 | 脚本、JSON Schema、页级自检表、反例对照表与最小示例不依赖个人私有路径，可直接跨项目复用 | `scripts/`, `references/`, `examples/minimal_example/` |
| **生态贡献** | 16. 分享推广价值 | 面向真实科研汇报/答辩/评审高频刚需，纯文本轻量合规包，公开 GitHub 仓库可免登录浏览 | `GITHUB_URL.txt`, `SUBMISSION.md` |

---

## 二、逐页金标准快检（每页 6 问）

1. **主张清晰吗？** 标题 + 副标题/主张句能否在 5 秒内说清本页唯一核心结论，且不与第 1 条要点逐字重复？
2. **密度克制吗？** 正文 ≤ 5 条短要点、无整段摘要粘贴、无截断残句或坐标轴碎词？细节是否已移入演讲备注？
3. **数字保真吗？** 每个百分比、$p$ 值、样本量、误差棒、单位是否与原文/物理页一致？派生增幅是否写入 `derived_calculations`？
4. **图合规吗？** 原图是否用 `cite_original` 锁定纵横比且保留坐标轴/图例/比例尺？重绘是否基于原文精确数值？是否严禁占位框与原始 `.pdf`/`.svg` 字节？
5. **版式稳吗？** 是否完整继承 `target-template.pptx` 母版/主题/版式？深浅底表格对比度 ≥ 4.5:1？图注不溢出、无元素重叠或外缘裁切？
6. **改动隔离吗？** 若为 `starting-deck.pptx` 局部编辑，未涉及页与母版/版式/主题 SHA-256 是否 100% 字节一致？锁定术语/符号违例是否为 0？

---

## 三、常见失败反例与正确修法对照（8 类高频坑）

| 常见失败反例（Bad） | 为什么丢分 | 正确修法（Good） |
|---|---|---|
| **1. 直接提交未改写的 `plan.draft.json`** | 段落切块上页、无学术主张提炼、触发 `SYNTHESIS_REMINDER` | 写 `< 1.5 KB` `plan_patch.json` 改写每页 `title`/`claim`/`bullets`/`notes` 后用 `auto-build --plan-patch` 合并构建 |
| **2. 单次重写 10 KB 完整 JSON 触发 16K 截断** | JSON 截断报语法错、丢失原图路径与页码来源、浪费轮次 | 用 `auto-build --plan-patch` 或 `patch-plan` 只覆写变动字段，无损保留其余字段 |
| **3. 凭印象写论文数字（如 `8.42%` 替代原文 `8.16%`）** | 事实正确性核心项扣分，被 `unverified_critical_metrics` 拦截 | 逐页核对 `sources/pdf/*_pages.txt` 或 `material.json` 原始数值，派生数用 Python 复算记入 `evidence_ledger.json` |
| **4. 编辑已有 `starting-deck.pptx` 时推倒重建** | 破坏原母版、动画、未改页排版，影响半径失控 | 改用 `quick-edit --source starting-deck.pptx --patch patch.json`，字节级保留未改页并产出 SHA-256 零误伤证明 |
| **5. 缺图时画空白占位框或目测位图重绘曲线** | 触发科研诚信红线与视觉失真 | 缺图记入 `missing_materials` 并改用原文核实表/文字；仅位图强制 `cite_original` 高清裁切并记入 `cannot_determine` |
| **6. 深色模板直接套默认浅底黑字表** | 对比度 1.1:1 不可读，触发 `low_table_contrast` 阻断 | 通过 `deck_builder`/`deck_editor` 的 `native_table` 自适应 WCAG ≥ 4.5:1 配色生成原生表 |
| **7. 交付文件名错写或把 `exceptions: []` 当错误** | 未命中 `/app/output/presentation.pptx` 或漏填官方 7 个根字段 | 使用 `auto-build` / `quick-edit` 默认输出 `presentation.pptx` + `presentation.pdf` + 全部官方根字段（`exceptions: []` 合法通过） |
| **8. 容器无 LibreOffice 时把 `status` 降成 `"partial"` 或伪造 PDF** | 误伤交付状态或触犯诚实红线 | 在 `export_artifact` 与 `exception_breakdown.execution_failures` 诚实记 `renderer_unavailable`，保持 `status: "completed"` 且绝不自绘假 PDF |
