"use strict";
// Grill tab: sessions of questions an agent asked, answered by clicking.
// Loaded after app.js, which provides $, api, esc, ago, act, banner, showTab.

const grill = {
  list: [],
  selected: null,
  data: null,
  sig: "",
  drafts: {}, // question id -> text typed in the "own answer" box, kept across redraws
  busy: false,
};

function grillLink(id) { return `${location.origin}/#grill/${id}`; }

async function loadGrills() {
  try {
    grill.list = (await api("GET", "/api/grills")).grills;
    const unsent = grill.list.filter((g) => g.unsent).length;
    const badge = $("#grill-badge");
    badge.hidden = !unsent;
    badge.textContent = unsent;
    renderGrillList();
    if (!grill.selected && grill.list.length) grill.selected = grill.list[0].id;
    if (grill.selected) await loadGrill(grill.selected);
    else renderGrill();
  } catch { /* the sessions poll shows connection trouble */ }
}

async function loadGrill(id) {
  if (grill.busy) return;
  let data;
  try { data = await api("GET", `/api/grills/${id}`); } catch (e) { grill.selected = null; grill.data = null; renderGrill(); return; }
  if (id !== grill.selected) return;
  grill.data = data;
  renderGrill();
}

function renderGrillList() {
  $("#grill-list").innerHTML = grill.list.map((g) => `<div class="srow ${g.id === grill.selected ? "sel" : ""} ${g.unsent && g.answered < g.unsent ? "needs" : ""}" data-grill="${esc(g.id)}">
      <div class="tr"><div class="t">${esc(g.title)}</div></div>
      <div class="m"><span>${g.answered}/${g.total} answered</span>${g.unsent ? `<span>${g.unsent} to send</span>` : "<span>all sent</span>"}<span>${esc(ago(g.updated))}</span></div>
    </div>`).join("") || `<div class="empty">No grill sessions yet. When an agent grills you, it sends a link here.</div>`;
}

function answerLabel(q) {
  const a = q.answer;
  if (!a) return "";
  if (a.kind === "defer") return "Deferred";
  if (a.kind === "custom") return "Your own answer";
  return "Answered";
}

function renderGrill() {
  const g = grill.data;
  const el = $("#grill-detail");
  if (!g) {
    const sig = "empty";
    if (grill.sig !== sig) { el.innerHTML = `<div class="empty">Select a grill session.</div>`; grill.sig = sig; }
    return;
  }
  const sig = JSON.stringify(g);
  if (sig === grill.sig) return;
  grill.sig = sig;
  const scroll = $(".grill-qs", el)?.scrollTop || 0;
  const todo = g.questions.filter((q) => !q.sent);
  const missing = todo.filter((q) => !q.answer).length;
  const cards = g.questions.map((q) => {
    const a = q.answer;
    const opts = q.options.map((o, i) => `<button class="choice ${a?.kind === "option" && a.index === i ? "on" : ""}" data-opt="${i}" ${q.sent ? "disabled" : ""}>
        <span class="num">${i + 1}</span>
        <span><b>${esc(o.label)}</b>${q.recommended === i ? `<span class="rec">Recommended</span>` : ""}${o.description ? `<small>${esc(o.description)}</small>` : ""}</span></button>`).join("");
    const own = a?.kind === "custom" ? a.text : grill.drafts[q.id] || "";
    return `<div class="question gq ${q.sent ? "sent" : a ? "done" : ""}" data-q="${esc(q.id)}">
      <div class="qh">${esc(q.id.toUpperCase())}${q.sent ? " · sent" : a ? " · " + answerLabel(q).toLowerCase() : ""}</div>
      <div class="qt">${esc(q.title)}</div>
      ${q.body ? `<div class="md gbody">${renderMarkdown(q.body)}</div>` : ""}
      <div class="choices">${opts}</div>
      ${q.sent ? (a ? `<div class="small">Sent: ${esc(a.kind === "option" ? q.options[a.index].label : a.kind === "custom" ? a.text : "deferred")}</div>` : "") : `<form class="other">
        <input placeholder="Or type your own answer" aria-label="Your own answer for ${esc(q.id)}" value="${esc(own)}" class="${a?.kind === "custom" ? "on" : ""}">
        <button class="primary">${a?.kind === "custom" ? "Update" : "Use"}</button>
        <button type="button" data-defer class="${a?.kind === "defer" ? "on" : ""}">Defer</button>
      </form>`}
    </div>`;
  }).join("");
  const target = g.session_id ? "" : `<span class="small bad-text">No agent session linked: answers can't be sent.</span>`;
  el.innerHTML = `<div class="grill-head"><h2>${esc(g.title)}</h2><span class="small">${esc(ago(g.created))}${g.session_id ? " · agent " + esc(g.session_id.slice(0, 8)) : ""}</span><span class="grow"></span><button data-copylink class="small-btn" title="Copy link to this session">Copy link</button><button data-delgrill class="small-btn warn">Delete</button></div>
    <div class="grill-qs">${cards}</div>
    <div class="grill-foot">
      <span class="small">${todo.length ? (missing ? `${missing} of ${todo.length} still to answer` : `All ${todo.length} answered`) : "Everything is sent. Waiting for the agent's next round."}</span>${target}
      <span class="grow"></span>
      <button class="primary" data-send ${todo.length && !missing && g.session_id ? "" : "disabled"}>Send to agent</button>
    </div>`;
  $(".grill-qs", el).scrollTop = scroll;
}

async function grillAnswer(qid, answer) {
  const id = grill.selected;
  grill.busy = true;
  try {
    grill.data = await api("POST", `/api/grills/${id}/answer`, { question: qid, answer });
    grill.busy = false;
    renderGrill();
    loadGrills();
  } catch (e) { banner(e.message); } finally { grill.busy = false; }
}

$("#grill-list").addEventListener("click", (e) => {
  const row = e.target.closest("[data-grill]");
  if (row) { location.hash = "grill/" + row.dataset.grill; }
});

$("#grill-detail").addEventListener("input", (e) => {
  const card = e.target.closest("[data-q]");
  if (card && e.target.matches(".other input")) grill.drafts[card.dataset.q] = e.target.value;
});

$("#grill-detail").addEventListener("submit", (e) => {
  e.preventDefault();
  const card = e.target.closest("[data-q]");
  const text = $("input", card).value.trim();
  if (!text) return banner("Type an answer first, or pick an option.");
  grillAnswer(card.dataset.q, { kind: "custom", text });
});

$("#grill-detail").addEventListener("click", async (e) => {
  const b = e.target.closest("button");
  if (!b || !grill.data) return;
  const card = b.closest("[data-q]");
  const q = card && grill.data.questions.find((x) => x.id === card.dataset.q);
  if (b.dataset.opt !== undefined) {
    const i = Number(b.dataset.opt);
    const same = q.answer?.kind === "option" && q.answer.index === i;
    return grillAnswer(q.id, same ? null : { kind: "option", index: i });
  }
  if (b.dataset.defer !== undefined) return grillAnswer(q.id, q.answer?.kind === "defer" ? null : { kind: "defer" });
  if (b.dataset.copylink !== undefined) {
    try { await navigator.clipboard.writeText(grillLink(grill.selected)); banner("Link copied."); } catch { banner(grillLink(grill.selected)); }
    return;
  }
  if (b.dataset.delgrill !== undefined) {
    if (!confirm("Delete this grill session?")) return;
    await act(() => api("POST", `/api/grills/${grill.selected}/delete`, {}));
    grill.selected = null; grill.data = null; grill.sig = "";
    return loadGrills();
  }
  if (b.dataset.send !== undefined) {
    b.disabled = true;
    try {
      grill.data = await api("POST", `/api/grills/${grill.selected}/send`, {});
      banner("Sent to the agent.");
      renderGrill();
      loadGrills();
    } catch (err) { banner(err.message); b.disabled = false; }
  }
});

// #grill/<id> opens the tab on that session: this is the link the agent sends.
function routeGrillHash() {
  const m = location.hash.match(/^#grill(?:\/([a-f0-9]{8,32}))?$/);
  if (!m) return;
  if (m[1]) { grill.selected = m[1]; grill.sig = ""; grill.data = null; }
  if (state.tab !== "grill") showTab("grill"); else loadGrills();
}
window.addEventListener("hashchange", routeGrillHash);
setInterval(() => { if (state.tab === "grill" && !document.hidden) loadGrills(); }, 3000);
setInterval(() => { if (state.tab !== "grill") loadGrills(); }, 30000); // keeps the badge fresh
