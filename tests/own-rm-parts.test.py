#!/usr/bin/env python3
"""own-rm.py: свой файл узнаётся, если прежняя команда назвала папку и имя по отдельности.

Повод: `scp a.timer srv:.config/systemd/user/` положил файл на сервер, а удалить его страж не дал: полного пути в
командах сессии не было. Настоящих файлов и сервера здесь нет: время создания тест подставляет сам.
Запуск: python3 tests/own-rm-parts.test.py [путь к own-rm.py], по умолчанию kit/hooks/own-rm.py."""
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
bad = 0


def verdict(prev, cmd, births):
    """prev — прежние команды сессии, births — что ответил бы stat: путь -> время создания (нет пути — нет файла)."""
    def fake_run(argv, **kw):
        inner = argv[-1]
        words = m.shlex.split(inner)
        if words[0] == "sudo":
            words = words[2:]
        paths = [w.replace("$HOME", "~") for w in words[4:]]
        out = "".join(f"@{births[p]}|regular file\n" if p in births else "@-\n" for p in paths)
        return m.subprocess.CompletedProcess(argv, 0, out, "")

    real_run, real_start = m.subprocess.run, m.session_start
    real_birth, real_exists, real_clean, real_link = m.birth_local, m.os.path.lexists, m.git_clean, m.os.path.islink
    f = tempfile.NamedTemporaryFile("w")  # исчезает сам при закрытии
    for i, c in enumerate(prev):
        f.write(json.dumps({"message": {"content": [
            {"type": "tool_use", "id": f"p{i}", "name": "Bash", "input": {"command": c}}]}}) + "\n")
    f.flush()
    local = {m.norm(k): v for k, v in births.items()}
    m.subprocess.run, m.session_start = fake_run, lambda d: START
    m.birth_local = lambda p: local.get(p, OLD)
    m.os.path.lexists, m.git_clean, m.os.path.islink = lambda p: p in local, lambda p: False, lambda p: False
    try:
        m.judge({"tool_input": {"command": cmd}, "tool_use_id": "now", "transcript_path": f.name})
        return "ok"
    except m.No:
        return "ask"
    finally:
        m.subprocess.run, m.session_start = real_run, real_start
        m.birth_local, m.os.path.lexists, m.git_clean, m.os.path.islink = real_birth, real_exists, real_clean, real_link
        f.close()


def check(want, prev, cmd, births, name):
    global bad
    got = verdict(prev, cmd, births)
    if got != want:
        bad += 1
        print(f"FAIL: {name}: ждали {want}, получили {got}")


SCP = "ssh srv 'mkdir -p ~/.config/systemd/user' && scp -q a.service a.timer srv:.config/systemd/user/"
T = "~/.config/systemd/user/a.timer"
S = "~/.config/systemd/user/a.service"

# Пропускает: своё, названное по частям.
check("ok", [SCP], f"ssh srv 'systemctl --user disable a.timer; rm -f {T} {S}'", {T: NEW, S: NEW}, "scp на сервер, цепочка")
check("ok", ["scp -q a.txt srv:projects/_misc/x/"], f"ssh srv rm -f /home/{USER}/projects/_misc/x/a.txt",
      {f"/home/{USER}/projects/_misc/x/a.txt": NEW}, "scp в папку от домашней")
check("ok", ["rsync -a out/a.txt me@srv:/srv/app/data/"], "ssh srv rm -f /srv/app/data/a.txt",
      {"/srv/app/data/a.txt": NEW}, "rsync с именем пользователя и полным путём папки")
check("ok", ["ssh srv 'cd ~/projects/_misc/x && cat > run.log'"], "ssh srv rm -f ~/projects/_misc/x/run.log",
      {"~/projects/_misc/x/run.log": NEW}, "cd и запись в файл на сервере")
check("ok", ["cd ~/work/case && echo 1 > out.txt"], "rm -f ~/work/case/out.txt", {"~/work/case/out.txt": NEW}, "cd и запись здесь")
check("ok", ["cd ~/work/case\npython3 - > out.txt"], "rm -f ~/work/case/out.txt", {"~/work/case/out.txt": NEW}, "команда в две строки")

# Спрашивает, как раньше.
check("ask", [SCP], f"ssh srv rm -f {T}", {T: OLD}, "файл старше сессии")
check("ask", [SCP], "ssh srv rm -f ~/.config/systemd/user/other.timer", {"~/.config/systemd/user/other.timer": NEW},
      "сосед в той же папке, которого сессия не называла")
check("ask", [SCP], "ssh srv rm -f ~/.config/systemd/user/my-a.timer", {"~/.config/systemd/user/my-a.timer": NEW},
      "имя длиннее скопированного")
check("ask", [SCP], "ssh other rm -f " + T, {T: NEW}, "другой сервер")
check("ask", [SCP], "ssh srv rm -f /etc/systemd/system/a.timer", {"/etc/systemd/system/a.timer": NEW}, "другая папка")
check("ask", ["ls ~/work/case 2>/dev/null; cat out.txt 2>&1"], "rm -f ~/work/case/out.txt", {"~/work/case/out.txt": NEW},
      "только читала, не писала")
check("ask", ["cd ~/work/case && ls > /tmp/l", "cat out.txt"], "rm -f ~/work/case/out.txt", {"~/work/case/out.txt": NEW},
      "папка и имя в разных командах")
check("ask", [SCP], "ssh srv 'rm -f ~/.config/systemd/user/*.timer'", {T: NEW}, "маска")
check("ask", ["scp k srv:.ssh/"], "ssh srv rm -f ~/.ssh/k", {"~/.ssh/k": NEW}, "служебная папка .ssh")
check("ask", ["cp a.conf /etc/netplan/"], "sudo rm -f /etc/netplan/a.conf", {"/etc/netplan/a.conf": NEW}, "служебная папка netplan")

print("own-rm-parts:", "ok" if not bad else f"провалов {bad}")
raise SystemExit(1 if bad else 0)
