#!/usr/bin/env bash
# Deploy the committed Pi side (gateway/, brain/) to the Pi, with a health check
# and automatic rollback. Run from the repo root in Git Bash on the PC:
#
#   scripts/deploy_pi.sh            (no password: the gateway restarts itself)
#
# Only files changed since the last deploy (the commit in ~/mimir/DEPLOYED) are
# copied. Live state never is: brain/MEMORY.md, brain/log, brain/files, .env, data.
# Tests and the walls test run first; a failed health check restores the backup.
set -euo pipefail
PI="${PI:-mimir@100.64.0.11}"
SSH="ssh -i $HOME/.ssh/mimir_pi -o ConnectTimeout=10 $PI"

[ -z "$(git status --porcelain gateway brain)" ] || { echo "commit gateway/ and brain/ first"; exit 1; }
.venv/Scripts/python -m pytest -q tests/ >/tmp/mimir-tests.log 2>&1 || { tail -20 /tmp/mimir-tests.log; echo "tests failed: not deploying"; exit 1; }

head=$(git rev-parse HEAD)
base=$($SSH "cat ~/mimir/DEPLOYED 2>/dev/null" || true)
if [ -n "$base" ] && git cat-file -e "$base" 2>/dev/null; then
  files=$(git diff --name-only --diff-filter=AM "$base" "$head" -- gateway brain)
else
  files=$(git ls-files gateway brain)
fi
files=$(echo "$files" | grep -vE '^brain/(MEMORY\.md|log/|files/)|\.env|/data/' || true)
[ -n "$files" ] || { echo "nothing to deploy"; $SSH "echo $head > ~/mimir/DEPLOYED"; exit 0; }
echo "deploying $(echo "$files" | wc -l) files: $(echo $files)"

stamp=$(date +%m%d-%H%M%S)
echo "$files" | $SSH "cd ~/mimir && B=~/deploy-backup/$stamp && while read f; do [ -f \"\$f\" ] && mkdir -p \"\$B/\$(dirname \"\$f\")\" && cp \"\$f\" \"\$B/\$f\"; done; echo backup \$B"
tar cf - $files | $SSH "cd ~/mimir && tar xf -"
services="mimir-gateway"
echo "$files" | grep -qE '^brain/(opencode\.json|\.opencode/agent)' &&   echo "note: the backup brain (mimir-brain) reads these at start; it picks them up on its next restart"

restart() {  # the gateway exits on request and systemd (Restart=always) starts it again
  $SSH 'curl -s -m 5 -X POST -H "X-Mimir-Token: $(grep ^MIMIR_SHARED_TOKEN ~/mimir/gateway/.env | cut -d= -f2)" localhost:8645/pc/restart >/dev/null         || echo "gateway not answering; systemd restarts it anyway"'
}
healthy() {
  sleep 20
  $SSH "systemctl is-active $services >/dev/null && curl -sf -m 5 localhost:8645/health >/dev/null \
        && ! journalctl -u mimir-gateway --since '-25 sec' --no-pager | grep -q Traceback"
}
restart
if healthy; then
  $SSH "echo $head > ~/mimir/DEPLOYED"
  # Read-only source of the parts that don't run on the Pi (phone app, PC agent,
  # voice helper, docs), so Mimir answers "how does X work" from code, not guesses.
  git ls-files mimir_app windows_agent voice docs \
    | grep -vE '\.(png|jpe?g|webp|onnx|gguf|npy|wav|dll|jar|apk|ico|ttf)$|/res/mipmap|espeak-ng-data|dataset' \
    | tar cf - -T - | $SSH "chmod -R u+w ~/mimir/source 2>/dev/null; rm -rf ~/mimir/source && mkdir -p ~/mimir/source && tar xf - -C ~/mimir/source && chmod -R a-w ~/mimir/source"
  # The app reconnects on its own (ping watchdog; 53 s after a restart, 2026-11-10), so no
  # adb force-restart: it threw the Mimir app over whatever he was doing.
  echo "deployed $(git log --oneline -1)"
else
  echo "UNHEALTHY: rolling back"
  $SSH "cd ~/deploy-backup/$stamp && tar cf - . | (cd ~/mimir && tar xf -)"
  restart
  healthy && echo "rolled back; the Pi is on the previous version" || echo "STILL UNHEALTHY after rollback: look at journalctl -u mimir-gateway"
  exit 1
fi
