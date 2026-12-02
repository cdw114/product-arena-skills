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

## 验收本次稿件

将本次输入的绝对路径赋给 $case，选择工作目录 $work 和输出目录 $out。初始化后按任务编辑工作稿和[修改台账](edit-ledger.md)，然后执行核对。

~~~powershell
Invoke-PolishingCheck 'init' @('init', '--case', $case, '--work', $work, '--out', $out)
# 在工作目录中保存本次改稿、台账及题面要求的附加材料。
Invoke-PolishingCheck 'verify' @('verify', '--case', $case, '--work', $work, '--out', $out)
~~~

查看运行日志、audit_report.json 与 result.json。退出状态为 2 时回读标出的差异，核对原文、成稿和适用条件。初始化的可选参数见[运行约定](harbor-runtime.md)。
