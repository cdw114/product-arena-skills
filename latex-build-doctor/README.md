# LaTeX 写作与编译

`latex-build-doctor` 处理多文件 LaTeX 工程的排版与构建。入口见 [SKILL.md](SKILL.md)，公式、表格与模板操作见 [写作与排版](references/writing-workflow.md)。

## 调用

需要 Python 3.8 或更新版本。PDF 编译还需要所选 TeX 引擎，文献与预览工具按工程需要使用。

```bash
python scripts/doctor.py --input path/to/project --out path/to/output --work path/to/scratch
```

- 评测项目读取输入目录中的 `case.json` 与 `task.md`。普通项目可用 `--project` 显式指定工程根目录。
- `--engine xelatex` 等选项覆盖自动识别。按模板指定的方式构建。
- `--no-build` 只查源码。手工排版后可以用 `--max-iter 0` 验证，保留修改后的源码。
- 使用独立的输出和临时目录。`fixed/`、`build/`、`preview/` 是每次运行会更新的交付目录。

## 任务与交付验收

版本 1.3.0 支持从任务清单核对源码证据、验证交付字段类型和文件、记录当前 PDF 的页面检查，并实跑交付包复编。完成稿件后按 [写作与验收](references/writing-workflow.md) 填写计划，再运行 `python scripts/delivery.py --out path/to/output --plan path/to/output_plan.json --verify-rebuild`。

## 阅读结果与复编

从 `report.md` 看根因、验证、未解决项。用 `fixes/changes.diff` 复核改动。交付源码放在 `fixed/`，构建成功时才记录并发布本轮 PDF。需要机器读取时，见 [结果契约](references/result-contract.md)。

把整个输出目录复制到目标机器，在其中运行 `python repro/build.py`，或在 Bash 中运行 `bash repro/build.sh`。脚本按记录中的命令从 `fixed/` 的干净副本生成 `rebuilt.pdf`。用 [构建配方](references/build-recipes.md) 核对引擎、源文件哈希和文献后端。

## 资料写作验收

从资料新建稿件及多篇交付见 [资料写作与证据核对](references/manuscript-workflow.md)。`scripts/manuscript.py` 检查实际引用、来源配额、字数、附录覆盖及当前版本事实审阅记录，并可从同一清单生成横向长表。资料写作计划加入 `manuscript` 后，交付状态同时取决于这些检查和独立复编。

v1.3.1 增加 UTF-8 异常定位、跨稿证据编号唯一性、已登记差值复算和生成附录逐行核对。
