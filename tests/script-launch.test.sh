#!/usr/bin/env bash
# Страж: скрипт, который удаляет файлы, проверяется при любом виде запуска; скрипт проекта, уже влитый в main origin
# и не правленый, проходит. Запуск: bash tests/script-launch.test.sh [страж], по умолчанию kit/hooks/safety-guard.sh
set -uo pipefail
K=$(cd "$(dirname "$0")/.." && pwd)
GUARD=${1:-$K/kit/hooks/safety-guard.sh}
fail=0
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT

decision() {
  local out
  out=$(jq -n --arg c "$1" --arg cwd "$tmp" '{tool_name:"Bash",cwd:$cwd,tool_input:{command:$c}}' | bash "$GUARD")
  if [ -z "$out" ]; then echo allow; else printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision // "allow"'; fi
}
check() {
  local got
  got=$(decision "$2")
  [ "$got" = "$1" ] || { printf 'FAIL: %s: expected %s, got %s\n' "$3" "$1" "$got"; fail=$((fail + 1)); }
}

D="$tmp/clean.py"
printf 'import shutil\nshutil.rmtree("/nonexistent")\n' >"$D"
cp "$D" "$tmp/clean.sh"
check ask "python3 $D" 'plain launch'
check ask "python3 \"$D\"" 'quoted path'
check ask "python3 -W ignore $D" 'flag with a value'
check ask "node --max-old-space-size=4096 $D" 'long flag'
check ask "nohup python3 $D" 'wrapper before the interpreter'
check ask "bash -c \"python3 $D\"" 'inside bash -c'
check ask "$tmp/clean.sh" 'script as the first word'
check ask "sudo -u nobody $tmp/clean.sh" 'sudo -u before the script'
check ask "env DEBUG=1 $tmp/clean.sh" 'env with a variable before the script'
check allow "sed -n 1p $D" 'sed reads the file'
check allow "git add $D" 'git add does not run it'

# Скрипт из git: проходит, только если его последний коммит уже в main origin и правок нет.
R="$tmp/repo"
g() { git -C "$R" -c user.name=t -c user.email=t@t -c commit.gpgsign=false "$@" >/dev/null 2>&1; }
git init -q --bare "$tmp/origin.git"
git init -q -b main "$R"
g remote add origin "$tmp/origin.git"
cp "$D" "$R/tool.py"; g add -A; g commit -m tool; g push origin main
g switch -c task; cp "$D" "$R/draft.py"; g add -A; g commit -m draft; g push origin task
g fetch origin
check allow "python3 $R/tool.py" 'project script merged into main'
check ask "python3 $R/draft.py" 'script pushed only to a task branch'
echo '# edit' >>"$R/tool.py"
check ask "python3 $R/tool.py" 'merged script with local edits'

if [ "$fail" -ne 0 ]; then
  printf '%d script-launch test(s) failed\n' "$fail"
  exit 1
fi
echo 'All script-launch tests passed'
