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
Назвать путь можно и по частям: одна прежняя команда, которая пишет файлы (scp, cp, mv, `>`…), содержит папку и
имя файла отдельно: `scp a.timer srv:.config/systemd/user/`, `cd ~/x/y && cat > a.txt`. Время создания проверяется так же.
`rm` может стоять в цепочке, после `ssh <хост>`, `sudo`, `docker exec <контейнер>`, `bash -c`.
Не своё и тогда вопрос, как раньше: маски, `..`, `$`, относительный путь, подстановки `$(…)` и `…`, heredoc,
xargs и find, ссылки, мелкие пути (/etc, ~/projects), служебное (.ssh, .git, sudoers, netplan, данные баз),
сервер не ответил за 10 с, время создания неизвестно (0 или «-»), rm, который разбор не нашёл.

Модуль: walk(cmd) отдаёт простые команды с контекстом (хост, параметры ssh, контейнер, sudo), его берёт
service-postcheck.py.
"""
import json
import os
import re
import shlex
import subprocess
import sys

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
            if c["host"] or c["container"]:
                raise No("ssh внутри ssh или контейнера")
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
                yield from walk(words[k + 1], c, depth + 1)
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


def session_text(data):
    """Тексты прежних вызовов инструментов этой сессии, без текущего."""
    tr, cur = data.get("transcript_path") or "", data.get("tool_use_id")
    cmd = (data.get("tool_input") or {}).get("command") or ""
    out = []
    with open(tr, "rb") as fh:
        for line in fh:
            if b'"tool_use"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            for b in (d.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") != cur:
                    out.append(json.dumps(b.get("input"), ensure_ascii=False))
    if not cur and out and cmd and json.dumps({"command": cmd}, ensure_ascii=False)[1:-1] in out[-1]:
        out.pop()  # id нет во входе: последний вызов и есть текущий
    return "\n".join(out).replace("\\/", "/")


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
    hits = []
    for c in cands:
        for v in variants(c):
            if any(mm.end() == len(text) or not (text[mm.end()].isalnum() or text[mm.end()] in "_-.")
                   for mm in re.finditer(re.escape(v), text)):
                hits.append(c)
                break
    return hits  # сам путь или папки, которые сессия называла; папка в счёт, только если создана в сессии


WRITES = re.compile(r"(?<![\w./-])(?:scp|rsync|cp|mv|install|tee|touch|mkdir|tar|unzip|curl|wget)(?![\w.-])|>")
NOT_WRITE = re.compile(r"\d?>&\d|&?\d?>>?\s*/dev/null")


def delivered(p, text, where):
    """Одна прежняя команда сессии писала файлы и назвала папку пути и имя файла по отдельности. where — хост или
    контейнер, где лежит файл: он обязан быть в той же команде; None — эта машина."""
    where = where.split("@")[-1] if where else None
    d, name = os.path.split(p.rstrip("/"))
    dirs = [re.escape(v) for v in variants(d)]
    home = variants(d)[0][2:] if len(variants(d)) > 1 else ""
    if where and home.count("/") >= 1:  # scp a srv:projects/x/ — путь от домашней папки на сервере
        dirs.append(re.escape(f"{where}:{home}"))
    dir_re = re.compile(r"(?<![\w.~/-])(?:[\w.@-]+:)?(?:" + "|".join(dirs) + r")/?(?![\w./-])")
    name_re = re.compile(r"(?<![\w.-])" + re.escape(name) + r"(?![\w.-])")
    where_re = re.compile(r"(?<![\w.-])" + re.escape(where) + r"(?![\w.-])") if where else None
    for line in text.split("\n"):
        if name not in line:
            continue
        line = NOT_WRITE.sub(" ", re.sub(r"\\[nt]", " ", line))
        if WRITES.search(line) and name_re.search(line) and dir_re.search(line) and (not where_re or where_re.search(line)):
            return True
    return False


def git_clean(path):
    d, n = os.path.dirname(path), os.path.basename(path)
    a = subprocess.run(["git", "-C", d, "ls-files", "--error-unmatch", "--", n], capture_output=True, timeout=5)
    if a.returncode:
        return False
    return subprocess.run(["git", "-C", d, "diff", "--quiet", "HEAD", "--", n], capture_output=True, timeout=5).returncode == 0


def check_local(paths, start, text):
    for p0, rec in paths:
        p = norm(p0)
        if not os.path.lexists(p):
            continue
        if os.path.islink(p):
            raise No(f"{p}: ссылка")
        hits = mentioned(p0, text) if birth_local(p) >= start else []
        if birth_local(p) >= start and delivered(p0, text, None):
            hits.append(p0.rstrip("/"))
        if p0.rstrip("/") in hits or any(birth_local(norm(h)) >= start for h in hits if os.path.isdir(norm(h))):
            continue
        if not rec and os.path.isfile(p) and git_clean(p):
            continue
        raise No(f"{p} создан до начала сессии или эта сессия его раньше не называла")


def check_remote(ctx, paths, start, text):
    hits = {p: mentioned(p, text) for p, _ in paths}
    for p in hits:
        if delivered(p, text, ctx["host"] or ctx["container"]):
            hits[p].append(p.rstrip("/"))
    extra = sorted({h for p, _ in paths if p.rstrip("/") not in hits[p] for h in hits[p]})
    allp = [p for p, _ in paths] + extra
    # `~` раскрывает внешняя оболочка, как у самого rm: под sudo $HOME другой.
    args = " ".join('"$HOME"/' + shlex.quote(p[2:]) if p.startswith("~/") else shlex.quote(p) for p in allp)
    # Нет файла — `@-`; есть, но stat не ответил (BSD stat на macOS без -c, нет прав) — пустая строка, и тогда вопрос.
    loop = ('for f; do if [ -e "$f" ] || [ -L "$f" ]; then echo "@$(stat -c "%W|%F" -- "$f" 2>/dev/null)"; '
            'else echo "@-"; fi; done')
    inner = f"sh -c {shlex.quote(loop)} _ {args}"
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
        if p.rstrip("/") not in hits[p] and not any(new(h) and "directory" in st.get(h, "") for h in hits[p]):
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
            key = (ctx["host"], tuple(ctx["ssh"]), ctx["container"], ctx["sudo"])
            groups.setdefault(key, []).append((p, rec))
    if found != raw_rm:
        raise No("не каждый rm в команде разобран")
    if groups:
        start = session_start(data)
        text = session_text(data)
        for (host, ssh, cont, sudo), paths in groups.items():
            if host or cont:
                check_remote({"host": host, "ssh": list(ssh), "container": cont, "sudo": sudo}, paths, start, text)
            else:
                check_local(paths, start, text)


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
