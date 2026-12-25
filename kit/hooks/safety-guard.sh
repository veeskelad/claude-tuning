#!/bin/bash
# Safety guard для Bash-команд (PreToolUse).
# Читает hook-JSON со stdin (Claude Code НЕ передаёт команду через env).
#
# Контракт вывода (PreToolUse advanced JSON):
#   permissionDecision "deny" -> блок, причина уходит в Claude
#   permissionDecision "ask"  -> принудительный запрос подтверждения у пользователя
#                                (перебивает defaultMode: auto)
#   нет вывода / exit 0        -> разрешить, продолжить цепочку

INPUT=$(cat)
CMD=$(printf '%s' "$INPUT" | jq -r '.tool_input.command // empty' 2>/dev/null)

# Нечего проверять -> пропуск.
[ -z "$CMD" ] && exit 0

# Тело heredoc — ДАННЫЕ для записи в файл, а не команды шелла. Судить по ним нельзя:
# иначе запись обычного скрипта блокируется из-за фразы в комментарии.
ORIGINAL_CMD=$CMD
CMD=$(printf '%s' "$CMD" | awk '
  BEGIN { skip = 0 }
  skip { if ($0 ~ ("^[[:space:]]*" delim "[[:space:]]*$")) skip = 0; next }
  {
    line = $0
    if (match(line, /<<-?[[:space:]]*("[^"]+"|'"'"'[^'"'"']+'"'"'|[A-Za-z_][A-Za-z0-9_]*)/)) {
      d = substr(line, RSTART, RLENGTH)
      sub(/^<<-?[[:space:]]*/, "", d)
      gsub(/["'"'"']/, "", d)
      delim = d
      skip = 1
    }
    print line
  }')
# Тело heredoc вырезаем, только когда его получает команда, для которой это текст, а не код.
# Первая строка остаётся в проверке целиком, команды после разделителя — тоже.
# С 23.11.2026 кроме `cat > файл` это `tee файл`, `git commit -F -` и `gh pr|issue create|edit|comment
# --body-file -`: сообщение коммита или описание PR со словами «git branch -D» получало отказ. Цепочка
# `cd x && git commit -F - <<'EOF'` тоже подходит: судим по команде, к которой привязан heredoc. Нельзя:
# конвейер (`cat <<'EOF' | bash`), подстановки, второй heredoc, разделитель без кавычек (тогда шелл
# раскрывает `$(…)` в теле).
FIRST_LINE=${ORIGINAL_CMD%%$'\n'*}
inert_heredoc() {
  local seg rest
  [[ "$FIRST_LINE" == *'<<'* ]] || return 1
  rest=${FIRST_LINE//||/ }
  [[ "$rest" != *'|'* && "$FIRST_LINE" != *'`'* && "$FIRST_LINE" != *'$('* && "$FIRST_LINE" != *'<('* && "$FIRST_LINE" != *'>('* ]] || return 1
  [[ "${FIRST_LINE#*<<}" != *'<<'* ]] || return 1
  [[ "$FIRST_LINE" == *"<<'"* || "$FIRST_LINE" == *'<<"'* || "$FIRST_LINE" == *"<<-'"* || "$FIRST_LINE" == *'<<-"'* ]] || return 1
  seg=$(printf '%s' "$FIRST_LINE" | sed -E 's/\|\||&&|;/\n/g' | grep -F '<<')
  if printf '%s' "$seg" | grep -Eq '^[[:space:]]*cat[[:space:]]'; then
    [[ "$seg" == *'>'* ]]
    return
  fi
  printf '%s' "$seg" | grep -Eq '^[[:space:]]*(tee( +-a)? +[^[:space:]<>-][^[:space:]<>]*|git( +-C +[^[:space:]]+)? +commit( +[^[:space:]]+)*( +-F +-| +--file(=| +)-)|gh +(pr|issue) +(create|edit|comment)( +[^[:space:]]+)* +--body-file +-)[[:space:]]+<<'
}
inert_heredoc || CMD=$ORIGINAL_CMD
# Python-вставка, которая только правит текст (чек-лист, доку), — тоже данные (11.12.2026). Условия — в real-command.py.
if [[ "$CMD" == *python*'<<'* ]]; then
  STRIPPED=$(printf '%s' "$CMD" | python3 -I "$(dirname "${BASH_SOURCE[0]}")/real-command.py" --strip 2>/dev/null) \
    && [ -n "$STRIPPED" ] && CMD=$STRIPPED
fi
# Перенос строки через `\` шелл склеивает: `docker \<перевод строки> rm -f x` — одна команда (27.10.2026).
CMD=${CMD//\\$'\n'/ }

emit() {
  # $1 = decision (deny|ask), $2 = reason
  jq -cn --arg d "$1" --arg r "$2" \
    '{hookSpecificOutput:{hookEventName:"PreToolUse",permissionDecision:$d,permissionDecisionReason:$r}}'
  exit 0
}

# === Ключи: значение, выведенное в терминал, попадает в чат и транскрипт ===
# CLAUDE_GUARD_SKIP_SECRETS=1 — у тебя свой страж ключей (маска вместо отказа), этот раздел ему мешал бы.
if [ "${CLAUDE_GUARD_SKIP_SECRETS:-}" != 1 ]; then
  if printf '%s' "$CMD" | grep -qE '(^|[[:space:];|&])(cat|less|more|head|tail|bat|strings|xxd|base64) +[^|;&]*(\.env([[:space:]]|$|\.[a-z]+)|id_rsa|id_ed25519|\.pem([[:space:]]|$)|\.netrc)' \
     && ! printf '%s' "$CMD" | grep -qE '\.env\.(example|sample|template)'; then
    emit deny "⛔ Вывод файла с ключами запрещён: значение попадёт в чат. Имена ключей: grep -oE '^[A-Za-z_][A-Za-z0-9_]*=' <файл>."
  fi
  if printf '%s' "$CMD" | grep -qE '(^|[[:space:];|&])(printenv|env)([[:space:]]*$|[[:space:]]*[|;&])'; then
    emit deny "⛔ Полный дамп переменных окружения выводит ключи в чат. Нужна одна переменная — проверь, что она задана: [ -n \"$ИМЯ\" ] && echo задана."
  fi
fi


# Опасное ищем только в сегментах, которые что-то ЗАПУСКАЮТ. `grep -rn "kubectl delete"
# docs/` и `echo "rm -rf /"` — чтение и печать текста, а не выполнение; на них страж
# выдавал deny и блокировал обычную работу.
# Сегмент режем по | ; && || и смотрим на первое слово. `bash -c "rm -rf /"` начинается
# не с читающего верба, поэтому проверяется целиком вместе с кавычками.
READ_ONLY='^[[:space:]]*(sudo +)?(grep|egrep|fgrep|rg|ag|ack|echo|printf|cat|bat|head|tail|less|more|jq|yq|wc|diff|comm|sort|uniq|column)\b'
# Шаблон поиска в кавычках — текст, а не команда (13.12.2026): `grep -E "rename|drop database" файл` резался по `|`
# внутри кавычек, и «drop database» шёл в проверку отдельной командой. Заменяем только литерал без $ и ` сразу после
# grep/rg и их флагов.
CMD=$(printf '%s' "$CMD" | sed -E "s/(^|[^[:alnum:]_.-])((e|f)?grep|rg|ag)(( +-[A-Za-z]+)*) +'[^'\$\`]*'/\1\2\4 PATTERN/g; s/(^|[^[:alnum:]_.-])((e|f)?grep|rg|ag)(( +-[A-Za-z]+)*) +\"[^\"\$\`]*\"/\1\2\4 PATTERN/g")
SEGMENTS=$(printf '%s' "$CMD" | sed -E 's/\|\||&&|[|;]/\n/g')
if printf '%s' "$CMD" | grep -Eq '\$\(|<\(|>\(|`'; then
  SCAN_LINES=$SEGMENTS
else
  SCAN_LINES=$(printf '%s' "$SEGMENTS" | grep -Ev "$READ_ONLY")
fi
SCAN=$(printf '%s' "$SCAN_LINES" | tr '\n' ' ')
# Не `${SCAN//…/}`: bash 3.2 на Маке тратит на замену в длинной команде с кириллицей секунды и минуты (11.12.2026).
case "$SCAN" in *[![:space:]]*) ;; *) exit 0 ;; esac

# rm с рекурсией по КОРНЮ: / , /* , ~ , $HOME , /etc , /Users , /home — путь не глубже одного
# сегмента. Прежний паттерн `rm -rf /[^t]` требовал символ ПОСЛЕ слэша, поэтому `rm -rf /`
# и `rm -fr /` проходили молча, а исключение «/t» пропускало `rm -rf /tmp/../Users`.
# Корень может стоять не первым аргументом: `rm -rf tests/ patches/ plan/ ~/` снёс домашнюю папку (Gigazine, 16.12.2025).
# Требуем границу команды перед rm: флаг Docker --rm не запускает rm.
RM_VERB='(^|[^[:alnum:]_-])rm'
RM_ROOT="$RM_VERB"' +(-[a-zA-Z-]+ +)+([^;&|]* +)?["'"'"']?(/|~|\$\{?HOME\}?)[A-Za-z0-9._-]*/?\*?["'"'"']?([[:space:]]|;|&|\||$)'

# Тестовые базы любого проекта (05.12.2026): одна простая команда psql,
# только локальный Postgres, в имени базы отдельное слово test (my_test, test_db, shop_auto_test).
if printf '%s' "$SCAN" | grep -qiE '^ *psql postgres://[a-z0-9_]+@(127\.0\.0\.1|localhost):[0-9]+/postgres -c "drop database (if exists )?([a-z0-9_]+_)?test(_[a-z0-9_]+)?" *$'; then
  exit 0
fi
# Тот же запрос в записи через -h/-p/-U/-d или с другими кавычками (11.12.2026). Подключение только к 127.0.0.1 или
# localhost, каждый -c удаляет одну тестовую базу, других параметров и команд нет. Регистр флагов важен: -H — это не хост.
test_db_drop() {  # test_db_drop [строка]: по умолчанию вся команда
  local q='"' s db host flag drop
  s=${1:-$SCAN}
  s=${s//\'/$q}
  db='(postgres|([a-z0-9_]+_)?test(_[a-z0-9_]+)?)'
  host='(127\.0\.0\.1|localhost)'
  flag="( +-h +$host| +-p +[0-9]+| +-U +[a-z0-9_]+| +-d +$db| +$db| +-[XwqAt]+| +-v +ON_ERROR_STOP=1)"
  drop="( +-[XwqAt]*c +\"(drop database|DROP DATABASE)( (if exists|IF EXISTS))? ([a-z0-9_]+_)?test(_[a-z0-9_]+)? *\")+"
  printf '%s' "$s" | grep -qE "^ *psql +\"?postgres(ql)?://[a-z0-9_]+@$host:[0-9]+/$db\"?( +-[XwqAt]+| +-v +ON_ERROR_STOP=1)*$drop( +2>&1)? *\$" && return 0
  printf '%s' "$s" | grep -qE "^ *psql$flag*$drop( +2>&1)? *\$" && printf '%s' "$s" | grep -qE " -h +$host "
}
[[ "${#SCAN}" -lt 1000 && "$SCAN" == *psql* ]] && test_db_drop && exit 0
# Та же тестовая база в цепочке (13.12.2026): `kill стенда; rm …; psql … -c "drop database x_test"`. Сегмент, который
# целиком — разрешённый psql, из проверки на необратимое убираем; остальные сегменты проверяются как обычно.
SCAN_DENY=$SCAN
if [[ "$SCAN" == *psql* ]]; then
  SCAN_DENY=""
  while IFS= read -r seg; do
    [[ "$seg" == *psql* && "${#seg}" -lt 1000 ]] && test_db_drop "$seg" && continue
    SCAN_DENY="$SCAN_DENY $seg"
  done <<< "$SCAN_LINES"
fi

with_timeout() {
  # в базовой macOS нет timeout, perl есть везде
  local t=$1
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$t" "$@"
  else
    perl -e 'alarm shift; exec @ARGV or exit 127' "$t" "$@"
  fi
}

# Безымянные тома Docker от удалённых контейнеров (25.12.2026): проходит одна простая команда
# `docker volume prune -f`. Без -a/--all и без --filter Docker 23+ (API 1.42) удаляет только безымянные тома,
# не привязанные ни к одному контейнеру, в том числе остановленному; именованные тома с данными остаются.
# Docker старше 23 той же командой удалял и именованные, поэтому версию сервера страж сверяет сам: не ответил
# или старый — прежний отказ. Через ssh, sudo, в цепочке, с кавычками и другими флагами — тоже отказ.
anon_volume_prune() {
  local re='^ *docker +volume +prune +(-f|--force) *$' api
  [[ "$ORIGINAL_CMD" =~ $re ]] || return 1
  api=$(with_timeout 5 docker version --format '{{.Server.APIVersion}}' 2>/dev/null) || return 1
  [[ "$api" =~ ^([0-9]+)\.([0-9]+)$ ]] || return 1
  [ "${BASH_REMATCH[1]}" -gt 1 ] || { [ "${BASH_REMATCH[1]}" -eq 1 ] && [ "${BASH_REMATCH[2]}" -ge 42 ]; }
}

# === Высокий риск — DENY (жёсткий блок) ===
if [[ "$SCAN" == *volume*prune* ]]; then
  anon_volume_prune && exit 0
  printf '%s' "$SCAN_DENY" | grep -qiE 'docker[[:space:]]+volume[[:space:]]+prune' \
    && emit deny "⛔ Массовое удаление томов Docker. Без вопроса проходит только одна простая команда: docker volume prune -f (Docker 23+, убирает безымянные тома без контейнера). Без -a, --filter, кавычек, перенаправлений, цепочек, ssh и sudo."
fi
if printf '%s\n' "$SCAN_LINES" | grep -qiE "$RM_ROOT" || printf '%s' "$SCAN_DENY" | grep -qiE "(drop database|drop table|drop schema|truncate table|terraform destroy|drizzle-kit push.*--force|prisma migrate reset|prisma db push.*--accept-data-loss|git reset --hard.*origin|kubectl delete|kubectl drain|docker[[:space:]]+system[[:space:]]+prune|docker[[:space:]]+(container|volume)[[:space:]]+prune|aws s3 rb|aws s3 rm.*--recursive|gcloud.*delete|heroku destroy|npm publish|pip install.*--break-system-packages|chmod( +-[A-Za-z]+)* +777)"; then
  emit deny "⛔ Необратимая команда заблокирована. Если она нужна, запусти вручную в терминале."
fi

# dropdb удаляет базу так же, как drop database (11.12.2026). Проходит тестовая база на этой машине:
# имя написано явно, в нём отдельное слово test, хост локальный или не указан. Слово в тексте и справка не считаются.
if [[ "$SCAN" == *dropdb* ]]; then
  DROPDB_OK='^[[:space:](]*((do|then|if|!|time)[[:space:]]+)*([A-Za-z0-9_./@-]*/)?dropdb'
  DROPDB_FLAG='([[:space:]]+(-h[[:space:]]*(127\.0\.0\.1|localhost)|--host=(127\.0\.0\.1|localhost)|-p[[:space:]]*[0-9]+|--port=[0-9]+|-U[[:space:]]*[A-Za-z0-9_]+|--username=[A-Za-z0-9_]+|--maintenance-db=postgres|--if-exists|--force|-[wef]))*'
  DROPDB_OK="$DROPDB_OK$DROPDB_FLAG"'[[:space:]]+["'"'"']?([a-z0-9_]+_)?test(_[a-z0-9_]+)?["'"'"']?'"$DROPDB_FLAG"'([[:space:]]+(2>&1|[12&]?>[[:space:]]*/dev/null))*[[:space:])]*$'
  DROPDB_REST=$(printf '%s\n' "$SCAN_LINES" | LC_ALL=C grep dropdb | LC_ALL=C grep -vE "$DROPDB_OK" \
    | LC_ALL=C grep -vE '^[[:space:]]*(which|type|man|command[[:space:]]+-v)[[:space:]]|dropdb[[:space:]]+(--help|--version|-V)([[:space:]]|$)')
  if printf '%s\n' "$DROPDB_REST" | LC_ALL=C grep -qE '(^|[^A-Za-z0-9_.-])dropdb[[:space:]]+-|^[[:space:](]*(([a-z]+|!|[A-Za-z_]+=[^[:space:]]*)[[:space:]]+)?([A-Za-z0-9_./@-]*/)?\\?dropdb[[:space:]]+["'"'"'$A-Za-z0-9_]|["'"'"']dropdb["'"'"'][[:space:]]*(,|[[:space:]])' \
    || printf '%s\n' "$DROPDB_REST" | LC_ALL=C grep -qE '(^|[^A-Za-z0-9_.-])(ssh|docker|podman|kubectl|sudo|su|xargs|bash|sh|zsh|env|timeout|nohup|exec|eval)[[:space:]].*dropdb([[:space:]]|$|["'"'"'])'; then
    emit deny "⛔ dropdb удаляет базу целиком. Сам можно только тестовую на этой машине, имя явно и со словом test: dropdb -h 127.0.0.1 -p <порт> -U <роль> <имя>_test. Другую базу удаляет владелец в терминале."
  fi
fi

# === Контейнеры Docker (27.10.2026): свои тестовые агент убирает сам ===
# Удалить с -f, остановить или убить можно контейнер с меткой claude.agent.session=<session_id этой
# сессии>: на готовый контейнер метку не повесить, значит, её поставил агент при создании. Остальные —
# как раньше: удаление deny, остановка ask. Исключение — только для одной простой команды без кавычек,
# подстановок, цепочек, sudo и глобальных флагов docker: иначе неясно, какие цели и на каком демоне.
# Удалённый демон (29.10.2026): `ssh [-o BatchMode|ConnectTimeout|ServerAliveInterval=…] <хост> docker rm -f <имя>`
# — метку страж сверяет тем же docker inspect через ssh на этот хост.
# Кавычки и `\` для поиска вырезаем: `docker rm "-f" x` и `"docker" rm -f x` шелл выполнит так же.
AGENT_LABEL=claude.agent.session
SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty' 2>/dev/null)
[[ "$SID" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{7,127}$ ]] || SID=""
DOCKER_SCAN=$(printf '%s' "$SCAN_LINES" | tr -d "\"'\\\\")
DOCKER_AT='(^|[^[:alnum:]_.-])docker([[:space:]]+-[^[:space:]]+([[:space:]]+[^-[:space:]][^[:space:]]*)?)*[[:space:]]+(container[[:space:]]+)?'


OWN_WHY=""
own_containers_only() {
  local LC_ALL=C re sub tok i n out host="" dcmd
  local -a toks targets
  [ -n "$SID" ] || { OWN_WHY="в данных хука нет session_id"; return 1; }
  re='^ *(ssh( +-o +(BatchMode|ConnectTimeout|ServerAliveInterval)=[A-Za-z0-9]+)* +([A-Za-z0-9][A-Za-z0-9._-]*) +)?docker +(container +)?(rm|remove|stop|kill)( +[A-Za-z0-9_.=-]+)+ *$'
  [[ "$ORIGINAL_CMD" =~ $re ]] || { OWN_WHY="команда не одна простая [ssh <хост>] docker rm/stop/kill с именами без кавычек"; return 1; }
  host=${BASH_REMATCH[4]}
  sub=${BASH_REMATCH[6]}
  [ "$sub" = remove ] && sub=rm
  dcmd=${ORIGINAL_CMD#"${ORIGINAL_CMD%%docker *}"}
  read -r -a toks <<<"$dcmd"
  i=2
  [ "${toks[1]}" = container ] && i=3
  n=${#toks[@]}
  targets=()
  while [ "$i" -lt "$n" ]; do
    tok=${toks[$i]}
    case "$sub $tok" in
      "rm -f" | "rm --force" | "rm -v" | "rm --volumes" | "rm -fv" | "rm -vf") ;;
      "stop --time="[0-9]* | "stop --timeout="[0-9]* | "stop --signal="[A-Z0-9]* | "kill --signal="[A-Z0-9]*) ;;
      *" -"*) OWN_WHY="флаг $tok не из списка разрешённых"; return 1 ;;
      *)
        [[ "$tok" =~ ^[A-Za-z0-9][A-Za-z0-9_.-]+$ ]] || { OWN_WHY="имя $tok не похоже на контейнер"; return 1; }
        targets+=("$tok")
        ;;
    esac
    i=$((i + 1))
  done
  [ "${#targets[@]}" -gt 0 ] || { OWN_WHY="не названо ни одного контейнера"; return 1; }
  if [ -n "$host" ]; then
    out=$(with_timeout 15 ssh -o BatchMode=yes -o ConnectTimeout=5 "$host" \
      "docker container inspect --format '{{json (index .Config.Labels \"$AGENT_LABEL\")}}' ${targets[*]}" 2>/dev/null) \
      || { OWN_WHY="docker inspect на $host не ответил или такого контейнера нет"; return 1; }
  else
    out=$(with_timeout 5 docker container inspect --format "{{json (index .Config.Labels \"$AGENT_LABEL\")}}" "${targets[@]}" 2>/dev/null) \
      || { OWN_WHY="docker inspect не ответил или такого контейнера нет"; return 1; }
  fi
  if [ "$(printf '%s\n' "$out" | grep -c .)" -ne "${#targets[@]}" ] \
    || [ -n "$(printf '%s\n' "$out" | grep -vxF "\"$SID\"")" ]; then
    OWN_WHY="у контейнера нет метки этой сессии"
    return 1
  fi
  return 0
}

DOCKER_FORCE=0
DOCKER_HALT=0
printf '%s\n' "$DOCKER_SCAN" | grep -iE "$DOCKER_AT"'(rm|remove)([[:space:]]|$)' \
  | grep -qE '[[:space:]](-[a-zA-Z]*f[a-zA-Z]*(=[^[:space:]]*)?|--force(=[^[:space:]]*)?)([[:space:]]|$)' && DOCKER_FORCE=1
printf '%s\n' "$DOCKER_SCAN" | grep -qiE "$DOCKER_AT"'(stop|kill)([[:space:]]|$)' && DOCKER_HALT=1
if [ $((DOCKER_FORCE + DOCKER_HALT)) -gt 0 ] && ! own_containers_only; then
  [ "$DOCKER_FORCE" = 1 ] && emit deny "⛔ Удалить можно только свой контейнер: с меткой $AGENT_LABEL=${SID:-<id сессии>}, одной командой docker rm -f <имя> без кавычек, цепочек и \$(…). Причина отказа: $OWN_WHY. Чужой или без метки пусть удалит владелец в терминале."
  emit ask "⚠️ Остановка чужого или непомеченного контейнера ($OWN_WHY). Свой, с меткой $AGENT_LABEL=${SID:-<id сессии>}, останавливай одной командой docker stop <имя> без кавычек и цепочек."
fi

# Контейнер в фоне без метки этой сессии потом не убрать без владельца — метку просим сразу.
# Только локальный docker в начале сегмента: через ssh и sudo метка не поможет.
if [ -n "$SID" ] \
  && printf '%s\n' "$DOCKER_SCAN" | grep -qE '^[[:space:]]*docker[[:space:]]+(container[[:space:]]+)?(create([[:space:]]|$)|run[[:space:]](.*[[:space:]])?(-[a-zA-Z]*d[a-zA-Z]*|--detach(=true)?)([[:space:]]|$))' \
  && ! printf '%s' "$CMD" | grep -qE "(--label(=|[[:space:]]+)|-l[[:space:]]*)[\"']?claude\\.agent\\.session=$SID([\"'[:space:]]|$)"; then
  emit deny "⛔ Контейнер в фоне без метки сессии потом не убрать без владельца. Добавь --label $AGENT_LABEL=$SID и повтори."
fi

# === Средний риск — ASK (запрос подтверждения) ===
# rm -rf по абсолютному/домашнему пути: не корень, но и не рабочий каталог. Временные
# каталоги (в т.ч. scratchpad сессии в /private/tmp) не трогаем — их уборка штатна.
# `..` в пути снимает исключение: из /tmp им уходят куда угодно (`rm -rf /tmp/../Users`).
# Временные пути вырезаются из строки по одному, остальные абсолютные пути проверяются как обычно:
# `rm -rf ./build /tmp/x` проходит, `rm -rf /tmp/x /etc/y` спрашивает.
# Бэкап по имени (19.11.2026): в bypass вопрос стража становится отказом, и бэкапы с ключами оставались лежать.
# Проходит одна простая команда `rm -f` без рекурсии, где каждый аргумент — явный путь к файлу *.bak или
# *.bak-<метка>: без масок, `..`, `$`, кавычек и цепочек. Можно через `ssh [-o K=V] <хост>`, удалённую команду —
# целиком в одинарных кавычках. Чей это бэкап, по строке не понять: правило по имени. Оригинал остаётся на месте.
bak_only_rm() {
  local c=$ORIGINAL_CMD re a
  c=${c//\\$'\n'/ }
  [[ "$c" == *$'\n'* ]] && return 1
  re='^ *ssh( +-o +[A-Za-z]+=[A-Za-z0-9]+)* +[A-Za-z0-9][A-Za-z0-9._@-]* +(.*)$'
  if [[ "$c" =~ $re ]]; then
    c=${BASH_REMATCH[2]}
    [[ ${#c} -ge 2 && "$c" == \'*\' ]] && c=${c:1:${#c}-2}
  fi
  re='^ *rm +-f( +[A-Za-z0-9._/~+@:,=-]+)+ *$'
  [[ "$c" =~ $re ]] || return 1
  for a in ${c#*-f}; do
    [[ "$a" == *..* ]] && return 1
    [[ "${a##*/}" =~ \.bak(-[A-Za-z0-9._-]+)?$ ]] || return 1
  done
}
SCAN_RM=$SCAN_LINES
if printf '%s' "$SCAN" | grep -q '\.\.'; then
  # `..` стоит где-то ещё (`cd ../x`, `main..HEAD`): не считаем только отдельные `rm` по явным временным путям без `..`,
  # `$`, масок и кавычек (11.12.2026). Всё остальное в команде проверяется как обычно.
  SCAN_RM=$(printf '%s\n' "$SCAN_LINES" | grep -vE '^[[:space:]]*rm( +-[a-zA-Z]+)+( +(/tmp/|/private/tmp/|/var/folders/)(\.?[A-Za-z0-9_/+@:,=-]+)+)+( +2>/dev/null)?[[:space:]]*$')
else
  SCAN_RM=$(printf '%s' "$SCAN_LINES" | sed -E 's#(^|[[:space:]])["'"'"']?(/tmp/|/private/tmp/|/var/folders/)[^[:space:];&|]*#\1#g')
fi
# Своё в любом месте (13.12.2026): own-rm.py пропускает команду,
# если каждый rm в ней, в том числе в цепочке, после ssh, sudo и docker exec, удаляет временный путь или файл и папку,
# созданные после начала сессии (stat на этой машине, stat -c %W на сервере). Условия — в самом own-rm.py.
OWN_RM_WHY=""
own_rm() {
  local out
  out=$(printf '%s' "$INPUT" | with_timeout 25 python3 -I "$(dirname "${BASH_SOURCE[0]}")/own-rm.py" 2>/dev/null)
  [ "$out" = ok ] && return 0
  OWN_RM_WHY=${out#no$'\t'}
  return 1
}
if printf '%s' "$SCAN_RM" | grep -qE "$RM_VERB"' +(-[a-zA-Z-]+ +)+([^;&|]* +)?["'"'"']?(/|~/|\$\{?HOME\}?/)' && ! bak_only_rm && ! own_rm; then
  emit ask "⚠️ Удаление не своего файла (${OWN_RM_WHY:-не разобрал команду}). Сам удаляй только своё: явный полный путь без масок, .. и \$(…), файл или папку, созданные в этой сессии, или временный путь /tmp."
fi

# Скрипт, который удаляет файлы. 48 218 файлов за 103 с (сентябрь 2026) стёр не rm, а скрипт
# очистки, который агент написал сам: в команде запуска удаления не видно. Поэтому при запуске
# интерпретатора смотрим в сам файл (и во встроенный код) и показываем человеку до запуска.
DEL_RE='shutil\.rmtree|os\.(remove|unlink|rmdir|removedirs)\(|\.unlink\(|\.rmtree\(|send2trash|fs\.(rm|rmSync|unlink|unlinkSync|rmdir|rmdirSync)\(|fs\.promises\.(rm|unlink)|Remove-Item|(^|[[:space:];&|])rm +-[a-zA-Z]*[rR]'
INTERP='(^|[[:space:]])(python[0-9.]*|node|deno|bun|tsx|ts-node|bash|sh|zsh|ruby|perl|pwsh|powershell)([[:space:]]|$)'
# Просмотренные человеком скрипты: строки `<sha256>  <путь>`, как печатает `shasum -a 256`. Сверка по
# содержимому, а не по имени: правка файла меняет хеш, и вопрос возвращается. Пополняет человек.
REVIEWED=${CLAUDE_GUARD_REVIEWED:-$HOME/.claude/hooks/reviewed-scripts.sha256}
reviewed() {
  [ -f "$REVIEWED" ] || return 1
  local h
  h=$( { sha256sum "$1" 2>/dev/null || shasum -a 256 "$1" 2>/dev/null; } | cut -d' ' -f1)
  [ -n "$h" ] && grep -q "^$h " "$REVIEWED"
}
# Тест на своём временном каталоге проходит без вопроса (28.10.2026): в bypass вопрос становился отказом, и агент
# не мог прогнать тесты, которые за собой убирают. Условия: bash-скрипт в tests/ или с test в имени сам заводит
# каталог mktemp -d, и каждый rm -r в нём удаляет путь от своей переменной в кавычках ("$d/x", "${T}") без .. и
# масок. Переменная задана в этом же файле, и каждое её значение — mktemp, путь внутри переменной, заданной только
# через mktemp, или вызов функции из этого же файла. `d=$HOME`, `d=$(dirname …)`, абсолютный путь, rm без кавычек,
# rmtree и unlink — по-прежнему вопрос.
RM_R='(^|[[:space:];&|])rm +-[a-zA-Z]*[rR]'
assigns() {  # assigns <файл> <переменная>: значения её присваиваний до пробела или ;
  grep -oE "(^|[^A-Za-z0-9_])$2=[^[:space:];]*" "$1" | sed -E "s/^.*$2=//"
}
tmp_var() {  # переменная задана только из mktemp
  local a
  a=$(assigns "$1" "$2")
  [ -n "$a" ] && ! printf '%s\n' "$a" | grep -qvE '^"?\$\(mktemp'
}
safe_value() {  # safe_value <файл> <значение присваивания>
  local x
  case "$2" in *..*) return 1 ;; esac
  printf '%s' "$2" | grep -qE '^"?\$\(mktemp' && return 0
  x=$(printf '%s' "$2" | sed -nE 's/^"?\$\(([A-Za-z_][A-Za-z0-9_]*).*/\1/p')
  if [ -n "$x" ]; then grep -qE "^[[:space:]]*(function +)?$x *\(\)" "$1"; return; fi
  x=$(printf '%s' "$2" | sed -nE 's/^"?\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?"?(\/.*)?$/\1/p')
  [ -n "$x" ] && tmp_var "$1" "$x"
}
tmp_test() {  # tmp_test <файл>: тест, который удаляет только внутри своего временного каталога
  local f=$1 t v a x
  case "$f" in *.sh | *.bash | *.zsh) ;; *) return 1 ;; esac
  case "$f" in */tests/* | */test/*) ;; *) case "${f##*/}" in *test*) ;; *) return 1 ;; esac ;; esac
  grep -qE '(^|[^A-Za-z0-9_])mktemp( +-[a-zA-Z]+)* +-[a-zA-Z]*d' "$f" || return 1
  grep -E "$DEL_RE" "$f" | grep -qvE "$RM_R" && return 1
  t=$(grep -oE "$RM_R"'[a-zA-Z]*( +-[a-zA-Z-]+)* +[^;&|)#'"'"']*' "$f" \
    | sed -E 's/^[[:space:];&|]*rm +(-[a-zA-Z-]+ +)*//' | tr -s ' \t' '\n\n' \
    | grep -vE '^(--|/dev/null|(&|[0-9]*)>{1,2}(&[0-9]+|/dev/null)?)?$')
  [ -n "$t" ] || return 1
  printf '%s\n' "$t" | grep -qvE '^"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?(/[^"*?$`]*)?"$' && return 1
  printf '%s\n' "$t" | grep -q '\.\.' && return 1
  for v in $(printf '%s\n' "$t" | sed -E 's/^"\$\{?([A-Za-z_][A-Za-z0-9_]*).*/\1/' | sort -u); do
    a=$(assigns "$f" "$v")
    [ -n "$a" ] || return 1
    while IFS= read -r x; do
      safe_value "$f" "$x" || return 1
    done <<EOF
$a
EOF
  done
}
# Скрипт из git без правок, чей последний коммит уже в основной ветке origin (13.12.2026): его код прошёл MR или ревью,
# это инструмент проекта, а не набросок агента. Своя запушенная ветка не в счёт: агент пушит её сам. Набросок (48 218
# файлов в сентябре) не закоммичен, правлен или есть только в ветке задачи — вопрос.
pushed_script() {
  local d n c ref
  d=$(cd -P "$(dirname "$1")" 2>/dev/null && pwd -P) || return 1
  n=$(basename "$1")
  git -C "$d" ls-files --error-unmatch -- "$n" >/dev/null 2>&1 || return 1
  git -C "$d" diff --quiet HEAD -- "$n" 2>/dev/null || return 1
  c=$(git -C "$d" log -1 --format=%H -- "$n" 2>/dev/null) && [ -n "$c" ] || return 1
  for ref in origin/HEAD origin/main origin/master; do
    git -C "$d" rev-parse -q --verify "refs/remotes/$ref^{commit}" >/dev/null 2>&1 || continue
    git -C "$d" merge-base --is-ancestor "$c" "$ref" 2>/dev/null
    return
  done
  return 1
}
# Запуск, а не упоминание (13.12.2026): файлы скриптов берём из строк, которые что-то запускают: в строке есть
# интерпретатор (где угодно: `npx tsx x.ts`, `docker compose run app python3 x.py`, `timeout 0.5 python3 x.py`) или
# первое слово — путь к скрипту, `source` или `.` (после sudo, nohup, env, time, `(`, `{`, if/then/do, xargs, watch и
# их параметров). В такой строке смотрим все файлы-скрипты, в кавычках тоже: `python3 "x.py"`, `bash -c "python3 x.py"`,
# `python3 runner.py danger.sh`. Строки режем и по одиночному `&`: `git status & python3 x.py` — два запуска.
# Не запуск:
# - строка, где первое слово git, gh или glab (`git commit -m "… bash x.sh"`), кроме `git bisect run`, `submodule foreach`,
#   `filter-branch`, `--exec`, `-x` и `-c` с псевдонимом, pager, editor, sshCommand, fsmonitor: они запускают команду;
# - сообщение на git/gh-строке: `-m|--message|--body|--title "…"` без `$(`, тело `$(cat <<'EOF' … EOF)` с разделителем
#   в кавычках (закрывает и `EOF)`, `EOF ;)` — разделитель и любой знак не из имени) и следующие строки незакрытых `"…"` (кавычки считаются как в шелле: внутри `'…'`, после `#` и с `\` не в счёт).
#   Строка с `$(`, `$'…'` или обратной кавычкой (кроме `$(cat <<'EOF'`) пропуск не открывает, а внутри пропуска
#   закрывает его и возвращает строки в проверку: кавычки там вложенные, и шелл выполнит подстановку. Пропуск, который
#   так и не закрылся до конца команды, тоже возвращает строки в проверку;
# - `python3 -m pytest|py_compile|compileall|mypy|black|ruff|flake8|pylint|isort`, `node --check|-c` и `bash -n`.
#   pytest импортирует названный файл и выполнит его верхний уровень: это сознательная уступка, иначе каждый прогон
#   тестов, которые убирают за собой временную папку, получал бы вопрос, а в bypass — отказ.
# `sed -n … x.py` и `git add x.sh` интерпретатора не содержат.
SCRIPT_EXT='\.(py|js|mjs|cjs|ts|sh|bash|zsh|rb|pl|ps1)'
RUN_LEAD='(sudo|doas|nohup|time|env|nice|exec|command|timeout|gtimeout|caffeinate|xargs|watch|if|then|do|else|elif|while|until|!|\(|\{|uv +run|poetry +run|pipenv +run|-[A-Za-z-]+(=[^[:space:]]*)?( +[A-Za-z0-9_.@-]+)?|[0-9.]+[smh]?|[A-Za-z_][A-Za-z0-9_]*=[^[:space:]]*)'
SCRIPT_RUN="$INTERP"'|[/(`](python[0-9.]*|node|deno|bun|tsx|ts-node|bash|sh|zsh|ruby|perl|pwsh|powershell)([[:space:]]|$)|^[[:space:]]*('"$RUN_LEAD"'[[:space:]]*)*["'"'"']?(source|\.|(\./|/|~/|[A-Za-z0-9_.-]+/)[^[:space:]"'"'"']*'"$SCRIPT_EXT"')([]"'"'"'[:space:]);}]|$)'
RUN_SRC=$(printf '%s\n' "$CMD" | awk -v sq="'" '
  # Разбор строки как шелл: st=1 — строка начинается внутри "…". Возвращает 1, если строка кончается внутри "…";
  # closeat — позиция первой закрывающей ". Внутри "…" действует только \; вне — '"'"'…'"'"' целиком и # после пробела.
  function scan(t, st,   i, j, c, n) {
    n = length(t); closeat = 0
    for (i = 1; i <= n; i++) {
      c = substr(t, i, 1)
      if (c == "\\") { i++; continue }
      if (st) { if (c == "\"") { st = 0; if (!closeat) closeat = i }; continue }
      if (c == "\"") { st = 1; continue }
      if (c == sq) { j = index(substr(t, i + 1), sq); if (!j) return 0; i += j; continue }
      if (c == "#" && (i == 1 || substr(t, i - 1, 1) ~ /[ \t;&|(]/)) return 0
    }
    return st
  }
  # Содержимое каждой подстановки (`$(…)`, `<(…)`, `>(…)`, обратные кавычки) — отдельной строкой: `git commit -m "x $(./clean.sh)"` запускает скрипт.
  function subs(t,   i, n, k, parts) {
    u = t
    while (match(u, /[$<>]\(/)) { u = substr(u, RSTART + 2); print u }
    n = split(t, parts, "`"); for (k = 2; k <= n; k += 2) print parts[k]
  }
  delim != "" {
    buf = buf $0 "\n"; x = $0; gsub(/^[ \t]+|[ \t]+$/, "", x)
    if (x == delim) { delim = ""; buf = "" }
    else if (x ~ ("^" delim "([^A-Za-z0-9_]|$)")) { x = substr(x, length(delim) + 1); delim = ""; buf = ""; print x; subs(x) }
    next
  }
  inq {
    buf = buf $0 "\n"
    if ($0 ~ /\$\(|\$'"'"'|`/) { printf "%s", buf; buf = ""; inq = 0; subs($0); next }
    inq = scan($0, 1)
    if (closeat) { buf = ""; print substr($0, closeat + 1) }
    next
  }
  {
    line = $0
    git = line ~ /(^|&&|;|\|\|)[ \t]*(git|gh|glab)[ \t]/
    if (git) {
      gsub(/(-m|--message|--body|--title)[ =]+"[^"$`\\]*"/, "-m MSG", line)
      gsub(/(-m|--message|--body|--title)[ =]+'"'"'[^'"'"']*'"'"'/, "-m MSG", line)
    }
    print line
    subs(line)
    if (!git) next
    if (match(line, /\$\([ \t]*cat[ \t]*<<-?[ \t]*["'"'"'][A-Za-z_][A-Za-z0-9_]*["'"'"'][ \t]*$/)) {
      delim = substr(line, RSTART, RLENGTH); sub(/^.*<<-?[ \t]*["'"'"']/, "", delim); sub(/["'"'"'][ \t]*$/, "", delim)
      next
    }
    if (line !~ /\$\(|\$'"'"'|`/) inq = scan(line, 0)
  }
  END { if (delim != "" || inq) printf "%s", buf }')
RUN_SEG=$(printf '%s' "$RUN_SRC" | sed -E 's/\|\||&&|[|;&]/\n/g')
if ! printf '%s' "$RUN_SRC" | grep -Eq '\$\(|<\(|>\(|`'; then
  RUN_SEG=$(printf '%s\n' "$RUN_SEG" | grep -Ev "$READ_ONLY")
fi
RUN_LINES=$(printf '%s\n' "$RUN_SEG" | grep -E "$SCRIPT_RUN" \
  | grep -vE '^[[:space:]]*(git|gh|glab)([[:space:]]|$)' \
  ; printf '%s\n' "$RUN_SEG" | grep -E '^[[:space:]]*git([[:space:]]|$)' | grep -E '(^|[[:space:]])(bisect|foreach|filter-branch|--exec|-x)([[:space:]=]|$)|[[:space:]]-c +[^[:space:]]*(alias\.|[pP]ager|[eE]ditor|[sS]sh[cC]ommand|[fF]s[mM]onitor)' \
    | tr "\"'" '  ' | grep -E "$SCRIPT_RUN")
RUN_LINES=$(printf '%s\n' "$RUN_LINES" | grep -v '^[[:space:]]*$' \
  | grep -vE '(^|[[:space:]/])python[0-9.]*( +-[A-Za-z]+( +[^-[:space:]][^[:space:]]*)?)* +-m +(pytest|py_compile|compileall|mypy|black|ruff|flake8|pylint|isort)([[:space:]]|$)|(^|[[:space:]/])node( +-[A-Za-z-]+)* +(--check|-c)([[:space:]]|$)|(^|[[:space:]/])(bash|sh|zsh)( +-[A-Za-z]+)* +-n([[:space:]]|$)')
if [ -n "$RUN_LINES" ]; then
  HCWD=$(printf '%s' "$INPUT" | jq -r '.cwd // empty' 2>/dev/null)
  for f in $(printf '%s\n' "$RUN_LINES" | grep -oE '[^[:space:]"'"'"'()]+'"$SCRIPT_EXT"'([]"'"'"'[:space:]);}]|$)' | tr -d "\"'();}"); do
    p=$f
    case "$p" in
      /*) ;;
      '~/'*) p="$HOME/${p#'~/'}" ;;
      *) [ -n "$HCWD" ] && p="$HCWD/$p" ;;
    esac
    # Сам страж перечисляет шаблоны удаления и иначе ловил бы себя: `… | bash safety-guard.sh` при проверке.
    [ "$p" -ef "${BASH_SOURCE[0]}" ] && continue
    if [ -f "$p" ] && grep -qE "$DEL_RE" "$p" 2>/dev/null && ! reviewed "$p" && ! tmp_test "$p" && ! pushed_script "$p"; then
      emit ask "⚠️ Скрипт $f удаляет файлы, и его нет в основной ветке origin без правок. Посмотри, какие папки он трогает. Скрипт проекта, уже влитый в main и не правленый, проходит сам."
    fi
  done
fi
if printf '%s' "$SCAN" | grep -qE "$INTERP"; then
  if printf '%s' "$ORIGINAL_CMD" | grep -qE 'shutil\.rmtree|os\.(remove|unlink|rmdir|removedirs)\(|\.unlink\(|\.(rm|rmSync|unlinkSync|rmdirSync)\(|Remove-Item'; then
    emit ask "⚠️ Встроенный скрипт удаляет файлы. Посмотри, какие папки он трогает, прежде чем подтвердить."
  fi
fi

# Удаление ветки с силой (23.11.2026). GitLab мержит squash-ом, и git сам такую ветку смерженной не считает:
# `-d` отказывает, `-D` страж спрашивал, а в bypass вопрос становится отказом, и ветки копились. Проходит одна
# простая команда `git [-C <папка>] branch -D|-d|--delete [-f|--force] <ветка>...` без кавычек, `$`, цепочек и
# `..`, если каждая ветка уже в origin/main (или origin/master): предок, patch-эквивалент по git cherry или
# squash, когда каждый файл, тронутый веткой, в origin/main уже такой же. Та же проверка, что у worktree-cleanup.
# Невлитая, чужой ref, команда в цепочке — вопрос, как раньше. Простой `-d` безопасен сам: git не удалит невлитое.
BRANCH_WHY=""
# Влитый PR на GitHub (13.12.2026): squash-мерж меняет коммиты, и после следующих правок в main сравнение файлов уже не
# сходится. Если в репозитории с origin на github.com есть влитый PR из этой ветки и голова ветки та же, что у PR, ветка
# влита. gh спрашивается не дольше 10 с; нет ответа — как раньше.
merged_pr() {  # merged_pr <папка> <ветка> <sha>
  local url oid
  url=$(git -C "$1" remote get-url origin 2>/dev/null)
  [[ "$url" == *github.com[:/]* ]] && command -v gh >/dev/null 2>&1 || return 1
  oid=$(cd "$1" && with_timeout 10 gh pr list --head "$2" --state merged --json headRefOid -q '.[].headRefOid' 2>/dev/null)
  [ -n "$oid" ] && printf '%s\n' "$oid" | grep -qx "$3"
}
# Цепочки (13.12.2026): из 103 прошлых вопросов 94 были про `git worktree remove … && git branch -D …`. Каждое удаление
# ветки в команде проверяется отдельно; `cd` в той же команде — вопрос (неясно, в каком репозитории ветка).
merged_branches_only() {
  local seg n=0
  while IFS= read -r seg; do
    [ -n "$seg" ] || continue
    n=$((n + 1))
    merged_branch_seg "$seg" || return 1
  done <<< "$BRANCH_SEG"
  [ "$n" -gt 0 ] || { BRANCH_WHY="не нашёл команду удаления ветки"; return 1; }
  # С cd или pushd в команде (в любом месте: `{ cd x; …; }`, `if cd x`) папку считает шелл после перехода, а страж — от
  # папки сессии. Поэтому тогда у каждой git branch нужен -C с полным путём.
  if printf '%s\n' "$DOCKER_SCAN" | grep -qE '(^|[^[:alnum:]_./-])(cd|pushd)([[:space:]]|$)' \
    && printf '%s\n' "$BRANCH_SEG" | grep -qvE '^ *git +-C +(/|~/|~ )'; then
    BRANCH_WHY="в команде есть cd, а у git branch нет -C <полный путь>"
    return 1
  fi
}
merged_branch_seg() {
  local LC_ALL=C re dir tok ref b h mb ch del=0 hcwd
  local -a toks names
  re='^ *git( +-C +([A-Za-z0-9_./~-]+))? +branch( +[A-Za-z0-9_./-]+)+ *$'
  [[ "$1" =~ $re ]] || { BRANCH_WHY="не простая команда git [-C <папка>] branch -D <ветка>: $1"; return 1; }
  dir=${BASH_REMATCH[2]}
  hcwd=$(printf '%s' "$INPUT" | jq -r '.cwd // empty' 2>/dev/null)
  case "$dir" in
    '') dir=$hcwd ;;
    '~') dir=$HOME ;;
    '~/'*) dir="$HOME/${dir#'~/'}" ;;
    /*) ;;
    *) [ -n "$hcwd" ] && dir="$hcwd/$dir" ;;
  esac
  [ -n "$dir" ] && git -C "$dir" rev-parse --git-dir >/dev/null 2>&1 || { BRANCH_WHY="папка $dir не git-репозиторий"; return 1; }
  read -r -a toks <<<"${1#*branch }"
  names=()
  for tok in "${toks[@]}"; do
    case "$tok" in
      -D | -d | --delete | -f | --force | -Df | -fD | -df | -fd) case "$tok" in *[dD]* | --delete) del=1 ;; esac ;;
      -*) BRANCH_WHY="флаг $tok не из списка разрешённых"; return 1 ;;
      *..* | *.lock | */) BRANCH_WHY="имя $tok не похоже на ветку"; return 1 ;;
      *) names+=("$tok") ;;
    esac
  done
  [ "$del" = 1 ] && [ "${#names[@]}" -gt 0 ] || { BRANCH_WHY="не названо ни одной ветки"; return 1; }
  for ref in origin/main origin/master ""; do
    [ -n "$ref" ] && git -C "$dir" rev-parse -q --verify "refs/remotes/$ref^{commit}" >/dev/null && break
  done
  [ -n "$ref" ] || { BRANCH_WHY="в $dir нет origin/main и origin/master"; return 1; }
  for b in "${names[@]}"; do
    h=$(git -C "$dir" rev-parse -q --verify "refs/heads/$b^{commit}") || { BRANCH_WHY="локальной ветки $b нет"; return 1; }
    git -C "$dir" merge-base --is-ancestor "$h" "$ref" 2>/dev/null && continue
    ch=$(git -C "$dir" cherry "$ref" "$h" 2>/dev/null) && [ -n "$ch" ] && ! printf '%s\n' "$ch" | grep -q '^+' && continue
    mb=$(git -C "$dir" merge-base "$ref" "$h" 2>/dev/null) \
      && ! git -C "$dir" diff --quiet "$mb" "$h" 2>/dev/null \
      && git -C "$dir" diff -z --name-only "$mb" "$h" 2>/dev/null | xargs -0 git -C "$dir" diff --quiet "$ref" "$h" -- >/dev/null 2>&1 \
      && continue
    merged_pr "$dir" "$b" "$h" && continue
    BRANCH_WHY="ветка $b не влита в $ref: в ней есть правки, которых там нет"
    return 1
  done
}
# Ищем по тексту без кавычек и с границей, как у docker: `bash -c 'git branch -D x'`, `(git branch -D x)`,
# `git -c k=v branch "-D" x` шелл выполнит так же.
BRANCH_SEG=$(printf '%s\n' "$DOCKER_SCAN" | grep -E '(^|[^[:alnum:]_.-])git([[:space:]]+-[^[:space:]]+([[:space:]]+[^-[:space:]][^[:space:]]*)?)*[[:space:]]+branch([[:space:]]|$)' \
  | grep -E '[[:space:]](-[a-zA-Z]*[dD][a-zA-Z]*|--delete)([[:space:]]|$)')
if [ -n "$BRANCH_SEG" ] && { printf '%s\n' "$BRANCH_SEG" | grep -qE '[[:space:]]-[a-zA-Z]*D' \
  || { printf '%s\n' "$BRANCH_SEG" | grep -qE '[[:space:]](-[a-zA-Z]*d[a-zA-Z]*|--delete)([[:space:]]|$)' \
    && printf '%s\n' "$BRANCH_SEG" | grep -qE '[[:space:]](-[a-zA-Z]*f[a-zA-Z]*|--force)([[:space:]]|$)'; }; } \
  && ! merged_branches_only; then
  emit ask "⚠️ Удаление ветки с силой ($BRANCH_WHY). Влитую ветку (в origin/main или влитый PR на GitHub) удаляй командой git -C <папка> branch -D <ветка> без кавычек и \$(…), можно в цепочке."
fi

# Слова нашлись — смотрим, запускает ли их команда (11.12.2026): раньше страж отказывал на `last -x reboot`, на правку
# чек-листа с текстом «systemctl restart nginx» и на сообщение коммита. Разбор — real-command.py рядом; не разобрал,
# нет python3 или самого файла — решаем по словам, как раньше.
if printf '%s' "$SCAN" | grep -qiE '(systemctl|reboot|shutdown|git +([^|;]* )?(push|reset|clean|checkout) )'; then
  REAL=$(printf '%s' "$ORIGINAL_CMD" | with_timeout 5 python3 -I "$(dirname "${BASH_SOURCE[0]}")/real-command.py" 2>/dev/null) || REAL=unsure
  if [[ "$REAL" == *unsure* ]]; then
    printf '%s' "$SCAN" | grep -qiE '(systemctl restart|systemctl stop|systemctl disable|reboot|shutdown)' && REAL="$REAL service access"
    printf '%s' "$SCAN" | grep -qiE '(git push +([^|;]* )?(--force|-f)( |$)|git reset +--hard|git clean +-[a-z]*f|git checkout +-- +\.)' && REAL="$REAL git"
  fi
  # git раньше сервиса: отказ строже вопроса, и в одной команде он важнее.
  [[ "$REAL" == *git* ]] && emit ask "⚠️ Команда переписывает историю или стирает незакоммиченное. Проверь цель перед подтверждением."
  # База, кластер, Docker, Vault, балансировщик (13.12.2026): рестарт роняет чужую работу, поэтому вопрос.
  [[ "$REAL" == *critical* ]] && emit ask "⚠️ Перезапуск базы, кластера, Docker, Vault или балансировщика. Проверь хост и сервис перед подтверждением."
  # Перезагрузка или сервис, без которого не войти на хост (sshd, сеть, firewall, VPN-туннель): ошибка оставит без доступа.
  [[ "$REAL" == *access* ]] && emit ask "⚠️ Перезагрузка или сервис, от которого зависит вход на хост. Проверь хост и сервис перед подтверждением."
  # Остальные сервисы агент перезапускает сам (13.12.2026): в bypass вопрос стража становится отказом, и обычный
  # `systemctl restart nginx` останавливал работу. Вход на хост, базы и кластер отсеяны выше; после команды
  # service-postcheck.py (PostToolUse) проверяет systemctl is-active и говорит агенту, если сервис не поднялся.
  if [[ "$REAL" == *service* ]]; then
    jq -cn '{hookSpecificOutput:{hookEventName:"PreToolUse",additionalContext:"Сервис перезапускаешь сам: после команды хук проверит systemctl is-active. Не поднялся — смотри journalctl -u <сервис> и верни прежнее состояние."}}'
    exit 0
  fi
fi

exit 0
