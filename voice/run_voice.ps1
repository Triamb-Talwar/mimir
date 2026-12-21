# Starts Mimir's voice server on the PC: speech-to-text for his Discord voice
# notes, and Mimir's cloned voice for replies. The Pi falls back to text when
# this isn't running, so it's safe to stop at any time.
$here = $PSScriptRoot
if (Get-NetTCPConnection -LocalPort 8770 -State Listen -ErrorAction SilentlyContinue) {
  Write-Host "voice server already running"; exit 0
}
$env:PHONEMIZER_ESPEAK_LIBRARY = Join-Path $here "espeak-ng.dll"
$env:ESPEAK_DATA_PATH = Join-Path $here "espeak-ng-data"
$env:UV_ONLY_BINARY = "llama-cpp-python"
Set-Location $here
uv run --no-project --python 3.11 `
  --with llama-cpp-python --with onnxruntime --with soundfile --with numpy `
  --with phonemizer --with faster-whisper `
  --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu `
  --index-strategy unsafe-best-match python voice_server.py
