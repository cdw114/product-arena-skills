# 资料写作与证据核对

适用于从论文 PDF、补充材料、更正或实验记录新建稿件。多个工程共享题面预算，先为全部工程留下可编辑稿，再核对定稿。先使用运行器已提供的引擎、字体和宏包编译中文最小样例。找不到 PATH 命令时检查已声明的工具路径，环境故障按实际错误记录。

读写 `.tex` 和 JSON 时显式指定 UTF-8。Windows 上用 Python `Path.read_text`、`Path.write_text` 的 `encoding` 参数，或给 PowerShell 的 `Get-Content`、`Set-Content` 显式传递 `-Encoding utf8`。保留原始字节副本或可回放补丁，改完核对实际 diff，再核对汉字数和 PDF 文本。脚本会定位无效 UTF-8、替换符及异常控制字符，能够解码的乱码仍需人工对照。

## 建立可定位的主张

交付可粘贴的 TeX 正文时，按题定格式写进源码。例如数值与单位要求不可断行，可用 `12~mm` 或原模板已有的单位宏。

按任务逐篇提取字数、定量结果、公式、表格、证据及来源类型要求。数量取自题面。每条证据在 evidence.json 的 entries 数组中记录 id、claim、file、source_kind、pdf_pages、locator、quote。source_kind 为 main、supplement 或 correction。pdf_pages 是从 1 开始的物理页码数组，跨页引文逐页列出。id 在整批稿件中唯一。

先选择将进入正文论证的证据。数字记录对象、单位、分母、比较对象、输入条件、实验或模拟、误差类型与原始精度。查看含上下标、负号和科学记数法的原页。自行计算写出输入与假设，保留舍入信息。模型数、训练集合、采样数和重复次数各有独立含义。

比较正文、图注或表中两个不同数值前，先核对它们是否描述同一个量，再换算到同一单位及参考零点。写出换算后的输入和差值。对时距，分别核对两个边界、序列采样间隔及图中绘制的时刻。遇到原文数值不一致时逐一定位，材料能确证时说明原因，否则保留差异。

每个主张附足以支持整句的引文。为摘录标单页前，在该物理页找齐首尾原词；句子跨越页脚或中间插有图注时，分列连续摘录和各自页码。较长句涉及多个来源时拆成可分别核对的主张。核对最高、最大、优于等比较词时，检查相关基线是否齐全，以及是否使用同一指标、数据集、输入和计算预算。明确分母是结构、配体对、目标、配方或实验次数。

核对公式的上下标时也要查看最终 PDF 的引文区。抽取文本可能把负指数压到基线；证据清单保留原始摘录，排印时对照原页恢复字形。

更正采用完整上下文核对。原先报告数、复核确认数和仍不确定数分别记录。修订正文和首报采用不同分母时，逐版给出能在交付物中查到的出处。更新后正文可以保留对历史结果的说明，不能仅凭旧数字出现就判定文件部分更新。未能确定材料版本时写明可确认的范围。

## 正文引用与自动附录

正文使用统一标记，例如在导言区定义 `\newcommand{\evidence}[1]{\textsuperscript{[#1]}}`，正文用 `\evidence{A-01,A-02}`。每条补充材料证据须实际支持引用它的正文主张。脚本兼容旧稿的明文证据编号，检查配额时排除摘要、表格和公式环境。正文使用位置由检查器输出的源文件行号产生，定稿后核对这些位置的语义。

独立多工程可先运行以下命令，错误及未验证项使退出码为 1。

```bash
python scripts/manuscript.py --out output --plan manuscript-plan.json --report work/manuscript-checks.json
```

计划示例中的数量仅演示任务配置。

```json
{
  "projects": [{
    "source": "paper/main.tex",
    "evidence": "paper/evidence.json",
    "minimum_evidence": 10,
    "minimum_supplementary": 2,
    "minimum_han": 1500,
    "maximum_han": 2200,
    "fact_review": "paper/fact-review.json"
  }],
  "appendix": "evidence-appendix/main.tex",
  "verify_generated_appendix": true
}
```

`--appendix-tex evidence-appendix/main.tex` 从同一证据清单生成横向 A4 的一张 longtable，用分组行区分稿件，续页重复表头。实际引用行号由源码计算，未引用的条目标明未引用并继续阻止定稿。生成后在批次计划中设置 `appendix` 和 `verify_generated_appendix: true`，逐行核对分组、证据内容、顺序和实际引用位置。手工维护的既有附录可沿用编号覆盖检查。调整列宽和页眉后仍须实编并查页。常见数学符号与上下标转为显式 TeX。

## 事实核对与状态

回原 PDF 对照每条主张的完整条件，核对所有比较表行、关键公式及更正。结构检查自动完成，语义判断由实际审阅记录。fact-review.json 记录当前稿件与证据文件哈希，格式如下。

```json
{
  "source_sha256": "当前 main.tex 的 SHA-256",
  "evidence_sha256": "当前 evidence.json 的 SHA-256",
  "checks": [{
    "id": "A-01",
    "outcome": "pass",
    "source_location": "原文.pdf，物理页 3，表 1",
    "explanation": "实际核对的主张、比较条件与原文关系"
  }]
}
```

未查到支持的项目用 pending，明确冲突用 fail。脚本核对记录是否完整和哈希是否仍对应当前文件。记录本身代表 Agent 的判断，原始来源仍应保留供复核。源码或证据变更后重新检查相应主张，再绑定新的哈希。

对正文自行计算并报告的差值，在 `fact-review.json` 的顶层 `difference_checks` 里记录同单位输入和稿件的实际结果。每个对象含 `id`、`minuend`、`subtrahend`、`result` 和 `unit`。`id` 指向该处实际使用的原始证据，数字可用十进制字符串。`tolerance` 可选，默认 0，舍入时按报告精度设置。检查器用十进制重算差值。原始取值、比较口径与单位换算仍由回看材料核对。

使用 doctor.py 的单工程交付，在 output_plan.json 中加 `manuscript` 对象，内容为上述计划。source 和 evidence 指向导出的 fixed/ 内文件。delivery.py 会自动运行检查，将失败和未验证项写入 acceptance.json、brief.json 和最终状态。资料写作还需实际完成 requirements、当前 PDF 的 page_reviews 和 `--verify-rebuild`，缺项降为 partial。

多工程由每个工程的 delivery 验收结果加上整批 manuscript 检查共同判断完成状态。完整交付需真实编译、独立复编、页面检查、证据覆盖和事实审阅全部完成。结构检查返回 checked 只表示该范围的核对完成。禁止仅凭编译返回码写整轮完成。

字数统一统计正文中的汉字，排除摘要、表格、公式和参考文献，并在报告中注明脚本口径。构建辅助文件写入工作目录，交付保留源码、必要资源、PDF 和实际构建日志。以当前生成的 LaTeX PDF 检查中文、公式编号、通栏表和附录各续页，按需修复影响阅读的越界。
