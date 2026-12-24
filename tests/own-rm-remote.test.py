#!/usr/bin/env python3
"""own-rm.py, проверка на сервере: stat не ответил (BSD stat без -c на macOS, нет прав) — вопрос, а не «файла нет».
Команда для сервера здесь запускается локальным sh. Запуск: python3 tests/own-rm-remote.test.py"""
import importlib.util
import os
import subprocess
import tempfile

K = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("own_rm", f"{K}/kit/hooks/own-rm.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ctx = {"host": None, "ssh": [], "container": None, "sudo": False}
d = tempfile.mkdtemp()
f = os.path.join(d, "data.txt")
open(f, "w").write("x")
bad = 0

try:  # нет файла: rm -f ничего не сделает, это не повод спрашивать
    m.check_remote(ctx, [(os.path.join(d, "missing.txt"), False)], 1, "", lambda *a: False)
except m.No as e:
    bad += 1
    print("FAIL missing file:", e)

gnu_stat = subprocess.run(["stat", "-c", "%W", f], capture_output=True).returncode == 0
try:
    m.check_remote(ctx, [(f, False)], 1, "", lambda *a: False)
    if not gnu_stat:
        bad += 1
        print("FAIL: stat без -c, а файл есть — ждали вопрос")
except m.No as e:
    if not gnu_stat and "stat не ответил" not in str(e):
        bad += 1
        print("FAIL wrong reason:", e)
os.remove(f)
os.rmdir(d)
print(f"own-rm-remote: {'ok' if not bad else f'провалов {bad}'}{'' if not gnu_stat else ' (GNU stat: проверка сбоя stat пропущена)'}")
raise SystemExit(1 if bad else 0)
