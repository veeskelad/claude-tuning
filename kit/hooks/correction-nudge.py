#!/usr/bin/env python3
"""UserPromptSubmit: человек повторяет просьбу или поправляет — напомнить записать правило сразу (скилл self-tune).

Без модели, по словам. Срабатывает на «опять», «я же просил», «сколько можно», «запомни», «в следующий раз»,
«всегда делай», «никогда не»… Подсказка уходит модели, а не человеку. Молчит в claude -p (задачи по расписанию,
автосводка) и на служебных сообщениях. Выключить: CLAUDE_TUNING_NUDGE=0.

Повтор («опять», «я же просил»…), а в памяти проекта уже есть feedback-правило на эту тему (основы слов сообщения
совпали с именем и description записи): подсказка вместо «запиши правило» зовёт сделать проверку — текст не сработал.
Если в записи уже есть строка «проверяется:», подсказка зовёт чинить или расширять ту проверку.
"""
import json, os, re, sys

REPEAT = (r"\bопять\b|я же (просил|говорил|писал|сказал)|сколько (раз|можно)|мы же договаривались"
          r"|\bты (снова|забыл|опять)|не первый раз|который раз"
          r"|(я|тебе) постоянно (говорю|прошу|пишу|напоминаю)|постоянно (тебе )?(говорю|напоминаю|прошу)"
          r"|(говорю|повторяю|прошу|пишу) (одно и то же|то же самое)|напоминаю тебе|тебе напоминаю"
          r"|(?<![а-яёa-z])я ж\b|почему (ты )?(опять )?не (проверил|проверяешь|посмотрел|смотришь|прочитал|читаешь"
          r"|дождался|ждёшь|ждешь|исправил|исправляешь)\b"
          r"|\bagain\b|i told you")
NUDGE = re.compile(
    r"(" + REPEAT + r"|\bзапомни|в следующий раз|каждый раз|\bперестань\b|\bхватит\b"
    r"|\bвсегда (делай|пиши|проверяй|ставь|используй|спрашивай|отвечай)|\bникогда не\b"
    r"|\bremember (to|that)\b|from now on|every time|stop doing)", re.I)
REPEAT_RE = re.compile(REPEAT, re.I)
SKIP = ("<", "[", "{", "This session is being continued", "Base directory for this skill", "Caveat:")

WORD = re.compile(r"[a-zа-яё0-9]{4,}", re.I)
STOPW = {"опять", "снова", "просил", "говорил", "сколько", "можно", "который", "почему", "этот", "чтобы", "всегда",
         "никогда", "делай", "запомни", "следующий", "каждый", "после", "перед", "если", "нужно", "надо", "есть",
         "ошибка", "сделай", "когда", "тебе", "постоянно", "одно", "сказал", "проверь", "again", "this", "that",
         "with", "from", "have"}
MIN_SCORE, MIN_SHARE = 3, 0.3


def stems(text):
    return {w.lower()[:6] for w in WORD.findall(text) if w.lower() not in STOPW}


def project_memory(cwd):
    """Папка памяти проекта: Claude Code называет её путём, где каждый символ вне [A-Za-z0-9] стал «-»."""
    base = os.path.expanduser("~/.claude/projects")
    d = cwd if isinstance(cwd, str) and cwd else os.getcwd()
    while d and d != "/":
        mem = os.path.join(base, re.sub(r"[^A-Za-z0-9]", "-", d), "memory")
        if os.path.isdir(mem):
            return mem
        d = os.path.dirname(d)
    return None


def known_rule(data, text):
    """Правило на эту тему уже есть в памяти проекта → (файл, описание, есть ли проверка). Без модели."""
    want = stems(text[:1500])
    mem = project_memory(data.get("cwd"))
    if len(want) < 2 or not mem:
        return None
    best = (0.0, None)
    for f in os.listdir(mem):
        if not f.endswith(".md") or f in ("MEMORY.md", "lessons-learned.md") or f.startswith(("INDEX", "ARCHIVE")):
            continue
        try:
            with open(os.path.join(mem, f), encoding="utf-8", errors="replace") as fh:
                head = fh.read(2000)
        except OSError:
            continue
        if "type: feedback" not in head:
            continue
        m = re.search(r"^description:\s*(.+)$", head, re.M)
        desc = m.group(1).strip().strip('"') if m else ""
        theirs = stems(f[:-3].replace("-", " ") + " " + desc)
        score = len(want & theirs)
        share = score / max(len(want), 1)  # доля слов сообщения, которые есть в правиле
        if score >= MIN_SCORE and share >= MIN_SHARE and score + share > best[0]:
            best = (score + share, (os.path.join(mem, f), desc, "проверяется:" in head.lower()))
    return best[1]


def build(data, text):
    """Текст подсказки или "" — общая часть для kit и личной версии хука."""
    m = NUDGE.search(text)
    if not m:
        return ""
    rule = None
    if REPEAT_RE.search(text):
        try:
            rule = known_rule(data, text)
        except Exception:
            rule = None  # поиск правила не должен съесть основную подсказку
    if rule and rule[2]:
        return (f"Похоже на повтор («{m.group(0)}»), а на эту тему уже есть правило с проверкой: {rule[0]}. "
                "Сначала сделай саму просьбу. Потом почини или расширь ту проверку, чтобы она ловила этот случай "
                "(лестница self-tune: повтор при живой проверке — проверка сломана или узка), с тестом. Текст не дописывай.")
    if rule:
        return (f"Похоже на повтор («{m.group(0)}»), а правило уже записано: {rule[0]} ({rule[1][:160]}). Сначала сделай "
                "саму просьбу. Текст не сработал: не дописывай файл ещё одним «Повтор», а сделай проверку (лестница "
                "self-tune, ступень «рефлекс»): Stop-проверка или страж PreToolUse с тестом; запись сожми до правила и "
                "строки «проверяется: …». Одной строкой скажи человеку, что сделал.")
    return (f"Похоже на повтор или поправку («{m.group(0)}»). Сначала сделай саму просьбу. Если это правило на будущее, "
            "в конце хода запиши одно правило по скиллу self-tune («Человек повторил просьбу» → сразу): туда, где оно "
            "сработает в следующий раз (скилл задачи, CLAUDE.md проекта или ~/.claude/CLAUDE.md), с копией файла и строкой "
            "в ~/.claude/tuning-log.md, и одной строкой скажи человеку, что и где записал. Разовая просьба — ничего не записывай.")


def main():
    if os.environ.get("CLAUDE_TUNING_NUDGE") == "0" or os.environ.get("CLAUDE_CODE_ENTRYPOINT", "").startswith("sdk"):
        return 0
    try:
        data = json.load(sys.stdin)
        prompt = data.get("prompt", "")
    except (ValueError, AttributeError):
        return 0
    if not isinstance(prompt, str):
        return 0
    text = prompt.strip()
    if not text or text.startswith(SKIP) or len(text) > 4000:
        return 0
    ctx = build(data, text)
    if ctx:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": ctx}},
                         ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        sys.exit(0)  # подсказка не должна мешать сообщению дойти
