"""A question of several parts, in headless Chrome over DevTools, on the stand, with real taps: an answer to one part
— one's own words, sent by Enter (2026-11-04: Return did nothing there) — keeps the card, that part shows its answer
and the next one waits; the screen opened again shows the same (the computer keeps the answers); the last part closes
the card with "Answer sent", which stays 3 s with a bar running out, though the computer drops the request at once —
on Home and in a session (a permission there). And "your move" is one line by time, questions and permissions among
the sessions that wait: the freshest on top, the longest at the bottom. Each card's header opens its session.
  STAND_ASK2=1 STAND_LANG=ru HOLD=300 ~/.local/share/pult/venv/bin/python tools/stand.py > /tmp/stand.out &
  ~/.local/share/pult/venv/bin/python tools/ask_check.py /tmp/stand.out [out_dir]
Screenshots go to out_dir (a temporary folder by default). Exit 1 on a failed check."""
import asyncio, base64, json, os, re, subprocess, sys, tempfile, time
import aiohttp

URLS = dict(line.split(" ", 1) for line in open(sys.argv[1]).read().split("\n") if line[:5] in ("HOME ", "SESS "))
OUT = sys.argv[2] if len(sys.argv) > 2 else tempfile.mkdtemp(prefix="pult-ask-")
os.makedirs(OUT, exist_ok=True)
import _cdp  # noqa: E402  (tools/_cdp.py: where Chrome is, free ports, a profile that goes — review 2026-10-27, Т9)
CHROME = _cdp.CHROME
PORT = _cdp.free_port()
failures = []
OWN = "Только после проверки на стенде"
# a task's top blinking (2026-12-07): count what comes and goes on top — the bar, the line under the head — and the
# scrolls, while the app hears an event of the open task every 166 ms, as from a running turn
BLINK = """(async () => { window.__n = {top: 0, line: 0, scroll: 0};
  const seen = () => [!!document.querySelector('.sess-top'), !!document.querySelector('.session > .wait-line')];
  let last = seen();
  new MutationObserver(() => { const s = seen(); if (s[0] !== last[0]) window.__n.top++; if (s[1] !== last[1]) window.__n.line++;
    last = s; }).observe(document.body, {subtree: true, childList: true});
  addEventListener('scroll', () => window.__n.scroll++, {passive: true});
  const m = await import(performance.getEntriesByType('resource').map((e) => e.name).find((u) => /core\\/conn\\.js/.test(u)));
  const sid = decodeURIComponent((location.hash.match(/#\\/s\\/([^/?]+)/) || [])[1] || '');
  window.__ev = setInterval(() => m.emit('event', {sid, kind: 'tick'}), 166); return true; })()"""


def minutes(text):
    """ "ждёт 1 ч 13 мин" / "waits 25 min" → minutes."""
    h = re.search(r"(\d+)\s*(?:ч|h)\b", text)
    m = re.search(r"(\d+)\s*(?:мин|min)", text)
    return (int(h.group(1)) if h else 0) * 60 + (int(m.group(1)) if m else 0)


def verdict(name, ok, *info):
    print(("ok   " if ok else "FAIL ") + name, *info)
    if not ok:
        failures.append(name)


async def main():
    prof = _cdp.profile()
    p = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--remote-debugging-port=%d" % PORT,
                          "--user-data-dir=" + prof, "--no-first-run", "about:blank"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        async with aiohttp.ClientSession() as s:
            for _ in range(50):
                try:
                    async with s.get("http://127.0.0.1:%d/json/list" % PORT) as r:
                        tabs = [x for x in await r.json() if x.get("type") == "page"]
                        if tabs:
                            break
                except aiohttp.ClientError:
                    pass
                await asyncio.sleep(0.2)
            ws = await s.ws_connect(tabs[0]["webSocketDebuggerUrl"], max_msg_size=64 * 1024 * 1024)
            n, errors = 0, []

            async def cmd(method, **params):
                nonlocal n
                n += 1
                await ws.send_str(json.dumps({"id": n, "method": method, "params": params}))
                while True:
                    m = json.loads((await ws.receive()).data)
                    if m.get("method") == "Runtime.exceptionThrown":
                        errors.append(m["params"]["exceptionDetails"].get("exception", {}).get("description"))
                    if m.get("id") == n:
                        if "error" in m:
                            raise RuntimeError("%s: %s" % (method, m["error"]))
                        return m.get("result", {})

            async def js(expr):
                r = await cmd("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
                if "exceptionDetails" in r:
                    raise RuntimeError(r["exceptionDetails"])
                return r["result"].get("value")

            async def until(expr, tries=100):
                for _ in range(tries):
                    if await js(expr):
                        return True
                    await asyncio.sleep(0.1)
                return False

            async def shot(name):
                d = await cmd("Page.captureScreenshot", format="png")
                open(os.path.join(OUT, name), "wb").write(base64.b64decode(d["data"]))

            async def tap(sel, i=0):
                """A finger on the element's middle — not el.click(): what is on top there gets it."""
                r = await js("(() => { const el = document.querySelectorAll(%s)[%d]; if (!el) return null; el.scrollIntoView({block: 'center'});"
                             " const b = el.getBoundingClientRect(); return [b.left + b.width / 2, b.top + b.height / 2]; })()" % (json.dumps(sel), i))
                if not r:
                    raise RuntimeError("nothing to tap: " + sel)
                await cmd("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": r[0], "y": r[1]}])
                await cmd("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
                await asyncio.sleep(0.5)

            await cmd("Page.enable")
            await cmd("Runtime.enable")
            await cmd("Emulation.setDeviceMetricsOverride", width=412, height=860, deviceScaleFactor=2, mobile=True)
            await cmd("Emulation.setTouchEmulationEnabled", enabled=True, maxTouchPoints=5)

            async def linger(where, t0):
                """ "Answer sent" stays 3 s from the tap with a bar running out under it, then goes."""
                bar = await js("(() => { const b = document.querySelector('.card.rcpt .rcpt-bar'); return b && getComputedStyle(b).animationDuration; })()")
                verdict(where + ": a bar under the line runs 3 s", bar == "3s", bar)
                await asyncio.sleep(max(0, t0 + 2.5 - time.time()))
                verdict(where + ": still there at 2.5 s, though the computer dropped it", await js("!!document.querySelector('.card.rcpt')"))
                await asyncio.sleep(max(0, t0 + 3.6 - time.time()))
                verdict(where + ": gone by 3.6 s", await until("!document.querySelector('.card.rcpt')", 10))

            card = "document.querySelector('.card.ask')"
            state = ("(() => { const c = %s; if (!c) return null; return {done: c.querySelectorAll('.q.done').length,"
                     " open: c.querySelectorAll('.q:not(.done)').length, opts: c.querySelectorAll('.q:not(.done) .opt').length}; })()" % card)
            await cmd("Page.navigate", url=URLS["HOME"])
            verdict("Home shows a question of two parts", await until("(%s || {}).open === 2" % state, 150), await js(state))
            await shot("1-two.png")
            cards = await js("[...document.querySelectorAll('.card.ask, .card.perm, .card.mine')].map((c) =>"
                             " [c.classList.contains('ask') ? 'ask' : c.classList.contains('perm') ? 'perm' : 'mine',"
                             " (c.querySelector('.c-wait') || {}).textContent || ''])")
            kinds, waits = [k for k, _ in cards], [minutes(w) for _, w in cards]
            verdict("your move in one line by time: the question, a session, the permission, a session",
                    kinds == ["ask", "mine", "perm", "mine"], cards)
            verdict("every card says how long it waits, the freshest on top", all(w for _, w in cards) and waits == sorted(waits), waits)
            # a card's header opens its session, the arrow says so: Claude's whole message before the question is there
            # (2026-10-28: a question on Home led nowhere — nothing to read before answering)
            verdict("every card's header has the arrow to its session",
                    await js("[...document.querySelectorAll('.card.ask, .card.perm, .card.mine')].every((c) => !!c.querySelector('.card-h.tap .c-go'))"))
            await tap(".card.ask .card-h")
            verdict("the question's header opens its session",
                    await until("location.hash.startsWith('#/s/') && !!document.querySelector('.composer')", 150), await js("location.hash"))
            await cmd("Page.navigate", url="about:blank")
            await cmd("Page.navigate", url=URLS["HOME"])
            await until("(%s || {}).open === 2" % state, 150)
            own = "document.querySelector('.card.ask .q:not(.done) .own %s')"
            shown = "(() => { const b = %s; return !!b && getComputedStyle(b).display !== 'none'; })()" % (own % ".btn")
            verdict("the own answer's button waits for words", not await js(shown))
            await js("(%s).focus()" % (own % "input"))
            await cmd("Input.insertText", text=OWN)
            verdict("…and shows up with them", await js(shown))
            for kind in ("keyDown", "keyUp"):     # Return on the Mac, the keyboard's arrow on the phone
                await cmd("Input.dispatchKeyEvent", type=kind, key="Enter", code="Enter", windowsVirtualKeyCode=13, **({"text": "\r"} if kind == "keyDown" else {}))
            verdict("Enter sends one's own words: the card stays for the next part", await until("(%s || {}).done === 1" % state), await js(state))
            s = await js(state)
            verdict("the second part waits with its options", s and s["open"] == 1 and s["opts"] == 2, s)
            verdict("no \"Answer sent\" yet", await js("!document.querySelector('.card.rcpt')"))
            await asyncio.sleep(1.5)                # the list comes back from the computer: still the same
            s = await js(state)
            verdict("after the list's refresh still one answered, one waiting", s and s["done"] == 1 and s["open"] == 1, s)
            await shot("2-first-answered.png")

            await cmd("Page.navigate", url="about:blank")
            await cmd("Page.navigate", url=URLS["HOME"])
            verdict("opened again: the computer kept the first answer", await until("(%s || {}).done === 1" % state, 150), await js(state))
            verdict("…in one's own words", OWN in await js("(document.querySelector('.card.ask .q.done') || {}).textContent || ''"))
            # an option tapped goes three seconds later, "Undo" beside it (review 2026-11-11, UX8): it went with the touch,
            # and the cards of "Your move" move under the finger when a new one comes
            held = "(() => { const c = document.querySelector('.card.hold'); return c && [c.querySelector('.hold-l span').textContent, c.querySelector('.hold-l .link').textContent, getComputedStyle(c.querySelector('.rcpt-bar')).animationDuration]; })()"
            opt = await js("document.querySelectorAll('.card.ask .q:not(.done) .opt')[1].querySelector('b').textContent")
            await tap(".card.ask .q:not(.done) .opt", 1)
            verdict("a tapped option waits: «Отправлю «…»», «Отменить», a bar of 3 s", await js(held) == ["Отправлю «%s»" % opt, "Отменить", "3s"], await js(held))
            verdict("… nothing is sent yet", await js("!document.querySelector('.card.rcpt')"))
            await shot("3-hold.png")
            await tap(".card.hold .hold-l .link")
            s = await js(state)
            verdict("«Отменить» brings the card back as it was, nothing sent", s and s["done"] == 1 and s["open"] == 1 and s["opts"] == 2
                    and not await js("!!document.querySelector('.card.hold, .card.rcpt')"), s)
            await asyncio.sleep(3.3)
            s = await js(state)
            verdict("… and three seconds later still nothing went", s and s["open"] == 1 and not await js("!!document.querySelector('.card.rcpt')"), s)
            await tap(".card.ask .q:not(.done) .opt", 1)
            verdict("tapped again and left alone: the last part closes the card with \"Answer sent\" in 3 s", await js("!!document.querySelector('.card.hold')")
                    and await until("!!document.querySelector('.card.rcpt')", 45))
            t0 = time.time()
            await shot("3-sent.png")
            await linger("Home", t0)

            # a session: the permission it waits for, answered right there
            await cmd("Page.navigate", url="about:blank")
            await cmd("Page.navigate", url=URLS["SESS"])
            verdict("the session shows its permission", await until("!!document.querySelector('.card.perm .btn')", 150))
            # what "Always allow" would allow is said under its link (UX7): the stand's request is a compound command
            always = await js("(document.querySelector('.card.perm .always-w') || {}).textContent")
            verdict("the card says what «Разрешать всегда» would allow, and where",
                    always == "«Всегда» разрешит: команды make deploy-staging …, git commit … — в этом проекте, насовсем", always)
            await asyncio.sleep(0.8)                # the chat is still on its way to the bottom: the finger comes after
            await tap(".card.perm .btn", 0)
            verdict("Allow waits too: «Разрешаю», «Отменить»", (await js(held) or [None])[:2] == ["Разрешаю", "Отменить"], await js(held))
            await tap(".card.hold .hold-l .link")
            verdict("«Отменить» — the request is there again, undecided", await js("!!document.querySelector('.card.perm .btn') && !document.querySelector('.card.hold, .card.rcpt')"))
            await tap(".card.perm .btn", 0)
            verdict("Allow, left alone, turns the card into \"Allowed\" in 3 s", await until("!!document.querySelector('.card.rcpt')", 45))
            t0 = time.time()
            await linger("the session", t0)
            # what waits for your move is seen from every screen (review 2026-11-11, UX1): in a task — a line about
            # the other tasks that wait; on Home's tab — their count; put away, the line stays away
            ok = await until("!!document.querySelector('.wait-line')", 80)
            verdict("the open task says another one waits", ok, await js("(document.querySelector('.session') || {}).textContent.slice(0, 200)"))
            line = await js("(document.querySelector('.wait-line .wl-go') || {}).textContent") or ""
            verdict("... in words: how many, or which and what", line.startswith("Твой ход"), line)
            # it doesn't blink (the owner's video, 2026-12-07: five times a second while a turn ran): the page at its
            # bottom with the head half in sight, events as a running turn sends them — nothing on top comes and goes
            doc, head = await js("[document.documentElement.scrollHeight, Math.round(scrollY + document.querySelector('.sess-h').getBoundingClientRect().bottom)]")
            await cmd("Emulation.setDeviceMetricsOverride", width=412, height=doc - head + 40, deviceScaleFactor=2, mobile=True)
            await asyncio.sleep(0.3)
            await js("scrollTo(0, document.documentElement.scrollHeight)")
            await asyncio.sleep(0.4)
            await js(BLINK)
            await asyncio.sleep(2.5)
            blink = await js("(clearInterval(window.__ev), window.__n)")
            verdict("the head half in sight, a turn's events: the bar on top and the line don't come and go",
                    blink["top"] <= 1 and blink["line"] <= 1 and blink["scroll"] <= 1, blink)
            await cmd("Emulation.setDeviceMetricsOverride", width=412, height=860, deviceScaleFactor=2, mobile=True)
            await asyncio.sleep(0.3)
            await js("scrollTo(0, document.documentElement.scrollHeight)")
            verdict("the head out of sight: the bar on top carries the line too, the one under the head stays",
                    await until("!!document.querySelector('.sess-top .wait-line') && document.querySelectorAll('.wait-line').length === 2", 40),
                    await js("document.querySelectorAll('.wait-line').length"))
            sess = await js("location.hash")
            await js("location.hash = '#/projects'")
            verdict("Home's tab carries the count of tasks that wait for you",
                    await until("/^[1-9]/.test((document.querySelector('.tabs a .tbadge') || {}).textContent || '')", 80),
                    await js("(document.querySelector('.tabs') || {}).textContent"))
            n = int(await js("(document.querySelector('.tabs a .tbadge') || {}).textContent") or 0)
            verdict("... no fewer than the line named", not line.split(": ")[1].split()[0].isdigit() or int(line.split(": ")[1].split()[0]) <= n, line, n)
            await js("location.hash = %s" % json.dumps(sess))
            await until("!!document.querySelector('.wait-line .wl-x')", 80)
            await js("document.querySelector('.wait-line .wl-x').click()")
            verdict("put away, the line is gone", await until("!document.querySelector('.wait-line')", 40))
            await js("location.hash = '#/projects'")
            await until("!document.querySelector('.session')")
            await js("location.hash = %s" % json.dumps(sess))
            await until("!!document.querySelector('.session')", 80)
            await asyncio.sleep(1.5)
            verdict("... and stays away while nothing new waits", await js("!document.querySelector('.wait-line')"))
            verdict("no script errors", not errors, errors)
    finally:
        p.kill()
    print("screenshots:", OUT)
    sys.exit(1 if failures else 0)


asyncio.run(main())
