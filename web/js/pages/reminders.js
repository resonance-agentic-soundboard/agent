import { $, agentUrl, escapeHtml, showToast } from "../state.js";

let activeRemindersCount = 0;
let activeGratificationsCount = 0;

function syncTabCountBadge() {
  const pill = $("remindersCountBadge");
  if (pill) pill.textContent = activeRemindersCount + activeGratificationsCount;
}

function fmtEpoch(epochSec) {
  if (!epochSec) return "--";
  return new Date(epochSec * 1000).toLocaleString([], {
    weekday: "short",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit"
  });
}

function fmtRepeat(sec) {
  if (!sec) return "One-time";
  if (sec % 604800 === 0) return `Every ${sec / 604800}w`;
  if (sec % 86400 === 0) return `Every ${sec / 86400}d`;
  if (sec % 3600 === 0) return `Every ${sec / 3600}h`;
  if (sec % 60 === 0) return `Every ${sec / 60}m`;
  return `Every ${sec}s`;
}

function statusBadgeHtml(status) {
  if (status === "pending") return `<span class="badge ok">ACTIVE / PENDING</span>`;
  if (status === "waiting_for_vc") return `<span class="badge warn">WAITING FOR VC JOIN</span>`;
  if (status === "delivering") return `<span class="badge active-chat">DELIVERING</span>`;
  if (status === "fired" || status === "delivered") {
    return `<span class="badge" style="opacity: 0.75;">${status === "delivered" ? "DELIVERED" : "PASSED / FIRED"}</span>`;
  }
  if (status === "expired") return `<span class="badge warn" style="opacity: 0.75;">EXPIRED</span>`;
  return `<span class="badge err">${escapeHtml(String(status || "").toUpperCase())}</span>`;
}

export async function loadReminders() {
  try {
    const includeHistory = $("showPassedReminders")?.checked ?? true;
    const res = await fetch(`${agentUrl()}/api/reminders?include_history=${includeHistory}`);
    if (!res.ok) return;
    const data = await res.json();

    const ntpBadge = $("ntpClockBadge");
    if (ntpBadge) {
      const srv = data.ntp_server || "container-utc";
      const off = Number(data.ntp_offset_sec || 0).toFixed(3);
      ntpBadge.className = `badge ${data.ntp_server ? "ok" : "warn"}`;
      ntpBadge.textContent = `CLOCK: ${srv} (${off >= 0 ? "+" : ""}${off}s)`;
    }

    const items = data.reminders || [];
    activeRemindersCount = items.filter((r) => r.status === "pending" || r.status === "waiting_for_vc").length;
    syncTabCountBadge();

    const box = $("remindersListBox");
    if (!items.length) {
      box.innerHTML = `<div class="msg-line meta">No reminders found. Say "Hey Res, remind me in 10 minutes to..." in VC or Prompt Sandbox.</div>`;
      return;
    }

    box.innerHTML = "";
    items.forEach((r) => {
      const isActive = r.status === "pending" || r.status === "waiting_for_vc";
      const row = document.createElement("div");
      row.className = "card";
      row.style.padding = "12px 14px";
      row.style.opacity = isActive ? "1" : "0.72";
      row.style.display = "flex";
      row.style.justifyContent = "space-between";
      row.style.alignItems = "center";
      row.style.gap = "12px";
      row.style.flexWrap = "wrap";

      const mode = r.delivery_mode || "voice_and_webhook";
      const modeBadge = mode === "channel_reply"
        ? `<span class="badge active-chat">CHANNEL REPLY</span>`
        : mode === "dm_private"
          ? `<span class="badge warn">PRIVATE DM</span>`
          : "";
      const targets = r.mention_targets && Array.isArray(r.mention_targets.labels)
        ? r.mention_targets.labels.filter(Boolean)
        : [];
      if (r.mention_targets && r.mention_targets.mentionHere) targets.push("@here");
      const targetSummary = mode === "dm_private"
        ? `DM to <strong>${escapeHtml(r.user_name)}</strong>`
        : targets.length
          ? `Targets: <strong>${escapeHtml(targets.join(", "))}</strong> (by ${escapeHtml(r.user_name)})`
          : `For: <strong>${escapeHtml(r.user_name)}</strong>`;
      const excerptHtml = r.message_excerpt
        ? `<div class="card-sub" style="margin-top: 2px;">Quoted${r.message_author_name ? ` (${escapeHtml(r.message_author_name)})` : ""}: "${escapeHtml(r.message_excerpt)}"${r.message_url ? ` • <a href="${escapeHtml(r.message_url)}" target="_blank" rel="noopener noreferrer" style="color: var(--sky);">Jump to message ↗</a>` : ""}</div>`
        : "";

      row.innerHTML = `
        <div style="display: flex; flex-direction: column; gap: 4px; flex: 1; min-width: 240px;">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
            <strong style="color: #fff;">#${r.id} — ${escapeHtml(r.task)}</strong>
            ${statusBadgeHtml(r.status)}
            ${modeBadge}
            <span class="badge">${fmtRepeat(r.repeat_interval_sec)}</span>
          </div>
          <div class="card-sub">
            ${targetSummary} •
            ${isActive ? "Due" : "Triggered"}: <strong>${fmtEpoch(r.fired_at_utc && !isActive ? r.fired_at_utc : r.due_at_utc)}</strong>
            ${r.webhook_sent ? " • Dispatched ✓" : ""}
          </div>
          ${excerptHtml}
        </div>
        <div>
          ${isActive ? `<button type="button" class="btn btn-danger" data-cancel-id="${r.id}">Cancel</button>` : ""}
        </div>
      `;

      const cancelBtn = row.querySelector("[data-cancel-id]");
      if (cancelBtn) {
        cancelBtn.addEventListener("click", async () => {
          await fetch(`${agentUrl()}/api/reminders/${r.id}`, { method: "DELETE" });
          showToast(`Cancelled Reminder #${r.id}`);
          await loadReminders();
        });
      }
      box.appendChild(row);
    });
  } catch (err) {
    // Ignore transient errors when offline
  }
}

export async function loadGratifications() {
  try {
    const includeHistory = $("showHistoryGratifications")?.checked ?? true;
    const res = await fetch(`${agentUrl()}/api/gratifications?include_history=${includeHistory}`);
    if (!res.ok) return;
    const data = await res.json();

    const items = data.gratifications || [];
    activeGratificationsCount = items.filter((g) => g.status === "pending" || g.status === "delivering").length;
    syncTabCountBadge();

    const box = $("gratificationsListBox");
    if (!items.length) {
      box.innerHTML = `<div class="msg-line meta">No VC join greetings queued. Members can use <code>/gratification @user "message"</code> silently in Discord.</div>`;
      return;
    }

    box.innerHTML = "";
    items.forEach((g) => {
      const isActive = g.status === "pending" || g.status === "delivering";
      const row = document.createElement("div");
      row.className = "card";
      row.style.padding = "12px 14px";
      row.style.opacity = isActive ? "1" : "0.72";
      row.style.display = "flex";
      row.style.justifyContent = "space-between";
      row.style.alignItems = "center";
      row.style.gap = "12px";
      row.style.flexWrap = "wrap";

      const timeMeta = g.status === "delivered" && g.delivered_at_utc
        ? `Delivered: <strong>${fmtEpoch(g.delivered_at_utc)}</strong>`
        : `Expires: <strong>${fmtEpoch(g.expires_at_utc)}</strong>`;

      const spokenPreview = g.spoken_text
        ? `<div class="card-sub" style="margin-top: 2px; color: var(--sky);">Spoken: "${escapeHtml(g.spoken_text)}"</div>`
        : "";

      row.innerHTML = `
        <div style="display: flex; flex-direction: column; gap: 4px; flex: 1; min-width: 240px;">
          <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
            <strong style="color: #fff;">#${g.id} — "${escapeHtml(g.message)}"</strong>
            ${statusBadgeHtml(g.status)}
          </div>
          <div class="card-sub">
            To: <strong>${escapeHtml(g.target_user_name)}</strong> •
            From: <strong>${escapeHtml(g.sender_user_name)}</strong> •
            ${timeMeta}
          </div>
          ${spokenPreview}
        </div>
        <div>
          ${isActive ? `<button type="button" class="btn btn-danger" data-cancel-grat-id="${g.id}">Cancel</button>` : ""}
        </div>
      `;

      const cancelBtn = row.querySelector("[data-cancel-grat-id]");
      if (cancelBtn) {
        cancelBtn.addEventListener("click", async () => {
          await fetch(`${agentUrl()}/api/gratifications/${g.id}`, { method: "DELETE" });
          showToast(`Cancelled Join Greeting #${g.id}`);
          await loadGratifications();
        });
      }
      box.appendChild(row);
    });
  } catch (err) {
    // Ignore transient errors when offline
  }
}

export function initRemindersPage() {
  $("page-reminders").innerHTML = `
    <div class="card" style="margin-bottom: 16px;">
      <div class="card-header">
        <div>
          <div class="card-title">Reminder &amp; VC Join Greeting Timing</div>
          <span class="card-sub">Reminders and silent <code>/gratification</code> greetings are spoken aloud in VC via Bot Relay (:8443).</span>
        </div>
        <span id="ntpClockBadge" class="badge">CLOCK: CHECKING...</span>
      </div>

      <div class="grid-2" style="margin-top: 6px;">
        <div class="field">
          <label for="reminderVcCatchupHours">Reminder VC Catch-Up Window (hours)</label>
          <input id="reminderVcCatchupHours" type="number" min="1" max="168" value="24">
          <span class="card-sub">Read out missed reminders if the user joins VC within this window.</span>
        </div>

        <div class="field">
          <label for="gratificationExpiryHours">/gratification Expiry Window (hours)</label>
          <input id="gratificationExpiryHours" type="number" min="1" max="720" value="72">
          <span class="card-sub">Pending silent join greetings expire automatically after this duration.</span>
        </div>

        <div class="field">
          <label for="gratificationJoinDelaySec">VC Join Settle Delay (seconds)</label>
          <input id="gratificationJoinDelaySec" type="number" min="1" max="15" step="0.5" value="3">
          <span class="card-sub">Pause after someone enters VC so their Discord audio stream settles first.</span>
        </div>

        <div class="field">
          <label for="gratificationSilenceSec">Channel Silence Threshold (seconds)</label>
          <input id="gratificationSilenceSec" type="number" min="1" max="10" step="0.5" value="2.5">
          <span class="card-sub">Wait for this much quiet in VC before speaking so Res never talks over anyone.</span>
        </div>
      </div>
    </div>

    <div class="card" style="margin-bottom: 16px;">
      <div class="card-header">
        <div>
          <div class="card-title">Tracked Reminders &amp; History</div>
          <span class="card-sub">Inspect active timers, pending VC catch-ups, and passed/fired reminders</span>
        </div>
        <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center;">
          <label class="check-row">
            <input id="showPassedReminders" type="checkbox" checked>
            Show Passed / Cancelled
          </label>
          <button id="refreshRemindersBtn" type="button" class="btn">Refresh</button>
          <button id="exportRemindersBtn" type="button" class="btn btn-sky">Export Reminders JSON</button>
        </div>
      </div>

      <div id="remindersListBox" style="display: flex; flex-direction: column; gap: 8px;">
        <div class="msg-line meta">Loading reminders...</div>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div>
          <div class="card-title">VC Join Greetings (<code>/gratification</code>)</div>
          <span class="card-sub">Silent client-only Discord greetings delivered in character the next time the target joins VC (one pending message per sender per target).</span>
        </div>
        <div style="display: flex; gap: 8px; flex-wrap: wrap; align-items: center;">
          <label class="check-row">
            <input id="showHistoryGratifications" type="checkbox" checked>
            Show Delivered / Expired
          </label>
          <button id="refreshGratificationsBtn" type="button" class="btn">Refresh</button>
          <button id="exportGratificationsBtn" type="button" class="btn btn-sky">Export Greetings JSON</button>
        </div>
      </div>

      <div id="gratificationsListBox" style="display: flex; flex-direction: column; gap: 8px;">
        <div class="msg-line meta">Loading join greetings...</div>
      </div>
    </div>
  `;

  $("showPassedReminders").addEventListener("change", () => loadReminders());
  $("refreshRemindersBtn").addEventListener("click", () => loadReminders());

  $("exportRemindersBtn").addEventListener("click", async () => {
    const res = await fetch(`${agentUrl()}/api/export/reminders`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `resonance_reminders_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Exported reminders JSON");
  });

  $("showHistoryGratifications").addEventListener("change", () => loadGratifications());
  $("refreshGratificationsBtn").addEventListener("click", () => loadGratifications());

  $("exportGratificationsBtn").addEventListener("click", async () => {
    const res = await fetch(`${agentUrl()}/api/export/gratifications`);
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `resonance_gratifications_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("Exported join greetings JSON");
  });
}