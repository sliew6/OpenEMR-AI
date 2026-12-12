"use strict";
/* No inline handlers, no inline styles, no model-driven HTML: all model/chart text is escaped (SRS-MVP-SEC-012/013). */

const state = {
  me: null,
  csrf: "",
  selectedPatient: null,
  conversationId: null,
  messages: [],            // {role, content, sources, findings, verification, message_id, created_at, aborted}
  streaming: false,
  abortController: null,
  chartChanged: false,
  omitted: 0,
  patientToken: 0,         // guards against late responses after switching patients
};

const $ = (id) => document.getElementById(id);
const el = {
  sidebar: $("sidebar"), toggleSidebarBtn: $("toggleSidebarBtn"), userBox: $("userBox"),
  openemrPill: $("openemrPill"), lmstudioPill: $("lmstudioPill"), refreshHealthBtn: $("refreshHealthBtn"),
  logoutBtn: $("logoutBtn"), patientSearchInput: $("patientSearchInput"), searchPatientsBtn: $("searchPatientsBtn"),
  patientList: $("patientList"), convSection: $("convSection"), convList: $("convList"), newThreadBtn: $("newThreadBtn"),
  syncRagBtn: $("syncRagBtn"), refreshChartBtn: $("refreshChartBtn"), clearPatientBtn: $("clearPatientBtn"),
  ragStatusBox: $("ragStatusBox"), warnList: $("warnList"), chartCounts: $("chartCounts"),
  chartSummaryBox: $("chartSummaryBox"), activePatientBanner: $("activePatientBanner"),
  includeChartToggle: $("includeChartToggle"), useRagToggle: $("useRagToggle"), tempSelect: $("tempSelect"),
  newChatBtn: $("newChatBtn"), chatScroll: $("chatScroll"), emptyState: $("emptyState"),
  chartChangedBanner: $("chartChangedBanner"), omittedBanner: $("omittedBanner"), resumeBanner: $("resumeBanner"), queueNote: $("queueNote"),
  errorBanner: $("errorBanner"), chatForm: $("chatForm"), chatInput: $("chatInput"), sendBtn: $("sendBtn"),
  stopBtn: $("stopBtn"),
};

// ───────── helpers ─────────

function escapeHtml(str) {
  return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
}

function show(node, visible) { node.classList.toggle("hidden", !visible); }

function showError(msg) {
  el.errorBanner.textContent = msg || "";
  el.errorBanner.classList.toggle("show", Boolean(msg));
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString();
}

function sessionExpired() {
  clearAllState();
  window.location.href = "/auth/login";
}

async function api(path, opts = {}) {
  const headers = { ...(opts.headers || {}) };
  if (opts.method && opts.method !== "GET") headers["X-CSRF-Token"] = state.csrf;
  const res = await fetch(path, { ...opts, headers, credentials: "same-origin" });
  if (res.status === 401) { sessionExpired(); throw new Error("Session expired"); }
  return res;
}

async function apiJson(path, opts) {
  const res = await api(path, opts);
  let data = {};
  try { data = await res.json(); } catch (_) { /* empty body */ }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

// ───────── safe markdown (headings, lists, bold/italic/code only; never links or images) ─────────

function formatInline(text) {
  return text
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>");
}

function markUnverified(escapedLine, unmatched) {
  const needles = [...new Set((unmatched || []).map((u) => escapeHtml(u.text)).filter(Boolean))]
    .sort((a, b) => b.length - a.length);
  if (!needles.length) return escapedLine;
  const spans = [];
  for (const needle of needles) {
    let idx = escapedLine.indexOf(needle);
    while (idx !== -1) {
      const end = idx + needle.length;
      if (!spans.some(([s, e]) => idx < e && end > s)) spans.push([idx, end]);
      idx = escapedLine.indexOf(needle, idx + needle.length);
    }
  }
  if (!spans.length) return escapedLine;
  spans.sort((a, b) => a[0] - b[0]);
  let out = "", pos = 0;
  for (const [s, e] of spans) {
    out += escapedLine.slice(pos, s) +
      `<mark class="unverified" title="not found in chart context">${escapedLine.slice(s, e)}</mark>`;
    pos = e;
  }
  return out + escapedLine.slice(pos);
}

function renderMarkdown(raw, unmatched) {
  const lines = escapeHtml(raw).split(/\r?\n/);
  let html = "", inList = false;
  const um = unmatched || [];
  const inl = (t) => formatInline(markUnverified(t, um));
  for (const line of lines) {
    const t = line.trim();
    if (/^[-*]\s+/.test(t)) {
      if (!inList) { html += "<ul>"; inList = true; }
      html += "<li>" + inl(t.replace(/^[-*]\s+/, "")) + "</li>";
      continue;
    }
    if (inList) { html += "</ul>"; inList = false; }
    if (/^###\s+/.test(t)) html += "<h3>" + inl(t.replace(/^###\s+/, "")) + "</h3>";
    else if (/^##\s+/.test(t)) html += "<h2>" + inl(t.replace(/^##\s+/, "")) + "</h2>";
    else if (/^#\s+/.test(t)) html += "<h1>" + inl(t.replace(/^#\s+/, "")) + "</h1>";
    else if (t === "") html += "<br>";
    else html += "<div>" + inl(line) + "</div>";
  }
  if (inList) html += "</ul>";
  return html;
}

// ───────── status ─────────

function setPill(pill, ok, label, detail) {
  pill.className = "status-pill " + (ok ? "ok" : "err");
  pill.title = detail || "";
  pill.textContent = "";
  const dot = document.createElement("span"); dot.className = "dot";
  const text = document.createElement("span"); text.textContent = label;
  pill.append(dot, text);
}

async function refreshHealth() {
  el.refreshHealthBtn.disabled = true;
  try {
    const d = await apiJson("/api/health");
    setPill(el.openemrPill, d.openemr.ok, d.openemr.ok ? "OpenEMR: Connected" : "OpenEMR: Offline", d.openemr.detail);
    setPill(el.lmstudioPill, d.lmstudio.ok, d.lmstudio.ok ? `LLM: ${d.lmstudio.model}` : "LLM: Offline", d.lmstudio.detail);
  } catch (err) {
    setPill(el.openemrPill, false, "OpenEMR: Error", "");
    setPill(el.lmstudioPill, false, "LLM: Error", "");
  } finally { el.refreshHealthBtn.disabled = false; }
}

// ───────── patients ─────────

async function searchPatients() {
  const q = el.patientSearchInput.value.trim();
  el.searchPatientsBtn.disabled = true;
  el.patientList.textContent = "Searching OpenEMR...";
  try {
    const data = await apiJson(`/api/patients?q=${encodeURIComponent(q)}&count=25`);
    el.patientList.textContent = "";
    if (!data.patients.length) { el.patientList.textContent = "No matching patients found."; return; }
    for (const pt of data.patients) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.dataset.patientId = pt.id;
      btn.className = "patient-item" + (state.selectedPatient?.id === pt.id ? " active" : "");
      const name = document.createElement("span"); name.className = "patient-name"; name.textContent = pt.name;
      const meta = document.createElement("span"); meta.className = "patient-meta";
      meta.textContent = `${pt.gender} • DOB ${pt.birthDate}${pt.mrn ? " • MRN " + pt.mrn : ""}`;
      btn.append(name, meta);
      btn.addEventListener("click", () => selectPatient(pt.id));
      el.patientList.appendChild(btn);
    }
  } catch (err) {
    el.patientList.textContent = "";
    const d = document.createElement("div"); d.className = "patient-meta err-text"; d.textContent = err.message;
    el.patientList.appendChild(d);
  } finally { el.searchPatientsBtn.disabled = false; }
}

function renderCountBadges(counts) {
  el.chartCounts.textContent = "";
  const entries = Object.entries(counts || {});
  if (!entries.length) { const b = document.createElement("span"); b.className = "badge"; b.textContent = "No records"; el.chartCounts.appendChild(b); return; }
  for (const [k, v] of entries) { const b = document.createElement("span"); b.className = "badge"; b.textContent = `${k}: ${v}`; el.chartCounts.appendChild(b); }
}

function updateRagStatusUI(rag) {
  el.warnList.textContent = "";
  if (!rag) { el.ragStatusBox.className = "rag-status-box"; el.ragStatusBox.textContent = "Chart index: no patient selected"; show(el.warnList, false); return; }
  if (rag.indexed) {
    el.ragStatusBox.className = "rag-status-box" + (rag.stale ? "" : " indexed");
    el.ragStatusBox.textContent = `Data as of ${fmtTime(rag.last_synced_at)} • ${rag.chunk_count} chunks` +
      (rag.stale ? " • STALE: a refresh may be running; use Sync to refresh now" : "");
  } else {
    el.ragStatusBox.className = "rag-status-box";
    el.ragStatusBox.textContent = "Chart index: not built yet";
  }
  const warnings = rag.warnings || [];
  for (const w of warnings) { const li = document.createElement("li"); li.textContent = w; el.warnList.appendChild(li); }
  show(el.warnList, warnings.length > 0);
}

function renderPatientHeader() {
  const p = state.selectedPatient;
  el.activePatientBanner.textContent = "";
  const strong = document.createElement("strong");
  if (!p) { strong.textContent = "Patient:"; el.activePatientBanner.append(strong, " None selected"); return; }
  strong.textContent = "Patient:";
  const muted = document.createElement("span"); muted.className = "muted";
  muted.textContent = ` (DOB ${p.birthDate}${p.mrn ? ", MRN " + p.mrn : ""})`;
  el.activePatientBanner.append(strong, ` ${p.name} `, muted);
}

function setResumeNote(text) {
  el.resumeBanner.textContent = text || "";
  show(el.resumeBanner, Boolean(text));
}

// New chat happens only on an explicit user action (New chat / New conversation buttons).
function resetThread() {
  state.messages = []; state.conversationId = null; state.chartChanged = false; state.omitted = 0;
  setResumeNote("");
  renderMessages();
}

function startNewChat() {
  if (state.streaming && state.abortController) state.abortController.abort();
  showError("");
  resetThread();
  for (const b of el.convList.querySelectorAll(".conv-item")) b.classList.remove("active");
}

async function selectPatient(patientId, opts = {}) {
  // keepThread: same patient refreshed; stay in the current conversation (or the unsaved new chat) instead of auto-resuming.
  const keepCid = opts.keepThread && state.selectedPatient && state.selectedPatient.id === patientId ? state.conversationId : null;
  const keepNew = Boolean(opts.keepThread && state.selectedPatient && state.selectedPatient.id === patientId && !state.conversationId);
  const token = ++state.patientToken;
  showError("");
  if (state.streaming && state.abortController) state.abortController.abort();
  resetThread();                     // SRS-MVP-PAT-005: clear the thread view immediately on switch
  state.selectedPatient = null;
  renderPatientHeader();
  el.chartSummaryBox.textContent = "Loading chart from OpenEMR (the first load builds the local index and can take a while)...";
  for (const b of [el.syncRagBtn, el.refreshChartBtn, el.clearPatientBtn]) b.disabled = true;
  try {
    const data = await apiJson(`/api/patients/${encodeURIComponent(patientId)}/summary`);
    if (token !== state.patientToken) return;
    state.selectedPatient = data.patient;
    renderPatientHeader();
    renderCountBadges(data.counts);
    updateRagStatusUI(data.rag);
    el.chartSummaryBox.textContent = data.summary;
    for (const b of [el.syncRagBtn, el.refreshChartBtn, el.clearPatientBtn]) b.disabled = false;
    for (const item of el.patientList.querySelectorAll(".patient-item")) item.classList.toggle("active", item.dataset.patientId === data.patient.id);
    el.sidebar.classList.remove("open");
    const convs = await loadConversations();
    if (token !== state.patientToken || keepNew) return;
    if (keepCid) await resumeConversation(keepCid);
    else if (convs && convs.length) await resumeConversation(convs[0].conversation_id, { auto: true });   // most recent first
  } catch (err) {
    if (token !== state.patientToken) return;
    showError(err.message);
    el.chartSummaryBox.textContent = "Failed to load the patient chart.";
  }
}

function clearPatient() {
  state.patientToken++;
  state.selectedPatient = null;
  resetThread();
  renderPatientHeader();
  renderCountBadges(null);
  el.chartCounts.textContent = ""; const b = document.createElement("span"); b.className = "badge"; b.textContent = "No patient selected"; el.chartCounts.appendChild(b);
  updateRagStatusUI(null);
  el.chartSummaryBox.textContent = "Select a patient above to load their chart context from OpenEMR.";
  for (const x of [el.syncRagBtn, el.refreshChartBtn, el.clearPatientBtn]) x.disabled = true;
  show(el.convSection, false);
  for (const item of el.patientList.querySelectorAll(".patient-item")) item.classList.remove("active");
}

async function syncSelectedPatient() {
  if (!state.selectedPatient) return;
  const token = state.patientToken;
  showError("");
  el.syncRagBtn.disabled = true; el.syncRagBtn.textContent = "Syncing...";
  el.ragStatusBox.className = "rag-status-box"; el.ragStatusBox.textContent = "Syncing and embedding records locally...";
  try {
    const data = await apiJson(`/api/patients/${encodeURIComponent(state.selectedPatient.id)}/sync`, { method: "POST" });
    if (token !== state.patientToken) return;
    updateRagStatusUI({ indexed: true, stale: false, chunk_count: data.sync.total_chunks, last_synced_at: data.sync.last_synced_at, warnings: data.warnings });
    el.chartSummaryBox.textContent = data.snapshot;
    renderCountBadges(data.counts);
  } catch (err) { showError(err.message); el.ragStatusBox.textContent = "Sync failed."; }
  finally { el.syncRagBtn.disabled = false; el.syncRagBtn.textContent = "Sync"; }
}

// ───────── conversations (resume with prior context) ─────────

async function loadConversations() {
  if (!state.selectedPatient) return null;
  const token = state.patientToken;
  try {
    const data = await apiJson(`/api/patients/${encodeURIComponent(state.selectedPatient.id)}/conversations`);
    if (token !== state.patientToken) return;
    show(el.convSection, true);
    el.convList.textContent = "";
    if (!data.conversations.length) { const d = document.createElement("div"); d.className = "patient-meta"; d.textContent = "No saved conversations yet."; el.convList.appendChild(d); return data.conversations; }
    for (const c of data.conversations) {
      const btn = document.createElement("button");
      btn.type = "button"; btn.className = "conv-item" + (c.conversation_id === state.conversationId ? " active" : "");
      btn.dataset.cid = c.conversation_id;
      btn.textContent = `${c.title || "Conversation"} • ${fmtTime(c.updated_at)}`;
      btn.addEventListener("click", () => resumeConversation(c.conversation_id));
      el.convList.appendChild(btn);
    }
    return data.conversations;
  } catch (err) { return null; /* non-fatal */ }
}

async function resumeConversation(cid, opts = {}) {
  const token = state.patientToken;
  showError("");
  try {
    const d = await apiJson(`/api/conversations/${encodeURIComponent(cid)}`);
    if (token !== state.patientToken) return;
    // Auto-resume must never overwrite something the user already started typing/sending.
    if (opts.auto && (state.conversationId || state.messages.length)) return;
    state.conversationId = cid;
    state.messages = d.messages.map((m) => ({
      role: m.role, content: m.content, sources: m.sources || [], findings: m.findings || [],
      verification: m.verification || null, message_id: m.message_id, created_at: m.created_at, aborted: m.aborted,
    }));
    state.chartChanged = d.chart_changed; state.omitted = 0;
    renderMessages();
    setResumeNote(opts.auto
      ? `Resumed your most recent conversation with this patient (${fmtTime(d.conversation.updated_at)}). Use "New Chat" to start a fresh one.`
      : "");
    for (const b of el.convList.querySelectorAll(".conv-item")) b.classList.toggle("active", b.dataset.cid === cid);
  } catch (err) { showError(err.message); }
}

// ───────── rendering messages ─────────

function renderMessages() {
  show(el.emptyState, state.messages.length === 0);
  show(el.chartChangedBanner, state.chartChanged);
  if (state.omitted > 0) { el.omittedBanner.textContent = `${state.omitted} earlier message(s) are not included in the model context for this conversation.`; }
  show(el.omittedBanner, state.omitted > 0);
  for (const old of el.chatScroll.querySelectorAll(".msg-row")) old.remove();

  state.messages.forEach((msg) => {
    const row = document.createElement("div"); row.className = `msg-row ${msg.role}`;
    const bubble = document.createElement("div"); bubble.className = "msg-bubble";
    if (msg.role === "user") bubble.textContent = msg.content;
    else {
      const badge = document.createElement("div"); badge.className = "ai-badge"; badge.textContent = "AI-generated — clinician review required";
      bubble.appendChild(badge);
      const body = document.createElement("div");
      body.innerHTML = msg.content ? renderMarkdown(msg.content, msg.verification?.unmatched) : "<em>Thinking...</em>";
      bubble.appendChild(body);
    }
    row.appendChild(bubble);

    if (msg.created_at) { const t = document.createElement("div"); t.className = "msg-time"; t.textContent = fmtTime(msg.created_at) + (msg.aborted ? " • stopped early" : ""); row.appendChild(t); }

    if (msg.role === "assistant") {
      if (msg.sources?.length) {
        const srcRow = document.createElement("div"); srcRow.className = "sources-row";
        for (const s of msg.sources) {
          const pill = document.createElement("span"); pill.className = "source-pill";
          pill.textContent = s.title || s.resource_type;
          pill.title = `${s.resource_type} ids: ${(s.resource_ids || []).join(", ")} • ${s.effective_date || "undated"} • score ${s.score}`;
          srcRow.appendChild(pill);
        }
        row.appendChild(srcRow);
      }
      if (msg.findings?.length) {
        const det = document.createElement("details"); det.className = "findings-box";
        const sum = document.createElement("summary"); sum.textContent = `Deterministic findings (${msg.findings.length})`; det.appendChild(sum);
        for (const f of msg.findings) { const d = document.createElement("div"); d.textContent = `${f.name}: ${f.value}${f.range ? " (range " + f.range + ")" : ""} — ${f.flag}${f.date ? " • " + f.date : ""}`; det.appendChild(d); }
        row.appendChild(det);
      }
      if (msg.verification?.unmatched?.length) {
        const vb = document.createElement("div"); vb.className = "verify-box";
        vb.textContent = "Not found in chart context: " + msg.verification.unmatched.map((u) => u.text).join("; ") + ". Verify against the chart before relying on this answer.";
        row.appendChild(vb);
      }
      if (msg.content && !state.streaming && msg.message_id) {
        const meta = document.createElement("div"); meta.className = "msg-meta";
        const copy = document.createElement("button"); copy.type = "button"; copy.className = "small-btn"; copy.textContent = "Copy";
        copy.addEventListener("click", () => { navigator.clipboard?.writeText(msg.content); copy.textContent = "Copied"; setTimeout(() => { copy.textContent = "Copy"; }, 1200); });
        const rep = document.createElement("button"); rep.type = "button"; rep.className = "small-btn"; rep.textContent = "Report problem";
        rep.addEventListener("click", () => openReport(row, msg, rep));
        meta.append(copy, rep); row.appendChild(meta);
      }
    }
    el.chatScroll.appendChild(row);
  });
  el.chatScroll.scrollTop = el.chatScroll.scrollHeight;
}

function openReport(row, msg, btn) {
  btn.disabled = true;
  const box = document.createElement("div"); box.className = "report-row";
  const sel = document.createElement("select");
  for (const [v, label] of [["incorrect_value", "Incorrect value"], ["wrong_patient", "Wrong patient"], ["out_of_scope_advice", "Out-of-scope advice"], ["missing_data", "Missing data"], ["other", "Other"]]) {
    const o = document.createElement("option"); o.value = v; o.textContent = label; sel.appendChild(o);
  }
  const note = document.createElement("input"); note.type = "text"; note.maxLength = 500; note.placeholder = "Optional note (avoid extra PHI)";
  const send = document.createElement("button"); send.type = "button"; send.className = "small-btn"; send.textContent = "Submit";
  send.addEventListener("click", async () => {
    send.disabled = true;
    try {
      await apiJson(`/api/messages/${encodeURIComponent(msg.message_id)}/report`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ category: sel.value, comment: note.value || null }),
      });
      box.textContent = "Report submitted. Thank you.";
    } catch (err) { box.textContent = "Could not submit: " + err.message; }
  });
  box.append(sel, note, send); row.appendChild(box);
}

// ───────── chat ─────────

function setStreamingUI(active) {
  state.streaming = active;
  el.sendBtn.disabled = active; el.chatInput.disabled = active;
  show(el.stopBtn, active);
  if (!active) show(el.queueNote, false);
}

function handleEvent(payload, assistantMsg) {
  if (payload.conversation_deleted && state.conversationId === payload.conversation_deleted.conversation_id) {
    state.conversationId = null;
  }
  if (payload.error) throw new Error(payload.error + (payload.correlation_id ? ` (ref ${payload.correlation_id})` : ""));
  if (payload.conversation) {
    state.conversationId = payload.conversation.conversation_id;
    state.chartChanged = Boolean(payload.conversation.chart_changed);
    state.omitted = payload.conversation.omitted_history_count || 0;
    renderMessages();
  }
  if (payload.status) {
    if (payload.status.queue_position) { el.queueNote.textContent = `Waiting for the model (position ${payload.status.queue_position})...`; show(el.queueNote, true); }
    else if (payload.status.index_state === "indexing") { el.queueNote.textContent = "Building the chart index before answering..."; show(el.queueNote, true); }
    else if (payload.status.index_state === "stale_refreshing") { el.queueNote.textContent = `Answering from chart data as of ${fmtTime(payload.status.last_synced_at)} while a refresh runs.`; show(el.queueNote, true); }
  }
  if (payload.sources) { assistantMsg.sources = payload.sources; renderMessages(); }
  if (payload.findings) { assistantMsg.findings = payload.findings; renderMessages(); }
  if (payload.delta) { show(el.queueNote, false); assistantMsg.content += payload.delta; renderMessages(); }
  if (payload.verification) { assistantMsg.verification = payload.verification; renderMessages(); }
  if (payload.done) { assistantMsg.message_id = payload.message_id; assistantMsg.created_at = new Date().toISOString(); }
}

async function sendMessage(overrideText = null) {
  if (state.streaming) return;
  const text = (overrideText !== null ? overrideText : el.chatInput.value).trim();
  if (!text) return;
  showError("");
  if (overrideText === null) { el.chatInput.value = ""; el.chatInput.style.height = "auto"; }

  const patientAtSend = state.patientToken;
  const hadConv = Boolean(state.conversationId);
  setResumeNote("");
  state.messages.push({ role: "user", content: text, created_at: new Date().toISOString() });
  const assistantMsg = { role: "assistant", content: "", sources: [], findings: [], verification: null };
  state.messages.push(assistantMsg);
  renderMessages();

  const controller = new AbortController();
  state.abortController = controller;
  setStreamingUI(true);
  try {
    const res = await api("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: controller.signal,
      body: JSON.stringify({
        patient_id: state.selectedPatient?.id || null, conversation_id: state.conversationId, message: text,
        temperature: parseFloat(el.tempSelect.value), include_chart_context: el.includeChartToggle.checked,
        use_rag: el.useRagToggle.checked,
      }),
    });
    if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.detail || `HTTP ${res.status}`); }
    const reader = res.body.getReader(); const decoder = new TextDecoder(); let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const events = buffer.split("\n\n"); buffer = events.pop() || "";
      for (const evt of events) for (const line of evt.split("\n")) {
        if (!line.startsWith("data: ")) continue;
        if (patientAtSend !== state.patientToken) { controller.abort(); return; }  // patient switched: abort & drop late frames
        handleEvent(JSON.parse(line.slice(6)), assistantMsg);
      }
    }
    await loadConversations();
  } catch (err) {
    if (err.name === "AbortError") {
      if (assistantMsg.content) {
        assistantMsg.aborted = true;
        if (patientAtSend === state.patientToken) loadConversations();
      } else {
        state.messages.pop();
        if (!hadConv) state.conversationId = null;
      }
    } else {
      showError(err.message || String(err));
      if (!assistantMsg.content) {
        state.messages.pop();
        if (!hadConv) state.conversationId = null;
      }
    }
  } finally {
    state.abortController = null; setStreamingUI(false);
    if (patientAtSend === state.patientToken) renderMessages();
    el.chatInput.focus();
  }
}

// ───────── session ─────────

function clearAllState() {
  state.patientToken++; state.selectedPatient = null; state.messages = []; state.conversationId = null; state.csrf = ""; state.me = null;
  el.chatScroll.querySelectorAll(".msg-row").forEach((n) => n.remove());
  el.chartSummaryBox.textContent = ""; el.patientList.textContent = ""; el.convList.textContent = ""; el.chatInput.value = "";
}

async function logout() {
  try { await api("/auth/logout", { method: "POST" }); } catch (_) { /* ignore */ }
  clearAllState();
  window.location.href = "/";
}

// ───────── wiring ─────────

el.toggleSidebarBtn.addEventListener("click", () => el.sidebar.classList.toggle("open"));
el.refreshHealthBtn.addEventListener("click", refreshHealth);
el.logoutBtn.addEventListener("click", logout);
el.searchPatientsBtn.addEventListener("click", searchPatients);
el.patientSearchInput.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); searchPatients(); } });
el.syncRagBtn.addEventListener("click", syncSelectedPatient);
el.refreshChartBtn.addEventListener("click", () => { if (state.selectedPatient) selectPatient(state.selectedPatient.id, { keepThread: true }); });
el.clearPatientBtn.addEventListener("click", clearPatient);
el.newThreadBtn.addEventListener("click", startNewChat);
el.newChatBtn.addEventListener("click", startNewChat);
el.stopBtn.addEventListener("click", () => { if (state.abortController) state.abortController.abort(); });
el.chatForm.addEventListener("submit", (e) => { e.preventDefault(); sendMessage(); });
el.chatInput.addEventListener("input", () => { el.chatInput.style.height = "auto"; el.chatInput.style.height = Math.min(el.chatInput.scrollHeight, 160) + "px"; });
el.chatInput.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(); } });
for (const chip of document.querySelectorAll(".chip")) chip.addEventListener("click", () => sendMessage(chip.dataset.prompt));

(async function init() {
  try {
    const me = await apiJson("/api/me");
    state.me = me; state.csrf = me.csrf_token;
    el.userBox.textContent = `${me.display_name} (${me.role})`;
  } catch (_) { return; }
  refreshHealth();
  searchPatients();
})();
