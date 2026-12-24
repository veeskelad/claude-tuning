#!/usr/bin/env python3
"""own-rm.py: свой файл узнаётся по прежней команде, которая его записала, даже если полного пути в ней не было.

Повод: `scp a.timer srv:.config/systemd/user/` положил файл на сервер, а удалить его страж не дал. Чужой файл с похожим
именем при этом должен остаться под вопросом: большинство случаев ниже — об этом. Главный признак — файл создан, пока шла
команда, которая его пишет. Настоящих файлов и сервера здесь нет, время создания тест подставляет сам. Запуск: python3 tests/own-rm-parts.test.py [путь к own-rm.py], по умолчанию
kit/hooks/own-rm.py."""
import importlib.util
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from types import SimpleNamespace

K = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
USER = os.path.basename(os.path.expanduser("~"))
HOOK = sys.argv[1] if len(sys.argv) > 1 else f"{K}/kit/hooks/own-rm.py"
spec = importlib.util.spec_from_file_location("own_rm", HOOK)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

START = int(time.time()) - 100
# Прежние команды шли с 40-й по 60-ю секунду сессии. NEW — в этом окне, EARLY и LATE — в сессии, но вне окна.
RAN = (START + 40, START + 60)
NEW, OLD, EARLY, LATE = START + 50, START - 5000, START + 10, START + 80
bad = total = 0


def iso(sec):
    return datetime.fromtimestamp(sec, timezone.utc).isoformat().replace("+00:00", "Z")


class At(tuple):
    """Прежний вызов и когда он шёл; по умолчанию RAN."""
    def __new__(cls, call, ran=RAN):
        return super().__new__(cls, (call, ran))


def verdict(prev, cmd, births, home):
    """prev — прежние вызовы: команда Bash или (инструмент, вход, ошибка в ответе или её текст, поля ответа). births: путь -> время создания;
    путь с `/` на конце — папка, нет пути — нет файла. home — домашняя папка на сервере."""
    kinds = {p.rstrip("/"): "directory" if p.endswith("/") else "regular file" for p in births}
    # значение — время создания или (создание, изменение); без второго файл не меняли
    births = {p.rstrip("/"): b if isinstance(b, tuple) else (b, b) for p, b in births.items()}

    def fake_run(argv, **kw):
        words = m.shlex.split(argv[-1])
        words = words[2:] if words[0] == "sudo" else words
        words = words[3:] if words[0] == "docker" else words
        paths = [w.replace("$HOME", "~") for w in words[5:]]
        out = f"@{home}\n" + "".join(f"@{births[p][0]}|{kinds[p]}|{births[p][1]}\n" if p in births else "@-\n" for p in paths)
        return m.subprocess.CompletedProcess(argv, 0, out, "")

    local = {m.norm(p): p for p in births}
    f = tempfile.NamedTemporaryFile("w")  # исчезает сам при закрытии
    prev = [c if isinstance(c, At) else At(c) for c in prev]
    for i, (c, ran) in enumerate(prev):
        tool, inp, err, extra = ("Bash", {"command": c}, False, {}) if isinstance(c, str) else (*c, {})[:4]
        f.write(json.dumps({"timestamp": iso(ran[0]), "message": {"content": [
            {"type": "tool_use", "id": f"call{i}", "name": tool, "input": inp}]}}, ensure_ascii=False) + "\n")
        f.write(json.dumps({"timestamp": iso(ran[1]), "toolUseResult": dict({"stdout": ""}, **extra), "message": {"content": [
            {"type": "tool_result", "tool_use_id": f"call{i}", "is_error": bool(err), "content": err if isinstance(err, str) else ""}]}}) + "\n")
        if len(ran) > 2:  # уведомление о конце фоновой команды
            f.write(json.dumps({"timestamp": iso(ran[2]), "message": {"content": f"<tool-use-id>call{i}</tool-use-id>"}}) + "\n")
    f.flush()
    path = m.os.path
    saved = (m.subprocess.run, m.session_start, m.birth_local, m.git_clean, path.lexists, path.islink, path.isdir, path.isfile)
    m.subprocess.run, m.session_start, m.git_clean = fake_run, lambda d: START, lambda p: False
    m.birth_local = lambda p: births[local[p]][0] if p in local else OLD
    path.lexists, path.islink = lambda p: p in local, lambda p: False
    path.isdir = lambda p: p in local and kinds[local[p]] == "directory"
    path.isfile = lambda p: p in local and kinds[local[p]] != "directory"
    real = m.os.stat
    m.os.stat = lambda p, *a, **k: SimpleNamespace(st_ctime=births[local[p]][1], st_dev=0, st_ino=local[p]) if p in local else real(p, *a, **k)
    try:
        m.judge({"tool_input": {"command": cmd}, "tool_use_id": "now", "transcript_path": f.name})
        return "ok"
    except m.No:
        return "ask"
    finally:
        m.os.stat = real
        (m.subprocess.run, m.session_start, m.birth_local, m.git_clean, path.lexists, path.islink, path.isdir, path.isfile) = saved
        f.close()


def check(want, prev, cmd, births, name, home=f"/home/{USER}"):
    global bad, total
    total += 1
    got = verdict(prev if isinstance(prev, list) else [prev], cmd, births, home)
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
check("ask", "cd ~/work/case && mkdir build", "rm -rf ~/work/case/build", {"~/work/case/build/": NEW}, "папка: внутри уже может быть чужое")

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
check("ask", "cd ~/work/case && mkdir -p build", "rm -rf ~/work/case/build", {"~/work/case/build/": NEW}, "mkdir -p: то же")
check("ask", "cd ~/work/case && mkdir -p build", "rm -rf ~/work/case/build", {"~/work/case/build/": EARLY}, "mkdir -p: папка уже была")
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

# файл этой сессии по времени, но создан не той командой
check("ask", "cd ~/work/case && echo 1 > out.txt", RM_O, {O: EARLY}, "файл был до команды")
check("ask", "cd ~/work/case && echo 1 > out.txt && rm out.txt", RM_O, {O: LATE}, "свой удалён, позже появился чужой")
check("ask", "scp a.txt srv:/srv/app/data/", RM_D, {D: LATE}, "на сервере создан позже копирования")
check("ok", "ssh srv 'cd /srv/app/data && echo 1 > a.txt'", RM_D, {D: NEW}, "то же без лишних параметров ssh")
# второе ревью: запись пропущена, папка или место не те
check("ask", "cd ~/work/case && mkdir build && echo 1 > out.txt; ls", RM_O, {O: NEW}, "mkdir мог упасть, `; ls` скрыл")
B = "~/work/case/build/out.txt"
check("ask", "cd ~/work/case && mkdir build && cd build; echo 1 > out.txt", f"rm -f {B}", {B: NEW}, "cd в середине цепочки")
check("ask", "cd ~/work/case; test -d ~/b && cd ~/b; echo 1 > out.txt", "rm -f ~/b/out.txt", {"~/b/out.txt": NEW}, "cd после условия")
check("ask", "cd ~/work/case | cat; echo 1 > out.txt", RM_O, {O: NEW}, "cd в конвейере")
check("ask", "cd ~/work/case && pushd ~/b && echo 1 > out.txt", RM_O, {O: NEW}, "pushd")
check("ask", "cd ~/work/case && env -C /b tee out.txt", RM_O, {O: NEW}, "env -C")
check("ask", "cd ~/work/case && command -v cp x out.txt", RM_O, {O: NEW}, "command -v только ищет")
check("ask", "cd ~/work/case && cp a.txt out.txt 2024 > /dev/null", RM_O, {O: NEW}, "папка с именем-числом")
check("ask", "cat > /tmp/n <<'EOF'\n\tEOF\ncd ~/work/case && echo 1 > out.txt\nEOF", RM_O, {O: NEW}, "метка heredoc с табом")
check("ask", "scp a.txt srv:app/x/", f"ssh srv rm -f /home/{USER}/app/x/a.txt", {f"/home/{USER}/app/x/a.txt": NEW},
      "по настройке ssh вошли под root", home="/root")
check("ask", "ssh srv \"sudo bash -c 'cd ~/app/x && echo 1 > a.txt'\"", "ssh srv rm -f ~/app/x/a.txt", {"~/app/x/a.txt": NEW}, "sudo меняет ~")
check("ask", "ssh srv -p 2222 'cd /srv/app/data && echo 1 > a.txt'", RM_D, {D: NEW}, "порт после имени сервера")
check("ask", "ssh srv -l root 'cd /srv/app/data && echo 1 > a.txt'", RM_D, {D: NEW}, "пользователь после имени сервера")

# третье ревью: замена файла, фон, скрытая ошибка, sudo, `<<` в кавычках
CP = "cd ~/work/case && cp /srv/x/new out.txt"
check("ok", CP, RM_O, {O: NEW}, "cp под другим именем")
check("ask", CP + " && sed -i 's/a/b/' out.txt", RM_O, {O: NEW}, "sed -i заменил старый файл")
check("ask", CP + " && git checkout out.txt", RM_O, {O: NEW}, "git заменил файл")
check("ask", "scp a.txt srv:/srv/app/data/ && ssh srv 'cd /srv/app/data && mv b a.txt'", RM_D, {D: NEW}, "mv на сервере после scp")
check("ask", "cd ~/work/case && ls & echo 1 > out.txt", RM_O, {O: NEW}, "cd в фоновой цепочке")
for k, v in (("backgroundTaskId", "b1"), ("returnCodeInterpretation", "No matches found"), ("interrupted", True)):
    check("ask", [("Bash", {"command": CP + " && grep -q foo y"}, False, {k: v})], RM_O, {O: NEW}, f"ответ с {k}")
check("ask", "cd ~/a && sudo cd ~/work/case && echo 1 > out.txt", RM_O, {O: NEW}, "sudo cd не меняет папку")
check("ask", "sudo scp a.txt srv:/srv/app/data/", RM_D, {D: NEW}, "sudo scp: вход по настройкам root")
check("ask", 'cd ~/work/case && echo "<<EOF"\ncd ~/b\necho EOF\nEOF\necho 1 > out.txt', RM_O, {O: NEW}, "<< в кавычках")

# четвёртое ревью
for c in ("sed 's|a|b|' -i out.txt", "sed --in-place s/a/b/ out.txt", "/bin/mv b out.txt", "yq -i .a=1 out.txt", "patch out.txt f.diff"):
    check("ask", f"{CP} && {c}", RM_O, {O: NEW}, f"замена: {c}")
check("ask", "scp a.txt srv:/srv/app/data/ && ssh srv bash -s <<'EOF'\ncd /srv/app/data && sed -i s/x/y/ a.txt\nEOF", RM_D, {D: NEW},
      "скрипт через heredoc")
check("ask", "scp a.txt srv:app/x/", "ssh srv \"sudo bash -c 'rm -f ~/app/x/a.txt'\"", {"~/app/x/a.txt": NEW}, "~ под sudo bash -c")
check("ok", "scp a.txt srv:/srv/app/data/", f"ssh srv \"sudo bash -c 'rm -f {D}'\"", {D: NEW}, "полный путь под sudo bash -c")
check("ask", "scp a.txt srv:/srv/app/data/", f"sudo ssh srv rm -f {D}", {D: NEW}, "sudo ssh: вход по настройкам root")

# файл изменился после записи: дописали на месте или вернули из копии
LATER = (START + 80, START + 82)
check("ask", "cd ~/work/case && cp out.example out.txt", RM_O, {O: (NEW, LATE)}, "в свой файл потом вписали чужое")
check("ask", "ssh srv 'cd /srv/app/data && cp a.example a.txt'", RM_D, {D: (NEW, LATE)}, "то же на сервере")
BAK = "cd ~/work/case && cp out.txt out.txt.bak && cp /srv/x/new out.txt"
check("ok", BAK, RM_O + ".bak", {O + ".bak": NEW}, "своя копия удаляется")
check("ask", BAK, RM_O, {O: NEW}, "та же команда сделала копию этого файла")
for name, back in (("mv", "mv out.txt.bak out.txt"), ("маска", "mv *.bak x"), ("gmv", "gmv out.txt.bak out.txt"), ("скрипт", "bash restore.sh")):
    check("ask", [BAK, At("cd ~/work/case && " + back, LATER)], RM_O, {O: (NEW, LATE)}, f"вернули прежний файл: {name}")
check("ask", "cd ~/work && cp -r case case.bak && cd ~/work/case && echo 1 > out.txt", RM_O, {O: NEW}, "копия всей папки")
check("ask", "cd ~/work/case; echo 1 > out.txt; bash restore.sh; echo ok", RM_O, {O: NEW}, "неизвестный скрипт после записи")
# в тот же момент шёл другой вызов: чей файл, неясно
check("ask", ["cp -r ~/work/case ~/work/case.bak", CP], RM_O, {O: NEW}, "копия папки соседним вызовом")
check("ask", ["cd ~/work/case && git pull", CP], RM_O, {O: NEW}, "git соседним вызовом")
check("ok", [CP, At("cd ~/work/case && ls", LATER)], RM_O, {O: NEW}, "другой вызов позже")
check("ok", [CP, At(RM_O, LATER)], RM_O, {O: NEW}, "прежняя попытка удаления не мешает")
check("ok", "cd ~/work/case && cp /srv/src/out.txt ./ && cat out.txt", RM_O, {O: NEW}, "источник с тем же именем из другой папки")

W = "cd ~/work && mkdir case.bak && "
N = " && cp ~/new/out.txt case/out.txt"
check("ask", [W + "cp case/*.txt case.bak/" + N, At("cd ~/work && mv case.bak case", LATER)], RM_O, {O: NEW}, "копия по маске, вернули папку")
check("ask", [W + "cp case/out.txt case.bak/" + N, At("cd ~/work && mv case.bak case", LATER)], RM_O, {O: NEW}, "копия файла, вернули папку")
check("ok", W + "cp /srv/a/b.txt case.bak/" + N, RM_O, {O: NEW}, "копировали другой файл")
K = " && echo 1 > out.txt && python3 ../apply.py"
check("ask", "cd ~/work/case && cp out.txt keep" + K, RM_O, {O: NEW}, "программа могла вернуть копию")
check("ask", "cd ~/work/case && cat out.txt > keep" + K, RM_O, {O: NEW}, "то же, копия через cat")
check("ask", "cd ~/work/case && cat out.txt | tee keep" + K, RM_O, {O: NEW}, "то же, копия через tee")
check("ask", f"ssh srv 'cd /home/{USER}/app/x && cp a.txt keep' && scp a.txt srv:app/x/", "ssh srv rm -f ~/app/x/a.txt", {"~/app/x/a.txt": NEW},
      "копия на сервере, путь через /home")
BG = ("Bash", {"command": "bash bg.sh", "run_in_background": True}, False)
BT = ("Bash", {"command": "bash bg.sh"}, False, {"backgroundTaskId": "b1"})
for name, c in (("фоновая", BG), ("ушла в фон сама", BT)):
    check("ask", [At(c, (START + 5, START + 6)), CP], RM_O, {O: NEW}, f"{name}, ещё идёт")
    check("ask", [At(c, (START + 5, START + 6, START + 55)), CP], RM_O, {O: NEW}, f"{name}, кончилась позже записи")
    check("ok", [At(c, (START + 5, START + 6, START + 20)), CP], RM_O, {O: NEW}, f"{name}, кончилась раньше")

# после отказа в удалении доказывает только запись
NO = At(("Bash", {"command": RM_O}, "PreToolUse:Bash hook error: Удаление не своего файла"), (START + 5, START + 6))
check("ok", [NO, CP], RM_O, {O: NEW}, "записан после отказа")
check("ok", [NO, "echo 1 > ~/work/case/out.txt"], RM_O, {O: NEW}, "записан после отказа по полному пути")
HOMEDIR = os.path.expanduser("~")
WR = ("Write", {"file_path": f"{HOMEDIR}/work/case/out.txt", "content": "x"}, False)
check("ok", [NO, WR], RM_O, {O: NEW}, "записан Write после отказа")
check("ask", [NO, (*WR, {"type": "update"})], RM_O, {O: NEW}, "Write заменил готовый файл")
check("ask", [NO, WR], RM_O, {O: EARLY}, "Write поверх готового файла")
check("ask", [NO, WR], f"ssh srv rm -f {HOMEDIR}/work/case/out.txt", {f"{HOMEDIR}/work/case/out.txt": NEW}, "Write здесь, удаляют на сервере")
check("ask", [NO, ("Write", {"file_path": f"{HOMEDIR}/work/case/my.md", "content": "out.txt"}, False)], RM_O, {O: NEW}, "Write соседнего файла")
check("ask", [NO, "ls -l ~/work/case/out.txt"], RM_O, {O: NEW}, "после отказа только посмотрели")

ED = ("Edit", {"file_path": f"{HOMEDIR}/work/case/out.txt", "old_string": "a", "new_string": "b"}, False)
# Write одноимённого файла рядом по времени другому пути не мешает
WT = ("Write", {"file_path": f"{HOMEDIR}/work/case/a.timer", "content": "x"}, False)
UP = "cd ~/work/case && scp a.timer srv:.config/systemd/user/"
check("ok", [WT, UP], f"ssh srv rm -f {T}", {T: NEW}, "Write и сразу scp")
check("ok", [WT, "cd ~/work/other && cat ../case/z > a.timer"], "rm -f ~/work/other/a.timer", {"~/work/other/a.timer": NEW}, "Write и запись в другой папке")
check("ask", [WR, "cd ~/work/case && git pull"], RM_O.replace("~", HOMEDIR), {O: OLD}, "Write поверх старого файла")
check("ok", [NO, WR, "cd ~/work/case && git pull"], RM_O, {O: NEW}, "новый файл через Write, рядом шла другая команда")
# после отказа: полный путь в команде и время создания — этого достаточно
RP, PULL = "/home/me/jobs/x/a.txt", "cd ~/repo && git pull"
RRM = f"ssh srv rm -f {RP}"
for cmd in (f"ssh srv 'mkdir -p /home/me/jobs/x'; ssh srv 'echo 1 > {RP}'; mkdir -p ~/z; ls ~/z", f"scp a.txt srv:{RP}; ls",
            f"ssh srv 'echo 1 | tee {RP}'; ls"):
    check("ok", [NO, cmd, PULL], RRM, {RP: NEW}, f"полный путь: {cmd}")
    check("ask", [NO, cmd, PULL], RRM, {RP: EARLY}, f"файл был раньше: {cmd}")
check("ask", [NO, "ssh srv 'cd jobs/x && echo 1 > a.txt'", PULL], RRM, {RP: NEW}, "неполный путь, рядом шла другая команда", home="/home/me")
check("ask", [NO, "scp a.txt srv:/home/me/jobs/x/; ls"], RRM, {RP: NEW}, "названа только папка, исход scp неизвестен")
check("ask", [NO, f"ssh srv 'cat {RP}'; ls"], RRM, {RP: NEW}, "полный путь только прочитали")
check("ask", [NO, f"ssh other 'echo 1 > {RP}'; ls"], RRM, {RP: NEW}, "полный путь на другом сервере")
check("ask", [NO, ED, f"echo 1 > {HOMEDIR}/work/case/out.txt; ls"], RM_O, {O: NEW}, "полный путь, но рядом Edit этого файла")

# а вот замена того же файла через Write или Edit — помеха: время создания могло прийти от неё
OVER = "cd ~/work/case && echo 1 > out.txt"
check("ok", [NO, OVER], RM_O, {O: NEW}, "запись в папке из cd")
check("ask", [NO, (*WR, {"type": "update"}), OVER], RM_O, {O: NEW}, "Write заменил файл, затем запись")
check("ok", [NO, (*WR[:2], True), OVER], RM_O, {O: NEW}, "упавший Write файл не тронул")
check("ok", [("Edit", {"file_path": f"{HOMEDIR}/work/case/out.txt"}, True), OVER], RM_O, {O: NEW}, "упавший Edit без отказов")
for tool, key, path in (("Edit", "file_path", "work/x/../case/out.txt"), ("Write", "file_path", "work/x/../case/out.txt"),
                        ("MultiEdit", "file_path", "work/case/out.txt"), ("NotebookEdit", "notebook_path", "work/case/out.txt")):
    ALIAS = (tool, {key: f"{HOMEDIR}/{path}"}, False, {"type": "update"})
    check("ask", [NO, ALIAS, OVER], RM_O, {O: NEW}, f"{tool} {path}, затем запись")
    check("ok", [ALIAS, OVER], RM_O, {O: NEW}, f"то же без отказов: {tool} {path}")
check("ok", [NO, ("Edit", {"file_path": "/tmp/a\0b"}, False), OVER], RM_O, {O: NEW}, "нулевой байт в чужом пути")
with tempfile.TemporaryDirectory() as tmp:
    m.os.mkdir(f"{tmp}/real")
    m.os.symlink(f"{tmp}/real", f"{tmp}/link")
    open(f"{tmp}/real/a.txt", "w").close()
    assert m.same_file(f"{tmp}/link/a.txt", f"{tmp}/real/a.txt"), "путь через ссылку — тот же файл"
    assert m.same_file(f"{tmp}/real/A.txt", f"{tmp}/real/a.txt") == m.os.path.exists(f"{tmp}/real/A.txt"), "регистр — как на этом диске"
check("ask", [NO, ED, OVER], RM_O, {O: NEW}, "Edit заменил файл, затем запись")
check("ask", [NO, ED], RM_O, {O: NEW}, "один Edit файл своим не делает")
check("ok", [NO, ("Edit", {"file_path": f"{HOMEDIR}/work/other/out.txt"}, False), OVER], RM_O, {O: NEW}, "Edit одноимённого файла в другой папке")

print(f"own-rm-parts: {'ok' if not bad else f'провалов {bad}'} ({total} случаев)")
raise SystemExit(1 if bad else 0)
