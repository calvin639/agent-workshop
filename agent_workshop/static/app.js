"use strict";
// Agent Workshop page. Plain JS, no build step. Polls the local server.

const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const BUCKETS = [
  ["needs_input", "Needs input"],
  ["in_progress", "In progress"],
  ["done", "Done"],
  ["closed", "Closed"],
];

const state = {
  tab: "sessions",
  meta: null,
  sessions: [],
  selected: localGet("selected"),
  layout: null,
  renaming: null,
  listHold: 0, // keep rows in place through a click, so a double click lands
  showScreen: localGet("screenOpen") === "1",
  screenHeight: Number(localGet("screenHeight")) || 240,
  replyHeight: Number(localGet("replyHeight")) || 54,
  showArchived: false,
  search: "",
  listQuery: "", // the search the current session rows were scored against
  closedLimit: 15,
  rowBusy: new Set(), // sessions with a stop or restart in flight
  closedFolded: localGet("closedFolded") === "1",
  lastNeeds: new Set(),
  filesWs: null,
  filesPath: "",
};

function localGet(k) { try { return localStorage.getItem("ac." + k); } catch { return null; } }
function localSet(k, v) { try { localStorage.setItem("ac." + k, v); } catch { /* private mode */ } }

async function api(method, path, body) {
  const opts = { method, headers: {} };
  if (method !== "GET") opts.headers["X-Agent-Workshop"] = "1";
  if (body !== undefined) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const r = await fetch(path, opts);
  if (r.status === 401) { location.href = "/login"; throw new Error("login required"); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function banner(msg) {
  const b = $("#banner");
  b.hidden = !msg;
  b.textContent = msg || "";
  if (msg) setTimeout(() => { if (b.textContent === msg) b.hidden = true; }, 8000);
}

async function act(fn) {
  try { return await fn(); } catch (e) { banner(e.message); }
}

function ago(epoch) {
  if (!epoch) return "";
  const s = Math.max(0, Date.now() / 1000 - epoch);
  if (s < 60) return `${Math.floor(s)}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}
const fmtTok = (n) => (n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "k" : String(n || 0));
const shortModel = (m) => (m || "").replace(/^claude-/, "");
// Sidebar badge: the model's first letter in a coloured circle; Fable gets a star.
function modelBadge(m) {
  const name = shortModel(m);
  if (!name) return "";
  const fam = name.split("-")[0].toLowerCase();
  const cls = ["opus", "sonnet", "haiku", "fable"].includes(fam) ? fam : "other";
  return `<span class="mb ${cls}" title="${esc(name)}">${cls === "fable" ? '<svg viewBox="0 0 24 24"><path d="M12 1l3.1 7.2 7.9.7-6 5.2 1.8 7.7L12 17.6 5.2 21.8 7 14.1 1 8.9l7.9-.7z"/></svg>' : ""}<b>${esc((name[0] || "?").toUpperCase())}</b></span>`;
}

// ── tabs ──────────────────────────────────────────────────────────────────
function showTab(name) {
  state.tab = name;
  localSet("tab", name);
  document.querySelectorAll("#tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("on", t.id === "tab-" + name));
  if (name === "todos") loadTodos();
  if (name === "grill") loadGrills();
  if (name === "prs") loadPrs();
  if (name === "github") { loadRuns(); loadNotes(); }
  if (name === "machines") loadMachines();
  if (name === "skills") loadSkills();
  if (name === "files") loadFiles();
  if (name === "usage") { loadUsage(); checkPlan(); }
}
$("#tabs").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) showTab(b.dataset.tab); });

// ── sessions ──────────────────────────────────────────────────────────────
async function pollSessions() {
  try {
    const q = state.search;
    const data = await api("GET", "/api/sessions" + (q ? "?q=" + encodeURIComponent(q) : ""));
    if (q !== state.search) return; // typed on while this was in flight
    state.sessions = data.sessions;
    state.listQuery = q;
    if (data.default_agent) state.meta.default_agent = data.default_agent;
    $("#pulse").classList.remove("stale");
    if (!data.mux.launcher) banner("Neither Herdr nor tmux is installed, so the workshop can show sessions but not start or reply to them. brew install herdr");
    notifyNeeds();
    renderList();
    renderDetail();
  } catch (e) {
    $("#pulse").classList.add("stale");
  }
}

function notifyNeeds() {
  const needs = state.sessions.filter((s) => s.bucket === "needs_input" && !s.archived);
  const badge = $("#needs-badge");
  badge.hidden = !needs.length;
  badge.textContent = needs.length;
  document.title = needs.length ? `(${needs.length}) Agent Workshop` : "Agent Workshop";
  const now = new Set(needs.map((s) => s.id));
  if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
    for (const s of needs) {
      if (!state.lastNeeds.has(s.id)) new Notification("Agent needs input", { body: `${s.title}\n${s.question?.text || ""}`, tag: s.id });
    }
  }
  state.lastNeeds = now;
}

function renderList() {
  const rows = state.sessions.filter((s) => state.showArchived || !s.archived);
  const counts = Object.fromEntries(BUCKETS.map(([b]) => [b, 0]));
  state.sessions.filter((s) => !s.archived).forEach((s) => counts[s.bucket]++);
  $("#counts").innerHTML = BUCKETS.map(([b, label]) => `<span class="count"><span class="pill b-${b}"></span> ${counts[b]} ${label.toLowerCase()}</span>`).join("");
  if (state.listQuery) {
    const hits = rows.filter((s) => s.score > 0).sort((a, b) => b.score - a.score || b.updated - a.updated);
    return setList(hits.map(sessionRow).join("") || `<div class="empty">No chats match.</div>`);
  }
  let html = "";
  for (const [b, label] of BUCKETS) {
    const isClosed = b === "closed";
    let group = rows.filter((s) => s.bucket === b && !(isClosed && s.archived));
    const archivedCount = isClosed ? state.sessions.filter((s) => s.archived).length : 0;
    if (!group.length && !archivedCount) continue;
    const total = group.length;
    const folded = b === "closed" && state.closedFolded;
    if (b === "closed") group = folded ? [] : group.slice(0, state.closedLimit);
    const fold = b === "closed" ? ` id="fold-closed" role="button" aria-expanded="${!folded}" title="${folded ? "Show" : "Hide"} closed sessions"` : "";
    html += `<div class="group-title"${fold}><span class="pill b-${b}"></span>${label} · ${total}${b === "closed" ? `<span class="chev">${folded ? "▸" : "▾"}</span>` : ""}</div>`;
    html += group.map(sessionRow).join("");
    if (b === "closed" && !folded && total > group.length) html += `<div class="note"><a href="#" id="more-closed">Show ${total - group.length} more</a></div>`;
    if (isClosed && !folded && archivedCount) {
      html += `<label class="small archived-toggle"><input type="checkbox" id="show-archived" ${state.showArchived ? "checked" : ""}> Show archived · ${archivedCount}</label>`;
      html += rows.filter((s) => s.bucket === b && s.archived).map(sessionRow).join("");
    }
  }
  setList(html || `<div class="empty">No Claude sessions in the last two weeks.</div>`);
}

function setList(html) {
  if (state.renaming || Date.now() < state.listHold) return;
  $("#session-list").innerHTML = html;
}

function sessionRow(s) {
  const meta = [s.project, s.branch && `⎇ ${s.branch}`, ago(s.updated)].filter(Boolean).map(esc).join("</span><span>");
  return `<div class="srow ${s.id === state.selected ? "sel" : leaves(state.layout).includes(s.id) ? "open" : ""} ${s.bucket === "needs_input" ? "needs" : ""}" data-id="${esc(s.id)}">
    ${rowAction(s)}
    <div class="tr">${modelBadge(s.model)}<div class="t">${esc(s.title)}</div></div>
    <div class="m"><span>${meta}</span>${s.pr ? `<span>PR #${esc(s.pr.number)}</span>` : ""}${s.archived ? "<span>archived</span>" : ""}</div>
    ${s.question ? `<div class="q">${esc(s.question.text)}${s.question.detail ? " — " + esc(s.question.detail) : ""}</div>` : ""}
    ${state.listQuery && s.snippet ? `<div class="snip">${esc(s.snippet)}</div>` : ""}
  </div>`;
}

function rowAction(s) {
  const busy = state.rowBusy.has(s.id) ? " disabled" : "";
  if (s.pane_id) return `<button class="row-act pause" data-act="interrupt" title="Interrupt this agent and take back your last message to edit it"${busy}><svg viewBox="0 0 10 10"><rect x="1.5" y="1" width="2.5" height="8" rx=".5"/><rect x="6" y="1" width="2.5" height="8" rx=".5"/></svg></button>` + `<button class="row-act stop" data-act="close" title="Stop this agent"${busy}><svg viewBox="0 0 10 10"><rect x="1" y="1" width="8" height="8" rx="1"/></svg></button>`;
  if (s.no_transcript) return "";
  return `<button class="row-act play" data-act="resume" title="Restart this session with its full conversation"${busy}><svg viewBox="0 0 10 10"><path d="M2 1l7 4-7 4z"/></svg></button>`;
}

async function rowAct(id, action) {
  if (state.rowBusy.has(id)) return;
  state.rowBusy.add(id);
  renderList();
  let result;
  await act(async () => { result = await api("POST", `/api/sessions/${id}/${action}`, {}); });
  if (action === "interrupt" && result?.rewound) await editLastMessage(id);
  // A resumed agent takes a moment to show up as live.
  if (action === "resume") await new Promise((done) => setTimeout(done, 800));
  state.rowBusy.delete(id);
  await pollSessions();
}

let searchTimer;
$("#session-search").addEventListener("input", (e) => {
  state.search = e.target.value.trim();
  clearTimeout(searchTimer);
  searchTimer = setTimeout(pollSessions, 200);
});

let rowClick;
$("#session-list").addEventListener("click", (e) => {
  if (e.target.id === "more-closed") { e.preventDefault(); state.closedLimit += 50; state.listHold = 0; return renderList(); }
  if (e.target.closest("#fold-closed")) {
    state.closedFolded = !state.closedFolded;
    localSet("closedFolded", state.closedFolded ? "1" : "0");
    state.listHold = 0;
    return renderList();
  }
  const row = e.target.closest(".srow");
  const action = e.target.closest(".row-act");
  if (action) return rowAct(row.dataset.id, action.dataset.act);
  if (!row || e.target.closest("input") || e.detail > 1) return;
  clearTimeout(rowClick);
  rowClick = setTimeout(() => { state.listHold = 0; openInActive(row.dataset.id); }, 230);
});
$("#session-list").addEventListener("pointerdown", () => { state.listHold = Date.now() + 500; });
// Double click: on the name to rename the chat, anywhere else on the row to
// open it beside what's already open. The single click waits so it can't win.
$("#session-list").addEventListener("dblclick", (e) => {
  const row = e.target.closest(".srow");
  if (!row || e.target.closest("input, .row-act")) return;
  clearTimeout(rowClick);
  const name = e.target.closest(".t");
  if (name) startRename(row.dataset.id, name);
  else openSplit(row.dataset.id);
});
$("#session-list").addEventListener("change", (e) => {
  if (e.target.id !== "show-archived") return;
  state.showArchived = e.target.checked;
  state.listHold = 0;
  renderList();
});

function byId(id) { return state.sessions.find((s) => s.id === id); }
function current() { return byId(state.selected); }

// ── panes ─────────────────────────────────────────────────────────────────
// Open chats tile like Omarchy's windows: each new one halves the active pane,
// along that pane's longer side. A layout node is {id} or {dir, a, b}.
const views = new Map(); // session id -> { el, id, convoUpdated, showScreen, screenBusy }

function leaves(n) { return !n ? [] : n.id ? [n.id] : [...leaves(n.a), ...leaves(n.b)]; }
function swapLeaf(n, id, make) {
  if (n.id) return n.id === id ? make(n) : n;
  return { ...n, a: swapLeaf(n.a, id, make), b: swapLeaf(n.b, id, make) };
}
function dropLeaf(n, id) {
  if (n.id) return n.id === id ? null : n;
  const a = dropLeaf(n.a, id);
  const b = dropLeaf(n.b, id);
  return a && b ? { ...n, a, b } : a || b;
}

function loadLayout() {
  let layout = null;
  try { layout = JSON.parse(localGet("layout")); } catch { /* start fresh */ }
  if (!leaves(layout).length) layout = state.selected ? { id: state.selected } : null;
  if (!leaves(layout).includes(state.selected)) state.selected = leaves(layout)[0] || null;
  state.layout = layout;
}

function setLayout(layout, active) {
  state.layout = layout;
  state.selected = active;
  localSet("layout", JSON.stringify(layout));
  localSet("selected", active || "");
  syncPanes();
}

// Single click: show the chat in the active pane, or go to it if it's open.
function openInActive(id) {
  if (leaves(state.layout).includes(id)) return activate(id);
  const layout = state.layout ? swapLeaf(state.layout, state.selected, () => ({ id })) : { id };
  setLayout(layout, id);
}

// Double click: give the chat its own pane by halving the active one.
function openSplit(id) {
  if (leaves(state.layout).includes(id)) return activate(id);
  if (!state.layout) return setLayout({ id }, id);
  const { width, height } = views.get(state.selected).el.getBoundingClientRect();
  const dir = width >= height ? "row" : "col";
  setLayout(swapLeaf(state.layout, state.selected, (old) => ({ dir, a: old, b: { id } })), id);
}

function closePane(id) {
  const layout = dropLeaf(state.layout, id);
  setLayout(layout, state.selected === id ? leaves(layout).at(-1) || null : state.selected);
}

// The chat to switch to, in sidebar order: the next one waiting for you, or any open one if none is.
function nextChat(sessions, selected, dir) {
  const open = BUCKETS.filter(([b]) => b !== "closed").flatMap(([b]) => sessions.filter((s) => s.bucket === b && !s.archived));
  const waiting = open.filter((s) => s.bucket === "needs_input");
  const list = waiting.some((s) => s.id !== selected) ? waiting : open;
  const at = list.findIndex((s) => s.id === selected);
  const i = at < 0 ? (dir > 0 ? 0 : list.length - 1) : (at + dir + list.length) % list.length;
  return list[i]?.id;
}

// ⌥↑ / ⌥↓ switch chats. Captured, so the terminal and reply box don't take the keys first.
document.addEventListener("keydown", (e) => {
  if (!e.altKey || e.metaKey || e.ctrlKey || e.shiftKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
  if (state.tab !== "sessions" || $("#new-dialog").open) return;
  const id = nextChat(state.sessions, state.selected, e.key === "ArrowDown" ? 1 : -1);
  if (!id) return;
  e.preventDefault();
  e.stopPropagation();
  const box = $("#reply");
  if (box) stopDictation(box);
  openInActive(id);
  $("#reply")?.focus(); // ready for ⌘B
  $("#session-list .srow.sel")?.scrollIntoView({ block: "nearest" });
}, true);

function activate(id) {
  if (state.selected === id) return;
  state.selected = id;
  localSet("selected", id);
  views.forEach((v) => v.el.classList.toggle("active", v.id === id));
  renderList();
  renderComposer(current());
}

// Green under 50% of the context window, yellow to 70, orange to 85, red above;
// flashes once the next message is likely to trigger a compact.
function renderCtxBar(el, s) {
  if (!s || !s.context_tokens) { el.hidden = true; return; }
  const pct = Math.min(100, s.context_pct);
  const lvl = pct < 50 ? "ok" : pct < 70 ? "warn" : pct < 85 ? "high" : "full";
  const flash = pct >= (s.compact_at_pct || 92);
  el.hidden = false;
  el.className = `ctxbar lvl-${lvl}${flash ? " flash" : ""}`;
  el.title = `${s.context_tokens.toLocaleString()} tokens in context (${s.context_pct}%)${flash ? ": close to auto-compacting" : ""}`;
  el.innerHTML = `<b style="width:${pct}%"></b>`;
}

function viewFor(id) {
  if (views.has(id)) return views.get(id);
  const el = document.createElement("section");
  el.className = "pane";
  el.dataset.id = id;
  el.innerHTML = `
    <button class="pane-x" data-a="unpin" title="Close this panel. The agent keeps running." aria-label="Close panel">×</button>
    <div class="d-head">
      <div style="min-width:0">
        <div class="d-title" title="Double-click to rename"></div>
        <div class="d-meta"></div>
      </div>
      <div class="d-actions"></div>
    </div>
    <div class="d-body"><div class="convo"></div></div>
    <div class="d-question"></div>
    <div class="screen-panel" hidden>
      <button class="screen-bar" data-a="screen" aria-expanded="false"><i></i> Live terminal</button>
      <div class="screen-grip" title="Drag to resize" hidden></div>
      <div class="screen" style="height:${state.screenHeight}px" hidden><pre></pre></div>
    </div>
    <div class="ctxbar" hidden></div>`;
  const view = { el, id, convoUpdated: -1, showScreen: state.showScreen, screenBusy: false };
  views.set(id, view);
  return view;
}

function buildPanes(n) {
  if (n.id) return viewFor(n.id).el;
  const split = document.createElement("div");
  split.className = `split ${n.dir}`;
  split.append(buildPanes(n.a), buildPanes(n.b));
  return split;
}

// Moving a pane in the DOM loses its scroll position, so put that back.
function syncPanes() {
  const restores = [...views.values()].flatMap((v) => [".convo", ".screen"].map((sel) => {
    const el = $(sel, v.el);
    const top = el.scrollTop;
    const pin = pinBottom(el);
    return () => { el.scrollTop = top; pin(); };
  }));
  const open = leaves(state.layout);
  for (const id of views.keys()) if (!open.includes(id)) views.delete(id);
  const box = $("#panes");
  if (state.layout) box.replaceChildren(buildPanes(state.layout));
  else box.innerHTML = `<div class="empty">Pick a session on the left, or start a new one.</div>`;
  views.forEach((v) => v.el.classList.toggle("active", v.id === state.selected));
  restores.forEach((restore) => restore());
  renderList();
  renderDetail();
}

function renderDetail() {
  views.forEach((view) => renderPane(view, byId(view.id)));
  renderComposer(current());
}

function renderPane(view, s) {
  const el = view.el;
  const title = $(".d-title", el);
  if (!s) {
    title.textContent = "Not available yet";
    $(".d-meta", el).innerHTML = "";
    $(".d-actions", el).innerHTML = "";
    $(".d-actions", el).dataset.html = "";
    $(".ctxbar", el).hidden = true;
    return;
  }
  if (!$("input", title)) title.textContent = s.title;
  const ctxHot = s.context_pct >= 75 ? "hot" : "";
  $(".d-meta", el).innerHTML = [
    `<span><span class="pill b-${s.bucket}"></span> ${esc(BUCKETS.find((b) => b[0] === s.bucket)[1])}</span>`,
    s.project && `<span>${esc(s.project)}</span>`,
    s.branch && `<span>⎇ ${esc(s.branch)}</span>`,
    s.model && `<span>${esc(shortModel(s.model))}</span>`,
    s.context_tokens ? `<span class="ctx ${ctxHot}" title="${s.context_tokens.toLocaleString()} tokens in context">ctx <i><b style="width:${Math.min(100, s.context_pct)}%"></b></i> ${s.context_pct}%</span>` : "",
    s.pr && `<a href="${esc(s.pr.url)}" target="_blank" rel="noopener">PR #${esc(s.pr.number)}</a>`,
    s.pane_id ? `<span title="${s.backend === "herdr" ? "Open the Herdr app to see this pane" : "tmux attach -t " + esc(state.meta?.tmux_session || "agents")}">${esc(s.backend)} ${esc(s.pane_id)}${s.mux_state ? " · " + esc(s.mux_state) : ""}</span>` : s.live ? `<span>running in a plain terminal</span>` : "",
    `<span class="small">${esc(s.id.slice(0, 8))}</span>`,
  ].filter(Boolean).join("");
  const actions = [];
  actions.push(`<button data-a="rename">Rename</button>`);
  if (!s.live) actions.push(`<button data-a="resume" class="primary">Resume</button>`);
  actions.push(`<button data-a="archive">${s.archived ? "Unarchive" : "Archive"}</button>`);
  if (s.pane_id) actions.push(`<button data-a="interrupt">Interrupt</button>`);
  if (s.pane_id) actions.push(`<button data-a="close" class="warn">Stop agent</button>`);
  const actHtml = actions.join("");
  const actEl = $(".d-actions", el);
  if (actEl.dataset.html !== actHtml) { actEl.innerHTML = actHtml; actEl.dataset.html = actHtml; }

  renderQuestion(view, s);
  renderCtxBar($(".ctxbar", el), s);
  if (s.updated !== view.convoUpdated) loadConvo(view, s);
  if (s.pane_id && view.showScreen) loadScreen(view, s);
  const panel = $(".screen-panel", el);
  panel.hidden = !s.pane_id;
  $(".screen-bar", el).setAttribute("aria-expanded", view.showScreen);
  $(".screen-grip", el).hidden = $(".screen", el).hidden = !view.showScreen;
}

function renderQuestion(view, s) {
  const q = s.question;
  const key = q ? JSON.stringify(q) + s.pane_id : "";
  const el = $(".d-question", view.el);
  if (el.dataset.key === key) return;
  el.dataset.key = key;
  if (!q) { el.innerHTML = ""; return; }
  if (q.questions?.length && s.pane_id) {
    el.innerHTML = `<div class="question askq">${q.questions.map((x, qi) => `<fieldset data-qi="${qi}" data-multi="${x.multi ? 1 : 0}">
      ${x.header ? `<span class="qh">${esc(x.header)}</span>` : ""}<div class="qt">${esc(x.text)}${x.multi ? ` <span class="small">(pick any)</span>` : ""}</div>
      ${x.options.map((o, oi) => `<label class="qopt"><input type="${x.multi ? "checkbox" : "radio"}" name="q${qi}" value="${oi}"><span><b>${esc(o.label)}</b>${o.description ? `<div class="small">${esc(o.description)}</div>` : ""}</span></label>`).join("")}
    </fieldset>`).join("")}
    <div class="opts"><button class="primary" data-a="submit-answers">Submit answers</button></div>
    <div class="small" style="margin-top:6px">Submit replays the choices as keystrokes in the terminal. If it looks off, use the terminal panel and the arrow buttons below.</div></div>`;
    return;
  }
  const opts = (q.options || []).map((o, i) => `<button data-key="${i + 1}">${i + 1}. ${esc(o)}</button>`).join("");
  const permission = q.kind === "permission" || q.kind === "plan" || q.kind === "prompt";
  el.innerHTML = `<div class="question">
    <div class="qt">${esc(q.text)}</div>
    ${q.detail ? `<pre>${esc(q.detail)}</pre>` : ""}
    ${s.pane_id ? `<div class="opts">${opts}${permission ? `<button data-key="1">1 · Yes</button><button data-key="2">2 · Yes, don't ask again</button><button data-key="Escape">Esc · No</button>` : ""}</div>
    <div class="small" style="margin-top:6px">These send single keys to the terminal prompt. Check the terminal panel if unsure which option is which.</div>` : `<div class="small">Answer it in the terminal where this session runs.</div>`}
  </div>`;
}

// One input for every pane: it always talks to the active one.
function renderComposer(s) {
  const el = $("#d-composer");
  const mode = !s ? "none" : s.pane_id ? "pane" : s.live ? "external" : "closed";
  const key = `${mode}:${s?.id}`;
  if (el.dataset.key !== key) {
    const refocus = document.activeElement?.id === "reply";
    el.dataset.key = key;
    if (mode === "pane") {
      el.innerHTML = `<div class="composer">
        <div class="reply-grip" title="Drag up to make the box taller"></div>
        <textarea id="reply" style="height:${state.replyHeight}px"></textarea>
        <div class="keys">
          ${["Enter", "Escape", "Up", "Down", "Tab", "ShiftTab", "1", "2", "3", "y", "n", "CtrlC"].map((k) => `<button data-key="${k}">${{ Escape: "Esc", ShiftTab: "⇧Tab", CtrlC: "Ctrl-C", Up: "↑", Down: "↓" }[k] || k}</button>`).join("")}
          <button data-say="/wrapup" title="Run /wrapup: save this session's lessons to memory and propose skills">Wrap up</button>
          <span class="grow"></span><button id="mic" title="Dictate: speak instead of typing (⌘B)" aria-pressed="false" hidden>🎤</button><button class="primary" id="send">Send</button>
        </div></div>`;
      const ta = $("#reply");
      const draftKey = "draft." + s.id;
      ta.value = localGet(draftKey) || "";
      ta.addEventListener("input", () => localSet(draftKey, ta.value));
      ta.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && e.shiftKey && !e.isComposing) { e.preventDefault(); sendReply(); }
        else if ((e.metaKey || e.ctrlKey) && (e.key === "ArrowUp" || e.key === "ArrowDown") && !e.isComposing) { e.preventDefault(); recallSent(s.id, ta, e.key === "ArrowUp" ? -1 : 1); }
        else if (e.key.length === 1 && !e.metaKey && !e.ctrlKey) histPos.delete(s.id); // typing starts a fresh draft
      });
      setupMic(ta, draftKey);
      setupPaste(ta);
      if (refocus) ta.focus();
    } else if (mode === "external") {
      el.innerHTML = `<div class="note">This session runs in a plain terminal, so you can watch it here but not type into it. Sessions started in Herdr or from this console can be controlled here; to take this one over, quit it there and press Resume.</div>`;
    } else if (mode === "closed") {
      el.innerHTML = `<div class="note">The process has ended. The conversation is still readable. Press Resume to continue it from here.</div>`;
    } else {
      el.innerHTML = "";
    }
  }
  const ta = $("#reply");
  if (ta) ta.placeholder = `Reply to ${s.title}. Shift+Enter sends · Enter for a new line · ⌘↑/↓ recalls sent messages`;
}

// Dictation: the mic button types what you say into the reply box (browser speech recognition).
const dictations = new Map(); // textarea -> stop function while recording
// Sending ends dictation: abort so late speech results can't refill a box that was just cleared.
function stopDictation(ta) { dictations.get(ta)?.(); }
function setupMic(ta, draftKey, btn = $("#mic")) {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!btn || !SR) return; // unsupported browser: the button stays hidden
  btn.hidden = false;
  let rec = null;
  const stop = () => { if (rec) rec.stop(); };
  dictations.set(ta, () => { if (rec) rec.abort(); });
  btn.addEventListener("click", () => {
    if (rec) return stop();
    rec = new SR();
    rec.continuous = true;
    rec.interimResults = true;
    rec.lang = navigator.language || "en-US";
    const base = ta.value;
    const sep = base && !/\s$/.test(base) ? " " : "";
    let finalText = "";
    rec.onresult = (e) => {
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const t = e.results[i][0].transcript;
        if (e.results[i].isFinal) finalText += t; else interim += t;
      }
      ta.value = base + sep + (finalText + interim).trimStart();
      if (draftKey) localSet(draftKey, ta.value);
    };
    rec.onerror = (e) => { if (e.error === "not-allowed") alert("Microphone access was blocked. Allow it in your browser's site settings."); };
    rec.onend = () => { rec = null; btn.classList.remove("rec"); btn.setAttribute("aria-pressed", "false"); ta.focus(); };
    rec.start();
    btn.classList.add("rec");
    btn.setAttribute("aria-pressed", "true");
  });
}

// Cmd/Ctrl+Up/Down in the reply box steps through what you sent to this chat, like rlwrap.
// Your unsent draft is kept and comes back when you step down past the newest message.
const histPos = new Map(); // session id -> {i, draft} while browsing
function sentHistory(id) { try { return JSON.parse(localGet("hist." + id) || "[]"); } catch { return []; } }
function rememberSent(id, text) {
  const h = sentHistory(id).filter((t) => t !== text);
  h.push(text);
  localSet("hist." + id, JSON.stringify(h.slice(-50)));
  histPos.delete(id);
}
function recallSent(id, ta, dir) {
  const h = sentHistory(id);
  const pos = histPos.get(id) || { i: h.length, draft: ta.value };
  const i = Math.max(0, Math.min(h.length, pos.i + dir));
  if (!h.length || i === pos.i) return;
  pos.i = i;
  histPos.set(id, pos);
  ta.value = i === h.length ? pos.draft : h[i];
  if (i === h.length) histPos.delete(id);
  localSet("draft." + id, ta.value);
  ta.setSelectionRange(ta.value.length, ta.value.length);
}

// After an interrupt, put your last message in the reply box to edit and resend.
async function editLastMessage(id) {
  if (current()?.id !== id) return;
  const ta = $("#reply");
  if (!ta || ta.value.trim()) return; // keep a draft you already started
  let data;
  try { data = await api("GET", `/api/sessions/${id}/conversation`); } catch { return; }
  const last = data.items.filter((it) => it.role === "user" && it.kind === "text" && !it.text.startsWith("[Request interrupted")).pop();
  if (!last || current()?.id !== id || ta.value.trim()) return;
  ta.value = last.text;
  localSet("draft." + id, ta.value);
  ta.focus();
}

async function sendReply() {
  const s = current();
  const ta = $("#reply");
  if (!s || !ta || !ta.value.trim()) return;
  stopDictation(ta);
  const text = ta.value;
  await act(async () => {
    await api("POST", `/api/sessions/${s.id}/send`, { text });
    rememberSent(s.id, text);
    ta.value = "";
    localSet("draft." + s.id, "");
    setTimeout(pollSessions, 300);
  });
}

// Edit a chat's name where it's shown. Blank resets it.
function startRename(id, el) {
  const s = byId(id);
  if (!s || state.renaming) return;
  state.renaming = id;
  const input = document.createElement("input");
  input.className = "rename";
  input.value = s.title;
  input.placeholder = "Blank resets the name";
  el.replaceChildren(input);
  input.select();
  let done = false;
  const finish = (save) => {
    if (done) return;
    done = true;
    state.renaming = null;
    const name = input.value.trim();
    if (save && name !== s.title) {
      if (name) s.title = name;
      act(() => api("POST", `/api/sessions/${id}/rename`, { name }).then(pollSessions));
    }
    el.textContent = s.title;
    renderList();
  };
  input.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") finish(true);
    if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", () => finish(true));
}

$("#detail").addEventListener("click", async (e) => {
  const pane = e.target.closest(".pane");
  const s = pane ? byId(pane.dataset.id) : current();
  const b = e.target.closest("button");
  if (b?.dataset.a === "unpin") return closePane(pane.dataset.id);
  if (!s || !b) return;
  if (b.id === "send") return sendReply();
  if (b.dataset.say) return act(() => api("POST", `/api/sessions/${s.id}/send`, { text: b.dataset.say }).then(() => { rememberSent(s.id, b.dataset.say); setTimeout(pollSessions, 300); }));
  if (b.dataset.key) return act(() => api("POST", `/api/sessions/${s.id}/key`, { key: b.dataset.key }).then(() => setTimeout(pollSessions, 300)));
  const a = b.dataset.a;
  if (a === "submit-answers") return submitAnswers(s, b.closest(".askq"), !!s.question?.screen);
  if (a === "screen") {
    const view = views.get(s.id);
    const pins = [pinBottom($(".convo", pane)), pinBottom($(".screen", pane))];
    view.showScreen = !view.showScreen;
    state.showScreen = view.showScreen;
    localSet("screenOpen", view.showScreen ? "1" : "0");
    renderPane(view, s);
    pins.forEach((pin) => pin());
  }
  if (a === "rename") startRename(s.id, $(".d-title", pane));
  if (a === "archive") act(() => api("POST", `/api/sessions/${s.id}/archive`, { archived: !s.archived }).then(pollSessions));
  if (a === "resume") act(() => api("POST", `/api/sessions/${s.id}/resume`, {}).then(() => setTimeout(pollSessions, 800)));
  if (a === "interrupt") rowAct(s.id, "interrupt");
  if (a === "close" && confirm("Stop this agent? Its terminal closes and the process ends; the conversation stays readable.")) {
    act(() => api("POST", `/api/sessions/${s.id}/close`, {}).then(pollSessions));
  }
});

$("#panes").addEventListener("dblclick", (e) => {
  const title = e.target.closest(".d-title");
  if (title) startRename(e.target.closest(".pane").dataset.id, title);
});

// Clicking a pane makes it active; ready to type, unless you're selecting text.
$("#panes").addEventListener("click", (e) => {
  if (e.target.closest("input, textarea, select, button, a, summary, .screen-grip, .d-title")) return;
  if (getSelection().isCollapsed && matchMedia("(pointer: fine)").matches) $("#reply")?.focus();
});

// Returns a function that puts el back at the bottom if it's at the bottom now.
function pinBottom(el) {
  const near = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  return () => { if (near) el.scrollTop = el.scrollHeight; };
}

function dragGrip(e, grip, onMove, onEnd) {
  e.preventDefault();
  const up = () => {
    grip.removeEventListener("pointermove", onMove);
    grip.removeEventListener("pointerup", up);
    grip.removeEventListener("pointercancel", up);
    onEnd();
  };
  grip.setPointerCapture(e.pointerId);
  grip.addEventListener("pointermove", onMove);
  grip.addEventListener("pointerup", up);
  grip.addEventListener("pointercancel", up);
}

$("#panes").addEventListener("pointerdown", (e) => {
  const pane = e.target.closest(".pane");
  if (!pane) return;
  activate(pane.dataset.id);
  const grip = e.target.closest(".screen-grip");
  if (!grip) return;
  const box = $(".screen", pane);
  const pins = [pinBottom($(".convo", pane)), pinBottom(box)];
  const startY = e.clientY;
  const startH = box.offsetHeight;
  dragGrip(e, grip, (ev) => {
    state.screenHeight = Math.round(Math.max(80, Math.min(pane.clientHeight * 0.7, innerHeight * 0.6, startH + startY - ev.clientY)));
    box.style.height = state.screenHeight + "px";
    pins.forEach((pin) => pin());
  }, () => localSet("screenHeight", state.screenHeight));
});

$("#d-composer").addEventListener("pointerdown", (e) => {
  const grip = e.target.closest(".reply-grip");
  const ta = $("#reply");
  if (!grip || !ta) return;
  const startY = e.clientY;
  const startH = ta.offsetHeight;
  dragGrip(e, grip, (ev) => {
    state.replyHeight = Math.round(Math.max(54, Math.min(innerHeight * 0.7, startH + startY - ev.clientY)));
    ta.style.height = state.replyHeight + "px";
  }, () => localSet("replyHeight", state.replyHeight));
});

// Keep every open live terminal moving between session polls.
setInterval(() => {
  if (document.hidden) return;
  for (const v of views.values()) {
    const s = byId(v.id);
    if (s?.pane_id && v.showScreen && v.el.isConnected) loadScreen(v, s);
  }
}, 1200);

function setListWidth(w) { document.documentElement.style.setProperty("--list-w", w + "px"); }
if (localGet("listWidth")) setListWidth(Number(localGet("listWidth")));

$("#list-grip").addEventListener("pointerdown", (e) => {
  const startX = e.clientX;
  const startW = $(".list").offsetWidth;
  let width = startW;
  dragGrip(e, e.currentTarget, (ev) => {
    width = Math.round(Math.max(220, Math.min(innerWidth * 0.6, startW + ev.clientX - startX)));
    setListWidth(width);
  }, () => localSet("listWidth", width));
});

async function loadConvo(view, s) {
  const id = s.id;
  view.convoUpdated = s.updated;
  let data;
  const el = $(".convo", view.el);
  if (s.no_transcript) {
    el.innerHTML = `<div class="empty">${esc(s.agent)} doesn't write a transcript the workshop can read. Follow it in the terminal panel; replies and keys work as usual.</div>`;
    view.showScreen = true;
    return;
  }
  try { data = await api("GET", `/api/sessions/${id}/conversation`); } catch { return; }
  if (views.get(id) !== view) return;
  const nearBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
  const open = new Set([...el.querySelectorAll("details[open]")].map((d) => d.dataset.i));
  el.innerHTML = data.items.map((it, i) => {
    if (it.kind === "tool") {
      const res = it.result == null ? "(waiting for result)" : it.result;
      return `<details class="tool ${it.is_error ? "err" : ""}" data-i="${i}" ${open.has(String(i)) ? "open" : ""}><summary><b>${esc(it.name)}</b> ${esc(it.summary)}</summary><pre>${esc(it.summary)}\n\n${esc(res)}</pre></details>`;
    }
    return `<div class="msg ${it.role}"><div class="who">${it.role === "user" ? "You" : "Claude"} · ${esc((it.ts || "").slice(11, 16))}</div>${it.role === "user" ? `<div class="txt">${esc(it.text)}</div>` : `<div class="md">${renderMarkdown(it.text)}</div>`}</div>`;
  }).join("") || `<div class="empty">No messages yet.</div>`;
  if (nearBottom || el.dataset.id !== id) el.scrollTop = el.scrollHeight;
  el.dataset.id = id;
}

async function loadScreen(view, s) {
  if (view.screenBusy) return;
  view.screenBusy = true;
  try {
    const data = await api("GET", `/api/sessions/${s.id}/screen`);
    if (views.get(s.id) !== view) return;
    const box = $(".screen", view.el);
    const pre = $("pre", box);
    const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
    if (pre.textContent !== data.screen) {
      pre.textContent = data.screen;
      if (nearBottom) box.scrollTop = box.scrollHeight;
    }
  } catch { /* window closed */ } finally { view.screenBusy = false; }
}

// ── settings ──────────────────────────────────────────────────────────────
const SWATCHES = ["#7aa2f7", "#bb9af7", "#2ac3de", "#4fbf7f", "#e0af68", "#ff9e64", "#f7768e", "#ff6ac1"];
const DEFAULT_ACCENT = SWATCHES[0];

function applyTheme() {
  const root = document.documentElement;
  const theme = localGet("theme") === "light" ? "light" : "dark";
  const accent = /^#[0-9a-f]{6}$/i.test(localGet("accent") || "") ? localGet("accent") : DEFAULT_ACCENT;
  root.dataset.theme = theme;
  root.style.setProperty("--accent", accent);
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(accent.slice(i, i + 2), 16));
  root.style.setProperty("--on-accent", 0.299 * r + 0.587 * g + 0.114 * b > 140 ? "#0b0d12" : "#ffffff");
  document.querySelectorAll("#theme-seg button").forEach((x) => x.classList.toggle("on", x.dataset.theme === theme));
  document.querySelectorAll("#swatches button").forEach((x) => x.classList.toggle("on", x.dataset.color === accent));
  $("#accent-custom").value = accent;
}

$("#swatches").innerHTML = SWATCHES.map((c) => `<button data-color="${c}" style="background:${c}" aria-label="Use ${c}"></button>`).join("");
applyTheme();

function setSetting(key, value) { localSet(key, value); applyTheme(); }
function toggleSettings(open) {
  $("#settings-menu").hidden = !open;
  $("#settings-btn").setAttribute("aria-expanded", open);
}
$("#settings-btn").addEventListener("click", () => toggleSettings($("#settings-menu").hidden));
$("#theme-seg").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setSetting("theme", b.dataset.theme); });
$("#swatches").addEventListener("click", (e) => { const b = e.target.closest("button"); if (b) setSetting("accent", b.dataset.color); });
$("#accent-custom").addEventListener("input", (e) => setSetting("accent", e.target.value));
document.addEventListener("click", (e) => { if (!e.target.closest("#settings")) toggleSettings(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") toggleSettings(false); });

// ── new session ───────────────────────────────────────────────────────────
$("#new-btn").addEventListener("click", () => {
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission();
  const m = state.meta;
  $("#new-ws").innerHTML = m.workspaces.map((w) => `<option>${esc(w.name)}</option>`).join("");
  $("#new-agent").innerHTML = m.agents.map((a) => `<option ${a === m.default_agent ? "selected" : ""}>${esc(a)}</option>`).join("");
  fillModels();
  const flows = m.flows.filter((f) => f.flow);
  const other = m.flows.filter((f) => !f.flow);
  $("#new-flow").innerHTML = `<option value="">None: plain session</option>` +
    (flows.length ? `<optgroup label="Agent Flows">${flows.map((f) => `<option value="${esc(f.name)}">${esc(f.name)}</option>`).join("")}</optgroup>` : "") +
    (other.length ? `<optgroup label="Other skills">${other.map((f) => `<option value="${esc(f.name)}">${esc(f.name)}</option>`).join("")}</optgroup>` : "");
  $("#new-dialog").showModal();
});
function fillModels() {
  const agent = $("#new-agent").value;
  const models = state.meta.models[agent] || [];
  const preferred = state.meta.default_models[agent];
  $("#new-model").innerHTML = models.map((m) => `<option value="${esc(m)}" ${m === preferred ? "selected" : ""}>${esc(m[0].toUpperCase() + m.slice(1))}</option>`).join("")
    || `<option value="">Agent's default</option>`;
}
$("#new-agent").addEventListener("change", fillModels);
$("#new-form textarea[name=prompt]").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && e.shiftKey && !e.isComposing) { e.preventDefault(); $("#new-form").requestSubmit($("#new-form button.primary")); }
});
$("#new-dialog").addEventListener("close", () => {
  const d = $("#new-dialog");
  if (d.returnValue !== "ok") return;
  stopDictation($("#new-form textarea[name=prompt]"));
  const f = new FormData($("#new-form"));
  const body = Object.fromEntries(f.entries());
  act(async () => {
    const r = await api("POST", "/api/sessions/new", body);
    openInActive(r.id);
    $("#new-form").reset();
    setTimeout(pollSessions, 800);
  });
});

// Paste an image into a message box: it is saved under ~/.agent-workshop/pastes
// (outside every repo, so never in git) and its absolute path is typed in for the agent.
function setupPaste(box) {
  box.addEventListener("paste", async (e) => {
    const imgs = [...(e.clipboardData?.items || [])].filter((i) => i.kind === "file" && i.type.startsWith("image/"));
    if (!imgs.length) return;
    e.preventDefault();
    for (const item of imgs) {
      try {
        const r = await fetch("/api/paste", { method: "PUT", headers: { "X-Agent-Workshop": "1", "Content-Type": item.type }, body: item.getAsFile() });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || "paste failed");
        const at = box.selectionStart ?? box.value.length;
        const pre = box.value.slice(0, at), post = box.value.slice(box.selectionEnd ?? at);
        const ins = (pre && !/\s$/.test(pre) ? " " : "") + d.path + " ";
        box.value = pre + ins + post;
        box.selectionStart = box.selectionEnd = pre.length + ins.length;
        box.dispatchEvent(new Event("input"));
      } catch (err) { banner(err.message); }
    }
  });
}

// Quick launch: a new chat on the default agent, model and workspace.
$("#quick-launch").addEventListener("keydown", (e) => {
  if (e.key !== "Enter" || !e.shiftKey || e.isComposing) return;
  e.preventDefault();
  const box = e.target;
  const prompt = box.value.trim();
  if (!prompt || box.disabled) return;
  stopDictation(box);
  box.disabled = true;
  act(async () => {
    const r = await api("POST", "/api/sessions/new", { workspace: state.meta.workspaces[0].name, prompt });
    box.value = "";
    openInActive(r.id);
    setTimeout(pollSessions, 800);
  }).finally(() => { box.disabled = false; box.focus(); });
});

// Dictation for the first message: the New session dialog and Quick launch.
setupMic($("#new-form textarea[name=prompt]"), null, $("#new-mic"));
setupPaste($("#quick-launch"));
setupPaste($("#new-form textarea[name=prompt]"));
setupMic($("#quick-launch"), null, $("#quick-mic"));

// ⌘B starts and stops dictation: the New session dialog or Quick launch when you're in one, else the reply box.
document.addEventListener("keydown", (e) => {
  if (!e.metaKey || e.ctrlKey || e.altKey || e.shiftKey || e.repeat || e.key.toLowerCase() !== "b") return;
  const [box, btn] = $("#new-dialog").open ? [$("#new-form textarea[name=prompt]"), $("#new-mic")]
    : document.activeElement === $("#quick-launch") ? [$("#quick-launch"), $("#quick-mic")]
    : [$("#reply"), $("#mic")];
  if (!box || !btn || btn.hidden) return;
  e.preventDefault();
  box.focus(); // so Shift+Enter sends what you just said
  btn.click();
});

// ── todos ─────────────────────────────────────────────────────────────────
function renderTodos(d) {
  const open = d.todos.filter((t) => !t.done);
  const badge = $("#todos-badge");
  badge.textContent = open.length;
  badge.hidden = !open.length;
  $("#todos-file").textContent = `${d.file}, committed on every change`;
  const err = $("#todos-error");
  err.textContent = d.commit_error ? `Saved to ${d.file} but not committed yet, will retry: ${d.commit_error}` : "";
  err.hidden = !d.commit_error;
  $("#todos").innerHTML = [...open, ...d.todos.filter((t) => t.done)].map((t) => `<div class="todo ${t.done ? "done" : ""}">
    <label><input type="checkbox" data-todo="${esc(t.id)}" ${t.done ? "checked" : ""}> <span>${esc(t.text)}</span></label>
    <button class="ghost" data-remove="${esc(t.id)}" title="Delete this todo">Delete</button>
  </div>`).join("") || `<div class="empty">Nothing on your list.</div>`;
  const known = new Set(d.todos.map((t) => t.text));
  $("#todos-scanned").textContent = (d.scanned ? `Checked ${ago(d.scanned)}` : "First check is running") + ` · every ${Math.round(d.interval / 60)} min. These clear themselves once fixed.`;
  $("#todos-detected").innerHTML = d.errors.map((e) => `<div class="err">${esc(e)}</div>`).join("") + (d.detected.map((it) => `<div class="todo">
    <div><span class="tag">${esc(it.source)}</span> ${it.url ? `<a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.title)}</a>` : esc(it.title)}${it.detail ? `<div class="small">${esc(it.detail)}</div>` : ""}</div>
    ${known.has(it.title) ? "" : `<button data-keep="${esc(it.title)}">Add to todos</button>`}
  </div>`).join("") || (d.scanned ? `<div class="empty">Nothing open.</div>` : ""));
}
async function loadTodos() { await act(async () => renderTodos(await api("GET", "/api/todos"))); }
const todoAction = (path, body) => act(async () => renderTodos(await api("POST", "/api/todos/" + path, body)));
$("#todo-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = $("#todo-text");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  await todoAction("add", { text });
});
$("#tab-todos").addEventListener("change", (e) => {
  if (e.target.dataset.todo) todoAction("done", { id: e.target.dataset.todo, done: e.target.checked });
});
$("#tab-todos").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (b?.dataset.remove) todoAction("remove", { id: b.dataset.remove });
  if (b?.dataset.keep) todoAction("add", { text: b.dataset.keep });
});
$("#todos-scan").addEventListener("click", (e) => {
  e.target.disabled = true;
  todoAction("scan").finally(() => { e.target.disabled = false; });
});

// ── pull requests ─────────────────────────────────────────────────────────
async function loadPrs(refresh) {
  const el = $("#prs");
  if (!el.innerHTML) el.innerHTML = `<div class="empty">Loading…</div>`;
  try {
    const { prs } = await api("GET", "/api/prs" + (refresh ? "?refresh=1" : ""));
    el.innerHTML = prs.length ? `<table><tr><th>PR</th><th>Repo</th><th>CI</th><th>Review</th><th class="num">Comments</th><th>Updated</th><th></th></tr>` +
      prs.map((p) => `<tr>
        <td><a href="${esc(p.url)}" target="_blank" rel="noopener">#${p.number} ${esc(p.title)}</a> ${p.draft ? '<span class="tag">draft</span>' : ""} ${p.role === "reviewer" ? '<span class="tag">review requested</span>' : ""}
          <div class="small">${esc(p.branch || "")}${p.error ? ` <span class="err">${esc(p.error)}</span>` : ""}</div></td>
        <td>${esc(p.repo)}</td>
        <td>${p.checks ? `<span class="tag ${p.checks.overall}">${p.checks.overall}</span> <span class="small">${p.checks.success}✓ ${p.checks.failure}✗ ${p.checks.pending}…</span>` : ""}</td>
        <td>${p.review ? `<span class="tag">${esc(p.review.toLowerCase().replace("_", " "))}</span>` : ""}</td>
        <td class="num">${p.comments ?? ""}</td>
        <td>${esc((p.updated || "").slice(0, 10))}</td>
        <td><button data-pr='${esc(JSON.stringify({ repo: p.repo, number: p.number, url: p.url }))}'>Start agent</button></td>
      </tr>`).join("") + "</table>" : `<div class="empty">No open PRs authored by you or waiting on your review.</div>`;
  } catch (e) { el.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
}
$("#prs-refresh").addEventListener("click", () => loadPrs(true));
$("#prs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-pr]");
  if (!b) return;
  const pr = JSON.parse(b.dataset.pr);
  if (!confirm(`Start an agent on ${pr.repo} #${pr.number}? It gets its own worktree under ~/.agent-workshop/worktrees.`)) return;
  b.disabled = true;
  act(async () => {
    const r = await api("POST", "/api/prs/start", pr);
    openSession(r.id);
  }).finally(() => { b.disabled = false; });
});

// ── GitHub runs + notifications ───────────────────────────────────────────
async function loadRuns(refresh) {
  const el = $("#runs");
  try {
    const { runs } = await api("GET", "/api/runs" + (refresh ? "?refresh=1" : ""));
    el.innerHTML = `<table><tr><th>Workflow</th><th>Result</th><th>Branch</th><th>When</th><th></th></tr>` + runs.map((r) => r.error
      ? `<tr><td colspan="5" class="err">${esc(r.repo)}: ${esc(r.error)}</td></tr>`
      : `<tr><td><a href="${esc(r.url)}" target="_blank" rel="noopener">${esc(r.workflowName)}</a><div class="small">${esc(r.displayTitle)}</div></td>
        <td><span class="tag ${esc(r.conclusion || r.status)}">${esc(r.conclusion || r.status)}</span></td>
        <td>${esc(r.headBranch)}<div class="small">${esc(r.event)} · ${esc(r.repo)}</div></td><td>${esc((r.createdAt || "").replace("T", " ").slice(0, 16))}</td>
        <td>${r.conclusion === "failure" ? `<button data-run='${esc(JSON.stringify({ repo: r.repo, run_id: r.databaseId, branch: r.headBranch, workflow: r.workflowName, url: r.url }))}'>Start agent</button>` : ""}</td></tr>`).join("") + "</table>";
  } catch (e) { el.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
}
async function loadNotes(refresh) {
  const el = $("#notes");
  try {
    const { notifications } = await api("GET", "/api/notifications" + (refresh ? "?refresh=1" : ""));
    el.innerHTML = notifications.length ? `<table>` + notifications.map((n) => `<tr>
      <td><a href="${esc(n.url)}" target="_blank" rel="noopener">${esc(n.title)}</a><div class="small">${esc(n.repo)} · ${esc(n.type)} · ${esc(n.reason)} · ${esc((n.updated || "").slice(0, 10))}</div></td>
      <td>${n.unread ? `<button data-read="${esc(n.id)}">Mark read</button>` : ""}</td></tr>`).join("") + "</table>" : `<div class="empty">Inbox zero.</div>`;
  } catch (e) { el.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
}
$("#runs-refresh").addEventListener("click", () => loadRuns(true));
$("#runs").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-run]");
  if (!b) return;
  const run = JSON.parse(b.dataset.run);
  if (!confirm(`Start an agent on the failed "${run.workflow}" run? It gets its own worktree of ${run.branch}.`)) return;
  b.disabled = true;
  act(async () => { const r = await api("POST", "/api/runs/start", run); openSession(r.id); }).finally(() => { b.disabled = false; });
});
$("#notes-refresh").addEventListener("click", () => loadNotes(true));
$("#notes").addEventListener("click", (e) => {
  const b = e.target.closest("button[data-read]");
  if (b) act(() => api("POST", "/api/notifications/read", { id: b.dataset.read }).then(() => loadNotes(true)));
});

// ── skills ────────────────────────────────────────────────────────────────
async function loadSkills() {
  const el = $("#skills");
  try {
    const data = await api("GET", "/api/skills");
    const linkedToRepo = new Set();
    let html = "";
    for (const repo of data.repos) {
      html += `<div class="skill-ws"><h2>${esc(repo.workspace)} · shared <span class="small">${esc(repo.path)}/.claude/skills</span></h2>`;
      html += repo.shared.map((s) => {
        if (s.installed) linkedToRepo.add(s.dir);
        return `<div class="skill"><div><b>${esc(s.name)}</b> ${s.flow ? '<span class="tag flow">flow</span>' : ""}<div class="sd">${esc(s.description)}</div></div>
          <div class="sa">${s.installed ? `<span class="tag success">in every repo</span><button data-uninstall="${esc(s.dir)}">Remove</button>`
            : s.shadowed ? `<span class="tag pending" title="A different ~/.claude/skills/${esc(s.dir)} exists">name taken in ~/.claude/skills</span>`
            : `<button data-install="${esc(s.dir)}" data-ws="${esc(repo.workspace)}">Install everywhere</button>`}</div></div>`;
      }).join("") || `<div class="small">None yet.</div>`;
      if (repo.scoped.length) {
        html += `<h2>${esc(repo.workspace)} · folder-scoped</h2>` + repo.scoped.map((s) => `<div class="skill"><div><b>${esc(s.name)}</b> <span class="tag">${esc(s.where)}</span><div class="sd">${esc(s.description)}</div></div></div>`).join("");
      }
      html += `</div>`;
    }
    const loose = data.user.filter((s) => !linkedToRepo.has(s.dir));
    html += `<div class="skill-ws"><h2>~/.claude/skills · not from a repo</h2>` + (loose.map((s) => `<div class="skill"><div><b>${esc(s.name)}</b>${s.link_target ? ` <span class="tag">→ ${esc(s.link_target)}</span>` : ""}<div class="sd">${esc(s.description)}</div></div>
      <div class="sa">${s.link_target ? "" : data.repos.map((r) => `<button data-adopt="${esc(s.path)}" data-ws="${esc(r.workspace)}">Copy into ${esc(r.workspace)}</button>`).join("")}</div></div>`).join("") || `<div class="small">None.</div>`) + `</div>`;
    el.innerHTML = html;
  } catch (e) { el.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
}
$("#skills").addEventListener("click", (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.install) act(() => api("POST", "/api/skills/install", { workspace: b.dataset.ws, name: b.dataset.install }).then(loadSkills));
  if (b.dataset.uninstall) act(() => api("POST", "/api/skills/uninstall", { name: b.dataset.uninstall }).then(loadSkills));
  if (b.dataset.adopt && confirm(`Copy this skill into ${b.dataset.ws}/.claude/skills? Commit it there, then Install everywhere to replace the loose copy.`)) {
    act(() => api("POST", "/api/skills/adopt", { workspace: b.dataset.ws, path: b.dataset.adopt }).then(loadSkills));
  }
});

// ── files ─────────────────────────────────────────────────────────────────
function filesQs(path, extra = "") { return `ws=${encodeURIComponent(state.filesWs)}&path=${encodeURIComponent(path)}${extra}`; }
async function loadFiles(path = state.filesPath) {
  const sel = $("#files-ws");
  if (!sel.options.length) {
    sel.innerHTML = state.meta.workspaces.map((w) => `<option>${esc(w.name)}</option>`).join("");
    state.filesWs = sel.value;
  }
  try {
    const d = await api("GET", "/api/files/list?" + filesQs(path));
    state.filesPath = d.path;
    const parts = d.path ? d.path.split("/") : [];
    $("#crumbs").innerHTML = `<a href="#" data-p="">${esc(state.filesWs)}</a>` + parts.map((p, i) => ` / <a href="#" data-p="${esc(parts.slice(0, i + 1).join("/"))}">${esc(p)}</a>`).join("");
    $("#file-list").innerHTML = d.entries.map((e) => `<div class="frow" data-name="${esc(e.name)}" data-dir="${e.dir ? 1 : 0}"><span>${e.dir ? "📁" : "📄"} ${esc(e.name)}</span><span class="sz">${e.dir ? "" : fmtSize(e.size)}</span></div>`).join("") || `<div class="small">Empty folder.</div>`;
  } catch (e) { banner(e.message); }
}
const fmtSize = (n) => (n > 1e6 ? (n / 1e6).toFixed(1) + " MB" : n > 1e3 ? Math.round(n / 1e3) + " KB" : n + " B");
$("#files-ws").addEventListener("change", (e) => { state.filesWs = e.target.value; loadFiles(""); });
$("#crumbs").addEventListener("click", (e) => { const a = e.target.closest("a"); if (a) { e.preventDefault(); loadFiles(a.dataset.p); } });
$("#file-list").addEventListener("click", async (e) => {
  const r = e.target.closest(".frow");
  if (!r) return;
  const p = (state.filesPath ? state.filesPath + "/" : "") + r.dataset.name;
  if (r.dataset.dir === "1") return loadFiles(p);
  const view = $("#file-view");
  const dl = `/api/files/raw?${filesQs(p, "&download=1")}`;
  try {
    const d = await api("GET", "/api/files/view?" + filesQs(p));
    let body;
    if (d.text !== null) body = `<pre>${esc(d.text)}</pre>`;
    else if (d.mime.startsWith("image/") && d.mime !== "image/svg+xml") body = `<img src="/api/files/raw?${filesQs(p)}" alt="">`;
    else body = `<div class="empty">${esc(d.mime)} · ${fmtSize(d.size || 0)} · no preview</div>`;
    view.innerHTML = `<div class="vh"><b>${esc(p)}</b><a href="${dl}">Download</a></div>${body}`;
  } catch (err) { banner(err.message); }
});
$("#upload").addEventListener("change", async (e) => {
  for (const file of e.target.files) {
    const url = (overwrite) => `/api/files/upload?${filesQs(state.filesPath, `&name=${encodeURIComponent(file.name)}${overwrite ? "&overwrite=1" : ""}`)}`;
    let r = await fetch(url(false), { method: "PUT", headers: { "X-Agent-Workshop": "1" }, body: file });
    if (r.status === 409 && confirm(`${file.name} exists. Overwrite it?`)) r = await fetch(url(true), { method: "PUT", headers: { "X-Agent-Workshop": "1" }, body: file });
    if (!r.ok && r.status !== 409) banner((await r.json().catch(() => ({}))).error || "upload failed");
  }
  e.target.value = "";
  loadFiles();
});

// ── machines ──────────────────────────────────────────────────────────────
const fmtBytes = (n) => (n > 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.round((n || 0) / 1e6) + " MB");
const fmtUp = (s) => (s > 86400 ? Math.floor(s / 86400) + "d " : "") + Math.floor((s % 86400) / 3600) + "h";
async function loadMachines(refresh) {
  const el = $("#machines");
  if (!state.meta.machines.length) {
    el.innerHTML = `<div class="empty">No machines yet. Add your Pi to <code>~/.agent-workshop/config.json</code>:<br><code>"machines": [{"name": "pi", "ssh": "pi@raspberrypi.local"}]</code></div>`;
    return;
  }
  if (!el.innerHTML) el.innerHTML = `<div class="empty">Checking…</div>`;
  try {
    const { machines } = await api("GET", "/api/machines" + (refresh ? "?refresh=1" : ""));
    const failing = machines.reduce((n, m) => n + (m.jobs || []).filter((j) => j.failed).length + (m.ok ? 0 : 1), 0);
    $("#machines-badge").hidden = !failing;
    $("#machines-badge").textContent = failing;
    el.innerHTML = machines.map((m) => {
      if (!m.ok) return `<div class="machine"><div class="mh"><b>${esc(m.name)}</b><span class="err">unreachable: ${esc(m.error)}</span><span class="small">ssh ${esc(m.ssh)}</span></div></div>`;
      const jobs = (m.jobs || []).slice().sort((a, b) => b.failed - a.failed);
      return `<div class="machine"><div class="mh"><b>${esc(m.name)}</b><span class="small">${esc(m.host)} · up ${fmtUp(m.uptime_s || 0)} · load ${(m.load || [0])[0].toFixed(2)}
        · mem ${fmtBytes((m.mem || {}).total - (m.mem || {}).available)} / ${fmtBytes((m.mem || {}).total)} · disk ${fmtBytes((m.disk || {}).used)} / ${fmtBytes((m.disk || {}).total)}${m.temp_c ? ` · ${m.temp_c.toFixed(0)}°C` : ""}</span></div>
        ${jobs.length ? `<table><tr><th>Job</th><th>Kind</th><th>State</th><th>Last run</th><th>Next</th><th></th></tr>` + jobs.map((j) => `<tr class="${j.failed ? "failed" : ""}">
          <td>${esc(j.name)}<div class="small">${esc(j.description || "")}</div></td><td><span class="tag">${esc(j.kind)}</span></td>
          <td><span class="tag ${j.failed ? "failure" : j.kind === "cron" ? "" : "success"}">${esc(j.failed ? j.result || "failed" : j.result || j.active || "scheduled")}</span></td>
          <td class="small">${esc(j.last_run || "")}</td><td class="small">${esc(j.next_run || "")}</td>
          <td>${j.kind !== "cron" ? `<button data-logs='${esc(JSON.stringify({ name: m.name, kind: j.kind, job: j.name }))}'>Logs</button>` : ""}
              ${j.failed ? `<button class="primary" data-fix='${esc(JSON.stringify({ name: m.name, kind: j.kind, job: j.name }))}'>Start agent</button>` : ""}</td></tr>`).join("") + "</table>" : `<div class="small">No timers, cron entries or containers found.</div>`}
      </div>`;
    }).join("");
  } catch (e) { el.innerHTML = `<div class="err">${esc(e.message)}</div>`; }
}
$("#machines-refresh").addEventListener("click", () => loadMachines(true));
$("#machines").addEventListener("click", async (e) => {
  const lb = e.target.closest("button[data-logs]");
  if (lb) {
    const j = JSON.parse(lb.dataset.logs);
    const box = $("#machine-logs");
    box.hidden = false;
    box.innerHTML = `<div class="vh"><b>${esc(j.name)} · ${esc(j.job)}</b><a href="#" id="logs-close">Close</a></div><pre>Loading…</pre>`;
    try {
      const d = await api("GET", `/api/machines/logs?name=${encodeURIComponent(j.name)}&kind=${encodeURIComponent(j.kind)}&job=${encodeURIComponent(j.job)}`);
      box.querySelector("pre").textContent = d.logs || "(empty)";
    } catch (err) { box.querySelector("pre").textContent = err.message; }
    box.scrollIntoView({ behavior: "smooth" });
  }
  const fb = e.target.closest("button[data-fix]");
  if (fb) {
    const j = JSON.parse(fb.dataset.fix);
    if (!confirm(`Start an agent on ${j.name} · ${j.job}? It gets the recent logs and asks before changing anything on the machine.`)) return;
    act(async () => { const r = await api("POST", "/api/machines/start", j); openSession(r.id); });
  }
});
$("#machine-logs").addEventListener("click", (e) => { if (e.target.id === "logs-close") { e.preventDefault(); $("#machine-logs").hidden = true; } });

function openSession(id) {
  openInActive(id);
  showTab("sessions");
  setTimeout(pollSessions, 800);
}


// ── usage ─────────────────────────────────────────────────────────────────
async function loadUsage() {
  try {
    const u = await api("GET", "/api/usage");
    if (u.plan) renderPlan(u.plan);
    $("#usage-hint").textContent = u.priced
      ? "Cost uses the prices in ~/.agent-workshop/config.json."
      : "Tokens from your Claude Code transcripts. On a Max plan these are not billed per token; add per-model prices to ~/.agent-workshop/config.json to see an API-equivalent cost.";
    const max = Math.max(1, ...u.days.map((d) => d.tokens.output));
    $("#usage-days").innerHTML = `<table><tr><th>Day</th><th class="num">Prompts</th><th class="num">Sessions</th><th class="num">Input</th><th class="num">Cache read</th><th class="num">Cache write</th><th class="num">Output</th><th style="width:30%"></th>${u.priced ? '<th class="num">Cost</th>' : ""}</tr>` +
      u.days.slice().reverse().map((d) => `<tr><td>${esc(d.day)}</td><td class="num">${d.prompts}</td><td class="num">${d.sessions}</td><td class="num">${fmtTok(d.tokens.input)}</td><td class="num">${fmtTok(d.tokens.cache_read)}</td><td class="num">${fmtTok(d.tokens.cache_write)}</td><td class="num">${fmtTok(d.tokens.output)}</td><td><div class="bar" style="width:${(100 * d.tokens.output) / max}%"></div></td>${u.priced ? `<td class="num">$${d.cost.toFixed(2)}</td>` : ""}</tr>`).join("") + "</table>";
    $("#usage-sessions").innerHTML = `<table><tr><th>Session</th><th>Project</th><th>Model</th><th class="num">Prompts</th><th class="num">Input+cache</th><th class="num">Output</th>${u.priced ? '<th class="num">Cost</th>' : ""}</tr>` +
      u.sessions.map((s) => `<tr><td><a href="#" data-sid="${esc(s.id)}">${esc(s.title)}</a></td><td>${esc(s.project)}</td><td>${esc(shortModel(s.model))}</td><td class="num">${s.prompts}</td><td class="num">${fmtTok(s.tokens.input + s.tokens.cache_read + s.tokens.cache_write)}</td><td class="num">${fmtTok(s.tokens.output)}</td>${u.priced ? `<td class="num">$${(s.cost || 0).toFixed(2)}</td>` : ""}</tr>`).join("") + "</table>";
  } catch (e) { banner(e.message); }
}
$("#usage-sessions").addEventListener("click", (e) => {
  const a = e.target.closest("a[data-sid]");
  if (!a) return;
  e.preventDefault();
  openInActive(a.dataset.sid);
  showTab("sessions");
});

// ── plan usage (5-hour and weekly windows) ─────────────────────────────────
const FAMILIES = { opus: "Opus", sonnet: "Sonnet", haiku: "Haiku", fable: "Fable", other: "Other" };

function fmtLeft(secs) {
  if (secs <= 0) return "now";
  const d = Math.floor(secs / 86400), h = Math.floor((secs % 86400) / 3600), m = Math.floor((secs % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

function planCard(title, w) {
  const resets = w.resets_at ? `Resets in ${fmtLeft(w.resets_at - Date.now() / 1000)} (${new Date(w.resets_at * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" })})` : "No usage in this window";
  const level = (left) => (left < 5 ? "crit" : left < 10 ? "low" : "");
  const meter = (used, limit, left) => limit
    ? `<div class="meter ${level(left)}"><b style="width:${Math.min(100, 100 - left)}%"></b></div><div class="plan-row"><span>${fmtTok(used)} of ${fmtTok(limit)} used</span><span><b>${left.toFixed(0)}% left</b></span></div>`
    : `<div class="plan-row"><span>${fmtTok(used)} used</span><span class="small">no limit set</span></div>`;
  const models = w.by_model.map((m) => `<div class="plan-row"><span>${esc(FAMILIES[m.model] || m.model)}</span><span>${fmtTok(m.used)} · ${m.share_pct}% of usage${m.limit ? ` · ${m.left_pct.toFixed(0)}% left` : ""}</span></div>${m.limit ? `<div class="meter ${level(m.left_pct)}"><b style="width:${Math.min(100, m.used_pct)}%"></b></div>` : ""}`).join("");
  return `<div class="plan-card"><h3>${title}</h3><div class="sub">${resets}</div>${meter(w.used, w.limit, w.left_pct)}
    ${models ? `<div class="plan-models">By model${models}</div>` : ""}
    <div class="calib">Calibrate: claude.ai shows <input type="number" min="1" max="100" data-calib-pct="${w.key}" placeholder="% used"> for <select data-calib-model="${w.key}"><option value="">all models</option>${w.by_model.map((m) => `<option value="${esc(m.model)}">${esc(FAMILIES[m.model] || m.model)}</option>`).join("")}</select> <button data-calib="${w.key}">Set</button><button data-calib-clear="${w.key}">Clear</button></div></div>`;
}

function renderPlan(p) {
  if ($("#usage-plan").contains(document.activeElement) && document.activeElement.tagName === "INPUT") return; // don't eat a typed value
  $("#usage-plan").innerHTML = `<div class="plan">${planCard("Current session (5 hours)", p.five_hour)}${planCard("Weekly (rolling 7 days)", p.week)}</div>
    <p class="hint">Counted from this machine's Claude Code transcripts (input, output and cache-write tokens; chats on claude.ai or other machines aren't seen). The plan's real limits aren't published, so read the percentage on claude.ai once and press Set: the workshop works out your budget from that and tracks the rest.</p>`;
}

$("#usage-plan").addEventListener("click", (e) => {
  const set = e.target.closest("[data-calib]"), clr = e.target.closest("[data-calib-clear]");
  if (!set && !clr) return;
  act(async () => {
    const base = (set || clr).dataset.calib || clr.dataset.calibClear;
    const model = $(`[data-calib-model="${base}"]`).value;
    const key = model ? `${base}:${model}` : base;
    if (clr) await api("POST", "/api/usage/limit/clear", { key });
    else await api("POST", "/api/usage/limit", { key, percent: $(`[data-calib-pct="${base}"]`).value });
    await checkPlan();
  });
});

// Alerts at 10% and 5% left, for the overall limit and for any model with its own limit.
// An alert re-arms once that meter climbs back above its threshold, so a rolling
// window can't repeat it and a fresh window can alert again.
function notifyPlan(p) {
  const armed = JSON.parse(localGet("plan.alerts") || "{}");
  const labels = { five_hour: "5-hour session", week: "weekly" };
  for (const w of [p.five_hour, p.week]) {
    const meters = [{ id: w.key, name: labels[w.key], limit: w.limit, left: w.left_pct }].concat(
      w.by_model.filter((m) => m.limit).map((m) => ({ id: `${w.key}:${m.model}`, name: `${labels[w.key]} ${FAMILIES[m.model] || m.model}`, limit: m.limit, left: m.left_pct })));
    for (const m of meters) {
      if (m.limit == null) continue;
      let fired = false;
      for (const t of [5, 10]) { // stronger alert first: under 5% implies under 10%
        const id = `${m.id}.${t}`;
        if (m.left >= t) delete armed[id];
        else if (!armed[id] && !fired) {
          armed[id] = true;
          fired = true;
          armed[`${m.id}.10`] = true; // don't follow a 5% alert with a stale 10% one
          const reset = w.resets_at ? ` Resets in ${fmtLeft(w.resets_at - Date.now() / 1000)}.` : "";
          pushFeed({ id: `usage.${id}.${Date.now()}`, kind: "usage", level: t === 5 ? "bad" : "low", title: `Usage: under ${t}% left`, body: `${m.left.toFixed(0)}% of your ${m.name} limit is left.${reset}` });
        }
      }
    }
  }
  localSet("plan.alerts", JSON.stringify(armed));
}

async function checkPlan() {
  try {
    const p = await api("GET", "/api/usage/plan");
    if (state.tab === "usage") renderPlan(p);
    notifyPlan(p);
  } catch { /* the next poll retries */ }
}

// ── notification centre (bell) ────────────────────────────────────────────
const FEED_MAX = 60;
const FEED_ICON = { usage: "⚠", deploy: "🚀", pr: "⎇", ci: "✗", github: "●" };
function feedGet() { try { return JSON.parse(localGet("feed") || "[]"); } catch { return []; } }
function feedSave(items) { localSet("feed", JSON.stringify(items.slice(0, FEED_MAX))); renderFeed(); }

function pushFeed(item, popup = true) {
  const items = feedGet();
  if (items.some((i) => i.id === item.id)) return;
  items.unshift({ ...item, ts: Date.now(), read: false });
  feedSave(items);
  if (popup && "Notification" in window && Notification.permission === "granted") {
    new Notification(item.title, { body: item.body || "", tag: item.id });
  }
}

function renderFeed() {
  const items = feedGet();
  const unread = items.filter((i) => !i.read).length;
  $("#bell-badge").hidden = !unread;
  $("#bell-badge").textContent = unread;
  $("#feed-list").innerHTML = items.length ? items.map((i) => `<div class="feed-item ${i.read ? "" : "unread"} ${esc(i.level || "")}" data-id="${esc(i.id)}">
    <div><div class="ft">${FEED_ICON[i.kind] || "●"} ${esc(i.title)}</div>${i.body ? `<div class="fb">${esc(i.body)}</div>` : ""}<div class="fw">${esc(new Date(i.ts).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }))}</div></div></div>`).join("") : `<div class="feed-empty">Nothing yet. Usage alerts and GitHub activity show up here.</div>`;
}

function toggleFeed(open) {
  $("#feed-menu").hidden = !open;
  $("#bell-btn").setAttribute("aria-expanded", open);
  if (open && "Notification" in window && Notification.permission === "default") Notification.requestPermission();
}
$("#bell-btn").addEventListener("click", () => toggleFeed($("#feed-menu").hidden));
$("#feed-read").addEventListener("click", () => feedSave(feedGet().map((i) => ({ ...i, read: true }))));
$("#feed-clear").addEventListener("click", () => feedSave([]));
$("#feed-list").addEventListener("click", (e) => {
  const row = e.target.closest(".feed-item");
  if (!row) return;
  const items = feedGet();
  const item = items.find((i) => i.id === row.dataset.id);
  if (!item) return;
  item.read = true;
  feedSave(items);
  if (item.url) window.open(item.url, "_blank", "noopener");
  else if (item.kind === "usage") { showTab("usage"); toggleFeed(false); }
});
document.addEventListener("click", (e) => { if (!e.target.closest("#bell")) toggleFeed(false); });
document.addEventListener("keydown", (e) => { if (e.key === "Escape") toggleFeed(false); });
renderFeed();

// GitHub events: compare each poll with what was seen before. The first poll only
// records the current state, so opening the workshop doesn't announce old runs.
async function pollGithub() {
  if (!state.meta?.gh) return;
  const seen = JSON.parse(localGet("gh.seen") || "null");
  const first = !seen;
  const next = { runs: {}, prs: [], notes: [] };
  const prev = seen || next;
  try {
    const { runs } = await api("GET", "/api/runs");
    for (const r of runs) {
      if (r.error) continue;
      const done = r.conclusion || "";
      next.runs[r.databaseId] = done;
      if (!first && done && prev.runs[r.databaseId] !== done) {
        const deploy = /deploy|release|publish/i.test(r.workflowName);
        const ok = done === "success";
        pushFeed({ id: `run.${r.databaseId}.${done}`, kind: ok ? (deploy ? "deploy" : "github") : "ci", level: ok ? "" : "bad", title: `${deploy ? "Deploy" : r.workflowName} ${ok ? "succeeded" : done}`, body: `${r.workflowName} · ${r.headBranch} · ${r.repo}`, url: r.url });
      }
    }
  } catch { next.runs = prev.runs; }
  try {
    const { prs } = await api("GET", "/api/prs");
    for (const p of prs) {
      const key = `${p.repo}#${p.number}`;
      next.prs.push(key);
      if (!first && !prev.prs.includes(key)) {
        pushFeed({ id: `pr.${key}`, kind: "pr", title: p.role === "reviewer" ? "Review requested" : "New pull request", body: `#${p.number} ${p.title} · ${p.repo}`, url: p.url });
      }
    }
  } catch { next.prs = prev.prs; }
  try {
    const { notifications } = await api("GET", "/api/notifications");
    for (const n of notifications) {
      if (!n.unread) continue;
      next.notes.push(n.id);
      if (!first && !prev.notes.includes(n.id)) pushFeed({ id: `note.${n.id}`, kind: "github", title: n.title, body: `${n.repo} · ${n.type} · ${n.reason}`, url: n.url });
    }
  } catch { next.notes = prev.notes; }
  localSet("gh.seen", JSON.stringify(next));
}

// ── boot ──────────────────────────────────────────────────────────────────
(async function boot() {
  try { state.meta = await api("GET", "/api/meta"); } catch (e) { banner("Can't reach the workshop server: " + e.message); return; }
  $("#links").innerHTML = (state.meta.links || []).map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener">${esc(l.label)}</a>`).join("");
  if (!state.meta.gh) banner("gh is not installed or not on PATH: the GitHub tabs will be empty. brew install gh && gh auth login");
  const tab = localGet("tab");
  if (tab && tab !== "sessions" && $(`#tab-${tab}`)) showTab(tab);
  loadLayout();
  syncPanes();
  await pollSessions();
  setInterval(() => { if (!document.hidden || state.tab === "sessions") pollSessions(); }, 1000);
  setInterval(() => { if (state.tab === "prs") loadPrs(); if (state.tab === "github") { loadRuns(); loadNotes(); } if (state.meta.machines.length) loadMachines(); }, 60000);
  if (state.meta.machines.length) loadMachines();
  loadTodos();
  setInterval(loadTodos, 60000);
  loadGrills();
  routeGrillHash(); // a #grill/<id> link opens that session
  checkPlan();
  setInterval(checkPlan, 60000);
  pollGithub();
  setInterval(pollGithub, 60000);
  // Warm the PR cache so sessions can show their PR.
  if (state.meta.gh) api("GET", "/api/prs").catch(() => {});
})();

// Answer a multi-question prompt: walk the terminal's own menu with keys.
// Single choice: move down to it and press Enter (which moves to the next question).
// Multi choice: move down to each ticked option and press Space, then Right for the next question.
// A last Enter confirms on the Submit tab.
async function submitAnswers(s, box, screenMode) {
  const keys = [];
  box.querySelectorAll("fieldset").forEach((fs) => {
    const multi = fs.dataset.multi === "1";
    const picked = [...fs.querySelectorAll("input")].map((inp, i) => (inp.checked ? i : -1)).filter((i) => i >= 0);
    let at = 0;
    for (const i of picked) {
      for (; at < i; at++) keys.push("Down");
      keys.push(multi ? "Space" : "Enter");
    }
    keys.push(multi ? "Right" : picked.length ? null : "Right");
  });
  if (!screenMode) keys.push("Enter"); // screen mode answers one question at a time
  for (const k of keys.filter(Boolean)) {
    await api("POST", `/api/sessions/${s.id}/key`, { key: k });
    await new Promise((r) => setTimeout(r, 150));
  }
  setTimeout(pollSessions, 300);
}
