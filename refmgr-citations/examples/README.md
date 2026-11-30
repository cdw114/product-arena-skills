# 引用管理综合示例

用原稿、七条 BibTeX 记录和逐句判定复现编号同步、版本保留和证据核验。

```bash
python scripts/run_case.py --input examples/input --out examples/output --work examples/output/work --task "renumber+dedup+convert:gbt7714+verify+consistency" --claim-matches examples/model/claim_matches.json
```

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
