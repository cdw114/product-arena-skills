# 引用管理综合示例

用 [原稿、BibTeX 库和任务文件](input/) 以及 [逐句判定](model/claim_matches.json) 复现编号同步、版本保留和证据核验。可在独立工作目录复制这些输入结构来编写新任务。

| 输入情形 | 预期结果 |
|---|---|
| 原稿首段按 `[3]…[1]…[2,4]` 引用 | 首段改为 `[1]…[2]…[3,4]`，改稿文末列表与 `references_gbt7714.txt` 的每一行一致 |
| Brown 2020 的两条导出都指向 `arXiv:2005.14165` | 合并成一个预印本条目，合并依据含 `arxiv_exact` |
| Vaswani 2017 有会议正式版与 arXiv 版 | 条目各自保留，原稿的 `[1]` 和 `[5]` 分别解析到两个版本，关联见 `dedup.version_links` |
| 图 1 只给引用标记，缺少供比对的图 | `C006` 判为 `insufficient`，复核清单要求核对原图出处 |
| 原稿 `[7]` 在供应的文献库中找不到对应条目 | `U008` 带提示保留，结果为 `partial` |
| Transformer 架构舍弃循环结构 | `C002` 的判断带会议摘要摘录，只覆盖标记所对应的论断 |

示例用 [NeurIPS 2017 的论文条目](https://papers.nips.cc/paper_files/paper/2017/hash/3f5ee243547dee91fbd053c1c4a845aa-Abstract.html) 和 [arXiv 预印本](https://arxiv.org/abs/1706.03762) 区分两份出版记录。会议版 BibTeX 的摘要字段保存了示例用到的一段摘录。

使用同一份库可单独运行 `--task verify:doi`。在新输出目录运行时只生成 `result.json`。使用原稿运行 `--task renumber` 时生成改稿和同步文献表，证据待核对状态只在请求逐句检查时计算。

## 离线验收

在本次运行的独立工作目录执行下列命令。将绝对路径换成实际 Skill 位置，将 `./acceptance-01` 换成操作者指定的独立新目录（相对路径以当前目录为准）。

```sh
python -B "<Skill绝对路径>/scripts/check_example.py" "./acceptance-01"
```

该 [样例检查器](../scripts/check_example.py) 使用 Python 标准库运行主入口，写出 `commands.json`（命令、工作目录和退出状态）、`run.log`（主入口合并输出）、`check.log`（检查结果）、`work/` 与 `output/`。退出 0 表示样例重排、文末同步、去重、版本关联与复核状态符合预期。样例的 `output/result.json` 应为 `partial`。用户稿件按 [交付前自查](../SKILL.md#4-契约对齐与交付前自查) 核对。
