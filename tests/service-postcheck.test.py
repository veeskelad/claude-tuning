#!/usr/bin/env python3
"""service-postcheck.py: какие юниты хук проверит после команды. Сам is-active здесь не зовётся: нужен systemd.
Запуск: python3 tests/service-postcheck.test.py"""
import importlib.util
import os

K = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


pc = load("pc", f"{K}/kit/hooks/service-postcheck.py")
m = pc.load_walk()
CASES = [
    ("sudo systemctl restart nginx", [(None, (), "nginx", False)]),
    ("systemctl --user restart app.service", [(None, (), "app.service", True)]),
    ("ssh -o BatchMode=yes web1 sudo systemctl restart myapp worker@2",
     [("web1", ("-o", "BatchMode=yes"), "myapp", False), ("web1", ("-o", "BatchMode=yes"), "worker@2", False)]),
    ("sudo systemctl enable --now backup.timer", [(None, (), "backup.timer", False)]),
    ("systemctl enable backup.timer", []),
    ("systemctl status nginx", []),
    ("systemctl stop nginx", []),
    ("cd /srv/app && git pull && sudo systemctl restart app", [(None, (), "app", False)]),
    ("docker exec box systemctl restart nginx", []),
    ("echo 'systemctl restart nginx'", []),
]
bad = 0
for cmd, want in CASES:
    got = pc.targets(cmd, m)
    if got != want:
        bad += 1
        print(f"FAIL {cmd!r}: ждали {want}, получили {got}")
print(f"service-postcheck: ok={len(CASES) - bad} bad={bad}")
raise SystemExit(1 if bad else 0)
