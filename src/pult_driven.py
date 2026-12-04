"""Sessions Pult runs itself — from Telegram and the app — through the Agent SDK, and what Pult keeps of every live
session; out of pultd.py unchanged (review 2026-10-27, 6.2): a turn, an open permission request or question, a live
session, a `pult run` task, and Driven — a session Pult drives (new, continued or a copy), its place among the turns
that run at once, and the hooks Pult puts into it.

pultd imports the classes and MAX_RUNNING by name: pultd.Driven, pultd.Turn and the rest stay what the tests and the
stand use. What only these sessions read — DRIVEN_IDLE, ASK_TIMEOUT, SDK_LINE_MAX, PERMISSION_MODE, the hook's Python
and path — lives here, and a test changes it here.
"""
import asyncio
import json
import os
import secrets
import shlex
import sys
import time
from pathlib import Path

import pult_codex as CX
import pult_hook
import pult_render as R
import pult_vendors as V

HOME = Path(os.environ.get("PULT_HOME") or "~/.local/share/pult").expanduser()   # as pultd, pult_setup, pult_update
SOCK = os.environ.get("PULT_SOCK") or str(HOME / "pult.sock")                    # the daemon's: the hook's way back
HOOK_PY = os.environ.get("PULT_HOOK_PY") or (
    # Windows: the base pythonw, not the venv's — the venv's python is a redirector that would be the hook's parent
    # instead of claude, and a console program would open a console window for every hook call
    str(Path(getattr(sys, "_base_executable", sys.executable)).with_name("pythonw.exe")) if os.name == "nt"
    else sys.executable)                                      # Pult's own Python: the hook needs nothing else
HOOK = str(HOME / "pult_hook.py")
MAX_RUNNING = 3          # turns from Telegram at once: Claude Code takes 250–450 MB each
DRIVEN_IDLE = 20 * 60    # an idle session from Telegram is closed; it continues via resume
ASK_TIMEOUT = 6 * 3600   # how long to wait for a permission answer in a session from Telegram
# the longest line of the Claude process's stream: a picture Claude reads comes in it twice (the result and
# tool_use_result), and the SDK's own 1 MB cut off a session at one ~470 KB screenshot (2026-10-21)
SDK_LINE_MAX = 64 * 1024 * 1024
PERMISSION_MODES = ("default", "acceptEdits", "plan", "bypassPermissions", "dontAsk", "auto")    # the SDK's PermissionMode
PERMISSION_MODE = os.environ.get("PULT_PERMISSION_MODE", "auto")


def permission_mode(env):
    """The permission mode of the sessions Pult runs, as Pult's settings file says: PULT_PERMISSION_MODE there did
    nothing — only the process's own environment was read, and the service's has no such line (review 2026-11-11,
    S2). A word Claude Code doesn't know would fail every session at its start: it is refused here, the mode stays."""
    global PERMISSION_MODE
    want = str((env or {}).get("PULT_PERMISSION_MODE") or "").strip()
    if want in PERMISSION_MODES:
        PERMISSION_MODE = want
    elif want:
        log("PULT_PERMISSION_MODE: %r is not a mode Claude Code knows (%s) — it stays %s"
            % (want, ", ".join(PERMISSION_MODES), PERMISSION_MODE))
    return PERMISSION_MODE


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)      # as pultd.log: the daemon's journal, the same form


def injected_hooks(windows=os.name == "nt"):
    """The hooks Pult puts into the sessions it runs. They run beside the global hook, which stays silent there: this
    one says it is the injected one with PULT_INJECTED=1 in front of the shell command — on Windows, where hooks run
    in exec form without a shell, with --injected among the arguments."""
    if windows:
        return pult_hook.hooks_config(HOOK_PY, [HOOK, "--injected"])
    return pult_hook.hooks_config("PULT_INJECTED=1 %s %s" % (shlex.quote(HOOK_PY), shlex.quote(HOOK)))


def ctx_from_usage(model_usage, model=None):
    """The context window of a turn's main model from the result's modelUsage → (window, max output tokens), or None.
    The main model is the one named by system/init; without it — the entry that read the most."""
    mu = model_usage if isinstance(model_usage, dict) else {}
    entry = mu.get(model) if model else None
    if not isinstance(entry, dict):
        entry = max((v for v in mu.values() if isinstance(v, dict)), default=None,
                    key=lambda v: (v.get("inputTokens") or 0) + (v.get("cacheReadInputTokens") or 0))
    if not entry or not entry.get("contextWindow"):
        return None
    return int(entry["contextWindow"]), int(entry.get("maxOutputTokens") or 0)


# ---------- live session state ----------

class Turn:
    def __init__(self, prompt=None, reply_to=None):
        self.started = self.last = time.time()
        self.prompt = prompt
        self.reply_to = reply_to
        self.n = 0
        self.msg = None
        self.created = asyncio.get_running_loop().create_future()
        self.changed = asyncio.Event()
        self.done = None          # (icon, time) when the turn ended
        self.now = None           # Claude's latest reply in this turn
        self.heard = 0.0          # when that reply last changed: a word is a sign of life, as a step is
        self.silent = None        # since when it makes no step and says no word (pultd.silence), None — it goes on
        self.idle_asked = 0.0     # when Claude Code was last asked whether the session is idle
        self.muted = False        # 🔕 — no milestones until the turn ends
        self.vehi = None
        self.vehi_ids = []        # the milestones' messages: removed when the result comes (one message per turn)
        self.note = None          # the turn was started by Claude itself: "⚙️ Background task finished …"
        self.here = False         # the owner typed the prompt at this computer (not from Telegram or the app)
        self.prompt_id = None     # Claude Code's id of the turn: a message absorbed into it comes with the same one
        self.ask = None           # the owner's request as written, wherever it came from (prompt — only when typed here)
        self.paused = 0.0         # s the turn waited for the owner — a question, a permission, a plan: not work
        self.pause_from = None    # since when it waits for them now (None — it doesn't)

    # the turn's clock (the owner, 2026-10-30): it counts only while Claude works — a request waiting for the owner
    # stops it, their answer starts it again; the session's clock is the sum of its turns (pultd.work_total)

    def wait_start(self, ts=None):
        if self.pause_from is None and not self.done:
            self.pause_from = max(ts or time.time(), self.started)

    def wait_end(self, now=None):
        if self.pause_from is not None:
            end = now or time.time()
            if self.done:
                end = min(end, self.done[1])
            self.paused += max(0.0, end - self.pause_from)
            self.pause_from = None

    def work(self, now=None):
        """How long Claude has worked in this turn, s: from its start to its end (or to now), less its waits."""
        end = self.done[1] if self.done else now or time.time()
        waited = self.paused + (max(0.0, end - self.pause_from) if self.pause_from is not None else 0.0)
        return max(0.0, end - self.started - waited)


class Req:
    """An open permission request or question — waits for a button in Telegram or an answer on the Mac."""

    def __init__(self, sid, tool, inp, suggestions):
        self.rid = secrets.token_hex(4)
        self.sid = sid
        self.tool = tool
        self.inp = inp if isinstance(inp, dict) else {}
        self.suggestions = suggestions or []
        self.kind = "ask" if tool == "AskUserQuestion" else "plan" if tool == "ExitPlanMode" else "perm"
        self.fut = asyncio.get_running_loop().create_future()
        self.msgs = []            # [(message_id, question index or None)]
        self.closed = None        # (note, answers) once decided: a message still on its way gets the same line on arrival
        self.chosen = {}          # question → [answers]
        # multi-select question → checked options; Claude's advice ("(Recommended)") is checked from the start
        self.picks = R.advised_picks(self.inp.get("questions")) if self.kind == "ask" else {}
        self.ts = time.time()     # since when it waits for the owner
        self.paged = False        # posted to Telegram (as a pager, only when the owner is neither in the app nor here)
        self.reminded = 0         # how many of the reminders about it were made (pultd.REMIND_AT)
        self.nags = []            # the reminders' messages: gone once it is decided
        self.bare = False         # posted without its words: the project's topic gets only "done" (stage M, 7.2)


class Live:
    def __init__(self, sid, pkey):
        self.sid = sid
        self.pkey = pkey
        self.cwd = None
        self.title = None
        self.named = False        # title is a real name (set by the user or by Claude Code), not the prompt
        self.transcript = None
        self.driven = False
        self.turn = None
        self.pending = {}
        self.bg = []              # background tasks still running after the turn (background_tasks in Stop)
        self.bg_seen = {}         # task id → when Pult first saw it running
        self.pid = None           # the session's claude process: the hook's parent (probe_load.py)


class Job:
    """A task without Claude — `pult run -- command`."""

    def __init__(self, rid, cmd, cwd, pid, pkey):
        self.rid, self.cmd, self.cwd, self.pid, self.pkey = rid, cmd, cwd, pid, pkey
        self.started = time.time()
        self.last = None              # last line of output
        self.code = None
        self.ended = None
        self.tail = []
        self.msg = None
        self.muted = False
        self.watch = None


# ---------- sessions from Telegram ----------

class Driven:
    """A session Pult drives through the Agent SDK: new, continued or a copy (fork)."""

    def __init__(self, d, sid, path, resume=None, fork=False, model=None, effort=None):
        self.d = d
        self.sid = sid
        self.path = path
        self.resume = resume
        self.fork = fork
        self.want_model = model       # the owner's choice for this session (None — Pult's default, else Claude Code's settings)
        self.want_effort = effort
        self.q = asyncio.Queue()
        self.client = None
        self.asking = False       # the query is sent, no result in the SDK stream yet
        # the loop is over (idle, the process gone) and the process is on its way out: a message now goes by resume —
        # put into the queue, nobody would read it (✕ "didn't reach Claude"; review 2026-10-27, Я6)
        self.closing = False
        self.result = asyncio.Event()
        self.bg = set()           # the process's background tasks: while they run, the process is not closed
        self.model = None         # the main model, from system/init: picks the entry in the result's modelUsage
        self.queued = None        # since when a message waits for a place among the MAX_RUNNING turns
        self.waiting = None       # that message's words, for the app and the topic
        self.jump = asyncio.Event()       # "Start now": this turn goes over the limit, once
        self.dropped = asyncio.Event()    # Stop while it waits: the message goes
        self.queue_msg = None     # the topic's "⏳ in the queue" message, removed once the turn starts
        self.own_system = ""      # one's own model's instructions from its Modelfile (prepare), after the line on who it is
        self.cc_version = None    # the Claude Code version the process runs (its answer to initialize), for the menus (Q173)
        self.task = asyncio.create_task(self.run())

    @property
    def busy(self):
        """A turn is running — our own query, or one Claude Code started itself when a background task finished —
        or a message waits in the queue for one."""
        return self.running or self.queued is not None

    @property
    def running(self):
        lv = self.d.live.get(self.sid)
        return self.asking or bool(lv and lv.turn)

    limit = MAX_RUNNING           # turns of this kind at once (Codex's tasks have their own, CODEX_RUNNING)

    @property
    def sem(self):
        return self.d.run_sem

    async def slot(self, text, origin):
        """A place among the MAX_RUNNING turns from Telegram and the app → True (taken: give it back), False (over the
        limit: "Start now"), None (Stop while it waited: the message is dropped). While it waits the session is "in
        the queue" — in the app, and in the topic when the message came from Telegram. A queue nobody could see made
        a 4th question look dead: it waited 4 minutes, the owner sent it again, it ran twice (2026-10-23)."""
        sem = self.sem
        if not sem.locked():
            await sem.acquire()
            return True
        self.queued, self.waiting = time.time(), R.short(R.prompt_text(text), 300)
        self.jump.clear()
        self.dropped.clear()
        log("Telegram session %s: in the queue, %d turns run" % (self.sid[:8], self.limit))
        await self.d.queue_shown(self, origin)
        take = asyncio.ensure_future(sem.acquire())
        jump, drop = asyncio.ensure_future(self.jump.wait()), asyncio.ensure_future(self.dropped.wait())
        cancelled = False
        try:
            await asyncio.wait({take, jump, drop}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            cancelled = True                   # the session went (opened on the computer) as the place came
            raise
        finally:
            jump.cancel()
            drop.cancel()
            if not take.done():
                take.cancel()
            await asyncio.gather(take, jump, drop, return_exceptions=True)
            got = take.done() and not take.cancelled() and take.exception() is None
            waited = time.time() - self.queued
            self.queued = self.waiting = None
            if got and (self.dropped.is_set() or cancelled):
                sem.release()                  # a place taken in that very moment goes back: else it's lost till a restart
            await self.d.queue_gone(self)
        how = "dropped" if self.dropped.is_set() else "a place came" if got else "started over the limit"
        log("Telegram session %s: out of the queue after %d s — %s" % (self.sid[:8], waited, how))
        return None if self.dropped.is_set() else got

    async def say(self, text, origin):
        """A message for this session. During our query's turn it goes straight to Claude Code, which reads it at the
        turn's next step, as in a VS Code tab (a queued_command, absorbed_mid_turn — tests/probe_midturn.py, 2.1.300);
        held here until the result, "stop, wrong project" reached Claude only after a 10-minute turn (2026-10-21).
        A turn that ends before its next step runs the message as a turn of its own — Claude Code does that itself.
        The same during a turn Claude Code started by itself (a background task ended): queued, the message went as a
        query of the loop, and that other turn's result passed for its answer (review 2026-10-27, Я5)."""
        if self.client and (self.asking or getattr(self.d.live.get(self.sid), "turn", None) is not None):   # self.running
            try:
                await self.client.query(text)
                if origin:
                    self.d.expect[self.sid] = origin  # the turn's result answers the latest message
                return
            except Exception as e:                    # the process is going away: the loop will see it
                log("Telegram session %s: a message mid-turn: %r" % (self.sid[:8], e))
        self.q.put_nowait((text, origin))

    async def stop(self):
        """Stop means stop: messages still waiting here are dropped, so the interrupt doesn't start the next turn
        (2026-10-21: each tap on Stop let one more waiting "stop, wrong project" start a turn). → how many dropped."""
        items = []
        while not self.q.empty():
            items.append(self.q.get_nowait())
        if None in items:
            self.q.put_nowait(None)              # the process has ended: the loop still has to see that
        dropped = len([x for x in items if x is not None])
        for x in items:
            if x is not None:
                self.d.out_set(self.sid, "gone", x[0])
        lv = self.d.live.get(self.sid)
        if self.queued is not None:              # the message waiting for a place goes too
            self.dropped.set()
            dropped += 1
            if not (lv and lv.turn):
                return dropped                   # no turn runs: nothing to interrupt
        if self.client:
            await self.interrupt()
        return dropped

    async def interrupt(self):
        await self.client.interrupt()

    async def _wait_hook(self, tool, inp, ctx):
        # The decision arrives via the PermissionRequest hook (buttons in Telegram) and cancels this call.
        from claude_agent_sdk import PermissionResultDeny
        await asyncio.sleep(ASK_TIMEOUT)
        return PermissionResultDeny(message="No answer from Telegram within %d h" % (ASK_TIMEOUT // 3600))

    def vendor_model(self, p):
        """The model a session on vendor profile p runs on: the owner's pick for it, else the profile's main one."""
        own = getattr(self, "want_model", None)
        return own if own and own not in ("fable", "opus", "sonnet", "haiku") else p["models"][0]

    async def prepare(self):
        """Before the process starts, one's own model's instructions of its own — its Modelfile's SYSTEM: Ollama leaves
        them out of a request that brings a system prompt, and Claude Code always brings one (an uncensored model refused
        inside Pult, not outside it — 2026-11-08, pult_vendors); options() puts them after the line on who it is."""
        if self.d.store.vendor_of(self.sid) != V.LOCAL:
            return
        p = self.d.vendor_profiles().get(V.LOCAL)
        if not p or not p.get("models"):
            return
        model = self.vendor_model(p)
        self.own_system = await V.model_system(p["url"], model)
        if self.own_system:
            n = len(self.own_system)
            log("vendor local: %s has instructions of its own — %d chars, passed on%s"
                % (model, n, " cut to %d" % V.OWN_SYSTEM_MAX if n > V.OWN_SYSTEM_MAX else ""))

    def options(self):
        from claude_agent_sdk import ClaudeAgentOptions
        hooks = injected_hooks()
        # system_prompt — Claude Code's standard one: without it the SDK starts the session with an empty system
        # prompt, and Claude behaves differently than in the VS Code tab (seen 2026-10-15)
        kw = dict(cwd=self.path, system_prompt={"type": "preset", "preset": "claude_code"},
                  permission_mode=PERMISSION_MODE, can_use_tool=self._wait_hook,
                  setting_sources=["user", "project", "local"], settings=json.dumps({"hooks": hooks}),
                  # entrypoint: the SDK sets sdk-py, and VS Code hides sdk-* sessions from its list (a filter
                  # in extension 2.1.300). Without a terminal, Claude Code itself turns cli into sdk-cli;
                  # claude-vscode is kept: the session shows up in the Claude tab and can be continued on the Mac
                  env={"PULT_DRIVEN": "1", "PULT_SOCK": SOCK, "CLAUDE_CODE_ENTRYPOINT": "claude-vscode"},
                  max_buffer_size=SDK_LINE_MAX, stderr=lambda s: None)
        model, effort = self.d.wanted(getattr(self, "want_model", None), getattr(self, "want_effort", None))
        vid = self.d.store.vendor_of(self.sid)
        cli = None if vid else self.d.app_cli()
        if cli:
            # stage A2: Claude's own sessions start on the newest Claude Code VS Code has downloaded that passed Pult's
            # check of a session from the app here, from Pult's own copy — not the SDK's own, which only a release of Pult
            # moves. Other vendors' and one's own model stay on the SDK's: their isolation and their five tools are
            # probed on it, and 2.1.318 gives one's own model a sixth tool of its own (DeferredToolPlaceholder, e2e_live
            # 2026-11-07) — off since SDK 0.2.189 with tool search (pult_vendors.session_env)
            kw["cli_path"] = str(cli)
        if vid:
            # another vendor's model (stage M, step 2): its profile in the environment, the owner's key in both of
            # Claude Code's places; never without the key — the subscription's own token would go there (pult_vendors)
            p, key = self.d.vendor_profiles().get(vid), self.d.vendor_key(vid)
            if not p or not key or self.d.vendor_stop(self.sid):
                raise RuntimeError("%s: no key, or the project no longer goes to other vendors" % vid)
            model = self.vendor_model(p)
            kw["env"] = dict(kw["env"], **V.session_env(p, key, model))
            effort = None                        # the vendor's own advice sets it (CLAUDE_CODE_EFFORT_LEVEL)
            if p.get("local"):
                # one's own model: the five core tools (probe_local: all 25 — slow, sloppy on a 12B one), or all of them
                # when its settings say so and its context takes them (stage M, step 6.5)
                tools = V.local_tools((p.get("ctxs") or {}).get(model), (self.d.local_tunes().get(model) or {}).get("tools"))
                if tools is not None:
                    kw["tools"] = tools
            elif p.get("tools"):
                kw["tools"] = list(p["tools"])
            # isolation (stage M, step 7.1): its own Claude Code home — not the owner's CLAUDE.md, memory and settings, and
            # its transcript out of ~/.claude — unless it began before (a continuation is found only where it began);
            # none of Claude Code's own requests elsewhere; a line on who it is after Claude Code's text about Claude
            home = self.d.vendor_home(vid, self.path, self.resume)
            kw["env"] = dict(kw["env"], **V.QUIET, **({"CLAUDE_CONFIG_DIR": str(home)} if home else {}))
            # never the owner's CLAUDE.md: Claude Code reads one in every folder above the project, and from ~ took
            # ~/.claude/CLAUDE.md for a project's (tests/probe_home.py, 2026-11-08) — in its own home and the owner's alike
            kw["settings"] = json.dumps({"hooks": hooks, "claudeMdExcludes": V.md_excludes(self.d.D.CLAUDE_PROJECTS.parent)})
            kw["system_prompt"] = dict(kw["system_prompt"], append=V.identity(vid, model, self.own_system))
        if model:
            kw["model"] = model
        if effort:
            kw["effort"] = effort
        if self.resume:
            kw["resume"] = self.resume
        if self.fork:
            kw["fork_session"] = True
        if not self.resume or self.fork:
            kw["session_id"] = self.sid
        return ClaudeAgentOptions(**kw)

    async def read(self, c):
        """The whole SDK stream, not just up to our query's result: when a background task finishes, Claude Code
        starts a turn by itself, and its result would otherwise go to the next query (probe 2026-10-16, 2.1.301)."""
        from claude_agent_sdk import ResultMessage, SystemMessage
        try:
            async for m in c.receive_messages():
                if isinstance(m, ResultMessage):
                    if m.is_error:
                        # the result's words may be the task's: a topic that gets only "done" hears the kind (7.2)
                        full = self.d.topic_full(self.d.session_pkey(self.sid))
                        await self.d.notice(self.sid, self.d.t("err.turn", err=R.esc(R.short(m.result or m.subtype, 600)
                                                                                     if full else m.subtype or "error")),
                                            self.d.expect.get(self.sid))
                    ctx = ctx_from_usage(m.model_usage, self.model)
                    if ctx:
                        self.d.set_ctx(self.sid, *ctx, model=self.model)
                    self.d.result_seen(self.sid)
                    self.result.set()
                elif isinstance(m, SystemMessage) and m.subtype == "init":
                    self.model = m.data.get("model") or self.model
                elif isinstance(m, SystemMessage) and m.subtype == "background_tasks_changed":
                    # a watch on a page Claude published is no work: it ends only with the process (R.bg_watch)
                    self.bg = {t.get("task_id") for t in m.data.get("tasks") or []
                               if isinstance(t, dict) and not R.bg_watch(t)}
                    # the session's list of what runs in the background (from its last Stop) loses an ended task at
                    # once: the hooks hear of its end only at the turn's next step (tests/probe_bgmid.py, 2.1.300)
                    lv = self.d.live.get(self.sid)
                    if lv and any(b.get("id") not in self.bg for b in lv.bg):
                        lv.bg = [b for b in lv.bg if b.get("id") in self.bg]
                        self.d.changed(self.sid)
        finally:
            self.result.set()                    # the process has ended, so the query doesn't wait forever
            self.q.put_nowait(None)

    async def models_seen(self, c):
        """Claude's own session: the models its Claude Code names at start-up, kept for the model menus (Q173) — free,
        the answer to initialize is in already. Another vendor's session names the aliases its own way — not kept. Never
        in the session's way."""
        if self.d.store.vendor_of(self.sid):
            return
        try:
            info = await c.get_server_info() or {}
            self.cc_version = info.get("claude_code_version") or None
            self.d.cc_models_put(self.cc_version, info.get("models"))
        except Exception as e:
            log("Telegram session %s: its Claude Code's models not kept: %s" % (self.sid[:8], type(e).__name__))

    async def run(self):
        from claude_agent_sdk import ClaudeSDKClient
        try:
            await self.prepare()
            async with ClaudeSDKClient(options=self.options()) as c:
                self.client = c
                await self.models_seen(c)
                reader = asyncio.create_task(self.read(c))
                try:
                    while True:
                        try:
                            item = await asyncio.wait_for(self.q.get(), timeout=DRIVEN_IDLE)
                        except asyncio.TimeoutError:
                            if self.busy or self.bg:
                                continue         # a background task lives as long as the process
                            break
                        if item is None:
                            break
                        text, origin = item
                        took = await self.slot(text, origin)
                        if took is None:
                            self.d.out_set(self.sid, "gone", text)       # Stop while it waited for a place
                            continue
                        try:
                            self.result.clear()
                            self.d.expect[self.sid] = origin
                            try:
                                await c.query(text)
                                self.asking = True       # only now: a message sent sooner must not overtake this one
                                await self.result.wait()
                            finally:
                                self.asking = False
                                self.d.expect.pop(self.sid, None)
                        finally:
                            if took:
                                self.sem.release()
                        if self.q.empty():
                            await self.d.local_after_turn(self.sid)   # one's own model: its card freed, if it says so
                finally:
                    self.closing = True
                    reader.cancel()
                if reader.done() and not reader.cancelled():
                    if reader.exception():
                        raise reader.exception()
                    log("Telegram session %s: the Claude process exited by itself" % self.sid[:8])
        except Exception as e:
            log("Telegram session %s crashed: %r" % (self.sid[:8], e))
            await self.d.notice(self.sid, self.d.t("err.session", err=R.esc(R.short(repr(e), 600))))
        finally:
            self.closing = True
            self.client = None
            if self.d.driven.get(self.sid) is self:      # a message may have started a new one for the session meanwhile
                self.d.driven.pop(self.sid, None)
                self.d.out_gone_all(self.sid)
                # the process is gone; a turn still open after its last events is one it never finished (D5)
                asyncio.create_task(self.d.turn_lost_soon(self.sid, "process"))


# ---------- a task Codex does (stage M, step M4.1; Q121–Q123) ----------

CODEX_RUNNING = 2        # Codex's turns at once: its app-server takes ~200 MB (tests/probe_codex_doer.py), more with its MCP servers


class _Open:
    """The hook's connection a permission request watches for "answered on the computer": Codex has none — it waits."""

    async def read(self):
        await asyncio.Event().wait()


class CodexDriven(Driven):
    """A task Codex does — OpenAI's own agent through `codex app-server`, on the owner's ChatGPT plan, in the project's
    folder: a sandbox that writes only there, asking only to leave it (the owner, Q121). Its events go into the daemon
    the way a Claude Code session's hooks do — a turn's start, its steps, a permission, its end — so the cards, whose
    move, the topic, the clock, the tags and the turn's files work as they are. Pult's session id stays its own; Codex's
    thread and its history file are kept beside it ("codex.<sid>" in the store). A message in the middle of a turn
    goes into that turn (turn/steer), Stop interrupts it (turn/interrupt), a continuation resumes the thread — after
    Pult's restart too (probe 2026-10-31, Codex 0.148)."""

    limit = CODEX_RUNNING

    def __init__(self, d, sid, path, resume=None, fork=False, model=None, effort=None):
        self.server = None
        self.thread = None
        self.turn_id = None           # Codex's id of the turn that runs
        self.prompt_id = None         # the turn's id for the daemon: a message steered into it comes with the same one
        self.n = 0
        self.said = ""                # Codex's latest words in the turn: its outcome
        self.changes = {}             # a file change's item → its files, for the approval Codex asks for it
        super().__init__(d, sid, path, resume=resume, fork=fork, model=model, effort=effort)

    @property
    def sem(self):
        if getattr(self.d, "codex_sem", None) is None:
            self.d.codex_sem = asyncio.Semaphore(CODEX_RUNNING)
        return self.d.codex_sem

    def pkey(self):
        lv = self.d.live.get(self.sid)
        row = self.d.store.session(self.sid)
        return (lv and lv.pkey) or (row["pkey"] if row else None)

    async def hook(self, name, **ev):
        """An event of the task, as the daemon takes a Claude Code session's hook (pultd.on_hook): its project given,
        since Codex's history file lives in no project's folder. → the answer — a permission's decision."""
        ev.update(hook_event_name=name, session_id=self.sid, cwd=self.path, transcript_path="")
        return await self.d.on_hook({"event": ev, "driven": True, "pkey": self.pkey(),
                                     "pid": self.server.p.pid if self.server else None}, _Open(), None)

    async def answer(self, m):
        """Codex asks — to run a command outside its sandbox, to change files there: the same card as Claude's
        permission request, the owner's decision back as Codex's own ("acceptForSession" for "in this task"); a refusal
        with the owner's words goes into the turn as well. Anything else it asks is declined: in its default mode it
        has no questions of its own (it asks in words), and Pult offers no tools."""
        meth, prm = m.get("method"), m.get("params") if isinstance(m.get("params"), dict) else {}
        try:
            if meth in ("item/commandExecution/requestApproval", "execCommandApproval"):
                tool, inp = "Bash", {"command": CX.shell_of(prm.get("command")), "description": prm.get("reason") or ""}
            elif meth in ("item/fileChange/requestApproval", "applyPatchApproval"):
                files = self.changes.get(prm.get("itemId")) or []
                tool, inp = "Edit", {"file_path": files[0] if files else str(prm.get("grantRoot") or ""),
                                     "description": prm.get("reason") or ""}
            else:
                log("Codex task %s: declined its %s" % (self.sid[:8], meth))
                await self.server.send({"id": m["id"], "error": {"code": -32601, "message": "Pult doesn't answer " + str(meth)}})
                return
            res = await self.hook("PermissionRequest", tool_name=tool, tool_input=inp,
                                  permission_suggestions=[{"type": "codexSession"}])
            dec = (((res or {}).get("output") or {}).get("hookSpecificOutput") or {}).get("decision") or {}
            if dec.get("behavior") == "allow":
                said = "acceptForSession" if dec.get("updatedPermissions") else "accept"
            else:
                said = "decline"
            await self.server.send({"id": m["id"], "result": {"decision": said}})
            words = str(dec.get("message") or "")
            if said == "decline" and " replied " in words and self.turn_id:     # "Deny with a note": the owner's words
                await self.server.request("turn/steer", {"threadId": self.thread, "expectedTurnId": self.turn_id,
                                                         "input": [{"type": "text", "text": words}]})
        except (CX.CodexError, ConnectionError) as e:
            log("Codex task %s: its %s — %r" % (self.sid[:8], meth, e))

    async def read(self):
        """Codex's events → the daemon's: a step done (a command, a change of files), its words, how full its context
        is, the turn's end — finished, failed, or stopped (then without an outcome, as Claude's interrupted turn)."""
        s = self.server
        try:
            while True:
                m = await s.events.get()
                if m is None:
                    break
                meth = m.get("method")
                prm = m.get("params") if isinstance(m.get("params"), dict) else {}
                if prm.get("threadId") not in (None, self.thread):
                    continue
                it = prm.get("item") if isinstance(prm.get("item"), dict) else {}
                if meth == "item/started" and it.get("type") == "fileChange":
                    self.changes[it.get("id")] = [c.get("path") for c in it.get("changes") or []
                                                  if isinstance(c, dict) and c.get("path")]
                elif meth == "item/completed" and it.get("type") == "agentMessage" and (it.get("text") or "").strip():
                    self.said = it["text"]
                    lv = self.d.live.get(self.sid)
                    if lv and lv.turn:
                        lv.turn.now = self.said
                        lv.turn.changed.set()
                    self.d.changed(self.sid)
                elif meth == "item/completed" and it.get("type") == "commandExecution":
                    await self.hook("PostToolUse", tool_name="Bash", tool_input={"command": CX.shell_of(it.get("command"))})
                elif meth == "item/completed" and it.get("type") == "fileChange":
                    files = [c.get("path") for c in it.get("changes") or [] if isinstance(c, dict) and c.get("path")]
                    await self.hook("PostToolUse", tool_name="Edit", tool_input={"file_path": files[0] if files else ""})
                elif meth == "thread/tokenUsage/updated":
                    window = (prm.get("tokenUsage") or {}).get("modelContextWindow")
                    if window:
                        keep = self.d.store.get("codex." + self.sid) or {}
                        self.d.set_ctx(self.sid, int(window), 0, model=keep.get("model"))
                elif meth == "turn/completed":
                    tr = prm.get("turn") if isinstance(prm.get("turn"), dict) else {}
                    status = tr.get("status")
                    if status == "failed":
                        await self.hook("StopFailure", error=CX.fail_of(tr.get("error")), last_assistant_message=self.said)
                    elif status == "interrupted":
                        self.d.result_seen(self.sid)
                    else:
                        await self.hook("Stop", last_assistant_message=self.said, background_tasks=[])
                    self.turn_id = None
                    self.result.set()
        finally:
            self.result.set()
            self.q.put_nowait(None)

    async def say(self, text, origin):
        """A message for this task: into the turn that runs (turn/steer — Codex reads it at its next step, probe
        2026-10-31), else the next turn."""
        if self.server and self.asking and self.turn_id:
            try:
                await self.server.request("turn/steer", {"threadId": self.thread, "expectedTurnId": self.turn_id,
                                                         "input": [{"type": "text", "text": text}]})
                if origin:
                    self.d.expect[self.sid] = origin
                await self.hook("UserPromptSubmit", prompt=text, prompt_id=self.prompt_id)    # the turn's: absorbed
                return
            except CX.CodexError as e:
                log("Codex task %s: a message mid-turn: %r" % (self.sid[:8], e))
        self.q.put_nowait((text, origin))

    async def interrupt(self):
        if self.server and self.turn_id:
            await self.server.request("turn/interrupt", {"threadId": self.thread, "turnId": self.turn_id})

    async def start(self):
        """Codex's app-server, signed in; the task's thread — a new one, or the one it had (resume). → its id."""
        info = await self.d.codex_state()
        if not info["ok"]:
            raise CX.CodexError(info["why"] or "missing", "Codex %s can't do tasks here" % (info["v"] or ""))
        env = {k: v for k, v in os.environ.items() if not k.startswith("PULT_")}
        # `pult send` from the task (pultctl): which session's topic, and this daemon's link and outbox — the folder its
        # sandbox may write into (CX.send_config) — not the default ones, which a stand doesn't use
        env.update(PULT_SESSION_ID=self.sid, PULT_HOME=str(self.d.D.HOME), PULT_SOCK=str(self.d.D.SOCK))
        s = self.server = await CX.AppServer.start(info["path"], self.path, env, on_request=self.answer)
        await s.request("initialize", {"clientInfo": {"name": "pult", "title": "Pult", "version": self.d.D.VERSION}})
        await s.send({"method": "initialized"})
        if not (await s.request("account/read", {})).get("account"):
            raise CX.CodexError("login", "Codex is not signed in to ChatGPT")
        keep = self.d.store.get("codex." + self.sid) or {}
        params = {"cwd": self.path, "sandbox": CX.SANDBOX, "approvalPolicy": CX.APPROVAL,
                  "config": CX.send_config(str(self.d.D.OUTBOX))}
        rules = [CX.RULES] if os.path.isfile(os.path.join(self.path, "CLAUDE.md")) else []
        params["developerInstructions"] = "\n\n".join(rules + [CX.SEND_RULE])
        if self.resume and keep.get("thread"):
            # History comes from the rollout file; returning it here can exceed the transport's line limit.
            r = await s.request("thread/resume", dict(params, threadId=keep["thread"], excludeTurns=True))
        else:
            if self.want_model:
                params["model"] = self.want_model
            r = await s.request("thread/start", params)
        th = r.get("thread") if isinstance(r.get("thread"), dict) else {}
        keep = {"thread": th.get("id") or keep.get("thread"), "path": th.get("path") or keep.get("path"),
                "model": r.get("model") or keep.get("model"), "effort": r.get("reasoningEffort") or keep.get("effort")}
        if not keep["thread"]:
            raise CX.CodexError("failed", "Codex gave no thread")
        self.d.store.put("codex." + self.sid, keep)
        lv = self.d.live.get(self.sid)
        if lv:
            lv.transcript = keep["path"] or lv.transcript
        self.thread = keep["thread"]
        log("Codex task %s: thread %s · %s" % (self.sid[:8], self.thread[:13], keep["model"]))
        return self.thread

    async def turn(self, text):
        """One turn: the daemon hears of it first (as Claude Code's UserPromptSubmit), then Codex gets it; the owner's
        choice of model and effort for this task goes with every turn."""
        self.n += 1
        self.prompt_id, self.said, self.changes = "cx-%s-%d" % (self.sid[:8], self.n), "", {}
        await self.hook("UserPromptSubmit", prompt=text, prompt_id=self.prompt_id)
        choice = self.d.choice.get(self.sid) or {}
        tp = {"threadId": self.thread, "input": [{"type": "text", "text": text}]}
        if choice.get("model"):
            tp["model"] = choice["model"]
        if choice.get("effort") and CX.EFFORT_RE.fullmatch(choice["effort"]):     # checked against its model (api_model)
            tp["effort"] = choice["effort"]
        r = await self.server.request("turn/start", tp)
        self.turn_id = (r.get("turn") or {}).get("id")

    async def run(self):
        reader = None
        try:
            await self.start()
            self.client = self                       # alive: Stop and the app reach it
            await self.hook("SessionStart", source="resume" if self.resume else "startup")
            reader = asyncio.create_task(self.read())
            while True:
                try:
                    item = await asyncio.wait_for(self.q.get(), timeout=DRIVEN_IDLE)
                except asyncio.TimeoutError:
                    if self.busy:
                        continue
                    break
                if item is None:
                    break
                text, origin = item
                took = await self.slot(text, origin)
                if took is None:
                    self.d.out_set(self.sid, "gone", text)
                    continue
                try:
                    self.result.clear()
                    self.d.expect[self.sid] = origin
                    try:
                        self.asking = True
                        await self.turn(text)
                        await self.result.wait()
                    finally:
                        self.asking = False
                        self.d.expect.pop(self.sid, None)
                finally:
                    if took:
                        self.sem.release()
        except Exception as e:
            log("Codex task %s crashed: %r" % (self.sid[:8], e))
            why = e.text if isinstance(e, CX.CodexError) else repr(e)
            await self.d.notice(self.sid, self.d.t("err.session", err=R.esc(R.short(why, 600))))
        finally:
            self.closing = True
            self.client = None
            if reader:
                reader.cancel()
            if self.server:
                try:
                    await self.server.close()
                except Exception as e:
                    log("Codex task %s: closing its app-server — %r" % (self.sid[:8], e))
            if self.d.driven.get(self.sid) is self:
                self.d.driven.pop(self.sid, None)
                self.d.out_gone_all(self.sid)
                # a turn still open here is one Codex never finished (its app-server died): said so before the
                # session's end closes it without a word (review 2026-11-11, D5)
                self.d.turn_lost(self.sid, "process")
            if self.thread:
                try:
                    await self.hook("SessionEnd")
                except Exception as e:
                    log("Codex task %s: its end — %r" % (self.sid[:8], e))
