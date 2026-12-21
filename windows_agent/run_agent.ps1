# Starts Mimir's Windows agent: game-time watcher (warns via Mimir 15 min
# before the limit, closes games at it) and the pc.* tools. Exits if already up.
$here = $PSScriptRoot
if (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) {
  Write-Host "windows agent already running"; exit 0
}
Get-Content (Join-Path $here ".env") | ForEach-Object {
  $line = $_.Trim()
  if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
    $key, $value = $line.Split("=", 2)
    [Environment]::SetEnvironmentVariable($key.Trim(), $value.Trim(), "Process")
  }
}
Set-Location $here
uv run --no-project --python 3.11 --with-requirements requirements.txt python agent.py
