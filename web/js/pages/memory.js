import { $, agentUrl, escapeHtml, showToast } from "../state.js";

export function initMemoryPage(deps = {}) {
  $("page-memory").innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">Per-User Conversation History &amp; Ambient Context</div>
        <span class="card-sub">N-Message Context Window</span>
      </div>

      <div class="grid-3">
        <div class="field">
          <label>Extract Last N Turns / User</label>
          <input id="historyN" type="number" min="0" max="50" value="10">
        </div>
        <div class="field">
          <label>Context TTL (Minutes)</label>
          <input id="historyTtl" type="number" min="5" max="10080" value="120">
        </div>
        <div class="field">
          <label>Ambient VC Turns (M)</label>
          <input id="ambientN" type="number" min="0" max="20" value="6">
        </div>
      </div>

      <label class="check-row">
        <input id="includeAmbient" type="checkbox" checked>
        Include recent non-wake-word VC chatter from other users for room awareness
      </label>

      <div style="display: flex; gap: 8px; align-items: flex-end; flex-wrap: wrap;">
        <div class="field" style="flex: 1; min-width: 220px;">
          <label>Inspect Tracked Discord User</label>
          <select id="userSelect"></select>
        </div>
        <button id="loadHistoryBtn" type="button" class="btn">Inspect</button>
        <button id="clearUserHistoryBtn" type="button" class="btn btn-danger">Wipe User</button>
      </div>

      <div id="historyBox" class="log-box">
        <div class="msg-line meta">Select a user above and click Inspect to view their stored N-message context window.</div>
      </div>
    </div>
  `;

  $("loadHistoryBtn").addEventListener("click", async () => {
    const uid = $("userSelect").value;
    if (!uid) return;
    const res = await fetch(`${agentUrl()}/api/users/${encodeURIComponent(uid)}/history`);
    const data = await res.json();
    const box = $("historyBox");
    box.innerHTML = `<div class="msg-line meta">Active window: ${data.extracted_context.length} of N=${data.active_window_n} turns</div>`;
    data.extracted_context.forEach((t) => {
      const div = document.createElement("div");
      div.className = `msg-line ${t.role}`;
      div.textContent = `[${t.role.toUpperCase()}] ${t.content}`;
      box.appendChild(div);
    });
  });

  $("clearUserHistoryBtn").addEventListener("click", async () => {
    const uid = $("userSelect").value;
    if (!uid) return;
    await fetch(`${agentUrl()}/api/users/${encodeURIComponent(uid)}/history`, { method: "DELETE" });
    $("historyBox").innerHTML = `<div class="msg-line meta">History wiped for ${escapeHtml(uid)}.</div>`;
    showToast("Cleared user history");
    await deps.loadAll?.();
  });
}