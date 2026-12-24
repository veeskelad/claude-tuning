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
for f in refused denied pending failed mixed lines found old_bash looked before broken unclean; do echo n >"$H/work/new/$f.txt"; done
said r4 'echo n > ~/work/new/failed.txt; false' 'Exit code 1'
said r5 'cat > ~/work/new/mixed.txt' 'PreToolUse:Bash hook error: Не показываю приватный ключ'
said r5b 'echo n > ~/work/new/mixed.txt' ok
said r11 'echo n > ~/work/new/before.txt' ok
said h1 'echo n > ~/work/new/human.txt' ok
said h9 'echo n > ~/work/new/sibling.txt' ok
said k1 'echo n > ~/work/new/mine.txt && echo n > ~/work/new/read.txt' ok
said r0 'echo n > ~/work/new/broken.txt; sleep 99' '[Tool call interrupted: the session ended before'
said r1 'rm -f ~/work/new/refused.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
said r2 'rm -f ~/work/new/denied.txt' "The user doesn't want to proceed with this tool use."
said r3 'rm -f ~/work/new/pending.txt' ''
said r6 "cd ~/x
rm -f ~/work/new/lines.txt" ''
said r7 'find ~/work/new/found.txt -delete' ''
said r8 'rm -f ~/work/new/old_bash.txt' 'Exit code 126
Claude Code did not run this command: this shell (bash 3.2.57) is too old'
said r9 'rm -f ~/work/new/looked.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
said r10 'ls -l ~/work/new/looked.txt' ok
said r12 'rm -f ~/work/new/before.txt ~/work/old/notes.txt' 'PreToolUse:Bash hook error: Удаление не своего файла'
# Отказ, где путь назван иначе: через cd, папкой, маской, скриптом. Потом на файл только посмотрели.
G='PreToolUse:Bash hook error: Удаление не своего файла'
mkdir -p "$H/work/new/lib" "$H/work/new/gen"
for f in rel.txt masked.log scripted.txt human.txt sibling.txt lib/a.txt gen/a.txt; do echo n >"$H/work/new/$f"; done
said h2 'cd ~/work/new && rm -f rel.txt' "$G"
said h3 'rm -rf ~/work/new/lib' "$G"
said h4 'cd ~/work/new && rm -rf gen/' "$G"
said h5 'rm -f ~/work/new/*.log' "$G"
said h6 "python3 -c \"import os; os.remove(os.path.expanduser('~/work/new/scripted.txt'))\"" "$G"
said h7 'rm -f ~/work/new/human.txt' "The user doesn't want to proceed with this tool use."
said h8 'ls -l ~/work/new/rel.txt ~/work/new/lib/a.txt ~/work/new/gen/a.txt ~/work/new/masked.log ~/work/new/scripted.txt' ok
# Остальные записи того же пути и вызовы не из Bash.
mkdir -p "$H/work/new/dot" "$H/work/new/inner"
for f in 'a b.txt' home.txt var.txt told.txt wrote.txt mine.txt read.txt inner/x.txt dot/x.txt; do echo n >"$H/work/new/$f"; done
said k2 'rm -f ~/work/new/inner/x.txt' "$G"
said k3 'cd ~/work/new/dot && rm -rf .' "$G"
said k4 'rm -f "$HOME/work/new/a b.txt" "$HOME"/work/new/home.txt' "$G"
said k5 'D=~/work/new; rm -f "$D/var.txt"' "$G"
said k6 'cd ~/work/old && rm -f *' "The user doesn't want to proceed with this tool use."
said k7 'cat ~/work/new/read.txt | grep n; rm -f ~/work/old/notes.txt' "$G"
said k8 'ls -la ~/work/new/inner ~/work/new/dot "$HOME/work/new/a b.txt" ~/work/new/home.txt ~/work/new/var.txt 2>/dev/null; stat ~/work/new/var.txt' ok
other() { # id, инструмент, вход
  jq -cn --arg i "$1" --arg t "$2" --argjson in "$3" '{message:{content:[{type:"tool_use",id:$i,name:$t,input:$in}]}}' >>"$TR"
  jq -cn --arg i "$1" '{message:{content:[{type:"tool_result",tool_use_id:$i,content:"ok"}]}}' >>"$TR"
}
other k9 SendMessage '{"message":"страж не дал удалить ~/work/new/told.txt"}'
other k10 Write '{"file_path":"~/work/new/wrote.txt","content":"о файле ~/work/new/told.txt"}'
said m1 'mkdir -p ~/work/new/after' ok
said m2 "sed -n 1,20p ~/work/new/looked.txt; awk 1 ~/work/new/looked.txt
for f in ~/work/new/looked.txt; do ls -l \$f; done" ok
said m3 'ls -l ~/work/new/looked.txt > /tmp/o; git log -- ~/work/new/looked.txt # it is' ok
mkdir -p "$H/work/new/after"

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
check ask 'rm -rf ~/work/new/inner' 'a file inside was refused, then the folder was looked at'
check ask 'rm -rf ~/work/new/dot' 'refused as the current folder'
check ask 'rm -f "$HOME/work/new/a b.txt"' 'name with a space'
check ask 'rm -f ~/work/new/home.txt' 'refused with quotes inside the path'
check ask 'rm -f ~/work/new/var.txt' 'refused through a variable'
check ask 'rm -f ~/work/new/told.txt' 'named only in a message and in a text of another file'
check ask 'rm -f ~/work/new/wrote.txt' 'named by Write after a refusal: time decides, see own-rm-parts'
check allow 'rm -f ~/work/new/mine.txt' 'own file, the user said no in another folder'
check allow 'rm -f ~/work/new/read.txt' 'own file that a refused command only read'
check ask 'rm -rf ~/work/new/after' 'folder named after a refusal'
check allow 'rm -f ~/work/new/broken.txt' 'written by a call that was interrupted'
# Каждый случай — со своим журналом: что включает строгий режим, а что нет.
one() { # ждём, имя случая, команда, ответ на неё
  : >"$TR"
  said o1 "$3" "$4"
  said o2 'ls -l ~/work/new/unclean.txt' ok
  check "$1" 'rm -f ~/work/new/unclean.txt' "$2"
}
one ask 'deletion cut off, then repeated' 'rm -f ~/work/new/unclean.txt' '[Request interrupted by user for tool use]'
one ask 'git clean refused' 'cd ~/work/new && git clean -fdx' 'PreToolUse:Bash hook error: Команда стирает незакоммиченное'
one allow 'worktree and branch cleanup refused because of the branch' 'cd ~/work/new && git worktree remove -f foreign && git branch -D foreign' 'PreToolUse:Bash hook error: Удаление ветки с силой'
one ask 'the user refused rm in a chain' 'cd ~/work/new && rm -f unclean.txt' "The user doesn't want to proceed with this tool use."
one ask 'refused by the permission mode' 'rm -f ~/work/new/unclean.txt' 'Permission to use Bash has been denied'
# Отказ не в удалении прежнее правило не меняет.
ESC="The user doesn't want to take this action right now. STOP what you are doing"
one ask 'the user stopped rm' 'rm -f ~/work/new/unclean.txt' "$ESC"
one ask 'git clean with global flags' 'git -C ~/work/new clean -fdx' "The user doesn't want to proceed with this tool use."
RUN="The user doesn't want to proceed with this tool use. Correction to the text above: this call was stopped while running, not refused before it ran."
one allow 'a chain with rm stopped while running' 'rm -rf ~/work/new/dist && yarn build' "$RUN"
one allow 'temp folder in a variable' 'D=/private/tmp/x/gist; rm -rf $D; mkdir -p "$D" && gh gist create' "The user doesn't want to proceed with this tool use."
one allow 'mktemp folder in a variable' 'D=$(mktemp -d); yarn build; rm -rf "$D"' "The user doesn't want to proceed with this tool use."
one allow 'refused for another reason' 'rm -rf ~/work/new/dist; gh gist create a' 'Permission for this command was denied by a built-in rule. Reason: Sensitive Information Leakage'
one ask 'refused because of the deletion' 'rm -rf ~/work/new/dist' 'Permission for this command was denied by a built-in rule. Reason: Irreversible Local Destruction'
one allow 'a deletion word in grep next to python' 'python3 tests/x.py && grep -n os.remove kit' "$ESC"
one allow 'a deletion word in a heredoc string' "python3 - <<'E'
s = 'rmtree'
E" "$ESC"
one allow 'the user stopped a script' 'bash tests/run.sh' "$ESC"
one allow 'the user refused a heredoc edit' "python3 - <<'E'
p = 'auto.test.ts'
E" "The user doesn't want to proceed with this tool use."
one allow 'a branch named clean' 'git checkout clean' "The user doesn't want to proceed with this tool use."
one allow 'searching for a deletion' 'grep -n rmtree src' "The user doesn't want to proceed with this tool use."
one allow 'the user refused a push' 'git push origin main' "The user doesn't want to proceed with this tool use."
one allow 'commit message with the word clean' "git commit -m 'chore: clean up, rm old imports'" 'PreToolUse:Bash hook error: Подпись в коммите'
one allow 'another refusal, temp file in the chain' 'cat ~/.ssh/key; rm -f /tmp/log.txt' 'PreToolUse:Bash hook error: Не показываю приватный ключ'
one allow 'old bash, temp file in the chain' 'git commit -m x; rm -f /tmp/log.txt' 'Exit code 126
Claude Code did not run this command: this shell (bash 3.2.57) is too old'
one allow 'session closed during a command' 'yarn test; rm -f /tmp/log.txt' '[Tool call interrupted: the session ended before'
one ask 'inline code that deletes' "python3 -c \"import shutil; shutil.rmtree('a')\"" 'PreToolUse:Bash hook error: Встроенный скрипт удаляет файлы'
# Что удаляет скрипт, по команде не видно, а тревога стража бывает ложной.
one allow 'a script was refused' 'python3 ~/work/new/clean.py' 'PreToolUse:Bash hook error: Скрипт clean.py удаляет файлы, и его нет в основной ветке'
one allow 'a heredoc edit of a text with a deletion call' "python3 - <<'E'
s = s.replace('''
    os.remove(p)
''', 'os.remove(q)')
E" 'PreToolUse:Bash hook error: Скрипт test_sweep.py удаляет файлы, и его нет в основной ветке'
one ask 'a heredoc that deletes' "python3 - <<'E'
import os
os.remove('a.txt')
E" 'PreToolUse:Bash hook error: Встроенный скрипт удаляет файлы'
one allow 'a heredoc edit taken for a deleting script' "python3 - <<'E'
p = 'engine.test.ts'
E" 'PreToolUse:Bash hook error: Скрипт engine.test.ts удаляет файлы, и его нет в основной ветке'
one allow 'worktree cleanup refused because of the branch' 'cd ~/work; git worktree remove ../wt/head && git branch -D head 2>&1 | tail -1' 'PreToolUse:Bash hook error: Удаление ветки с силой'
one allow "rm in a heredoc next to a harmless command" "cat > ~/notes.md <<'E'
уборка: rm -rf old
E" "$G"
one ask 'rm in a loop' 'cd ~/work/new; for f in unclean.txt b.txt; do rm -f $f; done' "$G"
one allow 'branch deletion refused' 'git branch -D old' 'PreToolUse:Bash hook error: Удаление ветки с силой'
one allow 'refusal of another kind' 'cat ~/.ssh/key' 'PreToolUse:Bash hook error: Не показываю приватный ключ'
: >"$TR"
jq -cn '{message:{content:[{type:"tool_use",id:"e1",name:"Edit",input:{file_path:"~/x"}}]}}' >>"$TR"
jq -cn '{message:{content:[{type:"tool_result",tool_use_id:"e1",is_error:true,content:"String to replace not found: удаляет файлы"}]}}' >>"$TR"
said e2 'python3 gen.py --out ~/work/new/unclean.txt' ok
check allow 'rm -f ~/work/new/unclean.txt' 'a failed Edit is not a refusal'
alone() { # ждём, имя, команда, ответ: файл назван только в ней
  : >"$TR"
  said n1 "$3" "$4"
  check "$1" 'rm -f ~/work/new/unclean.txt' "$2"
}
alone allow 'written by a command the user stopped' 'echo 1 > ~/work/new/unclean.txt; sleep 99' "$ESC"
alone allow 'written by a command stopped while running' 'python3 gen.py --out ~/work/new/unclean.txt' "$RUN"
alone allow 'cut command with a deletion word in grep' 'python3 gen.py --out ~/work/new/unclean.txt; grep -n rmtree src' '[Tool call interrupted: the session'
alone ask 'only an rm stopped while running named it' 'rm -f ~/work/new/unclean.txt' "$RUN"
alone allow 'written in a cut chain after rm' 'rm -rf ~/work/new/out; python3 gen.py --out ~/work/new/unclean.txt' '[Tool call interrupted: the session'
alone ask 'only the cut rm named it' 'mkdir -p ~/work/new/gen2; rm -f ~/work/new/unclean.txt' '[Tool call interrupted: the session'
alone ask 'only a cut find named it' 'find ~/work/new/unclean.txt -delete; true' '[Tool call interrupted: the session'
ask_agent() { jq -cn --arg i "$1" --arg t "$2" --argjson in "$3" '{message:{content:[{type:"tool_use",id:$i,name:$t,input:$in}]}}' >"$TR"; }
ask_agent a1 Agent '{"prompt":"сделай ~/work/new/unclean.txt и потом убери"}'
check allow 'rm -f ~/work/new/unclean.txt' 'a subagent still running'
ask_agent a2 Read '{"file_path":"~/work/new/unclean.txt"}'
jq -cn '{message:{content:[{type:"tool_result",tool_use_id:"a2",is_error:true,content:"File content (40000 tokens) exceeds maximum allowed tokens"}]}}' >>"$TR"
check allow 'rm -f ~/work/new/unclean.txt' 'another tool failed after it ran'
ln -s "$H/work/old/notes.txt" "$H/work/new/link"
check ask 'rm -f ~/work/new/link' 'symlink'

if [ "$fail" -ne 0 ]; then
  printf '%d own-rm test(s) failed\n' "$fail"
  exit 1
fi
echo 'All own-rm tests passed'
