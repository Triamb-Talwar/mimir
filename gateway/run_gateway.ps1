$ErrorActionPreference = "Stop"
# Idempotent: if a gateway is already listening on 8645, don't start a second
# one (which would crash-loop on the bound port). Prevents dogpiling when the
# autostart shortcut and a manual start both fire.
if (Get-NetTCPConnection -LocalPort 8645 -State Listen -ErrorAction SilentlyContinue) {
    Write-Output "gateway already running on 8645; exiting"
    return
}
Set-Location $PSScriptRoot\..
if (Test-Path "$PSScriptRoot\.env") {
  Get-Content "$PSScriptRoot\.env" | Where-Object { $_ -match "^[^#].*=" } | ForEach-Object {
    $k, $v = $_ -split "=", 2; [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim())
  }
}
# Self-healing: restart the gateway if it ever exits.
while ($true) {
  python -m uvicorn gateway.app:app --host 0.0.0.0 --port 8645
  Start-Sleep -Seconds 3
}
