#!/usr/bin/env python3
"""Своё ли удаляет команда: помощник safety-guard.sh.

stdin — JSON PreToolUse. stdout — `ok`, если каждый `rm` в команде удаляет своё, иначе `no<TAB>причина`.
Своё:
  * временный путь: /tmp, /private/tmp, /var/tmp, /var/folders (на этой машине, на сервере, в контейнере);
  * файл или папка, созданные после начала этой сессии, и сама сессия раньше называла этот путь (или его папку
    не ближе трёх уровней от корня) в своих командах. Одного времени мало: за долгую сессию файлы создают и другие
    сессии, и программы (кэш обновления Claude). Начало — время создания транскрипта. Время создания файла на этой
    машине — stat, на сервере — `stat -c %W` через ssh с теми же параметрами, что у команды (с sudo, если rm под
    sudo), в контейнере — через docker exec. `cp -p` время создания не сохраняет;
  * на этой машине ещё файл, который лежит в git без правок: его вернёт git checkout.
Свой и файл, который прежняя команда Bash этой сессии записала сама, хотя полного пути в ней не было: `scp a.timer
srv:.config/systemd/user/`, `cd ~/x/y && cat > a.txt` (функция writes). Файл должен быть создан и с тех пор
не меняться, команда — закончиться без ошибки, сервер и пользователь — совпасть. Чего разбор не понял, то не доказательство.
`rm` может стоять в цепочке, после `ssh <хост>`, `sudo`, `docker exec <контейнер>`, `bash -c`.
Не своё и тогда вопрос, как раньше: маски, `..`, `$`, относительный путь, подстановки `$(…)` и `…`, heredoc,
xargs и find, ссылки, мелкие пути (/etc, ~/projects), служебное (.ssh, .git, sudoers, netplan, данные баз),
сервер не ответил за 10 с, время создания неизвестно (0 или «-»), rm, который разбор не нашёл.

Модуль: walk(cmd) отдаёт простые команды с контекстом (хост, параметры ssh, контейнер, sudo), его берёт
service-postcheck.py.
"""
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime

HOME = os.path.expanduser("~")
OPS = {";", "&&", "||", "|", "&", "(", ")", "|&", ";;"}
REDIR = re.compile(r"^[<>]+&?$|^&>>?$")
SSH_FLAG_VALUE = set("BbcDEeFIiJLlmOopQRSWw")
WRAP = {"sudo", "doas", "nice", "timeout", "gtimeout", "command", "exec", "rtk", "nohup", "env", "time", "caffeinate"}
WRAP_VALUE = {"sudo": {"-u", "-g", "-C", "-D", "-p", "-U", "-h", "-r", "-t", "-T"}, "doas": {"-u", "-C"}, "nice": {"-n"},
              "timeout": {"-s", "-k"}, "gtimeout": {"-s", "-k"}, "env": {"-u", "-S", "-C"}, "caffeinate": {"-t", "-w"}}
TEMP = ("/tmp/", "/private/tmp/", "/var/tmp/", "/var/folders/")
BAD_PREFIX = ("/etc/ssh", "/etc/sudoers", "/etc/netplan", "/etc/network", "/etc/systemd/network", "/boot", "/proc",
              "/sys", "/dev", "/var/lib/postgresql", "/var/lib/docker", "/var/lib/mysql", "/var/lib/clickhouse",
              "/var/lib/etcd", "/var/lib/kubelet", "/var/lib/rancher", "/var/lib/containerd")
BAD_NAME = {"authorized_keys", "sudoers", "passwd", "shadow", "group", "gshadow", "fstab", "crypttab"}
BAD_PART = {".ssh", ".gnupg", ".git"}


class No(Exception):
    pass


def split_cmds(text):
    """Простые команды строки: списки слов без операторов и перенаправлений."""
    lex = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        toks = list(lex)
    except ValueError:
        raise No("не разобрал кавычки")
    cmds, cur, skip = [], [], False
    for t in toks:
        if skip:
            skip = False
            continue
        if t in OPS:
            if cur:
                cmds.append(cur)
            cur = []
        elif REDIR.match(t):
            if cur and cur[-1].isdigit():
                cur.pop()
            skip = True
        else:
            cur.append(t)
    if cur:
        cmds.append(cur)
    return cmds


def unwrap(words, ctx):
    while words:
        w = words[0]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", w):
            words = words[1:]
        elif os.path.basename(w) in WRAP:
            base = os.path.basename(w)
            if base in ("sudo", "doas"):
                ctx = dict(ctx, sudo=True)
            words = words[1:]
            while words and words[0].startswith("-"):
                flag = words.pop(0)
                if flag in WRAP_VALUE.get(base, ()) and words:
                    words.pop(0)
            if base in ("timeout", "gtimeout") and words and re.match(r"^[0-9.]+[smhd]?$", words[0]):
                words = words[1:]
        else:
            break
    return words, ctx


def walk(text, ctx=None, depth=0):
    """Отдаёт (слова, контекст) для каждой простой команды, раскрывая ssh, docker exec и bash -c."""
    ctx = ctx or {"host": None, "ssh": [], "container": None, "sudo": False}
    if depth > 4:
        raise No("слишком глубокая вложенность")
    for words in split_cmds(text):
        words, c = unwrap(words, ctx)
        if not words:
            continue
        prog = os.path.basename(words[0])
        if prog == "ssh":
            if c["host"] or c["container"] or c["sudo"]:
                raise No("ssh внутри ssh или контейнера либо под sudo")
            i, opts = 1, []
            while i < len(words) and words[i].startswith("-"):
                f = words[i]
                opts.append(f)
                if len(f) == 2 and f[1] in SSH_FLAG_VALUE:
                    if i + 1 >= len(words):
                        raise No("ssh без хоста")
                    opts.append(words[i + 1])
                    i += 1
                i += 1
            if i >= len(words):
                continue
            host = words[i]
            rest = words[i + 1:]
            if rest:
                yield from walk(" ".join(rest), {"host": host, "ssh": opts, "container": None, "sudo": False}, depth + 1)
            continue
        if prog == "docker" and len(words) > 2 and words[1] == "exec":
            i = 2
            while i < len(words) and words[i].startswith("-"):
                if words[i] in ("-u", "-w", "-e", "--user", "--workdir", "--env"):
                    i += 1
                i += 1
            if i + 1 < len(words):
                yield from walk(" ".join(shlex.quote(w) for w in words[i + 1:]),
                                dict(c, container=words[i], sudo=False), depth + 1)
            continue
        if prog in ("bash", "sh", "zsh", "dash") and "-c" in words:
            k = words.index("-c")
            if k + 1 < len(words):
                # `~` внутри sudo bash -c раскроет уже root, а проверяем мы папку того, кто вошёл
                yield from walk(words[k + 1], dict(c, root_home=True) if c["sudo"] else c, depth + 1)
            continue
        yield words, c


def norm(p):
    if p.startswith("~/"):
        return HOME + p[1:]
    return p


def path_problem(p, recursive):
    if any(ch in p for ch in "*?[]{}$`\\") or ".." in p:
        return f"в пути {p} маска, `..` или `$`"
    if not (p.startswith("/") or p.startswith("~/")):
        return f"путь {p} не полный"
    if temp_path(p):
        return None
    q = re.sub(r"^(/Users|/home)/[^/]+", "~", p.rstrip("/")) if not p.startswith("~") else p.rstrip("/")
    parts = [x for x in q.split("/") if x]
    if q.startswith("/root"):
        parts = ["~"] + parts[1:]
    need = 2 if parts[:1] == ["~"] else 3  # папку в домашней защищает проверка времени создания
    if len(parts) < need:
        return f"путь {p} слишком близко к корню"
    if BAD_PART & set(parts) or parts[-1] in BAD_NAME:
        return f"{p}: служебный файл"
    if any(q == b or q.startswith(b + "/") for b in BAD_PREFIX):
        return f"{p}: служебная папка"
    return None


def temp_path(p):
    return any(p.startswith(t) and len(p) > len(t) for t in TEMP)


def birth_local(path):
    st = os.lstat(path)
    b = getattr(st, "st_birthtime", None)
    if b is None:
        r = subprocess.run(["stat", "-c", "%W", path], capture_output=True, text=True, timeout=3)
        b = int(r.stdout.strip() or 0)
    return int(b)


def session_start(data):
    tr = data.get("transcript_path") or ""
    if not tr or not os.path.isfile(tr):
        raise No("нет транскрипта: не знаю, когда началась сессия")
    b = birth_local(tr)
    if b <= 0:
        raise No("время начала сессии неизвестно")
    return b


# Команда или встроенный скрипт удаляет: те же формы, что DEL_RE в safety-guard.sh.
CODE_DELETES = re.compile(r"\b(?:rmtree|removedirs|send2trash|rmSync|unlinkSync|rmdirSync|os\.(?:remove|unlink|rmdir))\s*\("
                          r"|\.unlink\(|\bfs\.(?:promises\.)?rm\(")
TEMP_VAR = re.compile(r"(?:^|[\s;&|(])(\w+)=(\"?(?:/private)?/tmp/[^\s;&|\"$]*\"?|\"?\$\(mktemp[^)]*\)\"?)")
# Отказ с причиной: об удалении ли он, видно по ней.
WITH_REASON = re.compile(r"Permission for this (?:command|action) was denied")
ABOUT_DELETE = re.compile(r"delet|remov|destr|irrevers|wip|удал|стира", re.I)
INTERPRETER = re.compile(r"^(?:python[\d.]*|node|perl|ruby)$")
# Удаляющая часть команды: от неё до конца простой команды. Нужна, где разбор не удался или команду прервали.
DELETE_PART = re.compile(r"(?:^|(?<=[\s;&|('\"]))(?:rm|unlink|rmdir)\s[^;&|\n]*|\bfind\s[^;&|\n]*(?:-delete|\brm)\b[^;&|\n]*"
                         r"|\bgit\s[^;&|\n]*(?:\bclean|worktree\s+remove)\b[^;&|\n]*")
# Так страж отвечает на удаление файлов — и на другое: историю git, скрипт или heredoc с похожим словом внутри. Отказа удалить
# ветку здесь нет: rm в той же команде страж проверяет раньше.
REFUSED = re.compile(r"Удаление не своего|удаляет файлы|стирает незакоммиченное")
CODE_HEREDOC = re.compile(r"(?:python[\d.]*|node|perl|ruby)\b[^\n;|]*<<")
LITERAL = re.compile(r"\"{3}.*?\"{3}|'{3}.*?'{3}|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", re.S)


def answer(b):
    """Текст ответа инструмента."""
    c = b.get("content")
    if isinstance(c, list):
        c = "".join(x.get("text") or "" for x in c if isinstance(x, dict))
    return c if isinstance(c, str) else ""


def not_run(b):
    """Кто не дал вызову выполниться: "human" — человек, "guard" — страж, "mode" — режим разрешений, "esc" — человек
    остановил, "cut" — вызов прерван на ходу; эти два могли выполниться, "error" — прочая ошибка без кода выхода. Запускался — пусто."""
    c = answer(b)
    if not b.get("is_error") or (c.startswith("Exit code") and "Claude Code did not run this command" not in c[:300]):
        return ""
    if "stopped while running, not refused before it ran" in c:
        return "cut"
    for start, who in (("The user doesn't want to take this action right now", "esc"), ("The user doesn't want", "human"),
                       ("[Request interrupted", "esc"), ("[Tool call interrupted", "cut"),
                       ("PreToolUse", "guard"), ("Permission", "mode")):
        if c.startswith(start):
            return who
    return "error"


def deletes(cmd):
    """Удаляет ли команда что-то кроме временных файлов. Слово в кавычках, как в сообщении коммита, не считается."""
    for name, _ in TEMP_VAR.findall(cmd):
        cmd = re.sub(r"\$(?:%s\b|\{%s\})" % (name, name), "/tmp/x", cmd)
    try:
        for words, _ in walk(strip_heredocs(cmd)):
            while words[0] in KEYWORDS and len(words) > 1:  # do rm, then rm
                words = words[1:]
            prog, rest = os.path.basename(words[0]), words[1:]
            if prog in ("rm", "unlink", "rmdir") and not all(w.startswith("-") or temp_path(w) for w in rest):
                return True
            if (prog == "find" and ("-delete" in rest or "rm" in rest)) or (prog == "xargs" and "rm" in rest):
                return True
            if prog == "git":
                while rest and rest[0].startswith("-"):
                    rest = rest[2:] if rest[0] in ("-C", "-c") else rest[1:]
                # без --force git сам не удалит рабочую копию с правками
                if rest[:1] == ["clean"] or (rest[:2] == ["worktree", "remove"] and {"-f", "--force", "-ff"} & set(rest)):
                    return True
            if INTERPRETER.match(prog) and CODE_DELETES.search(" ".join(rest)):
                return True
        # код в heredoc; то же слово в строке — это правка чужого текста, а не удаление
        return bool(CODE_HEREDOC.search(cmd) and CODE_DELETES.search(LITERAL.sub("", cmd)))
    except No:
        return bool(DELETE_PART.search(cmd))


def refusal(why, said, cmd):
    """Отказали ли именно в удалении файлов: его видно в самой команде, и отказ не о другом."""
    about = {"guard": bool(REFUSED.search(said)), "mode": not WITH_REASON.match(said) or bool(ABOUT_DELETE.search(said)),
             "human": True, "esc": True}
    return about.get(why, False) and deletes(cmd)


def session_text(data):
    """(тексты прежних вызовов этой сессии, тексты удалений, в которых отказал человек, был ли отказ в удалении).
    Не в счёт текущий вызов, незапущенные команды и удаления, которые ещё без ответа или прерваны. После первого отказа в
    удалении упоминаний нет совсем: иначе хватило бы посмотреть на файл и повторить. Записанное после отказа докажет
    session_writes. Какой именно путь отклонён, не разбираем."""
    cur, calls, refused, answered = data.get("tool_use_id"), {}, {}, set()
    with open(data.get("transcript_path") or "", "rb") as fh:
        for line in fh:
            if b'"tool_result"' in line:
                answered.update(x.decode() for x in re.findall(rb'"tool_use_id":\s*"([^"]+)"', line))
            if b'"tool_use"' not in line and not re.search(rb'"is_error":\s*true', line):
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            for b in (d.get("message") or {}).get("content") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("id") != cur:
                    calls.setdefault(b.get("id"), (b.get("name"), b.get("input") or {}))
                elif b.get("type") == "tool_result" and not_run(b):
                    refused[b.get("tool_use_id")] = (not_run(b), answer(b)[:600])
    out, human, strict = [], [], False
    for i, (tool, inp) in calls.items():
        why, said = refused.get(i, ("", "")) if i in answered else ("cut", "")
        cmd = str(inp.get("command") or "") if tool == "Bash" else ""
        if cmd and refusal(why, said, cmd):
            strict = True
            if why in ("human", "esc"):
                human.append(cmd)
        elif not strict and (why in ("", "cut", "esc") or (why == "error" and not cmd)):
            if cmd and why:  # прерванная или ещё идущая: что она удаляет, своим не считаем
                inp = {"command": "" if deletes(cmd) and CODE_DELETES.search(cmd) else DELETE_PART.sub(" ", cmd)}
            out.append(json.dumps(inp, ensure_ascii=False))
    return "\n".join(out).replace("\\/", "/"), "\n".join(human), strict


def variants(p):
    """Как путь мог быть записан в командах: ~/, $HOME/, /Users/<я>/, /home/<я>/."""
    user = os.path.basename(HOME)
    rest = None
    for pre in ("~/", "$HOME/", "${HOME}/", f"/Users/{user}/", f"/home/{user}/"):
        if p.startswith(pre):
            rest = p[len(pre):]
    if rest is None:
        return [p]
    return ["~/" + rest, "$HOME/" + rest, "${HOME}/" + rest, f"/Users/{user}/" + rest, f"/home/{user}/" + rest]


def named(p, text):
    """Встречается ли путь в тексте целиком, а не как начало другого имени."""
    return any(mm.end() == len(text) or not (text[mm.end()].isalnum() or text[mm.end()] in "_-.")
               for v in variants(p) for mm in re.finditer(re.escape(v), text))


def mentioned(p, text):
    """Путь или его папка встречались в прежних командах сессии. Папка — не мельче трёх уровней: ~/projects/_misc/x,
    /home/<я>/projects/_misc/x, /etc/restic/sub; ~/projects и /etc/restic не годятся."""
    user = os.path.basename(HOME)
    p = p.rstrip("/")
    m = re.match(rf"^(~|\$HOME|\$\{{HOME\}}|/Users/{re.escape(user)}|/home/{re.escape(user)}|/root)(/.*)?$", p)
    head, tail = (m.group(1), (m.group(2) or "")) if m else ("", p)
    comps = [x for x in tail.split("/") if x]
    cands = [p]
    for k in range(len(comps) - 1, 2, -1):
        cands.append(head + "/" + "/".join(comps[:k]))
    return [c for c in cands if named(c, text)]  # сам путь или папки, которые сессия называла; папка в счёт, только если создана в сессии


# --- Что сессия записала сама: разбор прежних команд Bash, а не поиск слов в тексте ---
# Главное доказательство — время: файл создан и в последний раз изменён, пока шла команда, которая его пишет, а других
# команд сессии в тот момент не было (session_writes, CLOCK). Изменение — ctime: его двигают и правка на месте, и mv, и chmod.
# Разбор текста только говорит, какие пути команда пишет.
CLOCK = 2  # запас в секундах на округление и расхождение часов с сервером
HEREDOC = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_]\w*)\2")
KEYWORDS = {"for", "if", "while", "until", "case", "select", "function", "do", "then", "else", "{", "}", "!", "[["}
UNSURE = {"exit", "return", "exec", "kill", "eval", "source", ".", "pushd", "popd", "export", "alias", "trap", "set"}
# Рядом с такой программой `>` или cp ничего не доказывают: она могла заменить старый файл новым.
REPLACES = re.compile(r"(?<![\w.-])(?:g?mv|rsync|g?tar|unzip|git|g?install|perl|g?ln|g?cp(?=\s+-t)|rm|dd|patch|yq|g?sed(?=[^\n]*\s(?:-\w*i|--in-place)))(?![\w./-])")
# Поля ответа Bash: ушла в фон, прервана, код 1 у grep или diff, скрытый сбой.
NOT_DONE = ("backgroundTaskId", "interrupted", "returnCodeInterpretation", "exitMeaning", "hiddenRunFailure")
NEUTRAL_SSH_O = re.compile(r"^(BatchMode|ConnectTimeout|ServerAliveInterval|LogLevel)=", re.I)


def quoted_end(text):
    """Кончается ли текст внутри кавычек."""
    q, i = "", 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and q != "'":
            i += 1
        elif q:
            q = "" if ch == q else q
        elif ch in "'\"":
            q = ch
        i += 1
    return bool(q)


def strip_heredocs(cmd):
    """Команда без тел heredoc: в них данные. Нет закрывающей метки — No."""
    out, lines, i = [], cmd.split("\n"), 0
    while i < len(lines):
        line = lines[i]
        tags = [(m.group(1), m.group(3)) for m in HEREDOC.finditer(line)]
        if tags and any(quoted_end("\n".join(out + [line[:m.start()]])) for m in HEREDOC.finditer(line)):
            raise No("<< внутри кавычек")
        out.append(HEREDOC.sub(" ", line))
        i += 1
        for dash, tag in tags:
            while i < len(lines) and (lines[i].lstrip("\t") if dash else lines[i]) != tag:
                i += 1
            if i >= len(lines):
                raise No("heredoc без конца")
            i += 1
    return "\n".join(out)


def parse(text):
    """[(операция перед командой, слова, цели `>`)]. Всё, что нельзя прочитать однозначно, — No."""
    text = text.replace("\\\n", " ")
    text = re.sub(r"(^|[\s;&|(])\d+(?=[<>])", r"\1", text)  # `2>`: номер вплотную к знаку, `echo 1 >` — слово
    if "<<" in text or re.search(r"(['\"])\s*[<>&|;()]+\s*\1|\\[<>&|;()]", text):
        raise No("не разобрал перенаправления")
    lex = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=";&|()<>")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        toks = list(lex)
    except ValueError:
        raise No("не разобрал кавычки")
    cmds, op, words, outs, i = [], ";", [], [], 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if t in (";", "&&", "||", "|", "&"):
            if words or outs:
                cmds.append((op, words, outs))
                op, words, outs = t, [], []
            elif t != ";":  # перенос строки после && ничего не меняет
                raise No("не разобрал операторы")
        elif REDIR.match(t) or t == ">|":
            if i >= len(toks):
                raise No("перенаправление без цели")
            if t in (">", "&>", ">|"):
                outs.append(toks[i])
            i += 1
        elif t and all(ch in ";&|()<>" for ch in t) or t.startswith("#") or (not words and t in KEYWORDS):
            raise No("скобки, комментарий или условие")
        else:
            words.append(t)
    if words or outs or op in ("&", "|", "||"):  # `cp a b &`: хвостовой & отдельной пустой командой
        cmds.append((op, words, outs))
    if any(c[1] and c[1][0] in UNSURE for c in cmds):
        raise No("дальше всё могло пойти иначе")
    return cmds


def neutral_ssh(opts):
    """Параметры ssh, от которых не зависит, куда и под кем вошли."""
    i = 0
    while i < len(opts):
        f = opts[i]
        if f == "-o":
            i += 1
            if i >= len(opts) or not NEUTRAL_SSH_O.match(opts[i]):
                return False
        elif not (f.startswith("-o") and NEUTRAL_SSH_O.match(f[2:])) and not re.fullmatch(r"-[qTtnC]+", f):
            return False
        i += 1
    return True


def plain(words):
    """Слова команды без присваиваний и простого sudo, и был ли sudo. Прочие обёртки (env -C, command -v, timeout)
    остаются первым словом: такую команду не считаем."""
    while words and re.match(r"^[A-Za-z_]\w*=", words[0]):
        if words[0].split("=")[0] in ("HOME", "CDPATH", "PATH"):
            raise No("меняется окружение")
        words = words[1:]
    sudo = bool(words) and words[0] == "sudo"
    if sudo:
        words = words[2:] if words[1:2] == ["-n"] else words[1:]
    return words, sudo


def place(p, cwd, remote):
    """Полный путь или None. На сервере `~/` остаётся: его раскроет ответ самого сервера."""
    if not p or any(ch in p for ch in "*?[]{}$`\\\n") or ".." in p:
        return None
    if p == "~" or p.startswith("~/") or p.startswith("/"):
        full = p
    elif p.startswith("~") or cwd is None:
        return None
    else:
        full = cwd + "/" + p
    full = re.sub(r"/(\./)+", "/", re.sub(r"/{2,}", "/", full)).rstrip("/")
    return HOME + full[1:] if full.startswith("~") and not remote else full


def copy_targets(words, bool_flags, value_flags=()):
    """(источники, назначение) у cp и scp. Незнакомый флаг — None: он может значить папку целиком или другой сервер."""
    args, i = [], 1
    while i < len(words):
        w = words[i]
        if w in value_flags:
            i += 1
            if i >= len(words) or not NEUTRAL_SSH_O.match(words[i]):
                return None
        elif w.startswith("-") and w != "-":
            if not re.fullmatch(f"-[{bool_flags}]+", w):
                return None
        else:
            args.append(w)
        i += 1
    return (args[:-1], args[-1]) if len(args) > 1 else None


def writes(text, where, cwd, sure, out, src):
    """Дописывает в out (где, путь, полный ли он в команде) для файлов, которые пишет команда. where — (сервер, пользователь).
    Неполный путь считается, только если команда точно выполнилась; полный — всегда: время создания сверит wrote.
    Считаются `>`, tee, cp и scp, только файлы: время папки ничего не говорит о том, что в ней. Есть в команде mv, rsync,
    sed -i и подобные (REPLACES) — не считается ничего: они могут заменить старый файл новым, и время его создания тоже
    попадёт в окно команды. В src — что команда копировала: такая копия могла вернуться на место с прежними данными."""
    cmds = parse(text)
    if any(op in ("||", "&") for op, _, _ in cmds) or REPLACES.search(text):
        raise No("часть команды могла не выполниться или заменить файл")
    remote = bool(where[0])
    lead = True  # до команды в её цепочке && были только cd: не удался cd — нет папки, нет и файла в ней

    def add(w, p, base, certain, named=True):  # named — в команде сам файл, а не только его папка
        full, whole = place(p, base, bool(w[0])), named and p.startswith(("/", "~/"))
        if full and (certain or whole):
            out.add((w, full, whole))

    moved = False
    for n, (op, words, outs) in enumerate(cmds):
        if op != "&&" and not lead:
            cwd = None if moved else cwd  # cd в середине прошлой цепочки мог не выполниться
        lead, moved = (lead, moved) if op == "&&" else (op == ";", False)
        done = sure and all(o == "&&" for o, _, _ in cmds[n + 1:])  # код ответа всей команды говорит и об этой
        words, sudo = plain(words)
        prog = os.path.basename(words[0]) if words else ""
        if sudo and prog in ("cd", "ssh", "scp"):
            raise No("sudo меняет папку или вход")
        for p in outs:
            add(where, p, cwd, done or (sure and lead))
        if prog == "cd":
            arg = words[1] if len(words) == 2 else ("~" if len(words) == 1 else None)
            after = cmds[n + 1][0] if n + 1 < len(cmds) else ";"
            cwd = place(arg, cwd, remote) if arg and op != "|" and after in (";", "&&") else None
            moved = moved or not lead
            continue
        lead = False
        got = None
        if prog in ("cp", "gcp"):
            got = copy_targets(words, "pv")
            if not got:
                raise No("неясно, что скопировано")  # -r, -a: внутри папки мог быть и этот файл
            if any(ch in p for p in got[0] for ch in "*?[{$"):
                raise No("копия по маске")
            src.update((where[0], place(p, cwd, remote), os.path.basename(p.rstrip("/"))) for p in got[0])
        elif outs or (n + 1 < len(cmds) and cmds[n + 1][0] == "|"):  # cat a > копия, cat a | tee копия
            src.update((where[0], place(p, cwd, remote), os.path.basename(p.rstrip("/"))) for p in words[1:])
        if prog == "ssh":
            i = 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if len(words[i]) == 2 and words[i][1] in SSH_FLAG_VALUE else 1
            if remote or i + 1 >= len(words) or not neutral_ssh(words[1:i]) or words[i + 1].startswith("-"):
                raise No("неясно, что и где выполнил ssh")
            user, _, host = words[i].rpartition("@")
            writes(" ".join(words[i + 1:]), (host, user or None), "~", done, out, src)
        elif prog in ("bash", "sh", "zsh", "dash"):
            if len(words) != 3 or words[1] != "-c" or sudo:
                raise No("неясно, что выполнила оболочка")  # bash -s <<EOF, bash x.sh
            writes(words[2], where, cwd, done, out, src)
        if prog == "tee" and not any(w.startswith("-") for w in words):
            for p in words[1:]:
                add(where, p, cwd, done)
        elif prog in ("cp", "gcp", "scp"):
            got = got or copy_targets(words, "qpCBv", ("-o",))
            if not got or (prog == "scp" and remote):
                continue
            srcs, dst = got
            to, base = where, cwd
            m = re.match(r"^(?:([\w.-]+)@)?([\w.-]+):(.*)$", dst) if prog == "scp" else None
            if m:
                to, base, dst = (m.group(2), m.group(1)), "~", m.group(3) or "~"
            if len(srcs) == 1 and not dst.endswith("/"):
                add(to, dst, base, done)  # назначение — сам файл; если это папка, правило не сработает
            for s in srcs:
                name = os.path.basename(s.split(":", 1)[-1] if prog == "scp" else s)
                if name:
                    add(to, dst.rstrip("/") + "/" + name, base, done, named=False)


def copied(key, src):
    """Есть ли файл (где, путь) среди источников копий. Путь источника неизвестен — сравниваем имя."""
    (host, _), path = key
    for h, full, name in src:
        if h == host and (full == path if full and full.startswith("~") == path.startswith("~")
                          else name == os.path.basename(path)):
            return True
    return False


def stamp(line):
    """Время записи транскрипта в секундах или None."""
    try:
        return datetime.fromisoformat(line["timestamp"].replace("Z", "+00:00")).timestamp()
    except (KeyError, AttributeError, ValueError):
        return None


EDITS = ("Write", "Edit", "MultiEdit", "NotebookEdit")


def same_file(a, b):
    """Один ли это локальный файл, как бы ни был записан путь: через ссылку, `..`, в другом регистре."""
    a, b = os.path.expanduser(a), os.path.expanduser(b)
    try:
        return os.path.samefile(a, b)
    except (OSError, ValueError):
        return os.path.normpath(a) == os.path.normpath(b)


def session_writes(data, names):
    """Что писали прежние вызовы Bash и Write этой сессии и когда они шли: {(где, путь, полный ли): [id]}, {id: (начало, конец)} и
    {id: путь} для Write, Edit и NotebookEdit: они трогают один известный файл, а своим его делает только Write.
    Команды с ошибкой в ответе и фоновые в первое не входят; фоновая идёт, пока о её конце нет уведомления. names — имена
    удаляемых файлов: остальные команды не разбираем."""
    cur, began, spans, found, out, back, single = data.get("tool_use_id"), {}, {}, {}, {}, set(), {}
    with open(data.get("transcript_path") or "", "rb") as fh:
        for raw in fh:
            if b'"api-request-blob"' in raw[:300]:  # копия запроса: те же вызовы ещё раз, без времени
                continue
            use = b'"tool_use"' in raw and any(f'"{t}"'.encode() in raw for t in ("Bash", *EDITS))
            if not use and not ((b'"tool_result"' in raw or b"<tool-use-id>" in raw) and any(c.encode() in raw for c in began)):
                continue
            try:
                line = json.loads(raw)
            except ValueError:
                continue
            at, blocks = stamp(line), (line.get("message") or {}).get("content") or []
            if at is None:
                continue
            for i in {i for i in back if f"<tool-use-id>{i}<".encode() in raw}:
                back.discard(i)
                spans[i] = (began.pop(i), at)
            for b in blocks if isinstance(blocks, list) else []:
                if not isinstance(b, dict):
                    continue
                if b.get("type") == "tool_use" and b.get("name") in EDITS and b.get("id"):
                    inp = b.get("input") or {}
                    path = str(inp.get("file_path") or inp.get("notebook_path") or "")
                    began[b["id"]], single[b["id"]] = at, path
                    path = place(path, None, False)
                    if b["name"] == "Write" and path and os.path.basename(path) in names:
                        found[b["id"]] = {((None, None), path, True)}
                elif b.get("type") == "tool_use" and b.get("name") == "Bash" and b.get("id") and b["id"] != cur:
                    began[b["id"]] = at
                    inp = b.get("input") or {}
                    if inp.get("run_in_background"):
                        back.add(b["id"])
                    cmd = inp.get("command") or ""
                    if inp.get("run_in_background") or not any(n in cmd for n in names):
                        continue
                    try:
                        paths, src = set(), set()
                        writes(strip_heredocs(cmd), (None, None), None, True, paths, src)
                        found[b["id"]] = {k for k in paths if not copied(k[:2], src)}
                    except No:
                        pass
                elif b.get("type") == "tool_result" and b.get("tool_use_id") in began:
                    i, res = b["tool_use_id"], line.get("toolUseResult")
                    if i in back or (isinstance(res, dict) and res.get("backgroundTaskId")):
                        back.add(i)
                        continue
                    spans[i] = (began.pop(i), at)
                    if i in single and b.get("is_error") and not_run(b) not in ("cut", "esc"):  # файл не тронут
                        del spans[i]
                    if b.get("is_error") or not isinstance(res, dict) or any(res.get(k) for k in NOT_DONE) \
                            or res.get("type") == "update":  # Write поверх готового файла
                        continue
                    for key in found.get(i, ()):
                        out.setdefault(key, []).append(i)
    spans.update((i, (a, float("inf"))) for i, a in began.items())
    return out, spans, single


def git_clean(path):
    d, n = os.path.dirname(path), os.path.basename(path)
    a = subprocess.run(["git", "-C", d, "ls-files", "--error-unmatch", "--", n], capture_output=True, timeout=5)
    if a.returncode:
        return False
    return subprocess.run(["git", "-C", d, "diff", "--quiet", "HEAD", "--", n], capture_output=True, timeout=5).returncode == 0


def check_local(paths, start, text, wrote):
    for p0, rec in paths:
        p = norm(p0)
        if not os.path.lexists(p):
            continue
        if os.path.islink(p):
            raise No(f"{p}: ссылка")
        hits = mentioned(p0, text) if birth_local(p) >= start else []
        if p0.rstrip("/") in hits or any(birth_local(norm(h)) >= start for h in hits if os.path.isdir(norm(h))):
            continue
        if birth_local(p) >= start and not rec and os.path.isfile(p) \
                and wrote((None, None), p, birth_local(p), os.stat(p).st_ctime, HOME):
            continue
        if not rec and os.path.isfile(p) and git_clean(p):
            continue
        raise No(f"{p} создан до начала сессии или эта сессия его раньше не называла")


def check_remote(ctx, paths, start, text, wrote):
    hits = {p: mentioned(p, text) for p, _ in paths}
    extra = sorted({h for p, _ in paths if p.rstrip("/") not in hits[p] for h in hits[p]})
    allp = [p for p, _ in paths] + extra
    # `~` раскрывает внешняя оболочка, как у самого rm: под sudo $HOME другой.
    args = " ".join('"$HOME"/' + shlex.quote(p[2:]) if p.startswith("~/") else shlex.quote(p) for p in allp)
    # Нет файла — `@-`; есть, но stat не ответил (BSD stat на macOS без -c, нет прав) — пустая строка, и тогда вопрос.
    # Первой строкой — домашняя папка того, под кем вошли: внешняя оболочка раскрывает её до sudo.
    loop = ('echo "@$1"; shift; for f; do if [ -e "$f" ] || [ -L "$f" ]; then echo "@$(stat -c "%W|%F|%Z" -- "$f" 2>/dev/null)"; '
            'else echo "@-"; fi; done')
    inner = f"sh -c {shlex.quote(loop)} _ \"$HOME\" {args}"
    if ctx["sudo"]:
        inner = "sudo -n " + inner
    if ctx["container"]:
        inner = f"docker exec {shlex.quote(ctx['container'])} " + inner
    if ctx["host"]:
        argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"] + ctx["ssh"] + [ctx["host"], inner]
    else:
        argv = ["sh", "-c", inner]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        raise No("сервер не ответил за 10 с")
    lines = [l[1:] for l in r.stdout.splitlines() if l.startswith("@")]
    where = ctx["host"] or "контейнер"
    home = lines.pop(0) if lines else ""
    if len(lines) != len(allp):
        raise No(f"{where}: не удалось проверить файлы")
    st = dict(zip(allp, lines))

    def new(x):
        b, _, kind = st.get(x, "").partition("|")
        return b.isdigit() and int(b) >= start and int(b) > 0 and "link" not in kind

    for p, _ in paths:
        line = st[p]
        if line == "-":
            continue  # нет такого файла: rm -f ничего не сделает
        if not line:
            raise No(f"{p} на {where}: stat не ответил")
        b, _, kind = line.partition("|")
        if "link" in kind:
            raise No(f"{p} на {where}: ссылка")
        if not b.isdigit() or int(b) <= 0:
            raise No(f"{p} на {where}: время создания неизвестно")
        if int(b) < start:
            raise No(f"{p} на {where} создан до начала сессии")
        if p.rstrip("/") in hits[p] or any(new(h) and "directory" in st.get(h, "") for h in hits[p]):
            continue
        user, _, host = (ctx["host"] or "").rpartition("@")
        if ctx["container"] or not neutral_ssh(ctx["ssh"]) or "regular" not in kind \
                or not wrote((host, user or None), p, int(b), int(kind.rpartition("|")[2]), home):
            raise No(f"{p} на {where}: эта сессия его раньше не называла")


def judge(data):
    cmd = (data.get("tool_input") or {}).get("command") or ""
    raw_rm = len(re.findall(r"(?:^|[\s;&|('\"])rm(?=\s|$)", cmd))
    if not raw_rm:
        raise No("rm не найден")
    if "<<" in cmd or "`" in cmd or "$(" in cmd:
        raise No("heredoc или подстановка в команде с rm")
    found, groups = 0, {}
    for words, ctx in walk(cmd):
        prog = os.path.basename(words[0])
        if prog in ("xargs", "find") and ("rm" in words or "-delete" in words):
            raise No(f"{prog} удаляет по списку")
        if prog != "rm":
            continue
        found += 1
        rec, paths, opts_done = False, [], False
        for w in words[1:]:
            if not opts_done and w == "--":
                opts_done = True
            elif not opts_done and w.startswith("-") and w != "-":
                if w in ("--force", "--verbose"):
                    continue
                if w in ("--recursive",):
                    rec = True
                    continue
                if not re.fullmatch(r"-[frRvd]+", w):
                    raise No(f"флаг rm {w}")
                rec = rec or bool(set(w) & set("rR"))
            else:
                paths.append(w)
        if not paths:
            raise No("rm без путей")
        for p in paths:
            why = path_problem(p, rec)
            if why:
                raise No(why)
            if temp_path(p):
                continue
            if ctx.get("root_home") and p.startswith("~"):
                raise No(f"{p}: под sudo это другая папка")
            key = (ctx["host"], tuple(ctx["ssh"]), ctx["container"], ctx["sudo"])
            groups.setdefault(key, []).append((p, rec))
    if found != raw_rm:
        raise No("не каждый rm в команде разобран")
    if groups:
        start = session_start(data)
        text, denied, strict = session_text(data)
        for p in (p for paths in groups.values() for p, _ in paths):
            if named(p.rstrip("/"), denied):
                raise No(f"{p}: удалять его человек уже отказал")
        names = {os.path.basename(p.rstrip("/")) for paths in groups.values() for p, _ in paths}
        found = []

        def wrote(where, p, born, changed, home):
            if not found:  # разбор транскрипта — только если простого пути не нашлось
                found.append(session_writes(data, names))
            files, spans, single = found[0]

            def full(x):
                return home + x[1:] if x.startswith("~") else x

            def same(key):
                return key[0] == where and full(key[1]) == full(p.rstrip("/"))

            # помеха — всё, что шло в это время и могло тронуть этот файл. Правки инструментами считаем только после отказа
            # в удалении и только этого файла
            running = {i for i, (a, z) in spans.items()
                       if a - CLOCK <= born <= z + CLOCK
                       and (i not in single or (strict and not where[0] and same_file(single[i], p)))}
            ids = {i for key, v in files.items() if same(key) for i in v}
            whole = {i for key, v in files.items() if same(key) and key[2] for i in v}

            def fits(some):
                return any(i in running and changed <= spans[i][1] + CLOCK for i in some)

            # полный путь в команде — параллельная команда не помеха, мешает только правка этого же файла инструментом
            return (running <= ids and fits(ids)) or ({i for i in running if i in single} <= ids and fits(whole))

        for (host, ssh, cont, sudo), paths in groups.items():
            if host or cont:
                check_remote({"host": host, "ssh": list(ssh), "container": cont, "sudo": sudo}, paths, start, text, wrote)
            else:
                check_local(paths, start, text, wrote)


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
        judge(data)
        print("ok")
    except No as e:
        print(f"no\t{e}")
    except Exception as e:  # помощник не должен ронять стража: тогда вопрос, как раньше
        print(f"no\tсбой проверки: {type(e).__name__}")


if __name__ == "__main__":
    main()
