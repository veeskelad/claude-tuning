#!/usr/bin/env python3
"""compact-context.py: номера задач, MR/PR и ссылки берутся из слов человека и агента, не из вывода инструментов.
Запуск: python3 tests/compact-context.test.py"""
import importlib.util
import json
import os
import sys
import tempfile

K = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("cc", f"{K}/kit/hooks/compact-context.py")
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)

lines = [
    {"type": "user", "message": {"content": "посмотри TASK-123 и https://gitlab.example.com/g/r/-/merge_requests/45, UTF-8 не трогай"}},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "PR owner/repo#7 и https://github.com/o/r/pull/9 готов, снова TASK-123"},
                                                  {"type": "tool_use", "name": "Edit", "input": {"file_path": "/x/a.py"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "content": "OTHER-999 https://github.com/o/r/pull/1"}]}},
]
with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as f:
    for d in lines:
        f.write(json.dumps(d, ensure_ascii=False, separators=(",", ":")) + "\n")
    f.flush()
    got = cc.references(f.name)
want = ["TASK-123", "https://github.com/o/r/pull/9", "owner/repo#7", "https://gitlab.example.com/g/r/-/merge_requests/45"]
if got != want:
    print("ПРОМАХ:", got, "ждали", want)
    sys.exit(1)
print("compact-context: ok")
