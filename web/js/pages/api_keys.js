import { $, CONSOLE_STATE, agentUrl, escapeHtml, showToast } from "../state.js";

let _deps = {};

function describeProviderUsage(provider) {
  const p = provider.toLowerCase();
  if (p === "openai") return "Used by: OpenAI LLM • OpenAI TTS • OpenAI STT • Live Web Search";
  if (p === "google") return "Used by: Google Gemini TTS";
  if (p === "bot") return "Used by: Resonance Discord Bot Bridge (:8443)";
  return `Used by: Custom OpenAI-Compatible LLM endpoints matching "${p}"`;
}

export function applyGoogleTierUi(tier) {
  const normalized = String(tier || "paid").toLowerCase() === "free" ? "free" : "paid";
  CONSOLE_STATE.googleApiTier = normalized;

  const paidBtn = $("googleTierPaidBtn");
  const freeBtn = $("googleTierFreeBtn");
  const summary = $("googleTierSummary");
  if (paidBtn) paidBtn.classList.toggle("active-paid", normalized === "paid");
  if (freeBtn) freeBtn.classList.toggle("active-free", normalized === "free");
  if (summary) {
    summary.textContent = normalized === "paid"
      ? "Paid Tier — Single-reply SSE chunked TTS audio active (works with vault or .env keys)"
      : "Free Tier — Coalesced full-reply batching with 0.5s pacing to respect free RPM limits";
  }
  _deps.updateModelGoogleTierBadge?.();
}

export function renderApiKeysVault(maskedMap) {
  CONSOLE_STATE.apiKeysMasked = maskedMap || {};
  const entries = Object.entries(CONSOLE_STATE.apiKeysMasked);
  $("keysCountBadge").textContent = entries.length;

  const container = $("savedApiKeysList");
  container.innerHTML = "";

  if (entries.length === 0) {
    container.innerHTML = `<div class="msg-line meta">No API keys saved yet. Add a provider name (e.g. openai, google, groq) and key above.</div>`;
    return;
  }

  entries.forEach(([provider, mask]) => {
    const row = document.createElement("div");
    row.className = "key-item";
    row.innerHTML = `
      <div class="key-item-left">
        <span class="key-provider-tag">${escapeHtml(provider)}</span>
        <span class="key-mask">${escapeHtml(mask)}</span>
        <span class="key-usage">${escapeHtml(describeProviderUsage(provider))}</span>
      </div>
      <button type="button" class="btn btn-danger">Remove</button>
    `;

    row.querySelector("button").addEventListener("click", async () => {
      const res = await fetch(`${agentUrl()}/api/keys/${encodeURIComponent(provider)}`, { method: "DELETE" });
      if (res.ok) {
        showToast(`Removed API key for "${provider}"`);
        await _deps.loadAll?.();
      }
    });

    container.appendChild(row);
  });
}

export function initApiKeysPage(deps = {}) {
  _deps = deps;
  $("page-keys").innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">Provider API Keys Vault</div>
        <span class="card-sub">Shared automatically across LLM, TTS, STT, Search &amp; Bot modules</span>
      </div>

      <div class="key-add-row">
        <div class="field">
          <label>Provider Name (Key)</label>
          <input id="newApiKeyProvider" type="text" list="providerKeySuggestions" placeholder="e.g. openai, google, groq, bot">
          <datalist id="providerKeySuggestions">
            <option value="openai">
            <option value="google">
            <option value="groq">
            <option value="openrouter">
            <option value="xai">
            <option value="deepseek">
            <option value="bot">
            <option value="custom">
          </datalist>
        </div>
        <div class="field">
          <label>API Key (Value)</label>
          <input id="newApiKeyValue" type="password" placeholder="Paste API key (sk-..., AIza..., gsk_...)">
        </div>
        <button id="addApiKeyBtn" type="button" class="btn btn-primary" style="height: 36px; padding: 0 18px; font-size: 15px;" title="Save Provider API Key">+</button>
      </div>

      <div class="google-tier-bar">
        <div class="google-tier-meta">
          <div class="google-tier-title">Google Gemini API Tier</div>
          <div id="googleTierSummary" class="google-tier-sub">Paid Tier — Single-reply SSE chunked TTS audio active (works with vault or .env keys)</div>
        </div>
        <div class="tier-toggle-group" role="group" aria-label="Google Gemini API Tier">
          <button id="googleTierPaidBtn" type="button" class="tier-btn active-paid" data-tier="paid">Paid Tier — Single-Reply SSE</button>
          <button id="googleTierFreeBtn" type="button" class="tier-btn" data-tier="free">Free Tier — Batched &amp; Paced</button>
        </div>
      </div>

      <div id="savedApiKeysList" class="key-list">
        <div class="msg-line meta">No provider keys loaded yet.</div>
      </div>
    </div>
  `;

  async function saveGoogleTier(targetTier) {
    const nextTier = targetTier === "free" ? "free" : "paid";
    if (CONSOLE_STATE.googleApiTier === nextTier) return;
    const paidBtn = $("googleTierPaidBtn");
    const freeBtn = $("googleTierFreeBtn");
    if (paidBtn) paidBtn.disabled = true;
    if (freeBtn) freeBtn.disabled = true;
    try {
      const res = await fetch(`${agentUrl()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ google_api_tier: nextTier })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Could not save Google API Tier (HTTP ${res.status})`);
        return;
      }
      const data = await res.json();
      const savedTier = data.config?.google_api_tier || nextTier;
      applyGoogleTierUi(savedTier);
      showToast(
        savedTier === "paid"
          ? "Google API Tier set to Paid — SSE streaming active"
          : "Google API Tier set to Free — batched pacing active"
      );
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    } finally {
      if (paidBtn) paidBtn.disabled = false;
      if (freeBtn) freeBtn.disabled = false;
    }
  }

  $("googleTierPaidBtn").addEventListener("click", () => saveGoogleTier("paid"));
  $("googleTierFreeBtn").addEventListener("click", () => saveGoogleTier("free"));

  async function submitNewApiKey() {
    const provider = $("newApiKeyProvider").value.trim().toLowerCase();
    const apiKey = $("newApiKeyValue").value.trim();

    if (!provider || !apiKey) {
      showToast("Enter both a provider name and an API key");
      return;
    }

    try {
      const res = await fetch(`${agentUrl()}/api/keys`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ provider, api_key: apiKey })
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Failed to save key (HTTP ${res.status})`);
        return;
      }
      $("newApiKeyProvider").value = "";
      $("newApiKeyValue").value = "";
      showToast(`Saved API key for "${provider}"`);
      await _deps.loadAll?.();
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  }

  $("addApiKeyBtn").addEventListener("click", submitNewApiKey);
  $("newApiKeyValue").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      submitNewApiKey();
    }
  });
}