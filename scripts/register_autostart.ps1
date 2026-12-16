#Requires -Version 5.1
<#
.SYNOPSIS
  Non-admin per-user auto-start + 5-minute watchdog registration for AiLabWorker (GPT-DEV-038).

.DESCRIPTION
  Generates the Task Scheduler XML through `python -m worker.autostart --task-xml`
  (per-user task: LogonType=InteractiveToken, RunLevel=LeastPrivilege,
  MultipleInstancesPolicy=IgnoreNew, logon trigger with a 5-minute repetition).
  It never elevates, never installs a service, never opens a port and never
  downloads anything.  The task only runs `pythonw.exe -m worker.autostart --run`,
  which honours the STOP file and bounds restarts (circuit opens after the limit).

  Nothing is registered unless -Install (or -Remove) is given; -DryRun only
  writes/validates the XML and prints the planned schtasks.exe command.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -DryRun
  powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -DryRun -XmlOut "$env:TEMP\AiLabWorker-task.xml"
  powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Install
  powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Remove
#>
[CmdletBinding()]
param(
  [string]$WorkDir = (Join-Path $env:LOCALAPPDATA "AiLabWorker"),
  [string]$ConfigPath = "",
  [string]$TaskName = "AiLabWorker",
  [int]$IntervalMinutes = 5,
  [string]$PythonExe = "pythonw.exe",
  [string]$XmlOut = "",
  [switch]$DryRun,
  [switch]$Install,
  [switch]$Remove
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
if (-not $ConfigPath) { $ConfigPath = Join-Path $WorkDir "config.json" }
if (-not $XmlOut) {
  if ($DryRun) { $XmlOut = Join-Path $env:TEMP "$TaskName-task.xml" }
  else { $XmlOut = Join-Path $WorkDir "autostart_task.xml" }
}

Write-Host "AiLabWorker autostart registration (non-admin, per-user)"
Write-Host "  task name : $TaskName"
Write-Host "  interval  : every $IntervalMinutes minute(s) after logon (watchdog)"
Write-Host "  work dir  : $WorkDir"
Write-Host "  config    : $ConfigPath"
Write-Host "  xml       : $XmlOut"
Write-Host "  admin     : not required (no elevation, no service, no port, no download)"

if ($Remove) {
  $removeArgs = @('/Delete', '/TN', $TaskName, '/F')
  if ($DryRun) {
    Write-Host "`n[DRY RUN] schtasks.exe $($removeArgs -join ' ')"
    exit 0
  }
  & schtasks.exe @removeArgs | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "schtasks.exe /Delete failed (exit $LASTEXITCODE)" }
  Write-Host "Removed per-user task '$TaskName'."
  exit 0
}

# 1) Generate the task XML with the Python module (validates its own inputs).
$xmlParent = Split-Path -Parent $XmlOut
if ($xmlParent -and -not (Test-Path -LiteralPath $xmlParent)) {
  New-Item -ItemType Directory -Force -Path $xmlParent | Out-Null
}
$python = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $python) { throw "python 이 PATH 에 없습니다. Python 3 설치 후 다시 실행하세요." }
$genArgs = @(
  '-m', 'worker.autostart', '--task-xml',
  '--task-name', $TaskName,
  '--work-dir', $WorkDir,
  '--config', $ConfigPath,
  '--python-exe', $PythonExe,
  '--interval-minutes', "$IntervalMinutes",
  '--xml-out', $XmlOut
)
Push-Location -LiteralPath $repoRoot
try {
  & $python.Source @genArgs | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "worker.autostart --task-xml failed (exit $LASTEXITCODE)" }
} finally {
  Pop-Location
}

# 2) Validate the generated XML locally (defence in depth before schtasks sees it).
[xml]$doc = Get-Content -Raw -LiteralPath $XmlOut
$xmlText = Get-Content -Raw -LiteralPath $XmlOut
if ($xmlText -match 'HighestAvailable') { throw "XML contains HighestAvailable — admin elevation is forbidden" }
if ($xmlText -notmatch '<RunLevel>LeastPrivilege</RunLevel>') { throw "XML RunLevel must be LeastPrivilege" }
if ($xmlText -notmatch '<LogonType>InteractiveToken</LogonType>') { throw "XML LogonType must be InteractiveToken" }
if ($xmlText -notmatch '<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>') { throw "XML MultipleInstancesPolicy must be IgnoreNew" }
if ($xmlText -notmatch 'worker\.autostart') { throw "XML action must run worker.autostart" }

$createArgs = @('/Create', '/TN', $TaskName, '/XML', $XmlOut, '/F')
$apply = [bool]$Install -and -not [bool]$DryRun
if (-not $apply) {
  Write-Host "`n[DRY RUN] XML generated and validated: $XmlOut ($($xmlText.Length) chars)"
  Write-Host "[DRY RUN] Planned registration command:"
  Write-Host "  schtasks.exe $($createArgs -join ' ')"
  Write-Host "[DRY RUN] Nothing was registered, started or changed."
  exit 0
}

# 3) Register as the current user (non-admin task: InteractiveToken + LeastPrivilege).
& schtasks.exe @createArgs | Out-Null
if ($LASTEXITCODE -ne 0) {
  Write-Warning "schtasks.exe /Create failed (exit $LASTEXITCODE). You can still run run_worker.cmd manually."
  exit 1
}
Write-Host "`nRegistered per-user task '$TaskName' (no admin, runs only for the current user)."
Write-Host "Stop : create $WorkDir\STOP  (or run .\run_worker.cmd --stop)"
Write-Host "Remove: powershell -ExecutionPolicy Bypass -File scripts\register_autostart.ps1 -Remove"
exit 0
