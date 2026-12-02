# 本地运行与验收

使用 Python 3.9 或更新版本。以下 PowerShell 命令从技能根目录执行。为 `$run` 填写操作者指定的独立目录的绝对路径。示例使用新目录，恢复实际任务时使用原目录。若 Python 命令名不同，把 `$python` 改为本机解释器路径。

```powershell
$run = '填写独立目录的绝对路径'
$python = 'python'
$logDir = Join-Path $run 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null

function Invoke-PolishingCheck([string]$stage, [string[]]$commandArgs) {
    $log = Join-Path $logDir "$stage.log"
    $record = Join-Path $logDir "$stage.json"
    $arguments = @('-B', 'scripts/run_case.py') + $commandArgs
    & $python @arguments *> $log
    $status = $LASTEXITCODE
    @{
        cwd = (Get-Location).Path
        executable = $python
        arguments = $arguments
        exit_code = $status
        output_log = $log
    } | ConvertTo-Json | Set-Content -LiteralPath $record -Encoding utf8
    if ($status -ne 0) { throw "$stage exited $status. See $log" }
}
```

## 验收随附示例

```powershell
$case = (Resolve-Path 'examples/split/case.json').Path
$work = Join-Path $run 'work'
$out = Join-Path $run 'output'
Invoke-PolishingCheck 'init' @('init', '--case', $case, '--work', $work, '--out', $out)
Copy-Item -LiteralPath 'examples/split/revised.md' -Destination (Join-Path $work 'revised.md')
Copy-Item -LiteralPath 'examples/split/ledger.json' -Destination (Join-Path $work 'ledger.json')
Invoke-PolishingCheck 'verify' @('verify', '--case', $case, '--work', $work, '--out', $out)
```

检查 `logs/verify.json` 的退出状态为 0，`output/result.json` 的 `status` 为 `complete`，成稿保留 A 组 12 mg、B 组 18 mg，台账有一条拆句记录。证据包括 `logs/*.json`、`logs/*.log`、`output/audit_report.json` 和输出成品。样例结论适用于这份短稿。

## 验收实际润色交付

将上面的 `$case` 换成本次案例绝对路径。按任务执行 `init`，验收前保存实际工作稿、[修改台账](edit-ledger.md)和要求的补充产物。初始化时可按 [Harbor 运行约定](harbor-runtime.md)追加 `--task-md`、`--source` 等参数。用上面的 `verify` 命令核对本次交付，复跑时用新阶段名保留每次日志。退出状态为 2 时，结合 `audit_report.json` 和 `result.json` 定位待处理项。最终仍需按题面对照全文，核实限定条件、主张和引文归属。普通直接交付的短稿可按 [SKILL.md](../SKILL.md) 人工复核。
