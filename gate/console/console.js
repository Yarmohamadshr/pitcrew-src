// PitCrew owner console. Talks only to the gate it is served from; the login lives in httpOnly
// cookies this script can't read. Every value from the server goes into the page as TEXT
// (textContent), never as HTML: an ad that contains <script> shows up as those characters.
"use strict";

const $ = (id) => document.getElementById(id);
let me = null;               // {user_id, role}
let tab = "inbox";
const watching = new Map();  // approval_id → poll timer, after a click
let drawerRun = null;        // the run whose timeline is open
let shownIds = null;         // the approvals currently drawn in the inbox
let shownAlertIds = null;    // the alerts currently drawn in mission control

// ---------------------------------------------------------------- tiny DOM helper
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "width") el.style.width = v;   // CSSOM, allowed by the page's CSP (a style="" attribute isn't)
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  return el;
}
const money = (n) => "$" + Number(n).toFixed(n < 1 ? 3 : 2);
const when = (iso) => iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }) : "";
const clock = (iso) => new Date(iso).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", second: "2-digit" });
const words = (s) => String(s || "").replaceAll("_", " ");
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const isOwner = () => me && me.role === "owner";

// ---------------------------------------------------------------- talking to the gate
function csrf() {
  const m = document.cookie.match(/(?:^|; )pc_csrf=([^;]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}
async function api(path, opts = {}, retried = false) {
  const init = { method: opts.method || "GET", credentials: "same-origin", headers: {} };
  if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["content-type"] = "application/json"; }
  if (init.method !== "GET") init.headers["X-CSRF-Token"] = csrf();
  const r = await fetch(path, init);
  if (r.status === 401 && !retried && !path.startsWith("/auth/")) {
    const ok = await fetch("/auth/refresh", { method: "POST", credentials: "same-origin" });
    if (ok.ok) return api(path, opts, true);
    showLogin();
    throw new Error("Your login ended. Log in again.");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.message || `The gate answered ${r.status}.`);
  return { status: r.status, data };
}

// ---------------------------------------------------------------- login
function showLogin() {
  me = null;
  $("app").hidden = true; $("who").hidden = true; $("login").hidden = false;
}
$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  $("login-error").textContent = "";
  try {
    const { data } = await api("/auth/login", { method: "POST", body: { email: f.get("email"), password: f.get("password") } });
    e.target.reset();
    start(data);
  } catch (err) { $("login-error").textContent = err.message; }
});
$("logout").addEventListener("click", async () => {
  await api("/auth/logout", { method: "POST" }).catch(() => {});
  showLogin();
});

function start(who) {
  me = who;
  $("login").hidden = true; $("app").hidden = false; $("who").hidden = false;
  $("who-name").textContent = `${who.email || "Signed in"} · ${who.role}`;
  $("start").disabled = !isOwner();
  refresh();
}

// ---------------------------------------------------------------- tabs
function show(which) {
  tab = which;
  $("tab-inbox").setAttribute("aria-selected", which === "inbox");
  $("tab-mc").setAttribute("aria-selected", which === "mc");
  $("tab-lot").setAttribute("aria-selected", which === "lot");
  $("inbox").hidden = which !== "inbox"; $("mc").hidden = which !== "mc"; $("lot").hidden = which !== "lot";
  refresh();
}
$("tab-inbox").addEventListener("click", () => show("inbox"));
$("tab-mc").addEventListener("click", () => show("mc"));
$("tab-lot").addEventListener("click", () => show("lot"));

// ---------------------------------------------------------------- the inbox
function headline(a) {
  const s = a.summary || {};
  const who = words(a.agent).replace(/^./, (c) => c.toUpperCase());
  if (a.action === "deploy_site") return `${who} wants to put the website live`;
  if (a.action === "publish_post") return `${who} wants to post on ${cap(words(s.channel)) || "social media"} (slot ${s.slot})`;
  if (a.action === "enable_checkout") return `${who} wants to turn on online checkout`;
  if (a.action === "send_email") return `${who} wants to send the ${s.kind === "follow_up" ? "follow-up" : "launch"} email`;
  return `${who} wants to ${words(a.action)}`;
}
function checkChips(checks) {
  return h("ul", { class: "checks", "aria-label": "What the checks found" }, checks.map((c) => {
    const kind = !c.passed ? "bad" : (c.layer === "injection" || c.quote) ? "flag" : "ok";
    const label = !c.passed ? "blocked" : kind === "flag" ? "look" : "passed";
    return h("li", { class: kind }, `${words(c.layer)}: ${label}`);
  }));
}
function statusLine(a) {
  const text = {
    running: a.action === "deploy_site" || a.action === "publish_post" ? "Putting it live…" : "Working on it…",
    done: a.verified ? "Done, and checked live." : "Done.",
    failed: `Failed: ${(a.result && a.result.error) || "no reason given"}`,
    refused: "Rejected.",
  }[a.status];
  return text ? h("p", { class: `status-line ${a.status}`, role: "status" }, text) : null;
}
function ticket(a) {
  const s = a.summary || {};
  const body = [];
  if (s.subject) body.push(h("p", {}, h("strong", {}, "Subject: "), s.subject));
  if (s.text) body.push(h("blockquote", { class: "quote" }, s.text));
  if (a.action === "deploy_site") body.push(h("p", {}, h("button", { class: "plain", type: "button",
    onclick: () => openPreview(a) }, "Preview the website"), " ", h("span", { class: "quiet" }, `build ${s.build_id}`)));
  const looks = a.needs_a_look.length ? h("ul", { class: "looks", "aria-label": "Needs a look" },
    a.needs_a_look.map((c) => h("li", {}, c.rule || words(c.layer), c.quote ? [": ", h("q", {}, c.quote)] : ""))) : null;
  const reason = h("input", { type: "text", maxlength: 500, placeholder: "Optional note", "aria-label": "Note with your decision" });
  const line = h("div", {}, statusLine(a));
  const approve = h("button", { class: "go", type: "button", disabled: !isOwner() }, "Approve");
  const reject = h("button", { class: "stop", type: "button", disabled: !isOwner() }, "Reject");
  const decide = async (decision) => {
    approve.disabled = reject.disabled = true;
    try {
      const { data } = await api(`/approvals/${a.approval_id}/decision`, { method: "POST", body: { decision, reason: reason.value } });
      line.replaceChildren(statusLine({ ...a, status: data.status, result: data.result, verified: data.verified }) || "");
      if (data.status === "running") watch(a, line);
    } catch (err) {
      line.replaceChildren(h("p", { class: "error" }, err.message));
      approve.disabled = reject.disabled = !isOwner();
    }
  };
  approve.addEventListener("click", () => decide("approve"));
  reject.addEventListener("click", () => decide("reject"));
  return h("article", { class: "ticket" + (a.needs_a_look.length ? " has-flags" : "") },
    h("h3", {}, headline(a)),
    h("p", { class: "meta" }, `Asked ${when(a.created_at)} · launch ${a.run_id}`),
    ...body, checkChips(a.checks), looks,
    h("div", { class: "decide" }, h("label", {}, "Note", reason), approve, reject),
    isOwner() ? null : h("p", { class: "quiet" }, "Only the owner can approve or reject."),
    line);
}
function watch(a, line) {   // after Approve: the work runs in the background; poll until it ends
  clearInterval(watching.get(a.approval_id));
  const t = setInterval(async () => {
    try {
      const { data } = await api(`/approvals/${a.approval_id}`);
      line.replaceChildren(statusLine(data) || "");
      if (data.status !== "running") { clearInterval(t); watching.delete(a.approval_id); shownIds = null; setTimeout(refresh, 2500); }
    } catch { /* the next tick tries again */ }
  }, 1500);
  watching.set(a.approval_id, t);
}
async function loadInbox() {
  const [{ data: pending }, { data: decided }] = await Promise.all([api("/approvals"), api("/approvals?status=decided")]);
  $("inbox-count").textContent = pending.length || "";
  const ids = pending.map((a) => a.approval_id).join();
  if (watching.size === 0 && ids !== shownIds) {   // redraw only when the list changed: a half-typed note survives
    shownIds = ids;
    $("tickets").replaceChildren(...(pending.length ? pending.map(ticket)
      : [h("div", { class: "empty" }, h("h3", {}, "Nothing is waiting for you."),
          h("p", {}, "When an agent wants to publish something, it shows up here first."))]));
  }
  $("decided").replaceChildren(...decided.slice(0, 15).map((a) => h("div", { class: "decided-row" },
    h("span", {}, headline(a)), h("span", { class: `pill ${a.status}` }, words(a.status)),
    h("span", { class: "quiet" }, `${a.decision}d ${when(a.decided_at)}${a.reason ? ` · “${a.reason}”` : ""}`))));
}

// ---------------------------------------------------------------- mission control
async function loadMissionControl() {
  const [{ data: mc }, { data: alerts }] = await Promise.all([api(`/runs${$("show-tests").checked ? "?tests=true" : ""}`), api("/alerts")]);
  $("alert-count").textContent = mc.open_alerts || "";
  $("today").textContent = money(mc.today_usd);
  $("cap").textContent = `Each launch may spend at most ${money(mc.run_budget_usd)}.`;
  $("checkout").textContent = mc.checkout_on ? "On" : "Off";
  $("checkout-off").hidden = !(mc.checkout_on && isOwner());

  const alertIds = alerts.map((al) => `${al.alert_id}:${al.count}`).join(",");
  if (alertIds !== shownAlertIds) {   // redraw only when the alerts changed: a half-typed note survives
    shownAlertIds = alertIds;
    $("alerts").replaceChildren(...(alerts.length ? alerts.map(alertRow)
      : [h("p", { class: "quiet" }, "No open alerts.")]));
  }

  if (!mc.runs.length) $("runs").replaceChildren(h("tr", {}, h("td", { colspan: 5, class: "quiet" }, "No launches yet. Start one above.")));
  else $("runs").replaceChildren(...mc.runs.map((r) => {
    const pct = Math.min(100, (r.cost_usd / r.budget_usd) * 100);
    return h("tr", {},
      h("td", {}, when(r.started_at)),
      h("td", {}, h("span", { class: `pill ${r.status}` }, r.status), r.test ? h("span", { class: "quiet" }, " test") : ""),
      h("td", {}, h("div", { class: "budget" }, h("div", { class: "track" }, h("div", { class: "fill" + (pct > 80 ? " high" : ""), width: `${pct}%` })),
        `${money(r.cost_usd)} of ${money(r.budget_usd)}`)),
      h("td", {}, r.waiting ? `${r.waiting} for you` : ""),
      h("td", {}, h("button", { class: "link", type: "button", onclick: () => openRun(r.run_id) }, "Timeline"),
        r.trace_url ? [" · ", h("a", { href: r.trace_url, target: "_blank", rel: "noopener" }, "Trace")] : ""));
  }));
}
function alertRow(al) {
  const note = h("input", { type: "text", required: true, minlength: 3, maxlength: 300, placeholder: "Why is it closed?", "aria-label": "Note" });
  const form = h("form", {}, note, h("button", { class: "plain", type: "submit", disabled: !isOwner() }, "Close alert"));
  const msg = h("p", { class: "error" });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try { await api(`/alerts/${al.alert_id}/resolve`, { method: "POST", body: { note: note.value } }); refresh(); }
    catch (err) { msg.textContent = err.message; }
  });
  return h("div", { class: `alert-row ${al.level}` },
    h("strong", {}, `${words(al.kind)}${al.count > 1 ? ` (${al.count} times)` : ""}`),
    h("span", {}, al.todo), h("span", { class: "quiet" }, `Last ${when(al.last_at)}`), form, msg);
}
$("show-tests").addEventListener("change", refresh);
$("checkout-off").addEventListener("click", async () => {
  await api("/settings/checkout/off", { method: "POST" }).catch((e) => { $("start-msg").textContent = e.message; });
  refresh();
});
$("start").addEventListener("click", async () => {
  $("start").disabled = true; $("start-msg").textContent = "Starting…";
  try {
    const { data } = await api("/runs", { method: "POST", body: { start_crew: true } });
    $("start-msg").textContent = "Started. Requests will show up under Waiting for you.";
    openRun(data.run_id);
  } catch (err) { $("start-msg").textContent = err.message; }
  $("start").disabled = !isOwner();
  refresh();
});

// ---------------------------------------------------------------- the lot: mark a car sold
// Two clicks, no browser dialog: "Mark sold" turns into "Yes, CM-1001 is sold". The gate checks
// again (owner only, confirm_stock_no must match, a car in a shopper's checkout hold is refused).
let arming = null;           // the stock_no whose button is waiting for the second click
function takedownText(c) {
  if (c.status !== "sold") return "";
  if (c.takedown === "running") return "Taking ads down…";
  if (c.takedown === "done") return `Down, checked live${c.takedown_s != null ? ` (${Math.round(c.takedown_s)} s)` : ""}`;
  if (c.takedown === "failed") return `Not down yet: ${c.takedown_error || "retrying"}`;
  return "";
}
function carRow(c) {
  const msg = h("span", { class: "error" });
  let action = "";
  if (c.status !== "sold" && isOwner()) {
    const armed = arming === c.stock_no;
    action = h("button", { class: armed ? "stop" : "plain", type: "button", onclick: async (e) => {
      if (arming !== c.stock_no) { arming = c.stock_no; loadLot(); return; }
      e.target.disabled = true; arming = null;
      try { await api(`/cars/${c.stock_no}/sold`, { method: "POST", body: { confirm_stock_no: c.stock_no } }); }
      catch (err) { msg.textContent = err.message; return; }
      loadLot();
    } }, armed ? `Yes, ${c.stock_no} is sold` : "Mark sold");
  }
  const cancel = arming === c.stock_no ? h("button", { class: "link", type: "button",
    onclick: () => { arming = null; loadLot(); } }, "Cancel") : "";
  return h("tr", {},
    h("td", {}, h("strong", {}, `${c.year} ${c.make} ${c.model}`), ` ${c.trim || ""}`, h("br"), h("span", { class: "quiet" }, c.stock_no)),
    h("td", {}, "$" + Number(c.price_usd).toLocaleString()),
    h("td", {}, h("span", { class: `pill car-${c.status}` }, c.status)),
    h("td", {}, c.reservation_no ? `${c.reservation_no} · $${c.deposit_usd} deposit` : ""),
    h("td", {}, h("span", { class: `pill ${c.takedown || ""}` }, takedownText(c))),
    h("td", {}, action, " ", cancel, msg));
}
async function loadLot() {
  const { data: cars } = await api("/lot");
  $("cars").replaceChildren(...cars.map(carRow));
}

// ---------------------------------------------------------------- the drawer: timeline or preview
function openDrawer(title, ...body) {
  const opening = $("drawer").hidden;
  $("drawer-title").textContent = title;
  $("drawer-body").replaceChildren(...body.filter((b) => b != null && b !== ""));
  $("drawer").hidden = false;
  if (opening) $("drawer-close").focus();   // a 5-second refresh must not steal the focus
}
$("drawer-close").addEventListener("click", () => { $("drawer").hidden = true; drawerRun = null; });
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("drawer").hidden) $("drawer-close").click(); });

function openPreview(a) {
  drawerRun = null;
  openDrawer("What would go live",
    h("p", { class: "quiet" }, "Scripts and forms are switched off in this preview."),
    h("iframe", { src: a.summary.preview, title: "Website preview", sandbox: "allow-same-origin" }));
}
async function openRun(runId) {
  drawerRun = runId;
  await drawRun();
}
async function drawRun() {
  if (!drawerRun) return;
  const { data: r } = await api(`/runs/${drawerRun}`);
  const stop = r.status === "running" || r.status === "paused"
    ? h("button", { class: "stop", type: "button", disabled: !isOwner(), onclick: async () => {
        await api(`/runs/${r.run_id}/stop`, { method: "POST" }).catch(() => {}); drawRun(); refresh(); } }, "Stop this launch")
    : null;
  openDrawer(`Launch ${r.run_id}`,
    h("p", {}, h("span", { class: `pill ${r.status}` }, r.status), ` · ${money(r.cost_usd)} of ${money(r.budget_usd)}`,
      r.build_id ? ` · live build ${r.build_id}` : "",
      r.trace_url ? [" · ", h("a", { href: r.trace_url, target: "_blank", rel: "noopener" }, "Open the trace")] : ""),
    r.failure_reason ? h("p", { class: "error" }, r.failure_reason) : "",
    stop,
    h("ol", { class: "timeline" }, r.timeline.map((e) =>
      h("li", { class: e.kind }, h("time", { datetime: e.at }, clock(e.at)), e.text))),
    r.cost_by_agent.length ? h("table", { class: "runs" },
      h("thead", {}, h("tr", {}, h("th", {}, "Agent"), h("th", {}, "AI calls"), h("th", {}, "Cost"), h("th", {}, "Model time"))),
      h("tbody", {}, r.cost_by_agent.map((c) => h("tr", {}, h("td", {}, words(c.agent)), h("td", {}, c.calls),
        h("td", {}, money(c.usd)), h("td", {}, `${(c.ms / 1000).toFixed(1)} s`))))) : "");
}

// ---------------------------------------------------------------- refresh loop
let busy = false;
async function refresh() {
  if (!me || busy) return;
  busy = true;
  try {
    if (tab === "inbox") await loadInbox(); else if (tab === "lot") await loadLot(); else await loadMissionControl();
    if (drawerRun && !$("drawer").hidden) await drawRun();
  } catch (err) { console.warn(err.message); }
  busy = false;
}
setInterval(() => { if (!document.hidden) refresh(); }, 5000);

api("/auth/me").then(({ data }) => start(data)).catch(() => showLogin());
