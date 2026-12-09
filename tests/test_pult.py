#!/usr/bin/env python3
"""Pult tests without Telegram or Claude: a fake Bot API, a real socket and the real hook.

  ~/.local/share/pult/venv/bin/python tests/test_pult.py
"""
import asyncio
import atexit
import base64
import contextlib
import gc
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.parse
import warnings
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent / "src"
TMP = Path(tempfile.mkdtemp(prefix="pult-test-"))
atexit.register(shutil.rmtree, TMP, True)        # test_web, test_relay and the stand import this: theirs goes too
os.environ.update(PULT_HOME=str(TMP), PULT_SOCK=str(TMP / "s.sock"), PULT_ENV=str(TMP / "env"),
                  PULT_PROJECTS=str(TMP / "projects"))
sys.path.insert(0, str(HERE))

import httpx  # noqa: E402

import pult_api  # noqa: E402
import pult_attn as A  # noqa: E402
import pult_changes as CH  # noqa: E402
import pult_codex as CX  # noqa: E402
import pult_comfy as C  # noqa: E402
import pult_vendors as V  # noqa: E402
import pult_brief as B  # noqa: E402
import pult_driven  # noqa: E402
import pult_hook  # noqa: E402
import pult_index as IX  # noqa: E402
import pult_i18n as I  # noqa: E402
import pult_load as L  # noqa: E402
import pult_new as N  # noqa: E402
import pult_files as F  # noqa: E402
import pult_os  # noqa: E402
import pult_parts  # noqa: E402
import pult_render as R  # noqa: E402
import pult_review as RV  # noqa: E402
import pult_stt as STT  # noqa: E402
import pult_tags as G  # noqa: E402
import pult_tg  # noqa: E402
import pult_web as PW  # noqa: E402
import pult_update as U  # noqa: E402
import pultd  # noqa: E402
# The checks run at any hour, on computers in any time zone: no quiet hours and no day's summary unless a check asks for
# them — a call "with sound" would be silent on a runner whose clock says night (review 2026-11-11, block 2)
pultd.PREFS.update(quiet=None, digest=None)
# The gateway beside ComfyUI is looked for at the local model's host, port 8190 — here that is the owner's own tunnel to
# his server. The checks never reach it: the port is one nothing listens on, and a check that wants a gateway patches
# pult_comfy's calls (stage M, step 6.7)
C.GATE_PORT = (lambda s: (s.bind(("127.0.0.1", 0)), s.getsockname()[1], s.close())[1])(__import__("socket").socket())
sys.path.insert(1, str(Path(__file__).resolve().parent))
import fake_codex  # noqa: E402  (a stand-in for Codex's program: stage M)

# Pult's folder and the transcripts' are the tests' temporary ones: a module imported before the environment above
# would keep the owner's own, and tests delete files there (review 2026-10-27, Т8; the stand once wrote there)
for _p in (pultd.HOME, U.HOME, pultd.CLAUDE_PROJECTS):
    assert Path(_p).resolve().is_relative_to(TMP.resolve()), "not a temporary folder: %s" % _p

I.set_lang("ru")          # the original checks are in Russian; English ones — EnglishTest
CHAT, OWNER, SID = -100123, 42, "11111111-2222-3333-4444-555555555555"
PKEY = "-Users-x-proj"
TP = str(TMP / "projects" / PKEY / (SID + ".jsonl"))


class FakeTg:
    def __init__(self):
        self.calls = []
        self.next_id = 1000
        self.dead_threads = set()      # topics deleted in Telegram: sending there fails
        self.lost = 0                  # this many next sendMessage get a proxy's error page instead of Telegram's answer
        self.file_bytes = b"OggS" + b"\0" * 40      # what getFile + download hand out (a voice message)
        self.menu_button = {"type": "default"}       # the app button in the owner's chat

    def handler(self, req):
        if "/file/bot" in req.url.path:          # a download of the path getFile gave
            return httpx.Response(200, content=self.file_bytes)
        method = req.url.path.rsplit("/", 1)[-1]
        ctype = req.headers.get("content-type", "")
        data = {k: v[0] for k, v in urllib.parse.parse_qs(req.content.decode()).items()} \
            if ctype.startswith("application/x-www-form-urlencoded") else {}
        if ctype.startswith("multipart/form-data"):           # sendDocument: fields, and the file as _name / _bytes
            raw = req.content
            for m in re.finditer(rb'name="(\w+)"(?:; filename="([^"]*)")?[^\r\n]*\r\n(?:[^\r\n]+\r\n)*\r\n(.*?)\r\n--', raw, re.S):
                if m.group(2) is not None:
                    data["_name"], data["_bytes"] = m.group(2).decode(), m.group(3)
                else:
                    data[m.group(1).decode()] = m.group(3).decode()
        self.calls.append((method, data))
        self.next_id += 1
        if method == "sendMessage" and self.lost:
            self.lost -= 1
            return httpx.Response(502, text="<html>Bad Gateway</html>")
        if method == "sendMessage" and data.get("message_thread_id") in self.dead_threads:
            return httpx.Response(400, json={"ok": False, "error_code": 400,
                                             "description": "Bad Request: message thread not found"})
        if method == "createForumTopic":
            res = {"message_thread_id": 77, "name": data.get("name")}
        elif method == "getFile":
            res = {"file_id": data.get("file_id"), "file_path": "voice/file_7.oga", "file_size": len(self.file_bytes)}
        elif method in ("sendMessage", "sendDocument"):
            res = {"message_id": self.next_id}
        elif method == "getChatMenuButton":
            res = self.menu_button
        elif method == "setChatMenuButton":
            self.menu_button = json.loads(data["menu_button"]) if "menu_button" in data else {"type": "default"}
            res = True
        else:
            res = True
        return httpx.Response(200, json={"ok": True, "result": res})

    def of(self, method):
        return [d for m, d in self.calls if m == method]

    def buttons(self, prefix):
        out = []
        for m, d in self.calls:
            if m in ("sendMessage", "editMessageText") and "reply_markup" in d:
                for row in json.loads(d["reply_markup"]).get("inline_keyboard", []):
                    out += [b["callback_data"] for b in row if b.get("callback_data", "").startswith(prefix)]
        return out


# What runs without Python's UTF-8 mode in real use — the hook, the tab wrapper, a command under `pult run` — runs so
# here too, whatever the environment (CI turns it on for the rest): a system code page (cp1251) must not break them
def plain_env(**kw):
    env = dict(os.environ, **kw)
    env.pop("PYTHONUTF8", None)
    return env


# the hook runs on the base Python, as Pult installs it: a venv's python.exe on Windows is a launcher that starts the
# real one as its child, and the hook would see the launcher as its parent instead of the claude that started it
HOOK_PY = getattr(sys, "_base_executable", sys.executable) if os.name == "nt" else sys.executable


async def run_hook(ev, entry="claude-vscode", extra_env=None, wait=True):
    env = plain_env(CLAUDE_CODE_ENTRYPOINT=entry, **(extra_env or {}))
    env.pop("PULT_DRIVEN", None)
    p = await asyncio.create_subprocess_exec(HOOK_PY, str(HERE / "pult_hook.py"), env=env,
                                             stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    p.stdin.write(json.dumps(ev, ensure_ascii=False).encode())          # as Claude Code sends it: raw UTF-8
    p.stdin.close()
    if not wait:
        return p
    out = await p.stdout.read()
    await p.wait()
    return out.decode()


def tline(kind, text=None, ago=0.0, side=False, tool=False):
    content = [{"type": "tool_use", "name": "Read", "input": {}}] if tool else [{"type": "text", "text": text}]
    return json.dumps({"type": kind, "isSidechain": side, "message": {"role": kind, "content": content},
                       "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - ago))})


ECHO = ("import os, sys\nif os.name == 'nt':\n    import msvcrt\n    msvcrt.setmode(0, os.O_BINARY)\n"
        "    msvcrt.setmode(1, os.O_BINARY)\nsys.stdout.buffer.write(sys.stdin.buffer.read())\nsys.stdout.flush()\n"
        "sys.exit(3)\n")                     # a claude that echoes its input and exits with 3


def fake_claude(folder, script):
    """A stand-in for claude in folder that runs this Python script: on macOS and Linux a script with #!, on Windows
    an .exe made the way pult-tab.exe is (the wrapper starts claude without a shell, and Windows starts only .exe)."""
    folder.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        import pult_setup
        return pult_setup.make_exe(folder / "claude.exe", pult_setup.base_pythonw(), {"__main__.py": script})
    p = folder / "claude"
    p.write_text("#!%s\n%s" % (sys.executable, script), encoding="utf-8")
    p.chmod(0o755)
    return p


# a claude that speaks the SDK's stream: answers control requests, and on a prompt sends a tool result with a 1 MB
# picture (in the message and again in tool_use_result, as Claude Code does — a 2 MB line) and the turn's result
BIG_LINE = r'''import json, os, sys
if "-v" in sys.argv:
    print("2.1.301")
    sys.exit(0)
if os.name == "nt":
    import msvcrt
    msvcrt.setmode(0, os.O_BINARY)
    msvcrt.setmode(1, os.O_BINARY)
def out(m):
    sys.stdout.buffer.write(json.dumps(m).encode() + b"\n")
    sys.stdout.flush()
for line in sys.stdin.buffer:
    m = json.loads(line)
    if m.get("type") == "control_request":
        out({"type": "control_response", "response": {"subtype": "success", "request_id": m["request_id"], "response": {}}})
    elif m.get("type") == "user":
        pic = "A" * (1024 * 1024)
        out({"type": "user", "uuid": "u1", "session_id": "s", "parent_tool_use_id": None,
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": [
                 {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": pic}}]}]},
             "tool_use_result": {"type": "image", "file": {"base64": pic}}})
        out({"type": "result", "subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False,
             "num_turns": 1, "session_id": "s", "result": "ok"})
'''


def ev(name, **kw):
    return dict(hook_event_name=name, session_id=SID, transcript_path=TP, cwd="/Users/x/proj", **kw)


async def until(cond, timeout=5):
    t = time.monotonic()
    while not cond():
        if time.monotonic() - t > timeout:
            raise AssertionError("не дождался")
        await asyncio.sleep(0.02)


class RenderTest(unittest.TestCase):
    def test_md(self):
        h = R.md_to_html("# Итог\n**жирно** и `код` <тег>\n```py\nx = 1 < 2\n```\n[сайт](https://a.b) [файл](src/a.py)")
        self.assertIn("<b>Итог</b>", h)
        self.assertIn("<code>код</code>", h)
        self.assertIn("&lt;тег&gt;", h)
        self.assertIn("<pre>x = 1 &lt; 2</pre>", h)
        self.assertIn('<a href="https://a.b">сайт</a>', h)
        self.assertIn("файл (<code>src/a.py</code>)", h)

    def test_table(self):
        h = R.md_to_html("до\n| a | b |\n|---|---|\n| 1 | 2 |\nпосле")
        self.assertIn("<pre>| a | b |", h)
        self.assertIn("после", h)

    def test_split_keeps_code(self):
        md = "абзац\n\n```\n" + "\n".join("строка %d" % i for i in range(900)) + "\n```\n\nконец"
        chunks = R.split_md(md)
        self.assertGreater(len(chunks), 2)
        for c in chunks:
            self.assertLessEqual(len(c), R.CHUNK)
            self.assertEqual(c.count("```") % 2, 0, c[:80])
        # a block in one line longer than a chunk: no character of it lost (the first went — review 2026-10-27, М6)
        line = "Z" + "x" * (R.CHUNK + 500) + "Q"
        chunks = R.split_md("```" + line + "```")
        self.assertGreater(len(chunks), 1)
        self.assertEqual("".join(c[len("```\n"):-len("\n```")] for c in chunks), line)

    def test_steps(self):
        self.assertEqual(R.tool_step("Read", {"file_path": "/Users/x/proj/a/b.md"}, "/Users/x/proj"), "📖 a/b.md")
        self.assertEqual(R.tool_step("Bash", {"command": "ls", "description": "Список"}), "⌘ Список")
        self.assertIsNone(R.tool_step("TodoWrite", {}))
        self.assertTrue(R.tool_step("Bash", {"command": "x"}, failed=True).startswith("⚠️"))
        self.assertTrue(R.tool_step("Read", {"file_path": "a"}, sub=True).startswith("↳"))
        # a step of an odd shape — the model wrote a call that doesn't fit the tool, Claude Code keeps it as written:
        # its name, never an error (it broke the session's screen in the app for good before 0.18.6)
        self.assertEqual(R.tool_step("AskUserQuestion", {"questions": [None, {"question": "Q?", "header": "H"}],
                                                         "answers": ["x"]}), "❓ H → …")
        for name, inp in (("AskUserQuestion", {"questions": "q"}), ("Bash", {"description": ["a"]}),
                          ("Read", {"file_path": ["a"]}), ("Bash", ["not", "a", "dict"]), (None, None)):
            self.assertIsInstance(R.tool_step(name, inp), str, (name, inp))
        # a Mac too busy to answer about its screen lock in 5 s: unknown, not an error in the middle of a turn's end
        with mock.patch.object(pult_os, "KIND", "mac"), mock.patch.object(pult_os.shutil, "which", lambda x: "/usr/sbin/ioreg"), \
                mock.patch.object(pult_os.subprocess, "run", mock.Mock(side_effect=subprocess.TimeoutExpired("ioreg", 5))):
            self.assertIsNone(pult_os.screen_locked())
        self.assertEqual(R.steps_word(1), "1 шаг")
        self.assertEqual(R.steps_word(3), "3 шага")
        self.assertEqual(R.steps_word(11), "11 шагов")
        self.assertEqual(R.steps_word(22), "22 шага")

    def test_human(self):
        self.assertEqual(R.human_dur(40), "40 сек")
        self.assertEqual(R.human_dur(360), "6 мин")
        self.assertEqual(R.human_dur(3600), "1 ч")
        self.assertEqual(R.human_dur(3900), "1 ч 5 мин")
        self.assertEqual(R.plain("## Итог\n- **жирно** и `код` [файл](src/a.py)\n```\nx\n```", 100),
                         "Итог жирно и код файл …")

    def test_folded(self):
        # a short reply stays as it is; a long one shows its first paragraphs, the rest folds into a quote that opens with
        # a tap — code and links stay inside (Telegram keeps them there: tests/probe_quote.py)
        self.assertEqual(R.folded_html("Готово: **27 тестов**"), "Готово: <b>27 тестов</b>")
        md = "## Итог\n\nВсе **27 тестов** зелёные.\n\n" + "\n\n".join("Пункт %d: `код %d` и [стенд](https://example.com)." % (i, i) for i in range(30))
        h = R.folded_html(md)
        lead, rest = h.split("\n<blockquote expandable>")
        self.assertIn("Все <b>27 тестов</b> зелёные.", lead)                   # a lone heading took the next paragraph
        self.assertTrue(rest.endswith("</blockquote>"))
        self.assertIn("<code>код 29</code>", rest)
        self.assertIn('<a href="https://example.com">стенд</a>', rest)
        self.assertNotIn("Пункт 29", lead)
        # one long paragraph cut where a mark is: the mark goes whole into the fold (review 2026-10-27, М15)
        para = "слово " * 50 + "**жирное посреди разреза**" + " слово" * 120
        lead, rest = R.folded_html(para).split("\n<blockquote expandable>")
        self.assertNotIn("*", lead + rest)
        self.assertIn("<b>жирное посреди разреза</b>", rest)
        # a code block keeps whole on either side
        h = R.folded_html("Сделал так:\n\n```\n" + "\n".join("строка %d" % i for i in range(80)) + "\n```")
        self.assertEqual(h.count("<pre>"), 1)
        self.assertEqual(h.count("</pre>"), 1)

    def test_permission_line(self):
        # a decided request in one line: the headline; a command without a description — its beginning
        self.assertEqual(R.permission_line("Bash", {"command": "git push", "description": "Отправить"}), "Выполнить команду: <b>«Отправить»</b>")
        self.assertEqual(R.permission_line("Bash", {"command": "git push"}), "Выполнить команду <code>git push</code>")
        self.assertNotIn("\n", R.permission_line("Edit", {"file_path": "/x/a.py", "old_string": "a", "new_string": "b\nc"}, "/x"))
        # a description in two lines: one line, its <b> closed (it was cut inside — review 2026-10-27, М5)
        self.assertEqual(R.permission_line("Bash", {"command": "make", "description": "Собрать\n  и проверить"}),
                         "Выполнить команду: <b>«Собрать и проверить»</b>")

    def test_always_says_what_it_allows(self):
        # "Always allow" applied Claude Code's suggestions blind — one command or the whole of Bash, for the task or for
        # good (review 2026-11-11, UX7). The shapes — tests/probe_always.py, Claude Code 2.1.322
        rules = lambda dest, *rs: {"type": "addRules", "destination": dest, "behavior": "allow",
                                   "rules": [{"toolName": t, "ruleContent": c} for t, c in rs]}
        both = [rules("localSettings", ("Bash", "make deploy-staging *"), ("Bash", "git commit *"))]
        self.assertEqual(R.always_facts(both), [("project", "cmd", ["make deploy-staging …", "git commit …"])])
        self.assertEqual(R.always_text(both), "«Всегда» разрешит: команды <code>make deploy-staging …</code>, "
                                              "<code>git commit …</code> — в этом проекте, насовсем")
        self.assertEqual(R.always_text([rules("localSettings", ("Bash", "npm test:*"))]),          # the older spelling
                         "«Всегда» разрешит: команду <code>npm test …</code> — в этом проекте, насовсем")
        self.assertIn("команду <code>ls -la</code> — во всех проектах, насовсем", R.always_text([rules("userSettings", ("Bash", "ls -la"))]))
        # a file: the mode for the task; one outside the folder — its folder too, once (macOS names /tmp twice)
        edit = [{"type": "setMode", "destination": "session", "mode": "acceptEdits"},
                {"type": "addDirectories", "destination": "session", "directories": ["/tmp/out", "/private/tmp/out"]}]
        self.assertEqual(R.always_text(edit), "«Всегда» разрешит: правку файлов без вопроса, доступ к папке <code>/tmp/out</code> — до конца задачи")
        read = [rules("session", ("Read", "//etc/**")), rules("session", ("Read", "//private/etc/**"))]
        self.assertEqual(R.always_text(read), "«Всегда» разрешит: чтение файлов в <code>/etc</code> — до конца задачи")
        self.assertIn("чтение файлов в <code>docs</code>", R.always_text([rules("session", ("Read", "//p/shop/docs/**"))], "/p/shop"))
        # two places — two phrases; a mode that allows everything says so
        mixed = R.always_text([rules("localSettings", ("Bash", "npm test *")), {"type": "setMode", "destination": "session", "mode": "bypassPermissions"}])
        self.assertEqual(mixed, "«Всегда» разрешит: команду <code>npm test …</code> — в этом проекте, насовсем; любые действия без вопроса — до конца задачи")
        self.assertIn("инструменты files: read, WebFetch · domain:example.com", R.always_text([rules("session", ("mcp__files__read", ""), ("WebFetch", "domain:example.com"))]))
        # what Pult can't read it doesn't pass over in silence, and says no place it doesn't know
        self.assertEqual(R.always_text([{"type": "addRules"}]), "«Всегда» разрешит: то, чего Пульт не умеет назвать (addRules)")
        self.assertEqual(R.always_text([{"type": "setMode", "mode": "<b>", "destination": "session"}]),
                         "«Всегда» разрешит: то, чего Пульт не умеет назвать (setMode) — до конца задачи")
        self.assertIn("&lt;b&gt;", R.always_text([rules("cliArg", ("Bash", "echo <b> *"))]))
        self.assertNotIn(" — ", R.always_text([rules("cliArg", ("Bash", "echo *"))]))
        for nothing in (None, [], "addRules", ["addRules"]):
            self.assertEqual(R.always_text(nothing), "")

    def test_permission_text(self):
        t = R.permission_text("Bash", {"command": "ls -la", "description": "Список файлов"})
        self.assertIn("Выполнить команду: <b>«Список файлов»</b>", t)
        self.assertIn("<pre>ls -la</pre>", t)                                     # the command is always shown
        t = R.permission_text("Edit", {"file_path": "/p/a.py", "old_string": "x = 1", "new_string": "x = 2\ny = 3"}, "/p")
        self.assertIn("Изменить файл <code>a.py</code> (+2 −1)", t)
        self.assertIn("− x = 1", t)
        self.assertIn("+ y = 3", t)
        t = R.permission_text("Write", {"file_path": str(TMP / "нет.txt"), "content": "a\nb"})
        self.assertIn("Создать файл", t)
        self.assertIn("2 строки", t)
        self.assertIn("Искать в интернете", R.permission_text("WebSearch", {"query": "погода"}))
        self.assertIn("Вызвать <b>tg: send</b>", R.permission_text("mcp__tg__send", {"a": 1}))

    def test_spoken(self):
        # words that came by voice: a marker for Claude, 🎤 for people; it lives alongside attachment markers
        body = R.spoken_body("сделай деплой")
        self.assertTrue(R.is_spoken(body) and body.endswith("]"), body)
        self.assertEqual(R.attachments(body), ("сделай деплой", []))
        self.assertEqual(R.prompt_text(body), "🎤 сделай деплой")
        both = body + "\n\n[Attachment from Telegram: /a/inbox/2026-10/5.jpg]"
        self.assertEqual(R.prompt_text(both), "🎤 сделай деплой 📎 снимок")
        self.assertFalse(R.is_spoken("plain"))

    def test_attachments(self):
        # the path under the owner's message is for Claude; a person sees "📎 снимок", and the title stays clean
        text = "тест\n\n[Attachment from the Pult app: /Users/x/.local/share/pult/inbox/2026-10/app-1.jpg]"
        self.assertEqual(R.attachments(text), ("тест", ["/Users/x/.local/share/pult/inbox/2026-10/app-1.jpg"]))
        self.assertEqual(R.prompt_text(text), "тест 📎 снимок")
        self.assertEqual(R.prompt_text("Have a look at the attachment.\n\n[Attachment from Telegram: /a/inbox/2026-10/5.pdf]"), "📎 файл")
        self.assertEqual(R.prompt_text("просто текст"), "просто текст")
        self.assertEqual(R.md_to_html("[CHANGELOG.md](CHANGELOG.md) и [journal.md](docs/journal.md)"),
                         "<code>CHANGELOG.md</code> и <code>docs/journal.md</code>")

    def test_answers(self):
        qs = [{"question": "Q1"}, {"question": "Q2"}]
        self.assertEqual(R.answers_for(qs, {0: ["A"], 1: ["B", "C"]}), {"Q1": "A", "Q2": "B, C"})

    def test_advice(self):
        # Claude's advice in an option's label, in the words sessions use: checked from the start in multi-select
        for label in ("MIT (Recommended)", "Сервер (Рекомендую)", "Ночью (Рекомендуется)", "Маска на колоду (Рекоменд.)",
                      "Обе (рекомендую)"):
            self.assertTrue(R.advised(label), label)
        self.assertTrue(R.advised("Б (Рекомендовано)"))
        # only the mark itself: words after it may turn it round, or describe the thing (review 2026-10-27, М7)
        for label in ("Не рекомендую", "Отчёт (из рекомендаций)", "", None, "Б (Рекомендую не делать)",
                      "Сразу (recommended against)", "Питание (рекомендуется 3,3 В)", "Схема (рекомендация устарела)"):
            self.assertFalse(R.advised(label), label)
        qs = [{"question": "Что выкладываем?", "multiSelect": True,
               "options": [{"label": "Сервер (Рекомендую)"}, {"label": "Выпуск"}, {"label": "Друг (Recommended)"}]},
              {"question": "Лицензия?", "multiSelect": False, "options": [{"label": "MIT (Recommended)"}, {"label": "Apache"}]},
              {"question": "Что ещё?", "multiSelect": True, "options": [{"label": "A"}, {"label": "B"}]}, "мусор"]
        self.assertEqual(R.advised_picks(qs), {0: ["Сервер (Рекомендую)", "Друг (Recommended)"]})  # a single choice: one tap
        self.assertEqual(R.advised_picks(None), {})
        self.assertIn("совет Claude уже отмечен", R.question_text(qs[0], ["Сервер (Рекомендую)"]))
        self.assertIn("отметь варианты", R.question_text(qs[2]))

    def test_task_notes(self):
        # what the "prompt" of a turn started by Claude Code itself looks like (probe 2026-10-16, 2.1.301)
        one = lambda i, st, what: ("<task-notification>\n<task-id>%s</task-id>\n<tool-use-id>t</tool-use-id>\n"
                                   "<output-file>/tmp/%s.output</output-file>\n<status>%s</status>\n<summary>Background "
                                   "command \"%s\" completed (exit code 1)</summary>\n</task-notification>" % (i, i, st, what))
        notes = R.task_notes(one("b1", "failed", 'Ждать "ответ" сервера'))
        self.assertEqual(notes, [{"id": "b1", "status": "failed", "what": 'Ждать "ответ" сервера'}])
        self.assertEqual(R.task_notes_text(notes), '⚙️ Не удалась фоновая задача «Ждать "ответ" сервера»')
        two = R.task_notes(one("b1", "completed", "А") + "\n" + one("b2", "completed", "Б"))
        self.assertEqual(R.task_notes_text(two), "⚙️ Закончились фоновые задачи: «А», «Б»")
        self.assertEqual(R.task_notes("Посмотри <task-notification> в логе"), [])     # a prompt typed by a human
        # a subagent's own report (SubagentHandback): in both forms seen, the queue's and the transcript's
        hb = '<agent-message from="a4137">\n[Subagent hand-back] The text below is the final report of a subagent'
        self.assertEqual(R.task_notes(hb), [{"id": "a4137", "status": "completed", "what": ""}])
        self.assertEqual(R.task_notes("Another Claude session sent a message: " + hb)[0]["id"], "a4137")
        self.assertEqual(R.task_notes('Ответь на <agent-message from="x"> в логе'), [])
        self.assertEqual(R.bg_text([]), "")
        self.assertEqual(R.bg_text([{"id": "b1", "status": "running", "description": "Сборка"}]),
                         "⚙️ В фоне ещё идёт: «Сборка»")
        many = [{"id": str(i), "status": "running", "description": "з%d" % i} for i in range(5)]
        self.assertEqual(R.bg_text(many + [{"id": "x", "status": "completed", "description": "старая"}]),
                         "⚙️ В фоне ещё 5: «з0», «з1», «з2» и ещё 2")
        # a watch on a published page — the SDK's entry (ambient) and the Stop hook's (a monitor with no mark) — is no
        # task; a socket Claude itself watches with the Monitor tool is one
        self.assertTrue(R.bg_watch({"task_id": "w1", "task_type": "monitor_ws", "ambient": True, "description": "x"}))
        self.assertTrue(R.bg_watch({"id": "w2", "type": "monitor", "status": "running",
                                    "description": "presence on artifact https://claude.ai/artifact/abc"}))
        self.assertFalse(R.bg_watch({"task_id": "m1", "task_type": "monitor_ws", "description": "Цены с биржи"}))
        self.assertFalse(R.bg_watch({"task_id": "d1", "task_type": "dream", "ambient": True, "description": "dreaming"}))
        self.assertFalse(R.bg_watch({"id": "b1", "type": "shell", "description": "live updates for artifact abc"}))
        self.assertFalse(R.bg_watch(None))

    def test_entities_html(self):
        # a message as a button's callback brings it (offsets in UTF-16: the emoji takes two) back into its HTML
        text = "Копией 😀 <да> & ссылка\nкод"
        ents = [{"type": "bold", "offset": 0, "length": 6}, {"type": "italic", "offset": 0, "length": 6},
                {"type": "text_link", "offset": 17, "length": 6, "url": 'https://x.y/?a=1&b="2"'},
                {"type": "pre", "offset": 24, "length": 3, "language": "py"}, {"type": "url", "offset": 0, "length": 3},
                {"type": "bold", "offset": 3, "length": 0}]
        self.assertEqual(R.entities_html(text, ents),
                         '<b><i>Копией</i></b> 😀 &lt;да&gt; &amp; <a href="https://x.y/?a=1&amp;b=&quot;2&quot;">ссылка</a>'
                         '\n<pre><code class="language-py">код</code></pre>')
        self.assertEqual(R.entities_html("a 😀 b", [{"type": "code", "offset": 5, "length": 1}]), "a 😀 <code>b</code>")
        self.assertEqual(R.entities_html("x", None), "x")


class EnglishTest(unittest.TestCase):
    """English is the default language; the original checks above run in Russian."""

    def setUp(self):
        I.set_lang("en")

    def tearDown(self):
        I.set_lang("ru")

    def test_render(self):
        self.assertEqual(R.human_dur(40), "40 s")
        self.assertEqual(R.human_dur(3900), "1 h 5 min")
        self.assertEqual(R.steps_word(1), "1 step")
        self.assertEqual(R.steps_word(3), "3 steps")
        t = R.permission_text("Bash", {"command": "ls -la", "description": "List files"})
        self.assertIn("Run a command: <b>“List files”</b>", t)
        t = R.permission_text("Edit", {"file_path": "/p/a.py", "old_string": "x = 1", "new_string": "x = 2\ny = 3"}, "/p")
        self.assertIn("Edit file <code>a.py</code> (+2 −1)", t)
        self.assertIn("Search the web: <b>“weather”</b>", R.permission_text("WebSearch", {"query": "weather"}))
        self.assertIn("pick an option", R.question_text({"question": "Q", "options": [{"label": "A"}]}))
        self.assertEqual(R.bg_text([{"id": "b1", "status": "running", "description": "Build"}]),
                         "⚙️ Still running in the background: “Build”")
        notes = [{"id": "b1", "status": "failed", "what": "Build"}]
        self.assertEqual(R.task_notes_text(notes), "⚙️ Background task failed: “Build”")
        now = time.time()
        self.assertRegex(R.reset_text(now + 2 * 3600 + 630, now), r"^at \d\d:\d\d \(in 2 h 10 min\)$")

    def test_i18n_complete(self):
        # every string has both languages, and the same {placeholders} in each
        import re as _re
        for k, v in I.S.items():
            self.assertEqual(set(v), set(I.LANGS), k)
            ph = [sorted(_re.findall(r"\{(\w+)\}", v[lang])) for lang in I.LANGS]
            self.assertEqual(ph[0], ph[1], k)
        for k, v in I.P.items():
            self.assertEqual((len(v["en"]), len(v["ru"])), (2, 3), k)

    def test_i18n_used(self):
        # every key the code names outright is in the dictionary: a missing one would send the key itself, or fail
        # where a message was due (review 2026-10-27, М13); keys built from parts are checked where they are built
        import re as _re
        used = set()
        for f in HERE.glob("*.py"):
            text = f.read_text(encoding="utf-8")
            used |= set(_re.findall(r'(?<![\w.])(?:self\.t|I\.T|T|t)\(\s*"([a-z][\w-]*(?:\.[\w-]+)+)"', text))
            used |= set(_re.findall(r'\bplural\([^,()]+,\s*"([\w.]+)"', text))
        self.assertGreater(len(used), 300)
        self.assertFalse(used - set(I.S) - set(I.P), "keys the code uses but the dictionary lacks")


class HelpersTest(unittest.TestCase):
    def test_children_of_an_ancestor(self):
        # asked from inside a session Pult started, the daemon's children include the asker's own claude: macOS
        # pgrep leaves out the asker's ancestors unless told otherwise (seen 2026-10-20 — `pult busy` saw nothing)
        self.assertIn(os.getpid(), pult_os.children(os.getppid()))

    @unittest.skipIf(os.name == "nt", "a drive letter on Windows: WindowsTest.test_project_folder")
    def test_decode_pkey(self):
        root = TMP / "fs"
        (root / "Users" / "x y" / "my_proj").mkdir(parents=True)
        (root / "Users" / "x y" / "my").mkdir(parents=True)
        self.assertEqual(pultd.decode_pkey(pultd.sanitize("/Users/x y/my_proj"), str(root)),
                         str(root / "Users" / "x y" / "my_proj"))
        self.assertIsNone(pultd.decode_pkey("-Users-nobody-x", str(root)))

    def test_last_reply(self):
        p = TMP / "tr.jsonl"
        p.write_text("\n".join([tline("user", "запрос", ago=100), tline("assistant", "старое", ago=90),
                                tline("user", "ещё", ago=10), tline("assistant", "сейчас делаю", ago=5),
                                tline("assistant", tool=True, ago=4), tline("assistant", "субагент", side=True)]) + "\n")
        self.assertEqual(pultd.last_reply(str(p), time.time() - 20), "сейчас делаю")
        self.assertIsNone(pultd.last_reply(str(p), time.time() - 1))          # Claude has said nothing yet in this turn
        self.assertIsNone(pultd.last_reply(str(TMP / "нет.jsonl")))
        # Claude's line about its progress (thinkingDisplay "updates") is the "now" line too; plain thinking is not
        upd = json.dumps({"type": "assistant", "thinkingDisplay": "updates", "timestamp": time.strftime(
            "%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 2)), "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": "Смотрю журнал", "signature": "SIG"}]}}, ensure_ascii=False)
        with open(p, "a") as f:
            f.write(upd + "\n" + upd.replace('"thinkingDisplay": "updates", ', "").replace("Смотрю журнал", "private") + "\n")
        self.assertEqual(pultd.last_reply(str(p), time.time() - 20), "Смотрю журнал")
        self.assertEqual(list(zip(range(5), pultd.vehi_marks()))[-1][1], pultd.VEHI[-1] + 2 * 3600)

    def test_skip(self):
        self.assertTrue(pultd.skip_pkey("-private-tmp-claude-501-x"))
        self.assertFalse(pultd.skip_pkey("-Users-alex-Documents-project"))

    def test_hook_filter(self):
        old = dict(os.environ)
        try:
            for entry, driven, injected, want in [("claude-vscode", None, None, True), ("cli", None, None, True),
                                                  ("sdk-cli", None, None, False), ("sdk-py", "1", None, False),
                                                  ("sdk-py", "1", "1", True)]:
                os.environ["CLAUDE_CODE_ENTRYPOINT"] = entry
                for k, v in (("PULT_DRIVEN", driven), ("PULT_INJECTED", injected)):
                    os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                self.assertEqual(pult_hook.wanted(), want, entry)
        finally:
            os.environ.clear()
            os.environ.update(old)

    def test_injected_hook_command(self):
        # the hook Pult injects into its own sessions runs through a shell: paths with spaces stay whole
        with mock.patch.object(pult_driven, "HOOK_PY", "/x y/venv/bin/python"), \
                mock.patch.object(pult_driven, "HOOK", "/x y/pult_hook.py"):
            me = types.SimpleNamespace(path="/x", sid=SID, resume=None, fork=False, _wait_hook=None,
                                       d=types.SimpleNamespace(wanted=lambda m, e: (m, e), app_cli=lambda: None,
                                                               store=types.SimpleNamespace(vendor_of=lambda sid: None)))
            opts = pultd.Driven.options(me)
        h = json.loads(opts.settings)["hooks"]["Stop"][0]["hooks"][0]
        if os.name == "nt":                          # exec form: no shell to read an environment prefix
            self.assertEqual((h["command"], h["args"]), ("/x y/venv/bin/python", ["/x y/pult_hook.py", "--injected"]))
        else:
            self.assertEqual(h["command"], "PULT_INJECTED=1 '/x y/venv/bin/python' '/x y/pult_hook.py'")
        with mock.patch.object(pult_driven, "HOOK_PY", r"C:\Py\pythonw.exe"), mock.patch.object(pult_driven, "HOOK", r"C:\P\pult_hook.py"):
            h = pult_driven.injected_hooks(windows=True)["PermissionRequest"][0]["hooks"][0]
        self.assertEqual(list(h), ["type", "command", "args", "timeout"])
        self.assertEqual(h["args"], [r"C:\P\pult_hook.py", "--injected"])

    def test_sessions_module_finds_the_daemon(self):
        # pult_driven works out Pult's folder and the daemon's socket itself, as pult_setup and pult_update do: the hook
        # in a session Pult runs has to reach this daemon (review 2026-10-27, 6.2)
        self.assertEqual((pult_driven.HOME, pult_driven.SOCK), (pultd.HOME, pultd.SOCK))

    def test_split_of_the_daemon(self):
        # pultd.py is split into modules by moving code (review 2026-10-27, 6.2), and what goes wrong there goes wrong
        # quietly. The daemon runs as `python pultd.py`, its module is __main__: a module it loads that imports pultd
        # would load a second copy of the daemon, and these tests, which import it as pultd, would never see that
        import ast

        def called(n):                       # f(…) or x.f(…) → "f"
            return isinstance(n, ast.Call) and (getattr(n.func, "attr", None) or getattr(n.func, "id", None))

        def imported(n):
            if isinstance(n, ast.Import):
                return [a.name for a in n.names]
            if isinstance(n, ast.ImportFrom):
                return [n.module or ""]
            if called(n) in ("__import__", "import_module") and n.args and isinstance(n.args[0], ast.Constant):
                return [str(n.args[0].value)]
            return []
        who, todo = {}, ["pultd"]
        while todo:
            name = todo.pop()
            for n in ast.walk(ast.parse((HERE / (name + ".py")).read_text(encoding="utf-8"))):
                for m in imported(n):
                    if (HERE / (m + ".py")).exists() and m not in who:
                        who[m] = name
                        todo.append(m)
        self.assertTrue({"pult_api", "pult_parts", "pult_driven", "pult_tg", "pult_web"} <= set(who), sorted(who))
        self.assertNotIn("pultd", who, "%s imports pultd" % who.get("pultd"))
        # run as the service runs it, the daemon's file gets as far as its settings: no token here — exit 2
        env = {k: v for k, v in os.environ.items() if k != "PULT_BOT_TOKEN"}
        env.update(PULT_ENV=str(TMP / "no-env"), PULT_LOG=str(TMP / "script.log"))
        r = subprocess.run([sys.executable, "-u", str(HERE / "pultd.py")], env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual((r.returncode, "Traceback" in r.stderr), (2, False), r.stdout + r.stderr)
        self.assertIn("no PULT_BOT_TOKEN in", r.stdout)
        # a setting a test or a tool changes on pultd is pultd's own: one that moved (NEW_ROOT is pult_api's) and is
        # changed on pultd changes nothing the moved code reads — the new-project tests would make folders in the real
        # home. pultd's own: what it assigns, defines or imports as a module (patching pultd.time changes its clock)
        own = set()
        for n in ast.parse((HERE / "pultd.py").read_text(encoding="utf-8")).body:
            if isinstance(n, (ast.Assign, ast.AnnAssign)):
                for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                    own |= {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                own.add(n.name)
            elif isinstance(n, ast.Import):
                own |= {(a.asname or a.name).split(".")[0] for a in n.names}
        changed = []
        for f in sorted([*(HERE.parent / "tests").glob("*.py"), *(HERE.parent / "tools").glob("*.py")]):
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, (ast.Assign, ast.AugAssign)):
                    for t in n.targets if isinstance(n, ast.Assign) else [n.target]:
                        for x in t.elts if isinstance(t, (ast.Tuple, ast.List)) else [t]:
                            if isinstance(x, ast.Attribute) and getattr(x.value, "id", None) == "pultd":
                                changed.append((f.name, x.attr))
                elif called(n) and n.args and getattr(n.args[0], "id", None) == "pultd":
                    if called(n) in ("object", "setattr") and len(n.args) > 1 and isinstance(n.args[1], ast.Constant):
                        changed.append((f.name, n.args[1].value))         # mock.patch.object(pultd, "X"), setattr
                    elif called(n) == "multiple":
                        changed += [(f.name, k.arg) for k in n.keywords]  # mock.patch.multiple(pultd, X=…)
                elif called(n) == "patch" and n.args and isinstance(n.args[0], ast.Constant) \
                        and str(n.args[0].value).startswith("pultd."):
                    changed.append((f.name, n.args[0].value.split(".")[1]))   # mock.patch("pultd.X")
        self.assertGreater(len(changed), 30)
        self.assertEqual(sorted({c for c in changed if c[1] not in own}), [], "changed on pultd, but not pultd's own")
        # moved, not copied: a method in two of the classes would be the first one's in the MRO, the other dead code
        mixins = {pult_api: pult_api.Api, pult_parts: pult_parts.Parts}
        self.assertEqual(pultd.Pult.__bases__, tuple(mixins.values()))
        names = [{k for k in vars(c) if not k.startswith("__")} for c in (pultd.Pult, *mixins.values())]
        self.assertEqual([a & b for i, a in enumerate(names) for b in names[i + 1:]], [set()] * 3)
        # the daemon's names the mixins read late, self.D.X, are its own: a renamed one fails here, not on a tap
        self.assertIs(pultd.Pult.D, pultd)
        for m in mixins:
            late = {n.attr for n in ast.walk(ast.parse(Path(m.__file__).read_text(encoding="utf-8")))
                    if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Attribute) and n.value.attr == "D"
                    and getattr(n.value.value, "id", None) == "self"}
            self.assertGreater(len(late), 5, m.__name__)
            self.assertEqual(sorted(late - own), [], m.__name__)

    def test_injected_flag(self):
        # Windows: the injected hook says so with an argument (no shell for PULT_INJECTED=1); the global one is quiet
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_ENTRYPOINT": "sdk-py", "PULT_DRIVEN": "1"}):
            os.environ.pop("PULT_INJECTED", None)
            with mock.patch.object(sys, "argv", ["pult_hook.py"]):
                self.assertFalse(pult_hook.wanted())
            with mock.patch.object(sys, "argv", ["pult_hook.py", "--injected"]):
                self.assertTrue(pult_hook.wanted())

    def test_pid_alive(self):
        # Windows: os.kill(pid, 0) ends the process — the check must only look
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.assertTrue(pultd.pid_alive(p.pid))
            self.assertIn(p.pid, pult_os.children(os.getpid()))
            time.sleep(0.3)
            self.assertIsNone(p.poll())                               # still running
        finally:
            p.kill()
            p.wait()
        self.assertFalse(pult_os.pid_alive(p.pid))
        self.assertTrue(pult_os.pid_alive(os.getpid()))
        self.assertTrue(pult_os.pid_alive("not a pid"))              # unknown is not "gone"

    def test_input_idle(self):
        v = pult_os.input_idle()
        if pult_os.KIND == "mac":
            self.assertIsInstance(v, float)
        if pult_os.KIND == "windows":                               # GetLastInputInfo: no program to run
            self.assertTrue(v is None or v >= 0)
            return
        with mock.patch.object(pult_os.subprocess, "run", side_effect=FileNotFoundError):
            self.assertIsNone(pult_os.input_idle())                 # no ioreg (or no such system): "don't know"

    def test_linux_idle(self):
        # GNOME tells milliseconds, KDE (the freedesktop screensaver) seconds; a server — "don't know"
        answers = {"org.gnome.Mutter.IdleMonitor": "(uint64 4500,)\n", "org.freedesktop.ScreenSaver": "(uint32 7,)\n"}
        calls = []

        def fake_run(*cmd, timeout=5):
            calls.append(cmd[0])
            return answers.get(cmd[cmd.index("--dest") + 1]) if cmd[0] == "gdbus" else None
        with mock.patch.object(pult_os, "KIND", "linux"), mock.patch.object(pult_os, "run", fake_run), \
                mock.patch.object(pult_os.shutil, "which", lambda n: "/usr/bin/" + n), \
                mock.patch.dict(os.environ, {"DISPLAY": "", "WAYLAND_DISPLAY": ""}):
            self.assertEqual(pult_os.input_idle(), 4.5)
            self.assertEqual(pult_os.idle_source(), "gnome")
            del answers["org.gnome.Mutter.IdleMonitor"]
            self.assertEqual(pult_os.input_idle(), 7.0)
            calls.clear()
            self.assertEqual(pult_os.input_idle(), 7.0)
            self.assertEqual(len(calls), 1)                          # the way that answered is asked first
            answers.clear()
            self.assertIsNone(pult_os.input_idle())
            self.assertEqual(pult_os.idle_source(), "none")
        # dbus-send instead of gdbus
        with mock.patch.object(pult_os, "KIND", "linux"), \
                mock.patch.object(pult_os, "run", lambda *c, timeout=5: "method return\n   uint64 2000\n"
                                  if "--dest=org.gnome.Mutter.IdleMonitor" in c else None), \
                mock.patch.object(pult_os.shutil, "which", lambda n: "/usr/bin/dbus-send" if n == "dbus-send" else None):
            self.assertEqual(pult_os.input_idle(), 2.0)

    def test_x11_query_alone(self):
        # the X11 query runs in a separate Python: without a screen it just fails, and the caller says "don't know"
        r = subprocess.run([sys.executable, "-I", pult_os.__file__, "x11-idle"], capture_output=True, text=True,
                           env=dict(os.environ, DISPLAY=""), timeout=20)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "", "XDG_SESSION_TYPE": "x11"}), \
                mock.patch.object(pult_os, "run", lambda *c, timeout=5: None):
            self.assertIsNone(pult_os._x11())
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}):
            self.assertIsNone(pult_os._x11())                          # Wayland: X sees only its own windows

    def test_system_lang(self):
        with mock.patch.object(pult_os, "KIND", "linux"):
            for env, want in (({"LANGUAGE": "ru:en", "LANG": "en_US.UTF-8"}, "ru"), ({"LC_ALL": "C.UTF-8", "LANG": "ru_RU.UTF-8"}, "ru"),
                              ({"LANG": "de_DE.UTF-8"}, "de"), ({"LANG": "C"}, ""), ({}, "")):
                clean = {k: "" for k in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG")}
                with mock.patch.dict(os.environ, dict(clean, **env)):
                    self.assertEqual(pult_os.system_lang(), want, env)
        self.assertTrue(pult_os.describe())

    def test_hooks_config(self):
        c = pult_hook.hooks_config("CMD")
        self.assertEqual(set(c), set(pult_hook.EVENTS))
        self.assertEqual(c["PermissionRequest"][0]["matcher"], "*")
        self.assertGreater(c["PermissionRequest"][0]["hooks"][0]["timeout"], 3600)
        self.assertNotIn("matcher", c["Stop"][0])
        self.assertNotIn("matcher", c["StopFailure"][0])            # an API error ended the turn (stage V)

    def test_make_exe(self):
        # a Windows program the way pip makes them: the launcher, "#!<python>", a zip with __main__.py right after
        import zipfile
        import pult_setup as S
        (TMP / "exe").mkdir(exist_ok=True)
        p = S.make_exe(TMP / "exe" / "x.exe", "C:/Py thon/pythonw.exe", {"__main__.py": "print(1)", "m.py": "x = 1"})
        data = p.read_bytes()
        self.assertTrue(data.startswith(b"MZ"))
        self.assertIn(b'#!"C:/Py thon/pythonw.exe"\nPK\x03\x04', data)          # quoted: the path has a space
        with zipfile.ZipFile(p) as z:
            self.assertEqual((z.read("__main__.py"), z.read("m.py")), (b"print(1)", b"x = 1"))
        S.make_exe(p, "C:/Py/pythonw.exe", {"__main__.py": "print(2)"})          # made again over the same file
        with zipfile.ZipFile(p) as z:
            self.assertEqual(z.read("__main__.py"), b"print(2)")
        self.assertEqual(sorted(x.name for x in p.parent.iterdir()), ["x.exe"])

    def test_hooks_config_exec_form(self):
        # Windows: exec form — the program and its arguments, no shell
        c = pult_hook.hooks_config("C:/Py/pythonw.exe", ["C:/P/pult_hook.py"])
        h = c["PermissionRequest"][0]["hooks"][0]
        self.assertEqual((h["command"], h["args"]), ("C:/Py/pythonw.exe", ["C:/P/pult_hook.py"]))
        self.assertNotIn("args", pult_hook.hooks_config("CMD")["Stop"][0]["hooks"][0])

    def test_hook_without_daemon(self):
        async def go():
            t = time.monotonic()
            out = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}),
                                 extra_env={"PULT_SOCK": str(TMP / "нет.sock")})
            return out, time.monotonic() - t
        out, dt = asyncio.run(go())
        self.assertEqual(out, "")
        self.assertLess(dt, 3)

    def test_run_line_state(self):
        # pult run: a progress bar rewrites its line with \r — the last state counts; Windows ends a line with \r\n
        import pultctl
        self.assertEqual(pultctl.last_state("шаг 1\r".encode()), "шаг 1")
        self.assertEqual(pultctl.last_state(b"10%\r50%\r100%"), "100%")
        self.assertEqual(pultctl.last_state(b"10%\r100%\r\r"), "100%")
        # a console program on a Russian Windows writes cp866: read in the console's code page, UTF-8 still first
        self.assertEqual(pultctl.last_state("шаг 2\r".encode("cp866"), "cp866"), "шаг 2")
        self.assertEqual(pultctl.last_state("шаг 3".encode(), "cp866"), "шаг 3")
        self.assertEqual(pultctl.decode_out(b"\xff ok"), "\ufffd ok")
        self.assertEqual(pultctl.decode_out("█▌ 50 % — готово ✓".encode(), "cp866"), "█▌ 50 % — готово ✓")   # real UTF-8

    def test_ctl_strip(self):
        import pultctl
        hooks = {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard.sh"}]}],
                 "Stop": [{"hooks": [{"type": "command", "command": "python3 /x/pult_hook.py"}]}]}
        self.assertEqual(pultctl.strip_ours(hooks), {"PreToolUse": hooks["PreToolUse"]})


def intro_id_of(fake, data):
    """The message_id the fake gave a call's data dict (ids go up by one per call, starting at 1001)."""
    return 1001 + next(i for i, (m, d) in enumerate(fake.calls) if d is data)


def intro_id(fake, data):
    """The message_id the fake gave a sendMessage call (ids go up by one per call, starting at 1001)."""
    return 1001 + next(i for i, (m, d) in enumerate(fake.calls) if d is data)


CLAUDE = "/x/native-binary/claude --output-format stream-json"
HEAVY = 'python3 heavy.py --name "it\'s"'


def fproc(ppid, cmd, cpu=0.0, mem=10 << 20, peak=None, cpu_time=1.0, ago=600):
    return {"ppid": ppid, "cmd": cmd, "cpu": cpu, "mem": mem, "peak": peak, "cpu_time": cpu_time,
            "started": time.time() - ago, "mine": True}


def fshell(ppid, cmd, **kw):
    # a command of Claude's, as Claude Code 2.1.301 starts it (tests/probe_load.py)
    return fproc(ppid, "/bin/zsh -c source /u/.claude/shell-snapshots/s.sh 2>/dev/null || true && " + L.quoted(cmd)
                 + " < /dev/null && pwd -P >| /tmp/claude-ab12-cwd", **kw)


def fprocs():
    """A session (claude 100) with a background command and its heavy child, a command of a turn, an MCP server
    that hardly does anything and a busy one; another session (claude 200) resting."""
    return {100: fproc(1, CLAUDE, cpu=4.0, mem=300 << 20, cpu_time=50.0, ago=7200),
            101: fshell(100, HEAVY, ago=900), 102: fproc(101, "python3 heavy.py", cpu=100.0, mem=1 << 30,
                                                     peak=3 << 29, cpu_time=600.0, ago=899),
            103: fproc(100, "node /opt/mcp/quiet.js"), 104: fproc(100, "node /secret/server.js --token abc", cpu=20.0),
            105: fshell(100, "ls -la", ago=1),
            200: fproc(1, CLAUDE, cpu=0.1, mem=150 << 20, ago=86400)}


class LinkTest(unittest.IsolatedAsyncioTestCase):
    """The daemon's link the Windows way — 127.0.0.1, a port, a key in the link file — on every system (PULT_LINK)."""

    async def test_tcp_link(self):
        import pult_tab
        path = str(TMP / "link-test.sock")
        got = []

        async def handle(reader, writer):
            got.append(await reader.readline())
            writer.write(b"ok\n")
            await writer.drain()
            writer.close()

        def sync(connect):
            sock = connect()
            try:
                sock.settimeout(5)
                sock.sendall(b'{"b": 1}\n')
                return sock.recv(16)
            finally:
                sock.close()
        with mock.patch.dict(os.environ, {"PULT_LINK": "tcp"}):
            server = await pultd.start_link(handle, path)
            try:
                link = json.loads(Path(path).read_text(encoding="utf-8"))
                self.assertEqual((sorted(link), link["pid"]), (["key", "pid", "port"], os.getpid()))
                if os.name != "nt":
                    self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
                r, w = await pultd.open_link(path)
                w.write(b'{"a": 1}\n')
                await w.drain()
                self.assertEqual(await asyncio.wait_for(r.readline(), 5), b"ok\n")
                w.close()
                # without the key: dropped before the handler sees a byte
                r, w = await asyncio.open_connection("127.0.0.1", link["port"])
                w.write(b'not-the-key\n{"a": 2}\n')
                await w.drain()
                self.assertEqual(await asyncio.wait_for(r.read(), 5), b"")
                w.close()
                # the blocking clients: pult_os (the pult command, install) and the hook's and the wrapper's own copies
                with mock.patch.object(pult_hook, "SOCK", path), mock.patch.object(pult_tab, "SOCK", path):
                    for name, connect in (("pult_os", lambda: pult_os.link_connect(path)),
                                          ("hook", pult_hook.connect), ("tab", pult_tab.connect)):
                        self.assertEqual(await asyncio.to_thread(sync, connect), b"ok\n", name)
                self.assertEqual(got, [b'{"a": 1}\n'] + [b'{"b": 1}\n'] * 3)
            finally:
                server.close()
                await server.wait_closed()
        # a broken link file is "no daemon", not a crash
        Path(path).write_text("{}", encoding="utf-8")
        with mock.patch.dict(os.environ, {"PULT_LINK": "tcp"}):
            with self.assertRaises(ValueError):
                pult_os.link_connect(path)


@unittest.skipUnless(os.name == "nt", "Windows")
class WindowsTest(unittest.IsolatedAsyncioTestCase):
    """What only a real Windows shows: programs made from pip's launcher, pipes byte for byte, the job object that
    ends claude with its tab, the hook on pythonw, the system calls. The wrapper is started as the VS Code extension
    starts it: pipes and windowsHide (CREATE_NO_WINDOW)."""

    def setUp(self):
        import pult_setup
        self.S = pult_setup
        self.d = Path(tempfile.mkdtemp(prefix="win-", dir=str(TMP)))
        self.tab = pult_setup.make_exe(self.d / "pult-tab.exe", pult_setup.base_pythonw(), {
            "pult_tab.py": (HERE / "pult_tab.py").read_bytes(), "__main__.py": pult_setup.TAB_MAIN})
        self.env = dict(os.environ, PULT_TAB_CONF=str(self.d / "tab.json"), PULT_SOCK=str(self.d / "no.sock"),
                        PULT_TAB_LOG=str(self.d / "tab.log"))
        self.claude_dir = self.d / "anthropic.claude-code-2.1.301-win32-x64"

    def conf(self, proxy):
        """proxy — the wrapper stays in between (the folder and the version are listed); else it runs claude as is."""
        c = self.d / "tab.json"
        if proxy:
            c.write_text(json.dumps({"folders": [str(self.d)], "versions": ["2.1.301"]}), encoding="utf-8")
        else:
            c.unlink(missing_ok=True)

    def argv(self, claude):
        return [str(self.tab), str(claude), "--input-format", "stream-json", "--output-format", "stream-json"]

    def test_bytes_through(self):
        claude = fake_claude(self.claude_dir, ECHO)
        data = "".join('{"type":"user","n":%d,"t":"%s"}\n' % (i, "ж" * i) for i in range(200)).encode() \
            + b"a\r\nb\x1a c\n"                                     # no \n → \r\n, and ^Z is not an end
        for proxy in (False, True):
            self.conf(proxy)
            p = subprocess.run(self.argv(claude), input=data, capture_output=True, timeout=60, cwd=str(self.d),
                               env=self.env, creationflags=subprocess.CREATE_NO_WINDOW)
            self.assertEqual((p.stdout, p.returncode), (data, 3), "proxy" if proxy else "direct")

    def test_claude_ends_with_the_tab(self):
        # the extension closes a tab by killing the program it started — no signal on Windows; claude must go too
        pid_file = self.d / "claude.pid"
        claude = fake_claude(self.claude_dir, "import os, time\nopen(%r, 'w').write(str(os.getpid()))\n"
                                              "time.sleep(120)\n" % str(pid_file))
        for proxy in (False, True):
            self.conf(proxy)
            pid_file.unlink(missing_ok=True)
            p = subprocess.Popen(self.argv(claude), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, cwd=str(self.d), env=self.env,
                                 creationflags=subprocess.CREATE_NO_WINDOW)
            pid = None
            try:
                end = time.monotonic() + 30
                while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < end:
                    time.sleep(0.2)
                pid = int(pid_file.read_text())
                self.assertTrue(pult_os.pid_alive(pid))
                p.kill()
                p.wait(10)
                end = time.monotonic() + 10
                while pult_os.pid_alive(pid) and time.monotonic() < end:
                    time.sleep(0.2)
                self.assertFalse(pult_os.pid_alive(pid), "proxy" if proxy else "direct")
            finally:
                if pid and pult_os.pid_alive(pid):
                    pult_os.kill(pid)
                for f in (p.stdin, p.stdout, p.stderr):
                    f.close()

    async def test_hook_on_pythonw(self):
        # the hook runs on pythonw in exec form: stdin and stdout are pipes, no console; the answer comes back whole
        path = str(self.d / "h.sock")

        async def daemon(reader, writer):
            msg = json.loads(await reader.readline())
            writer.write((json.dumps({"output": {"got": msg["event"]["hook_event_name"], "ж": "ё"}},
                                     ensure_ascii=False) + "\n").encode())
            await writer.drain()
            writer.close()
        server = await pultd.start_link(daemon, path)
        try:
            env = dict(os.environ, CLAUDE_CODE_ENTRYPOINT="claude-vscode", PULT_SOCK=path)
            env.pop("PULT_DRIVEN", None)
            p = await asyncio.create_subprocess_exec(
                str(self.S.base_pythonw()), str(HERE / "pult_hook.py"), env=env, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
            out, _ = await asyncio.wait_for(p.communicate(json.dumps(ev("PermissionRequest", tool_name="Bash"),
                                                                     ensure_ascii=False).encode()), 30)
            self.assertEqual((json.loads(out.decode()), p.returncode), ({"got": "PermissionRequest", "ж": "ё"}, 0))
        finally:
            server.close()
            await server.wait_closed()

    def test_system(self):
        self.assertTrue(pult_os.describe().startswith("Windows "))
        # the task's user is the account itself, even where USERDOMAIN says WORKGROUP (an ssh session)
        me = subprocess.run(["whoami"], capture_output=True, text=True).stdout.strip()
        self.assertEqual(pult_os.Schtasks.user().lower(), me.lower())
        self.assertIsInstance(pult_os.system_lang(), str)
        self.assertEqual(pult_os.win_procs()[os.getpid()][1].lower(), os.path.basename(sys.executable).lower())
        v = pult_os.win_idle()
        self.assertTrue(v is None or v >= 0)
        self.assertIn(pult_os.win_locked(), (None, True, False))
        self.assertIsInstance(pult_os.service_manager(), pult_os.Schtasks)
        self.assertEqual(R.under(r"c:/users/A/proj/x.py", "C:\\Users\\a\\proj"), "x.py")    # either slash, any case

    def test_project_folder(self):
        # ~/.claude/projects/C--Users-…: the drive first, then the folders; a lower-case drive letter too
        where = self.d / "Проект A" / "sub dir"
        where.mkdir(parents=True)
        path = str(where.resolve())
        self.assertEqual(pultd.decode_pkey(pultd.sanitize(path)), path)
        self.assertEqual(pultd.decode_pkey(pultd.sanitize(path[0].lower() + path[1:])), path)


class NewProjectTest(unittest.TestCase):
    """Stage S without the daemon: the folder's name from a title, the checks, clone links, clone progress."""

    def test_folder_name(self):
        for title, name in [("Дача у моря", "dacha_u_morya"), ("Щука и ёжик", "shchuka_i_ezhik"), ("Київ", "kiyiv"),
                            ("Объединение", "obedinenie"), ("my-shop-api", "my-shop-api"), ("My App!", "my_app"),
                            ("Café 2026", "cafe_2026"), ("  .hidden. ", "hidden"), ("中文", ""), ("🙂 план", "plan")]:
            self.assertEqual(N.folder_name(title), name, title)
        self.assertEqual(len(N.folder_name("я" * 80)), N.NAME_MAX)
        for name in ["dacha_u_morya", "x", "My.App-2", "a_"]:
            self.assertIsNone(N.bad_name(name), name)
        for name in ["", ".x", "-x", "x.", "con", "LPT1.txt", "a b", "дача", "a/b", "..", "x" * 65]:
            self.assertEqual(N.bad_name(name), "new.err.name", name)

    def test_repo(self):
        gh = ("https://github.com/pulthq/pult.git", "pult", "pulthq/pult")
        for link in ["https://github.com/pulthq/pult", "https://github.com/pulthq/pult.git", "github.com/pulthq/pult/",
                     "git@github.com:pulthq/pult.git", "ssh://git@github.com/pulthq/pult.git",
                     "https://github.com/pulthq/pult/tree/main?tab=readme#x", " https://www.github.com/pulthq/pult "]:
            self.assertEqual(N.repo(link), gh, link)
        self.assertEqual(N.repo("https://gitlab.com/g/sub/proj.git"), ("https://gitlab.com/g/sub/proj.git", "proj", None))
        for link in ["", "pulthq/pult", "https://github.com/pulthq", "ext::sh -c touch", "file:///etc/x", "/Users/x/repo",
                     "https://github.com/../x", "https://github.com/-o/x", "https://github.com/o/.x", "--upload-pack=x"]:
            self.assertIsNone(N.repo(link), link)

    def test_progress_and_places(self):
        self.assertEqual(N.progress("Receiving objects:  45% (9/20)\rReceiving objects: 100% (20/20), done.\n"
                                    "Resolving deltas:  12% (1/8)\r"), ("resolve", 12))
        self.assertIsNone(N.progress("Cloning into 'x'...\n"))
        root = TMP / "places"
        (root / "b").mkdir(parents=True, exist_ok=True)
        (root / "A").mkdir(exist_ok=True)
        (root / ".hidden").mkdir(exist_ok=True)
        (root / "file.txt").write_text("")
        self.assertEqual(N.dirs(root), ["A", "b"])
        self.assertTrue(N.inside(root / "b", root))
        self.assertTrue(N.inside(root, root))
        self.assertFalse(N.inside(TMP, root))
        self.assertFalse(N.inside(str(root) + "x", root))
        (root / "out").symlink_to(TMP) if not (root / "out").exists() else None
        self.assertFalse(N.inside(root / "out", root))          # a link out of the home folder is outside
        self.assertIn("Дача", N.describe_prompt(" Дача ", "грядки"))


class FilesTest(unittest.TestCase):
    """Stage F without the daemon: names for files from the phone, what may go back to Telegram, a turn's files."""

    def test_names(self):
        for given, name in [("../../etc/passwd", "passwd"), ("a/b\\c.pdf", "c.pdf"), (".env", "env"),
                            ("re:port?.docx", "re_port_.docx"), ("CON.txt", "_CON.txt"), ("", "file"), ("  ", "file"),
                            ("Отчёт [финал].docx", "Отчёт [финал].docx"), ("-rf", "rf")]:
            self.assertEqual(F.safe_name(given), name, given)
        long = F.safe_name("я" * 200 + ".pptx")
        self.assertTrue(long.endswith(".pptx") and len(long) == F.NAME_MAX)
        d = TMP / "names"
        d.mkdir(exist_ok=True)
        (d / "a.pdf").write_text("x")
        (d / "a (2).pdf").write_text("x")
        self.assertEqual(os.path.basename(F.unique(str(d), "a.pdf")), "a (3).pdf")
        self.assertEqual(os.path.basename(F.unique(str(d), "b.pdf")), "b.pdf")
        self.assertTrue(F.drop_dir("/p", time.mktime((2026, 10, 23, 12, 0, 0, 0, 0, -1))).endswith(os.path.join("inbox", "2026-10-23")))

    def test_git_exclude(self):
        proj = TMP / "gitproj"
        (proj / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (proj / ".git" / "info" / "exclude").write_text("# git's own\n*.log")
        self.assertTrue(F.exclude_inbox(str(proj)))
        self.assertFalse(F.exclude_inbox(str(proj)))                      # once
        self.assertEqual((proj / ".git" / "info" / "exclude").read_text().count("/inbox/"), 1)
        self.assertIn("*.log\n# files", (proj / ".git" / "info" / "exclude").read_text())
        (TMP / "plain").mkdir(exist_ok=True)
        self.assertFalse(F.exclude_inbox(str(TMP / "plain")))

    def test_what_may_go(self):
        proj = TMP / "sendproj"
        (proj / "out").mkdir(parents=True, exist_ok=True)
        (proj / "sub" / ".ssh").mkdir(parents=True, exist_ok=True)
        ok = proj / "out" / "Отчёт.docx"
        ok.write_bytes(b"PK..")
        (proj / ".env").write_text("TOKEN=1")
        (proj / "sub" / ".ssh" / "config").write_text("x")
        (proj / "server.pem").write_text("x")
        (proj / "credentials.json").write_text("{}")
        (proj / "empty.txt").write_text("")
        big = proj / "big.zip"
        with open(big, "wb") as f:
            f.truncate(F.TG_SEND_MAX + 1)
        outside = TMP / "outside.txt"
        outside.write_text("x")
        link_out = proj / "report.pdf"
        if not link_out.exists():
            link_out.symlink_to(outside)
        link_secret = proj / "notes.txt"
        if not link_secret.exists():
            link_secret.symlink_to(proj / ".env")
        self.assertIsNone(F.why_not_send(str(ok), str(proj)))
        for path, why in [(outside, "send.err.outside"), (link_out, "send.err.outside"), (proj / ".env", "send.err.secret"),
                          (link_secret, "send.err.secret"), (proj / "sub" / ".ssh" / "config", "send.err.secret"),
                          (proj / "server.pem", "send.err.secret"), (proj / "credentials.json", "send.err.secret"),
                          (proj / "empty.txt", "send.err.empty"), (big, "send.err.big"), (proj / "nope.pdf", "send.err.none"),
                          (proj / "out", "send.err.none"), (str(proj) + "x/a.txt", "send.err.outside")]:
            self.assertEqual(F.why_not_send(str(path), str(proj)), why, path)
        # the other usual homes of secrets, by name; code named after them is code (review 2026-10-27, Б9)
        for name in ("client_secret.json", "secrets.yaml", "token", "token.json", "github_token", "api-token.txt",
                     "passwords.csv", "release.keystore", "deploy.gpg", "terraform.tfstate", "state.db", "app.sqlite3",
                     "google-credentials.json", "pub.asc"):
            self.assertTrue(F.secret_like(name), name)
        for name in ("tokenizer.py", "password_reset.py", "keyboard.js", "monkey.png", "report.pdf", "config.yaml"):
            self.assertFalse(F.secret_like(name), name)

    def test_turn_files(self):
        proj = TMP / "turnproj"
        for rel in ["old.pdf", "new.pptx", "build/deck.pdf", "a/b/c.png", ".git/index", "node_modules/x.js", "inbox/2026-10-23/in.pdf",
                    "~$new.pptx", ".hidden.txt", "__pycache__/m.pyc", ".claude/settings.json"]:
            (proj / rel).parent.mkdir(parents=True, exist_ok=True)
            (proj / rel).write_text(rel)
        start = time.time() - 60
        os.utime(proj / "old.pdf", (start - 600, start - 600))
        os.utime(proj / "a" / "b" / "c.png", (start + 10, start + 10))
        got, n = F.turn_files(str(proj), start)
        self.assertEqual(sorted(f["p"] for f in got), sorted(["new.pptx", os.path.join("build", "deck.pdf"), os.path.join("a", "b", "c.png")]))
        self.assertEqual((got[-1]["p"], n), (os.path.join("a", "b", "c.png"), 3))              # newest first
        with mock.patch.object(F, "TURN_FILES_MAX", 2):                                       # a long list: the newest, and how many in all
            got, n = F.turn_files(str(proj), start)
            self.assertEqual((len(got), n), (2, 3))
        self.assertEqual(F.turn_files(str(proj), time.time() + 100), ([], 0))
        self.assertEqual(F.turn_files(str(TMP / "no-such"), start), ([], 0))
        at = time.mktime((2026, 10, 23, 12, 40, 0, 0, 0, -1))
        self.assertEqual(F.zip_name(str(proj) + os.sep, at), "turnproj-2026-10-23-1240.zip")
        self.assertEqual([F.size_text(n) for n in (436, 12 * 1024, 2_400_000)], ["436 B", "12 KB", "2.3 MB"])

    def test_turn_files_named(self):
        # a big tree — one project of many repositories (2026-10-31): the walk stops early, but every file the turn's own
        # tools named is in wherever it is (a hidden folder too), and the walk starts from their folders
        proj = TMP / "turnnamed"
        start = time.time() - 60
        for i in range(30):
            old = proj / "zdata" / ("f%02d.csv" % i)
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_text("old")
            os.utime(old, (start - 600, start - 600))
        for rel in ["deep/a/b/edited.py", "deep/a/b/by_command.txt", ".claude/worktrees/x/src/w.py", ".github/ci.yml",
                    "inbox/2026-10-31/photo.jpg", "deep/.env", "deep/~$lock.docx", "node_modules/pkg/patched.js"]:
            (proj / rel).parent.mkdir(parents=True, exist_ok=True)
            (proj / rel).write_text(rel)
        named = ["deep/a/b/edited.py", ".claude/worktrees/x/src/w.py", ".github/ci.yml", "inbox/2026-10-31/photo.jpg",
                 "deep/.env", "deep/~$lock.docx", "node_modules/pkg/patched.js", "../outside.txt", "gone.py", "zdata"]
        want = sorted(os.path.join(*p.split("/")) for p in ["deep/a/b/edited.py", "deep/a/b/by_command.txt",
                                                              ".claude/worktrees/x/src/w.py", ".github/ci.yml",
                                                              "node_modules/pkg/patched.js"])
        with mock.patch.object(F, "SCAN_MAX", 3):
            info = {}
            got, n = F.turn_files(str(proj), start, None, named, info)
            self.assertEqual((sorted(f["p"] for f in got), n, info["cut"]), (want, 5, True))
            got, n = F.turn_files(str(proj), start, None, (), info)           # without them: the walk alone, cut
            self.assertTrue(info["cut"])
            self.assertLess(n, 5)
        info = {}
        got, n = F.turn_files(str(proj), start, None, named, info)
        self.assertEqual((n, info["cut"]), (5, False))                       # the whole walk adds nothing old


class LoadTest(unittest.TestCase):
    def test_linux_memory_limits_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc, cg = Path(tmp) / "proc", Path(tmp) / "cgroup"
            (proc / "self").mkdir(parents=True)
            leaf = cg / "user" / "pult"
            leaf.mkdir(parents=True)
            (proc / "meminfo").write_text("MemTotal: 16777216 kB\nMemAvailable: 12582912 kB\n")
            (proc / "self/cgroup").write_text("0::/user/pult\n")
            (proc / "self/mountinfo").write_text("1 0 0:1 / %s rw - cgroup2 cgroup rw\n" % cg)
            (leaf / "memory.max").write_text("max\n")
            parent = leaf.parent
            (parent / "memory.max").write_text(str(6 << 30))
            (parent / "memory.current").write_text(str(5 << 30))
            (parent / "memory.stat").write_text("inactive_file %d\nshmem %d\n" % (1 << 30, 2 << 30))
            reading = pult_os._linux_memory(proc)
            self.assertEqual(reading, {"mem_total": 6 << 30, "mem_used": 4 << 30, "mem_scope": "limit"})
            # A smaller service limit wins when it leaves less room; shared memory stays counted.
            (leaf / "memory.max").write_text(str(2 << 30))
            (leaf / "memory.current").write_text(str(2 << 30))
            (leaf / "memory.stat").write_text("inactive_file 0\nshmem 1000\n")
            self.assertEqual(pult_os._linux_memory(proc)["mem_total"], 2 << 30)
            (leaf / "memory.max").write_text("max")
            (parent / "memory.max").write_text("max")
            self.assertEqual(pult_os._linux_memory(proc)["mem_total"], 16 << 30)
            # LXC may expose only 'max' but already virtualize meminfo to its outer 8 GiB limit.
            (proc / "meminfo").write_text("MemTotal: 8388608 kB\nMemAvailable: 3145728 kB\n")
            self.assertEqual(pult_os._linux_memory(proc), {"mem_total": 8 << 30, "mem_used": 5 << 30, "mem_scope": "system"})
            (proc / "self/cgroup").write_text("0::/../../outside\n")
            self.assertEqual(pult_os._linux_memory(proc)["mem_total"], 8 << 30)
            (proc / "self/mountinfo").unlink()
            self.assertEqual(pult_os._linux_memory(proc)["mem_used"], 5 << 30)
            (proc / "meminfo").write_text("MemTotal: 8388608 kB\n")
            self.assertIsNone(pult_os._linux_memory(proc))

    def test_memory_unavailable_and_mac(self):
        with mock.patch.object(pult_os, "KIND", "windows"):
            self.assertIsNone(pult_os.memory())
        with mock.patch.object(pult_os, "KIND", "linux"), mock.patch.object(pult_os, "_linux_memory", side_effect=OSError):
            self.assertIsNone(pult_os.memory())
        with mock.patch.object(pult_os, "KIND", "mac"), mock.patch.object(pult_os, "run", return_value="8589934592\n25\n"):
            self.assertEqual(pult_os.memory()["mem_used"], 6 << 30)

    def test_power_mac_linux_windows(self):
        # the battery (2026-11-12): pmset's states, a laptop's sysfs (a mouse's battery is not the machine's), Windows'
        # status; a machine without a battery — a Mac mini, a server, a desktop — says nothing
        mp = pult_os.mac_power
        batt = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=36372579)\t%s present: true"
        ac = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=36372579)\t%s present: true"
        self.assertEqual(mp(batt % "72%; discharging; 3:20 remaining"), {"src": "batt", "pct": 72, "charging": False, "left": 12000})
        self.assertEqual(mp(batt % "72%; discharging; (no estimate)"), {"src": "batt", "pct": 72, "charging": False, "left": None})
        self.assertEqual(mp(ac % "85%; charging; 1:05 remaining"), {"src": "ac", "pct": 85, "charging": True, "left": 3900})
        self.assertEqual(mp(ac % "98%; finishing charge; 0:12 remaining"), {"src": "ac", "pct": 98, "charging": True, "left": 720})
        self.assertEqual(mp(ac % "100%; charged; 0:00 remaining"), {"src": "ac", "pct": 100, "charging": False, "left": None})
        self.assertEqual(mp(ac % "80%; AC attached; not charging"), {"src": "ac", "pct": 80, "charging": False, "left": None})
        self.assertIsNone(mp("Now drawing from 'AC Power'\n"))
        self.assertIsNone(mp(None))
        with mock.patch.object(pult_os, "KIND", "mac"), mock.patch.object(pult_os, "run", return_value=None):
            self.assertIsNone(pult_os.power())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def dev(name, **files):
                (root / name).mkdir()
                for k, v in files.items():
                    (root / name / k).write_text("%s\n" % v)
            self.assertIsNone(pult_os.linux_power(root))
            dev("hid-mouse-battery", type="Battery", scope="Device", capacity=5, status="Discharging")
            self.assertIsNone(pult_os.linux_power(root))
            self.assertIsNone(pult_os.linux_health(root))
            dev("AC", type="Mains", online=0)
            dev("BAT0", type="Battery", capacity=47, status="Discharging", energy_now=23500000, energy_full=50000000,
                energy_full_design=57000000, power_now=9400000, cycle_count=310)
            self.assertEqual(pult_os.linux_power(root), {"src": "batt", "pct": 47, "charging": False, "left": 9000})
            (root / "AC" / "online").write_text("1\n")
            (root / "BAT0" / "status").write_text("Charging\n")
            self.assertEqual(pult_os.linux_power(root), {"src": "ac", "pct": 47, "charging": True, "left": 10148})
            self.assertEqual(pult_os.linux_health(root), {"cycles": 310, "health": 88})
            (root / "BAT0" / "status").write_text("Full\n")
            self.assertEqual(pult_os.linux_power(root), {"src": "ac", "pct": 47, "charging": False, "left": None})
        self.assertEqual(pult_os.win_power(0, 1, 40, 5400), {"src": "batt", "pct": 40, "charging": False, "left": 5400})
        self.assertEqual(pult_os.win_power(1, 8, 64, 0xFFFFFFFF), {"src": "ac", "pct": 64, "charging": True, "left": None})
        self.assertIsNone(pult_os.win_power(1, 128, 255, 0xFFFFFFFF))      # no system battery
        self.assertIsNone(pult_os.win_power(1, 255, 255, 0xFFFFFFFF))      # the system can't tell
        js = {"SPPowerDataType": [{"sppower_battery_charge_info": {"sppower_battery_state_of_charge": 71},
                                   "sppower_battery_health_info": {"sppower_battery_cycle_count": 221, "sppower_battery_health": "Good",
                                                                   "sppower_battery_health_maximum_capacity": "87 %"}}]}
        self.assertEqual(pult_os.mac_health(json.dumps(js)), {"cycles": 221, "health": 87})
        self.assertIsNone(pult_os.mac_health(json.dumps({"SPPowerDataType": [{"sppower_ac_charger_watts": "30"}]})))
        self.assertIsNone(pult_os.mac_health("not json"))

    def test_machine_name(self):
        # the machine by its name (2026-11-12): a Mac's without whose it is, a server's host name, Windows' own
        self.assertEqual(pult_os.short_name("Anna’s MacBook Air"), "MacBook Air")
        self.assertEqual(pult_os.short_name("Anna's  Mac mini "), "Mac mini")
        self.assertEqual(pult_os.short_name("homelab"), "homelab")
        self.assertEqual(pult_os.short_name("Студия (офис)"), "Студия (офис)")
        self.assertEqual(len(pult_os.short_name("x" * 90)), 40)
        with mock.patch.object(pult_os, "KIND", "mac"), mock.patch.object(pult_os, "run", return_value="Anna’s MacBook Pro\n"):
            self.assertEqual(pult_os.machine_name(), "MacBook Pro")
        with mock.patch.object(pult_os, "KIND", "linux"), mock.patch.object(pult_os.platform, "node", return_value="homelab.lan"):
            self.assertEqual(pult_os.machine_name(), "homelab")
        with mock.patch.object(pult_os, "KIND", "windows"), mock.patch.dict(os.environ, {"COMPUTERNAME": "DESKTOP-7F3K"}):
            self.assertEqual(pult_os.machine_name(), "DESKTOP-7F3K")
        with mock.patch.object(pult_os, "KIND", "mac"), mock.patch.object(pult_os, "run", return_value="8589934592\n"):
            self.assertIsNone(pult_os.memory())

    def test_ps_rows(self):
        # macOS ps: a comma as the decimal mark (a locale), days in the elapsed time, minutes past 60 in the processor
        # time, a newline in the arguments written as \012; a line that isn't a process is skipped
        out = ("  100     1   501  12,5  2048 04-08:00:09 222:47.19 /x/claude --a\n"
               "  101   100   501   0.0   512    02:03   0:00.01 /bin/sh -c echo a\\012b\n  oops\n")
        rows = pult_os.ps_rows(out, 1e6, 501)
        self.assertEqual(sorted(rows), [100, 101])
        self.assertEqual((rows[100]["cpu"], rows[100]["mem"], rows[100]["mine"]), (12.5, 2048 * 1024, True))
        self.assertAlmostEqual(rows[100]["cpu_time"], 222 * 60 + 47.19)
        self.assertAlmostEqual(rows[100]["started"], 1e6 - (4 * 86400 + 8 * 3600 + 9))
        self.assertEqual(rows[101]["cmd"], "/bin/sh -c echo a\nb")
        self.assertEqual(pult_os.clock("1:02:03"), 3723)

    def test_session(self):
        procs = fprocs()
        kids = L.children(procs)
        s = L.session(procs, 100, kids, 8, [{"id": "b1", "type": "shell", "command": HEAVY}])
        self.assertEqual((s["cpu"], s["cores"], s["n"]), (round(124 / 8, 1), 1.2, 6))
        self.assertFalse(s["idle"])
        heavy, mcp, ls = s["cmds"]                        # the busiest first; the quiet MCP server is not listed
        self.assertEqual((heavy["text"], heavy["bg"], heavy["claude"], heavy["cpu"]), (HEAVY, "b1", True, 12.5))
        self.assertEqual(heavy["cpu_time"], 601)
        self.assertEqual((mcp["text"], mcp["claude"]), ("node server.js", False))     # no arguments: they may hold keys
        self.assertEqual((ls["text"], ls["bg"]), ("ls -la", None))
        self.assertTrue(L.session(procs, 200, kids, 8)["idle"])
        # the same command quoted another way is still found; a command that isn't running is not
        procs[106] = fshell(100, "echo   'all done'")
        self.assertEqual(L.find(procs, 100, L.children(procs), 'echo "all done"'), 106)
        self.assertIsNone(L.find(procs, 100, kids, "make all"))

    def test_task(self):
        procs = fprocs()
        kids = L.children(procs)
        b = {"id": "b1", "type": "shell", "description": "Тяжёлый расчёт", "command": HEAVY}
        x = L.task(procs, 100, kids, 8, b, seen=5.0)
        self.assertEqual((x["what"], x["cmd"], x["found"]), ("Тяжёлый расчёт", HEAVY, True))
        self.assertEqual(x["since"], procs[101]["started"])          # the process's own start, not when Pult saw it
        self.assertEqual((x["cpu"], x["cores"], x["mem"], x["peak"]), (12.5, 1.0, (10 << 20) + (1 << 30),
                                                                       (10 << 20) + (3 << 29)))
        self.assertEqual(x["cpu_time"], 601)
        self.assertFalse(L.task(procs, 100, kids, 8, dict(b, command="make all"))["found"])
        sub = L.task(procs, 100, kids, 8, {"id": "a1", "type": "subagent", "description": "Обзор кода"}, seen=5.0)
        self.assertEqual((sub["remote"], sub["since"], sub["what"]), (True, 5.0, "Обзор кода"))

    def test_claude_args(self):
        self.assertTrue(L.is_claude(CLAUDE))
        self.assertFalse(L.is_claude("/x/claude-code/node x"))
        # a path with a space (a home folder with one) — when it is a file; claude.exe (review 2026-10-27, М16)
        spaced = TMP / "with space" / "claude"
        spaced.parent.mkdir(exist_ok=True)
        spaced.write_text("")
        self.assertTrue(L.is_claude("%s --resume x" % spaced))
        self.assertTrue(L.is_claude("C:/Users/x/claude.exe --resume x"))
        self.assertFalse(L.is_claude("/usr/bin/python3 %s" % spaced.parent))
        self.assertFalse(L.is_claude("/usr/bin/python3 /x/claude --resume x"))
        self.assertEqual(L.session_arg(CLAUDE + " --resume=" + SID), SID)
        self.assertEqual(L.session_arg(CLAUDE + " --session-id " + SID + " --x"), SID)
        self.assertIsNone(L.session_arg(CLAUDE))
        self.assertIsNone(L.bash_command("/bin/sh -c eval 'x'"))     # eval, but not Claude's shell


class AttnTest(unittest.TestCase):
    """Whose move (pult_attn) and the model's reading of a result (pult_brief) — without the daemon."""

    class Store(dict):
        def put(self, k, v):
            self[k] = json.loads(json.dumps(v))

    def test_state(self):
        rec = {"seen": False, "you": True, "fail": None}
        self.assertEqual(A.state(["q"], True, [], rec), "ask")             # a question beats everything
        self.assertEqual(A.state([], True, [], rec), "work")
        self.assertEqual(A.state([], False, [{"id": "b"}], rec), "bg")     # Claude goes on by itself
        self.assertEqual(A.state([], False, [], rec), "you")
        # a plain report is the owner's move too, till they put it away themselves (2026-10-30): no more "done"
        self.assertEqual(A.state([], False, [], dict(rec, you=False, model=True)), "you")
        self.assertEqual(A.state([], False, [], dict(rec, fail="rate_limit")), "fail")
        self.assertEqual(A.state([], False, [{"id": "b"}], dict(rec, fail="rate_limit")), "fail")
        self.assertEqual(A.state([], False, [], dict(rec, seen=True)), "idle")
        self.assertEqual(A.state([], False, [], None), "idle")
        self.assertNotIn("done", A.ORDER)
        # what waits for the owner, for "While you were away": a report as much as a question; not one Claude went on
        # from by itself (a background task), nor one put away; a failure always
        self.assertTrue(A.waiting(dict(rec, waits=True, you=False, model=True)))
        self.assertFalse(A.waiting(dict(rec, waits=False, you=False)))
        self.assertFalse(A.waiting(dict(rec, waits=True, seen=True)))
        self.assertTrue(A.waiting(dict(rec, waits=False, fail="rate_limit")))
        self.assertTrue(A.waiting(rec))                                     # kept from before: "you" stands in
        self.assertFalse(A.waiting(None))

    def test_outcomes(self):
        st = self.Store()
        a = A.Attn(st)
        r = a.finished("s1", "-p", 30, "Готово.", "Готово.", waits=True)
        self.assertEqual((r["you"], r["seen"], r["model"]), (True, False, False))
        self.assertIsNone(a.briefed("s1", r["ts"] - 1, {"line": "x", "you": False, "need": ""}, True))   # an older result
        a.briefed("s1", r["ts"], {"line": "Отчёт готов", "you": False, "need": ""}, True)
        self.assertEqual((a.rec["s1"]["you"], A.state([], False, [], a.rec["s1"])), (False, "you"))   # no call, still waits
        a.briefed("s1", r["ts"], {"line": "Нужен выбор", "you": True, "need": "Выбери А или Б"}, True)
        self.assertEqual((a.rec["s1"]["need"], A.state([], False, [], a.rec["s1"])), ("Выбери А или Б", "you"))
        r2 = a.finished("s2", "-p", 10, "Жду ревью.", "Жду ревью.", waits=False)       # a background task runs
        a.briefed("s2", r2["ts"], {"line": "Жду ревью", "you": True, "need": "?"}, False)
        self.assertEqual((a.rec["s2"]["you"], a.rec["s2"]["need"]), (False, ""))
        self.assertTrue(a.seen("s1"))
        self.assertFalse(a.seen("s1"))                                               # once
        self.assertEqual(a.day_of("-p"), [2, 40])
        b = A.Attn(st)                                                                # a restart keeps it all
        self.assertTrue(b.rec["s1"]["seen"])
        self.assertEqual(b.day_of("-p"), [2, 40])
        b.finished("s3", "-p", 5, "", "", True, now=time.time() + A.KEEP + 10)       # three days later: what was put away goes;
        self.assertEqual(set(b.rec), {"s2", "s3"})                                    # what still waits stays — only the owner puts it away
        self.assertEqual([e[2] for e in b.log], ["s3"])                               # the log forgets after three days all the same
        b.finished("s4", "-p", 5, "", "", True, now=time.time() + A.KEEP_MINE + 10)   # a month untouched: the store lets it go
        self.assertEqual(set(b.rec), {"s3", "s4"})
        w = b.finished("s5", "-p", 5, "", "", True, watched=True)                    # watched it end at the computer: no call,
        self.assertEqual((w["seen"], w["paged"], A.state([], False, [], w)), (False, True, "you"))   # it waits all the same

    def test_log_and_replies(self):
        a = A.Attn(self.Store())
        r = a.finished("s1", "-p", 30, "", "Готово.", waits=True, now=1000)
        a.finished("s2", "-q", 10, "", "Отчёт.", waits=False, now=1010)
        a.briefed("s1", r["ts"], {"line": "Два варианта", "you": True, "need": "Выбери", "replies": ["А", "Б"]}, True)
        self.assertEqual(a.rec["s1"]["replies"], ["А", "Б"])
        self.assertEqual([(e[2], e[3], e[4]) for e in a.since(999)], [("s1", "Два варианта", True), ("s2", "Отчёт.", False)])
        self.assertEqual(a.since(1005), [a.log[1]])
        a.resume["s1"] = 2000
        a.finished("s1", "-p", 5, "", "Дальше.", waits=True, now=1020)               # a new outcome: the old plan is moot
        self.assertNotIn("s1", a.resume)
        # which ready reply the owner sent, or their own words — once per outcome: the app's message and the
        # session's prompt hook both bring the same answer
        r = a.finished("s1", "-p", 5, "", "Два пути.", waits=True, now=1030)
        a.briefed("s1", r["ts"], {"line": "Два пути", "you": True, "need": "", "replies": ["Да, выпускай", "Б — позже"]}, True)
        self.assertEqual(a.judge("s1", "  Б —  позже "), "tapped 2 of 2")
        self.assertIsNone(a.judge("s1", "Б — позже"))
        self.assertTrue(A.Attn(a.store).rec["s1"]["judged"])                          # kept over a restart
        self.assertIsNone(a.judge("s2", "да"))                                        # it offered none
        r = a.finished("s1", "-p", 5, "", "Ещё.", waits=True, now=1040)
        a.briefed("s1", r["ts"], {"line": "Ещё", "you": True, "need": "", "replies": ["Да", "Нет"]}, True)
        self.assertEqual(a.judge("s1", "да, но в новой сессии"), "own words, 2 offered")

    def test_order(self):
        rows = [{"state": "idle", "ts": 5}, {"state": "work", "since": 9}, {"state": "you", "since": 7},
                {"state": "you", "since": 3}, {"state": "idle", "ts": 8}, {"state": "fail", "since": 6}]
        self.assertEqual([(r["state"], r.get("since") or r.get("ts")) for r in A.sort_rows(rows)],
                         [("fail", 6), ("you", 3), ("you", 7), ("work", 9), ("idle", 8), ("idle", 5)])
        self.assertTrue(A.resting({"state": "idle", "ts": time.time() - A.RECENT - 1}))
        self.assertFalse(A.resting({"state": "idle", "ts": time.time()}))
        self.assertFalse(A.resting({"state": "you", "ts": 0}))

    def test_brief_parse(self):
        res = types.SimpleNamespace(is_error=False, structured_output={"line": "  Готово:  всё  ", "you": False, "need": "x"})
        self.assertEqual(B.parse(res), {"line": "Готово: всё", "you": False, "need": "", "replies": [], "kinds": []})
        res = types.SimpleNamespace(is_error=False, structured_output=None,
                                    result='Вот: {"line": "Нужен ключ", "you": true, "need": "pult stt"}')
        self.assertEqual(B.parse(res), {"line": "Нужен ключ", "you": True, "need": "pult stt", "replies": [], "kinds": []})
        for bad in (None, types.SimpleNamespace(is_error=True), types.SimpleNamespace(is_error=False, structured_output={"line": "", "you": True}),
                    types.SimpleNamespace(is_error=False, structured_output={"line": "a", "you": "да"}, result="")):
            self.assertIsNone(B.parse(bad))
        self.assertLessEqual(len(B.parse(types.SimpleNamespace(is_error=False, structured_output={"line": "я" * 300, "you": False, "need": ""}))["line"]), B.KEEP_MAX)
        # a line a little over the asked length stays whole; a much longer one ends after a whole word
        line = "Проверка блокировки прошла: Пульт зовёт туда, где ты. Оба случая подтверждены вживую, факт записан в документ."
        self.assertEqual(B.parse(types.SimpleNamespace(is_error=False, structured_output={"line": line, "you": False, "need": ""}))["line"], line)
        self.assertEqual(B.clip("один два три четыре пять шесть", 20), "один два три четыре…")   # ends at a word: kept
        self.assertEqual(B.clip("один два три четыре пять", 17), "один два три…")                 # inside a word: back
        self.assertEqual(B.first_sentence("**Готово.** Отчёт `report.md` собран. Дальше…"), "Готово.")
        self.assertEqual(B.first_sentence("```\ncode\n```\nНет точки"), "Нет точки")
        req = B.request("сделай", "н" * 4000 + "КОНЕЦ" + "к" * 4000, ["Сборка"])
        self.assertNotIn("КОНЕЦ", req)                                  # a long message: its start and its end
        self.assertIn("…", req)
        self.assertTrue(req.rstrip().endswith("</background_tasks_running>"))
        self.assertLess(len(req), B.REPLY_MAX + 1000)
        res = types.SimpleNamespace(is_error=False, structured_output={"line": "Два варианта", "you": True, "need": "Выбери",
                                    "replies": ["А — в памяти", "А — в памяти", "  ", "Б — " + "в" * 80, "В", "Г"]})
        self.assertEqual(B.parse(res)["replies"], ["А — в памяти", "Б — " + "в" * 35 + "…", "В"])   # clipped, no repeats, three
        res.structured_output["you"] = False
        self.assertEqual(B.parse(res)["replies"], [])                     # only when Claude waits for the owner
        # what Claude waits for comes as a list, and the "needed" line and the buttons are made from it by rule (the
        # owner, 2026-11-27: "the choices aren't always consistent, sometimes I can't make a full choice")
        def out(asks, replies=("Да, оба", "Нет"), **kw):
            return B.parse(types.SimpleNamespace(is_error=False, structured_output={
                "line": "Итог", "you": True, "asks": [{"what": x[0], "kind": x[1]} if isinstance(x, tuple) else x for x in asks],
                "replies": list(replies)}), **kw)
        b = out([("Решить, выпускать ли 0.9.17", "choice")])
        self.assertEqual((b["need"], b["replies"], b["kinds"]), ("Решить, выпускать ли 0.9.17", ["Да, оба", "Нет"], ["choice"]))
        b = out([("Решить, запускать ли миграцию.", "choice"), ("Решить, удалять ли старую таблицу", "choice")])
        self.assertEqual(b["need"], "1) Решить, запускать ли миграцию; 2) Решить, удалять ли старую таблицу")   # numbered: two things
        self.assertEqual(b["replies"], ["Да, оба", "Нет"])               # the model's: each answers both
        b = out([("Запустить скрипт в Терминале", "step"), ("Решить, выкладывать ли", "choice")])
        self.assertEqual(b["replies"], ["Да, оба", "Нет"])               # a thing to do beside a decision: the decision's
        for kind in ("own", "pick"):
            b = out([("Решить, выкладывать ли", "choice"), ("Прислать фото микросхемы", kind)], done="Готово")
            self.assertEqual((b["replies"], b["kinds"]), (["Да, оба", "Нет"], ["choice", kind]))   # the decision's; the rest — in the line
            self.assertEqual(b["need"], "1) Решить, выкладывать ли; 2) Прислать фото микросхемы")
            # nothing to decide by a tap: no buttons, whatever the model gave — alone or beside a thing to do by hand
            self.assertEqual(out([("Прислать фото микросхемы", kind)], done="Готово")["replies"], [])
            self.assertEqual(out([("Запустить скрипт", "step"), ("Прислать фото микросхемы", kind)], done="Готово")["replies"], [])
        b = out([("Запустить скрипт в Терминале", "step"), ("Нажать «Поставить»", "step")], done="Готово")
        self.assertEqual(b["replies"], ["Готово"])                        # only things to do by hand: the one reply
        self.assertEqual(out([("Запустить скрипт", "step")])["replies"], [])            # no word for it — no button
        b = out([("Решить, выкладывать ли", "choice"), ("Решить, выкладывать ли", "choice"), ("x", "what?"), ("", "own"), "мусор"])
        self.assertEqual((b["need"], b["kinds"]), ("Решить, выкладывать ли", ["choice"]))       # repeats and broken entries dropped
        self.assertEqual(len(out([("Шаг %d" % i, "step") for i in range(9)])["kinds"]), B.ASKS)
        self.assertLessEqual(len(out([("ш" * 200, "step")] * 1 + [("щ" * 200, "step")])["need"]), B.NEED_MAX)
        res.structured_output.update(you=False, asks=[{"what": "Решить", "kind": "choice"}])
        self.assertEqual((B.parse(res)["need"], B.parse(res)["kinds"]), ("", []))       # Claude doesn't wait: no list
        self.assertEqual(I.T("brief.done", "ru"), "Готово")
        o = B.options("ru", TMP)
        self.assertEqual(o.output_format["schema"]["required"], ["line", "you", "asks", "replies"])
        self.assertEqual(o.output_format["schema"]["properties"]["asks"]["items"]["properties"]["kind"]["enum"], list(B.KINDS))
        self.assertEqual((o.model, o.tools, o.setting_sources), ("haiku", [], []))
        self.assertIn("Russian", o.system_prompt)
        self.assertIn("no-session-persistence", o.extra_args)


class TagsTest(unittest.TestCase):
    """Task tags (stage T, pult_tags): names, the owner's hashtags, the project's list and its limits, the hints."""

    VOCAB = [{"n": "Прошивка", "c": 0, "topics": [{"n": "Калибровка"}, {"n": "Wi-Fi"}]},
             {"n": "Корпус", "c": 1, "topics": [{"n": "Прочность"}]}]

    def test_hashtag(self):
        # T3 (Q94): a tag under a result as Telegram writes a hashtag — lower case, words through "_", only letters,
        # digits and "_"; the owner's own #tag parser reads it back; nothing without a letter
        self.assertEqual(G.hashtag("Датчик филамента"), "#датчик_филамента")
        self.assertEqual(G.hashtag("Обновление  по сети!"), "#обновление_по_сети")
        self.assertEqual((G.hashtag("Wi-Fi"), G.hashtag("3D-печать")), ("#wi_fi", "#3d_печать"))
        self.assertEqual((G.hashtag("2026"), G.hashtag(""), G.hashtag(None)), (None, None, None))
        self.assertEqual(G.hashtags("снова " + G.hashtag("Датчик филамента")), ["датчик филамента"])

    def test_names(self):
        self.assertEqual(G.norm("  калибровка   стола "), "Калибровка стола")
        self.assertEqual(G.norm("#тёмная_тема"), "Тёмная тема")
        self.assertEqual(G.norm("«Выпуск»."), "Выпуск")
        self.assertEqual(G.norm("Метка «в фоне»"), "Метка «в фоне»")         # a quote that closes one inside stays
        self.assertEqual(G.norm("Node.js"), "Node.js")                     # a name with a dot is a name
        self.assertEqual((G.norm("ASP.NET"), G.norm("GPT-4.1")), ("ASP.NET", "GPT-4.1"))
        for bad in ("", "  ", "src/app.js", "runout.c", "C:\\work", "#", "—", "README.md", "pult_tags.py", "`CHANGELOG.md`"):
            self.assertIsNone(G.norm(bad), bad)                            # files and paths are never tags
        long = G.norm("очень длинное название раздела проекта", G.SEC_LEN)
        self.assertLessEqual(len(long), G.SEC_LEN)
        self.assertTrue("очень длинное название раздела проекта".lower().startswith(long.lower()))
        self.assertEqual(G.key("Тёмная  Тема"), G.key("темная_тема"))

    def test_hashtags(self):
        self.assertEqual(G.hashtags("Почини #калибровка и #тёмная_тема, issue #123, # Заголовок, a#b, &#39; #калибровка"),
                         ["калибровка", "тёмная тема"])
        self.assertEqual(G.hashtags("#один #два #три"), ["один", "два"])       # two at most: a section and a topic
        self.assertEqual(G.hashtags("без тегов"), [])

    def test_place(self):
        v = self.VOCAB
        self.assertEqual(G.find(v, "калибровка")[0], "topic")
        self.assertEqual(G.find(v, "КОРПУС")[1]["n"], "Корпус")
        self.assertIsNone(G.find(v, "Маркетинг"))
        # the list's own spelling; a new section or topic is marked as new
        self.assertEqual(G.place(v, {"sec": "прошивка", "topic": "wi-fi"}), ("Прошивка", "Wi-Fi", False, False))
        self.assertEqual(G.place(v, {"sec": "Корпус", "topic": "Крепления"}), ("Корпус", "Крепления", False, True))
        self.assertEqual(G.place(v, {"sec": "Маркетинг", "topic": "Выставка"}), ("Маркетинг", "Выставка", True, True))
        # the limits: past SEC_MAX the task keeps its tags (or gets none); past TOPIC_MAX — its topic in that section
        full = [{"n": "Р%d" % i, "c": i, "topics": []} for i in range(G.SEC_MAX)]
        self.assertIsNone(G.place(full, {"sec": "Новый", "topic": "x"}))
        self.assertEqual(G.place(full, {"sec": "Новый", "topic": "x"}, {"sec": "Р1", "topic": None}), ("Р1", None, False, False))
        crowded = [{"n": "Прошивка", "c": 0, "topics": [{"n": "Т%d" % i} for i in range(G.TOPIC_MAX)]}]
        self.assertEqual(G.place(crowded, {"sec": "Прошивка", "topic": "Ещё"}, {"sec": "Прошивка", "topic": "Т3"}),
                         ("Прошивка", "Т3", False, False))
        self.assertEqual(G.place(crowded, {"sec": "Прошивка", "topic": "Ещё"}), ("Прошивка", None, False, False))

    def test_resolve(self):
        # T2: an old name — renamed or merged by the owner — lands on the tag that took its place, along a chain; a
        # name in the list is itself; the model's and a hashtag's words go through it
        v = self.VOCAB
        alias = {("сеть", ""): ("Связь", None), ("связь", ""): ("Прошивка", None),          # Сеть → Связь → Прошивка
                 ("прошивка", "обновление по сети"): ("Прошивка", "Wi-Fi"),
                 ("корпус", "рама"): ("Корпус", "Прочность")}
        self.assertEqual(G.resolve(v, alias, "Сеть", "калибровка"), ("Прошивка", "калибровка"))
        self.assertEqual(G.resolve(v, alias, "Прошивка", "Обновление по сети"), ("Прошивка", "Wi-Fi"))
        self.assertEqual(G.resolve(v, alias, "сеть", "Обновление по сети"), ("Прошивка", "Wi-Fi"))
        self.assertEqual(G.resolve(v, alias, "Корпус", "Крепления"), ("Корпус", "Крепления"))      # no alias: as it is
        self.assertEqual(G.resolve(v, None, "Сеть", None), ("Сеть", None))
        self.assertEqual(G.place(v, {"sec": "Сеть", "topic": "Обновление по сети"}, alias=alias), ("Прошивка", "Wi-Fi", False, False))
        self.assertEqual(G.place(v, {"sec": "Корпус", "topic": "рама"}, alias=alias), ("Корпус", "Прочность", False, False))
        self.assertEqual(G.find(v, "обновление_по_сети", alias)[2]["n"], "Wi-Fi")
        self.assertEqual(G.find(v, "Сеть", alias)[1]["n"], "Прошивка")
        self.assertIsNone(G.find(v, "Маркетинг", alias))
        # a live name never follows an alias, even a stale one
        self.assertEqual(G.resolve(v, {("прошивка", ""): ("Корпус", None)}, "Прошивка", None), ("Прошивка", None))

    def test_tidy(self):
        # T2: the model's offers to merge two tags — as the list has them, both of one kind, never kept apart or hidden
        v = [{"n": "Прошивка", "c": 0, "topics": [{"n": "Wi-Fi"}, {"n": "Обновление по сети"}, {"n": "Калибровка"}]},
             {"n": "Корпус", "c": 1, "topics": [{"n": "Прочность"}]}, {"n": "Рама", "c": 2, "topics": []}]
        uses = {("Прошивка", None): 3, ("Прошивка", "Wi-Fi"): 1, ("Прошивка", "Обновление по сети"): 2, ("Корпус", None): 1}
        req = G.tidy_request("Принтер", v, uses, {frozenset({("Корпус", None), ("Рама", None)})})
        for part in ("- Прошивка (3): Wi-Fi (1), Обновление по сети (2), Калибровка (0)", "- Рама (0): —", "- Корпус — Рама"):
            self.assertIn(part, req)
        p = lambda a, b: {"a": {"sec": a[0], "topic": a[1]}, "keep": {"sec": b[0], "topic": b[1]}}
        d = {"pairs": [p(("прошивка", "wi-fi"), ("Прошивка", "обновление по сети")),     # the list's spelling
                       p(("Корпус", ""), ("Рама", "")),                                  # kept apart
                       p(("Прошивка", "Калибровка"), ("Прошивка", "Калибровка")),        # one tag twice
                       p(("Прошивка", ""), ("Корпус", "Прочность")),                     # a section and a topic
                       p(("Прошивка", "Нет такой"), ("Прошивка", "Калибровка")),         # not in the list
                       p(("Прошивка", "Калибровка"), ("Прошивка", "Wi-Fi"))]}            # Wi-Fi is in a pair already
        kept = {frozenset({("Корпус", None), ("Рама", None)})}
        self.assertEqual(G.tidy_pairs(d, v, kept), [[("Прошивка", "Wi-Fi"), ("Прошивка", "Обновление по сети")]])
        self.assertEqual(G.tidy_pairs(d, v, kept, {("Прошивка", None)}), [])            # its section hidden
        self.assertEqual(G.tidy_pairs(d, v), [[("Прошивка", "Wi-Fi"), ("Прошивка", "Обновление по сети")], [("Корпус", None), ("Рама", None)]])
        for bad in (None, "x", {}, {"pairs": "x"}, {"pairs": [1, None]}):
            self.assertEqual(G.tidy_pairs(bad, v), [], bad)
        self.assertNotEqual(G.sig(v), G.sig(v[:2]))
        self.assertEqual(G.sig(v), G.sig(list(reversed(v))))
        o = G.options("ru", TMP, G.TIDY_SYSTEM, G.TIDY_SCHEMA)
        self.assertIn("never a section and a topic", o.system_prompt)
        self.assertEqual(o.output_format["schema"]["required"], ["pairs"])

    def test_batch_and_list(self):
        # T2: the project's earlier tasks in batches — the title, the first request (unless it is the title), the last
        # thing Claude said; the answer only for the batch's own ids; a new list for "Sort them again"
        tasks = [{"id": "1", "title": "Продолжение работы", "ask": "продолжаем", "said": "Готово: " + "датчик " * 80},
                 {"id": "2", "title": "Калибровка стола", "ask": "Калибровка стола", "said": ""}]
        req = G.batch_request("Принтер", self.VOCAB, tasks, ["firmware"])
        for part in ('<task id="1">', "<title>Продолжение работы</title>", "<request>продолжаем</request>", "<claude>Готово: датчик",
                     "<top_folders>firmware</top_folders>", "- Прошивка: Калибровка, Wi-Fi"):
            self.assertIn(part, req)
        self.assertEqual(req.count("<request>"), 1)                                   # the second asks what its title says
        self.assertLessEqual(len(req.split("<claude>")[1].split("</claude>")[0]), G.SAID_LEN)
        d = {"tasks": [{"id": "1", "sec": "прошивка", "topic": "датчики"}, {"id": "1", "sec": "Корпус", "topic": ""},
                       {"id": "9", "sec": "Чужое", "topic": ""}, {"id": "2", "sec": "src/x.py", "topic": "x"}, "x"]}
        self.assertEqual(G.batch_tags(d, {"1", "2"}), {"1": {"sec": "Прошивка", "topic": "Датчики"}})
        for bad in (None, "x", {}, {"tasks": "x"}):
            self.assertEqual(G.batch_tags(bad, {"1"}), {}, bad)
        own = [{"n": "Голос", "topics": [{"n": "Порог"}]}]
        req = G.list_request("Принтер", "# Принтер\n" + "я" * 5000, "", ["Задача %d" % i for i in range(60)], own, ["firmware"])
        self.assertIn("- Задача 39", req)
        self.assertNotIn("- Задача 40", req)                                          # the latest 40 titles
        self.assertNotIn("<claude_md>", req)
        self.assertIn("- Голос: Порог", req)
        self.assertLess(len(req), G.DOC_LEN + 2000)
        got = G.new_list({"secs": [{"n": "прошивка", "topics": ["калибровка", "Прошивка", "калибровка", "Wi-Fi"]},
                                   {"n": "Прошивка", "topics": ["Другое"]}, {"n": "src/app.js", "topics": []},
                                   {"n": "Корпус", "topics": "x"}] + [{"n": "Р%d" % i, "topics": []} for i in range(20)]})
        self.assertEqual(got[:2], [("Прошивка", ["Калибровка", "Wi-Fi"]), ("Корпус", [])])
        self.assertEqual(len(got), G.SEC_MAX)
        self.assertEqual(G.new_list(None), [])
        o = G.options("ru", TMP, G.BATCH_SYSTEM.format(lang="Russian", sec_max=G.SEC_MAX), G.BATCH_SCHEMA)
        self.assertIn("every task of the batch, once", o.system_prompt)
        self.assertNotIn("{", o.system_prompt.split("Answer with JSON only:")[0])        # every placeholder filled

    def test_examples(self):
        # T2, the last step: the owner's choices go to the model as examples — a task a line, its request when it says
        # more than the title; in the request of a task's tags, of a batch, of a new list, and of the result line's call
        ex = [{"title": "Датчик двери: пауза", "ask": "сделай паузу по датчику двери", "sec": "Электроника", "topic": "Датчики"},
              {"title": "Калибровка стола", "ask": "Калибровка стола", "sec": "Прошивка", "topic": None}]
        self.assertEqual(G.examples_text(ex), '- "Датчик двери: пауза" (сделай паузу по датчику двери) → Электроника / Датчики\n'
                                              '- "Калибровка стола" → Прошивка')
        block = "<owner_examples>\n" + G.examples_text(ex) + "\n</owner_examples>"
        self.assertIn(block, G.request("Принтер", self.VOCAB, prompt="x", examples=ex))
        self.assertNotIn("<owner_examples>", G.request("Принтер", self.VOCAB, prompt="x"))
        self.assertIn(block, G.batch_request("Принтер", self.VOCAB, [{"id": "1", "title": "t"}], examples=ex))
        self.assertIn(block, G.list_request("Принтер", "", "", ["t"], [], examples=ex))
        ctx = {"project": "Принтер", "vocab": self.VOCAB, "paths": [], "cur": None, "dirs": [], "examples": ex}
        self.assertIn(block, B.request("сделай", "готово", [], ctx))
        self.assertIn("The owner's examples", G.RULES)
        self.assertIn("<owner_examples>", B.options("ru", TMP, tags=True).system_prompt)

    def test_fresh_and_parse(self):
        now = time.time()
        self.assertTrue(G.is_fresh({"own": False, "ts": now - 60}, 1, now))
        self.assertFalse(G.is_fresh({"own": True, "ts": now - 60}, 1, now))           # the owner's: never new
        self.assertFalse(G.is_fresh({"own": False, "ts": now - 60}, 2, now))          # a second task has it
        self.assertFalse(G.is_fresh({"own": False, "ts": now - G.FRESH - 1}, 1, now))   # a day old
        self.assertEqual(G.parse({"sec": "прошивка", "topic": "Прошивка"}), {"sec": "Прошивка", "topic": None})
        self.assertEqual(G.parse({"sec": "Голос", "topic": ""}), {"sec": "Голос", "topic": None})
        for bad in (None, "x", {}, {"sec": "src/stt.py", "topic": "x"}, {"sec": "", "topic": "Тема"}):
            self.assertIsNone(G.parse(bad), bad)

    def test_hints_and_paths(self):
        root = TMP / "tagproj"
        for d in ("firmware", "marketing", ".git", "node_modules", "inbox"):
            (root / d).mkdir(parents=True, exist_ok=True)
        (root / "README.md").write_text("# x")
        self.assertEqual(G.hints(root), ["firmware", "marketing"])           # no hidden folders, dependencies, inbox
        self.assertEqual(G.hints(TMP / "nowhere"), [])
        tr = TMP / "tagproj.jsonl"
        stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - ago))
        use = lambda ago, *inputs: json.dumps({"type": "assistant", "timestamp": stamp(ago), "message": {"content": [
            {"type": "tool_use", "name": "x", "input": i} for i in inputs]}})
        tr.write_text("\n".join([
            use(500, {"file_path": str(root / "docs" / "old.md")}),                       # before the turn
            use(50, {"file_path": str(root / "firmware" / "runout.c")}, {"command": "make"}),
            use(40, {"path": "marketing/show"}, {"file_path": "/etc/hosts"}),             # outside the project: no
            use(30, {"notebook_path": str(root / "firmware" / "plot.ipynb")}),
            use(20, {"file_path": str(root / "firmware" / "runout.c")}),                  # again: the latest place
            "not json"]) + "\n")
        self.assertEqual(G.turn_paths(tr, time.time() - 100, root),
                         ["marketing/show", "firmware/plot.ipynb", "firmware/runout.c"])
        self.assertEqual(G.turn_paths(TMP / "no.jsonl", 0, root), [])
        req = G.request("Принтер", self.VOCAB, prompt="Добавь датчик", reply="Готово", paths=["firmware/runout.c"],
                        cur={"sec": "Корпус", "topic": "Прочность"}, own="датчики", dirs=["firmware"], title="Датчики двери")
        for part in ("- Прошивка: Калибровка, Wi-Fi", "<current_tags>Корпус / Прочность</current_tags>", "<task_title>Датчики двери</task_title>",
                     "<owner_tag>датчики</owner_tag>", "firmware/runout.c", "<top_folders>firmware</top_folders>", "Добавь датчик"):
            self.assertIn(part, req)
        self.assertIn("(empty", G.request("x", [], prompt="y"))
        o = G.options("ru", TMP)
        self.assertEqual((o.model, o.tools, o.setting_sources), ("haiku", [], []))
        self.assertIn("Russian", o.system_prompt)
        self.assertIn("never after a folder", o.system_prompt)

    def test_brief_asks_for_tags(self):
        # one request per turn: the result line's call asks for the tags too, when they are wanted
        ctx = {"project": "Принтер", "vocab": self.VOCAB, "paths": ["firmware/a.c"], "cur": None, "dirs": []}
        req = B.request("сделай", "готово", [], ctx)
        self.assertIn("<project_tags>", req)
        self.assertNotIn("<project_tags>", B.request("сделай", "готово", []))
        o = B.options("ru", TMP, tags=True)
        self.assertIn("sec", o.output_format["schema"]["required"])
        self.assertNotIn("sec", B.options("ru", TMP).output_format["schema"]["properties"])
        res = types.SimpleNamespace(is_error=False, structured_output={"line": "Готово", "you": False, "need": "",
                                                                      "sec": "прошивка", "topic": "датчики"})
        self.assertEqual(B.parse(res, True)["tags"], {"sec": "Прошивка", "topic": "Датчики"})
        self.assertNotIn("tags", B.parse(res))


class SttTest(unittest.IsolatedAsyncioTestCase):
    """pult_stt: the Groq client on a fake transport — the request, the words, the errors, the proxy fallback."""

    @staticmethod
    def handler(status=200, body=None, raise_=None):
        seen = []

        def h(req):
            seen.append(req)
            if raise_:
                raise raise_
            return httpx.Response(status, json=body if body is not None else {"text": "  сделай   деплой "})
        return seen, httpx.MockTransport(h)

    async def test_transcribe(self):
        seen, tr = self.handler()
        stt = STT.Stt("gsk_test_key_0123456789", transport=tr)
        text = await stt.transcribe(b"OggS" + b"\0" * 50, "audio/ogg", language="ru", prompt="Пульт, деплой.")
        self.assertEqual(text, "сделай деплой")
        req = seen[0]
        self.assertEqual((req.method, str(req.url)), ("POST", STT.BASE + "audio/transcriptions"))
        self.assertEqual(req.headers["authorization"], "Bearer gsk_test_key_0123456789")
        for part in (b'name="model"\r\n\r\n' + STT.MODEL.encode(), b'name="language"\r\n\r\nru',
                     "Пульт, деплой.".encode(), b'filename="voice.ogg"', b"OggS"):
            self.assertIn(part, req.content)
        # the MIME types the app and Telegram report → the container name Groq understands
        self.assertEqual([STT.ext_of(x) for x in ("audio/webm;codecs=opus", "audio/mp4", "voice/file_3.oga", "audio/ogg",
                                                  "x.mp3", "text/plain", None)],
                         ["webm", "m4a", "ogg", "ogg", "mp3", None, None])

    async def test_errors(self):
        async def err(**kw):
            _, tr = self.handler(**kw)
            with self.assertRaises(STT.SttError) as cm:
                await STT.Stt("k" * 24, transport=tr).transcribe(b"x" * 10, "audio/webm")
            return cm.exception
        self.assertEqual((await err(status=401, body={"error": {"message": "Invalid API Key"}})).key, "stt.e.key")
        self.assertEqual((await err(status=429, body={})).key, "stt.e.limit")
        self.assertEqual((await err(status=413, body={})).key, "stt.e.big")
        e = await err(status=400, body={"error": {"message": "file too short"}})
        self.assertEqual((e.key, e.kw), ("stt.e.groq", {"msg": "file too short"}))
        e = await err(raise_=httpx.ConnectError("boom"))
        self.assertEqual((e.key, e.kw), ("stt.e.net", {"why": "ConnectError"}))
        for fail in (httpx.WriteTimeout("t"), httpx.RemoteProtocolError("gone"), httpx.PoolTimeout("t")):   # 0.18.6
            e = await err(raise_=fail)
            self.assertEqual((e.key, e.kw), ("stt.e.net", {"why": type(fail).__name__}))
        with self.assertRaises(STT.SttError) as cm:
            await STT.Stt("k" * 24, transport=self.handler()[1]).transcribe(b"x", "text/plain")
        self.assertEqual(cm.exception.key, "stt.e.format")
        with self.assertRaises(STT.SttError) as cm:
            await STT.Stt("k" * 24, transport=self.handler()[1]).transcribe(b"x" * (STT.MAX_BYTES + 1), "audio/ogg")
        self.assertEqual(cm.exception.key, "stt.e.big")
        for k in ("stt.e.key", "stt.e.limit", "stt.e.big", "stt.e.groq", "stt.e.net", "stt.e.format"):
            self.assertIn(k, I.S)                                   # every reason has words in both languages

    async def test_model_and_prompt(self):
        # large-v3 unless told otherwise; the prompt is cut to Groq's 896 bytes of UTF-8 at a word (a longer one is
        # refused outright — 2026-10-23)
        seen, tr = self.handler()
        self.assertEqual(STT.Stt("k" * 24, transport=tr).model, "whisper-large-v3")
        await STT.Stt("k" * 24, transport=tr, model="whisper-large-v3-turbo").transcribe(b"x" * 10, "audio/webm",
                                                                                          prompt="Пульт, " * 200)
        self.assertIn(b'name="model"\r\n\r\nwhisper-large-v3-turbo', seen[0].content)
        cut = STT.fit("Пульт, " * 200)
        self.assertLessEqual(len(cut.encode()), STT.PROMPT_MAX)
        self.assertGreater(len(cut.encode()), STT.PROMPT_MAX - 20)
        self.assertTrue(cut.endswith("Пульт"), cut[-10:])
        self.assertIn(cut.encode(), seen[0].content)
        self.assertEqual(STT.fit("коротко."), "коротко.")

    def test_scrub(self):
        # Whisper's subtitle credits over silence are cut off the end; the same words inside a sentence stay
        cases = {
            "Продолжение следует...": ("", ["Продолжение следует..."]),
            "Сделай деплой. Продолжение следует...": ("Сделай деплой.", ["Продолжение следует..."]),
            "Посмотри логи. Редактор субтитров А.Семкин Корректор А.Егорова":
                ("Посмотри логи.", ["Редактор субтитров А.Семкин Корректор А.Егорова"]),
            "Привет. Субтитры сделал DimaTorzok": ("Привет.", ["Субтитры сделал DimaTorzok"]),
            "Готово. Спасибо за просмотр! Продолжение следует...":
                ("Готово.", ["Спасибо за просмотр!", "Продолжение следует..."]),
            "Thanks for watching!": ("", ["Thanks for watching!"]),
            "Это продолжение следует логике.": ("Это продолжение следует логике.", []),
            "Посмотри, что следует дальше.": ("Посмотри, что следует дальше.", []),
        }
        for text, want in cases.items():
            self.assertEqual(STT.scrub(text), want, text)
        # 2026-11-21: a 125-s recording came back with the prompt's last sentence at its end and a credit's name in
        # its middle; the prompt's sentences go off the end (three words and more), DimaTorzok goes anywhere
        prompt = I.T("stt.prompt", "ru") + " " + I.T("stt.prompt.words", "ru", words="Орион, Кубер")
        owner = ("Проходил бы направления в Telegram-боте, вебапе, Номерик до 10, ноль, 100, 100. DimaTorzok Я думаю, "
                 "что это очень полезно. Коммит, деплой, хук, сессия, вкладка, Пульт.")
        cases = {
            owner: ("Проходил бы направления в Telegram-боте, вебапе, Номерик до 10, ноль, 100, 100. Я думаю, что это "
                    "очень полезно.", ["DimaTorzok", "Коммит, деплой, хук, сессия, вкладка, Пульт."]),
            "Коммит, деплой, хук, сессия, вкладка, Пульт.": ("", ["Коммит, деплой, хук, сессия, вкладка, Пульт."]),
            "Готово. Claude, VS Code, Telegram, GitHub. Продолжение следует...":
                ("Готово.", ["Claude, VS Code, Telegram, GitHub.", "Продолжение следует..."]),
            "Проверь логи. Ещё слова: Орион, Кубер.": ("Проверь логи.", ["Ещё слова: Орион, Кубер."]),
            "Сделай коммит, деплой, хук.": ("Сделай коммит, деплой, хук.", []),     # not a sentence of the prompt
            "Открой вкладку. Пульт.": ("Открой вкладку. Пульт.", []),               # one word said alone stays
            "Запусти Claude Code": ("Запусти Claude Code", []),
            "Привет, DimaTorzok, как дела?": ("Привет, как дела?", ["DimaTorzok,"]),
        }
        for text, want in cases.items():
            self.assertEqual(STT.scrub(text, prompt), want, text)
        self.assertEqual(STT.scrub(owner)[1], ["DimaTorzok"], "without the prompt only the credit goes")

    async def test_proxy_fallback(self):
        # the proxy route fails → the direct one answers and stays the first choice afterwards
        _, dead = self.handler(raise_=httpx.ProxyError("no proxy"))
        seen, alive = self.handler(status=200, body={"data": []})
        stt = STT.Stt("k" * 24, transport=[dead, alive])
        await stt.check()
        self.assertEqual((stt.cur, len(seen)), (1, 1))
        await stt.check()
        self.assertEqual(len(seen), 2)


class OutboxTest(unittest.IsolatedAsyncioTestCase):
    """The queue in front of Telegram (review 2026-10-27, Т6): every daemon test turns its limits off with a huge rate,
    so here it runs on a clock of its own — a sleep moves the clock, nothing really waits."""

    async def asyncSetUp(self):
        self.now = 1000.0
        real = asyncio.sleep

        async def sleep(s):
            self.now += max(0.0, s)
            await real(0)
        aio = types.SimpleNamespace(**{k: getattr(asyncio, k) for k in dir(asyncio) if not k.startswith("_")})
        aio.sleep = sleep
        clock = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
        clock.monotonic = lambda: self.now
        for name, value in (("asyncio", aio), ("time", clock)):     # the queue's module's own names only: the loop keeps its clock
            patch = mock.patch.object(pult_tg, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def run_box(self, out):
        task = asyncio.get_running_loop().create_task(out.run())
        self.addCleanup(task.cancel)
        return out

    def note(self, done, what, at=None):
        async def fn():
            done.append(what if at is None else (what, round(self.now - at, 2)))
            return what
        return fn

    async def test_burst_then_rate(self):
        # three at once, then one a second; a quiet minute gives three at once again — never more
        out, done = self.run_box(pultd.Outbox(rate=60, burst=3)), []
        await asyncio.wait_for(asyncio.gather(*[out.submit(5, self.note(done, k, 1000.0)) for k in range(5)]), 5)
        self.assertEqual([t for _, t in done], [0, 0, 0, 1, 2])
        self.now += 60
        start, done = self.now, []
        await asyncio.wait_for(asyncio.gather(*[out.submit(5, self.note(done, k, start)) for k in range(4)]), 5)
        self.assertEqual([t for _, t in done], [0, 0, 0, 1])

    async def test_retry_after(self):
        # Telegram asks to wait: the message goes again after the pause and half a second, and what came meanwhile
        # waits too; any other refusal fails that message only
        out, tries, done = self.run_box(pultd.Outbox(rate=6000, burst=100)), [], []

        async def flaky():
            tries.append(self.now)
            if len(tries) == 1:
                raise pultd.TgError("sendMessage", "Too Many Requests", 429, 7)
            done.append(("flaky", self.now))
            return "ok"

        async def refused():
            raise pultd.TgError("sendMessage", "Bad Request: chat not found", 400)
        first = asyncio.ensure_future(out.submit(5, flaky))
        await until(lambda: tries)
        later = asyncio.ensure_future(out.submit(5, self.note(done, "later")))
        self.assertEqual(await asyncio.wait_for(first, 5), "ok")
        self.assertEqual(await asyncio.wait_for(later, 5), "later")
        self.assertEqual(len(tries), 2)
        self.assertGreaterEqual(done[0][1] - tries[0], 7.5)
        # caught by hand: assertRaises clears the frames of what it caught, and the queue's own loop is one of them —
        # it ended the loop here, which nothing does in the daemon
        try:
            await asyncio.wait_for(out.submit(5, refused), 5)
            self.fail("a refused message went through")
        except pultd.TgError as e:
            self.assertEqual(e.code, 400)
        self.assertEqual(await asyncio.wait_for(out.submit(5, self.note(done, "after")), 5), "after")

    async def test_order_and_edits(self):
        # what waits goes by priority — a question before a message, a message before a turn's edits; edits of one
        # message go once, its latest text; an urgent edit jumps ahead and leaves its stale place empty
        out, done = pultd.Outbox(rate=60, burst=1), []
        for k in (1, 2, 3):
            out.edit(7, self.note(done, "edit %d" % k))
        out.edit(9, self.note(done, "draft"))
        out.edit(9, self.note(done, "final"), prio=2)
        sent = [asyncio.ensure_future(out.submit(p, self.note(done, x))) for p, x in ((5, "message"), (1, "question"))]
        await asyncio.sleep(0)
        self.run_box(out)
        await asyncio.wait_for(asyncio.gather(*sent), 5)
        await until(lambda: len(done) >= 4)
        await asyncio.sleep(0.05)
        self.assertEqual(done, ["question", "final", "message", "edit 3"])
        self.assertEqual(out.edits, {})


class DaemonTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake = FakeTg()
        tg = pultd.Tg("T", transport=httpx.MockTransport(self.fake.handler))
        db = TMP / ("state-%s.db" % self._testMethodName)
        self.store = pultd.Store(db)
        self.store.put("chat", CHAT)
        self.store.put("lang_tg", "ru")
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", None)
        # PULT_CODEX: no Codex unless a test gives its stand-in — this computer's own (ChatGPT.app) is never read here
        self.p = pultd.Pult({"PULT_ALLOWED_USER_IDS": str(OWNER), "PULT_FORCE_AWAY": "1", "PULT_CODEX": str(TMP / "no-codex")},
                            tg, self.store)
        self.p.out = pultd.Outbox(rate=60000, burst=1000)
        self.p._agents = (time.monotonic() + 1e6, [])
        # the machine's name and battery are made up here: this computer's own are never read (2026-11-12)
        self.p._power, self.p._machine_sys = (time.monotonic() + 1e6, None), "Test machine"
        fast = mock.patch.object(pultd, "EDIT_EVERY", 0.05)       # undone after each test: a test after this class
        fast.start()                                               # sees the real one (review 2026-10-27, Т8)
        self.addCleanup(fast.stop)
        self.server = await pultd.start_link(self.p.handle_conn, os.environ["PULT_SOCK"])
        self.tasks = [asyncio.create_task(self.p.out.run())]
        self.tagged = []                         # what the tags' model was asked (stage T): it never really runs here

        async def no_model(text, lang, cwd):
            self.tagged.append(text)
            return None
        self.no_tag = mock.patch.object(pultd.G, "tag", no_model)
        self.no_tag.start()
        # one's own model's instructions (Driven.prepare): never asked of a real server — this computer may have one
        # at 127.0.0.1:11434 (the owner's tunnel); a test that wants them patches it itself
        own = mock.patch.object(V, "model_system", mock.AsyncMock(return_value=""))
        own.start()
        self.addCleanup(own.stop)

    async def asyncTearDown(self):
        self.no_tag.stop()
        I.set_lang("ru")
        for t in self.tasks:
            t.cancel()
        self.server.close()

    def texts(self, method="sendMessage"):
        return [d.get("text", "") for d in self.fake.of(method)]

    def sent(self):
        return self.texts() + self.texts("editMessageText")

    async def test_topic_cards(self):
        # the app is set up: a new topic's intro carries one button into the app on the project's screen and is
        # pinned (Telegram shows the button in the topic's pinned bar); an older topic gets its card once, the
        # first time Pult writes there; a new app link edits the card
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        await self.p.send(PKEY, "первое")
        intro = next(d for d in self.fake.of("sendMessage") if "📂" in d["text"])
        btn = json.loads(intro["reply_markup"])["inline_keyboard"]
        self.assertEqual(btn, [[{"text": "📱 Пульт", "url": "https://t.me/b/pult?startapp=p_" + PKEY}]])
        self.assertEqual([d["message_id"] for d in self.fake.of("pinChatMessage")], [str(intro_id(self.fake, intro))])
        self.assertEqual(self.texts()[-1], "первое")                                # the card comes first
        await self.p.send(PKEY, "второе")
        self.assertEqual(len(self.fake.of("pinChatMessage")), 1)
        # older topics, from before the cards: on start each gets its card, once; a deleted one is remembered
        self.store.set_topic("-Users-x-old", "/Users/x/old", "old", 55)
        self.store.set_topic("-Users-x-gone", "/Users/x/gone", "gone", 66)
        self.fake.dead_threads.add("66")
        await self.p.ensure_cards()
        self.assertEqual(len(self.fake.of("pinChatMessage")), 2)
        self.assertEqual(self.p.store.get("cards")["66"], [None, "ru|https://t.me/b/pult?startapp=p_-Users-x-gone", False])
        await self.p.send("-Users-x-old", "в старую тему")
        self.p.cards_seen.clear()                                                   # a restart
        await self.p.ensure_cards()
        await asyncio.sleep(0.05)
        self.assertEqual(len([t for t in self.texts() if "📂 <b>old</b>" in t]), 1)
        self.assertEqual(len([d for d in self.fake.of("sendMessage") if d.get("message_thread_id") == "66"]), 1)
        # the app moved: after a restart the cards are edited, not posted again
        self.p.env["PULT_APP_LINK"] = "https://t.me/b/app2"
        self.p.cards_seen.clear()
        await self.p.ensure_cards()
        await until(lambda: any("app2" in d.get("reply_markup", "") for d in self.fake.of("editMessageText")))
        self.assertEqual(len([t for t in self.texts() if "📂 <b>old</b>" in t]), 1)
        self.assertEqual(len(self.fake.of("pinChatMessage")), 2)
        # a topic bound later (/bind) gets its card the first time Pult writes there
        self.store.set_topic("-Users-x-bound", "/Users/x/bound", "bound", 88)
        await self.p.send("-Users-x-bound", "первое в привязанной")
        await until(lambda: len(self.fake.of("pinChatMessage")) == 3)
        # a long path: the start parameter would not fit — the list of projects
        self.assertEqual(self.p.project_start("-" + "x" * 70), "projects")

    async def test_topic_card_without_app(self):
        # no app: a new topic gets its intro as before — no button, not pinned; older topics are left alone
        await self.p.send(PKEY, "первое")
        intro = next(d for d in self.fake.of("sendMessage") if "📂" in d["text"])
        self.assertNotIn("reply_markup", intro)
        self.store.set_topic("-Users-x-old", "/Users/x/old", "old", 55)
        await self.p.ensure_cards()
        await self.p.send("-Users-x-old", "в старую тему")
        await asyncio.sleep(0.05)
        self.assertEqual(self.fake.of("pinChatMessage"), [])
        self.assertEqual(len([t for t in self.texts() if "📂" in t]), 1)

    async def test_menu_button(self):
        # the private chat with the bot: the app button next to the message field; without the app — the default
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        await self.p.setup_menu_button()
        mb = json.loads(self.fake.of("setChatMenuButton")[-1]["menu_button"])
        self.assertEqual(mb, {"type": "web_app", "text": "Пульт", "web_app": {"url": "https://h.example/pult/"}})
        self.assertEqual(self.fake.of("setChatMenuButton")[-1]["chat_id"], str(OWNER))
        # rechecked: only whoever holds the bot token can point it elsewhere — put back and told; a label in another
        # language is just fixed
        self.assertFalse(await self.p.setup_menu_button())
        self.fake.menu_button = dict(mb, web_app={"url": "https://evil.example/"})
        self.assertTrue(await self.p.setup_menu_button())
        self.assertEqual(self.fake.menu_button, mb)
        self.fake.menu_button = dict(mb, text="Pult")
        self.assertFalse(await self.p.setup_menu_button())
        self.assertEqual(self.fake.menu_button, mb)
        self.p.env.pop("PULT_APP_LINK")
        await self.p.setup_menu_button()
        self.assertNotIn("menu_button", self.fake.of("setChatMenuButton")[-1])

    async def test_turn_feed(self):
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "старый запрос", ago=300) + "\n" + tline("assistant", "старая реплика", ago=290) + "\n")
        await run_hook(ev("SessionStart", source="startup"))
        await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт по продажам"))
        await asyncio.sleep(0.05)
        with open(TP, "a") as f:
            f.write(tline("assistant", "Читаю **файлы** с продажами за `октябрь`") + "\n")
        for f in ("a.md", "b.md", "c.md"):
            await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/Users/x/proj/" + f}))
        await until(lambda: any("💬 Читаю файлы с продажами за октябрь" in t for t in self.texts("editMessageText")))
        await run_hook(ev("Stop", last_assistant_message="Готово: **отчёт** собран"))
        await until(lambda: any("Готово" in t for t in self.texts()))
        self.assertEqual(len(self.fake.of("createForumTopic")), 1)
        self.assertIn("📂", self.texts()[0])                     # intro message of the new topic
        turn = next(t for t in self.texts() if "Сделай отчёт" in t)
        self.assertIn("⏳ <b>proj</b> · работает", turn)          # named after the project: no session title yet
        self.assertIn("<i>Ты: «Сделай отчёт по продажам»</i>", turn)
        self.assertNotIn("старая реплика", "".join(self.sent()))   # a reply from the previous turn is not "now"
        await until(lambda: any("✔️ <b>proj</b> · готово за" in t for t in self.texts("editMessageText")))
        self.assertNotIn("💬", self.texts("editMessageText")[-1])   # done — no "now" line
        result = self.fake.of("sendMessage")[-1]
        self.assertTrue(result["text"].startswith("✅ <b>proj</b> · готово за "), result["text"])
        self.assertIn("<b>отчёт</b>", result["text"])
        self.assertEqual(result["message_thread_id"], "77")
        self.assertEqual(result["disable_notification"], "false")      # the Mac is idle — with sound
        # one message per turn: the result says what was asked, the turn message goes (it said the same title and time)
        self.assertIn("\n<i>Ты: «Сделай отчёт по продажам»</i>\n", result["text"])
        self.assertNotIn("reply_parameters", result)
        self.assertEqual(self.store.msg(intro_id(self.fake, result))["sid"], SID)
        turn_id = intro_id(self.fake, next(d for d in self.fake.of("sendMessage") if "Сделай отчёт" in d["text"] and "⏳" in d["text"]))
        await until(lambda: any(str(d["message_id"]) == str(turn_id) for d in self.fake.of("deleteMessage")))
        for t in self.sent():                                            # no session ids, no paths, no steps
            self.assertNotIn("#s", t)
            self.assertNotIn("a.md", t)

    def test_title(self):
        lv = self.p.live_of(SID, PKEY)
        lv.title = "продолжаем"                        # without a title, Claude Code names the session after the prompt
        self.assertEqual(self.p.title(lv), "proj")
        lv.title, lv.named = "Отчёт по продажам", True
        self.assertEqual(self.p.title(lv), "Отчёт по продажам")

    async def test_turn_started_before_pult(self):
        # Pult restarted mid-turn (or a tab was open before it): the first step it sees starts the turn, and the
        # start time comes from the owner's prompt in the transcript, not from that step
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Долгая задача", ago=600) + "\n" + tline("assistant", "Читаю", ago=590) + "\n" +
                            json.dumps({"type": "user", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - 300)),
                                        "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "ok"}]}}) + "\n")
        self.assertAlmostEqual(pultd.prompt_started(TP), time.time() - 600, delta=5)
        await run_hook(ev("SessionStart", source="startup"))
        await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/Users/x/proj/a.md"}))
        await until(lambda: self.p.live[SID].turn and self.p.live[SID].turn.msg)
        self.assertAlmostEqual(self.p.live[SID].turn.started, time.time() - 600, delta=5)
        await until(lambda: any("работает 10 мин" in t for t in self.sent()))
        await run_hook(ev("Stop", last_assistant_message="ок"))

    async def test_clock_started_before_pult(self):
        # the same mid-turn, in a turn Claude started itself (its background task reported back): the turn begins at
        # that report; the task's clock has the owner's turn before it too, by the transcript — Claude's 200 s of it,
        # not the build's time in between (2026-10-30)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        auto = json.loads(tline("user", "<task-notification>\n<task-id>b1</task-id>\n</task-notification>", ago=120))
        auto["origin"] = {"kind": "task-notification"}
        Path(TP).write_text(tline("user", "Собери и проверь", ago=900) + "\n" + tline("assistant", "Запустил", ago=700) +
                            "\n" + json.dumps(auto) + "\n")
        self.assertAlmostEqual(pultd.prompt_started(TP), time.time() - 120, delta=5)
        await run_hook(ev("SessionStart", source="startup"))
        await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/Users/x/proj/a.md"}))
        await until(lambda: self.p.live[SID].turn)
        self.assertAlmostEqual(self.p.live[SID].turn.started, time.time() - 120, delta=5)
        await self.p.api_overview()                                 # the first look adds the turns from before
        self.assertAlmostEqual(self.p.live_item(self.p.live[SID])["run"], time.time() - 320, delta=5)
        await run_hook(ev("Stop", last_assistant_message="ок"))

    async def test_work_clock(self):
        # one clock for the whole task (the owner, 2026-10-30: "if a task is paused on me, the time pauses"): "working N"
        # counts Claude's work in every turn of the session — a permission or a question stops it, the answer starts it
        # from there; the next prompt goes on from the turns before, not from zero; the result, the outcome and the
        # project's day say how long Claude worked, without the wait
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Большая задача") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Большая задача"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        t = self.p.live[SID].turn
        t.started -= 900                                           # 15 min ago: 10 of them work, then it asked
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "make deploy"}), wait=False)
        await until(lambda: self.p.req_by_rid)
        req = next(iter(self.p.req_by_rid.values()))
        self.assertIsNotNone(t.pause_from)
        t.pause_from -= 300                                        # the owner has been thinking for 5 min
        w = self.p.work_total(SID)
        self.assertAlmostEqual(w, 600, delta=2)
        await asyncio.sleep(0.3)
        self.assertEqual(self.p.work_total(SID), w)                # stopped while it waits for them
        ov = await self.p.api_overview()
        self.assertEqual([x["sid"] for x in ov["pending"]], [SID])
        self.p.act(req, "y")
        await proc.stdout.read()
        await proc.wait()
        await until(lambda: t.pause_from is None)
        self.assertAlmostEqual(t.paused, 300, delta=2)
        ov = await self.p.api_overview()                           # at work again: from the 10 min, not 15
        self.assertEqual([r["state"] for r in ov["board"][0]["rows"]], ["work"])
        self.assertAlmostEqual(ov["board"][0]["rows"][0]["since"], time.time() - 600, delta=3)
        self.assertAlmostEqual(self.p.live_item(self.p.live[SID])["run"], time.time() - 600, delta=3)
        await run_hook(ev("Stop", last_assistant_message="Выложил."))
        await until(lambda: any(x.startswith("✅") and "Выложил" in x for x in self.texts()))
        res = next(x for x in self.texts() if x.startswith("✅") and "Выложил" in x)
        self.assertIn("готово за 10 мин", res)                     # not 15: the wait isn't work
        self.assertAlmostEqual(self.p.attn.rec[SID]["dur"], 600, delta=3)
        self.assertAlmostEqual(self.p.attn.day_of(PKEY)[1], 600, delta=3)
        self.assertAlmostEqual(self.p.store.work_of(SID)[0], 600, delta=3)
        ov = await self.p.api_overview()                           # its card in "Your move": the clock, stopped
        self.assertAlmostEqual(next(r for r in ov["mine"] if r["sid"] == SID)["work"], 600, delta=3)
        got = await self.p.api_session(SID)
        self.assertAlmostEqual(got["outcome"]["work"], 600, delta=3)
        # the owner's next prompt: the clock goes on from the 10 min
        await run_hook(ev("UserPromptSubmit", prompt="Теперь проверь"))
        await until(lambda: self.p.live[SID].turn and self.p.live[SID].turn.prompt == "Теперь проверь")
        self.p.live[SID].turn.started -= 120
        self.assertAlmostEqual(self.p.work_total(SID), 720, delta=3)
        ov = await self.p.api_overview()
        self.assertAlmostEqual(ov["board"][0]["rows"][0]["since"], time.time() - 720, delta=3)
        await run_hook(ev("Stop", last_assistant_message="ок"))

    async def test_work_from_the_transcript(self):
        # a session from before 0.18.34, or one Pult never saw: its earlier turns come from the transcript (Stats), once —
        # up to the first turn Pult counted itself, which is never counted twice (2026-10-30)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text("\n".join([tline("user", "Первая", ago=7200), tline("assistant", "…", ago=6600),     # 10 min
                                       tline("user", "Вторая", ago=3600), tline("assistant", "…", ago=3300)]) + "\n")  # 5 min
        self.p.attn.finished(SID, PKEY, 300, "Готово.", "Готово.", waits=True, now=time.time() - 3300)
        ov = await self.p.api_overview()
        self.assertAlmostEqual(next(r for r in ov["mine"] if r["sid"] == SID)["work"], 900, delta=2)
        await self.p.work_ready(SID)
        await self.p.api_overview()
        self.assertAlmostEqual(self.p.store.work_of(SID)[0], 900, delta=2)       # added once
        self.assertIsNone(self.p.store.work_of(SID)[1])
        with open(TP, "a") as f:
            f.write(tline("user", "Третья") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Третья"))
        await until(lambda: self.p.live.get(SID) and self.p.live[SID].turn)
        self.p.live[SID].turn.started -= 60
        await run_hook(ev("Stop", last_assistant_message="ок"))
        await until(lambda: self.p.live[SID].turn is None)
        self.assertAlmostEqual(self.p.work_total(SID), 960, delta=3)
        # a session whose first counted turn ended before anyone looked: the transcript adds the turns before it, not it
        sid2 = "22222222-2222-4222-8222-222222222222"
        tp2 = Path(TP).parent / (sid2 + ".jsonl")
        tp2.write_text("\n".join([tline("user", "Раньше", ago=4000), tline("assistant", "…", ago=3700),      # 5 min
                                  tline("user", "Сейчас", ago=100), tline("assistant", "…", ago=0)]) + "\n")
        lv = self.p.live_of(sid2, PKEY)
        lv.transcript = str(tp2)
        t = self.p.start_turn(lv, "Сейчас")
        t.started -= 100
        self.p.finish_turn(lv, "✔️")
        self.assertEqual(self.p.store.work_of(sid2)[1], t.started)              # the turns before it — later
        self.assertAlmostEqual(self.p.store.work_of(sid2)[0], 100, delta=2)
        await self.p.work_ready(sid2)
        self.assertAlmostEqual(self.p.store.work_of(sid2)[0], 400, delta=3)     # 5 min before + its own 100 s
        self.assertIsNone(self.p.store.work_of(sid2)[1])
        # a turn running in a tab Pult hasn't heard from since a restart: not from the transcript — Pult counts it whole
        # when its first step comes (prompt_started)
        sid3 = "33333333-3333-4333-8333-333333333333"
        tp3 = Path(TP).parent / (sid3 + ".jsonl")
        tp3.write_text("\n".join([tline("user", "Раньше", ago=4000), tline("assistant", "…", ago=3700),
                                  tline("user", "Идёт", ago=200), tline("assistant", "…", ago=10)]) + "\n")
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": sid3, "status": "busy", "cwd": "/Users/x/proj"}])
        await self.p.work_ready(sid3, str(tp3))
        self.assertAlmostEqual(self.p.store.work_of(sid3)[0], 300, delta=3)     # only the turn before the running one

    async def test_stale_turn(self):
        lv = self.p.live_of(SID, PKEY)
        t = self.p.start_turn(lv, "задача")
        self.assertTrue(await self.p.alive(lv, t))
        t.last -= pultd.STALE + 1                                    # 20 min of silence
        self.p._agents = (time.monotonic() + 1e6, [])
        self.assertTrue(await self.p.alive(lv, t))                   # no agent list — leave the turn alone
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID}])
        self.assertTrue(await self.p.alive(lv, t))                   # the tab is open, a long command is running
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": "другая"}])
        self.assertFalse(await self.p.alive(lv, t))                  # the tab was closed without SessionEnd
        t.changed.set()
        await until(lambda: t.done)
        self.assertEqual(t.done[0], "⏹")

    async def test_superseded_turn(self):
        # two events at once each started a turn: the first one is nobody's — it closes itself, the session's own
        # goes on (2026-10-24: such a turn said "the session is gone" every minute for hours, closing the wrong one)
        lv = self.p.live_of(SID, PKEY)
        t1 = self.p.start_turn(lv, "задача")
        t2 = self.p.start_turn(lv, "задача")
        t1.started -= 600
        t1.changed.set()
        await until(lambda: t1.done)
        self.assertEqual((t1.done[0], lv.turn, t2.done), ("⏹", t2, None))
        self.assertIsNone(self.p.store.work_of(SID))               # its time ran beside the session's own: not counted
        t2.started -= 60
        self.p.finish_turn(lv, "✔️")
        self.assertEqual((t2.done[0], lv.turn), ("✔️", None))
        self.assertAlmostEqual(self.p.store.work_of(SID)[0], 60, delta=2)

    async def run_cli(self, *cmd, cwd=None, sock=None):
        env = plain_env(PULT_SOCK=sock or os.environ["PULT_SOCK"])            # pult.cmd gives -X utf8 to itself only
        p = await asyncio.create_subprocess_exec(sys.executable, *(["-X", "utf8"] if os.name == "nt" else []),
                                                 str(HERE / "pultctl.py"), "run", "--", *cmd, cwd=cwd,
                                                 env=env, stdout=asyncio.subprocess.PIPE)
        out = await p.stdout.read()
        return await p.wait(), out.decode()

    async def test_run_job(self):
        proj = TMP / "runproj"
        (proj / "sub").mkdir(parents=True, exist_ok=True)
        self.store.set_topic("-runproj", str(proj), "runproj", 55)
        code, out = await self.run_cli(sys.executable, "-c", "print('шаг 1'); print('шаг 2'); import sys; sys.exit(3)",
                                       cwd=str(proj / "sub"))
        self.assertEqual(code, 3)                                     # the command's exit code is passed through
        self.assertIn("шаг 2", out)                                # output goes to the terminal, as without the wrapper
        await until(lambda: any(t.startswith("⚠️") for t in self.texts()))
        start = next(d for d in self.fake.of("sendMessage") if d["text"].startswith("⚙️"))
        end = next(d for d in self.fake.of("sendMessage") if d["text"].startswith("⚠️"))
        self.assertEqual(start["message_thread_id"], "55")            # project topic is picked by the job's folder
        self.assertIn("ошибка, код 3", end["text"])
        self.assertIn("шаг 2", end["text"])                           # tail of the output
        self.assertIn("reply_parameters", end)
        job = self.p.jobs_done[0]
        self.assertEqual((job.code, job.tail[-1]), (3, "шаг 2"))
        # without the daemon the command runs as usual
        code, out = await self.run_cli(sys.executable, "-c", "print('сам')", sock=str(TMP / "нет.sock"))
        self.assertEqual((code, out.strip()), (0, "сам"))

    def test_permission_mode_from_the_settings(self):
        """PULT_PERMISSION_MODE in Pult's settings file takes effect (review 2026-11-11, S2): before, only the
        process's environment was read, and the switch SECURITY.md names did nothing."""
        PD = sys.modules[pultd.Driven.__module__]
        was = PD.PERMISSION_MODE
        try:
            self.assertEqual(PD.permission_mode({}), was)
            self.assertEqual(PD.permission_mode({"PULT_PERMISSION_MODE": " default "}), "default")
            self.assertEqual(PD.PERMISSION_MODE, "default")              # what Driven.options reads
            self.assertEqual(PD.permission_mode({"PULT_PERMISSION_MODE": "yolo"}), "default")   # not a mode: refused
            self.assertEqual(PD.permission_mode({"PULT_PERMISSION_MODE": "acceptEdits"}), "acceptEdits")
        finally:
            PD.PERMISSION_MODE = was

    async def test_run_job_through_a_restart(self):
        """A command under `pult run` that outlived a restart of Pult: the new daemon never heard its start, and its
        end didn't come (review 2026-11-11, D4). Its every word says what runs — the command is taken on from there."""
        job = {"id": "afterboot", "cmd": "make deploy", "cwd": "/нигде", "pid": os.getpid(), "since": time.time() - 600}
        await self.p.on_run(dict(job, op="tick", last="шаг 7 из 9"))
        self.assertIn("afterboot", self.p.jobs)
        self.assertLess(self.p.jobs["afterboot"].started, time.time() - 590)       # its own start, not this moment
        began = self.fake.of("sendMessage")[-1]
        self.assertTrue(began["text"].startswith("⚙️") and "make deploy" in began["text"], began["text"])
        n = len(self.fake.of("sendMessage"))
        await self.p.on_run(dict(job, op="tick", last="шаг 8 из 9"))
        self.assertEqual(len(self.fake.of("sendMessage")), n)                      # known now: one message
        await self.p.on_run(dict(job, op="end", code=0, tail=["готово"]))
        await until(lambda: any(t.startswith("✅") and "make deploy" in t for t in self.texts()))
        self.assertNotIn("afterboot", self.p.jobs)
        # the end alone, of a command nothing was heard of since the restart
        await self.p.on_run({"op": "end", "id": "endonly1", "cmd": "pytest", "cwd": "/нигде", "pid": os.getpid(),
                             "since": time.time() - 60, "code": 2, "tail": ["1 failed"]})
        await until(lambda: any(t.startswith("⚠️") and "pytest" in t and "1 failed" in t for t in self.texts()))
        # a `pult run` from before this version says only the id: nothing to take on, as before
        n = len(self.fake.of("sendMessage"))
        await self.p.on_run({"op": "end", "id": "old00001", "code": 0, "tail": []})
        self.assertEqual(len(self.fake.of("sendMessage")), n)

    async def test_run_job_killed(self):
        old = pultd.TICK
        pultd.TICK = 0.05
        try:
            await self.p.on_run({"op": "start", "id": "dead0001", "cmd": "sleep 999", "cwd": "/нигде", "pid": 999999})
            self.assertNotIn("message_thread_id", self.fake.of("sendMessage")[-1])   # not a project — goes to "General"
            await until(lambda: not self.p.jobs)
            self.assertIsNone(self.p.jobs_done[0].code)                           # the wrapper was killed — interrupted
            await until(lambda: any("прервана" in t for t in self.texts("editMessageText")))
        finally:
            pultd.TICK = old

    async def test_prefs(self):
        self.assertEqual(self.p.prefs(), {"vehi": True, "mode": "auto", "lang": None, "brief": False, "pager": None, "pace": 90,
                                          "model": None, "effort": None, "gh": True, "vcheck": True, "hashtags": True,
                                          "ccfresh": True, "digest": None, "quiet": None, "page_delay": 5, "remind": True,
                                          "machine": None, "mode_until": None, "search": True})
        self.p.env["PULT_FORCE_AWAY"] = "0"                                           # you are at the Mac
        self.assertFalse(await self.p.loud())
        self.assertTrue(await self.p.loud(driven=True))                     # auto: a session from Telegram — with sound
        res = await self.p.api_prefs(mode="phone", vehi="да", lang="xx", brief="да", evil=True, pace="90", gh="off",
                                     hashtags="yes", ccfresh="on", mode_until=1, search="no")    # garbage is rejected
        # … and how long "Computer" holds is not the app's to say (mode_until)
        self.assertEqual(res, {"vehi": True, "mode": "phone", "lang": None, "brief": False, "pager": None, "pace": 90,
                               "model": None, "effort": None, "gh": True, "vcheck": True, "hashtags": True,
                               "ccfresh": True, "digest": None, "quiet": None, "page_delay": 5, "remind": True,
                               "machine": None, "mode_until": None, "search": True})
        self.assertFalse((await self.p.api_prefs(ccfresh=False))["ccfresh"])        # stage A2: the app on the SDK's own
        self.assertFalse((await self.p.api_prefs(search=False))["search"])          # stage И: the search's index off
        self.assertTrue(self.p.search_kick.is_set())                                # … and the watch told at once
        self.p.search_kick.clear()
        await self.p.api_prefs(search=True)
        await self.p.api_prefs(ccfresh=True)
        self.assertFalse((await self.p.api_prefs(hashtags=False))["hashtags"])      # stage T, T3: no hashtags under results
        await self.p.api_prefs(hashtags=True)
        self.assertFalse((await self.p.api_prefs(gh=False))["gh"])                  # stage U3: no looks at GitHub
        await self.p.api_prefs(gh=True)
        self.assertTrue((await self.p.api_prefs(brief=True))["brief"])
        self.assertTrue(await self.p.loud())                                      # "with the phone" — always with sound
        await self.p.api_prefs(mode="mac")
        self.p.env["PULT_FORCE_AWAY"] = "1"
        self.assertFalse(await self.p.loud(driven=True))                             # "at the Mac" — never
        self.store.put("prefs", {"vehi": True, "sound_at_mac": True})                # settings from before 0.6
        self.assertEqual(self.p.mode(), "phone")
        s = await self.p.api_settings()
        self.assertEqual(s["version"], pultd.VERSION)
        self.assertTrue(all("Bearer" not in x for x in s["log"]))
        self.assertEqual(s["gh"]["release"], False)                 # not a clone of Pult's GitHub repository

    async def test_modes_and_help(self):
        # "where am I" mode: the command, panel buttons, the pinned panel; "at the Mac" — everything arrives, silently
        base = {"from": {"id": OWNER, "language_code": "ru"}, "chat": {"id": CHAT}}
        await self.p.on_message(dict(base, message_id=1, text="/mode"))
        panel = self.fake.of("sendMessage")[-1]
        self.assertIn("уведомления: <b>🔄 Авто</b>", panel["text"])            # language comes from the owner's Telegram
        self.assertTrue(self.fake.of("pinChatMessage"))
        pinned = self.fake.of("pinChatMessage")[-1]["message_id"]
        self.assertEqual(self.store.get("panel"), int(pinned))                       # it is the panel that gets pinned
        n = len(self.fake.of("editMessageText"))
        await self.p.ensure_panel()                                                 # on startup: refresh, don't re-post
        await until(lambda: len(self.fake.of("editMessageText")) > n)
        self.assertEqual(int(self.fake.of("editMessageText")[-1]["message_id"]), self.store.get("panel"))
        await self.p.on_message(dict(base, message_id=2, text="/phone"))
        self.assertEqual(self.p.mode(), "phone")
        await self.p.on_message(dict(base, message_id=2, text="/mac"))                # the old name still works
        self.assertEqual(self.p.mode(), "mac")
        await self.p.set_mode("auto")
        await self.p.on_message(dict(base, message_id=2, text="/desk"))
        self.assertEqual(self.p.mode(), "mac")
        await self.p.notice(SID, "важное")                                          # explicit sound — still silent
        await until(lambda: any("важное" in d.get("text", "") for d in self.fake.of("sendMessage")))
        self.assertEqual(self.fake.of("sendMessage")[-1]["disable_notification"], "true")
        await self.p.on_callback({"id": "c", "from": {"id": OWNER}, "data": "w:phone", "message": {"message_id": 999}})
        self.assertEqual(self.p.mode(), "phone")
        await until(lambda: any("✔️ 📱 Телефон" in d.get("reply_markup", "") for d in self.fake.of("editMessageText")))
        # help: sections as buttons; a section opens by editing the same message
        await self.p.on_message(dict(base, message_id=3, text="/help"))
        h = self.fake.of("sendMessage")[-1]
        self.assertIn("Выбери раздел", h["text"])
        self.assertIn("h:notify", h["reply_markup"])
        await self.p.on_callback({"id": "c2", "from": {"id": OWNER}, "data": "h:onoff", "message": {"message_id": 1000}})
        await until(lambda: any("pult tab off" in d.get("text", "") for d in self.fake.of("editMessageText")))
        self.assertIn("pult stop", self.fake.of("editMessageText")[-1]["text"])
        await self.p.on_callback({"id": "c3", "from": {"id": OWNER}, "data": "h:trouble", "message": {"message_id": 1000}})
        await until(lambda: "Журнал:" in self.fake.of("editMessageText")[-1].get("text", ""))
        self.assertIn("<code>%s</code>" % str(pultd.LOG_FILE).replace(str(Path.home()) + os.sep, "~" + os.sep, 1),
                      self.fake.of("editMessageText")[-1]["text"])                    # this system's log
        await self.p.api_prefs(lang="en")                                            # language chosen in the settings
        await self.p.on_message(dict(base, message_id=4, text="/help"))
        self.assertIn("Pick a topic", self.fake.of("sendMessage")[-1]["text"])
        await self.p.on_message(dict(base, message_id=5, text="/feedback"))
        self.assertIn("https://github.com/pulthq/pult/issues", self.fake.of("sendMessage")[-1]["text"])
        # command menu — English by default, plus Russian
        await self.p.setup_commands()
        menus = self.fake.of("setMyCommands")
        self.assertEqual([d.get("language_code") for d in menus], [None, "ru"])
        self.assertIn('"desk"', menus[0]["commands"])
        self.assertNotIn('"mac"', menus[0]["commands"])
        self.assertTrue(json.loads(menus[0]["commands"])[0]["command"] == "new")       # the most used come first

    async def test_idle_without_the_system(self):
        # where the system can't tell keyboard and mouse idle (servers, remote sessions), "away" comes from the
        # owner's own actions in sessions here: a prompt typed, a permission answered
        self.p.env.pop("PULT_FORCE_AWAY", None)
        # the lock isn't told there either — and this computer's own must not decide: with its screen locked (the
        # owner away at night, 2026-11-11) the test read the real lock and failed
        with mock.patch.object(pult_os, "input_idle", lambda: None), mock.patch.object(pult_os, "screen_locked", lambda: None):
            self.assertFalse(await self.p.away())                                   # just started: assume here
            self.p.here_seen -= pultd.AWAY_IDLE + 1
            self.assertTrue(await self.p.away())
            ov = await self.p.api_overview()
            self.assertTrue(ov["mac"]["away"])
            self.assertGreater(ov["mac"]["idle"], pultd.AWAY_IDLE)
            await run_hook(ev("SessionStart", source="startup"))
            await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт"))           # typed here
            await until(lambda: time.monotonic() - self.p.here_seen < 5)
            self.assertFalse(await self.p.away())

    async def test_private_chat(self):
        # the owner's private chat with the bot: /bind there explains the group; anything else says where to write
        dm = {"from": {"id": OWNER, "language_code": "ru"}, "chat": {"id": OWNER, "type": "private"}}
        await self.p.on_message(dict(dm, message_id=1, text="/bind"))
        self.assertEqual(self.texts()[-1], I.T("bind.private", "ru"))
        self.assertEqual(self.store.get("chat"), CHAT)                              # the group stays bound
        await self.p.on_message(dict(dm, message_id=2, text="привет"))
        self.assertEqual(self.texts()[-1], I.T("private.elsewhere", "ru"))
        self.assertIn("https://t.me/c/123/1", self.fake.of("sendMessage")[-1]["reply_markup"])   # a button into the group
        self.p.chat = None                                                          # no group yet — how to make one
        await self.p.on_message(dict(dm, message_id=3, text="привет"))
        self.assertEqual(self.texts()[-1], I.T("bind.private", "ru"))
        self.assertNotIn("reply_markup", self.fake.of("sendMessage")[-1])

    async def test_context_window(self):
        # the context window comes from a turn's result (modelUsage): the wrapper taps it for tabs, Driven.read for
        # sessions from Telegram; the app gets the window and the usable part, as VS Code counts it
        import pult_tab
        mu = {"claude-haiku-4-5": {"inputTokens": 5, "cacheReadInputTokens": 0, "contextWindow": 200000, "maxOutputTokens": 32000},
              "claude-opus-5-5": {"inputTokens": 3000, "cacheReadInputTokens": 150000, "contextWindow": 1000000, "maxOutputTokens": 64000}}
        self.assertEqual(pult_driven.ctx_from_usage(mu, "claude-haiku-4-5"), (200000, 32000))
        self.assertEqual(pult_driven.ctx_from_usage(mu, None), (1000000, 64000))             # the one that read the most
        self.assertIsNone(pult_driven.ctx_from_usage({"m": {"inputTokens": 1}}, "m"))
        self.assertEqual(pult_tab.ctx_from_result({"type": "result", "modelUsage": mu}, "claude-haiku-4-5"), (200000, 32000))
        self.assertIsNone(pult_tab.ctx_from_result({"type": "assistant", "modelUsage": mu}))
        self.assertEqual(pult_api.ctx_usable(200000, 32000), 167000)                       # 200k − 20k − 13k, like VS Code
        self.store.touch_session(SID, PKEY, path="/Users/x/proj")
        self.p.live_of(SID, PKEY).transcript = TP
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text("")
        r, w = await pultd.open_link(os.environ["PULT_SOCK"])
        w.write(('{"op": "hello", "pid": 4343, "cwd": "/Users/x/proj", "sid": "%s", "version": "2.1.301"}\n'
                 '{"op": "ctx", "window": 200000, "max_out": 32000}\n' % SID).encode())
        await w.drain()
        await until(lambda: self.p.ctx.get(SID) == [200000, 32000])
        self.assertEqual(self.store.get("ctx")[SID], [200000, 32000])                   # survives a restart
        self.assertEqual((await self.p.api_session(SID))["ctx"], {"window": 200000, "max_out": 32000, "usable": 167000})
        w.close()
        # another session on the same model (the transcript's dated id) borrows the window before its own result
        SID2 = "22222222-3333-4444-5555-666666666666"
        self.p.set_ctx(SID, 200000, 32000, model="claude-opus-5-5")
        tp2 = str(Path(TP).parent / (SID2 + ".jsonl"))
        Path(tp2).write_text(json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                                         "message": {"id": "m1", "model": "claude-opus-5-5-20260301", "role": "assistant", "content": [],
                                                     "usage": {"input_tokens": 10, "output_tokens": 5}}}) + "\n")
        self.store.touch_session(SID2, PKEY, path="/Users/x/proj")
        self.p.live_of(SID2, PKEY).transcript = tp2
        self.assertEqual((await self.p.api_session(SID2))["ctx"]["window"], 200000)
        self.assertEqual(self.store.get("ctx_model"), {"claude-opus-5-5": [200000, 32000]})

    async def test_row_model(self):
        # which model does a task's work, on its row (the owner, 2026-10-30: two tasks running, one of them on DeepSeek —
        # which is which?): Claude's as its last request said — Claude Code's own line after an API error is no request;
        # another vendor's by its name: as picked for the session, else as it answered, else its main one; nothing
        # known — nothing said
        d = Path(TP).parent
        d.mkdir(parents=True, exist_ok=True)

        def reply(mid, model):
            return json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                               "message": {"id": mid, "model": model, "role": "assistant", "content": [],
                                           "usage": {"input_tokens": 10, "output_tokens": 5}}})
        claude, vend, new = ("%s-1111-4111-8111-111111111111" % (c * 8) for c in "abc")
        (d / (claude + ".jsonl")).write_text("\n".join([tline("user", "Почини тесты"), reply("m1", "claude-fable-5-1"),
                                                        reply("m2", "<synthetic>")]) + "\n")
        (d / (vend + ".jsonl")).write_text(tline("user", "Переименуй") + "\n" + reply("m1", "deepseek-v4-pro") + "\n")
        (d / (new + ".jsonl")).write_text(tline("user", "Новая") + "\n")
        self.store.set_vendor(vend, "deepseek")
        for s in (claude, vend, new):
            await run_hook(dict(ev("UserPromptSubmit", prompt="дальше"), session_id=s, transcript_path=str(d / (s + ".jsonl"))))
        await until(lambda: all(s in self.p.live and self.p.live[s].turn for s in (claude, vend, new)))

        async def llm():
            return {r["sid"]: r["llm"] for p in (await self.p.api_overview())["board"] for r in p["rows"]}
        got = await llm()
        self.assertEqual(got[claude], {"model": "claude-fable-5-1"})
        self.assertEqual(got[vend], {"vendor": "DeepSeek", "model": "deepseek-v4-pro"})          # as it answered
        self.assertIsNone(got[new])
        # what a vendor's task has cost so far, by its list price (review 2026-11-11, block 6): the session's tokens by
        # the model each request ran on; Claude's task runs on a subscription — no price
        self.assertEqual((await self.p.api_session(vend))["cost"], {"usd": 0.0, "in": 10, "out": 5, "models": ["deepseek-v4-pro"]})
        self.assertIsNone((await self.p.api_session(claude))["cost"])
        price = V.PRESETS["deepseek"]["price"]
        by = {"deepseek-v4-pro[1m]": {"in": 1_000_000, "out": 100_000}, "deepseek-flash": {"in": 200_000, "out": 10_000},
              "unknown-model": {"in": 5, "out": 5}, "deepseek-v4-pro": {"in": 0, "out": 0}}
        self.assertEqual(V.cost(price, by), {"usd": round(0.66 + 0.198 + 0.03 + 0.006, 4), "in": 1_200_000, "out": 110_000,
                                             "models": ["deepseek-v4-pro", "deepseek-flash"]})
        self.assertIsNone(V.cost({}, by))                      # a subscription (GLM), one's own model: no price list
        self.assertIsNone(V.cost(price, {"unknown-model": {"in": 5, "out": 5}}))
        self.p.set_choice(vend, "deepseek-flash[1m]")
        self.assertEqual((await llm())[vend], {"vendor": "DeepSeek", "model": "deepseek-flash[1m]"})   # as picked
        self.p.set_choice(new, "sonnet")
        self.assertEqual((await llm())[new], {"model": "sonnet"})                       # picked, no answer yet
        self.p.set_choice(new, "")
        self.store.set_vendor(new, "deepseek")
        self.assertEqual((await llm())[new], {"vendor": "DeepSeek", "model": "deepseek-flash[1m]"})   # its main one
        live = {r["sid"]: r["llm"] for r in (await self.p.api_project(PKEY))["live"]}       # the project's screen too
        self.assertEqual((live[claude], live[vend]["vendor"]), ({"model": "claude-fable-5-1"}, "DeepSeek"))

    async def test_waiting_model(self):
        # the cards that wait for the owner name the model too (Q108): a request — a permission, a question — and a
        # session's outcome in "Your move", on Home and on the project's screen; a finished task's row (Q109) — on the
        # board and in the project's "Today"
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай отчёт") + "\n" + json.dumps({
            "type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
            "message": {"id": "m1", "model": "claude-fable-5-1", "role": "assistant", "content": [],
                        "usage": {"input_tokens": 10, "output_tokens": 5}}}) + "\n")
        fable = {"model": "claude-fable-5-1"}
        await run_hook(ev("SessionStart", source="startup"))
        await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт"))
        hook = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "make report"}), wait=False)
        await until(lambda: self.p.req_by_rid)
        self.assertEqual([x["llm"] for x in (await self.p.api_overview())["pending"]], [fable])
        self.assertEqual([x["llm"] for x in (await self.p.api_project(PKEY))["pending"]], [fable])
        rid = next(iter(self.p.req_by_rid))
        await self.p.on_callback({"id": "c1", "from": {"id": OWNER}, "data": "p:%s:y" % rid})
        await hook.wait()
        await run_hook(ev("Stop", last_assistant_message="**Отчёт готов.** Какой формат дальше — PDF или таблица?"))
        await until(lambda: SID in self.p.attn.rec)
        ov = await self.p.api_overview()
        self.assertEqual([(r["sid"], r["state"], r["llm"]) for r in ov["mine"]], [(SID, "you", fable)])
        self.assertEqual([r["llm"] for r in (await self.p.api_project(PKEY))["mine"]], [fable])
        await self.p.api_seen(SID)                                                   # "Got it" → a finished row
        self.assertEqual([(r["state"], r["llm"]) for r in (await self.p.api_overview())["board"][0]["rows"]], [("idle", fable)])
        self.assertEqual([r["llm"] for r in (await self.p.api_project(PKEY))["today"]], [fable])

    async def test_waiting_context(self):
        # how full a task's context is (Q151–Q152: the line along a card's bottom edge) — on the cards that wait for the
        # owner too: a request on Home and on the project's screen, an outcome in "Your move", then its finished row;
        # the number VS Code shows; no window known yet — none
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай отчёт") + "\n" + json.dumps({
            "type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
            "message": {"id": "m1", "model": "claude-opus-5-5", "role": "assistant", "content": [],
                        "usage": {"input_tokens": 2, "cache_read_input_tokens": 120000, "output_tokens": 900}}}) + "\n")
        await run_hook(ev("SessionStart", source="startup"))
        await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт"))
        hook = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "make report"}), wait=False)
        await until(lambda: self.p.req_by_rid)
        self.assertEqual([x["ctx"] for x in (await self.p.api_overview())["pending"]], [None])
        self.p.set_ctx(SID, 200000, 32000, model="claude-opus-5-5")              # the turn's result said its window
        self.assertEqual([x["ctx"] for x in (await self.p.api_overview())["pending"]], [72])     # 120 902 of 167 000
        self.assertEqual([x["ctx"] for x in (await self.p.api_project(PKEY))["pending"]], [72])
        rid = next(iter(self.p.req_by_rid))
        await self.p.on_callback({"id": "c1", "from": {"id": OWNER}, "data": "p:%s:y" % rid})
        await hook.wait()
        await run_hook(ev("Stop", last_assistant_message="**Отчёт готов.** Какой формат дальше — PDF или таблица?"))
        await until(lambda: SID in self.p.attn.rec)
        self.assertEqual([(r["sid"], r["ctx"]) for r in (await self.p.api_overview())["mine"]], [(SID, 72)])
        self.assertEqual([r["ctx"] for r in (await self.p.api_project(PKEY))["mine"]], [72])
        await self.p.api_seen(SID)                                                   # "Reviewed" → a finished row
        self.assertEqual([r["ctx"] for r in (await self.p.api_overview())["board"][0]["rows"]], [72])

    async def test_codex_context(self):
        # a Codex task's context (Q151): Codex counts it itself — after each request a token_count in its history, the
        # request's tokens of its window; the last count wins, one without them (info null) is passed over; a history
        # without one — none; it is read again only once the file has changed
        d = TMP / ("cx-" + self._testMethodName)
        d.mkdir(exist_ok=True)
        path = d / "rollout-2026-11-05T10-00-00-0000c0de-1111-7222-8333-444455556666.jsonl"

        def count(used, window=258400):
            return json.dumps({"timestamp": "2026-11-05T15:19:20.000Z", "type": "event_msg", "payload": {
                "type": "token_count", "rate_limits": {}, "info": None if used is None else {
                    "total_token_usage": {"total_tokens": used * 3}, "last_usage_includes_reasoning": True,
                    "last_token_usage": {"input_tokens": used - 13, "cached_input_tokens": 12416, "output_tokens": 13,
                                         "reasoning_output_tokens": 0, "total_tokens": used},
                    "model_context_window": window}}})
        said = json.dumps({"timestamp": "2026-11-05T15:19:21.000Z", "type": "event_msg",
                           "payload": {"type": "agent_message", "message": "Готово."}})
        path.write_text("\n".join([json.dumps({"type": "session_meta", "payload": {"id": "th"}}), said]) + "\n")
        self.assertIsNone(PW.codex_ctx(str(path)))                                  # no count yet
        path.write_text("\n".join([count(17548), said, count(129200), count(None), said]) + "\n")
        self.assertEqual(PW.codex_ctx(str(path)), 50)                               # 129 200 of 258 400
        with path.open("a") as f:
            f.write(count(250000) + "\n")
        self.assertEqual(PW.codex_ctx(str(path)), 97)
        self.assertIsNone(PW.codex_ctx(str(d / "rollout-gone.jsonl")))
        sid = "cccccccc-1111-4111-8111-111111111111"                     # the row of a Codex task says it
        self.store.touch_session(sid, PKEY, path="/Users/x/proj")
        self.store.set_vendor(sid, "codex")
        self.store.put("codex." + sid, {"thread": "th", "path": str(path), "model": "gpt-5.6-sol"})
        self.assertEqual(await self.p.row_stats(sid), (97, {"vendor": "Codex", "model": "gpt-5.6-sol"}))

    async def test_new_project(self):
        # stage S: a folder in a place picked inside the home folder, git, the topic named by the title at once, the
        # project in the lists before Claude ever ran there; with a description — the first turn writes CLAUDE.md
        root = TMP / ("home-" + self._testMethodName)
        (root / "Documents" / "old").mkdir(parents=True)
        (root / "Code").mkdir()
        tabs = TMP / "tab-new.json"
        tabs.write_text(json.dumps({"folders": [str(root / "Documents")]}))
        # the test's home is in the temp folder, which Pult otherwise never lists as a project
        with mock.patch.object(pult_api, "NEW_ROOT", root), mock.patch.object(pultd, "TAB_CONF", tabs), \
                mock.patch.object(pultd, "SKIP_PREFIXES", ("-nothing-",)), mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            d = await self.p.api_dirs()
            self.assertEqual((d["show"], d["dirs"], d["tabs"]), (os.path.join("~", "Documents"), ["old"], True))   # ~\Documents on Windows
            self.assertEqual(d["up"], os.path.realpath(root))
            up = await self.p.api_dirs(d["up"])
            self.assertEqual((up["show"], up["up"], up["dirs"]), ("~", None, ["Code", "Documents"]))
            self.assertFalse((await self.p.api_dirs(up["path"], into="Code"))["tabs"])
            for bad in [dict(path="/"), dict(path=str(TMP)), dict(path=up["path"], into=".."), dict(path=up["path"], into="nope")]:
                with self.assertRaises(ValueError):
                    await self.p.api_dirs(**bad)
            self.assertEqual(await self.p.api_folder("Дача у моря"), {"name": "dacha_u_morya"})
            self.assertEqual(await self.p.api_folder("", "git@github.com:o/My.Repo.git"), {"name": "My.Repo"})
            # empty: a folder with git, a topic named by the title, listed with no transcripts, the place remembered
            r = await self.p.api_create("Дача у моря", parent=d["path"])
            dest = os.path.join(d["path"], "dacha_u_morya")
            self.assertEqual(r, {"pkey": pultd.sanitize(dest), "git": bool(shutil.which("git"))})
            self.assertTrue(os.path.isdir(dest))
            self.assertEqual(os.path.isdir(os.path.join(dest, ".git")), bool(shutil.which("git")))
            self.assertEqual(self.fake.of("createForumTopic")[-1]["name"], "Дача у моря")
            # its icon in the project's own colour: the app's tile is the same (app.js hue() gives index 5 for this name)
            self.assertEqual(str(self.fake.of("createForumTopic")[-1]["icon_color"]), str(R.TOPIC_COLORS[5]))
            self.assertEqual(self.store.topic(r["pkey"])["name"], "Дача у моря")
            drive.assert_not_called()
            rows = (await self.p.api_projects())["projects"]
            self.assertIn(("Дача у моря", dest), [(x["name"], x["path"]) for x in rows])
            self.assertEqual(self.store.get("new_parent"), d["path"])
            # refusals: nothing that exists is touched
            for kw, key in [(dict(title="Дача у моря"), "new.err.exists"), (dict(title="x", name="dacha-u-morya"), "new.err.key"),
                            (dict(title="x", name=".x"), "new.err.name"), (dict(title="中文"), "new.err.name"),
                            (dict(title="x", parent="/tmp"), "new.err.where"), (dict(title=""), "new.err.title"),
                            (dict(title="x", how="describe"), "new.err.about"), (dict(title="x", how="clone", link="nope"), "new.err.link"),
                            (dict(title="x", how="rm"), "err.no_request")]:
                with self.assertRaises(ValueError, msg=kw) as cm:
                    await self.p.api_create(**kw)
                self.assertEqual(str(cm.exception), self.p.t(key, name="dacha_u_morya", other=os.path.join("~", "Documents", "dacha_u_morya"), op="create"), kw)
            self.assertFalse(os.path.exists(os.path.join(d["path"], "dacha-u-morya")))
            # with a description: the first turn asks for CLAUDE.md in the new folder, in the project's place
            r = await self.p.api_create("Огород", how="describe", about="Грядки и полив", parent=up["path"] + "/Code", model="haiku")
            dest = os.path.join(up["path"], "Code", "ogorod")
            self.assertEqual(drive.call_args.args[1:3], (dest, N.describe_prompt("Огород", "Грядки и полив")))
            self.assertEqual((drive.call_args.kwargs["pkey"], drive.call_args.kwargs["model"]), (pultd.sanitize(dest), "haiku"))
            self.assertEqual(self.p.live[r["sid"]].title, "CLAUDE.md по описанию")
            # empty with a first task: started as "+" does
            r = await self.p.api_create("Третий", text="Сделай README", parent=d["path"])
            self.assertEqual(drive.call_args.args[1:3], (os.path.join(d["path"], "tretiy"), "Сделай README"))
            self.assertIn("sid", r)

    async def test_new_project_clone(self):
        # a clone is a job: the app polls it; done — the project is made as an empty one is; a failed clone leaves
        # nothing; a big repository is asked about first
        if not shutil.which("git"):
            self.skipTest("no git")
        root = TMP / ("home-" + self._testMethodName)
        (root / "Documents").mkdir(parents=True)
        origin = TMP / "origin-repo"
        subprocess.run(["git", "init", "-q", str(origin)], check=True)
        (origin / "README.md").write_text("hi\n")
        subprocess.run(["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@t", "add", "."], check=True)
        subprocess.run(["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init"], check=True)
        local = lambda link: (str(origin), "origin-repo", None) if link == "ok" else None if link == "nope" else (str(TMP / "none"), "none", None)
        with mock.patch.object(pult_api, "NEW_ROOT", root), mock.patch.object(pultd.N, "repo", local), \
                mock.patch.object(self.p, "drive", mock.AsyncMock()):
            r = await self.p.api_create(how="clone", link="ok")
            self.assertIn("job", r)
            # Home opens while a clone runs, and after it (one name for clones and `pult run` tasks broke it for an
            # hour, before 0.18.5)
            self.assertEqual((await self.p.api_overview())["jobs"], [])
            await until(lambda: self.p.clones[r["job"]]["state"] != "run", timeout=20)
            j = await self.p.api_job(r["job"])
            dest = os.path.join(os.path.realpath(root / "Documents"), "origin-repo")
            self.assertEqual((j["state"], j["pkey"], j["git"]), ("done", pultd.sanitize(dest), True))
            self.assertEqual(Path(dest, "README.md").read_text(), "hi\n")
            self.assertEqual(self.store.topic(j["pkey"])["name"], "origin-repo")
            self.assertEqual((await self.p.api_overview())["jobs"], [])
            r = await self.p.api_create(title="Пропал", how="clone", link="gone")
            await until(lambda: self.p.clones[r["job"]]["state"] != "run", timeout=20)
            j = await self.p.api_job(r["job"])
            self.assertEqual(j["state"], "fail")
            self.assertTrue(j["error"].startswith("Не получилось склонировать: "), j["error"])
            self.assertFalse(os.path.exists(os.path.join(os.path.dirname(dest), "propal")))
            with self.assertRaises(ValueError):
                await self.p.api_job("nope")
            with mock.patch.object(self.p, "repo_mb", mock.AsyncMock(return_value=2048)):
                self.assertEqual(await self.p.api_create(title="Большой", how="clone", link="ok"), {"big": 2048})
                r = await self.p.api_create(title="Большой", how="clone", link="ok", big=True)
                await until(lambda: self.p.clones[r["job"]]["state"] != "run", timeout=20)
                self.assertEqual(self.p.clones[r["job"]]["state"], "done")

    async def test_new_project_button(self):
        # Telegram: "which project" for a text from General ends with "＋ New project" into the app — only with the app
        await self.p.cmd_projects(None, "new", ("текст", 5))
        self.assertNotIn("newproject", self.fake.of("sendMessage")[-1].get("reply_markup", ""))
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult")
        await self.p.cmd_projects(None, "new", ("текст", 5))
        rows = json.loads(self.fake.of("sendMessage")[-1]["reply_markup"])["inline_keyboard"]
        self.assertEqual(rows[-1], [{"text": "＋ Новый проект", "url": "https://t.me/b/pult?startapp=newproject"}])

    async def test_files_from_telegram(self):
        # stage F: a file in a project topic lands in <project>/inbox/<date>/ under its own name and goes on with its
        # caption; without words it waits for the next message (👌); an album goes once; over 20 MB — a line back
        proj = TMP / ("proj-" + self._testMethodName)
        (proj / ".git").mkdir(parents=True)
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        base = {"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_thread_id": 77, "is_topic_message": True}
        doc = lambda name, size=10, **kw: {"document": dict({"file_id": "BQAC" + name, "file_name": name, "file_size": size}, **kw)}
        self.fake.file_bytes = b"%PDF-1.7 test"
        day = F.drop_dir(str(proj))
        with mock.patch.object(self.p, "route", mock.AsyncMock()) as route, mock.patch.object(pultd, "ALBUM_WAIT", 0.05):
            await self.p.on_message(dict(base, message_id=31, caption="Сравни с прошлым", **doc("Отчёт [v2].pdf")))
            body = route.call_args.args[3]
            self.assertTrue(body.startswith("Сравни с прошлым\n\n[Attachment from Telegram: "))
            self.assertEqual(R.attachments(body), ("Сравни с прошлым", [os.path.join(day, "Отчёт [v2].pdf")]))
            self.assertEqual(Path(day, "Отчёт [v2].pdf").read_bytes(), b"%PDF-1.7 test")
            self.assertIn("/inbox/", (proj / ".git" / "info" / "exclude").read_text())
            # no words: the files wait; the next text takes them along; a photo gets its own name
            route.reset_mock()
            await self.p.on_message(dict(base, message_id=32, **doc("Отчёт [v2].pdf")))
            await self.p.on_message(dict(base, message_id=33, photo=[{"file_id": "AgAD", "file_size": 10}]))
            route.assert_not_called()
            await until(lambda: len(self.fake.of("setMessageReaction")) == 2)
            await self.p.on_message(dict(base, message_id=34, text="Что тут нового?"))
            text, paths = R.attachments(route.call_args.args[3])
            self.assertEqual(text, "Что тут нового?")
            self.assertEqual([os.path.basename(x) for x in paths][0], "Отчёт [v2] (2).pdf")
            self.assertTrue(os.path.basename(paths[1]).startswith("photo-") and paths[1].endswith(".jpg"))
            route.reset_mock()
            await self.p.on_message(dict(base, message_id=35, text="И ещё"))          # taken once
            self.assertEqual(R.attachments(route.call_args.args[3])[1], [])
            # a video sent as a video, not as a file (a phone's screen recording: no name) — saved like a file and goes
            # on with its caption; without words it waits like any file. It went nowhere before (2026-12-07)
            route.reset_mock()
            vid = lambda **kw: {"video": dict({"file_id": "BAAC", "file_size": 10, "mime_type": "video/mp4"}, **kw)}
            await self.p.on_message(dict(base, message_id=36, caption="Мигает при старте", **vid()))
            text, paths = R.attachments(route.call_args.args[3])
            self.assertEqual(text, "Мигает при старте")
            self.assertEqual(os.path.dirname(paths[0]), day)
            self.assertRegex(os.path.basename(paths[0]), r"^video-\d{6}\.mp4$")
            self.assertEqual(Path(paths[0]).read_bytes(), b"%PDF-1.7 test")
            route.reset_mock()
            await self.p.on_message(dict(base, message_id=37, **vid(file_name="запись.mov", mime_type="video/quicktime")))
            route.assert_not_called()
            await until(lambda: len(self.fake.of("setMessageReaction")) == 3)
            await self.p.on_message(dict(base, message_id=38, text="Вот"))
            self.assertEqual([os.path.basename(x) for x in R.attachments(route.call_args.args[3])[1]], ["запись.mov"])
            # an album: three messages, the caption on the second; it goes once, after the last file
            route.reset_mock()
            for i, (name, cap) in enumerate([("a.pptx", None), ("b.docx", "Собери в одну"), ("c.xlsx", None)]):
                kw = dict(base, message_id=40 + i, media_group_id="g1", **doc(name))
                if cap:
                    kw["caption"] = cap
                await self.p.on_message(kw)
            route.assert_not_called()
            await until(lambda: route.called)
            text, paths = R.attachments(route.call_args.args[3])
            self.assertEqual((text, [os.path.basename(x) for x in paths]), ("Собери в одну", ["a.pptx", "b.docx", "c.xlsx"]))
            self.assertEqual(route.call_args.args[4], 41)                             # the message with the caption
            # an audio file — a recorder's MP3 — is a file like any other, never heard: only a voice message is.
            # Recordings of an engine went as "Left." and were lost (2026-12-07, 2026-12-09)
            class Stt:
                calls = 0

                async def transcribe(self, *a, **kw):
                    Stt.calls += 1
                    return "Слева."
            self.p.stt = Stt()
            route.reset_mock()
            aud = lambda **kw: {"audio": dict({"file_id": "CQAC", "file_size": 10, "duration": 16, "mime_type": "audio/mpeg"}, **kw)}
            await self.p.on_message(dict(base, message_id=44, caption="Звук двигателя", **aud(file_name="Standard recording 2.mp3")))
            self.assertEqual(R.attachments(route.call_args.args[3]),
                             ("Звук двигателя", [os.path.join(day, "Standard recording 2.mp3")]))
            # three at once without words — an album: they wait for the next message together; one has no name
            route.reset_mock()
            n = len(self.fake.of("setMessageReaction"))
            for i, kw in enumerate([dict(file_name="Standard recording 3.mp3"), dict(file_name="Standard recording 4.mp3"),
                                    dict(mime_type="audio/mp4")]):
                await self.p.on_message(dict(base, message_id=45 + i, media_group_id="g2", **aud(**kw)))
            await until(lambda: len(self.fake.of("setMessageReaction")) == n + 1)
            # a round video is a video: kept, not heard
            await self.p.on_message(dict(base, message_id=48, video_note={"file_id": "DQAC", "length": 384, "duration": 9,
                                                                          "file_size": 10}))
            await until(lambda: len(self.fake.of("setMessageReaction")) == n + 2)
            route.assert_not_called()
            await self.p.on_message(dict(base, message_id=49, text="Слева, справа, сверху"))
            names = [os.path.basename(x) for x in R.attachments(route.call_args.args[3])[1]]
            self.assertEqual(names[:2], ["Standard recording 3.mp3", "Standard recording 4.mp3"])
            self.assertRegex(names[2], r"^audio-\d{6}( \(\d\))?\.m4a$")
            self.assertRegex(names[3], r"^video-\d{6}( \(\d\))?\.mp4$")
            self.assertEqual(len(names), 4)
            self.assertEqual(Stt.calls, 0)
            self.assertFalse([t for t in self.texts() if t.startswith("🎤")])
            # too big for a bot: nothing downloaded, the owner is told, Claude is told what didn't come
            route.reset_mock()
            n = len(self.fake.of("getFile"))
            with mock.patch.object(pultd, "log", wraps=pultd.log) as lg:
                await self.p.on_message(dict(base, message_id=50, caption="Глянь", **doc("huge.zip", 25 * 1024 * 1024)))
            self.assertEqual(len(self.fake.of("getFile")), n)
            self.assertIn("huge.zip — 25 МБ", self.texts()[-1])
            self.assertIn("did not come: huge.zip, 25 MB", route.call_args.args[3])
            # the log says so as well: every "[attachment]" line has one after it (2026-12-07)
            self.assertIn("file from Telegram too big: huge.zip, 25 MB", " ".join(" ".join(map(str, c.args)) for c in lg.call_args_list))
        # in General, outside any project: Pult's own inbox, as before
        with mock.patch.object(self.p, "route", mock.AsyncMock()) as route:
            await self.p.on_message({"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_id": 60, "caption": "x", **doc("g.pdf")})
            self.assertIn(str(pultd.HOME / "inbox"), route.call_args.args[3])

    async def test_send_files(self):
        # pult send: the session named in the command's environment → its project topic; only the project's files,
        # nothing like a secret; the app's "To Telegram" goes the same way
        proj = TMP / ("proj-" + self._testMethodName)
        (proj / "out").mkdir(parents=True)
        (proj / "out" / "Итог.docx").write_bytes(b"PK-docx")
        (proj / "deck.pptx").write_bytes(b"PK-pptx")
        (proj / ".env").write_text("TOKEN=1")
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        self.store.touch_session(SID, PKEY, path=str(proj))
        res = await self.p.on_send({"sid": SID, "paths": [str(proj / "out" / "Итог.docx"), str(proj / ".env"), "/etc/hosts"],
                                    "caption": "Готово"})
        self.assertEqual(res["sent"], ["Итог.docx"])
        self.assertEqual(res["refused"], [[".env", "похоже на ключи или настройки — не отправляю"], ["hosts", "не в папке этого проекта"]])
        d = self.fake.of("sendDocument")[-1]
        self.assertEqual((d["_name"], d["_bytes"], d["caption"], d["message_thread_id"], d["chat_id"]),
                         ("Итог.docx", b"PK-docx", "Готово", "77", str(CHAT)))
        self.assertEqual(self.store.msg(intro_id_of(self.fake, d))["sid"], SID)     # a reply to the file goes to the session
        self.assertEqual(await self.p.on_send({"sid": "nope", "paths": ["a"]}), {"error": "Пульт не знает этой сессии или папки её проекта"})
        self.assertIn("error", await self.p.on_send({"sid": SID, "paths": ["x"] * 11}))
        r = await self.p.api_send_files(SID, ["deck.pptx"])
        self.assertEqual(r["sent"], ["deck.pptx"])
        with self.assertRaises(ValueError):
            await self.p.api_send_files(SID, [".env"])
        # the screen of a turn's files (stage F4): as one archive — the folders kept, a secret left out, packed files
        # stored as they are; nothing stays in the temporary folder
        tmps = lambda: sorted(Path(tempfile.gettempdir()).glob("pult-zip-*"))
        before = tmps()
        r = await self.p.api_send_files(SID, ["out/Итог.docx", "deck.pptx", ".env"], zip=True)
        self.assertEqual((r["sent"], r["refused"]), ([os.path.join("out", "Итог.docx"), "deck.pptx"],
                                                     [[".env", "похоже на ключи или настройки — не отправляю"]]))
        self.assertRegex(r["zip"], r"^%s-\d{4}-\d\d-\d\d-\d{4}\.zip$" % re.escape(proj.name))
        d = self.fake.of("sendDocument")[-1]
        self.assertEqual((d["_name"], d["caption"], d["message_thread_id"]), (r["zip"], "Файлов: 2", "77"))
        with zipfile.ZipFile(io.BytesIO(d["_bytes"])) as z:
            self.assertEqual(sorted(z.namelist()), ["deck.pptx", "out/Итог.docx"])
            self.assertEqual(z.read("out/Итог.docx"), b"PK-docx")
            self.assertEqual(z.getinfo("deck.pptx").compress_type, zipfile.ZIP_STORED)
        self.assertEqual(tmps(), before)
        # more than ten: one archive anyway (decision Q44)
        for i in range(11):
            (proj / ("n%02d.txt" % i)).write_text("x" * 100)
        n = len(self.fake.of("sendDocument"))
        r = await self.p.api_send_files(SID, ["n%02d.txt" % i for i in range(11)])
        self.assertEqual((len(r["sent"]), len(self.fake.of("sendDocument")) - n), (11, 1))
        self.assertTrue(r["zip"])
        # too much to pack — refused before packing; an archive that outgrows what Telegram takes — refused, nothing sent
        with mock.patch.object(F, "ZIP_RAW_MAX", 150), self.assertRaises(ValueError) as e:
            await self.p.api_send_files(SID, ["n00.txt", "n01.txt"], zip=True)
        self.assertIn("слишком много для одного архива", str(e.exception))
        with mock.patch.object(F, "TG_SEND_MAX", 150), self.assertRaises(ValueError) as e:
            await self.p.api_send_files(SID, ["n00.txt", "n01.txt"], zip=True)
        self.assertIn("архив выходит больше", str(e.exception))
        self.assertEqual((len(self.fake.of("sendDocument")) - n, tmps()), (1, before))
        # the command itself, as Claude runs it: the session comes from Claude Code's environment
        # a pipe in the system's code page, as on Windows: the Russian answer must not stop the command (Actions 2026-10-23)
        env = plain_env(PULT_SOCK=os.environ["PULT_SOCK"], CLAUDE_CODE_SESSION_ID=SID, PULT_LANG="ru", PYTHONIOENCODING="cp1252")
        p = await asyncio.create_subprocess_exec(sys.executable, str(HERE / "pultctl.py"), "send", "deck.pptx", "-m", "Вот",
                                                 cwd=str(proj), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await p.communicate()
        self.assertEqual((p.returncode, out.decode().strip()), (0, "отправлено: deck.pptx"), err)
        self.assertEqual(self.fake.of("sendDocument")[-1]["caption"], "Вот")
        env.pop("CLAUDE_CODE_SESSION_ID")
        p = await asyncio.create_subprocess_exec(sys.executable, str(HERE / "pultctl.py"), "send", "deck.pptx", cwd=str(proj),
                                                 env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        await p.communicate()
        self.assertEqual(p.returncode, 2)

    async def test_send_from_codex(self):
        # pult send from a Codex task (2026-11-02): Codex names its own thread, which Pult knows as the task's; its
        # sandbox can't connect to the socket, so the request goes through the outbox; what isn't sent is said to the
        # agent that ran it, not in the topic (the owner, 2026-11-02)
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir(parents=True)
        (proj / "shot.png").write_bytes(b"PNG")
        (proj / ".env").write_text("TOKEN=1")
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        self.store.touch_session(SID, PKEY, path=str(proj))
        thread = "01a199f3-69eb-7b33-afaa-5a5377c2ef7f"
        self.store.put("codex." + SID, {"thread": thread, "path": None})
        self.assertEqual(self.store.codex_task(thread), SID)
        self.assertIsNone(self.store.codex_task("01a199f3-0000-0000-0000-000000000000"))
        said = len(self.texts())
        res = await self.p.on_send({"sid": thread, "paths": [str(proj / "shot.png"), str(proj / ".env")]})
        self.assertEqual((res["sent"], [n for n, _ in res["refused"]]), (["shot.png"], [".env"]))
        self.assertEqual(self.fake.of("sendDocument")[-1]["message_thread_id"], "77")
        self.assertEqual(len(self.texts()), said)                              # the refusal isn't said in the topic
        # the outbox: a request file in, its answer file out; the command from a sandbox (Codex's flag) takes that way
        watch = asyncio.create_task(self.p.outbox_watch())
        try:
            env = plain_env(PULT_HOME=str(TMP), PULT_SOCK=str(TMP / "nowhere.sock"), CODEX_THREAD_ID=thread,
                            CODEX_SANDBOX_NETWORK_DISABLED="1", PULT_LANG="ru")
            for k in ("CLAUDE_CODE_SESSION_ID", "PULT_SESSION_ID"):          # the session comes from Codex's own name
                env.pop(k, None)
            p = await asyncio.create_subprocess_exec(sys.executable, str(HERE / "pultctl.py"), "send", "shot.png", "-m", "Макет",
                                                     cwd=str(proj), env=env, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(p.communicate(), 30)
            self.assertEqual((p.returncode, out.decode().strip()), (0, "отправлено: shot.png"), err)
            self.assertEqual(self.fake.of("sendDocument")[-1]["caption"], "Макет")
            self.assertEqual(sorted(pultd.OUTBOX.iterdir()), [])                   # nothing left behind
            # Pult's own name for the task comes first: Claude Code's may come with the daemon's environment (a stand)
            env.update(PULT_SESSION_ID=SID, CLAUDE_CODE_SESSION_ID="0badc0de-0000-4000-8000-000000000000")
            p = await asyncio.create_subprocess_exec(sys.executable, str(HERE / "pultctl.py"), "send", "shot.png", cwd=str(proj),
                                                     env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            out, err = await asyncio.wait_for(p.communicate(), 30)
            self.assertEqual((p.returncode, out.decode().strip()), (0, "отправлено: shot.png"), err)
            # the sandbox writes this folder and the daemon isn't in it (probes on Codex 0.148, 2026-11-02): a link
            # planted where an answer goes isn't written through; a request that is a link, a FIFO, too big or not a
            # request is dropped unread — and the daemon goes on answering
            box, docs = pultd.OUTBOX, len(self.fake.of("sendDocument"))
            ask = json.dumps({"op": "send", "sid": SID, "paths": [str(proj / "shot.png")]})
            (box / "big.json").write_text(ask + " " * pultd.OUTBOX_MAX)
            (box / "junk.json").write_text("[1, 2")
            if os.name != "nt":
                outside, stray = TMP / ("outside-" + self._testMethodName), TMP / ("stray-" + self._testMethodName)
                outside.write_text("the owner's file")
                stray.write_text(ask)
                os.mkfifo(box / "pipe.json")
                (box / "link.json").symlink_to(stray)
                for planted in ("x.rtmp", "x.res"):
                    (box / planted).symlink_to(outside)
            (box / "x.json").write_text(ask)
            await until(lambda: (box / "x.res").is_file() and not (box / "x.res").is_symlink(), 10)
            self.assertEqual(json.loads((box / "x.res").read_text())["sent"], ["shot.png"])
            await until(lambda: not [n for n in os.listdir(box) if n.endswith(".json")], 10)
            self.assertEqual(len(self.fake.of("sendDocument")), docs + 1)        # only the real request was sent
            if os.name != "nt":
                self.assertEqual(outside.read_text(), "the owner's file")
                self.assertEqual(stray.read_text(), ask)                          # a link's file stays, unread
                (box / "x.rtmp").unlink()
            (box / "x.res").unlink()
            self.assertEqual(sorted(box.iterdir()), [])
        finally:
            watch.cancel()
        # no daemon to take it: the request is taken back, and the command says so
        sys.path.insert(0, str(HERE))
        import pultctl
        with mock.patch.object(pultctl.S, "OUTBOX", pultd.OUTBOX):
            self.assertIsNone(pultctl.send_outbox({"op": "send"}, pickup=0.5, wait=5))
        self.assertEqual(sorted(pultd.OUTBOX.iterdir()), [])

    async def test_file_view(self):
        # a link in Claude's words tapped in the app (stage F5): the project's file or folder, by Telegram's rule —
        # inside the project, nothing like a secret; a link in a file's own page counts from that file's folder
        proj = TMP / ("proj-" + self._testMethodName)
        (proj / "docs" / "img").mkdir(parents=True)
        (proj / ".git").mkdir()
        (proj / "docs" / "handoff.md").write_text("# Передача\n\n[CLAUDE.md](../CLAUDE.md)\n")
        (proj / "CLAUDE.md").write_text("правила\n")
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
        (proj / "docs" / "img" / "a b.png").write_bytes(png)
        (proj / "page.html").write_text("<p>привет</p>")
        (proj / "bin.dat").write_bytes(b"\x00\x01\x02")
        (proj / "cp1251.txt").write_bytes("привет".encode("cp1251"))
        (proj / "empty.txt").write_text("")
        (proj / "crlf.txt").write_bytes(b"a\r\nb\r\n")                       # Windows line ends: no \r at each line's end
        (proj / "long.txt").write_text("".join("строка %d\n" % i for i in range(100)))
        (proj / ".env").write_text("TOKEN=1")
        (proj / ".git" / "config").write_text("[core]")
        (proj / ".DS_Store").write_bytes(b"x")
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        self.store.touch_session(SID, PKEY, path=str(proj))
        f = self.p.api_file
        r = await f(SID, "docs/handoff.md")
        self.assertEqual((r["p"], r["kind"], r["text"][:10], r["cut"], r["project"]), ("docs/handoff.md", "md", "# Передача", False, "proj"))
        r = await f(SID, "../CLAUDE.md", base="docs")
        self.assertEqual((r["p"], r["kind"], r["text"]), ("CLAUDE.md", "md", "правила\n"))
        r = await f(SID, "docs/img/a%20b.png")
        self.assertEqual((r["p"], r["kind"], r["pic"], base64.b64decode(r["data"])), ("docs/img/a b.png", "pic", "png", png))
        self.assertEqual((await f(SID, str(proj / "page.html")))["kind"], "html")          # an absolute path inside the project
        self.assertEqual((await f(SID, "file://" + str(proj / "CLAUDE.md")))["p"], "CLAUDE.md")
        self.assertEqual([(await f(SID, n))["kind"] for n in ("bin.dat", "cp1251.txt", "empty.txt")], ["other", "other", "text"])
        self.assertEqual((await f(SID, "crlf.txt"))["text"], "a\nb\n")
        with mock.patch.object(F, "SHOW_TEXT_MAX", 40):                                   # a long text: its start, cut at a line
            r = await f(SID, "long.txt")
        self.assertEqual((r["cut"], r["text"]), (True, "строка 0\nстрока 1\n"))
        with mock.patch.object(F, "SHOW_PIC_MAX", 10):                                    # a picture too big for the frame
            self.assertEqual((await f(SID, "docs/img/a b.png"))["kind"], "other")
        # folders: folders first, then by name; no temporary files; secrets listed but locked
        r = await f(SID, "")
        self.assertEqual((r["p"], r["kind"], r["n"]), ("", "dir", 10))
        self.assertEqual([(e["n"], e["dir"], e["lock"]) for e in r["entries"][:3]], [(".git", True, True), ("docs", True, False), (".env", False, True)])
        self.assertNotIn(".DS_Store", [e["n"] for e in r["entries"]])
        r = await f(SID, "docs/")
        self.assertEqual((r["p"], [e["n"] for e in r["entries"]]), ("docs", ["img", "handoff.md"]))
        # refused: outside the project, like a secret, gone, an unknown session
        for p_, why in (("/etc/hosts", "не в папке этого проекта"), ("../x", "не в папке этого проекта"),
                        ("../../CLAUDE.md", "не в папке этого проекта"), (".env", "не показываю"), (".git", "не показываю"),
                        (".git/config", "не показываю"), ("nope.md", "такого файла нет")):
            with self.assertRaises(ValueError, msg=p_) as e:
                await f(SID, p_, base="docs" if p_.startswith("../../") else "")
            self.assertIn(why, str(e.exception), p_)
        if os.name != "nt":                                   # a link out of the project (Windows: links need rights)
            (proj / "link.md").symlink_to("/etc/hosts")
            with self.assertRaises(ValueError) as e:
                await f(SID, "link.md")
            self.assertIn("не в папке этого проекта", str(e.exception))
        with self.assertRaises(ValueError) as e:
            await f("00000000-0000-4000-8000-000000000000", "CLAUDE.md")
        self.assertIn("Пульт не знает этой сессии", str(e.exception))

    async def test_turn_files_and_context(self):
        # a turn's files ride with its outcome (the app offers them to Telegram); a session learns about pult send at
        # its start — from the hook, only while the daemon runs
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir()
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        t0 = time.time() - 5
        (proj / "made.pdf").write_bytes(b"x" * 2048)
        lv = self.p.live_of(SID, PKEY)
        files, n = await self.p.files_of_turn(lv, types.SimpleNamespace(started=t0))
        self.assertEqual(([f["p"] for f in files], files[0]["size"], n), (["made.pdf"], 2048, 1))
        self.assertEqual(await self.p.files_of_turn(lv, None), ([], 0))
        os.utime(proj / "made.pdf", (t0 - 60, t0 - 60))
        # a turn that made files (stage F4): kept, its outcome carries the line to them, the result's button opens that
        # very turn; the screen goes ‹ › between kept turns and shows each file as it is now
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult")
        await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт"))
        (proj / "out").mkdir()
        (proj / "out" / "report.md").write_text("# Отчёт")
        await run_hook(ev("Stop", last_assistant_message="Готово.", background_tasks=[]))
        await until(lambda: (self.p.attn.rec.get(SID) or {}).get("turn_files"))
        tf = self.p.attn.rec[SID]["turn_files"]
        self.assertEqual((tf["n"], tf["size"]), (1, len("# Отчёт".encode())))
        await until(lambda: any("f_%s_%d" % (SID, tf["id"]) in (m.get("reply_markup") or "") for m in self.fake.of("sendMessage")))
        res = [m for m in self.fake.of("sendMessage") if "f_%s_" % SID in (m.get("reply_markup") or "")][-1]
        # the turn's files and Details in one row: both open the app
        self.assertIn([{"text": "📎 Файлы (1)", "url": "https://t.me/b/pult?startapp=f_%s_%d" % (SID, tf["id"])},
                       {"text": "Подробнее", "url": "https://t.me/b/pult?startapp=s_" + SID}],
                      json.loads(res["reply_markup"])["inline_keyboard"])
        self.assertLessEqual(len("f_%s_%d" % (SID, tf["id"])), 64)                      # Telegram's startapp limit
        got = await self.p.api_turn_files(SID)
        self.assertEqual((got["id"], [f["p"] for f in got["files"]], got["prev"], got["next"], got["project"]),
                         (tf["id"], [os.path.join("out", "report.md")], None, None, "proj"))
        tid2 = self.store.add_turn(SID, PKEY, time.time() - 1, 1.0, [{"p": "deck.pptx", "size": 5, "mt": time.time()},
                                                                     {"p": os.path.join("out", "report.md"), "size": 1, "mt": time.time()}], 2)
        got = await self.p.api_turn_files(SID)
        self.assertEqual((got["id"], got["prev"], got["next"], got["n"]), (tid2, tf["id"], None, 2))
        self.assertEqual([(f["p"], f["gone"], f["size"]) for f in got["files"]],
                         [("deck.pptx", True, 5), (os.path.join("out", "report.md"), False, len("# Отчёт".encode()))])
        self.assertEqual((await self.p.api_turn_files(SID, str(tf["id"])))["next"], tid2)
        self.assertEqual(await self.p.api_turn_files("00000000-0000-4000-8000-000000000000"), {"id": None, "files": []})
        with self.assertRaises(ValueError):
            await self.p.api_turn_files("../x")
        for i in range(pult_tg.TURNS_KEPT + 3):                         # kept: the latest 50 per session
            self.store.add_turn("00000000-0000-4000-8000-000000000001", PKEY, 0, 0, [], 0)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM turns WHERE sid LIKE '%0001'").fetchone()[0], pult_tg.TURNS_KEPT)
        out = await run_hook(ev("SessionStart", source="startup"), extra_env={"PULT_SOCK": os.environ["PULT_SOCK"]})
        ctx = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "SessionStart")
        self.assertIn("pult send", ctx["additionalContext"])
        self.assertIn("multiSelect: true", ctx["additionalContext"])      # ticks on the phone where options combine
        self.assertIn("more than one decision at once", ctx["additionalContext"])   # a decision — a card, not the text
        self.assertIn(".pultignore", ctx["additionalContext"])             # "don't search there" — Claude writes it (Q191)
        self.assertEqual(await run_hook(ev("SessionStart", source="startup"), extra_env={"PULT_SOCK": str(TMP / "нет.sock")}), "")
        self.assertEqual(await run_hook(ev("Stop"), extra_env={"PULT_SOCK": os.environ["PULT_SOCK"]}), "")

    async def test_turn_files_named_by_tools(self):
        # a big tree (2026-10-31): the walk stops early, but what the turn's own tools wrote is among its files — read
        # from its transcript — and the journal says the walk was cut
        proj = TMP / ("proj-" + self._testMethodName)
        (proj / "deep" / "x").mkdir(parents=True)
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        t0 = time.time() - 5
        made = proj / "deep" / "x" / "edited.py"
        made.write_text("x")
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                                        "message": {"role": "assistant", "content": [
                                            {"type": "tool_use", "id": "w1", "name": "Write", "input": {"file_path": str(made)}}]}}) + "\n")
        lv = self.p.live_of(SID, PKEY)
        lv.transcript = TP
        logged = []
        with mock.patch.object(F, "SCAN_MAX", 0), \
                mock.patch.object(pultd, "log", lambda *a: logged.append(" ".join(map(str, a)))):
            files, n = await self.p.files_of_turn(lv, types.SimpleNamespace(started=t0))
        self.assertEqual(([f["p"] for f in files], n), ([os.path.join("deep", "x", "edited.py")], 1))
        self.assertTrue(any("stopped after" in x for x in logged), logged)

    async def test_project_inbox_pictures(self):
        # the app shows a picture from a project's inbox in the chat; nothing outside it, nothing but pictures
        proj = TMP / ("proj-" + self._testMethodName)
        day = Path(F.drop_dir(str(proj)))
        day.mkdir(parents=True)
        png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
        (day / "план 1.png").write_bytes(png)
        (day / "notes.pdf").write_bytes(b"%PDF")
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        att = pultd.PW.inbox_name(str(day / "план 1.png"))
        self.assertEqual(att, {"name": day.name + "/план 1.png", "image": True, "inbox": True, "pkey": pultd.sanitize(str(proj))})
        self.store.set_topic(att["pkey"], str(proj), "proj", 78)
        self.assertEqual(base64.b64decode((await self.p.api_inbox(att["name"], att["pkey"]))["data"]), png)
        for name in [day.name + "/notes.pdf", day.name + "/../../x.png", "../план 1.png", "2026-10/план 1.png"]:
            with self.assertRaises(ValueError, msg=name):
                await self.p.api_inbox(name, att["pkey"])
        self.assertEqual(pultd.PW.inbox_name("/a/inbox/2026-10/app-1.jpg"), {"name": "2026-10/app-1.jpg", "image": True, "inbox": True})
        self.assertEqual(pultd.PW.inbox_name("/x/Downloads/a.pdf"), {"name": "a.pdf", "image": False, "inbox": False})
        # a document from the app goes to the project's inbox too
        body = self.p.with_uploads("Посмотри", [{"name": "смета.xlsx", "data": base64.b64encode(b"PK-xlsx").decode()}], str(proj))
        self.assertEqual(Path(R.attachments(body)[1][0]).read_bytes(), b"PK-xlsx")
        self.assertEqual(Path(R.attachments(body)[1][0]).parent, day)

    async def test_model_choice(self):
        # the model and effort for a session from Telegram: picked for a new task, switched live on a running one
        # (SDK set_model), kept for a resume; a VS Code tab keeps its own
        import claude_agent_sdk
        from types import SimpleNamespace
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            self.store.set_topic(PKEY, str(TMP), "proj", 77)
            await self.p.api_new(PKEY, "Fix this", model="opus", effort="high")
            self.assertEqual((drive.call_args.kwargs["model"], drive.call_args.kwargs["effort"]), ("opus", "high"))
            with self.assertRaises(ValueError):
                await self.p.api_new(PKEY, "Fix this", model="opus; rm -rf", effort="high")
            with self.assertRaises(ValueError):
                await self.p.api_new(PKEY, "Fix this", effort="turbo")
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        self.p.live_of(SID, PKEY).transcript = TP
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text("")
        control = mock.AsyncMock(return_value={})
        client = SimpleNamespace(set_model=mock.AsyncMock(), _query=SimpleNamespace(_send_control_request=control))
        self.p.driven[SID] = SimpleNamespace(busy=False, queued=None, bg=set(), q=asyncio.Queue(), client=client, want_model=None,
                                             want_effort=None, task=SimpleNamespace(cancel=lambda: None))
        res = await self.p.api_model(SID, "sonnet")
        client.set_model.assert_awaited_once_with("sonnet")
        self.assertEqual((res["live"], res["choice"]), (True, {"model": "sonnet"}))
        self.assertEqual(self.store.get("choice")[SID], {"model": "sonnet"})
        info = await self.p.api_session(SID)
        self.assertEqual((info["choice"], info["switch"], info["switch_effort"]), ({"model": "sonnet"}, True, True))
        # the effort on its own: the model stays; live through apply_flag_settings (probe_effort.py)
        res = await self.p.api_model(SID, effort="low")
        control.assert_awaited_once_with({"subtype": "apply_flag_settings", "settings": {"effortLevel": "low"}})
        self.assertEqual((res["live"], res["choice"]), (True, {"model": "sonnet", "effort": "low"}))
        self.assertEqual(client.set_model.await_count, 1)
        with self.assertRaises(ValueError):
            await self.p.api_model(SID, effort="turbo")
        with self.assertRaises(ValueError):
            await self.p.api_model(SID)
        await self.p.api_model(SID, "")                                            # back to the settings' default
        client.set_model.assert_awaited_with(None)
        self.assertEqual(self.store.get("choice")[SID], {"effort": "low"})
        await self.p.api_model(SID, effort="")
        control.assert_awaited_with({"subtype": "apply_flag_settings", "settings": {"effortLevel": None}})
        self.assertNotIn(SID, self.store.get("choice"))
        # an SDK without control requests: the choice is kept for the next start, not switched live
        self.p.driven[SID].client = SimpleNamespace(set_model=mock.AsyncMock())
        self.assertFalse((await self.p.api_model(SID, effort="high"))["live"])
        self.assertEqual(self.store.get("choice")[SID], {"effort": "high"})
        self.p.set_choice(SID, "", "")
        # a VS Code tab with the wrapper: the wrapper gets the request (probe_model.py: it switches the tab)
        del self.p.driven[SID]
        r, w = await pultd.open_link(os.environ["PULT_SOCK"])
        w.write(('{"op": "hello", "pid": 4545, "cwd": "/Users/x/proj", "sid": "%s", "version": "2.1.301"}\n' % SID).encode())
        await w.drain()
        await until(lambda: self.p.tab_for(SID))
        info = await self.p.api_session(SID)
        self.assertEqual((info["switch"], info["switch_effort"]), (False, False))   # an old wrapper: no way to switch
        with self.assertRaises(ValueError):
            await self.p.api_model(SID, "haiku")
        w.close()
        await until(lambda: not self.p.tab_for(SID))
        # a 0.9.8 wrapper: the model, not the effort — and a refused effort isn't kept as the choice
        r, w = await pultd.open_link(os.environ["PULT_SOCK"])
        w.write(('{"op": "hello", "pid": 4546, "cwd": "/Users/x/proj", "sid": "%s", "version": "2.1.301", "caps": ["model", "ctx"]}\n' % SID).encode())
        await w.drain()
        await until(lambda: self.p.tab_for(SID))
        res = await self.p.api_model(SID, "haiku")
        self.assertEqual(json.loads(await asyncio.wait_for(r.readline(), 3)), {"op": "model", "model": "haiku"})
        info = await self.p.api_session(SID)
        self.assertTrue(res["live"] and info["switch"])
        self.assertFalse(info["switch_effort"])
        with self.assertRaises(ValueError):
            await self.p.api_model(SID, effort="max")
        self.assertEqual(self.store.get("choice")[SID], {"model": "haiku"})
        w.close()
        await until(lambda: not self.p.tab_for(SID))
        # a wrapper from 0.9.9: the effort goes as a control request for this process only
        r, w = await pultd.open_link(os.environ["PULT_SOCK"])
        w.write(('{"op": "hello", "pid": 4547, "cwd": "/Users/x/proj", "sid": "%s", "version": "2.1.301", "caps": ["model", "ctx", "control"]}\n' % SID).encode())
        await w.drain()
        await until(lambda: self.p.tab_for(SID))
        self.assertTrue((await self.p.api_session(SID))["switch_effort"])
        res = await self.p.api_model(SID, effort="max")
        self.assertEqual(json.loads(await asyncio.wait_for(r.readline(), 3)),
                         {"op": "control", "request": {"subtype": "apply_flag_settings", "settings": {"effortLevel": "max"}}})
        self.assertEqual((res["live"], res["choice"]), (True, {"model": "haiku", "effort": "max"}))
        w.close()
        # a resume starts with the choice; a fake SDK client so the process isn't really started
        class Fake:
            def __init__(self, options): self.options = options
            async def __aenter__(self): return self
            async def __aexit__(self, *a): pass
            async def receive_messages(self):
                return
                yield
        self.p.driven.pop(SID, None)
        self.p.set_choice(SID, "opus", "xhigh")
        old = claude_agent_sdk.ClaudeSDKClient
        claude_agent_sdk.ClaudeSDKClient = Fake
        try:
            d = pultd.Driven(self.p, SID, "/Users/x/proj", resume=SID, model="opus", effort="xhigh")
            o = d.options()
            self.assertEqual((o.model, o.effort, o.resume), ("opus", "xhigh", SID))
            d.task.cancel()
        finally:
            claude_agent_sdk.ClaudeSDKClient = old

    async def test_default_choice(self):
        # Settings → Model and effort: Pult's own default for the sessions it starts; a session's own choice wins, each
        # half on its own; "" — back to Claude Code's settings, which Pult only reads; VS Code tabs keep theirs
        from types import SimpleNamespace
        self.assertEqual(self.p.wanted(None, None), (None, None))              # nothing anywhere — Claude Code decides
        res = await self.p.api_prefs(model="opus", effort="high")
        self.assertEqual((res["model"], res["effort"]), ("opus", "high"))
        self.assertEqual(self.p.prefs()["model"], "opus")                       # kept
        with self.assertRaises(ValueError):
            await self.p.api_prefs(model="opus; rm -rf")
        with self.assertRaises(ValueError):
            await self.p.api_prefs(effort="turbo")
        self.assertEqual((self.p.prefs()["model"], self.p.prefs()["effort"]), ("opus", "high"))   # a refusal changes nothing
        self.assertEqual(self.p.wanted("sonnet", None), ("sonnet", "high"))
        # the SDK options alone, on a stand-in: a real Driven would start a claude process
        d = SimpleNamespace(d=self.p, sid=SID, path="/Users/x/proj", resume=None, fork=False, want_model=None, want_effort=None,
                            _wait_hook=None)
        o = pultd.Driven.options(d)
        self.assertEqual((o.model, o.effort), ("opus", "high"))                 # a new session with nothing picked
        d.want_effort = "low"
        o = pultd.Driven.options(d)
        self.assertEqual((o.model, o.effort), ("opus", "low"))                  # the session's own effort, the default model
        # the forms and the session's menu say what "Default" is; a session open on the computer has Claude Code's
        self.assertEqual((await self.p.api_projects())["choice"], {"model": "opus", "effort": "high"})
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        self.p.live_of(SID, PKEY).transcript = TP
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text("")
        self.assertEqual((await self.p.api_session(SID))["default"], {"model": "opus", "effort": "high"})
        # "Default" on a running session goes to Pult's default, not to Claude Code's settings
        control = mock.AsyncMock(return_value={})
        client = SimpleNamespace(set_model=mock.AsyncMock(), _query=SimpleNamespace(_send_control_request=control))
        self.p.driven[SID] = SimpleNamespace(busy=False, queued=None, bg=set(), q=asyncio.Queue(), client=client, want_model="haiku",
                                             want_effort="max", task=SimpleNamespace(cancel=lambda: None))
        await self.p.api_model(SID, "", "")
        client.set_model.assert_awaited_once_with("opus")
        control.assert_awaited_once_with({"subtype": "apply_flag_settings", "settings": {"effortLevel": "high"}})
        self.assertEqual((self.p.driven[SID].want_model, self.p.driven[SID].want_effort), (None, None))   # follows the default
        del self.p.driven[SID]
        # back to Claude Code's settings: they are read for Settings, never written
        res = await self.p.api_prefs(model="", effort=None)
        self.assertEqual((res["model"], res["effort"]), (None, None))
        cc = TMP / "cc-settings.json"
        cc.write_text(json.dumps({"effortLevel": "xhigh", "model": "x y", "hooks": {}}))
        with mock.patch.object(pultd, "SETTINGS", cc):
            self.assertEqual((await self.p.api_settings())["cc"], {"model": None, "effort": "xhigh"})   # a bad name isn't shown
            cc.write_text("{broken")
            self.assertEqual(pultd.Pult.cc_choice(), {"model": None, "effort": None})
        with mock.patch.object(pultd, "SETTINGS", TMP / "none.json"):
            self.assertEqual(pultd.Pult.cc_choice(), {"model": None, "effort": None})

    async def test_cc_models(self):
        # Q173: each Claude Code version names its models at start-up (the answer to initialize, tests/probe_models.py);
        # Pult keeps the list per version and shows the names with versions — "Fable 5.2" — by the version the task runs on
        import claude_agent_sdk
        P = pult_parts
        row = lambda v, m, n: {"value": v, "resolvedModel": m, "displayName": n, "description": "…"}
        older = [row("default", "claude-opus-5-5", "Default (recommended)"), row("opus", "claude-opus-5-5", "Opus 5.5"),
                 row("claude-fable-5-2", "claude-fable-5-2", "Fable 5.2"), row("sonnet", "claude-sonnet-5-5", "Sonnet 5.5"),
                 row("haiku", "claude-haiku-5-5", "Haiku 5.5"), row("fable", "claude-fable-5-1", "Fable 5.1"),
                 row("claude-haiku-4-5-20251001", "claude-haiku-4-5-20251001", "Haiku 4.5"),
                 row("claude-sonnet-5", "claude-sonnet-5", "Sonnet 5"), row("claude-opus-5", "claude-opus-5", "Opus 5"),
                 row("claude-fable-5", "claude-fable-5", "Fable 5"), row("claude-opus-4-8", "claude-opus-4-8", "Opus 4.8")]
        newer = [r if r["value"] not in ("claude-fable-5-2", "fable") else
                 row("fable", "claude-fable-5-2", "Fable 5.2") if r["value"] == "claude-fable-5-2" else
                 row("claude-fable-5-1", "claude-fable-5-1", "Fable 5.1") for r in older]
        # 2.1.318: the row the server added (claude-fable-5-2) on top, the alias "fable" — still Fable 5.1 — below
        m = P.menu_of(P.model_rows(older))
        self.assertEqual([(r[0], r[1]) for r in m["main"]], [("claude-fable-5-2", "Fable 5.2"), ("opus", "Opus 5.5"),
                                                             ("sonnet", "Sonnet 5.5"), ("haiku", "Haiku 5.5")])
        self.assertEqual([r[1] for r in m["more"]], ["Fable 5.1", "Fable 5", "Opus 5", "Opus 4.8", "Sonnet 5", "Haiku 4.5"])
        self.assertEqual(m["more"][0][:2], ["fable", "Fable 5.1"])
        # 2.1.322: "fable" itself is Fable 5.2 — the alias goes on top, before a model id of the same model
        m = P.menu_of(P.model_rows(newer + [row("claude-fable-5-2", "claude-fable-5-2", "Fable 5.2")]))
        self.assertEqual(m["main"][0][:2], ["fable", "Fable 5.2"])
        self.assertEqual([r[1] for r in m["more"]][:2], ["Fable 5.1", "Fable 5"])     # Fable 5.2 isn't there twice
        # what isn't a list, or a row that can't go back to Claude Code as a model, stays out; the rule is pult_api's own
        self.assertIsNone(P.model_rows({"value": "opus"}))
        self.assertIsNone(P.model_rows([row("default", "claude-opus-5-5", "Default")]))
        self.assertEqual(P.model_rows([row("opus; rm -rf", "x", "Opus"), {"value": "opus"}, "opus", row("opus", None, " Opus ")]),
                         [["opus", "Opus", None]])
        self.assertEqual(P.MODEL_VALUE.pattern, pult_api.MODEL_RE.pattern)
        # kept per version, the six newest; a list that isn't one changes nothing
        self.assertTrue(self.p.cc_models_put("2.1.318", older))
        self.assertTrue(self.p.cc_models_put("2.1.322", newer))
        self.assertFalse(self.p.cc_models_put("2.1.323", "no list"))
        self.assertFalse(self.p.cc_models_put("x", older))
        for v in ("2.1.300", "2.1.301", "2.1.310", "2.1.319", "2.1.317"):
            self.p.cc_models_put(v, older)
        self.assertEqual(sorted(self.store.get("cc_models"), key=pult_parts.vnum),
                         ["2.1.301", "2.1.310", "2.1.317", "2.1.318", "2.1.319", "2.1.322"])
        self.assertEqual(self.p.cc_models_view("2.1.322")["main"][0][1], "Fable 5.2")
        self.assertIsNone(self.p.cc_models_view("2.1.200"))
        self.assertEqual((self.p.cc_model_of("fable", "2.1.318"), self.p.cc_model_of("fable", "2.1.322"),
                          self.p.cc_model_of("fable", "2.1.200")), ("claude-fable-5-1", "claude-fable-5-2", "fable"))
        # the screens: a VS Code tab — its own version's menu; a closed session, New task, Settings — the app's
        self.store.touch_session(SID, PKEY, path="/Users/x/proj")
        self.p.live_of(SID, PKEY).transcript = TP
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text("")
        with mock.patch.object(self.p, "app_cc_version", return_value="2.1.322"):
            self.assertEqual((await self.p.api_session(SID))["cc_models"]["v"], "2.1.322")
            self.assertEqual((await self.p.api_projects())["cc_models"]["main"][0][:2], ["fable", "Fable 5.2"])
            self.assertEqual((await self.p.api_settings())["cc_models"]["v"], "2.1.322")
            # a card before the first answer: the alias as the session's Claude Code resolves it — "Fable 5.2" in the app
            self.p.set_choice(SID, "fable", "")
            self.assertEqual(self.p.llm_view(SID, None), {"model": "claude-fable-5-2"})
            self.assertEqual(self.p.llm_view(SID, {"model": "claude-opus-5-5"}), {"model": "claude-opus-5-5"})   # it answered
            self.p.tabs[777] = types.SimpleNamespace(sid=SID, version="2.1.318", caps=["model", "ctx", "control"], pid=777)
            try:
                info = await self.p.api_session(SID)
                self.assertEqual((info["cc_models"]["v"], info["cc_models"]["main"][0][0]), ("2.1.318", "claude-fable-5-2"))
                self.assertEqual(self.p.llm_view(SID, None), {"model": "claude-fable-5-1"})        # the tab's "fable"
            finally:
                del self.p.tabs[777]
            self.p.set_choice(SID, "", "")
            with mock.patch.object(self.store, "vendor_of", return_value="deepseek"):
                self.assertIsNone((await self.p.api_session(SID))["cc_models"])           # its own models
        # a session Pult runs keeps its version's list at the start — the answer to initialize is in already
        self.store.put("cc_models", {})
        info = {"claude_code_version": "2.1.322", "models": newer}
        d = types.SimpleNamespace(store=self.store, cc_models_put=self.p.cc_models_put)
        dr = types.SimpleNamespace(d=d, sid=SID, cc_version=None)
        await pult_driven.Driven.models_seen(dr, types.SimpleNamespace(get_server_info=mock.AsyncMock(return_value=info)))
        self.assertEqual((dr.cc_version, sorted(self.store.get("cc_models"))), ("2.1.322", ["2.1.322"]))
        self.store.put("cc_models", {})
        with mock.patch.object(self.store, "vendor_of", return_value="deepseek"):     # another vendor's: not kept
            await pult_driven.Driven.models_seen(dr, types.SimpleNamespace(get_server_info=mock.AsyncMock(return_value=info)))
        await pult_driven.Driven.models_seen(dr, types.SimpleNamespace())             # an SDK without it: no harm
        self.assertEqual(self.store.get("cc_models"), {})
        # a version without a list is read: Claude Code started with nothing of the owner's, nothing asked, closed
        seen = []

        class Fake:
            def __init__(self, options):
                seen.append(options)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def get_server_info(self):
                if "no-login" in str(seen[-1].cli_path):
                    raise RuntimeError("not logged in")
                return info

            async def query(self, text):
                raise AssertionError("nothing is asked")
        with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", Fake):
            self.assertTrue(await self.p.cc_models_read("2.1.322", TMP / "claude"))
            o = seen[-1]
            self.assertEqual((o.setting_sources, o.tools, o.env["PULT_OFF"], str(o.cli_path)), ([], [], "1", str(TMP / "claude")))
            self.assertFalse(Path(o.cwd).exists())                                     # its empty folder is gone
            self.assertFalse(await self.p.cc_models_read("2.1.330", TMP / "no-login" / "claude"))
            # which versions: the app's, the tabs', the newest downloaded — once, then not before it's a day old
            self.store.put("cc_models", {})
            self.p.cc_models_tried.clear()
            # the program's own name on this system: claude.exe on Windows (the first CI run there didn't find "claude")
            ext = TMP / "ext-models" / "anthropic.claude-code-2.1.318-darwin-arm64" / "resources" / "native-binary" / pult_os.CLAUDE_EXE
            ext.parent.mkdir(parents=True, exist_ok=True)
            ext.write_text("")
            app = TMP / "claude" / "2.1.322" / pult_os.CLAUDE_EXE
            self.p.tabs[778] = types.SimpleNamespace(sid=None, version="2.1.318", caps=[], pid=778)
            with mock.patch.object(pult_parts, "EXT_DIRS", [ext.parents[3]]), \
                    mock.patch.object(self.p, "app_cli", return_value=app), \
                    mock.patch.object(self.p, "cc_models_read", mock.AsyncMock(return_value=True)) as rd:
                try:
                    await self.p.cc_models_look()
                    self.assertEqual([c.args[:2] for c in rd.call_args_list], [("2.1.322", app), ("2.1.318", ext)])
                    await self.p.cc_models_look()                       # tried a moment ago: not again yet
                    self.assertEqual(rd.await_count, 2)
                finally:
                    del self.p.tabs[778]

    async def test_driven_big_line(self):
        # a picture Claude reads comes in the stream's line twice: one ~470 KB screenshot made a line over the SDK's
        # own 1 MB limit, and a session from the app crashed in its first turn (2026-10-21). Through the real SDK,
        # with a stand-in claude: a 2 MB line passes, and with the SDK's default the same line still cuts it off
        fake = str(fake_claude(TMP / "claude-big-line", BIG_LINE))

        class D(pultd.Driven):
            def options(self):
                o = super().options()
                o.cli_path = fake
                return o

        d = D(self.p, SID, str(TMP))
        d.q.put_nowait(("глянь", None))
        await until(lambda: d.result.is_set() and not d.asking, timeout=20)
        await asyncio.sleep(0.3)
        self.assertFalse(d.task.done())               # the turn ended with its result, the session is alive
        d.q.put_nowait(None)
        await asyncio.wait_for(d.task, 10)
        old, pult_driven.SDK_LINE_MAX = pult_driven.SDK_LINE_MAX, 1024 * 1024
        try:
            d = D(self.p, SID, str(TMP))
            d.q.put_nowait(("глянь", None))
            await asyncio.wait_for(d.task, 20)        # the old limit: the reader fails and the session ends
            # after a reader error the SDK ends the process but leaves its stdout pipe to the garbage collector:
            # collect while the loop still runs (in the daemon the collector does it in its own time); not `del`: the
            # lambda above holds the name, and a deleted one reads as undefined to the linter
            d = None
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", ResourceWarning)
                gc.collect()
                await asyncio.sleep(0.1)
                gc.collect()
        finally:
            pult_driven.SDK_LINE_MAX = old

    async def test_new_session_before_transcript(self):
        # the app opens a new session at once, before Claude Code has written its file: an empty chat, not
        # "transcript not found" (2026-10-21); without a process of Pult's own a missing file is still an error
        from types import SimpleNamespace
        base = TMP / "claude-projects-fresh"
        (base / PKEY).mkdir(parents=True, exist_ok=True)
        SID2 = "22222222-3333-4444-5555-666666666666"
        self.store.touch_session(SID2, PKEY, path="/Users/x/proj", driven=True)
        old, pultd.CLAUDE_PROJECTS = pultd.CLAUDE_PROJECTS, base
        try:
            with self.assertRaises(ValueError):
                await self.p.api_session(SID2)
            self.p.live_of(SID2, PKEY).driven = True
            self.p.driven[SID2] = SimpleNamespace(busy=True, queued=None, bg=set(), q=asyncio.Queue(), client=None,
                                                  task=SimpleNamespace(cancel=lambda: None))
            info = await self.p.api_session(SID2)
            self.assertEqual((info["sid"], info["page"]["items"], info["page"]["end"]), (SID2, [], None))
            # the file appears: the next read finds it
            (base / PKEY / (SID2 + ".jsonl")).write_text(json.dumps(
                {"type": "user", "message": {"role": "user", "content": "глянь"}, "timestamp": "2026-10-21T14:00:03.000Z"}) + "\n")
            info = await self.p.api_session(SID2)
            self.assertEqual([i.get("text") for i in info["page"]["items"]], ["глянь"])
        finally:
            pultd.CLAUDE_PROJECTS = old
            self.p.driven.pop(SID2, None)

    async def test_project_counts(self):
        # the app's project list: open sessions, working, waiting — from `claude agents`, Pult's own sessions and
        # live turns; active projects come first
        from types import SimpleNamespace
        base = TMP / "claude-projects-counts"
        for pkey in (PKEY, "-Users-x-other"):
            (base / pkey).mkdir(parents=True, exist_ok=True)
            (base / pkey / "a.jsonl").write_text("{}")
        fs = TMP / "fs-counts"
        for name in ("proj", "other"):
            (fs / name).mkdir(parents=True, exist_ok=True)            # the list keeps only folders that exist
        os.utime(base / "-Users-x-other" / "a.jsonl", (time.time() + 100, time.time() + 100))   # the most recent
        self.store.set_topic(PKEY, str(fs / "proj"), "proj", None)
        self.store.set_topic("-Users-x-other", str(fs / "other"), "other", None)
        SID2 = "22222222-3333-4444-5555-666666666666"
        self.store.touch_session(SID2, PKEY, path="/Users/x/proj", driven=True)
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "cwd": "/Users/x/proj", "status": "idle"}])
        self.p.driven[SID2] = SimpleNamespace(busy=True, queued=None, bg=set(), q=asyncio.Queue(), path="/Users/x/proj", client=None,
                                              task=SimpleNamespace(cancel=lambda: None))
        lv = self.p.live_of(SID, PKEY)
        lv.pending["r1"] = SimpleNamespace(fut=asyncio.get_running_loop().create_future())
        old = pultd.CLAUDE_PROJECTS
        pultd.CLAUDE_PROJECTS = base
        try:
            rows = (await self.p.api_projects())["projects"]
        finally:
            pultd.CLAUDE_PROJECTS = old
        self.assertEqual([(r["pkey"], r["open"], r["work"], r["ask"]) for r in rows],
                         [(PKEY, 2, 1, 1), ("-Users-x-other", 0, 0, 0)])            # active first, despite recency

    async def test_vendors(self):
        # stage M, step 2: a session on another vendor's model inside Claude Code — only in an allowed project, only
        # with the owner's key; its profile in the process's environment; its continuations and copies stay on it; the
        # project's default; a session whose key is gone never starts (the subscription's token would go there)
        import claude_agent_sdk
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir()
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        started = []

        class Fake:                       # Claude Code that only shows what it would be started with
            def __init__(self, options):
                started.append(options)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def query(self, text):
                pass

            async def interrupt(self):
                pass

            async def set_model(self, m):
                pass

            async def receive_messages(self):
                await asyncio.Event().wait()
                yield
        key = "sk-" + "d" * 30
        with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", Fake):
            # a project is Claude's until the owner gives it another model (stage M, 7.2): a task asked of another is
            # refused (an app from before 7.2 picked one per task), and without the key the project can't get it
            with self.assertRaises(ValueError) as e:
                await self.p.api_new(PKEY, "Почини тесты", vendor="deepseek")
            self.assertIn("не модель этого проекта", str(e.exception))
            with self.assertRaises(ValueError) as e:
                await self.p.api_project_model(PKEY, "deepseek")
            self.assertIn("ключа ещё нет", str(e.exception))
            with self.assertRaises(ValueError):
                await self.p.api_project_model(PKEY, "nope")
            self.assertEqual(self.p.project_model(PKEY), "claude")
            # the key: checked with the vendor, kept in the settings file, never shown back
            with mock.patch.object(V, "check_key", mock.AsyncMock(return_value="deepseek-flash")) as chk:
                self.assertEqual(await self.p.api_vendor_key("deepseek", key), {"key": True, "model": "deepseek-flash", "warn": None})
            self.assertEqual(chk.call_args.args[1], key)
            self.assertIn("PULT_VENDOR_KEY_DEEPSEEK=" + key, Path(os.environ["PULT_ENV"]).read_text())
            vs = (await self.p.api_projects())["vendors"]
            self.assertEqual([(v["id"], v["key"]) for v in vs], [("deepseek", True), ("glm", False), ("kimi", False), ("local", False)])
            self.assertNotIn(key, json.dumps(vs) + json.dumps((await self.p.api_settings())["vendors"]))
            # the project's model — DeepSeek: the owner's choice is the permission for it; a review by another vendor
            # stays apart (vendors.ok), and the helper Claude haiku is off with it
            page = await self.p.api_project_model(PKEY, "deepseek")
            self.assertEqual((page["model"]["id"], page["model"]["cloud"], page["model"]["sub"], page["review"]["ok"], page["haiku"],
                              page["topic"], page["busy"]), ("deepseek", True, "deepseek-flash[1m]", False, False, "full", []))
            self.assertFalse(self.p.vendors_ok(PKEY))
            # a new task on DeepSeek: its session runs on the profile, the key in both places, hidden from VS Code
            sid = (await self.p.api_new(PKEY, "Почини тесты", model="deepseek-v4-pro[1m]", effort="high"))["sid"]
            await until(lambda: started)
            o = started[-1]
            self.assertEqual(self.store.vendor_of(sid), "deepseek")
            self.assertEqual((o.model, getattr(o, "effort", None), o.env["ANTHROPIC_BASE_URL"], o.env["ANTHROPIC_AUTH_TOKEN"],
                              o.env["ANTHROPIC_API_KEY"], o.env["CLAUDE_CODE_ENTRYPOINT"], o.env["PULT_DRIVEN"]),
                             ("deepseek-v4-pro[1m]", None, "https://api.deepseek.com/anthropic", key, key, "sdk-py", "1"))
            view = (await self.p.api_session(sid))["vendor"]
            self.assertEqual((view["id"], view["name"], view["models"][0]), ("deepseek", "DeepSeek", "deepseek-flash[1m]"))
            with self.assertRaises(ValueError):
                await self.p.api_model(sid, effort="high")              # how hard it thinks is the vendor's own
            # Claude doesn't take a task of this project, even asked by name
            with self.assertRaises(ValueError) as e:
                await self.p.api_new(PKEY, "А это — Claude", vendor="claude")
            self.assertIn("не модель этого проекта", str(e.exception))
            # a task from Telegram (it doesn't say whose) goes to the project's model
            row = next((x for x in (await self.p.api_projects())["projects"] if x["pkey"] == PKEY), None)
            if row:
                self.assertEqual((row["model"], row["who"]), ("deepseek", "deepseek"))
            sid_t = "77777777-2222-3333-4444-555555555555"
            await self.p.drive(sid_t, str(proj), "из Telegram", None, pkey=PKEY)
            self.assertEqual(self.store.vendor_of(sid_t), "deepseek")
            # a copy of a DeepSeek session stays on DeepSeek
            await self.p.drive(sid, str(proj), "копия", None, pkey=PKEY, fork=True)
            await until(lambda: any(o.fork_session for o in started))
            copy = next(o for o in started if o.fork_session)
            self.assertEqual((self.store.vendor_of(copy.session_id), copy.env["ANTHROPIC_BASE_URL"]),
                             ("deepseek", "https://api.deepseek.com/anthropic"))
            # the model doesn't change while anything runs in the project (Q138): its sessions are at work
            with self.assertRaises(ValueError) as e:
                await self.p.api_project_model(PKEY, "claude")
            self.assertIn("Сейчас нельзя", str(e.exception))
            self.assertEqual(self.p.project_model(PKEY), "deepseek")
            # "Disallow" stops only reviews now: the project's own model goes on
            (TMP / "projects" / PKEY).mkdir(parents=True, exist_ok=True)
            (TMP / "projects" / PKEY / (sid + ".jsonl")).write_text(tline("user", "Почини тесты", ago=60) + "\n")
            await self.p.api_vendors_ok(PKEY, True)
            await self.p.api_vendors_ok(PKEY, False)
            await asyncio.sleep(0.05)
            self.assertIn(sid, self.p.driven)
            self.assertIsNone(self.p.vendor_stop(sid, PKEY))
            # once nothing runs, the model changes; DeepSeek's tasks are read only then — from the app, from Telegram, by
            # a copy, by a change of its model — and the topic's plain text no longer goes to one of them
            for dr in list(self.p.driven.values()):
                dr.task.cancel()
            await asyncio.sleep(0.05)
            self.p.driven.clear()
            page = await self.p.api_project_model(PKEY, "claude")
            self.assertEqual((page["model"]["id"], page["haiku"]), ("claude", True))
            self.assertIsNone(self.p.focus_of(PKEY))
            for go in (lambda: self.p.api_send(sid, "дальше"),
                       lambda: self.p.drive(sid, str(proj), "дальше", None, pkey=PKEY, resume=sid, app=True),
                       lambda: self.p.drive(sid, str(proj), "копия", None, pkey=PKEY, fork=True, app=True),
                       lambda: self.p.api_model(sid, model="deepseek-flash"),
                       lambda: self.p.api_resume_at(sid, 0)):
                with self.assertRaises(ValueError) as e:
                    await go()
                self.assertIn("только для чтения", str(e.exception))
            n = len(started)
            await self.p.continue_session(sid, "дальше", 70, 77)
            await until(lambda: any("только для чтения" in t for t in self.texts()))
            self.assertEqual(len(started), n)
            self.assertIsNone(self.p.focus_of(PKEY))                  # the refusal didn't take the topic's focus
            got = await self.p.api_session(sid)
            self.assertEqual((got["ro"], got["second"]["can"]), ({"name": "DeepSeek", "its": "Claude"}, False))
            # Claude's task is Claude's again
            sid_c = (await self.p.api_new(PKEY, "А это — Claude"))["sid"]
            await until(lambda: len(started) == n + 1)
            self.assertIsNone(self.store.vendor_of(sid_c))
            self.assertNotIn("ANTHROPIC_BASE_URL", started[-1].env)
            self.assertEqual(started[-1].env["CLAUDE_CODE_ENTRYPOINT"], "claude-vscode")
            self.assertIsNone(self.p.read_only(sid_c, PKEY))
            # the model of new projects (Q147, before — "who does new tasks by default"): a vendor with its key; a
            # project already there keeps its own
            self.assertEqual(await self.p.api_vendor_all("deepseek"), {"vendor": "deepseek"})
            self.assertEqual(self.p.project_model(PKEY), "claude")
            self.assertEqual((await self.p.api_projects())["vendor_all"], "deepseek")
            with self.assertRaises(ValueError):
                await self.p.api_vendor_all("glm")                         # no key
            # back to DeepSeek; its key removed: no task of the project starts — nor on Claude in its place (Q143)
            for dr in list(self.p.driven.values()):
                dr.task.cancel()
            await asyncio.sleep(0.05)
            self.p.driven.clear()
            await self.p.api_project_model(PKEY, "deepseek")
            self.assertEqual((await self.p.api_vendor_key("deepseek", ""))["key"], False)
            self.assertNotIn("PULT_VENDOR_KEY_DEEPSEEK", Path(os.environ["PULT_ENV"]).read_text())
            n = len(started)
            with self.assertRaises(ValueError) as e:
                await self.p.drive(sid, str(proj), "дальше", None, pkey=PKEY, resume=sid, app=True)
            self.assertIn("ключа больше нет", str(e.exception))
            self.assertFalse(await self.p.drive(sid, str(proj), "дальше", None, pkey=PKEY, resume=sid))
            await until(lambda: any("ключа больше нет" in t for t in self.texts()))
            with self.assertRaises(ValueError) as e:
                await self.p.api_new(PKEY, "Новая задача")
            self.assertIn("ключа ещё нет", str(e.exception))
            self.assertFalse(await self.p.drive("77777777-2222-3333-4444-555555555556", str(proj), "из Telegram", None, pkey=PKEY))
            await asyncio.sleep(0.1)
            self.assertEqual(len(started), n)                            # nothing started without the key
            self.assertEqual(self.p.project_model(PKEY), "deepseek")      # the project keeps its model
            self.assertIsNone(self.p.vendor_all())                       # new projects: Claude again
            with self.assertRaises(ValueError) as e:                     # nor can it get another model's name back
                await self.p.api_project_model(PKEY, "glm")
            self.assertIn("ключа ещё нет", str(e.exception))
            # the owner's own list of models; a bad one is refused
            r = await self.p.api_vendor_models("deepseek", "deepseek-v4-pro[1m], deepseek-flash")
            self.assertEqual((r["models"], r["fast"]), (["deepseek-v4-pro[1m]", "deepseek-flash"], "deepseek-flash"))
            with self.assertRaises(ValueError):
                await self.p.api_vendor_models("deepseek", "no good!")
            self.assertEqual((await self.p.api_vendor_models("deepseek", ""))["models"][0], "deepseek-flash[1m]")
            # the list (2026-11-08): the ticks, the starred first, and the helpers' model by name; the row says what
            # Pult knows of the vendor's models and their prices
            r = await self.p.api_vendor_models("deepseek", ["deepseek-v4-pro[1m]", "deepseek-flash[1m]", "deepseek-flash"],
                                               fast="deepseek-flash[1m]")
            self.assertEqual((r["models"], r["fast"], r["vendor"]["fast"]), (["deepseek-v4-pro[1m]", "deepseek-flash[1m]",
                                                                              "deepseek-flash"], "deepseek-flash[1m]", "deepseek-flash[1m]"))
            self.assertEqual((r["vendor"]["known"], r["vendor"]["price"]["deepseek-flash"]),
                             (V.PRESETS["deepseek"]["models"], [0.15, 0.6]))
            r = await self.p.api_vendor_models("deepseek", "deepseek-v4-pro[1m], deepseek-flash[1m]")   # an app before the list
            self.assertEqual(r["fast"], "deepseek-flash[1m]")            # keeps the helpers' model while it is ticked
            r = await self.p.api_vendor_models("deepseek", ["deepseek-v4-pro[1m]"], fast="deepseek-flash[1m]")
            self.assertEqual((r["models"], r["fast"]), (["deepseek-v4-pro[1m]"], "deepseek-v4-pro[1m]"))
            self.assertEqual((await self.p.api_vendor_models("deepseek", ""))["models"][0], "deepseek-flash[1m]")
            # a key that is good with a model's name the vendor doesn't know is kept, with words about the name
            err = V.VendorError("model", "Model Not Exist")
            with mock.patch.object(V, "check_key", mock.AsyncMock(side_effect=err)):
                r = await self.p.api_vendor_key("deepseek", key)
            self.assertTrue(r["key"])
            self.assertIn("не имя модели", r["warn"])
            for code in ("key", "balance", "net"):
                with mock.patch.object(V, "check_key", mock.AsyncMock(side_effect=V.VendorError(code, "x"))):
                    with self.assertRaises(ValueError):
                        await self.p.api_vendor_key("glm", key)
            self.assertFalse(self.p.vendor_key("glm"))
        for dr in list(self.p.driven.values()):
            dr.task.cancel()

    async def test_local_model(self):
        # stage M, step 6: one's own model through Ollama — no key (a fixed stand-in in both places), turned on by a
        # check that found a model with tools and a context known and big enough; no project's permission (the code
        # stays home); five tools, one model for every role, the compaction window its context; a task doesn't start
        # while the server doesn't answer — from the app it says why, from Telegram too
        import claude_agent_sdk
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir()
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        started = []

        class Fake:
            def __init__(self, options):
                started.append(options)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def query(self, text):
                pass

            async def interrupt(self):
                pass

            async def set_model(self, m):
                pass

            async def receive_messages(self):
                await asyncio.Event().wait()
                yield
        found = {"version": "0.40.14", "models": [{"name": "gemma4-32k", "ctx": 32768, "tools": True},
                                                   {"name": "qwen3.5:4b", "ctx": None, "tools": True},
                                                   {"name": "tiny", "ctx": 8192, "tools": True},
                                                   {"name": "embed", "ctx": 65536, "tools": False}]}
        with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", Fake), \
                mock.patch.object(V, "reach", mock.AsyncMock(return_value=True)) as reach:
            self.assertFalse(self.p.vendor_key("local"))
            with self.assertRaises(ValueError) as e:
                await self.p.api_project_model(PKEY, "local")
            self.assertIn("выключена", str(e.exception))
            with self.assertRaises(ValueError) as e:            # only this computer's own address
                await self.p.api_vendor_local("http://10.20.10.5:11434")
            self.assertIn("Только адрес", str(e.exception))
            with self.assertRaises(ValueError):                 # no key of its own to set
                await self.p.api_vendor_key("local", "k" * 20)
            # nothing fits: found, but stays off, and says how to make one
            small = {"version": "0.40.14", "models": [{"name": "tiny", "ctx": 8192, "tools": True}]}
            with mock.patch.object(V, "check_local", mock.AsyncMock(return_value=small)):
                r = await self.p.api_vendor_local("http://127.0.0.1:11434")
            self.assertFalse(r["vendor"]["key"])
            self.assertIn("num_ctx 32768", r["words"])
            with mock.patch.object(V, "check_local", mock.AsyncMock(return_value=found)) as chk:
                r = await self.p.api_vendor_local("http://localhost:11500/")
            self.assertEqual(chk.call_args.args[0], "http://localhost:11500")
            v = r["vendor"]
            self.assertEqual((v["key"], v["local"], v["models"], v["url"], v["name"], v["short"]),
                             (True, True, ["gemma4-32k"], "http://localhost:11500", "Своя модель", "Своя"))
            self.assertIn("gemma4-32k", r["words"])
            self.assertIn("32K", r["words"])
            env_file = Path(os.environ["PULT_ENV"])                  # nothing written for it: no key of its own
            self.assertNotIn("PULT_VENDOR_KEY_LOCAL", env_file.read_text() if env_file.exists() else "")
            # a project of one's own model: no permission — the code stays home (stage M, 7.2: the project's model)
            self.assertFalse(self.p.vendors_ok(PKEY))
            page = await self.p.api_project_model(PKEY, "local")
            self.assertEqual((page["model"]["id"], page["model"]["local"], page["model"]["cloud"], page["model"]["sub"]),
                             ("local", True, False, "gemma4-32k"))
            sid = (await self.p.api_new(PKEY, "Почини тесты"))["sid"]
            await until(lambda: started)
            o = started[-1]
            self.assertEqual(self.store.vendor_of(sid), "local")
            self.assertEqual((o.model, o.env["ANTHROPIC_BASE_URL"], o.env["ANTHROPIC_AUTH_TOKEN"], o.env["ANTHROPIC_API_KEY"],
                              o.env["ANTHROPIC_DEFAULT_HAIKU_MODEL"], o.env["CLAUDE_CODE_SUBAGENT_MODEL"],
                              o.env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"], o.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"], o.tools),
                             ("gemma4-32k", "http://localhost:11500", V.LOCAL_KEY, V.LOCAL_KEY, "gemma4-32k", "gemma4-32k",
                              "32768", "8192", list(V.LOCAL_TOOLS)))
            self.assertIn("127.0.0.1", o.env["NO_PROXY"])
            self.assertEqual(reach.call_args.args[0], "http://localhost:11500")
            self.assertIsNone(self.p.vendor_stop(sid, PKEY))
            self.assertEqual(self.p.llm_view(sid, {}), {"vendor": "Своя", "model": "gemma4-32k"})
            view = (await self.p.api_session(sid))["vendor"]
            self.assertEqual((view["id"], view["short"], view["local"], view["models"]), ("local", "Своя", True, ["gemma4-32k"]))
            # a task from Telegram goes to it too; the model of new projects can be it
            sid_t = "77777777-2222-3333-4444-666666666666"
            await self.p.drive(sid_t, str(proj), "из Telegram", None, pkey=PKEY)
            self.assertEqual(self.store.vendor_of(sid_t), "local")
            await until(lambda: len(started) == 2)
            self.assertEqual((await self.p.api_vendor_all("local"))["vendor"], "local")
            # the computer with the model is off: nothing starts — nor with Claude in its place; the app hears why,
            # Telegram too
            reach.return_value = False
            n = len(started)
            with self.assertRaises(ValueError) as e:
                await self.p.api_new(PKEY, "Ещё")
            self.assertIn("не отвечает", str(e.exception))
            self.assertNotIn("с Claude", str(e.exception))
            self.assertFalse(await self.p.drive("77777777-2222-3333-4444-777777777777", str(proj), "из Telegram", None, pkey=PKEY))
            await until(lambda: any("не отвечает" in t for t in self.texts()))
            self.assertEqual(len(started), n)
            # turned off: its tasks can't go on nor start, the model of new projects goes back to Claude; the project
            # keeps its model
            r = await self.p.api_vendor_local(on=False)
            self.assertFalse(r["vendor"]["key"])
            self.assertIsNone(self.p.vendor_all())
            self.assertIn("выключена", self.p.vendor_stop(sid, PKEY))
            with self.assertRaises(ValueError) as e:
                await self.p.api_new(PKEY, "Ещё")
            self.assertIn("выключена", str(e.exception))
            self.assertEqual(self.p.project_model(PKEY), "local")

    async def test_local_model_list(self):
        # one's own model's list (2026-11-08): the ticks and the star; a model the owner unticked stays so after the next
        # check, one new on the server comes ticked; a copy with a context and its base are one; "Make a copy with 32K";
        # the quiet look as Settings open — what is new shows, a silent server or none that fits changes nothing
        w1, w2 = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
        one = lambda name, ctx, w, tools=True, top=262144: {"name": name, "ctx": ctx, "tools": tools, "size": 3 * 10 ** 9,  # noqa: E731
                                                            "params": "4.2B", "max": top, "w": w}
        found = {"version": "0.40.14", "models": [one("a-32k", 32768, w1), one("a", None, w1), one("b-16k", 16384, w2),
                                                   one("c", None, "cccccccccccc"), one("emb", 65536, "e" * 12, tools=False),
                                                   one("old", None, "f" * 12, top=8192)]}
        check = mock.AsyncMock(return_value=found)
        with mock.patch.object(V, "check_local", check):
            r = await self.p.api_vendor_local("http://127.0.0.1:11434")
            v = r["vendor"]
            self.assertEqual((v["key"], v["models"], v["fit"], v["copy"], v["min"]),
                             (True, ["a-32k", "b-16k"], ["a-32k", "b-16k"], V.LOCAL_CTX_COPY, V.LOCAL_CTX_MIN))
            self.assertEqual(v["kin"], {"a-32k": {"from": "a"}, "a": {"copy": "a-32k"}})
            # the star on b-16k, a-32k unticked: the next check leaves it so
            r = await self.p.api_vendor_models("local", ["b-16k", "a-32k"])
            self.assertEqual(r["models"], ["b-16k", "a-32k"])
            r = await self.p.api_vendor_models("local", "b-16k")         # the app sends the ticks as a line too
            self.assertEqual((r["models"], r["vendor"]["fit"]), (["b-16k"], ["a-32k", "b-16k"]))
            self.assertEqual(self.p.vendor_profiles()["local"]["models"], ["b-16k"])
            r = await self.p.api_vendor_local("http://127.0.0.1:11434")
            self.assertEqual(r["vendor"]["models"], ["b-16k"])
            for bad in ("c", "nope", ""):                                # only the server's own that fit, at least one
                with self.assertRaises(ValueError) as e:
                    await self.p.api_vendor_models("local", bad)
                self.assertIn("Только подходящие модели Ollama", str(e.exception))
            # the quiet look: nothing new — nothing changes, no words
            n = check.await_count
            r = await self.p.api_vendor_local(quiet=True)
            self.assertEqual((check.await_count, r["words"], r["vendor"]["models"], "down" in r), (n + 1, "", ["b-16k"], False))
            # a model made on the server since comes ticked at once
            found["models"].append(one("d-32k", 32768, "dddddddddddd"))
            r = await self.p.api_vendor_local(quiet=True)
            self.assertEqual((r["words"], r["vendor"]["models"], r["vendor"]["fit"]), ("", ["b-16k", "d-32k"], ["a-32k", "b-16k", "d-32k"]))
        # a silent server, or none that fits: only a line — the model stays on with its list
        with mock.patch.object(V, "check_local", mock.AsyncMock(side_effect=V.VendorError("net", "ConnectError"))):
            r = await self.p.api_vendor_local(quiet=True)
        self.assertIn("никто не отвечает", r["down"])
        self.assertEqual((r["vendor"]["key"], r["vendor"]["models"]), (True, ["b-16k", "d-32k"]))
        with mock.patch.object(V, "check_local", mock.AsyncMock(return_value={"version": "0.40.14", "models": [one("c", None, "c" * 12)]})):
            r = await self.p.api_vendor_local(quiet=True)
        self.assertIn("num_ctx 32768", r["down"])
        self.assertEqual((r["vendor"]["key"], r["vendor"]["models"]), (True, ["b-16k", "d-32k"]))
        # a copy with a context, on the owner's tap: made, then checked — it comes ticked
        made = []

        async def make(url, name, ctx, taken, transport=None):
            made.append((url, name, ctx, sorted(taken)))
            found["models"].append(one(V.copy_name(name, ctx, taken), ctx, "cccccccccccc"))
            return V.copy_name(name, ctx, taken)
        with mock.patch.object(V, "check_local", mock.AsyncMock(return_value=found)), mock.patch.object(V, "make_copy", make):
            r = await self.p.api_vendor_copy("c")
            self.assertEqual(made[-1][:3], ("http://127.0.0.1:11434", "c", 32768))
            self.assertEqual((r["made"], r["vendor"]["models"], r["vendor"]["kin"]["c"]), ("c-32k", ["b-16k", "d-32k", "c-32k"], {"copy": "c-32k"}))
            self.assertIn("Готово: c-32k", r["words"])
            for bad, words in (("a-32k", "не исправит"), ("emb", "не исправит"), ("old", "обучена только на 8K"), ("nope", "не исправит")):
                with self.assertRaises(ValueError) as e:               # one that fits, can't use tools, too small, unknown
                    await self.p.api_vendor_copy(bad)
                self.assertIn(words, str(e.exception))
        with mock.patch.object(V, "check_local", mock.AsyncMock(return_value=found)), \
                mock.patch.object(V, "make_copy", mock.AsyncMock(side_effect=V.VendorError("other", "disk full"))):
            with self.assertRaises(ValueError) as e:
                await self.p.api_vendor_copy("a")
            self.assertIn("disk full", str(e.exception))
        # off: the quiet look doesn't ask the server
        await self.p.api_vendor_local(on=False)
        quiet = mock.AsyncMock(return_value=found)
        with mock.patch.object(V, "check_local", quiet):
            r = await self.p.api_vendor_local(quiet=True)
        self.assertEqual((quiet.await_count, r["vendor"]["key"]), (0, False))
        for dr in list(self.p.driven.values()):
            dr.task.cancel()

    async def test_local_panel(self):
        # one's own model's panel (stage M, step 6.4; Q165–Q168): the server's disk and card from the reader beside
        # Ollama, its models by their weights — a copy with a context and its base once on the disk — what is in memory;
        # unload and remove never under a running task; a download — the look first (its size, the room after it, the
        # card), then the server's own, its progress in the panel, on Home and in `pult busy`; stopped — it says so
        G = 1000 ** 3
        one = lambda name, ctx, w, size: {"name": name, "ctx": ctx, "tools": True, "size": size, "params": "9.0B",  # noqa: E731
                                          "max": 262144, "w": w}
        found = {"version": "0.40.14", "models": [one("qwen9b-32k", 32768, "q" * 12, int(6.55 * G)), one("qwen3.5:9b", None, "q" * 12, int(6.55 * G)),
                                                   one("gemma4-32k", 32768, "g" * 12, int(8.02 * G)), one("gemma4:12b", None, "g" * 12, int(8.02 * G)),
                                                   one("qwen3.5:4b", None, "s" * 12, int(3.32 * G))]}
        info = {"name": "homelab", "disk": {"label": "C:", "total": 2047249215488, "free": 149577232384},
                "gpu": {"name": "RTX", "total": 16376 * 2 ** 20, "used": 608 * 2 ** 20}}
        mem = []

        async def now(url, transport=None):
            return {"version": "0.40.14", "tags": [{"name": m["name"], "size": m["size"], "digest": m["w"]} for m in found["models"]],
                    "ps": list(mem), "info": info}
        check = mock.AsyncMock(side_effect=lambda *a, **k: found)
        self.assertEqual(await self.p.api_local_panel(peek=True), {"on": False, "set": False})   # nothing yet: no tab
        with mock.patch.object(V, "check_local", check), mock.patch.object(V, "local_now", now):
            await self.p.api_vendor_local("http://127.0.0.1:11434")
            self.assertEqual(await self.p.api_local_panel(peek=True), {"on": True, "set": True})
            d = await self.p.api_local_panel()
            self.assertEqual((d["name"], d["disk"]["free"], d["gpu"]["used"], d["gpu"]["base"], d["mem"], d["info"]),
                             ("homelab", 149577232384, 608 * 2 ** 20, 608 * 2 ** 20, [], True))   # no model in memory: the others' share
            self.assertEqual(d["fams"], [{"size": int(8.02 * G), "head": "gemma4:12b", "rest": ["gemma4-32k"]},
                                         {"size": int(6.55 * G), "head": "qwen3.5:9b", "rest": ["qwen9b-32k"]},
                                         {"size": int(3.32 * G), "head": "qwen3.5:4b", "rest": []}])
            self.assertEqual(d["total"], int(8.02 * G) + int(6.55 * G) + int(3.32 * G))         # 17.9 GB, not ollama list's 32.5
            self.assertEqual(({n: r["frees"] for n, r in d["rows"].items()}, d["reserve"], d["models"]),
                             ({"qwen9b-32k": 0, "qwen3.5:9b": 0, "gemma4-32k": 0, "gemma4:12b": 0, "qwen3.5:4b": int(3.32 * G)},
                              60 * G, ["qwen9b-32k", "gemma4-32k"]))
            # in memory: the model and until when; the card's share the others had stays known
            mem.append({"name": "gemma4-32k", "until": "2026-11-08T17:04:00+03:00", "vram": int(1.4 * G)})
            info["gpu"]["used"] = 10401 * 2 ** 20
            d = await self.p.api_local_panel()
            self.assertEqual((d["mem"][0]["name"], d["gpu"]["base"]), ("gemma4-32k", 608 * 2 ** 20))
            # a task running on one's own model: no unload, no removal under it
            sid = "11111111-0000-4000-8000-00000000aaaa"
            self.store.set_vendor(sid, "local")
            self.p.driven[sid] = types.SimpleNamespace(busy=True, q=asyncio.Queue(), bg=[], task=mock.Mock(), closing=False, path=str(TMP))
            unload, delete = mock.AsyncMock(), mock.AsyncMock()
            with mock.patch.object(V, "unload", unload), mock.patch.object(V, "delete", delete):
                for call in (self.p.api_local_unload("gemma4-32k"), self.p.api_local_delete("qwen3.5:4b")):
                    with self.assertRaises(ValueError) as e:
                        await call
                    self.assertIn("идёт задача", str(e.exception))
                del self.p.driven[sid]
                r = await self.p.api_local_unload("gemma4-32k")
                self.assertEqual((unload.await_args.args, r["words"]), (("http://127.0.0.1:11434", "gemma4-32k"), "gemma4-32k выгружена из видеопамяти."))
                with self.assertRaises(ValueError) as e:                 # only the server's own models
                    await self.p.api_local_delete("nope")
                self.assertIn("в Ollama уже нет", str(e.exception))
                gone = found["models"].pop()                             # the server without it, as the check will find
                r = await self.p.api_local_delete("qwen3.5:4b")
                self.assertEqual(delete.await_args.args, ("http://127.0.0.1:11434", "qwen3.5:4b"))
                self.assertEqual((r["words"], [f["head"] for f in r["fams"]]), ("qwen3.5:4b удалена — на диске освободилось 3,3 ГБ.",
                                                                                ["gemma4:12b", "qwen3.5:9b"]))
                found["models"].append(gone)
            # a download: the look — its size, the room after it, the card — then the server's own, with its progress
            gate = asyncio.Event()
            steps = []

            async def pull(url, name, step, transport=None):
                for i in range(1, 4):
                    step(i * 3 * G, int(9.1 * G), "pulling")
                    steps.append(i)
                await gate.wait()
                found["models"].append(one(name, None, "n" * 12, int(9.1 * G)))
            with mock.patch.object(V, "pull_size", mock.AsyncMock(return_value=int(9.1 * G))), mock.patch.object(V, "pull", pull):
                for bad, words in (("gpt-oss:120b-cloud", "Облачные модели"), ("hf.co/x/y", "другие сайты"), ("gemma4:12b", "уже есть")):
                    with self.assertRaises(ValueError) as e:
                        await self.p.api_local_pull(bad)
                    self.assertIn(words, str(e.exception))
                look = (await self.p.api_local_pull("qwen3.5:14b"))["look"]
                self.assertEqual((look["size"], look["after"], look["reserve"], look["need"], look["ok"]),
                                 (int(9.1 * G), 149577232384 - int(9.1 * G), 60 * G, int(9.1 * G * 1.2), True))
                info["disk"]["free"] = 65 * G                            # 56 GB would be left — under the 60 kept: no
                look = (await self.p.api_local_pull("qwen3.5:14b"))["look"]
                self.assertFalse(look["ok"])
                with self.assertRaises(ValueError) as e:
                    await self.p.api_local_pull("qwen3.5:14b", go=True)
                self.assertIn("Не хватит места: останется 55,9 ГБ, а свободными держим 60 ГБ", str(e.exception))
                info["disk"]["free"] = 149577232384
                r = await self.p.api_local_pull("qwen3.5:14b", go=True)
                self.assertEqual((r["pull"]["model"], r["pull"]["run"]), ("qwen3.5:14b", True))
                await asyncio.sleep(0.05)
                pl = (await self.p.api_local_panel())["pull"]
                self.assertEqual((pl["done"], pl["total"], pl["run"]), (9 * G, int(9.1 * G), True))
                self.assertEqual((await self.p.api_overview())["pull"]["model"], "qwen3.5:14b")    # Home's line
                busy = self.p.busy_report()
                self.assertTrue(any(b["title"] == "Своя модель: скачивается qwen3.5:14b (98 %)" for b in busy), busy)
                with self.assertRaises(ValueError) as e:                 # one at a time; no removal meanwhile
                    await self.p.api_local_pull("qwen3.5:27b", go=True)
                self.assertIn("по одной за раз", str(e.exception))
                with self.assertRaises(ValueError):
                    await self.p.api_local_delete("gemma4:12b")
                gate.set()
                for _ in range(50):
                    await asyncio.sleep(0.02)
                    if not self.p.local_pull_view()["run"]:
                        break
                pl = self.p.local_pull_view()
                self.assertEqual((pl["run"], pl["done"], pl["err"], pl["stopped"], bool(pl["end"])), (False, int(9.1 * G), None, False, True))
                self.assertIn("qwen3.5:14b", [m["name"] for m in self.p.local_found()["models"]])   # the check found it
                self.assertFalse(any("скачивается" in b["title"] for b in self.p.busy_report()))
            # stopped by the owner: the stream closes — Ollama stops and keeps what came — and the panel says so

            async def endless(url, name, step, transport=None):
                step(G, int(5.2 * G), "pulling")
                await asyncio.Event().wait()
            with mock.patch.object(V, "pull_size", mock.AsyncMock(return_value=int(5.2 * G))), mock.patch.object(V, "pull", endless):
                await self.p.api_local_pull("qwen3.5:27b", go=True)
                await asyncio.sleep(0.02)
                d = await self.p.api_local_pull_stop()
                self.assertEqual((d["pull"]["run"], d["pull"]["stopped"], d["pull"]["err"]), (False, True, None))
            # a server whose reader doesn't answer: the models as Ollama says, no disk, no card; a download asks first
            info.clear()
            d = await self.p.api_local_panel()
            self.assertEqual((d["info"], d["disk"], d["gpu"], len(d["fams"]) > 0), (False, None, None, True))
            with mock.patch.object(V, "pull_size", mock.AsyncMock(return_value=int(5.2 * G))):
                look = (await self.p.api_local_pull("qwen3.5:27b"))["look"]
            self.assertEqual((look["after"], look["ok"], look["card"]), (None, True, None))
        # a silent server: the list of the last check, and why
        with mock.patch.object(V, "local_now", mock.AsyncMock(side_effect=V.VendorError("net", "ConnectError"))):
            d = await self.p.api_local_panel()
        self.assertIn("никто не отвечает", d["down"])
        self.assertTrue(d["fams"])

    async def test_comfy_panel(self):
        # ComfyUI's models (stage M, step 6.7; Q188, 2026-11-25): the gateway's list as the tab shows it — what is on the
        # disk, what each set needs and frees, the room against the disk's reserve and the server's cap of all models
        # (Ollama's counted as its panel counts them); a download the gateway does itself, watched for the tab and Home;
        # a removal, the main set, ComfyUI let go and off; a trial in the background and its file for the app; the cap
        # in the local model's own download too
        G = 1000 ** 3
        one = lambda name, w, size: {"name": name, "ctx": None, "tools": True, "size": size, "params": "9B", "max": 262144, "w": w}  # noqa: E731
        found = {"version": "0.40.14", "models": [one("gemma4:12b", "g" * 12, int(8.02 * G)), one("gemma4-32k", "g" * 12, int(8.02 * G)),
                                                   one("qwen3.5:9b", "q" * 12, int(6.55 * G)), one("eriktonon/gemma4-uncensored:12b", "u" * 12, int(7.5 * G)),
                                                   one("qwen3.5:4b", "s" * 12, int(3.43 * G))]}
        ollama = int(8.02 * G) + int(6.55 * G) + int(7.5 * G) + int(3.43 * G)     # 25.5 GB: each family's weights once
        info = {"name": "homelab", "disk": {"label": "C:", "total": 2047 * G, "free": 141 * G},
                "gpu": {"name": "RTX", "total": 16376 * 2 ** 20, "used": 1042 * 2 ** 20}}

        async def now(url, transport=None):
            return {"version": "0.40.14", "tags": [{"name": m["name"], "size": m["size"], "digest": m["w"]} for m in found["models"]],
                    "ps": [], "info": info}

        def fl(folder, name, size, have, shared=()):
            return {"folder": folder, "name": name, "size": size, "have": have, "part": 0, "shared": list(shared)}
        zi = {"id": "z-image-turbo", "kind": "image", "name": "Z-Image-Turbo", "license": "Apache-2.0", "steps": 9, "vram_gb": 11.5,
              "does": ["draw"], "files": [fl("diffusion_models", "z.safetensors", int(12.31 * G), True),
                                          fl("text_encoders", "q.safetensors", int(5.63 * G), True, ["flux2-klein-4b"])],
              "size": int(17.94 * G), "ready": True, "need": 0, "frees": int(12.31 * G)}
        fk = {"id": "flux2-klein-4b", "kind": "image", "name": "FLUX.2 klein 4B", "license": "Apache-2.0", "steps": 4, "vram_gb": 8.4,
              "does": ["draw", "edit"], "tried": False, "files": [fl("diffusion_models", "f.safetensors", int(4.07 * G), False),
                                                                  fl("text_encoders", "q.safetensors", int(5.63 * G), True, ["z-image-turbo"])],
              "size": int(9.7 * G), "ready": False, "need": int(4.07 * G), "frees": 0}
        ac = {"id": "ace-step-1.5-turbo", "kind": "audio", "name": "ACE-Step 1.5 Turbo", "license": "MIT", "steps": 8, "vram_gb": 10,
              "does": ["song", "instrumental"], "langs": 50, "tried": False,
              "files": [fl("diffusion_models", "a.safetensors", int(10.03 * G), False)], "size": int(10.03 * G), "ready": False,
              "need": int(10.03 * G), "frees": 0}
        gate = {"v": 2, "comfy": {"version": "0.44.0", "state": "stopped", "loaded": False, "idle_s": None, "stop_after_s": 600},
                "sets": [zi, fk, ac], "main": {"image": "z-image-turbo", "audio": None}, "pull": None, "job": None,
                "bytes": {"comfy": int(18.3 * G), "also": int(8.7 * G), "other": 0},
                "disk": {"label": "C:", "free": 141 * G, "total": 2047 * G}, "keep": 60 * G, "cap": 65 * G}
        calls = []

        async def models(url, transport=None):
            calls.append(("models", url))
            return C.clean(json.loads(json.dumps(gate)))

        async def post(url, path, body=None, transport=None):
            calls.append((path, body))
            if path == "/pull":
                gate["pull"] = {"id": body["id"], "name": "ACE-Step 1.5 Turbo", "total": int(10.03 * G), "done": 0, "rate": 0,
                                "since": int(time.time()), "file": None, "phase": "download", "end": None, "err": None,
                                "why": None, "stopped": False, "run": True}
                return {"ok": True, "pull": gate["pull"]}
            if path == "/remove":
                return {"ok": True, "freed": int(4.07 * G), "files": ["f.safetensors"]}
            return {"ok": True, "stopped": True}

        # no gateway at all: no tab; the first gateway — a tab that says to install the new one
        with mock.patch.object(C, "models", mock.AsyncMock(side_effect=C.GateError("net", "ConnectError"))):
            self.assertEqual(await self.p.api_comfy_panel(peek=True), {"set": False})
        with mock.patch.object(C, "models", mock.AsyncMock(side_effect=C.GateError("old", ""))), mock.patch.object(V, "local_now", now):
            self.assertEqual(await self.p.api_comfy_panel(peek=True), {"set": True})
            d = await self.p.api_comfy_panel()
            self.assertEqual((d["old"], "первый шлюз" in d["down"]), (True, True))
        with mock.patch.object(V, "check_local", mock.AsyncMock(side_effect=lambda *a, **k: found)), \
                mock.patch.object(V, "local_now", now), mock.patch.object(C, "models", models), mock.patch.object(C, "post", post):
            await self.p.api_vendor_local("http://127.0.0.1:11434")
            d = await self.p.api_comfy_panel()
            self.assertEqual(calls[-1], ("models", "http://127.0.0.1:%d" % C.GATE_PORT))      # beside the local model's server
            self.assertEqual((d["down"], d["ollama"], d["total"], d["name"], d["gpu"]["used"]),
                             ("", ollama, int(18.3 * G) + int(8.7 * G) + ollama, "homelab", 1042 * 2 ** 20))
            self.assertEqual([(s["id"], s["ready"], s["tried"]) for s in d["sets"]],
                             [("z-image-turbo", True, True), ("flux2-klein-4b", False, False), ("ace-step-1.5-turbo", False, False)])
            ra, rf = d["sets"][2]["room"], d["sets"][1]["room"]
            self.assertEqual((ra["total"], ra["cap_ok"], ra["after"], ra["disk_ok"], ra["ok"]),
                             (int(18.3 * G) + int(8.7 * G) + ollama + int(10.03 * G), True, 141 * G - int(10.03 * G), True, True))
            self.assertTrue(rf["ok"])
            self.assertIsNone(d["sets"][0]["room"])                       # on the disk already
            # the look, then the download; the watcher follows it for the tab and Home
            look = (await self.p.api_comfy_pull("ace-step-1.5-turbo"))["look"]
            self.assertEqual((look["name"], look["need"], look["ok"], look["vram"], look["card"]),
                             ("ACE-Step 1.5 Turbo", int(10.03 * G), True, 10, 16376 * 2 ** 20))
            with mock.patch.object(V, "PULL_STEP", 0.01):
                d = await self.p.api_comfy_pull("ace-step-1.5-turbo", go=True)
                self.assertEqual(calls[-2], ("/pull", {"id": "ace-step-1.5-turbo", "ollama": ollama}))
                self.assertTrue(d["pull"]["run"])
                self.assertEqual((await self.p.api_overview())["gen"]["id"], "ace-step-1.5-turbo")     # Home's line
                with self.assertRaises(ValueError) as e:                  # one at a time
                    await self.p.api_comfy_pull("flux2-klein-4b", go=True)
                self.assertIn("по одной за раз", str(e.exception))
                gate["pull"].update(done=int(10.03 * G), run=False, end=int(time.time()), phase="done")
                ac.update(ready=True, need=0, frees=int(10.03 * G))
                gate["bytes"]["comfy"] += int(10.03 * G)
                for _ in range(100):
                    await asyncio.sleep(0.02)
                    if self.p.comfy_task.done():
                        break
                self.assertTrue(self.p.comfy_task.done())
                self.assertEqual((self.p.comfy_home()["run"], self.p.comfy_home()["phase"]), (False, "done"))
            # now FLUX.2 klein would pass the cap: 66.9 of 65 GB — no download, and why
            d = await self.p.api_comfy_panel()
            rf = d["sets"][1]["room"]
            self.assertEqual((rf["cap_ok"], rf["ok"], rf["disk_ok"]), (False, False, True))
            with self.assertRaises(ValueError) as e:
                await self.p.api_comfy_pull("flux2-klein-4b", go=True)
            self.assertIn("превысили бы потолок", str(e.exception))
            with self.assertRaises(ValueError) as e:
                await self.p.api_comfy_pull("z-image-turbo")
            self.assertIn("уже есть", str(e.exception))
            # the cap in the local model's own download (the owner's rule: before any download, Ollama's too)
            with mock.patch.object(V, "pull_size", mock.AsyncMock(return_value=int(9.1 * G))):
                look = (await self.p.api_local_pull("qwen3.5:14b"))["look"]
                self.assertEqual((look["ok"], look["cap"]["ok"], look["cap"]["cap"]), (True, False, 65 * G))
                with self.assertRaises(ValueError) as e:
                    await self.p.api_local_pull("qwen3.5:14b", go=True)
                self.assertIn("больше потолка сервера 65 ГБ", str(e.exception))
            # removal, the main set, the card let go, ComfyUI off — the gateway's, with the words of each
            r = await self.p.api_comfy_remove("flux2-klein-4b")
            self.assertEqual((calls[-2], r["words"]), (("/remove", {"id": "flux2-klein-4b"}), "Удалено — на диске освободилось 4,1 ГБ."))
            await self.p.api_comfy_main("ace-step-1.5-turbo")
            self.assertEqual(calls[-2], ("/main", {"id": "ace-step-1.5-turbo"}))
            r = await self.p.api_comfy_free()
            self.assertEqual((calls[-2][0], r["words"]), ("/free", "ComfyUI освободил видеопамять."))
            r = await self.p.api_comfy_off()
            self.assertEqual((calls[-2][0], r["words"]), ("/stop", "ComfyUI выключен — видеокарта свободна."))
            # the gateway says no: its word in the owner's words
            with mock.patch.object(C, "post", mock.AsyncMock(side_effect=C.GateError("busy", "A job runs now"))):
                with self.assertRaises(ValueError) as e:
                    await self.p.api_comfy_remove("z-image-turbo")
                self.assertIn("ComfyUI сейчас занят", str(e.exception))
            # a trial: in the background, its time and its file for the app
            hold = asyncio.Event()

            async def job(url, kind, model, transport=None):
                await hold.wait()
                return b"ID3fake-song", {"seed": "381", "secs": 41.5, "start": 30.2, "cached": False}
            with mock.patch.object(C, "job", job):
                with self.assertRaises(ValueError) as e:
                    await self.p.api_comfy_try("flux2-klein-4b")         # not on the disk
                self.assertIn("не целиком", str(e.exception))
                d = await self.p.api_comfy_try("ace-step-1.5-turbo")
                self.assertEqual((d["trial"]["kind"], d["trial"]["run"], d["trial"]["end"]), ("audio", True, None))
                with self.assertRaises(ValueError):                       # one at a time, and no removal meanwhile
                    await self.p.api_comfy_try("z-image-turbo")
                with self.assertRaises(ValueError) as e:
                    await self.p.api_comfy_remove("ace-step-1.5-turbo")
                self.assertIn("занят", str(e.exception))
                hold.set()
                await self.p.comfy_try_task
                t = await self.p.api_comfy_trial()
                self.assertEqual((t["mime"], base64.b64decode(t["data"]), t["trial"]["secs"], t["trial"]["run"], t["trial"]["err"]),
                                 ("audio/mpeg", b"ID3fake-song", 41.5, False, None))
            with mock.patch.object(C, "job", mock.AsyncMock(side_effect=C.GateError("card", "busy"))):
                await self.p.api_comfy_try("z-image-turbo")
                await self.p.comfy_try_task
                self.assertIn("Видеокарта занята", self.p.comfy_trial_view()["err"])
            with self.assertRaises(ValueError) as e:                      # a failed trial leaves no file
                await self.p.api_comfy_trial()
            self.assertIn("Пробы ещё не было", str(e.exception))
        # the gateway was there and now doesn't answer: the local model's download says the cap isn't known
        with mock.patch.object(V, "local_now", now), mock.patch.object(C, "models", mock.AsyncMock(side_effect=C.GateError("net", "x"))), \
                mock.patch.object(V, "pull_size", mock.AsyncMock(return_value=int(9.1 * G))):
            look = (await self.p.api_local_pull("qwen3.5:14b"))["look"]
            self.assertEqual((look["ok"], look["cap"]), (True, {"unknown": True}))
            d = await self.p.api_comfy_panel()
            self.assertIn("не отвечает", d["down"])
            # and its tab stays — seen before, silent now: the tab says why, as Local model's does (2026-11-25, atlas asleep)
            self.assertEqual(await self.p.api_comfy_panel(peek=True), {"set": True})

    def test_comfy_reading(self):
        # what Pult takes from the gateway's answer: only what it should be (pult_comfy.clean), and the room's sums
        G = 1000 ** 3
        m = C.clean({"v": 2, "sets": [{"id": "ok-1", "kind": "audio", "name": "A", "files": [{"folder": "vae", "name": "v.safetensors",
                                                                                               "size": 5, "have": True, "shared": ["x", "BAD ID"]}],
                                        "ready": True, "does": ["song", "<b>"], "vram_gb": True},
                                       {"id": "../etc", "kind": "image"}, {"id": "x", "kind": "video"}, "junk"],
                     "pull": {"id": "ok-1", "done": -5, "run": "yes"}, "bytes": {"comfy": 3 * G}, "disk": {"free": 70 * G, "total": 100 * G},
                     "keep": 60 * G, "cap": 0, "main": {"image": 5, "audio": "ok-1"}})
        self.assertEqual([s["id"] for s in m["sets"]], ["ok-1"])
        s = m["sets"][0]
        self.assertEqual((s["files"][0]["shared"], s["does"], s["vram_gb"], s["size"], s["tried"]), (["x"], ["song"], None, 5, True))
        self.assertEqual((m["pull"]["done"], m["pull"]["run"], m["cap"], m["main"]), (0, False, None, {"image": None, "audio": "ok-1"}))
        r = C.room(m, 20 * G, 5 * G)
        self.assertEqual((r["after"], r["disk_ok"], r["cap"], r["cap_ok"], r["total"], r["ok"]), (65 * G, True, None, True, 28 * G, True))
        r = C.room(m, 20 * G, 11 * G)
        self.assertEqual((r["disk_ok"], r["ok"]), (False, False))         # 59 GB would stay, 60 are kept
        for bad in ({}, {"v": 2}, {"sets": []}, None):
            with self.assertRaises(ValueError):
                C.clean(bad)
        self.assertEqual((C.gate_url("http://127.0.0.1:11434/"), C.gate_url("http://localhost:11434"), C.gate_url("http://10.0.0.5:11434")),
                         ("http://127.0.0.1:%d" % C.GATE_PORT, "http://localhost:%d" % C.GATE_PORT, None))

    async def test_model_tune(self):
        # a model's settings (stage M, step 6.5; Q170 (a), Q171 — all): its system prompt, context and sampling as its
        # server has them, each context with the card it would take; saved into the model itself — the first change
        # keeps it as it was (pult-was/), "back as it was" brings it back; the context never under a running turn of the
        # model, all of Claude Code's tools only from 64K; a context or tools changed closes the model's idle processes;
        # "free the card" unloads after a turn unless another turn of one's own model runs; a removed model takes its
        # kept copy along; a task's tools follow the model's settings
        import claude_agent_sdk
        G = 1000 ** 3
        g4 = {"general.architecture": "gemma4", "gemma4.block_count": 48, "gemma4.attention.head_count_kv": ([8] * 5 + [1]) * 8,
              "gemma4.attention.key_length": 512, "gemma4.attention.value_length": 512, "gemma4.attention.key_length_swa": 256,
              "gemma4.attention.value_length_swa": 256, "gemma4.attention.sliding_window": 1024,
              "gemma4.attention.sliding_window_pattern": ([True] * 5 + [False]) * 8}
        found = {"version": "0.40.14", "models": [
            {"name": "gemma4-32k", "ctx": 32768, "tools": True, "size": int(8.02 * G), "params": "11.9B", "max": 262144, "w": "g" * 12},
            {"name": "qwen3.5:4b", "ctx": None, "tools": True, "size": int(3.32 * G), "params": "4.2B", "max": 262144, "w": "s" * 12}]}
        first = {"system": "Answer briefly.", "params": {"temperature": 1, "top_k": 64, "top_p": 0.95, "num_ctx": 32768}}
        shows = {"gemma4-32k": json.loads(json.dumps(first)),
                 "qwen3.5:4b": {"system": "", "params": {"temperature": 1, "top_k": 20, "top_p": 0.95, "presence_penalty": 1.5}}}
        info = {"name": "homelab", "disk": {"label": "C:", "total": 2047249215488, "free": 149577232384},
                "gpu": {"name": "RTX", "total": 16376 * 2 ** 20, "used": 608 * 2 ** 20}}
        writes = []

        async def show(url, model, transport=None):
            if model not in shows:
                raise V.VendorError("model", model)
            return {"system": shows[model]["system"], "params": dict(shows[model]["params"]), "max": 262144,
                    "caps": ["completion", "tools", "thinking"], "cost": V.kv_cost(g4), "sampling": {"temperature": 1, "top_k": 64, "top_p": 0.95}}

        async def tune(url, model, system=None, params=None, keep=False, transport=None):
            writes.append((model, system, dict(params or {}), keep))
            if system is not None:
                shows[model]["system"] = system
            shows[model]["params"].update(params or {})
            for m in found["models"]:
                if m["name"] == model and "num_ctx" in (params or {}):
                    m["ctx"] = params["num_ctx"]

        async def untune(url, model, transport=None):
            shows[model] = json.loads(json.dumps(first))
            for m in found["models"]:
                if m["name"] == model:
                    m["ctx"] = 32768

        async def now(url, transport=None):
            return {"version": "0.40.14", "tags": [{"name": m["name"], "size": m["size"], "digest": m["w"]} for m in found["models"]],
                    "ps": [], "info": info}
        url = "http://127.0.0.1:11434"
        with mock.patch.object(V, "check_local", mock.AsyncMock(side_effect=lambda *a, **k: found)), mock.patch.object(V, "local_now", now), \
                mock.patch.object(V, "model_show", show), mock.patch.object(V, "tune", tune), mock.patch.object(V, "untune", untune):
            await self.p.api_vendor_local(url)
            await self.p.api_local_panel()                           # the card the contexts are counted against
            d = await self.p.api_local_model("gemma4-32k")
            self.assertEqual((d["system"], d["ctx"], d["max"], d["where"], d["room"]), ("Answer briefly.", 32768, 262144, "homelab", (16376 - 608) * 2 ** 20))
            self.assertEqual((d["params"]["temperature"], d["params"]["min_p"]["v"], d["params"]["min_p"]["set"], d["params"]["top_k"]["int"]),
                             ({"v": 1, "set": True, "lo": 0.0, "hi": 2.0, "int": False}, 0.0, False, True))   # min_p: Ollama's own
            self.assertEqual([c["n"] for c in d["ctxs"]], [16384, 32768, 65536, 131072, 262144])
            self.assertEqual(d["ctxs"][1]["vram"], V.vram_at(int(8.02 * G), V.kv_cost(g4), 32768))
            self.assertEqual((d["tools"], d["after"], d["was"], d["busy"], d["all_ctx"]), ("five", "keep", False, False, 65536))
            with self.assertRaises(ValueError) as e:
                await self.p.api_local_model("nope")
            self.assertIn("в Ollama уже нет", str(e.exception))
            # values not offered: nothing written
            for kw in ({"params": {"temperature": 5}}, {"params": {"seed": 1}}, {"params": {"top_k": True}}, {"ctx": 12345},
                       {"ctx": 524288}, {"ctx": 8192}):
                with self.assertRaises(ValueError) as e:
                    await self.p.api_local_tune("gemma4-32k", **kw)
                self.assertIn("Такого значения", str(e.exception))
            with self.assertRaises(ValueError) as e:
                await self.p.api_local_tune("gemma4-32k", system="x" * 4001)
            self.assertIn("4000", str(e.exception))
            with self.assertRaises(ValueError) as e:                 # all the tools with 32K: their descriptions alone are ~22K
                await self.p.api_local_tune("gemma4-32k", tools="all")
            self.assertIn("от 64K", str(e.exception))
            self.assertEqual(writes, [])
            # the first save: kept as it was first, the changed ones into the model; the list knows the new context
            r = await self.p.api_local_tune("gemma4-32k", system="Отвечай по-русски.", params={"temperature": 0.6, "top_k": 64},
                                            ctx=65536, tools="all", after="free")
            self.assertEqual(writes, [("gemma4-32k", "Отвечай по-русски.", {"temperature": 0.6, "num_ctx": 65536}, True)])
            self.assertEqual((r["was"], r["tools"], r["after"], r["ctx"], r["system"]), (True, "all", "free", 65536, "Отвечай по-русски."))
            self.assertIn("Сохранено в gemma4-32k", r["words"])
            self.assertEqual(self.p.vendor_profiles()["local"]["ctxs"]["gemma4-32k"], 65536)
            # a task's tools follow the model's settings: all of them — no list
            self.store.set_vendor(SID, "local")
            with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", mock.MagicMock()):
                dr = pultd.Driven(self.p, SID, str(TMP), model="gemma4-32k")
                self.assertIsNone(dr.options().tools)
                dr.task.cancel()
            # the next save keeps no second copy; the same values write nothing; an empty prompt is a change
            await self.p.api_local_tune("gemma4-32k", params={"temperature": 0.7})
            self.assertEqual(writes[-1], ("gemma4-32k", None, {"temperature": 0.7}, False))
            n = len(writes)
            await self.p.api_local_tune("gemma4-32k", system="Отвечай по-русски.", params={"temperature": 0.7}, ctx=65536)
            self.assertEqual(len(writes), n)
            await self.p.api_local_tune("gemma4-32k", system="  ")
            self.assertEqual(writes[-1][:2], ("gemma4-32k", ""))
            # a turn running on the model: its context waits for it; the sampling doesn't — the next request takes it
            sid, sid2, sid3 = "11111111-0000-4000-8000-00000000aaaa", "22222222-0000-4000-8000-00000000bbbb", "33333333-0000-4000-8000-00000000cccc"
            for x in (sid, sid2, sid3):
                self.store.set_vendor(x, "local")
            run = types.SimpleNamespace(busy=True, q=asyncio.Queue(), bg=set(), closing=False, vendor_model=lambda p: "gemma4-32k")
            self.p.driven[sid] = run
            self.assertTrue((await self.p.api_local_model("gemma4-32k"))["busy"])
            with self.assertRaises(ValueError) as e:
                await self.p.api_local_tune("gemma4-32k", ctx=32768)
            self.assertIn("идёт задача", str(e.exception))
            await self.p.api_local_tune("gemma4-32k", params={"temperature": 0.8})
            self.assertEqual(writes[-1][2], {"temperature": 0.8})
            # the context made shorter: "all" goes back to the five, the model's idle processes close, another's stay
            idle = types.SimpleNamespace(busy=False, q=asyncio.Queue(), bg=set(), closing=False, vendor_model=lambda p: "gemma4-32k")
            other = types.SimpleNamespace(busy=False, q=asyncio.Queue(), bg=set(), closing=False, vendor_model=lambda p: "qwen9b-32k")
            del self.p.driven[sid]
            self.p.driven[sid2], self.p.driven[sid3] = idle, other
            r = await self.p.api_local_tune("gemma4-32k", ctx=32768)
            self.assertEqual((idle.closing, idle.q.get_nowait(), other.closing, other.q.empty(), r["tools"]), (True, None, False, True, "five"))
            # after a turn: "free the card" unloads it — not while another turn of one's own model runs; "keep" — never
            unload = mock.AsyncMock()
            with mock.patch.object(V, "unload", unload):
                await self.p.local_after_turn(sid2)
                self.assertEqual(unload.await_args.args, (url, "gemma4-32k"))
                unload.reset_mock()
                self.p.driven[sid] = run
                await self.p.local_after_turn(sid2)
                unload.assert_not_awaited()
                del self.p.driven[sid]
                await self.p.api_local_tune("gemma4-32k", after="keep")
                await self.p.local_after_turn(sid2)
                await self.p.local_after_turn("44444444-0000-4000-8000-00000000dddd")    # not one's own model's
                unload.assert_not_awaited()
            # back as it was: from the kept copy; "all" goes if the context it comes back with doesn't take them
            await self.p.api_local_tune("gemma4-32k", ctx=65536, tools="all")
            r = await self.p.api_local_untune("gemma4-32k")
            self.assertEqual((r["was"], r["system"], r["ctx"], r["tools"]), (False, "Answer briefly.", 32768, "five"))
            self.assertIn("снова как была", r["words"])
            with self.assertRaises(ValueError) as e:
                await self.p.api_local_untune("gemma4-32k")
            self.assertIn("возвращать нечего", str(e.exception))
            # a model without a context takes one here and fits; removed — its kept copy goes along
            await self.p.api_local_tune("qwen3.5:4b", ctx=32768)
            self.assertIn("qwen3.5:4b", self.p.vendor_profiles()["local"]["fit"])
            delete = mock.AsyncMock()
            with mock.patch.object(V, "delete", delete):
                self.p.driven.clear()
                found["models"][:] = [m for m in found["models"] if m["name"] != "qwen3.5:4b"]   # as the check will find it
                await self.p.api_local_delete("qwen3.5:4b")
            self.assertEqual([c.args[1] for c in delete.await_args_list], ["qwen3.5:4b", "pult-was/qwen3.5-4b"])
            self.assertNotIn("qwen3.5:4b", self.p.local_tunes())

    async def test_isolation(self):
        # stage M, step 7.1 (Q139): another vendor's session runs in a Claude Code home of its own — Pult's rules there,
        # not the owner's CLAUDE.md and memory; its transcript out of ~/.claude — with Claude Code's own requests off and a
        # line on who the model is; one begun before keeps ~/.claude (a continuation is found only where it began);
        # Pult finds its transcript and lists it in Earlier; Claude haiku never reads another vendor's task
        import claude_agent_sdk
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir()
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        started = []

        class Fake:
            def __init__(self, options):
                started.append(options)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def query(self, text):
                pass

            async def interrupt(self):
                pass

            async def set_model(self, m):
                pass

            async def receive_messages(self):
                await asyncio.Event().wait()
                yield
        conf = {"local": {"on": True, "url": "http://127.0.0.1:11434", "models": ["gemma4-32k"], "ctx": {"gemma4-32k": 32768}}}
        self.store.put("vendors.conf", conf)
        home = pultd.HOMES / "local"
        owner_md = (pultd.CLAUDE_PROJECTS.parent / "CLAUDE.md").as_posix()
        own = mock.AsyncMock(return_value="You are Probe Free. Answer in full.")
        with mock.patch.object(claude_agent_sdk, "ClaudeSDKClient", Fake), \
                mock.patch.object(V, "reach", mock.AsyncMock(return_value=True)), mock.patch.object(V, "model_system", own):
            await self.p.api_project_model(PKEY, "local")
            sid = (await self.p.api_new(PKEY, "Почини тесты"))["sid"]
            await until(lambda: started)
            o = started[-1]
            self.assertEqual((o.env["CLAUDE_CONFIG_DIR"], o.env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"]), (str(home), "1"))
            self.assertIn("you are not Claude. You are gemma4-32k", o.system_prompt["append"])
            self.assertEqual(o.system_prompt["preset"], "claude_code")
            self.assertIn("Answer the owner in Russian", (home / "CLAUDE.md").read_text())
            # 2026-11-08: the model's own instructions after the line, asked of its server for the model it runs on; no
            # "rules" of Claude's; the owner's CLAUDE.md, which Claude Code reads from ~ as a project's, never; hooks as before
            self.assertEqual(own.await_args.args, ("http://127.0.0.1:11434", "gemma4-32k"))
            self.assertTrue(o.system_prompt["append"].endswith(
                "Your own instructions, from your Modelfile:\nYou are Probe Free. Answer in full."))
            self.assertNotIn("rules", o.system_prompt["append"].split("\n\n")[0])
            flags = json.loads(o.settings)
            self.assertIn(owner_md, flags["claudeMdExcludes"])
            self.assertIn("Stop", flags["hooks"])
            # a session begun before 7.1: its transcript is in ~/.claude — it goes on there, still quiet, still told who it is
            old = "88888888-2222-3333-4444-555555555555"
            self.store.touch_session(old, PKEY, path=str(proj))
            self.store.set_vendor(old, "local")
            legacy = TMP / "projects" / pultd.sanitize(str(proj))
            legacy.mkdir(parents=True, exist_ok=True)
            (legacy / (old + ".jsonl")).write_text(tline("user", "Старая задача", ago=600) + "\n")
            own.return_value = ""                                  # a model without a SYSTEM of its own: the line alone
            await self.p.drive(old, str(proj), "дальше", None, pkey=PKEY, resume=old)
            await until(lambda: len(started) == 2)
            o = started[-1]
            self.assertNotIn("CLAUDE_CONFIG_DIR", o.env)
            self.assertEqual(o.env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
            self.assertIn("gemma4-32k", o.system_prompt["append"])
            self.assertNotIn("Your own instructions", o.system_prompt["append"])
            self.assertIn(owner_md, json.loads(o.settings)["claudeMdExcludes"])   # in the owner's home it'd be theirs: out too
            # Claude's session, once the project is Claude's (nothing runs there by then): the owner's home, no line
            for dr in list(self.p.driven.values()):
                dr.task.cancel()
            await asyncio.sleep(0.05)
            self.p.driven.clear()
            await self.p.api_project_model(PKEY, "claude")
            sid_c = (await self.p.api_new(PKEY, "А это — Claude"))["sid"]
            await until(lambda: len(started) == 3)
            self.assertNotIn("CLAUDE_CONFIG_DIR", started[-1].env)
            self.assertNotIn("append", started[-1].system_prompt)
            self.assertNotIn("claudeMdExcludes", json.loads(started[-1].settings))       # Claude's: the owner's own rules
            self.assertEqual(own.await_count, 2)                                         # Claude's session asks nobody
            self.assertIsNone(self.store.vendor_of(sid_c))
        for dr in list(self.p.driven.values()):
            dr.task.cancel()
        await asyncio.sleep(0.05)
        self.p.driven.clear()
        # Pult finds the new session's transcript in its home, and lists it in the project's Earlier
        f = home / "projects" / PKEY / (sid + ".jsonl")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(tline("user", "Почини тесты", ago=90000) + "\n" + tline("assistant", "Починил.", ago=89990) + "\n")
        self.assertEqual(self.p.transcript_of(sid)[0], str(f))
        hf = home / "projects" / pultd.sanitize(str(proj)) / ("99999999-2222-3333-4444-555555555555.jsonl")
        hf.parent.mkdir(parents=True, exist_ok=True)
        hf.write_text(tline("user", "Задача в своём доме", ago=90000) + "\n" + tline("assistant", "Сделал.", ago=89990) + "\n")
        earlier = (await self.p.api_project(PKEY))["earlier"]
        self.assertIn("99999999-2222-3333-4444-555555555555", [e["sid"] for e in earlier])
        # one's own model's context gauge: its own context, the room its answer takes off (not Claude Code's 200 000)
        self.assertEqual(self.p.ctx_of(sid, "gemma4-32k"), [32768, 8192])
        self.assertEqual(self.p.ctx_room(sid, [32768, 8192]), 24576)
        # Claude haiku never reads another model's task than its project's: no result line by the model, no tags
        await self.p.api_prefs(brief=True)
        asked = []

        async def fake_brief(prompt, reply, bg, lang, cwd, tags=None, done=""):
            asked.append(("brief", prompt))
            return {"line": "Отчёт", "you": False, "need": ""}

        async def fake_tag(req, lang, cwd):
            asked.append(("tag", req))
            return None
        self.store.set_vendor(SID, "local")
        with mock.patch.object(pultd.B, "brief", fake_brief), mock.patch.object(pultd.G, "tag", fake_tag):
            await run_hook(ev("UserPromptSubmit", prompt="Проверь"))
            await run_hook(ev("Stop", last_assistant_message="Проверил: всё зелёное.", background_tasks=[]))
            await until(lambda: (self.p.attn.rec.get(SID) or {}).get("ts"))
            await asyncio.sleep(0.2)
        self.assertEqual(asked, [])
        self.assertEqual(self.p.attn.rec[SID]["line"], "Проверил: всё зелёное.")      # the first sentence, by rules
        # a project of the local model (stage M, 7.2; Q142): its helper is off by default — its own tasks stay out too;
        # the owner's switch on — Claude haiku reads them
        await self.p.api_project_model(PKEY, "local")
        self.assertFalse((await self.p.api_projset(PKEY))["haiku"])
        with mock.patch.object(pultd.B, "brief", fake_brief), mock.patch.object(pultd.G, "tag", fake_tag):
            await run_hook(ev("UserPromptSubmit", prompt="Проверь ещё"))
            await run_hook(ev("Stop", last_assistant_message="Проверил ещё раз.", background_tasks=[]))
            await until(lambda: self.p.attn.rec[SID]["line"] == "Проверил ещё раз.")
            await asyncio.sleep(0.2)
            self.assertEqual(asked, [])
            self.assertTrue((await self.p.api_project_prefs(PKEY, haiku=True))["haiku"])
            await run_hook(ev("UserPromptSubmit", prompt="И ещё"))
            await run_hook(ev("Stop", last_assistant_message="Готово.", background_tasks=[]))
            await until(lambda: ("brief", "И ещё") in asked)
        self.assertIn("tag", [k for k, _ in asked])

    async def test_project_models_before(self):
        # stage M, 7.2 (Q146): each project's model, made once from what was there before — its own default; the common
        # one for a project allowed to go to other vendors while its key is here; the one other model every task of it
        # was on (a tab's transcript Pult never saw is Claude's); else Claude. The project's own default goes
        self.p.env[V.key_name("deepseek")] = "sk-" + "d" * 30
        self.store.put("proj.model", None)
        self.store.put("vendors.default", {"-Users-x-own": "glm", "-Users-x-kept": "claude"})
        self.store.put("vendors.all", "deepseek")
        self.store.put("vendors.ok", {"-Users-x-ok": time.time(), "-Users-x-kept": time.time()})
        for n, (pkey, vid) in enumerate([("-Users-x-local", "local"), ("-Users-x-local", "local"), ("-Users-x-mixed", "deepseek"),
                                         ("-Users-x-mixed", None), ("-Users-x-tab", "kimi")]):
            sid = "a%07d-2222-3333-4444-555555555555" % n
            self.store.touch_session(sid, pkey, path="/Users/x/" + pkey)
            if vid:
                self.store.set_vendor(sid, vid)
        tab = TMP / "projects" / "-Users-x-tab"
        tab.mkdir(parents=True, exist_ok=True)
        (tab / "dddddddd-2222-3333-4444-555555555555.jsonl").write_text(tline("user", "из вкладки") + "\n")
        self.assertEqual(self.p.project_models(), {"-Users-x-own": "glm", "-Users-x-ok": "deepseek", "-Users-x-local": "local"})
        self.assertIsNone(self.store.get("vendors.default"))
        self.assertEqual([self.p.project_model(k) for k in ("-Users-x-kept", "-Users-x-mixed", "-Users-x-tab", PKEY)], ["claude"] * 4)
        self.store.put("vendors.ok", {})                    # made once: what changes after doesn't make it again
        self.assertEqual(self.p.project_model("-Users-x-ok"), "deepseek")
        # a task of the model before is read only; Claude's own in a Claude project goes on
        self.assertEqual(self.p.read_only("a0000002-2222-3333-4444-555555555555"), ("deepseek", "claude"))
        self.assertIsNone(self.p.read_only("a0000003-2222-3333-4444-555555555555"))

    async def test_project_settings(self):
        # stage M, 7.2: a project's settings page — its model and the ones it could take, what runs in it, the helper
        # Claude haiku (on with Claude, off with the rest, or the owner's switch) and what its topic gets; a change
        # waits for nothing to run and puts the helper back to the new model's default; a VS Code tab with Claude in a
        # project of another model — the topic hears it once, the task is read only there (Q144)
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        await self.p.api_prefs(brief=True)
        page = await self.p.api_projset(PKEY)
        self.assertEqual((page["name"], page["model"]["id"], page["haiku"], page["haiku_own"], page["topic"], page["busy"],
                          page["review"]["ok"]), ("proj", "claude", True, False, "full", [], False))
        self.assertEqual([m["id"] for m in page["models"]], ["claude", "codex", "deepseek", "glm", "kimi", "local"])
        self.assertIn("ключа ещё нет", next(m for m in page["models"] if m["id"] == "glm")["why"])
        with self.assertRaises(ValueError):
            await self.p.api_projset("-Users-x-nope")
        page = await self.p.api_project_prefs(PKEY, haiku=False, topic="done")
        self.assertEqual((page["haiku"], page["haiku_own"], page["topic"]), (False, True, "done"))
        self.assertFalse(self.p.topic_full(PKEY))
        with self.assertRaises(ValueError):
            await self.p.api_project_prefs(PKEY, topic="loud")
        with self.assertRaises(ValueError) as e:                   # "Sort them again" asks Claude haiku
            await self.p.api_tags_resort(PKEY)
        self.assertIn("haiku", str(e.exception))
        self.assertFalse((await self.p.api_tags(PKEY))["model"])
        await self.p.api_project_prefs(PKEY, haiku=True, topic="full")
        # a turn runs in a tab: no change of the model — the page and the refusal say what runs
        self.p.env[V.key_name("deepseek")] = "sk-" + "d" * 30
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Почини тесты") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Почини тесты"))
        await until(lambda: self.p.live.get(SID) and self.p.live[SID].turn)
        page = await self.p.api_projset(PKEY)
        self.assertEqual(page["busy"], [{"sid": SID, "title": "Почини тесты"}])
        with self.assertRaises(ValueError) as e:
            await self.p.api_project_model(PKEY, "deepseek")
        self.assertIn("«Почини тесты»", str(e.exception))
        self.assertEqual(self.p.project_model(PKEY), "claude")
        await run_hook(ev("Stop", last_assistant_message="Починил.", background_tasks=[]))
        await until(lambda: self.p.live[SID].turn is None)
        # nothing runs: the change; the helper back to the new model's default — off; the tab's task is read only
        page = await self.p.api_project_model(PKEY, "deepseek")
        self.assertEqual((page["model"]["id"], page["haiku"], page["haiku_own"], page["busy"]), ("deepseek", False, False, []))
        self.assertEqual(self.p.read_only(SID, PKEY), ("claude", "deepseek"))
        self.assertEqual((await self.p.api_session(SID))["ro"], {"name": "Claude", "its": "DeepSeek"})
        # the tab starts again in the project of DeepSeek: the topic hears it once
        n = len(self.texts())
        await run_hook(ev("SessionStart", source="resume"))
        await until(lambda: any("Во вкладке VS Code" in t for t in self.texts()[n:]))
        self.assertIn("DeepSeek", next(t for t in self.texts() if "Во вкладке VS Code" in t))
        await run_hook(ev("SessionStart", source="resume"))
        await asyncio.sleep(0.2)
        self.assertEqual(sum("Во вкладке VS Code" in t for t in self.texts()), 1)
        self.assertTrue((await self.p.api_project(PKEY))["tabwarn"])
        self.assertTrue(next(r for r in (await self.p.api_overview())["mine"] if r["sid"] == SID)["ro"])

    async def test_topic_only_done(self):
        # stage M, 7.2 (Q145): a project whose topic gets only "done" — none of the task's words in Telegram: no turn
        # message, the outcome one line "✅ project · done in N"; a permission — that Claude waits, the answer in the app,
        # decided — one word; a file by `pult send` isn't sent; the pinned card names no task
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir()
        (proj / "a.txt").write_text("секретное")
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        await self.p.api_project_prefs(PKEY, topic="done")
        self.assertFalse(self.p.pager())
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Секретный план") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Секретный план"))
        await run_hook(ev("Stop", last_assistant_message="Сделал секретный план.", background_tasks=[]))
        await until(lambda: any(t.startswith("✅") for t in self.texts()))
        await asyncio.sleep(0.2)
        self.assertEqual([t for t in self.sent() if "екрет" in t], [])
        self.assertTrue(next(t for t in self.texts() if t.startswith("✅")).startswith("✅ <b>proj</b> · "))
        hook = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf секретное"}), wait=False)
        await until(lambda: any(t.startswith("✋") for t in self.texts()))
        req = next(iter(self.p.req_by_rid.values()))
        self.assertTrue(req.bare)
        self.assertEqual([t for t in self.sent() if "екрет" in t], [])
        self.assertIn("Ответ — в приложении", next(t for t in self.texts() if t.startswith("✋")))
        self.assertIsNone(self.p.act(req, "n", "app", text="нельзя секретное"))
        await hook.wait()
        await until(lambda: any("решено" in t for t in self.texts("editMessageText")))
        self.assertEqual([t for t in self.sent() if "екрет" in t], [])
        res = await self.p.on_send({"sid": SID, "paths": [str(proj / "a.txt")]})
        self.assertIn("только «готово»", res["error"])
        # back to the request and the outcome: the words come again
        await self.p.api_project_prefs(PKEY, topic="full")
        await run_hook(ev("UserPromptSubmit", prompt="Открытый план"))
        await run_hook(ev("Stop", last_assistant_message="Сделал открытый план.", background_tasks=[]))
        await until(lambda: any("Сделал открытый план" in t for t in self.texts()))
        # the pinned card with the app: its "Now: «…»" only while the topic gets the words
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        self.p.set_focus(PKEY, SID)

        async def card():
            n, e = len(self.texts()), len(self.texts("editMessageText"))
            await self.p.topic_card(PKEY, 77)
            got = lambda: [t for t in self.texts()[n:] + self.texts("editMessageText")[e:] if "📂" in t]   # noqa: E731
            await until(got)
            return got()
        self.assertIn("🎯 Сейчас", "".join(await card()))
        await self.p.api_project_prefs(PKEY, topic="done")
        got = await card()
        self.assertTrue(got)
        self.assertNotIn("🎯 Сейчас", "".join(got))

    async def test_new_project_model(self):
        # stage M, 7.2 (Q147): a new project gets the model picked in its form — none picked, the model of new projects
        # from Settings; its first task runs on it; one that can't take a task is refused before anything is made
        root = TMP / ("home-" + self._testMethodName)
        (root / "Documents").mkdir(parents=True)
        with mock.patch.object(pult_api, "NEW_ROOT", root), mock.patch.object(pultd, "SKIP_PREFIXES", ("-nothing-",)), \
                mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            d = await self.p.api_dirs()
            with self.assertRaises(ValueError) as e:
                await self.p.api_create("Своя дача", parent=d["path"], vendor="deepseek", text="Привет")
            self.assertIn("ключа ещё нет", str(e.exception))
            self.assertFalse(os.path.exists(os.path.join(d["path"], "svoya_dacha")))
            self.p.env[V.key_name("deepseek")] = "sk-" + "d" * 30
            r = await self.p.api_create("Своя дача", parent=d["path"], vendor="deepseek", text="Привет", model="deepseek-flash")
            self.assertEqual(self.p.project_model(r["pkey"]), "deepseek")
            self.assertEqual(drive.call_args.kwargs["model"], "deepseek-flash")
            await self.p.api_vendor_all("deepseek")
            r = await self.p.api_create("Вторая дача", parent=d["path"])
            self.assertEqual(self.p.project_model(r["pkey"]), "deepseek")
            r = await self.p.api_create("Третья дача", parent=d["path"], vendor="claude")
            self.assertEqual(self.p.project_model(r["pkey"]), "claude")

    def second_project(self, **conf):
        """A project in git whose task changed a file, its session with an outcome and a turn that wrote it, and a
        stand-in Codex with these settings (stage M): → (the folder, the commit the task began on, its settings file,
        the file every request to it lands in)."""
        proj = TMP / ("proj-" + self._testMethodName)
        now = time.time()
        base = git_repo(proj, now - 7200, {"stats.py": "def mean(xs):\n    return sum(xs) / len(xs)\n"})
        (proj / "CLAUDE.md").write_text("rules")
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        self.store.touch_session(SID, PKEY, path=str(proj), title="Медиана")
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        edit = json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - 300)),
                           "message": {"role": "assistant", "content": [{"type": "tool_use", "id": "e1", "name": "Edit",
                                                                         "input": {"file_path": str(proj / "stats.py")}}]}})
        Path(TP).write_text("\n".join([tline("user", "Добавь медиану", ago=3600), edit,
                                        tline("assistant", "Добавил median.", ago=200)]) + "\n")
        (proj / "stats.py").write_text("def median(xs):\n    return sorted(xs)[len(xs) // 2]\n")
        log = TMP / ("codex-%s.jsonl" % self._testMethodName)
        cmd, path = codex_conf(TMP / ("codex-" + self._testMethodName), log=str(log), **dict({"wait": 0.3}, **conf))
        self.p.env["PULT_CODEX"] = cmd
        self.p.env["PULT_APP_LINK"] = "https://t.me/b/pult"
        return proj, base, path, log

    async def test_second_opinion(self):
        # stage M, step 1: a button under a session's outcome asks Codex to read what the task changed (a stand-in
        # Codex here). The project goes to another vendor only once allowed, one tap; one review at a time; it shows
        # at the end of the session until "Got it" or "Send to Claude"; the topic hears when the owner isn't looking
        proj, base, conf, log = self.second_project()
        view = lambda: self.p.api_session(SID)                                      # noqa: E731
        # no outcome yet, no files: no button; after a turn that wrote files — there is
        self.assertFalse((await view())["second"]["can"])
        rec = self.p.attn.finished(SID, PKEY, 60, "Добавил median.", "Добавил median.", waits=True, watched=True)
        self.store.add_turn(SID, PKEY, rec["ts"] - 60, 60, [{"p": "stats.py", "size": 50, "mt": rec["ts"]}], 1)
        sec = (await view())["second"]
        self.assertEqual((sec["can"], sec["why"], sec["v"], sec["job"]), (True, None, "0.148.0-alpha.9", None))
        # the project isn't allowed yet: the app asks once; "allow" lets it and starts
        self.assertFalse((await self.p.api_project(PKEY))["vendors_ok"])
        self.assertEqual(await self.p.api_second(SID, "start"), {"ok": False, "need": "allow", "project": "proj", "by": "codex"})
        self.assertIsNone((await view())["second"]["job"])
        self.assertEqual(await self.p.api_second(SID, "allow"), {"ok": True})
        self.assertTrue((await self.p.api_project(PKEY))["vendors_ok"])
        self.assertIn((await view())["second"]["job"]["st"], ("wait", "run"))
        self.assertEqual([b["title"] for b in self.p.busy_report()], ["Второе мнение · Codex — Медиана"])   # a restart asks
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "done")
        job = (await view())["second"]["job"]
        self.assertEqual((job["model"], [i["file"] for i in job["items"]], job["steps"], job["limits"][0]["pct"]),
                         ("gpt-5.6-sol", ["search/index.py", "search/query.py"], 2, 12))
        self.assertEqual(self.p.busy_report(), [])
        # what Codex was told: read-only, no approvals, the project's folder; the request, the report, the commit
        sent = [json.loads(x) for x in log.read_text().splitlines()]
        start = next(m for m in sent if m.get("method") == "thread/start")["params"]
        self.assertEqual((start["sandbox"], start["approvalPolicy"], os.path.realpath(start["cwd"])),
                         ("read-only", "never", os.path.realpath(str(proj))))
        told = next(m for m in sent if m.get("method") == "review/start")["params"]["target"]["instructions"]
        for part in ("Добавь медиану", "Добавил median.", "`git diff %s -- .`" % base, "stats.py", "CLAUDE.md", "Write in Russian."):
            self.assertIn(part, told)
        # the topic: the owner is away (PULT_FORCE_AWAY) — the findings by name and a button into the app
        await until(lambda: any("второе мнение Codex" in t for t in self.texts()))
        msg = next(d for d in self.fake.of("sendMessage") if "второе мнение Codex" in d["text"])
        self.assertEqual(msg["text"], "👁 <b>Медиана</b> · второе мнение Codex: 2 замечания\n"
                                      "1. Rebuild only the new item's trigrams\n2. Skip fuzzy search for one or two letters")
        self.assertEqual(json.loads(msg["reply_markup"])["inline_keyboard"][0][0]["url"],
                         "https://t.me/b/pult?startapp=s_" + SID)
        # kept across a restart of the daemon
        self.p.seconds.clear()
        self.assertEqual(len((await view())["second"]["job"]["items"]), 2)
        # "Send to Claude": the findings go into the session the way a message from the app goes
        said = []

        async def fake_send(sid, text, fork=False, files=None):
            said.append((sid, text, fork))
            return {"ok": True, "how": "session", "out": "o1"}
        with mock.patch.object(self.p, "api_send", fake_send):
            self.assertEqual(await self.p.api_second(SID, "send"), {"ok": True, "how": "session", "out": "o1"})
        self.assertEqual(said[0][0], SID)
        self.assertTrue(said[0][1].startswith("A second opinion from Codex (gpt-5.6-sol) on this task's changes."))
        self.assertIn("1. [P1] Rebuild only the new item's trigrams — search/index.py:41-58", said[0][1])
        sec = (await view())["second"]
        self.assertEqual((sec["can"], sec["job"]), (True, None))                    # put away; the button is back
        self.assertEqual(await self.p.api_second(SID, "send"), {"ok": False, "note": I.T("note.decided")})
        # a second review asks no more: the project is allowed; "Got it" puts it away without a word to Claude
        self.assertEqual(await self.p.api_second(SID, "start"), {"ok": True})
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "done")
        self.assertEqual(await self.p.api_second(SID, "away"), {"ok": True})
        self.assertIsNone((await view())["second"]["job"])
        # Codex not signed in, its limit: the card says why, and so does the topic
        conf.write_text(json.dumps({"login": False}))
        await self.p.api_second(SID, "start")
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "fail")
        self.assertEqual((await view())["second"]["job"]["why"], "login")
        await until(lambda: any("не получилось" in t for t in self.texts()))
        self.assertIn(I.T("second.why.login"), [t for t in self.texts() if "не получилось" in t][-1])
        conf.write_text(json.dumps({"fail": "usageLimitExceeded"}))
        failed = sum("не получилось" in t for t in self.texts())
        await self.p.api_second(SID, "start")
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "fail" and self.p.seconds[SID].get("why") == "limit")
        # its word reaches the topic a moment after the card's state: counted before it, it was a race (2026-10-31)
        await until(lambda: sum("не получилось" in t for t in self.texts()) > failed)
        # Model capacity must reach both the second-opinion card and its Telegram notification.
        conf.write_text(json.dumps({"fail": "serverOverloaded"}))
        failed = sum("не получилось" in t for t in self.texts())
        await self.p.api_second(SID, "start")
        await until(lambda: (self.p.seconds.get(SID) or {}).get("why") == "overloaded")
        self.assertEqual((await view())["second"]["job"]["why"], "overloaded")
        await until(lambda: sum("не получилось" in t for t in self.texts()) > failed)
        self.assertIn(I.T("second.why.overloaded"), [t for t in self.texts() if "не получилось" in t][-1])
        # stopped by the owner: no card, no word in the topic; the next one waits for the one running
        conf.write_text(json.dumps({"hang": 30, "steps": 0}))
        told_before = len(self.texts())
        await self.p.api_second(SID, "start")
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "run")
        self.assertEqual(await self.p.api_second(SID, "cancel"), {"ok": True})
        await until(lambda: SID not in self.p.second_tasks, 15)    # Codex is given 3 s to end by itself, then stopped
        self.assertIsNone((await view())["second"]["job"])
        await asyncio.sleep(0.1)
        self.assertEqual(len(self.texts()), told_before)
        # Claude works on: no second opinion until the outcome
        self.p.start_turn(self.p.live_of(SID, PKEY))
        with self.assertRaises(ValueError):
            await self.p.api_second(SID, "start")
        self.assertFalse((await view())["second"]["can"])
        self.p.live[SID].turn = None
        # the owner takes the project back on its screen: asked again next time
        self.assertEqual(await self.p.api_vendors_ok(PKEY, False), {"on": False})
        with self.assertRaises(ValueError):
            await self.p.api_vendors_ok("-Users-x-nope", True)                     # only a project the computer knows
        self.assertEqual((await self.p.api_second(SID, "start"))["need"], "allow")
        # a Codex version Pult wasn't checked on: its own schema decides, once per version; one that lost the custom
        # review can't be used — the tap says which version
        conf.write_text(json.dumps({"version": "0.150.0"}))
        self.p._codex = (0.0, None)
        self.assertEqual((await view())["second"]["why"], None)
        self.assertTrue(self.store.get("codex.checked")["0.150.0"]["ok"])
        conf.write_text(json.dumps({"version": "0.151.0", "schema": "old"}))
        self.p._codex = (0.0, None)
        self.assertEqual((await view())["second"]["why"], "version")
        with self.assertRaises(ValueError) as e:
            await self.p.api_second(SID, "allow")
        self.assertIn("0.151.0", str(e.exception))
        # no Codex at all: no button
        self.p.env["PULT_CODEX"] = str(TMP / "no-codex")
        self.p._codex = (0.0, None)
        sec = (await view())["second"]
        self.assertEqual((sec["can"], sec["why"]), (False, None))

    async def test_second_opinion_ticks_and_the_check_of_fixes(self):
        # review 2026-11-11, block 6. "Send" used to hand over every finding at once; now a finding has a tick: the
        # one taken off stays here, is remembered, and the task's next review is told not to repeat it. And once the
        # findings went, the button asks Codex to check the fixes — one line for each: fixed, left, deliberate — where
        # a second review used to start from nothing
        proj, base, conf, log = self.second_project()
        view = lambda: self.p.api_session(SID)                                      # noqa: E731
        asked = lambda meth: [json.loads(x) for x in log.read_text().splitlines() if '"%s"' % meth in x]     # noqa: E731
        rec = self.p.attn.finished(SID, PKEY, 60, "Добавил median.", "Добавил median.", waits=True, watched=True)
        self.store.add_turn(SID, PKEY, rec["ts"] - 60, 60, [{"p": "stats.py", "size": 50, "mt": rec["ts"]}], 1)
        self.store.put("vendors.ok", {PKEY: time.time()})
        done = lambda: (self.p.seconds.get(SID) or {}).get("st") == "done"         # noqa: E731
        self.assertEqual(await self.p.api_second(SID, "check"), {"ok": False, "note": I.T("note.decided")})   # nothing went yet
        await self.p.api_second(SID, "start")
        await until(done)
        sec = (await view())["second"]
        self.assertEqual((sec["fix"], sec["job"]["kind"], len(sec["job"]["items"])), (False, None, 2))
        said = []

        async def fake_send(sid, text, fork=False, files=None):
            said.append(text)
            return {"ok": True, "how": "session", "out": "o1"}
        with mock.patch.object(self.p, "api_send", fake_send):
            # every tick off: nothing goes, the card stays
            self.assertEqual(await self.p.api_second(SID, "send", off=[0, 1]), {"ok": False, "note": I.T("second.err.none")})
            self.assertEqual((said, self.p.second_left(SID)), ([], []))
            # the second one's off (what isn't a place in the list is not heard): the first goes alone
            self.assertTrue((await self.p.api_second(SID, "send", off=[1, 7, -1, "0", True]))["ok"])
        self.assertIn("1. [P1] Rebuild only the new item's trigrams — search/index.py:41-58", said[0])
        self.assertNotIn("Skip fuzzy", said[0])
        left = [{"title": "Skip fuzzy search for one or two letters", "where": "search/query.py:12"}]
        self.assertEqual(self.p.second_left(SID), left)
        sec = (await view())["second"]
        self.assertEqual((sec["can"], sec["fix"], sec["job"]), (True, True, None))       # the button: "Check the fixes"
        # a check stopped by the owner: the offer stays — the review it follows is still kept
        conf.write_text(json.dumps({"log": str(log), "hang": 30, "steps": 0}))
        self.assertEqual(await self.p.api_second(SID, "check"), {"ok": True})
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "run")
        self.assertEqual((await view())["second"]["job"]["kind"], "check")
        await self.p.api_second(SID, "cancel")
        await until(lambda: SID not in self.p.second_tasks, 15)
        sec = (await view())["second"]
        self.assertEqual((sec["fix"], sec["job"]), (True, None))
        # the check: an ordinary turn in a read-only thread, told the finding that went and the doer's report — not
        # the one the owner left; its answer — what is left, and what the fixes broke
        conf.write_text(json.dumps({"log": str(log), "wait": 0.3, "check": "1. LEFT — Индекс всё ещё пересобирается целиком.\n\n"
                                    "Review comments:\n\n- [P2] The median of an empty list — {cwd}/stats.py:2-2\n  It raises."}))
        log.write_text("")
        told_before = len(self.texts())
        self.assertEqual(await self.p.api_second(SID, "check"), {"ok": True})
        await until(done)
        self.assertEqual(asked("review/start"), [])
        start = asked("thread/start")[0]["params"]
        self.assertEqual((start["sandbox"], start["approvalPolicy"]), ("read-only", "never"))
        told = asked("turn/start")[0]["params"]["input"][0]["text"]
        for part in ("Добавь медиану", "1. [P1] Rebuild only the new item's trigrams — search/index.py:41-58", "Добавил median.",
                     "`git diff %s -- .`" % base, "N. FIXED — one sentence", "write the sentences in Russian."):
            self.assertIn(part, told)
        self.assertNotIn("Skip fuzzy", told)
        sec = (await view())["second"]
        job = sec["job"]
        self.assertEqual((sec["fix"], job["kind"], [(i.get("st"), i.get("note"), i["file"]) for i in job["items"]]),
                         (False, "check", [("left", "Индекс всё ещё пересобирается целиком.", "search/index.py"), (None, None, "stats.py")]))
        await until(lambda: len(self.texts()) > told_before)         # the topic: how many of each, what is left by name
        self.assertEqual(self.texts()[-1], "👁 <b>Медиана</b> · Codex проверил исправления: осталось 1, новых 1\n"
                                           "1. Rebuild only the new item's trigrams\n2. The median of an empty list")
        # what is left goes back with what the check said of it; the new finding's tick is off — remembered as left
        with mock.patch.object(self.p, "api_send", fake_send):
            self.assertTrue((await self.p.api_second(SID, "send", off=[1]))["ok"])
        self.assertTrue(said[1].startswith("Codex (gpt-5.6-sol) has checked the fixes of its earlier findings on this task."))
        self.assertIn("1. [P1] Rebuild only the new item's trigrams — search/index.py:41-58\n   Still wrong: Индекс всё ещё пересобирается целиком.", said[1])
        self.assertNotIn("median of an empty", said[1])
        left.append({"title": "The median of an empty list", "where": "stats.py:2"})
        self.assertEqual(self.p.second_left(SID), left)
        # the next round: only what went; every one fixed — nothing to send, "Got it" puts the card away, and the
        # button offers a review again
        conf.write_text(json.dumps({"log": str(log), "wait": 0.3, "check": "1. **FIXED** - Теперь дописывает."}))
        log.write_text("")
        self.assertTrue((await view())["second"]["fix"])
        await self.p.api_second(SID, "check")
        await until(done)
        self.assertNotIn("median of an empty", asked("turn/start")[0]["params"]["input"][0]["text"])
        job = (await view())["second"]["job"]
        self.assertEqual([(i["st"], i["note"]) for i in job["items"]], [("fixed", "Теперь дописывает.")])
        with mock.patch.object(self.p, "api_send", fake_send):
            self.assertEqual(await self.p.api_second(SID, "send"), {"ok": False, "note": I.T("second.err.none")})
        await self.p.api_second(SID, "away")
        sec = (await view())["second"]
        self.assertEqual((sec["can"], sec["fix"], sec["job"]), (True, False, None))
        # a review anew is told what the owner left — and "Got it" with a tick off remembers that one too
        conf.write_text(json.dumps({"log": str(log), "wait": 0.3}))
        log.write_text("")
        await self.p.api_second(SID, "start")
        await until(done)
        told = asked("review/start")[0]["params"]["target"]["instructions"]
        self.assertIn("chose to leave them as they are", told)
        self.assertIn("- Skip fuzzy search for one or two letters — search/query.py:12\n- The median of an empty list — stats.py:2", told)
        await self.p.api_second(SID, "away", off=[0])
        self.assertEqual(self.p.second_left(SID)[-1], {"title": "Rebuild only the new item's trigrams", "where": "search/index.py:41-58"})
        # a check that failed can be asked again, of the same findings
        await self.p.api_second(SID, "start")
        await until(done)
        with mock.patch.object(self.p, "api_send", fake_send):
            await self.p.api_second(SID, "send")
        conf.write_text(json.dumps({"log": str(log), "fail": "serverOverloaded"}))
        await self.p.api_second(SID, "check")
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "fail")
        sec = (await view())["second"]
        self.assertEqual((sec["fix"], sec["job"]["kind"], sec["job"]["why"]), (True, "check", "overloaded"))
        conf.write_text(json.dumps({"log": str(log), "wait": 0.3}))
        log.write_text("")
        await self.p.api_second(SID, "check")
        await until(done)
        self.assertEqual(len((await view())["second"]["job"]["items"]), 2)
        self.assertIn("2. [P2] Skip fuzzy search", asked("turn/start")[0]["params"]["input"][0]["text"])

    async def test_second_opinion_races(self):
        # Codex's own second opinion on stage M, step 1 (2026-10-30): "Send to Claude" from two windows at once sent the
        # findings twice — the hand-off waits, and requests run side by side; "Disallow" while a review waited for
        # another one let it start later and hand Codex the code anyway
        self.second_project(hang=30, steps=0)
        rec = self.p.attn.finished(SID, PKEY, 60, "Добавил median.", "Добавил median.", waits=True, watched=True)
        self.store.add_turn(SID, PKEY, rec["ts"] - 60, 60, [{"p": "stats.py", "size": 50, "mt": rec["ts"]}], 1)
        self.store.put("vendors.ok", {PKEY: time.time()})
        log = TMP / ("codex-%s.jsonl" % self._testMethodName)
        started = lambda: [m for m in (json.loads(x) for x in log.read_text().splitlines()) if m.get("method") == "thread/start"] \
            if log.exists() else []                                                   # noqa: E731
        # "Disallow" while it waits for the review before it: it never starts
        await self.p.codex_lock.acquire()
        self.assertEqual(await self.p.api_second(SID, "start"), {"ok": True})
        await asyncio.sleep(0.1)
        self.assertEqual(self.p.seconds[SID]["st"], "wait")
        self.assertEqual(await self.p.api_vendors_ok(PKEY, False), {"on": False})
        await until(lambda: SID not in self.p.second_tasks)
        self.assertIsNone((await self.p.api_session(SID))["second"]["job"])
        # taken back by any way while it waits: it asks again when its turn comes, and doesn't run
        self.store.put("vendors.ok", {PKEY: time.time()})
        self.assertEqual(await self.p.api_second(SID, "start"), {"ok": True})
        await asyncio.sleep(0.1)
        self.store.put("vendors.ok", {})
        self.p.codex_lock.release()
        await until(lambda: SID not in self.p.second_tasks)
        self.assertEqual((SID in self.p.seconds, started()), (False, []))             # Codex was never started
        # "Disallow" while Codex reads: it is stopped
        self.store.put("vendors.ok", {PKEY: time.time()})
        await self.p.api_second(SID, "start")
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "run" and started())
        await self.p.api_vendors_ok(PKEY, False)
        await until(lambda: SID not in self.p.second_tasks, 15)    # Codex is given 3 s to end by itself, then stopped
        self.assertIsNone((await self.p.api_session(SID))["second"]["job"])
        # two "Send to Claude" at once: one hand-off, the other is "decided"; a hand-off that fails lets go
        self.p.seconds[SID] = {"st": "done", "ts": time.time(), "pkey": PKEY, "model": "gpt-5.6-sol",
                               "items": [{"prio": "P1", "title": "x", "file": "stats.py", "line": 2, "end": 2, "body": "y"}]}
        said, fail = [], [True]

        async def slow_send(sid, text, fork=False, files=None):
            said.append(text)
            await asyncio.sleep(0.2)
            if fail[0]:
                fail[0] = False
                raise ValueError("the session is gone")
            return {"ok": True, "how": "session", "out": "o1"}
        with mock.patch.object(self.p, "api_send", slow_send):
            with self.assertRaises(ValueError):
                await self.p.api_second(SID, "send")
            self.assertNotIn("sending", self.p.seconds[SID])
            got = await asyncio.gather(self.p.api_second(SID, "send"), self.p.api_second(SID, "send"))
        self.assertEqual(sorted(r["ok"] for r in got), [False, True])
        self.assertEqual(next(r for r in got if not r["ok"]), {"ok": False, "note": I.T("note.decided")})
        self.assertEqual(len(said), 2)                                                # the failed one and one of the pair

    async def test_codex_task(self):
        # stage M, M4.1 (Q121–Q123): a task Codex does — its own agent on the owner's ChatGPT plan, in the project's
        # folder (a stand-in Codex here): in "Who does it" only where the project is allowed and Codex is here; its
        # events are the daemon's — a turn, a permission card said as Codex's, its outcome, the turn's files — its own
        # history the session's screen; a message mid-turn goes into that turn, Stop interrupts it, and a continuation
        # after its process went resumes the same thread
        proj = TMP / ("proj-" + self._testMethodName)
        proj.mkdir()
        (proj / "CLAUDE.md").write_text("rules")
        os.utime(proj / "CLAUDE.md", (time.time() - 3600, time.time() - 3600))      # the project's, from before the task
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        log = TMP / ("codex-%s.jsonl" % self._testMethodName)
        cmd, conf = codex_conf(TMP / ("codex-" + self._testMethodName), log=str(log),
                               sessions=str(TMP / ("cx-sessions-" + self._testMethodName)), resume_bytes=8192,
                               doer={"approve": "file", "wait": 0.3})
        self.p.env["PULT_CODEX"] = cmd

        def sent():
            return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

        def doer(**d):
            c = json.loads(conf.read_text())
            c["doer"] = d
            conf.write_text(json.dumps(c))
        got = (await self.p.api_projects())["codex"]
        self.assertEqual((got["ok"], got["models"]), (True, ["gpt-5.6-sol", "gpt-5.6-mini"]))     # its default first
        # each model's own levels of effort and its default (the owner, 2026-10-31: "selectable effort, like Claude's")
        self.assertEqual((got["efforts"]["gpt-5.6-sol"][-1], got["effort"]), ("ultra", {"gpt-5.6-sol": "low", "gpt-5.6-mini": "medium"}))
        with self.assertRaises(ValueError) as e:                    # the project is Claude's (stage M, 7.2)
            await self.p.api_new(PKEY, "Создай hello.txt", vendor="codex")
        self.assertIn("Codex", str(e.exception))
        page = await self.p.api_project_model(PKEY, "codex")       # the owner's choice: no permission asked besides
        self.assertEqual((page["model"]["id"], page["model"]["cloud"], page["review"]["mine"]), ("codex", True, True))
        with self.assertRaises(ValueError):                         # a level its model doesn't have
            await self.p.api_new(PKEY, "Создай hello.txt", model="gpt-5.6-mini", effort="ultra")
        sid = (await self.p.api_new(PKEY, "Создай hello.txt", vendor="codex", effort="high"))["sid"]
        self.assertEqual(self.store.vendor_of(sid), "codex")
        await until(lambda: any(m.get("method") == "turn/start" for m in sent()))
        self.assertEqual(next(m for m in sent() if m.get("method") == "turn/start")["params"]["effort"], "high")
        # it asks to write the file: the same card as Claude's permission, said as Codex's; "always" is "in this task"
        await until(lambda: any(lv.pending for lv in self.p.live.values()))
        req = next(r for lv in self.p.live.values() for r in lv.pending.values())
        item = self.p.req_item(req)
        self.assertEqual((item["kind"], item["tool"], item["who"], item["suggest"]), ("perm", "Edit", "codex", True))
        self.assertIn("hello.txt", item["html"])
        start = next(m for m in sent() if m.get("method") == "thread/start")["params"]
        self.assertEqual((start["sandbox"], start["approvalPolicy"], os.path.realpath(start["cwd"])),
                         ("workspace-write", "on-request", os.path.realpath(str(proj))))
        self.assertIn("CLAUDE.md", start["developerInstructions"])          # Codex reads AGENTS.md only
        self.assertIn("pult send", start["developerInstructions"])          # files to the phone, as Claude is told
        self.assertIn(".pultignore", start["developerInstructions"])        # a folder out of the search, as Claude is told
        self.assertEqual(start["config"], {"sandbox_workspace_write.writable_roots": [str(pultd.OUTBOX)]})  # a dotted key
        # its commands get only Pult's names `pult send` needs: the task, this daemon's home and link — nothing else
        # of the daemon's own (its settings and keys)
        got = sent()
        at = next(n for n, m in enumerate(got) if m.get("method") == "thread/start")
        self.assertEqual([m for m in got[:at] if m.get("method") == "initialize"][-1]["env"],     # the task's own app-server
                         {"PULT_SESSION_ID": sid, "PULT_HOME": str(pultd.HOME), "PULT_SOCK": str(pultd.SOCK)})
        await self.p.api_answer(req.rid, act="y")
        await until(lambda: any((m.get("result") or {}).get("decision") == "accept" for m in sent()))
        # its outcome: whose move, the turn's files, the session's screen from Codex's own history
        await until(lambda: "Готово" in str((self.p.attn.rec.get(sid) or {}).get("line")))
        self.assertTrue((proj / "hello.txt").exists())
        self.assertEqual([f["p"] for f in self.store.turn(sid)["files"]], ["hello.txt"])
        s = await self.p.api_session(sid)
        steps = [(i["k"], i.get("step") or i.get("text")) for i in s["page"]["items"]]
        self.assertIn(("user", "Создай hello.txt"), steps)
        self.assertIn(("tool", "✏️ hello.txt"), steps)
        self.assertEqual((s["vendor"]["id"], s["vendor"]["models"][0]), ("codex", "gpt-5.6-sol"))
        # Claude reads what Codex did (M4.2; review 2026-11-11, block 6): the button names it; the project is asked for
        # once — its code goes to Anthropic now, a permission of its own; Claude is told the task from Codex's own
        # history, and what it answers is read as Codex's findings are. A stand-in for the session that only reads
        sec = s["second"]
        self.assertEqual((sec["can"], sec["by"], sec["why"], sec["fix"], sec["job"]), (True, "claude", None, False, None))
        with self.assertRaises(ValueError) as e:              # an app that doesn't name Claude would ask about OpenAI
            await self.p.api_second(sid, "start")
        self.assertEqual(str(e.exception), I.T("second.err.app"))
        self.assertEqual(await self.p.api_second(sid, "start", by="claude"), {"ok": False, "need": "allow", "project": "proj", "by": "claude"})
        told = []

        async def reads(cli, cwd, text, on_step=None, timeout=0, model=None):
            told.append((os.path.realpath(cwd), text))
            if on_step:
                on_step(1)
            words = "1. LEFT — В файле всё ещё одна строка." if "Your findings:" in text else \
                "Одно место.\n\nReview comments:\n\n- [P2] В файле одна строка — hello.txt:1-1\n  Просили две."
            return {"text": words, "model": "claude-sonnet-5-5", "effort": None, "limits": [], "asked": []}
        cl_done = lambda: (self.p.seconds.get(sid) or {}).get("st") == "done"      # noqa: E731
        with mock.patch.object(RV, "claude", reads):
            self.assertEqual(await self.p.api_second(sid, "allow", by="claude"), {"ok": True})
            self.assertEqual([b["title"] for b in self.p.busy_report()], ["Второе мнение · Claude — " + (s["title"])])
            await until(cl_done)
        self.assertTrue(self.p.review_ok(PKEY, "claude"))
        self.assertFalse(self.p.vendors_ok(PKEY))                     # Codex's permission is another one
        job = (await self.p.api_session(sid))["second"]["job"]
        self.assertEqual((job["by"], job["model"], job["steps"], job["summary"], [(i["prio"], i["file"], i["line"]) for i in job["items"]]),
                         ("claude", "claude-sonnet-5-5", 1, "Одно место.", [("P2", "hello.txt", 1)]))
        self.assertEqual(told[0][0], os.path.realpath(str(proj)))
        for part in ("another coding agent (Codex)", "Создай hello.txt", "Codex's report at the end", "Готово", "hello.txt",
                     "the rules for agents are in CLAUDE.md" if False else "are in CLAUDE.md", '"Review comments:"', "in Russian"):
            self.assertIn(part, told[0][1])
        self.assertNotIn("`git ", told[0][1])                         # it has no command to run, and none is named
        review = (await self.p.api_projset(PKEY))["review"]
        self.assertEqual((review["by"], review["ok"], review["mine"]), ("claude", True, True))
        went = []

        async def to_codex(sid_, text, fork=False, files=None):
            went.append(text)
            return {"ok": True, "how": "session", "out": "o1"}
        with mock.patch.object(self.p, "api_send", to_codex):
            self.assertTrue((await self.p.api_second(sid, "send"))["ok"])
        self.assertTrue(went[0].startswith("A second opinion from Claude (claude-sonnet-5-5) on this task's changes."))
        self.assertTrue((await self.p.api_session(sid))["second"]["fix"])
        with mock.patch.object(RV, "claude", reads):                  # the fixes are checked by the same reviewer
            self.assertEqual(await self.p.api_second(sid, "check", by="claude"), {"ok": True})
            await until(cl_done)
        job = (await self.p.api_session(sid))["second"]["job"]
        self.assertEqual((job["by"], job["kind"], [(i["st"], i["note"]) for i in job["items"]]),
                         ("claude", "check", [("left", "В файле всё ещё одна строка.")]))
        self.assertIn("another coding agent (Codex) did in this folder", told[1][1])
        self.assertIn("1. [P2] В файле одна строка — hello.txt:1", told[1][1])

        async def fails(cli, cwd, text, on_step=None, timeout=0, model=None):
            raise CX.CodexError("limit", "usage limit reached")
        await self.p.api_second(sid, "away")
        failed = sum("не получилось" in t for t in self.texts())
        with mock.patch.object(RV, "claude", fails):                  # Claude's own causes, in its own words
            await self.p.api_second(sid, "start", by="claude")
            await until(lambda: (self.p.seconds.get(sid) or {}).get("st") == "fail")
        self.assertEqual((await self.p.api_session(sid))["second"]["job"]["why"], "limit")
        await until(lambda: sum("не получилось" in t for t in self.texts()) > failed)
        self.assertIn("второе мнение Claude не получилось: " + I.T("second.why.cl.limit"), [t for t in self.texts() if "не получилось" in t][-1])
        await self.p.api_second(sid, "away")
        self.assertEqual(await self.p.api_vendors_ok(PKEY, False), {"on": False})       # "Disallow" on the project's screen
        self.assertFalse(self.p.review_ok(PKEY, "claude"))
        self.assertEqual((await self.p.api_second(sid, "start", by="claude"))["need"], "allow")
        self.assertEqual(self.p.llm_view(sid, None), {"vendor": "Codex", "model": "gpt-5.6-sol"})
        self.assertEqual((s["vendor"]["efforts"]["gpt-5.6-sol"][-1], s["vendor"]["effort"]["gpt-5.6-mini"]), ("ultra", "medium"))
        # its model and effort from the session's screen: its own lists, with the next turn; a level the new model
        # hasn't goes back to its default; one it never had is refused
        self.assertEqual((await self.p.api_model(sid, effort="ultra"))["choice"], {"effort": "ultra"})
        self.assertEqual((await self.p.api_model(sid, model="gpt-5.6-mini"))["choice"], {"model": "gpt-5.6-mini"})
        with self.assertRaises(ValueError):
            await self.p.api_model(sid, effort="ultra")
        self.assertEqual((await self.p.api_model(sid, effort="medium"))["choice"], {"model": "gpt-5.6-mini", "effort": "medium"})
        # A failed task preserves its cause in the saved outcome and the phone's session view, without
        # changing models or starting another turn. The owner can continue in this same thread afterwards.
        for cause, code in (("serverOverloaded", "codex_overloaded"), ("rateLimitExceeded", "codex_rate"),
                            ("usageLimitExceeded", "codex_limit"), ("unknownFutureError", "codex_error")):
            doer(wait=0.1, fail={"codexErrorInfo": cause, "message": "diagnostic-only secret-marker"})
            turns = sum(m.get("method") == "turn/start" for m in sent())
            await self.p.api_send(sid, "Попробуй ещё раз")
            await until(lambda: (self.p.attn.rec.get(sid) or {}).get("fail") == code)
            await until(lambda: self.p.driven[sid].turn_id is None)
            self.assertIn(I.T("fail." + code), json.dumps(await self.p.api_session(sid), ensure_ascii=False))
            self.assertNotIn("secret-marker", json.dumps(await self.p.api_session(sid), ensure_ascii=False))
            await asyncio.sleep(0.15)
            self.assertEqual(sum(m.get("method") == "turn/start" for m in sent()), turns + 1)
            last = [m for m in sent() if m.get("method") == "turn/start"][-1]["params"]
            self.assertEqual((last["model"], last["effort"]), ("gpt-5.6-mini", "medium"))
        # a message mid-turn goes into the turn that runs (turn/steer); Codex's words say it took it
        doer(wait=1.5)
        self.assertEqual((await self.p.api_send(sid, "Ещё строку"))["how"], "session")
        await until(lambda: self.p.live[sid].turn is not None and self.p.driven[sid].turn_id)
        self.assertEqual((await self.p.api_send(sid, "и bye в конце"))["how"], "session")
        await until(lambda: any(m.get("method") == "turn/steer" for m in sent()))
        last = [m for m in sent() if m.get("method") == "turn/start"][-1]["params"]
        self.assertEqual((last["model"], last["effort"]), ("gpt-5.6-mini", "medium"))
        await until(lambda: "Учёл: и bye в конце" in str(self.p.attn.rec[sid].get("text") or self.p.attn.rec[sid].get("line")))
        # Stop interrupts a turn: it ends as Claude's interrupted one does — no outcome of its own
        doer(wait=30)
        with mock.patch.object(pultd, "RESULT_GRACE", 0.1):
            await self.p.api_send(sid, "Долгая работа")
            await until(lambda: self.p.driven[sid].turn_id)
            self.assertTrue((await self.p.api_stop(sid))["ok"])
            await until(lambda: any(m.get("method") == "turn/interrupt" for m in sent()))
            await until(lambda: self.p.live[sid].turn is None, 10)
        # its process gone (idle): a continuation resumes the same thread
        thread = (self.store.get("codex." + sid) or {})["thread"]
        doer(wait=0.2)
        self.p.driven[sid].task.cancel()
        await until(lambda: sid not in self.p.driven)
        # A long history exceeds the transport's line limit; resuming needs metadata only, and must still reach
        # the next turn in the same thread. The session screen reads history from its rollout file.
        with mock.patch.object(CX, "LINE_MAX", 4096):
            self.assertEqual((await self.p.api_send(sid, "После перерыва"))["how"], "resume")
            await until(lambda: any(m.get("method") == "thread/resume" for m in sent()))
            self.assertEqual(next(m for m in sent() if m.get("method") == "thread/resume")["params"]["threadId"], thread)
            await until(lambda: any(m.get("method") == "turn/start" and "После перерыва" in json.dumps(m, ensure_ascii=False)
                                    for m in sent()))

    async def test_changes(self):
        # review 2026-11-11, block 5 (the view alone): under a task's outcome — "Changes: N files +a −b", counted from
        # git since the commit the folder stood at when the task began; the list — the task's own files first, what
        # else changed in the folder apart; one file line by line; nothing like keys is ever shown
        proj, base, conf, log = self.second_project()
        self.assertIn("changes", PW.CAPS)
        view = lambda: self.p.api_session(SID)                                      # noqa: E731
        self.assertIsNone((await view())["outcome"])                                # no outcome — nothing is counted
        self.assertEqual(self.p.changes_memo, {})
        rec = self.p.attn.finished(SID, PKEY, 60, "Добавил median.", "Добавил median.", waits=True, watched=True)
        (proj / "notes.txt").write_text("a\nb\nc\n")                               # the task's turn made it: not in git yet
        (proj / "other.py").write_text("y = 1\n")                                   # another session's, the same hours
        (proj / ".env").write_text("TOKEN=1\n")
        self.store.add_turn(SID, PKEY, rec["ts"] - 60, 60, [{"p": "notes.txt", "size": 6, "mt": rec["ts"]}], 1)
        # the line: the task's own two files — the one its Edit wrote and the one its turn made
        self.assertEqual((await view())["outcome"]["changes"], {"n": 2, "add": 5, "del": 2})
        # counted once for the outcome, not at every look of the screen
        with mock.patch.object(CH, "changed", side_effect=AssertionError("counted again")):
            self.assertEqual((await view())["outcome"]["changes"], {"n": 2, "add": 5, "del": 2})
        # the list
        with contextlib.redirect_stdout(io.StringIO()) as said:
            got = await self.p.api_changes(SID)
        self.assertEqual((got["project"], got["title"], got["git"], got["cut"]), ("proj", "Медиана", True, False))
        self.assertEqual((got["n"], got["add"], got["del"]), (2, 5, 2))
        self.assertEqual([(f["p"], f["st"], f["add"], f["del"], bool(f.get("new"))) for f in got["files"]],
                         [("notes.txt", "A", 3, 0, True), ("stats.py", "M", 2, 2, False)])
        self.assertEqual([(f["p"], f["lock"]) for f in got["more"]], [(".env", True), ("CLAUDE.md", False), ("other.py", False)])
        self.assertAlmostEqual(got["since"], time.time() - 3600, delta=5)
        self.assertIn("app: changes of %s — 2 of the task's files (+5 −2), 3 more in the folder" % SID[:8], said.getvalue())
        # one file line by line
        d = await self.p.api_diff(SID, "stats.py")
        self.assertEqual(d["rows"], [[2, 1, None, "def mean(xs):"], [2, 2, None, "    return sum(xs) / len(xs)"],
                                     [1, None, 1, "def median(xs):"], [1, None, 2, "    return sorted(xs)[len(xs) // 2]"]])
        self.assertEqual((d["p"], d["st"], d["cut"], d["full"], d["here"], d["project"]), ("stats.py", "M", False, False, True, "proj"))
        self.assertEqual((await self.p.api_diff(SID, "notes.txt"))["rows"], [[1, None, 1, "a"], [1, None, 2, "b"], [1, None, 3, "c"]])
        self.assertEqual((await self.p.api_diff(SID, "other.py"))["rows"], [[1, None, 1, "y = 1"]])        # the rest opens too
        # a file that didn't change (a finding's place): the app opens it as it is
        subprocess.run(["git", "-C", str(proj), "add", "CLAUDE.md"], check=True, capture_output=True)
        self.assertEqual((await self.p.api_diff(SID, "nope.py")), {"same": True, "project": "proj"})
        # like keys or settings — never, whatever is asked
        for bad in (".env", "../../etc/passwd.pem", ""):
            with self.assertRaises(ValueError):
                await self.p.api_diff(SID, bad)
        self.assertEqual((await self.p.api_diff(SID, "../" + proj.name + "/stats.py")), {"same": True, "project": "proj"})
        with self.assertRaises(ValueError):
            await self.p.api_diff("../x", "stats.py")
        # the next outcome is counted anew; a commit of the task's work changes nothing — it is still since the task began
        subprocess.run(["git", "-C", str(proj), "add", "-A"], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(proj), "commit", "-qm", "the task's own"], check=True, capture_output=True)
        rec = self.p.attn.finished(SID, PKEY, 60, "Готово.", "Готово.", waits=True, watched=True, now=time.time() + 1)
        self.assertEqual((await view())["outcome"]["changes"], {"n": 2, "add": 5, "del": 2})
        # a slow count doesn't hold the screen: it opens without the line, and hears when the line is there
        real, heard = CH.changed, []
        self.p.changed = lambda sid=None: heard.append(sid)

        def slow(*a):
            time.sleep(0.3)
            return real(*a)
        rec = self.p.attn.finished(SID, PKEY, 60, "Ещё.", "Ещё.", waits=True, watched=True, now=time.time() + 2)
        with mock.patch.object(CH, "changed", slow), mock.patch.object(CH, "WAIT", 0.05), \
                contextlib.redirect_stdout(io.StringIO()) as said:
            # … with the line as it was a turn ago meanwhile, when there was one
            self.assertEqual((await view())["outcome"]["changes"], {"n": 2, "add": 5, "del": 2})
            await until(lambda: not self.p.changes_tasks)
            self.assertEqual(heard, [])                                             # the same line: nothing to redraw
            self.p.changes_memo.clear()
            self.assertIsNone((await view())["outcome"]["changes"])
            await until(lambda: SID in heard)
        self.assertEqual((await view())["outcome"]["changes"], {"n": 2, "add": 5, "del": 2})
        self.assertIn("changes %s: counted in 0." % SID[:8], said.getvalue())
        # a task that changed nothing of its own has no line, whatever else changed in the folder
        self.store.db.execute("DELETE FROM turns")
        Path(TP).write_text(tline("user", "Что тут?", ago=3600) + "\n" + tline("assistant", "Вот что.", ago=200) + "\n")
        (proj / "other.py").write_text("y = 2\n")
        rec = self.p.attn.finished(SID, PKEY, 60, "Вот что.", "Вот что.", waits=True, watched=True, now=time.time() + 3)
        self.assertIsNone((await view())["outcome"]["changes"])
        got = await self.p.api_changes(SID)
        self.assertEqual((got["n"], got["files"], [f["p"] for f in got["more"]]), (0, [], [".env", "CLAUDE.md", "notes.txt", "other.py", "stats.py"]))
        # a folder that isn't in git: no line, and the screen says so
        plain = TMP / "plain-changes"
        plain.mkdir(exist_ok=True)
        self.store.set_topic(PKEY, str(plain), "proj", 77)
        rec = self.p.attn.finished(SID, PKEY, 60, "Вот.", "Вот.", waits=True, watched=True, now=time.time() + 4)
        self.assertIsNone((await view())["outcome"]["changes"])
        got = await self.p.api_changes(SID)
        self.assertEqual((got["git"], got["files"], got["more"]), (False, [], []))

    async def test_second_opinion_nested_repos(self):
        # one big project whose parts are repositories of their own (2026-10-31): the folder's own history doesn't
        # show their changes, so Codex gets each part's, found by the files the task's turns made or changed
        proj, base, conf, log = self.second_project()
        now = time.time()
        (proj / ".gitignore").write_text("builder/\n")
        inner = git_repo(proj / "builder", now - 7200, {"slice.py": "x = 1\n"})
        (proj / "builder" / "slice.py").write_text("x = 2\n")
        rec = self.p.attn.finished(SID, PKEY, 60, "Готово.", "Готово.", waits=True, watched=True)
        self.store.add_turn(SID, PKEY, rec["ts"] - 120, 60, [{"p": "stats.py", "size": 50, "mt": rec["ts"]}], 1)
        self.store.add_turn(SID, PKEY, rec["ts"] - 60, 60, [{"p": "builder/slice.py", "size": 6, "mt": rec["ts"]},
                                                           {"p": "stats.py", "size": 50, "mt": rec["ts"]}], 2)
        self.assertEqual(self.store.task_files(SID), ["stats.py", "builder/slice.py"])
        self.assertEqual(await self.p.api_second(SID, "allow"), {"ok": True})
        await until(lambda: (self.p.seconds.get(SID) or {}).get("st") == "done")
        sent = [json.loads(x) for x in log.read_text().splitlines()]
        told = next(m for m in sent if m.get("method") == "review/start")["params"]["target"]["instructions"]
        self.assertIn("`git diff %s -- .`" % base, told)                                # the folder's own, as before
        self.assertIn("- builder/ — since commit %s: `git -C builder diff %s -- .`" % (inner[:12], inner), told)

    async def test_pins(self):
        # pinned projects (stage Zh, Q98): on top of the app's lists, the newest pin first, the rest in their order;
        # a pin from the row or from the project's header, only of a project the computer knows; the journal counts
        # both, and how each slide on a row ended — silently for the app (runbook, the lesson of Q97)
        base = TMP / "claude-projects-pins"
        fs = TMP / "fs-pins"
        now = time.time()
        for pkey, name, at in ((PKEY, "proj", 50), ("-Users-x-other", "other", 10), ("-Users-x-third", "third", 100)):
            (base / pkey).mkdir(parents=True, exist_ok=True)
            (base / pkey / "a.jsonl").write_text("{}")
            os.utime(base / pkey / "a.jsonl", (now + at, now + at))
            (fs / name).mkdir(parents=True, exist_ok=True)
            self.store.set_topic(pkey, str(fs / name), name, None)
        SID2 = "22222222-3333-4444-5555-666666666666"
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "cwd": "/Users/x/proj", "status": "idle"},
                                                   {"sessionId": SID2, "cwd": "/Users/x/other", "status": "idle"}])
        old = pultd.CLAUDE_PROJECTS
        pultd.CLAUDE_PROJECTS = base
        try:
            async def order():
                return [(r["pkey"], bool(r["pinned"])) for r in (await self.p.api_projects())["projects"]]
            self.assertEqual(await order(), [(PKEY, False), ("-Users-x-other", False), ("-Users-x-third", False)])   # open first, then by recency
            with mock.patch.object(pult_api, "log") as lg:
                self.assertEqual(await self.p.api_pin("-Users-x-third", True, via="swipe"), {"pinned": True})
                self.assertEqual(await self.p.api_pin("-Users-x-other", True), {"pinned": True})
                for bad in ("-Users-x-nope", ["x"], ""):                   # nothing the computer knows
                    with self.assertRaises(ValueError):
                        await self.p.api_pin(bad, True)
                await self.p.api_swipe("open", 310, 92)
                await self.p.api_swipe("cancel", "x", -5)
                await self.p.api_swipe("nope", 10, 20)
            self.assertEqual([c.args[0] for c in lg.call_args_list], [
                "app: project pinned via the swipe", "app: project pinned via the button",
                "app: swipe on a project's row opened on its action (310 ms, 92 px)",
                "app: swipe on a project's row cancelled — the window took the finger (0 ms, 0 px)",
                "app: swipe on a project's row sprang back (10 ms, 20 px)"])
            # the newest pin first, then the rest in their order; the project's screen and Home's board know the pin
            self.assertEqual(await order(), [("-Users-x-other", True), ("-Users-x-third", True), (PKEY, False)])
            self.assertTrue((await self.p.api_project("-Users-x-third"))["pinned"])
            self.assertFalse((await self.p.api_project(PKEY))["pinned"])
            board = (await self.p.api_overview())["board"]
            self.assertEqual([(p["pkey"], p["pinned"]) for p in board], [("-Users-x-other", True), (PKEY, False)])
            self.assertEqual(await self.p.api_pin("-Users-x-other", False), {"pinned": False})
            self.assertEqual(await order(), [("-Users-x-third", True), (PKEY, False), ("-Users-x-other", False)])
            self.assertEqual(set(self.store.pins()), {"-Users-x-third"})
            # hidden (step 2, Q101): hiding unpins, a pin shows again; the hidden last — the app folds them; Home's board
            # keeps a hidden project with the flag (its running and waiting rows feed the top of Home); the slide's
            # journal names the row's kind; a task's tags for the sheet from its row (Q102)
            with mock.patch.object(pult_api, "log") as lg:
                self.assertEqual(await self.p.api_hide("-Users-x-third", True, via="swipe"), {"hidden": True})
                self.assertEqual(await self.p.api_hide(PKEY, True, via="button"), {"hidden": True})
                self.assertEqual(await self.p.api_pin(PKEY, True), {"pinned": True})
                with self.assertRaises(ValueError):
                    await self.p.api_hide("-Users-x-nope", True)
                await self.p.api_swipe("open", 300, 80, what="task")
                await self.p.api_swipe("back", 100, 10, what="nope")
                await self.p.api_swipe("cancel", 50, 5, what="card")
                # step 3: Claude's message copies on the slide — how the copy went
                await self.p.api_swipe("copied", 420, 84, what="msg")
                await self.p.api_swipe("plain", 380, 75, what="msg")
                await self.p.api_swipe("nocopy", 400, 72, what="msg")
                await self.p.api_swipe("copied", 310, 90, what="mine")          # the owner's own message (2026-10-30)
            self.assertEqual([c.args[0] for c in lg.call_args_list], [
                "app: project hidden via the swipe", "app: project hidden via the button", "app: project pinned via the button",
                "app: swipe on a task's row opened on its action (300 ms, 80 px)",
                "app: swipe on a project's row sprang back (100 ms, 10 px)",
                "app: swipe on a card cancelled — the window took the finger (50 ms, 5 px)",
                "app: swipe on Claude's message copied it with its formatting (420 ms, 84 px)",
                "app: swipe on Claude's message copied it as plain text only (380 ms, 75 px)",
                "app: swipe on Claude's message didn't copy it — the copy waits on its button (400 ms, 72 px)",
                "app: swipe on your message copied it with its formatting (310 ms, 90 px)"])
            rows = (await self.p.api_projects())["projects"]
            self.assertEqual([(r["pkey"], bool(r["pinned"]), bool(r["hidden"])) for r in rows],
                             [(PKEY, True, False), ("-Users-x-other", False, False), ("-Users-x-third", False, True)])
            self.assertEqual((set(self.store.pins()), set(self.store.hides())), ({PKEY}, {"-Users-x-third"}))
            self.assertTrue((await self.p.api_project("-Users-x-third"))["hidden"])
            self.assertFalse((await self.p.api_project(PKEY))["hidden"])
            await self.p.api_hide("-Users-x-other", True)
            board = (await self.p.api_overview())["board"]
            self.assertEqual([(p["pkey"], p["pinned"], p["hidden"]) for p in board], [(PKEY, True, False), ("-Users-x-other", False, True)])
            info = await self.p.api_taginfo(SID)
            self.assertEqual(sorted(info), ["tag_auto", "tags", "tagset"])
            self.assertTrue(info["tag_auto"])
            with self.assertRaises(ValueError):
                await self.p.api_taginfo("nope")
        finally:
            pultd.CLAUDE_PROJECTS = old

    async def test_voice_message(self):
        # a voice message in a project topic: downloaded, recognized, and on it goes as typed text would — with the
        # voice marker for Claude; nothing heard, no key, too big — one line back and nothing starts
        class FakeStt:
            def __init__(self):
                self.calls, self.text = [], "сделай деплой"

            async def transcribe(self, blob, kind, language=None, prompt=None):
                self.calls.append((blob, kind, language, prompt))
                return self.text
        self.p.stt = stt = FakeStt()
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        base = {"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_thread_id": 77, "is_topic_message": True}
        voice = {"voice": {"file_id": "AwAC", "duration": 4, "mime_type": "audio/ogg", "file_size": 44}}
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            await self.p.on_message(dict(base, message_id=21, text="/new"))     # bare /new: the next message starts a session
            await self.p.on_message(dict(base, message_id=22, **voice))
            drive.assert_called_once()
            body = drive.call_args.args[2]
        # what was heard is said back under the voice message, without sound (review 2026-11-11, T8)
        said = self.fake.of("sendMessage")[-1]
        self.assertEqual((said["text"], json.loads(said["reply_parameters"])["message_id"], said.get("disable_notification")),
                         ("🎤 Услышал: «сделай деплой»", 22, "true"))
        self.assertTrue(body.startswith("сделай деплой\n\n[Spoken message"), body)
        self.assertEqual(R.prompt_text(body), "🎤 сделай деплой")
        blob, kind, language, prompt = stt.calls[0]
        self.assertEqual((blob[:4], kind, language), (b"OggS", "audio/ogg", "ru"))
        self.assertIn("Claude Code", prompt)                    # a sentence in the language spoken, with the terms
        self.assertNotIn("proj", prompt)                        # folder names stay out
        self.store.put("stt_words", "Орион, Кубер")            # the owner's own words go last, all within Groq's limit
        self.assertTrue(self.p.stt_prompt().endswith("Ещё слова: Орион, Кубер."), self.p.stt_prompt())
        self.store.put("stt_words", "Орион " * 200)
        self.assertLessEqual(len(self.p.stt_prompt().encode()), STT.PROMPT_MAX)
        stt.text = "сделай деплой. Продолжение следует..."   # Whisper's phantom after a pause is cut off
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            await self.p.on_message(dict(base, message_id=26, text="/new"))
            await self.p.on_message(dict(base, message_id=27, **voice))
            self.assertTrue(drive.call_args.args[2].startswith("сделай деплой.\n\n[Spoken message"), drive.call_args.args[2])
        stt.text = "Продолжение следует..."                    # nothing but a phantom — "nothing heard", no turn
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            await self.p.on_message(dict(base, message_id=28, **voice))
            drive.assert_not_called()
        self.assertEqual(self.texts()[-1], I.T("stt.empty", "ru"))
        self.assertEqual(self.fake.of("getFile")[0]["file_id"], "AwAC")
        stt.text = ""
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            await self.p.on_message(dict(base, message_id=23, **voice))
            drive.assert_not_called()
        self.assertEqual(self.texts()[-1], I.T("stt.empty", "ru"))
        self.assertEqual(json.loads(self.fake.of("sendMessage")[-1]["reply_parameters"])["message_id"], 23)
        self.p.stt = None
        await self.p.on_message(dict(base, message_id=24, **voice))
        self.assertIn("Голосовой ввод выключен", self.texts()[-1])
        self.p.stt = stt
        await self.p.on_message(dict(base, message_id=25, voice=dict(voice["voice"], file_size=30 * 1024 * 1024)))
        self.assertIn("слишком большая", self.texts()[-1])
        self.assertEqual(len(self.fake.of("getFile")), 4)       # no key, too big — nothing was downloaded
        # Groq's own words in the reason are text, not Telegram's HTML: "<" broke the message (review 2026-10-27, М12)
        stt.transcribe = mock.AsyncMock(side_effect=STT.SttError("stt.e.groq", msg="<html> & so on"))
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            await self.p.on_message(dict(base, message_id=29, **voice))
            drive.assert_not_called()
        self.assertIn("Groq: &lt;html&gt; &amp; so on", self.texts()[-1])
        self.assertEqual(self.p.stt_why(STT.SttError("stt.e.groq", msg="<x>")), "Groq: <x>")   # the app shows text as text

    async def test_api_stt(self):
        # a recording from the app → words; nothing heard, junk, no key — an error in words
        import base64

        class FakeStt:
            async def transcribe(self, blob, kind, language=None, prompt=None):
                return "привет мир" if blob.startswith(b"\x1aE\xdf\xa3") else ""
        self.p.stt = FakeStt()
        webm = base64.b64encode(b"\x1aE\xdf\xa3" + b"\0" * 30).decode()
        self.assertEqual(await self.p.api_stt(webm, "audio/webm;codecs=opus"), {"text": "привет мир"})
        notes = {"secs": 7.4, "ready": 640, "voice": 0, "first": -31.6, "peak": -12.2}
        with mock.patch.object(pult_api, "log") as lg:
            self.assertEqual(await self.p.api_stt(webm, "audio/webm", notes=notes), {"text": "привет мир"})
        self.assertIn("0 KB, 7 s, sound 0.64 s after the tap, voice from +0.0 s, first second -32 dB, loudest -12 dB "
                      "→ 10 characters", lg.call_args.args[0])
        self.assertEqual(self.p.stt_notes({"secs": "x", "ready": -5, "voice": None, "peak": 99}), ", no voice heard")
        self.assertEqual((self.p.stt_notes(None), self.p.stt_notes("junk")), ("", ""))
        with self.assertRaises(ValueError) as cm:
            await self.p.api_stt(base64.b64encode(b"\0" * 30).decode(), "audio/webm")
        self.assertEqual(str(cm.exception), I.T("stt.empty", "ru"))
        # a piece of a longer recording (the app cuts at pauses, 2026-11-21): no words in it is "" — the others carry
        # them; its place in the recording goes to the log
        piece = {"secs": 12.4, "part": 2, "at": 85.3, "peak": -14}
        with mock.patch.object(pult_api, "log") as lg:
            self.assertEqual(await self.p.api_stt(base64.b64encode(b"\0" * 30).decode(), "audio/webm", notes=piece),
                             {"text": ""})
        self.assertIn("12 s, part 2 from 1:25, loudest -14 dB → no words", lg.call_args.args[0])
        with mock.patch.object(pult_api, "log") as lg:
            self.assertEqual(await self.p.api_stt(webm, "audio/webm", notes=piece), {"text": "привет мир"})
        self.assertIn("part 2 from 1:25", lg.call_args.args[0])
        self.assertEqual(self.p.stt_notes({"part": 1}), ", part 1")
        self.assertEqual(self.p.stt_notes({"part": 0, "at": -1}), "")
        with self.assertRaises(ValueError):
            await self.p.api_stt("%%%", "audio/webm")
        self.p.stt = None
        with self.assertRaises(ValueError) as cm:
            await self.p.api_stt(webm, "audio/webm")
        self.assertIn("pult stt", str(cm.exception))
        self.assertEqual(self.p.stt_state(), {"on": False, "lang": "ru", "words": ""})
        # the app shows the microphone only when there is a key: the flag rides with the projects (and the session)
        with mock.patch.object(self.p, "list_projects", lambda known: []):
            got = await self.p.api_projects()
            self.assertEqual({k: v for k, v in got.items() if k not in ("vendors", "vendor_all", "codex", "cc_models")},
                             {"projects": [], "stt": False, "create": True, "choice": {"model": None, "effort": None}})
            self.assertEqual([v["id"] for v in got["vendors"]], ["deepseek", "glm", "kimi", "local"])   # stage M, steps 2 and 6
            self.p.stt = FakeStt()
            self.assertTrue((await self.p.api_projects())["stt"])

    async def test_api_stt_words(self):
        # the owner's own words: squeezed, trimmed, capped; "" clears; Settings show them
        self.assertEqual(await self.p.api_stt_words("  Орион,\n  Кубер ,, Claude  Code;"), {"words": "Орион, Кубер, Claude Code"})
        self.assertEqual(self.p.stt_state()["words"], "Орион, Кубер, Claude Code")
        long = (await self.p.api_stt_words("слово " * 100))["words"]
        self.assertTrue(len(long) <= pult_api.STT_WORDS_MAX and long.endswith(" слово"), long[-12:])
        self.assertEqual(await self.p.api_stt_words(""), {"words": ""})
        self.assertEqual((await self.p.api_settings())["stt"]["words"], "")

    async def test_api_stt_key(self):
        # the key from the app's settings: checked with Groq, written to the settings file (600), in force at once;
        # "" removes it; a key written by `pult stt` while the daemon runs is noticed by the file's time
        env = Path(os.environ["PULT_ENV"])
        env.write_text("PULT_BOT_TOKEN=T\n")
        good = "gsk_" + "a" * 40
        with mock.patch.object(STT.Stt, "check", mock.AsyncMock()) as check, \
                mock.patch.object(STT.Stt, "aclose", mock.AsyncMock()) as closed:
            self.assertEqual(await self.p.api_stt_key(good), {"on": True})
        check.assert_awaited_once()
        closed.assert_awaited_once()                                   # the client made only to check the key (М11)
        self.assertIn("PULT_STT_KEY=" + good, env.read_text())
        self.assertIn("PULT_BOT_TOKEN=T", env.read_text())
        if os.name != "nt":                                           # Windows: the user's own folder keeps it private
            self.assertEqual(env.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.p.stt.key, good)
        with mock.patch.object(STT.Stt, "check", mock.AsyncMock(side_effect=STT.SttError("stt.e.key"))):
            with self.assertRaises(ValueError) as cm:
                await self.p.api_stt_key("gsk_" + "b" * 40)
        self.assertEqual(str(cm.exception), I.T("stt.e.key", "ru"))
        self.assertIn("PULT_STT_KEY=" + good, env.read_text())          # the old key stays
        with self.assertRaises(ValueError):
            await self.p.api_stt_key("short")
        self.assertEqual(await self.p.api_stt_key(""), {"on": False})
        self.assertNotIn("PULT_STT_KEY", env.read_text())
        self.assertIsNone(self.p.stt)
        env.write_text("PULT_BOT_TOKEN=T\nPULT_STT_KEY=gsk_%s\nPULT_STT_LANG=auto\n" % ("c" * 40))
        os.utime(env, (time.time() + 5, time.time() + 5))               # the time surely differs
        old = STT.Stt("gsk_" + "d" * 40)
        self.p.stt = old
        with mock.patch.object(old, "aclose", mock.AsyncMock()) as closed, mock.patch.object(pultd, "STT_DROP", 0):
            self.assertEqual(self.p.stt_state(), {"on": True, "lang": "auto", "words": ""})
            for _ in range(3):
                await asyncio.sleep(0)
        closed.assert_awaited_once()                                   # the one it replaced, a while later (М11)
        self.assertEqual((self.p.stt.key, self.p.stt.model), ("gsk_" + "c" * 40, STT.MODEL))
        env.write_text("PULT_BOT_TOKEN=T\nPULT_STT_KEY=gsk_%s\nPULT_STT_MODEL=whisper-large-v3-turbo\n" % ("c" * 40))
        os.utime(env, (time.time() + 10, time.time() + 10))
        self.p.stt_state()                                              # the model back to turbo — by the same file
        self.assertEqual(self.p.stt.model, "whisper-large-v3-turbo")
        env.unlink()
        self.p.stt_state()                                              # gone again — off, no error
        self.assertIsNone(self.p.stt)

    async def test_inbox(self):
        # the app may fetch pictures from Pult's inbox only: a real image by its month/name, nothing outside
        import base64
        d = TMP / "inbox" / "2026-10"
        d.mkdir(parents=True, exist_ok=True)
        (d / "app-1.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 8)
        (d / "note.txt").write_text("secret")
        got = await self.p.api_inbox("2026-10/app-1.png")
        self.assertEqual((got["kind"], base64.b64decode(got["data"])[:4]), ("png", b"\x89PNG"))
        for bad in ("2026-10/note.txt", "../env", "2026-10/../../env", "/etc/passwd", ""):
            with self.assertRaises(ValueError, msg=bad):
                await self.p.api_inbox(bad)

    async def test_app_uploads(self):
        # a screenshot from the app: saved like a Telegram attachment, Claude gets the path; anything that isn't a
        # picture is dropped; a picture alone is a message; nothing usable — an empty message
        import base64
        from types import SimpleNamespace
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        self.p.live_of(SID, PKEY).transcript = TP
        q = asyncio.Queue()
        dr = self.p.driven[SID] = SimpleNamespace(q=q, busy=False, queued=None, asking=False, bg=set(), client=None,
                                                  task=SimpleNamespace(cancel=lambda: None))
        dr.say = types.MethodType(pultd.Driven.say, dr)
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 20).decode()
        bad = base64.b64encode(b"#!/bin/sh\nrm -rf /\n").decode()
        res = await self.p.api_send(SID, "Look", files=[{"name": "a.png", "data": png}, {"name": "x.sh", "data": bad}, {"data": "%%%"}])
        self.assertEqual((res["ok"], res["how"], self.p.outbox[SID][-1]["id"]), (True, "session", res["out"]))
        text, _ = q.get_nowait()
        self.assertTrue(text.startswith("Look\n\n[Attachment from the Pult app: "), text)
        path = re.search(r"\[Attachment from the Pult app: ([^\]]+)\]", text).group(1)
        self.assertTrue(path.startswith(str(TMP / "inbox")) and path.endswith(".png"), path)
        # what couldn't be taken is said in the message itself — Claude and the owner both see it (review 2026-10-27, A4)
        self.assertIn("[Pult: 2 attachment(s) from the app couldn't be taken", text)
        self.assertEqual(Path(path).read_bytes()[:4], b"\x89PNG")
        self.assertEqual(text.count("[Attachment"), 1)
        with self.assertRaises(ValueError):
            await self.p.api_send(SID, "", files=[{"data": bad}])
        await self.p.api_send(SID, "", files=[{"data": png}])
        self.assertTrue(q.get_nowait()[0].startswith("Have a look at the attachment."))
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            self.store.set_topic(PKEY, str(TMP), "proj", 77)
            await self.p.api_new(PKEY, "Fix this", files=[{"data": png}])
            self.assertIn("[Attachment from the Pult app: ", drive.call_args.args[2])

    async def test_new_and_stop_from_menu(self):
        # a tap in the command menu sends a bare /new or /stop: /new — the next text in the topic starts a new session;
        # /stop — the topic's current session from Telegram, no reply needed
        from types import SimpleNamespace
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        base = {"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_thread_id": 77, "is_topic_message": True}
        with mock.patch.object(self.p, "drive", mock.AsyncMock()) as drive:
            await self.p.on_message(dict(base, message_id=1, text="/new"))
            self.assertIn("Напиши задачу", self.texts()[-1])
            drive.assert_not_called()
            await self.p.on_message(dict(base, message_id=2, text="Собери отчёт"))
            drive.assert_called_once()
            self.assertEqual(drive.call_args.args[2:4], ("Собери отчёт", 2))      # a new session, no "which session?"
            self.assertFalse(self.fake.buttons("t:"))
            self.assertEqual(self.p.new_next, set())
            await self.p.on_message({"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_id": 3, "text": "/new"})
            self.assertIn("спрошу, в каком проекте", self.texts()[-1])            # General: no project to start in
        await self.p.on_message(dict(base, message_id=4, text="/stop"))
        self.assertIn("Прерывать нечего", self.texts()[-1])
        stopped = []
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        dr = self.p.driven[SID] = SimpleNamespace(
            busy=True, asking=False, queued=None, sid=SID, d=self.p, bg=set(), q=asyncio.Queue(), task=SimpleNamespace(cancel=lambda: None),
            client=SimpleNamespace(interrupt=mock.AsyncMock(side_effect=lambda: stopped.append(1))))
        dr.say, dr.stop = types.MethodType(pultd.Driven.say, dr), types.MethodType(pultd.Driven.stop, dr)
        dr.interrupt = types.MethodType(pultd.Driven.interrupt, dr)
        self.p.set_focus(PKEY, SID)
        await self.p.on_message(dict(base, message_id=5, text="/stop"))
        self.assertEqual(stopped, [1])
        self.assertEqual(self.fake.of("setMessageReaction")[-1]["message_id"], "5")
        # a reply to one's own message continues the same session; an idle session from Telegram reacts 👀 at once
        self.p.driven[SID].busy = False
        await self.p.on_message(dict(base, message_id=6, text="ещё раз"))
        self.assertEqual(self.store.msg(6)["sid"], SID)
        self.assertIn('"👀"', self.fake.of("setMessageReaction")[-1]["reaction"])
        await self.p.on_message(dict(base, message_id=7, text="и ещё", reply_to_message={"message_id": 6}))
        self.assertEqual(self.p.driven[SID].q.qsize(), 2)

    async def test_vehi(self):
        old = pultd.VEHI
        pultd.VEHI = (0.3, 0.5)          # the second milestone well inside the 0.8 s that says none came after 🔕
        try:
            await run_hook(ev("UserPromptSubmit", prompt="Долгая задача"))
            await until(lambda: any("работает уже" in t for t in self.texts()))
            vehi = next(d for d in self.fake.of("sendMessage") if "работает уже" in d["text"])
            self.assertEqual(vehi["disable_notification"], "false")        # the owner is away — with sound
            self.assertIn("reply_parameters", vehi)                        # as a reply to the turn message
            tok = self.fake.buttons("m:")[0]
            await self.p.on_callback({"id": "v", "from": {"id": OWNER}, "data": tok,
                                      "message": {"message_id": 1, "text": vehi["text"]}})
            self.assertTrue(self.p.live[SID].turn.muted)
            await until(lambda: any("🔕" in t for t in self.texts("editMessageText")))
            await asyncio.sleep(0.8)
            self.assertEqual(len([t for t in self.texts() if "работает уже" in t]), 1)   # no more milestones after 🔕
        finally:
            pultd.VEHI = old
            await run_hook(ev("Stop", last_assistant_message="ок"))

    async def test_handover_to_mac(self):
        # a session from Telegram was opened in VS Code — Pult closes its own idle process
        from types import SimpleNamespace
        cancelled = []
        self.p.driven[SID] = SimpleNamespace(running=False, bg=set(), task=SimpleNamespace(cancel=lambda: cancelled.append(1)))
        await run_hook(ev("SessionStart", source="resume"))
        await until(lambda: cancelled == [1])           # the hook leaves without waiting for the daemon (Т8)
        self.assertFalse(self.p.live[SID].driven)
        # a background task lived in Pult's process and was closed with it; the owner is told which one
        self.p.live[SID].bg = [{"id": "b1", "description": "Сборка"}]
        self.p.driven[SID] = SimpleNamespace(running=False, bg={"b1"}, task=SimpleNamespace(cancel=lambda: cancelled.append(2)))
        await run_hook(ev("UserPromptSubmit", prompt="на Маке"))
        await until(lambda: cancelled == [1, 2])
        await until(lambda: any("фоновые задачи остановлены" in t and "«Сборка»" in t for t in self.texts()))
        self.assertEqual(self.p.live[SID].bg, [])

    async def test_helpers_mid_turn(self):
        # Q128: a helper and a command Claude starts in the background are listed at once, by their PostToolUse — not
        # only after the turn; a helper's own steps (agent_id) are the helper's, not a turn; the sheet tells what each
        # helper does, from its own record (tests/probe_helpers.py, Claude Code 2.1.300 and 2.1.317)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Найди все цвета в графиках") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Найди все цвета в графиках"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        lv = self.p.live[SID]
        await run_hook(ev("PostToolUse", tool_name="Agent",
                          tool_input={"description": "Цвета графиков", "subagent_type": "Explore", "prompt": "…",
                                      "run_in_background": True},
                          tool_response={"isAsync": True, "status": "async_launched", "agentId": "a1b2c3",
                                         "description": "Цвета графиков", "resolvedModel": "claude-haiku-5-5"}))
        await run_hook(ev("PostToolUse", tool_name="Bash",
                          tool_input={"command": "npm run build", "description": "Сборка", "run_in_background": True},
                          tool_response={"stdout": "", "stderr": "", "interrupted": False, "backgroundTaskId": "bq1"}))
        await until(lambda: len(lv.bg) == 2)
        self.assertEqual([(b["id"], b["type"], b.get("agent_type"), b.get("model")) for b in lv.bg],
                         [("a1b2c3", "subagent", "Explore", "claude-haiku-5-5"), ("bq1", "shell", None, None)])
        item = self.p.live_item(lv)
        self.assertEqual((item["state"], item["bg"], item["bgk"]), ("work", ["Цвета графиков", "Сборка"], ["subagent", "shell"]))
        # the helper's own record: its model, steps, the latest one, the tokens of its last request
        rec = Path(TP).with_suffix("") / "subagents" / "agent-a1b2c3.jsonl"
        rec.parent.mkdir(parents=True, exist_ok=True)

        def step(name, inp, tokens):
            return json.dumps({"type": "assistant", "timestamp": "2026-11-03T18:55:01.175Z", "message": {
                "model": "claude-haiku-5-5", "role": "assistant", "usage": {"input_tokens": 3, "output_tokens": 97,
                                                                            "cache_read_input_tokens": tokens - 100},
                "content": [{"type": "tool_use", "id": "t" + name, "name": name, "input": inp}]}}) + "\n"
        rec.write_text(tline("user", "Цвета графиков") + "\n" + step("Grep", {"pattern": "#[0-9a-f]{6}"}, 9000) +
                       step("Read", {"file_path": "/Users/x/proj/charts/line.js"}, 12000))
        self.p._procs = (time.monotonic() + 1e6, (fprocs(), {"cores": 8, "cpu": 40.0, "mem_total": 16 << 30,
                                                            "mem_used": 8 << 30, "load": 3.0}))
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "pid": 100, "cwd": "/Users/x/proj"}])
        d = await self.p.api_load(sid=SID)
        h = d["tasks"][0]
        self.assertEqual((h["agent"], h["model"], h["steps"], h["now"], h["tokens"], h["remote"]),
                         ("Explore", "claude-haiku-5-5", 2, "📖 charts/line.js", 12000, True))
        # read on from where it stopped; a line cut in the middle waits for its end
        last = step("Glob", {"pattern": "charts/*.js"}, 15000)
        with rec.open("a") as f:
            f.write(last[:40])
        self.assertEqual((await self.p.api_load(sid=SID))["tasks"][0]["steps"], 2)
        with rec.open("a") as f:
            f.write(last[40:])
        h = (await self.p.api_load(sid=SID))["tasks"][0]
        self.assertEqual((h["steps"], h["now"], h["tokens"]), (3, "🔎 charts/*.js", 15000))
        # the turn ends, the two still running: Claude Code's list, with what Pult learned at the start kept
        await run_hook(ev("Stop", last_assistant_message="Запустил помощника и сборку", background_tasks=[
            {"id": "a1b2c3", "type": "subagent", "status": "running", "description": "Цвета графиков", "agent_type": "Explore"},
            {"id": "bq1", "type": "shell", "status": "running", "description": "Сборка", "command": "npm run build"}]))
        await until(lambda: lv.turn is None)
        self.assertEqual(lv.bg[0].get("model"), "claude-haiku-5-5")
        # the helper works on: its steps are its own — no turn starts, the session stays "in the background"
        await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/Users/x/proj/charts/bar.js"},
                          agent_id="a1b2c3", agent_type="Explore"))
        await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/Users/x/proj/charts/pie.js"},
                          agent_id="a1b2c3", agent_type="Explore"))
        await asyncio.sleep(0.3)
        self.assertIsNone(lv.turn)
        self.assertEqual(self.p.live_item(lv)["state"], "idle")
        self.assertEqual([r["state"] for r in (await self.p.api_overview())["board"][0]["rows"]], ["bg"])
        # a helper Pult didn't list (started before a restart): found by its steps, its description from its record
        meta = rec.parent / "agent-z9y8x7.meta.json"
        meta.write_text(json.dumps({"agentType": "general-purpose", "description": "Контраст тёмной темы"}))
        await run_hook(ev("PostToolUse", tool_name="Grep", tool_input={"pattern": "--color-"},
                          agent_id="z9y8x7", agent_type="general-purpose"))
        await until(lambda: len(lv.bg) == 3)
        self.assertEqual((lv.bg[2]["id"], lv.bg[2]["description"], lv.bg[2]["agent_type"]),
                         ("z9y8x7", "Контраст тёмной темы", "general-purpose"))
        self.assertIsNone(lv.turn)
        # the first helper ends: Claude Code starts a turn with its note — it leaves the list
        await run_hook(ev("UserPromptSubmit", prompt="<task-notification>\n<task-id>a1b2c3</task-id>\n<tool-use-id>"
                                                     "toolu_1</tool-use-id>\n<status>completed</status>\n<summary>Agent "
                                                     "\"Цвета графиков\" completed</summary>\n</task-notification>"))
        await until(lambda: lv.turn is not None)
        self.assertEqual([b["id"] for b in lv.bg], ["bq1", "z9y8x7"])

    async def test_helper_step_is_no_turn(self):
        # a background helper works on after the turn: its steps come to the hook marked with agent_id. They used to
        # start a turn — "working" for as long as the helper worked, the task's clock running (Q118 says it stands)
        await run_hook(ev("UserPromptSubmit", prompt="Позови ревьюера"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        await run_hook(ev("Stop", last_assistant_message="Ревьюер смотрит", background_tasks=[
            {"id": "a9", "type": "subagent", "status": "running", "description": "Ревью правки", "agent_type": "general-purpose"}]))
        await until(lambda: self.p.live[SID].turn is None)
        await run_hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "git diff"}, agent_id="a9",
                          agent_type="general-purpose"))
        await asyncio.sleep(0.3)
        self.assertIsNone(self.p.live[SID].turn)
        self.assertEqual([b["id"] for b in self.p.live[SID].bg], ["a9"])

    async def test_background_tasks(self):
        # turn over, its background command still running → a line in the result; once it ends, Claude starts a turn
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Собери проект в фоне") + "\n")   # nothing from before: the clock is Pult's own
        await run_hook(ev("UserPromptSubmit", prompt="Собери проект в фоне"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        t1 = self.p.live[SID].turn
        t1.started -= 120                                           # Claude worked 2 min, then left the build running
        await run_hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "make", "run_in_background": True}))
        await run_hook(ev("Stop", last_assistant_message="Запустил сборку",
                          background_tasks=[{"id": "b7", "type": "shell", "status": "running",
                                             "description": "Сборка проекта", "command": "make"}]))
        await until(lambda: any(t.startswith("✅") for t in self.texts()))
        res = next(t for t in self.texts() if t.startswith("✅"))
        self.assertIn("\n⚙️ В фоне ещё идёт: «Сборка проекта»\n", res)
        ov = await self.p.api_overview()
        self.assertEqual([s["bg"] for s in ov["live"]], [["Сборка проекта"]])  # in "Running" — with the background task
        self.assertEqual(ov["live"][0]["bg_since"], self.p.live[SID].bg_seen["b7"])  # "background 3 min" counts from here
        n = len(self.texts())
        note = ("<task-notification>\n<task-id>b7</task-id>\n<tool-use-id>toolu_1</tool-use-id>\n<output-file>/tmp/x"
                "</output-file>\n<status>completed</status>\n<summary>Background command \"Сборка проекта\" completed "
                "(exit code 0)</summary>\n</task-notification>")
        await run_hook(ev("UserPromptSubmit", prompt=note))
        await until(lambda: len(self.texts()) > n)
        turn = self.texts()[n]
        self.assertIn("<i>⚙️ Закончилась фоновая задача «Сборка проекта»</i>", turn)
        self.assertNotIn("Ты:", turn)
        self.assertNotIn("task-notification", "".join(self.sent()))
        self.assertEqual(self.p.live[SID].bg, [])
        self.assertEqual(self.p.live_item(self.p.live[SID])["note"], "⚙️ Закончилась фоновая задача «Сборка проекта»")
        # Claude's own turn goes on with the task's clock: "working N" is the 2 min before and this turn so far — not
        # this turn from zero, and not the build's time in between (2026-10-30: the clock counts Claude's work only)
        self.assertGreater(self.p.live[SID].turn.started, t1.started)
        work = t1.work() + self.p.live[SID].turn.work()
        self.assertAlmostEqual(self.p.live_item(self.p.live[SID])["run"], time.time() - work, delta=2)
        ov = await self.p.api_overview()
        self.assertEqual([r["state"] for r in ov["board"][0]["rows"]], ["work"])
        self.assertAlmostEqual(ov["board"][0]["rows"][0]["since"], time.time() - work, delta=2)
        await run_hook(ev("Stop", last_assistant_message="Сборка прошла", background_tasks=[]))
        await until(lambda: any(t.startswith("✅") and "Сборка прошла" in t for t in self.texts()))
        self.assertNotIn("В фоне", self.texts()[-1])
        self.assertNotIn("task-notification", self.p.live[SID].title or "")
        # a subagent hands its report back itself: also Claude's own turn, not "You: Another Claude session…"
        await run_hook(ev("UserPromptSubmit", prompt="Позови ревьюера"))
        # the hook may be done before the daemon has read it (Windows, over TCP): wait for the turn it starts
        await until(lambda: self.p.live[SID].turn and self.p.live[SID].turn.prompt == "Позови ревьюера")
        before = self.p.store.work_of(SID)[0]                       # the turns so far: the owner's next prompt goes on
        self.assertAlmostEqual(before, 120, delta=5)
        self.assertAlmostEqual(self.p.work_total(SID), before + self.p.live[SID].turn.work(), delta=1)
        await run_hook(ev("Stop", last_assistant_message="Ревьюер смотрит", background_tasks=[
            {"id": "a9", "type": "subagent", "status": "running", "description": "Ревью правки"}]))
        await until(lambda: any(t.startswith("✅") and "Ревьюер смотрит" in t for t in self.texts()))
        n = len(self.texts())
        await run_hook(ev("UserPromptSubmit", prompt='Another Claude session sent a message: <agent-message from="a9">\n'
                                                     "[Subagent hand-back] The text below is the final report"))
        await until(lambda: len(self.texts()) > n)
        self.assertIn("<i>⚙️ Закончилась фоновая задача «Ревью правки»</i>", self.texts()[n])
        self.assertNotIn("agent-message", "".join(self.sent()))
        self.assertEqual(self.p.live[SID].bg, [])
        self.assertGreater(self.p.work_total(SID), before)                 # one clock for the whole task

    async def test_page_watch_is_not_background(self):
        # Claude published a page (the Artifact tool): Claude Code keeps a watch on it while its process lives, and the
        # Stop hook lists it among background_tasks as a monitor. It is no work: no "in the background" line in the
        # result, the session isn't in "Running now"; a monitor Claude started itself stays (2026-11-08: a session from
        # the app sat "in the background" 13 h after its turn)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай отчёт страницей") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт страницей"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        watch = [{"id": "w1", "type": "monitor", "status": "running",
                  "description": "live updates for artifact Xq7Lm2Pw9Rt4Vb8Nc3Kd5h (comments)"},
                 {"id": "w2", "type": "monitor", "status": "running",
                  "description": "presence on artifact https://claude.ai/artifact/Xq7Lm2Pw9Rt4Vb8Nc3Kd5h"}]
        await run_hook(ev("Stop", last_assistant_message="Отчёт готов.", background_tasks=watch))
        await until(lambda: any(t.startswith("✅") for t in self.texts()))
        self.assertNotIn("В фоне", next(t for t in self.texts() if t.startswith("✅")))
        self.assertEqual(self.p.live[SID].bg, [])
        ov = await self.p.api_overview()
        self.assertNotIn(SID, [s["sid"] for s in ov["live"]])
        self.assertNotIn("bg", [r["state"] for b in ov["board"] for r in b["rows"]])
        await run_hook(ev("UserPromptSubmit", prompt="Следи за журналом сборки"))
        await until(lambda: self.p.live[SID].turn)
        await run_hook(ev("Stop", last_assistant_message="Слежу.", background_tasks=watch + [
            {"id": "m1", "type": "monitor", "status": "running", "description": "Ошибки в журнале сборки"}]))
        await until(lambda: [b["id"] for b in self.p.live[SID].bg] == ["m1"])

    async def test_background_task_ends_mid_turn(self):
        # a background task that ends while a turn runs: its note comes absorbed into that turn — its prompt_id — at the
        # turn's next step (tests/probe_bgmid.py, 2.1.300); it stayed in the session's list till the turn's end (2026-10-28)
        await run_hook(ev("UserPromptSubmit", prompt="Собери проект в фоне", prompt_id="p1"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        await run_hook(ev("Stop", last_assistant_message="Запустил сборку", prompt_id="p1", background_tasks=[
            {"id": "b7", "type": "shell", "status": "running", "description": "Сборка проекта"}]))
        await until(lambda: self.p.live[SID].turn is None and self.p.live[SID].bg)
        await run_hook(ev("UserPromptSubmit", prompt="Пока собирается, поправь README", prompt_id="p2"))
        await until(lambda: self.p.live[SID].turn)
        t = self.p.live[SID].turn
        note = ("<task-notification>\n<task-id>b7</task-id>\n<status>completed</status>\n<summary>Background command "
                "\"Сборка проекта\" completed (exit code 0)</summary>\n</task-notification>")
        await run_hook(ev("UserPromptSubmit", prompt=note, prompt_id="p2"))
        await until(lambda: self.p.live[SID].bg == [])
        self.assertIs(self.p.live[SID].turn, t)                         # the owner's turn goes on
        ov = await self.p.api_overview()
        self.assertEqual([s["bg"] for s in ov["live"]], [[]])
        self.assertEqual(self.p.busy_report(), [])                      # a tab's session: nothing of Pult's own runs

    async def test_absorbed_prompt(self):
        # a message absorbed into the running turn (another session's SendMessage, the owner's mid-turn message) comes
        # with a UserPromptSubmit of its own, but with the turn's prompt_id (probe_midturn.py, 2.1.300 and 2.1.301):
        # the turn goes on and "working N" keeps counting — 2026-10-24 it showed "working 28 s" 19 min into a turn
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай большую работу") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Сделай большую работу", prompt_id="p1"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        t0 = self.p.live[SID].turn
        t0.started -= 600                                           # 10 min into the turn
        await run_hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "make"}, prompt_id="p1"))
        await until(lambda: t0.n == 1)
        self.p.expect[SID] = 7                                      # a mid-turn message from Telegram (Driven.say)
        seen = []
        changed, self.p.changed = self.p.changed, lambda sid=None: (seen.append(sid), changed(sid))
        await run_hook(ev("UserPromptSubmit", prompt='<cross-session-message from="uds:/tmp/cc-socks/1.sock" '
                                                     'from-name="сосед">\nкоммить первым\n</cross-session-message>',
                          prompt_id="p1"))
        await until(lambda: t0.reply_to == 7)                       # its result answers the latest message
        self.assertIn(SID, seen)                                    # the app re-reads the session at once, not a step later
        self.p.changed = changed
        self.p.expect.pop(SID)
        await run_hook(ev("UserPromptSubmit", prompt="и ещё одно", prompt_id="p1"))
        await run_hook(ev("PostToolUse", tool_name="Bash", tool_input={"command": "make test"}, prompt_id="p1"))
        await until(lambda: t0.n == 2)
        self.assertIs(self.p.live[SID].turn, t0)
        self.assertIsNone(t0.done)
        self.assertEqual(t0.prompt, "Сделай большую работу")
        ov = await self.p.api_overview()
        self.assertEqual([r["state"] for r in ov["board"][0]["rows"]], ["work"])
        self.assertAlmostEqual(ov["board"][0]["rows"][0]["since"], t0.started, delta=2)   # 10 min, not from zero
        await run_hook(ev("Stop", last_assistant_message="Готово", prompt_id="p1", background_tasks=[]))
        await until(lambda: t0.done)
        self.assertEqual(t0.done[0], "✔️")                         # one turn, one result — none closed as "⏹"
        # the next prompt is a turn of its own: a new prompt_id — the task's clock goes on from the 10 min
        await run_hook(ev("UserPromptSubmit", prompt="Теперь другое", prompt_id="p2"))
        await until(lambda: self.p.live[SID].turn and self.p.live[SID].turn.prompt == "Теперь другое")
        self.assertIsNot(self.p.live[SID].turn, t0)
        self.assertAlmostEqual(self.p.work_total(SID), t0.work() + self.p.live[SID].turn.work(), delta=1)
        self.assertGreaterEqual(self.p.work_total(SID), 600)
        # Claude Code without prompt_id: as before, every prompt starts a turn
        t2 = self.p.live[SID].turn
        await run_hook(ev("UserPromptSubmit", prompt="без id"))
        await until(lambda: self.p.live[SID].turn is not t2)
        self.assertEqual(t2.done[0], "⏹")

    async def test_outbox(self):
        # ticks (Q56): a message on its way is "sent" until its own UserPromptSubmit — absorbed mid-turn (one per message,
        # in the order sent: probe_midturn.py two) or a turn of its own — makes it "read"; the app gets each as the
        # transcript will show it; a Telegram message marked ✍ (the session was busy) gets 👀 once Claude reads it
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Большая работа") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Большая работа", prompt_id="p1"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        pic = "/x/proj/inbox/2026-10-24/plan.png"
        one = "и ещё вот это\n\n[Attachment from the Pult app: %s]" % pic
        a = self.p.out_add(SID, one, tg=55, react="✍")
        b = self.p.out_add(SID, "и второе")
        out = (await self.p.api_session(SID))["out"]
        self.assertEqual([(o["id"], o["st"], o["text"]) for o in out], [(a, "sent", "и ещё вот это"), (b, "sent", "и второе")])
        self.assertEqual(out[0]["att"], pultd.PW.user_item(one, None)["att"])      # as the transcript will show it
        self.assertIsInstance(out[0]["ts"], float)
        await run_hook(ev("UserPromptSubmit", prompt=one, prompt_id="p1"))
        await until(lambda: self.p.outbox[SID][0]["st"] == "read")
        await until(lambda: self.fake.of("setMessageReaction"))
        r = self.fake.of("setMessageReaction")[-1]
        self.assertEqual((str(r["message_id"]), '"👀"' in str(r["reaction"])), ("55", True))
        self.assertEqual(self.p.outbox[SID][1]["st"], "sent")
        await run_hook(ev("UserPromptSubmit", prompt="и второе", prompt_id="p1"))
        await until(lambda: self.p.outbox[SID][1]["st"] == "read")
        self.assertEqual(len(self.fake.of("setMessageReaction")), 1)          # no ✍ on it: nothing to change
        # a message that starts a turn of its own is read at once; words nobody sent from here touch nothing
        await run_hook(ev("Stop", last_assistant_message="Готово", prompt_id="p1", background_tasks=[]))
        c = self.p.out_add(SID, "Теперь другое")
        await run_hook(ev("UserPromptSubmit", prompt="Набрано на Маке", prompt_id="p2"))
        await until(lambda: self.p.live[SID].turn and self.p.live[SID].turn.prompt == "Набрано на Маке")
        self.assertEqual(self.p.outbox[SID][-1]["st"], "sent")
        await run_hook(ev("Stop", last_assistant_message="Ок", prompt_id="p2", background_tasks=[]))
        await run_hook(ev("UserPromptSubmit", prompt="Теперь другое", prompt_id="p3"))
        await until(lambda: self.p.outbox[SID][-1]["st"] == "read")
        # the session ends before a message is read: it is gone; a read one stays read
        d = self.p.out_add(SID, "не успел")
        await run_hook(ev("SessionEnd", reason="other"))
        await until(lambda: self.p.outbox[SID][-1]["st"] == "gone")
        self.assertEqual([o["st"] for o in self.p.outbox[SID]], ["read", "read", "read", "gone"])
        self.assertEqual([o["id"] for o in self.p.out_view(SID)], [a, b, c, d])
        # read ones leave the view after OUT_READ, gone ones after OUT_GONE
        for o in self.p.outbox[SID]:
            o["at"] -= pultd.OUT_READ + 1
        self.assertEqual([o["id"] for o in self.p.out_view(SID)], [d])

    async def test_whose_move(self):
        # stage V: a turn typed here ends while the owner is away → "Your move" with the result's first sentence;
        # only the owner puts it away — "Got it" or an answer: opening the session doesn't, being at the computer when
        # it ended doesn't (no call about it, though), nor does the model's "only a report" (2026-10-30: a task that
        # went to the done list by itself got forgotten); a background task — Claude's move; an API error — a failure
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай отчёт") + "\n" + tline("assistant", "Отчёт готов.") + "\n")
        await run_hook(ev("SessionStart", source="startup"))
        await run_hook(ev("UserPromptSubmit", prompt="Сделай отчёт"))
        await run_hook(ev("Stop", last_assistant_message="**Отчёт готов.** Какой формат дальше — PDF или таблица?"))
        await until(lambda: SID in self.p.attn.rec)
        ov = await self.p.api_overview()
        self.assertEqual([(r["sid"], r["state"], r["line"]) for r in ov["mine"]], [(SID, "you", "Отчёт готов.")])
        proj = ov["board"][0]
        self.assertEqual((proj["name"], proj["mine"], proj["rows"], proj["turns"]), ("proj", 1, [], 1))
        await self.p.api_session(SID)                                                # opened in the app: still waits
        self.assertEqual([(r["sid"], r["state"]) for r in (await self.p.api_overview())["mine"]], [(SID, "you")])
        await self.p.api_seen(SID)                                                   # "Got it": put away
        ov = await self.p.api_overview()
        self.assertEqual(ov["mine"], [])
        self.assertEqual([(r["state"], r["line"]) for r in ov["board"][0]["rows"]], [("idle", "Отчёт готов.")])
        # "Bring back", a moment later (review 2026-11-11, UX9: one tap in a card's corner put a task away for good):
        # it waits again; the app is told the computer can; later than UNSEEN, or never put away — it can't
        self.assertIn("unseen", PW.CAPS)
        self.assertEqual(await self.p.api_unseen(SID), {"ok": True})
        self.assertEqual([(r["sid"], r["state"]) for r in (await self.p.api_overview())["mine"]], [(SID, "you")])
        self.assertEqual((await self.p.api_unseen(SID))["ok"], False)                 # it waits already
        await self.p.api_seen(SID)
        self.p.attn.rec[SID]["seen_at"] -= A.UNSEEN + 1
        r = await self.p.api_unseen(SID)
        self.assertEqual((r["ok"], r["note"]), (False, "Вернуть уже нельзя — задача в своём проекте, в «Сегодня»."))
        self.assertEqual((await self.p.api_overview())["mine"], [])
        self.assertEqual((await self.p.api_unseen("no-such"))["ok"], False)
        # at the computer: the owner watched the turn end — Telegram won't call about it, yet it waits on Home
        self.p.env["PULT_FORCE_AWAY"] = "0"
        await run_hook(ev("UserPromptSubmit", prompt="Ещё раз"))
        await run_hook(ev("Stop", last_assistant_message="Сделано."))
        await until(lambda: self.p.attn.day_of(PKEY)[0] == 2)
        self.assertEqual([(r["state"], r["line"]) for r in (await self.p.api_overview())["mine"]], [("you", "Сделано.")])
        self.assertTrue(self.p.attn.rec[SID]["paged"])
        self.p.env["PULT_FORCE_AWAY"] = "1"
        # a background task still runs: Claude goes on by itself (the new prompt put the last outcome away)
        await run_hook(ev("UserPromptSubmit", prompt="Собери в фоне"))
        await run_hook(ev("Stop", last_assistant_message="Запустил сборку.", background_tasks=[
            {"id": "b1", "type": "shell", "status": "running", "description": "Сборка", "command": "make"}]))
        await until(lambda: self.p.attn.day_of(PKEY)[0] == 3)
        ov = await self.p.api_overview()
        self.assertEqual(ov["mine"], [])
        self.assertEqual([(r["state"], r["bg"], r["since"]) for r in ov["board"][0]["rows"]],
                         [("bg", ["Сборка"], self.p.live[SID].bg_seen["b1"])])    # the chip's time: since the task was seen
        # an API error ends the turn: a failure, in Telegram too
        await run_hook(ev("UserPromptSubmit", prompt="Дальше"))
        await run_hook(ev("StopFailure", error="rate_limit", last_assistant_message="Usage limit reached"))
        await until(lambda: any(t.startswith("⚠️ <b>proj</b> · упёрся в лимит подписки") for t in self.texts()))
        await until(lambda: any("⚠️ <b>proj</b> · оборвался через" in t for t in self.texts("editMessageText")))
        ov = await self.p.api_overview()
        self.assertEqual([(r["state"], r["line"]) for r in ov["mine"]], [("fail", "упёрся в лимит подписки")])
        self.assertEqual(self.p.fail_text("weird_new"), "оборвался: weird_new")
        await self.p.api_seen(SID)                                                   # "Got it"
        self.assertEqual((await self.p.api_overview())["mine"], [])
        # the model's line, when allowed: "only a report" waits for the owner all the same, only without a call
        await self.p.api_prefs(brief=True)
        asked = []

        async def fake_brief(prompt, reply, bg, lang, cwd, tags=None, done=""):
            asked.append((prompt, lang, done))
            return {"line": "Отчёт собран, всё зелёное", "you": False, "need": ""}
        with mock.patch.object(pultd.B, "brief", fake_brief):
            await run_hook(ev("UserPromptSubmit", prompt="Проверь"))
            await run_hook(ev("Stop", last_assistant_message="Проверил: все тесты зелёные, можно выкладывать?",
                              background_tasks=[]))                                  # the build is over
            await until(lambda: self.p.attn.rec[SID].get("model"))
        self.assertEqual(asked, [("Проверь", "ru", "Готово")])          # and the word for "done by hand", in the owner's language
        ov = await self.p.api_overview()
        self.assertEqual([(r["state"], r["line"], r["model"]) for r in ov["mine"]], [("you", "Отчёт собран, всё зелёное", True)])
        self.assertEqual((ov["board"][0]["rows"], self.p.attn.rec[SID]["you"]), ([], False))     # not on the board; no call

    async def test_away(self):
        # away from the computer: a locked screen at once; where the lock can be read, 5 min without input (watching
        # Claude work is still "here"), else 2 min; without input data — the owner's last action in a session
        self.p.env.pop("PULT_FORCE_AWAY", None)
        cases = [(True, 10, True), (False, 200, False), (False, 400, True), (None, 200, True), (None, 60, False)]
        for locked, idle, away in cases:
            self.p._locked, self.p._idle = (time.monotonic(), locked), (time.monotonic(), idle)
            self.assertEqual(await self.p.away(), away, (locked, idle))
        self.p._locked, self.p._idle = (time.monotonic(), False), (time.monotonic(), 400)
        self.assertEqual(await self.p.where(), "away")
        await self.p.api_presence(True)
        self.assertEqual(await self.p.where(), "app")                                 # the app is on the screen
        await self.p.api_presence(False)
        self.assertEqual(await self.p.where(), "away")
        await self.p.api_presence(True)                                               # then silence: off after APP_ON
        self.p.app_on -= pultd.APP_ON + 1
        await self.p.presence_check()
        self.assertFalse(self.p.app_vis)

    async def test_picker_note(self):
        # the app on Android tells how a tap on a picker ended: a line in the journal, how old the window was — a window
        # kept for hours stops opening it (2026-10-28). Whatever the phone sends is checked before it goes there; the
        # app of 0.18.18 sends its own words
        with mock.patch.object(pult_api, "log") as lg:
            await self.p.api_picker(kind="pic", opened=True, ms=4200, why="picked", age=700)
            await self.p.api_picker(kind="pic", opened=True, ms=1800, why="closed", age=30)
            await self.p.api_picker(kind="file", opened=False, ms=12000, why="stuck", age=12300, tgv="9.6", cv="156")
            await self.p.api_picker(kind="pic", opened=False, ms=40, why="refused", age="x", tgv="8.0\nfake", cv="999999")
            await self.p.api_picker(kind="pic", opened=False, ms=0, why="silent", age=60)
        self.assertEqual([c.args[0] for c in lg.call_args_list], [
            "app: file picker came back with a file (picture, 4.2 s; window 11 min old)",
            "app: file picker came back empty (picture, 1.8 s; window 30 s old)",
            "app: file picker did not open — the last tap's picker never came back (12 s ago) (file; window 3.4 h old; Telegram API 9.6, Chrome 156)",
            "app: file picker did not open — Telegram refused it (picture; window's age unknown; Telegram API ?, Chrome ?)",
            "app: file picker did not open — the last tap's picker never came back (0 s ago) (picture; window 1 min old; Telegram API ?, Chrome ?)"])

    async def test_result_hashtags(self):
        # T3 (Q65, Q94): a result in the project's topic ends with the task's tags as hashtags — after the text however
        # it folds; off in Settings — none; a task without tags — none
        self.store.tag_add(PKEY, "Прошивка", "Датчик филамента")
        self.store.set_session_tag(SID, PKEY, "Прошивка", "Датчик филамента", 0)
        await run_hook(ev("UserPromptSubmit", prompt="Почини датчик нити"))
        await until(lambda: SID in self.p.live and self.p.live[SID].turn)
        await run_hook(ev("Stop", last_assistant_message="Порог поднят, ложных срабатываний нет"))
        await until(lambda: [t for t in self.texts() if t.startswith("✅")])
        res = [t for t in self.texts() if t.startswith("✅")][-1]
        self.assertTrue(res.endswith("\n#прошивка #датчик_филамента"), res)
        self.assertIn("Порог поднят", res.split("#прошивка")[0])
        await self.p.api_prefs(hashtags=False)
        await run_hook(ev("UserPromptSubmit", prompt="Проверь ещё раз"))
        await until(lambda: self.p.live[SID].turn)
        await run_hook(ev("Stop", last_assistant_message="Всё на месте"))
        await until(lambda: len([t for t in self.texts() if t.startswith("✅")]) == 2)
        self.assertNotIn("#прошивка", [t for t in self.texts() if t.startswith("✅")][-1])
        self.assertEqual(self.p.hashtag_line("00000000-0000-0000-0000-000000000000"), "")

    async def test_tags(self):
        # stage T: a task gets its tags from the model as soon as its request is in, and again with the result line;
        # the owner's hashtag or correction is final; the rows, the project and the session carry them
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Почини калибровку") + "\n")
        self.store.tag_add(PKEY, "Прошивка", "Калибровка", ts=time.time() - 3 * 86400)
        self.store.tag_add(PKEY, "Корпус", None, own=True, ts=time.time() - 3 * 86400)     # the owner's: stays without tasks
        # without the model: no request for tags; an owner's hashtag still works — from the list, or a section of its own
        await run_hook(ev("UserPromptSubmit", prompt="Почини стол #калибровка"))
        await until(lambda: self.store.session_tag(SID) is not None)
        r = self.store.session_tag(SID)
        self.assertEqual((r["sec"], r["topic"], r["own"]), ("Прошивка", "Калибровка", 1))
        self.assertEqual(self.tagged, [])
        # the model on: a task without tags asks for them at once; the owner's tags are never overwritten
        await self.p.api_prefs(brief=True)
        sid2 = "22222222-3333-4444-5555-666666666666"
        asked = []

        async def model(text, lang, cwd):
            asked.append(text)
            return {"sec": "голос", "topic": "Распознавание"}
        with mock.patch.object(pultd.G, "tag", model):
            await run_hook(dict(ev("UserPromptSubmit", prompt="Микрофон ест первый слог"), session_id=sid2))
            await until(lambda: self.store.session_tag(sid2) is not None)
        r2 = self.store.session_tag(sid2)
        self.assertEqual((r2["sec"], r2["topic"], r2["own"]), ("Голос", "Распознавание", 0))
        self.assertIn("Микрофон ест первый слог", asked[0])
        self.assertIn("<task_title>Микрофон ест первый слог</task_title>", asked[0])   # the task's name, for a "go on" later
        self.assertIn("- Прошивка: Калибровка", asked[0])                  # the project's list goes to the model
        self.assertEqual([s["n"] for s in self.store.tag_vocab(PKEY)], ["Прошивка", "Корпус", "Голос"])   # in their order
        # the result line's call brings the tags too: taken for the model's task, ignored for the owner's
        seen = {}

        async def fake_brief(prompt, reply, bg, lang, cwd, tags=None, done=""):
            seen[tags is not None] = tags
            return {"line": "Готово", "you": False, "need": "", "tags": {"sec": "Корпус", "topic": "Крепления"}}
        with mock.patch.object(pultd.B, "brief", fake_brief):
            await run_hook(dict(ev("Stop", last_assistant_message="Готово", background_tasks=[]), session_id=sid2))
            await until(lambda: self.store.session_tag(sid2)["sec"] == "Корпус")
            await run_hook(ev("UserPromptSubmit", prompt="И ещё"))
            await run_hook(ev("Stop", last_assistant_message="Готово", background_tasks=[]))
            await until(lambda: self.p.attn.rec.get(SID, {}).get("model"))
        self.assertEqual(self.store.session_tag(sid2)["topic"], "Крепления")
        self.assertEqual(self.store.session_tag(SID)["sec"], "Прошивка")             # the owner's — kept
        self.assertEqual(set(seen), {True, False})                                   # asked for one, not for the other
        # the owner corrects in the app: their section and a new topic; then back to Claude
        res = await self.p.api_tag(sid2, sec="голос", topic="тишина")
        self.assertEqual([(g["n"], g["k"]) for g in res["tags"]], [("Голос", "sec"), ("Тишина", "topic")])
        self.assertEqual(self.store.session_tag(sid2)["own"], 1)
        self.assertFalse(res["auto"])
        with self.assertRaises(ValueError):
            await self.p.api_tag(sid2, sec="  ")
        with self.assertRaises(ValueError):
            await self.p.api_tag("nope", sec="Голос")
        with mock.patch.object(pultd.G, "tag", model):
            res = await self.p.api_tag(sid2, auto=True)
            await until(lambda: self.store.session_tag(sid2)["topic"] == "Распознавание")
        self.assertTrue(res["auto"])
        self.assertEqual(self.store.session_tag(sid2)["own"], 0)
        # the answers: rows, the project's tag bar (what its screen shows), the session with the whole list
        row = next(r for r in self.p.session_rows([]) if r["sid"] == SID)
        self.assertEqual([(g["n"], g["k"], g["c"]) for g in row["tags"]], [("Прошивка", "sec", 0), ("Калибровка", "topic", 0)])
        d = await self.p.api_project(PKEY)
        bar = {g["n"]: (g["cnt"], [t["n"] for t in g["topics"]]) for g in d["tagset"]}
        self.assertEqual(bar, {"Прошивка": (1, ["Калибровка"]), "Голос": (1, ["Распознавание"])})   # Корпус: no task now
        info = await self.p.api_session(sid2)
        self.assertEqual([g["n"] for g in info["tagset"]], ["Прошивка", "Корпус", "Голос"])
        self.assertTrue(info["tag_auto"])
        self.assertFalse((await self.p.api_session(SID))["tag_auto"])
        fresh = {g["n"]: g["fresh"] for g in info["tags"]}
        # the topic the model made a moment ago, one task has it: new; the section the owner once picked: never again
        self.assertEqual(fresh, {"Голос": False, "Распознавание": True})

    async def test_tags_screen(self):
        # T2: the project's tags screen — counts over the whole project, the busiest of the last 30 days first; the
        # owner keeps, renames, colours, hides, merges; Claude's old words land on the new names; what no task has
        # goes by itself; Claude's offers to merge, and the pairs kept apart
        st, now = self.store, time.time()
        S = ["%08x-0000-4000-8000-%012x" % (0x30000000 + i, i) for i in range(11)]
        tags = [("Прошивка", "Калибровка"), ("Прошивка", "Wi-Fi"), ("Прошивка", "Обновление по сети"),
                ("Корпус", "Прочность"), ("Корпус", "Прочность"), ("Корпус", None), ("Маркетинг", "Выставка"),
                ("Механика", "Прочность"), ("Механика", "Ремни"), ("Слайсер", "Профили")]
        for sid, (s, t) in zip(S, tags):
            st.tag_add(PKEY, s, t, ts=None if s == "Маркетинг" else now - 3 * 86400)
            st.set_session_tag(sid, PKEY, s, t, False)
        st.db.execute("UPDATE session_tags SET ts=? WHERE sid IN (?,?,?,?,?,?)", (now - 40 * 86400, *S[3:6], *S[7:10]))
        d = await self.p.api_tags(PKEY)
        self.assertEqual([(s["n"], s["cnt"]) for s in d["secs"]],
                         [("Прошивка", 3), ("Маркетинг", 1), ("Корпус", 3), ("Механика", 2), ("Слайсер", 1)])
        self.assertEqual([(t["n"], t["cnt"]) for t in d["secs"][2]["topics"]], [("Прочность", 2)])
        fresh = {t["n"]: t["fresh"] for s in d["secs"] for t in s["topics"]}
        self.assertEqual((fresh["Выставка"], fresh["Калибровка"]), (True, False))      # Claude made it a moment ago
        self.assertEqual((d["name"], d["hidden"], d["sug"], d["tidy"]), ("proj", [], [], False))
        edit = self.p.api_tags_edit
        d = await edit(PKEY, "keep", "маркетинг", "выставка")                         # any case: the list's names
        self.assertFalse(d["secs"][1]["topics"][0]["fresh"])
        # rename: the tasks follow; a name another tag has — offered to merge, nothing changed
        await edit(PKEY, "rename", "Корпус", name="  рама ")
        self.assertEqual([st.session_tag(s)["sec"] for s in S[3:6]], ["Рама"] * 3)
        d = await edit(PKEY, "rename", "Рама", name="механика")
        self.assertEqual(d["exists"], {"sec": "Механика", "topic": None})
        d = await edit(PKEY, "rename", "Прошивка", "Калибровка", name="калибровка стола")
        self.assertEqual(st.session_tag(S[0])["topic"], "Калибровка стола")
        self.assertEqual(await edit(PKEY, "rename", "Прошивка", "Wi-Fi", name="обновление по сети"),
                         dict(await self.p.api_tags(PKEY), exists={"sec": "Прошивка", "topic": "Обновление по сети"}))
        # colour: a section's, one of eight
        await edit(PKEY, "color", "Рама", c=5)
        self.assertEqual(next(s["c"] for s in st.tag_vocab(PKEY) if s["n"] == "Рама"), 5)
        for bad in (dict(c=8), dict(c="1"), dict(c=True), dict(topic="Прочность", c=1)):
            with self.assertRaises(ValueError):
                await edit(PKEY, "color", "Рама", **bad)
        # hide: the tag stays on the task, but not in its rows, the project's bar, the hashtags; back — the same way
        d = await edit(PKEY, "hide", "Маркетинг")
        self.assertEqual(d["hidden"], [{"sec": "Маркетинг", "topic": None, "c": 2, "cnt": 1}])
        self.assertEqual((self.p.tags_of(S[6]), self.p.hashtag_line(S[6]), st.session_tag(S[6])["sec"]), ([], "", "Маркетинг"))
        self.assertNotIn("Маркетинг", [g["n"] for g in self.p.tag_list(PKEY)])
        await edit(PKEY, "show", "Маркетинг")
        self.assertEqual(self.p.hashtag_line(S[6]), "#маркетинг #выставка")
        await edit(PKEY, "hide", "Прошивка", "Wi-Fi")
        self.assertEqual([g["n"] for g in self.p.tags_of(S[1])], ["Прошивка"])         # a hidden topic: the section alone
        self.assertNotIn("Wi-Fi", [t["n"] for g in self.p.tag_list(PKEY) for t in g["topics"]])
        # merge: a topic into a topic, a section into a section (a topic of the same name becomes one)
        await edit(PKEY, "merge", "Прошивка", "Wi-Fi", to_sec="Прошивка", to_topic="Обновление по сети")
        self.assertEqual((st.session_tag(S[1])["topic"], st.tag_hidden(PKEY)), ("Обновление по сети", set()))
        d = await edit(PKEY, "merge", "Рама", to_sec="Механика")
        self.assertEqual([(st.session_tag(s)["sec"], st.session_tag(s)["topic"]) for s in S[3:6]],
                         [("Механика", "Прочность"), ("Механика", "Прочность"), ("Механика", None)])
        self.assertEqual([(s["n"], s["cnt"], [t["n"] for t in s["topics"]]) for s in d["secs"] if s["n"] == "Механика"],
                         [("Механика", 5, ["Прочность", "Ремни"])])
        self.assertNotIn("Рама", [s["n"] for s in st.tag_vocab(PKEY)])
        for bad in (dict(op="merge", sec="Механика", to_sec="Прошивка", to_topic="Обновление по сети"),   # two kinds
                    dict(op="merge", sec="Механика", to_sec="Механика"), dict(op="merge", sec="Корпус", to_sec="Механика"),
                    dict(op="rename", sec="Механика", name=" / "), dict(op="what", sec="Механика")):
            with self.assertRaises(ValueError, msg=bad):
                await edit(PKEY, **bad)
        # Claude's old words — and a hashtag's — land on the new names, along the chain Корпус → Рама → Механика
        lv = self.p.stub(S[10], PKEY)
        self.assertTrue(self.p.tags_set(lv, {"sec": "Корпус", "topic": "Прочность"}))
        self.assertEqual((st.session_tag(S[10])["sec"], st.session_tag(S[10])["topic"]), ("Механика", "Прочность"))
        self.p.tags_set(lv, {"sec": "прошивка", "topic": "wi-fi"})
        self.assertEqual(st.session_tag(S[10])["topic"], "Обновление по сети")
        self.assertTrue(self.p.tag_by_owner(lv, ["калибровка"]))
        self.assertEqual((st.session_tag(S[10])["topic"], st.session_tag(S[10])["own"]), ("Калибровка стола", 1))
        # what no task has goes: Claude's own tags by themselves, the owner's stay
        st.set_session_tag(S[9], PKEY, "Механика", "Ремни", False)
        d = await self.p.api_tags(PKEY)
        self.assertNotIn("Слайсер", [s["n"] for s in d["secs"]])
        self.assertIn("Прошивка", [s["n"] for s in st.tag_vocab(PKEY)])
        # the owner picks a hidden tag for a task in its sheet: it is seen again
        await edit(PKEY, "hide", "Маркетинг")
        st.touch_session(S[6], PKEY)
        await self.p.api_tag(S[6], sec="маркетинг", topic="Выставка")
        self.assertEqual(st.tag_hidden(PKEY), set())
        # Claude's offers to merge: looked for with the model on, once per change of the names; a pair kept apart
        # never comes back
        await self.p.api_prefs(brief=True)
        asked = []

        async def model(text, lang, cwd):
            asked.append(text)
            return {"pairs": [{"a": {"sec": "Прошивка", "topic": "Калибровка стола"}, "keep": {"sec": "Прошивка", "topic": "Обновление по сети"}},
                              {"a": {"sec": "Нет", "topic": ""}, "keep": {"sec": "Механика", "topic": ""}}]}
        with mock.patch.object(pultd.G, "tidy", model):
            d = await self.p.api_tags(PKEY)
            self.assertTrue(d["tidy"])
            await until(lambda: not self.p.tidying)
            d = await self.p.api_tags(PKEY)
            self.assertEqual(d["sug"], [{"a": {"sec": "Прошивка", "topic": "Калибровка стола"},
                                         "b": {"sec": "Прошивка", "topic": "Обновление по сети"}, "c": 0}])
            self.assertIn("- Механика (6): Прочность (3), Ремни (2)", asked[0])
            self.assertEqual((len(asked), d["tidy"]), (1, False))                           # the same names: not asked again
            d = await edit(PKEY, "apart", "Прошивка", "Калибровка стола", to_sec="Прошивка", to_topic="Обновление по сети")
            self.assertEqual(d["sug"], [])
            self.assertEqual(st.tag_kept(PKEY), {frozenset({("Прошивка", "Калибровка стола"), ("Прошивка", "Обновление по сети")})})
            await edit(PKEY, "rename", "Прошивка", "Калибровка стола", name="Калибровка")    # the pair follows a rename
            self.assertEqual(st.tag_kept(PKEY), {frozenset({("Прошивка", "Калибровка"), ("Прошивка", "Обновление по сети")})})
            await until(lambda: len(asked) == 2 and not self.p.tidying)                      # the names changed: once more
        self.assertIn("- Прошивка / Калибровка — Прошивка / Обновление по сети", asked[1])
        # the project's screen knows the project has a list, for the way to it
        self.assertEqual((await self.p.api_project(PKEY))["tags_n"], len(st.tag_vocab(PKEY)))
        with self.assertRaises(ValueError):
            await self.p.api_tags("-nowhere-at-all")

    def fake_sessions(self, n, ago=40 * 86400, base=0x50000000):
        """A project's earlier sessions as the SDK lists them, the latest first — and a transcript for the first one.
        The model's offers to merge (tidy) answer nothing here: with the model on, the tags screen would ask it."""
        async def tidy(text, lang, cwd):
            return {"pairs": []}
        patch = mock.patch.object(pultd.G, "tidy", tidy)
        patch.start()
        self.addCleanup(patch.stop)
        S = ["%08x-0000-4000-8000-%012x" % (base + i, i) for i in range(n)]
        items = [types.SimpleNamespace(session_id=s, custom_title="Задача %d" % i, summary="Задача %d" % i,
                                       first_prompt="запрос %d" % i, last_modified=(time.time() - ago - i * 60) * 1000)
                 for i, s in enumerate(S)]
        folder = Path(pultd.CLAUDE_PROJECTS) / PKEY
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (S[0] + ".jsonl")).write_text(tline("user", "запрос 0") + "\n" + tline("assistant", "Готово: датчик двери ставит паузу") + "\n")
        return S, items

    async def test_tags_old(self):
        # T2 (Q93): the project's earlier tasks without tags get them once, by themselves, when the owner opens the
        # project with the model on — in batches, one request at a time; the owner's tags and the tagged stay; "N of M"
        # meanwhile; a task's time is its own; a model that gives nothing stops it — later it goes on
        st = self.store
        S, items = self.fake_sessions(25)
        st.tag_add(PKEY, "Голос", "Порог", own=True)
        st.set_session_tag(S[1], PKEY, "Голос", "Порог", True)
        st.tag_add(PKEY, "Корпус", "Рама")
        st.set_session_tag(S[2], PKEY, "Корпус", "Рама", False)
        asked, hold = [], asyncio.Event()

        async def model(text, lang, cwd):
            asked.append(text)
            await hold.wait()
            ids = re.findall(r'<task id="(\d+)">', text)
            return {"tasks": [{"id": i, "sec": "прошивка" if int(i) % 2 else "Корпус", "topic": "Датчики" if int(i) % 2 else "Рама"} for i in ids]}
        import claude_agent_sdk
        with mock.patch.object(claude_agent_sdk, "list_sessions", lambda path, limit=None, *a, **k: items[:limit]), \
                mock.patch.object(pultd.G, "batch", model):
            await self.p.api_project(PKEY)
            self.assertEqual(self.p.tag_jobs, {})                              # the model is off: nothing
            await self.p.api_prefs(brief=True)
            d = await self.p.api_project(PKEY)
            self.assertEqual(d["tag_job"]["kind"], "old")
            await until(lambda: asked)
            self.assertEqual(self.p.tag_jobs[PKEY], {"kind": "old", "done": 0, "total": 23})
            self.assertIn("<claude>Готово: датчик двери ставит паузу</claude>", asked[0])   # how it ended, from the transcript
            self.assertIn("<request>запрос 0</request>", asked[0])
            self.assertEqual(asked[0].count("<task id="), G.BATCH)
            self.assertEqual((await self.p.api_tags(PKEY))["job"]["total"], 23)
            hold.set()
            await until(lambda: not self.p.tag_jobs)
            self.assertEqual(len(asked), 2)                                    # 23 tasks: two batches
            self.assertEqual((st.session_tag(S[0])["sec"], st.session_tag(S[0])["topic"], st.session_tag(S[0])["own"]), ("Прошивка", "Датчики", 0))
            self.assertEqual((st.session_tag(S[1])["sec"], st.session_tag(S[1])["own"]), ("Голос", 1))      # the owner's
            self.assertEqual(sum(1 for s in S if st.session_tag(s) and st.session_tag(s)["sec"]), 25)
            self.assertAlmostEqual(st.session_tag(S[3])["ts"], items[3].last_modified / 1000, delta=1)   # its own time
            self.assertEqual(st.tag_uses(PKEY, time.time() - 30 * 86400), {("Голос", None): 1, ("Голос", "Порог"): 1,
                                                                           ("Корпус", None): 1, ("Корпус", "Рама"): 1})   # 40 days old: not of the 30
            self.assertFalse(any(t["fresh"] for g in (await self.p.api_tags(PKEY))["secs"] for t in g["topics"]))
            self.assertTrue(st.get("tags.old." + PKEY))
            await self.p.api_project(PKEY)                                     # once: not again
            self.assertEqual((self.p.tag_jobs, len(asked)), ({}, 2))
        # a model that gives nothing: the job stops, what is left goes on later — not at once
        PK2 = "-Users-x-proj2"
        st.set_topic(PK2, "/Users/x/proj2", "proj2", None)
        S2, items2 = self.fake_sessions(3, base=0x60000000)
        calls = []

        async def silent(text, lang, cwd):
            calls.append(text)
            return None
        with mock.patch.object(claude_agent_sdk, "list_sessions", lambda path, limit=None, *a, **k: items2[:limit]), \
                mock.patch.object(pultd.G, "batch", silent):
            self.p.tags_sort_soon(PK2)
            await until(lambda: not self.p.tag_jobs)
            self.p.tags_sort_soon(PK2)
            self.assertEqual((len(calls), self.p.tag_jobs, st.get("tags.old." + PK2)), (1, {}, None))
            self.p.tag_failed[PK2] -= 3600
            with mock.patch.object(pultd.G, "batch", model):
                self.p.tags_sort_soon(PK2)
                await until(lambda: not self.p.tag_jobs)
        self.assertTrue(st.get("tags.old." + PK2))

    async def test_tags_resort(self):
        # T2: "Sort them again" — the model off: no; a new list from the README, the latest titles and the owner's tags;
        # Claude's old tags go, the owner's stay, a section named again keeps its colour, one of the owner's is never
        # doubled; every other task sorted anew; a list the model didn't give changes nothing; a restart mid-way goes on
        st = self.store
        S, items = self.fake_sessions(6, ago=86400)
        st.tag_add(PKEY, "Голос", "Порог", own=True)                             # colour 0, the owner's
        st.set_session_tag(S[0], PKEY, "Голос", "Порог", True)
        for sec in ("Прошивка", "Электроника", "Слайсер"):                        # colours 1, 2, 3 — Claude's
            st.tag_add(PKEY, sec, "Тема")
        for s, sec in zip(S[1:4], ("Прошивка", "Электроника", "Слайсер")):
            st.set_session_tag(s, PKEY, sec, "Тема", False)
        with self.assertRaises(ValueError):
            await self.p.api_tags_resort(PKEY)                                   # the model is off
        await self.p.api_prefs(brief=True)
        lists, batches, hold, mid = [], [], asyncio.Event(), asyncio.Event()

        async def make_list(text, lang, cwd):
            lists.append(text)
            await hold.wait()
            return {"secs": [{"n": "слайсер", "topics": ["Профили"]}, {"n": "голос", "topics": ["Шум"]}, {"n": "Механика", "topics": ["Рама"]}]}

        async def batch(text, lang, cwd):
            batches.append(text)
            await mid.wait()
            ids = re.findall(r'<task id="(\d+)">', text)
            return {"tasks": [{"id": i, "sec": "Механика" if int(i) % 2 else "Слайсер", "topic": "Рама" if int(i) % 2 else "Профили"} for i in ids]}
        import claude_agent_sdk
        st.put("tags.old." + PKEY, {"ts": time.time()})                          # its earlier tasks were sorted once
        with mock.patch.object(claude_agent_sdk, "list_sessions", lambda path, limit=None, *a, **k: items[:limit]), \
                mock.patch.object(pultd.G, "make_list", make_list), mock.patch.object(pultd.G, "batch", batch):
            d = await self.p.api_tags_resort(PKEY)
            self.assertEqual(d["job"], {"kind": "resort", "done": 0, "total": 0, "list": True})
            with self.assertRaises(ValueError):
                await self.p.api_tags_resort(PKEY)                               # one job a project
            await until(lambda: lists)
            self.assertIn("- Голос: Порог", lists[0])                            # the owner's tags, to keep
            self.assertIn("- Задача 0", lists[0])
            hold.set()
            await until(lambda: batches)
            # the screen looks in mid-way: the new list, empty yet, stays — its look took it all away once (the stand)
            names = [g["n"] for g in (await self.p.api_tags(PKEY))["secs"]]
            self.assertTrue({"Слайсер", "Механика", "Голос"} <= set(names), names)
            self.assertIn("- Механика: Рама", batches[0])
            mid.set()
            await until(lambda: not self.p.tag_jobs)
        vocab = {s["n"]: (s["c"], [t["n"] for t in s["topics"]]) for s in st.tag_vocab(PKEY)}
        self.assertEqual(vocab["Голос"], (0, ["Порог"]))                       # "Шум": no task got it — gone by itself
        self.assertEqual(vocab["Слайсер"][0], 3)                                  # named again: its own colour
        self.assertNotIn("Прошивка", vocab)
        self.assertNotIn("голос", vocab)
        self.assertEqual((st.session_tag(S[0])["sec"], st.session_tag(S[0])["own"]), ("Голос", 1))
        self.assertEqual({st.session_tag(s)["sec"] for s in S[1:]}, {"Механика", "Слайсер"})
        self.assertEqual((st.get("tags.resort." + PKEY), len(batches)), (None, 1))
        # no list from the model: nothing changes, the screen says so
        before = st.tag_vocab(PKEY)

        async def no_list(text, lang, cwd):
            return None
        with mock.patch.object(claude_agent_sdk, "list_sessions", lambda path, limit=None, *a, **k: items[:limit]), \
                mock.patch.object(pultd.G, "make_list", no_list):
            await self.p.api_tags_resort(PKEY)
            await until(lambda: not self.p.tag_jobs)
        self.assertEqual(st.tag_vocab(PKEY), before)
        self.assertIn("ничего не изменилось", (await self.p.api_tags(PKEY))["note"])
        # cut short after the new list (a batch without an answer, as after a restart): the next open goes on, no new list
        lists.clear()

        async def silent(text, lang, cwd):
            return None
        with mock.patch.object(claude_agent_sdk, "list_sessions", lambda path, limit=None, *a, **k: items[:limit]), \
                mock.patch.object(pultd.G, "make_list", make_list), mock.patch.object(pultd.G, "batch", silent):
            await self.p.api_tags_resort(PKEY)
            await until(lambda: not self.p.tag_jobs)
        self.assertTrue(st.get("tags.resort." + PKEY))
        self.assertIsNone(st.session_tag(S[1]))
        self.p.tag_failed.clear()
        with mock.patch.object(claude_agent_sdk, "list_sessions", lambda path, limit=None, *a, **k: items[:limit]), \
                mock.patch.object(pultd.G, "make_list", make_list), mock.patch.object(pultd.G, "batch", batch):
            d = await self.p.api_project(PKEY)
            self.assertEqual(d["tag_job"]["kind"], "resort")
            await until(lambda: not self.p.tag_jobs)
        self.assertEqual((len(lists), st.get("tags.resort." + PKEY)), (1, None))
        self.assertTrue(st.session_tag(S[1])["sec"])

    async def test_tag_examples(self):
        # T2, the last step: what the owner picks for a task — in its sheet, by a hashtag, by a merge — is their example
        # for the model's next tasks in the project; "Claude picks them" takes it back; the names follow renames; the
        # model's request carries the project's latest six, never another project's; a project keeps fifty
        st = self.store
        st.tag_add(PKEY, "Электроника", "Питание", own=True, ts=time.time() - 3 * 86400)       # the owner's: no task needed
        st.tag_add(PKEY, "Экструдер", "Датчики", ts=time.time() - 3 * 86400)
        A, B2, C, D = ("%08x-0000-4000-8000-%012x" % (0x40000000 + i, i) for i in range(4))
        for sid, title in ((A, "Датчик двери: пауза"), (B2, "Датчик филамента"), (C, "Датчик стола"), (D, "Датчик крышки")):
            st.touch_session(sid, PKEY, title=title)
            st.set_session_tag(sid, PKEY, "Экструдер", "Датчики", False)
        import claude_agent_sdk
        info = lambda sid, d=None: types.SimpleNamespace(custom_title="Датчик двери: пауза", summary="x",
                                                         first_prompt="сделай паузу по датчику двери") if sid == A else None
        with mock.patch.object(claude_agent_sdk, "get_session_info", info):
            await self.p.api_tag(A, sec="электроника", topic="Датчики")
            await until(lambda: st.tag_examples(PKEY, 9))
        self.assertEqual(st.tag_examples(PKEY, 9), [{"sid": A, "title": "Датчик двери: пауза", "ask": "сделай паузу по датчику двери",
                                                     "sec": "Электроника", "topic": "Датчики"}])
        await self.p.api_tag(A, auto=True)                                       # back to Claude: not the owner's any more
        self.assertEqual(st.tag_examples(PKEY, 9), [])
        # a hashtag in a request: their choice too, the request with it
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Почини питание #питание") + "\n")
        await run_hook(ev("UserPromptSubmit", prompt="Почини питание #питание"))
        await until(lambda: any(e["sid"] == SID for e in st.tag_examples(PKEY, 9)))
        e = next(e for e in st.tag_examples(PKEY, 9) if e["sid"] == SID)
        self.assertEqual((e["sec"], e["topic"], e["ask"]), ("Электроника", "Питание", "Почини питание #питание"))
        # a merge: its latest two tasks show where such tasks go now
        st.db.execute("UPDATE session_tags SET ts=? WHERE sid=?", (time.time() - 3600, D))
        await self.p.api_tags_edit(PKEY, "merge", "Экструдер", "Датчики", to_sec="Электроника", to_topic="Питание")
        await until(lambda: len(st.tag_examples(PKEY, 9)) == 3)
        self.assertEqual({e["sid"] for e in st.tag_examples(PKEY, 9)}, {SID, B2, C})          # D is the oldest of three
        # renamed: the examples speak the list's new names; another project's are never this one's
        await self.p.api_tags_edit(PKEY, "rename", "Электроника", name="Плата")
        self.assertEqual({(e["sec"], e["topic"]) for e in self.p.tag_examples_for(PKEY)}, {("Плата", "Питание")})
        st.tag_example("-Users-x-other", "x", "Чужое", "", "Сеть", None)
        self.assertEqual(len(self.p.tag_examples_for(PKEY)), 3)
        # the model sees the latest six when it tags the project's next task
        for i in range(8):
            st.tag_example(PKEY, "e%d" % i, "Пример %d" % i, "", "Плата", "Питание")
        await self.p.api_prefs(brief=True)
        sid2 = "22222222-3333-4444-5555-666666666666"
        await run_hook(dict(ev("UserPromptSubmit", prompt="Вентилятор гудит"), session_id=sid2))
        await until(lambda: self.tagged)
        got = self.tagged[-1].split("<owner_examples>")[1].split("</owner_examples>")[0].strip().splitlines()
        self.assertEqual(len(got), G.EXAMPLES)
        self.assertTrue(got[0].startswith('- "Пример 7" → Плата / Питание'), got)
        self.assertNotIn("Чужое", self.tagged[-1])
        for i in range(G.EXAMPLES_KEPT + 5):
            st.tag_example(PKEY, "k%d" % i, "К %d" % i, "", "Плата", None)
        self.assertEqual(len(st.tag_examples(PKEY, 999)), G.EXAMPLES_KEPT)

    async def test_project_and_outcome(self):
        # the project's screen: what waits for the owner, what runs, today's outcomes; the session shows its outcome
        # as it was found (red), and a second look finds it seen; "Got it" from a card; ready replies kept
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай кэш") + "\n" + tline("assistant", "Два варианта. Какой?") + "\n")
        await self.p.api_prefs(brief=True)

        async def fake_brief(prompt, reply, bg, lang, cwd, tags=None, done=""):
            return {"line": "Два варианта кэша", "you": True, "need": "Выбери А или Б", "replies": ["А", "Б"]}
        with mock.patch.object(pultd.B, "brief", fake_brief):
            await run_hook(ev("UserPromptSubmit", prompt="Сделай кэш"))
            await run_hook(ev("Stop", last_assistant_message="Два варианта. Какой?", background_tasks=[]))
            await until(lambda: self.p.attn.rec.get(SID, {}).get("model"))
        d = await self.p.api_project(PKEY)
        self.assertEqual([(r["sid"], r["state"], r["replies"]) for r in d["mine"]], [(SID, "you", ["А", "Б"])])
        self.assertEqual((d["name"], d["live"], d["turns"]), ("proj", [], 1))
        with self.assertRaises(ValueError):
            await self.p.api_project("-nowhere-at-all")
        info = await self.p.api_session(SID)
        self.assertEqual((info["outcome"]["state"], info["outcome"]["need"], info["outcome"]["replies"]), ("you", "Выбери А или Б", ["А", "Б"]))
        # opened, yet the decision is still the owner's: it stays "your move" until they answer or press "Got it"
        self.assertEqual((await self.p.api_session(SID))["outcome"]["state"], "you")
        self.assertEqual([r["sid"] for r in (await self.p.api_project(PKEY))["mine"]], [SID])
        await self.p.api_seen(SID)
        self.assertEqual((await self.p.api_session(SID))["outcome"]["state"], "idle")
        d = await self.p.api_project(PKEY)
        self.assertEqual(([r["sid"] for r in d["today"]], d["mine"]), ([SID], []))
        with mock.patch.object(self.p, "list_projects", lambda known: [(time.time(), PKEY, "/Users/x/proj")]):
            rows = (await self.p.api_projects())["projects"]
        self.assertEqual([(r["pkey"], r["line"], r["mine"], r["turns"]) for r in rows], [(PKEY, "Два варианта кэша", 0, 1)])

    async def test_running_row(self):
        # "Running now" (0.17.3): a turn in progress gives the app what was asked — from Telegram or the app too, which
        # the old line left out — and what Claude says so far, apart; line stays as it was for older apps
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай отчёт") + "\n")
        await run_hook(ev("SessionStart", source="startup"))
        self.p.expect[SID] = 77                                        # the prompt came from Telegram
        await run_hook(ev("UserPromptSubmit", prompt="А в каком формате его делать?"))

        async def row():
            ov = await self.p.api_overview()
            return next(r for r in [r for p in ov["board"] for r in p["rows"]] + ov["mine"] if r["sid"] == SID)
        r = await row()
        self.assertEqual((r["state"], r["ask"], r["now"], r["line"]), ("work", "А в каком формате его делать?", "", ""))
        self.p.live[SID].turn.now = "Смотрю шаблоны отчётов."
        r = await row()
        self.assertEqual((r["ask"], r["now"], r["line"]), ("А в каком формате его делать?", "Смотрю шаблоны отчётов.", "Смотрю шаблоны отчётов."))
        await run_hook(ev("Stop", last_assistant_message="PDF.", background_tasks=[]))
        await until(lambda: SID in self.p.attn.rec)
        r = await row()
        self.assertEqual((r["state"], "ask" in r, "now" in r), ("you", False, False))     # ended: no turn to tell about

    async def test_only_the_owner_puts_it_away(self):
        # a look never puts an outcome away, whatever the model says or before it has spoken — a question, its bare
        # "you", a report, no answer at all: it stays "your move" till "Got it" or an answer (the owner, 2026-10-30:
        # "I want to send every session I start to the checked ones myself"; before, a look put a report away — and a
        # question opened before the model spoke once went grey unanswered, 2026-10-26)
        self.p._procs = (time.monotonic() + 1e6, None)
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Что дальше?") + "\n" + tline("assistant", "Повернуть стакан?") + "\n")
        await self.p.api_prefs(brief=True)
        go, answers = asyncio.Event(), []

        async def fake_brief(prompt, reply, bg, lang, cwd, tags=None, done=""):
            await go.wait()
            return answers.pop(0)
        cases = [{"line": "Нужно повернуть стакан", "you": True, "need": "Повернуть стакан на 120°", "replies": []},
                 {"line": "Жду тебя", "you": True, "need": "", "replies": []},
                 {"line": "Отчёт готов", "you": False, "need": "", "replies": []},
                 None]
        with mock.patch.object(pultd.B, "brief", fake_brief):
            for answer in cases:
                go.clear()
                answers.append(answer)
                n = self.p.attn.day_of(PKEY)[0]
                await run_hook(ev("UserPromptSubmit", prompt="Что дальше?"))
                await run_hook(ev("Stop", last_assistant_message="Повернуть стакан на 120°?", background_tasks=[]))
                await until(lambda: self.p.attn.day_of(PKEY)[0] == n + 1)
                info = await self.p.api_session(SID)                       # the screen was open: it re-reads at once
                self.assertEqual(info["outcome"]["state"], "you", answer)
                go.set()
                await until(lambda: not self.p.brief_sem.locked())
                info = await self.p.api_session(SID)                       # and once more, the model's word in
                self.assertEqual((info["outcome"]["state"], self.p.attn.rec[SID]["seen"]), ("you", False), answer)
                self.assertEqual([r["sid"] for r in (await self.p.api_overview())["mine"]], [SID], answer)
        await self.p.api_seen(SID)                                         # "Got it"
        self.assertEqual((await self.p.api_overview())["mine"], [])

    async def test_pager(self):
        # Telegram as a pager (stage V, Q22 «а», on where the app is set up): no turn or result messages for work
        # the owner drives from the app or the computer; a "your move" they can't see is paged once — line, need,
        # ready replies, the way into the app; a reply button sends into the session and folds the call; seen in
        # the app — folded too; at the computer or in the app — nothing; a dialog in a topic — one message per turn
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        self.p._procs = (time.monotonic() + 1e6, None)
        self.assertTrue(self.p.pager())
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Сделай кэш") + "\n")
        await self.p.api_prefs(brief=True)

        async def fake_brief(prompt, reply, bg, lang, cwd, tags=None, done=""):
            return {"line": "Два варианта кэша", "you": True, "need": "Выбери А или Б", "replies": ["А — память", "Б — SQLite"]}
        with mock.patch.object(pultd.B, "brief", fake_brief):
            await run_hook(ev("UserPromptSubmit", prompt="Сделай кэш"))
            await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "/Users/x/proj/a.py"}))
            await run_hook(ev("Stop", last_assistant_message="Два варианта. Какой?", background_tasks=[]))
            await until(lambda: self.p.attn.rec.get(SID, {}).get("model"))
        await asyncio.sleep(0.2)
        self.assertEqual([t for t in self.texts() if "Сделай кэш" in t or t.startswith("✅")], [])   # no turn, no result
        await self.p.page_due()
        page = self.fake.of("sendMessage")[-1]
        # the session's own title (its first prompt until it has a name) — the topic already says the project
        self.assertEqual(page["text"], "🟠 <b>Сделай кэш</b>\nДва варианта кэша\n<b>Выбери А или Б</b>")
        self.assertEqual(page["disable_notification"], "false")
        kb = json.loads(page["reply_markup"])["inline_keyboard"]
        self.assertEqual(kb[0], [{"text": "А — память", "callback_data": "r:%s:0" % SID}, {"text": "Б — SQLite", "callback_data": "r:%s:1" % SID}])
        self.assertIn("startapp=s_" + SID, json.dumps(kb))
        n = len(self.fake.of("sendMessage"))
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), n)                         # once
        sent = []

        async def fake_send(sid, text, fork=False, files=None):
            sent.append((sid, text))
            return {"ok": True, "how": "tab"}
        with mock.patch.object(self.p, "api_send", fake_send), mock.patch.object(pultd, "log", wraps=pultd.log) as lg:
            await self.p.on_callback({"id": "c1", "from": {"id": OWNER}, "data": "r:%s:1" % SID})
            await until(lambda: any("→ «Б — SQLite»" in t for t in self.texts("editMessageText")))
        self.assertEqual(sent, [(SID, "Б — SQLite")])
        self.assertIn(mock.call("ready replies %s: tapped 2 of 2" % SID[:8]), lg.call_args_list)   # did the buttons fit
        # the next outcome: seen in the app before the pager runs — no call; at the computer — no call either
        await run_hook(ev("UserPromptSubmit", prompt="Дальше"))
        await run_hook(ev("Stop", last_assistant_message="Готово, жду решения.", background_tasks=[]))
        await until(lambda: self.p.attn.rec[SID]["line"] == "Готово, жду решения.")
        self.p.attn.rec[SID]["model"] = True
        self.p.env["PULT_FORCE_AWAY"] = "0"
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), n)
        self.p.env["PULT_FORCE_AWAY"] = "1"
        await self.p.api_presence(True)
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), n)                         # in the app
        await self.p.api_presence(False)
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), n + 1)                     # away now — paged
        # a call Telegram didn't take is still owed (review 2026-11-11, T1): made again when its time comes — before,
        # it counted as made, and the owner was never called
        self.p.attn.rec[SID].update(paged=False)
        self.p.attn.rec[SID].pop("page", None)
        self.fake.lost = 1
        with mock.patch.object(pultd, "log", wraps=pultd.log) as lg:
            await self.p.page_due()
        owed = self.p.attn.rec[SID]
        self.assertFalse(owed.get("paged"))
        self.assertEqual(owed["page_tries"], 1)
        self.assertTrue(any(c.args and str(c.args[0]).startswith("page %s: not sent, try 1" % SID[:8]) for c in lg.call_args_list))
        m = len(self.fake.of("sendMessage"))
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), m)                         # not every ten seconds
        p3 = pultd.Pult(self.p.env, self.p.tg, self.store)
        self.assertFalse(p3.attn.rec[SID].get("paged"))                               # a restart doesn't forgive it
        self.assertNotIn("page_at", p3.attn.rec[SID])
        owed["page_at"] = time.time() - 1
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), m + 1)
        self.assertTrue(self.fake.of("sendMessage")[-1]["text"].startswith("🟠 <b>Сделай кэш</b>\nГотово, жду решения."))
        self.assertTrue(owed["paged"] and owed["page"])
        self.assertNotIn("page_tries", owed)
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), m + 1)                     # once it got through — once
        await self.p.api_seen(SID)
        await until(lambda: any(t.startswith("✔️ <b>Сделай кэш</b> · Готово, жду решения.") for t in self.texts("editMessageText")))
        # a restart: outcomes from before it are not paged again in a burst
        self.p.attn.rec[SID].update(seen=False, paged=False)
        self.p.attn.rec[SID].pop("paged")
        self.p.attn.save()
        p2 = pultd.Pult(self.p.env, self.p.tg, self.store)
        self.assertTrue(p2.attn.rec[SID]["paged"])
        # a dialog in the topic: the owner's message → one message per turn (the turn's own message goes away)
        self.p.expect[SID] = 555
        await run_hook(ev("UserPromptSubmit", prompt="Как дела?"))
        # a call that was only seen is answered by the next prompt, from wherever it came — it says with what
        await until(lambda: "✔️ <b>Сделай кэш</b> · Готово, жду решения.\n→ «Как дела?»" in self.texts("editMessageText"))
        replies_555 = lambda: [d for d in self.fake.of("sendMessage") if '"message_id": 555' in d.get("reply_parameters", "")]
        await until(lambda: replies_555())                                            # the turn's message, under theirs
        await run_hook(ev("Stop", last_assistant_message="Всё хорошо.", background_tasks=[]))
        await until(lambda: any(t.startswith("✅") and "Всё хорошо." in t for t in self.texts()))
        await until(lambda: self.fake.of("deleteMessage"))
        res = next(d for d in self.fake.of("sendMessage") if d["text"].startswith("✅"))
        self.assertEqual(json.loads(res["reply_parameters"])["message_id"], 555)
        self.assertEqual(self.fake.of("deleteMessage")[-1]["message_id"], str(intro_id(self.fake, replies_555()[0])))
        await self.p.page_due()
        self.assertFalse(any("Всё хорошо" in t and t.startswith("🟠") for t in self.texts()))   # the answer was the call
        # ... unless nothing of the answer reached Telegram: then it is paged like any other "your move" (T1)
        self.p.expect[SID] = 556
        await run_hook(ev("UserPromptSubmit", prompt="А теперь?"))
        await until(lambda: [d for d in self.fake.of("sendMessage") if '"message_id": 556' in d.get("reply_parameters", "")])
        self.fake.lost = 1
        await run_hook(ev("Stop", last_assistant_message="Нужен твой выбор.", background_tasks=[]))
        await until(lambda: self.p.attn.rec[SID]["line"] == "Нужен твой выбор." and not self.fake.lost)
        await until(lambda: not self.p.attn.rec[SID].get("paged"))
        self.p.attn.rec[SID]["model"] = True
        await self.p.page_due()
        self.assertTrue(any(t.startswith("🟠") and "Нужен твой выбор." in t for t in self.texts()))

    async def test_find_tasks(self):
        """The search of tasks (review 2026-11-11, UX4; Q180): every word asked for — in the title, among the tags, or in
        the first request, in that order of worth; one project or all that aren't hidden; what waits for the owner
        says so."""
        now = time.time()
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 55)
        self.store.set_topic("-Users-x-other", "/Users/x/other", "other", 56)
        rows = [{"sid": "s-title", "pkey": PKEY, "title": "Сделай кэш для списка проектов", "first": "сделай кэш", "last": now - 100},
                {"sid": "s-ask", "pkey": PKEY, "title": "Сравни два варианта хранения", "first": "нужен кэш в памяти или в базе?", "last": now - 50},
                {"sid": "s-other", "pkey": "-Users-x-other", "title": "Почему кэш не сбрасывается", "first": "", "last": now - 10},
                {"sid": "s-none", "pkey": PKEY, "title": "Обнови зависимости", "first": "обнови", "last": now - 5}]

        async def index():
            return rows
        self.p.task_index = index
        self.assertEqual(await self.p.api_find(""), {"rows": [], "more": False})
        self.assertEqual(await self.p.api_find("к"), {"rows": [], "more": False})          # a letter is no word
        got = (await self.p.api_find("КЭШ"))["rows"]
        self.assertEqual([(r["sid"], r["by"]) for r in got], [("s-other", "title"), ("s-title", "title"), ("s-ask", "ask")])
        self.assertEqual((got[0]["project"], got[2]["ask"]), ("other", "нужен кэш в памяти или в базе?"))
        self.assertEqual([r["sid"] for r in (await self.p.api_find("кэш", pkey=PKEY))["rows"]], ["s-title", "s-ask"])
        self.assertEqual([r["sid"] for r in (await self.p.api_find("кэш проектов"))["rows"]], ["s-title"])      # every word
        self.assertEqual((await self.p.api_find("нетакого"))["rows"], [])
        # a hidden project is out of the search of all, and in its own
        self.store.set_hide("-Users-x-other", True)
        self.assertNotIn("s-other", [r["sid"] for r in (await self.p.api_find("кэш"))["rows"]])
        self.assertEqual(len((await self.p.api_find("кэш", pkey="-Users-x-other"))["rows"]), 1)
        # what waits for the owner says so; a turn that runs — too
        self.p.attn.finished("s-ask", PKEY, 5, "", "Выбери вариант", True, now=now)
        self.p.start_turn(self.p.live_of("s-title", PKEY), "ещё")
        st = {r["sid"]: r["state"] for r in (await self.p.api_find("кэш", pkey=PKEY))["rows"]}
        self.assertEqual(st, {"s-title": "work", "s-ask": "you"})
        self.p.finish_turn(self.p.live["s-title"], "⏹")
        # no more than FIND_MAX, and it says there is more
        rows[:] = [{"sid": "s%03d" % n, "pkey": PKEY, "title": "кэш %d" % n, "first": "", "last": now - n} for n in range(70)]
        got = await self.p.api_find("кэш")
        self.assertEqual((len(got["rows"]), got["more"]), (self.p.FIND_MAX, True))
        self.assertIn("find", PW.CAPS)

    async def test_find_said(self):
        """Search over everything, step И1 (Q187): what was said and the documents, from the index the child keeps —
        grouped by task, the owner's words alone when asked, a hidden project out; a found place opens the chat
        there, the rest of it comes in chunks after; a document opens by its project, without a session."""
        if not IX.has_fts():
            self.skipTest("this Python's SQLite has no FTS5 with trigrams")
        pkey, sid, sid2 = "-Users-x-search", "aaaaaaaa-0000-0000-0000-000000000001", "aaaaaaaa-0000-0000-0000-000000000002"
        root = TMP / "searchproj"
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "docs" / "notes.md").write_text("# Заметки\n\nMemoryMax ставим через drop-in.\n", encoding="utf-8")
        self.store.set_topic(pkey, str(root), "searchproj", 77)
        tdir = pultd.CLAUDE_PROJECTS / pkey
        tdir.mkdir(parents=True, exist_ok=True)
        line = lambda kind, text, ts: json.dumps({"type": kind, "timestamp": ts, "message": {"role": kind, "content": text if kind == "user" else [{"type": "text", "text": text}]}}, ensure_ascii=False) + "\n"
        words = [line("user", "Сообщение %d о погоде" % n, "2026-11-10T09:%02d:00Z" % n) for n in range(30)]
        words += [line("user", "Поставь MemoryMax на гейтвей", "2026-11-10T10:00:00Z"),
                  line("assistant", "Повесил MemoryMax=1200M отдельным drop-in файлом.", "2026-11-10T10:00:05Z")]
        words += [line("assistant", "Ответ %d после" % n, "2026-11-10T11:%02d:00Z" % n) for n in range(30)]
        (tdir / (sid + ".jsonl")).write_text("".join(words), encoding="utf-8")
        (tdir / (sid2 + ".jsonl")).write_text(line("assistant", "Тут тоже про memorymax", "2026-11-09T10:00:00Z"), encoding="utf-8")

        async def index():
            return [{"sid": sid, "pkey": pkey, "title": "Обновление сервера", "first": "", "last": time.time()}]
        self.p.task_index = index
        what = await self.p.search_what()
        self.assertIn({"pkey": pkey, "path": str(root)}, what["projects"])
        self.assertEqual(what["roots"][0], str(pultd.CLAUDE_PROJECTS))
        self.p.search.write_what(what)
        self.assertEqual(os.stat(pultd.HOME / IX.WHAT_NAME).st_mode & 0o777, 0o600) if os.name == "posix" else None
        IX.Indexer(pultd.HOME).round(docs=True)
        got = await self.p.api_find("memorymax")
        self.assertEqual(got["rows"], [])                                            # no title has it
        self.assertEqual([(g["sid"], g["n"], g["who"]) for g in got["said"]], [(sid, 2, "Claude"), (sid2, 1, "Claude")])
        g = got["said"][0]
        self.assertEqual((g["project"], g["title"]), ("searchproj", "Обновление сервера"))
        self.assertEqual([x["me"] for x in g["places"]], [False, True])               # the newest first
        self.assertIn("MemoryMax=1200M", g["places"][0]["snip"])
        self.assertEqual(got["said"][1]["title"], "—")                                # a task Pult knows nothing of
        self.assertEqual(got["docs"], [{"pkey": pkey, "project": "searchproj", "p": "docs/notes.md", "n": 1,
                                        "places": [{"line": 3, "ts": got["docs"][0]["places"][0]["ts"], "snip": "…MemoryMax ставим через drop-in."}]}])
        self.assertTrue(got["index"]["ready"] is False and got["index"]["last"] is None)   # the child keeps those
        self.assertEqual([len(g["places"]) for g in (await self.p.api_find("memorymax", mine=True))["said"]], [1])
        self.store.set_hide(pkey, True)
        self.assertEqual((await self.p.api_find("memorymax"))["said"], [])
        self.assertEqual(len((await self.p.api_find("memorymax", pkey=pkey))["said"]), 2)
        self.store.set_hide(pkey, False)
        # the chat opened at a place: the page ends with its line — the place marked — and the next one goes on
        at = g["places"][1]["at"]
        page = (await self.p.api_session(sid, at=at))["page"]
        hit = [i for i in page["items"] if i.get("hit")]
        self.assertEqual([(i["k"], i["text"]) for i in hit], [("user", "Поставь MemoryMax на гейтвей")])
        self.assertEqual(page["items"][-1]["text"], "Ответ 29 после")                 # small: all of it in one go
        self.assertTrue(page["tail"])
        self.assertEqual(page["end"], (tdir / (sid + ".jsonl")).stat().st_size)
        self.assertIsNone(page["before"])
        # in chunks: the page after a place, as big as asked, until the chat's end
        path = str(tdir / (sid + ".jsonl"))
        nxt = PW.forward_page(path, at, page=400, want=3)
        self.assertFalse(nxt["tail"])
        self.assertEqual(nxt["items"][0]["text"], "Поставь MemoryMax на гейтвей")
        n, end = 0, at
        while True:
            part = (await self.p.api_session(sid, fwd=end))["page"]
            n += len(part["items"])
            end = part["end"]
            if part["tail"]:
                break
        self.assertEqual((n, end), (32, os.path.getsize(path)))
        with open(path, "a", encoding="utf-8") as f:                                   # a line being written: not the chat's yet
            f.write('{"type": "assistant", "message": {"content": [{"type": "text", "text": "пол')
        last = PW.forward_page(path, end)
        self.assertEqual((last["items"], last["end"], last["tail"]), ([], end, True))
        # a place no longer there: the chat as usual
        self.assertIsNone(PW.page_at(path, os.path.getsize(path) - 3))
        gone = (await self.p.api_session(sid, at=10 ** 9))["page"]
        self.assertTrue(gone["items"] and gone["tail"])                             # … at its end, nothing below to read
        # a found document opens by its project, the session's rules kept
        f = await self.p.api_file(pkey=pkey, p="docs/notes.md")
        self.assertEqual((f["p"], f["kind"]), ("docs/notes.md", "md"))
        with self.assertRaises(ValueError):
            await self.p.api_file(pkey=pkey, p="../../etc/passwd")
        with self.assertRaises(ValueError):
            await self.p.api_file(pkey="-Users-x-nowhere", p="a.md")
        with self.assertRaises(ValueError):                                       # a key is no way to any folder
            await self.p.api_file(pkey="-", p="etc/hosts")
        with self.assertRaises(ValueError):
            await self.p.api_file(pkey=PKEY, p="README.md")                         # a project the search doesn't read
        # Settings → Search; off — no search in what was said, the index removed by the watch
        st = await self.p.api_search()
        self.assertEqual((st["on"], st["can"], st["running"], st["places"], st["tasks"], st["docs"]), (True, True, False, 64, 2, 1))
        await self.p.api_prefs(search=False)
        self.assertEqual((await self.p.api_find("memorymax"))["index"], {"off": True})
        with self.assertRaises(ValueError):
            await self.p.api_search_rebuild()
        await self.p.api_prefs(search=True)
        self.assertIn("said", PW.CAPS)

    async def test_silent_turn(self):
        """A turn with no step and no word for 15 minutes is "silent" for the app — unless a tool is still out, a
        background task runs or the owner is asked; and when Claude Code itself calls the session idle, the turn's end
        never came: it is closed by the transcript's last words (review 2026-11-11, D6; Q179)."""
        tp = TMP / "silent.jsonl"
        say = lambda *blocks: json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                                          "message": {"role": "assistant", "content": list(blocks)}})
        res = lambda i: json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": i, "content": "ok"}]}})
        use = lambda i: {"type": "tool_use", "id": i, "name": "Bash", "input": {"command": "make test"}}
        tp.write_text(say({"type": "text", "text": "Запускаю проверки."}, use("t1")) + "\n")
        self.assertTrue(pultd.tool_running(str(tp)))                  # a command still out: at work
        tp.write_text(say(use("t1")) + "\n" + res("t1") + "\n")
        self.assertFalse(pultd.tool_running(str(tp)))                 # it came back; Claude thinks — or hangs
        tp.write_text(say(use("t1"), use("t2")) + "\n" + res("t1") + "\n")
        self.assertTrue(pultd.tool_running(str(tp)))                  # one of two still out
        tp.write_text(say({"type": "text", "text": "Готово: всё зелёное."}) + "\n")
        self.assertFalse(pultd.tool_running(str(tp)))
        self.assertTrue(pultd.tool_running(str(TMP / "none.jsonl")))  # unknown — no mark
        lv = self.p.live_of(SID, PKEY)
        lv.transcript = str(tp)
        t = self.p.start_turn(lv, "сделай")
        agents = []

        async def fake_agents():
            return agents
        self.p.agents = fake_agents
        await self.p.silence(lv, t)
        self.assertIsNone(t.silent)                                   # it has only begun
        t.last = t.started = time.time() - 16 * 60
        tp.write_text(say(use("t1")) + "\n")
        await self.p.silence(lv, t)
        self.assertIsNone(t.silent)                                   # a long command
        tp.write_text(say(use("t1")) + "\n" + res("t1") + "\n")
        lv.bg = [{"id": "b1", "type": "shell"}]
        await self.p.silence(lv, t)
        self.assertIsNone(t.silent)                                   # a background task runs
        lv.bg = []
        req = pultd.Req(SID, "Bash", {"command": "ls"}, None)
        lv.pending[req.rid] = req
        await self.p.silence(lv, t)
        self.assertIsNone(t.silent)                                   # it waits for the owner
        lv.pending.clear()
        t.heard = time.time() - 60
        await self.p.silence(lv, t)
        self.assertIsNone(t.silent)                                   # it said something a minute ago
        t.heard = 0.0
        await self.p.silence(lv, t)
        self.assertAlmostEqual(t.silent, t.last, delta=1)
        self.assertAlmostEqual(self.p.live_item(lv)["silent"], t.last, delta=1)
        self.assertIsNotNone(lv.turn)                                 # nothing is stopped: Claude Code says nothing of it
        # Claude Code calls it busy — the mark stays; a step — the mark goes
        agents[:] = [{"sessionId": SID, "status": "busy"}]
        t.idle_asked = 0.0
        await self.p.silence(lv, t)
        self.assertIsNotNone(lv.turn)
        t.last = time.time()
        await self.p.silence(lv, t)
        self.assertIsNone(t.silent)
        # idle there, a turn here: its end never came — closed by its last words, an outcome like any other
        t.last = time.time() - 16 * 60
        tp.write_text(say({"type": "text", "text": "Готово: проверки зелёные. Выкладывать?"}) + "\n")
        agents[:] = [{"sessionId": SID, "status": "idle"}]
        t.idle_asked = 0.0
        await self.p.silence(lv, t)
        self.assertIsNone(lv.turn)
        await until(lambda: self.p.attn.rec.get(SID, {}).get("line"))
        r = self.p.attn.rec[SID]
        self.assertEqual((r["fail"], r["line"]), (None, "Готово: проверки зелёные."))
        # ... and with nothing said in it — as cut short, "Go on" ready
        t = self.p.start_turn(lv, "ещё")
        t.last = t.started = time.time() - 16 * 60
        tp.write_text(res("t9") + "\n")
        await self.p.silence(lv, t)
        await until(lambda: self.p.attn.rec.get(SID, {}).get("fail") == "silent")
        self.assertEqual(self.p.attn.rec[SID]["replies"], ["Продолжай"])

    async def test_waiting_for_your_move(self):
        """What waits for the owner's move, for the app's count on Home's tab and the line in a task (review
        2026-11-11, UX1): questions, permissions, outcomes that need the owner or broke off — no plain reports, nothing
        put away, no session that has gone on; the task open now is left out of `others`."""
        self.assertEqual(await self.p.api_waiting(), {"n": 0, "others": 0, "top": None})
        now = time.time()
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 55)
        self.p.attn.finished("s-you", PKEY, 5, "", "Выбери вариант", True, now=now - 300)
        self.p.attn.finished("s-fail", PKEY, 5, "", "Оборвалось", True, fail="process", now=now - 200)
        self.p.attn.finished("s-report", PKEY, 5, "", "Отчёт", False, now=now - 100)
        self.p.attn.finished("s-seen", PKEY, 5, "", "Убрано", True, now=now - 50)
        self.p.attn.rec["s-seen"]["seen"] = True
        self.p.attn.finished("s-goes", PKEY, 5, "", "Уже идёт дальше", True, now=now - 40)
        self.p.start_turn(self.p.live_of("s-goes", PKEY), "ещё")
        got = await self.p.api_waiting()
        self.assertEqual((got["n"], got["others"]), (2, 2))
        self.assertEqual(got["top"], {"sid": "s-fail", "project": "proj", "what": "fail", "ts": now - 200})
        req = pultd.Req("s-ask", "AskUserQuestion", {"questions": [{"question": "Да?", "options": [{"label": "Да"}]}]}, None)
        self.p.req_by_rid[req.rid] = req
        self.p.live_of("s-ask", PKEY)
        got = await self.p.api_waiting(but="s-fail")
        self.assertEqual((got["n"], got["others"], got["top"]["sid"], got["top"]["what"]), (3, 2, "s-ask", "ask"))
        perm = pultd.Req("s-you", "Bash", {"command": "ls"}, None)       # a session with an outcome and a request: one task
        self.p.req_by_rid[perm.rid] = perm
        self.assertEqual((await self.p.api_waiting())["n"], 3)
        self.assertEqual((await self.p.api_waiting(but="s-ask"))["others"], 2)
        self.p.req_by_rid.clear()
        self.p.finish_turn(self.p.live["s-goes"], "⏹")
        self.assertIn("waiting", PW.CAPS)

    async def test_loops_are_looked_after(self):
        """An error in one of the daemon's own loops starts that loop again instead of ending the daemon with every
        session it runs; the journal says where it broke (review 2026-11-11, D11). A loop that ends by itself is done."""
        runs, naps = [], []

        async def loop():
            runs.append(len(runs))
            if len(runs) < 3:
                raise RuntimeError("сломалось %d" % len(runs))
            return "ended"

        async def nap(s):
            naps.append(s)
        with mock.patch.object(pultd.asyncio, "sleep", nap), mock.patch.object(pultd, "log") as lg:
            self.assertEqual(await pultd.forever("the attention watch", loop), "ended")
        self.assertEqual((len(runs), naps), (3, [1, 2]))
        said = [c.args[0] for c in lg.call_args_list]
        self.assertTrue(said[0].startswith("the attention watch stopped by an error — started again in 1 s\nTraceback"), said[0])
        self.assertIn("RuntimeError: сломалось 1", said[0])
        self.assertIn("in loop", said[0])                              # where it broke

        async def stopped():
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):                # Pult stopping is no error
            await pultd.forever("the queue", stopped)
        with mock.patch.object(pultd, "log") as lg:
            try:
                raise ValueError("никто не ждал")
            except ValueError as e:
                pultd.task_error(None, {"message": "Task exception was never retrieved", "exception": e})
        self.assertIn("a task broke: Task exception was never retrieved\nTraceback", lg.call_args.args[0])
        self.assertIn("ValueError: никто не ждал", lg.call_args.args[0])
        # the journal knows of turns: when one began and how it ended (D17)
        lv = self.p.live_of(SID, PKEY)
        with mock.patch.object(pultd, "log", wraps=pultd.log) as lg:
            self.p.start_turn(lv, "сделай")
            lv.turn.n = 4
            self.p.finish_turn(lv, "✔️")
        said = [c.args[0] for c in lg.call_args_list if c.args and str(c.args[0]).startswith("turn ")]
        self.assertEqual(said[0], "turn %s: begins" % SID[:8])
        self.assertTrue(said[1].startswith("turn %s: ends ✔️ — " % SID[:8]) and said[1].endswith("4 step(s)"), said[1])

    async def test_send_docs_one_sound(self):
        """Several files of one `pult send` ring once, not once each (review 2026-11-11, T21)."""
        d = TMP / "many"
        d.mkdir(exist_ok=True)
        paths = []
        for n in range(3):
            (d / ("f%d.txt" % n)).write_text("x")
            paths.append(str(d / ("f%d.txt" % n)))
        got = await self.p.send_docs(SID, PKEY, paths, caption="три файла")
        self.assertEqual(len(got["sent"]), 3)
        docs = self.fake.of("sendDocument")[-3:]
        self.assertEqual([x["disable_notification"] for x in docs], ["false", "true", "true"])
        with mock.patch.object(self.p, "quiet_now", lambda now=None: True):
            await self.p.send_docs(SID, PKEY, paths[:1])
        self.assertEqual(self.fake.of("sendDocument")[-1]["disable_notification"], "true")

    async def test_pager_when_it_calls(self):
        """When Telegram calls (review 2026-11-11, block 2; the owner's answers Q175, Q176): what ended with the app
        on the screen is called about five minutes after the app left, and only if it still waits; quiet hours take
        the sound away, but not an alert's; a question left unanswered is called about again at 30 minutes and at 2
        hours and the reminders go with the answer; once a day — a summary of all that waits."""
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        self.p._procs = (time.monotonic() + 1e6, None)
        self.assertEqual({k: pultd.PREFS[k] for k in ("page_delay", "remind")}, {"page_delay": 5, "remind": True})
        lv = self.p.live_of(SID, PKEY)
        sends = lambda: len(self.fake.of("sendMessage"))
        await self.p.send(PKEY, "тема есть")                           # the project's topic, with its own first words
        await asyncio.sleep(0.2)
        # --- ended with the app on the screen
        await self.p.api_presence(True)
        self.p.outcome(lv, None, "Готово. Какой вариант берём?")
        r = self.p.attn.rec[SID]
        self.assertTrue(r.get("app"))
        r["model"] = True
        await self.p.api_presence(False)
        n = sends()
        await self.p.page_due()
        self.assertEqual(sends(), n)                                   # just left the app: not under the hand
        self.p.app_seen = time.time() - 4 * 60
        await self.p.page_due()
        self.assertEqual(sends(), n)
        self.p.app_seen = time.time() - 5 * 60 - 1
        await self.p.page_due()
        self.assertEqual(sends(), n + 1)                               # five minutes on, and it still waits
        self.assertTrue(self.fake.of("sendMessage")[-1]["text"].startswith("🟠"))
        # put away meanwhile — no call at all; ended with the app off the screen — at once, as before
        self.p.outcome(lv, None, "Ещё вопрос: выкладывать?")
        self.assertFalse(self.p.attn.rec[SID].get("app"))
        self.p.attn.rec[SID]["model"] = True
        await self.p.page_due()
        self.assertEqual(sends(), n + 2)
        await self.p.api_presence(True)
        self.p.outcome(lv, None, "И ещё один")
        self.p.attn.rec[SID]["model"] = True
        await self.p.api_presence(False)
        await self.p.api_seen(SID)
        self.p.app_seen = time.time() - 600
        await self.p.page_due()
        self.assertEqual(sends(), n + 2)
        # the delay is the owner's to set: 0 — at once
        await self.p.api_prefs(page_delay=0)
        await self.p.api_presence(True)
        self.p.outcome(lv, None, "Без отсрочки")
        self.p.attn.rec[SID]["model"] = True
        await self.p.api_presence(False)
        await self.p.page_due()
        self.assertEqual(sends(), n + 3)
        await self.p.api_seen(SID)
        # --- quiet hours: no sound, but for an alert
        night = time.mktime(time.localtime()[:3] + (2, 30, 0) + time.localtime()[6:])
        noon = time.mktime(time.localtime()[:3] + (12, 0, 0) + time.localtime()[6:])
        self.assertFalse(self.p.quiet_now(night))                      # none set (the checks' default)
        await self.p.api_prefs(quiet=[23, 8])
        self.assertEqual([self.p.quiet_now(x) for x in (night, noon)], [True, False])
        self.assertTrue(self.p.quiet_now(time.mktime(time.localtime()[:3] + (23, 5, 0) + time.localtime()[6:])))
        self.assertFalse(self.p.quiet_now(time.mktime(time.localtime()[:3] + (8, 0, 0) + time.localtime()[6:])))
        with mock.patch.object(self.p, "quiet_now", lambda now=None: True):
            await self.p.send(PKEY, "ночной вызов", notify=True)
            self.assertEqual(self.fake.of("sendMessage")[-1]["disable_notification"], "true")
            await self.p.send(PKEY, "вход из новой сети", notify=True, urgent=True)
            self.assertEqual(self.fake.of("sendMessage")[-1]["disable_notification"], "false")
        with mock.patch.object(self.p, "quiet_now", lambda now=None: False):
            await self.p.send(PKEY, "дневной вызов", notify=True)
            self.assertEqual(self.fake.of("sendMessage")[-1]["disable_notification"], "false")
        for bad in ([23, 23], [25, 8], "ночью", [23], [True, 8]):
            await self.p.api_prefs(quiet=bad)
            self.assertEqual(self.p.prefs()["quiet"], [23, 8], bad)
        await self.p.api_prefs(quiet=None)
        # --- a question left unanswered: called about again at 30 minutes and at 2 hours
        req = pultd.Req(SID, "AskUserQuestion", {"questions": [{"question": "Выкладывать?", "options": [{"label": "Да"}, {"label": "Нет"}]}]}, None)
        self.p.req_by_rid[req.rid] = req
        lv.pending[req.rid] = req
        await self.p.page_due()
        self.assertTrue(req.paged and req.msgs)
        n = sends()
        await self.p.page_due()
        self.assertEqual((sends(), req.reminded), (n, 0))
        req.ts = time.time() - 31 * 60
        await self.p.page_due()
        self.assertEqual((sends(), req.reminded, len(req.nags)), (n + 1, 1, 1))
        nag = self.fake.of("sendMessage")[-1]
        self.assertIn("всё ещё ждёт твоего ответа — 31 мин", nag["text"])
        self.assertEqual(json.loads(nag["reply_parameters"])["message_id"], req.msgs[0][0])
        await self.p.page_due()
        self.assertEqual(sends(), n + 1)                               # once per mark
        req.ts = time.time() - 3 * 3600
        await self.p.page_due()
        self.assertEqual((sends(), req.reminded), (n + 2, 2))
        await self.p.page_due()
        self.assertEqual(sends(), n + 2)                               # and no more after the last one
        # both marks passed while the owner was here: one reminder when they leave, not two
        late = pultd.Req(SID, "Bash", {"command": "make deploy"}, None)
        late.paged, late.ts = True, time.time() - 3 * 3600
        self.p.req_by_rid[late.rid] = late
        await self.p.page_due()
        self.assertEqual((sends(), late.reminded), (n + 3, 2))
        await self.p.api_prefs(remind=False)
        other = pultd.Req(SID, "Bash", {"command": "ls"}, None)
        other.paged, other.ts = True, time.time() - 3 * 3600
        self.p.req_by_rid[other.rid] = other
        await self.p.page_due()
        self.assertEqual((sends(), other.reminded), (n + 3, 0))
        for x in (req, late, other):
            self.p.req_by_rid.pop(x.rid, None)
        lv.pending.clear()
        await self.p.api_prefs(remind=True)
        # --- the day's summary
        self.assertIsNone(self.p.digest_text())                        # nothing waits: nothing to say
        self.assertFalse(await self.p.digest_due())                    # none asked for (the checks' default)
        now = time.time()
        self.p.attn.rec.clear()
        self.p.attn.finished("s-a1", PKEY, 5, "", "Нужен ответ про кэш", True, now=now - 3 * 86400)
        self.p.attn.finished("s-a2", PKEY, 5, "", "Упало", True, fail="process", now=now - 7200)
        self.p.attn.finished("s-b1", "-Users-x-other", 5, "", "Выбери вариант", True, now=now - 600)
        self.p.attn.finished("s-r1", PKEY, 5, "", "Отчёт готов", False, now=now - 600)
        self.p.attn.finished("s-old", PKEY, 5, "", "Убрано", True, now=now - 600)
        self.p.attn.rec["s-old"]["seen"] = True
        text, loud = self.p.digest_text(now)
        self.assertEqual(text.split("\n"), ["🟠 <b>Твой ход: 3</b> · проектов: 2", "proj — 2 · other — 1",
                                            "Самое старое ждёт 3 дн.", "Отчётов без «Понятно»: 1"])
        self.assertTrue(loud)
        self.p.attn.rec["s-a1"]["ts"] = now - 5 * 3600 - 120
        self.assertIn("Самое старое ждёт 5 ч", self.p.digest_text(now)[0])
        for sid in ("s-a1", "s-a2", "s-b1"):
            self.p.attn.rec[sid]["seen"] = True
        self.assertEqual(self.p.digest_text(now), ("Отчётов без «Понятно»: 1", False))   # reports alone: no sound
        self.p.attn.rec["s-b1"]["seen"] = False
        at9 = time.mktime(time.localtime()[:3] + (9, 0, 30) + time.localtime()[6:])
        await self.p.api_prefs(digest=9)
        n = sends()
        self.assertFalse(await self.p.digest_due(at9 - 3600))          # before its hour
        self.assertFalse(await self.p.digest_due(at9 + 7 * 3600))      # the computer was off all morning: not that day
        self.assertEqual(sends(), n)
        self.assertTrue(await self.p.digest_due(at9))
        msg = self.fake.of("sendMessage")[-1]
        self.assertTrue(msg["text"].startswith("🟠 <b>Твой ход: 1</b> · проектов: 1\nother — 1"), msg["text"])
        self.assertNotIn("message_thread_id", msg)                     # General
        self.assertIn("Открыть Пульт", msg["reply_markup"])
        self.assertEqual(msg["disable_notification"], "false")
        self.assertFalse(await self.p.digest_due(at9 + 600))           # once a day
        self.assertEqual(sends(), n + 1)
        self.store.put("digest_day", None)
        await self.p.api_prefs(quiet=[23, 10])
        self.assertFalse(await self.p.digest_due(at9))                 # still the quiet hours: it waits for their end
        self.assertTrue(await self.p.digest_due(at9 + 3600))
        self.store.put("digest_day", None)
        await self.p.api_prefs(quiet=None, digest=None)
        self.assertFalse(await self.p.digest_due(at9))
        for bad in (24, -1, "9", True):
            await self.p.api_prefs(digest=bad)
            self.assertIsNone(self.p.prefs()["digest"], bad)

    async def test_turn_cut_short(self):
        """A session Pult runs is gone with its turn open — the process died, or Pult was restarted under it: the turn
        gets an outcome, it is the owner's move with "Go on" ready, and Telegram calls (review 2026-11-11, D5, D2).
        Before: "working" for 20 minutes more and a silent end; after a restart — nothing at all."""
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        self.p._procs = (time.monotonic() + 1e6, None)
        lv = self.p.live_of(SID, PKEY)
        lv.driven = True
        self.p.start_turn(lv, "сделай отчёт")
        self.assertEqual(list(self.store.get("turns_open")), [SID])
        self.p.driven[SID] = object()                     # its process still runs: nothing is lost
        self.assertFalse(self.p.turn_lost(SID, "process"))
        self.assertIsNotNone(lv.turn)
        del self.p.driven[SID]
        self.assertTrue(self.p.turn_lost(SID, "process"))
        await until(lambda: self.p.attn.rec.get(SID, {}).get("fail") == "process")
        r = self.p.attn.rec[SID]
        self.assertEqual((r["line"], r["replies"], r["you"], lv.turn), ("процесс агента остановился посреди хода", ["Продолжай"], True, None))
        self.assertEqual(self.store.get("turns_open"), {})
        self.assertFalse(self.p.turn_lost(SID, "process"))          # once
        await self.p.page_due()
        page = self.fake.of("sendMessage")[-1]
        self.assertTrue(page["text"].startswith("⚠️ "), page["text"])
        self.assertIn("процесс агента остановился посреди хода", page["text"])
        self.assertIn("r:%s:0" % SID, page["reply_markup"])
        # a turn that ended by itself leaves nothing behind
        self.p.start_turn(lv, "ещё")
        self.p.finish_turn(lv, "✔️")
        self.assertEqual(self.store.get("turns_open"), {})
        # a tab's turn is not Pult's to lose: its process lives without the daemon
        lv.driven = False
        self.p.start_turn(lv, "во вкладке")
        self.assertEqual(self.store.get("turns_open"), {})
        self.p.finish_turn(lv, "✔️")
        # Pult restarted under a running turn: the new daemon says so
        lv.driven = True
        self.p.start_turn(lv, "долгая задача")
        p2 = pultd.Pult(self.p.env, self.p.tg, self.store)
        p2._procs = (time.monotonic() + 1e6, None)
        self.assertEqual(list(p2.open_turns), [SID])
        await p2.after_restart()
        await until(lambda: p2.attn.rec.get(SID, {}).get("fail") == "restart")
        self.assertEqual(p2.attn.rec[SID]["line"], "оборвано перезапуском Пульта")
        self.assertFalse(p2.attn.rec[SID].get("paged"))
        self.assertEqual(self.store.get("turns_open"), {})
        self.p.finish_turn(lv, "⏹")

    async def test_pager_requests_and_limit(self):
        # as a pager, a permission request waits in the app while the owner is at the computer and is posted once
        # they leave; a turn broken off by the usage limit is paged with "continue at …", which schedules the
        # word "continue" for the reset and says it then
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent",
                          PULT_FORCE_AWAY="0")
        self.p._procs = (time.monotonic() + 1e6, None)
        hook = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "make deploy"}), wait=False)
        await until(lambda: self.p.req_by_rid)
        await asyncio.sleep(0.2)
        self.assertFalse(any("make deploy" in t for t in self.texts()))
        self.p.env["PULT_FORCE_AWAY"] = "1"
        await self.p.page_due()
        self.assertTrue(any("make deploy" in t for t in self.texts()))
        rid = next(iter(self.p.req_by_rid))
        await self.p.on_callback({"id": "c2", "from": {"id": OWNER}, "data": "p:%s:y" % rid})
        await hook.wait()
        reset = time.time() + 3600
        reading = [{"kind": "session", "percent": 100, "resets_at": reset}]       # what get_usage says now

        async def fake_usage(force=False):                    # Claude Code itself is never asked here
            if isinstance(reading[0], Exception):
                raise reading[0]
            self.p._usage = {"limits": list(reading), "ts": time.time()}
            return self.p._usage
        self.p.usage = fake_usage
        self.p._usage = {"limits": list(reading), "ts": time.time()}
        await run_hook(ev("UserPromptSubmit", prompt="Дальше"))
        await run_hook(ev("StopFailure", error="rate_limit", last_assistant_message="Limit reached"))
        await until(lambda: (self.p.attn.rec.get(SID) or {}).get("fail") == "rate_limit")
        await self.p.page_due()
        page = self.fake.of("sendMessage")[-1]
        self.assertTrue(page["text"].startswith("⚠️ <b>Дальше</b>\nупёрся в лимит подписки"), page["text"])
        self.assertIn('"z:%s"' % SID, page["reply_markup"])
        self.assertIn("Продолжить в " + time.strftime("%H:%M", time.localtime(reset + 60)), page["reply_markup"])
        call = self.p.attn.rec[SID]["page"]
        await self.p.on_callback({"id": "c3", "from": {"id": OWNER}, "data": "z:" + SID})
        self.assertAlmostEqual(self.p.attn.resume[SID], reset + 60, delta=1)
        hm = time.strftime("%H:%M", time.localtime(self.p.attn.resume[SID]))
        await until(lambda: any(t.startswith("✔️ <b>Дальше</b> · ") and t.endswith("\n→ Продолжу в " + hm)
                                for t in self.texts("editMessageText")))
        self.assertIsNone(self.p.attn.rec[SID]["page"])          # decided: "continue" later won't redo the call
        self.assertEqual((await self.p.api_overview())["usage_pct"], 100)
        # the limit stops the session again before the reset — a background agent ending wakes it, or the owner's own
        # "go on": the continue they asked for stays (2026-11-15, 2026-11-29: it was gone without a word), and
        # Telegram doesn't call about each of them (2026-12-03: four calls in 20 minutes)
        first, calls = self.p.attn.rec[SID]["ts"], len(self.fake.of("sendMessage"))
        await run_hook(ev("UserPromptSubmit", prompt="продолжай"))
        await run_hook(ev("StopFailure", error="rate_limit", last_assistant_message="Limit reached"))
        await until(lambda: self.p.attn.rec[SID]["ts"] != first and self.p.attn.rec[SID].get("fail") == "rate_limit")
        self.assertAlmostEqual(self.p.attn.resume[SID], reset + 60, delta=1)
        await self.p.page_due()
        self.assertEqual(len(self.fake.of("sendMessage")), calls)
        self.assertEqual((await self.p.api_session(SID))["outcome"]["resume"], self.p.attn.resume[SID])
        sent = []

        async def fake_send(sid, text, fork=False, files=None):
            sent.append((sid, text))
            self.p.mark_seen(sid, text)                         # as api_send ends: a call still open folds with the words
            return {"ok": True, "how": "resume"}
        with mock.patch.object(self.p, "api_send", fake_send):
            # its time comes and the limit still holds (the reset late, another limit): it moves to that reset
            later = time.time() + 1800
            reading[0] = {"kind": "session", "percent": 100, "resets_at": later}
            self.p.attn.resume[SID] = time.time() - 1
            await self.p.resume_due()
            self.assertEqual(sent, [])
            self.assertAlmostEqual(self.p.attn.resume[SID], later + 60, delta=1)
            # used up and naming no reset: Pult looks again in RESUME_CHECK
            reading[0] = {"kind": "session", "percent": 100, "resets_at": None}
            self.p.attn.resume[SID] = time.time() - 1
            await self.p.resume_due()
            self.assertAlmostEqual(self.p.attn.resume[SID], time.time() + pultd.RESUME_CHECK, delta=2)
            # free by then: "continue" goes
            reading[0] = {"kind": "session", "percent": 0, "resets_at": None}
            self.p.attn.resume[SID] = time.time() - 1
            await self.p.resume_due()
            self.assertEqual(sent, [(SID, pultd.CONTINUE)])
            self.assertEqual(self.p.attn.resume, {})
            # no reading at all (get_usage is experimental): it goes as it was set
            reading[0] = RuntimeError("get_usage changed")
            self.p.attn.resume[SID] = time.time() - 1
            await self.p.resume_due()
            self.assertEqual(sent, [(SID, pultd.CONTINUE)] * 2)
            self.assertEqual(self.p.attn.resume, {})
            # the 2026-12-04 case: the window has reset and not begun anew — 0 %, no reset time. The tap went "don't
            # know when the limit resets"; now it reads the limits and goes on at once
            reading[0] = {"kind": "session", "percent": 0, "resets_at": None}
            self.p.attn.rec[SID]["page"] = call                 # its call in Telegram still has the button
            res = await self.p.api_resume_at(SID, 0)
            self.assertEqual((res["now"], res["at"]), (True, None))
            self.assertEqual(sent[-1], (SID, pultd.CONTINUE))
            self.assertEqual(self.p.attn.resume, {})
            await until(lambda: any(t.endswith("\n→ Лимит свободен — продолжаю") for t in self.texts("editMessageText")))
            self.assertIsNone(self.p.attn.rec[SID]["page"])
            self.assertFalse(any("Continue where" in t for t in self.texts("editMessageText")))
            # used up with no reset named, or no reading: not "don't know" either — it looks again in RESUME_CHECK
            reading[0] = RuntimeError("get_usage changed")
            self.p._usage = None
            res = await self.p.api_resume_at(SID, 0)
            self.assertAlmostEqual(res["at"], time.time() + pultd.RESUME_CHECK, delta=2)
            await self.p.api_resume_at(SID, None)
        self.assertEqual(self.p.attn.resume, {})
        # a turn that ends well makes a continue still set moot
        self.p.attn.resume[SID] = time.time() + 600
        self.p.attn.finished(SID, PKEY, 5, "Готово.", "Готово.", waits=True)
        self.assertEqual(self.p.attn.resume, {})
        # the topic's pinned card shows who waits
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        self.p.attn.rec[SID]["seen"] = False
        await self.p.cards_status()
        await until(lambda: any(t.startswith("<b>🟠 ждут тебя: 1") for t in self.sent()))
        # with a current session the status stays the first line: the pinned bar shows only that one
        self.p.set_focus(PKEY, SID)
        await until(lambda: any(t.startswith("<b>🟠 ждут тебя: 1") and "\n🎯 Сейчас: " in t for t in self.texts("editMessageText")))

    async def test_catchup(self):
        # "While you were away": the app comes back after an hour or more — the turns since, what is behind (put away
        # by the owner), what waits for them — a report as much as a question (2026-10-30)
        self.p._procs = (time.monotonic() + 1e6, None)
        self.p.app_seen = time.time() - 2 * 3600
        other, third = "99999999-2222-3333-4444-555555555555", "99999999-3333-3333-4444-555555555555"
        self.p.attn.finished(SID, PKEY, 30, "", "Отчёт готов.", waits=True, now=time.time() - 3000)
        self.p.attn.finished(third, PKEY, 30, "", "Собираю в фоне.", waits=False, now=time.time() - 2000)   # Claude goes on
        self.p.attn.finished(other, PKEY, 30, "", "Нужен выбор.", waits=True)
        self.assertIsNone((await self.p.api_overview())["catchup"])
        await self.p.api_presence(True)
        c = (await self.p.api_overview())["catchup"]
        self.assertEqual((c["turns"], c["projects"], c["done"], c["mine"]), (3, 1, 1, 2))     # the report waits too
        await self.p.api_seen(SID)
        c = (await self.p.api_overview())["catchup"]
        self.assertEqual((c["turns"], c["projects"], c["done"], c["mine"]), (3, 1, 2, 1))
        self.assertEqual([(x["name"], x["line"], x["you"]) for x in c["lines"]], [("proj", "Нужен выбор.", True)])
        await self.p.api_presence(False)                                               # the visit is over
        self.assertIsNone((await self.p.api_overview())["catchup"])

    async def test_memory_api(self):
        reading = {"mem_total": 6 << 30, "mem_used": 5 << 30, "mem_scope": "limit"}
        with mock.patch.object(pult_os, "memory", return_value=reading):
            result = await self.p.api_memory()
        self.assertEqual({k: result[k] for k in reading}, reading)
        self.assertLess(abs(result["now"] - time.time()), 2)
        with mock.patch.object(pult_os, "memory", return_value=None):
            self.assertIsNone(await self.p.api_memory())

    async def test_power_messages(self):
        # the machine on its battery (2026-11-12): General hears it at 20 % by the notification mode and at 10 % with
        # sound whatever the mode, each once a discharge; the charger back after a warning — a quiet line; a machine
        # without a battery, or plugged in and never warned, says nothing
        self.p._machine_sys = "MacBook Air"

        def power(src, pct, left=None):
            self.p._power = (time.monotonic() + 1e6, {"src": src, "pct": pct, "charging": False, "left": left})
        self.p._power = (time.monotonic() + 1e6, None)
        self.assertIsNone(await self.p.power_due())
        power("batt", 64)
        self.assertIsNone(await self.p.power_due())
        power("ac", 100)
        self.assertIsNone(await self.p.power_due())
        power("batt", 19, 2400)
        self.assertEqual(await self.p.power_due(), "low")
        self.assertIsNone(await self.p.power_due())
        power("batt", 15)
        self.assertIsNone(await self.p.power_due())
        power("batt", 9, 900)
        with mock.patch.object(self.p, "mode", return_value="mac"):     # at the computer — and still with sound
            self.assertEqual(await self.p.power_due(), "crit")
        self.assertIsNone(await self.p.power_due())
        power("ac", 9)
        self.assertEqual(await self.p.power_due(), "back")
        self.assertIsNone(await self.p.power_due())
        msgs = self.fake.of("sendMessage")
        self.assertEqual(len(msgs), 3, msgs)
        low, crit, back = msgs
        self.assertIn("Заряд 19 %", low["text"])
        self.assertIn("40 мин", low["text"])
        self.assertIn("MacBook Air работает от батареи", low["text"])
        self.assertIn("Заряд 9 %", crit["text"])
        self.assertIn("усыпит MacBook Air", crit["text"])
        self.assertEqual(crit["disable_notification"], "false")              # with sound
        self.assertEqual(back["disable_notification"], "true")
        self.assertIn("зарядка подключена — 9 %", back["text"])
        self.assertTrue(all("message_thread_id" not in m for m in msgs))          # General
        power("batt", 8)                                    # straight under 10 %: only the last warning
        self.assertEqual(await self.p.power_due(), "crit")
        self.assertEqual(len(self.fake.of("sendMessage")), 4)

    async def test_machine_name_and_power_in_views(self):
        # Home gets the machine's name and where its power comes from; its tab — the estimate, cycles and capacity;
        # the owner's own name wins, "" gives the system's back; no battery — no power at all
        self.p._machine_sys = "MacBook Air"
        self.p._power = (time.monotonic() + 1e6, {"src": "batt", "pct": 71, "charging": False, "left": 72000})
        self.p._health = (time.monotonic() + 1e6, {"cycles": 221, "health": 87})
        d = await self.p.api_overview()
        self.assertEqual(d["machine"], "MacBook Air")
        self.assertEqual(d["power"], {"src": "batt", "pct": 71, "charging": False})
        ld = await self.p.api_load()
        self.assertEqual(ld["machine"], "MacBook Air")
        self.assertEqual(ld["power"], {"src": "batt", "pct": 71, "charging": False, "left": 72000, "cycles": 221, "health": 87})
        self.assertEqual((await self.p.api_prefs(machine="  Рабочий   ноутбук "))["machine"], "Рабочий ноутбук")
        self.assertEqual((await self.p.api_overview())["machine"], "Рабочий ноутбук")
        self.assertEqual((await self.p.api_settings())["machine"], {"name": "Рабочий ноутбук", "sys": "MacBook Air"})
        await self.p.api_prefs(machine="")
        self.assertEqual((await self.p.api_overview())["machine"], "MacBook Air")
        await self.p.api_prefs(machine=5)
        self.assertEqual((await self.p.api_overview())["machine"], "MacBook Air")
        self.p._power = (time.monotonic() + 1e6, None)
        self.assertIsNone((await self.p.api_overview())["power"])
        self.assertIsNone((await self.p.api_load())["power"])

    async def test_load_view(self):
        # the load view: the computer and each session with a claude process; a background task is found among the
        # processes by its command; `claude agents` first, then the hook's parent, then Pult's own children
        await run_hook(ev("UserPromptSubmit", prompt="Посчитай в фоне"))
        await run_hook(ev("Stop", last_assistant_message="Запустил", background_tasks=[
            {"id": "b1", "type": "shell", "status": "running", "description": "Тяжёлый расчёт", "command": HEAVY}]))
        other = "99999999-2222-3333-4444-555555555555"
        procs = fprocs()
        mac = {"cores": 8, "cpu": 40.0, "mem_total": 16 << 30, "mem_used": 8 << 30, "load": 3.04}
        self.p._procs = (time.monotonic() + 1e6, (procs, mac))
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "pid": 100, "cwd": "/Users/x/proj"},
                                                   {"sessionId": other, "pid": 200, "cwd": "/Users/x/other"}])
        ov = await self.p.api_overview()
        self.assertEqual(ov["load"]["claude"], {"n": 2, "cpu": round(124 / 8, 1) + round(0.1 / 8, 1),
                                                "mem": sum(d["mem"] for d in procs.values())})
        self.assertEqual((ov["load"]["cpu"], ov["load"]["load"]), (40.0, 3.0))
        d = await self.p.api_load()
        self.assertEqual([(r["sid"], r["state"], r["idle"]) for r in d["sessions"]], [(SID, "bg", False), (other, "idle", True)])
        self.assertEqual((d["sessions"][0]["title"], d["sessions"][1]["project"]), ("proj", "other"))
        d = await self.p.api_load(sid=SID)
        self.assertEqual(d["session"]["pid"], 100)
        self.assertEqual([(x["id"], x["found"], x["cpu"]) for x in d["tasks"]], [("b1", True, 12.5)])
        # `claude agents` missed them: the hook's parent (here — this test) and a claude Pult itself started
        self.p._agents = (time.monotonic() + 1e6, [])
        procs[os.getpid()] = fproc(1, CLAUDE, mem=1 << 20)
        three = "33333333-2222-3333-4444-555555555555"
        procs[300] = fproc(os.getpid(), CLAUDE + " --resume " + three)
        self.p.driven[three] = types.SimpleNamespace(path="/Users/x/three", busy=False, bg=set())
        try:
            d = await self.p.api_load()
        finally:
            self.p.driven.pop(three)
        self.assertEqual({r["sid"]: r["pid"] for r in d["sessions"]}, {SID: os.getpid(), three: 300})
        self.p._procs = (time.monotonic() + 1e6, None)                   # a system Pult can't read
        self.assertEqual(await self.p.api_load(), {"ok": False, "machine": "Test machine", "power": None})
        self.assertIsNone((await self.p.api_overview())["load"])

    async def test_tab(self):
        # a VS Code tab with Pult's wrapper introduced itself and reported its session → replies from Telegram and
        # from the app go straight into it; the turn for that message replies to the owner's message
        self.store.touch_session(SID, PKEY, path="/Users/x/proj")
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        r, w = await pultd.open_link(os.environ["PULT_SOCK"])
        w.write(b'{"op": "hello", "pid": 4242, "cwd": "/Users/x/proj", "sid": null, "version": "2.1.301"}\n')
        w.write(('{"op": "sid", "sid": "%s"}\n' % SID).encode())
        await w.drain()
        await until(lambda: self.p.tab_for(SID))
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "cwd": "/Users/x/proj"}])   # open on the Mac
        await self.p.continue_session(SID, "Проверь логи", 55, 77)
        got = json.loads(await asyncio.wait_for(r.readline(), 3))
        self.assertEqual((got["op"], got["text"]), ("send", "Проверь логи"))
        self.assertFalse(self.fake.buttons("f:"))                    # not a fork — straight into the tab
        await run_hook(ev("UserPromptSubmit", prompt="Проверь логи"))
        await until(lambda: self.fake.of("sendMessage"))
        turn = self.fake.of("sendMessage")[-1]
        self.assertEqual(json.loads(turn["reply_parameters"])["message_id"], 55)
        self.assertNotIn("Ты:", turn["text"])
        self.assertEqual(self.store.msg(55)["sid"], SID)
        self.assertTrue(self.p.live_item(self.p.live[SID])["tab"])
        await self.p.ask_target(self.store.topic(PKEY), "Ещё вопрос", 56, 77)    # "where to": this session is 💻
        kb = json.loads(self.fake.of("sendMessage")[-1]["reply_markup"])["inline_keyboard"]
        self.assertTrue(kb[0][0]["text"].startswith("💻 "), kb)
        res = await self.p.api_send(SID, "Ещё")
        self.assertEqual((res["ok"], res["how"], self.p.outbox[SID][-1]["id"]), (True, "tab", res["out"]))
        self.assertEqual(json.loads(await asyncio.wait_for(r.readline(), 3))["text"], "Ещё")
        # a message into a busy tab: Claude Code absorbs it into the running turn and the tab doesn't show it (2.1.301);
        # should no UserPromptSubmit claim it, the turn's result still replies to that message in Telegram
        await self.p.continue_session(SID, "А меня обновил?", 57, 77)
        self.assertEqual(json.loads(await asyncio.wait_for(r.readline(), 3))["text"], "А меня обновил?")
        self.assertEqual((self.p.outbox[SID][-1]["tg"], self.p.outbox[SID][-1]["react"]), (57, "✍"))   # 👀 once read
        await run_hook(ev("Stop", last_assistant_message="Да, обновил"))
        await until(lambda: any("Да, обновил" in d.get("text", "") for d in self.fake.of("sendMessage")))
        res = next(d for d in self.fake.of("sendMessage") if "Да, обновил" in d["text"])
        self.assertEqual(json.loads(res["reply_parameters"])["message_id"], 57)
        self.assertNotIn(SID, self.p.tab_expect)
        w.close()
        await until(lambda: not self.p.tabs)                       # the tab was closed — it can no longer be written to
        self.assertEqual(await self.p.api_send(SID, "снова"), {"ok": False, "need": "fork"})

    async def test_copy_why(self):
        # open on the computer without Pult's wrapper: the app is told why a message goes as a copy, read off the
        # session's process by the wrapper's own rules (a friend's tab on 2.1.310 got only "open in a tab", 2026-10-26)
        self.store.touch_session(SID, PKEY, path="/Users/x/proj")
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "Подбери камеру", ago=400) + "\n" + tline("assistant", "Подойдёт почти любая", ago=300) + "\n")
        ext ="/Users/x/.vscode/extensions/anthropic.claude-code-%s-darwin-arm64/resources/native-binary/claude"
        procs = {900: {"ppid": 1, "cmd": "claude --resume " + SID}}
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "pid": 900, "cwd": "/Users/x/proj"}])
        self.p._procs = (time.monotonic() + 1e6, (procs, {}))
        d = Path(tempfile.mkdtemp(dir=TMP))
        conf, off, editors = d / "tab.json", d / "tab-off", [d / "Code" / "User"]
        editors[0].mkdir(parents=True)
        why = lambda: self.p.api_send(SID, "Ещё")                   # noqa: E731
        with mock.patch.multiple(pultd, TAB_CONF=conf, TAB_OFF=off, EDITOR_DIRS=editors):
            self.assertEqual(await why(), {"ok": False, "need": "fork", "why": "terminal"})
            procs[900]["cmd"] = ext % "2.1.310" + " --output-format stream-json --input-format stream-json"
            self.assertEqual((await why())["why"], "nowrap")              # no wrapper line in VS Code
            (editors[0] / "settings.json").write_text('{"claudeCode.claudeProcessWrapper": "/x/%s"}' % pultd.TAB_FILE)
            conf.write_text(json.dumps({"folders": ["/Users/x"], "versions": ["2.1.301"]}))
            self.assertEqual(await why(), {"ok": False, "need": "fork", "why": "version", "v": "2.1.310"})
            conf.write_text(json.dumps({"folders": ["/Users/x/other"], "versions": ["2.1.301", "2.1.310"]}))
            self.assertEqual((await why())["why"], "folder")
            conf.write_text(json.dumps({"folders": ["/Users/x"], "versions": ["2.1.301", "2.1.310"]}))
            self.assertEqual((await why())["why"], "reload")              # it started before the wrapper could join it
            off.touch()
            self.assertEqual((await why())["why"], "off")
            off.unlink()
            info = await self.p.api_session(SID)
            self.assertEqual((info["live"]["open"], info["live"]["why"]), (True, "reload"))   # said under the field too
            procs[800] = {"ppid": 1, "cmd": "/x/venv/bin/python /x/pult_tab.py " + ext % "2.1.310"}
            procs[900]["ppid"] = 800                      # the wrapper is there and hasn't named the session yet
            self.assertEqual(await why(), {"ok": False, "need": "fork"})
            self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID}])   # an older Claude Code: no pid
            self.assertEqual(await why(), {"ok": False, "need": "fork"})

    async def test_topic_focus(self):
        # text in a project topic: the only open tab — no question; then the topic remembers its session; two open
        # tabs after 2 h of quiet — the question, once; a closed tab is forgotten; the pinned card shows 🎯
        SID2 = "22222222-3333-4444-5555-666666666666"
        self.p.env.update(PULT_APP_LINK="https://t.me/b/pult", PULT_RELAY_URL="wss://h.example/pult/agent")
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        for sid, title in ((SID, "Отчёт"), (SID2, "Тесты")):
            self.store.touch_session(sid, PKEY, path="/Users/x/proj", title=title)
        base = {"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_thread_id": 77, "is_topic_message": True}

        async def tab(pid, sid):
            r, w = await pultd.open_link(os.environ["PULT_SOCK"])
            w.write(('{"op": "hello", "pid": %d, "cwd": "/Users/x/proj", "sid": "%s", "version": "2.1.301"}\n'
                     % (pid, sid)).encode())
            await w.drain()
            await until(lambda: self.p.tab_for(sid))
            return r, w
        r1, w1 = await tab(4001, SID)
        await self.p.on_message(dict(base, message_id=10, text="Проверь логи"))
        self.assertEqual(json.loads(await asyncio.wait_for(r1.readline(), 3))["text"], "Проверь логи")
        self.assertFalse(self.fake.buttons("t:"))                                   # no "where to"
        self.assertTrue(any("→ «Отчёт». Текст в этой теме дальше идёт туда же" in t for t in self.texts()))
        await until(lambda: any("🎯 Сейчас: «Отчёт»" in t for t in self.sent()))      # the card says it
        r2, w2 = await tab(4002, SID2)                                              # a second tab opens
        await self.p.on_message(dict(base, message_id=11, text="И ошибки"))
        self.assertEqual(json.loads(await asyncio.wait_for(r1.readline(), 3))["text"], "И ошибки")
        await asyncio.sleep(0.05)
        self.assertEqual(len([t for t in self.texts() if t.startswith("→")]), 1)       # said once, not on every text
        # two hours of quiet: two open tabs — ask, once
        focus = self.store.get("focus")
        focus[PKEY][1] -= pultd.FOCUS_IDLE + 1
        self.store.put("focus", focus)
        await self.p.on_message(dict(base, message_id=12, text="Теперь тесты"))
        await until(lambda: any("Запомню выбор" in t for t in self.texts()))
        choice = next(b for b in self.fake.buttons("t:") if self.p.offers[b[2:]][0] == "sess"
                      and self.p.offers[b[2:]][1] == SID2)
        await self.p.on_offer(choice, 77)
        self.assertEqual(json.loads(await asyncio.wait_for(r2.readline(), 3))["text"], "Теперь тесты")
        await self.p.on_message(dict(base, message_id=13, text="И покрытие"))
        self.assertEqual(json.loads(await asyncio.wait_for(r2.readline(), 3))["text"], "И покрытие")
        # the chosen tab closes: forgotten; the only open tab left takes the text again
        w2.close()
        await until(lambda: not self.p.tab_for(SID2))
        self.assertIsNone(self.p.focus_of(PKEY))
        await self.p.on_message(dict(base, message_id=14, text="Вернёмся к логам"))
        self.assertEqual(json.loads(await asyncio.wait_for(r1.readline(), 3))["text"], "Вернёмся к логам")
        # a reply to another session's message switches the topic to it
        self.store.map_msg(500, SID2, "msg")
        self.p._agents = (time.monotonic() + 1e6, [])
        with mock.patch.object(self.p, "drive", mock.AsyncMock()):
            await self.p.on_message(dict(base, message_id=15, text="продолжи", reply_to_message={"message_id": 500}))
        self.assertEqual(self.p.focus_of(PKEY), SID2)
        w1.close()

    async def test_tab_version(self):
        # a new extension is out and Pult's own check is off (Settings) — the owner is told once that writing into tabs
        # on it awaits verification
        await self.p.api_prefs(vcheck=False)
        ext = TMP / "ext"
        for v in ("2.1.9", "2.1.301", "2.1.30"):
            (ext / ("anthropic.claude-code-%s-darwin-arm64" % v)).mkdir(parents=True, exist_ok=True)
        server = TMP / "ext-server"                                   # the server side of Remote-SSH counts too
        (server / "anthropic.claude-code-2.1.300-linux-x64").mkdir(parents=True, exist_ok=True)
        self.assertEqual(pult_os.newest_extension([ext, server]), "2.1.301")
        conf, vs = TMP / "tabv.json", TMP / "vscode" / "User" / "settings.json"
        conf.write_text('{"folders": ["~/Documents"], "versions": ["2.1.300"]}')
        vs.parent.mkdir(parents=True, exist_ok=True)
        vs.write_text('{\n  // настройки\n  "claudeCode.claudeProcessWrapper": "/x/%s",\n}' % pultd.TAB_FILE)
        old = (pultd.TAB_CONF, pultd.EDITOR_DIRS, pult_parts.EXT_DIRS)
        pultd.TAB_CONF, pultd.EDITOR_DIRS, pult_parts.EXT_DIRS = conf, [TMP / "nothing", vs.parent], [ext, server]
        try:
            await self.p.tab_version_check()
            await self.p.tab_version_check()
            await until(lambda: self.fake.of("sendMessage"))
            warn = [t for t in self.texts() if "Вышел Claude Code" in t]
            self.assertEqual(len(warn), 1)
            self.assertIn("<b>2.1.301</b>", warn[0])
            self.assertIn("pult tab allow 2.1.301", warn[0])                 # what to do, not "see the README"
            conf.write_text('{"folders": ["~/Documents"], "versions": ["2.1.301"]}')
            self.store.put("tab_warned", None)
            await self.p.tab_version_check()                            # a verified version — silence
            await asyncio.sleep(0.1)
            self.assertEqual(len([t for t in self.texts() if "Вышел Claude Code" in t]), 1)
        finally:
            pultd.TAB_CONF, pultd.EDITOR_DIRS, pult_parts.EXT_DIRS = old

    async def test_tab_check(self):
        # stage A: VS Code has downloaded a version tab.json doesn't list — Pult checks it here, one check at a time, in a
        # process of its own that writes tab.json; the owner hears only of a failure, once (Q79); a version that failed
        # waits for "Check again", one it couldn't check is tried again in an hour; the copy, Home and the table say so
        import pult_setup
        ext, conf, vs = TMP / "ext-a", TMP / "tab-a.json", TMP / "vscode-a" / "User" / "settings.json"
        conf.write_text(json.dumps({"folders": ["/Users/x"], "versions": ["2.1.310"]}))
        vs.parent.mkdir(parents=True, exist_ok=True)
        vs.write_text('{"claudeCode.claudeProcessWrapper": "/x/%s"}' % pultd.TAB_FILE)
        steps = [{"k": k, "ok": True, "s": 1, "note": ""} for k in ("service", "own", "send", "model", "effort", "race", "app")]
        reports = {"2.1.311": {"ok": True, "race": True, "app": True, "error": None, "steps": steps},
                   "2.1.312": {"ok": False, "race": False, "app": True, "error": None,
                               "steps": steps[:3] + [{"k": "model", "ok": False, "s": 1, "note": "claude-haiku-5-5"}]},
                   "2.1.313": {"ok": None, "race": None, "app": None, "error": "login", "steps": []},
                   # stage A2: the tabs' steps pass, a session from the app doesn't; and one a release allowed
                   "2.1.314": {"ok": True, "race": True, "app": False, "error": None,
                               "steps": steps[:6] + [{"k": "app", "ok": False, "s": 1, "note": "resume: PEAR"}]},
                   "2.1.315": {"ok": True, "race": True, "app": True, "error": None, "steps": steps}}
        runs, real = [], asyncio.create_subprocess_exec

        class Proc:
            def __init__(self, out):
                self.out = out

            async def communicate(self):
                await asyncio.sleep(0.05)
                return self.out, b""

        async def fake_exec(*cmd, **kw):
            if "tab" not in cmd or "check" not in cmd:
                return await real(*cmd, **kw)
            runs.append(cmd)
            v = cmd[-1]
            rep = dict(reports[v], version=v, ts=time.time())
            pult_setup.tab_checked(v, rep)              # as the real `pult tab check` does — and its copy (stage A2)
            if rep.get("app"):
                pult_os.keep_claude(pultd.HOME, v, program(v))
            elif rep.get("app") is False:
                pult_os.drop_claude(pultd.HOME, v)
            return Proc(json.dumps(rep).encode() + b"\n")

        def program(v):
            return ext / ("anthropic.claude-code-%s-darwin-arm64" % v) / "resources" / "native-binary" / pult_os.CLAUDE_EXE

        def downloaded(v):
            program(v).parent.mkdir(parents=True, exist_ok=True)
            program(v).write_text("claude " + v)

        async def check():
            await self.p.tab_version_check()
            await until(lambda: not self.p.tab_checking)

        def rec(v):
            return (json.loads(conf.read_text()).get("checked") or {}).get(v)
        mine = pultd.HOME / "claude"
        self.addCleanup(shutil.rmtree, mine, True)                  # Pult's copies: no other test starts on them
        with mock.patch.multiple(pultd, TAB_CONF=conf, EDITOR_DIRS=[vs.parent]), mock.patch.object(pult_parts, "EXT_DIRS", [ext]), \
                mock.patch.object(pult_setup, "TAB_CONF", conf), mock.patch("asyncio.create_subprocess_exec", fake_exec), \
                mock.patch.object(pult_parts, "bundled_cli", lambda: "2.1.300"):
            downloaded("2.1.311")
            await check()
            self.assertEqual(len(runs), 1)
            self.assertEqual(list(runs[0][-5:]), [str(pultd.HOME / "pultctl.py"), "tab", "check", "--json", "2.1.311"])
            if os.name != "nt":
                self.assertEqual(list(runs[0][:3]), ["nice", "-n", "10"])           # a low priority
            self.assertIn("2.1.311", json.loads(conf.read_text())["versions"])        # passed: allowed
            await check()
            self.assertEqual(len(runs), 1)                                            # allowed: nothing more to check
            self.assertFalse([t for t in self.texts() if "2.1.311" in t])             # passed: said nowhere
            # stage A2: a session from the app worked on it — new sessions from the app start on Pult's copy of it
            self.assertEqual(self.p.app_cli(), mine / "2.1.311" / pult_os.CLAUDE_EXE)
            self.assertEqual((mine / "2.1.311" / pult_os.CLAUDE_EXE).read_text(), "claude 2.1.311")
            self.assertEqual(pultd.Driven(self.p, SID, "/Users/x/proj").options().cli_path, str(self.p.app_cli()))
            SID2 = "22222222-3333-4444-5555-666666666666"
            self.store.set_vendor(SID2, "local")                  # another vendor's session stays on the SDK's own
            with mock.patch.object(self.p, "vendor_profiles", lambda: {"local": {"models": ["m"], "tools": ["Bash"]}}), \
                    mock.patch.object(self.p, "vendor_key", lambda vid: "k"), mock.patch.object(self.p, "vendor_stop", lambda sid: False), \
                    mock.patch.object(self.p, "vendor_home", lambda *a: None), mock.patch.object(V, "session_env", lambda *a: {}):
                self.assertIsNone(pultd.Driven(self.p, SID2, "/Users/x/proj").options().cli_path)
            self.store.set_vendor(SID2, None)
            await self.p.api_prefs(ccfresh=False)                                     # the owner keeps the SDK's own
            self.assertIsNone(self.p.app_cli())
            self.assertIsNone(pultd.Driven(self.p, SID, "/Users/x/proj").options().cli_path)
            await self.p.api_prefs(ccfresh=True)
            with mock.patch.object(pult_parts, "bundled_cli", lambda: "2.1.311"):      # the SDK carries it already
                self.assertIsNone(self.p.app_cli())
            downloaded("2.1.312")
            await check()
            await until(lambda: len([t for t in self.texts() if "2.1.312" in t]) >= 2)
            fail = [t for t in self.texts() if "не прошёл проверку" in t]
            self.assertEqual(len(fail), 1)
            self.assertIn("смена модели", fail[0])
            self.assertTrue(any("кто ответил первым" in t for t in self.texts()))   # the race, told apart
            self.assertEqual((rec("2.1.312")["ok"], rec("2.1.312")["step"]), (False, "model"))
            await check()
            self.assertEqual(len(runs), 2)                                            # failed: waits for "Check again"
            # the copy says why; Home and the table too
            self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "pid": 900, "cwd": "/Users/x/proj"}])
            ext312 = "/Users/x/.vscode/extensions/anthropic.claude-code-2.1.312-darwin-arm64/resources/native-binary/claude"
            self.p._procs = (time.monotonic() + 1e6, ({900: {"ppid": 1, "cmd": ext312}}, {}))
            self.assertEqual(await self.p.copy_why(SID), {"why": "failed", "v": "2.1.312", "step": "смена модели"})
            self.assertIn({"k": "cc", "v": "2.1.312", "fail": True}, await self.p.broken())
            res = await self.p.api_tab_check()                                        # "Check again"
            self.assertEqual((res["ok"], res["v"]), (True, "2.1.312"))
            self.assertEqual(await self.p.copy_why(SID), {"why": "checking", "v": "2.1.312"})
            await until(lambda: not self.p.tab_checking)
            self.assertEqual(len(runs), 3)
            self.assertEqual(len([t for t in self.texts() if "не прошёл проверку" in t]), 1)   # told once per version
            f = await self.p.parts_facts()
            row = next(r for r in pultd.Pult.parts_rows(f) if r["k"] == "cc")
            self.assertEqual((row["st"], row["have"], row["checked"]["2.1.312"]["step"]), ("bad", "2.1.312", "model"))
            # couldn't check (not logged in): said nowhere, tried again in an hour
            downloaded("2.1.313")
            await check()
            self.assertEqual((len(runs), rec("2.1.313")["error"]), (4, "login"))
            await check()
            self.assertEqual(len(runs), 4)
            c = json.loads(conf.read_text())
            c["checked"]["2.1.313"]["ts"] -= 2 * 3600
            conf.write_text(json.dumps(c))
            await check()
            self.assertEqual(len(runs), 5)
            self.assertFalse([t for t in self.texts() if "2.1.313" in t])
            # stage A2: the tabs' steps pass, a session from the app fails — allowed for the tabs, the app stays where it
            # is, the owner hears it once (Q160), and "Check again" is about it
            self.p._procs = (time.monotonic() + 1e6, ({}, {}))
            self.p._agents = (time.monotonic() + 1e6, [])
            self.assertEqual(self.p.app_cli(), mine / "2.1.312" / pult_os.CLAUDE_EXE)  # the tabs failed there, the app not
            downloaded("2.1.314")
            await check()
            self.assertEqual((len(runs), rec("2.1.314")["ok"], rec("2.1.314")["app"], rec("2.1.314")["step"]),
                             (6, True, False, None))
            await until(lambda: any("сессия из приложения" in t for t in self.texts()))
            told = [t for t in self.texts() if "сессия из приложения" in t]
            self.assertEqual(len(told), 1)
            self.assertIn("<b>2.1.314</b>", told[0])
            self.assertIn("остаются на 2.1.312", told[0])
            self.assertEqual(self.p.app_cli(), mine / "2.1.312" / pult_os.CLAUDE_EXE)
            self.assertFalse((mine / "2.1.314").exists())
            await check()
            self.assertEqual(len(runs), 6)                                            # failed: waits for "Check again"
            row = next(r for r in pultd.Pult.parts_rows(await self.p.parts_facts()) if r["k"] == "cc")
            self.assertEqual((row["checked"]["2.1.314"]["app"], row["app"]["v"], row["app"]["own"], row["cli"]),
                             (False, "2.1.312", True, "2.1.312"))
            res = await self.p.api_tab_check()
            self.assertEqual((res["ok"], res["v"]), (True, "2.1.314"))
            await until(lambda: not self.p.tab_checking)
            self.assertEqual(len([t for t in self.texts() if "сессия из приложения" in t]), 1)   # told once per version
            # a version allowed for the tabs that hasn't been through the app's step (a release allowed it): checked
            # once for the app — unless the owner keeps the app on the SDK's own
            c = json.loads(conf.read_text())
            c["versions"] += ["2.1.315", "2.1.316"]
            conf.write_text(json.dumps(c))
            downloaded("2.1.315")
            await check()
            self.assertEqual((len(runs), runs[-1][-1]), (8, "2.1.315"))
            self.assertEqual(self.p.app_cli(), mine / "2.1.315" / pult_os.CLAUDE_EXE)
            await check()
            self.assertEqual(len(runs), 8)
            await self.p.api_prefs(ccfresh=False)
            downloaded("2.1.316")
            await check()
            self.assertEqual(len(runs), 8)
            await self.p.api_prefs(ccfresh=True)
            # Pult's copies: the newest two stay, and one a running program started from; the rest go
            self.assertEqual(sorted(pult_os.claude_copies(pultd.HOME)), ["2.1.311", "2.1.312", "2.1.315"])
            busy = str(mine / "2.1.311" / pult_os.CLAUDE_EXE)
            self.p._procs = (time.monotonic() + 1e6, ({901: {"ppid": 1, "cmd": busy + " --output-format stream-json"}}, {}))
            await self.p.cc_tidy()
            self.assertEqual(sorted(pult_os.claude_copies(pultd.HOME)), ["2.1.311", "2.1.312", "2.1.315"])
            self.p._procs = (time.monotonic() + 1e6, ({}, {}))
            await self.p.cc_tidy()
            self.assertEqual(sorted(pult_os.claude_copies(pultd.HOME)), ["2.1.312", "2.1.315"])
            # what is out (npm): kept with the time Pult first saw it, asked once in six hours, shown in the table
            looks = []

            def npm(proxy=None):
                looks.append(proxy)
                return "2.1.319"
            with mock.patch.object(pult_parts, "npm_latest", npm):
                await self.p.cc_latest_look()
                await self.p.cc_latest_look()
            self.assertEqual(len(looks), 1)
            self.assertEqual(self.store.get("cc_latest")["v"], "2.1.319")
            row = next(r for r in pultd.Pult.parts_rows(await self.p.parts_facts()) if r["k"] == "cc")
            self.assertEqual((row["latest"]["v"], row["app"]["v"]), ("2.1.319", "2.1.315"))

    async def test_telegram_start_waits(self):
        # Telegram out of reach at start (after logging in to Windows the VPN comes up later, 2026-10-21): the bot's
        # menu, the panel, the version notice and reading updates wait until it first answers — not lost one by one
        fails = [httpx.ConnectError("no route"), httpx.ConnectTimeout("timeout")]

        def handler(req):
            if req.url.path.endswith("/getMe") and fails:
                raise fails.pop(0)
            return self.fake.handler(req)
        self.p.tg = pultd.Tg("T", transport=httpx.MockTransport(handler))
        started = []

        async def mark(name):
            started.append((name, len(self.fake.calls)))
        logged = []
        with mock.patch.object(pultd, "TG_REACH", (0.01, 0.02)), \
                mock.patch.object(pultd, "log", lambda *a: logged.append(" ".join(map(str, a)))), \
                mock.patch.object(self.p, "poll", lambda: mark("poll")), \
                mock.patch.object(self.p, "tab_version_watch", lambda: mark("version")), \
                mock.patch.object(self.p, "ensure_panel", lambda: mark("panel")), \
                mock.patch.object(self.p, "menu_watch", lambda: mark("menu")):
            await asyncio.wait_for(self.p.telegram_start(), 5)
        methods = [m for m, _ in self.fake.calls]
        self.assertEqual(methods[0], "getMe")                     # the first call that got through
        self.assertEqual(methods[1:3], ["setMyCommands", "setMyCommands"])
        self.assertEqual(sorted(n for n, _ in started), ["menu", "panel", "poll", "version"])
        self.assertTrue(all(at >= 3 for _, at in started))        # after the menu, not before Telegram answered
        self.assertEqual(len([x for x in logged if "out of reach" in x]), 1)   # said once, not on every try
        self.assertTrue(any("Telegram reachable after" in x for x in logged))
        # Telegram answers with an error (a revoked token): reachable — no endless waiting
        self.fake.calls.clear()
        self.p.tg = pultd.Tg("T", transport=httpx.MockTransport(
            lambda req: httpx.Response(401, json={"ok": False, "error_code": 401, "description": "Unauthorized"})))
        with mock.patch.object(self.p, "setup_commands", lambda: mark("commands")), \
                mock.patch.object(self.p, "poll", lambda: mark("poll2")), \
                mock.patch.object(self.p, "tab_version_watch", lambda: mark("version2")), \
                mock.patch.object(self.p, "ensure_panel", lambda: mark("panel2")), \
                mock.patch.object(self.p, "menu_watch", lambda: mark("menu2")):
            await asyncio.wait_for(self.p.telegram_start(), 5)
        self.assertIn("commands", [n for n, _ in started])

    async def test_overview_session_gone_meanwhile(self):
        # a session that ends while Home waits for the process snapshot is just not listed: before, Home failed with a
        # KeyError and showed an error line until the next event (review 2026-10-27, A1)
        lv = pultd.Live(SID, PKEY)
        lv.bg = [{"description": "tests"}]
        self.p.live[SID] = lv

        async def snapshot_meanwhile():
            self.p.live.pop(SID, None)                     # SessionEnd came in while it waited
            return None
        with mock.patch.object(self.p, "load_state", snapshot_meanwhile):
            ov = await self.p.api_overview()
        self.assertEqual(ov["live"], [])

    async def test_no_place_for_a_session(self):
        # MAX_DRIVEN sessions of Pult's own, all busy: the app hears the refusal where the owner tapped, before any
        # picture is saved; a new project is made, its first turn waits; from Telegram the refusal goes to the topic.
        # Before 0.18.6 "+" answered "ok" with a session that never started (review 2026-10-27, A2)
        class Busy:
            busy, bg = True, []

            def __init__(self):
                self.q = asyncio.Queue()
        for i in range(pultd.MAX_DRIVEN):
            self.p.driven["%08d-0000-4000-8000-000000000000" % i] = Busy()
        proj = TMP / ("full-" + self._testMethodName)
        proj.mkdir(exist_ok=True)
        pk = pultd.sanitize(str(proj))
        self.store.set_topic(pk, str(proj), "full", 77)
        with self.assertRaises(ValueError) as c:
            await self.p.api_new(pk, "дальше")
        self.assertIn("подожди", str(c.exception))
        self.assertFalse((proj / "inbox").exists())                  # nothing saved for a turn that can't start
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "привет") + "\n")
        self.store.touch_session(SID, PKEY, path=str(proj))
        with self.assertRaises(ValueError):
            await self.p.api_send(SID, "ещё")                         # a closed session: it would be resumed
        out = await self.p.project_made(pk, str(proj), "full", str(TMP), "empty", lambda: "first turn", None, None, True)
        self.assertNotIn("sid", out)
        self.assertIn("подожди", out["busy"])
        n = len(self.fake.of("sendMessage"))
        self.assertFalse(await self.p.drive("99999999-0000-4000-8000-000000000000", str(proj), "из темы", 500, pkey=pk))
        self.assertIn("подожди", self.fake.of("sendMessage")[n]["text"])
        self.assertEqual(len(self.p.driven), pultd.MAX_DRIVEN)

    async def test_hook_events_one_at_a_time(self):
        # two PostToolUse at once for a session Pult first sees mid-turn (after a restart): one turn, not two — the
        # handling awaits in between, and both used to find no turn (review 2026-10-27, Я4)
        started, orig = [], self.p.start_turn

        def count(lv, **kw):
            started.append(lv.sid)
            return orig(lv, **kw)

        def slow(path, owner=False, tail=512 * 1024):
            time.sleep(0.3)                          # reading the transcript: the window both events used to pass
            return None
        Path(TP).parent.mkdir(parents=True, exist_ok=True)
        Path(TP).write_text(tline("user", "привет") + "\n")
        with mock.patch.object(self.p, "start_turn", count), mock.patch.object(pultd, "prompt_started", slow):
            await asyncio.gather(run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "a"})),
                                 run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "b"})))
            await until(lambda: self.p.live.get(SID) and self.p.live[SID].turn and self.p.live[SID].turn.n >= 2)
        self.assertEqual(started, [SID])
        # a permission request waits outside the lock: the session's other events go on meanwhile
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"}), wait=False)
        await until(lambda: self.p.req_by_rid)
        await run_hook(ev("PostToolUse", tool_name="Read", tool_input={"file_path": "c"}))
        await until(lambda: self.p.live[SID].turn.n >= 3)
        self.p.act(next(iter(self.p.req_by_rid.values())), "y")
        await proc.stdout.read()

    async def test_small_things_of_the_core(self):
        # review 2026-10-27, Я8–Я11 and A5–A8, each in a line or two
        # Я8: Telegram asks to wait on an edit while a message stands in the queue; a newer edit of the same message
        # comes in the pause: the newest lands last — before 0.18.6 the stale one went after it, on top
        out, sent, tries = pultd.Outbox(rate=6000, burst=100), [], []

        async def msg():
            sent.append("message")

        async def edit(text):
            tries.append(text)
            if len(tries) == 1:
                asyncio.ensure_future(out.submit(5, msg))   # a message comes while the edit is on its way
                raise pultd.TgError("editMessageText", "Too Many Requests", 429, 0.05)
            sent.append(text)
        runner = asyncio.create_task(out.run())
        try:
            out.edit(100, lambda: edit("old"))
            await until(lambda: tries)                       # the first try met the pause (~0.55 s)
            out.edit(100, lambda: edit("final"), prio=4)
            await until(lambda: "final" in sent, timeout=3)
            await asyncio.sleep(0.15)
            edits = [x for x in sent if x != "message"]
            self.assertEqual(edits[-1], "final")              # before 0.18.6: ["final", "old"]
        finally:
            runner.cancel()
        # Я10: a request nothing of which reached Telegram is offered again later
        lv = self.p.live_of(SID, PKEY)
        req = pultd.Req(SID, "Bash", {"command": "ls"}, None)

        async def nothing(*a, **kw):
            return None
        with mock.patch.object(self.p, "send", nothing), mock.patch.object(self.p, "pager", lambda: False):
            await self.p.post_request(lv, req, False)
        self.assertFalse(req.paged)
        # Я11: Home has a turn's outcome while its own Telegram message still waits (a rate-limit pause)
        t = pultd.Turn("сделай")
        t.done = ("✔️", time.time())
        post = asyncio.create_task(self.p.post_result(lv, t, "Готово: всё сделано."))
        await until(lambda: SID in self.p.attn.rec)
        self.assertFalse(post.done())
        t.created.set_result(None)
        await asyncio.wait_for(post, 5)
        # A5: a hidden folder is no place for a new project — the picker never shows one
        root = TMP / ("home-" + self._testMethodName)
        (root / ".ssh").mkdir(parents=True, exist_ok=True)
        (root / "Documents").mkdir(exist_ok=True)
        with mock.patch.object(pult_api, "NEW_ROOT", root):
            with self.assertRaises(ValueError):
                self.p.place(str(root / ".ssh"))
            self.assertEqual(self.p.place(str(root / "Documents")), os.path.realpath(root / "Documents"))
        # A6: answers to a question come as lists: a string fell apart into letters, each an answer
        ask = pultd.Req(SID, "AskUserQuestion", {"questions": [{"question": "Как?", "options": [{"label": "Так"}]}]}, None)
        self.p.req_by_rid[ask.rid] = ask
        with self.assertRaises(ValueError):
            await self.p.api_answer(ask.rid, answers={"0": "Так"})
        self.p.req_by_rid.pop(ask.rid)
        # A8: a message on its way that Claude never read is crossed out after six hours, then goes
        now = time.time()
        self.p.outbox[SID] = [dict(id=k, body=k, ts=now - age, at=now - age, st="sent", tg=None, react=None)
                              for k, age in (("a", pultd.OUT_SENT + 60), ("b", pultd.OUT_SENT + pultd.OUT_GONE + 60), ("c", 5))]
        self.assertEqual([(v["id"], v["st"]) for v in self.p.out_view(SID)], [("a", "gone"), ("c", "sent")])
        self.p.outbox.pop(SID)

    async def test_telegram_long_poll_and_failures(self):
        # 0.18.5: Telegram's own `timeout` reaches getUpdates, so it holds the request (long polling) — the HTTP timeout
        # stays the client's 70 s. Before, the 50 s were taken for the HTTP timeout: the daemon asked every few seconds
        seen = []

        def handler(req):
            seen.append((req.url.path.rsplit("/", 1)[-1], urllib.parse.parse_qs(req.content.decode(errors="replace")),
                         req.extensions.get("timeout") or {}))
            return httpx.Response(200, json={"ok": True, "result": []})
        tg = pultd.Tg("T", transport=httpx.MockTransport(handler))
        await tg.call("getUpdates", offset=5, timeout=50, allowed_updates=["message"])
        method, body, timeout = seen[-1]
        self.assertEqual((method, body.get("timeout"), body.get("offset")), ("getUpdates", ["50"], ["5"]))
        self.assertEqual(timeout.get("read"), 70)
        await tg.call("sendDocument", files={"document": ("a.txt", b"x")}, http_timeout=300, chat_id=1)
        self.assertEqual(seen[-1][2].get("read"), 300)                 # a big upload: its own HTTP timeout
        self.assertNotIn(b"http_timeout", str(seen[-1][1]).encode())
        # every failure on the way is a TgError without a code (not Telegram's word): callers catch only TgError,
        # and a ReadTimeout once ended a session from Telegram (2026-10-24 in the log)

        def raising(fail):
            def h(req):
                raise fail
            return h
        for fail in (httpx.ReadTimeout("t"), httpx.WriteTimeout("t"), httpx.PoolTimeout("t"), httpx.WriteError("w"),
                     httpx.RemoteProtocolError("Server disconnected without sending a response.")):
            tg = pultd.Tg("T", transport=httpx.MockTransport(raising(fail)))
            with self.assertRaises(pultd.TgError) as c:
                await tg.call("sendMessage", chat_id=1, text="x")
            self.assertIsNone(c.exception.code, type(fail).__name__)
            self.assertNotIn("T/", str(c.exception))                   # never the token's URL
        tg = pultd.Tg("T", transport=httpx.MockTransport(lambda req: httpx.Response(502, text="<html>Bad Gateway</html>")))
        with self.assertRaises(pultd.TgError) as c:
            await tg.call("getMe")
        self.assertIsNone(c.exception.code)                            # telegram_start keeps waiting on such an answer
        # the route switch is as before: no connection through the proxy — directly
        calls = []

        def via(name, fail=None):
            def h(req):
                calls.append(name)
                if fail:
                    raise fail
                return httpx.Response(200, json={"ok": True, "result": True})
            return h
        tg = pultd.Tg("T", transport=httpx.MockTransport(via("proxy", httpx.ConnectError("no route"))))
        tg.clients.append(httpx.AsyncClient(transport=httpx.MockTransport(via("direct"))))
        self.assertTrue(await tg.call("getMe"))
        self.assertEqual(calls, ["proxy", "direct"])

    async def test_telegram_stuck_pool_renewed(self):
        # 2026-11-06: after the proxy failed for a while, its client's pool stayed full — every request waited 70 s for
        # a PoolTimeout, for three hours, until a restart. Now the request goes the other route (it never left), and
        # the stuck client is made anew: the next request goes through
        stuck = [True]
        calls = []

        def proxy(req):
            calls.append("proxy")
            if stuck[0]:
                raise httpx.PoolTimeout("no room")
            return httpx.Response(200, json={"ok": True, "result": "via proxy"})

        def direct(req):
            calls.append("direct")
            return httpx.Response(200, json={"ok": True, "result": "direct"})
        tg = pultd.Tg("T", proxy="http://127.0.0.1:9")
        tg.clients = [httpx.AsyncClient(transport=httpx.MockTransport(proxy)),
                      httpx.AsyncClient(transport=httpx.MockTransport(direct))]
        old = tg.clients[0]
        made = []
        tg._client = lambda route: made.append(route) or httpx.AsyncClient(transport=httpx.MockTransport(proxy))
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(await tg.call("getMe"), "direct")
        self.assertEqual(calls, ["proxy", "direct"])
        self.assertEqual(made, ["http://127.0.0.1:9"])                 # the proxy's own client, made anew
        self.assertIsNot(tg.clients[0], old)
        self.assertIn("no room in the proxy route's pool", out.getvalue())
        self.assertNotIn("T/", out.getvalue())                        # never the token's URL
        await asyncio.sleep(0)
        await asyncio.gather(*tg._closing)
        self.assertTrue(old.is_closed)                                 # the stuck one closed in the background
        tg._renew(0, old)                                              # renewed already: a second PoolTimeout does nothing
        self.assertEqual(len(made), 1)
        self.assertEqual(tg.cur, 1)                                     # the route switch is as before
        stuck[0] = False
        tg.cur = 0                                                     # back on the proxy: the fresh client takes it
        self.assertEqual(await tg.call("getMe"), "via proxy")
        # only one route, still stuck: a TgError without a code, as every failure on the way
        tg = pultd.Tg("T", transport=httpx.MockTransport(lambda req: (_ for _ in ()).throw(httpx.PoolTimeout("t"))))
        first = tg.clients[0]
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(pultd.TgError) as c:
            await tg.call("getMe")
        self.assertIsNone(c.exception.code)
        self.assertIsNot(tg.clients[0], first)

    async def test_telegram_pool_leak_through_a_proxy(self):
        # the leak itself, on httpx's real pool: a proxy that answers CONNECT with 200 at once and then closes the
        # tunnel (sing-box does so when its own way out is down) leaves every such try in the pool for good — httpcore
        # 1.0.9 keeps it ACTIVE, never closed or expired. Here the pool has 3 places instead of 100 and waits 0.3 s
        # instead of 70: after three tries in an outage it is full, and a request no longer reaches the proxy at all.
        # The client made anew reaches it again
        seen = []

        async def proxy(reader, writer):
            seen.append(1)
            with contextlib.suppress(Exception):
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
                await asyncio.wait_for(reader.read(65536), 5)          # the TLS hello read: the close is a clean one
            writer.close()
        server = await asyncio.start_server(proxy, "127.0.0.1", 0)
        url = "http://127.0.0.1:%d" % server.sockets[0].getsockname()[1]
        net, made = [False], []

        def direct(req):
            if not net[0]:
                raise httpx.ConnectError("no network")
            return httpx.Response(200, json={"ok": True, "result": "direct"})

        def client(route):
            made.append(route)
            if route is None:
                return httpx.AsyncClient(transport=httpx.MockTransport(direct))
            return httpx.AsyncClient(proxy=route, timeout=httpx.Timeout(5, connect=2, pool=0.3),
                                     limits=httpx.Limits(max_connections=3))
        tg = pultd.Tg("T", proxy=url)
        tg._client = client
        tg.clients = [client(r) for r in tg.routes]
        stuck = tg.clients[0]
        try:
            for _ in range(3):                                         # an outage: neither route goes through
                with self.assertRaises(pultd.TgError):
                    await tg.call("getMe")
            self.assertEqual(len(seen), 3)
            net[0] = True                                              # the network is back
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(await tg.call("getMe"), "direct")    # before: no answer (PoolTimeout), until a restart
            self.assertEqual(len(seen), 3)                             # the full pool never reached the proxy
            self.assertIn("no room in the proxy route's pool, made anew; it held 3 connections", out.getvalue())
            self.assertNotIn("T/", out.getvalue())                    # never the token's URL
            self.assertIsNot(tg.clients[0], stuck)
            await asyncio.gather(*tg._closing)
            self.assertTrue(stuck.is_closed)
            net[0], tg.cur = False, 0                                  # the proxy first again: the fresh pool reaches it
            with self.assertRaises(pultd.TgError):
                await tg.call("getMe")
            self.assertEqual(len(seen), 4)
            self.assertEqual(made, [url, None, url])                   # only the proxy's client was made anew
        finally:
            for c in tg.clients:
                await c.aclose()
            server.close()
            await server.wait_closed()

    async def test_no_topic_nothing_breaks(self):
        # a topic that can't be made — no network on the way, or a refusal (no right to manage topics): send() says
        # "not sent" and returns; before, the exception ended whatever wanted the message (a turn, a result)
        for answer in (httpx.ReadTimeout("t"),
                       httpx.Response(400, json={"ok": False, "error_code": 400,
                                                 "description": "Bad Request: not enough rights to create a topic"})):
            def handler(req, a=answer):
                if req.url.path.endswith("/createForumTopic"):
                    if isinstance(a, Exception):
                        raise a
                    return a
                return self.fake.handler(req)
            self.p.tg = pultd.Tg("T", transport=httpx.MockTransport(handler))
            self.assertIsNone(await self.p.send(PKEY, "привет"))
        self.assertFalse(self.store.topic(PKEY)["thread"])
        # the refusal is the owner's to fix: said in General once (the network's moment says nothing)
        told = [d for d in self.fake.of("sendMessage") if "не дал Пульту открыть тему" in d.get("text", "")]
        self.assertEqual(len(told), 1)
        self.assertIn("not enough rights", told[0]["text"])
        self.assertNotIn("message_thread_id", told[0])
        await self.p.send(PKEY, "ещё раз")                                # within six hours: not again
        self.assertEqual(len([d for d in self.fake.of("sendMessage") if "не дал Пульту" in d.get("text", "")]), 1)

    async def test_permission_waits_without_telegram(self):
        # the request couldn't go to Telegram (out of reach, refused): it still waits — the app and the computer
        # answer it. Before, the failure dropped it, and a session from the app waited six hours for nothing
        async def broken(*a, **kw):
            raise pultd.TgError("sendMessage", "no answer (ReadTimeout)")
        with mock.patch.object(self.p, "post_request", broken):
            proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git push"}), wait=False)
            await until(lambda: self.p.req_by_rid)
            await asyncio.sleep(0.2)
            self.assertTrue(self.p.req_by_rid)                           # still there after the failure
            self.p.act(next(iter(self.p.req_by_rid.values())), "y")
            out = json.loads((await proc.stdout.read()).decode())
        self.assertEqual(out["hookSpecificOutput"]["decision"]["behavior"], "allow")

    async def test_message_before_reaction(self):
        # a message from the topic into a session of Pult's own goes to Claude first; the 👀 is only a sign of it
        # (a reaction that hung on the network held the message back)
        order = []

        class Dr:
            busy = False

            async def say(self, text, origin):
                order.append("say")

        async def react(msg, emoji):
            order.append("react")
        self.store.touch_session(SID, PKEY, path="/Users/x/proj")
        self.p.driven[SID] = Dr()
        with mock.patch.object(self.p, "react", react):
            await self.p.continue_session(SID, "дальше", 501, None)
        self.assertEqual(order, ["say", "react"])

    def test_tab_wrapper_rules(self):
        import pult_tab
        v = "/x/anthropic.claude-code-2.1.301-darwin-arm64/resources/native-binary/claude"
        self.assertEqual(pult_tab.version_of(v), "2.1.301")
        # the session id: `--resume=<id>` is how the extension opens a session from its history (2.1.301),
        # `--resume <id>` is how the SDK passes it; without either, the wrapper waits for system/init
        self.assertEqual(pult_tab.arg([v, "--resume=" + SID, "--verbose"], "--resume"), SID)
        self.assertEqual(pult_tab.arg([v, "--resume", SID], "--resume"), SID)
        self.assertIsNone(pult_tab.arg([v, "--resume"], "--resume"))
        self.assertIsNone(pult_tab.arg([v, "--resumed=x"], "--resume"))
        conf = {"folders": [str(TMP / "sandbox")], "versions": ["2.1.301"]}
        (TMP / "sandbox" / "sub").mkdir(parents=True, exist_ok=True)
        chat = [v, "--output-format", "stream-json", "--input-format", "stream-json", "--verbose"]
        self.assertIsNone(pult_tab.why_direct(chat, conf, str(TMP / "sandbox" / "sub")))
        self.assertEqual(pult_tab.why_direct(chat, conf, str(TMP)), "folder not in the list")
        self.assertEqual(pult_tab.why_direct([v, "--claude-in-chrome-mcp"], conf, str(TMP / "sandbox")), "not a chat session")
        self.assertIn("version", pult_tab.why_direct([v.replace("301", "302")] + chat[1:], conf, str(TMP / "sandbox")))
        # no daemon — the wrapper still passes data byte for byte and exits with claude's exit code
        fake = fake_claude(TMP / "anthropic.claude-code-2.1.301-darwin-arm64", ECHO)
        (TMP / "tab.json").write_text(json.dumps(conf))
        data = "".join('{"type":"user","n":%d,"t":"%s"}\n' % (i, "ж" * i) for i in range(300)).encode()
        p = subprocess.run([sys.executable, str(HERE / "pult_tab.py"), str(fake), "--input-format",
                            "stream-json", "--output-format", "stream-json"], input=data, capture_output=True,
                           cwd=str(TMP / "sandbox"), timeout=20,
                           env=plain_env(PULT_TAB_CONF=str(TMP / "tab.json"), PULT_SOCK=str(TMP / "нет.sock")))
        self.assertEqual((p.stdout, p.returncode), (data, 3))
        old, pult_tab.OFF = pult_tab.OFF, str(TMP / "tab-off")
        try:
            Path(pult_tab.OFF).touch()
            self.assertEqual(pult_tab.why_direct(chat, conf, str(TMP / "sandbox")), "switched off")
        finally:
            pult_tab.OFF = old

    async def test_tab_wrapper_control(self):
        # a control request from Pult goes into Claude Code; its answer is held back from the extension, the rest of
        # the output passes unchanged; the wrapper says it can do it ("control" in hello)
        d = TMP / "ctl"
        seen = d / "seen.jsonl"
        fake = fake_claude(d / "anthropic.claude-code-2.1.301-darwin-arm64",
                           "import json, sys\nsys.stdout.reconfigure(newline='\\n', encoding='utf-8')\n"   # as claude: LF, UTF-8
                           "log = open(%r, 'a', encoding='utf-8')\n"
                           "for line in sys.stdin.buffer:\n    line = line.decode()\n"
                           "    log.write(line); log.flush()\n    o = json.loads(line)\n"
                           "    if o.get('type') == 'control_request':\n"
                           "        print(json.dumps({'type': 'control_response', 'response': {'subtype': 'success', "
                           "'request_id': o['request_id'], 'response': {}}}), flush=True)\n"
                           "    else:\n        print(line.strip(), flush=True)\n" % str(seen))
        (d / "tab.json").write_text(json.dumps({"folders": [str(d)], "versions": ["2.1.301"]}))
        sock = str(d / "d.sock")
        hello, conn = asyncio.get_running_loop().create_future(), []

        async def daemon(reader, writer):
            conn.append(writer)
            hello.set_result(json.loads(await reader.readline()))
            try:
                await reader.read()
            except ConnectionError:                    # Windows: a closed wrapper is a reset, not an end of data
                pass
        server = await pultd.start_link(daemon, sock)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(HERE / "pult_tab.py"), str(fake), "--input-format", "stream-json", "--output-format",
            "stream-json", stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=str(d),
            env=plain_env(PULT_TAB_CONF=str(d / "tab.json"), PULT_SOCK=sock, PULT_TAB_LOG=str(d / "tab.log")))
        try:
            h = await asyncio.wait_for(hello, 10)
            self.assertIn("control", h["caps"])
            self.assertEqual(h["self"], U.blob(HERE / "pult_tab.py"))  # stage U2: its own file, as the tab started
            req = {"subtype": "apply_flag_settings", "settings": {"effortLevel": "low"}}
            conn[0].write((json.dumps({"op": "control", "request": req}) + "\n").encode())
            conn[0].write(b'{"op": "control", "request": "not a request"}\n')
            await conn[0].drain()
            await until(lambda: seen.exists() and "control_request" in seen.read_text())
            user = b'{"type":"user","t":"\xd0\xb6"}\n'
            out, _ = await asyncio.wait_for(proc.communicate(user), 20)
        finally:
            for w in conn:
                w.close()
            server.close()
            await server.wait_closed()
        sent = [json.loads(x) for x in seen.read_text().splitlines()]
        self.assertEqual([x["type"] for x in sent], ["control_request", "user"])     # the malformed one went nowhere
        self.assertEqual(sent[0]["request"], req)
        self.assertEqual(out, user)                                                   # the answer stayed with the wrapper
        self.assertIn("apply_flag_settings done", (d / "tab.log").read_text())

    async def test_english_turn(self):
        # the owner's Telegram is in English — a turn and its result in English
        self.store.put("lang_tg", "en")
        await run_hook(ev("UserPromptSubmit", prompt="Build the report"))
        await run_hook(ev("Stop", last_assistant_message="Done: **report** built"))
        await until(lambda: any(t.startswith("✅") for t in self.texts()))
        turn = next(t for t in self.texts() if "Build the report" in t)
        self.assertIn("<i>You: “Build the report”</i>", turn)
        self.assertIn(" · done", next(t for t in self.texts() if t.startswith("✅")))
        await self.p.on_message({"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_id": 9, "text": "/help"})
        self.assertIn("Pick a topic", self.fake.of("sendMessage")[-1]["text"])
        # a message from Telegram in another language (the phone vs the computer) doesn't switch the bot
        await self.p.on_message({"from": {"id": OWNER, "language_code": "ru"}, "chat": {"id": CHAT}, "message_id": 10,
                                 "text": "/help"})
        self.assertIn("Pick a topic", self.fake.of("sendMessage")[-1]["text"])
        self.store.put("lang_tg", None)                                   # not known yet: the first message sets it
        await self.p.on_message({"from": {"id": OWNER, "language_code": "ru"}, "chat": {"id": CHAT}, "message_id": 11,
                                 "text": "/help"})
        self.assertIn("Выбери раздел", self.fake.of("sendMessage")[-1]["text"])

    async def test_today(self):
        # today's tokens: project name is the topic, else the folder, and if the folder is gone, the key's tail
        root = TMP / "today"
        for i, pkey in enumerate((PKEY, "-Users-nobody-gone-proj2")):
            (root / pkey).mkdir(parents=True, exist_ok=True)
            (root / pkey / "s.jsonl").write_text(json.dumps({
                "type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                "message": {"id": "m%d" % i, "usage": {"output_tokens": 5 + i}}}) + "\n")
        self.p.spend = pultd.S.Spend(root, pultd.skip_pkey)
        d = await self.p.api_today()
        self.assertEqual([(r["name"], r["out"]) for r in d["projects"]], [("proj2", 6), ("proj", 5)])

    async def test_driven_stream(self):
        # a session from Telegram: the SDK stream is read in full, so the result of a turn Claude started itself
        # does not go to the next prompt; while a background task runs, the idle process is not closed
        from claude_agent_sdk import ResultMessage, SystemMessage
        import claude_agent_sdk
        res = lambda: ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                    session_id=SID, result="ok")
        bg = lambda ids: SystemMessage("background_tasks_changed", {"tasks": [{"task_id": i} for i in ids]})

        class FakeClient:
            def __init__(self, options):
                self.out = asyncio.Queue()
                self.sent = []

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                closed.append(1)

            async def query(self, text):
                self.sent.append(text)
                stream.append(self)
                if text == "фон":
                    self.out.put_nowait(bg(["b1"]))
                self.out.put_nowait(res())

            async def receive_messages(self):
                while True:
                    yield await self.out.get()

        closed, stream = [], []
        old = (claude_agent_sdk.ClaudeSDKClient, pult_driven.DRIVEN_IDLE)
        claude_agent_sdk.ClaudeSDKClient, pult_driven.DRIVEN_IDLE = FakeClient, 0.1    # 0.5 s below: five times it
        try:
            d = pultd.Driven(self.p, SID, "/Users/x/proj")
            d.q.put_nowait(("фон", None))
            await until(lambda: stream and not d.asking and d.bg == {"b1"})
            c = stream[0]
            c.out.put_nowait(res())                    # a turn started by Claude itself: a background task ended
            await asyncio.sleep(0.05)
            self.assertTrue(c.out.empty())             # the result is read at once, not by the next prompt
            await asyncio.sleep(0.5)                   # longer than DRIVEN_IDLE, but a background task is running
            self.assertEqual(closed, [])
            d.q.put_nowait(("дальше", None))
            await until(lambda: len(c.sent) == 2 and not d.asking)
            # the session's list (from its last Stop) loses the task the moment the SDK says it ended — the hooks hear
            # of it only at the turn's next step (tests/probe_bgmid.py); a task the SDK still runs stays
            lv = self.p.live_of(SID, "proj")
            lv.bg = [{"id": "b1", "description": "Сборка"}, {"id": "b2", "description": "Тесты"}]
            c.out.put_nowait(bg(["b2"]))
            await until(lambda: [b["id"] for b in lv.bg] == ["b2"])
            # a watch on a page Claude published (ambient, as background_tasks_changed of 2.1.300 and 2.1.318 marks it)
            # is no work: it doesn't keep the idle process (2026-11-08: one kept a session 13 h after its turn)
            c.out.put_nowait(SystemMessage("background_tasks_changed", {"tasks": [
                {"task_id": "w1", "task_type": "monitor_ws", "ambient": True,
                 "description": "live updates for artifact Xq7Lm2Pw9Rt4Vb8Nc3Kd5h (comments)"}]}))
            await until(lambda: closed, timeout=3)     # no background tasks — the idle process is closed
            self.assertEqual(d.bg, set())
            self.assertEqual(lv.bg, [])
        finally:
            claude_agent_sdk.ClaudeSDKClient, pult_driven.DRIVEN_IDLE = old

    async def test_driven_say_during_its_own_turn(self):
        # Claude Code started a turn by itself (a background task ended) while Pult's loop waits: a message from the
        # owner goes straight into that turn and its result answers it — queued, it went as the loop's query, and that
        # other turn's result passed for its answer (review 2026-10-27, Я5)
        import claude_agent_sdk

        class FakeClient:
            def __init__(self, options):
                self.out, self.sent = asyncio.Queue(), []
                made.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def query(self, text):
                self.sent.append(text)

            async def receive_messages(self):
                while True:
                    yield await self.out.get()

        made = []
        old = claude_agent_sdk.ClaudeSDKClient
        claude_agent_sdk.ClaudeSDKClient = FakeClient
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        try:
            d = self.p.driven[SID] = pultd.Driven(self.p, SID, "/Users/x/proj")
            await until(lambda: d.client is not None)
            lv = self.p.live_of(SID, PKEY)
            lv.turn = object()                          # a turn the hooks saw begin — not the loop's query
            self.assertFalse(d.asking)
            await d.say("а ещё вот что", 3)
            self.assertEqual((made[0].sent, self.p.expect[SID], d.q.empty()), (["а ещё вот что"], 3, True))
            lv.turn = None
        finally:
            claude_agent_sdk.ClaudeSDKClient = old
            d.task.cancel()

    async def test_driven_closing_window(self):
        # a session closing for idleness — its process takes a moment to exit: a message then goes by resume, not into
        # a queue nobody reads any more, and the old one leaves the new one's place alone (review 2026-10-27, Я6)
        import claude_agent_sdk
        gate = asyncio.Event()

        class FakeClient:
            def __init__(self, options):
                self.out = asyncio.Queue()

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                await gate.wait()                        # the process takes its time to exit

            async def query(self, text):
                pass

            async def receive_messages(self):
                while True:
                    yield await self.out.get()

        drives = []

        async def drive(sid, path, text, origin, **kw):
            drives.append((sid, text, kw.get("resume")))
            self.p.driven[sid] = types.SimpleNamespace(closing=False, busy=False, bg=set(), q=asyncio.Queue())
            return True
        old = (claude_agent_sdk.ClaudeSDKClient, pult_driven.DRIVEN_IDLE)
        claude_agent_sdk.ClaudeSDKClient, pult_driven.DRIVEN_IDLE = FakeClient, 0.2
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        try:
            d = self.p.driven[SID] = pultd.Driven(self.p, SID, "/Users/x/proj")
            await until(lambda: d.closing, timeout=3)          # idle: the loop is done, the process still exiting
            self.assertIs(self.p.driven.get(SID), d)
            with mock.patch.object(self.p, "drive", drive):
                await self.p.continue_session(SID, "ещё", 7, None)
            self.assertEqual(drives, [(SID, "ещё", SID)])
            gate.set()
            await until(lambda: d.task.done())
            self.assertIsNot(self.p.driven.get(SID), d)
            self.assertIn(SID, self.p.driven)                  # the new one keeps its place
        finally:
            claude_agent_sdk.ClaudeSDKClient, pult_driven.DRIVEN_IDLE = old
            gate.set()
            self.p.driven.pop(SID, None)

    async def test_driven_midturn(self):
        # a message written while Pult's own session works goes straight to Claude Code, which reads it at the turn's
        # next step (probe_midturn.py, 2.1.300); Pult no longer holds it until the result: on 2026-10-21 "stop, wrong
        # project" waited out a 10-minute turn. Stop drops what is still waiting, so it starts no next turn
        from claude_agent_sdk import ResultMessage
        import claude_agent_sdk
        res = lambda: ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                    session_id=SID, result="ok")

        class FakeClient:
            def __init__(self, options):
                self.out, self.sent, self.stops = asyncio.Queue(), [], 0
                made.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def query(self, text):
                self.sent.append(text)                 # a long turn: no result until it is interrupted

            async def interrupt(self):
                self.stops += 1
                self.out.put_nowait(res())

            async def receive_messages(self):
                while True:
                    yield await self.out.get()

        made = []
        old = claude_agent_sdk.ClaudeSDKClient
        claude_agent_sdk.ClaudeSDKClient = FakeClient
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        try:
            d = self.p.driven[SID] = pultd.Driven(self.p, SID, "/Users/x/proj")
            await d.say("глянь", 1)
            await until(lambda: made and made[0].sent == ["глянь"] and d.asking)
            c = made[0]
            await d.say("стоп, не туда", 2)            # mid-turn: at once, and the result will answer this one
            self.assertEqual(c.sent, ["глянь", "стоп, не туда"])
            self.assertEqual(self.p.expect[SID], 2)
            r = await self.p.api_send(SID, "остановись")   # from the app: the same way
            self.assertEqual((r["how"], c.sent[-1]), ("session", "остановись"))
            self.assertEqual([(o["id"], o["st"]) for o in self.p.outbox[SID]], [(r["out"], "sent")])   # ✓ in the app
            self.p.out_add(SID, "ещё одно")
            d.q.put_nowait(("ещё одно", None))         # waiting in Pult (the loop is busy with the turn)
            r = await self.p.api_stop(SID)
            self.assertEqual((r["ok"], c.stops), (True, 1))
            await until(lambda: not d.asking)
            await asyncio.sleep(0.05)
            self.assertNotIn("ещё одно", c.sent)        # dropped: Stop does not start the next turn
            self.assertTrue(d.q.empty())
            # the one Claude Code already had stays on its way (it runs as the next turn); the dropped one is gone
            self.assertEqual([o["st"] for o in self.p.outbox[SID]], ["sent", "gone"])
            await d.say("теперь дальше", None)         # between turns: through the loop, as before
            await until(lambda: c.sent[-1] == "теперь дальше")
        finally:
            claude_agent_sdk.ClaudeSDKClient = old
            d.task.cancel()
        # the process ends: what hadn't been read won't be
        await until(lambda: [o["st"] for o in self.p.outbox[SID]] == ["gone", "gone"])

    async def test_driven_queue(self):
        # a turn past MAX_RUNNING waits for a place, and it shows: in the app the state "queue" with its words, in the
        # topic "⏳ … in the queue" with "Start now" (2026-10-23: unseen, a question waited 4 minutes, was sent again and
        # ran twice). A place frees — it starts, its message goes, the place is given back; "Start now" — over the
        # limit, nothing to give back; Stop — the message goes, nothing is interrupted
        from claude_agent_sdk import ResultMessage
        import claude_agent_sdk
        res = lambda: ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                    session_id=SID, result="ok")

        class FakeClient:
            def __init__(self, options):
                self.out, self.sent, self.stops = asyncio.Queue(), [], 0
                made.append(self)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                pass

            async def query(self, text):
                self.sent.append(text)
                self.out.put_nowait(res())

            async def interrupt(self):
                self.stops += 1

            async def receive_messages(self):
                while True:
                    yield await self.out.get()

        made = []
        queue_msgs = lambda: [d for d in self.fake.of("sendMessage") if "в очереди" in d["text"]]
        old = claude_agent_sdk.ClaudeSDKClient
        claude_agent_sdk.ClaudeSDKClient = FakeClient
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", driven=True)
        self.p.live_of(SID, PKEY).driven = True
        sem = self.p.run_sem
        for _ in range(pultd.MAX_RUNNING):
            await sem.acquire()                        # three turns run elsewhere
        try:
            d = self.p.driven[SID] = pultd.Driven(self.p, SID, "/Users/x/proj")
            d.q.put_nowait(("какими винтами?", 7))     # from the topic
            await until(lambda: d.queued and queue_msgs())
            c = made[0]
            self.assertEqual(c.sent, [])
            item = self.p.live_item(self.p.live[SID])
            self.assertEqual((item["state"], item["waiting"], item["slots"]), ("queue", "какими винтами?", 3))
            self.assertEqual([r["state"] for r in self.p.session_rows([]) if r["sid"] == SID], ["queue"])
            self.assertTrue(d.busy)                    # not closed as idle; a restart asks first
            kb = json.loads(queue_msgs()[0]["reply_markup"])["inline_keyboard"]
            self.assertEqual(kb[0][0]["callback_data"], "j:" + SID)
            sem.release()                              # a place frees
            await until(lambda: c.sent == ["какими винтами?"] and not d.asking)
            self.assertIsNone(d.queued)
            await until(lambda: self.fake.of("deleteMessage"))
            await asyncio.sleep(0.05)
            self.assertFalse(sem.locked())             # given back
            await sem.acquire()                        # three run again
            d.q.put_nowait(("ещё", None))              # from the app: no message in the topic
            await until(lambda: d.queued)
            self.assertEqual(len(queue_msgs()), 1)
            self.assertTrue((await self.p.api_jump(SID))["ok"])
            await until(lambda: c.sent[-1:] == ["ещё"] and not d.asking)
            await asyncio.sleep(0.05)
            self.assertTrue(sem.locked())              # over the limit: nothing was taken, nothing given back
            d.q.put_nowait(("третье", None))
            await until(lambda: d.queued)
            self.assertTrue((await self.p.api_stop(SID))["ok"])
            await until(lambda: d.queued is None)
            await asyncio.sleep(0.05)
            self.assertNotIn("третье", c.sent)
            self.assertEqual(c.stops, 0)               # no turn ran: nothing to interrupt
            self.assertTrue(sem.locked())
            self.assertFalse((await self.p.api_jump(SID))["ok"])
            # a turn runs and a message waits for a place: Stop drops the message and interrupts the turn
            # (review 2026-10-27, Т7)
            d.q.put_nowait(("четвёртое", None))
            await until(lambda: d.queued)
            self.p.live[SID].turn = pultd.Turn("идёт")
            self.assertTrue((await self.p.api_stop(SID))["ok"])
            await until(lambda: d.queued is None and c.stops == 1)
            self.assertNotIn("четвёртое", c.sent)
            self.p.live[SID].turn = None
            # a permission nobody answers in Telegram: declined after ASK_TIMEOUT, with words for Claude
            with mock.patch.object(pult_driven, "ASK_TIMEOUT", 0):
                r = await d._wait_hook("Bash", {"command": "ls"}, None)
            self.assertEqual((type(r).__name__, r.message.startswith("No answer from Telegram")), ("PermissionResultDeny", True))
        finally:
            claude_agent_sdk.ClaudeSDKClient = old
            d.task.cancel()

    async def test_interrupted_turn_closes(self):
        # an interrupted turn of Pult's own session gets no Stop hook, only its result (probe_midturn.py stop, 2.1.300):
        # shortly after the result it is closed as interrupted, so it doesn't stay "working" and keep the idle process
        # alive (2026-10-21, a session after Stop). A turn whose Stop comes is closed by the Stop, as before
        with mock.patch.object(pultd, "RESULT_GRACE", 0.3):
            await run_hook(ev("UserPromptSubmit", prompt="Долгая задача"))
            await until(lambda: self.p.live.get(SID) and self.p.live[SID].turn)
            t = self.p.live[SID].turn
            self.p.result_seen(SID)
            await until(lambda: self.p.live[SID].turn is None)
            self.assertEqual(t.done[0], "⏹")
        # the Stop's hook comes after the result: a grace it surely beats — a slow machine took longer than 0.3 s
        with mock.patch.object(pultd, "RESULT_GRACE", 5):
            await run_hook(ev("UserPromptSubmit", prompt="Ещё раз"))
            await until(lambda: self.p.live[SID].turn)
            t2 = self.p.live[SID].turn
            self.p.result_seen(SID)
            await run_hook(ev("Stop", last_assistant_message="Готово"))
            await until(lambda: t2.done)
            self.assertEqual(t2.done[0], "✔️")
            self.p.result_seen(SID)                    # no turn open: nothing to close

    async def test_busy_report(self):
        # what a restart would cut off (pult busy, install.sh): Pult's own sessions with a turn, queued prompts or
        # background tasks — a subagent too, after the session's turn has ended (2026-10-20: a restart killed one);
        # an idle one is not listed. Asked over the socket, as pult_setup does
        import pult_setup
        NS, idle, queued = types.SimpleNamespace, "22222222-2222-3333-4444-555555555555", "33333333-2222-3333-4444-555555555555"
        lv = self.p.live_of(SID, PKEY)
        lv.bg = [{"id": "a1", "type": "subagent", "status": "running", "description": "Probe A: maker"}]
        q = asyncio.Queue()
        q.put_nowait(("дальше", None))
        self.p.driven.update({SID: NS(busy=False, bg={"a1"}, q=asyncio.Queue()),
                              idle: NS(busy=False, bg=set(), q=asyncio.Queue()),
                              queued: NS(busy=False, bg=set(), q=q)})
        with mock.patch.object(pult_setup, "SOCK", os.environ["PULT_SOCK"]), \
                mock.patch.object(pult_setup, "service", lambda lbl: ("running", "1")):
            busy = await asyncio.to_thread(pult_setup.busy_sessions, "x")
            self.assertEqual(sorted((b["sid"], b["turn"], b["bg"], b["n"]) for b in busy),
                             [(SID, False, ["Probe A: maker"], 1), (queued, True, [], 0)])
            self.assertEqual(busy[0]["project"], "proj")
            # the SDK reports a task the Stop hook hasn't yet: counted without its name
            lv.bg = []
            busy = await asyncio.to_thread(pult_setup.busy_sessions, "x")
            self.assertEqual([(b["bg"], b["n"]) for b in busy if b["sid"] == SID], [([], 1)])
            self.p.driven.clear()
            self.assertEqual(await asyncio.to_thread(pult_setup.busy_sessions, "x"), [])

    def upd_reset(self, check):
        """Stage U: a clean Pult folder for update.json and the history; pult_update.check answers `check`."""
        for name in (U.STATUS, U.HISTORY, U.HEALTH):
            (U.HOME / name).unlink(missing_ok=True)
        self.p._upd = (0.0, None)
        self.p.upd_wait = None
        self.spawned = []
        self.addCleanup(lambda: [(U.HOME / n).unlink(missing_ok=True) for n in (U.STATUS, U.HISTORY, U.HEALTH)])
        patches = [mock.patch.object(U, "check", lambda: dict(check)),
                   mock.patch.object(U, "spawn", lambda commit, how, python=None: self.spawned.append((commit, how)) or True),
                   mock.patch.object(pultd.pult_os, "KIND", "mac"),
                   mock.patch.object(self.p, "broken", mock.AsyncMock(return_value=[]))]   # not this computer's hooks
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    READY = {"repo": "/Users/x/pult", "head": "c" * 40, "short": "c" * 7, "ready": True, "version": "9.9",
             "news": ["Pult 9.9: one button"], "failed": False}

    def busy_session(self):
        self.p.live_of(SID, PKEY)
        self.p.driven[SID] = types.SimpleNamespace(busy=True, running=True, queued=None, bg=set(), q=asyncio.Queue())

    async def test_update_view(self):
        # the "Pult" block in Settings and the line on Home: nothing newer, a commit to install, one that would cut a
        # working session off, waiting for it, installing, a commit that didn't come up, no git source
        self.upd_reset(dict(self.READY, ready=False))
        v = await self.p.api_update()
        self.assertEqual((v["state"], v["have"], v["dir"], v["commit"]), ("ok", pultd.VERSION, "/Users/x/pult", "c" * 7))
        self.assertIsNone((await self.p.api_overview())["update"])          # nothing to do: no line on Home
        self.upd_reset(self.READY)
        v = await self.p.api_update()
        self.assertEqual((v["state"], v["next"], v["news"], v["busy"]), ("ready", "9.9", ["Pult 9.9: one button"], []))
        self.assertEqual((await self.p.api_overview())["update"],
                         {"state": "ready", "have": pultd.VERSION, "next": "9.9", "back": None, "left": 0})
        self.busy_session()
        v = await self.p.api_update()
        self.assertEqual((v["state"], [(b["project"], b["turn"]) for b in v["busy"]]), ("busy", [("proj", True)]))
        self.p.upd_wait = time.time()
        self.assertEqual((await self.p.api_update())["state"], "wait")
        self.assertEqual((await self.p.api_overview())["update"]["left"], 1)
        U.write(U.STATUS, {"state": "run", "step": "check", "to": "9.9", "ts": time.time(), "pid": os.getpid()})
        v = await self.p.api_update()
        self.assertEqual((v["state"], v["next"], v["step"]), ("run", "9.9", "check"))
        self.p.driven.clear()
        U.write(U.STATUS, {"state": "fail", "why": "restarts", "detail": "ImportError: x", "back": True, "commit": "c" * 40})
        self.upd_reset(dict(self.READY, failed=True))
        U.write(U.STATUS, {"state": "fail", "why": "restarts", "detail": "ImportError: x", "back": True, "commit": "c" * 40})
        v = await self.p.api_update()
        self.assertEqual((v["state"], v["why"], v["detail"], v["back"]), ("fail", "restarts", "ImportError: x", True))
        self.upd_reset({"repo": None})
        self.assertEqual(((await self.p.api_update())["state"], (await self.p.api_update())["why"]), ("na", "norepo"))
        U.record(**{"from": "9.8", "to": "9.9", "how": "terminal", "ok": True, "commit": "c" * 40})
        self.assertEqual([(h["to"], h["how"]) for h in (await self.p.api_update())["hist"]], [("9.9", "terminal")])

    async def test_update_go(self):
        # "Install": only what is ready, from the folder Pult knows — the phone sends the tap and nothing else
        self.upd_reset(self.READY)
        with self.assertRaises(TypeError):
            await self.p.api_update_go(path="/tmp/evil")                     # no arguments from the phone
        web, self.p.web = self.p.web, mock.Mock()
        try:
            v = await self.p.api_update_go()
        finally:
            heard, self.p.web = self.p.web.emit.call_args_list, web
        self.assertIn(mock.call("update", state="run"), heard)    # any screen of the app: "installing", not "offline" (П8)
        self.assertEqual(self.spawned, [("c" * 40, "app")])
        self.assertEqual((v["state"], v["next"]), ("run", "9.9"))
        st = U.read(U.STATUS)
        self.assertEqual((st["state"], st["from"], st["to"], st["how"]), ("run", pultd.VERSION, "9.9", "app"))
        with self.assertRaises(ValueError):
            await self.p.api_update_go()                                    # a second tap while it installs
        self.assertEqual(len(self.spawned), 1)
        # a working session of Pult's own: not now
        self.upd_reset(self.READY)
        self.busy_session()
        with self.assertRaises(ValueError) as e:
            await self.p.api_update_go()
        self.assertIn("оборвёт", str(e.exception))
        self.assertEqual(self.spawned, [])
        # the installer couldn't start: said, and the button is back
        self.p.driven.clear()
        self.upd_reset(self.READY)
        with mock.patch.object(U, "spawn", lambda *a, **kw: False), self.assertRaises(ValueError):
            await self.p.api_update_go()
        self.assertEqual((U.read(U.STATUS)["state"], U.read(U.STATUS)["why"]), ("fail", "spawn"))
        self.assertEqual((await self.p.api_update())["state"], "ready")

    async def test_update_when_free(self):
        # "Install once they're free": the installer starts on the first check with no session of Pult's own working
        self.upd_reset(self.READY)
        self.busy_session()
        v = await self.p.api_update_wait()
        self.assertEqual(v["state"], "wait")
        await self.p.update_tick()
        self.assertEqual(self.spawned, [])
        # a restart meanwhile, for another reason: the next daemon still waits (in memory it forgot — review 2026-10-27, У11)
        again = pultd.Pult({"PULT_ALLOWED_USER_IDS": str(OWNER)}, self.p.tg, self.store)
        self.assertEqual(again.upd_wait, self.p.upd_wait)
        self.assertIsNotNone(again.upd_wait)
        self.p.driven.clear()
        await self.p.update_tick()
        self.assertEqual(self.spawned, [("c" * 40, "app_wait")])
        self.assertIsNone(self.p.upd_wait)
        self.assertEqual(U.read(U.STATUS)["how"], "app_wait")
        # "Cancel"; and waiting stops by itself when there is nothing to install any more
        self.upd_reset(self.READY)
        self.busy_session()
        await self.p.api_update_wait()
        self.assertEqual((await self.p.api_update_cancel())["state"], "busy")
        await self.p.api_update_wait()
        self.upd_reset(dict(self.READY, ready=False))
        self.p.upd_wait = time.time()
        await self.p.update_tick()
        self.assertIsNone(self.p.upd_wait)
        self.assertEqual(self.spawned, [])
        self.p.driven.clear()

    async def test_update_held_by_background_tasks(self):
        # Q185: the list of what holds an install says what each does and since when — a background task by its name,
        # and whether the app may stop it (a session Pult runs, whose Claude Code reports the task); Stop is Claude
        # Code's own stop_task (tests/probe_bgstop.py, 2.1.322). Background tasks alone holding "Install once they're
        # free" 30 min and 2 h → a word in General each time, with "Stop them and install" and "Keep waiting"; a turn
        # is work, waited for quietly (2026-11-11: two hung waiters would have held it for good, and nothing said so)
        self.upd_reset(self.READY)
        self.addCleanup(self.p.driven.clear)
        lv = self.p.live_of(SID, PKEY)
        t0 = time.time() - 3 * 3600
        lv.bg = [{"id": "b1", "type": "shell", "status": "running", "description": "Ждёт, пока закончится выгрузка",
                  "command": "until ! pgrep -f export.py; do sleep 5; done"}]
        lv.bg_seen = {"b1": t0}
        dr = types.SimpleNamespace(busy=False, running=False, queued=None, bg={"b1"}, q=asyncio.Queue())

        async def stop_task(tid):                    # Claude Code reports it at once (background_tasks_changed)
            dr.bg.discard(tid)
            lv.bg = [b for b in lv.bg if b["id"] != tid]
        dr.client = types.SimpleNamespace(stop_task=mock.AsyncMock(side_effect=stop_task))
        self.p.driven[SID] = dr
        v = await self.p.api_update()
        row = v["busy"][0]
        self.assertEqual((v["state"], row["sid"], row["project"], row["turn"], row["since"]), ("busy", SID, "proj", False, None))
        self.assertEqual([(b["id"], b["what"], b["since"], b["stop"]) for b in row["bgs"]],
                         [("b1", "Ждёт, пока закончится выгрузка", t0, True)])
        self.assertFalse(self.p.bg_stoppable("not-pults", "b1"))        # a tab's task: VS Code's process
        self.assertFalse(self.p.bg_stoppable(SID, "b9"))                 # not among those Claude Code reports
        # waiting on it: 29 minutes say nothing, at 30 — one word with both buttons, at 2 h — the second, then quiet
        await self.p.api_update_wait()
        v = await self.p.api_update()
        start = time.time()
        hold = lambda: [d for d in self.fake.of("sendMessage") if "Держит только" in d.get("text", "")]
        for m in (0, 29):
            await self.p.bg_hold_tick(v, now=start + m * 60)
        await asyncio.sleep(0.1)
        self.assertEqual(hold(), [])
        for m in (30, 31):
            await self.p.bg_hold_tick(v, now=start + m * 60)
        await until(lambda: len(hold()) == 1)
        told = hold()[0]
        self.assertIn("Поставлю 9.9, когда освободятся", told["text"])
        self.assertIn("«Ждёт, пока закончится выгрузка», идёт 3 ч", told["text"])
        kb = json.loads(told["reply_markup"])["inline_keyboard"]
        self.assertEqual([(b["text"], b["callback_data"]) for b in kb[0]],
                         [("Остановить и поставить", "u:stop"), ("Ждать дальше", "u:keep")])
        for m in (120, 180):
            await self.p.bg_hold_tick(v, now=start + m * 60)
        await until(lambda: len(hold()) == 2)
        await asyncio.sleep(0.1)
        self.assertEqual(len(hold()), 2)
        # a turn in the list: work — no word, and the count starts again
        await self.p.bg_hold_tick(dict(v, busy=[dict(row, turn=True)]), now=start + 4 * 3600)
        self.assertIsNone(self.p._bg_hold)
        await self.p.bg_hold_tick(v, now=start + 5 * 3600)
        self.assertEqual((self.p._bg_hold["told"], self.p._bg_hold["ids"]), (0, []))
        await self.p.bg_hold_tick(v, now=start + 5 * 3600 + 30 * 60)
        await until(lambda: len(hold()) == 3)
        # "Keep waiting": marked, nothing stopped; "Stop them and install": the task stopped, the install goes next look
        msg = {"message_id": 777, "text": "Поставлю 9.9", "reply_markup": {"inline_keyboard": kb}}
        await self.p.on_callback({"id": "c1", "from": {"id": OWNER}, "data": "u:keep", "message": msg})
        self.assertEqual(self.fake.of("answerCallbackQuery")[-1]["text"], "Жду дальше.")
        dr.client.stop_task.assert_not_awaited()
        await self.p.on_callback({"id": "c2", "from": {"id": OWNER}, "data": "u:stop", "message": dict(msg, message_id=778)})
        dr.client.stop_task.assert_awaited_once_with("b1")
        self.assertEqual(self.fake.of("answerCallbackQuery")[-1]["text"], "Остановлено: 1. Поставлю через несколько секунд.")
        await until(lambda: any("остановлено: 1" in d.get("text", "") for d in self.fake.of("editMessageText")))
        await self.p.update_tick()
        self.assertEqual(self.spawned, [("c" * 40, "app_wait")])
        # the install went: a button left on the old word says so
        await self.p.on_callback({"id": "c3", "from": {"id": OWNER}, "data": "u:stop", "message": dict(msg, message_id=779)})
        self.assertEqual(self.fake.of("answerCallbackQuery")[-1]["text"], "Установку уже не жду.")
        # Stop from the app's sheet: only a task Pult may stop; the list comes back without it
        lv.bg = [{"id": "b2", "type": "shell", "status": "running", "description": "Сервер разработки", "command": "npm run dev"}]
        lv.bg_seen = {"b2": t0}
        dr.bg = {"b2"}
        dr.client.stop_task.reset_mock()
        with self.assertRaises(ValueError) as e:
            await self.p.api_bg_stop(SID, "b9")
        self.assertIn("уже не идёт", str(e.exception))
        self.p._procs = (time.monotonic() + 1e6, (fprocs(), {"cores": 8, "cpu": 40.0, "mem_total": 16 << 30,
                                                            "mem_used": 8 << 30, "load": 3.0}))
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "pid": 100, "cwd": "/Users/x/proj"}])
        self.assertEqual([(x["what"], x["stop"]) for x in (await self.p.api_load(sid=SID))["tasks"]], [("Сервер разработки", True)])
        d = await self.p.api_bg_stop(SID, "b2")
        dr.client.stop_task.assert_awaited_once_with("b2")
        self.assertEqual(d["tasks"], [])

    async def test_update_failed_told_once(self):
        # the old version is back: it says so in General, once (Q51: success says nothing)
        self.upd_reset(self.READY)
        U.write(U.STATUS, {"state": "fail", "why": "restarts", "back": True, "reported": False, "to": "9.9", "commit": "c" * 40})
        await self.p.update_tick()
        await self.p.update_tick()
        await asyncio.sleep(0.2)
        told = [t for t in self.texts() if "9.9" in t]
        self.assertEqual(len(told), 1)
        self.assertIn("не поднялся", told[0])
        self.assertIn("падает при запуске", told[0])
        self.assertIn(pultd.VERSION, told[0])
        self.assertTrue(U.read(U.STATUS)["reported"])
        U.write(U.STATUS, {"state": "done", "to": "9.9"})
        await self.p.update_tick()
        await asyncio.sleep(0.1)
        self.assertEqual(len([t for t in self.texts() if "9.9" in t]), 1)

    PARTS_GIT = {"repo": "/Users/x/pult", "head": "a" * 40, "branch": "main", "mac": {"n": 2, "since": 1000, "news": ["x", "y"]},
                 "web": {"n": 3, "since": 900, "news": ["a", "b", "c"], "commit": "b" * 40, "ts": 800},
                 "relay": {"n": 0, "since": None, "news": [], "commit": "c" * 40, "ts": 700}, "relay_told": True,
                 "gh": {"last": "9.8.0", "date": "2026-10-20", "waiting": 4}}
    PARTS_CC = {"running": ["2.1.301"], "verified": ["2.1.301"], "newest": "2.1.301", "wrapped": True, "sdk": "0.2.167",
                "cli": "2.1.300"}

    async def test_parts(self):
        # stage U2: every part of Pult in one table — what is there, how far behind main, what doesn't work
        self.upd_reset(self.READY)
        f = {"upd": await self.p.update_view(), "git": dict(self.PARTS_GIT), "relay": True,
             "tabs": [{"project": "a", "same": True}, {"project": "b", "same": False}, {"project": "b", "same": False}],
             "hooks": [e for e in pult_hook.EVENTS if e != "StopFailure"], "cc": dict(self.PARTS_CC)}
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        self.assertEqual(list(rows), ["mac", "web", "relay", "tabs", "hooks", "cc", "gh"])   # the phone's row is the app's
        st = {k: r["st"] for k, r in rows.items()}
        self.assertEqual(st, {"mac": "warn", "web": "warn", "relay": "ok", "tabs": "warn", "hooks": "warn", "cc": "ok", "gh": "info"})
        self.assertEqual((rows["mac"]["n"], rows["mac"]["have"], rows["mac"]["upd"]["state"]), (2, pultd.VERSION, "ready"))
        self.assertEqual((rows["web"]["n"], rows["web"]["commit"], rows["web"]["news"]), (3, "b" * 7, ["a", "b", "c"]))
        self.assertEqual((rows["tabs"]["old"], rows["tabs"]["n_old"], rows["tabs"]["have"]), (["b"], 2, 3))
        self.assertEqual((rows["hooks"]["missing"], rows["gh"]["waiting"]), (["StopFailure"], 4))
        # a downloaded Claude Code not verified yet — worth a look; tabs already on one — writing into them is off
        f["cc"] = dict(self.PARTS_CC, newest="2.1.310")
        cc = {r["k"]: r for r in self.p.parts_rows(f)}["cc"]
        self.assertEqual((cc["st"], cc["fresh"], cc["off"]), ("attn", "2.1.310", []))
        f["cc"] = dict(self.PARTS_CC, running=["2.1.301", "2.1.310"], newest="2.1.310")
        cc = {r["k"]: r for r in self.p.parts_rows(f)}["cc"]
        self.assertEqual((cc["st"], cc["off"], cc["fresh"], cc["have"]), ("bad", ["2.1.310"], None, "2.1.310"))
        f["cc"] = dict(self.PARTS_CC, running=["2.1.310"], newest="2.1.310", wrapped=False)    # no wrapper: no matter
        self.assertEqual({r["k"]: r for r in self.p.parts_rows(f)}["cc"]["st"], "info")
        # nothing the relay said / a copy from no commit of main / no git source; nothing to compare a computer with
        f["git"] = dict(self.PARTS_GIT, web=None, relay=None, relay_told=False, web_told=True)
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        self.assertEqual([(rows[k]["st"], rows[k]["why"]) for k in ("web", "relay")], [("info", "other"), ("info", "old")])
        rows = {r["k"]: r for r in self.p.parts_rows(dict(f, git={"repo": None}, upd=dict(f["upd"], state="na"), relay=False))}
        self.assertEqual((rows["mac"]["st"], "web" in rows, "gh" in rows), ("info", False, False))
        self.p.parts_facts = mock.AsyncMock(return_value=dict(f, git=self.PARTS_GIT))
        v = await self.p.api_parts()
        self.assertEqual((v["head"], v["branch"], len(v["rows"])), ("a" * 7, "main", 7))

    async def test_parts_facts(self):
        # the facts behind the table: the wrappers in the tabs against the installed one, Claude Code by its processes,
        # what doesn't work for Home's line
        d = TMP / "parts"
        d.mkdir(exist_ok=True)
        (d / "pult_tab.py").write_text("# wrapper 2\n")
        (d / "tab.json").write_text(json.dumps({"folders": [], "versions": ["2.1.301"]}))
        now = U.blob(d / "pult_tab.py")
        self.p.tabs = {1: types.SimpleNamespace(sid=None, cwd="/Users/x/shop", version="2.1.301", own=now),
                       2: types.SimpleNamespace(sid=None, cwd="/Users/x/blog/", version="2.1.301", own="0" * 40),
                       3: types.SimpleNamespace(sid=None, cwd="/Users/x/old", version="2.1.301", own=False),
                       4: types.SimpleNamespace(sid=None, cwd="/Users/x/win", version="2.1.301", own=None)}
        claude = "/Users/x/.vscode/extensions/anthropic.claude-code-%s-darwin-arm64/resources/native-binary/claude"
        procs = {10: {"cmd": claude % "2.1.310" + " --output-format stream-json", "mine": True},
                 11: {"cmd": "/usr/bin/python3 x.py", "mine": True}}
        with mock.patch.object(pultd, "HOME", d), mock.patch.object(pultd, "TAB_CONF", d / "tab.json"), \
                mock.patch.object(self.p, "snapshot", mock.AsyncMock(return_value=(procs, {}))), \
                mock.patch.object(pultd.pult_os, "files_with", lambda dirs, mark: ["settings.json"]), \
                mock.patch.object(pultd.pult_os, "newest_extension", lambda dirs: "2.1.310"), \
                mock.patch.object(self.p, "hooks_on", lambda: ["Stop", "UserPromptSubmit"]):
            self.assertEqual([(t["project"], t["same"]) for t in self.p.tab_facts()],
                             [("shop", True), ("blog", False), ("old", False), ("win", None)])
            self.p._cc = (0.0, None)
            cc = await self.p.cc_facts()
            self.assertEqual((cc["running"], cc["verified"], cc["newest"], cc["wrapped"]),
                             (["2.1.301", "2.1.310"], ["2.1.301"], "2.1.310", True))
            self.assertRegex(cc["sdk"] or "", r"^\d+\.\d+")
            broken = await self.p.broken()
            self.assertEqual([b["k"] for b in broken], ["hooks", "cc"])
            self.assertEqual(broken[1]["v"], "2.1.310")
            self.assertIn("StopFailure", broken[0]["missing"])
        self.p.tabs = {}
        self.p._cc = (0.0, None)
        # Home's line: nothing to install, yet something doesn't work
        self.upd_reset(dict(self.READY, ready=False))
        self.p.broken = mock.AsyncMock(return_value=broken)
        u = (await self.p.api_overview())["update"]
        self.assertEqual((u["state"], [b["k"] for b in u["broken"]]), ("ok", ["hooks", "cc"]))

    async def test_parts_table_is_fresh(self):
        # Settings → Pult and its parts after a commit: the folder's news within 10 s, as in the Pult block before the
        # table — with 60 s the new commit's Install came a minute late (tools/update_live.py, 2026-10-27)
        ages = []

        async def view(age=60):
            ages.append(("upd", age))
            return {"state": "ok", "have": "1.0"}

        async def facts(age=60):
            ages.append(("git", age))
            return {"repo": None}
        with mock.patch.object(self.p, "update_view", view), mock.patch.object(self.p, "git_facts", facts), \
                mock.patch.object(self.p, "cc_facts", mock.AsyncMock(return_value={})), \
                mock.patch.object(self.p, "tab_facts", lambda: []), mock.patch.object(self.p, "hooks_on", lambda: []):
            await self.p.parts_facts()
        self.assertEqual(ages, [("upd", 10), ("git", 10)])

    async def test_server_follows(self):
        # stage U3: a relay whose server has the updater hears the release this computer runs — on connecting, and
        # again while it hasn't taken it; a release it didn't take is told once, a failure of the moment not at all;
        # once it runs a release, the file check expects that release's files
        self.upd_reset(dict(self.READY, ready=False))
        sent, seen = [], []

        class Web:
            build = None

            async def send(self, msg):
                sent.append(msg)

            def emit(self, kind, **data):
                pass
        self.p.web = Web()
        rec = {"src": "/x/pult", "commit": "b" * 40}

        async def said(msg):                    # the relay's word; the release goes out on a task of its own
            await self.p.relay_said(msg)
            if self.p.announcing:
                await self.p.announcing
        with mock.patch.object(U, "read", lambda name, default=None: dict(rec) if name == U.MANIFEST else default), \
                mock.patch.object(U, "release_of", lambda src, commit: "v9.1.0"), \
                mock.patch.object(self.p, "expect_release", seen.append):
            await said({"t": "relay", "can": [], "upd": None})          # no updater there: nothing said
            self.assertEqual(sent, [])
            await said({"t": "relay", "can": ["want"], "upd": {"state": "idle", "have": "v9.0.0", "ts": 1}})
            self.assertEqual(sent, [{"t": "want", "tag": "v9.1.0", "commit": "b" * 40}])
            self.assertEqual(seen, ["v9.0.0"])
            await self.p.announce()                                                  # not again so soon
            self.assertEqual(len(sent), 1)
            self.p.told = (self.p.told[0], time.monotonic() - pult_parts.ANNOUNCE_EVERY - 1)
            await self.p.announce()
            self.assertEqual(len(sent), 2)
            # the server takes it: Home says so; then it runs it — nothing in Telegram, nothing more to say to it
            await said({"t": "relay", "upd": {"state": "run", "step": "fetch", "tag": "v9.1.0", "have": "v9.0.0", "ts": 2}})
            self.assertEqual((await self.p.update_row())["state"], "srv_run")
            await said({"t": "relay", "upd": {"state": "done", "tag": "v9.1.0", "have": "v9.1.0", "from": "v9.0.0", "ts": 3}})
            self.assertEqual(seen[-1], "v9.1.0")
            self.assertIsNone(await self.p.update_row())
            await self.p.announce(force=True)
            self.assertEqual(len(sent), 2)
            # a release it didn't take: told once — the relay repeats its last report on every connection
            fail = {"state": "fail", "why": "no_start", "back": True, "back_ok": True, "tag": "v9.2.0", "have": "v9.1.0", "ts": 4}
            await said({"t": "relay", "upd": fail})
            await said({"t": "relay", "can": ["want"], "upd": fail})
            await asyncio.sleep(0.2)
            told = [x for x in self.texts() if "v9.2.0" in x]
            self.assertEqual(len(told), 1)
            self.assertIn("не взял", told[0])
            self.assertIn("посредник не запустился", told[0])
            self.assertIn("v9.1.0", told[0])
            await said({"t": "relay", "upd": dict(fail, why="network", tag="v9.3.0", ts=5)})    # of the moment
            await asyncio.sleep(0.1)
            self.assertFalse([x for x in self.texts() if "v9.3.0" in x])
            # a computer on a release the server didn't take for good: it isn't asked again
            rec["commit"] = "d" * 40
            with mock.patch.object(U, "release_of", lambda src, commit: "v9.2.0"):
                await said({"t": "relay", "upd": dict(fail, have="v9.1.0")})
                await self.p.announce(force=True)
            self.assertEqual(len(sent), 2)
            await asyncio.sleep(0.1)
            self.assertEqual(len([x for x in self.texts() if "v9.2.0" in x]), 1)      # an older report: not again
            # the owner's "try again on the server" (0.18.5): the word goes even for a release it won't take by itself
            with mock.patch.object(U, "release_of", lambda src, commit: "v9.2.0"):
                self.assertEqual(await self.p.api_srv_retry(), {"ok": True, "v": "v9.2.0"})
            self.assertEqual(sent[-1], {"t": "want", "tag": "v9.2.0", "commit": "d" * 40, "retry": True})
            # the computer away after the switch: of the moment — nothing in Telegram, and it is reminded again
            await said({"t": "relay", "upd": dict(fail, why="no_mac_retry", tag="v9.2.0", ts=6)})
            await asyncio.sleep(0.1)
            self.assertEqual(len([x for x in self.texts() if "v9.2.0" in x]), 1)
            n = len(sent)
            with mock.patch.object(U, "release_of", lambda src, commit: "v9.2.0"):
                await self.p.announce(force=True)
            self.assertEqual(len(sent), n + 1)
            self.p.srv = {"can": [], "upd": None}                                   # no updater there: nothing to ask
            with self.assertRaises(ValueError):
                await self.p.api_srv_retry()
        self.p.web = None

    async def test_server_follows_the_developers_folder(self):
        # the folder releases are made in (the developer's own, Q83): it tells the server the newest release on GitHub not
        # newer than the version it runs, with GitHub's commit — asked at most every ANNOUNCE_EVERY
        sent, asked = [], []

        class Web:
            async def send(self, msg):
                sent.append(msg)

            def emit(self, kind, **data):
                pass

        def gh(repo, remote, proxy=None):
            asked.append(remote)
            return [((0, 18, 7), "v0.18.7", "c" * 40), ((0, 18, 6), "v0.18.6", "b" * 40), ((0, 18, 2), "v0.18.2", "a" * 40)]
        self.p.web, self.p.srv = Web(), {"can": ["want"], "upd": {"state": "idle", "have": "v0.18.2", "ts": 1}}
        rec = {"src": "/x/dev", "commit": "e" * 40}
        slow = lambda repo, remote, proxy=None: time.sleep(0.6) or gh(repo, remote, proxy)    # GitHub takes its time
        with mock.patch.object(U, "read", lambda name, default=None: dict(rec) if name == U.MANIFEST else default), \
                mock.patch.object(U, "makes_releases", lambda repo, head: True), \
                mock.patch.object(U, "remote_releases", gh), mock.patch.object(pultd, "VERSION", "0.18.6"):
            # the relay's word on connecting waits for nothing: the app's requests behind it on the link go on at once
            with mock.patch.object(U, "remote_releases", slow):
                t0 = time.monotonic()
                await self.p.relay_said({"t": "relay", "can": ["want"], "upd": {"state": "idle", "have": "v0.18.2", "ts": 1}})
                self.assertLess(time.monotonic() - t0, 0.3)
                self.assertEqual(sent, [])
                await self.p.announcing
            self.assertEqual(sent, [{"t": "want", "tag": "v0.18.6", "commit": "b" * 40}])
            await self.p.announce(force=True)
            self.assertEqual(len(asked), 1)                                          # GitHub asked once
            self.assertEqual(await self.p.api_srv_retry(), {"ok": True, "v": "v0.18.6"})
            self.assertEqual(sent[-1], {"t": "want", "tag": "v0.18.6", "commit": "b" * 40, "retry": True})
        self.p.web = self.p.srv = None

    async def test_release_look(self):
        # the daemon's look at GitHub for a release (stage U3; review 2026-10-27, Т7): off in Settings — GitHub isn't
        # asked; once a minute at most; a new release drops the cached install view and tells the app, the same one
        # again tells nothing
        looks = []

        def discover(src, remote, have, proxy):
            looks.append((src, remote, have))
            return True, "v9.9.0"
        web, self.p.web = self.p.web, mock.Mock()
        try:
            with mock.patch.object(U, "read", lambda name, default=None: {"src": "/x/pult"} if name == U.MANIFEST else default), \
                    mock.patch.object(U, "git", lambda repo, *a, **k: "c" * 40), \
                    mock.patch.object(U, "release_mode", lambda src, head: "origin"), \
                    mock.patch.object(U, "discover", discover), mock.patch.object(U, "installed_version", lambda: "9.8.0"):
                self.store.put("prefs", {"gh": False})
                await self.p.release_look(force=True)
                self.assertEqual(looks, [])
                self.store.put("prefs", {"gh": True})
                self.p._upd = (time.monotonic(), {"state": "ok"})
                # pultd's own clock, 5 s after the computer's boot: the first look happens whatever it says — on a
                # machine up for less than a minute it was skipped (a fresh CI machine, 2026-10-27)
                clock = types.SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")})
                clock.monotonic = lambda: now[0]
                now = [5.0]
                with mock.patch.object(pult_parts, "time", clock):
                    await self.p.release_look()
                    self.assertEqual(looks, [("/x/pult", "origin", "9.8.0")])
                    self.assertEqual((self.p.gh["tag"], self.p.gh["ok"], self.p._upd[0]), ("v9.9.0", True, 0.0))
                    self.p.web.emit.assert_called_with("update")
                    now[0] = 30.0
                    await self.p.release_look()                           # within the minute
                    self.assertEqual(len(looks), 1)
                self.p.web.emit.reset_mock()
                await self.p.release_look(force=True)                     # Settings opened: a look — nothing new
                self.assertEqual(len(looks), 2)
                self.p.web.emit.assert_not_called()
        finally:
            self.p.web = web
            self.store.put("prefs", {})

    async def test_expect_release(self):
        # the file check expects the release the server took — a difference closes the app (Q85), with PULT_GUARD=warn
        # (a CDN in front of the server) it only warns — and never replaces a deploy's record
        d = TMP / "expect"
        d.mkdir(exist_ok=True)
        man = d / "web-manifest.json"
        with mock.patch.object(pultd, "WEB_MANIFEST", man), \
                mock.patch.object(U, "read", lambda name, default=None: {"src": "/x/pult"} if name == U.MANIFEST else default), \
                mock.patch.object(U, "git", lambda repo, *a, **k: ancestor[0] if a[0] == "merge-base" else "c" * 40), \
                mock.patch.object(U, "manifest_at", lambda repo, commit: {"index": "<p>", "files": {"app.js": "0" * 64}}):
            ancestor = [None]
            self.p.expect_release("v9.1.0")
            m = json.loads(man.read_text())
            self.assertEqual((m["mode"], m["tag"], m["files"]), ("release", "v9.1.0", {"app.js": "0" * 64}))
            with mock.patch.dict(self.p.env, {"PULT_GUARD": "warn"}):
                self.p.expect_release("v9.1.0")                                  # the same release, the CDN switch on
                self.assertEqual(json.loads(man.read_text())["mode"], "warn")
            self.p.expect_release("v9.1.0")                                      # and off again
            self.assertEqual(json.loads(man.read_text())["mode"], "release")
            man.write_text(json.dumps({"index": "<p>", "files": {}}))              # a deploy script's record
            self.p.expect_release("v9.2.0")
            self.assertNotIn("mode", json.loads(man.read_text()))
            # a deploy's record of a commit: the developer's server moved to releases (Q83, Q90) — a release that holds
            # what was deployed takes its place; something deployed after the release keeps its record
            man.write_text(json.dumps({"index": "<p>", "files": {}, "commit": "d" * 40}))
            self.p.expect_release("v9.2.0")                                      # d isn't in it
            self.assertNotIn("mode", json.loads(man.read_text()))
            ancestor[0] = ""
            self.p.expect_release("v9.2.0")
            self.assertEqual(json.loads(man.read_text())["mode"], "release")

    async def test_guard_warns_only(self):
        # the file check on a release from GitHub (stage U3): with PULT_GUARD=warn a difference is told once and the app
        # stays open; without it — the default since Q85 — and with a deploy's record a difference closes the app
        PW = pultd.PW
        man = TMP / "guard-manifest.json"
        man.write_text(json.dumps({"index": "", "files": {}, "mode": "warn", "tag": "v9.1.0"}))
        w = PW.Web(self.p, "wss://h.example/pult/agent", "s", "T", {OWNER}, manifest=man)
        w.check_files = mock.AsyncMock(return_value=["app.js"])
        w.kick_all = mock.AsyncMock()
        alerts = []

        async def alert(bad, tag=None, warn=False):
            alerts.append((bad, tag, warn))
        with mock.patch.object(PW, "GUARD_RECHECK", 0), mock.patch.object(self.p, "files_alert", alert):
            await w.guard_once(None)
            await w.guard_once(None)
            self.assertEqual(alerts, [(["app.js"], "v9.1.0", True)])
            self.assertIsNone(w.locked)
            w.kick_all.assert_not_called()
            man.write_text(json.dumps({"index": "", "files": {}, "mode": "release", "tag": "v9.1.0"}))
            await w.guard_once(None)
            self.assertEqual((w.locked, alerts[-1]), ("app.js", (["app.js"], "v9.1.0", False)))
            w.kick_all.assert_called_once_with("locked")
            w.check_files = mock.AsyncMock(return_value=[])                    # the files match again: open
            await w.guard_once(None)
            self.assertIsNone(w.locked)
            w.check_files = mock.AsyncMock(return_value=["app.js"])
            man.write_text(json.dumps({"index": "", "files": {}}))
            await w.guard_once(None)
            self.assertEqual((w.locked, alerts[-1][1]), ("app.js", None))
            self.assertEqual(w.kick_all.call_count, 2)
        # the words in Telegram: closed by a release, told only with the CDN switch
        sent = []

        async def send(pkey, text, **kw):
            sent.append(text)
        with mock.patch.object(self.p, "send", send):
            await self.p.files_alert(["app.js"], tag="v9.1.0")
            await self.p.files_alert(["app.js"], tag="v9.1.0", warn=True)
        self.assertIn("Приложение закрыто", sent[0])
        self.assertIn("PULT_GUARD=warn", sent[0])
        self.assertIn("Приложение открыто", sent[1])

    async def test_parts_server(self):
        # stage U3, a clone of Pult's GitHub repository: the server's rows say whether it takes this computer's releases
        # itself and how its last one went; the developer's own folder hears nothing of it
        self.upd_reset(self.READY)
        f = {"upd": await self.p.update_view(), "git": dict(self.PARTS_GIT, release=True), "relay": True, "tabs": [],
             "hooks": list(pult_hook.EVENTS), "cc": dict(self.PARTS_CC), "srv": {"can": [], "upd": None}}
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        self.assertEqual((rows["web"]["auto"], "srv" in rows["web"]), (False, False))       # no updater: how to have it
        # the developer's own folder: no word of "itself after the computer" — but a server that has the updater takes
        # the next release itself, and the row says so instead of "deploy again by hand" (the owner, 2026-11-28)
        own = dict(f, git=dict(self.PARTS_GIT, release=False))
        rows = {r["k"]: r for r in self.p.parts_rows(own)}
        self.assertEqual([("auto" in rows[k], "rel" in rows[k]) for k in ("web", "relay")], [(False, False)] * 2)
        rows = {r["k"]: r for r in self.p.parts_rows(dict(own, srv={"can": ["want"], "upd": None}))}
        self.assertEqual([("auto" in rows[k], rows[k].get("rel")) for k in ("web", "relay")], [(False, True)] * 2)
        # the computer and its server on the newest release made: what main has beyond it waits for the next one —
        # "wait", which the app shows grey, outside "To update"; st stays warn for an older app (the owner, 2026-12-07)
        v = f["upd"]["have"]
        cur = dict(own, git=dict(own["git"], gh=dict(self.PARTS_GIT["gh"], last=v)),
                   srv={"can": ["want"], "upd": {"state": "done", "tag": "v" + v, "have": "v" + v, "ts": 1}})
        rows = {r["k"]: r for r in self.p.parts_rows(cur)}
        self.assertEqual([(rows[k]["st"], rows[k].get("wait")) for k in ("web", "relay")], [("warn", True), ("ok", None)])
        # a release newer than the computer's (Install brings it), the server on another one, its report unknown: as before
        for git, upd in ((dict(cur["git"], gh=dict(cur["git"]["gh"], last="99.0.0")), cur["srv"]["upd"]),
                         (cur["git"], dict(cur["srv"]["upd"], have="v0.0.1")), (cur["git"], None)):
            rows = {r["k"]: r for r in self.p.parts_rows(dict(cur, git=git, srv={"can": ["want"], "upd": upd}))}
            self.assertEqual((rows["web"]["st"], "wait" in rows["web"]), ("warn", False))
        f["srv"] = {"can": ["want"], "upd": {"state": "run", "step": "fetch", "tag": "v9.1.0", "have": "v9.0.0", "ts": 1}}
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        self.assertEqual((rows["relay"]["auto"], rows["relay"]["st"], rows["relay"]["srv"]["step"]), (True, "warn", "fetch"))
        fail = {"state": "fail", "why": "no_start", "tag": "v9.1.0", "have": "v9.0.0", "back": True, "back_ok": True, "ts": 2}
        f["srv"]["upd"] = fail
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        # behind main: to update; as in main: worth a look
        self.assertEqual([(rows[k]["st"], rows[k]["srv"]["final"]) for k in ("web", "relay")], [("warn", True), ("attn", True)])
        # the server's updater and services as in the release this computer runs: nothing to do there (0.18.6)
        files = {"deploy/relay/update.py": "a" * 40, "deploy/relay/pult-relay.service": "b" * 40}
        f["git"] = dict(f["git"], srv_files=files)
        f["srv"]["upd"] = dict(fail, why="network", self=dict(files))
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        self.assertEqual([(rows[k]["st"], rows[k]["srv"]["final"]) for k in ("web", "relay")], [("warn", False), ("ok", False)])
        self.assertNotIn("self", rows["relay"]["srv"])
        # older than the release — which files; an updater before 0.18.6 doesn't say: "old" — either way install.sh once
        # (review 2026-10-27, У5)
        f["srv"]["upd"] = dict(fail, why="network", self=dict(files, **{"deploy/relay/update.py": "c" * 40}))
        rows = {r["k"]: r for r in self.p.parts_rows(f)}
        self.assertEqual((rows["relay"]["st"], rows["relay"]["srv"]["self"], "self" in rows["web"]["srv"]), ("warn", ["update.py"], False))
        f["srv"]["upd"] = dict(fail, why="network")
        self.assertEqual({r["k"]: r for r in self.p.parts_rows(f)}["relay"]["srv"]["self"], "old")
        self.assertEqual(pult_parts.srv_status({"state": "done", "self": {"deploy/relay/update.py": "a" * 40, "x": "nope", 5: "a" * 40}})["self"],
                         {"deploy/relay/update.py": "a" * 40})
        f["git"] = dict(self.PARTS_GIT)
        self.assertNotIn("auto", {r["k"]: r for r in self.p.parts_rows(f)}["web"])
        # the install block: the server takes the same release after this computer
        self.p.srv = {"can": ["want"], "upd": None}
        self.upd_reset(dict(self.READY, tag="v9.9.0"))
        self.assertTrue((await self.p.update_view())["srv"])
        self.upd_reset(self.READY)
        self.assertNotIn("srv", await self.p.update_view())
        self.p.srv = None

    async def test_note_health(self):
        # health.json — what the installer waits for: this daemon, when it started, the app's server reached
        self.upd_reset(self.READY)
        self.p.note_health(telegram=False, relay=False)
        self.p.note_health(relay=True)
        h = U.read(U.HEALTH)
        self.assertEqual((h["pid"], h["version"], h["relay"], h["telegram"]), (os.getpid(), pultd.VERSION, True, False))
        self.assertAlmostEqual(h["started"], self.p.t_start)

    async def test_ignores_automation_and_tmp(self):
        await run_hook(ev("UserPromptSubmit", prompt="cron"), entry="sdk-cli")
        tmp_ev = ev("UserPromptSubmit", prompt="tmp")
        tmp_ev["transcript_path"] = "/x/-private-tmp-a/%s.jsonl" % SID
        await run_hook(tmp_ev)
        await asyncio.sleep(0.2)
        self.assertEqual(self.fake.calls, [])

    async def test_permission_allow(self):
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git push"},
                                 permission_suggestions=[{"type": "addRules"}]), wait=False)
        await until(lambda: self.fake.buttons("p:"))
        self.assertIn("git push", self.texts()[-1])
        rid = self.fake.buttons("p:")[0].split(":")[1]
        await self.p.on_callback({"id": "1", "from": {"id": 999}, "data": "p:%s:y" % rid})   # a stranger
        self.assertFalse(self.p.req_by_rid[rid].fut.done())
        await self.p.on_callback({"id": "2", "from": {"id": OWNER}, "data": "p:%s:a" % rid})
        out = json.loads((await proc.stdout.read()).decode())
        d = out["hookSpecificOutput"]["decision"]
        self.assertEqual(d["behavior"], "allow")
        self.assertEqual(d["updatedPermissions"], [{"type": "addRules"}])
        # the edit goes through the outgoing queue: a slow Actions runner took over 5 s (macOS, v0.13.1 on main)
        await until(lambda: any("разрешено и больше не спросит" in t for t in self.texts("editMessageText")), timeout=15)
        # a decision tapped right in Telegram says no "from Telegram": the exact line
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git status"}), wait=False)
        await until(lambda: len(self.fake.buttons("p:")) > 0 and self.fake.buttons("p:")[-1].split(":")[1] != rid)
        rid2 = self.fake.buttons("p:")[-1].split(":")[1]
        await self.p.on_callback({"id": "3", "from": {"id": OWNER}, "data": "p:%s:y" % rid2})
        await proc.stdout.read()
        await until(lambda: any(t.endswith(" → <b>✔️ разрешено</b>") for t in self.texts("editMessageText")), timeout=15)

    async def test_computer_mode_ends_by_itself(self):
        # "Computer" kept Telegram silent with no end: switched on and forgotten, no call came until the owner
        # remembered (review 2026-11-11, T23; Q181). It holds until the morning, then it is "Auto" again
        at = lambda day, h, m=0: time.mktime((2026, 11, day, h, m, 0, 0, 0, -1))
        self.assertEqual(self.p.mode_end(at(11, 10)), at(12, 8))          # picked in the day: tomorrow's morning
        self.assertEqual(self.p.mode_end(at(11, 5)), at(11, 8))           # at night: this morning
        self.assertEqual(self.p.mode_end(at(11, 7, 30)), at(12, 8))       # half an hour before it: not for half an hour
        await self.p.api_prefs(quiet=[23, 7])
        self.assertEqual(self.p.mode_end(at(11, 22)), at(12, 7))          # the morning is where the quiet hours end
        await self.p.api_prefs(quiet=None)
        got = await self.p.api_prefs(mode="mac")
        self.assertEqual((got["mode"], self.p.mode()), ("mac", "mac"))
        self.assertTrue(pultd.MAC_MIN <= got["mode_until"] - time.time() <= 26 * 3600, got["mode_until"])
        self.assertEqual((await self.p.api_overview())["mac"]["until"], got["mode_until"])
        self.assertIn(time.strftime(" До %H:%M — потом снова «Авто».", time.localtime(got["mode_until"])), self.p.panel_text())
        self.assertFalse(await self.p.page_now())
        await self.p.mode_over()                                          # not yet
        self.assertEqual(self.p.mode(), "mac")
        self.store.put("prefs", dict(self.p.prefs(), mode_until=time.time() - 1))
        self.assertEqual(self.p.mode(), "auto")                           # at once, before anything is written
        await self.p.mode_over()
        p = self.p.prefs()
        self.assertEqual((p["mode"], p["mode_until"]), ("auto", None))
        self.assertNotIn("потом снова", self.p.panel_text())
        # "Phone" has no end; a "Computer" picked before it had one gets its morning
        self.assertIsNone((await self.p.api_prefs(mode="phone"))["mode_until"])
        self.store.put("prefs", dict(self.p.prefs(), mode="mac", mode_until=None))
        await self.p.mode_over()
        p = self.p.prefs()
        self.assertEqual(p["mode"], "mac")
        self.assertTrue(p["mode_until"] > time.time())
        await self.p.api_prefs(mode="auto")

    async def test_always_is_said_before_the_tap(self):
        # the request in Telegram and the app's card say what "Always allow" would allow, and where (UX7)
        sug = [{"type": "addRules", "destination": "localSettings", "behavior": "allow",
                "rules": [{"toolName": "Bash", "ruleContent": "git push *"}]}]
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git push origin main"},
                                 permission_suggestions=sug), wait=False)
        await until(lambda: self.fake.buttons("p:"))
        said = "«Всегда» разрешит: команду <code>git push …</code> — в этом проекте, насовсем"
        self.assertIn("<i>%s</i>" % said, self.texts()[-1])
        rid = self.fake.buttons("p:")[0].split(":")[1]
        item = self.p.req_item(self.p.req_by_rid[rid])
        self.assertEqual((item["suggest"], item["always"]), (True, said))
        await self.p.on_callback({"id": "1", "from": {"id": OWNER}, "data": "p:%s:a" % rid})
        d = json.loads((await proc.stdout.read()).decode())["hookSpecificOutput"]["decision"]
        self.assertEqual(d["updatedPermissions"], sug)            # applied as they came
        # nothing suggested — no button, no line, no field
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git status"}), wait=False)
        await until(lambda: len(self.fake.buttons("p:")) > 0 and self.fake.buttons("p:")[-1].split(":")[1] != rid)
        rid2 = self.fake.buttons("p:")[-1].split(":")[1]
        self.assertNotIn("Всегда", self.texts()[-1])
        self.assertNotIn("always", self.p.req_item(self.p.req_by_rid[rid2]))
        await self.p.on_callback({"id": "2", "from": {"id": OWNER}, "data": "p:%s:y" % rid2})
        await proc.stdout.read()

    async def test_permission_decided_in_flight(self):
        # decided while its message was still on its way (the computer's dialog, the app or a tap in that very moment):
        # the message closes as soon as its id is known — before, it kept Allow / Deny on a decided request for ever
        orig = self.p.send

        async def send(*a, **kw):
            m = await orig(*a, **kw)
            if kw.get("kind") == "perm":
                self.p.act(next(iter(self.p.req_by_rid.values())), "y")
            return m
        with mock.patch.object(self.p, "send", send):
            proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "git status"}), wait=False)
            out = json.loads((await proc.stdout.read()).decode())
        self.assertEqual(out["hookSpecificOutput"]["decision"]["behavior"], "allow")
        await until(lambda: any(t.endswith(" → <b>✔️ разрешено</b>") for t in self.texts("editMessageText")))

    async def test_permission_deny_by_reply(self):
        # a hook whose console isn't UTF-8 (Windows uses the system code page) still reads and writes UTF-8
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input={"command": "rm -rf сборка"}),
                              wait=False, extra_env={"PYTHONIOENCODING": "latin-1"})
        await until(lambda: self.p.req_by_msg)
        self.assertIn("rm -rf сборка", self.texts()[-1])
        msg_id = next(iter(self.p.req_by_msg))
        await self.p.on_message({"message_id": 5, "from": {"id": OWNER}, "chat": {"id": CHAT}, "text": "не надо, сначала бэкап",
                                 "message_thread_id": 77, "is_topic_message": True,
                                 "reply_to_message": {"message_id": msg_id}})
        d = json.loads((await proc.stdout.read()).decode())["hookSpecificOutput"]["decision"]
        self.assertEqual(d["behavior"], "deny")
        self.assertIn("сначала бэкап", d["message"])

    async def test_file_answers_question(self):
        # a file in reply to Claude's question lands in the project and its path is the answer: an audio file's words
        # were the answer until 2026-12-09, a document's — an empty one. One in reply to a question already answered
        # goes on like any file (the rest of an album sent in reply), not "already answered" with the file dropped
        proj = TMP / ("proj-" + self._testMethodName)
        (proj / ".git").mkdir(parents=True)
        self.store.set_topic(PKEY, str(proj), "proj", 77)
        qs = [{"question": "Пришлёшь запись?", "header": "Запись", "multiSelect": False,
               "options": [{"label": "Да"}, {"label": "Нет"}]}]
        proc = await run_hook(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input={"questions": qs}), wait=False)
        await until(lambda: self.p.req_by_msg)
        base = {"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_thread_id": 77, "is_topic_message": True,
                "reply_to_message": {"message_id": next(iter(self.p.req_by_msg))}}
        aud = {"audio": {"file_id": "CQAC", "file_name": "Standard recording 5.mp3", "mime_type": "audio/mpeg", "file_size": 10}}
        await self.p.on_message(dict(base, message_id=5, **aud))
        d = json.loads((await asyncio.wait_for(proc.stdout.read(), 10)).decode())["hookSpecificOutput"]["decision"]
        p = os.path.join(F.drop_dir(str(proj)), "Standard recording 5.mp3")
        self.assertEqual(d["updatedInput"]["answers"], {"Пришлёшь запись?": "[Attachment from Telegram: %s]" % p})
        self.assertEqual(Path(p).read_bytes(), self.fake.file_bytes)
        with mock.patch.object(self.p, "route", mock.AsyncMock()) as route:
            await self.p.on_message(dict(base, message_id=6, caption="и эту", **aud))
        self.assertEqual(R.attachments(route.call_args.args[3]), ("и эту", [p[:-4] + " (2).mp3"]))
        self.assertNotIn(I.T("q.already", "ru"), self.texts())
        # answered in the app while the file was on its way: the answer stays as given, the file goes on like any file
        proc = await run_hook(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input={"questions": qs}), wait=False)
        await until(lambda: self.p.req_by_msg)
        qid, (req, _) = next(iter(self.p.req_by_msg.items()))
        take = self.p.take_files

        async def meanwhile(*a):
            self.p.answer_question(req, 0, ["Да"])
            return await take(*a)
        with mock.patch.object(self.p, "take_files", meanwhile), mock.patch.object(self.p, "route", mock.AsyncMock()) as route:
            await self.p.on_message(dict(base, message_id=7, reply_to_message={"message_id": qid}, **aud))
        d = json.loads((await asyncio.wait_for(proc.stdout.read(), 10)).decode())["hookSpecificOutput"]["decision"]
        self.assertEqual(d["updatedInput"]["answers"], {"Пришлёшь запись?": "Да"})
        self.assertEqual(R.attachments(route.call_args.args[3]), ("", [p[:-4] + " (3).mp3"]))

    async def test_question(self):
        qs = [{"question": "Какой цвет?", "header": "Цвет", "multiSelect": False,
               "options": [{"label": "Красный"}, {"label": "Синий"}]},
              {"question": "Что ещё?", "header": "Ещё", "multiSelect": True,
               "options": [{"label": "A"}, {"label": "B"}, {"label": "C"}]}]
        proc = await run_hook(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input={"questions": qs}),
                              wait=False)
        await until(lambda: len([b for b in self.fake.buttons("q:") if b.endswith(":ok")]) == 1)
        rid = self.fake.buttons("q:")[0].split(":")[1]
        for data in ("q:%s:0:1", "q:%s:1:0", "q:%s:1:2", "q:%s:1:2", "q:%s:1:1", "q:%s:1:ok"):
            await self.p.on_callback({"id": "x", "from": {"id": OWNER}, "data": data % rid})
        d = json.loads((await proc.stdout.read()).decode())["hookSpecificOutput"]["decision"]
        self.assertEqual(d["updatedInput"]["answers"], {"Какой цвет?": "Синий", "Что ещё?": "A, B"})
        self.assertEqual(d["updatedInput"]["questions"], qs)

    async def test_question_advice(self):
        # Claude's advice in a multi-select question is checked from the start — in Telegram and for the app — so
        # "Done" alone takes it; a single choice stays one tap with nothing checked (0.18.4)
        qs = [{"question": "Что выкладываем?", "header": "Выкладка", "multiSelect": True,
               "options": [{"label": "Сервер (Рекомендую)"}, {"label": "Выпуск на GitHub"}, {"label": "Другу (Recommended)"}]},
              {"question": "Лицензия?", "header": "Лицензия", "multiSelect": False,
               "options": [{"label": "MIT (Recommended)"}, {"label": "Apache-2.0"}]}]
        proc = await run_hook(ev("PermissionRequest", tool_name="AskUserQuestion", tool_input={"questions": qs}),
                              wait=False)
        await until(lambda: len([t for t in self.texts() if "Лицензия?" in t]) == 1)
        first = next(t for t in self.texts() if "Что выкладываем?" in t)
        self.assertIn("☑️ Сервер (Рекомендую)", first)
        self.assertIn("▫️ Выпуск на GitHub", first)
        self.assertIn("совет Claude уже отмечен", first)
        self.assertNotIn("☑️", next(t for t in self.texts() if "Лицензия?" in t))
        rid = self.fake.buttons("q:")[0].split(":")[1]
        self.assertEqual(self.p.req_item(self.p.req_by_rid[rid])["picks"],
                         {"0": ["Сервер (Рекомендую)", "Другу (Recommended)"]})
        for data in ("q:%s:0:2", "q:%s:0:ok", "q:%s:1:1"):          # one piece of advice unchecked, Done; the license
            await self.p.on_callback({"id": "x", "from": {"id": OWNER}, "data": data % rid})
        d = json.loads((await proc.stdout.read()).decode())["hookSpecificOutput"]["decision"]
        self.assertEqual(d["updatedInput"]["answers"], {"Что выкладываем?": "Сервер (Рекомендую)", "Лицензия?": "Apache-2.0"})

    async def test_answered_on_mac(self):
        inp = {"command": "make deploy"}
        proc = await run_hook(ev("PermissionRequest", tool_name="Bash", tool_input=inp), wait=False)
        await until(lambda: self.p.req_by_msg)
        await run_hook(ev("PostToolUse", tool_name="Bash", tool_input=inp))
        self.assertEqual((await proc.stdout.read()).decode(), "")
        await until(lambda: any("разрешено на компьютере" in t for t in self.texts("editMessageText")))

    async def test_hook_killed(self):
        proc = await run_hook(ev("PermissionRequest", tool_name="Write", tool_input={"file_path": "/a"}), wait=False)
        await until(lambda: self.p.req_by_msg)
        proc.kill()
        await proc.wait()
        await until(lambda: any("решено на компьютере" in t for t in self.texts("editMessageText")))
        self.assertEqual(self.p.req_by_rid, {})

    async def test_projects(self):
        # the project list is built in a separate thread — SQLite must not be used from there (bug of 2026-10-15)
        base = TMP / "claude-projects"
        (base / PKEY).mkdir(parents=True, exist_ok=True)
        (base / PKEY / "a.jsonl").write_text("{}")
        (base / "-private-tmp-x").mkdir(exist_ok=True)
        (base / "-private-tmp-x" / "b.jsonl").write_text("{}")
        real = TMP / "real-proj"
        real.mkdir(exist_ok=True)
        self.store.set_topic(PKEY, str(real), "proj", None)
        old, pultd.CLAUDE_PROJECTS = pultd.CLAUDE_PROJECTS, base
        try:
            await self.p.on_message({"message_id": 1, "from": {"id": OWNER}, "chat": {"id": CHAT}, "text": "/projects"})
        finally:
            pultd.CLAUDE_PROJECTS = old
        self.assertEqual(len(self.fake.buttons("o:")), 1)
        tok = self.fake.buttons("o:")[0][2:]
        self.assertEqual(self.p.offers[tok], ("open", PKEY, str(real), None))
        self.assertNotIn("message_thread_id", self.fake.of("sendMessage")[-1])        # the reply goes to "General"
        note = await self.p.on_offer("o:" + tok, 0)
        self.assertEqual(note, "real-proj")
        self.assertEqual(len(self.fake.of("createForumTopic")), 1)
        self.assertIn("t.me/c/123/77", self.fake.of("sendMessage")[-1]["text"])        # link to the topic

    async def test_general_and_own_topic(self):
        # text in "General" and in a topic the owner created is not lost: pick a project → run
        real = TMP / "real-proj2"
        real.mkdir(exist_ok=True)
        base = TMP / "claude-projects2"
        (base / PKEY).mkdir(parents=True, exist_ok=True)
        (base / PKEY / "a.jsonl").write_text("{}")
        self.store.set_topic(PKEY, str(real), "proj", 77)
        runs = []

        async def drive(sid, path, text, origin, **kw):
            runs.append((path, text, origin, kw.get("quote", True)))
        self.p.drive = drive
        old, pultd.CLAUDE_PROJECTS = pultd.CLAUDE_PROJECTS, base
        try:
            await self.p.on_message({"message_id": 20, "from": {"id": OWNER}, "chat": {"id": CHAT}, "text": "Проверь логи"})
            tok = self.fake.buttons("o:")[-1][2:]
            self.assertEqual(self.p.offers[tok][0], "new")
            await self.p.on_offer("o:" + tok, 0)
            self.assertEqual(runs[-1], (str(real), "Проверь логи", 20, False))
            self.assertIn("Запустил", self.fake.of("sendMessage")[-1]["text"])
            # the owner's own topic 900, not bound to a project
            await self.p.on_message({"message_id": 21, "from": {"id": OWNER}, "chat": {"id": CHAT}, "text": "Ещё задача",
                                     "message_thread_id": 900, "is_topic_message": True})
            self.assertEqual(self.fake.of("sendMessage")[-1]["message_thread_id"], "900")
            tok = self.fake.buttons("o:")[-1][2:]
            self.assertEqual(self.p.offers[tok][0], "bind")
            await self.p.on_offer("o:" + tok, 900)
            self.assertEqual(self.store.topic(PKEY)["thread"], 900)
            self.assertEqual(runs[-1], (str(real), "Ещё задача", 21, True))
        finally:
            pultd.CLAUDE_PROJECTS = old

    def test_system_prompt(self):
        from types import SimpleNamespace
        d = SimpleNamespace(path="/x", resume=None, fork=False, sid="s", _wait_hook=None, d=self.p)
        o = pultd.Driven.options(d)
        self.assertEqual(o.system_prompt, {"type": "preset", "preset": "claude_code"})
        self.assertEqual(o.env["CLAUDE_CODE_ENTRYPOINT"], "claude-vscode")        # otherwise VS Code hides the session
        self.assertEqual(o.setting_sources, ["user", "project", "local"])

    async def test_choice_marks(self):
        # a choice made with a button: the message keeps its text, says what was picked and loses its buttons; its
        # other buttons do nothing after that; a menu (projects to open) stays as it is; "Log out everywhere" says when
        runs = []

        async def drive(sid, path, text, origin, **kw):
            runs.append(text)
        self.p.drive = drive
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", title="Отчёт")
        await self.p.ask_target(self.store.topic(PKEY), "Новая задача", 10, 77)
        q = self.fake.of("sendMessage")[-1]
        cm = {"message_id": 4242, "text": q["text"], "reply_markup": json.loads(q["reply_markup"]),
              "message_thread_id": 77, "is_topic_message": True}
        sess, new = self.fake.buttons("t:")
        await self.p.on_callback({"id": "c1", "from": {"id": OWNER}, "data": new, "message": cm})
        self.assertEqual(runs, ["Новая задача"])
        await until(lambda: self.fake.of("editMessageText"))
        e = self.fake.of("editMessageText")[-1]
        self.assertEqual((e["message_id"], e["text"]), ("4242", R.esc(q["text"]) + "\n→ <b>▶️ Новая сессия</b>"))
        self.assertEqual(json.loads(e["reply_markup"]), {"inline_keyboard": []})
        await self.p.on_callback({"id": "c2", "from": {"id": OWNER}, "data": sess, "message": cm})
        self.assertEqual(runs, ["Новая задача"])
        self.assertEqual(self.fake.of("answerCallbackQuery")[-1]["text"], "уже решено")
        # a menu: a link to a project's topic, and the list stays for another tap
        tok = self.p.offer(("open", PKEY, "/Users/x/proj", None))
        menu = {"message_id": 4243, "text": "Проекты", "reply_markup": {"inline_keyboard": [[
            {"text": "proj", "callback_data": "o:" + tok}]]}}
        n = len(self.fake.of("editMessageText"))
        await self.p.on_callback({"id": "c3", "from": {"id": OWNER}, "data": "o:" + tok, "message": menu})
        self.assertIn("t.me/c/123/77", self.fake.of("sendMessage")[-1]["text"])
        await asyncio.sleep(0.05)
        self.assertEqual(len(self.fake.of("editMessageText")), n)
        # "Log out everywhere" under a login alert: the alert keeps its words and says when
        alert = {"message_id": 4244, "text": "🔐 Вход в приложение из новой сети: 10.0.0.0/24 · android 8.0 · "
                                             "приложение открыли.\nЕсли это не ты — выйди везде.",
                 "reply_markup": {"inline_keyboard": [[{"text": "Выйти везде", "callback_data": "k:out"}]]}}
        web = types.SimpleNamespace(logout_all=mock.AsyncMock())
        with mock.patch.object(self.p, "web", web):
            await self.p.on_callback({"id": "c4", "from": {"id": OWNER}, "data": "k:out", "message": alert})
        web.logout_all.assert_awaited_once()
        await until(lambda: self.fake.of("editMessageText")[-1]["message_id"] == "4244")
        self.assertRegex(self.fake.of("editMessageText")[-1]["text"],
                         r"^🔐 Вход .*\nЕсли это не ты — выйди везде\.\n→ <b>вышел везде в \d\d:\d\d</b>$")

    async def test_routing(self):
        calls = []

        async def drive(sid, path, text, origin, **kw):
            calls.append(("drive", path, text))

        self.p.drive = drive
        base = {"from": {"id": OWNER}, "chat": {"id": CHAT}, "message_thread_id": 77, "is_topic_message": True}
        self.store.set_topic(PKEY, "/Users/x/proj", "proj", 77)
        # plain text in a project topic — first the "where to" question (reply_to is the "topic created" notice)
        self.store.touch_session(SID, PKEY, path="/Users/x/proj", title="Отчёт")
        await self.p.on_message(dict(base, message_id=10, text="Новая задача",
                                     reply_to_message={"message_id": 77, "forum_topic_created": {}}))
        self.assertEqual(calls, [])
        opts = [self.p.offers[b[2:]] for b in self.fake.buttons("t:")]
        self.assertEqual([o[0] for o in opts], ["sess", "new"])
        self.assertEqual(opts[0][1], SID)
        await self.p.on_offer("t:" + self.fake.buttons("t:")[-1][2:], 77)
        self.assertEqual(calls[-1], ("drive", "/Users/x/proj", "Новая задача"))
        # /new — a new session right away
        await self.p.on_message(dict(base, message_id=14, text="/new Ещё задача"))
        self.assertEqual(calls[-1], ("drive", "/Users/x/proj", "Ещё задача"))
        calls.clear()
        # a stranger — silence
        await self.p.on_message(dict(base, message_id=11, text="взлом", **{"from": {"id": 5}}))
        self.assertEqual(len(calls), 0)
        # a reply to a message of a session open on the Mac — a fork is offered
        self.store.touch_session(SID, PKEY, path="/Users/x/proj")
        self.store.map_msg(500, SID, "result")
        self.p._agents = (time.monotonic() + 1e6, [{"sessionId": SID, "cwd": "/Users/x/proj"}])
        await self.p.on_message(dict(base, message_id=12, text="продолжи", reply_to_message={"message_id": 500}))
        self.assertTrue(self.fake.buttons("f:"))
        tok = self.fake.buttons("f:")[0][2:]
        self.assertEqual(self.p.offers[tok][:3], (SID, "/Users/x/proj", "продолжи"))
        # the session is closed on the Mac — the same session is continued
        self.p._agents = (time.monotonic() + 1e6, [])
        seen = []

        async def drive2(sid, path, text, origin, resume=None, fork=False, pkey=None, **kw):
            seen.append((sid, resume, fork, kw.get("quote")))
        self.p.drive = drive2
        await self.p.on_message(dict(base, message_id=13, text="ещё", reply_to_message={"message_id": 500}))
        self.assertEqual(seen[-1], (SID, SID, False, True))


def git_repo(path, when, files):
    """A repository with one commit dated `when` (epoch) holding files {name: text} — the folder as a task found it."""
    path.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, GIT_AUTHOR_DATE="@%d" % when, GIT_COMMITTER_DATE="@%d" % when)
    for k, v in files.items():
        (path / k).parent.mkdir(parents=True, exist_ok=True)
        (path / k).write_text(v)
    for cmd in (["init", "-q"], ["config", "user.email", "t@example.invalid"], ["config", "user.name", "t"],
                ["config", "commit.gpgsign", "false"], ["add", "-A"], ["commit", "-qm", "before the task"]):
        subprocess.run(["git", "-C", str(path), *cmd], check=True, env=env, capture_output=True)
    return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()


def codex_conf(folder, **c):
    """The stand-in Codex in folder with these settings (tests/fake_codex.py): → (its command, its settings file)."""
    folder.mkdir(parents=True, exist_ok=True)
    conf = folder / "conf.json"
    conf.write_text(json.dumps(c))
    return fake_codex.launcher(str(folder), str(conf)), conf


class VendorsTest(unittest.TestCase):
    """Other vendors' models inside Claude Code (stage M, step 2): profiles, the session's environment, the key's check."""

    def test_profiles_and_env(self):
        ps = V.profiles({"deepseek": {"models": ["deepseek-v4-pro[1m]", "deepseek-flash", "bad name!"]},
                         "glm": {"url": "http://plain.example"}})
        self.assertEqual(list(ps), ["deepseek", "glm", "kimi", "local"])
        self.assertEqual(ps["deepseek"]["models"], ["deepseek-v4-pro[1m]", "deepseek-flash"])   # a bad name is dropped
        self.assertEqual(ps["glm"]["url"], "https://api.z.ai/api/anthropic")        # only https is taken
        self.assertEqual(V.clean_models("a-1, b-2\nc[1m]"), ["a-1", "b-2", "c[1m]"])
        for bad in ("", "x y z w v u t s r", "no!"):
            with self.assertRaises(ValueError):
                V.clean_models(bad if bad != "x y z w v u t s r" else " ".join("m%d" % i for i in range(9)))
        p = dict(V.profiles()["deepseek"], env={"ANTHROPIC_API_KEY": "theirs", "CLAUDE_CODE_EFFORT_LEVEL": "max"})
        e = V.session_env(p, "k" * 20, "deepseek-v4-pro[1m]")
        self.assertEqual((e["ANTHROPIC_AUTH_TOKEN"], e["ANTHROPIC_API_KEY"]), ("k" * 20, "k" * 20))   # never over these
        self.assertEqual((e["ANTHROPIC_BASE_URL"], e["ANTHROPIC_DEFAULT_OPUS_MODEL"], e["ANTHROPIC_DEFAULT_HAIKU_MODEL"],
                          e["CLAUDE_CODE_SUBAGENT_MODEL"], e["CLAUDE_CODE_ENTRYPOINT"], e["CLAUDE_CODE_AUTO_COMPACT_WINDOW"],
                          e["CLAUDE_CODE_EFFORT_LEVEL"]),
                         ("https://api.deepseek.com/anthropic", "deepseek-v4-pro[1m]", "deepseek-flash", "deepseek-flash",
                          "sdk-py", "786432", "max"))
        for key in ("", "   ", None):                 # with the address alone the subscription's token would go there
            with self.assertRaises(ValueError):
                V.session_env(p, key)
        # the list of models (2026-11-08): the ticks come as a list too; the helpers' model is named, not the second of
        # the line — one of the ticked ones, else the second as before
        self.assertEqual(V.clean_models(["a-1", " b-2 ", "a-1", ""]), ["a-1", "b-2"])
        for bad in ([], ["no!"], ["m%d" % i for i in range(9)]):
            with self.assertRaises(ValueError):
                V.clean_models(bad)
        two = ["deepseek-v4-pro[1m]", "deepseek-flash[1m]", "deepseek-flash"]
        self.assertEqual(V.profiles({"deepseek": {"models": two, "fast": "deepseek-flash"}})["deepseek"]["fast"], "deepseek-flash")
        self.assertEqual(V.profiles({"deepseek": {"models": two, "fast": "gone"}})["deepseek"]["fast"], "deepseek-flash[1m]")
        self.assertEqual(V.profiles({"glm": {"models": ["glm-4.7"]}})["glm"]["fast"], "glm-4.7")
        e = V.session_env(V.profiles({"deepseek": {"models": two, "fast": "deepseek-flash"}})["deepseek"], "k" * 20)
        self.assertEqual((e["ANTHROPIC_DEFAULT_OPUS_MODEL"], e["ANTHROPIC_DEFAULT_HAIKU_MODEL"], e["CLAUDE_CODE_SUBAGENT_MODEL"]),
                         ("deepseek-v4-pro[1m]", "deepseek-flash", "deepseek-flash"))
        self.assertEqual([V.vendor_of_model(m) for m in ("deepseek-flash", "glm-4.7", "kimi-k3", "qwen3", "claude-opus-5-5",
                                                         "<synthetic>", "")],
                         ["deepseek", "glm", "kimi", "other", None, None, None])

    def test_check_key(self):
        p = V.profiles()["deepseek"]
        asked = []

        def answer(code, body):
            def h(req):
                asked.append((str(req.url), req.headers.get("x-api-key"), req.headers.get("authorization"), json.loads(req.content)))
                return httpx.Response(code, json=body)
            return httpx.MockTransport(h)
        run = lambda t, key="k" * 24: asyncio.run(V.check_key(p, key, transport=t))       # noqa: E731
        self.assertEqual(run(answer(200, {"model": "deepseek-flash"})), "deepseek-flash")
        url, xkey, bearer, body = asked[-1]
        self.assertEqual((url, xkey, bearer, body["model"], body["max_tokens"]),
                         ("https://api.deepseek.com/anthropic/v1/messages", "k" * 24, "Bearer " + "k" * 24, "deepseek-flash", 1))
        for code, body, kind in ((401, {"error": {"message": "Authentication Fails"}}, "key"),
                                 (402, {"error": {"message": "Insufficient Balance"}}, "balance"),
                                 (400, {"error": {"message": "Model Not Exist"}}, "model"),
                                 (500, {"error": {"message": "boom"}}, "other")):
            with self.assertRaises(V.VendorError) as e:
                run(answer(code, body))
            self.assertEqual(e.exception.kind, kind)
        with self.assertRaises(V.VendorError) as e:
            run(answer(200, {}), key="short")
        self.assertEqual(e.exception.kind, "key")

        def down(req):
            raise httpx.ConnectError("no route")
        with self.assertRaises(V.VendorError) as e:
            run(httpx.MockTransport(down))
        self.assertEqual(e.exception.kind, "net")

    def test_local(self):
        # one's own model (stage M, step 6): only this computer's address; a model only with tools and a context
        # known and big enough; one model for every role, its context the compaction window; no key — the stand-in
        self.assertTrue(all(V.url_ok("local", u) for u in ("http://127.0.0.1:11434", "http://localhost", "http://[::1]:8080/")))
        self.assertFalse(any(V.url_ok("local", u) for u in ("http://10.20.10.5:11434", "http://127.0.0.1.evil.com",
                                                             "http://localhost@evil.com", "ftp://127.0.0.1")))
        self.assertFalse(V.url_ok("deepseek", "http://127.0.0.1:11434"))      # plain http only for one's own model
        conf = {"local": {"on": True, "url": "http://localhost:11500", "models": ["small", "gemma4-32k", "noctx"],
                          "ctx": {"small": 8192, "gemma4-32k": 32768}}}
        p = V.profiles(conf)["local"]
        self.assertEqual((p["models"], p["on"], p["url"], p["tools"]), (["gemma4-32k"], True, "http://localhost:11500",
                                                                        list(V.LOCAL_TOOLS)))
        self.assertFalse(V.profiles({"local": dict(conf["local"], ctx={"small": 8192})})["local"]["on"])
        self.assertFalse(V.profiles({"local": dict(conf["local"], on=False)})["local"]["on"])
        # every model of the server that can take a task (the list's rows) — from its last answer, ticked or not
        found = {"models": [{"name": "a-32k", "ctx": 32768, "tools": True}, {"name": "a", "ctx": None, "tools": True},
                            {"name": "b-16k", "ctx": 16384, "tools": True}, {"name": "emb", "ctx": 32768, "tools": False}]}
        pf = V.profiles({"local": dict(conf["local"], models=["b-16k"], ctx={"a-32k": 32768, "b-16k": 16384}, found=found)})["local"]
        self.assertEqual((pf["fit"], pf["models"], pf["fast"]), (["a-32k", "b-16k"], ["b-16k"], "b-16k"))
        self.assertEqual(p["fit"], ["gemma4-32k"])                       # a store from before the list: its models
        e = V.session_env(p, V.LOCAL_KEY)
        self.assertEqual({k: e[k] for k in ("ANTHROPIC_DEFAULT_OPUS_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                                            "CLAUDE_CODE_SUBAGENT_MODEL", "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
                                            "CLAUDE_CODE_MAX_OUTPUT_TOKENS", "ANTHROPIC_API_KEY")},
                         {"ANTHROPIC_DEFAULT_OPUS_MODEL": "gemma4-32k", "ANTHROPIC_DEFAULT_HAIKU_MODEL": "gemma4-32k",
                          "CLAUDE_CODE_SUBAGENT_MODEL": "gemma4-32k", "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "32768",
                          "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "8192", "ANTHROPIC_API_KEY": V.LOCAL_KEY})
        # tool search off — or Claude Code 2.1.318+ adds a sixth tool, DeferredToolPlaceholder; a cloud vendor keeps it
        self.assertEqual(e["ENABLE_TOOL_SEARCH"], "false")
        self.assertNotIn("ENABLE_TOOL_SEARCH", V.session_env(V.profiles()["deepseek"], "k" * 20))
        with self.assertRaises(ValueError):                  # a model whose context Pult doesn't know never runs
            V.session_env(p, V.LOCAL_KEY, "noctx")
        # what Ollama 0.40.14 answered on 2026-11-04 and 2026-11-08 (cut down): tags with sizes and parameters, show
        # with the Modelfile's FROM — a copy made with a context has its base's weights — an empty /v1/messages: 400
        asked, shown = [], []
        blob = "FROM /usr/share/ollama/.ollama/models/blobs/sha256-%s\nTEMPLATE {{ .Prompt }}\n"
        w_gemma, w_qwen = "bb722270d54346adc198f213851dbe0207e87c3e" + "c" * 24, "a9d0a3e1d8c91732a3812becd31f8d4a" + "d" * 32
        made = {}                                                       # the server's own copies (/api/create)

        def ollama(req):
            asked.append((req.method, req.url.path))
            path = req.url.path
            if path == "/api/version":
                return httpx.Response(200, json={"version": "0.40.14"})
            if path == "/api/tags":
                return httpx.Response(200, json={"models": [
                    {"name": "gemma4-32k:latest", "size": 8021618957, "details": {"parameter_size": "11.9B"}},
                    {"name": "qwen3.5:4b", "size": 3324173934, "details": {"parameter_size": "4.2B"}},
                    {"name": "gpt-oss:120b-cloud"}, {"name": "nomic-embed:latest", "size": 274302450},
                    {"name": "gemma4:12b", "size": 8021618941, "details": {"parameter_size": "11.9B"}}] +
                    [{"name": n + ":latest", "size": 3324173950, "details": {"parameter_size": "4.2B"}} for n in made]})
            if path == "/api/show":
                m = json.loads(req.content)["model"]
                shown.append(m)
                return httpx.Response(200, json=dict({
                    "gemma4-32k:latest": {"parameters": "top_p                          0.95\nnum_ctx                        32768",
                                          "capabilities": ["completion", "vision", "tools", "thinking"],
                                          "modelfile": blob % w_gemma, "model_info": {"gemma4.context_length": 262144}},
                    "gemma4:12b": {"parameters": "top_p 0.95", "capabilities": ["completion", "tools"],
                                   "modelfile": blob % w_gemma, "model_info": {"gemma4.context_length": 262144}},
                    "qwen3.5:4b": {"parameters": "temperature                    1", "capabilities": ["completion", "tools"],
                                   "modelfile": blob % w_qwen, "model_info": {"qwen35.context_length": 262144}},
                    "nomic-embed:latest": {"parameters": "num_ctx 8192", "capabilities": ["embedding"]}},
                    **{n + ":latest": {"parameters": "num_ctx %d" % c, "capabilities": ["completion", "tools"],
                                       "modelfile": blob % w_qwen} for n, c in made.items()})[m])
            if path == "/api/create":
                body = json.loads(req.content)
                if body.get("stream") is not False or set(body) != {"model", "from", "parameters", "stream"}:
                    return httpx.Response(400, json={"error": "unexpected body"})
                made[body["model"]] = body["parameters"]["num_ctx"]
                return httpx.Response(200, json={"status": "success"})
            if path == "/v1/messages":
                return httpx.Response(400, json={"type": "error", "error": {"type": "invalid_request_error",
                                                                            "message": "model is required"}})
            return httpx.Response(404, text="404 page not found")
        got = asyncio.run(V.check_local("http://127.0.0.1:11434/", transport=httpx.MockTransport(ollama)))
        self.assertEqual(got, {"version": "0.40.14", "models": [
            {"name": "gemma4-32k", "ctx": 32768, "tools": True, "size": 8021618957, "params": "11.9B", "max": 262144, "w": "bb722270d543"},
            {"name": "qwen3.5:4b", "ctx": None, "tools": True, "size": 3324173934, "params": "4.2B", "max": 262144, "w": "a9d0a3e1d8c9"},
            {"name": "nomic-embed", "ctx": 8192, "tools": False, "size": 274302450, "params": None, "max": None, "w": None},
            {"name": "gemma4:12b", "ctx": None, "tools": True, "size": 8021618941, "params": "11.9B", "max": 262144, "w": "bb722270d543"}]})
        self.assertNotIn(("POST", "/api/generate"), asked)              # nothing loaded: no request that runs a model
        # which are one: the copy with a context and its base share the weights, and only the copy fits
        self.assertEqual(V.kin(got["models"]), {"gemma4-32k": {"from": "gemma4:12b"}, "gemma4:12b": {"copy": "gemma4-32k"}})
        self.assertEqual([m["name"] for m in got["models"] if V.fits(m)], ["gemma4-32k"])
        # a copy with a context, on the owner's tap: the server makes it from the model — never over another's name
        self.assertEqual(V.copy_name("qwen3.5:4b", 32768, set()), "qwen3.5-4b-32k")
        self.assertEqual(V.copy_name("library/qwen:latest", 16384, {"library-qwen-16k:latest"}), "library-qwen-16k-2")
        new = asyncio.run(V.make_copy("http://127.0.0.1:11434", "qwen3.5:4b", 32768, {m["name"] for m in got["models"]},
                                      transport=httpx.MockTransport(ollama)))
        self.assertEqual((new, made), ("qwen3.5-4b-32k", {"qwen3.5-4b-32k": 32768}))
        again = asyncio.run(V.check_local("http://127.0.0.1:11434", transport=httpx.MockTransport(ollama)))
        self.assertEqual(V.kin(again["models"])["qwen3.5:4b"], {"copy": "qwen3.5-4b-32k"})
        refused = httpx.MockTransport(lambda req: httpx.Response(500, json={"error": "model 'x' not found"}))
        with self.assertRaises(V.VendorError) as e:
            asyncio.run(V.make_copy("http://127.0.0.1:11434", "x", 32768, set(), transport=refused))
        self.assertEqual((e.exception.kind, e.exception.text), ("other", "model 'x' not found"))
        with self.assertRaises(V.VendorError) as e:
            asyncio.run(V.make_copy("http://10.0.0.2:11434", "x", 32768, set(), transport=refused))
        self.assertEqual(e.exception.kind, "url")                        # only this computer's address, as the check
        self.assertNotIn("gpt-oss:120b-cloud", shown)                    # a cloud model isn't one's own: not even asked
        old = lambda req: httpx.Response(404, text="404 page not found") if req.url.path == "/v1/messages" else ollama(req)  # noqa: E731
        for transport, url, kind in ((httpx.MockTransport(old), "http://127.0.0.1:11434", "proto"),
                                     (httpx.MockTransport(ollama), "http://10.0.0.2:11434", "url"),
                                     (httpx.MockTransport(lambda req: httpx.Response(200, text="<html>")), "http://localhost", "proto")):
            with self.assertRaises(V.VendorError) as e:
                asyncio.run(V.check_local(url, transport=transport))
            self.assertEqual(e.exception.kind, kind)

        def down(req):
            raise httpx.ConnectError("no route")
        with self.assertRaises(V.VendorError) as e:
            asyncio.run(V.check_local("http://127.0.0.1:11434", transport=httpx.MockTransport(down)))
        self.assertEqual(e.exception.kind, "net")
        self.assertTrue(asyncio.run(V.reach("http://127.0.0.1:11434", transport=httpx.MockTransport(ollama))))
        self.assertFalse(asyncio.run(V.reach("http://127.0.0.1:11434", transport=httpx.MockTransport(down))))

    def test_local_panel(self):
        # one's own model's panel (stage M, step 6.4): the reader's address beside Ollama's; its answer taken only as far
        # as it is what it should be; the models by their weights; what a removal gives back; the room kept on a disk;
        # names that can be pulled; what Ollama 0.40.14 answers for tags, ps, pull, generate and delete
        self.assertEqual([V.info_url(u) for u in ("http://127.0.0.1:11434", "http://localhost:11500/", "http://10.0.0.2:11434")],
                         ["http://127.0.0.1:11436", "http://localhost:11436", None])
        good = {"name": "homelab", "disk": {"label": "C:", "total": 100, "free": 40}, "gpu": [{"name": "RTX", "total": 16, "used": 20}]}
        self.assertEqual(V.clean_info(good), {"name": "homelab", "disk": {"label": "C:", "total": 100, "free": 40},
                                              "gpu": {"name": "RTX", "total": 16, "used": 16}})        # more used than there is: all
        self.assertEqual(V.clean_info({"name": " ", "disk": {"total": 10, "free": 11}, "gpu": [{"total": "16", "used": 1}]}), {"name": None})
        self.assertIsNone(V.clean_info(["no"]))
        G = 1000 ** 3
        ms = [{"name": "q-32k", "ctx": 32768, "tools": True, "size": 6 * G, "w": "q"}, {"name": "q", "ctx": None, "tools": True, "size": 6 * G, "w": "q"},
              {"name": "s", "ctx": None, "tools": True, "size": 3 * G, "w": "s"}, {"name": "big-64k", "ctx": 65536, "tools": True, "size": 9 * G, "w": None}]
        self.assertEqual(V.families(ms), [{"size": 9 * G, "head": "big-64k", "rest": []}, {"size": 6 * G, "head": "q", "rest": ["q-32k"]},
                                          {"size": 3 * G, "head": "s", "rest": []}])
        self.assertEqual([V.frees(ms, n) for n in ("q-32k", "q", "s", "big-64k", "nope")], [0, 0, 3 * G, 9 * G, 0])
        self.assertEqual((V.reserve(2047249215488), V.reserve(200 * G), V.reserve(None)), (60 * G, 20 * G, 60 * G))
        self.assertEqual(V.vram_need(int(8.02 * G)), int(8.02 * G * 1.2))
        self.assertEqual([V.pull_name(n) for n in ("qwen3.5:14b", "user/model", " gemma4 ")],
                         [("library", "qwen3.5", "14b"), ("user", "model", "latest"), ("library", "gemma4", "latest")])
        for bad in ("gpt-oss:120b-cloud", "qwen3.5:cloud", "hf.co/user/model", "registry.example.com/m", "a/b/c", "bad name", ""):
            with self.assertRaises(ValueError):
                V.pull_name(bad)
        asked = []

        def server(req):
            asked.append((req.method, req.url.port, req.url.path, req.content and json.loads(req.content)))
            if req.url.port == V.INFO_PORT:
                return httpx.Response(200, json=good)
            return httpx.Response(200, json={
                "/api/version": {"version": "0.40.14"},
                "/api/tags": {"models": [{"name": "gemma4-32k:latest", "size": 8021618957, "digest": "b1063f10e8c3abc"},
                                         {"name": "gpt-oss:120b-cloud", "size": 384}]},
                "/api/ps": {"models": [{"name": "gemma4-32k:latest", "size_vram": 1503238553, "expires_at": "2026-11-08T17:04:00.1+03:00"}]},
                "/api/generate": {"model": "gemma4-32k", "done": True, "done_reason": "unload"}, "/api/delete": {}}[req.url.path])
        got = asyncio.run(V.local_now("http://127.0.0.1:11434", transport=httpx.MockTransport(server)))
        self.assertEqual(got, {"version": "0.40.14", "tags": [{"name": "gemma4-32k", "size": 8021618957, "digest": "b1063f10e8c3"}],
                               "ps": [{"name": "gemma4-32k", "until": "2026-11-08T17:04:00.1+03:00", "vram": 1503238553}],
                               "info": V.clean_info(good)})
        self.assertNotIn("/api/generate", [a[2] for a in asked])         # a look loads nothing
        no_reader = lambda req: httpx.Response(404, text="404 page not found") if req.url.port == V.INFO_PORT else server(req)  # noqa: E731
        self.assertIsNone(asyncio.run(V.local_now("http://localhost:11434", transport=httpx.MockTransport(no_reader)))["info"])
        with self.assertRaises(V.VendorError) as e:
            asyncio.run(V.local_now("http://10.0.0.2:11434", transport=httpx.MockTransport(server)))
        self.assertEqual(e.exception.kind, "url")
        asyncio.run(V.unload("http://127.0.0.1:11434", "gemma4-32k", transport=httpx.MockTransport(server)))
        asyncio.run(V.delete("http://127.0.0.1:11434", "qwen3.5:4b", transport=httpx.MockTransport(server)))
        self.assertEqual(asked[-2:], [("POST", 11434, "/api/generate", {"model": "gemma4-32k", "keep_alive": 0}),
                                      ("DELETE", 11434, "/api/delete", {"model": "qwen3.5:4b"})])
        with self.assertRaises(V.VendorError) as e:
            asyncio.run(V.delete("http://127.0.0.1:11434", "x", transport=httpx.MockTransport(
                lambda req: httpx.Response(404, json={"error": "model 'x' not found"}))))
        self.assertEqual((e.exception.kind, e.exception.text), ("other", "model 'x' not found"))
        # the registry's manifest: the layers' sizes; no such model — None
        man = lambda req: httpx.Response(200, json={"layers": [{"size": 9000000000}, {"size": 100000000}, {"size": 485}]}) \
            if req.url.path == "/v2/library/qwen3.5/manifests/14b" and req.headers["accept"] == V.MANIFEST else httpx.Response(404)  # noqa: E731
        self.assertEqual(asyncio.run(V.pull_size("qwen3.5:14b", transport=httpx.MockTransport(man))), 9100000485)
        self.assertIsNone(asyncio.run(V.pull_size("qwen3.5:99b", transport=httpx.MockTransport(man))))
        # a download as Ollama 0.40.14 streams it (server/download.go): each layer's total and completed, then success
        lines = [{"status": "pulling manifest"}, {"status": "pulling 02d45dc1a0ac", "digest": "sha256:02d4", "total": 9000, "completed": 1000},
                 {"status": "pulling 3e1f00000000", "digest": "sha256:3e1f", "total": 100, "completed": 100},
                 {"status": "pulling 02d45dc1a0ac", "digest": "sha256:02d4", "total": 9000, "completed": 9000},
                 {"status": "verifying sha256 digest"}, {"status": "writing manifest"}, {"status": "success"}]
        stream = lambda body: httpx.MockTransport(lambda req: httpx.Response(200, text="\n".join(json.dumps(x) for x in body)))  # noqa: E731
        seen = []
        self.assertIsNone(asyncio.run(V.pull("http://127.0.0.1:11434", "qwen3.5:14b", lambda *a: seen.append(a), transport=stream(lines))))
        self.assertEqual([s[:2] for s in seen if s[1]], [(1000, 9000), (1100, 9100), (9100, 9100), (9100, 9100), (9100, 9100), (9100, 9100)])
        for body, words in ((lines[:2] + [{"error": "no space left on device"}], "no space left on device"), (lines[:3], "without success")):
            with self.assertRaises(V.VendorError) as e:
                asyncio.run(V.pull("http://127.0.0.1:11434", "qwen3.5:14b", lambda *a: None, transport=stream(body)))
            self.assertIn(words, e.exception.text)

    def test_model_tune(self):
        # a model's settings (stage M, step 6.5): /api/show's parameters as Ollama 0.40.14 writes them; the cache's cost by
        # a model's make — gemma4's window layers, qwen3.5's state layers — and the card a context would take, against the
        # measure of 2026-11-04 (gemma4-32k with 32K: 9741 MiB); the values a setting takes; the tools by the context;
        # the requests: a look loads nothing, a save keeps the model as it was once and writes over its own name (an
        # empty prompt as a space: Ollama writes none), back — from the kept copy, which goes; lists hide the kept copies
        text = ('num_ctx                        65536\nrepeat_penalty                 1.12\nstop                           "<|turn>"\n'
                'stop                           "<turn|>"\ntemperature                    0.6\ntop_k                          40\ntop_p                          0.92')
        self.assertEqual(V.parse_params(text), {"num_ctx": 65536, "repeat_penalty": 1.12, "stop": ["<|turn>", "<turn|>"],
                                                "temperature": 0.6, "top_k": 40, "top_p": 0.92})
        self.assertEqual(V.parse_params('stop "<end>"\nmin_p 1e-05\n\njunk'), {"stop": "<end>", "min_p": 1e-05})
        g4 = {"general.architecture": "gemma4", "gemma4.block_count": 48, "gemma4.attention.head_count_kv": ([8] * 5 + [1]) * 8,
              "gemma4.attention.key_length": 512, "gemma4.attention.value_length": 512, "gemma4.attention.key_length_swa": 256,
              "gemma4.attention.value_length_swa": 256, "gemma4.attention.sliding_window": 1024,
              "gemma4.attention.sliding_window_pattern": ([True] * 5 + [False]) * 8}
        q35 = {"general.architecture": "qwen35", "qwen35.block_count": 32, "qwen35.attention.head_count": 16,
               "qwen35.attention.head_count_kv": 4, "qwen35.attention.key_length": 256, "qwen35.attention.value_length": 256,
               "qwen35.attention.recurrent_layers": ([True] * 3 + [False]) * 8, "qwen35.full_attention_interval": 4}
        self.assertEqual(V.kv_cost(g4), (8 * 1 * 1024 * 2, 40 * 8 * 512 * 2 * 1024))      # 16 KB a token; 0.34 GB a window
        self.assertEqual(V.kv_cost(q35), (8 * 4 * 512 * 2, 0))
        self.assertEqual(V.kv_cost({k: v for k, v in q35.items() if "recurrent" not in k}), (8 * 4 * 512 * 2, 0))   # by the interval
        plain = {"general.architecture": "llama", "llama.block_count": 32, "llama.attention.head_count_kv": 8,
                 "llama.attention.head_count": 32, "llama.embedding_length": 4096}
        self.assertEqual(V.kv_cost(plain), (32 * 8 * 256 * 2, 0))                      # no lengths: the width over the heads
        for bad in ({}, {"general.architecture": "x"}, {"general.architecture": "x", "x.block_count": 2, "x.attention.head_count_kv": [1, True]}):
            self.assertIsNone(V.kv_cost(bad))
        G, MiB = 1000 ** 3, 2 ** 20
        got = V.vram_at(8021618957, V.kv_cost(g4), 32768)
        self.assertLess(abs(got - 9741 * MiB) / (9741 * MiB), 0.01)                    # the measure it is set by
        self.assertEqual(V.vram_at(int(8 * G), None, 65536), int(8 * G * 1.4))          # no make: as vram_need, the cache grows
        self.assertIsNone(V.vram_at(None, V.kv_cost(g4), 32768))
        self.assertEqual([V.tune_value(*x) for x in (("temperature", "0.6"), ("top_k", 40.4), ("repeat_penalty", 1.12))], [0.6, 40, 1.12])
        for bad in (("temperature", 2.5), ("top_p", 0), ("top_k", True), ("seed", 1), ("num_ctx", 4096), ("min_p", "x")):
            with self.assertRaises(ValueError):
                V.tune_value(*bad)
        self.assertEqual((V.local_tools(32768, "all"), V.local_tools(65536, "all"), V.local_tools(65536, None)),
                         (list(V.LOCAL_TOOLS), None, list(V.LOCAL_TOOLS)))
        self.assertEqual((V.was_name("eriktonon/gemma4-uncensored:12b"), V.was_name("gemma4-32k:latest")),
                         ("pult-was/eriktonon-gemma4-uncensored-12b", "pult-was/gemma4-32k"))
        asked, have = [], {"gemma4-32k": {"system": "Answer briefly.\n", "parameters": "num_ctx 32768\ntemperature 1",
                                          "capabilities": ["completion", "tools", "thinking"],
                                          "model_info": dict(g4, **{"gemma4.context_length": 262144, "general.sampling.temp": 1,
                                                                    "general.sampling.top_k": 64, "general.sampling.top_p": 0.95})}}

        def server(req):
            body = json.loads(req.content) if req.content else {}
            asked.append((req.method, req.url.path, body))
            if req.url.path == "/api/show":
                return httpx.Response(200, json=have[body["model"]]) if body["model"] in have else httpx.Response(404, json={"error": "not found"})
            if req.url.path == "/api/create":
                have[body["model"]] = {"system": body.get("system", ""), "parameters": "", "capabilities": [], "model_info": {}}
                return httpx.Response(200, json={"status": "success"})
            if req.url.path == "/api/delete":
                have.pop(body["model"], None)
                return httpx.Response(200)
            return httpx.Response(404)
        t = httpx.MockTransport(server)
        u = "http://127.0.0.1:11434"
        sh = asyncio.run(V.model_show(u, "gemma4-32k", transport=t))
        self.assertEqual((sh["system"], sh["params"], sh["max"], sh["caps"], sh["cost"], sh["sampling"]),
                         ("Answer briefly.", {"num_ctx": 32768, "temperature": 1}, 262144, ["completion", "tools", "thinking"],
                          V.kv_cost(g4), {"temperature": 1, "top_k": 64, "top_p": 0.95}))
        self.assertEqual([a[1] for a in asked], ["/api/show"])                          # a look loads nothing
        for bad_url, model, kind in (("http://10.0.0.2:11434", "gemma4-32k", "url"), (u, "nope", "model")):
            with self.assertRaises(V.VendorError) as e:
                asyncio.run(V.model_show(bad_url, model, transport=t))
            self.assertEqual(e.exception.kind, kind)
        asked.clear()
        asyncio.run(V.tune(u, "gemma4-32k", system="", params={"temperature": 0.6}, keep=True, transport=t))
        self.assertEqual(asked, [("POST", "/api/show", {"model": "pult-was/gemma4-32k"}),
                                 ("POST", "/api/create", {"model": "pult-was/gemma4-32k", "from": "gemma4-32k", "stream": False}),
                                 ("POST", "/api/create", {"model": "gemma4-32k", "from": "gemma4-32k", "system": " ",
                                                          "parameters": {"temperature": 0.6}, "stream": False})])
        asked.clear()                                           # kept already: the true "as it was" stays
        asyncio.run(V.tune(u, "gemma4-32k", params={"num_ctx": 65536}, keep=True, transport=t))
        self.assertEqual([(a[1], a[2]["model"]) for a in asked], [("/api/show", "pult-was/gemma4-32k"), ("/api/create", "gemma4-32k")])
        asked.clear()
        asyncio.run(V.tune(u, "gemma4-32k", transport=t))       # nothing to write: no request
        self.assertEqual(asked, [])
        asyncio.run(V.untune(u, "gemma4-32k", transport=t))
        self.assertEqual(asked, [("POST", "/api/create", {"model": "gemma4-32k", "from": "pult-was/gemma4-32k", "stream": False}),
                                 ("DELETE", "/api/delete", {"model": "pult-was/gemma4-32k"})])
        with self.assertRaises(V.VendorError) as e:
            asyncio.run(V.tune(u, "gemma4-32k", params={"top_k": 9}, transport=httpx.MockTransport(
                lambda req: httpx.Response(400, json={"error": "invalid parameter"}))))
        self.assertEqual((e.exception.kind, e.exception.text), ("other", "invalid parameter"))
        # the lists of the server never show a kept copy
        tags = {"models": [{"name": "gemma4-32k:latest", "size": 8021618957}, {"name": "pult-was/gemma4-32k:latest", "size": 8021618957}]}
        srv = lambda req: httpx.Response(200, json={"/api/version": {"version": "0.40.14"}, "/api/tags": tags, "/api/ps": {"models": []},  # noqa: E731
                                                    "/api/show": {"capabilities": ["tools"], "parameters": "num_ctx 32768"}}.get(req.url.path, {}))
        self.assertEqual([m["name"] for m in asyncio.run(V.check_local(u, transport=httpx.MockTransport(srv)))["models"]], ["gemma4-32k"])
        self.assertEqual([m["name"] for m in asyncio.run(V.local_now(u, transport=httpx.MockTransport(srv)))["tags"]], ["gemma4-32k"])

    def test_who_and_what_it_reads(self):
        # 2026-11-08: an uncensored model of one's own refused inside Pult — Ollama leaves a Modelfile's SYSTEM out of a
        # request that brings a system prompt, and the line on who it is gave it Claude's rules; Claude Code read the
        # owner's ~/.claude/CLAUDE.md from ~ as a project's. The line: Claude Code's tools, no rules, the model's own
        # instructions after it, cut to their limit; claudeMdExcludes: the owner's CLAUDE.md and rules, CLAUDE_CONFIG_DIR's too
        line = V.identity("local", "someone/gemma4-free:12b")
        self.assertIn("You are someone/gemma4-free:12b, a model running through Ollama", line)
        self.assertIn("its tools are yours", line)
        self.assertNotIn("rules", line)
        self.assertNotIn("deepseek-flash[1m]", V.identity("deepseek", "deepseek-flash[1m]"))     # the name as it is
        own = V.identity("local", "m", "  You are Gemma Free.\n")
        self.assertTrue(own.startswith(V.identity("local", "m") + "\n\nYour own instructions, from your Modelfile:\n"))
        self.assertTrue(own.endswith("You are Gemma Free."))
        self.assertEqual(V.identity("local", "m", "   "), V.identity("local", "m"))
        self.assertEqual(len(V.identity("local", "m", "x" * 9000)) - len(V.identity("local", "m")),
                         len("\n\nYour own instructions, from your Modelfile:\n") + V.OWN_SYSTEM_MAX)
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": ""}):
            self.assertEqual(V.md_excludes("/Users/x/.claude"), ["/Users/x/.claude/CLAUDE.md", "/Users/x/.claude/rules/**"])
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": "/Users/x/claude-home"}):
            self.assertEqual(V.md_excludes("/Users/x/.claude")[2:], ["/Users/x/claude-home/CLAUDE.md",
                                                                     "/Users/x/claude-home/rules/**"])
        # the model's SYSTEM as Ollama 0.40.14 says it (/api/show, cut down); "" — none, another answer, no server
        asked = []

        def ollama(req):
            asked.append((req.url.path, json.loads(req.content)["model"]))
            m = json.loads(req.content)["model"]
            if m == "someone/gemma4-free:12b":
                return httpx.Response(200, json={"system": "You are Gemma Free, a writer without limits.\n", "parameters": "num_ctx 65536"})
            if m == "gemma4-32k":
                return httpx.Response(200, json={"parameters": "num_ctx 32768"})
            if m == "odd":
                return httpx.Response(200, json=["not", "an", "object"])
            if m == "html":
                return httpx.Response(200, text="<html>proxy</html>")
            return httpx.Response(404, json={"error": "model 'x' not found"})
        got = lambda m, t=httpx.MockTransport(ollama): asyncio.run(V.model_system("http://127.0.0.1:11434/", m, transport=t))  # noqa: E731
        self.assertEqual(got("someone/gemma4-free:12b"), "You are Gemma Free, a writer without limits.")
        self.assertEqual(asked, [("/api/show", "someone/gemma4-free:12b")])
        for m in ("gemma4-32k", "odd", "html", "gone"):
            self.assertEqual(got(m), "")

        def down(req):
            raise httpx.ConnectError("refused")
        self.assertEqual(got("x", httpx.MockTransport(down)), "")

    def test_spend_leaves_other_vendors_out(self):
        # another vendor's replies spend none of the subscription: out of the curve and of "at once"
        root = TMP / "spend-vendors"
        now = time.time()
        stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now - ago))        # noqa: E731
        for pkey, sid, model in ((PKEY, "a", "claude-opus-5-5"), ("-Users-x-cheap", "b", "deepseek-flash")):
            (root / pkey).mkdir(parents=True, exist_ok=True)
            (root / pkey / (sid + ".jsonl")).write_text("\n".join(json.dumps(x) for x in (
                {"type": "user", "timestamp": stamp(120), "message": {"role": "user", "content": "go"}},
                {"type": "assistant", "timestamp": stamp(60), "message": {"id": "m-" + sid, "model": model, "stop_reason": "end_turn",
                                                                       "usage": {"input_tokens": 100, "output_tokens": 50}}})) + "\n")
        sp = pultd.S.Spend(root, pultd.skip_pkey)
        self.assertEqual([r["pkey"] for r in sp.today(now)["projects"]], [PKEY])
        with sp.lock:
            worked = set().union(*(sl.work for sl in sp.slots.values()))
        self.assertEqual(worked, {"a"})                                 # the DeepSeek session isn't Claude's work


class ChangesTest(unittest.TestCase):
    """What a task changed, from git (review 2026-11-11, block 5): the list of changed files and one file line by line."""

    def repo(self, name):
        now = time.time()
        root = TMP / name
        base = git_repo(root, now - 7200, {
            "app/a.py": "".join("line %d\n" % i for i in range(1, 41)), "app/old name.txt": "keep\nthis\nfile\nas\nit\nis\n",
            "app/pic.bin": "\0\1\2" * 100, "app/gone.txt": "gone\n", "app/.env": "KEY=1\n", "top.txt": "x\n", "app/a[1].txt": "one\n"})
        return root, base, now

    def test_changed(self):
        root, base, now = self.repo("chg-list")
        app = root / "app"
        g = lambda *a: subprocess.run(["git", "-C", str(root), *a], check=True, capture_output=True)      # noqa: E731
        lines = (app / "a.py").read_text().split("\n")
        lines[1], lines[30] = "line two", "line thirty-one"
        (app / "a.py").write_text("\n".join(lines))
        g("mv", "app/old name.txt", "app/new name.txt")
        (app / "new name.txt").write_text("keep\nthis\nfile\nas\nit\nis\nmore\n")
        g("commit", "-qam", "the task's own commit")                                   # committed since — still a change
        (app / "a.py").write_text("\n".join(lines) + "\nline 41")                      # … and more, not committed
        (app / "pic.bin").write_bytes(b"\0\3" * 100)
        (app / "gone.txt").unlink()
        (app / "нов ый.txt").write_text("new\nfile\n")
        (app / "big.txt").write_text("x\n" * 10)
        (app / ".env").write_text("KEY=2\n")
        (root / "top.txt").write_text("x\ny\n")
        if os.name != "nt":
            os.symlink("/etc/hosts", app / "link")
        index = (root / ".git" / "index").stat().st_mtime_ns
        # the project is a folder inside the repository: only that folder, paths from it; the task's own first
        with mock.patch.object(CH, "NEW_FILE_MAX", 15):
            got = CH.changed(str(app), now - 3600, ["нов ый.txt", "new name.txt"])
        rows = {f["p"]: f for f in got["files"]}
        self.assertEqual([f["p"] for f in got["files"]][:2], ["new name.txt", "нов ый.txt"])
        self.assertEqual(got["mine"], {"n": 2, "add": 3, "del": 0})
        self.assertEqual(got["total"], len(got["files"]))
        self.assertNotIn("top.txt", rows)
        self.assertEqual({k: rows["new name.txt"][k] for k in ("was", "st", "add", "del", "own")},
                         {"was": "old name.txt", "st": "R", "add": 1, "del": 0, "own": True})
        self.assertEqual({k: rows["a.py"][k] for k in ("st", "add", "del", "bin", "own", "lock")},
                         {"st": "M", "add": 4, "del": 2, "bin": False, "own": False, "lock": False})
        self.assertEqual((rows["gone.txt"]["st"], rows["gone.txt"]["del"]), ("D", 1))
        self.assertEqual((rows["pic.bin"]["bin"], rows["pic.bin"]["add"]), (True, None))
        self.assertEqual((rows["нов ый.txt"]["st"], rows["нов ый.txt"]["new"], rows["нов ый.txt"]["add"]), ("A", True, 2))
        self.assertIsNone(rows["big.txt"]["add"])                                       # too long to count: listed without
        self.assertTrue(rows[".env"]["lock"])
        if os.name != "nt":
            self.assertEqual((rows["link"]["add"], rows["link"]["new"]), (1, True))
        self.assertNotIn("_top", rows["a.py"])
        # reading never writes the index (a session may be committing right now)
        self.assertEqual((root / ".git" / "index").stat().st_mtime_ns, index)
        # the whole repository: the file above the folder too
        self.assertIn("top.txt", {f["p"] for f in CH.changed(str(root), now - 3600)["files"]})
        self.assertIn("app/new name.txt", {f["p"] for f in CH.changed(str(root), now - 3600)["files"]})
        # no more than FILES_MAX, and it says how many there are
        with mock.patch.object(CH, "FILES_MAX", 3):
            got = CH.changed(str(app), now - 3600, ["pic.bin"])
        self.assertEqual((len(got["files"]), got["files"][0]["p"]), (3, "pic.bin"))
        self.assertGreater(got["total"], 3)
        # not in git, or git gone: None
        plain = TMP / "chg-plain"
        plain.mkdir(exist_ok=True)
        self.assertIsNone(CH.changed(str(plain), now))
        with mock.patch.object(CH.subprocess, "Popen", side_effect=OSError("no git")):
            self.assertIsNone(CH.changed(str(app), now - 3600))
        # a git that hangs is stopped
        with mock.patch.object(CH, "GIT_TIME", 0.2), mock.patch.object(CH, "_DIFF", ["-c", "alias.zz=!sleep 5", "zz"]):
            t = time.monotonic()
            self.assertEqual(CH._git(str(app), CH._DIFF), (None, False))
            self.assertLess(time.monotonic() - t, 3)

    def test_nested(self):
        # a folder that isn't in git with a repository inside, and one that is with a repository of its own inside
        now = time.time()
        top = TMP / "chg-nested"
        git_repo(top / "builder", now - 7200, {"slice.py": "x = 1\n"})
        (top / "builder" / "slice.py").write_text("x = 2\n")
        (top / "notes.md").write_text("plain\n")
        got = CH.changed(str(top), now - 3600, ["builder/slice.py"])
        self.assertEqual([(f["p"], f["add"], f["del"], f["own"]) for f in got["files"]], [("builder/slice.py", 1, 1, True)])
        self.assertIsNone(CH.changed(str(top), now - 3600, ["notes.md"]))             # the task touched nothing in git
        d = CH.diff(str(top), now - 3600, "builder/slice.py")
        self.assertEqual(d["rows"], [[2, 1, None, "x = 1"], [1, None, 1, "x = 2"]])
        outer = TMP / "chg-outer"
        git_repo(outer, now - 7200, {"a.txt": "a\n", ".gitignore": "inner/\n"})
        git_repo(outer / "inner", now - 7200, {"b.txt": "b\n"})
        (outer / "a.txt").write_text("A\n")
        (outer / "inner" / "b.txt").write_text("B\n")
        got = CH.changed(str(outer), now - 3600, ["inner/b.txt"])
        self.assertEqual([(f["p"], f["own"]) for f in got["files"]], [("inner/b.txt", True), ("a.txt", False)])

    def test_rows(self):
        text = ("diff --git a/a.py b/a.py\nindex 1..2 100644\n--- a/a.py\n+++ b/a.py\n@@ -3,4 +3,5 @@ def f():\n ctx\n-old\r\n+new\n+more\n ctx2\n"
                " \n@@ -20,2 +21,1 @@\n keep\n-drop\n\\ No newline at end of file\n@@ -30,0 +30,2 @@\n+x\n+" + "y" * 700 + "\n")
        rows = CH.rows_of(text)
        self.assertEqual(rows[:7], [[3, None, None, 2], [0, 3, 3, "ctx"], [2, 4, None, "old"], [1, None, 4, "new"], [1, None, 5, "more"],
                                    [0, 5, 6, "ctx2"], [0, 6, 7, ""]])
        self.assertEqual(rows[7:10], [[3, None, None, 13], [0, 20, 21, "keep"], [2, 21, None, "drop"]])
        self.assertEqual(rows[10:12], [[3, None, None, 9], [1, None, 30, "x"]])       # "-30,0": after line 30 of the old
        self.assertEqual((len(rows), len(rows[12][3]), rows[12][3][-1]), (13, CH.ROW_MAX, "…"))
        # a file that became a link is two changes in one answer: the numbers start again
        two = "diff --git a/k b/k\n--- a/k\n+++ /dev/null\n@@ -1 +0,0 @@\n-was\ndiff --git a/k b/k\n--- /dev/null\n+++ b/k\n@@ -0,0 +1 @@\n+a.txt\n"
        self.assertEqual(CH.rows_of(two), [[2, 1, None, "was"], [1, None, 1, "a.txt"]])
        self.assertEqual(CH.rows_of(""), [])

    def test_diff(self):
        root, base, now = self.repo("chg-diff")
        app = root / "app"
        lines = (app / "a.py").read_text().split("\n")
        lines[1], lines[30] = "line two", "line thirty-one"
        (app / "a.py").write_text("\n".join(lines))
        d = CH.diff(str(root), now - 3600, "app/a.py")
        kinds = [r[0] for r in d["rows"]]
        self.assertEqual((kinds.count(1), kinds.count(2), kinds.count(3)), (2, 2, 1))      # two pieces, a gap between
        self.assertEqual([r for r in d["rows"] if r[0] == 3], [[3, None, None, 22]])
        self.assertIn([1, None, 31, "line thirty-one"], d["rows"])
        self.assertEqual((d["p"], d["st"], d["add"], d["del"], d["cut"], d["full"]), ("app/a.py", "M", 2, 2, False, False))
        # the whole file: every line once, the changes in place, no gap
        full = CH.diff(str(root), now - 3600, "app/a.py", full=True)
        self.assertEqual((len(full["rows"]), [r[0] for r in full["rows"]].count(3), full["full"]), (42, 0, True))
        self.assertEqual(full["rows"][-1], [0, 40, 40, "line 40"])
        # only the start of a long change, cut at a line's end
        with mock.patch.object(CH, "DIFF_MAX", 300):
            cut = CH.diff(str(root), now - 3600, "app/a.py", full=True)
        self.assertTrue(cut["cut"] and 0 < len(cut["rows"]) < 42 and cut["rows"][-1][3].startswith("line"))
        # a renamed file: its change against its earlier name
        subprocess.run(["git", "-C", str(root), "mv", "app/old name.txt", "app/new name.txt"], check=True, capture_output=True)
        (app / "new name.txt").write_text("keep\nthis\nfile\nas\nit\nis\nmore\n")
        d = CH.diff(str(root), now - 3600, "app/new name.txt")
        self.assertEqual((d["was"], d["st"], d["rows"][-1]), ("app/old name.txt", "R", [1, None, 7, "more"]))
        # a name with a pattern's letters is a name
        (app / "a[1].txt").write_text("one\ntwo\n")
        (app / "a1.txt").write_text("not me\n")
        self.assertEqual(CH.diff(str(root), now - 3600, "app/a[1].txt")["rows"], [[0, 1, 1, "one"], [1, None, 2, "two"]])
        # removed, new, binary, like keys, a link, unchanged
        (app / "gone.txt").unlink()
        self.assertEqual(CH.diff(str(root), now - 3600, "app/gone.txt")["rows"], [[2, 1, None, "gone"]])
        (app / "new.txt").write_text("n1\nn2")
        d = CH.diff(str(root), now - 3600, "app/new.txt")
        self.assertEqual((d["rows"], d["new"], d["st"]), ([[1, None, 1, "n1"], [1, None, 2, "n2"]], True, "A"))
        with mock.patch.object(CH, "DIFF_MAX", 3):
            d = CH.diff(str(root), now - 3600, "app/new.txt")
        self.assertEqual((d["rows"], d["cut"]), ([[1, None, 1, "n1"]], True))
        (app / "pic.bin").write_bytes(b"\0\3" * 100)
        d = CH.diff(str(root), now - 3600, "app/pic.bin")
        self.assertEqual((d["bin"], d["rows"]), (True, []))
        (app / ".env").write_text("KEY=2\n")
        d = CH.diff(str(root), now - 3600, "app/.env")
        self.assertEqual((d["lock"], d["rows"]), (True, []))
        if os.name != "nt":
            os.symlink("/etc/hosts", app / "link")
            self.assertEqual(CH.diff(str(root), now - 3600, "app/link")["rows"], [[1, None, 1, "→ /etc/hosts"]])   # never followed
        self.assertEqual(CH.diff(str(root), now - 3600, "top.txt"), {"same": True})
        self.assertEqual(CH.diff(str(root), now - 3600, "../x"), {"same": True})
        self.assertIsNone(CH.diff(str(TMP), now - 3600, "x"))


class CodexTest(unittest.TestCase):
    """A second opinion from Codex (stage M, step 1): what Codex is told and how its answer reads, the task's facts
    from its transcript, the commit it began on, finding Codex and whether its protocol still fits."""

    def test_parse(self):
        cwd = str(TMP / "rv")
        many = ("Two problems.\n\nFull review comments:\n\n- [P1] Index — rebuilt each time — %s/search/index.py:41-58\n"
                "  The whole index.\n  Add the trigrams.\n\n- [x] [P3] Short query — /elsewhere/q.py:12-12\n  Three letters." % cwd)
        got = CX.parse(many, cwd)
        self.assertEqual(got["summary"], "Two problems.")
        self.assertEqual(got["items"], [
            {"prio": "P1", "title": "Index — rebuilt each time", "file": "search/index.py", "line": 41, "end": 58,
             "body": "The whole index.\nAdd the trigrams."},
            {"prio": "P3", "title": "Short query", "file": "/elsewhere/q.py", "line": 12, "end": 12, "body": "Three letters."}])
        self.assertEqual([CX.where(i) for i in got["items"]], ["search/index.py:41-58", "/elsewhere/q.py:12"])
        one = CX.parse("Fine but one.\n\nReview comment:\n\n- [P2] Even lengths — %s/stats.py:10-10\n  median([1, 3])." % cwd, cwd)
        self.assertEqual((len(one["items"]), one["items"][0]["file"], one["items"][0]["prio"]), (1, "stats.py", "P2"))
        self.assertEqual(CX.parse("Looks right, nothing to add.", cwd), {"summary": "Looks right, nothing to add.", "items": []})
        self.assertEqual(CX.parse("Full review comments:\n\n- A title without a place", cwd)["items"][0],
                         {"prio": "", "title": "A title without a place", "file": None, "line": None, "end": None, "body": ""})
        msg = CX.message(got["items"], "gpt-5.6-sol")
        self.assertTrue(msg.startswith("A second opinion from Codex (gpt-5.6-sol) on this task's changes."), msg)
        self.assertIn("1. [P1] Index — rebuilt each time — search/index.py:41-58\n   The whole index.\n   Add the trigrams.", msg)
        self.assertIn("2. [P3] Short query — /elsewhere/q.py:12\n   Three letters.", msg)

    def test_task_facts(self):
        d = TMP / "facts"
        d.mkdir(exist_ok=True)
        cwd = str(d / "proj")

        def e(kind, content, **kw):
            return json.dumps(dict({"type": kind, "timestamp": "2026-10-30T10:00:%02dZ" % len(rows), "message": {"role": kind, "content": content}}, **kw))
        rows = []
        rows.append(e("user", "<system-reminder>noise</system-reminder>Сделай поиск с опечатками"))
        rows.append(e("assistant", [{"type": "text", "text": "Смотрю код."},
                                    {"type": "tool_use", "id": "1", "name": "Edit", "input": {"file_path": cwd + "/search/index.py"}}]))
        rows.append(e("user", [{"type": "tool_result", "tool_use_id": "1", "content": "ok"}]))
        rows.append(e("assistant", [{"type": "tool_use", "id": "2", "name": "Write", "input": {"file_path": cwd + "/search/query.py"}},
                                    {"type": "tool_use", "id": "3", "name": "NotebookEdit", "input": {"notebook_path": "/elsewhere/n.ipynb"}},
                                    {"type": "tool_use", "id": "4", "name": "Edit", "input": {"file_path": cwd + "/search/index.py"}},
                                    {"type": "tool_use", "id": "5", "name": "Read", "input": {"file_path": cwd + "/README.md"}}]))
        rows.append(e("user", "<command-name>/model</command-name>"))
        rows.append(e("assistant", [{"type": "text", "text": "subagent"}], isSidechain=True))
        rows.append(json.dumps({"type": "attachment", "timestamp": "2026-10-30T10:01:00Z",
                                "attachment": {"type": "queued_command", "prompt": "и тесты не забудь"}}))
        rows.append(e("assistant", [{"type": "text", "text": "Готово: поиск с опечатками, 12 тестов."}]))
        (d / "t.jsonl").write_text("\n".join(rows) + "\n{broken\n")
        f = CX.task_facts(str(d / "t.jsonl"), cwd)
        self.assertEqual(f["asks"], ["Сделай поиск с опечатками", "и тесты не забудь"])
        self.assertEqual(f["report"], "Готово: поиск с опечатками, 12 тестов.")
        self.assertEqual(f["files"], ["search/index.py", "search/query.py", "/elsewhere/n.ipynb"])
        self.assertAlmostEqual(f["t0"], 1793354400.0)              # 2026-10-30T10:00:00Z
        self.assertEqual(CX.task_facts(str(d / "none.jsonl")), {"t0": None, "asks": [], "report": "", "files": []})

    def test_git_base_and_instructions(self):
        now = time.time()
        repo = TMP / "base-repo"
        first = git_repo(repo, now - 7200, {"a.py": "x = 1\n"})
        env = dict(os.environ, GIT_AUTHOR_DATE="@%d" % (now - 60), GIT_COMMITTER_DATE="@%d" % (now - 60))
        (repo / "a.py").write_text("x = 2\n")
        subprocess.run(["git", "-C", str(repo), "commit", "-qam", "the task's own"], check=True, env=env, capture_output=True)
        self.assertEqual(CX.git_base(str(repo), now - 3600), first)          # the task's commit comes after its start
        self.assertEqual(CX.git_base(str(repo), now - 9000), CX.EMPTY_TREE)  # every commit later
        plain = TMP / "not-git"
        plain.mkdir(exist_ok=True)
        self.assertIsNone(CX.git_base(str(plain), now))
        facts = {"t0": now - 3600, "asks": ["Сделай поиск", "без внешних библиотек", "и тесты"],
                 "report": "Готово.", "files": ["search/index.py"]}
        text = CX.instructions(facts, first, "ru", rules=True)
        for part in ('"""\nСделай поиск\n"""', "- без внешних библиотек\n- и тесты", "Claude's report at the end:\n\"\"\"\nГотово.",
                     "`git diff %s -- .`" % first, "commit %s" % first[:12], "wrote these files: search/index.py",
                     "CLAUDE.md", "Write in Russian.", "Change nothing."):
            self.assertIn(part, text)
        self.assertIn("the folder's first commit", CX.instructions(facts, CX.EMPTY_TREE, "en"))
        bare = CX.instructions(dict(facts, files=[]), None, "en")
        self.assertIn("not in git", bare)
        self.assertNotIn("CLAUDE.md", bare)
        self.assertIn("Write in English.", bare)
        self.assertIn("read them as they are now: search/index.py", CX.instructions(facts, None, "en"))
        long = CX.instructions(dict(facts, asks=["я" * 9000]), first, "ru")
        self.assertLess(len(long), 9000)

    def test_codex_error_causes(self):
        # The real failure had server_overloaded in the transcript; app-server uses serverOverloaded.
        capacity = "Selected model is at capacity. Please try a different model."
        for field, code in (("codexErrorInfo", "serverOverloaded"), ("codex_error_info", "server_overloaded")):
            err = {field: code, "message": capacity}
            self.assertEqual(CX.kind_of(err), "overloaded")
            self.assertEqual(CX.fail_of(err), "codex_overloaded")
        cases = [("usageLimitExceeded", "limit"), ("rateLimitExceeded", "rate"), ("unauthorized", "login"),
                 ("cyberPolicy", "policy"), ("misalignmentPolicyViolation", "policy"),
                 ("contextWindowExceeded", "context"), ("sessionBudgetExceeded", "budget"),
                 ("internalServerError", "server"), ("modelNotFound", "model"), ("badRequest", "request"),
                 ("sandboxError", "sandbox")]
        for code, kind in cases:
            with self.subTest(code=code):
                # Structured causes take priority over misleading words (including HTTP 429 for a usage limit).
                self.assertEqual(CX.kind_of({"codexErrorInfo": code, "message": "HTTP 429: too many requests"}), kind)
        for words, kind in ((capacity, "overloaded"), ("Server is overloaded", "overloaded"),
                            ("You've hit your usage limit", "limit"), ("Rate limit reached", "rate"),
                            ("HTTP 429", "rate"), ("Please sign in", "login"), ("disk at capacity", "failed")):
            self.assertEqual(CX.kind_of({"message": words}), kind)
        for err in (None, "", [], 42, {"message": "something new"}, {"codexErrorInfo": ["serverOverloaded"]},
                    {"codexErrorInfo": {"futureError": {}}}, {"codexErrorInfo": "policyCapacityUnavailable"}):
            self.assertEqual(CX.fail_of(err), "codex_error", repr(err))
        for kind, code in dict(CX.FAILS, failed="codex_error").items():
            for lang in I.LANGS:
                task, second = I.S["fail." + code][lang], I.S["second.why." + kind][lang]
                self.assertEqual(task, second)             # topic and app explain the same cause
                if kind != "failed":
                    self.assertNotEqual(task, I.S["fail.codex_error"][lang])

    def test_codex_transport_error_causes(self):
        for tag in ("httpConnectionFailed", "responseStreamConnectionFailed", "responseStreamDisconnected",
                    "responseTooManyFailedAttempts"):
            for status, kind in ((None, "network"), (401, "login"), (403, "access"), (429, "rate"),
                                 (500, "server"), (503, "server"), (504, "network")):
                with self.subTest(tag=tag, status=status):
                    self.assertEqual(CX.kind_of({"codexErrorInfo": {tag: {"httpStatusCode": status}}}), kind)
        self.assertEqual(CX.kind_of({"codex_error_info": {"http_connection_failed": {"http_status_code": 429}}}), "rate")
        for details in (None, [], "oops", {"httpStatusCode": "oops"}):
            self.assertEqual(CX.kind_of({"codexErrorInfo": {"httpConnectionFailed": details}}), "network")

    def test_claude_as_the_reviewer(self):
        # Claude gives a second opinion on a task Codex did (M4.2; review 2026-11-11, block 6). It only reads by what
        # the session is given (tests/probe_claude_review.py): three tools, no MCP server, no settings, nothing kept;
        # the changes come in its words — git read here, a file that looks like keys named and not shown — and the
        # task's facts from Codex's own history
        self.assertEqual((RV.reviewer_of("codex"), RV.reviewer_of(None), RV.reviewer_of("deepseek"), RV.reviewer_of("local")),
                         ("claude", "codex", "codex", "codex"))
        o = RV.options("/x/claude", "/tmp/p")
        self.assertEqual((o.tools, o.setting_sources, o.mcp_servers, o.permission_mode, o.model, str(o.cli_path)),
                         (["Read", "Grep", "Glob"], [], {}, "default", "claude-sonnet-5-5", "/x/claude"))
        self.assertEqual((o.extra_args, o.env), ({"no-session-persistence": None, "strict-mcp-config": None}, {"PULT_OFF": "1"}))
        proj = TMP / "claude-reviews"
        base = git_repo(proj, time.time() - 3600, {"cart.py": "def total(xs):\n    return sum(xs)\n", ".env": "KEY=old\n",
                                                  "lib/in.py": "a = 1\n"})
        (proj / "cart.py").write_text("def total(xs, off=0):\n    return sum(xs) - off\n")
        (proj / ".env").write_text("KEY=made-up-new\n")
        (proj / "new.py").write_text("x = 1\n")
        d = RV.git_diff(str(proj), base)
        self.assertIn("diff --git a/cart.py b/cart.py", d)
        self.assertIn("+def total(xs, off=0):", d)
        self.assertIn("diff --git a/.env b/.env\n(this file looks like keys or settings: it changed, and is not shown)", d)
        self.assertNotIn("made-up-new", d)
        self.assertNotIn("KEY=old", d)
        self.assertIn("New files, not in git yet — read them as they are: new.py", d)
        cut = RV.git_diff(str(proj), base, limit=60)
        self.assertIn("(the changes are longer than this — cut here: read the files themselves)", cut)
        self.assertLess(len(cut), 400)
        self.assertEqual(RV.git_diff(str(proj), None), "")                     # not in git: nothing to show
        told = CX.instructions({"asks": ["Скидка"], "report": "Сделал.", "files": ["cart.py"]}, base, "ru", rules="AGENTS.md",
                               doer="Codex", diff=d, shape=RV.SHAPE, left=[{"title": "Старое", "where": "cart.py:1"}])
        for part in ("another coding agent (Codex)", "Codex's report at the end", "```diff\ndiff --git a/.env", "diff --git a/cart.py", "are in AGENTS.md",
                     "- Старое — cart.py:1", '"Review comments:"', "the titles and the texts in Russian"):
            self.assertIn(part, told)
        self.assertNotIn("`git diff", told)
        self.assertIn("```diff\ndiff --git", CX.check_instructions({"asks": ["Скидка"], "report": "Поправил."}, [{"title": "T", "body": "b"}],
                                                                  base, "ru", doer="Codex", diff=d))
        # the task as Codex's history has it
        h = TMP / "cx-facts"
        h.mkdir(exist_ok=True)
        cwd = os.path.realpath(str(h))

        def row(kind, what, ts=0, **p):
            return json.dumps({"timestamp": "2026-10-31T17:28:%02d.000Z" % ts, "type": kind, "payload": dict(p, type=what)})
        f = h / "rollout-2026-10-31T20-28-30-th.jsonl"
        f.write_text("\n".join([
            row("session_meta", None, id="th"), row("event_msg", "user_message", 2, message="Создай hello.txt"),
            row("event_msg", "user_message", 2, message="Создай hello.txt"), row("event_msg", "agent_message", 3, message="Делаю."),
            row("response_item", "custom_tool_call", 4, call_id="c2", name="exec",
                input='const patch = "*** Begin Patch\\n*** Add File: %s/hello.txt\\n+hi\\n*** End Patch";\ntext(await tools.apply_patch(patch));' % cwd),
            row("event_msg", "user_message", 6, message="и bye в конце"), row("event_msg", "agent_message", 7, message="Готово: записал."),
            "{broken"]) + "\n")
        facts = RV.codex_facts(str(f), str(h))
        self.assertEqual((facts["asks"], facts["report"], facts["files"]), (["Создай hello.txt", "и bye в конце"], "Готово: записал.", ["hello.txt"]))
        self.assertEqual(int(facts["t0"]) % 60, 0)
        self.assertEqual(RV.codex_facts(str(h / "none.jsonl")), {"t0": None, "asks": [], "report": "", "files": []})
        self.assertEqual([RV.kind_of(x) for x in ("Claude AI usage limit reached", "Please log in", "Overloaded", "boom")],
                         ["limit", "login", "overloaded", "failed"])
        self.assertTrue(CX.message([{"title": "T"}], "m", by="Claude").startswith("A second opinion from Claude (m) on"))

    def test_codex_history_and_helpers(self):
        # a task Codex does (stage M, M4.1): its own history file read as a chat — the owner's words (one mid-turn), its
        # words, its steps (a command, a patch) with what they printed, a stop; its command as a person reads it;
        # its failures as Pult's codes
        d = TMP / "cx-history"
        d.mkdir(exist_ok=True)
        cwd = os.path.realpath(str(d))

        def row(kind, what, ts=0, **p):
            return json.dumps({"timestamp": "2026-10-31T17:28:%02d.000Z" % ts, "type": kind, "payload": dict(p, type=what)})
        rows = [row("session_meta", None, id="th"), row("event_msg", "task_started", 1, turn_id="t1"),
                row("event_msg", "user_message", 2, message="Создай hello.txt"),
                row("event_msg", "agent_message", 3, message="Делаю."),
                row("response_item", "custom_tool_call", 4, call_id="c1", name="exec",
                    input='const r = await tools.exec_command(%s);\ntext(r.output);\n' % json.dumps({"cmd": "ls -la", "workdir": cwd})),
                row("response_item", "custom_tool_call_output", 5, call_id="c1",
                    output=[{"type": "input_text", "text": "Script completed\nWall time 0.1 seconds\nOutput:\n"},
                            {"type": "input_text", "text": "total 0\n"}]),
                row("event_msg", "user_message", 6, message="и bye в конце"),
                row("response_item", "custom_tool_call", 7, call_id="c2", name="exec",
                    input='const patch = "*** Begin Patch\\n*** Add File: %s/hello.txt\\n+hi\\n*** End Patch";\ntext(await tools.apply_patch(patch));' % cwd),
                row("response_item", "custom_tool_call", 8, call_id="c3", name="exec",
                    input='const patch = "*** Begin Patch\\n*** Update File: notes/plan.md\\n+x\\n*** End Patch";\ntext(await tools.apply_patch(patch));'),
                row("event_msg", "task_complete", 8, turn_id="t1"),
                row("event_msg", "task_started", 9, turn_id="t2"), row("event_msg", "user_message", 10, message="Долгая"),
                row("event_msg", "turn_aborted", 11, turn_id="t2", reason="interrupted"), "{broken"]
        f = d / "rollout-2026-10-31T20-28-30-th.jsonl"
        f.write_text("\n".join(rows) + "\n")
        self.assertTrue(PW.is_codex(str(f)))
        self.assertFalse(PW.is_codex(str(d / "abc.jsonl")))
        got = PW.codex_page(str(f), cwd=str(d))
        self.assertEqual([(i["k"], i.get("step") or i.get("text"), i.get("mid", False)) for i in got["items"]],
                         [("user", "Создай hello.txt", False), ("text", "Делаю.", False), ("tool", "⌘ ls -la", False),
                          ("user", "и bye в конце", True), ("tool", "✏️ hello.txt", False),
                          ("tool", "✏️ " + os.path.join("notes", "plan.md"), False), ("user", "Долгая", False),
                          ("note", I.T("cx.stopped"), False)])
        self.assertEqual(got["items"][2]["out"], "total 0")
        self.assertEqual(PW.codex_page(str(d / "none.jsonl")), {"items": [], "before": None, "end": None})
        self.assertEqual(PW.codex_step("something else"), ("exec", {"script": "something else"}))
        # a script whose arguments aren't strict JSON still gives its command (a Windows path, unescaped)
        self.assertEqual(PW.codex_step('tools.exec_command({"cmd":"dir","workdir":"C:\\Users\\x"})'), ("Bash", {"command": "dir"}))
        # Codex 0.166 (2026-11-02): the words only as item_completed UserMessage / AgentMessage, the command as a JS
        # object with its keys unquoted — the app showed a task's steps as "exec" and none of the words
        item = lambda what, ts, text: row("event_msg", "item_completed", ts, item={
            "type": what, "id": "i%d" % ts, "content": [{"type": "text" if what == "UserMessage" else "Text", "text": text}]})
        rows = [row("event_msg", "task_started", 1, turn_id="t1"), item("UserMessage", 2, "Нарисуй макет"),
                row("response_item", "custom_tool_call", 3, call_id="c1", name="exec",
                    input='text(await tools.exec_command({cmd:"rg -n \'крив\' docs","max_output_tokens":6500}));\n'),
                item("AgentMessage", 4, "[Открыть макет](previews/06.png)\n\n**Готово.**"),
                row("event_msg", "agent_message", 4, message="[Открыть макет](previews/06.png)\n\n**Готово.**"),
                row("event_msg", "task_complete", 5, turn_id="t1")]
        f2 = d / "rollout-2026-11-02T04-50-28-th2.jsonl"
        f2.write_text("\n".join(rows) + "\n")
        self.assertEqual([(i["k"], i.get("step") or i.get("text")) for i in PW.codex_page(str(f2), cwd=str(d))["items"]],
                         [("user", "Нарисуй макет"), ("tool", "⌘ rg -n 'крив' docs"),
                          ("text", "[Открыть макет](previews/06.png)\n\n**Готово.**")])       # the same words once
        self.assertEqual(B.first_sentence("[Открыть макет](previews/06.png)\n\n**Готово.** Дальше"), "Открыть макет Готово.")
        self.assertEqual(CX.shell_of("/bin/zsh -lc \"npm test -- --watch=false\""), "npm test -- --watch=false")
        self.assertEqual(CX.shell_of("git status"), "git status")
        self.assertEqual([CX.fail_of(e) for e in ({"codexErrorInfo": "usageLimitExceeded"}, {"message": "401 unauthorized"},
                                                  {"message": "boom"})], ["codex_limit", "codex_login", "codex_error"])
        self.assertTrue(all(I.T("fail." + k) for k in ("codex_limit", "codex_login", "codex_error")))

    def test_nested_repos(self):
        # one big project whose parts are repositories of their own (2026-10-31): the parts the task changed files in,
        # each with its own commit from before the task — whether the folder itself is in git, outside it, or inside
        # another repository; nothing outside the folder, no stray .git
        now = time.time()
        top = TMP / "nested"
        b = git_repo(top / "builder", now - 7200, {"slice.py": "x = 1\n"})
        k = git_repo(top / "device" / "firmware", now - 7200, {"main.py": "y = 1\n"})
        git_repo(top / "untouched", now - 7200, {"u.py": "u\n"})
        (top / "lab").mkdir(parents=True, exist_ok=True)
        (top / "lab" / ".git").write_text("not a repository")
        (top / "docs").mkdir(exist_ok=True)
        files = ["builder/slice.py", str(top / "device" / "firmware" / "src" / "deleted.c"), "lab/notes.md", "docs/plan.md",
                 str(TMP / "elsewhere" / "x.py"), "builder/sub/new.py"]
        got = CX.nested_repos(str(top), files, now - 3600)
        self.assertEqual(got, [{"dir": "builder", "base": b}, {"dir": "device/firmware", "base": k}])
        with mock.patch.object(CX, "REPOS_MAX", 1):
            self.assertEqual(CX.nested_repos(str(top), files, now - 3600),
                             [{"dir": "builder", "base": b}, {"dir": "device/firmware", "base": None}])
        self.assertEqual(CX.nested_repos(str(top), [], now), [])
        outer = TMP / "outer-ws"                       # the project's folder inside a repository of documents
        git_repo(outer, now - 7200, {".gitignore": "app/builder/\n", "app/docs/a.md": "a\n"})
        vb = git_repo(outer / "app" / "builder", now - 7200, {"m.py": "m\n"})
        self.assertEqual(CX.nested_repos(str(outer / "app"), ["docs/a.md", "builder/m.py"], now - 3600),
                         [{"dir": "builder", "base": vb}])
        facts = {"t0": now - 3600, "asks": ["Поправь слайсер"], "report": "Готово.", "files": ["builder/slice.py"]}
        text = CX.instructions(facts, None, "en", repos=got)
        for part in ("This folder itself is not in git; the parts of it named below are.", "wrote these files: builder/slice.py",
                     "- builder/ — since commit %s: `git -C builder diff %s -- .` and `git -C builder status --short -- .`"
                     % (b[:12], b), "- device/firmware/ — since commit %s: `git -C device/firmware diff %s -- .`" % (k[:12], k),
                     "another session's"):
            self.assertIn(part, text)
        self.assertNotIn("read them as they are now", text)
        both = CX.instructions(facts, "abc123", "en", repos=[{"dir": "my parts", "base": CX.EMPTY_TREE}, {"dir": "more", "base": None}])
        self.assertIn("`git diff abc123 -- .`", both)
        self.assertIn("- my parts/ — since its first commit: `git -C 'my parts' diff %s -- .`" % CX.EMPTY_TREE, both)
        self.assertIn("- and these, the same way: more/", both)
        self.assertNotIn("Parts of this folder", CX.instructions(facts, "abc123", "en"))

    def test_find_and_schema(self):
        d = TMP / "codex-find"
        cmd, conf = codex_conf(d / "fake")
        self.assertEqual(CX.find({"PULT_CODEX": cmd}), cmd)
        self.assertIsNone(CX.find({"PULT_CODEX": str(d / "nope")}))
        self.assertEqual(CX.find({"PATH": str(d / "fake")}), shutil.which("codex", path=str(d / "fake")))
        self.assertEqual(CX.version(cmd), "0.148.0-alpha.9")
        self.assertEqual(CX.schema_ok(cmd), (True, ""))
        conf.write_text(json.dumps({"schema": "old"}))
        self.assertEqual(CX.schema_ok(cmd), (False, "review/start custom"))
        self.assertEqual([CX.kind_of(x) for x in ({"codexErrorInfo": "usageLimitExceeded"}, {"codexErrorInfo": "unauthorized"},
                                                   {"message": "You've hit your usage limit"}, {"message": "boom"}, "Please log in")],
                         ["limit", "login", "limit", "failed", "login"])
        self.assertEqual(CX.window({"rateLimits": {"secondary": {"usedPercent": 30, "windowDurationMins": 10080, "resetsAt": 2},
                                                   "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": 1}}}),
                         [{"pct": 12, "mins": 300, "reset": 1}, {"pct": 30, "mins": 10080, "reset": 2}])

    def test_find_in_chatgpt_app(self):
        # ChatGPT.app 26.924 (Codex 0.158) keeps it in codex-cli/bin, the app before it at the top of Resources: with only
        # the old place Pult found no Codex after the app updated itself (2026-11-04). The new place goes first
        self.assertEqual(CX.APP[0], "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
        self.assertIn("~/Applications/ChatGPT.app/Contents/Resources/codex", CX.APP)
        app = TMP / "codex-app" / "ChatGPT.app" / "Contents" / "Resources"
        new, old = app / "codex-cli" / "bin" / "codex", app / "codex"
        with mock.patch.object(CX, "APP", (str(new), str(old))), mock.patch.object(CX, "MORE_PATH", ()), \
                mock.patch.object(CX.sys, "platform", "darwin"):
            self.assertIsNone(CX.find({"PATH": ""}))
            for p in (old, new):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("#!/bin/sh\n")
                p.chmod(0o755)
                self.assertEqual(CX.find({"PATH": ""}), str(p))

    def test_review_over_the_protocol(self):
        d = TMP / "codex-review"
        log = d / "log.jsonl"
        cmd, conf = codex_conf(d / "fake", log=str(log), steps=3, wait=0.1, ask=True)
        proj = d / "proj"
        proj.mkdir(parents=True)
        steps = []
        got = asyncio.run(CX.review(cmd, str(proj), "Read the change.", env=dict(os.environ), on_step=steps.append, client="9"))
        self.assertEqual((got["model"], got["effort"], steps), ("gpt-5.6-sol", "high", [1, 2, 3]))
        self.assertEqual(got["limits"][0]["pct"], 12)
        self.assertEqual(got["asked"], ["item/commandExecution/requestApproval"])
        self.assertEqual(len(CX.parse(got["text"], str(proj))["items"]), 2)
        sent = [json.loads(x) for x in log.read_text().splitlines()]
        start = next(m for m in sent if m.get("method") == "thread/start")["params"]
        self.assertEqual((start["sandbox"], start["approvalPolicy"], os.path.realpath(start["cwd"])),
                         ("read-only", "never", os.path.realpath(str(proj))))
        rv = next(m for m in sent if m.get("method") == "review/start")["params"]
        self.assertEqual(rv["target"], {"type": "custom", "instructions": "Read the change."})
        self.assertEqual(next(m for m in sent if m.get("method") == "initialize")["params"]["clientInfo"]["version"], "9")
        self.assertTrue(any(m.get("id") == 99 and "error" in m for m in sent))      # the server's own request: declined
        for c, kind in (({"login": False}, "login"), ({"fail": "usageLimitExceeded"}, "limit"),
                        ({"fail": "serverOverloaded"}, "overloaded"), ({"fail": "rateLimitExceeded"}, "rate"),
                        ({"fail": "internalServerError"}, "server"), ({"fail": "other"}, "failed")):
            conf.write_text(json.dumps(c))
            with self.assertRaises(CX.CodexError) as e:
                asyncio.run(CX.review(cmd, str(proj), "x", env=dict(os.environ)))
            self.assertEqual(e.exception.kind, kind)
        conf.write_text(json.dumps({"hang": 3}))
        with self.assertRaises(CX.CodexError) as e:
            asyncio.run(CX.review(cmd, str(proj), "x", env=dict(os.environ), timeout=1))
        self.assertEqual(e.exception.kind, "timeout")
        # a Codex that doesn't end when its input closes: the tree's stop runs and is waited for — never skipped to the
        # kill (Codex's second opinion on stage M, 2026-10-30: an "is" on a bound method was never true)
        calls, orig = [], CX.AppServer.stop_tree

        async def spy(me):
            calls.append(1)
            await orig(me)
        conf.write_text(json.dumps({"hang": 20}))
        t = time.monotonic()
        with mock.patch.object(CX.AppServer, "stop_tree", spy), self.assertRaises(CX.CodexError):
            asyncio.run(CX.review(cmd, str(proj), "x", env=dict(os.environ), timeout=1))
        self.assertEqual(calls, [1])
        self.assertLess(time.monotonic() - t, 6.5)          # 1 s + 3 s for its input + the stop; the kill's 3 s more — never
        with self.assertRaises(CX.CodexError) as e:
            asyncio.run(CX.review(str(d / "no-such-codex"), str(proj), "x", env=dict(os.environ)))
        self.assertEqual(e.exception.kind, "start")

    def test_answer_too_long(self):
        """A message from Codex longer than LINE_MAX is dropped unread: the request it answered says so, not only "no
        answer in 30 s" (a long task's thread/resume returned 27 MB of history, 2026-11-05) — and the next request is
        answered: that one message is lost, not the connection."""
        d = TMP / "codex-long"
        cmd, _ = codex_conf(d, big=8192)

        async def go():
            s = await CX.AppServer.start(cmd, str(d), dict(os.environ))
            try:
                hello = {"clientInfo": {"name": "pult"}}
                await s.request("initialize", hello)      # it is up: its start under a loaded suite took longer than 1 s
                with self.assertRaises(CX.CodexError) as e:
                    await s.request("account/read", {}, timeout=2)
                return e.exception, await s.request("initialize", hello)
            finally:
                await s.close()
        with mock.patch.object(CX, "LINE_MAX", 4096):
            e, then = asyncio.run(go())
        self.assertEqual(e.kind, "start")
        self.assertIn("no answer to account/read in 2 s: Codex sent a message over", e.text)
        self.assertEqual(then, {"userAgent": "fake_codex/0"})


class TabCheckTest(unittest.IsolatedAsyncioTestCase):
    """pult_tabcheck (stage A) without Claude: what it reads off the output and the folders, and how a run goes —
    a second try for a failed step, trouble that isn't a failure, nothing left behind."""

    def test_trouble(self):
        import pult_tabcheck as C
        self.assertEqual(C.trouble("Invalid API key · Please run /login"), "login")
        self.assertEqual(C.trouble("Claude AI usage limit reached|1793030000"), "limit")
        self.assertEqual(C.trouble("Error: getaddrinfo ENOTFOUND api.anthropic.com"), "network")
        self.assertIsNone(C.trouble("TWO"))

    def test_binaries(self):
        import pult_tabcheck as C
        d = Path(tempfile.mkdtemp(dir=TMP))
        exe = "claude.exe" if os.name == "nt" else "claude"
        for v, has in (("2.1.310", True), ("2.1.311", True), ("2.1.312", False)):
            b = d / ("anthropic.claude-code-%s-darwin-arm64" % v) / "resources" / "native-binary"
            b.mkdir(parents=True)
            if has:
                (b / exe).write_text("")
        found = C.binaries([d, d / "nothing"])
        self.assertEqual(sorted(found), ["2.1.310", "2.1.311"])                    # no program — no version to check
        self.assertEqual(C.version_of(found["2.1.311"]), "2.1.311")
        self.assertEqual(max(found, key=C.vkey), "2.1.311")

    def test_forget(self):
        # only the check's own sessions leave Claude Code's history, and their folder once it's empty
        import pult_tabcheck as C
        root = Path(tempfile.mkdtemp(dir=TMP))
        a, b = root / "-tmp-pult-check-x-proj", root / "-Users-x-proj"
        a.mkdir()
        b.mkdir()
        (a / "s1.jsonl").write_text("{}")
        (a / "s1").mkdir()
        (b / "s2.jsonl").write_text("{}")
        (b / "mine.jsonl").write_text("{}")
        with mock.patch.object(C, "PROJECTS", root):
            C.forget({"s1", "s2"})
        self.assertFalse(a.exists())
        self.assertEqual([x.name for x in b.iterdir()], ["mine.jsonl"])

    async def test_tab_reads_what_goes_wrong(self):
        # how a tab session's failures read, without Claude (review 2026-10-27, Т7): an error result asking to log in
        # is trouble — the check didn't happen, try later; no answer at all fails the first step not done, unless
        # claude's own words say it is the network; claude gone — the same, with what it said
        import claude_agent_sdk as SDK
        import pult_tabcheck as C
        from claude_agent_sdk import ResultMessage

        class FakeSDK:
            script, errs = [], []          # what it says (an exception: it can't start) and claude's stderr

            def __init__(self, options):
                self.o = options

            async def __aenter__(self):
                for e in FakeSDK.errs:
                    self.o.stderr(e)
                if isinstance(FakeSDK.script, Exception):
                    raise FakeSDK.script
                return self

            async def __aexit__(self, *a):
                return False

            async def query(self, text):
                pass

            async def receive_messages(self):
                for m in FakeSDK.script:
                    yield m
                await asyncio.sleep(3600)

        class Server:
            def close(self):
                pass

        async def link(handler, path):
            return Server()
        login = ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                              session_id="s1", result="Invalid API key · Please run /login")

        async def check(script, errs=()):
            FakeSDK.script, FakeSDK.errs = script, list(errs)
            ch = C.Check("/x/anthropic.claude-code-2.1.311-darwin-arm64/claude", "/w/pult_tab.py", "py", lambda *a: None)
            self.addCleanup(shutil.rmtree, ch.tmp, True)
            try:
                return await ch.tab(), ch.steps
            except C.Trouble as e:                  # by hand: assertRaises would clear the frames it caught
                return "trouble " + e.kind, ch.steps
        # the launcher is never run here: on Windows making one would read the wrapper's file, which isn't there
        with mock.patch.object(SDK, "ClaudeSDKClient", FakeSDK), mock.patch.object(pultd, "start_link", link), \
                mock.patch.object(C, "spawner", lambda *a: Path("spawn")), \
                mock.patch.object(C.Check, "service", mock.AsyncMock(return_value=True)), mock.patch.object(C, "WAIT", 0.3):
            self.assertEqual((await check([login]))[0], "trouble login")
            ok, steps = await check([])
            self.assertEqual((ok, [(s["k"], s["ok"]) for s in steps]), (False, [("own", False)]))
            self.assertIn("no answer", steps[0]["note"])
            self.assertEqual((await check([], ["Error: getaddrinfo ENOTFOUND api.anthropic.com"]))[0], "trouble network")
            ok, steps = await check(RuntimeError("claude exited with 1"))
            self.assertEqual((ok, steps[0]["k"], steps[0]["note"]), (False, "own", "RuntimeError: claude exited with 1"))
            self.assertEqual((await check(RuntimeError("exited"), ["Claude AI usage limit reached|1793030000"]))[0], "trouble limit")

    async def test_run(self):
        import pult_tabcheck as C
        outcomes = []

        async def tab(self):
            ok = outcomes.pop(0)
            if isinstance(ok, Exception):
                raise ok
            self.sids.add("s%d" % len(outcomes))
            self.steps.append({"k": "own", "ok": ok, "s": 1, "note": ""})
            return ok

        async def race(self):
            return True
        apps = []

        async def app(self):                            # stage A2: a session the way Pult runs one from the app
            ok = apps.pop(0) if apps else True
            self.steps.append({"k": "app", "ok": ok, "s": 1, "note": ""})
            return ok
        forgot, made, init = [], [], C.Check.__init__

        def made_by(self, *a):
            init(self, *a)
            made.append(self.tmp)
        cli = "/x/anthropic.claude-code-2.1.311-darwin-arm64/claude"
        with mock.patch.object(C.Check, "tab", tab), mock.patch.object(C.Check, "race", race), \
                mock.patch.object(C.Check, "app", app), \
                mock.patch.object(C, "forget", forgot.append), mock.patch.object(C.Check, "__init__", made_by):
            outcomes[:] = [True]
            rep = await C.run(cli, "/w/pult_tab.py", "py")
            self.assertEqual((rep["version"], rep["ok"], rep["race"], rep["app"], rep["error"]), ("2.1.311", True, True, True, None))
            outcomes[:] = [False, True]                 # one odd answer: passes on the second try
            rep = await C.run(cli, "/w/pult_tab.py", "py")
            self.assertEqual((rep["ok"], [s["k"] for s in rep["steps"]], "first" in rep), (True, ["own", "app"], False))
            outcomes[:] = [False, False]
            rep = await C.run(cli, "/w/pult_tab.py", "py")
            self.assertEqual((rep["ok"], rep["first"][0]["ok"], rep["app"]), (False, False, True))   # the app's own say
            outcomes[:], apps[:] = [True], [False, True]          # the app's step gets its second try too
            rep = await C.run(cli, "/w/pult_tab.py", "py")
            self.assertEqual((rep["app"], [s["k"] for s in rep["steps"]], "app_first" in rep), (True, ["own", "app"], False))
            outcomes[:], apps[:] = [True], [False, False]
            rep = await C.run(cli, "/w/pult_tab.py", "py")
            self.assertEqual((rep["ok"], rep["app"], rep["app_first"]["ok"]), (True, False, False))
            outcomes[:] = [C.Trouble("login", "Please run /login")]
            rep = await C.run(cli, "/w/pult_tab.py", "py")
            self.assertEqual((rep["ok"], rep["error"], rep["race"], rep["app"]), (None, "login", None, None))
        self.assertEqual(len(forgot), 6)                # every run cleans up after itself
        self.assertTrue(len(made) == 6 and not any(d.exists() for d in made))

    async def test_app_step(self):
        # stage A2: the check's app step without Claude — the session as the daemon starts one from the app (its
        # options), the hooks heard on the check's socket, the same session continued; and how its failures read
        import claude_agent_sdk as SDK
        import pult_tabcheck as C
        from claude_agent_sdk import ResultMessage
        heard = []

        class Reader:
            def __init__(self, msg):
                self.line = (json.dumps(msg) + "\n").encode()

            async def readline(self):
                return self.line

        class Writer:
            def close(self):
                pass

        class FakeSDK:
            mode, seen = "ok", []

            def __init__(self, options):
                self.o = options
                FakeSDK.seen.append(options)

            async def __aenter__(self):
                if FakeSDK.mode == "crash":
                    raise RuntimeError("claude exited with 1")
                return self

            async def __aexit__(self, *a):
                return False

            async def query(self, text):
                pass

            async def receive_response(self):
                o, mode = self.o, FakeSDK.mode
                sid = "someone-else" if mode == "other" else o.session_id or o.resume
                if mode == "login":
                    yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=True, num_turns=1,
                                        session_id=sid, result="Invalid API key · Please run /login")
                    return
                if mode != "nohooks":
                    for ev in ("SessionStart", "UserPromptSubmit", "Stop"):
                        await heard[-1](Reader({"event": {"hook_event_name": ev, "session_id": sid},
                                                "driven": o.env.get("PULT_DRIVEN") == "1"}), Writer())
                word = ("PEAR" if mode == "forgot" else "KIWI") if o.resume else "ONE"
                yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                    session_id=sid, result=word)

        class Server:
            def close(self):
                pass

        async def link(handler, path):
            heard.append(handler)
            return Server()

        async def step(mode):
            FakeSDK.mode, FakeSDK.seen = mode, []
            ch = C.Check("/x/anthropic.claude-code-2.1.318-darwin-arm64/claude", "/w/pult_tab.py", "py", lambda *a: None)
            self.addCleanup(shutil.rmtree, ch.tmp, True)
            try:
                return await ch.app(), ch.steps
            except C.Trouble as e:
                return "trouble " + e.kind, ch.steps
        with mock.patch.object(SDK, "ClaudeSDKClient", FakeSDK), mock.patch.object(pultd, "start_link", link), \
                mock.patch.object(C, "WAIT", 2):
            ok, steps = await step("ok")
            self.assertEqual((ok, steps[0]["k"], steps[0]["note"]), (True, "app", "hooks: UserPromptSubmit 2, Stop 2"))
            first, second = FakeSDK.seen
            self.assertEqual((first.cli_path, first.model, first.effort, first.tools, first.setting_sources),
                             (str(Path("/x/anthropic.claude-code-2.1.318-darwin-arm64/claude")), "haiku", "low", [], ["project"]))
            self.assertEqual((first.system_prompt, first.permission_mode),
                             ({"type": "preset", "preset": "claude_code"}, pult_driven.PERMISSION_MODE))
            self.assertEqual(json.loads(first.settings)["hooks"], pult_driven.injected_hooks())      # Pult's own hooks
            self.assertEqual((first.env["PULT_DRIVEN"], first.env["CLAUDE_CODE_ENTRYPOINT"]), ("1", "claude-vscode"))
            self.assertNotEqual(first.env["PULT_SOCK"], pultd.SOCK)                  # the check's socket, not the daemon's
            self.assertEqual((second.resume, second.session_id), (first.session_id, None))   # the same session continued
            ok, steps = await step("other")
            self.assertEqual(ok, False)
            self.assertIn("not ours", steps[0]["note"])
            ok, steps = await step("forgot")
            self.assertEqual((ok, steps[0]["note"]), (False, "resume: PEAR"))
            ok, steps = await step("nohooks")
            self.assertEqual((ok, steps[0]["note"]), (False, "hooks: UserPromptSubmit 0, Stop 0"))
            self.assertEqual((await step("login"))[0], "trouble login")
            ok, steps = await step("crash")
            self.assertEqual((ok, steps[0]["note"]), (False, "RuntimeError: claude exited with 1"))

    def test_copies(self):
        # stage A2: Pult's own copy of a checked Claude Code — a hard link where it can, a name that is a version only
        home = Path(tempfile.mkdtemp(dir=TMP))
        src = home / "ext" / pult_os.CLAUDE_EXE
        src.parent.mkdir()
        src.write_text("claude")
        got = pult_os.keep_claude(home, "2.1.318", src)
        self.assertEqual((got, got.read_text()), (home / "claude" / "2.1.318" / pult_os.CLAUDE_EXE, "claude"))
        if os.name != "nt":
            self.assertTrue(os.path.samefile(got, src))                       # no room taken while VS Code keeps its own
        src.unlink()                                                          # VS Code removes its folder: ours stays
        self.assertEqual(pult_os.keep_claude(home, "2.1.318", src), got)
        self.assertIsNone(pult_os.keep_claude(home, "../evil", got))
        (home / "claude" / "2.1.319").mkdir()                                 # a folder without the program — not a copy
        self.assertEqual(pult_os.claude_copies(home), {"2.1.318": got})
        pult_os.drop_claude(home, "..")
        self.assertTrue(got.exists())
        pult_os.drop_claude(home, "2.1.318")
        self.assertEqual(pult_os.claude_copies(home), {})

    def test_npm_latest(self):
        # stage A2: what is out — through Pult's proxy, else directly; anything but a version is no answer
        import pult_parts as P
        tries = []

        class Answer:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return self.body

        def opener(handler):
            proxy = handler.proxies.get("https")

            class O:
                def open(self, url, timeout):
                    tries.append(proxy)
                    if proxy:
                        raise OSError("the proxy is down")
                    return Answer(b'{"name": "@anthropic-ai/claude-code", "version": "2.1.319"}')
            return O()
        with mock.patch("urllib.request.build_opener", opener):
            self.assertEqual(P.npm_latest("http://127.0.0.1:3128"), "2.1.319")
            self.assertEqual(tries, ["http://127.0.0.1:3128", None])
            self.assertEqual(P.npm_latest(), "2.1.319")
        with mock.patch("urllib.request.build_opener", lambda h: types.SimpleNamespace(
                open=lambda url, timeout: Answer(b'{"version": "<b>2.1.319</b>"}'))):
            self.assertIsNone(P.npm_latest())


class IndexTest(unittest.TestCase):
    """Search over everything, step И1 (Q187): what a transcript and a document say, secrets out, the index read again
    only where it grew, the answer grouped by task — and the child process that keeps it, ending with the daemon."""

    def setUp(self):
        if not IX.has_fts():
            self.skipTest("this Python's SQLite has no FTS5 with trigrams")
        self.home = Path(tempfile.mkdtemp(prefix="pult-index-", dir=TMP))
        self.proj = self.home / "work" / "proj"
        self.proj.mkdir(parents=True)
        self.roots = self.home / "projects"
        self.pkey = "-work-proj"
        (self.roots / self.pkey).mkdir(parents=True)

    @staticmethod
    def line(**kw):
        return (json.dumps(kw, ensure_ascii=False) + "\n").encode()

    def chat(self, sid="11111111-2222-3333-4444-555555555555"):
        L = self.line
        rows = [
            L(type="user", timestamp="2026-11-10T10:00:00Z", message={"role": "user", "content": "Поставь MemoryMax на гейтвей"}),
            L(type="user", isMeta=True, timestamp="2026-11-10T10:00:01Z", message={"role": "user", "content": "Caveat: MemoryMax meta"}),
            L(type="assistant", timestamp="2026-11-10T10:00:02Z", message={"role": "assistant", "content": [
                {"type": "text", "text": "Повесил `MemoryMax=1200M` отдельным drop-in файлом. Ещё — MemoryHigh."},
                {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "echo MemoryMax"}}]}),
            L(type="user", timestamp="2026-11-10T10:00:03Z", message={"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "MemoryMax printed by a step"}]}),
            L(type="assistant", isSidechain=True, timestamp="2026-11-10T10:00:04Z", message={"role": "assistant", "content": [
                {"type": "text", "text": "a subagent says MemoryMax"}]}),
            L(type="user", isCompactSummary=True, timestamp="2026-11-10T10:00:05Z", message={"role": "user", "content": "summary with MemoryMax"}),
            L(type="user", timestamp="2026-11-10T10:00:06Z", message={"role": "user", "content": "<command-name>/model</command-name> MemoryMax"}),
            L(type="user", timestamp="2026-11-10T10:00:07Z", message={"role": "user", "content": [
                {"type": "text", "text": "<system-reminder>MemoryMax in a reminder</system-reminder>а ключ sk-ant-api03-abcdefghijklmnopqrstuvwxyz0123 не свети"}]}),
            L(type="attachment", timestamp="2026-11-10T10:00:08Z", attachment={"type": "queued_command", "prompt": "и ещё про swap"}),
            L(type="user", timestamp="2026-11-10T10:00:09Z", message={"role": "user", "content":
                "<task-notification><task-id>b1</task-id><status>completed</status><summary>MemoryMax job</summary></task-notification>"}),
        ]
        f = self.roots / self.pkey / (sid + ".jsonl")
        f.write_bytes(b"".join(rows))
        return f

    def test_what_a_transcript_says(self):
        f = self.chat()
        data = f.read_bytes()
        got, nxt = IX.chat_places(str(f), 0, IX.cc_said)
        self.assertEqual(nxt, len(data))
        self.assertEqual([(w, t) for _, w, _, t in got], [
            ("me", "Поставь MemoryMax на гейтвей"),
            ("ai", "Повесил `MemoryMax=1200M` отдельным drop-in файлом. Ещё — MemoryHigh."),
            ("me", "а ключ [secret] не свети"),
            ("me", "и ещё про swap")])
        for at, _, ts, _ in got:                       # each place is where its line begins: the app opens the task there
            self.assertTrue(data[at:].startswith(b'{"type": "'))
            self.assertTrue(ts and ts > 1.7e9)
        # a line not finished yet waits for the next round
        with open(f, "ab") as h:
            h.write(b'{"type": "user", "message": {"content": "half')
        self.assertEqual(IX.chat_places(str(f), nxt, IX.cc_said), ([], nxt))

    def test_codex_words(self):
        L = self.line
        f = self.home / "rollout-2026-11-10T10-00-00-x.jsonl"
        f.write_bytes(b"".join([
            L(type="event_msg", timestamp="2026-11-10T10:00:00Z", payload={"type": "user_message", "message": "найди certbot"}),
            L(type="response_item", timestamp="2026-11-10T10:00:01Z", payload={"type": "message", "role": "user", "content": [{"type": "input_text", "text": "найди certbot"}]}),
            L(type="event_msg", timestamp="2026-11-10T10:00:02Z", payload={"type": "agent_message", "message": "certbot стоит"}),
            L(type="event_msg", timestamp="2026-11-10T10:00:03Z", payload={"type": "agent_message", "message": "certbot стоит"}),
            L(type="event_msg", timestamp="2026-11-10T10:00:04Z", payload={"type": "item_completed", "item": {"type": "AgentMessage", "content": [{"type": "Text", "text": "и обновлён"}]}})]))
        got, _ = IX.chat_places(str(f), 0, IX.cx_said)
        self.assertEqual([(w, t) for _, w, _, t in got], [("me", "найди certbot"), ("ai", "certbot стоит"), ("ai", "и обновлён")])

    def test_secrets_out(self):
        cases = {"ghp_" + "a" * 36: "[secret]", "github_pat_" + "b" * 40: "[secret]",
                 "1234567890:" + "A" * 35: "[secret]", "https://user:hunter22@host/x": "https://user:[secret]@host/x",
                 "password = s3cr3tvalue": "password = [secret]", "пароль: длинныйпароль": "пароль: [secret]",
                 "gsk_" + "c" * 30: "[secret]", "the token count": "the token count"}
        for text, want in cases.items():
            self.assertEqual(IX.unsecret(text), want, text)
        key = "-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----"
        self.assertEqual(IX.unsecret("x " + key + " y"), "x [secret] y")

    def test_documents(self):
        page = ("<html><head><style>\n.memorymax { color: red }\n</style>\n<script>var memorymax = 1;\n</script></head>\n"
                "<body><h1>Гейтвей &amp; память</h1>\n<p class=\"a\nb\">MemoryMax=1.5G</p>\n<svg><text>memorymax</text></svg>\n</body></html>\n")
        lines = IX.html_lines(page)
        self.assertEqual(lines[5], "Гейтвей & память")
        self.assertEqual(lines[7], "MemoryMax=1.5G")
        self.assertFalse(any("color" in x or "var " in x or "memorymax" == x for x in lines))
        (self.proj / "page.html").write_text(page, encoding="utf-8")
        md = "\n".join("строка %d про swap" % i for i in range(1, 300))
        (self.proj / "notes.md").write_text(md, encoding="utf-8")
        got = IX.doc_places(str(self.proj / "notes.md"))
        self.assertGreater(len(got), 3)
        self.assertEqual(got[0][0], 1)
        self.assertTrue(got[1][2] > 0 and got[1][1] == "doc")
        self.assertTrue(got[1][3].startswith("строка %d " % got[1][0]))      # a place's number is its first line
        (self.proj / "blob.txt").write_bytes(b"MemoryMax\x00\x01")
        self.assertEqual(IX.doc_places(str(self.proj / "blob.txt")), [])
        for d in ("node_modules", ".hidden", ".git", "x.egg-info"):
            (self.proj / d).mkdir()
            (self.proj / d / "x.md").write_text("MemoryMax", encoding="utf-8")
        for name in ("api_token.md", "my_secret_notes.md"):                   # Telegram's rule: names like keys
            (self.proj / name).write_text("MemoryMax", encoding="utf-8")
        (self.proj / "big.md").write_bytes(b"x" * (IX.DOC_MAX + 1))
        names = sorted(os.path.relpath(p, self.proj) for p, _, _ in IX.project_docs(str(self.proj)))
        self.assertEqual(names, ["blob.txt", "notes.md", "page.html"])

    def what(self, **extra):
        w = {"roots": [str(self.roots)], "projects": [{"pkey": self.pkey, "path": str(self.proj)}], "codex": []}
        w.update(extra)
        (self.home / IX.WHAT_NAME).write_text(json.dumps(w), encoding="utf-8")

    def test_index_rounds_and_find(self):
        f = self.chat()
        (self.proj / "README.md").write_text("# Проект\n\nПамять гейтвея: MemoryMax и swap.\n", encoding="utf-8")
        self.what()
        ix = IX.Indexer(self.home)
        added, dropped = ix.round(docs=True)
        self.assertEqual((added, dropped), (5, 0))
        db = self.home / IX.DB_NAME
        r = IX.find(db, "memorymax")
        self.assertEqual(len(r["tasks"]), 1)
        t = r["tasks"][0]
        self.assertEqual((t["sid"], t["pkey"], t["kind"], t["n"]), (f.stem, self.pkey, "cc", 2))
        self.assertEqual([p["who"] for p in t["places"]], ["ai", "me"])         # the newest first
        self.assertIn("MemoryMax=1200M", t["places"][0]["snip"])
        self.assertNotIn("`", t["places"][0]["snip"])
        self.assertEqual(r["docs"][0]["path"], str(self.proj / "README.md"))
        self.assertEqual(r["docs"][0]["places"][0]["at"], 3)                          # the line with the word, not the place's first
        self.assertEqual(t["title"], "Поставь MemoryMax на гейтвей")                  # no name yet: its first prompt
        # ё and е are one letter for the search; a word under three letters isn't looked for
        self.assertEqual(IX.find(db, "еще memoryhigh")["tasks"][0]["n"], 1)
        self.assertIsNone(IX.find(db, "на"))
        self.assertEqual(IX.find(db, "memorymax", mine=True)["tasks"][0]["n"], 1)
        self.assertEqual(IX.find(db, "memorymax", pkey="-other")["tasks"], [])
        # what was cleaned out isn't there to be found, not in the index nor in the words kept
        self.assertEqual(IX.find(db, "sk-ant-api03")["tasks"], [])
        self.assertEqual(IX.find(db, "secret")["tasks"][0]["places"][0]["snip"], "а ключ [secret] не свети")
        # the next round reads only what is new
        self.assertEqual(ix.round(docs=True), (0, 0))
        with open(f, "ab") as h:
            h.write(self.line(type="assistant", timestamp="2026-11-11T10:00:00Z", message={"role": "assistant", "content": [
                {"type": "text", "text": "MemoryMax снят"}]}))
        self.assertEqual(ix.round(docs=False), (1, 0))
        self.assertEqual(IX.find(db, "memorymax")["tasks"][0]["n"], 3)
        # the task's name as its file has it: Claude Code's, then the owner's own — that one wins for good
        with open(f, "ab") as h:
            h.write(self.line(type="ai-title", aiTitle="Память гейтвея", sessionId=f.stem))
        ix.round(docs=False)
        self.assertEqual(IX.find(db, "memorymax")["tasks"][0]["title"], "Память гейтвея")
        with open(f, "ab") as h:
            h.write(self.line(type="custom-title", customTitle="Гейтвей: лимиты", sessionId=f.stem))
            h.write(self.line(type="ai-title", aiTitle="Другое имя", sessionId=f.stem))
        ix.round(docs=False)
        self.assertEqual(IX.find(db, "memorymax")["tasks"][0]["title"], "Гейтвей: лимиты")
        # a document changed is read again; a transcript written anew too; a file gone is forgotten
        (self.proj / "README.md").write_text("Только swap.\n", encoding="utf-8")
        os.utime(self.proj / "README.md", (time.time() + 5, time.time() + 5))
        self.assertEqual(ix.round(docs=True), (1, 1))
        self.assertEqual(IX.find(db, "memorymax")["docs"], [])
        f.write_bytes(self.line(type="user", timestamp="2026-11-12T10:00:00Z", message={"role": "user", "content": "новый swap"}))
        self.assertEqual(ix.round(docs=False), (1, 5))
        f.unlink()
        self.assertEqual(ix.round(docs=False), (0, 1))
        st = IX.state(db)
        self.assertEqual((st["places"], st["tasks"], st["docs"]), (1, 0, 1))
        self.assertGreater(st["size"], 0)
        # a project no longer named: its files go with it
        self.what(projects=[])
        os.utime(self.home / IX.WHAT_NAME, (time.time() + 5, time.time() + 5))
        self.assertEqual(ix.round(docs=True), (0, 1))
        # an index of another schema is built anew, not read wrong
        c = sqlite3.connect(str(db))
        c.execute("PRAGMA user_version=0")
        c.commit()
        c.close()
        IX.Indexer(self.home).db.close()
        self.assertEqual(IX.state(db)["places"], 0)
        ix.db.close()                     # Windows removes no file still open (the daemon removes it once the child is gone)
        IX.remove(self.home)
        self.assertFalse(db.exists())

    def docs_of(self, root, **kw):
        return sorted(os.path.relpath(p, root).replace(os.sep, "/") for p, _, _ in IX.project_docs(str(root), **kw))

    def test_a_project_inside_another(self):
        # each folder is walked once, for its own project, in any order of the list; a quiet round rewrites no row
        # (before 2026-12-06: walked twice, each row rewritten twice a round, the project of the later walk winning)
        inner = self.proj / "group" / "inner"
        (inner / "docs").mkdir(parents=True)
        for i in range(3):
            (inner / "docs" / ("d%d.md" % i)).write_text("inner swap %d\n" % i, encoding="utf-8")
        (self.proj / "README.md").write_text("outer swap\n", encoding="utf-8")
        self.assertEqual(self.docs_of(self.proj, skip={IX.norm(str(inner) + os.sep)}), ["README.md"])
        self.assertEqual(self.docs_of(self.proj), ["README.md", "group/inner/docs/d0.md", "group/inner/docs/d1.md",
                                                   "group/inner/docs/d2.md"])
        outer_pr, inner_pr = {"pkey": self.pkey, "path": str(self.proj)}, {"pkey": "-inner", "path": str(inner)}
        for order in ([outer_pr, inner_pr], [inner_pr, outer_pr]):
            IX.remove(self.home)
            self.what(projects=order)
            ix = IX.Indexer(self.home)
            try:
                walked = [x for x in ix.files(ix.load_what(), True) if x[0] == "doc"]
                self.assertEqual(len(walked), 4)
                self.assertEqual(ix.round(docs=True), (4, 0))
                owners = dict(ix.db.execute("SELECT pkey, COUNT(*) FROM files WHERE kind='doc' GROUP BY pkey").fetchall())
                self.assertEqual(owners, {self.pkey: 1, "-inner": 3})
                said = []
                ix.db.set_trace_callback(said.append)
                self.assertEqual(ix.round(docs=True), (0, 0))
                ix.db.set_trace_callback(None)
                self.assertEqual([s for s in said if s.startswith("UPDATE files SET pkey")], [])
                self.assertEqual(IX.find(self.home / IX.DB_NAME, "inner swap", pkey="-inner")["docs"][0]["n"], 1)
            finally:
                ix.db.close()
        # one folder named by two projects: walked once, for the first
        self.what(projects=[{"pkey": "-a", "path": str(inner)}, {"pkey": "-b", "path": str(inner) + os.sep}])
        ix = IX.Indexer(self.home)
        try:
            self.assertEqual({x[3] for x in ix.files(ix.load_what(), True) if x[0] == "doc"}, {"-a"})
            self.assertEqual(len([x for x in ix.files(ix.load_what(), True) if x[0] == "doc"]), 3)
        finally:
            ix.db.close()

    def test_worktrees_out_submodules_in(self):
        # a linked worktree is a copy of a repository (its git folder has commondir); a submodule's .git is a file too,
        # but its files are its own. The folder's own walk is the only cost: its .git is in the list read anyway
        gd = self.proj / ".gitdirs"
        for name, common in (("wt", True), ("rel", True), ("sub", False)):
            (gd / name).mkdir(parents=True)
            if common:
                (gd / name / "commondir").write_text("../..\n")
            (self.proj / name).mkdir()
            (self.proj / name / "notes.md").write_text("swap\n", encoding="utf-8")
        (self.proj / "wt" / ".git").write_text("gitdir: %s\n" % (gd / "wt"))
        (self.proj / "rel" / ".git").write_text("gitdir: ../.gitdirs/rel\n")
        (self.proj / "sub" / ".git").write_text("gitdir: ../.gitdirs/sub\n")
        (self.proj / "odd").mkdir()
        (self.proj / "odd" / ".git").write_text("not a pointer\n")
        (self.proj / "odd" / "notes.md").write_text("swap\n", encoding="utf-8")
        self.assertEqual(self.docs_of(self.proj), ["odd/notes.md", "sub/notes.md"])
        self.assertEqual(self.docs_of(self.proj / "wt"), ["notes.md"])          # a worktree opened as a project is walked
        if hasattr(os, "mkfifo"):
            # an agent's pipe where the walk reads (.git in a folder, .pultignore) is not waited on: opened plainly,
            # it would hang the indexer for good
            piped = self.home / "piped"
            (piped / "x").mkdir(parents=True)
            os.mkfifo(piped / "x" / ".git")
            os.mkfifo(piped / IX.IGNORE_NAME)
            (piped / "x" / "notes.md").write_text("swap\n", encoding="utf-8")
            got = []
            t = threading.Thread(target=lambda: got.append(self.docs_of(piped)), daemon=True)
            t.start()
            t.join(10)
            self.assertEqual(got, [["x/notes.md"]])
            # nor is a link followed there: it could lead to a device
            os.unlink(piped / IX.IGNORE_NAME)
            (self.home / "rules").write_text("x\n", encoding="utf-8")
            os.symlink(self.home / "rules", piped / IX.IGNORE_NAME)
            self.assertEqual(IX.ignore_rules(str(piped)), [])
            self.assertEqual(self.docs_of(piped), ["x/notes.md"])
        if not shutil.which("git"):
            return
        # the same with git itself: `git worktree add` and `git submodule add`
        (self.home / "gitconfig").write_text("")
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=str(self.home / "gitconfig"), GIT_AUTHOR_NAME="t",
                   GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        git = lambda *a, cwd: subprocess.run(["git", "-c", "protocol.file.allow=always", *a], cwd=cwd, env=env,
                                              check=True, capture_output=True)
        lib, repo = self.home / "lib", self.home / "repo"
        for d, doc in ((lib, "LIB.md"), (repo, "README.md")):
            d.mkdir()
            git("init", "-q", cwd=d)
            (d / doc).write_text("swap\n", encoding="utf-8")
            git("add", ".", cwd=d)
            git("commit", "-qm", "init", cwd=d)
        git("submodule", "add", "-q", str(lib), "comp/lib", cwd=repo)
        git("commit", "-qm", "sub", cwd=repo)
        git("worktree", "add", "-q", "worktrees/feat", "-b", "feat", cwd=repo)
        self.assertTrue((repo / "worktrees" / "feat" / "README.md").exists())
        self.assertEqual(self.docs_of(repo), ["README.md", "comp/lib/LIB.md"])

    def test_the_home_folder(self):
        # a task started in ~ makes ~ a project: its tasks are read, but its files aren't the project's documents (on a
        # Mac ~/Library, the apps' own); a project inside ~ is walked as always
        me = self.home / "me"
        (me / "Library" / "App").mkdir(parents=True)
        (me / "Library" / "App" / "log.txt").write_text("swap subscription\n", encoding="utf-8")
        (me / "work").mkdir()
        (me / "work" / "plan.md").write_text("swap plan\n", encoding="utf-8")
        (self.roots / "-me").mkdir()
        self.chat()
        (self.roots / self.pkey / "11111111-2222-3333-4444-555555555555.jsonl").rename(
            self.roots / "-me" / "11111111-2222-3333-4444-555555555555.jsonl")
        with mock.patch.dict(os.environ, {"HOME": str(me), "USERPROFILE": str(me)}):
            self.assertTrue(IX.above_home(str(me)) and IX.above_home(str(me) + os.sep) and IX.above_home(str(self.home)))
            self.assertTrue(IX.above_home(me.anchor))                  # its drive's root (the runner's work is on D:, its temp on C:)
            self.assertFalse(IX.above_home(str(me / "work")) or IX.above_home(str(self.home / "mex")))
            self.what(projects=[{"pkey": "-me", "path": str(me)}, {"pkey": "-me-work", "path": str(me / "work")}])
            ix = IX.Indexer(self.home)
            try:
                ix.round(docs=True)
                r = IX.find(self.home / IX.DB_NAME, "swap")
                self.assertEqual([d["path"] for d in r["docs"]], [str(me / "work" / "plan.md")])
                self.assertEqual([t["pkey"] for t in r["tasks"]], ["-me"])          # what was said in ~ is found
            finally:
                ix.db.close()

    def test_pultignore(self):
        # a project's own list of what the search leaves out: paths from the project's folder, names at any depth,
        # masks; a slash at the end — folders only; no "!"
        (self.proj / IX.IGNORE_NAME).write_text("\n".join([
            "# the toolchain: thousands of pages nobody searches",
            "infra/tools/toolchains/", "drafts", "*.log.md", "/top-only.md", "docs/old/*.html", "old.md/",
            "!infra/tools/toolchains/keep.md", "  ", "\\win\\style\\"]) + "\n", encoding="utf-8")
        for rel in ("infra/tools/toolchains/a.md", "infra/tools/toolchains/keep.md", "infra/tools/b.md", "x/drafts/c.md",
                    "y/run.log.md", "top-only.md", "sub/top-only.md", "docs/old/p.html", "docs/old/q.md",
                    "docs/new/p.html", "z/old.md/inside.md", "w/old.md", "win/style/s.md", "win/s.md"):
            (self.proj / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.proj / rel).write_text("swap\n", encoding="utf-8")
        self.assertEqual(self.docs_of(self.proj), ["docs/new/p.html", "docs/old/q.md", "infra/tools/b.md",
                                                   "sub/top-only.md", "w/old.md", "win/s.md"])
        (self.proj / IX.IGNORE_NAME).unlink()
        self.assertEqual(len(self.docs_of(self.proj)), 14)

    def test_a_slow_walk_comes_less_often(self):
        # the walk holds a slow disk ~5 % of the time at most; one cut short at DOC_DIRS_MAX is told once
        self.assertEqual(IX.docs_gap(0.5), IX.DOCS_EVERY)
        self.assertEqual(IX.docs_gap(90), 90 * IX.DOCS_DUTY)
        for i in range(4):
            (self.proj / ("f%d" % i)).mkdir()
            (self.proj / ("f%d" % i) / "n.md").write_text("swap\n", encoding="utf-8")
        info = {}
        with mock.patch.object(IX, "DOC_DIRS_MAX", 3):
            self.assertEqual(len(IX.project_docs(str(self.proj), info=info)), 2)
            self.assertEqual(info, {"dirs": 3, "cut": True})
            self.what()
            ix = IX.Indexer(self.home)
            try:
                ix.walk_s = -1.0
                with mock.patch.object(IX, "log") as told:
                    ix.round(docs=False)
                    self.assertEqual(ix.walk_s, -1.0)                 # a round without the walk keeps the last walk's time
                    ix.round(docs=True)
                    ix.round(docs=True)
                self.assertEqual(len(told.call_args_list), 1)
                self.assertIn("stopped at 3 folders", told.call_args.args[0])
                self.assertGreaterEqual(ix.walk_s, 0)
            finally:
                ix.db.close()
        IX.project_docs(str(self.proj), info=info)
        self.assertEqual(info, {"dirs": 5, "cut": False})

    def test_snippet(self):
        text = "начало " + "слово " * 60 + "здесь ГЕЙТВЕЙ ёлка " + "хвост " * 60
        s = IX.snippet(text, ["гейтвей"])
        self.assertIn("ГЕЙТВЕЙ", s)
        self.assertTrue(s.startswith("…") and s.endswith("…"))
        self.assertLess(len(s), 260)
        self.assertIn("ёлка", IX.snippet(text, ["елка"]))
        self.assertEqual(IX.snippet("коротко про swap", ["swap"]), "коротко про swap")
        self.assertEqual(IX.snippet("# Кэш\nКлючи несут ревизию\nдальше", ["ревизию"]), "…Ключи несут ревизию дальше")

    def test_the_child_process(self):
        self.chat()
        self.what()
        env = dict(os.environ, PULT_HOME=str(self.home))
        p = subprocess.Popen([sys.executable, str(HERE / "pult_index.py"), "serve"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, env=env)
        try:
            deadline = time.time() + 30
            while time.time() < deadline and not IX.state(self.home / IX.DB_NAME)["ready"]:
                time.sleep(0.2)
            st = IX.state(self.home / IX.DB_NAME)
            self.assertTrue(st["ready"])
            self.assertEqual(st["places"], 4)
            if os.name == "posix":
                self.assertEqual(os.stat(self.home / IX.DB_NAME).st_mode & 0o777, 0o600)
            p.stdin.close()                              # the daemon gone: its child goes too
            self.assertEqual(p.wait(10), 0)
            said = p.stderr.read()
            self.assertIn(b"the first round: 4 places in 1 files", said)
            self.assertIn(b"the walk through the projects' folders: 1 folders, 0 documents, ", said)   # once a start
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
            p.stderr.close()


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
