/* Purchase Order dashboard - talks to the Django JSON API (/api/pos/...) */
(() => {
const $ = s => document.querySelector(s);
const esc = s => String(s).replace(/[&<>"]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const fmt = d => { const x = new Date(d); return isNaN(x) ? esc(d) : x.toLocaleDateString("en-GB", {day:"2-digit", month:"short", year:"numeric"}); };
const blank = v => v === "" || v == null;
const cell = (c, v, cur) => blank(v) ? "—" : c.type === "date" ? fmt(v) : c.type === "money" ? (cur ? cur + " " : "") + Number(v).toLocaleString("en-US", {minimumFractionDigits: 2, maximumFractionDigits: 2})
  : c.type === "num" ? Number(v).toLocaleString("en-US", {maximumFractionDigits: 3}) : esc(v);
const store = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) || d; } catch (e) { return d; } };
const CSRF = document.querySelector('meta[name="csrf-token"]').content;
const label = s => s === "Partial" ? "Partially received" : s === "Open" ? "Not scanned" : s;   // scan status only; SAP status stays Open/Closed/Cancelled

const api = {
  async get(url) { const r = await fetch(url); if (!r.ok) throw new Error(r.status); return r.json(); },
  list: p => api.get("/api/pos/?" + new URLSearchParams(p)),
  po: id => api.get(`/api/pos/${encodeURIComponent(id)}/`),
  status: () => api.get("/api/sap/status/"),
  async sync(full) { const r = await fetch("/api/sap/sync/" + (full ? "?full=1" : ""), {method: "POST", headers: {"X-CSRFToken": CSRF}}); return {ok: r.ok, ...(await r.json())}; },
  async setItem(id, serial, model) {
    const r = await fetch(`/api/items/${id}/serial/`, {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": CSRF},
      body: JSON.stringify({serial, model})});
    return {ok: r.ok, status: r.status, ...(await r.json())};
  },
  async scanAny(serial, model, po_number) {
  const r = await fetch("/api/scan/", {
    method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": CSRF},
    body: JSON.stringify({serial, model, po_number: po_number || ""})});
  return {ok: r.ok, status: r.status, ...(await r.json())};
  },
  async scanUrl(url, po_number, scoped) {
    const r = await fetch("/api/scan/url/", {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": CSRF},
      body: JSON.stringify({url, po_number: po_number || "", scoped: !!scoped})});
    return {ok: r.ok, status: r.status, ...(await r.json())};
  },
  async scan(id, serial, model) {
    const r = await fetch(`/api/pos/${encodeURIComponent(id)}/scan/`, {
      method: "POST", headers: {"Content-Type": "application/json", "X-CSRFToken": CSRF},
      body: JSON.stringify({serial, model})});
    return {ok: r.ok, status: r.status, ...(await r.json())};
  },
  
};

let schema = null, vis = {}, lastList = null, cur = null, sortK = "order_date", sortD = "asc", flash = null, pend = {}, scanning = false, timer, drafts = {}, editing = null, rowErr = {};
let page = 1, size = Number(store("po.size", 25));
function toast(m) { const t = $("#t"); t.textContent = m; t.style.display = "block"; clearTimeout(toast.h); toast.h = setTimeout(() => t.style.display = "none", 2400); }

/* ---------- Column pickers ---------- */
const GROUPS = {req: "Requested PO-line fields", std: "Other standard fields", other: "Other SAP fields (incl. user-defined)", master: "Item master fields"};
function setSchema(s) {
  const sig = JSON.stringify([s.list.map(c => c.key), s.items.map(c => c.key + c.avail)]);
  if (schema && schema._sig === sig) return;
  s._sig = sig; schema = s;
  const keep = (w, def) => { const k = store("po.cols2." + w, null); return k ? k.filter(x => s[w].some(c => c.key === x)) : def; };
  vis.list = keep("list", s.list.filter(c => c.default).map(c => c.key));
  vis.items = keep("items", s.items.filter(c => c.default && c.avail !== false).map(c => c.key));
  [["list", "#lmenu", () => lastList && renderList()], ["items", "#imenu", () => cur && renderDetail()]].forEach(([w, sel, redraw]) => {
    const cols = s[w].filter(c => c.key !== "po_number" && c.avail !== false);
    const box = c => `<label><input type="checkbox" value="${esc(c.key)}" ${vis[w].includes(c.key) ? "checked" : ""}> ${esc(c.label)}</label>`;
    let html = cols.length > 12 ? `<input type="search" class="mf" placeholder="Filter fields…">` : "";
    html += w === "items" ? Object.keys(GROUPS).map(g => { const L = cols.filter(c => c.group === g); return L.length ? `<h6>${GROUPS[g]} (${L.length})</h6>` + L.map(box).join("") : ""; }).join("")
                          : cols.map(box).join("");
    $(sel).innerHTML = html;
    $(sel).onchange = e => {
      if (e.target.type !== "checkbox") return;
      vis[w] = [...$(sel).querySelectorAll("input[type=checkbox]:checked")].map(i => i.value);
      localStorage.setItem("po.cols2." + w, JSON.stringify(vis[w])); redraw();
    };
    $(sel).oninput = e => {
      if (!e.target.classList.contains("mf")) return;
      const q = e.target.value.toLowerCase();
      $(sel).querySelectorAll("label").forEach(l => l.style.display = l.textContent.toLowerCase().includes(q) ? "" : "none");
    };
  });
}
const shown = w => schema[w].filter(c => vis[w].includes(c.key) && c.key !== "po_number" && c.avail !== false);

/* ---------- PO list ---------- */
async function loadList() {
  lastList = await api.list({q: $("#q").value, status: $("#fs").value, sap_status: $("#fx").value, supplier: $("#fv").value,
                             sort: sortK, dir: sortD, page, page_size: size});
  page = lastList.page.number;                 // the server clamps out-of-range pages
  setSchema(lastList.columns); renderList();
}
const first = () => { page = 1; return loadList(); };                       // any filter/sort/size change -> page 1
const go = n => { page = n; loadList().then(() => scrollTo(0, 0)); };

function renderList() {
  const data = lastList, cols = shown("list");
  const fv = $("#fv");
  if (fv.options.length === 1) fv.innerHTML += data.suppliers.map(s => `<option>${esc(s)}</option>`).join("");
  const th = c => `<th class="${c.sortable ? "s" : ""} ${c.type === "money" || c.type === "num" ? "r" : ""}" ${c.sortable ? `data-k="${c.key}"` : ""}>${esc(c.label)}${c.sortable ? " ↕" : ""}</th>`;
  $("#lhead").innerHTML = th(schema.list[0]) + cols.map(th).join("") + `<th class="r">Items</th><th>Scan progress</th><th>Status</th>`;
  $("#rows").innerHTML = data.results.map(p => `<tr data-id="${esc(p.po_number)}">
    <td class="mono"><b>${esc(p.po_number)}</b></td>${cols.map(c => `<td class="${c.type === "money" || c.type === "num" ? "r" : ""} ${c.type === "longtext" ? "lt" : ""}">${cell(c, p.fields[c.key], p.currency)}</td>`).join("")}
    <td class="r">${p.item_count}</td>
    <td><div class="prog"><i style="width:${p.item_count ? p.scanned_count / p.item_count * 100 : 0}%"></i></div><small class="mute">${p.scanned_count}/${p.item_count} scanned</small></td>
    <td><span class="tag ${p.status}">${label(p.status)}</span></td></tr>`).join("");
  $("#none").classList.toggle("hide", data.results.length > 0);
  const pg = data.page;
  $("#pager").classList.toggle("hide", pg.count === 0);
  $("#pinfo").textContent = `${pg.start}–${pg.end} of ${pg.count} purchase orders`;
  $("#ppage").textContent = `Page ${pg.number} of ${pg.pages}`;
  $("#pfirst").disabled = $("#pprev").disabled = pg.number <= 1; $("#plast").disabled = $("#pnext").disabled = pg.number >= pg.pages;
  const k = data.kpis;
  const sapCard = n => `<div class="kpi clk" data-sap="${n}" title="Show ${n} POs"><span>${n} POs (SAP)</span><b>${k[n].toLocaleString("en-US")}</b></div>`;
  $("#kpis").innerHTML = `<div class="kpi"><span>Total POs</span><b>${k.total.toLocaleString("en-US")}</b></div>` +
    ["Open", "Closed", "Cancelled"].map(sapCard).join("") +
    [["Partially received", k.Partial], ["Complete", k.Complete], ["Instruments scanned", `${k.scanned}/${k.items}`]]
      .map(x => `<div class="kpi"><span>${x[0]}</span><b>${x[1]}</b></div>`).join("");
}

/* ---------- SAP status / sync ----------
   The server syncs with SAP in the background. This page only polls a tiny status endpoint and re-reads
   the list from the local database whenever a newer sync has finished. */
let lastSyncAt = null, manualSync = false;
const hhmm = d => new Date(d).toLocaleTimeString("en-GB", {hour: "2-digit", minute: "2-digit"});
async function loadStatus() {
  const s = await api.status(), p = $("#src"), b = $("#sync");
  b.classList.toggle("hide", !s.configured);
  if (!s.configured) { p.textContent = "Demo data · SAP not connected"; p.className = "pill"; return s; }
  b.disabled = s.running; b.textContent = s.running ? "Syncing…" : "↻ Sync now";
  b.title = "Fetch the latest changes from SAP now (Shift+click = full re-sync)";
  const at = s.last && s.last.at;
  if (s.running) {
    p.className = "pill"; p.textContent = "Syncing with SAP…"; p.title = s.progress || "";
  } else if (!s.last) {
    p.className = "pill"; p.textContent = "SAP configured · waiting for first sync";
  } else if (!s.last.ok) {
    p.className = "pill bad"; p.textContent = "Last SAP sync failed" + (s.last_ok_at ? ` · data from ${hhmm(s.last_ok_at)}` : ""); p.title = s.last.message || "";
  } else {
    p.className = "pill ok"; p.textContent = `${s.auto ? "Live from SAP" : "SAP synced"} · updated ${hhmm(s.last_ok_at)} · ${s.total_pos.toLocaleString("en-US")} POs`;
    p.title = (s.auto ? `Updates automatically every ${Math.round(s.interval / 60 * 10) / 10} min. ` : "") + (s.last.message || "");
  }
  if (lastSyncAt !== null && at && at !== lastSyncAt && !s.running) {      // a sync finished since the last poll
    if (!cur) loadList().catch(() => {});
    if (manualSync) { manualSync = false; toast(s.last.ok ? `Synced from SAP · ${s.last.po_count} POs updated` : (s.last.message || "SAP sync failed")); }
  }
  if (!s.running || lastSyncAt === null) lastSyncAt = at || "";
  return s;
}
async function pollStatus() {
  let wait = 10000;
  try { if (!document.hidden) { const s = await loadStatus(); if (s.running) wait = 2500; } } catch (e) {}
  setTimeout(pollStatus, wait);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden) loadStatus().catch(() => {}); });
$("#sync").onclick = async e => {
  const b = $("#sync"); b.disabled = true; b.textContent = "Syncing…"; manualSync = true;
  try {
    const r = await api.sync(e.shiftKey);
    if (!r.ok) { manualSync = false; toast(r.error || "Couldn’t start the SAP sync"); }
    else if (!r.started) toast("A sync is already running");
  } catch (err) { manualSync = false; toast("Couldn’t reach the dashboard server"); }
  loadStatus().catch(() => {});
};

/* ---------- PO detail ---------- */
const poStatus = p => { const a = p.items.filter(i => i.serial).length; return a === 0 ? "Open" : a === p.items.length ? "Complete" : "Partial"; };
const KEY = ["supplier", "supplier_code", "supplier_ref", "order_date", "delivery_due", "doc_status", "doc_total"];

/* Serial number / Scanned model / Status cells. These are the only columns not from SAP, so they are typed
   directly in the row. Pending rows (and the row being edited) show inputs; assigned rows show text + a pencil. */
function cellsFor(i) {
  const d = drafts[i.id] || {}, open = !i.serial || editing === i.id, err = rowErr[i.id];
  if (!open) return `<td class="mono">${esc(i.serial)}</td><td class="mono">${esc(i.scanned_model) || "—"}</td>
    <td class="nw"><span class="tag Assigned">Assigned</span> <button class="ibtn" data-edit="${i.id}" title="Edit serial / model" aria-label="Edit">✎</button></td>`;
  const inp = (f, ph, v) => `<input class="cellin mono${err ? " bad" : ""}" data-f="${f}" data-id="${i.id}" value="${esc(d[f] ?? v)}" placeholder="${ph}" aria-label="${ph}" autocomplete="off">`;
  return `<td>${inp("sn", "Serial no.", i.serial)}</td><td>${inp("mn", "Model no.", i.scanned_model)}</td>
    <td class="nw"><span class="tag ${i.status}">${i.status}</span> <button class="ibtn ok" data-save="${i.id}" title="Save (Enter)" aria-label="Save">✓</button>${editing === i.id ? ` <button class="ibtn" data-cancel="${i.id}" title="Cancel (Esc)" aria-label="Cancel">✕</button>` : ""}
    ${err ? `<div class="rowerr">${esc(err)}</div>` : ""}</td>`;
}
async function saveRow(id) {
  const tr = document.querySelector(`#irows input[data-id="${id}"]`)?.closest("tr"); if (!tr || !cur) return;
  const sn = tr.querySelector('[data-f="sn"]').value.trim(), mn = tr.querySelector('[data-f="mn"]').value.trim();
  const item = cur.items.find(x => x.id === id);
  if (!sn && !mn) { if (item.serial && editing === id && confirm("Clear the serial and model for " + item.code + "?")) { } else { rowErr[id] = item.serial ? null : "Enter the serial and model number."; return renderDetail(); } }
  else if (!sn || !mn) { rowErr[id] = "Enter both serial and model number."; drafts[id] = {sn, mn}; return renderDetail(); }
  let res; try { res = await api.setItem(id, sn, mn); } catch (e) { rowErr[id] = "Couldn’t reach the server."; return renderDetail(); }
  if (!res.ok) { rowErr[id] = res.error || "Save failed."; drafts[id] = {sn, mn}; return renderDetail(); }
  const k = cur.items.findIndex(x => x.id === id); cur.items[k] = res.item;
  delete drafts[id]; delete rowErr[id]; editing = null; flash = id; renderDetail(); setTimeout(() => flash = null, 2500);
  const nxt = document.querySelector('#irows input[data-f="sn"]'); if (nxt && res.item.serial) nxt.focus();
  if (cur.items.every(x => x.serial)) toast(cur.po_number + " fully scanned ✓");
}
$("#irows").addEventListener("input", e => { const t = e.target.closest(".cellin"); if (!t) return; const id = +t.dataset.id; (drafts[id] = drafts[id] || {})[t.dataset.f] = t.value; });
$("#irows").addEventListener("keydown", e => {
  const t = e.target.closest(".cellin"); if (!t) return; const id = +t.dataset.id;
  if (e.key === "Enter") { e.preventDefault(); e.stopPropagation(); const mn = t.closest("tr").querySelector('[data-f="mn"]'); if (t.dataset.f === "sn" && !mn.value.trim()) mn.focus(); else saveRow(id); }
  else if (e.key === "Escape" && editing === id) { e.stopPropagation(); editing = null; delete drafts[id]; delete rowErr[id]; renderDetail(); }
});
$("#irows").addEventListener("click", e => {
  const b = e.target.closest("button"); if (!b) return;
  if (b.dataset.save) saveRow(+b.dataset.save);
  else if (b.dataset.edit) { editing = +b.dataset.edit; renderDetail(); document.querySelector(`#irows input[data-id="${editing}"]`)?.focus(); }
  else if (b.dataset.cancel) { const id = +b.dataset.cancel; editing = null; delete drafts[id]; delete rowErr[id]; renderDetail(); }
});

function renderDetail() {
  const p = cur, s = poStatus(p), a = p.items.filter(i => i.serial).length;
  setSchema(p.columns);
  $("#cid").textContent = p.po_number;
  const H = Object.fromEntries(p.header.map(h => [h.key, h]));
  const one = h => `<div class="${h.type === "longtext" ? "lt" : ""}"><span>${esc(h.label)}</span><b class="${h.type === "longtext" ? "lt" : ""}">${cell(h, h.value, p.currency)}</b></div>`;
  $("#meta").innerHTML = KEY.map(k => H[k]).filter(h => h && !blank(h.value)).map(one).join("") +
    `<div><span>Scan status</span><b><span class="tag ${s}">${label(s)}</span></b></div><div><span>Scanned</span><b>${a} of ${p.items.length} items</b></div>` +
    (p.stale ? `<div class="lt"><span>SAP</span><b style="color:var(--warn)">SAP unreachable – showing the last synced copy</b></div>` : "");
  $("#moregrid").innerHTML = p.header.filter(h => !KEY.includes(h.key) && h.key !== "po_number" && !blank(h.value)).map(one).join("") +
    p.extra.map(x => `<div><span class="mono">${esc(x.key)}</span><b>${esc(x.value)}</b></div>`).join("");
  const cols = shown("items");
  const th = c => `<th class="${c.type === "money" || c.type === "num" ? "r" : ""}">${esc(c.label)}</th>`;
  $("#ihead").innerHTML = cols.map(th).join("") + "<th>Serial number</th><th>Scanned model</th><th>Status</th>";
  const q = $("#iq").value.toLowerCase(), f = $("#is").value;
  const L = p.items.filter(i => (!f || i.status === f) && (!q || (i.code + i.description + i.model + Object.values(i.fields).join(" ")).toLowerCase().includes(q)));
  $("#irows").innerHTML = L.map(i => `<tr class="${i.id === flash ? "flash" : ""}">${cols.map(c => `<td class="${c.type === "money" || c.type === "num" ? "r" : ""} ${c.key === "item_code" || c.key === "expected_model" ? "mono" : ""} ${c.type === "longtext" ? "lt" : ""}">${c.key === "item_code" ? `<b>${cell(c, i.fields[c.key])}</b>` : cell(c, i.fields[c.key], i.fields.line_currency || p.currency)}</td>`).join("")}
    ${cellsFor(i)}</tr>`).join("");
  $("#inone").classList.toggle("hide", L.length > 0);
}
async function openPO(id) {
  stopScan(); drafts = {}; rowErr = {}; editing = null; cur = await api.po(id);
  if (cur.stale) toast("SAP unreachable – showing last synced data");
  $("#iq").value = ""; $("#is").value = "";
  $("#list").classList.add("hide"); $("#detail").classList.remove("hide");
  location.hash = id; scrollTo(0, 0); renderDetail();
}
function closePO() { stopScan(); drafts = {}; rowErr = {}; editing = null; cur = null; $("#detail").classList.add("hide"); $("#list").classList.remove("hide"); history.replaceState(null, "", location.pathname); loadList(); }

/* ---------- Scanning ----------
   From the PO list: matches across all open POs. Inside a PO: matches that PO only.
   The user never picks an item - the model number on the label finds it. */
const keys = i => [i.model, i.code, i.ean].filter(Boolean).map(k => k.toUpperCase());
const SERIAL_KEY = /^(S\/?N|SERIAL(\s*(NO|NUMBER|NUM|#))?\.?)$/i;
const MODEL_KEY = /^(M\/?N|MODEL(\s*(NO|NUMBER|NUM|#|NAME))?\.?|P\/?N|PART(\s*(NO|NUMBER))?|ITEM(\s*(NO|CODE))?|CODE|EAN|ORDER\s*CODE)$/i;
function pick(o, k, v) { k = k.trim().replace(/[_-]+/g, " "); v = String(v).trim(); if (!v) return;
  if (SERIAL_KEY.test(k)) o.sn = o.sn || v; else if (MODEL_KEY.test(k)) o.mn = o.mn || v; }
function parse(raw) {
  const o = {};
  try { const j = JSON.parse(raw); if (j && typeof j === "object") { Object.entries(j).forEach(([k, v]) => typeof v !== "object" && pick(o, k, v)); if (o.sn || o.mn) return o; } } catch (e) {}
  try { const u = new URL(raw); u.searchParams.forEach((v, k) => pick(o, k, v)); if (o.sn || o.mn) return o; } catch (e) {}
  raw.split(/[|;,\n\r]+/).forEach(p => { const m = p.match(/^\s*([^:=]+?)\s*[:=]\s*(.+)$/); if (m) pick(o, m[1], m[2]); });
  return o;
}
function say(html, kind, link) {
  const r = $("#res"); r.className = "res " + kind;
  r.innerHTML = `<span>${html}</span>` + (link ? `<a data-po="${esc(link)}">Open ${esc(link)}</a>` : "");
}
function step() { $("#step").textContent = pend.sn && !pend.mn ? "Scan model" : pend.mn && !pend.sn ? "Scan serial" : "Ready"; }
function startScan() {
  scanning = true; pend = {}; step(); $("#choices").classList.add("hide");
  $("#area").classList.remove("hide"); $("#start").classList.add("hide"); $("#startg").classList.add("hide");
  say(cur ? `Scanning is on — just scan each instrument’s QR code. The serial number is read from the page and assigned to the matching item in ${esc(cur.po_number)}; no need to click anything.`
          : `Scanning is on — just scan each instrument’s QR code. The matching item is found across your open purchase orders; no need to click anything.`, "info");
  $("#scan").focus();
}
function stopScan() {
  scanning = false; pend = {}; step();
  $("#area").classList.add("hide"); $("#manual").classList.add("hide"); $("#choices").classList.add("hide");
  $("#start").classList.remove("hide"); $("#startg").classList.remove("hide"); $("#res").className = "res hide";
}

/* serial + model -> server -> item marked scanned. Returns true when an item was assigned. */
async function submit(sn, mn, poNumber, url) {
  $("#choices").classList.add("hide");
  let res;
  try { res = url ? await api.scanUrl(url, cur ? cur.po_number : poNumber, !!cur)
                  : cur ? await api.scan(cur.po_number, sn, mn) : await api.scanAny(sn, mn, poNumber); }
  catch (e) { say("Couldn’t reach the server. Try again.", "err"); return false; }
  if (res.status === 300 && res.choices) {            // same model pending on several POs: one tap to choose
    if (res.extracted) { sn = res.extracted.serial; mn = res.extracted.model; }   // page already read: retry without re-fetching it
    say(esc(res.error), "info");
    $("#choices").innerHTML = res.choices.map(c => `<button class="btn" data-po="${esc(c.po_number)}"><b class="mono">${esc(c.po_number)}</b> <span>${esc(c.supplier)}</span> <span class="mute">${esc(c.code)} · ${esc(c.description)} · ${fmt(c.order_date)}</span></button>`).join("");
    $("#choices").classList.remove("hide"); $("#choices")._retry = {sn, mn};
    return false;
  }
  if (!res.ok) {
    const x = res.extracted, seen = x && (x.serial || (x.models || []).length) ? ` (read: serial ${x.serial || "—"}, model ${(x.models || []).join(" / ") || "—"})` : "";
    say(esc(res.error || "Scan failed.") + esc(seen), "err", res.other_po); return false;
  }
  const it = res.item, where = res.po_number || it.po_number;
  if (cur && cur.po_number === where) { const i = cur.items.findIndex(x => x.id === it.id); if (i >= 0) cur.items[i] = it; flash = it.id; renderDetail(); setTimeout(() => flash = null, 2500); }
  say(`Serial <b class="mono">${esc(it.serial)}</b> assigned to <b class="mono">${esc(it.code)}</b> (${esc(it.description)}${it.scanned_model ? ", model " + esc(it.scanned_model) : ""}) on <b class="mono">${esc(where)}</b>.`, "ok", cur ? null : where);
  if (!cur) loadList();                                 // refresh progress and KPIs behind the panel
  if (cur && cur.items.every(x => x.serial)) { stopScan(); toast(cur.po_number + " fully scanned ✓"); }
  return true;
}

const isUrl = v => /^https?:\/\/\S+$/i.test(v);
async function onScan(raw) {
  raw = raw.trim(); if (!raw || !scanning) return;
  if (isUrl(raw)) {                                      // product-page QR: server reads serial + model and matches SAP
    pend = {}; step();
    let host = ""; try { host = new URL(raw).host; } catch (e) {}
    say(`Reading ${esc(host || "scanned page")}…`, "info");
    await submit("", "", "", raw);
    return;
  }
  const p = parse(raw);
  if (!p.sn && !p.mn) {                                  // bare value: decide which half of the pair it is
    if (pend.sn) p.mn = raw; else if (pend.mn) p.sn = raw;
    else if (cur && cur.items.some(i => keys(i).includes(raw.toUpperCase()))) p.mn = raw; else p.sn = raw;
  }
  Object.assign(pend, p); step();
  if (!(pend.sn && pend.mn)) {
    say(pend.sn ? `Serial <b class="mono">${esc(pend.sn)}</b> captured — now scan the model number.` : `Model <b class="mono">${esc(pend.mn)}</b> captured — now scan the serial number.`, "info");
    return;
  }
  const {sn, mn} = pend; pend = {}; step();
  await submit(sn, mn);
}
let chain = Promise.resolve();                           // scans are handled one after another, never dropped
const enqueue = raw => { chain = chain.then(() => onScan(raw)).catch(e => { console.error(e); say("Something went wrong handling that scan. Please scan it again.", "err"); }); };
$("#scan").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); const v = e.target.value; e.target.value = ""; enqueue(v); } });

/* Hands-free capture. A USB/Bluetooth scanner is a keyboard that "types" the code very fast and ends with Enter,
   so while scanning is on we watch the whole page: a burst of fast keystrokes is taken as a scan wherever the
   focus is (table cell, search box, button, nothing). Normal typing is slower and is left alone, so manual
   entry in a row still works. The first few characters reach the focused field before we can tell it is a scan,
   so they are taken back out of that field once the burst is confirmed. */
const FAST_MS = 60, IDLE_MS = 150, CONFIRM = 3, MIN_LEN = 4;   // CONFIRM = fast gaps (i.e. 4 chars) before it counts as a scanner, not a fast typist
const wedge = {buf: "", last: 0, fast: 0, leak: null, idle: null, done: 0};
const now = () => performance.now();
function wedgeReset() { clearTimeout(wedge.idle); wedge.buf = ""; wedge.fast = 0; wedge.leak = null; }
function wedgeFlush() {
  clearTimeout(wedge.idle);
  const raw = wedge.buf, ok = wedge.fast >= CONFIRM && raw.length >= MIN_LEN;
  wedgeReset();
  if (!ok) return false;
  wedge.done = now(); $("#scan").value = ""; enqueue(raw); return true;
}
function wedgeKey(e) {
  if (!scanning || e.isComposing || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.target.closest && e.target.closest("#manual")) return;        // the manual-entry boxes are deliberate typing
  const t = now(), k = e.key, field = e.target.matches && e.target.matches("input,textarea") ? e.target : null;
  if (k === "Enter" || k === "Tab") {
    if (wedge.fast >= CONFIRM && wedge.buf.length >= MIN_LEN && t - wedge.last <= IDLE_MS) { e.preventDefault(); e.stopPropagation(); wedgeFlush(); }
    else if (k === "Enter" && t - wedge.done < 400) { e.preventDefault(); e.stopPropagation(); }   // scanner's Enter arriving after the idle flush
    else wedgeReset();
    return;
  }
  if (k.length !== 1) return;                                         // Shift, arrows, F-keys ... are not part of the code
  if (wedge.buf && t - wedge.last <= FAST_MS) {                       // continuing a burst
    wedge.fast++;
    if (wedge.fast === CONFIRM && wedge.leak) {                       // burst confirmed: it IS a scanner - undo the chars that leaked into the field
      const L = wedge.leak; wedge.leak = null;
      if (L.el.isConnected && L.el.value !== L.value) { L.el.value = L.value; L.el.dispatchEvent(new Event("input", {bubbles: true})); }
    }
  } else {                                                            // start of something new (maybe a scan, maybe typing)
    wedgeReset();
    wedge.leak = field && field.id !== "scan" ? {el: field, value: field.value} : null;
    wedge.buf = "";
  }
  wedge.buf += k; wedge.last = t;
  if (wedge.fast >= CONFIRM) { e.preventDefault(); e.stopPropagation(); }   // swallow every key of a confirmed burst
  clearTimeout(wedge.idle);
  wedge.idle = setTimeout(() => { if (wedge.fast >= CONFIRM) wedgeFlush(); else wedgeReset(); }, IDLE_MS);   // scanners with no Enter suffix
}
document.addEventListener("keydown", wedgeKey, true);
document.addEventListener("keyup", e => { if (scanning && wedge.fast >= CONFIRM && e.key === " ") e.preventDefault(); }, true);


$("#choices").addEventListener("click", e => { const b = e.target.closest("[data-po]"), r = $("#choices")._retry; if (b && r) submit(r.sn, r.mn, b.dataset.po); });

/* ---------- Wiring ---------- */
$("#start").onclick = startScan; $("#stop").onclick = stopScan; $("#back").onclick = closePO;
$("#rows").addEventListener("click", e => { const r = e.target.closest("tr"); if (r) openPO(r.dataset.id); });
$("#res").addEventListener("click", e => { const a = e.target.closest("[data-po]"); if (a) openPO(a.dataset.po); });
["fs", "fx", "fv"].forEach(i => $("#" + i).addEventListener("input", first));
$("#q").addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(first, 250); });
$("#ps").value = size;
$("#ps").addEventListener("input", e => { size = Number(e.target.value); localStorage.setItem("po.size", size); first(); });
$("#pprev").onclick = () => go(page - 1); $("#pnext").onclick = () => go(page + 1);
$("#pfirst").onclick = () => go(1); $("#plast").onclick = () => go(lastList.page.pages);
["iq", "is"].forEach(i => $("#" + i).addEventListener("input", renderDetail));
$("#kpis").addEventListener("click", e => { const c = e.target.closest("[data-sap]"); if (!c) return; $("#fx").value = $("#fx").value === c.dataset.sap ? "" : c.dataset.sap; first(); });
$("#reset").onclick = () => { $("#q").value = ""; $("#fs").value = ""; $("#fx").value = ""; $("#fv").value = ""; first(); };
$("#lhead").addEventListener("click", e => { const th = e.target.closest("th.s"); if (!th) return; sortD = sortK === th.dataset.k && sortD === "asc" ? "desc" : "asc"; sortK = th.dataset.k; first(); });
document.addEventListener("click", e => { if (scanning && !e.target.closest("input,select,button,a,video")) $("#scan").focus(); });
addEventListener("keydown", e => { if (e.key === "Escape" && scanning) stopScan(); });
addEventListener("hashchange", () => { const h = decodeURIComponent(location.hash.slice(1)); if (h && (!cur || cur.po_number !== h)) openPO(h).catch(() => {}); else if (!h && cur) closePO(); });
(async () => { await loadStatus().catch(() => {}); pollStatus(); await loadList(); const h = decodeURIComponent(location.hash.slice(1)); if (h) openPO(h).catch(() => {}); })();
})();
