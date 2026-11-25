import { $, CONSOLE_STATE, agentUrl, showToast } from "../state.js";

let allLogEvents = [];
const seenEventIds = new Set();
let activeLogCategory = "ALL";
let liveLogsEnabled = false;
let errorCount = 0;
let logEventSource = null;
let reconnectTimer = null;

const MAX_LOG_ITEMS = 1000;

function formatTs(epochSec) {
  const d = new Date(epochSec * 1000);
  return d.toTimeString().slice(0, 8);
}

function safeToken(val, fallback) {
  return String(val || fallback).replace(/[^A-Za-z0-9_-]/g, "") || fallback;
}

function matchesFilter(ev) {
  if (activeLogCategory === "ERROR") {
    if (ev.level !== "ERROR" && ev.level !== "WARN") return false;
  } else if (activeLogCategory !== "ALL" && ev.category !== activeLogCategory) {
    return false;
  }
  const q = $("logSearchInput")?.value.toLowerCase().trim() || "";
  if (q) {
    const hay = `${ev.category} ${ev.message} ${JSON.stringify(ev.meta || {})}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

function buildLogRowElement(ev) {
  const levelClass = safeToken(ev.level, "INFO");
  const catClass = safeToken(ev.category, "SYSTEM");
  const row = document.createElement("div");
  row.className = `log-row lvl-${levelClass}`;

  const tsSpan = document.createElement("span");
  tsSpan.className = "log-ts";
  tsSpan.textContent = formatTs(ev.ts);

  const catSpan = document.createElement("span");
  catSpan.className = `log-cat cat-${catClass}`;
  catSpan.textContent = String(ev.category || "SYSTEM");

  const msgSpan = document.createElement("span");
  msgSpan.className = "log-msg";
  msgSpan.textContent = String(ev.message || "");

  row.appendChild(tsSpan);
  row.appendChild(catSpan);
  row.appendChild(msgSpan);

  if (ev.meta && Object.keys(ev.meta).length > 0) {
    const pre = document.createElement("pre");
    pre.className = "log-meta-pre";
    pre.textContent = JSON.stringify(ev.meta, null, 2);
    row.appendChild(pre);
  }
  return row;
}

function appendSingleLogRow(ev) {
  if (!matchesFilter(ev)) return;
  const feed = $("backendLogFeed");
  if (!feed) return;
  const emptyEl = feed.querySelector(".log-empty");
  if (emptyEl) emptyEl.remove();

  feed.appendChild(buildLogRowElement(ev));

  while (feed.childElementCount > MAX_LOG_ITEMS) {
    feed.removeChild(feed.firstElementChild);
  }

  if ($("autoScrollLogs")?.checked) {
    feed.scrollTop = feed.scrollHeight;
  }
}

export function renderLogFeed() {
  const feed = $("backendLogFeed");
  if (!feed) return;
  const frag = document.createDocumentFragment();
  const visible = allLogEvents.filter(matchesFilter).slice(-MAX_LOG_ITEMS);

  if (!visible.length) {
    const empty = document.createElement("div");
    empty.className = "log-empty";
    empty.textContent = allLogEvents.length
      ? "No log entries match the active filter."
      : "No log entries yet. Click Refresh or turn Live ON to watch events.";
    frag.appendChild(empty);
  } else {
    visible.forEach((ev) => {
      frag.appendChild(buildLogRowElement(ev));
    });
  }

  feed.innerHTML = "";
  feed.appendChild(frag);

  if ($("autoScrollLogs")?.checked) {
    feed.scrollTop = feed.scrollHeight;
  }
}

export function resetLogUnreadCount() {
  errorCount = 0;
  $("errCountBadge")?.classList.remove("visible");
  const feed = $("backendLogFeed");
  if (feed) feed.scrollTop = feed.scrollHeight;
}

function ingestEvent(ev, renderImmediately = true) {
  if (ev.id && seenEventIds.has(ev.id)) return;
  if (ev.id) {
    seenEventIds.add(ev.id);
    if (seenEventIds.size > MAX_LOG_ITEMS * 2) {
      const firstId = seenEventIds.values().next().value;
      seenEventIds.delete(firstId);
    }
  }

  allLogEvents.push(ev);
  if (allLogEvents.length > MAX_LOG_ITEMS) {
    allLogEvents.shift();
  }

  if (renderImmediately) {
    appendSingleLogRow(ev);
  }
}

function updateLiveControls(state) {
  const badge = $("logStreamStatus");
  const btn = $("toggleLiveLogsBtn");
  const label = btn ? btn.querySelector(".live-label") : null;

  if (btn) {
    btn.classList.toggle("btn-live-active", liveLogsEnabled);
    btn.setAttribute("aria-pressed", liveLogsEnabled ? "true" : "false");
  }
  if (label) {
    label.textContent = liveLogsEnabled ? "Live: ON" : "Live: OFF";
  }
  if (!badge) return;

  if (!liveLogsEnabled) {
    badge.className = "badge";
    badge.textContent = "LIVE: OFF";
  } else if (state === "connected") {
    badge.className = "badge ok";
    badge.textContent = "LIVE: ON";
  } else if (state === "reconnecting") {
    badge.className = "badge warn";
    badge.textContent = "LIVE: RECONNECTING...";
  } else {
    badge.className = "badge warn";
    badge.textContent = "LIVE: CONNECTING...";
  }
}

function closeLiveSocket() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  if (logEventSource) {
    logEventSource.close();
    logEventSource = null;
  }
}

async function fetchLogSnapshot() {
  try {
    const res = await fetch(`${agentUrl()}/api/logs?limit=${MAX_LOG_ITEMS}`);
    if (!res.ok) return;
    const data = await res.json();
    allLogEvents = [];
    seenEventIds.clear();
    (data.events || []).forEach((ev) => ingestEvent(ev, false));
    renderLogFeed();
  } catch (e) {
    // Agent offline or unreachable
  }
}

function openLiveEventSource() {
  closeLiveSocket();
  if (!liveLogsEnabled) return;

  updateLiveControls("connecting");
  logEventSource = new EventSource(`${agentUrl()}/api/logs/stream`);

  logEventSource.onopen = () => {
    if (!liveLogsEnabled) {
      closeLiveSocket();
      return;
    }
    updateLiveControls("connected");
  };

  logEventSource.onmessage = (msg) => {
    if (!liveLogsEnabled) {
      closeLiveSocket();
      return;
    }
    updateLiveControls("connected");
    try {
      const ev = JSON.parse(msg.data);
      ingestEvent(ev, true);

      if ((ev.level === "ERROR" || ev.level === "WARN") && CONSOLE_STATE.activeTab !== "logs") {
        errorCount++;
        $("errCountBadge").textContent = errorCount;
        $("errCountBadge").classList.add("visible");
      }
    } catch (e) {}
  };

  logEventSource.onerror = () => {
    closeLiveSocket();
    if (!liveLogsEnabled) {
      updateLiveControls("off");
      return;
    }
    updateLiveControls("reconnecting");
    reconnectTimer = setTimeout(async () => {
      if (!liveLogsEnabled) return;
      await fetchLogSnapshot();
      openLiveEventSource();
    }, 2500);
  };
}

function stopLiveLogs() {
  liveLogsEnabled = false;
  closeLiveSocket();
  updateLiveControls("off");
}

async function startLiveLogs() {
  liveLogsEnabled = true;
  updateLiveControls("connecting");
  await fetchLogSnapshot();
  if (liveLogsEnabled) {
    openLiveEventSource();
  }
}

export async function refreshBackendLogs() {
  await fetchLogSnapshot();
  if (liveLogsEnabled) {
    openLiveEventSource();
  }
}

export function initLogsPage() {
  $("page-logs").innerHTML = `
    <div class="stat-grid">
      <div class="stat-card">
        <span class="stat-label">Voice Ear (VC Audio In)</span>
        <span id="statEarState" class="stat-val" style="color: var(--amber);">Checking...</span>
        <span id="statEarMeta" class="stat-meta">--</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Active LLM Adapter</span>
        <span id="statLlmState" class="stat-val">--</span>
        <span id="statLlmMeta" class="stat-meta">--</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">TTS Output Route</span>
        <span id="statTtsState" class="stat-val">--</span>
        <span id="statTtsMeta" class="stat-meta">--</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Bot Bridge (:8443)</span>
        <span id="statBotState" class="stat-val">--</span>
        <span id="statBotMeta" class="stat-meta">--</span>
      </div>
    </div>

    <div class="card">
      <div class="card-header">
        <div style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
          <button type="button" class="btn active-filter" data-cat="ALL">ALL</button>
          <button type="button" class="btn" data-cat="SYSTEM">SYSTEM</button>
          <button type="button" class="btn" data-cat="STT">STT</button>
          <button type="button" class="btn" data-cat="LLM">LLM</button>
          <button type="button" class="btn" data-cat="TTS">TTS</button>
          <button type="button" class="btn" data-cat="SFX">SFX</button>
          <button type="button" class="btn" data-cat="REMINDER">REMINDER</button>
          <button type="button" class="btn" data-cat="GRATIFICATION">GRATIFICATION</button>
          <button type="button" class="btn" data-cat="MEMORY">MEMORY</button>
          <button type="button" class="btn" data-cat="ERROR">ERRORS</button>
          <span id="logStreamStatus" class="badge" style="margin-left: 4px;">LIVE: OFF</span>
        </div>

        <div style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
          <input id="logSearchInput" type="text" placeholder="Filter log text..." style="width: 180px; padding: 6px 10px;">
          <label class="check-row"><input id="autoScrollLogs" type="checkbox" checked> Auto-scroll</label>
          <button id="toggleLiveLogsBtn" type="button" class="btn btn-live-toggle" aria-pressed="false" title="Toggle real-time log streaming">
            <span class="live-dot"></span>
            <span class="live-label">Live: OFF</span>
          </button>
          <button id="refreshLogsBtn" type="button" class="btn" title="Refresh latest log snapshot">Refresh</button>
          <button id="copyLogsBtn" type="button" class="btn">Copy</button>
          <button id="clearLogsBtn" type="button" class="btn btn-danger">Clear</button>
        </div>
      </div>

      <div id="backendLogFeed" class="terminal-feed"></div>
    </div>
  `;

  document.querySelectorAll("[data-cat]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-cat]").forEach((b) => b.classList.remove("active-filter"));
      btn.classList.add("active-filter");
      activeLogCategory = btn.dataset.cat;
      renderLogFeed();
    });
  });

  $("logSearchInput").addEventListener("input", renderLogFeed);

  $("toggleLiveLogsBtn").addEventListener("click", () => {
    if (liveLogsEnabled) {
      stopLiveLogs();
    } else {
      startLiveLogs();
    }
  });

  $("refreshLogsBtn").addEventListener("click", async () => {
    await fetchLogSnapshot();
    showToast("Logs refreshed");
  });

  $("copyLogsBtn").addEventListener("click", async () => {
    const events = allLogEvents.filter(matchesFilter);
    if (!events.length) {
      showToast("No log entries to copy");
      return;
    }
    const plainText = events.map((ev) => {
      const line = `[${formatTs(ev.ts)}] [${ev.level}] [${ev.category}] ${ev.message}`;
      return ev.meta && Object.keys(ev.meta).length > 0
        ? `${line}\n  ${JSON.stringify(ev.meta)}`
        : line;
    }).join("\n");

    try {
      await navigator.clipboard.writeText(plainText);
    } catch (err) {
      const ta = document.createElement("textarea");
      ta.value = plainText;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
    }
    showToast(`Copied ${events.length} log entries`);
  });

  $("clearLogsBtn").addEventListener("click", async () => {
    await fetch(`${agentUrl()}/api/logs/clear`, { method: "POST" });
    await fetchLogSnapshot();
  });

  window.addEventListener("beforeunload", closeLiveSocket);
}