#Requires -Version 5.1
<#
.SYNOPSIS
  Non-admin installer for the AI R&D Lab local worker (v0.5, GPT-DEV-022).

.DESCRIPTION
  Copies the worker/ and lab/ Python packages into a dedicated folder under
  %LOCALAPPDATA%\AiLabWorker (no administrator rights, no Windows service, no
  firewall rule, no listening port). Creates a config.json from the example if
  one does not exist, and writes a run_worker.cmd launcher.

  The bearer token is NEVER written into config.json or any log. Put it into
  the environment variable named by config.token_env (default
  AI_LAB_WORKER_TOKEN) in your own user environment.

  Emergency stop: create the file STOP inside the work folder, or run
  run_worker.cmd --stop  (resume: run_worker.cmd --resume).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1 -DryRun
  powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1
  powershell -ExecutionPolicy Bypass -File scripts\install_worker.ps1 -CreateStartupTask
#>
[CmdletBinding()]
param(
  [string]$WorkDir = (Join-Path $env:LOCALAPPDATA "AiLabWorker"),
  [switch]$CreateStartupTask,
  [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$sources = @("worker", "lab")

Write-Host "AiLabWorker installer (non-admin)"
Write-Host "  source : $repoRoot"
Write-Host "  target : $WorkDir"
Write-Host "  admin  : not required (this script never elevates, opens no port, installs no service)"

foreach ($name in $sources) {
  $path = Join-Path $repoRoot $name
  if (-not (Test-Path -LiteralPath $path)) {
    throw "Missing source folder: $path (run this script from the repository checkout)"
  }
}

$planned = @(
  "create folders: target, target\logs, target\state, target\sandbox, target\locks",
  "copy Python packages: worker\, lab\ (excluding __pycache__)",
  "create config.json from worker\config.example.json if missing",
  "create run_worker.cmd launcher"
)
if ($CreateStartupTask) {
  $planned += "register per-user logon task 'AiLabWorker' (schtasks, no admin; best effort)"
}

if ($DryRun) {
  Write-Host "`n[DRY RUN] Planned actions:"
  $planned | ForEach-Object { Write-Host "  - $_" }
  exit 0
}

New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
foreach ($sub in @("logs", "state", "sandbox", "locks")) {
  New-Item -ItemType Directory -Force -Path (Join-Path $WorkDir $sub) | Out-Null
}

foreach ($name in $sources) {
  $source = Join-Path $repoRoot $name
  $dest = Join-Path $WorkDir $name
  New-Item -ItemType Directory -Force -Path $dest | Out-Null
  Get-ChildItem -LiteralPath $source -File -Filter "*.py" | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $dest $_.Name) -Force
  }
  if ($name -eq "worker") {
    Copy-Item -LiteralPath (Join-Path $source "config.example.json") -Destination (Join-Path $dest "config.example.json") -Force
  }
}

$exampleConfig = Join-Path $WorkDir "worker\config.example.json"
$configPath = Join-Path $WorkDir "config.json"
if (-not (Test-Path -LiteralPath $configPath)) {
  Copy-Item -LiteralPath $exampleConfig -Destination $configPath
  Write-Host "Created config.json from the example. Edit queue_url before first run."
} else {
  Write-Host "Kept existing config.json (not overwritten)."
}

$launcher = Join-Path $WorkDir "run_worker.cmd"
$launcherBody = @"
@echo off
setlocal
cd /d "%~dp0"
python -m worker.local_worker --config "%~dp0config.json" %*
"@
Set-Content -LiteralPath $launcher -Value $launcherBody -Encoding ASCII

$installed = Get-ChildItem -LiteralPath $WorkDir -Recurse -File |
  Where-Object { $_.FullName -notmatch "\\logs\\|\\state\\" } |
  Measure-Object
Write-Host "`nInstalled files: $($installed.Count) (no external downloads were made; nothing was installed system-wide)."

if ($CreateStartupTask) {
  $taskCommand = "pythonw.exe -m worker.local_worker --config `"$configPath`""
  try {
    & schtasks.exe /Create /TN "AiLabWorker" /SC ONLOGON /TR $taskCommand /F | Out-Null
    Write-Host "Registered per-user logon task 'AiLabWorker' (best effort, no admin)."
  } catch {
    Write-Warning "Could not register the logon task. Run run_worker.cmd manually instead."
  }
}

Write-Host @"

Next steps (one-time, minimum):
  1. Edit $configPath  -> set queue_url and worker_id.
  2. Set the token in YOUR user environment (never in files):
       setx AI_LAB_WORKER_TOKEN "your-worker-token"
     (config.json field token_env names this variable, default AI_LAB_WORKER_TOKEN)
  3. Offline check without network:
       & "$launcher" --status
  4. Single authenticated poll:
       & "$launcher" --once
  5. Continuous outbound polling:
       & "$launcher"

Emergency stop : create $WorkDir\STOP  (or run  & "$launcher" --stop)
Resume         : run  & "$launcher" --resume
Uninstall      : delete the folder $WorkDir (this script deleted nothing outside it)
"@
