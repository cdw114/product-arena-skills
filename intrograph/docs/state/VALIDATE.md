# 内置案例回归

使用 PowerShell，从 Skill 根目录（包含 `SKILL.md`）运行。将 `$runDir` 换成操作者指定的、Skill 目录之外的全新独立目录。需要可通过 `python` 调用的 Python 3。

```powershell
$runDir = 'D:/runs/intrograph-regression'
New-Item -ItemType Directory -Path $runDir -ErrorAction Stop | Out-Null
$pythonPath = (Get-Command python -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
$arguments = @('-B', 'src/reproduce.py', '--out-dir', $runDir)
@{ cwd = (Get-Location).Path; executable = $pythonPath; arguments = $arguments } |
    ConvertTo-Json | Set-Content -LiteralPath (Join-Path $runDir 'command.json') -Encoding utf8
& $pythonPath @arguments *> (Join-Path $runDir 'console.log')
$exitCode = $LASTEXITCODE
$exitCode | Set-Content -LiteralPath (Join-Path $runDir 'exit-status.txt')
Get-Content -LiteralPath (Join-Path $runDir 'results/selftest_summary.json')
```

检查退出状态为 0、汇总无 `fatal`、`passed` 等于 `total`，且 `defects_caught` 等于 `defects_declared`。可查看 `results/clean_en/` 的成稿与审计报告、`run.log` 和 `console.log`。回归结论仅适用于随包案例。实际交付按题面检查 `result.json` 中的状态、限制与主交付文件，并核对 `source-map.json` 和成稿复核记录。
