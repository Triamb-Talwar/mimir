$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
$companionScript = Join-Path $repo "scripts\start_companion_wsl.ps1"
$agentScript = Join-Path $repo "scripts\start_windows_agent.ps1"

$companionAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$companionScript`""
$agentAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$agentScript`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel LeastPrivilege

Register-ScheduledTask -TaskName "Mimir Companion WSL" -Action $companionAction -Trigger $trigger -Principal $principal -Force
Register-ScheduledTask -TaskName "Mimir Windows Agent" -Action $agentAction -Trigger $trigger -Principal $principal -Force

Write-Host "Installed startup tasks:"
Write-Host " - Mimir Companion WSL"
Write-Host " - Mimir Windows Agent"
