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
cp "$D" "$tmp/clean.ts"
cp "$D" "$tmp/clean.js"
check ask "python3 $D" 'plain launch'
check ask "python3 \"$D\"" 'quoted path'
check ask "python3 -W ignore $D" 'flag with a value'
check ask "node --max-old-space-size=4096 $D" 'long flag'
check ask "nohup python3 $D" 'wrapper before the interpreter'
check ask "bash -c \"python3 $D\"" 'inside bash -c'
check ask "$tmp/clean.sh" 'script as the first word'
check ask "sudo -u nobody $tmp/clean.sh" 'sudo -u before the script'
check ask "env DEBUG=1 $tmp/clean.sh" 'env with a variable before the script'
mkdir -p "$tmp/scripts"; cp "$D" "$tmp/scripts/clean.sh"
check ask "$tmp/venv/bin/python3 $D" 'interpreter by path'
check ask "source $tmp/clean.sh" 'source'
check ask ". $tmp/clean.sh" 'dot'
check ask "scripts/clean.sh" 'relative path with a folder'
check ask "($tmp/clean.sh)" 'subshell'
check ask "if $tmp/clean.sh; then echo ok; fi" 'if condition'
check ask "uv run $D" 'uv run'
check ask "npx tsx $tmp/clean.ts" 'npx tsx'
check ask "pnpm exec tsx $tmp/clean.ts" 'pnpm exec tsx'
check ask "docker compose run --rm app python3 $D" 'interpreter inside docker compose run'
check ask "find $tmp -name x -exec python3 $D {} +" 'interpreter inside find -exec'
check ask "conda run -n base python $D" 'conda run'
check ask "timeout 0.5 python3 $D" 'fractional timeout'
check ask "python3 -m pdb $D" 'python -m pdb runs the file'
check ask "python3 -m cProfile $D" 'python -m cProfile runs the file'
check allow "python3 -W ignore -m pytest $D" 'pytest after a flag with a value'
check ask "git status & python3 $D" 'single & splits the line'
check ask "python3 -m pytest -q & python3 $D" 'pytest exemption does not cover the next command'
check ask "bash -n $tmp/clean.sh & bash $tmp/clean.sh" 'bash -n does not cover the next command'
check ask "git bisect run python3 $D" 'git bisect run runs the script'
check ask "git commit -m \"x
\$(python3 $D)
\"" 'substitution inside a multi-line commit message runs'
check allow "git commit -m \"\$(cat <<'EOF'
Add cleanup

Run python3 $D to drop old builds
EOF
)\"" 'commit message from a quoted heredoc'
check allow "git commit -m \"Add cleanup

Run python3 $D to drop old builds\"" 'multi-line commit message'
check allow "gh pr create --title x --body \"Run python3 $D first\"" 'PR body names the script'
check ask "git commit -m \"\$(cat <<'EOF'
msg
EOF)\"
python3 $D" 'heredoc closed by EOF) hides nothing after it'
check ask "git commit -m 'fix \"quote'
python3 $D" 'double quote inside single quotes does not open a message'
check ask "git log --format='%h \"%s' -1
python3 $D" 'double quote inside a format string'
check ask "git status # \"note
python3 $D" 'double quote in a comment'
check ask "git commit -m \"line one
line two\" && python3 $D" 'command after the closing quote'
check ask "git submodule foreach 'python3 $D'" 'submodule foreach runs the script'
check allow "git commit -m \"build & run python3 $D\"" 'ampersand inside a commit message'
check ask "git commit -m \"Fix #12 for \$USER\"
python3 $D
sed -i 's/\"//g' notes.txt" 'hash and dollar inside a one-line message'
check ask "git commit -m \"it's \$v\"; echo 'x'
python3 $D
echo '\"'" 'apostrophe inside a one-line message'
check ask "git commit -m \"\$(cat <<'EOF'
msg
EOF )\"
python3 $D
EOF" 'heredoc closed by EOF with a space'
check ask "git commit -m \$'a\\'b \"'
python3 $D
echo \"ok\"" 'ANSI-C quoting in the message'
check ask "git commit -m \"\$(echo 'it\"s')\"
python3 $D
echo \"ok\"" 'nested quotes in a substitution inside the message'
check ask "git commit -m \"line one
\$(echo 'x\"')
python3 $D
echo \"ok\"" 'substitution on a continuation line ends the skip'
check ask "git commit -m \"\$(cat <<'EOF'
msg
EOF ;)\"
python3 $D
EOF" 'heredoc closed by EOF with a semicolon'
check ask "git commit -m \"x \$(python3 $D)\"" 'substitution inside a commit message runs'
check ask "git commit -m \"x \`python3 $D\`\"" 'backticks inside a commit message run'
check ask "git commit -m \"x \$($tmp/clean.sh)\"" 'script path inside a substitution in a message'
check ask "gh pr create --title t --body \"\$(python3 $D)\"" 'substitution inside a PR body'
check ask "echo \"\$($tmp/clean.sh)\"" 'script path inside a substitution after echo'
check allow "git commit -m \"Use \`make\` then python3 $D\"" 'backticks around another word'
check ask "git diff --no-index <(python3 $D) /dev/null" 'process substitution on a git line'
check ask "git -c core.pager='python3 $D' log" 'git pager runs the script'
check allow "npm pkg set scripts.clean=\"python3 $D\"" 'npm script text is not a launch'
check allow "docker run --rm -e CMD=\"python3 $D\" alpine true" 'environment value is not a launch'

check allow "python3 -m mypy $D" 'type check'
check allow "python3 -m ruff check $D" 'linter'
check allow "node --check $tmp/clean.js" 'node syntax check'
check allow "sed -n 1p $D" 'sed reads the file'
check allow "git add $D" 'git add does not run it'
check allow "git commit -m \"fix clean.py for bash users\"" 'commit message names the script and bash'
check allow "python3 -m pytest $D" 'python -m: files are module arguments'
check allow "python3 -m py_compile $D" 'syntax check through py_compile'
check allow "bash -n $tmp/clean.sh" 'bash -n checks syntax only'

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
