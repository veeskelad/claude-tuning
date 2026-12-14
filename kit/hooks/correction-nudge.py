#!/usr/bin/env python3
"""UserPromptSubmit: человек повторяет просьбу или поправляет — напомнить записать правило сразу (скилл self-tune).

Без модели, по словам. Если правило на эту тему уже есть в памяти проекта (feedback-запись, совпадение основ
слов с именем и description), подсказка зовёт сделать проверку вместо ещё одной записи: текст не сработал. Срабатывает на «опять», «я же просил», «сколько можно», «запомни», «в следующий раз»,
«всегда делай», «никогда не»… Подсказка уходит модели, а не человеку. Молчит в claude -p (задачи по расписанию,
автосводка) и на служебных сообщениях. Выключить: CLAUDE_TUNING_NUDGE=0.
"""
import json, os, re, sys

NUDGE = re.compile(
    r"(\bопять\b|я же (просил|говорил|писал|сказал)|сколько (раз|можно)|\bзапомни|в следующий раз|каждый раз"
    r"|мы же договаривались|\bты (снова|забыл|опять)|\bперестань\b|\bхватит\b|не первый раз|который раз"
    r"|\bвсегда (делай|пиши|проверяй|ставь|используй|спрашивай|отвечай)|\bникогда не\b"
    r"|\bпостоянно\b|одно и то же|напоминаю|я ж\b|почему (ты )?(опять )?не (провер|посмотр|смотр|прочит|дожд|жд[её]шь|исправ)"
    r"|почему не (проверил|посмотрел)"
    r"|\bagain\b|i told you|\bremember (to|that)\b|from now on|every time|stop doing)", re.I)
SKIP = ("<", "[", "{", "This session is being continued", "Base directory for this skill", "Caveat:")


WORD = re.compile(r"[a-zа-яё0-9]{4,}", re.I)
STOPW = {"опять", "снова", "просил", "говорил", "сколько", "можно", "который", "раз", "почему", "этот", "чтобы",
         "всегда", "никогда", "делай", "запомни", "следующий", "каждый", "again", "this", "that"}


def stems(text):
    return {w.lower()[:6] for w in WORD.findall(text) if w.lower() not in STOPW}


def known_rule(data, text):
    """Правило на эту тему уже есть в памяти проекта → (файл, описание). Без модели, по основам слов."""
    cwd = data.get("cwd") or os.getcwd()
    base = os.path.expanduser("~/.claude/projects")
    want = stems(text)
    if len(want) < 2:
        return None
    best = (0, None, "")
    d = cwd
    while d and d != "/":
        mem = os.path.join(base, d.replace("/", "-").replace(".", "-"), "memory")
        if os.path.isdir(mem):
            for f in os.listdir(mem):
                if not f.endswith(".md") or f in ("MEMORY.md", "lessons-learned.md") or f.startswith(("INDEX", "ARCHIVE")):
                    continue
                try:
                    head = open(os.path.join(mem, f), encoding="utf-8").read(1500)
                except OSError:
                    continue
                if "type: feedback" not in head:
                    continue
                desc = re.search(r"^description:\s*(.+)$", head, re.M)
                desc = desc.group(1).strip().strip('"') if desc else ""
                score = len(want & stems(f.replace("-", " ") + " " + desc))
                if score > best[0]:
                    best = (score, os.path.join(mem, f), desc)
            break
        d = os.path.dirname(d)
    return best[1:] if best[0] >= 3 else None


def main():
    if os.environ.get("CLAUDE_TUNING_NUDGE") == "0" or os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
        return 0
    try:
        data = json.load(sys.stdin)
        prompt = data.get("prompt", "")
    except (ValueError, AttributeError):
        return 0
    text = prompt.strip()
    if not text or text.startswith(SKIP) or len(text) > 4000:
        return 0
    m = NUDGE.search(text)
    if not m:
        return 0
    ctx = (f"Похоже на повтор или поправку («{m.group(0)}»). Сначала сделай саму просьбу. Если это правило на будущее, "
           "в конце хода запиши одно правило по скиллу self-tune («Человек повторил просьбу» → сразу): туда, где оно "
           "сработает в следующий раз (скилл задачи, CLAUDE.md проекта или ~/.claude/CLAUDE.md), с копией файла и строкой "
           "в ~/.claude/tuning-log.md, и одной строкой скажи человеку, что и где записал. Разовая просьба — ничего не записывай.")
    rule = known_rule(data, text)
    if rule:
        ctx += (f"\nПохожее правило уже записано: {rule[0]} ({rule[1][:160]}). Раз человек повторяет, текст не сработал: "
                "не дописывай файл ещё одним «Повтор». Сделай проверку (лестница self-tune, шаг «рефлекс»): "
                "Stop-проверка или страж PreToolUse с тестом; запись в памяти сожми до правила и ссылки «проверяется: …».")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)  # подсказка не должна мешать сообщению дойти
