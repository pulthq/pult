"""Pult's parts and its updates — what the Settings screen "Pult and its parts" shows and does, and what keeps Pult
current: an update installed from the app (stage U), the relay's server following this computer and the releases on
GitHub (U3), every part against what is installed (U2), the check of a Claude Code version VS Code has downloaded,
before a window reloads onto it (stage A), and the Claude Code sessions from the app start on — the newest one that
passed the check's app step, and what is out (stage A2); out of pultd.py unchanged (review 2026-10-27, 6.2).

Parts is a mixin, like pult_api's Api: the daemon is `class Pult(Api, Parts)`, these stay its methods, and each side
calls the other through self. This module never imports pultd — the daemon runs as __main__, and `import pultd` would
load a second copy of it; the daemon's own names, the ones it reads as well, come late through the daemon itself
(self.D, the module that defines Pult). What only the parts read lives here, and a test changes it here (EXT_DIRS, the
clock of release_look).
"""
import asyncio
import functools
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

import pult_hook
import pult_os
import pult_render as R
import pult_update as U

EXT_DIRS = pult_os.extension_dirs()
TAB_CHECK_EVERY = 600    # s; whether VS Code has downloaded a Claude Code version tab.json doesn't list (stage A)
TAB_RETRY = 3600         # s; a check that couldn't run (no login, a limit, the network) is tried again after this
TAB_CHECK_LIMIT = 420    # s for the check's process (it gives itself pult_tabcheck.TOTAL and cleans up)
CC_LATEST_EVERY = 6 * 3600   # s; what Claude Code version is out (stage A2) — npm, where Claude Code is released
NPM_LATEST = "https://registry.npmjs.org/@anthropic-ai/claude-code/latest"   # ~3.5 KB
ANNOUNCE_EVERY = 600     # s; the relay's server is reminded of the release this computer runs while it runs another (U3)
# the server's updater failed for a reason of the moment: it tries again on the next reminder, nobody is told
SRV_TRANSIENT = ("network", "incomplete", "pip", "no_mac_before", "git", "no_git", "no_mac_retry")
SRV_KEYS = ("state", "tag", "commit", "have", "from", "step", "why", "detail", "back", "back_ok", "ts")   # relay.STATUS_KEYS
# s that background tasks alone — no turn, no queue — hold "Install once they're free" before a word in General, the
# second after the first (Q185, as unanswered questions are called about again: REMIND_AT). A hung waiter held it
# for good and said nothing (2026-11-11)
BG_HOLD_AT = (30 * 60, 2 * 3600)
# the models each Claude Code version names (Q173): its menu's rows from the answer to initialize
CC_MODELS_KEEP = 6           # versions whose list is kept
CC_MODELS_FRESH = 24 * 3600  # s; a list read again after this — the server adds rows (Fable 5.2 came to older versions so)
CC_MODELS_WAIT = 60          # s for one reading: Claude Code started, its answer read, closed
MODEL_FAMILIES = ("fable", "opus", "sonnet", "haiku")      # the menu's order — Pult's own since 0.9.17
# a row's value goes back to Claude Code as a session's model: only names pult_api.MODEL_RE lets through
MODEL_VALUE = re.compile(r"[A-Za-z0-9][\w.\-\[\]]{0,63}")


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)      # as pultd.log: the daemon's journal, the same form


def srv_status(upd):
    """The server updater's report as the relay passes it, in the shapes it has (relay.updater_status): its known fields,
    strings cut short, flags and the time; anything else — None. The relay is a server Pult doesn't control."""
    if not isinstance(upd, dict):
        return None
    out = {}
    own = upd.get("self")                 # the updater's own files (0.18.6) — without them, an older updater
    if isinstance(own, dict):
        out["self"] = {k: v for k, v in list(own.items())[:12] if isinstance(k, str) and len(k) <= 80
                       and (v is None or isinstance(v, str) and re.fullmatch(r"[0-9a-f]{40}", v))}
    for k in SRV_KEYS:
        v = upd.get(k)
        if isinstance(v, bool) and k in ("back", "back_ok"):
            out[k] = v
        elif k == "ts" and isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k] = v
        elif isinstance(v, str) and k not in ("back", "back_ok", "ts"):
            out[k] = v[:300]
    return out


def vnum(v):
    """"2.1.310" → (2, 1, 310), for sorting versions; anything else sorts first."""
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return ()


@functools.cache
def bundled_cli():
    """The Claude Code the Agent SDK carries — what sessions from the app start on without a copy of Pult's own."""
    try:
        from claude_agent_sdk._cli_version import __cli_version__
        return __cli_version__
    except Exception:
        return None


def model_rows(models):
    """Claude Code's list of models — "models" in its answer to initialize, the rows of its model menu: "value" (an
    alias or a model id), "resolvedModel" (the model the value stands for), "displayName" — → [[value, name, model]] in
    its order, or None when there is no such list. Its own "default" row stays out: Pult has a Default of its own."""
    if not isinstance(models, list):
        return None
    out = []
    for m in models[:60]:
        if not isinstance(m, dict):
            continue
        v, n, r = m.get("value"), m.get("displayName"), m.get("resolvedModel")
        if not isinstance(v, str) or v == "default" or not MODEL_VALUE.fullmatch(v) or not isinstance(n, str) or not n.strip():
            continue
        out.append([v, n.strip()[:40], r if isinstance(r, str) and MODEL_VALUE.fullmatch(r) else None])
    return out or None


def model_family(row):
    """"fable", "opus", "sonnet", "haiku" — or None — of a row, by the model it stands for, else by its value."""
    for s in (row[2], row[0]):
        m = re.match(r"(?:claude-)?([a-z]+)", (s or "").lower())
        if m and m.group(1) in MODEL_FAMILIES:
            return m.group(1)
    return None


def model_version(row):
    """(major, minor) of the model a row stands for: claude-opus-4-8 → (4, 8), claude-fable-5 → (5, 0), the date of
    claude-haiku-4-5-20251001 aside; (-1, -1) — not known (an alias Claude Code didn't resolve)."""
    s = row[2] or (row[0] if row[0].startswith("claude-") else "")
    nums = [int(x) for x in re.findall(r"-(\d{1,2})(?=-|$)", s)]
    return (nums + [0])[:2] if nums else [-1, -1]


def menu_of(rows):
    """The model menu from Claude Code's rows (Q173): "main" — the newest model of each family, in Pult's order, an
    alias before a model id that stands for the same model (it keeps following Claude Code); "more" — the others, by
    family and newest first, none twice. Up to 2.1.319 that puts the row claude-fable-5-2 the server added on top and
    "fable", still Fable 5.1 there, below; in 2.1.322 "fable" itself is Fable 5.2 (tests/probe_models.py)."""
    main = {}
    for r in rows:
        f = model_family(r)
        if f and (f not in main or (model_version(r), not r[0].startswith("claude-"))
                  > (model_version(main[f]), not main[f][0].startswith("claude-"))):
            main[f] = r
    top = [main[f] for f in MODEL_FAMILIES if f in main]
    taken = {r[2] or r[0] for r in top}
    more, seen = [], set()
    for r in rows:
        k = r[2] or r[0]
        if r in top or k in taken or k in seen:
            continue
        seen.add(k)
        more.append(r)
    order = {f: i for i, f in enumerate(MODEL_FAMILIES)}
    more.sort(key=lambda r: (order.get(model_family(r), len(order)), [-x for x in model_version(r)]))
    return {"main": top, "more": more}


def npm_latest(proxy=None, url=NPM_LATEST):
    """The newest Claude Code out — the version npm's "latest" names (stage A2); None when npm can't be asked. Through
    Pult's proxy when it has one, as Telegram goes, else directly."""
    for p in ([proxy] if proxy else []) + [None]:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({"https": p} if p else {}))
        try:
            with opener.open(url, timeout=15) as r:
                v = json.loads(r.read(256 * 1024)).get("version")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(v, str) and re.fullmatch(r"\d+(\.\d+){1,3}", v):
            return v
    return None


class Parts:
    """Parts and updates — a mixin of pultd.Pult: self is the daemon, self.D its module."""

    _bg_hold = None     # "Install once they're free" held by background tasks alone: {since, told, ids} (bg_hold_tick)

    # ----- updating Pult from its folder (stage U) -----

    @property
    def upd_wait(self):
        """The owner asked to install once Pult's sessions are free: since when. Kept in the store — in memory a restart
        for another reason forgot the request, and the app dropped it without a word (review 2026-10-27, У11)."""
        return self.store.get("upd_wait")

    @upd_wait.setter
    def upd_wait(self, ts):
        self.store.put("upd_wait", ts)

    def note_health(self, **kw):
        """health.json: this daemon is up, and whether it has reached Telegram and the app's server. The installer
        counts an update in only once the new daemon has said so (pult_update.Installer.healthy)."""
        self.health.update(kw)
        try:
            U.write(U.HEALTH, dict(self.health, pid=os.getpid(), version=self.D.VERSION, started=self.t_start))
        except OSError as e:
            log("health.json:", e)

    async def update_check(self, age=60):
        """What the source folder has (pult_update.check), at most `age` s old: it takes a few short git commands, and
        the app asks again on every change it hears of."""
        t, v = self._upd
        if v is None or time.monotonic() - t >= age:
            v = await asyncio.to_thread(U.check)
            self._upd = (time.monotonic(), v)
        return v

    async def update_view(self, age=60):
        """The app's "Pult" block. state: ok — nothing newer; ready — a commit to install; busy — one, but a restart
        would cut Pult's own sessions off (busy_report); wait — the owner asked to install once they are free; run —
        installing; fail — this commit didn't come up (the old version is back); na — no way here (no git source,
        Windows). The history goes with every state."""
        hist = [{k: h.get(k) for k in ("ts", "from", "to", "how", "ok", "why")} for h in U.history()[:10]]
        v = {"have": self.D.VERSION, "hist": hist, "state": "ok"}
        run = U.running()
        if run:
            return dict(v, state="run", next=run.get("to"), step=run.get("step"))
        if pult_os.KIND == "windows":
            return dict(v, state="na", why="windows")          # not yet (Q53): install.ps1
        c = await self.update_check(age)
        if not c.get("repo"):
            return dict(v, state="na", why="norepo")
        home = str(Path.home())
        v.update(dir="~" + c["repo"][len(home):] if c["repo"].startswith(home + os.sep) else c["repo"], commit=c.get("short"))
        if not c.get("ready"):
            return v
        v.update(next=c["version"], news=c["news"])
        if c.get("tag") and self.srv and "want" in self.srv["can"]:
            v["srv"] = True                     # stage U3: the app's server takes the same release after this computer
        if c.get("failed"):
            st = U.read(U.STATUS, {}) or {}
            return dict(v, state="fail", why=st.get("why"), detail=st.get("detail"), back=bool(st.get("back")),
                        back_ok=st.get("back_ok", True))
        # each with what it is and since when, its background tasks by name — a row the app can open (the task, or the
        # sheet of what runs in the background with Stop)
        busy = [{k: b.get(k) for k in ("sid", "project", "title", "turn", "n", "since", "bgs")} for b in self.busy_report()]
        return dict(v, busy=busy, state="wait" if self.upd_wait else "busy" if busy else "ready")

    async def update_row(self):
        """Home's line about an update — only while there is something to do or to know."""
        try:
            v = await self.update_view()
        except Exception as e:
            log("update:", repr(e))
            return None
        broken = await self.broken()
        srv = (self.srv or {}).get("upd") or {}
        if srv.get("state") == "run" and v["state"] in ("ok", "na"):
            return {"state": "srv_run", "have": v["have"], "next": srv.get("tag")}     # stage U3: the server follows
        if v["state"] in ("ok", "na") and not broken:
            return None
        row = {"state": v["state"], "have": v["have"], "next": v.get("next"), "back": v.get("back"),
               "left": len(v.get("busy") or [])}
        if broken:
            row["broken"] = broken              # stage U2: Home says what doesn't work, not only what to install
        return row

    def emit_update(self):
        if self.web:
            self.web.emit("update")

    async def api_update(self):
        return await self.update_view(10)

    async def api_update_go(self):
        """"Install": only what the view says is ready, from the folder install.sh wrote down — the phone sends the
        tap and nothing else (no arguments: an extra one fails the call)."""
        v = await self.update_view(0)
        if v["state"] != "ready":
            raise ValueError(self.t("upd.cant.busy" if v["state"] in ("busy", "wait") else "upd.cant"))
        await self.update_start("app")
        return await self.update_view()

    async def api_update_wait(self):
        """"Install once they're free": update_tick starts it when no session of Pult's own runs."""
        v = await self.update_view(0)
        if v["state"] not in ("busy", "ready", "wait"):
            raise ValueError(self.t("upd.cant"))
        if not self.upd_wait:
            self.upd_wait = time.time()
            log("update: %s goes in once Pult's sessions are free" % v.get("next"))
        self.emit_update()
        return await self.update_view()

    async def api_update_cancel(self):
        if self.upd_wait:
            log("update: no longer waiting")
        self.upd_wait = None
        self.emit_update()
        return await self.update_view()

    async def update_start(self, how):
        """The installer, outside this service (pult_update.spawn): it stops this daemon, so "installing" is written
        first — the next daemon and the app read it from update.json."""
        c = await self.update_check()
        self.upd_wait = None
        U.write(U.STATUS, {"state": "run", "step": "start", "commit": c["head"], "from": self.D.VERSION, "to": c["version"],
                           "how": how, "ts": time.time(), "pid": None})
        log("update: installing %s (%s) — %s" % (c["version"], c["short"], how))
        ok = await asyncio.to_thread(U.spawn, c["head"], how, sys.executable)
        if not ok:
            U.write(U.STATUS, {"state": "fail", "why": "spawn", "commit": c["head"], "from": self.D.VERSION, "to": c["version"],
                               "back": False, "reported": True, "ts": time.time()})
            self._upd = (0.0, None)
            raise ValueError(self.t("upd.cant.spawn"))
        if self.web:                    # on any screen of the app: "installing", not "the computer is offline" (П8)
            self.web.emit("update", state="run")

    async def update_watch(self):
        """Every 5 s (stage U): install once Pult's sessions are free, when the owner asked to; say once, in General,
        that an update didn't come up."""
        while True:
            await asyncio.sleep(5)
            try:
                await self.update_tick()
            except Exception as e:
                log("update:", repr(e))

    async def update_tick(self):
        st = U.read(U.STATUS, {}) or {}
        if st.get("state") == "fail" and st.get("reported") is False:
            st["reported"] = True
            U.write(U.STATUS, st)
            why = self.t("upd.why." + str(st.get("why")))
            if why.startswith("upd.why."):
                why = str(st.get("why"))
            await self.send(None, self.t("upd.failed" if st.get("back") else "upd.failed.kept", to=R.esc(str(st.get("to"))),
                                         back=R.esc(self.D.VERSION), why=R.esc(why)), notify=True, prio=1)
            self._upd = (0.0, None)
            self.emit_update()
        if self.upd_wait:
            v = await self.update_view()
            if v["state"] == "wait" and not v.get("busy"):
                await self.update_start("app_wait")
            elif v["state"] not in ("wait", "run"):
                self.upd_wait = None             # nothing to install any more (installed from the terminal, say)
                self.emit_update()
            else:
                await self.bg_hold_tick(v)
        else:
            self._bg_hold = None

    async def bg_hold_tick(self, v, now=None):
        """"Install once they're free" held by background tasks alone — no turn running, nothing queued: at each of
        BG_HOLD_AT a word in General, what holds it, by name and since when, with "Stop them and install" and "Keep
        waiting" (Q185). A turn is work and is waited for quietly; a hung waiter would hold the install for good."""
        now = now or time.time()
        rows = v.get("busy") or []
        held = [r for r in rows if not r.get("turn") and r.get("bgs")]
        if v.get("state") != "wait" or not rows or len(held) != len(rows):
            self._bg_hold = None
            return
        h = self._bg_hold = self._bg_hold or {"since": now, "told": 0, "ids": []}
        due = sum(1 for s in BG_HOLD_AT if now - h["since"] >= s)
        if due <= h["told"]:
            return
        h["told"] = due
        tasks = [(r, b) for r in held for b in r["bgs"]]
        h["ids"] = [(r["sid"], b["id"]) for r, b in tasks if b.get("stop")]
        dur = lambda ts: R.human_dur(now - ts) if ts else "?"
        where = lambda r: R.esc(r.get("project") or r.get("title") or "")
        if len(tasks) == 1:
            r, b = tasks[0]
            text = self.t("upd.bghold.one", v=R.esc(str(v.get("next"))), wait=dur(self.upd_wait or h["since"]), project=where(r),
                          what=R.esc(b.get("what") or ""), dur=dur(b.get("since")))
        else:
            text = self.t("upd.bghold.many", v=R.esc(str(v.get("next"))), wait=dur(self.upd_wait or h["since"]), list=", ".join(
                self.t("upd.bghold.item", what=R.esc(b.get("what") or ""), project=where(r), dur=dur(b.get("since")))
                for r, b in tasks[:5]))
        keep = {"text": self.t("btn.bghold.keep"), "callback_data": "u:keep"}
        buttons = [[{"text": self.t("btn.bghold.stop"), "callback_data": "u:stop"}, keep]] if h["ids"] else [[keep]]
        await self.send(None, text, notify=True, prio=1, buttons=buttons)
        log("update: %s waits on background tasks alone for %d min (%d of them) — told in General"
            % (v.get("next"), (now - h["since"]) // 60, len(tasks)))

    async def on_bg_hold(self, data, cm):
        """A button under that word: "u:stop" — each task it named that still runs is stopped (stop_task, as the app's
        Stop) and the install goes with the next look (update_tick), or after a turn begun meanwhile; "u:keep" — only
        marked, the next word comes at BG_HOLD_AT. → the note Telegram shows."""
        if not self.upd_wait:
            self.mark_choice(cm, data, self.t("mark.bghold.none"))
            return self.t("note.bghold.none")
        if data == "u:keep":
            self.mark_choice(cm, data)
            return self.t("note.bghold.keep")
        ids, stopped = (self._bg_hold or {}).get("ids") or [], 0
        for sid, tid in ids:
            if not self.bg_stoppable(sid, tid):
                continue                          # ended by itself meanwhile, or its session closed
            try:
                await self.driven[sid].client.stop_task(tid)
                stopped += 1
                log("update: stopped the background task %s of %s — the button in General" % (tid, sid[:8]))
            except Exception as e:
                log("update: the background task %s of %s not stopped: %r" % (tid, sid[:8], e))
        for sid, tid in ids:
            await self.bg_gone(sid, tid)
        v = await self.update_view(0)
        turn = next((r for r in v.get("busy") or [] if r.get("turn")), None)
        self.mark_choice(cm, data, self.t("mark.bghold.stopped", n=stopped))
        if turn:
            return self.t("note.bghold.turn", n=stopped, project=turn.get("project") or turn.get("title") or "")
        return self.t("note.bghold.stopped", n=stopped)

    # ----- the relay's server follows this computer; releases from GitHub (stage U3) -----

    async def release_watch(self):
        """Every pult_update.CHECK_EVERY: a clone of Pult's GitHub repository looks there for a new release (one
        `git ls-remote`; a newer release is fetched into the clone, not installed — that is the owner's button), and
        the relay's server is reminded of the release this computer runs while it runs another."""
        await asyncio.sleep(20)
        while True:
            try:
                await self.release_look()
                await self.announce()
            except Exception as e:
                log("releases:", repr(e))
            await asyncio.sleep(U.CHECK_EVERY)

    async def release_look(self, force=False):
        """One look at GitHub — at most once a minute (Settings asks for one when it opens)."""
        # never looked yet: look now — the monotonic clock counts from the computer's boot, and in its first minute a
        # 0.0 for "never" read as a look a moment ago (it failed a test on a fresh CI machine, 2026-10-27)
        if not self.prefs()["gh"] or not force and self.gh["t"] is not None and time.monotonic() - self.gh["t"] < 60:
            return
        self.gh["t"] = time.monotonic()
        src = (U.read(U.MANIFEST, {}) or {}).get("src")
        head = await asyncio.to_thread(U.git, src, "rev-parse", "HEAD") if src else None
        remote = await asyncio.to_thread(U.release_mode, src, head) if head else None
        if not remote:
            return
        ok, tag = await asyncio.to_thread(U.discover, src, remote, U.installed_version(), self.env.get("PULT_PROXY") or None)
        if ok != self.gh["ok"]:
            log("releases: GitHub %s" % ("answers" if ok else "doesn't answer"))
        self.gh.update(at=time.time(), ok=ok)
        if tag and tag != self.gh.get("tag"):
            self.gh["tag"] = tag
            log("releases: %s is out — fetched into %s, ready to install" % (tag, src))
            self._upd = (0.0, None)
            self.emit_update()

    async def relay_said(self, msg):
        """The relay's word (stage U3): on connecting — whether its server has the updater and the updater's last
        report; later — each new report. A server that can follow hears the release this computer runs — on a task of
        its own: the relay's messages wait for nothing here, and finding the release may ask GitHub (the developer's
        own folder) — awaited, it held the app's requests up to half a minute (tools/update_live.py, 2026-10-27)."""
        if "can" in msg:
            can = msg.get("can")
            self.srv = {"can": [c for c in can if isinstance(c, str)] if isinstance(can, list) else [], "upd": None}
            self.told = (None, 0.0)
        if self.srv is None:
            return
        if "upd" in msg:
            upd = srv_status(msg.get("upd"))
            self.srv["upd"] = upd
            await self.srv_report(upd)
        if self.announcing is None or self.announcing.done():
            self.announcing = asyncio.ensure_future(self.announce(force="can" in msg))
        self._parts = (0.0, None, None)
        self.emit_update()

    async def announce(self, force=False):
        """The relay's server, when it has the updater, hears which release this computer runs — and takes the same
        one from GitHub. On connecting; then every ANNOUNCE_EVERY while it runs another and may still take it."""
        srv = self.srv
        if not self.web or not srv or "want" not in srv["can"]:
            return
        tag, commit = await self.release_for_server() or (None, None)
        upd = srv.get("upd") or {}
        if not tag or upd.get("have") == tag or upd.get("tag") == tag and (
                upd.get("state") == "refused" or upd.get("state") == "fail" and upd.get("why") not in SRV_TRANSIENT):
            return
        last, at = self.told
        if not force and last == (tag, commit) and time.monotonic() - at < ANNOUNCE_EVERY:
            return
        self.told = ((tag, commit), time.monotonic())
        await self.web.send({"t": "want", "tag": tag, "commit": commit})
        log("app server: told it this computer runs %s" % tag)

    async def release_for_server(self):
        """What the server's updater is told to take (pult_update.release_for_server) → (tag, commit), or None; kept
        ANNOUNCE_EVERY for this folder, commit and version — the developer's own folder asks GitHub for it."""
        m = U.read(U.MANIFEST, {}) or {}
        src, commit = m.get("src"), m.get("commit")
        if not src or not commit:
            return None
        key = (src, commit, self.D.VERSION)
        t, k, v = self.srv_rel
        if k != key or time.monotonic() - t >= ANNOUNCE_EVERY:
            v = await asyncio.to_thread(U.release_for_server, src, commit, self.D.VERSION, self.env.get("PULT_PROXY") or None)
            self.srv_rel = (time.monotonic(), key, v)
        return v

    async def api_srv_retry(self):
        """"Try again on the server" (Settings → Pult and its parts): a release the server's updater didn't take and
        won't try by itself (stage U3). The relay passes the word on with its own clock, and the updater tries it anew."""
        srv = self.srv
        tag, commit = await self.release_for_server() or (None, None)
        if not self.web or not srv or "want" not in srv["can"] or not tag:
            raise ValueError(self.t("srv.retry.no"))
        self.told = ((tag, commit), time.monotonic())
        await self.web.send({"t": "want", "tag": tag, "commit": commit, "retry": True})
        log("app server: asked it to try %s again" % tag)
        return {"ok": True, "v": tag}

    async def srv_report(self, upd):
        """Each report of the server's updater, once (the relay repeats the last one on every connection): a release
        it didn't take is told in Telegram; once it runs a release, the file check expects that release's files."""
        if not upd:
            return
        if U.vtag(upd.get("have") or ""):
            await asyncio.to_thread(self.expect_release, upd["have"])
        ts = upd.get("ts") if isinstance(upd.get("ts"), (int, float)) else 0
        if upd.get("state") not in ("fail", "done") or ts <= (self.store.get("srv_report_ts") or 0):
            return
        self.store.put("srv_report_ts", ts)              # the server's own clock: its reports only go forward
        if upd["state"] == "done":
            log("app server: took %s" % upd.get("tag"))
            return
        why = upd.get("why")
        log("app server: didn't take %s — %s %s" % (upd.get("tag"), why, upd.get("detail") or ""))
        if why in SRV_TRANSIENT:
            return
        words = self.t("srv.why.%s" % why)
        if words.startswith("srv.why."):
            words = str(why)
        await self.send(None, self.t("srv.failed" if upd.get("back_ok") else "srv.failed.dead", to=R.esc(str(upd.get("tag"))),
                                     back=R.esc(str(upd.get("have"))), why=R.esc(words)), notify=True, prio=1)

    def expect_release(self, tag):
        """The file check expects what release `tag` hands the phone, from this computer's own copy of it
        (pult_update.manifest_at); a difference closes the app, as after a deploy — or, with PULT_GUARD=warn in the
        settings (a CDN in front of the server changes files), only warns (Q85). A deploy script's record (a
        developer's own server) gives way only to a release that holds what was deployed: the server moved to releases
        (Q83, Q90); something deployed after the release keeps its record."""
        wanted = "warn" if (self.env.get("PULT_GUARD") or "").strip().lower() == "warn" else "release"
        try:
            cur = json.loads(self.D.WEB_MANIFEST.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cur = None
        if cur and cur.get("mode") == wanted and cur.get("tag") == tag:
            return
        src = (U.read(U.MANIFEST, {}) or {}).get("src")
        commit = U.git(src, "rev-parse", "-q", "--verify", "refs/tags/%s^{commit}" % tag) if src else None
        if cur and cur.get("mode") not in ("warn", "release"):
            done = cur.get("commit")
            if not (commit and done and U.git(src, "merge-base", "--is-ancestor", done, commit) is not None):
                return
        man = U.manifest_at(src, commit) if commit else None
        if not man:
            return
        man.update(mode=wanted, tag=tag)
        tmp = self.D.WEB_MANIFEST.with_name(self.D.WEB_MANIFEST.name + ".tmp")
        tmp.write_text(json.dumps(man), encoding="utf-8")
        os.replace(tmp, self.D.WEB_MANIFEST)
        log("app files check: expects release %s (%s)" % (tag, "warns only: PULT_GUARD=warn" if wanted == "warn"
                                                          else "a difference closes the app"))

    # ----- every part of Pult against main (stage U2) -----

    def hooks_on(self):
        """The events Pult's hook is set for in Claude Code's settings."""
        hooks = []
        try:
            for ev, groups in (json.loads(self.D.SETTINGS.read_text(encoding="utf-8")).get("hooks") or {}).items():
                if any("pult_hook.py" in str(h.get("command", "")) for g in groups for h in g.get("hooks", [])):
                    hooks.append(ev)
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return sorted(hooks)

    @staticmethod
    @functools.cache
    def sdk_versions():
        """The Agent SDK the sessions from the app run on, and the Claude Code it carries — the same till a restart
        (reading the package's metadata takes ~0.4 s the first time: called in a thread)."""
        try:
            import importlib.metadata
            sdk = importlib.metadata.version("claude-agent-sdk")
        except Exception:
            sdk = None
        return sdk, bundled_cli()

    def app_cli(self):
        """The Claude Code a session from the app starts on (stage A2): the newest copy Pult keeps — that version passed
        the check's app step on this computer — when it's newer than the one the SDK carries, and the owner hasn't kept
        the app on the SDK's own (Settings); None — the SDK's own."""
        if not self.prefs()["ccfresh"]:
            return None
        base = vnum(bundled_cli() or "0")
        kept = pult_os.claude_copies(self.D.HOME)
        v = max((v for v in kept if vnum(v) > base), key=vnum, default=None)
        return kept[v] if v else None

    async def cc_facts(self, age=30):
        """Claude Code on this computer: the extension versions VS Code runs now (by their processes, and the tabs with
        the wrapper), the newest one it has downloaded, the ones the wrapper is verified on (tab.json), whether the
        wrapper is set up at all. A tab on an unverified version runs without the wrapper — writing into it is off."""
        t, v = self._cc
        if v is not None and time.monotonic() - t < age:
            return v
        snap = await self.snapshot()
        running = {t.version for t in self.tabs.values() if t.version}
        for pr in ((snap or [{}])[0] or {}).values():
            m = re.search(r"anthropic\.claude-code-(\d+(?:\.\d+)+)", pr.get("cmd") or "")
            if m and pr.get("mine", True):
                running.add(m.group(1))
        try:
            conf = json.loads(self.D.TAB_CONF.read_text(encoding="utf-8"))
            verified, checked = conf.get("versions") or [], conf.get("checked") or {}
        except (OSError, ValueError, AttributeError):
            verified, checked = [], {}
        wrapped = bool(await asyncio.to_thread(pult_os.files_with, self.D.EDITOR_DIRS, self.D.TAB_FILE))
        sdk, cli = await asyncio.to_thread(self.sdk_versions)
        own = self.app_cli()                       # the prefs are the store's: in this thread; the folder is small
        app = own.parent.name if own else cli
        checked = checked if isinstance(checked, dict) else {}
        # "cli" is what sessions from the app start on: an app before stage A2 shows it as their Claude Code
        v = {"running": sorted(running, key=vnum), "verified": sorted(verified, key=vnum), "wrapped": wrapped,
             "newest": await asyncio.to_thread(pult_os.newest_extension, EXT_DIRS), "sdk": sdk, "cli": app,
             "checked": checked, "checking": self.tab_checking, "auto": self.prefs()["vcheck"],
             "app": {"v": app, "own": bool(own), "on": self.prefs()["ccfresh"], "bundled": cli,
                     "ts": (checked.get(app) or {}).get("ts") if own else None},
             "latest": self.store.get("cc_latest")}
        self._cc = (time.monotonic(), v)
        return v

    async def broken(self):
        """What doesn't work for want of an update, for Home's line: some hook events missing (all off is the owner's
        choice — `pult hooks off`), tabs on a Claude Code the wrapper isn't verified on."""
        out = []
        on = self.hooks_on()
        missing = [e for e in pult_hook.EVENTS if e not in on]
        if on and missing:
            out.append({"k": "hooks", "missing": missing})
        cc = await self.cc_facts()
        fail = lambda v: (cc.get("checked", {}).get(v) or {}).get("ok") is False and not cc["checked"][v].get("error")  # noqa: E731
        # tabs on a version the wrapper is out of (not while it's being checked); else one VS Code has downloaded that
        # failed Pult's check — tabs still write, until a window reloads onto it ("next")
        off = [v for v in cc["running"] if v not in cc["verified"] and v != cc.get("checking")] if cc["wrapped"] else []
        nxt = [v for v in [cc["newest"]] if cc["wrapped"] and v and v not in cc["verified"] and v not in cc["running"]
               and fail(v)]
        if off:
            out.append({"k": "cc", "v": off[-1], "fail": fail(off[-1])})
        elif nxt:
            out.append({"k": "cc", "v": nxt[0], "fail": True, "next": True})
        return out

    def tab_facts(self):
        """The tabs with Pult's wrapper: the project, and whether its wrapper is the installed one — True, False (an
        older one, or one before 0.16 that doesn't say), None (it couldn't tell)."""
        now = {U.blob(self.D.HOME / "pult_tab.py"), U.blob(self.D.HOME / "pult_tab.py", lf=True)} - {None}
        out = []
        for t in list(self.tabs.values()):
            lv = self.live.get(t.sid) if t.sid else None
            name = self.name_of(lv.pkey) if lv and lv.pkey else os.path.basename((t.cwd or "").rstrip(self.D.SEPS)) or "?"
            own = getattr(t, "own", False)
            out.append({"project": name, "same": None if own is None else bool(own) and own in now})
        return out

    async def git_facts(self, age=60):
        """The source folder against what is installed and served: the computer's lag, the commit the relay server's
        copy was made from, the CHANGELOG — a few short git commands, kept `age` s per HEAD and relay build."""
        c = await self.update_check(age)
        repo, head = c.get("repo"), c.get("head")
        if not repo or not head:
            return {"repo": None}
        build = self.web.build if self.web else None
        key = (head, json.dumps(build, sort_keys=True) if build else None)
        t, k, v = self._parts
        if v is not None and k == key and time.monotonic() - t < age:
            return v
        v = await asyncio.to_thread(self.git_parts, repo, head, build)
        self._parts = (time.monotonic(), key, v)
        return v

    @staticmethod
    def git_parts(repo, head, build):
        m = U.read(U.MANIFEST, {}) or {}
        out = {"repo": repo, "head": head, "branch": U.git(repo, "rev-parse", "--abbrev-ref", "HEAD"),
               "mac": U.behind(repo, m.get("commit"), head, U.TREE),
               "gh": U.changelog(repo, head) if U.makes_releases(repo, head) else None,   # only where releases are made
               "release": U.release_mode(repo, head) is not None}      # a clone of GitHub's: the server may follow (U3)
        if out["release"] and m.get("commit"):        # what the server's updater should be, at the release this runs
            out["srv_files"] = U.ls_tree(repo, m["commit"], [p for p in U.SRV_OWN])
        for part, paths in U.PARTS.items():
            files = {p: b for p, b in (build or {}).items() if any(p == x or p.startswith(x + "/") for x in paths)}
            out[part] = U.built_from(repo, head, files, paths) if files else None
            out[part + "_told"] = bool(files)
        return out

    async def parts_facts(self):
        """Everything the table is made of, in one go (the stand puts made-up facts here). What the source folder has
        is at most 10 s old, as in the Pult block before the table: Settings is what one opens after a commit, and with
        the 60 s it had Install came up to a minute late (tools/update_live.py, 2026-10-27)."""
        return {"upd": await self.update_view(10), "git": await self.git_facts(10), "relay": bool(self.web),
                "tabs": self.tab_facts(), "hooks": self.hooks_on(), "cc": await self.cc_facts(), "srv": self.srv}

    @staticmethod
    def parts_rows(f):
        """The table "Pult and its parts" (Settings): one row per part — k, st (ok · warn — can be brought up to date ·
        bad — something doesn't work · attn — worth a look · info — to know, or not known), have (what is there) and
        what the app says about it. The phone's own copy is the app's row: only it knows which one it runs."""
        g, upd = f["git"], f["upd"]
        rows = []
        lag_mac = g.get("mac") or {}
        n = lag_mac.get("n") if upd["state"] not in ("ok", "na") else 0
        rows.append({"k": "mac", "st": {"ok": "ok", "na": "info", "fail": "bad"}.get(upd["state"], "warn"),
                     "have": upd["have"], "n": n, "since": lag_mac.get("since"), "upd": upd})
        if f["relay"]:
            srv = f.get("srv")
            auto = bool(srv and "want" in srv["can"])
            upd_srv = (srv or {}).get("upd") or {}
            # the server runs the release this computer runs, and it is the newest one made: what the folder has beyond
            # it isn't released yet — no Install brings it, only the next release
            last = (g.get("gh") or {}).get("last")
            released = bool(last) and last == upd.get("have") and upd_srv.get("have") == "v" + last
            for part in ("web", "relay"):
                b = g.get(part)
                if b:
                    row = {"k": part, "st": "warn" if b["n"] else "ok", "have": b["ts"], "commit": b["commit"][:7],
                           "n": b["n"], "since": b["since"], "news": b["news"]}
                else:
                    why = "norepo" if not g.get("repo") else "other" if g.get(part + "_told") else "old"
                    row = {"k": part, "st": "info", "why": why}
                if g.get("release"):          # stage U3: whether the server takes this computer's releases itself
                    row["auto"] = auto
                    if auto and upd_srv:
                        row["srv"] = {k: upd_srv.get(k) for k in ("state", "tag", "have", "step", "why", "detail", "back",
                                                                  "back_ok", "ts")}
                        # a release it didn't take and won't try again: behind — to update; else worth a look
                        row["srv"]["final"] = upd_srv.get("state") == "fail" and upd_srv.get("why") not in SRV_TRANSIENT
                        if upd_srv.get("state") == "run" or row["srv"]["final"] and b and b["n"]:
                            row["st"] = "warn"
                        elif row["srv"]["final"]:
                            row["st"] = "attn"
                        if part == "relay":
                            # the updater and the services only install.sh replaces: older than this release — once,
                            # there, sudo bash deploy/relay/install.sh ("old": an updater before 0.18.6 doesn't say)
                            own, want = upd_srv.get("self"), g.get("srv_files") or {}
                            stale = "old" if own is None else sorted(k.rsplit("/", 1)[-1] for k in U.SRV_OWN
                                                                     if k in want and own.get(k) != want[k])
                            if stale:
                                row["srv"]["self"] = stale
                                if row["st"] == "ok":
                                    row["st"] = "warn"
                elif auto:
                    # the developer's own folder, and the server has the updater: what is only in this folder reaches
                    # the server with the next release, by itself — nothing to deploy there by hand (the owner,
                    # 2026-11-28, under "deploy the app again… install.sh after git pull": "what is this lag?")
                    row["rel"] = True
                    # nothing to update, then: the app shows it grey, "to release", outside "To update: N" (the owner,
                    # 2026-12-07, at an orange "−1 commit" right after Install: "why so?"); st stays warn for an app
                    # before this one, which knows no "wait"
                    if b and b["n"] and released:
                        row["wait"] = True
                rows.append(row)
        tabs, cc = f["tabs"], f["cc"]
        if tabs or cc["wrapped"]:
            old = sorted({t["project"] for t in tabs if t["same"] is False})
            rows.append({"k": "tabs", "st": "warn" if old else "ok", "have": len(tabs), "old": old,
                         "n_old": sum(t["same"] is False for t in tabs),
                         "unknown": sum(t["same"] is None for t in tabs)})
        on = f["hooks"]
        missing = [e for e in pult_hook.EVENTS if e not in on]
        # an event missing is a step to take at the computer, not "broken": all off is (review 2026-10-27, У10)
        rows.append({"k": "hooks", "st": "bad" if not on else "warn" if missing else "ok", "have": len(on),
                     "all": len(pult_hook.EVENTS), "missing": missing})
        off = [v for v in cc["running"] if v not in cc["verified"]] if cc["wrapped"] else []
        fresh = cc["newest"] if cc["wrapped"] and cc["newest"] and cc["newest"] not in cc["verified"] \
            and cc["newest"] not in cc["running"] else None
        checked, checking = cc.get("checked") or {}, cc.get("checking")
        have = (cc["running"] or [cc["newest"]])[-1]
        failed = [v for v in off + [fresh] if v and (checked.get(v) or {}).get("ok") is False]
        # stage A: a version being checked is a matter of a minute; one that failed is broken, even before VS Code reloads
        st = ("attn" if checking in off else "bad") if off else ("bad" if fresh in failed else "attn") if fresh \
            else "ok" if cc["wrapped"] else "info"
        rows.append({"k": "cc", "st": st, "have": have, "off": off, "fresh": fresh, "newest": cc["newest"],
                     "verified": cc["verified"][-1] if cc["verified"] else None, "wrapped": cc["wrapped"],
                     "sdk": cc["sdk"], "cli": cc["cli"], "checking": checking, "auto": cc.get("auto"),
                     "checked": {v: checked[v] for v in {have, fresh, cc["newest"], *off} if v in checked},
                     "app": cc.get("app"), "latest": cc.get("latest")})
        gh = g.get("gh")
        if gh and gh.get("last"):
            rows.append({"k": "gh", "st": "info" if gh["waiting"] else "ok", "have": gh["last"], "date": gh["date"],
                         "waiting": gh["waiting"]})
        return rows

    async def api_parts(self):
        """Settings → "Pult and its parts": the table, the source folder's HEAD it was checked against, and when."""
        f = await self.parts_facts()
        head = (f["git"].get("head") or "")[:7] or None
        return {"head": head, "branch": f["git"].get("branch"), "at": time.time(), "rows": self.parts_rows(f)}

    # ----- a Claude Code version VS Code has downloaded, checked here before a window reloads onto it (stage A) -----

    async def tab_version_watch(self):
        while True:
            try:
                await self.tab_version_check()
            except Exception as e:
                log("version check for tabs:", repr(e))
            try:
                await self.cc_latest_look()
                await self.cc_tidy()
            except Exception as e:
                log("Claude Code versions:", repr(e))
            try:
                await self.cc_models_look()
            except Exception as e:
                log("Claude Code's models:", repr(e))
            await asyncio.sleep(TAB_CHECK_EVERY)

    async def cc_latest_look(self):
        """What Claude Code version is out (stage A2) — once in CC_LATEST_EVERY, from npm: "Pult and its parts" shows it
        beside what the app and the tabs run. A new one is kept with the time Pult first saw it; no answer — the last."""
        if self.cc_look is not None and time.monotonic() - self.cc_look < CC_LATEST_EVERY:
            return
        self.cc_look = time.monotonic()
        v = await asyncio.to_thread(npm_latest, self.env.get("PULT_PROXY") or None)
        if not v or (self.store.get("cc_latest") or {}).get("v") == v:
            return
        self.store.put("cc_latest", {"v": v, "seen": time.time()})
        log("Claude Code %s is out (npm)" % v)
        self._cc = (0.0, None)
        if self.web:
            self.web.emit("update")

    async def cc_tidy(self):
        """Pult's own copies of Claude Code (stage A2): the newest two stay, and any a running program was started from;
        the others go — a session continued later starts on the newest one."""
        kept = await asyncio.to_thread(pult_os.claude_copies, self.D.HOME)
        if len(kept) <= 2:
            return
        snap = await self.snapshot()
        cmds = "\n".join((pr.get("cmd") or "") for pr in ((snap or [{}])[0] or {}).values())
        for v in sorted(kept, key=vnum)[:-2]:
            if str(kept[v]) not in cmds:
                await asyncio.to_thread(pult_os.drop_claude, self.D.HOME, v)
                log("Claude Code %s: Pult's copy removed — a newer one is kept" % v)

    # ----- the models each Claude Code version names, for the model menus and labels (Q173) -----

    def cc_models_put(self, v, models):
        """Claude Code v named these models at start-up (its answer to initialize): kept for its menus. → True when
        kept; a list that isn't one, or a version that isn't one, changes nothing."""
        rows = model_rows(models)
        if not rows or not re.fullmatch(r"\d+(\.\d+){1,3}", str(v or "")):
            return False
        kept = self.store.get("cc_models") or {}
        old = (kept.get(v) or {}).get("rows")
        kept[v] = {"rows": rows, "ts": time.time()}
        for x in sorted(kept, key=vnum)[:-CC_MODELS_KEEP]:
            kept.pop(x, None)
        self.store.put("cc_models", kept)
        if old != rows:
            m = menu_of(rows)["main"]
            log("Claude Code %s names its models: %s%s" % (v, ", ".join("%s → %s" % (r[0], r[1]) for r in m),
                                                          " and %d more" % (len(rows) - len(m)) if len(rows) > len(m) else ""))
        return True

    def cc_models_view(self, v):
        """The model menu of Claude Code v for the app: {"v", "main": [[value, name, model]], "more": [...]}; None — its
        list isn't known yet (the app shows the four names without versions, as before)."""
        rec = (self.store.get("cc_models") or {}).get(v or "")
        return dict(menu_of(rec["rows"]), v=v) if rec and rec.get("rows") else None

    def cc_model_of(self, value, v):
        """The model a value of the menu stands for in Claude Code v ("fable" → claude-fable-5-2 in 2.1.322), else the
        value as it is."""
        rec = (self.store.get("cc_models") or {}).get(v or "") or {}
        return next((r[2] for r in rec.get("rows") or [] if r[0] == value and r[2]), value)

    def app_cc_version(self):
        """The Claude Code version a session from the app starts on: Pult's newest copy (app_cli), else the SDK's own."""
        cli = self.app_cli()
        return cli.parent.name if cli else bundled_cli()

    def cc_version_of(self, sid):
        """The Claude Code version session sid runs on, or would run on, continued from here: its VS Code tab's; a
        session Pult runs — the one its process started on; else the app's, which a continuation starts on."""
        tab = self.tab_for(sid)
        if tab and getattr(tab, "version", None):
            return tab.version
        dr = self.driven.get(sid)
        return getattr(dr, "cc_version", None) or self.app_cc_version()

    async def cc_models_look(self):
        """The lists of the Claude Code versions in use: the app's, the tabs', the newest one VS Code has downloaded
        (the tabs move to it) — one without a list, or with a list older than CC_MODELS_FRESH, is read; one that
        couldn't be read waits TAB_RETRY. A session Pult runs refreshes its version's list at every start anyway."""
        kept, now = self.store.get("cc_models") or {}, time.time()
        want = {}                                    # version → its claude; None — the SDK's own
        app = self.app_cli()
        if app:
            want[app.parent.name] = app
        elif bundled_cli():
            want[bundled_cli()] = None
        for v in sorted({t.version for t in self.tabs.values() if getattr(t, "version", None)}
                        | {pult_os.newest_extension(EXT_DIRS)} - {None}, key=vnum):
            if v not in want and re.fullmatch(r"\d+(\.\d+){1,3}", str(v)):    # a wrapper's word: a version, no pattern
                b = await asyncio.to_thread(pult_os.extension_claude, EXT_DIRS, v)
                if b:
                    want[v] = b
        for v, cli in want.items():
            if now - (kept.get(v) or {}).get("ts", 0) < CC_MODELS_FRESH or now - self.cc_models_tried.get(v, 0) < TAB_RETRY:
                continue
            self.cc_models_tried[v] = now
            await self.cc_models_read(v, cli)

    async def cc_models_read(self, v, cli=None):
        """Claude Code v's list of models, read as tests/probe_models.py reads it: started in an empty folder of its
        own, with no settings and no hooks (PULT_OFF keeps Pult's hook quiet), its answer to initialize taken, closed —
        nothing is asked: no request to a model, no transcript; ~3 s. → True when kept."""
        import tempfile
        from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient
        # its folder may outlive it a moment on Windows: a list read must not be lost to the clean-up
        with tempfile.TemporaryDirectory(prefix="pult-models-", ignore_cleanup_errors=True) as tmp:
            opts = ClaudeAgentOptions(cwd=tmp, setting_sources=[], tools=[], stderr=lambda s: None,
                                      env={"PULT_OFF": "1", "PULT_SOCK": str(Path(tmp) / "none")},
                                      **({"cli_path": str(cli)} if cli else {}))

            async def read():
                async with ClaudeSDKClient(options=opts) as c:
                    return await c.get_server_info() or {}
            try:
                info = await asyncio.wait_for(read(), CC_MODELS_WAIT)
            except Exception as e:                   # couldn't start, no login, the network: tried again later
                log("Claude Code %s: its models not read — %s" % (v, repr(e)[:200]))
                return False
        ok = self.cc_models_put(info.get("claude_code_version") or v, info.get("models"))
        if not ok:
            log("Claude Code %s: no list of models in its answer" % v)
        return ok

    async def tab_version_check(self):
        """VS Code has downloaded a Claude Code version tab.json doesn't list: the wrapper stays out of tabs on it until
        it's checked. Pult checks it here (stage A, pult_tabcheck) — while open windows still run the old one, so
        writing into tabs never goes off. One allowed for the tabs but not yet through the check's app step (allowed
        before stage A2, or by a release) is checked too, for the sessions from the app — unless the owner keeps them
        on the SDK's own Claude Code, or it's no newer than that one (stage A2). One that failed waits for "Check
        again"; one it couldn't check is tried again in an hour. With the check off (Settings), the owner is told once,
        as before 0.18.1."""
        try:
            conf = json.loads(self.D.TAB_CONF.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(conf, dict):
            return
        wrapped = bool(pult_os.files_with(self.D.EDITOR_DIRS, self.D.TAB_FILE))
        v = pult_os.newest_extension(EXT_DIRS)
        if not wrapped or not v:
            return
        rec = (conf.get("checked") or {}).get(v) or {}
        allowed = v in (conf.get("versions") or [])
        for_app = self.prefs()["ccfresh"] and rec.get("app") is None and vnum(v) > vnum(bundled_cli() or "0")
        if allowed and not for_app:
            return
        if self.prefs()["vcheck"]:
            if (rec.get("ok") is False or rec.get("app") is False) and not rec.get("error"):
                return                                  # failed: "Check again" in the app, or pult tab check
            if rec.get("error") and time.time() - (rec.get("ts") or 0) < TAB_RETRY:
                return
            self.tab_check(v)
            return
        if allowed or self.store.get("tab_warned") == v:
            return
        self.store.put("tab_warned", v)
        log("Claude Code extension %s is not verified — writing into tabs is off on it" % v)
        await self.send(None, self.t("tab.update", v=R.esc(v)), notify=True)

    def tab_check(self, v):
        """Start the check of Claude Code v for the tabs, unless one runs already; True when started."""
        if self.tab_checking:
            return False
        self.tab_checking = v
        self._cc = (0.0, None)
        if self.web:
            self.web.emit("update")
        asyncio.ensure_future(self.tab_check_run(v))
        return True

    async def tab_check_run(self, v):
        """The check in a process of its own, at a low priority — `pult tab check --json v`: it writes its findings to
        tab.json itself, and a version that passed is allowed there. Here: the log, and the owner is told only of a
        failure (Q79) — once per version; a check that couldn't run says nothing and is tried again later."""
        log("checking Claude Code %s for the tabs" % v)
        rep = None
        try:
            cmd = [sys.executable, str(self.D.HOME / "pultctl.py"), "tab", "check", "--json", v]
            if os.name == "nt":
                kw = {"creationflags": 0x00004000 | 0x08000000}     # below normal priority, no console window
            else:
                cmd, kw = ["nice", "-n", "10"] + cmd, {}
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.PIPE, **kw)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), TAB_CHECK_LIMIT)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
                out, err = b"", b"the check took too long"
            lines = (out or b"").decode(errors="replace").strip().splitlines()
            rep = json.loads(lines[-1]) if lines else None
            if not rep:
                log("tab check %s: no report — %s" % (v, (err or b"").decode(errors="replace").strip()[-300:]))
        except (OSError, ValueError) as e:
            log("tab check %s: %r" % (v, e))
        finally:
            self.tab_checking = None
            self._cc = (0.0, None)
            if self.web:
                self.web.emit("update")
        if not rep:
            return
        steps = rep.get("steps") or []
        log("tab check %s: %s%s — %s" % (v, {True: "passed", False: "FAILED", None: "couldn't check"}[rep.get("ok")],
                                          {True: ", the app's step passed", False: ", the app's step FAILED"}.get(rep.get("app"), ""),
                                          rep.get("error") or ", ".join("%s %s" % (x.get("k"), x.get("ok")) for x in steps)))
        if rep.get("ok") is False and self.store.get("tab_check_told") != v:
            self.store.put("tab_check_told", v)
            step = next((x.get("k") for x in steps if x.get("ok") is False and x.get("k") not in ("race", "app")), "own")
            await self.send(None, self.t("tab.check.fail", v=R.esc(v), step=self.t("tab.step." + step)), notify=True)
        if rep.get("app") is False and self.store.get("app_check_told") != v:
            # the sessions from the app stay where they are (stage A2): one word to the owner, once per version (Q160)
            self.store.put("app_check_told", v)
            own = self.app_cli()
            have = own.parent.name if own else bundled_cli() or "?"
            await self.send(None, self.t("tab.check.app", v=R.esc(v), have=R.esc(have)), notify=True)
        if rep.get("race") is False and self.store.get("tab_race_told") != v:
            self.store.put("tab_race_told", v)
            await self.send(None, self.t("tab.check.race", v=R.esc(v)), notify=True)

    async def api_tab_check(self):
        """"Check again" in Settings → Pult and its parts: the version the tabs run that the wrapper is out of, else
        the newest one VS Code has downloaded — not allowed for the tabs, or failed the app's step (stage A2)."""
        cc = await self.cc_facts(age=0)
        off = [v for v in cc["running"] if v not in cc["verified"]]
        new = cc["newest"]
        app_failed = ((cc.get("checked") or {}).get(new) or {}).get("app") is False      # stage A2: the app's step
        v = off[-1] if off else new if new and (new not in cc["verified"] or app_failed) else None
        if not v:
            return {"ok": False, "note": self.t("tab.check.nothing")}
        return {"ok": self.tab_check(v), "v": v, "note": None if self.tab_checking == v else self.t("tab.check.busy")}
