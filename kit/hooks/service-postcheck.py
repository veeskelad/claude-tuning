#!/usr/bin/env python3
"""PostToolUse для Bash: поднялся ли сервис после перезапуска.

Перед командой safety-guard.sh пропускает перезапуск обычного сервиса без вопроса, а вход на хост, базы, кластер
и Docker оставляет с вопросом. После команды этот хук для каждого `systemctl restart|start|try-restart|
reload-or-restart|enable --now <юнит>` (в том числе после ssh и sudo) спрашивает `systemctl is-active` на том же
хосте, ждёт до 15 с, пока юнит в activating, и пишет агенту итог. Не active — агент получает указание смотреть
журнал и вернуть прежнее состояние. Ничего не меняет, только читает. Сбой самого хука молчит: работа не встаёт.
"""
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import time

VERBS = {"restart", "start", "try-restart", "reload-or-restart", "try-reload-or-restart"}
UNIT = re.compile(r"^[A-Za-z0-9@._:-]+$")


def load_walk():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "own-rm.py")
    spec = importlib.util.spec_from_file_location("own_rm", p)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def targets(cmd, m):
    out = []
    for words, ctx in m.walk(cmd):
        if os.path.basename(words[0]) != "systemctl":
            continue
        args = [w for w in words[1:] if not w.startswith("-")]
        flags = [w for w in words[1:] if w.startswith("-")]
        if not args:
            continue
        verb, units = args[0], args[1:]
        if verb == "enable" and "--now" in flags or verb in VERBS:
            for u in units:
                if UNIT.match(u) and ctx["container"] is None:
                    out.append((ctx["host"], tuple(ctx["ssh"]), u, "--user" in flags))
    return out


def is_active(host, ssh, unit, user, left=10):
    q = "systemctl " + ("--user " if user else "") + "is-active " + shlex.quote(unit)
    argv = (["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"] + list(ssh) + [host, q]) if host else ["sh", "-c", q]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=max(1, min(10, left)))
    except subprocess.TimeoutExpired:
        return "нет ответа"
    return (r.stdout.strip().splitlines() or ["нет ответа"])[-1]


def main():
    data = json.loads(sys.stdin.read() or "{}")
    if data.get("tool_name") != "Bash":
        return
    cmd = (data.get("tool_input") or {}).get("command") or ""
    if "systemctl" not in cmd:
        return
    m = load_walk()
    try:
        found = targets(cmd, m)
    except m.No:
        return
    if not found:
        return
    if not any(h for h, *_ in found) and not os.path.exists("/run/systemd/system"):
        return  # на этой машине нет systemd (Мак)
    notes, bad = [], False
    # Всё вместе не дольше 25 с: хук с таймаутом 30 с, убитый по таймауту, агенту ничего не скажет.
    start = time.time()
    left = lambda: 25 - (time.time() - start)
    for host, ssh, unit, user in found[:5]:
        if left() < 1:
            notes.append(f"{unit}: не успел проверить")
            bad = True
            continue
        state = is_active(host, ssh, unit, user, left())
        while state in ("activating", "reloading", "deactivating") and left() > 3 and time.time() - start < 15:
            time.sleep(2)
            state = is_active(host, ssh, unit, user, left())
        where = f"{unit} на {host}" if host else unit
        notes.append(f"{where}: {state}")
        bad = bad or state != "active"
    if bad:
        msg = ("⚠️ После перезапуска не всё поднялось: " + "; ".join(notes) +
               ". Посмотри journalctl -u <юнит> -n 50 и верни прежнее состояние: конфиг из бэкапа, прежняя версия, "
               "затем снова systemctl restart. Не вышло — это первым пунктом в ответе человеку.")
    else:
        msg = "✅ Сервис поднялся: " + "; ".join(notes) + "."
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": msg}}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
