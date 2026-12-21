$ErrorActionPreference = "Stop"
# Idempotent: don't start a second brain if one already holds port 4096.
if (Get-NetTCPConnection -LocalPort 4096 -State Listen -ErrorAction SilentlyContinue) {
    Write-Output "brain already running on 4096; exiting"
    return
}
# Load brain env (provider API key, server password, gateway token)
if (Test-Path "$PSScriptRoot\.env") {
  Get-Content "$PSScriptRoot\.env" | Where-Object { $_ -match "^[^#].*=" } | ForEach-Object {
    $k, $v = $_ -split "=", 2; [Environment]::SetEnvironmentVariable($k.Trim(), $v.Trim())
  }
}
Set-Location C:\Users\you\Desktop\Mimir\opencode
# Self-healing: if the server exits/crashes, wait briefly and restart it, so a
# mid-session death never leaves Mimir "brain offline".
while ($true) {
  bun run --cwd packages/opencode --conditions=browser src/index.ts serve --port 4096 --hostname 127.0.0.1
  Start-Sleep -Seconds 3
}
