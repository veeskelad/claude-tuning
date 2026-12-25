#!/usr/bin/env bash
# Страж: безымянные тома Docker от удалённых контейнеров агент убирает сам одной простой командой на Docker 23+;
# именованные тома, контейнеры, system prune, цепочки, ssh, sudo и старый Docker — отказ, как раньше (25.12.2026).
# Запуск: bash tests/docker-prune-guard.test.sh [страж], по умолчанию kit/hooks/safety-guard.sh
set -uo pipefail
K=$(cd "$(dirname "$0")/.." && pwd)
GUARD=${1:-$K/kit/hooks/safety-guard.sh}
fail=0

# Фиктивный docker отвечает только на вопрос о версии сервера: FAKE_DOCKER_API=down — демон не отвечает.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/bin"
cat >"$tmp/bin/docker" <<'EOF'
#!/bin/bash
[ "$1" = version ] || exit 1
[ "${FAKE_DOCKER_API:-1.56}" = down ] && exit 1
echo "${FAKE_DOCKER_API:-1.56}"
EOF
chmod +x "$tmp/bin/docker"

decision() {
  local out
  out=$(jq -n --arg command "$1" '{tool_name:"Bash",tool_input:{command:$command}}' | PATH="$tmp/bin:$PATH" bash "$GUARD")
  if [ -z "$out" ]; then echo allow; else printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision'; fi
}
check() {
  local got
  got=$(decision "$2")
  [ "$got" = "$1" ] || { printf 'FAIL: %s: expected %s, got %s\n' "$3" "$1" "$got"; fail=$((fail + 1)); }
}

# Команды собраны из переменных: страж читает текст теста как команду и запретил бы агенту сам запуск.
D=docker
VP="$D volume prune"
check allow "$VP -f" 'anonymous unused volumes, Docker 23+'
check allow "$VP --force" 'anonymous unused volumes, long flag'
check deny "$VP -af" 'named volumes too'
check deny "$VP -f --all" 'named volumes too, long flag'
check deny "$VP -f --filter all=1" 'named volumes through a filter'
check deny "$VP" 'no force flag'
check deny "$VP -f; $D volume rm data" 'chain with a named volume'
check deny "$VP -f && $D container prune -f" 'chain with container prune'
check deny "ssh host $VP -f" 'remote volumes'
check deny "sudo $VP -f" 'volumes under sudo'
check deny "$VP \"-f\"" 'quoted flag'
check deny "$D "$'\\\n'" volume prune -f" 'line continuation'
check deny "$D  volume   prune -af" 'extra spaces do not slip past the rule'
check deny "$D  container  prune -f" 'extra spaces, containers'
check deny "$D  system  prune -af" 'extra spaces, system prune'
check deny "$D container prune -f" 'stopped containers stay forbidden'
check deny "$D system prune -af" 'system prune stays forbidden'

export FAKE_DOCKER_API=1.41
check deny "$VP -f" 'Docker older than 23 removes named volumes'
export FAKE_DOCKER_API=down
check deny "$VP -f" 'Docker daemon does not answer'
export FAKE_DOCKER_API=1.42
check allow "$VP -f" 'first API version with the safe default'
unset FAKE_DOCKER_API

if [ "$fail" -eq 0 ]; then
  echo "All docker-prune guard tests passed"
else
  echo "$fail docker-prune guard test(s) failed"
  exit 1
fi
