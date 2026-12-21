# Builds the Mimir APK with the shared token injected at build time.
#
# The token must NOT live in lib/config.dart -- that file is tracked, and a
# secret committed once is in git history forever. It is read from gateway/.env
# here and passed through --dart-define instead.
$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
$envPath = Join-Path $repo "gateway\.env"
if (-not (Test-Path $envPath)) { throw "missing $envPath -- cannot read MIMIR_SHARED_TOKEN" }

$line = Get-Content $envPath | Where-Object { $_ -match '^MIMIR_SHARED_TOKEN=' } | Select-Object -First 1
if (-not $line) { throw "MIMIR_SHARED_TOKEN not set in $envPath" }
$token = ($line -split '=', 2)[1].Trim()
if (-not $token -or $token -eq 'dev-mimir-token-change-me') {
  throw "MIMIR_SHARED_TOKEN in gateway\.env is still the dev placeholder -- rotate it first"
}

Push-Location (Join-Path $repo "mimir_app")
try {
  Write-Host "Building release APK with the shared token injected..."
  flutter build apk --release --dart-define="MIMIR_SHARED_TOKEN=$token"
  Write-Host "APK: mimir_app\build\app\outputs\flutter-apk\app-release.apk"
} finally {
  Pop-Location
}
