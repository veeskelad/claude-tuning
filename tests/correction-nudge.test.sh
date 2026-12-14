#!/usr/bin/env bash
# correction-nudge.py: подсказка модели на «опять», «я же просил», «запомни»…; тишина на обычном, в claude -p и на служебном.
set -u
H="$(cd "$(dirname "$0")/.." && pwd)/kit/hooks/correction-nudge.py"
ok=0; bad=0
run() { jq -cn --arg p "$1" '{prompt:$p}' | env -u CLAUDE_CODE_ENTRYPOINT -u CLAUDE_TUNING_NUDGE ${2:-} python3 "$H"; }
yes() { if run "$1" | grep -q '"additionalContext"'; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали подсказку: $1"; fi; }
no()  { if [ -z "$(run "$1" "${2:-}")" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали тишину: $1 ${2:-}"; fi; }
yes "ты опять поставил тире"
yes "я же просил без эмодзи"
yes "сколько можно спрашивать"
yes "запомни: отчёты в ~/reports"
yes "в следующий раз сначала тесты"
yes "всегда проверяй CI перед мержем"
yes "никогда не пушь в main"
yes "I told you to use pnpm"
yes "почему я постоянно говорю одно и то же"
yes "почему не проверяешь после полного ревью"
yes "я ж сказал проверь каждый мр"
no  "сделай экспорт отчёта"
no  "запусти тесты снова"
no  "почему всегда так медленно грузится страница"
no  "<task-notification>опять</task-notification>"
no  "[alert-triage] опять упал сервис"
no  "ты опять поставил тире" "CLAUDE_CODE_ENTRYPOINT=sdk-cli"
no  "ты опять поставил тире" "CLAUDE_TUNING_NUDGE=0"
out=$(printf 'не json' | python3 "$H"; echo "rc=$?")
if [ "$out" = "rc=0" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ мусор на входе: $out"; fi
# правило уже есть в памяти проекта → подсказка про проверку
T=$(mktemp -d); mkdir -p "$T/.claude/projects/-w-proj/memory"
printf -- '---\nname: ci-check\ndescription: после push дождаться пайплайна и ревью до отчёта\nmetadata:\n  type: feedback\n---\nтекст\n' > "$T/.claude/projects/-w-proj/memory/ci-check.md"
r=$(jq -cn '{prompt:"опять отчёт до ревью, дождись пайплайна после push", cwd:"/w/proj"}' | env -u CLAUDE_CODE_ENTRYPOINT HOME="$T" python3 "$H")
if echo "$r" | grep -q 'Похожее правило уже записано'; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали «правило уже записано»: $r"; fi
rm -r "$T"
echo "correction-nudge: ok=$ok bad=$bad"
[ "$bad" = 0 ]
