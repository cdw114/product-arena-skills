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

## 验证

```bash
python -B scripts/selftest.py
python -B scripts/selftest.py --real-tex
```

第二条需要 PATH 中有 pdfLaTeX、BibTeX 和常用宏包，检查连续报错修复、双栏表格调整、迁移后的交付包复编以及失败重跑的 PDF 来源。`examples/output/` 是旧版本的静态格式示例。`tests/fixtures/` 的日志用于回归测试。


## v1.2.2 验证

补丁回放与页面覆盖可分别通过 `selftest.py --git-diff`、`selftest.py --preview-test` 验证，后者需要 PyMuPDF。真实 TeX 回归仍使用 `--real-tex`。默认覆盖完整 PDF，也可按受影响页选择渲染。任务仅涉及已能编译稿件的排版时，可直接编辑副本，最后集中编译和独立复编。

评测预算按真实模型请求计数，缓存输入、普通输入、输出 token 和耗时分别记录。历史对照与新预算回归的记录放在工作区 `writing13-validation/`。

## 本地回归

在 PowerShell 中切到独立的工作目录，令 `$skill` 为技能根目录的绝对路径，`$run` 为操作者指定的、尚不存在的证据目录（其父目录应存在）。`$python` 用 `python` 或本机 Python 可执行文件的绝对路径。实编需要 PATH 中已有 pdfLaTeX、BibTeX 和构建所用宏包，补丁回放需 Git，页面预览回归需 PyMuPDF。可在单独启动的 PowerShell 中运行以下命令，将环境设置限于该会话。

```powershell
$cwd = (Get-Location).Path
New-Item -ItemType Directory -Path $run -ErrorAction Stop | Out-Null
$run = (Resolve-Path -LiteralPath $run).Path
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:LB_TEST_TMP = (New-Item -ItemType Directory -Path (Join-Path $run 'scratch')).FullName
$env:LB_REAL_TEST_DIR = Join-Path $run 'real-tex'
$env:LB_TEMPLATE_TEST_DIR = Join-Path $run 'template-delivery'
$env:TEXMFVAR = Join-Path $run 'texmf-var'
$env:TEXMFCONFIG = Join-Path $run 'texmf-config'
$env:TEXMFCACHE = Join-Path $run 'texmf-cache'
$env:VARTEXFONTS = Join-Path $run 'tex-fonts'
$env:TEXMFOUTPUT = $env:LB_TEST_TMP

$records = foreach ($test in @(
    @{ args = @('scripts/selftest.py', '--real-tex', '--git-diff', '--preview-test', '--verbose'); log = 'selftest.log' }
    @{ args = @('scripts/check_package.py', '--no-run'); log = 'check-package.log' }
)) {
    $pythonArgs = @('-B', '-X', 'utf8', (Join-Path $skill $test.args[0])) + $test.args[1..($test.args.Count - 1)]
    & $python @pythonArgs 2>&1 | Out-File -Encoding utf8 -LiteralPath (Join-Path $run $test.log)
    [ordered]@{ cwd = $cwd; argv = @($python) + $pythonArgs; exit_code = $LASTEXITCODE; log = $test.log }
}
ConvertTo-Json -InputObject @($records) -Depth 4 |
    Set-Content -Encoding utf8 -LiteralPath (Join-Path $run 'commands.json')
```

检查 `commands.json` 的两个退出状态和相应日志。实编回归保存 `real-tex/` 和 `template-delivery/`。可查看导出 PDF、`build/` 日志及 `acceptance.json` 的干净复编记录。包检查只核对文件、入口与资源上限，前一条命令已单独运行回归。当前稿件仍需用本轮源码和计划执行 [交付验收](references/writing-workflow.md)，查看实际页面并核对内容。

## 资料写作验收

从资料新建稿件及多篇交付见 [资料写作与证据核对](references/manuscript-workflow.md)。`scripts/manuscript.py` 检查实际引用、来源配额、字数、附录覆盖及当前版本事实审阅记录，并可从同一清单生成横向长表。资料写作计划加入 `manuscript` 后，交付状态同时取决于这些检查和独立复编。

v1.3.1 增加 UTF-8 异常定位、跨稿证据编号唯一性、已登记差值复算和生成附录逐行核对。
