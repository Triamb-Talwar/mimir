$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$DataDir = Join-Path $Root "data"
$LogDir = Join-Path $Root "logs"
New-Item -ItemType Directory -Force -Path $DataDir, $LogDir | Out-Null

$Token = if ($env:MIMIR_SHARED_TOKEN) { $env:MIMIR_SHARED_TOKEN } else { "dev-mimir-token-change-me" }
$HostName = if ($env:MIMIR_WINDOWS_AGENT_HOST) { $env:MIMIR_WINDOWS_AGENT_HOST } else { "127.0.0.1" }
$Port = if ($env:MIMIR_WINDOWS_AGENT_PORT) { [int]$env:MIMIR_WINDOWS_AGENT_PORT } else { 8765 }
$QuotaSeconds = if ($env:MIMIR_PC_DAILY_QUOTA_SECONDS) { [int]$env:MIMIR_PC_DAILY_QUOTA_SECONDS } else { 7200 }
$GraceSeconds = if ($env:MIMIR_PC_GRACE_SECONDS) { [int]$env:MIMIR_PC_GRACE_SECONDS } else { 1800 }
$StatePath = Join-Path $DataDir "pc_game_state_ps.json"
$Processes = @("steam", "steamwebhelper", "RiotClientServices", "VALORANT-Win64-Shipping", "EpicGamesLauncher", "FortniteClient-Win64-Shipping", "cs2")
if ($env:MIMIR_GAME_PROCESSES) {
  $Processes = $env:MIMIR_GAME_PROCESSES.Split(",") | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_.Trim()) } | Where-Object { $_ }
}
$ClientProcesses = @("steam", "steamwebhelper", "RiotClientServices", "EpicGamesLauncher")
if ($env:MIMIR_CLIENT_PROCESSES) {
  $ClientProcesses = $env:MIMIR_CLIENT_PROCESSES.Split(",") | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_.Trim()) } | Where-Object { $_ }
}

function TodayKey { Get-Date -Format "yyyy-M-d" }

function Load-State {
  if (Test-Path $StatePath) {
    try { $state = Get-Content $StatePath -Raw | ConvertFrom-Json -AsHashtable } catch { $state = @{} }
  } else {
    $state = @{}
  }
  if ($state.date -ne (TodayKey)) {
    $state = @{
      date = TodayKey
      used_seconds = 0
      grace_used = $false
      grace_started_at = $null
      warned = $false
      blocked_until = $null
      events = @()
    }
  }
  return $state
}

function Save-State($state) {
  $state | ConvertTo-Json -Depth 8 | Set-Content -Path $StatePath -Encoding UTF8
}

function Running-Games {
  $all = Get-Process -ErrorAction SilentlyContinue
  $all | Where-Object {
    $isSteamGame = $false
    try {
      $isSteamGame = $_.Path -and $_.Path.ToLowerInvariant().Contains("\steamapps\common\")
    } catch {}
    $isExplicitGame = ($Processes -contains $_.ProcessName) -and -not ($ClientProcesses -contains $_.ProcessName)
    $isSteamGame -or $isExplicitGame
  } | ForEach-Object {
    $exePath = $null
    try { $exePath = $_.Path } catch {}
    @{
      pid = $_.Id
      name = "$($_.ProcessName).exe"
      exe = $exePath
      create_time = $null
    }
  }
}

function Status-Payload {
  $state = Load-State
  $games = @(Running-Games)
  $remaining = [Math]::Max(0, $QuotaSeconds - [int]$state.used_seconds)
  @{
    ok = $true
    service = "mimir-windows-agent-powershell"
    date = $state.date
    running_games = $games
    used_seconds = [int]$state.used_seconds
    quota_seconds = $QuotaSeconds
    remaining_seconds = $remaining
    grace_used = [bool]$state.grace_used
    grace_started_at = $state.grace_started_at
    grace_seconds = $GraceSeconds
    blocked_until = $state.blocked_until
    tracked_processes = @($Processes | ForEach-Object { "$_.exe" })
    client_processes = @($ClientProcesses | ForEach-Object { "$_.exe" })
    events = @($state.events)
  }
}

function Write-Json($ctx, $obj, [int]$status = 200) {
  $json = $obj | ConvertTo-Json -Depth 10
  $bytes = [Text.Encoding]::UTF8.GetBytes($json)
  $ctx.Response.StatusCode = $status
  $ctx.Response.ContentType = "application/json"
  $ctx.Response.OutputStream.Write($bytes, 0, $bytes.Length)
  $ctx.Response.Close()
}

function Read-Body($ctx) {
  $reader = New-Object IO.StreamReader($ctx.Request.InputStream, $ctx.Request.ContentEncoding)
  $raw = $reader.ReadToEnd()
  if (-not $raw) { return @{} }
  try { return $raw | ConvertFrom-Json -AsHashtable } catch { return @{} }
}

function Check-Token($ctx) {
  $got = $ctx.Request.Headers["X-Mimir-Token"]
  return $got -eq $Token
}

$listener = [Net.HttpListener]::new()
$prefixHost = if ($HostName -eq "0.0.0.0") { "*" } else { $HostName }
$listener.Prefixes.Add("http://$prefixHost`:$Port/")
$listener.Start()
"$(Get-Date -Format o) PowerShell Windows agent listening on $prefixHost`:$Port" | Add-Content (Join-Path $LogDir "windows_agent_fallback.log")

try {
  while ($listener.IsListening) {
    $ctx = $listener.GetContext()
    $path = $ctx.Request.Url.AbsolutePath
    $method = $ctx.Request.HttpMethod

    if ($path -eq "/health") {
      Write-Json $ctx @{ ok = $true; service = "mimir-windows-agent-powershell"; time = (Get-Date -Format o) }
      continue
    }

    if (-not (Check-Token $ctx)) {
      Write-Json $ctx @{ ok = $false; error = "bad token" } 401
      continue
    }

    if ($method -eq "GET" -and $path -eq "/games/status") {
      Write-Json $ctx (Status-Payload)
    } elseif ($method -eq "POST" -and $path -eq "/games/grace") {
      $state = Load-State
      $state.grace_used = $true
      $state.grace_started_at = [int][double]::Parse((Get-Date -UFormat %s))
      Save-State $state
      Write-Json $ctx (Status-Payload)
    } elseif ($method -eq "POST" -and $path -eq "/games/block") {
      $body = Read-Body $ctx
      $state = Load-State
      $state.blocked_until = if ($body.until) { $body.until } else { "today" }
      Save-State $state
      Write-Json $ctx (Status-Payload)
    } elseif ($method -eq "POST" -and $path -eq "/games/close") {
      $closed = @()
      foreach ($proc in @(Running-Games)) {
        try {
          Stop-Process -Id $proc.pid -Force -ErrorAction Stop
          $closed += $proc
        } catch {}
      }
      Write-Json $ctx @{ ok = $true; closed = $closed; status = (Status-Payload) }
    } else {
      Write-Json $ctx @{ ok = $false; error = "not found"; path = $path } 404
    }
  }
} finally {
  $listener.Stop()
}
