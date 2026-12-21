$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $PSScriptRoot
$agentDir = Join-Path $repo "windows_agent"
$envPath = Join-Path $agentDir ".env"

if (-not (Test-Path $envPath)) {
  Copy-Item (Join-Path $agentDir ".env.example") $envPath
  Write-Host "Created windows_agent\.env from example."
}

Get-Content $envPath | ForEach-Object {
  $line = $_.Trim()
  if ($line -and -not $line.StartsWith("#") -and $line.Contains("=")) {
    $key, $value = $line.Split("=", 2)
    [Environment]::SetEnvironmentVariable($key.Trim(), $value.Trim(), "Process")
  }
}

$agentPort = [Environment]::GetEnvironmentVariable("MIMIR_WINDOWS_AGENT_PORT", "Process")
if (-not $agentPort) { $agentPort = "8765" }
try {
  $health = Invoke-RestMethod -Uri "http://127.0.0.1:$agentPort/health" -TimeoutSec 2
  if ($health.ok -eq $true) {
    Write-Host "Mimir Windows agent is already healthy on port $agentPort."
    exit 0
  }
} catch {}

function Start-WslProxy {
  $proxyScript = Join-Path $agentDir "wsl_proxy.ps1"
  if (-not (Test-Path $proxyScript)) {
    return
  }

  $running = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($proxyScript) }
  if (-not $running) {
    Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
      "-NoProfile",
      "-ExecutionPolicy",
      "Bypass",
      "-File",
      $proxyScript
    )
    Write-Host "Started WSL proxy on the vEthernet adapter."
  }
}

function Get-UsablePython {
  $candidates = @()
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if ($cmd) {
    $candidates += $cmd.Source
  }
  $candidates += @(
    "$env:APPDATA\uv\python\cpython-3.11.15-windows-x86_64-none\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe",
    "$env:LOCALAPPDATA\Programs\Python\Python311\python.exe"
  )

  foreach ($candidate in $candidates | Select-Object -Unique) {
    if (-not $candidate -or -not (Test-Path $candidate)) {
      continue
    }
    if ($candidate -like "*\Microsoft\WindowsApps\python.exe") {
      continue
    }
    try {
      $version = & $candidate --version 2>&1
      if ($LASTEXITCODE -eq 0 -and ($version -match "Python")) {
        return $candidate
      }
    } catch {}
  }
  return $null
}

$python = Get-UsablePython

Push-Location $agentDir
try {
  Start-WslProxy

  if ($python) {
    $venvDir = Join-Path $agentDir ".venv"
    $venvPython = Join-Path $venvDir "Scripts\python.exe"
    if (-not (Test-Path $venvPython)) {
      & $python -m venv $venvDir
    }
    & $venvPython -m pip install --disable-pip-version-check -q -r requirements.txt

    $running = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
      Where-Object { $_.CommandLine -and $_.CommandLine.Contains("windows_agent") -and $_.CommandLine.Contains("agent.py") }
    if (-not $running) {
      $logDir = Join-Path $agentDir "logs"
      New-Item -ItemType Directory -Force -Path $logDir | Out-Null
      Start-Process -FilePath $venvPython -WindowStyle Hidden -WorkingDirectory $agentDir -ArgumentList @(
        "agent.py"
      ) -RedirectStandardOutput (Join-Path $logDir "windows_agent.stdout.log") -RedirectStandardError (Join-Path $logDir "windows_agent.stderr.log")
      Write-Host "Started Mimir Windows agent in the background."
    }

    for ($i = 0; $i -lt 10; $i++) {
      try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$agentPort/health" -TimeoutSec 2
        if ($health.ok -eq $true) {
          Write-Host "Mimir Windows agent is healthy on port $agentPort."
          exit 0
        }
      } catch {}
      Start-Sleep -Seconds 1
    }
    Write-Host "Mimir Windows agent start was requested, but health did not become ready yet."
    exit 1
  } else {
    Write-Host "Real Windows Python not found on PATH; using PowerShell fallback agent."
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $agentDir "agent_fallback.ps1")
  }
}
finally {
  Pop-Location
}
