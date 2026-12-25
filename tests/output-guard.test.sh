#!/usr/bin/env bash
# guard-secret-in-output.sh: тревога на значение ключа в выводе, тишина на код, где справа от ключа вызов, поле или тип.
# Запуск: bash tests/output-guard.test.sh
set -u
G="$(cd "$(dirname "$0")/.." && pwd)/kit/hooks/guard-secret-in-output.sh"
ok=0; bad=0
run() { jq -cn --arg o "$1" '{hook_event_name:"PostToolUse",tool_name:"Bash",tool_input:{command:"cat x"},tool_response:{stdout:$o}}' | bash "$G"; }
alarm() { if run "$1" | grep -q '"decision"'; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали тревогу: $1"; fi; }
quiet() { if [ -z "$(run "$1")" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "ПРОМАХ ждали тишину: $1"; fi; }
quiet "password: required(prefix + 'PASSWORD')"
quiet "const token = authorization?.match(re)"
quiet "secret: Record<string, string>"
quiet "apiKey: config[name]"
quiet "token: token"
W="Sunny""DayMorning"; D="Qw7r""T9kLm2Xz4Pv"; R="correlation_id=01HX id=1 status=413 token="
quiet "export function open(token: AccessToken): void"
quiet "    sessionToken: TokenRecord;"
quiet "  createApiKey: client.createApiKey,"
quiet "const createApiKey = this.options.createApiKey;"
quiet "const token = env.SERVICE_AUTH_TOKEN;"
quiet "sides: [{ side: up, token: market.tokens.Up, ask: up }]"
alarm "token: correct.Horsebattery"
quiet "    token = pathlib.Path(os.environ[\"TOKEN_FILE\"]).read_text().strip()"
quiet "    options = {\"api_key\": pathlib.Path(env[\"KEY_FILE\"]).read_text().strip(), \"timeout\": 120.0}"
alarm "token = pathlib.Path"
alarm "token = aBc$D.dEf$D(x)"
quiet "TARGET_SEC""RET=app-secrets RESTART=0"
quiet "      TARGET_SEC""RET:  \"env-secret\""
alarm "JWT_SEC""RET=app-secrets"
alarm "TARGET_SEC""RET=app-$D"
alarm "TARGET_SEC""RET=correct-horse-battery"
alarm "TARGET_SEC""RET=my-secret!$D"
alarm "TARGET_SEC""RET=env-secret#$D"
quiet $'TARGET_SEC'$'RET=app-secrets\nRESTART=0'
quiet "check: \`TARGET_SEC""RET=app-secrets\` is the object name"
quiet "$R""Abcd""EfGhi"
alarm "$R""Abcd""EfGhiJ7kLm2"
alarm "password: $W"
alarm "token=$W"
alarm "token: \"$W\""
alarm "token: Access$D"
alarm "api_key=\"$D\""
alarm "{\"password\": \"$D\"}"
alarm "token: abc.$D.$D"
alarm "token = \"client.$W\""
alarm "open(token: AccessToken): void
db_password: $D"
alarm "createApiKey: client.createApiKey, api_key=$D"
quiet "access_token: Optional[str]"
alarm "password: Xk9mQ2vLp8RtZw4N"
alarm "api_key=sk7Hq2Lm9Vx4Rt8Zp3Wn"
alarm "token: 'aB3dE5fG7hJ9kL1mN'"
alarm "password=Zq8Lm3Vx7Rt2Wn5K</td>"
alarm "DB_PASSWORD=Zq8Lm3Vx7Rt2Wn5K<br>"
alarm "token=Zq8Lm3Vx7Rt2Wn5K[0]"
echo "output-guard: ok $ok, промахов $bad"
[ "$bad" = 0 ]
