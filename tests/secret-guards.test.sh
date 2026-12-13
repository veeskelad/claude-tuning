#!/usr/bin/env bash
# Стражи ключей для Bash: guard-secret-file-read.sh (сертификаты и шаблон поиска) и secret-guard-bash.py
# (безопасный вид без вопроса). Запуск: bash tests/secret-guards.test.sh
set -uo pipefail
K=$(cd "$(dirname "$0")/.." && pwd)
H=$K/kit/hooks
fail=0
input() { jq -n --arg c "$1" --arg m "${2:-default}" '{tool_name:"Bash",permission_mode:$m,tool_input:{command:$c}}'; }
read_dec() {
  local out
  out=$(input "$1" | bash "$H/guard-secret-file-read.sh")
  if [ -z "$out" ]; then echo allow; else printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision'; fi
}
check() {
  local got
  got=$(read_dec "$2")
  [ "$got" = "$1" ] || { printf 'FAIL: %s: expected %s, got %s\n' "$3" "$1" "$got"; fail=$((fail + 1)); }
}

check deny 'cat /etc/ssl/private/privkey.pem' 'private key'
check deny 'head -5 server.key' 'key file'
check deny 'cat certs/server.pem' 'any other pem is still a key'
check allow 'openssl x509 -in /etc/letsencrypt/live/example.com/fullchain.pem -noout -enddate' 'openssl x509 prints only the certificate'
check allow 'cat /etc/letsencrypt/live/example.com/fullchain.pem' 'public chain by name'
check allow 'head -3 ca.pem' 'CA certificate by name'
check allow 'cat client-cert.pem' 'name ends in -cert.pem'
check deny 'openssl x509 -in cert.pem -noout -dates; cat privkey.pem' 'certificate check next to the key'
check deny 'openssl x509 -in cert.pem -subj $(cat privkey.pem)' 'key read in a substitution next to openssl x509'
check deny 'echo $(cat privkey.pem)' 'key read in a substitution'
check allow 'openssl x509 -in $(find /etc/ssl -name server.pem) -noout -dates' 'substitution only finds the path'
check deny 'echo `cat ~/.ssh/id_rsa`' 'key read in backticks'
check deny 'openssl x509 -in cert.pem -subj "$(<privkey.pem)"' 'key read by $(<file) next to openssl x509'
check deny 'openssl x509 -in cert.pem -subj "$(tr -d Z < privkey.pem)"' 'key read by redirect in a substitution'
check deny 'openssl x509 -in cert.pem -subj `rev privkey.pem`' 'key read in backticks next to openssl x509'
check deny 'openssl x509 -in $(find . -name privkey.pem -exec cat {} +)' 'find -exec cat inside the substitution'
check allow "grep -nE 'ca.pem|schedule' deploy.yaml" 'pem in the search pattern, not a path'
check deny "grep -n BEGIN privkey.pem" 'search inside a key file'

# Безопасный вид есть — вопроса нет ни в каком режиме; при обычной маске без лишней строки в контексте.
sgb() { input "$1" "$2" | python3 "$H/secret-guard-bash.py"; }
for mode in default acceptEdits bypassPermissions; do
  out=$(sgb 'cat config/secrets.yaml' "$mode")
  dec=$(printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision // "none"')
  upd=$(printf '%s' "$out" | jq -r '.hookSpecificOutput.updatedInput.command // ""')
  [ "$dec" = none ] && [ -n "$upd" ] || { echo "FAIL: masked command asks in $mode: $dec"; fail=$((fail + 1)); }
done
out=$(sgb 'tail -50 /var/log/app.log' default)
ctx=$(printf '%s' "$out" | jq -r '.hookSpecificOutput.additionalContext // ""')
[ -z "$ctx" ] || { echo "FAIL: normal mask still adds context: $ctx"; fail=$((fail + 1)); }
out=$(sgb 'printenv API_TOKEN' default)
ctx=$(printf '%s' "$out" | jq -r '.hookSpecificOutput.additionalContext // ""')
[ -n "$ctx" ] || { echo "FAIL: whole-value mask lost its note"; fail=$((fail + 1)); }

if [ "$fail" -ne 0 ]; then
  printf '%d secret-guards test(s) failed\n' "$fail"
  exit 1
fi
echo 'All secret-guards tests passed'
