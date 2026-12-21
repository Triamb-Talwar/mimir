@echo off
rem A Claude Code session you can talk to LIVE from Discord, through Mimir's
rem bot: DM Mimir "live: ..." and Claude's replies come back from Mimir.
rem Keep this window open while you're away.
rem   claude_live.cmd                 a session in Desktop
rem   claude_live.cmd Mimir           pick a Mimir session to continue
rem   claude_live.cmd Mimir <id>      continue that session
rem First start asks you to confirm the development channel: pick
rem "I am using this for local development".
cd /d "%USERPROFILE%\Desktop\%~1"
claude --mcp-config "%~dp0..\voice\live_mcp.json" --dangerously-load-development-channels server:mimir-live --resume %2
