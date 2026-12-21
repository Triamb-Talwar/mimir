@echo off
rem Pause the meme indexer and give the GPU back for gaming.
rem Progress is saved every 20 memes; run `uv run memes/index.py` to resume.
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name like 'python%%'\" | Where-Object { $_.CommandLine -match 'index.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"
"%LOCALAPPDATA%\Programs\Ollama\ollama.exe" stop huihui_ai/qwen2.5-vl-abliterated:7b
echo Paused. GPU is free.
