import {
  $,
  CONSOLE_STATE,
  agentUrl,
  bindArmedAction,
  bindChipInput,
  captureSavedBaseline,
  computeDirtyFlags,
  downloadJsonBundle,
  scheduleDirtyCheck,
  showToast,
  todayFileStamp,
  updateDirtyUi
} from "../state.js";
import { openAgentTransferModal } from "../transfer_modal.js";
import { defaultTtsModelForProvider, defaultVoiceForProvider } from "../tts.js";

let _deps = {};

export function applyLlmHealthUi(cfg, llm) {
  const provider = String(cfg?.llm_provider || llm?.provider || "openai").toUpperCase();
  const model = cfg?.llm_model || $("llmModel")?.value || "--";
  const ok = Boolean(llm?.ok);
  const mode = llm?.mode || "passive";

  const pillLlm = $("pillLlm");
  if (pillLlm) {
    pillLlm.className = `badge ${ok ? "ok" : "err"}`;
    pillLlm.textContent = `LLM: ${provider} (${model})`;
  }

  const statState = $("statLlmState");
  if (statState) {
    statState.textContent = `${provider} / ${model}`;
  }

  const statMeta = $("statLlmMeta");
  if (statMeta) {
    if (!ok) {
      statMeta.textContent = llm?.error || "Check API key / Base URL";
    } else if (mode === "verified") {
      const parts = [];
      if (typeof llm.modelCount === "number") parts.push(`${llm.modelCount} models`);
      if (typeof llm.latencyMs === "number") parts.push(`${llm.latencyMs}ms`);
      statMeta.textContent = parts.length ? `Verified (${parts.join(", ")})` : "Verified";
    } else {
      statMeta.textContent = "Configured (passive — click Test to probe)";
    }
  }
}

export function updateModelGoogleTierBadge() {
  const notice = $("ttsGoogleTierNotice");
  const label = $("ttsGoogleTierLabel");
  if (!notice || !label) return;
  const isGoogle = $("ttsProvider")?.value === "google";
  notice.style.display = isGoogle ? "flex" : "none";
  if (isGoogle) {
    const isFree = CONSOLE_STATE.googleApiTier === "free";
    const modelVal = String($("ttsModel")?.value || "").toLowerCase();
    const is38 = modelVal.startsWith("gemini-3.") || modelVal.includes("3.8");
    const baseText = isFree
      ? "Google Tier: Free (Batched + 0.5s pacing)"
      : "Google Tier: Paid (Single-Reply SSE Streaming)";
    label.textContent = is38
      ? `${baseText} • Style Metadata + Vocal Cues`
      : baseText;
    label.style.color = isFree ? "var(--amber)" : "var(--brand)";
  }
}

export function renderModelProfileSelect(modelProfilesMap, currentId, builtinIds) {
  CONSOLE_STATE.modelProfiles = modelProfilesMap || {};
  CONSOLE_STATE.activeModelProfileId = currentId || "default_openai";
  if (Array.isArray(builtinIds)) {
    CONSOLE_STATE.builtinModelProfileIds = builtinIds;
  }

  const sel = $("modelProfileSelect");
  if (!sel) return;
  sel.innerHTML = "";
  Object.values(CONSOLE_STATE.modelProfiles).forEach((mp) => {
    const opt = document.createElement("option");
    opt.value = mp.id;
    opt.textContent = `${mp.name} [${mp.id}] — ${mp.llm_provider}/${mp.llm_model} · ${mp.tts_provider}`;
    sel.appendChild(opt);
  });
  if (CONSOLE_STATE.modelProfiles[CONSOLE_STATE.activeModelProfileId]) {
    sel.value = CONSOLE_STATE.activeModelProfileId;
  }

  const idBadge = $("modelProfileIdBadge");
  if (idBadge) {
    idBadge.textContent = `ID: ${CONSOLE_STATE.activeModelProfileId}`;
  }

  const usersBadge = $("modelProfileUsersBadge");
  if (usersBadge) {
    const linkedChars = Object.values(CONSOLE_STATE.profiles || {})
      .filter((c) => c.model_profile_id === CONSOLE_STATE.activeModelProfileId)
      .map((c) => c.name);
    usersBadge.textContent = linkedChars.length
      ? `Used by: ${linkedChars.join(", ")}`
      : "Not yet assigned to any character";
  }

  const resetBtn = $("resetModelProfileDefaultBtn");
  if (resetBtn) {
    const isBuiltin = (CONSOLE_STATE.builtinModelProfileIds || []).includes(CONSOLE_STATE.activeModelProfileId);
    resetBtn.style.display = isBuiltin ? "inline-flex" : "none";
  }
}

export function initModelProfilesPage(deps = {}) {
  _deps = deps;
  $("page-models").innerHTML = `
    <div class="voice-layout">
      <!-- MODEL PROFILE SELECTOR & CAPABILITIES -->
      <div class="card">
        <div class="card-header">
          <div class="card-title">Model Profiles</div>
          <div style="display: flex; align-items: center; gap: 8px;">
            <span id="modelProfileIdBadge" class="badge ok">ID: default_openai</span>
            <span id="llmKeyStatusBadge" class="card-sub">Reusable Service Arrangement</span>
          </div>
        </div>

        <div class="profile-bar">
          <div class="profile-bar-top">
            <label style="color: var(--brand);">Model Profile Instance</label>
            <span id="modelProfileUsersBadge" class="card-sub">Reusable across multiple characters</span>
          </div>
          <div class="profile-bar-controls">
            <select id="modelProfileSelect" style="flex: 1; min-width: 220px;"></select>
            <button id="saveModelProfileBtn" type="button" class="btn">Save Model Profile</button>
            <button id="toggleNewModelProfileBtn" type="button" class="btn btn-primary">+ Save As New</button>
            <button id="exportModelsBtn" type="button" class="btn" title="Export selected or all model profiles as JSON">Export</button>
            <button id="importModelsBtn" type="button" class="btn" title="Import model profiles from JSON">Import</button>
            <input id="importModelsFileInput" type="file" accept=".json,application/json" style="display: none;">
            <button id="resetModelProfileDefaultBtn" type="button" class="btn btn-warn" style="display: none;" title="Restore this built-in model profile's default completion, speech, and transcription settings">Reset Default</button>
            <button id="deleteModelProfileBtn" type="button" class="btn btn-danger">Delete</button>
          </div>
          <div id="newModelProfileRow" class="profile-bar-controls" style="display: none;">
            <input id="newModelProfileNameInput" type="text" style="flex: 2;" placeholder="Model profile name (e.g. Groq Fast + Edge UK)...">
            <input id="newModelProfileIdInput" type="text" style="flex: 1; font-family: var(--font-mono);" placeholder="Optional ID slug (e.g. groq_fast)">
            <button id="confirmNewModelProfileBtn" type="button" class="btn btn-primary">Create</button>
            <button id="cancelNewModelProfileBtn" type="button" class="btn">Cancel</button>
          </div>
        </div>

        <!-- 3 CAPABILITY CARDS: COMPLETION | SPEECH | TRANSCRIPTION -->
        <div class="voice-top-grid">

          <!-- 1. COMPLETION (LLM / CHAT) -->
          <div class="section-card accent-general">
            <div class="section-header">
              <div class="section-title">
                <span class="section-tag tag-general">LLM</span>
                <span>Completion</span>
              </div>
              <span class="card-sub">Chat &amp; Tools</span>
            </div>

            <div class="section-stack">
              <div class="field">
                <label>Provider Adapter</label>
                <select id="llmProvider">
                  <option value="openai">OpenAI (Official API)</option>
                  <option value="ollama">Ollama (Local Native /api/chat)</option>
                  <option value="openai_compat">Custom OpenAI-Compatible (LM Studio / Groq / OpenRouter)</option>
                </select>
              </div>

              <div class="field">
                <label>Endpoint Base URL</label>
                <input id="llmBaseUrl" type="url" placeholder="https://api.openai.com/v1">
              </div>

              <div class="field">
                <label>Model ID</label>
                <div style="display: flex; gap: 6px;">
                  <input id="llmModel" type="text" list="modelSuggestions" placeholder="gpt-4o">
                  <datalist id="modelSuggestions"></datalist>
                  <button id="fetchModelsBtn" type="button" class="btn" title="Query provider for available model IDs">Fetch</button>
                  <button id="testLlmBtn" type="button" class="btn btn-sky" title="Manually test LLM provider connectivity and latency">Test</button>
                </div>
              </div>

              <div class="grid-2">
                <div class="field">
                  <label>Temperature (<span id="tempVal">0.75</span>)</label>
                  <input id="temperature" type="range" min="0" max="1.5" step="0.05" value="0.75">
                </div>
                <div class="field">
                  <label>Max Spoken Tokens</label>
                  <input id="maxTokens" type="number" min="40" max="2000" value="180">
                </div>
              </div>
            </div>
          </div>

          <!-- 2. SPEECH (TTS) -->
          <div class="section-card accent-tts">
            <div class="section-header">
              <div class="section-title">
                <span class="section-tag tag-tts">TTS</span>
                <span>Speech</span>
              </div>
              <span class="card-sub">Voice Synthesis</span>
            </div>

            <div class="section-stack">
              <div class="field">
                <label>TTS Provider Adapter</label>
                <select id="ttsProvider">
                  <option value="edge">Microsoft Edge TTS (Free / Unlimited)</option>
                  <option value="openai">OpenAI TTS (WAV Stream)</option>
                  <option value="google">Google Gemini TTS (AI Studio + Style)</option>
                  <option value="browser">Browser Web Speech (Zero API Key)</option>
                  <option value="disabled">Disabled (Text / SFX Only)</option>
                </select>
              </div>

              <div class="field">
                <label>Voice ID <span class="card-sub" style="font-weight: 400;">(for selected TTS adapter)</span></label>
                <div style="display: flex; gap: 6px;">
                  <select id="ttsVoice"></select>
                  <button id="fetchVoicesBtn" type="button" class="btn">Fetch</button>
                </div>
              </div>

              <div class="field">
                <label>Acting / Style Prompt <span class="card-sub" style="font-weight: 400;">(auto-routed per model, never spoken aloud)</span></label>
                <input id="ttsStyle" type="text" placeholder="Flat, deadpan, unimpressed tone">
              </div>

              <div class="field">
                <label>TTS Model ID <span class="card-sub" style="font-weight: 400;">(compatible models per adapter)</span></label>
                <div style="display: flex; gap: 6px;">
                  <select id="ttsModel" style="flex: 1;"></select>
                  <button id="testTtsBtn" type="button" class="btn btn-sky" title="Manually test TTS provider, model, voice, and API quota">Test</button>
                </div>
              </div>

              <div id="ttsGoogleTierNotice" class="tts-tier-hint" style="display: none;">
                <span id="ttsGoogleTierLabel">Google Tier: Paid (Single-Reply SSE Streaming)</span>
                <button id="ttsGoogleTierLinkBtn" type="button" class="tts-tier-link">API Keys →</button>
              </div>
              <div id="ttsTestStatus" class="card-sub" style="display: none; white-space: normal; word-break: break-word; line-height: 1.4;"></div>
            </div>
          </div>

          <!-- 3. TRANSCRIPTION (STT) -->
          <div class="section-card accent-stt">
            <div class="section-header">
              <div class="section-title">
                <span class="section-tag tag-stt">STT</span>
                <span>Transcription</span>
              </div>
              <span class="card-sub">Ear &amp; VAD</span>
            </div>

            <div class="section-stack">
              <div class="field">
                <label>STT Provider Adapter</label>
                <select id="sttProvider">
                  <option value="openai">OpenAI Transcriptions (Cloud / Zero RAM)</option>
                  <option value="local">Local faster-whisper (On-Device CPU/GPU)</option>
                </select>
              </div>

              <div class="field">
                <label>STT / Whisper Model ID</label>
                <select id="sttModel"></select>
              </div>

              <div class="field">
                <label>VAD Silence Cutoff (ms)</label>
                <input id="vadSilenceMs" type="number" min="200" max="2000" step="50" value="450">
              </div>
            </div>
          </div>

        </div>
      </div>

      <!-- SHARED RUNTIME PIPELINE, CONVERSATION FLOW & BRIDGE -->
      <div class="section-card accent-barge">
        <div class="section-header">
          <div class="section-title">
            <span class="section-tag tag-barge">Runtime</span>
            <span>Audio Pipeline, Conversation Flow &amp; Bridge</span>
          </div>
          <span class="card-sub">Shared across all Character &amp; Model Profiles</span>
        </div>

        <div class="grid-4" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px;">
          <div class="field">
            <label>TTS Output Route</label>
            <select id="ttsRoutingMode">
              <option value="bot">Discord Bot Relay (VC Output)</option>
              <option value="direct">Direct Browser Audio (Sandbox / Local)</option>
            </select>
          </div>
          <div class="field">
            <label>Barge-In Interrupt Mode</label>
            <select id="bargeInMode">
              <option value="wake_word">Wake / Sleep Phrase Only (With Catch-Up)</option>
              <option value="speaker_only">Active Speaker Only</option>
              <option value="any">Any Sustained Speech</option>
            </select>
          </div>
          <div class="field">
            <label>Interrupt Hold (ms)</label>
            <input id="bargeInHoldMs" type="number" min="250" max="2500" step="50" value="700">
          </div>
          <div class="field">
            <label>Interrupt RMS Gate</label>
            <input id="bargeInRms" type="number" min="450" max="5000" step="50" value="900">
          </div>
        </div>

        <div class="grid-4" style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px;">
          <div class="field">
            <label>Conversation Scope</label>
            <select id="conversationScope">
              <option value="user">Wake User Only (1-on-1)</option>
              <option value="channel">Entire VC (Group Chat)</option>
            </select>
          </div>
          <div class="field">
            <label>Auto-Sleep Silence (sec)</label>
            <input id="conversationTimeoutSec" type="number" min="10" max="600" value="45">
          </div>
          <div class="field">
            <label>Auto-SFX Cooldown (sec)</label>
            <input id="sfxCooldownSec" type="number" min="3" max="120" value="12">
          </div>
          <div class="field">
            <label>Local Timezone (For Clock)</label>
            <input id="timezoneInput" type="text" value="UTC" placeholder="UTC (e.g. America/New_York)">
          </div>
        </div>

        <div class="grid-2">
          <div class="field">
            <label>Allowed Soundboard Profiles (Empty = All Profiles)</label>
            <div id="sfxProfileChipBox" class="chip-box">
              <div id="sfxProfileChips" class="chip-list"></div>
              <input id="sfxProfileInput" class="chip-input" placeholder="e.g. Gaming (Enter) or click below">
            </div>
            <div id="sfxProfileQuickPicks" style="display: flex; gap: 6px; flex-wrap: wrap; margin-top: 4px;"></div>
          </div>

          <div class="field">
            <label>Allowed Soundboard Categories (Empty = All Categories)</label>
            <div id="sfxCategoryChipBox" class="chip-box">
              <div id="sfxCategoryChips" class="chip-list"></div>
              <input id="sfxCategoryInput" class="chip-input" placeholder="e.g. Memes (Enter) or click below">
            </div>
            <div id="sfxCategoryQuickPicks" style="display: flex; gap: 6px; flex-wrap: wrap; margin-top: 4px;"></div>
          </div>
        </div>

        <div class="field">
          <label>Resonance Bot Bridge URL (:8443)</label>
          <input id="botBaseUrl" type="url" placeholder="http://host.docker.internal:8443">
        </div>

        <div class="section-footer-toggle">
          <label class="check-row"><input id="bargeInEnabled" type="checkbox" checked> Allow Barge-In Interrupts</label>
          <label class="check-row"><input id="ttsLocalMonitor" type="checkbox"> Local Browser Monitor</label>
          <label class="check-row"><input id="enableSoundboardTools" type="checkbox" checked> Allow Soundboard SFX Tools</label>
          <label class="check-row"><input id="sfxObserverEnabled" type="checkbox"> Passive Auto-SFX DJ Mode</label>
        </div>
      </div>
    </div>
  `;

  $("ttsGoogleTierLinkBtn")?.addEventListener("click", () => {
    _deps.switchTab?.("keys");
  });

  function resolveModelTtsVoice(ttsProv) {
    if (ttsProv === "disabled") return "";
    const voiceSel = $("ttsVoice");
    if (voiceSel) {
      const val = (voiceSel.value || "").trim();
      if (val) return val;
      const firstValid = Array.from(voiceSel.options || []).find((o) => (o.value || "").trim());
      if (firstValid) return firstValid.value.trim();
    }
    return defaultVoiceForProvider(ttsProv);
  }

  function buildModelProfilePayload(modelProfileId, name) {
    const sttProv = $("sttProvider").value;
    const sttSelVal = $("sttModel").value;
    const ttsProv = $("ttsProvider").value;
    const currentMp = CONSOLE_STATE.modelProfiles[CONSOLE_STATE.activeModelProfileId] || {};
    return {
      model_profile_id: modelProfileId,
      name: name,
      llm_provider: $("llmProvider").value,
      llm_base_url: $("llmBaseUrl").value.trim(),
      llm_model: $("llmModel").value.trim(),
      temperature: parseFloat($("temperature").value),
      max_tokens: parseInt($("maxTokens").value, 10),
      tts_provider: ttsProv,
      tts_voice: resolveModelTtsVoice(ttsProv),
      tts_style: $("ttsStyle").value.trim(),
      tts_model: ($("ttsModel").value || "").trim() || defaultTtsModelForProvider(ttsProv) || "tts-1",
      stt_provider: sttProv,
      stt_model: sttProv === "openai" ? sttSelVal : (currentMp.stt_model || "gpt-4o-mini-transcribe"),
      whisper_model: sttProv === "local" ? sttSelVal : (currentMp.whisper_model || "base.en"),
      vad_silence_ms: parseInt($("vadSilenceMs").value, 10)
    };
  }

  async function syncPostModelSave(cfg) {
    if (!cfg) return;
    const flags = computeDirtyFlags();
    const shouldSyncCharDropdown = !flags.characterDirty
      && CONSOLE_STATE.selectedProfileId === CONSOLE_STATE.activeProfileId;

    if (_deps.applyModelFieldsFromConfig) {
      await _deps.applyModelFieldsFromConfig(cfg, { syncCharDropdown: shouldSyncCharDropdown });
    } else if (cfg.model_profiles) {
      renderModelProfileSelect(
        cfg.model_profiles,
        cfg.active_model_profile_id,
        cfg.builtin_model_profile_ids
      );
    }
    _deps.renderProfileSelect?.(
      CONSOLE_STATE.profiles,
      CONSOLE_STATE.activeProfileId,
      CONSOLE_STATE.builtinProfileIds,
      CONSOLE_STATE.selectedProfileId
    );
    captureSavedBaseline(shouldSyncCharDropdown ? ["model", "character"] : ["model"]);
    updateDirtyUi();
  }

  async function createNewModelProfileFromInput() {
    const name = $("newModelProfileNameInput").value.trim();
    const customId = $("newModelProfileIdInput").value.trim();
    if (!name) {
      showToast("Enter a model profile name first");
      return;
    }
    try {
      const res = await fetch(`${agentUrl()}/api/model-profiles`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildModelProfilePayload(customId || null, name))
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Error HTTP ${res.status}`);
        return;
      }
      const data = await res.json();
      $("newModelProfileNameInput").value = "";
      $("newModelProfileIdInput").value = "";
      $("newModelProfileRow").style.display = "none";
      await syncPostModelSave(data.config);
      showToast(`Created model profile "${name}"`);
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  }

  $("modelProfileSelect").addEventListener("change", async (e) => {
    const mpId = e.target.value;
    try {
      const res = await fetch(`${agentUrl()}/api/model-profiles/${encodeURIComponent(mpId)}/activate`, {
        method: "POST"
      });
      if (res.ok) {
        const data = await res.json();
        await syncPostModelSave(data.config);
        showToast(`Switched model profile: ${CONSOLE_STATE.modelProfiles[mpId]?.name || mpId}`);
      }
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  });

  $("saveModelProfileBtn").addEventListener("click", async () => {
    const current = CONSOLE_STATE.modelProfiles[CONSOLE_STATE.activeModelProfileId];
    const name = current ? current.name : "Custom Model Profile";
    try {
      const res = await fetch(`${agentUrl()}/api/model-profiles`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildModelProfilePayload(current ? current.id : null, name))
      });
      if (res.ok) {
        const data = await res.json();
        await syncPostModelSave(data.config);
        showToast(`Updated model profile "${name}"`);
      } else {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Error HTTP ${res.status}`);
      }
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  });

  bindArmedAction($("resetModelProfileDefaultBtn"), {
    armedText: "Confirm Reset?",
    defaultText: "Reset Default",
    timeoutMs: 3500,
    canArm: () => (CONSOLE_STATE.builtinModelProfileIds || []).includes(CONSOLE_STATE.activeModelProfileId),
    onConfirm: async () => {
      const mpId = CONSOLE_STATE.activeModelProfileId;
      try {
        const res = await fetch(`${agentUrl()}/api/model-profiles/${encodeURIComponent(mpId)}/reset`, {
          method: "POST"
        });
        if (res.ok) {
          const data = await res.json();
          await syncPostModelSave(data.config);
          showToast(`Restored defaults for "${CONSOLE_STATE.modelProfiles[mpId]?.name || mpId}"`);
        } else {
          const err = await res.json().catch(() => ({}));
          showToast(err.detail || "Could not reset model profile");
        }
      } catch (err) {
        showToast(`Agent unreachable: ${err.message}`);
      }
    }
  });

  $("toggleNewModelProfileBtn").addEventListener("click", () => {
    const row = $("newModelProfileRow");
    const isHidden = row.style.display === "none";
    row.style.display = isHidden ? "flex" : "none";
    if (isHidden) {
      $("newModelProfileNameInput").value = "";
      $("newModelProfileIdInput").value = "";
      $("newModelProfileNameInput").focus();
    }
  });

  $("cancelNewModelProfileBtn").addEventListener("click", () => {
    $("newModelProfileNameInput").value = "";
    $("newModelProfileIdInput").value = "";
    $("newModelProfileRow").style.display = "none";
  });

  $("confirmNewModelProfileBtn").addEventListener("click", createNewModelProfileFromInput);
  $("newModelProfileNameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      createNewModelProfileFromInput();
    }
  });

  bindArmedAction($("deleteModelProfileBtn"), {
    armedText: "Confirm?",
    defaultText: "Delete",
    timeoutMs: 3000,
    canArm: () => Boolean(CONSOLE_STATE.modelProfiles[CONSOLE_STATE.activeModelProfileId]),
    onConfirm: async () => {
      const current = CONSOLE_STATE.modelProfiles[CONSOLE_STATE.activeModelProfileId];
      if (!current) return;
      try {
        const res = await fetch(`${agentUrl()}/api/model-profiles/${encodeURIComponent(current.id)}`, {
          method: "DELETE"
        });
        if (res.ok) {
          const data = await res.json();
          if (data.config?.profiles) {
            CONSOLE_STATE.profiles = data.config.profiles;
          }
          await syncPostModelSave(data.config);
          showToast(`Deleted "${current.name}"`);
        } else {
          const err = await res.json().catch(() => ({}));
          showToast(err.detail || "Cannot delete model profile");
        }
      } catch (err) {
        showToast(`Agent unreachable: ${err.message}`);
      }
    }
  });

  $("llmProvider").addEventListener("change", (e) => {
    const p = e.target.value;
    if (p === "ollama") {
      $("llmBaseUrl").value = "http://host.docker.internal:11434";
      if ($("llmModel").value.startsWith("gpt-")) $("llmModel").value = "llama3.1:8b";
    } else if (p === "openai") {
      $("llmBaseUrl").value = "https://api.openai.com/v1";
      if (!$("llmModel").value.startsWith("gpt-")) $("llmModel").value = "gpt-4o";
    }
    scheduleDirtyCheck();
  });

  $("temperature").addEventListener("input", (e) => {
    $("tempVal").textContent = e.target.value;
    scheduleDirtyCheck();
  });

  $("fetchModelsBtn").addEventListener("click", async () => {
    try {
      const res = await fetch(`${agentUrl()}/api/models`);
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed");
      const dl = $("modelSuggestions");
      dl.innerHTML = "";
      (data.models || []).forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m;
        dl.appendChild(opt);
      });
      showToast(`Loaded ${data.models.length} models from ${data.provider}`);
    } catch (err) {
      showToast(`Model fetch error: ${err.message}`);
    }
  });

  $("testLlmBtn").addEventListener("click", async () => {
    const btn = $("testLlmBtn");
    btn.disabled = true;
    btn.textContent = "Testing...";
    try {
      const res = await fetch(`${agentUrl()}/api/llm/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          llm_provider: $("llmProvider").value,
          llm_base_url: $("llmBaseUrl").value.trim(),
          llm_model: $("llmModel").value.trim()
        })
      });
      const data = await res.json();
      applyLlmHealthUi(
        { llm_provider: data.provider || $("llmProvider").value, llm_model: data.model || $("llmModel").value },
        data
      );
      if (data.ok) {
        const ms = typeof data.latencyMs === "number" ? ` in ${data.latencyMs}ms` : "";
        const cnt = typeof data.modelCount === "number" ? ` (${data.modelCount} models)` : "";
        showToast(`LLM verified: ${data.provider}${cnt}${ms}`);
      } else {
        showToast(`LLM test failed: ${data.error || "Unreachable"}`);
      }
    } catch (err) {
      showToast(`LLM test error: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "Test";
    }
  });

  const clearTtsTestStatus = () => {
    const statusEl = $("ttsTestStatus");
    if (statusEl) {
      statusEl.style.display = "none";
      statusEl.textContent = "";
    }
  };
  $("ttsProvider").addEventListener("change", clearTtsTestStatus);
  $("ttsModel").addEventListener("change", () => {
    clearTtsTestStatus();
    updateModelGoogleTierBadge();
  });

  $("testTtsBtn").addEventListener("click", async () => {
    const btn = $("testTtsBtn");
    const statusEl = $("ttsTestStatus");
    btn.disabled = true;
    btn.textContent = "Testing...";
    if (statusEl) {
      statusEl.style.display = "block";
      statusEl.style.color = "var(--text-dim)";
      statusEl.textContent = "Probing TTS synthesis...";
    }
    try {
      const res = await fetch(`${agentUrl()}/api/tts/test`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tts_provider: $("ttsProvider").value,
          tts_model: $("ttsModel").value,
          tts_voice: $("ttsVoice").value,
          tts_style: $("ttsStyle").value.trim(),
          google_api_tier: CONSOLE_STATE.googleApiTier || "paid"
        })
      });
      const data = await res.json();
      if (data.ok) {
        const summary = data.speaksServerSide === false
          ? `Verified ${data.provider} (browser Web Speech)`
          : `Verified ${data.provider}/${data.model || "default"} (${data.voice}): ${(data.audioBytes / 1024).toFixed(1)} KB in ${data.latencyMs}ms`;
        if (statusEl) {
          statusEl.style.display = "block";
          statusEl.style.color = "var(--brand)";
          statusEl.textContent = summary;
        }
        showToast(summary);
      } else {
        const msg = data.error || "TTS probe failed";
        if (statusEl) {
          statusEl.style.display = "block";
          statusEl.style.color = "var(--red)";
          statusEl.textContent = msg;
        }
        showToast(`TTS test failed: ${msg}`, 5000);
      }
    } catch (err) {
      if (statusEl) {
        statusEl.style.display = "block";
        statusEl.style.color = "var(--red)";
        statusEl.textContent = `TTS test error: ${err.message}`;
      }
      showToast(`TTS test error: ${err.message}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "Test";
    }
  });

  bindChipInput("sfxProfileInput", "sfxProfileChips", "sfxAllowedProfiles", "", false);
  bindChipInput("sfxCategoryInput", "sfxCategoryChips", "sfxAllowedCategories", "sleep-chip", false);

  $("exportModelsBtn").addEventListener("click", () => {
    const selectedMpId = CONSOLE_STATE.activeModelProfileId || "";
    const selectedMp = CONSOLE_STATE.modelProfiles?.[selectedMpId];
    const allCount = Object.keys(CONSOLE_STATE.modelProfiles || {}).length;
    const selectedLabel = selectedMp ? `${selectedMp.name} (${selectedMp.id})` : selectedMpId;

    openAgentTransferModal({
      title: "Export Model Profiles",
      description: "Exports reusable Completion (LLM), Speech (TTS), Transcription (STT), and VAD model arrangements without API keys.",
      confirmText: "Download JSON",
      defaultChoice: "all",
      choices: [
        {
          value: "all",
          label: `All Model Profiles (${allCount})`,
          sub: "Export every configured model profile in this Agent console."
        },
        {
          value: "selected",
          label: `Selected Model Profile Only ("${selectedMp?.name || selectedMpId}")`,
          sub: `Exports only "${selectedLabel}".`
        }
      ],
      getSummary: (state) => {
        const count = state.choice === "selected" ? 1 : allCount;
        return [
          "Format: resonance.agent.models (v1)",
          `Items: ${count} model profile(s)`,
          "Secrets: None (API keys are kept strictly in API Keys Vault)"
        ];
      },
      onConfirm: async (state) => {
        try {
          const qs = state.choice === "selected" && selectedMpId
            ? `?model_profile_id=${encodeURIComponent(selectedMpId)}`
            : "";
          const res = await fetch(`${agentUrl()}/api/export/models${qs}`);
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            showToast(err.detail || `Export failed (HTTP ${res.status})`);
            return false;
          }
          const bundle = await res.json();
          const slug = state.choice === "selected" ? (selectedMpId || "model") : "all";
          downloadJsonBundle(`resonance-models-${slug}-${todayFileStamp()}.json`, bundle);
          const count = Array.isArray(bundle.model_profiles) ? bundle.model_profiles.length : 0;
          showToast(`Exported ${count} model profile(s)`);
          return true;
        } catch (err) {
          showToast(`Agent unreachable: ${err.message}`);
          return false;
        }
      }
    });
  });

  $("importModelsBtn").addEventListener("click", () => {
    const input = $("importModelsFileInput");
    if (!input) return;
    input.value = "";
    input.click();
  });

  $("importModelsFileInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;

    let payload;
    try {
      payload = JSON.parse(await file.text());
    } catch (err) {
      showToast("Invalid JSON file");
      return;
    }

    if (!payload || payload.format !== "resonance.agent.models" || !Array.isArray(payload.model_profiles) || payload.model_profiles.length === 0) {
      showToast("File is not a valid Resonance Model Profiles export (expected resonance.agent.models)", 4000);
      return;
    }

    const existingModels = CONSOLE_STATE.modelProfiles || {};
    const collisions = payload.model_profiles.filter((mp) => {
      const id = String(mp?.id || "").trim();
      return id && Object.prototype.hasOwnProperty.call(existingModels, id);
    });

    openAgentTransferModal({
      title: "Import Model Profiles",
      description: `Import ${payload.model_profiles.length} model profile(s) from "${file.name}".`,
      confirmText: "Import Models",
      defaultChoice: "overwrite",
      choices: [
        {
          value: "overwrite",
          label: "Overwrite matching IDs",
          sub: "Update existing model profiles with matching IDs and add new ones."
        },
        {
          value: "skip",
          label: "Skip matching IDs",
          sub: "Keep existing model profiles untouched; only add new IDs."
        },
        {
          value: "duplicate",
          label: "Import duplicates as new copies",
          sub: "Assign fresh IDs so colliding profiles are imported alongside originals."
        }
      ],
      getSummary: (state) => [
        `Exported: ${payload.exported_at || "Unknown timestamp"}`,
        `Model profiles in bundle: ${payload.model_profiles.length}`,
        `ID collisions: ${collisions.length} · Conflict mode: ${state.choice}`
      ],
      warnings: collisions.length > 0
        ? [`${collisions.length} model ID(s) already exist (${collisions.map((m) => m.id).slice(0, 4).join(", ")}).`]
        : [],
      onConfirm: async (state) => {
        try {
          const res = await fetch(`${agentUrl()}/api/import/models`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              format: payload.format,
              schema_version: payload.schema_version || 1,
              model_profiles: payload.model_profiles,
              conflict_mode: state.choice || "overwrite",
              active_model_profile_id: payload.active_model_profile_id || null
            })
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToast(data.detail || `Import failed (HTTP ${res.status})`, 4000);
            return false;
          }
          await _deps.loadAll?.();
          showToast(`Model profiles imported: ${data.imported || 0} new, ${data.updated || 0} updated, ${data.skipped || 0} skipped`, 3600);
          return true;
        } catch (err) {
          showToast(`Agent unreachable: ${err.message}`);
          return false;
        }
      }
    });
  });
}