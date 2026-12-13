#!/usr/bin/env python3
"""Замер расхода Claude Code по транскриптам: где уходят лимиты.

    python3 measure.py [--days 7] [--out metrics.json]

Что считает (только чтение ~/.claude/projects/**/*.jsonl):
  * API-эквивалент в $ по официальным ценам (cache read / write / output), общий dedupe по message.id;
  * доли по корзинам контекста (<100k, 100-200k, 200-400k, 400k+) и верхнюю границу экономии от потолка;
  * перечитывание стартового префикса (первый контекст сессии × число вызовов);
  * пересборки кэша после паузы >1 ч и кто разбудил сессию (человек, task-notification, событие подсессии);
  * длинные сессии (≥500 вызовов), долю субагентов;
  * вызовы MCP по серверам и проектам; браузеры (ego-browser, встроенный, claude-in-chrome);
  * вывод SessionStart-хуков (сколько раз и сколько символов);
  * бюджет инструкций: CLAUDE.md, rules, MEMORY.md в символах.
Цены: platform.claude.com/docs/en/about-claude/pricing (13.12.2026). Это API-эквивалент, а не счётчик лимита
подписки: долю в лимите даёт /usage. Калибровка: $ за неделю разделить на % недельного лимита из /usage.
Разбор, что делать с каждой строкой вывода, — references/limits.md набора claude-tuning.
"""
import argparse, collections, glob, json, os, re, statistics, time
from datetime import datetime, timezone

H = os.path.expanduser("~")
PRICES = {  # $/MTok: input, 5m write, 1h write, cache read, output
    "opus": (4, 5, 8, .2, 20), "sonnet": (2, 2.5, 4, .1, 10),
    "haiku": (.1, .125, .2, .01, .5), "fable": (8, 10, 16, .2, 40),
}
INSTR = ["~/.claude/CLAUDE.md", "~/.claude/rules/*.md", "~/.claude/projects/*/memory/MEMORY.md"] + [
    p for p in os.environ.get("LIMITS_EXTRA_INSTR", "").split(":") if p]  # CLAUDE.md проектов: LIMITS_EXTRA_INSTR=a/CLAUDE.md:b/CLAUDE.md
HOOK_KEYS = ["i-have-adhd", "handoff.py", "open-tasks", "repo-freshness", "worktree-cleanup",
             "daily_digest", "rebuild.py", "compact-context", "pull-main"]


def price(model):
    for k, v in PRICES.items():
        if k in model:
            return v
    return PRICES["opus"]


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def trigger(text):
    if "<side-sessions-event>" in text or "side-session" in text[:300]:
        return "side-session"
    if "<task-notification>" in text:
        return "task-notification"
    if "SCHEDULED" in text[:120]:
        return "scheduled"
    return "human"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=7)
    ap.add_argument("--out")
    a = ap.parse_args()
    now = time.time()
    t0 = datetime.fromtimestamp(now - a.days * 86400, timezone.utc).isoformat()[:19]
    root = os.path.join(H, ".claude/projects")
    files = [f for f in glob.glob(root + "/**/*.jsonl", recursive=True) if os.path.getmtime(f) > now - (a.days + 1) * 86400]

    seen = set()
    cost = collections.Counter(); bins = collections.Counter(); cap = collections.Counter()
    per = collections.Counter(); calls = collections.Counter(); sub = 0.0; prefix = 0.0
    rebuild = collections.Counter(); rebuild_n = collections.Counter(); firsts = []
    mcp = collections.defaultdict(collections.Counter)
    browsers = collections.defaultdict(collections.Counter)
    hooks = collections.defaultdict(lambda: [0, 0])
    bash_calls = 0; secret_notes = 0

    for f in files:
        rel = os.path.relpath(f, root)
        proj = rel.split("/")[0]
        sess_key = rel.split("/subagents")[0]
        is_sub = "/subagents/" in rel
        projtag = proj
        prev = None; first = None; last_trig = "human"; tu = {}
        for line in open(f, errors="ignore"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            t = d.get("type"); stamp = d.get("timestamp", "")
            if stamp and stamp < t0:
                if t == "assistant":
                    prev = stamp
                continue
            if t == "attachment":
                at = d.get("attachment", {})
                if at.get("type") == "hook_additional_context" and "Секреты в выводе скрыты" in line:
                    secret_notes += 1
                if "SessionStart" in str(at.get("hookName", "")) and at.get("type") == "hook_success":
                    cmd = at.get("command", "")
                    out = str(at.get("stdout") or at.get("content") or "")
                    for k in HOOK_KEYS:
                        if k in cmd:
                            hooks[k][0] += 1; hooks[k][1] += len(out)
                continue
            msg = d.get("message", {}) or {}
            content = msg.get("content")
            if t == "user":
                if isinstance(content, str) and not d.get("isMeta"):
                    last_trig = trigger(content)
                if isinstance(content, list):
                    for x in content:
                        if isinstance(x, dict) and x.get("type") == "tool_result" and x.get("tool_use_id") in tu:
                            fam = tu[x["tool_use_id"]]; c = x.get("content")
                            b = browsers[fam]
                            if x.get("is_error"):
                                b["errors"] += 1
                            if isinstance(c, str):
                                b["text_chars"] += len(c)
                            else:
                                for y in c or []:
                                    if isinstance(y, dict):
                                        b["images" if y.get("type") == "image" else "text_chars"] += 1 if y.get("type") == "image" else len(y.get("text", ""))
                continue
            if t != "assistant":
                continue
            for x in content or []:
                if not isinstance(x, dict) or x.get("type") != "tool_use":
                    continue
                n = x.get("name", ""); fam = None
                if n.startswith("mcp__"):
                    mcp[projtag][n.split("__")[1]] += 1
                if n.startswith("mcp__claude-in-chrome__"):
                    fam = "claude-in-chrome"
                elif n.startswith("mcp__Claude_Browser__"):
                    fam = "builtin-browser"
                elif n == "Bash":
                    bash_calls += 1
                    if "ego-browser" in (x.get("input") or {}).get("command", ""):
                        fam = "ego-browser"
                if fam:
                    tu[x.get("id")] = fam; browsers[fam]["calls"] += 1
            u = msg.get("usage"); model = msg.get("model", "")
            if not u or model == "<synthetic>" or msg.get("id") in seen:
                continue
            seen.add(msg.get("id"))
            pi, w5, w1, r, o = price(model)
            cc = u.get("cache_creation_input_tokens", 0) or 0
            cc1 = (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens", 0) or 0
            cr = u.get("cache_read_input_tokens", 0) or 0
            inp = u.get("input_tokens", 0) or 0; out = u.get("output_tokens", 0) or 0
            parts = {"input": inp * pi, "cache_write": (cc - cc1) * w5 + cc1 * w1, "cache_read": cr * r, "output": out * o}
            e = sum(parts.values()) / 1e6
            for k, v in parts.items():
                cost[k] += v / 1e6
            ctx = inp + cc + cr
            bins["<100k" if ctx < 1e5 else "100-200k" if ctx < 2e5 else "200-400k" if ctx < 4e5 else "400k+"] += e
            for c in (2e5, 3e5, 4e5):
                cap[int(c)] += max(0, ctx - c) * r / 1e6
            if first is None:
                first = ctx
                if not is_sub:
                    firsts.append(ctx)
            prefix += min(first, 125000) * r / 1e6
            if prev and cc >= 40000 and (ts(stamp) - ts(prev)).total_seconds() > 3600:
                rebuild[last_trig] += cc1 * w1 / 1e6 + (cc - cc1) * w5 / 1e6; rebuild_n[last_trig] += 1
            prev = stamp
            per[sess_key] += e; calls[sess_key] += 1
            if is_sub:
                sub += e
    total = sum(cost.values()) or 1
    long_s = [k for k in per if calls[k] >= 500]
    instr = {}
    for pat in INSTR:
        for p in glob.glob(os.path.expanduser(pat)):
            instr[p.replace(H, "~")] = os.path.getsize(p)
    res = {
        "window_days": a.days, "generated": datetime.now().isoformat(timespec="minutes"),
        "usd_equivalent_api_prices": round(total), "calls": len(seen),
        "share": {k: round(v / total, 3) for k, v in cost.items()},
        "context_bins_share": {k: round(v / total, 3) for k, v in bins.items()},
        "cap_saving_upper_bound": {str(k): round(v / total, 3) for k, v in cap.items()},
        "prefix_reread_share": round(prefix / total, 3),
        "first_context_median": statistics.median(firsts) if firsts else None,
        "idle_rebuild": {k: {"usd": round(v), "count": rebuild_n[k], "share": round(v / total, 3)} for k, v in rebuild.items()},
        "long_sessions": {"count": len(long_s), "share": round(sum(per[k] for k in long_s) / total, 3)},
        "subagents_share": round(sub / total, 3),
        "top_sessions": [{"session": k, "share": round(v / total, 3), "calls": calls[k]} for k, v in per.most_common(10)],
        "mcp_calls": {p: dict(c.most_common()) for p, c in mcp.items()},
        "browsers": {k: dict(v) for k, v in browsers.items()},
        "sessionstart_hooks": {k: {"runs": v[0], "avg_chars": v[1] // max(1, v[0])} for k, v in hooks.items()},
        "bash_calls": bash_calls, "secret_mask_notes": secret_notes,
        "instruction_files_bytes": instr,
    }
    s = json.dumps(res, ensure_ascii=False, indent=2)
    if a.out:
        open(a.out, "w").write(s)
    print(s)


if __name__ == "__main__":
    main()
