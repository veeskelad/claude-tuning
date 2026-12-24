#!/usr/bin/env bash
# Страж: своё агент удаляет сам (own-rm.py). Своё — создано после начала сессии (время создания транскрипта) и путь
# уже называли прежние команды этой сессии; временный путь — всегда. Остальное — вопрос.
# Запуск: bash tests/own-rm.test.sh [страж], по умолчанию kit/hooks/safety-guard.sh. Без времени создания файлов
# (Linux, где stat -c %W печатает 0) тест пропускается: own-rm.py там всегда спрашивает.
set -uo pipefail
K=$(cd "$(dirname "$0")/.." && pwd)
GUARD=${1:-$K/kit/hooks/safety-guard.sh}
fail=0
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
H="$tmp/home"
mkdir -p "$H/work/old" "$H/work/new"
born() { python3 -c 'import os,sys; st=os.stat(sys.argv[1]); print(int(getattr(st,"st_birthtime",0)))' "$1" 2>/dev/null; }

echo old >"$H/work/old/notes.txt"
sleep 1.2
TR="$tmp/transcript.jsonl"
: >"$TR"
b=$(born "$TR")
if [ -z "$b" ] || [ "$b" = 0 ]; then
  b=$(stat -c %W "$TR" 2>/dev/null || echo 0)
  [ "$b" != 0 ] || { echo 'own-rm: SKIP, нет времени создания файлов'; exit 0; }
fi
echo n >"$H/work/new/out.txt"
echo n >"$H/work/new/unnamed.txt"
mkdir -p "$H/work/new/build/sub"
echo n >"$H/work/new/build/sub/a.txt"
# Прежние вызовы сессии и ответы на них.
said() { # id, команда, текст ошибки, ok или пусто (ответа нет)
  jq -cn --arg i "$1" --arg c "$2" '{message:{content:[{type:"tool_use",id:$i,name:"Bash",input:{command:$c}}]}}' >>"$TR"
  [ "$3" != ok ] || { jq -cn --arg i "$1" '{message:{content:[{type:"tool_result",tool_use_id:$i,content:"ok"}]}}' >>"$TR"; return; }
  [ -z "$3" ] || jq -cn --arg i "$1" --arg e "$3" '{message:{content:[{type:"tool_result",tool_use_id:$i,is_error:true,content:$e}]}}' >>"$TR"
}
said t1a 'mkdir -p ~/work/new/build && echo n > ~/work/new/out.txt' ok
said t1b 'cat ~/work/old/notes.txt' ok
# Вызовы, которые не запускались, путь не называют: отказ стража, человека или Claude Code, соседний вызов без ответа.
# После отказа в удалении не считаются и простые упоминания.
for f in refused denied pending failed mixed lines found old_bash looked before; do echo n >"$H/work/new/$f.txt"; done
said r1 'rm -f ~/work/new/refused.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
said r2 'rm -f ~/work/new/denied.txt' "The user doesn't want to proceed with this tool use."
said r3 'rm -f ~/work/new/pending.txt' ''
said r4 'echo n > ~/work/new/failed.txt; false' 'Exit code 1'
said r5 'cat > ~/work/new/mixed.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
said r5b 'echo n > ~/work/new/mixed.txt' ok
said r6 "cd ~/x
rm -f ~/work/new/lines.txt" ''
said r7 'find ~/work/new/found.txt -delete' ''
said r8 'rm -f ~/work/new/old_bash.txt' 'Exit code 126
Claude Code did not run this command: this shell (bash 3.2.57) is too old'
said r9 'rm -f ~/work/new/looked.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
said r10 'ls -l ~/work/new/looked.txt' ok
said r11 'echo n > ~/work/new/before.txt' ok
said r12 'rm -f ~/work/new/before.txt ~/work/old/notes.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
# Отказ, где путь назван иначе: через cd, папкой, маской, скриптом. Потом на файл только посмотрели.
G='PreToolUse:Bash hook error: Удаление не своего файла'
mkdir -p "$H/work/new/lib" "$H/work/new/gen"
for f in rel.txt masked.log scripted.txt human.txt sibling.txt lib/a.txt gen/a.txt; do echo n >"$H/work/new/$f"; done
said h1 'echo n > ~/work/new/human.txt' ok
said h2 'cd ~/work/new && rm -f rel.txt' "$G"
said h3 'rm -rf ~/work/new/lib' "$G"
said h4 'cd ~/work/new && rm -rf gen/' "$G"
said h5 'rm -f ~/work/new/*.log' "$G"
said h6 "python3 -c \"import os; os.remove(os.path.expanduser('~/work/new/scripted.txt'))\"" "$G"
said h7 'rm -f ~/work/new/human.txt' "The user doesn't want to proceed with this tool use."
said h8 'ls -l ~/work/new/rel.txt ~/work/new/lib/a.txt ~/work/new/gen/a.txt ~/work/new/masked.log ~/work/new/scripted.txt' ok
said h9 'echo n > ~/work/new/sibling.txt' ok

decision() {
  local out
  out=$(jq -n --arg c "$1" --arg tr "$TR" \
    '{tool_name:"Bash",tool_use_id:"t1",transcript_path:$tr,session_id:"own-rm-test-session",tool_input:{command:$c}}' \
    | HOME="$H" bash "$GUARD")
  if [ -z "$out" ]; then echo allow; else printf '%s' "$out" | jq -r '.hookSpecificOutput.permissionDecision // "allow"'; fi
}
check() {
  local got
  got=$(decision "$2")
  [ "$got" = "$1" ] || { printf 'FAIL: %s: expected %s, got %s\n' "$3" "$1" "$got"; fail=$((fail + 1)); }
}

check allow 'rm -f ~/work/new/out.txt' 'file created in the session and named before'
check allow 'rm -rf ~/work/new/build' 'folder created in the session and named before'
check allow "rm -f $H/work/new/out.txt" 'the same file by its full path'
check allow 'rm -rf ~/work/new/build && rm -f ~/work/new/out.txt' 'chain of own deletions'
check allow 'rm -rf /tmp/own-rm-test-nothing-here' 'temporary path'
check ask 'rm -f ~/work/new/unnamed.txt' 'created in the session, never named: maybe another program'
check ask 'rm -f ~/work/old/notes.txt' 'created before the session'
check ask 'rm -f ~/work/new/out.txt ~/work/old/notes.txt' 'own and not own together'
check ask 'rm -rf ~/work/new/build; rm -f ~/work/old/notes.txt' 'chain with a file that is not own'
check ask 'rm -rf ~/work/new/*' 'mask'
check ask 'rm -rf ~/work/new/../old' 'path with ..'
check ask 'rm -f "$(echo ~/work/new/out.txt)"' 'substitution'
check ask 'find ~/work/new -name "*.txt" -delete; rm -f ~/work/new/out.txt' 'find deletes by list'
check ask 'rm -rf ~/work' 'folder created before the session'
check ask 'rm -f ~/work/new/refused.txt' 'repeat of a deletion the guard refused'
check ask 'rm -f ~/work/new/denied.txt' 'repeat of a deletion the user denied'
check ask 'rm -f ~/work/new/pending.txt' 'named only by a parallel rm that has no answer yet'
check allow 'rm -f ~/work/new/failed.txt' 'named by a command that ran and failed'
check allow 'rm -f ~/work/new/mixed.txt' 'a refused write does not hide a later one that ran'
check ask 'rm -f ~/work/new/lines.txt' 'parallel rm on its own line'
check ask 'rm -f ~/work/new/found.txt' 'parallel find -delete'
check ask 'rm -f ~/work/new/old_bash.txt' 'refused by Claude Code itself'
check ask 'rm -f ~/work/new/looked.txt' 'refused, then only looked at'
check allow 'rm -f ~/work/new/before.txt' 'named before a refusal caused by another file'
check ask 'rm -f ~/work/new/rel.txt' 'refused by a relative path, then looked at'
check ask 'rm -f ~/work/new/lib/a.txt' 'its folder was refused, then looked at'
check ask 'rm -f ~/work/new/gen/a.txt' 'its folder was refused by a relative path'
check ask 'rm -f ~/work/new/masked.log' 'refused by a mask, then looked at'
check ask 'rm -f ~/work/new/scripted.txt' 'refused in a script, then looked at'
check ask 'rm -f ~/work/new/human.txt' 'own file, but the user said no'
check allow 'rm -f ~/work/new/sibling.txt' 'a refusal for a neighbour changes nothing'
ln -s "$H/work/old/notes.txt" "$H/work/new/link"
check ask 'rm -f ~/work/new/link' 'symlink'

if [ "$fail" -ne 0 ]; then
  printf '%d own-rm test(s) failed\n' "$fail"
  exit 1
fi
echo 'All own-rm tests passed'
