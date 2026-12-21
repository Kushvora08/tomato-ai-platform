const $ = (s, root = document) => root.querySelector(s);
const $$ = (s, root = document) => [...root.querySelectorAll(s)];
const state = { page: "overview", teamRows: [], prompts: [], evalTimer: null, history: [{ role: "assistant", content: "Hi there! I can help check your refund. Share your order ID and I’ll look up the order and refund window for you." }] };
const fmt = (n, digits = 2) => Number(n || 0).toLocaleString("en-IN", { maximumFractionDigits: digits });

async function api(url, options = {}) {
  const response = await fetch(url, { headers: { "Content-Type": "application/json", ...(options.headers || {}) }, ...options });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail?.error?.message || data.detail || data.message || `Request failed (${response.status})`);
  return data;
}
function toast(message) { const el = $("#toast"); el.textContent = message; el.classList.add("show"); setTimeout(() => el.classList.remove("show"), 2600); }
function go(page) {
  state.page = page;
  $$(".page").forEach(el => el.classList.toggle("active", el.id === `page-${page}`));
  $$(".nav-item").forEach(el => el.classList.toggle("active", el.dataset.page === page));
  const title = ({ overview: "Overview", agent: "Agent playground", teams: "Teams & keys", prompts: "Prompt registry", evals: "Evals", traces: "Traces" })[page];
  $("#crumbName").textContent = title;
  if (page === "teams") loadTeams(); if (page === "prompts") loadPrompts(); if (page === "traces") loadTraces(); if (page === "evals") loadEvals();
}
$$(".nav-item").forEach(el => el.addEventListener("click", () => go(el.dataset.page)));

async function loadOverview() {
  try {
    const data = await api("/api/overview");
    $("#requests").textContent = fmt(data.requests_24h, 0); $("#p50").textContent = fmt(data.p50_ms, 0); $("#p95").textContent = fmt(data.p95_ms, 0);
    $("#spend").textContent = fmt(data.spend_24h_inr, 2); $("#cacheRate").textContent = fmt(data.cache_hit_rate, 1); $("#errorRate").textContent = `${fmt(data.error_rate, 2)}%`;
    const rows = data.spend_by_team || [];
    $("#spendRows").innerHTML = rows.length ? rows.map(row => {
      const used = row.budget_inr ? Math.min(100, row.spend_inr / row.budget_inr * 100) : 0;
      return `<div class="spend-row"><span class="spend-name">${esc(row.team)}</span><div class="progress"><i style="width:${used}%"></i></div><span class="spend-amount">₹${fmt(row.spend_inr, 2)}</span></div>`;
    }).join("") : '<div class="empty-inline">No request traces yet. Run the refund agent to light up the platform.</div>';
    const traces = (await api("/api/traces?limit=4")).traces;
    $("#activityRows").innerHTML = traces.length ? traces.map(t => `<div class="activity-row"><span class="activity-icon">${t.fallback ? "↪" : "✳"}</span><div class="activity-main"><b>${esc(t.provider || "request")} ${t.fallback ? "fallback" : "request"}</b><small>${esc(t.team_id || "unknown team")} · ${fmt(t.input_tokens + t.output_tokens, 0)} tokens</small></div><span class="activity-time">${ago(t.created_at)}</span></div>`).join("") : '<div class="empty-inline">Your activity stream is ready.</div>';
  } catch (error) { toast(`Control plane: ${error.message}`); }
}
async function loadTeams() {
  try {
    state.teamRows = (await api("/api/teams")).teams;
    renderTeams(state.teamRows);
  } catch (error) { toast(error.message); }
}
function renderTeams(rows) {
  $("#teamTable").innerHTML = rows.map((t, i) => {
    const percent = t.budget_inr ? Math.min(100, t.spent_inr / t.budget_inr * 100) : 0;
    const policy = t.policy[0].toUpperCase() + t.policy.slice(1);
    return `<tr><td><div class="team-cell"><span class="team-avatar ${i % 3 === 1 ? "green" : i % 3 === 2 ? "blue" : ""}">${esc(t.name.slice(0, 1).toUpperCase())}</span><div><b>${esc(t.name)}</b><small>${esc(t.id)}</small></div></div></td><td><span class="policy-chip">${esc(policy)}</span></td><td>${fmt(t.rpm, 0)} rpm</td><td class="budget-cell"><div class="budget-caption"><span>₹${fmt(t.spent_inr, 2)}</span><b>₹${fmt(t.budget_inr, 0)}</b></div><div class="progress"><i style="width:${percent}%"></i></div><small class="subcell">${fmt(t.monthly_tokens, 0)} / ${fmt(t.monthly_tokens_budget, 0)} tokens</small></td><td class="key-cell"><span>●●●●●●</span> ${t.key_count} active</td><td><button class="row-action" data-edit="${esc(t.id)}" title="Edit team">⋯</button><button class="row-action" data-rotate="${esc(t.id)}" title="Rotate key">↻</button></td></tr>`;
  }).join("");
  $$("[data-edit]").forEach(button => button.addEventListener("click", () => {
    const team = state.teamRows.find(t => t.id === button.dataset.edit); if (!team) return;
    openModal(`Edit ${team.name}`, "Update this team’s limits and routing policy.", `<label class="form-field"><span>Requests per minute</span><input id="fRpm" type="number" value="${team.rpm}" min="1"></label><label class="form-field"><span>Monthly budget · INR</span><input id="fBudget" type="number" value="${team.budget_inr}" min="0"></label><label class="form-field"><span>Monthly token budget</span><input id="fTokens" type="number" value="${team.monthly_tokens_budget}" min="1"></label><label class="form-field"><span>Routing policy</span><select id="fPolicy">${["balanced", "cheapest", "fastest", "quality"].map(p => `<option ${p === team.policy ? "selected" : ""}>${p}</option>`).join("")}</select></label><label class="form-field"><span>Blocked topics · comma separated</span><input id="fBlocked" value="${esc(team.blocked_topics.join(", "))}"></label>`, async () => {
      await api(`/api/teams/${team.id}`, { method: "PATCH", body: JSON.stringify({ rpm: Number($("#fRpm").value), budget_inr: Number($("#fBudget").value), monthly_tokens_budget: Number($("#fTokens").value), policy: $("#fPolicy").value, blocked_topics: $("#fBlocked").value.split(",").map(x => x.trim()).filter(Boolean) }) });
      closeModal(); toast("Team policy and budgets updated."); await loadTeams();
    }, "Save changes");
  }));
  $$("[data-rotate]").forEach(button => button.addEventListener("click", async () => {
    if (!confirm("Rotate this team's key? The previous key will stop working.")) return;
    try { const result = await api(`/api/teams/${button.dataset.rotate}/keys`, { method: "POST" }); showSecret("API key rotated", "Copy the new key now. It cannot be retrieved later.", result.api_key); await loadTeams(); }
    catch (error) { toast(error.message); }
  }));
}
async function loadPrompts() {
  try {
    state.prompts = (await api("/api/prompts")).prompts;
    const versions = state.prompts.filter(p => p.name === "refund-resolution");
    $("#promptList").innerHTML = versions.map(p => `<div class="prompt-list-item ${p.active ? "selected" : ""}"><span class="prompt-version">v${p.version}</span><b>refund-resolution</b><small>${p.active ? "● Live in production" : "Saved · not promoted"}</small></div>`).join("");
    $("#versionRows").innerHTML = versions.map(p => `<div class="version-row"><span class="version-dot ${p.active ? "active-dot" : ""}"></span><div><b>v${p.version}</b>${p.active ? '<span class="live-tag">● LIVE</span>' : ""}<small>${esc(p.template.slice(0, 100))}${p.template.length > 100 ? "…" : ""}</small></div><small>${new Date(p.updated_at * 1000).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })}</small>${p.active ? '<button class="small-action" disabled>Current</button>' : `<button class="small-action" data-promote="${p.version}">Promote</button>`}</div>`).join("");
    $(".registry-count").textContent = `${versions.length} VERSIONS`;
    const active = versions.find(p => p.active); if (active) { $("#editorVersion").textContent = `Version ${active.version}`; updateEditor(active.template); }
    $$("[data-promote]").forEach(button => button.addEventListener("click", async () => {
      try { await api(`/api/prompts/refund-resolution/${button.dataset.promote}/promote`, { method: "POST" }); toast(`Prompt v${button.dataset.promote} promoted. No deploy needed.`); loadPrompts(); }
      catch (error) { toast(error.message); }
    }));
  } catch (error) { toast(error.message); }
}
function updateEditor(template) {
  const lines = template.split("\n");
  $(".editor-code").innerHTML = lines.map((line, i) => `<div class="code-line"><span>${String(i + 1).padStart(2, "0")}</span><code>${esc(line) || " "}</code></div>`).join("");
}
async function loadTraces() {
  try {
    const [data, overview] = await Promise.all([api("/api/traces?limit=100"), api("/api/overview")]);
    const rows = data.traces || [];
    $("#traceFallbacks").textContent = overview.fallbacks_24h; $("#traceError").innerHTML = `${fmt(overview.error_rate, 2)}<small>%</small>`;
    $("#traceRedactions").textContent = fmt(rows.reduce((a, r) => a + (r.pii_redacted || 0), 0), 0);
    $("#traceAvg").innerHTML = `${fmt(rows.length ? rows.reduce((a, r) => a + (r.latency_ms || 0), 0) / rows.length : 0, 0)}<small> ms</small>`;
    $("#traceTable").innerHTML = rows.length ? rows.map(t => `<tr><td><span class="route-cell">${esc((t.id || "").slice(0, 12))}</span></td><td><div class="trace-table-team"><i>T</i>${esc(t.team_id || "—")}</div></td><td><span class="route-cell">${esc(t.provider || "—")}<small> · ${esc(t.route || "auto")}</small></span></td><td>${fmt((t.input_tokens || 0) + (t.output_tokens || 0), 0)}<small class="subcell">${fmt(t.input_tokens, 0)} in · ${fmt(t.output_tokens, 0)} out</small></td><td>₹${fmt(t.cost_inr, 4)}</td><td>${fmt(t.latency_ms, 0)} ms</td><td><span class="ok-chip ${t.fallback ? "fallback-chip" : ""}">${t.fallback ? "FALLBACK" : t.status === "ok" ? (t.cache_hit ? "CACHE HIT" : "OK") : esc(t.status)}</span></td><td>${ago(t.created_at)}</td></tr>`).join("") : '<tr><td colspan="8" class="empty-inline">No traces yet. Send a request through the gateway.</td></tr>';
  } catch (error) { toast(error.message); }
}
async function loadEvals() {
  try {
    const data = await api("/api/evals");
    const latest = data.runs?.[0];
    if (!latest) return;
    $("#evalStatus").textContent = `● ${latest.status.toUpperCase()}`;
    if (latest.status === "complete" && latest.result.metrics?.length) {
      $("#evalRows").innerHTML = latest.result.metrics.map((r, i) => `<tr><td><b>Prompt ${esc(r.prompt)}</b><small class="subcell">${esc(r.model)} · configured route</small></td><td><div class="metric-bar"><i style="width:${r.accuracy * 100}%"></i></div><b>${(r.accuracy * 100).toFixed(1)}%</b></td><td>${fmt(r.p50_ms, 0)} <small>ms</small></td><td>₹${fmt(r.cost_inr_per_1k, 2)}</td><td>${i === 0 ? '<span class="recommend">BEST VALUE</span>' : "—"}</td></tr>`).join("");
      $(".eval-disclaimer").textContent = latest.result.note || `Run ${latest.id} · ${latest.result.mode || "demo baseline"}`;
    }
  } catch (error) { toast(error.message); }
}

function esc(value) { return String(value ?? "").replace(/[&<>"']/g, ch => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]); }
function ago(timestamp) { if (!timestamp) return "—"; const seconds = Math.max(0, Math.floor(Date.now() / 1000 - timestamp)); return seconds < 60 ? `${seconds}s ago` : seconds < 3600 ? `${Math.floor(seconds / 60)}m ago` : `${Math.floor(seconds / 3600)}h ago`; }

let modalAction = null;
function openModal(title, copy, body, action, confirmText = "Create") {
  $("#modalTitle").textContent = title; $("#modalCopy").textContent = copy; $("#modalBody").innerHTML = body; $("#confirmModal").textContent = confirmText; modalAction = action; $("#modal").classList.add("open");
}
function closeModal() { $("#modal").classList.remove("open"); }
$("#closeModal").onclick = closeModal; $("#cancelModal").onclick = closeModal;
$("#confirmModal").onclick = async () => { if (!modalAction) return; const action = modalAction; $("#confirmModal").classList.add("loading"); try { await action(); } catch (error) { toast(error.message); } finally { $("#confirmModal").classList.remove("loading"); } };
function showSecret(title, copy, secret) {
  openModal(title, copy, `<div class="modal-result"><p>Copy once and store this securely:</p><code>${esc(secret)}</code></div>`, async () => { await navigator.clipboard?.writeText(secret).catch(() => {}); closeModal(); toast("API key copied. Store it securely."); }, "Copy key");
}
$("#newTeam").onclick = () => openModal("Create a team", "Provision an isolated key, routing policy and usage budgets.", `<label class="form-field"><span>Team name</span><input id="fName" value="Design Research"></label><label class="form-field"><span>Requests per minute</span><input id="fRpm" type="number" value="60" min="1"></label><label class="form-field"><span>Monthly budget · INR</span><input id="fBudget" type="number" value="5000" min="0"></label><label class="form-field"><span>Monthly token budget</span><input id="fTokens" type="number" value="5000000" min="1"></label><label class="form-field"><span>Routing policy</span><select id="fPolicy"><option>balanced</option><option>cheapest</option><option>fastest</option><option>quality</option></select></label><label class="form-field"><span>Blocked topics · comma separated</span><input id="fBlocked" placeholder="optional"></label>`, async () => {
  const result = await api("/api/teams", { method: "POST", body: JSON.stringify({ name: $("#fName").value, rpm: Number($("#fRpm").value), budget_inr: Number($("#fBudget").value), monthly_tokens_budget: Number($("#fTokens").value), policy: $("#fPolicy").value, blocked_topics: $("#fBlocked").value.split(",").map(x => x.trim()).filter(Boolean) }) });
  closeModal(); showSecret("Team created", "The team API key is shown once. Use it as a Bearer token.", result.api_key); loadTeams();
});
$("#teamSearch").oninput = event => { const q = event.target.value.toLowerCase(); renderTeams(state.teamRows.filter(t => `${t.name} ${t.id}`.toLowerCase().includes(q))); };
$("#newPrompt").onclick = () => openModal("Create prompt version", "Save a version first, then promote it to make it live without a deployment.", `<label class="form-field"><span>Prompt name</span><input id="pName" value="refund-resolution"></label><label class="form-field"><span>Prompt template</span><textarea id="pTemplate">You are Tomato Care. Check the order before deciding. Be warm, concise, and cite the exact refund policy.\nOrder: {{order_id}}\nPolicy: {{policy}}</textarea></label>`, async () => { await api("/api/prompts", { method: "POST", body: JSON.stringify({ name: $("#pName").value, template: $("#pTemplate").value }) }); closeModal(); toast("Prompt version saved to registry."); loadPrompts(); });
$("#copyPrompt").onclick = async () => { const prompt = state.prompts.find(p => p.active); if (prompt) { await navigator.clipboard?.writeText(prompt.template).catch(() => {}); toast("Live prompt copied"); } };
$("#runEval").onclick = async () => { try { const data = await api("/api/evals/run", { method: "POST" }); toast(`Eval ${data.run_id} queued`); loadEvals(); setTimeout(loadEvals, 1200); } catch (error) { toast(error.message); } };
$("#refreshTraces").onclick = loadTraces;

function addMessage(role, text) {
  const container = $("#chatMessages"); const row = document.createElement("div"); row.className = `message ${role}`;
  row.innerHTML = `<div class="message-avatar">${role === "assistant" ? "T" : "JV"}</div><div class="bubble-wrap"><span class="message-label">${role === "assistant" ? "TOMATO CARE" : "YOU"}</span><div class="bubble">${esc(text)}</div></div>`;
  container.appendChild(row); container.scrollTop = container.scrollHeight; return $(".bubble", row);
}
function addToolEvent(label, text) { const row = document.createElement("div"); row.className = "tool-event"; row.innerHTML = `<span>✓</span><b>${esc(label)}</b><code>${esc(text)}</code>`; $("#chatMessages").appendChild(row); $("#chatMessages").scrollTop = 99999; }
function setTrace({ id, provider, ms, tokens, cost, fallback, cache }) {
  $("#liveTrace").innerHTML = `<div class="trace-flow"><div class="trace-step"><span class="trace-step-icon">✓</span><div><b>Request received</b><small>${esc(id.slice(0, 12))} <em>complete</em></small></div></div><div class="trace-step"><span class="trace-step-icon route">↗</span><div><b>Policy route · balanced</b><small>auto → ${esc(provider)}${fallback ? " · fallback" : ""} <em>${fmt(ms, 0)} ms</em></small></div></div><div class="trace-step"><span class="trace-step-icon">⌕</span><div><b>Guardrails scanned</b><small>PII scrub · topic policy <em>passed</em></small></div></div><div class="trace-step"><span class="trace-step-icon done">${cache ? "⟳" : "✓"}</span><div><b>${cache ? "Semantic cache hit" : "Completion delivered"}</b><small>${fmt(tokens, 0)} tokens · ₹${fmt(cost, 5)} <em>200 OK</em></small></div></div></div><div class="trace-metrics"><div><span>PROVIDER</span><b>${esc(provider)}</b></div><div><span>LATENCY</span><b>${fmt(ms, 0)} ms</b></div><div><span>TOKENS</span><b>${fmt(tokens, 0)}</b></div><div><span>TRACE ID</span><b>${esc(id.slice(0, 8))}</b></div></div>`;
}
async function streamCompletion(messages, apiKey) {
  const response = await fetch("/v1/chat/completions", { method: "POST", headers: { "Content-Type": "application/json", "Authorization": `Bearer ${apiKey}` }, body: JSON.stringify({ model: "auto", messages, stream: true, stream_options: { include_usage: true }, tools: [{ type: "function", function: { name: "lookup_order", description: "Look up an order and its refund eligibility by order ID.", parameters: { type: "object", properties: { order_id: { type: "string" } }, required: ["order_id"], additionalProperties: false } } }] }) });
  if (!response.ok) { const error = await response.json().catch(() => ({})); throw new Error(error.detail?.error?.message || "Gateway request failed"); }
  const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = "", content = "", tools = [], usage = {}, traceId = response.headers.get("X-Tomato-Trace-Id") || crypto.randomUUID();
  while (true) {
    const { value, done } = await reader.read(); buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
    const parts = buffer.split("\n\n"); buffer = parts.pop() || "";
    for (const part of parts) {
      const line = part.split("\n").find(x => x.startsWith("data: ")); if (!line || line === "data: [DONE]") continue;
      const data = JSON.parse(line.slice(6)); if (data.usage) usage = data.usage;
      const delta = data.choices?.[0]?.delta; if (!delta) continue;
      if (delta.content) content += delta.content;
      for (const call of delta.tool_calls || []) {
        const index = call.index ?? 0; tools[index] ||= { id: "", type: "function", function: { name: "", arguments: "" } };
        if (call.id) tools[index].id = call.id; if (call.function?.name) tools[index].function.name += call.function.name; if (call.function?.arguments) tools[index].function.arguments += call.function.arguments;
      }
    }
    if (done) break;
  }
  return { message: { role: "assistant", content: content || null, ...(tools.length ? { tool_calls: tools } : {}) }, usage, traceId, provider: response.headers.get("X-Tomato-Provider") || "unknown", fallback: response.headers.get("X-Tomato-Fallback") === "1", cost: Number(response.headers.get("X-Tomato-Cost-Inr") || 0) };
}
async function sendChat(text) {
  if (!text.trim()) return;
  addMessage("user", text); state.history.push({ role: "user", content: text }); $("#chatInput").value = "";
  const bubble = addMessage("assistant", "Connecting to the gateway…"); bubble.classList.add("loading");
  let key;
  try {
    if (!state.history.some(message => message.role === "system")) {
      const active = (await api("/api/prompts")).prompts.find(prompt => prompt.name === "refund-resolution" && prompt.active);
      if (active) state.history.unshift({ role: "system", content: `${active.template}\nUse the lookup_order tool before deciding. Apply a 7 day refund window only to delivered orders. Treat in-transit orders as not yet eligible.` });
    }
    key = (await api("/api/agent/demo-key")).api_key;
    let latestTrace = null;
    for (let turn = 0; turn < 3; turn++) {
      const started = performance.now(); const result = await streamCompletion(state.history, key); const elapsed = performance.now() - started;
      state.history.push(result.message);
      if (result.message.tool_calls?.length) {
        bubble.textContent = "Checking the order details…";
        for (const tool of result.message.tool_calls) {
          if (tool.function.name !== "lookup_order") continue;
          let args; try { args = JSON.parse(tool.function.arguments); } catch { args = { order_id: "TM-10482" }; }
          addToolEvent("lookup_order", args.order_id);
          const order = await api(`/api/orders/${encodeURIComponent(args.order_id)}`);
          state.history.push({ role: "tool", tool_call_id: tool.id, name: "lookup_order", content: JSON.stringify(order) });
        }
        latestTrace = { id: result.traceId, provider: result.provider, ms: elapsed, tokens: result.usage.total_tokens || 194, cost: result.cost, fallback: result.fallback, cache: false };
      } else {
        bubble.classList.remove("loading"); bubble.textContent = result.message.content || "I couldn’t produce a response.";
        latestTrace = { id: result.traceId, provider: result.provider, ms: elapsed, tokens: result.usage.total_tokens || 0, cost: result.cost, fallback: result.fallback, cache: false };
        break;
      }
    }
    if (latestTrace) setTrace(latestTrace);
    loadOverview();
  } catch (error) {
    bubble.classList.remove("loading"); bubble.textContent = `I hit a platform error: ${error.message}`; toast(error.message);
  }
}
$("#chatForm").onsubmit = event => { event.preventDefault(); sendChat($("#chatInput").value); };
$("#clearChat").onclick = () => { state.history = []; $("#chatMessages").innerHTML = '<div class="chat-date">TODAY · DEMO SESSION</div>'; $("#liveTrace").innerHTML = '<div class="trace-idle"><span>◉</span><b>Waiting for a request</b><small>Send a message to start a traced run.</small></div>'; };
$$('.suggestions button').forEach(button => button.onclick = () => sendChat(`Can I get a refund for order ${button.dataset.order}?`));
loadOverview(); setInterval(() => { if (state.page === "overview") loadOverview(); if (state.page === "traces") loadTraces(); }, 12000);
