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

## 阅读结果与复编

从 `report.md` 看根因、验证、未解决项。用 `fixes/changes.diff` 复核改动。交付源码放在 `fixed/`，构建成功时才记录并发布本轮 PDF。需要机器读取时，见 [结果契约](references/result-contract.md)。

把整个输出目录复制到目标机器，在其中运行 `python repro/build.py`，或在 Bash 中运行 `bash repro/build.sh`。脚本按记录中的命令从 `fixed/` 的干净副本生成 `rebuilt.pdf`。用 [构建配方](references/build-recipes.md) 核对引擎、源文件哈希和文献后端。

## 验证

```bash
python -B scripts/selftest.py
python -B scripts/selftest.py --real-tex
```

第二条需要 PATH 中有 pdfLaTeX、BibTeX 和常用宏包，检查连续报错修复、双栏表格调整、迁移后的交付包复编以及失败重跑的 PDF 来源。`examples/output/` 是旧版本的静态格式示例。`tests/fixtures/` 的日志用于回归测试。
