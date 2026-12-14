#!/usr/bin/env bash
# correction-nudge.py: подсказка модели на «опять», «я же просил», «запомни»…; тишина на обычном, в claude -p и на служебном.
set -u
H="$(cd "$(dirname "$0")/.." && pwd)/kit/hooks/correction-nudge.py"
ok=0; bad=0
run() { jq -cn --arg p "$1" '{prompt:$p}' | env -u CLAUDE_CODE_ENTRYPOINT -u CLAUDE_TUNING_NUDGE ${2:-} python3 "$H"; }
ask() { if run "$1" | grep -q '"additionalContext"'; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали подсказку: $1"; fi; }
no()  { if [ -z "$(run "$1" "${2:-}")" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали тишину: $1 ${2:-}"; fi; }
ask "ты опять поставил тире"
ask "я же просил без эмодзи"
ask "сколько можно спрашивать"
ask "запомни: отчёты в ~/reports"
ask "в следующий раз сначала тесты"
ask "всегда проверяй CI перед мержем"
ask "никогда не пушь в main"
ask "I told you to use pnpm"
ask "почему я постоянно говорю одно и то же"
ask "почему не проверяешь после полного ревью"
ask "я ж сказал проверь каждый мр"
no  "сделай экспорт отчёта"
no  "сделай чтобы кэш постоянно обновлялся"
no  "сделай одно и то же для второго файла"
no  "напоминаю, релиз в пятницу"
no  "почему не проверяется валидация email"
no  "почему не исправляется баг с логином"
no  "Илья ж просил прислать отчёт"
no  "запусти тесты снова"
no  "почему всегда так медленно грузится страница"
no  "<task-notification>опять</task-notification>"
no  "[alert-triage] опять упал сервис"
no  "ты опять поставил тире" "CLAUDE_CODE_ENTRYPOINT=sdk-cli"
no  "ты опять поставил тире" "CLAUDE_TUNING_NUDGE=0"
out=$(printf 'не json' | python3 "$H"; echo "rc=$?")
if [ "$out" = "rc=0" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ мусор на входе: $out"; fi
# правило уже есть в памяти проекта → подсказка про проверку; папка проекта как у Claude Code: не [A-Za-z0-9] → «-»
T=$(mktemp -d); trap 'rm -r "$T"' EXIT
mkdir -p "$T/.claude/projects/-w-my-proj/memory"
printf -- '---\nname: ci-check\ndescription: после push дождаться пайплайна и ревью до отчёта\nmetadata:\n  type: feedback\n---\nтекст\n' > "$T/.claude/projects/-w-my-proj/memory/ci-check.md"
printf -- '---\nname: bad\ndescription: \xff\xfe\nmetadata:\n  type: feedback\n---\n' > "$T/.claude/projects/-w-my-proj/memory/bad.md"
nudge() { jq -cn --arg p "$1" --arg c "$2" '{prompt:$p, cwd:$c}' | env -u CLAUDE_CODE_ENTRYPOINT HOME="$T" python3 "$H"; }
expect() { if nudge "$1" "$2" | grep -q "$3"; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали «$3»: $1"; fi; }
expect "опять отчёт до ревью, дождись пайплайна после push" /w/my_proj "правило уже записано"
expect "опять не работает кнопка, перед сохранением нужно показать диалог, если есть ошибка" /w/my_proj "Похоже на повтор или поправку"
expect "запомни: после push дождаться пайплайна и ревью" /w/my_proj "Похоже на повтор или поправку"
printf -- '---\nname: ci-check\ndescription: после push дождаться пайплайна и ревью до отчёта\nmetadata:\n  type: feedback\n---\nпроверяется: done-checks/ci.py\n' > "$T/.claude/projects/-w-my-proj/memory/ci-check.md"
expect "опять отчёт до ревью, дождись пайплайна после push" /w/my_proj "правило с проверкой"
r=$(jq -cn '{prompt:"ты опять", cwd:5}' | env -u CLAUDE_CODE_ENTRYPOINT HOME="$T" python3 "$H")
if echo "$r" | grep -q 'Похоже на повтор'; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ cwd не строка: $r"; fi
echo "correction-nudge: ok=$ok bad=$bad"
[ "$bad" = 0 ]
