#!/usr/bin/env python3
"""own-rm.py: свой файл узнаётся по прежней команде, которая его записала, даже если полного пути в ней не было.

Повод: `scp a.timer srv:.config/systemd/user/` положил файл на сервер, а удалить его страж не дал. Чужой файл с похожим
именем при этом должен остаться под вопросом: половина случаев ниже — об этом. Настоящих файлов и сервера здесь нет,
время создания тест подставляет сам. Запуск: python3 tests/own-rm-parts.test.py [путь к own-rm.py], по умолчанию
kit/hooks/own-rm.py."""
import importlib.util
import json
import os
import sys
import tempfile
import time

K = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER = os.path.basename(os.path.expanduser("~"))
HOOK = sys.argv[1] if len(sys.argv) > 1 else f"{K}/kit/hooks/own-rm.py"
spec = importlib.util.spec_from_file_location("own_rm", HOOK)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

START = int(time.time()) - 100
NEW, OLD = START + 50, START - 5000
bad = total = 0


def verdict(prev, cmd, births):
    """prev — прежние вызовы: команда Bash или (инструмент, вход, ошибка ли в ответе). births: путь -> время создания;
    путь с `/` на конце — папка, нет пути — нет файла."""
    kinds = {p.rstrip("/"): "directory" if p.endswith("/") else "regular file" for p in births}
    births = {p.rstrip("/"): b for p, b in births.items()}

    def fake_run(argv, **kw):
        words = m.shlex.split(argv[-1])
        words = words[2:] if words[0] == "sudo" else words
        words = words[3:] if words[0] == "docker" else words
        paths = [w.replace("$HOME", "~") for w in words[4:]]
        out = "".join(f"@{births[p]}|{kinds[p]}\n" if p in births else "@-\n" for p in paths)
        return m.subprocess.CompletedProcess(argv, 0, out, "")

    local = {m.norm(p): p for p in births}
    f = tempfile.NamedTemporaryFile("w")  # исчезает сам при закрытии
    for i, c in enumerate(prev):
        tool, inp, err = ("Bash", {"command": c}, False) if isinstance(c, str) else c
        f.write(json.dumps({"message": {"content": [
            {"type": "tool_use", "id": f"call{i}", "name": tool, "input": inp}]}}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"message": {"content": [
            {"type": "tool_result", "tool_use_id": f"call{i}", "is_error": err, "content": ""}]}}) + "\n")
    f.flush()
    path = m.os.path
    saved = (m.subprocess.run, m.session_start, m.birth_local, m.git_clean, path.lexists, path.islink, path.isdir)
    m.subprocess.run, m.session_start, m.git_clean = fake_run, lambda d: START, lambda p: False
    m.birth_local = lambda p: births[local[p]] if p in local else OLD
    path.lexists, path.islink = lambda p: p in local, lambda p: False
    path.isdir = lambda p: p in local and kinds[local[p]] == "directory"
    try:
        m.judge({"tool_input": {"command": cmd}, "tool_use_id": "now", "transcript_path": f.name})
        return "ok"
    except m.No:
        return "ask"
    finally:
        (m.subprocess.run, m.session_start, m.birth_local, m.git_clean, path.lexists, path.islink, path.isdir) = saved
        f.close()


def check(want, prev, cmd, births, name):
    global bad, total
    total += 1
    got = verdict(prev if isinstance(prev, list) else [prev], cmd, births)
    if got != want:
        bad += 1
        print(f"FAIL: {name}: ждали {want}, получили {got}")


SCP = "ssh -o ConnectTimeout=10 srv 'mkdir -p ~/.config/systemd/user' && scp -q a.service a.timer srv:.config/systemd/user/"
T = "~/.config/systemd/user/a.timer"
S = "~/.config/systemd/user/a.service"
O = "~/work/case/out.txt"
D = "/srv/app/data/a.txt"
RM_O, RM_D = f"rm -f {O}", f"ssh srv rm -f {D}"

# --- Свой файл: удаляется ---
check("ok", SCP, f"ssh srv 'systemctl --user disable a.timer; rm -f {T} {S}'", {T: NEW, S: NEW}, "scp, удаление в цепочке")
check("ok", SCP + " && ssh srv 'cd ~/x && python3 run.py; systemctl --user list-timers'", f"ssh srv rm -f {T}", {T: NEW},
      "после scp ещё одна команда")
check("ok", "scp -q a.txt srv:projects/_misc/x/", f"ssh srv rm -f /home/{USER}/projects/_misc/x/a.txt",
      {f"/home/{USER}/projects/_misc/x/a.txt": NEW}, "тот же файл через /home/<я>")
check("ok", "scp a.txt me@srv:/srv/app/data/", f"ssh me@srv rm -f {D}", {D: NEW}, "пользователь назван одинаково")
check("ok", "scp out/b.txt srv:/srv/app/data/a.txt", RM_D, {D: NEW}, "scp под другим именем")
check("ok", "ssh srv 'cd ~/projects/_misc/x && cat > run.log'", "ssh srv rm -f ~/projects/_misc/x/run.log",
      {"~/projects/_misc/x/run.log": NEW}, "cd и запись на сервере")
check("ok", "cd ~/work/case && echo 1 > out.txt", RM_O, {O: NEW}, "cd и запись здесь")
check("ok", "cd ~/work/case && ls 2>&1 | tee out.txt", RM_O, {O: NEW}, "tee")
check("ok", "cd ~/work/case && cp ../src/out.txt . && ls", RM_O, {}, "файла уже нет")
check("ok", "cd ~/work/case && cp -p /srv/src/out.txt ./ && ls", RM_O, {O: NEW}, "cp в текущую папку")
check("ok", "cd ~/work/case\ncat > out.txt <<'EOF'\nтекст `с` $(чем) угодно; rm || exit\nEOF\npython3 x.py; ls | head", RM_O,
      {O: NEW}, "heredoc и команды после него")
check("ok", "cd ~/work/case && mkdir build", "rm -rf ~/work/case/build", {"~/work/case/build/": NEW}, "папка, созданная mkdir")

# --- Не доказано: вопрос, как раньше ---
check("ask", SCP, f"ssh srv rm -f {T}", {T: OLD}, "файл старше сессии")
check("ask", SCP, "ssh srv rm -f ~/.config/systemd/user/other.timer", {"~/.config/systemd/user/other.timer": NEW}, "сосед по папке")
check("ask", SCP, "ssh srv rm -f ~/.config/systemd/user/my-a.timer", {"~/.config/systemd/user/my-a.timer": NEW}, "имя длиннее")
check("ask", SCP, "ssh srv rm -f /etc/systemd/system/a.timer", {"/etc/systemd/system/a.timer": NEW}, "другая папка")
check("ask", SCP, "ssh srv 'rm -f ~/.config/systemd/user/*.timer'", {T: NEW}, "маска")
check("ask", "scp k srv:.ssh/", "ssh srv rm -f ~/.ssh/k", {"~/.ssh/k": NEW}, "служебная папка .ssh")
check("ask", "cd /etc/netplan && cp /srv/a.conf ./", "sudo rm -f /etc/netplan/a.conf", {"/etc/netplan/a.conf": NEW}, "netplan")
# имя — обычное слово
check("ask", "cd ~/work/case && npm run build > /tmp/log", "rm -rf ~/work/case/build", {"~/work/case/build/": NEW}, "имя папки как слово")
check("ask", "cd ~/projects/app && ls > /tmp/l", "rm -rf ~/projects/app/app", {"~/projects/app/app/": NEW}, "имя внутри пути")
check("ask", "cd ~/work/case && mkdir -p build", "rm -rf ~/work/case/build", {"~/work/case/build/": NEW}, "mkdir -p: папка могла быть")
check("ask", "cd ~/work && cp /srv/x/case ./", "rm -rf ~/work/case", {"~/work/case/": NEW}, "записан файл, а удаляется папка")
# только чтение
check("ask", "cd ~/work/case && cat out.txt > /tmp/l", RM_O, {O: NEW}, "файл читали")
check("ask", "cd ~/work/case && awk '$1>5' out.txt; grep '>' out.txt", RM_O, {O: NEW}, "`>` в кавычках")
check("ask", "cd ~/work/case && cp out.txt /tmp/copy.txt", RM_O, {O: NEW}, "копировали из него")
check("ask", "cd ~/work/case && echo 1 >> out.txt", RM_O, {O: NEW}, "дозапись")
check("ask", ["cd ~/work/case && ls > /tmp/l", "cat > out.txt"], RM_O, {O: NEW}, "папка и имя в разных командах")
# другое место
check("ask", SCP, f"rm -f {T}", {T: NEW}, "скопировали на сервер, удаляют здесь")
check("ask", "scp a.txt srv:/srv/app/data/", f"rm -f {D}", {D: NEW}, "то же с полным путём папки")
check("ask", "cd ~/work/case && echo 1 > out.txt", f"ssh srv rm -f {O}", {O: NEW}, "записали здесь, удаляют на сервере")
check("ask", "scp a.txt other:/srv/app/data/", RM_D, {D: NEW}, "другой сервер, имя srv есть в пути")
check("ask", "scp a.txt other:/srv/app/data/ && ssh srv uptime", RM_D, {D: NEW}, "другой сервер, srv назван рядом")
check("ask", "scp a.txt srv:/srv/app/data/", f"ssh srv docker exec web rm -f {D}", {D: NEW}, "контейнер на том же сервере")
check("ask", "scp a.txt me@srv:app/x/", "ssh root@srv rm -f ~/app/x/a.txt", {"~/app/x/a.txt": NEW}, "другой пользователь")
check("ask", "scp -P 2222 a.txt srv:/srv/app/data/", RM_D, {D: NEW}, "другой порт")
check("ask", "scp a.txt srv:/srv/app/data/", f"ssh -J gate srv rm -f {D}", {D: NEW}, "вход через другой узел")
# не команда
check("ask", [("Write", {"file_path": "/tmp/n.md", "content": "cd ~/work/case && echo 1 > out.txt"}, False)], RM_O, {O: NEW}, "текст файла")
check("ask", "cat > /tmp/n.md <<'EOF'\ncd ~/work/case && echo 1 > out.txt\nEOF", RM_O, {O: NEW}, "текст в heredoc")
# старый файл, который сменил время создания
check("ask", "rsync -a a.txt srv:/srv/app/data/", RM_D, {D: NEW}, "rsync заменяет файл")
check("ask", "cd ~/work/case && mv /srv/new.txt out.txt", RM_O, {O: NEW}, "mv поверх старого")
# запись могла не случиться
check("ask", [("Bash", {"command": "scp a.txt srv:/srv/app/data/"}, True)], RM_D, {D: NEW}, "команда упала")
check("ask", "scp a.txt srv:/srv/app/data/; echo done", RM_D, {D: NEW}, "ошибку scp скрыла следующая команда")
check("ask", "scp a.txt srv:/srv/app/data/ | tail -1", RM_D, {D: NEW}, "ошибку скрыл конвейер")
check("ask", "test -d x || scp a.txt srv:/srv/app/data/", RM_D, {D: NEW}, "после ||")
check("ask", "scp a.txt srv:/srv/app/data/ &", RM_D, {D: NEW}, "в фоне")
check("ask", "cd ~/work/case && test -f y && echo 1 > out.txt; ls", RM_O, {O: NEW}, "условие перед записью")
check("ask", "cd ~/work/case; exit 0; echo 1 > out.txt", RM_O, {O: NEW}, "после exit")
check("ask", "cd ~/work/case && if false; then echo 1 > out.txt; fi", RM_O, {O: NEW}, "внутри if")

print(f"own-rm-parts: {'ok' if not bad else f'провалов {bad}'} ({total} случаев)")
raise SystemExit(1 if bad else 0)
