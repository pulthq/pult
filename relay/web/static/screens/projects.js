// Pult app — projects and their tags, a new task, a new project.
// Moved from app.js as it was (review 2026-10-27, 6.4).
import { api, apiOnce, conn, on, useLive } from "../core/conn.js";
import { Find } from "../ui/find.js";
import { drafts, go, useDraft, useKept, useOverlay } from "../core/nav.js";
import { alertBox, confirmBox, haptic } from "../core/tg.js";
import { Mic, useRecorder } from "../core/voice.js";
import { plural, q, t } from "../i18n.js";
import { html, useEffect, useRef, useState } from "../vendor/htm-preact-3.1.1.js";
import { BoardRow, Mine, RunRow, moveKey, moves } from "./home.js";
import { Req, TagPick, useRcpt } from "../ui/cards.js";
import { ChoicePick, CodexCols, GEAR, Loading, SwipeRow, agoShort, avatar, choiceText, codexModel, dot, dotted, dur, effortName, ic, keyTap, plainField, sendKey, tagChips, tagJob, tagSt, useNow } from "../ui/kit.js";
import { BgSheet } from "../ui/load.js";
import { Attach, Thumbs, useAttach } from "../ui/pics.js";
import { isAway, useAway } from "../ui/undo.js";


// every project in one list, in the same grammar as the board: who waits, who works, the latest outcome; quiet ones last;
// the pinned on top (stage Zh) — a slide left on a row pins, hides or starts a task (Q101); the hidden wait in a fold
// at the bottom, their rows slide to "Show"; the list takes the computer's order at once
function Projects() {
  const [d, err, set] = useLive(() => api("projects"), [], null, 30000, "projects");          // live: the counts change with every turn
  const [more, setMore] = useState(false);                          // the hidden ones unfolded
  if (!d) return html`<${Loading} err=${err}/>`;
  const add = d.create && html`<div class="stick"><button class="btn wide" onClick=${() => go("#/newproject")}>${t("np.create")}</button></div>`;
  if (!d.projects.length) return html`<div><h2>${t("projects")}</h2><div class="empty">${t("projects.none")}</div>${add}</div>`;
  const order = (rows) => rows.sort((a, b) => (b.pinned || 0) - (a.pinned || 0) || (a.hidden ? 1 : 0) - (b.hidden ? 1 : 0));
  const flag = async (p, op, on) => {
    try {
      const r = await api(op, { pkey: p.pkey, on, via: "swipe" });
      haptic("success");
      const now = Date.now() / 1000;                                 // a pin shows a hidden project, hiding unpins — as the computer does
      const rows = d.projects.map((x) => (x.pkey !== p.pkey ? x : op === "pin"
        ? Object.assign({}, x, { pinned: r.pinned ? now : 0, hidden: r.pinned ? 0 : x.hidden })
        : Object.assign({}, x, { hidden: r.hidden ? now : 0, pinned: r.hidden ? 0 : x.pinned })));
      set(Object.assign({}, d, { projects: order(rows) }));
    } catch (e) { alertBox(e.message); }
  };
  const acts = (p) => (p.hidden ? [{ ic: "eye", label: t("unhide"), on: () => flag(p, "hide", false) }]
    : [{ ic: p.pinned ? "pinoff" : "pin", label: t(p.pinned ? "unpin" : "pin"), on: () => flag(p, "pin", !p.pinned) },
      { ic: "eyeoff", label: t("hide"), on: () => flag(p, "hide", true) },
      { ic: "plus", label: t("row.new"), on: () => go("#/new?pkey=" + encodeURIComponent(p.pkey)) }]);
  const row = (p) => html`<${SwipeRow} key=${p.pkey} acts=${acts(p)}>
    <button class=${"item proj-h" + (p.mine || p.work || p.open ? "" : " rest")} onClick=${() => go("#/p/" + encodeURIComponent(p.pkey))}>
      <span class="pname">${avatar(p.name, 34)}<span class="pn"><b>${p.name}</b><span class="dim pmeta">${dotted([
        p.work ? html`<span class="cnt">${dot("work")}${p.work}</span>` : "", p.mine ? html`<span class="cnt">${dot("attn")}${p.mine}</span>` : "",
        p.turns ? t("proj.turns", { n: p.turns, turns: plural(p.turns, "turn") }) : agoShort(p.last)])}</span>
        <span class="ln pline">${p.line || html`<span class="path">${p.path}</span>`}</span></span><span class="ptail">${p.pinned ? ic("pin", 15) : ""}${ic("chev", 16)}</span></span></button></${SwipeRow}>`;
  const vis = d.projects.filter((p) => !p.hidden), hid = d.projects.filter((p) => p.hidden);
  return html`<div><h2>${t("projects")}</h2><${Find}><div class="list">${vis.map(row)}</div>
    ${hid.length > 0 && html`<h3 class="toggle" role="button" tabindex="0" aria-expanded=${more} onClick=${() => setMore(!more)} onKeyDown=${keyTap(() => setMore(!more))}>${t("projects.hidden", { n: hid.length })} <span class=${"chev" + (more ? " open" : "")}>${ic("chev", 14)}</span></h3>
      ${more && html`<div class="list">${hid.map(row)}</div>`}`}</${Find}>${add}</div>`;
}

// a project's screen — its board, large: what waits for you (answer right here), what runs, today's outcomes, then
// the earlier sessions folded; a new task at the bottom, under the thumb. A red mark anywhere leads here or deeper
// the project's sections with how many of the screen's tasks each has (stage T); a tap narrows every list on the
// screen to that section and shows its topics in a second row; a second tap or "All" brings everything back. The
// button at its right opens the project's tags (T2): beside the row, not in it — at the row's end it went out of
// sight with many sections
function TagBar({ set, sel, top, all, onSel, onTop, pkey }) {
  const sec = sel && set.find((g) => g.n === sel);
  return html`<div class="tagrow"><div class="tagbar" role="toolbar">
    <button class=${"tagf" + (sel ? "" : " on")} onClick=${() => onSel(null)}>${t("tags.all")}<span>${all}</span></button>
    ${set.map((g) => html`<button key=${g.n} class=${"tagf" + (sel === g.n ? " on" : "")} style=${tagSt(g.c)}
      onClick=${() => onSel(sel === g.n ? null : g.n)}><i></i>${g.n}<span>${g.cnt}</span></button>`)}
  </div>${pkey && html`<button class="tagf edit" aria-label=${t("tags.edit")} title=${t("tags.edit")} onClick=${() => go("#/tags/" + encodeURIComponent(pkey))}>${ic("tag", 16)}</button>`}</div>
  ${sec && sec.topics.length > 1 && html`<div class="tagbar sub" style=${tagSt(sec.c)}>
    <button class=${"tagf" + (top ? "" : " on")} onClick=${() => onTop(null)}>${t("tags.topics.all")}<span>${sec.cnt}</span></button>
    ${sec.topics.map((x) => html`<button key=${x.n} class=${"tagf" + (top === x.n ? " on" : "")} onClick=${() => onTop(top === x.n ? null : x.n)}>${x.n}<span>${x.cnt}</span></button>`)}
  </div>`}`;
}

// a project's screen: what waits for you — warm, what runs — green, as on Home (Q110); today's tasks and the earlier
// ones are history: plain, each with the grey tick of a task you put away (Q111)
function Project({ pkey, tag, topic }) {
  const now = useNow(1000);
  // how many of the earlier tasks are asked for: forty, and forty more with each "Show more" (a computer that
  // doesn't page them gets the old request)
  const [lim, setLim] = useKept("p.lim:" + pkey, 40);
  const [d, err, set] = useLive(() => api("project", conn.caps.includes("find") ? { pkey, earlier: lim } : { pkey }), [pkey, lim], null, 30000, "project:" + pkey);
  // the folded "Earlier" opened and the section picked are as they were when you come back from a task (UX3); a link
  // that names a section (a hashtag, a tag's row) comes first
  const [more, setMore] = useKept("p.more:" + pkey, false);
  const [sel, setSel0] = useKept("p.sel:" + pkey + "?" + (tag || ""), tag || null);           // stage T: the section the lists are narrowed to, and its topic
  const [top, setTop] = useKept("p.top:" + pkey + "?" + (tag || "") + "/" + (topic || ""), topic || null);
  const setSel = (v) => { setSel0(v); setTop(null); };
  const [bgFor, setBgFor] = useState(null);
  const [openBg, closeBg] = useOverlay(!!bgFor, (v) => { if (!v) setBgFor(null); });
  const [tagFor, setTagFor] = useState(null);           // a task's tags from its row's slide (stage Zh, step 2): {sid, info}
  const [openTag, closeTag] = useOverlay(!!tagFor, (v) => { if (!v) setTagFor(null); });
  useAway();
  const yours = useRcpt(d ? moves(d.pending, d.mine.filter((r) => !isAway(r.sid))) : [], moveKey);           // as on Home: one line by time
  if (!d) return html`<${Loading} err=${err}/>`;
  const onBg = (s) => { setBgFor(s.sid); openBg(); };
  const onTags = (sid) => api("taginfo", { sid }).then((info) => { setTagFor({ sid, info }); openTag(); }).catch((e) => alertBox(e.message));
  const reload = () => api("project", { pkey }).then(set).catch(() => {});
  const gone = (sid) => set(Object.assign({}, d, { mine: d.mine.filter((r) => r.sid !== sid) }));
  const tagsOf = new Map([...d.mine, ...d.live, ...d.today, ...d.earlier].map((r) => [r.sid, r.tags || []]));
  const has = (sid) => { const g = tagsOf.get(sid) || []; return !sel || (g[0] && g[0].n === sel && (!top || (g[1] && g[1].n === top))); };
  const mineF = yours.filter((e) => has(e.req ? e.req.sid : e.mine.sid));
  const liveF = d.live.filter((r) => has(r.sid)), todayF = d.today.filter((r) => has(r.sid)), earlierF = d.earlier.filter((r) => has(r.sid));
  const waits = sel ? mineF.length : d.pending.length + d.mine.length;
  const sum = d.turns ? t("sum.today", { n: d.turns, turns: plural(d.turns, "turn"), dur: dur(d.secs) }) : t("proj.quiet");
  const pin = async () => {
    try { const r = await api("pin", { pkey, on: !d.pinned, via: "button" }); haptic("success"); set(Object.assign({}, d, { pinned: r.pinned })); }
    catch (e) { alertBox(e.message); }
  };
  // the project's model (stage M, 7.2) under its name; the gear — its settings: the model, the helper, the topic, the
  // review (the line "may go to other vendors · Disallow" moved there)
  const pm = d.model;
  return html`<div class="project">
    <div class="ph">${avatar(d.name, 44)}<div class="ph-t"><h2>${d.name}</h2><div class="sum dim">${sum}</div>
      ${pm && html`<button class="link ph-model" onClick=${() => go("#/ps/" + encodeURIComponent(pkey))}>${t("ps.of", { name: pm.short || pm.name })}${pm.why ? html` · <span class="warn">${t("ps.down")}</span>` : ""}</button>`}</div>
      <button class=${"pinb" + (d.pinned ? " on" : "")} aria-label=${t(d.pinned ? "unpin" : "pin")} title=${t(d.pinned ? "unpin" : "pin")} aria-pressed=${!!d.pinned} onClick=${pin}>${ic("pin", 20)}</button>
      ${pm && html`<button class="pinb gearb" aria-label=${t("ps.title")} title=${t("ps.title")} onClick=${() => go("#/ps/" + encodeURIComponent(pkey))}>${GEAR}</button>`}</div>
    ${d.tabwarn && html`<div class="vline warn">${ic("info", 14)}<span>${t("ps.tabwarn", { its: pm.name })}</span></div>`}
    ${d.tagset && (d.tagset.length > 0 || d.tags_n > 0) && html`<${TagBar} set=${d.tagset} sel=${sel} top=${top} all=${tagsOf.size} onSel=${setSel} onTop=${setTop} pkey=${d.tags_n != null ? pkey : null}/>`}
    <${Find} pkey=${pkey}>
    ${d.tag_job && html`<div class="dim small tidy-run">${ic("auto", 14)} ${tagJob(d.tag_job)}</div>`}
    ${(waits > 0 || mineF.length > 0) && html`<section class="zone-mine"><h3>${dot("attn")}${t("proj.waits", { n: waits })}</h3>
      ${mineF.map((e) => e.req ? html`<${Req} key=${e.key} r=${e.req} stt=${d.stt} showProject=${false}/>`
        : html`<${Mine} key=${e.key} r=${Object.assign({ reset: d.reset }, e.mine)} now=${now} onGot=${gone} stt=${d.stt} showProject=${false}/>`)}</section>`}
    ${liveF.length > 0 && html`<section class="zone-run"><h3>${dot("work")}${t("proj.live", { n: liveF.length })}</h3><div class="list">${liveF.map((r) => html`<${RunRow} key=${r.sid} r=${r} now=${now} onBg=${onBg} onTags=${onTags} showProject=${false}/>`)}</div></section>`}
    ${todayF.length > 0 && html`<h3>${t("proj.today")}</h3><div class="list">${todayF.map((r) => html`<${BoardRow} key=${r.sid} r=${r} now=${now} onBg=${onBg} onTags=${onTags}/>`)}</div>`}
    ${!waits && !mineF.length && !liveF.length && !todayF.length && !(sel && earlierF.length) && html`<div class="empty small">${t("proj.nothing")}</div>`}
    ${earlierF.length > 0 && html`<h3 class="toggle" role="button" tabindex="0" aria-expanded=${more} onClick=${() => setMore(!more)} onKeyDown=${keyTap(() => setMore(!more))}>${t(d.earlier_more ? "proj.earlier.more" : "proj.earlier", { n: earlierF.length })} <span class=${"chev" + (more || sel ? " open" : "")}>${ic("chev", 14)}</span></h3>
      ${(more || sel) && html`<div class="list">${earlierF.map((x) => html`<${SwipeRow} key=${x.sid} what="task" acts=${[{ ic: "tag", label: t("row.tags"), on: () => onTags(x.sid) }]}><button class="item brow rest" onClick=${() => go("#/s/" + x.sid)}>
        <div class="item-h"><b><span class="st-ic chk">${ic("check", 14)}</span>${x.driven ? html`<span class="st-ic">${ic("phone", 14)}</span>` : ""}${x.title}</b><span class="meta"><span class="dim nowrap">${agoShort(x.last)}</span></span></div>
        ${x.line || x.open || (x.tags && x.tags.length > 0) ? html`<div class="ln">${tagChips(x.tags)}${x.line || (x.open ? t("open.mac") : "")}</div>` : ""}</button></${SwipeRow}>`)}</div>`}`}
    ${(more || sel) && d.earlier_more && html`<button class="link center more-b" onClick=${() => setLim(lim + 40)}>${t("proj.more", { n: 40 })}</button>`}
    </${Find}>
    <div class="stick"><button class="btn wide" onClick=${() => go("#/new?pkey=" + encodeURIComponent(pkey))}>${t("project.new")}</button></div>
    ${bgFor && html`<${BgSheet} sid=${bgFor} fixed=${true} onClose=${closeBg}/>`}
    ${tagFor && html`<${TagPick} sid=${tagFor.sid} info=${tagFor.info} onDone=${reload} onClose=${closeTag}/>`}
  </div>`;
}

// the new-task form picks with the app's own lists, not native <select>s: in Telegram on Android the project list
// would not let the owner pick (2026-10-21), and the 30-s poll reorders projects (what needs you first), so the rows
// could move under the finger — a list is frozen while it is open. The form starts on the project last started here,
// never on whatever needs you first: that is how a "have a look" went to the wrong project (2026-10-21)
const LAST_NEW = {
  get() { try { return localStorage.getItem("pult.newPkey") || ""; } catch (e) { return ""; } },
  set(k) { try { localStorage.setItem("pult.newPkey", k); } catch (e) {} },
};

// a project's folder under its title (the owner, 2026-12-07): a project made from the phone has a title in words and a
// folder in Latin — "Garden notes" lives in garden_notes — and the folder is the name VS Code, the terminal and Claude
// use. Said only when it differs from the title, so a project named after its folder keeps one line
const folderOf = (x) => {
  const f = (x.path || "").replace(/[\\/]+$/, "").split(/[\\/]/).pop() || "";
  return f && f.toLowerCase() !== (x.name || "").toLowerCase() ? f : "";
};

function ProjectPick({ projects, cur, onPick, onClose, create }) {
  return html`<div class="backdrop" onClick=${onClose}></div><div class="card pick tall fixed">
    <div class="q-t pick-h">${t("new.pick.title")}<button class="x" aria-label=${t("close")} onClick=${onClose}>${ic("x", 18)}</button></div>
    ${create && html`<button class="opt add" onClick=${() => { onClose(); go("#/newproject"); }}>${t("np.create")}</button>`}
    ${projects.map((x) => html`<button key=${x.pkey} class=${"opt" + (x.pkey === cur ? " on" : "")} onClick=${() => onPick(x.pkey)}>${x.name}${x.pinned ? html`<i class="opt-pin">${ic("pin", 14)}</i>` : ""}${folderOf(x) ? html`<span class="dim pdir">${folderOf(x)}</span>` : ""}</button>`)}</div>`;
}

// who does a task (stage M, step 7.2; Q143): the project's model — Claude, Codex, or another vendor's model inside Claude
// Code; it is changed on the project's settings page, not per task. Codex (M4.1) — its own agent, no key: right after
// Claude; a computer before stage M, step 2 sends none: Claude only
const vendorsOf = (d) => (d.codex ? [{ id: "codex", name: "Codex", own: true, key: d.codex.ok, why: d.codex.why, models: d.codex.models || [],
  efforts: d.codex.efforts || {}, effort: d.codex.effort || {} }] : []).concat(d.vendors || []);
const whoSub = (v) => (v.own ? (v.key ? t("who.codex.row", { m: codexModel(v.models[0]) || t("who.codex.model") }) : t(v.why === "version" ? "who.codex.version" : "who.codex.missing"))
  : v.local ? (v.key ? t("who.local.row", { m: v.models[0] }) : t("who.local.off")) : v.key ? t("who.inside", { m: v.models[0] }) : t("who.nokey"));
const whoGo = (v) => (v.own ? t(v.why === "version" ? "who.codex.go.version" : "who.codex.go") : v.local ? t("who.local.go") : t("who.nokey.go", { name: v.name }));

// a new project's model (Q147): the model of new projects from Settings, or another picked here
function WhoPick({ vendors, cur, onPick, onClose }) {
  const row = (id, name, sub, off) => html`<button key=${id} class=${"opt" + (id === cur ? " on" : "") + (off ? " vo-off" : "")} onClick=${() => onPick(id)}>${name}<span class="dim">${sub}</span></button>`;
  return html`<div class="backdrop" onClick=${onClose}></div><div class="card pick tall fixed who">
    <div class="q-t pick-h">${t("np.who")}<button class="x" aria-label=${t("close")} onClick=${onClose}>${ic("x", 18)}</button></div>
    ${row("claude", "Claude", t("who.claude"), false)}
    ${vendors.map((v) => row(v.id, v.name, whoSub(v), !v.key))}
    <div class="dim small">${t("np.who.about")}</div></div>`;
}
// a Codex task's model and level of effort, in words: "GPT-5.6-Sol · Много"; nothing picked — its default level
const codexText = (v, model, effort) => {
  const m = model || v.models[0];
  if (!m) return t("who.codex.model");
  const e = effort || (v.effort && v.effort[m]);
  return codexModel(m) + (e ? " · " + effortName(e) : "");
};
function VendorModels({ v, cur, onPick, onClose }) {
  return html`<div class="backdrop" onClick=${onClose}></div><div class="card pick tall fixed">
    <div class="q-t pick-h">${v.local ? t("vend.local.model") : t("vend.model.pick", { name: v.name })}<button class="x" aria-label=${t("close")} onClick=${onClose}>${ic("x", 18)}</button></div>
    ${v.models.map((m) => html`<button key=${m} class=${"opt" + (m === (cur || v.models[0]) ? " on" : "")} onClick=${() => onPick(m)}>${m}</button>`)}</div>`;
}

function NewTask({ pkey }) {
  const [d, err] = useLive(() => api("projects"), [], () => false);
  const [p, setP] = useState(pkey || "");
  const [text, setText, forget] = useDraft("new");
  const [busy, setBusy] = useState(false);
  const [model, setModel] = useState("");
  const [effort, setEffort] = useState("");
  const [sheet, setSheet] = useState(null);         // {k: "project", list} — the list as it was when opened — or {k: "model"}
  const a = useAttach();
  const v = useRecorder((w) => setText((c) => (c ? c.replace(/\s+$/, "") + " " : "") + w), "new");
  useEffect(() => { const d = drafts.take("new"); if (d) setText((c) => (c ? c + " " : "") + d); }, []);
  useEffect(() => {
    const last = LAST_NEW.get();
    if (d && !p && last && d.projects.some((x) => x.pkey === last)) setP(last);
  }, [d]);
  if (!d) return html`<${Loading} err=${err}/>`;
  const cur = d.projects.find((x) => x.pkey === p);
  const vendors = vendorsOf(d);
  const byId = (id) => vendors.find((v) => v.id === id);
  // the project's model does the task (Q143); a computer before 7.2 says who as its default
  const whoNow = (cur && (cur.model || cur.who)) || "claude";
  const vend = whoNow === "claude" ? null : byId(whoNow);
  const send = async () => {
    setBusy(true);
    try {
      // the model the form showed: if the project's changed meanwhile, the computer says so instead of starting it
      const r = await apiOnce("new", { pkey: p, text, files: a.payload(), model, effort, vendor: whoNow });   // one task, not two (FE3)
      forget(); LAST_NEW.set(p); haptic("success"); go("#/s/" + r.sid, true);
    }
    catch (e) { alertBox(e.message); }
    setBusy(false);
  };
  const close = () => setSheet(null);
  return html`<div class="form"><h2>${t("new.title")}</h2>
    <label class="lbl">${t("new.project")}</label>
    <button class=${"field" + (p ? "" : " empty")} onClick=${() => setSheet({ k: "project", list: d.projects.filter((x) => !x.hidden) })}>
      <span>${p ? (cur ? cur.name : p) : t("new.pick")}${cur && folderOf(cur) ? html`<i class="dim pdir">${folderOf(cur)}</i>` : ""}</span><span class="dim">${ic("down", 18)}</span></button>
    <label class="lbl">${t("new.what")}</label>
    <textarea ref=${plainField} rows="6" placeholder=${vend ? t("new.placeholder.who", { name: vend.name }) : t("new.placeholder")} value=${text} onKeyDown=${sendKey(() => { if (!busy && p && (text.trim() || a.files.length)) send(); }, setText)} onInput=${(e) => setText(e.target.value)} onPaste=${a.paste} onDragOver=${a.over} onDrop=${a.dropIn}/>
    <${Thumbs} a=${a}/>
    <${Attach} a=${a} disabled=${busy} wide=${true} keep=${{ k: "new", text }}/>
    ${d.stt ? html`<${Mic} v=${v} disabled=${busy} wide=${true}/>` : ""}
    ${vendors.length > 0 && html`<label class="lbl">${t("who.title")}</label>
    <button class="field who-f" disabled=${!p} onClick=${() => go("#/ps/" + encodeURIComponent(p))}>
      <span>${vend ? vend.name : "Claude"}<i class="dim vf-sub"> · ${p && cur ? t("who.project", { p: q(cur.name) }) : t("who.claude")}</i></span><span class="dim">${ic("chev", 18)}</span></button>
    ${vend && !vend.key && html`<div class="pick-why">${whoGo(vend)}</div>`}`}
    <label class="lbl">${vend ? (vend.local ? t("vend.local.model") : t("vend.model.pick", { name: vend.name })) : t("model.pick")}</label>
    <button class="field" onClick=${() => setSheet({ k: "model" })}>
      <span>${vend && vend.own ? codexText(vend, model, effort) : vend ? model || vend.models[0] : choiceText(model, effort, d.choice, d.cc_models)}</span><span class="dim">${ic("down", 18)}</span></button>
    <button class="btn wide" disabled=${busy || !p || (!text.trim() && !a.files.length)} onClick=${send}>${t("new.start")}</button>
    <div class="dim small">${vend ? (vend.own ? t("new.about.codex") : vend.local ? t("new.about.local") : t("new.about.vendor", { name: vend.name })) : t("new.about")}</div>
    ${sheet && sheet.k === "project" && html`<${ProjectPick} projects=${sheet.list} cur=${p} create=${d.create} onClose=${close} onPick=${(k) => { if (k !== p) { setModel(""); setEffort(""); } setP(k); haptic("success"); close(); }}/>`}
    ${sheet && sheet.k === "model" && vend && vend.own && html`<div class="backdrop" onClick=${close}></div><div class="card pick tall fixed">
      <div class="q-t pick-h">${t("vend.model.pick", { name: vend.name })}<button class="x" aria-label=${t("close")} onClick=${close}>${ic("x", 18)}</button></div>
      <${CodexCols} v=${vend} model=${model} effort=${effort} onPick=${(c) => {
        if ("model" in c) { setModel(c.model); if (effort && !((vend.efforts || {})[c.model] || []).includes(effort)) setEffort(""); }
        if ("effort" in c) setEffort(c.effort);
        haptic("success"); }}/></div>`}
    ${sheet && sheet.k === "model" && !(vend && vend.own) && (vend ? html`<${VendorModels} v=${vend} cur=${model} onClose=${close} onPick=${(m) => { setModel(m); haptic("success"); close(); }}/>`
      : html`<${ChoicePick} model=${model} effort=${effort} def=${d.choice} models=${d.cc_models} onClose=${close}
      onPick=${(c) => { if ("model" in c) setModel(c.model); if ("effort" in c) setEffort(c.effort); haptic("success"); }}/>`)}
  </div>`;
}

// ---------- a new project (stage S) ----------
// A folder on the computer for something Claude hasn't worked on yet. The folder's name follows the title (the
// computer turns it into Latin — one rule for the app and the daemon) until the owner edits it; the place is picked
// level by level inside the home folder; three ways to begin. The computer checks everything again on "Create".

const HOWS = ["empty", "describe", "clone"];
const STEPS = { receive: "np.step.receive", resolve: "np.step.resolve", files: "np.step.files" };

function FolderPick({ start, onPick, onClose }) {
  const [d, setD] = useState(null);
  const [err, setErr] = useState(null);
  const load = (args) => api("dirs", args).then((x) => { setD(x); setErr(null); }).catch((e) => setErr(e.message));
  useEffect(() => { load(start ? { path: start } : {}); }, []);
  return html`<div class="backdrop" onClick=${onClose}></div><div class="card pick tall fixed">
    <div class="q-t pick-h"><span class="path">${d ? d.show : "…"}</span><button class="x" aria-label=${t("close")} onClick=${onClose}>${ic("x", 18)}</button></div>
    ${err && html`<div class="pick-why">${err}</div>`}
    ${d && html`<button class="btn wide" onClick=${() => onPick(d)}>${t("np.pick.here")}</button>
      ${d.up && html`<button class="opt up" onClick=${() => load({ path: d.up })}>${ic("up", 16)} ${t("np.pick.up")}</button>`}
      ${d.dirs.map((n) => html`<button key=${n} class="opt" onClick=${() => load({ path: d.path, into: n })}>${ic("folder", 16)} ${n}</button>`)}
      ${!d.dirs.length && html`<div class="dim small">${t("np.pick.none")}</div>`}`}
  </div>`;
}

function NewProject() {
  const [d] = useLive(() => api("projects"), [], () => false);       // only for the microphone: shown with a key
  const [title, setTitle, noTitle] = useDraft("np.title");      // the form's words stay until it is sent (FE4)
  const [name, setName] = useState("");
  const [edited, setEdited] = useState(false);       // the owner typed the folder's name: it no longer follows the title
  const [place, setPlace] = useState(null);           // {path, show, tabs}
  const [how, setHow] = useState("empty");
  const [about, setAbout, noAbout] = useDraft("np.about");
  const [link, setLink, noLink] = useDraft("np.link");
  const [text, setText, noText] = useDraft("np.text");
  const [model, setModel] = useState("");
  const [effort, setEffort] = useState("");
  const [who, setWho] = useState(null);               // the project's model; null — the model of new projects (Q147)
  const [sheet, setSheet] = useState(null);           // "dir" | "model" | "who"
  const [busy, setBusy] = useState(false);
  const [job, setJob] = useState(null);               // a clone in progress: {step, sec}
  const a = useAttach();
  const howRef = useRef(how);
  howRef.current = how;
  const add = (set) => (w) => set((c) => (c ? c.replace(/\s+$/, "") + " " : "") + w);
  const v = useRecorder((w) => (howRef.current === "describe" ? add(setAbout) : add(setText))(w));
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  // the default place until the owner picks one: a reconnect put the default back over their choice (review 2026-10-27, П8)
  useEffect(() => {
    const dflt = () => api("dirs").then((x) => setPlace((p) => p || x)).catch(() => {});
    if (conn.ready) dflt();
    return on("ready", dflt);
  }, []);
  useEffect(() => {                                    // the folder's name, as the computer will make it
    if (edited) return;
    const src = how === "clone" ? link : "";
    if (!title.trim() && !src.trim()) { setName(""); return; }
    const timer = setTimeout(() => api("folder", { title, link: src }).then((r) => alive.current && !edited && setName(r.name)).catch(() => {}), 300);
    return () => clearTimeout(timer);
  }, [title, link, how, edited]);
  const finish = (r) => {
    [noTitle, noAbout, noLink, noText].forEach((f) => f());
    haptic("success");
    if (r.git === false) alertBox(t("np.nogit"));
    if (r.busy) alertBox(r.busy);            // the project is made; its first turn has no place yet (0.18.6)
    go(r.sid ? "#/s/" + r.sid : "#/p/" + encodeURIComponent(r.pkey), true);
  };
  const watch = (job) => new Promise((ok, no) => {
    const tick = () => api("job", { job }).then((j) => {
      if (!alive.current) return ok(null);
      if (j.state === "run") { setJob(j); setTimeout(tick, 1000); }
      else if (j.state === "done") ok(j);
      else no(new Error(j.error));
    }).catch(no);
    tick();
  });
  const create = async (big = false) => {
    setBusy(true);
    try {
      let r = await api("create", { title, name, parent: place && place.path, how, about, link, text, files: a.payload(), model, effort, big, vendor: whoId });
      if (r.big) {
        setBusy(false);
        if (await confirmBox(t("np.big", { mb: r.big }))) return create(true);
        return;
      }
      if (r.job) r = await watch(r.job);
      if (r) finish(r);
    }
    catch (e) { alertBox(e.message); }
    if (alive.current) { setBusy(false); setJob(null); }
  };
  const ready = !busy && place && name.trim() && (title.trim() || how === "clone") && (how !== "describe" || about.trim()) && (how !== "clone" || link.trim());
  const step = job && job.step ? t(STEPS[job.step[0]], { p: job.step[1] }) : "";
  const close = () => setSheet(null);
  const vendors = d ? vendorsOf(d) : [];
  const whoId = who || (d && vendors.some((v) => v.id === d.vendor_all && v.key) ? d.vendor_all : "claude");
  const vend = whoId === "claude" ? null : vendors.find((v) => v.id === whoId);
  // another company's model gets the project's code: said before it is picked
  const pickWho = async (id) => {
    const v = vendors.find((x) => x.id === id);
    if (v && !v.key) return alertBox(whoGo(v));
    if (v && !v.local && id !== whoId && !(await confirmBox(t(v.own ? "np.who.codex" : "np.who.cloud", { name: v.name })))) return;
    setWho(id); setModel(""); setEffort(""); haptic("success"); close();
  };
  return html`<div class="form"><h2>${t("np.title")}</h2>
    <label class="lbl">${t("np.name")}</label>
    <input ref=${plainField} value=${title} placeholder=${t("np.name.ph")} onInput=${(e) => setTitle(e.target.value)}/>
    <label class="lbl">${t("np.folder")}</label>
    <input ref=${plainField} class="mono" value=${name} placeholder=${t("np.folder.ph")} onInput=${(e) => { setEdited(true); setName(e.target.value.trim()); }}/>
    <label class="lbl">${t("np.where")}</label>
    <button class="field" onClick=${() => setSheet("dir")}><span class="path">${place ? place.show : "…"}</span><span class="dim">${ic("down", 18)}</span></button>
    ${place && place.tabs === false && html`<div class="dim small np-hint">${t("np.notabs")}</div>`}
    ${vendors.length > 0 && html`<label class="lbl">${t("np.who")}</label>
    <button class="field" onClick=${() => setSheet("who")}>
      <span>${vend ? vend.name : "Claude"}<i class="dim vf-sub"> · ${vend ? (vend.own ? codexModel(vend.models[0]) || t("who.codex.model") : vend.models[0]) : t("who.claude")}</i></span><span class="dim">${ic("down", 18)}</span></button>`}
    <label class="lbl">${t("np.how")}</label>
    ${HOWS.map((h) => html`<button key=${h} class=${"opt" + (how === h ? " on" : "")} onClick=${() => setHow(h)}>${t("np." + h)}<span class="dim">${t("np." + h + ".about")}</span></button>`)}
    ${how === "clone" && html`<label class="lbl">${t("np.link")}</label>
      <input ref=${plainField} type="url" inputmode="url" value=${link} placeholder="https://github.com/…" onInput=${(e) => setLink(e.target.value)}/>`}
    ${how === "describe" ? html`<label class="lbl">${t("np.about")}</label>
      <textarea ref=${plainField} rows="5" placeholder=${t("np.about.ph")} value=${about} onInput=${(e) => setAbout(e.target.value)}/>`
    : html`<label class="lbl">${t("np.task")}</label>
      <textarea ref=${plainField} rows="4" placeholder=${vend ? t("new.placeholder.who", { name: vend.name }) : t("new.placeholder")} value=${text} onInput=${(e) => setText(e.target.value)} onPaste=${a.paste} onDragOver=${a.over} onDrop=${a.dropIn}/>
      <${Thumbs} a=${a}/><${Attach} a=${a} disabled=${busy} wide=${true} keep=${{}}/>`}
    ${d && d.stt && html`<${Mic} v=${v} disabled=${busy} wide=${true}/>`}
    ${(how === "describe" || text.trim() || a.files.length > 0) && html`<label class="lbl">${vend ? (vend.local ? t("vend.local.model") : t("vend.model.pick", { name: vend.name })) : t("model.pick")}</label>
      <button class="field" onClick=${() => setSheet("model")}>
        <span>${vend && vend.own ? codexText(vend, model, effort) : vend ? model || vend.models[0] : choiceText(model, effort, d && d.choice, d && d.cc_models)}</span><span class="dim">${ic("down", 18)}</span></button>`}
    <button class="btn wide" disabled=${!ready} onClick=${() => create()}>${busy ? (job ? t("np.cloning") + (step ? " · " + step : "") + " · " + dur(job.sec) : "…") : t("np.go")}</button>
    <div class="dim small">${t("np.help")}</div>
    ${sheet === "dir" && html`<${FolderPick} start=${place && place.path} onClose=${close} onPick=${(x) => { setPlace(x); haptic("success"); close(); }}/>`}
    ${sheet === "who" && html`<${WhoPick} vendors=${vendors} cur=${whoId} onPick=${pickWho} onClose=${close}/>`}
    ${sheet === "model" && vend && vend.own && html`<div class="backdrop" onClick=${close}></div><div class="card pick tall fixed">
      <div class="q-t pick-h">${t("vend.model.pick", { name: vend.name })}<button class="x" aria-label=${t("close")} onClick=${close}>${ic("x", 18)}</button></div>
      <${CodexCols} v=${vend} model=${model} effort=${effort} onPick=${(c) => {
        if ("model" in c) { setModel(c.model); if (effort && !((vend.efforts || {})[c.model] || []).includes(effort)) setEffort(""); }
        if ("effort" in c) setEffort(c.effort);
        haptic("success"); }}/></div>`}
    ${sheet === "model" && vend && !vend.own && html`<${VendorModels} v=${vend} cur=${model} onClose=${close} onPick=${(m) => { setModel(m); haptic("success"); close(); }}/>`}
    ${sheet === "model" && !vend && html`<${ChoicePick} model=${model} effort=${effort} def=${d && d.choice} models=${d && d.cc_models} onClose=${close}
      onPick=${(c) => { if ("model" in c) setModel(c.model); if ("effort" in c) setEffort(c.effort); haptic("success"); }}/>`}
  </div>`;
}

export { NewProject, NewTask, Project, Projects };
