#!/usr/bin/env python3
"""Запускает ли команда Bash то, что ищет safety-guard.sh, или слова стоят просто в тексте.

stdin — команда целиком. stdout — по слову в строке:
  service   остановка или перезапуск сервиса через systemctl, перезагрузка или выключение машины
  access    вместе с service: перезагрузка или сервис, от которого зависит вход на хост (sshd, сеть, туннель, firewall)
  critical  вместе с service: база, кластер, Docker, Vault, балансировщик
  git       force-push, reset --hard, clean -f, checkout -- .
  unsure    разобрать не вышло: страж решает по-старому, по словам
Пусто — запуска нет. С --strip печатает команду без Python-вставок, которые только правят текст. Вызывает safety-guard.sh, только когда слова в команде уже нашлись.
"""
import os
import re
import signal
import sys

SERVICE_VERBS = {"restart", "stop", "disable", "try-restart", "reload-or-restart", "try-reload-or-restart", "kill",
                 "mask", "isolate", "reboot", "poweroff", "halt", "kexec", "rescue", "emergency"}
POWER = {"reboot", "shutdown", "poweroff", "halt"}
POWER_VERBS = {"reboot", "poweroff", "halt", "kexec", "rescue", "emergency", "isolate"}
ACCESS = re.compile(r"ssh|network|netplan|wg|wireguard|ufw|nft|iptables|firewall|tailscale|openvpn|resolved|dbus|logind|"
                    r"xray|sing-box|hysteria|remnanode|v2ray|\$", re.I)
# Базы, кластер и общая инфраструктура: их рестарт роняет чужую работу, вопрос остаётся.
CRITICAL = re.compile(r"postgres|patroni|pgbouncer|mysql|mariadb|clickhouse|redis|valkey|etcd|kube|k3s|k0s|rke2|containerd|docker|"
                      r"podman|vault|consul|haproxy|mongo|elastic|opensearch|qdrant|minio|rabbitmq|kafka|zookeeper|nats", re.I)
KEYWORDS = {"do", "then", "else", "elif", "if", "while", "until", "!", "{", "time", "coproc"}
# обёртка -> её параметры, у которых значение стоит отдельным словом
WRAPPERS = {"sudo": "ughpCDRTrt", "doas": "uC", "env": "uSC", "nohup": "", "exec": "a", "command": "", "nice": "n",
            "ionice": "cnp", "setsid": "", "stdbuf": "ioe", "timeout": "sk", "gtimeout": "sk", "xargs": "IEdLnPsa",
            "rtk": "", "caffeinate": "tw", "taskpolicy": "bcdgst", "builtin": "", "chronic": ""}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
SSH = {"ssh", "autossh"}
SSH_VALUE = set("BbcDEeFIiJLlmOopQRSWw")
CODE = re.compile(r"^(python[0-9.]*|node|perl|ruby|deno|bun)$")
SPAWN_PY = re.compile(r"subprocess|os\.(system|popen|exec|spawn|posix_spawn)|from os import|Popen|\bpty\b|paramiko|fabric|pexpect|"
                      r"\b(exec|eval|compile|system|popen)\s*\(|__import__|importlib|getattr|runpy|ctypes")
SPAWN = re.compile(SPAWN_PY.pattern + r"|child_process|execSync|spawn|\bexec\b|\beval\b|`|%x")
# код, который удаляет файлы или ходит в базу и сеть: слова в нём могут стать действием без запуска программ
ACTS = re.compile(r"\.(unlink|rmtree|rmdir|remove)\s*\(|os\.remove|shutil|psycopg|asyncpg|pymysql|sqlite3|sqlalchemy|clickhouse|"
                  r"requests|urllib|http\.client|httpx|aiohttp|socket|boto|redis")
# программы, для которых аргументы — текст, а не команды
TEXT = {"echo", "printf", "grep", "egrep", "fgrep", "rg", "ag", "ack", "sed", "gsed", "awk", "gawk", "jq", "yq", "cat", "head",
        "tail", "less", "more", "wc", "git", "gh", "glab", "curl", "wget", "journalctl", "last", "diff", "cut", "tr", "sort",
        "uniq", "ls", "test", "[", "[[", "tee", "psql", "sqlite3", "open", "touch", "export", "local", "declare", "read"}
EXEC_LIKE = {"docker", "podman", "kubectl", "nsenter", "chroot", "su", "runuser", "machinectl", "flock", "watch", "sshpass",
             "tmux", "screen", "parallel", "multipass", "limactl", "lima", "ansible", "pct", "lxc", "unshare", "systemd-run",
             "launchctl", "expect", "osascript", "at", "mosh"}


class Unsure(Exception):
    pass


def close_paren(s, i):
    """Индекс за скобкой, закрывающей `(` перед i."""
    depth, n = 1, len(s)
    while i < n:
        c = s[i]
        if c == "\\":
            i += 2
            continue
        if c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise Unsure
            i = j + 1
            continue
        if c == '"':
            i = dquote(s, i + 1)[0]
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    raise Unsure


def backtick(s, i):
    j = i
    while True:
        j = s.find("`", j)
        if j < 0:
            raise Unsure
        if s[j - 1] != "\\":
            return j
        j += 1


def dquote(s, i):
    """Разбор после открывающей `"`: (индекс за закрывающей, текст, вложенные команды)."""
    out, nested, n = [], [], len(s)
    while i < n:
        c = s[i]
        if c == '"':
            return i + 1, "".join(out), nested
        if c == "\\" and i + 1 < n:
            if s[i + 1] in '"\\$`':
                out.append(s[i + 1])
            elif s[i + 1] != "\n":
                out.append(c + s[i + 1])
            i += 2
        elif s.startswith("$(", i):
            j = close_paren(s, i + 2)
            nested.append(s[i + 2:j - 1])
            out.append("$()")
            i = j
        elif c == "`":
            j = backtick(s, i + 1)
            nested.append(s[i + 1:j])
            out.append("$()")
            i = j + 1
        else:
            out.append(c)
            i += 1
    raise Unsure


def parse(s, spans=None):
    """Список команд [(слова, тексты heredoc)], включая вложенные $(…) и `…`."""
    cmds, nested, words, bodies, pending = [], [], [], [], []
    buf, started = [], False
    i, n = 0, len(s)

    def word():
        nonlocal buf, started
        if started:
            words.append("".join(buf))
        buf, started = [], False

    def end():
        nonlocal words, bodies
        word()
        if words or bodies:
            cmds.append((words, bodies))
        words, bodies = [], []

    while i < n:
        c = s[i]
        if c == "\\":
            if i + 1 < n and s[i + 1] != "\n":
                buf.append(s[i + 1])
                started = True
            elif i + 1 < n:
                word()
            i += 2
        elif c == "'":
            j = s.find("'", i + 1)
            if j < 0:
                raise Unsure
            buf.append(s[i + 1:j])
            started, i = True, j + 1
        elif c == '"':
            i, text, inner = dquote(s, i + 1)
            buf.append(text)
            nested += inner
            started = True
        elif s.startswith("$'", i):
            j = i + 2
            while j < n and s[j] != "'":
                j += 2 if s[j] == "\\" else 1
            if j >= n:
                raise Unsure
            buf.append(s[i + 2:j])
            started, i = True, j + 1
        elif s.startswith("$(", i) or s.startswith("<(", i) or s.startswith(">(", i):
            j = close_paren(s, i + 2)
            nested.append(s[i + 2:j - 1])
            buf.append("$()")
            started, i = True, j
        elif c == "`":
            j = backtick(s, i + 1)
            nested.append(s[i + 1:j])
            buf.append("$()")
            started, i = True, j + 1
        elif s.startswith("<<<", i):
            word()
            words.append("<<<")
            i += 3
        elif s.startswith("<<", i):
            m = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]+)'|\"([^\"\n]+)\"|\\?([A-Za-z_][\w.-]*))").match(s, i)
            if not m:
                raise Unsure
            word()
            quoted = m.group(4) is None or m.group(0).rstrip().split("<<")[1].lstrip("- \t").startswith("\\")
            pending.append((m.group(2) or m.group(3) or m.group(4), bodies, quoted))
            i = m.end()
        elif c == "#" and not started and (i == 0 or s[i - 1] in " \t\n;&|("):
            j = s.find("\n", i)
            i = n if j < 0 else j
        elif c == "\n":
            owner = pending
            if owner:
                i += 1
                for delim, target, quoted in owner:
                    text, begin, stop = [], i, i
                    while True:
                        j = s.find("\n", i)
                        line = s[i:] if j < 0 else s[i:j]
                        stop, i = i, n if j < 0 else j + 1
                        if line.strip() == delim:
                            break
                        text.append(line)
                        if j < 0:
                            break
                    body = "\n".join(text)
                    target.append(body)
                    if spans is not None:
                        spans.append((target, begin, stop, quoted))
                    if not quoted:  # шелл раскрывает $(…) в теле
                        for m in re.finditer(r"\$\(", body):
                            nested.append(body[m.end():close_paren(body, m.end()) - 1])
                        nested += re.findall(r"`([^`]*)`", body)
                pending = []
                end()
            else:
                end()
                i += 1
        elif c in " \t":
            word()
            i += 1
        elif c in ";|()":
            end()
            i += 1
        elif c == "&":
            if buf and buf[-1] in "<>" or s[i + 1:i + 2] == ">":  # 2>&1, &>
                buf.append(c)
                started = True
            else:
                end()
            i += 1
        else:
            buf.append(c)
            started = True
            i += 1
    if pending:
        raise Unsure
    end()
    for inner in nested:
        cmds += parse(inner)
    return cmds


def unwrap(words):
    """Снимает присваивания, ключевые слова шелла и обёртки вроде sudo и timeout."""
    while words:
        w = words[0]
        base = os.path.basename(w)
        if w in KEYWORDS or re.match(r"^[A-Za-z_]\w*\+?=", w):
            words = words[1:]
        elif base in WRAPPERS:
            values, i = WRAPPERS[base], 1
            while i < len(words) and (words[i].startswith("-") or re.match(r"^[A-Za-z_]\w*=", words[i])):
                short = re.match(r"^-([A-Za-z])$", words[i])
                i += 2 if short and short.group(1) in values else 1
            if base in ("timeout", "gtimeout"):
                i += 1
            if base == "rtk" and words[i:i + 1] == ["proxy"]:
                i += 1
            words = words[i:]
        else:
            return words
    return []


def ssh_remote(args):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        a = args[i]
        i += 2 if len(a) == 2 and a[1] in SSH_VALUE else 1
    return args[i + 1:]


def reads_stdin(words):
    """Шелл, который исполняет то, что придёт по конвейеру."""
    words = unwrap(words)
    if not words:
        return False
    prog = os.path.basename(words[0])
    if prog in SHELLS:
        rest = [a for a in words[1:] if not a.startswith("-")]
        return "-c" not in words and (not rest or "-s" in words)
    if prog in SSH:
        remote = ssh_remote(words[1:])
        return not remote or any(reads_stdin(w) for w, _ in parse(" ".join(remote)))
    return prog == "at"


def analyze(text, found, depth=0):
    if depth > 6:
        raise Unsure
    cmds = parse(text)
    piped = any(reads_stdin(w) for w, _ in cmds)
    for words, bodies in cmds:
        check(words, bodies, found, depth, piped)


def check(words, bodies, found, depth, piped):
    words = unwrap(words)
    if not words:
        for b in bodies:
            analyze(b, found, depth + 1)
        return
    prog, args = os.path.basename(words[0]), words[1:]
    if prog == "systemctl":
        service(args, found)
        return
    if prog in POWER:
        found.update({"service", "access"})
        return
    if prog == "git":
        git(args, found)
    if prog in SSH:
        remote = ssh_remote(args)
        if remote:
            analyze(" ".join(remote), found, depth + 1)
        for b in bodies:
            analyze(b, found, depth + 1)
        return
    if CODE.match(prog):
        for code in [a for a in args if re.search(r"\s|\(", a)] + bodies:
            if (SPAWN_PY if prog.startswith("python") else SPAWN).search(code):  # код умеет запускать программы: слова в нём считаем запуском
                if re.search(r"systemctl\W+(restart|stop|disable)|\breboot\b|\bshutdown\b", code):
                    found.update({"service", "access"})
                if re.search(r"\bpush\b.*(--force|-f\b)|reset\W+--hard|clean\W+-[a-z]*f|checkout\W+--\W+\.", code):
                    found.add("git")
        return
    if prog in TEXT:
        if piped:
            for a in args + bodies:
                analyze(a, found, depth + 1)
        return
    if prog == "eval":
        analyze(" ".join(args), found, depth + 1)
        return
    for i, a in enumerate(args):
        if re.search(r"\s", a):
            analyze(a, found, depth + 1)
        elif a == "systemctl":
            service(args[i + 1:], found)
        elif prog in EXEC_LIKE and os.path.basename(a) in POWER:
            found.update({"service", "access"})
        elif prog in EXEC_LIKE and a == "git":
            git(args[i + 1:], found)
    for b in bodies:
        analyze(b, found, depth + 1)


def service(args, found):
    words = [a for a in args if not a.startswith("-")]
    verb = words[0] if words else ""
    if verb not in SERVICE_VERBS and "$" not in verb:
        return
    found.add("service")
    if verb in POWER_VERBS or "$" in verb or len(words) < 2 or any(ACCESS.search(u) for u in words[1:]):
        found.add("access")
    if any(CRITICAL.search(u) for u in words[1:]):
        found.add("critical")


def git(args, found):
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    if sub == "push" and any(a == "--force" or re.match(r"^-[a-zA-Z]*f[a-zA-Z]*$", a) for a in rest):
        found.add("git")
    elif sub == "reset" and "--hard" in rest:
        found.add("git")
    elif sub == "clean" and any(a == "--force" or re.match(r"^-[a-zA-Z]*f", a) for a in rest):
        found.add("git")
    elif sub == "checkout" and "--" in rest and any(a.startswith(".") for a in rest[rest.index("--") + 1:]):
        found.add("git")


def strip(s):
    """Команда без тел heredoc, которые Python получает как код правки текста: ничего не запускает, не удаляет и не
    ходит в сеть. Сомнение — команда без изменений. Рядом есть запуск файла или ssh — тоже: код мог записать скрипт."""
    spans = []
    try:
        cmds = parse(s, spans)
    except (Unsure, RecursionError, IndexError, ValueError):
        return s
    code = set()
    for words, bodies in cmds:
        words = unwrap(words)
        if not words:
            continue
        prog = os.path.basename(words[0])
        if prog.startswith("python") and CODE.match(prog) and bodies and all(a.startswith("-") for a in words[1:2]) \
                and "-c" not in words and "-m" not in words:
            code.add(id(bodies))
        elif prog in SHELLS | SSH | {"source", ".", "eval", "xargs"} or CODE.match(prog) or "/" in words[0] or "$" in words[0]:
            return s
    for target, begin, stop, quoted in reversed(spans):
        body = s[begin:stop]
        if id(target) in code and quoted and not SPAWN_PY.search(body) and not ACTS.search(body):
            s = s[:begin] + s[stop:]
    return s


def main():
    signal.alarm(4)  # хук не должен висеть: по сигналу процесс падает, страж решает по-старому
    if sys.argv[1:] == ["--strip"]:
        sys.stdout.write(strip(sys.stdin.read()))
        return
    found = set()
    try:
        analyze(sys.stdin.read(), found)
    except (Unsure, RecursionError, IndexError, ValueError):
        found.add("unsure")
    print("\n".join(sorted(found)))


if __name__ == "__main__":
    main()
