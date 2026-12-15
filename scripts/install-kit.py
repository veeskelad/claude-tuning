#!/usr/bin/env python3
"""Ставит базовый набор claude-tuning (kit/) в домашний каталог: скиллы, хуки, настройки, шаблоны.

По умолчанию — сухой прогон: печатает, что сделает. Ничего чужого не перезаписывает: скилл или хук
с тем же именем и другим содержимым остаётся как есть и попадает в отчёт «своя версия».

    python3 install-kit.py              # сухой прогон
    python3 install-kit.py --apply      # поставить
    python3 install-kit.py --check      # проверить установленное (хуки на месте, синтаксис, страж срабатывает)
    python3 install-kit.py --uninstall [--apply]   # убрать поставленное (только файлы, совпадающие с kit, и хуки kit)
    python3 install-kit.py --home DIR   # другой домашний каталог (проба в чистом окружении)
    python3 install-kit.py --extra DIR  # плюс свой модуль той же формы (skills/, hooks/, bin/, rules/, output-styles/, settings.snippet.json)
    python3 install-kit.py --with code,servers   # плюс направления из kit/tracks/ (code, servers, content)

Свой модуль — место для личного (свои серверы, пути, хуки): публичный kit остаётся общим, личное
подключается поверх и в kit не попадает. --extra можно повторять.
"""
import argparse, filecmp, hashlib, json, os, pwd, shutil, subprocess, sys, time

KIT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "kit")
VENDOR = {  # скиллы из чужих репозиториев: ставятся их установщиком, не копией
    "find-skills": "npx skills add vercel-labs/skills --skill find-skills -g",
    "skill-creator": "npx skills add anthropics/skills --skill skill-creator -g",
}

p = argparse.ArgumentParser()
p.add_argument("--apply", action="store_true")
p.add_argument("--check", action="store_true")
p.add_argument("--uninstall", action="store_true")
p.add_argument("--auto", action="store_true", help="тихое автообновление: только то, что уже стоит и не правилось человеком; новое и настройки ждут «да»")
p.add_argument("--auto-update", choices=["on", "off"], help="включить или выключить автообновление набора (проверяет и обновляет хук tuning-update-check.sh)")
p.add_argument("--home", default=os.path.expanduser("~"))
p.add_argument("--extra", action="append", default=[], metavar="DIR")
p.add_argument("--with", dest="bonus", default="", metavar="СФЕРЫ", help="направления через запятую: " + ", ".join(sorted(os.listdir(os.path.join(KIT, "tracks")))) if os.path.isdir(os.path.join(KIT, "tracks")) else "")
a = p.parse_args()
H = os.path.abspath(a.home)
# Настоящий дом пользователя, а не $HOME: в пробном каталоге с HOME=<папка> задача launchd иначе загрузилась бы от имени человека.
REAL_HOME = os.path.realpath(H) == os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
DRY = not a.apply
STATE = f"{H}/.claude/claude-tuning.json"
PREV = json.load(open(STATE)) if os.path.exists(STATE) else {}   # пусто — первая установка
FIRST = not PREV
PREV_FILES = PREV.get("files", {})   # что и с какой суммой поставил набор в прошлый раз: по ней видно, правил ли файл человек
NEW_FILES = {}
AUTO = a.auto
if AUTO:
    DRY = False
BONUS = [b.strip() for b in a.bonus.split(",") if b.strip()]
for b in BONUS:
    if not os.path.isdir(f"{KIT}/tracks/{b}"):
        sys.exit(f"--with {b}: такого направления нет (есть: {', '.join(sorted(os.listdir(f'{KIT}/tracks')))})")
KITS = [KIT] + [f"{KIT}/tracks/{b}" for b in BONUS] + [os.path.abspath(os.path.expanduser(d)) for d in a.extra]
for d in KITS[1:]:
    if not os.path.isdir(d):
        sys.exit(f"--extra {d}: нет такой папки")
# Файлы модуля, которые кладутся как есть: подпапка модуля → куда в ~/.claude, исполняемый ли
FILES = [("hooks", ".claude/hooks", True), ("bin", ".claude/bin", True), ("rules", ".claude/rules", False), ("output-styles", ".claude/output-styles", False)]
log = []


def say(kind, text):
    log.append((kind, text))
    print(f"{kind:12} {text}")


# Скилл в kit лежит как SKILL.md.tmpl: иначе Claude, Codex и Orca, обходя ~/.agents/skills вглубь,
# видят копии kit рядом с установленными. При установке файл получает имя SKILL.md.
TMPL = "SKILL.md.tmpl"


def as_installed(rel):
    return "SKILL.md" if rel == TMPL else rel


def tree_files(d):
    """Файлы папки под установленными именами: {относительный путь: полный путь}."""
    out = {}
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x != "__pycache__"]
        for f in files:
            if f == ".DS_Store" or f.endswith(".pyc"):
                continue
            fp = os.path.join(root, f)
            out[as_installed(os.path.relpath(fp, d))] = fp
    return out


def same_tree(x, y):
    a, b = tree_files(x), tree_files(y)
    return a.keys() == b.keys() and all(filecmp.cmp(a[k], b[k], shallow=False) for k in a)


def digest(path):
    """Сумма файла или папки: по ней сравнивают «что стоит» с «что ставил набор»."""
    h = hashlib.sha256()
    if os.path.isdir(path):
        # порядок обхода прежний: суммы, записанные старым набором, должны совпасть
        for root, dirs, files in os.walk(path):
            dirs[:] = sorted(d for d in dirs if d != "__pycache__")
            names = {as_installed(os.path.relpath(os.path.join(root, f), path)): os.path.join(root, f)
                     for f in files if f != ".DS_Store" and not f.endswith(".pyc")}
            for rel in sorted(names, key=os.path.basename):
                h.update(rel.encode() + b"\0" + open(names[rel], "rb").read() + b"\0")
    else:
        h.update(open(path, "rb").read())
    return h.hexdigest()


def kit_repo():
    r = subprocess.run(["git", "-C", os.path.dirname(KIT), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return r.stdout.strip() if r.returncode == 0 else ""


def was_kit_version(src, real):
    """Файл, поставленный старым набором (до записи сумм), — не правка человека: его содержимое есть в истории git набора.
    Для папки: те же файлы, и каждый совпадает с какой-то прошлой версией. Без истории (архив, поверхностный клон) — нет."""
    repo = kit_repo()
    if not repo:
        return False
    def old_blobs(f):
        # git отдаёт путь без симлинков (на macOS /var → /private/var, ~/.claude/skills → ~/.agents/skills):
        # без realpath путь выходит за репозиторий, история пустая, и устаревший файл считается правкой человека
        rel = os.path.relpath(os.path.realpath(f), os.path.realpath(repo))
        # до переименования шаблон лежал как SKILL.md — его прошлые версии тоже набора
        paths = [rel, rel[: -len(".tmpl")]] if rel.endswith("/" + TMPL) else [rel]
        out = set()
        for p in paths:
            revs = subprocess.run(["git", "-C", repo, "log", "--format=%H", "--", p], capture_output=True, text=True).stdout.split()
            for rev in revs:
                r = subprocess.run(["git", "-C", repo, "show", f"{rev}:{p}"], capture_output=True)
                if r.returncode == 0:
                    out.add(hashlib.sha256(r.stdout).hexdigest())
        return out
    def one(f_src, f_real):
        return hashlib.sha256(open(f_real, "rb").read()).hexdigest() in old_blobs(f_src)
    if not os.path.isdir(src):
        return os.path.isfile(real) and one(src, real)
    ra, rb = tree_files(src), tree_files(real)
    # у старой версии файлов могло быть меньше (новые добавлены позже), лишних своих быть не должно
    return rb.keys() <= ra.keys() and all(one(ra[f], rb[f]) for f in rb)


def put(src, dst, is_dir, is_exec):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if is_dir:
        if os.path.lexists(dst):
            shutil.rmtree(dst)
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns(".DS_Store", "__pycache__"))
        if os.path.exists(f"{dst}/{TMPL}"):
            os.replace(f"{dst}/{TMPL}", f"{dst}/SKILL.md")
    else:
        shutil.copy2(src, dst)
        if is_exec:
            os.chmod(dst, 0o755)


def place(src, dst, is_dir, is_exec=True):
    rel = dst.replace(H, "~")
    if os.path.lexists(dst):
        real = os.path.realpath(dst)
        same = same_tree(src, real) if is_dir and os.path.isdir(real) else (not is_dir and os.path.isfile(real) and filecmp.cmp(src, real, shallow=False))
        if same:
            NEW_FILES[rel] = digest(src)
            say("есть", rel)
            return
        # Отличается. Если это ровно то, что набор ставил раньше (сумма совпала или файл есть в истории набора), человек его не правил:
        # файл просто устарел, обновляем. Иначе это его правка — остаётся и попадает в отчёт «своя версия».
        untouched = os.path.exists(real) and (PREV_FILES.get(rel) == digest(real) if rel in PREV_FILES else was_kit_version(src, real))
        if untouched:
            say("обновлю" if DRY else "обновлено", rel)
            if not DRY:
                put(src, dst, is_dir, is_exec)
            NEW_FILES[rel] = digest(src)
            return
        say("своя версия", rel + f"  (сравнить: diff -r {src} {rel})")
        return
    if AUTO:
        say("ждёт «да»", f"{rel} — новое в наборе, поставлю по «обнови набор»")
        return
    say("поставлю" if DRY else "поставлено", rel)
    if DRY:
        return
    put(src, dst, is_dir, is_exec)
    NEW_FILES[rel] = digest(src)


def link(target, path):
    if os.path.lexists(path):
        return
    say("ссылка" if not DRY else "свяжу", f"{path.replace(H, '~')} → {target}")
    if not DRY:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        os.symlink(target, path)


def ls(kit, sub):
    d = f"{kit}/{sub}"
    # Кэш Python и мусор Finder — не часть набора: после запуска скрипта из kit/bin появляется __pycache__.
    return sorted(f for f in os.listdir(d) if f not in (".DS_Store", "__pycache__") and not f.endswith(".pyc")) if os.path.isdir(d) else []


def install():
    store = f"{H}/.agents/skills"
    cs = f"{H}/.claude/skills"
    for kit in KITS:
        if kit != KIT:
            print(f"\n— {'направление ' + os.path.basename(kit) if kit.startswith(KIT + '/tracks/') else 'модуль ' + kit.replace(H, '~')}")
        for name in ls(kit, "skills"):
            place(f"{kit}/skills/{name}", f"{store}/{name}", True)
        # Точки доступа: ~/.claude/skills целиком ссылкой на склад, иначе — по скиллу.
        if not os.path.lexists(cs):
            link("../.agents/skills", cs)
        elif not os.path.islink(cs):
            for name in ls(kit, "skills"):
                link(f"../../.agents/skills/{name}", f"{cs}/{name}")
        if os.path.isdir(f"{H}/.codex"):
            for name in ls(kit, "skills"):
                link(f"../../.agents/skills/{name}", f"{H}/.codex/skills/{name}")
        for sub, to, is_exec in FILES:
            for name in ls(kit, sub):
                place(f"{kit}/{sub}/{name}", f"{H}/{to}/{name}", False, is_exec)
        if os.path.exists(f"{kit}/settings.snippet.json") and not AUTO:
            merge_settings(kit)
        for name in ls(kit, "launchd"):
            install_agent(f"{kit}/launchd/{name}")
        # шаблоны направления autonomy: задание и расписание берёт из них claude-autonomy new / schedule
        if kit == f"{KIT}/tracks/autonomy":
            for name in ls(kit, "templates"):
                place(f"{kit}/templates/{name}", f"{H}/.claude/autonomy/templates/{name}", False, False)
    if os.path.isdir(f"{KIT}/statusline") and not AUTO:
        install_statusline()
    # белый список dippy: заготовка, только если своего файла нет
    if os.path.exists(f"{KIT}/dippy/config.example"):
        place(f"{KIT}/dippy/config.example", f"{H}/.dippy/config", False, False)
    if os.path.isdir(f"{KIT}/mods"):
        install_mods()
    if "codex" in BONUS and not AUTO:
        install_codex()
    print()
    vendor = dict(VENDOR)
    # сторонние скиллы модуля и направления — vendor.json рядом с его skills/
    for kit in KITS:
        if os.path.exists(f"{kit}/vendor.json"):
            vendor.update({k: v for k, v in json.load(open(f"{kit}/vendor.json")).items() if not k.startswith("_")})
    for name, cmd in vendor.items():
        if not os.path.exists(f"{store}/{name}") and not os.path.exists(f"{cs}/{name}"):
            say("вручную", f"{name}: {cmd}")
    # Хук dippy в settings.snippet.json без самой программы молча ничего не делает.
    if not shutil.which("dippy"):
        say("вручную", "dippy (по желанию): brew tap ldayton/dippy && brew install dippy — сам разрешает команды, которые только читают, и Claude реже спрашивает «можно?». Под именем dippy в pip лежит другой, чужой пакет: через pip/pipx не ставить")
    if os.path.exists(f"{H}/.claude/CLAUDE.md"):
        say("есть", "~/.claude/CLAUDE.md — переписать в карту по kit/claude-md.md (шаг 2 скилла), не копией")
    else:
        place(f"{KIT}/claude-md.md", f"{H}/.claude/CLAUDE.md", False)
    gh = f"{H}/.claude/global-handoff.md"
    if not os.path.exists(gh):
        say("поставлю" if DRY else "поставлено", "~/.claude/global-handoff.md (пустой каркас)")
        if not DRY:
            open(gh, "w").write("# Handoff\n\n## По проектам\n\n## Человеческий контекст\n")
    # Глобальный gitignore: core.excludesFile, если задан, иначе XDG-путь, который git читает по умолчанию.
    ignore = f"{H}/.config/git/ignore"
    if H == os.path.expanduser("~"):
        r = subprocess.run(["git", "config", "--global", "core.excludesFile"], capture_output=True, text=True)
        if r.stdout.strip():
            ignore = os.path.expanduser(r.stdout.strip())
    have = os.path.exists(ignore) and any(l.strip().rstrip("/").endswith(".tasks") for l in open(ignore))
    if not have:
        say("поставлю" if DRY else "поставлено", "~/.config/git/ignore: .tasks/ (чек-листы не попадают в коммиты)")
        if not DRY:
            os.makedirs(os.path.dirname(ignore), exist_ok=True)
            with open(ignore, "a") as f:
                f.write("\n.tasks/\n")


MODS_NAME = "claude-tuning-mods"
LABEL_PREFIX = "claude-tuning"
AGENTS_DIR = "Library/LaunchAgents"
STATUS_CMD = 'bash "$HOME/.claude/statusline.sh"'


def agent_path(template):
    name = os.path.basename(template).removesuffix(".plist.template")
    return f"{H}/{AGENTS_DIR}/{LABEL_PREFIX}.{name}.plist"


def install_agent(template):
    """Задача по расписанию на macOS: шаблон launchd с подставленным домом; на других системах — подсказка."""
    if not template.endswith(".plist.template"):
        return
    dst = agent_path(template)
    if sys.platform != "darwin":
        say("вручную", f"{os.path.basename(template)}: на этой системе нет launchd — расписание через cron, команда в шаблоне")
        return
    body = open(template).read().replace("__HOME__", H).replace("__LABEL_PREFIX__", LABEL_PREFIX)
    if os.path.exists(dst):
        say("есть" if open(dst).read() == body else "своя версия", dst.replace(H, "~"))
        return
    if AUTO:
        say("ждёт «да»", f"{dst.replace(H, '~')} — новая задача по расписанию, включает только человек")
        return
    say("поставлю" if DRY else "поставлено", dst.replace(H, "~"))
    if DRY:
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "w").write(body)
    # загружать только в настоящем доме: в пробном каталоге задача запустилась бы от имени человека
    if REAL_HOME:
        subprocess.run(["launchctl", "load", dst], capture_output=True)


def install_statusline():
    src = f"{KIT}/statusline/statusline.sh"
    if not os.path.exists(src):
        return
    place(src, f"{H}/.claude/statusline.sh", False)
    path = f"{H}/.claude/settings.json"
    cur = json.load(open(path)) if os.path.exists(path) else {}
    if "statusLine" in cur:
        say("есть", "statusLine в settings.json — своя, не трогаю")
        return
    say("поправлю" if DRY else "поправлено", "~/.claude/settings.json: statusLine (контекст и лимиты под полем ввода)")
    if DRY:
        return
    cur["statusLine"] = {"type": "command", "command": STATUS_CMD}
    json.dump(cur, open(path, "w"), ensure_ascii=False, indent=2)


def mod_names():
    return [x["name"] for x in json.load(open(f"{KIT}/mods/.claude-plugin/marketplace.json"))["plugins"]]


def install_mods():
    """Моды — локальный marketplace: два ключа в settings.json, без вызова claude.

    Набор склонирован в домашнюю папку (обычная установка) — marketplace смотрит прямо в kit/mods клона: обновил набор
    («обнови набор», git pull) — обновились и моды. Набор запущен из другого места (проба в пустом HOME) — копия в
    ~/.claude/mods, чтобы установка не зависела от папки, откуда её запустили."""
    if KIT.startswith(H + os.sep):
        dst = f"{KIT}/mods"
    else:
        dst = f"{H}/.claude/mods"
        place(f"{KIT}/mods", dst, True)
    path = f"{H}/.claude/settings.json"
    cur = json.load(open(path)) if os.path.exists(path) else {}
    new = json.loads(json.dumps(cur))
    # путь абсолютный: так требует источник directory (документация Claude Code, extraKnownMarketplaces)
    mk = new.setdefault("extraKnownMarketplaces", {})
    old_path = mk.get(MODS_NAME, {}).get("source", {}).get("path")
    if old_path and old_path != dst:
        # старая установка смотрит в другую папку (копия в ~/.claude/mods или прежний клон): переводим на нынешнюю
        say("перенесу" if DRY else "перенесено", f"моды: {old_path.replace(H, '~')} → {dst.replace(H, '~')}")
    if old_path != dst:
        mk[MODS_NAME] = {"source": {"source": "directory", "path": dst}}
    for name in mod_names():
        new.setdefault("enabledPlugins", {}).setdefault(f"{name}@{MODS_NAME}", True)
    if new == cur:
        say("есть", f"моды {', '.join(mod_names())} включены")
        return
    say("поправлю" if DRY else "поправлено", f"~/.claude/settings.json: моды {', '.join(mod_names())} (заработают в новом чате)")
    if DRY:
        return
    if os.path.exists(path):
        backup_settings(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(new, open(path, "w"), ensure_ascii=False, indent=2)


CODEX = f"{KIT}/tracks/codex"


def codex_groups():
    """Группы хуков из шаблона: событие → [(группа, набор её команд)]."""
    tpl = json.load(open(f"{CODEX}/codex-hooks/hooks.json.template"))
    return {ev: [(g, {hook_key(h) for h in g["hooks"]}) for g in gs] for ev, gs in tpl["hooks"].items()}


def install_codex():
    """Codex исполняет хуки Claude через мост claude-parity.

    hooks.json правится только дописыванием в конец списка события: Codex помнит доверие к хуку по его месту и
    содержимому, и перестановка сбросила бы доверие к чужим хукам."""
    print("\n— Codex")
    if not os.path.isdir(f"{H}/.codex"):
        say("вручную", "Codex не найден (~/.codex нет): поставить Codex и повторить установку с --with codex")
        return
    for name in ls(CODEX, "codex-hooks"):
        if name.endswith(".py"):
            place(f"{CODEX}/codex-hooks/{name}", f"{H}/.codex/hooks/claude-parity/{name}", False)
    path = f"{H}/.codex/hooks.json"
    if not os.path.exists(path):
        place(f"{CODEX}/codex-hooks/hooks.json.template", path, False, False)
    else:
        cur = json.load(open(path))
        added = 0
        for ev, groups in codex_groups().items():
            have = [{hook_key(h) for h in g.get("hooks", [])} for g in cur.setdefault("hooks", {}).get(ev, [])]
            for g, cmds in groups:
                if cmds not in have:
                    cur["hooks"].setdefault(ev, []).append(g)
                    added += 1
        if not added:
            say("есть", "~/.codex/hooks.json — хуки моста на месте")
        else:
            say("поправлю" if DRY else "поправлено", f"~/.codex/hooks.json: +{added} групп хуков в конец списков")
            if not DRY:
                bak = f"{path}.bak-{time.strftime('%Y%m%d')}"
                if not os.path.exists(bak):
                    shutil.copy2(path, bak)
                    say("бэкап", bak.replace(H, "~"))
                json.dump(cur, open(path, "w"), ensure_ascii=False, indent=2)
    place(f"{CODEX}/AGENTS.md.template", f"{H}/.codex/AGENTS.md", False, False)
    say("вручную", "в Codex открыть /hooks и доверить новые хуки claude-parity — без этого Codex их не запускает")


def uninstall_codex():
    for name in ls(CODEX, "codex-hooks"):
        dst = f"{H}/.codex/hooks/claude-parity/{name}"
        if name.endswith(".py") and os.path.exists(dst):
            if not filecmp.cmp(f"{CODEX}/codex-hooks/{name}", dst, shallow=False):
                say("оставлю", f"{dst.replace(H, '~')} — отличается от kit (своя версия)")
                continue
            say("уберу" if DRY else "убрано", dst.replace(H, "~"))
            if not DRY:
                os.remove(dst)
    path = f"{H}/.codex/hooks.json"
    if not os.path.exists(path):
        return
    cur = json.load(open(path))
    removed = 0
    for ev, groups in codex_groups().items():
        ours = [cmds for _, cmds in groups]
        entries = cur.get("hooks", {}).get(ev, [])
        keep = [g for g in entries if {hook_key(h) for h in g.get("hooks", [])} not in ours]
        removed += len(entries) - len(keep)
        if keep:
            cur["hooks"][ev] = keep
        elif ev in cur.get("hooks", {}):
            del cur["hooks"][ev]
    if removed:
        # state/claude-parity/ остаётся: там журнал моста и доверенные проекты
        say("уберу" if DRY else "убрано", f"~/.codex/hooks.json: {removed} групп хуков моста")
        if not DRY:
            json.dump(cur, open(path, "w"), ensure_ascii=False, indent=2)


def check_codex():
    bad = 0
    d = f"{H}/.codex/hooks/claude-parity"
    for name in ls(CODEX, "codex-hooks"):
        f = f"{d}/{name}"
        if not name.endswith(".py"):
            continue
        if not os.path.exists(f):
            say("НЕТ ФАЙЛА", f.replace(H, "~")); bad += 1
        elif subprocess.run([sys.executable, "-m", "py_compile", f]).returncode:
            say("СИНТАКСИС", f); bad += 1
    path = f"{H}/.codex/hooks.json"
    have = json.load(open(path)).get("hooks", {}) if os.path.exists(path) else {}
    for ev, groups in codex_groups().items():
        cur = [{hook_key(h) for h in g.get("hooks", [])} for g in have.get(ev, [])]
        for _, cmds in groups:
            if cmds not in cur:
                say("НЕТ ХУКА", f"~/.codex/hooks.json {ev}"); bad += 1
    guard = f"{d}/pre_tool_guard.py"
    if os.path.exists(guard):
        r = subprocess.run([sys.executable, guard], input=json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -rf tests/ patches/ plan/ ~/"}}),
                           capture_output=True, text=True, env={**os.environ, "HOME": H})
        ok = '"deny"' in r.stdout or r.returncode == 2
        say("страж codex" if ok else "СТРАЖ МОЛЧИТ", "rm -rf tests/ patches/ plan/ ~/ → " + ("deny" if ok else r.stdout.strip() or "пропущено")); bad += not ok
    return bad


def hook_key(h):
    """Команда хука; у хуков без команды (prompt, agent) — весь объект."""
    return h.get("command") or json.dumps(h, sort_keys=True, ensure_ascii=False)


def merge_settings(kit):
    path = f"{H}/.claude/settings.json"
    cur = json.load(open(path)) if os.path.exists(path) else {}
    snip = json.load(open(f"{kit}/settings.snippet.json"))
    new = json.loads(json.dumps(cur))
    # 3.9: окно сжатия задаёт autoCompactWindow (400k на моделях с окном 1M). Прежний процент набора (60) на окне 1M
    # сжимал на ~600k и держал контекст огромным на каждом вызове; чужое значение не трогаем.
    if new.get("env", {}).get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE") == "60":
        del new["env"]["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"]
    for k, v in snip.get("env", {}).items():
        new.setdefault("env", {}).setdefault(k, v)
    for k in ("worktree", "attribution", "autoCompactWindow"):
        if k in snip:
            new.setdefault(k, snip[k])
    # 3.9: страж Bash ходит по ssh (своё ли удаляется) и в gh (влит ли PR), 10 с ему мало. Хук, который не уложился в таймаут,
    # решения не возвращает, поэтому прежние 10 с набора поднимаем до значения из snippet; чужое не трогаем.
    for e in new.get("hooks", {}).get("PreToolUse", []):
        for h in e.get("hooks", []):
            if "safety-guard.sh" in h.get("command", "") and h.get("timeout") == 10:
                h["timeout"] = 60
    added = 0
    for ev, entries in snip.get("hooks", {}).items():
        have = {hook_key(h) for e in new.setdefault("hooks", {}).get(ev, []) for h in e.get("hooks", [])}
        have_files = " ".join(have)
        for e in entries:
            cmd = hook_key(e["hooks"][0])
            # обёртка (bypass-ask-to-deny.sh 'bash …/guard.sh') — своя по последнему скрипту, а не по обёртке:
            # иначе вторая обёрнутая запись считалась бы уже стоящей
            script = cmd.split('"$HOME/')[-1].split('"')[0] if '"$HOME/' in cmd else cmd[:60]
            if cmd in have or os.path.basename(script) in have_files:
                continue
            new["hooks"].setdefault(ev, []).append(e)
            added += 1
            say("хук", f"{ev} {e.get('matcher', '')}: {os.path.basename(script)}")
    if new == cur:
        say("есть", "~/.claude/settings.json — всё уже на месте")
        return
    if DRY:
        say("поправлю", f"~/.claude/settings.json (+{added} хуков, недостающие env/worktree/attribution)")
        return
    if os.path.exists(path):
        backup_settings(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(new, open(path, "w"), ensure_ascii=False, indent=2)
    say("поправлено", "~/.claude/settings.json")


def check():
    bad = 0
    for tool in ("jq", "git", "python3"):
        if not shutil.which(tool):
            say("НЕТ", f"{tool} — хуки без него молча не работают"); bad += 1
    path = f"{H}/.claude/settings.json"
    cur = json.load(open(path)) if os.path.exists(path) else {}
    for ev, entries in cur.get("hooks", {}).items():
        for e in entries:
            for h in e.get("hooks", []):
                cmd = h.get("command", "")
                if '"$HOME/' not in cmd:
                    continue
                f = H + "/" + cmd.split('"$HOME/')[1].split('"')[0]
                if not os.path.exists(f):
                    say("НЕТ ФАЙЛА", f"{ev}: {f.replace(H, '~')}"); bad += 1
                elif f.endswith(".sh") and subprocess.run(["bash", "-n", f]).returncode:
                    say("СИНТАКСИС", f); bad += 1
                elif f.endswith(".py") and subprocess.run([sys.executable, "-m", "py_compile", f]).returncode:
                    say("СИНТАКСИС", f); bad += 1
    for kit in KITS:
        for name in ls(kit, "skills"):
            if not os.path.exists(f"{H}/.agents/skills/{name}/SKILL.md") and not os.path.exists(f"{H}/.claude/skills/{name}/SKILL.md"):
                say("НЕТ СКИЛЛА", name); bad += 1
    guard = f"{H}/.claude/hooks/safety-guard.sh"
    if os.path.exists(guard):
        r = subprocess.run(["bash", guard], input=json.dumps({"tool_input": {"command": "rm -rf tests/ patches/ plan/ ~/"}}), capture_output=True, text=True)
        ok = '"deny"' in r.stdout
        say("страж" if ok else "СТРАЖ МОЛЧИТ", "rm -rf tests/ patches/ plan/ ~/ → " + ("deny" if ok else r.stdout.strip() or "пропущено")); bad += not ok
    if "codex" in BONUS and os.path.isdir(f"{H}/.codex"):
        bad += check_codex()
    print(f"\nПроверка: {'всё на месте' if not bad else f'проблем: {bad}'}")
    return bad


def backup_settings(path):
    recent = [f for f in os.listdir(os.path.dirname(path)) if f.startswith("settings.json.bak-")
              and time.time() - os.path.getmtime(os.path.join(os.path.dirname(path), f)) < 7 * 86400]
    if not recent:
        bak = f"{path}.bak-{time.strftime('%Y%m%d')}"
        shutil.copy2(path, bak)
        say("бэкап", bak.replace(H, "~"))


def uninstall():
    """Снимает только то, что совпадает с kit: свои правки и чужие файлы остаются."""
    def drop(src, dst, is_dir):
        if not os.path.lexists(dst):
            return
        real = os.path.realpath(dst)
        same = same_tree(src, real) if is_dir else filecmp.cmp(src, real, shallow=False)
        if not same:
            say("оставлю", f"{dst.replace(H, '~')} — отличается от kit (своя версия)")
            return
        say("уберу" if DRY else "убрано", dst.replace(H, "~"))
        if not DRY:
            shutil.rmtree(dst) if is_dir else os.remove(dst)
    kit_cmds = set()
    for kit in KITS:
        for name in ls(kit, "skills"):
            drop(f"{kit}/skills/{name}", f"{H}/.agents/skills/{name}", True)
            for d in (f"{H}/.claude/skills/{name}", f"{H}/.codex/skills/{name}"):
                if os.path.islink(d) and not os.path.exists(d):
                    say("уберу" if DRY else "убрано", f"{d.replace(H, '~')} (ссылка)")
                    if not DRY:
                        os.remove(d)
        for sub, to, _ in FILES:
            for name in ls(kit, sub):
                drop(f"{kit}/{sub}/{name}", f"{H}/{to}/{name}", False)
        if os.path.exists(f"{kit}/settings.snippet.json"):
            kit_cmds |= {hook_key(h) for es in json.load(open(f"{kit}/settings.snippet.json")).get("hooks", {}).values() for e in es for h in e["hooks"]}
    if os.path.isdir(f"{KIT}/mods"):
        drop(f"{KIT}/mods", f"{H}/.claude/mods", True)
    if os.path.exists(f"{KIT}/statusline/statusline.sh"):
        drop(f"{KIT}/statusline/statusline.sh", f"{H}/.claude/statusline.sh", False)
    if os.path.exists(f"{KIT}/dippy/config.example"):
        drop(f"{KIT}/dippy/config.example", f"{H}/.dippy/config", False)
    for kit in KITS:
        if kit == f"{KIT}/tracks/autonomy":
            for name in ls(kit, "templates"):
                drop(f"{kit}/templates/{name}", f"{H}/.claude/autonomy/templates/{name}", False)
        for name in ls(kit, "launchd"):
            dst = agent_path(f"{kit}/launchd/{name}")
            if not os.path.exists(dst):
                continue
            say("уберу" if DRY else "убрано", dst.replace(H, "~"))
            if not DRY:
                if REAL_HOME:
                    subprocess.run(["launchctl", "unload", dst], capture_output=True)
                os.remove(dst)
    if "codex" in BONUS:
        uninstall_codex()
    path = f"{H}/.claude/settings.json"
    if not os.path.exists(path):
        return
    cur = json.load(open(path))
    removed = 0
    # моды: ключи, которые поставил install_mods
    if cur.get("statusLine", {}).get("command") == STATUS_CMD:
        del cur["statusLine"]
        removed += 1
    if cur.get("extraKnownMarketplaces", {}).pop(MODS_NAME, None) is not None:
        removed += 1
        for name in mod_names():
            cur.get("enabledPlugins", {}).pop(f"{name}@{MODS_NAME}", None)
    for ev, entries in list(cur.get("hooks", {}).items()):
        keep = [e for e in entries if not any(hook_key(h) in kit_cmds for h in e.get("hooks", []))]
        removed += len(entries) - len(keep)
        if keep:
            cur["hooks"][ev] = keep
        else:
            del cur["hooks"][ev]
    if not removed:
        say("есть", "~/.claude/settings.json — хуков kit нет")
        return
    say("уберу" if DRY else "убрано", f"~/.claude/settings.json: {removed} хуков и моды kit (env, CLAUDE.md, handoff и чек-листы не трогаются)")
    if not DRY:
        backup_settings(path)
        json.dump(cur, open(path, "w"), ensure_ascii=False, indent=2)
    # Ссылка ~/.claude/skills → ../.agents/skills остаётся: в складе могут быть и другие скиллы.


if a.check:
    sys.exit(1 if check() else 0)
if a.uninstall:
    print(f"{'Сухой прогон удаления' if DRY else 'Удаление'} kit → {H}\n")
    uninstall()
    if DRY:
        print("\nНичего не изменено. Убрать: --uninstall --apply")
    sys.exit(0)
_ver_file = os.path.join(os.path.dirname(KIT), "VERSION")
_new_ver = open(_ver_file).read().strip() if os.path.exists(_ver_file) else ""
if a.auto_update:
    if FIRST:
        sys.exit("набор ещё не установлен: сначала --apply")
    PREV["auto_update"] = a.auto_update == "on"
    json.dump(PREV, open(STATE, "w"), ensure_ascii=False, indent=2)
    print(f"автообновление: {'включено' if PREV['auto_update'] else 'выключено'}")
    sys.exit(0)
_mode = "Первая установка" if FIRST else (f"Обновление {PREV.get('version') or '?'} → {_new_ver or '?'}" if PREV.get("version") != _new_ver else f"Повторный запуск ({_new_ver or '?'})")
print(f"{_mode}: {'сухой прогон' if DRY else ('автообновление' if AUTO else 'установка')} kit → {H}\n")
install()
# что и какой версии стоит: по этому файлу «обнови набор» ставит те же направления, а проверка обновлений сравнивает версию
if not DRY:
    ver = open(os.path.join(os.path.dirname(KIT), "VERSION")).read().strip() if os.path.exists(os.path.join(os.path.dirname(KIT), "VERSION")) else ""
    os.makedirs(f"{H}/.claude", exist_ok=True)
    now = time.strftime("%Y-%m-%d %H:%M")
    # в автообновлении направления берём из прошлой установки: --with там передаёт хук, но на всякий случай не теряем
    tracks = BONUS or PREV.get("tracks", [])
    # файлы, которых набор больше не касается (свои версии, снятые), в карте сумм не нужны; новые и обновлённые — записаны
    files = {k: v for k, v in {**PREV_FILES, **NEW_FILES}.items() if k in NEW_FILES or k in PREV_FILES}
    state = {**PREV, "version": ver, "tracks": tracks, "kit": os.path.dirname(KIT),
             "first_installed_at": PREV.get("first_installed_at") or PREV.get("installed_at") or now,
             "installed_at": now, "files": files}
    if PREV.get("version") and PREV.get("version") != ver:
        state["previous_version"] = PREV["version"]
    json.dump(state, open(STATE, "w"), ensure_ascii=False, indent=2)
    say("записано", f"~/.claude/claude-tuning.json: версия {ver or '?'}, направления: {', '.join(BONUS) or 'только основа'}")
if DRY:
    print("\nНичего не изменено. Поставить: --apply")
