#!/usr/bin/env python3
"""Чему агент научился за N дней: новые правила и рефлексы (tuning-log), сработавшие проверки Stop-хука done-gate.

  learned.py [--days 1] [--brief]

Показывает сделанное, а не сигналы: раздел «Чему научился» утренней сводки (daily_digest.py), строка при старте
сессии и недельная строка отчёта. Проверки — из журнала done-gate этой машины и копий других машин
(~/.claude/done-gate/log-<машина>.jsonl, если ~/.claude синкается). Формат журнала — строка JSON на ход:
{"ts": "2026-01-31T10:00:00", "blocked": ["<вид>:<что>:…"]}; вид — wait, failed, review, push, claim или свой.
Нет Stop-проверок с журналом — в отчёте только правила.
"""
import argparse, json, re, sys, time
from datetime import datetime, timedelta
from pathlib import Path

HOME = Path.home()
TUNING_LOG = HOME / ".claude/tuning-log.md"
GATE_LOG = HOME / ".local/state/done-gate/log.jsonl"
GATE_SHARED = HOME / ".claude/done-gate"
DATE = re.compile(r"^\s*-?\s*\**\s*(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})")


def rules(since):
    out = []
    if not TUNING_LOG.exists():
        return out
    lines = TUNING_LOG.read_text(encoding="utf-8").splitlines()
    for n, line in enumerate(lines):
        m = DATE.match(line)
        if not m:
            continue
        d = m.group(1)
        try:
            day = datetime.strptime(d, "%Y-%m-%d") if "-" in d else datetime.strptime(d, "%d.%m.%Y")
        except ValueError:
            continue
        if day.date() >= since.date():
            text = line[m.end():]
            text = re.sub(r"^\s*(№\s*\d+)?\s*\**\s*(\d{1,2}:\d{2}\s*(МСК)?)?\s*[·:—-]?\s*", "", text).strip()
            tail = lines[n + 1:n + 6]
            nxt = next((i for i, x in enumerate(tail) if DATE.match(x)), len(tail))
            reflex = any(x.strip().startswith("- Проверка:") for x in tail[:nxt])
            out.append(("рефлекс: " if reflex else "правило: ") + text[:200])
    return out


LABELS = {"wait": "отчёт до конца CI/ревью", "failed": "красный CI", "review": "замечания ревью",
          "review-ready": "«можно мержить» при замечаниях", "push": "push не дошёл",
          "claim": "в ответе MR не в том состоянии"}


def gate_lines():
    """Журнал этой машины и копии других: своя копия в общей папке совпадает с локальным журналом."""
    import platform, socket
    me = "mac" if platform.system() == "Darwin" else socket.gethostname().split(".")[0]
    files = [GATE_LOG] + [p for p in sorted(GATE_SHARED.glob("log-*.jsonl")) if p.stem != f"log-{me}"]
    for p in files:
        try:
            yield from p.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue


def caught(since):
    """Сработавшие блоки done-gate: ключ → сколько раз."""
    res = {}
    for line in gate_lines():
        try:
            e = json.loads(line)
            t = datetime.strptime(e["ts"][:19], "%Y-%m-%dT%H:%M:%S")
        except (ValueError, KeyError):
            continue
        if t < since or e.get("false_positive"):
            continue
        for k in set(e.get("blocked", [])):
            kind, _, rest = k.partition(":")
            ref = rest.split(":")[0] if kind != "push" else rest.split(":")[1] if ":" in rest else rest
            label = LABELS.get(kind, kind)
            res[f"{label}: {ref}"] = res.get(f"{label}: {ref}", 0) + 1
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=1)
    ap.add_argument("--brief", action="store_true")
    a = ap.parse_args()
    since = datetime.now() - timedelta(days=a.days)
    r, c = rules(since), caught(since)
    if a.brief:
        parts = []
        if r:
            rf = sum(x.startswith("рефлекс") for x in r)
            parts.append(f"правил {len(r) - rf}" + (f", рефлексов {rf}" if rf else ""))
        if c:
            parts.append(f"проверки останавливали ход {sum(c.values())}×")
        if parts:
            print("🧠 научился: " + ", ".join(parts))
        return 0
    if not r and not c:
        return 0
    print(f"## 🧠 Чему научился ({'сутки' if a.days <= 1.5 else f'{int(a.days)} дн.'})")
    for x in r[:7]:
        print(f"- {x}")
    for k, n in sorted(c.items(), key=lambda kv: -kv[1])[:7]:
        print(f"- проверка остановила ход ({n}×): {k}")
    if len(r) > 7:
        print(f"- … ещё правил: {len(r) - 7} — {TUNING_LOG}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
