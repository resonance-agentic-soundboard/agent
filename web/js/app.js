import {
  $,
  CONSOLE_STATE,
  agentUrl,
  captureSavedBaseline,
  computeDirtyFlags,
  downloadJsonBundle,
  formatDiscordSyncToast,
  renderPhraseChips,
  scheduleDirtyCheck,
  showToast,
  todayFileStamp,
  updateDirtyUi
} from "./state.js";
import { openAgentTransferModal } from "./transfer_modal.js";
import {
  defaultTtsModelForProvider,
  defaultVoiceForProvider,
  initTtsControls,
  loadVoicesForProvider,
  populateSttModels,
  populateTtsModels,
  stopBrowserTts
} from "./tts.js";
import {
  applyGoogleTierUi,
  initApiKeysPage,
  renderApiKeysVault
} from "./pages/api_keys.js";
import {
  applyCharacterToUi,
  initCharactersPage,
  renderCharacterModelReference,
  renderProfileSelect
} from "./pages/characters.js";
import {
  initLogsPage,
  refreshBackendLogs,
  resetLogUnreadCount
} from "./pages/logs.js";
import { initMemoryPage } from "./pages/memory.js";
import {
  applyLlmHealthUi,
  initModelProfilesPage,
  renderModelProfileSelect,
  updateModelGoogleTierBadge
} from "./pages/model_profiles.js";
import {
  initRemindersPage,
  loadGratifications,
  loadReminders
} from "./pages/reminders.js";
import { initSandboxPage } from "./pages/sandbox.js";

function switchTab(tabName) {
  CONSOLE_STATE.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.tab === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `page-${tabName}`);
  });

  if (tabName === "logs") {
    resetLogUnreadCount();
  }
  if (tabName === "reminders") {
    loadReminders();
    loadGratifications();
  }
}

function updateWakeSleepButton(isAwake, online = true, isMuted = false) {
  CONSOLE_STATE.isMuted = Boolean(online && isMuted);
  CONSOLE_STATE.isAwake = Boolean(online && !isMuted && isAwake);
  const btn = $("wakeSleepToggleBtn");
  if (!btn) return;
  if (!online) {
    btn.disabled = true;
    btn.textContent = "Offline";
    btn.className = "btn";
    btn.title = "Agent service is offline";
    return;
  }
  if (CONSOLE_STATE.isMuted) {
    btn.disabled = true;
    btn.textContent = "Muted";
    btn.className = "btn";
    btn.title = "Transcription is muted (/mute) — resume via /listen or Bot Gateway";
    return;
  }
  btn.disabled = false;
  if (CONSOLE_STATE.isAwake) {
    btn.textContent = "Sleep";
    btn.className = "btn btn-warn";
    btn.title = "Res is awake in chat — click to put Res to sleep";
  } else {
    btn.textContent = "Wake";
    btn.className = "btn btn-sky";
    btn.title = "Res is sleeping — click to wake Res for open VC chat";
  }
}

function applyAgentEarState(ear, online = true) {
  if (!online) {
    updateWakeSleepButton(false, false, false);
    const pillAgent = $("pillAgent");
    if (pillAgent) {
      pillAgent.className = "badge err";
      pillAgent.textContent = "AGENT: OFFLINE";
    }
    return;
  }

  const earOk = Boolean(ear?.connected);
  const isMuted = Boolean(ear?.transcriptionMuted);
  const conversing = ear?.conversingUser || null;
  const isAwake = !isMuted && Boolean(
    ear?.isAwake !== undefined
      ? ear.isAwake
      : (conversing || Number(ear?.conversingRemainingSec) > 0)
  );
  updateWakeSleepButton(isAwake, true, isMuted);

  const pillEar = $("pillEar");
  if (pillEar) {
    pillEar.className = `badge ${isMuted ? "err" : (isAwake ? "active-chat" : (earOk ? "ok" : "warn"))}`;
    pillEar.textContent = isMuted
      ? "EAR: MUTED (STT OFF)"
      : (isAwake
        ? `EAR: IN CHAT (${conversing || "Awake"})`
        : (earOk ? "EAR: LISTENING (SLEEPING)" : "EAR: DISCONNECTED"));
  }

  const statEarState = $("statEarState");
  const statEarMeta = $("statEarMeta");
  if (statEarState) {
    statEarState.textContent = isMuted
      ? "Muted (STT Off)"
      : (isAwake
        ? `Active Chat: ${conversing || "Awake"}`
        : (earOk ? "Listening (Sleeping)" : "Disconnected"));
    statEarState.style.color = isMuted
      ? "var(--danger)"
      : (isAwake ? "var(--sky)" : (earOk ? "var(--brand)" : "var(--amber)"));
  }
  if (statEarMeta) {
    statEarMeta.textContent = isMuted
      ? "Transcription paused (/mute) — reminders, join greetings & SFX remain active"
      : (earOk
        ? `Packets: ${ear?.packetsReceived ?? 0} | Last: ${ear?.lastTranscript || ear?.lastSpeaker || "waiting"}`
        : "Check Bot Base URL (:8443) & API Key");
  }

  if (ear?.activeCharacterId) {
    handleExternalActiveCharacterChange(ear.activeCharacterId);
  }
}

let _externalCharSyncInFlight = false;
async function handleExternalActiveCharacterChange(incomingActiveId) {
  if (!incomingActiveId || !CONSOLE_STATE.activeProfileId) return;
  if (incomingActiveId === CONSOLE_STATE.activeProfileId) return;
  if (_externalCharSyncInFlight) return;

  const flags = computeDirtyFlags();
  const targetName = CONSOLE_STATE.profiles?.[incomingActiveId]?.name || incomingActiveId;

  if (!flags.anyDirty) {
    _externalCharSyncInFlight = true;
    try {
      await loadAll();
      const loadedName = CONSOLE_STATE.profiles?.[incomingActiveId]?.name || targetName;
      showToast(`Active character switched externally to "${loadedName}"`, 3200);
    } finally {
      _externalCharSyncInFlight = false;
    }
    return;
  }

  CONSOLE_STATE.activeProfileId = incomingActiveId;
  if (CONSOLE_STATE.profiles?.[incomingActiveId]) {
    renderProfileSelect(
      CONSOLE_STATE.profiles,
      incomingActiveId,
      CONSOLE_STATE.builtinProfileIds,
      CONSOLE_STATE.selectedProfileId
    );
  }
  updateDirtyUi();
  showToast(`Active character switched in Discord to "${targetName}" — your unsaved edits were kept`, 3800);
}

function notifyParentAgentStateChanged() {
  if (window.parent && window.parent !== window) {
    try {
      window.parent.postMessage({ type: "RESONANCE_AGENT_STATE_CHANGED" }, "*");
    } catch (e) {}
  }
}

async function applyModelFieldsFromConfig(cfg, opts = {}) {
  if (!cfg || typeof cfg !== "object") return;
  if (cfg.model_profiles) {
    CONSOLE_STATE.modelProfiles = cfg.model_profiles;
  }
  CONSOLE_STATE.activeModelProfileId = cfg.active_model_profile_id || CONSOLE_STATE.activeModelProfileId || "default_openai";

  renderModelProfileSelect(
    CONSOLE_STATE.modelProfiles,
    CONSOLE_STATE.activeModelProfileId,
    cfg.builtin_model_profile_ids
  );

  $("llmProvider").value = cfg.llm_provider || "openai";
  $("llmBaseUrl").value = cfg.llm_base_url || "https://api.openai.com/v1";
  $("llmModel").value = cfg.llm_model || "gpt-4o";
  $("temperature").value = cfg.temperature ?? 0.75;
  $("tempVal").textContent = cfg.temperature ?? 0.75;
  $("maxTokens").value = cfg.max_tokens ?? 180;

  $("ttsProvider").value = cfg.tts_provider || "edge";
  $("ttsStyle").value = cfg.tts_style || "";
  populateTtsModels(cfg.tts_provider || "edge", cfg.tts_model);
  updateModelGoogleTierBadge();
  await loadVoicesForProvider(cfg.tts_provider || "edge", cfg.tts_voice);

  $("sttProvider").value = cfg.stt_provider || "openai";
  populateSttModels(
    cfg.stt_provider || "openai",
    cfg.stt_provider === "local" ? cfg.whisper_model : cfg.stt_model
  );
  $("vadSilenceMs").value = cfg.vad_silence_ms ?? 450;

  if ($("statTtsState")) {
    $("statTtsState").textContent = `${(cfg.tts_provider || "edge").toUpperCase()} (${cfg.tts_voice || "--"})`;
  }
  if ($("statTtsMeta")) {
    $("statTtsMeta").textContent = `Route: ${(cfg.tts_routing_mode || "bot") === "bot" ? "Discord VC" : "Direct Browser"}`;
  }
  const targetCharMpId = opts?.syncCharDropdown
    ? CONSOLE_STATE.activeModelProfileId
    : ($("characterModelProfileSelect")?.value || CONSOLE_STATE.activeModelProfileId);
  renderCharacterModelReference(targetCharMpId);
}

async function loadSoundboardFacets() {
  const profWrap = $("sfxProfileQuickPicks");
  const catWrap = $("sfxCategoryQuickPicks");
  if (!profWrap || !catWrap) return;

  try {
    const res = await fetch(`${agentUrl()}/api/soundboard/facets`);
    if (!res.ok) return;
    const data = await res.json();

    function renderQuickButtons(container, items, stateKey, chipContainerId, chipClass = "") {
      container.innerHTML = "";
      if (!items || !items.length) return;

      const allBtn = document.createElement("button");
      allBtn.type = "button";
      allBtn.className = `btn ${CONSOLE_STATE[stateKey].length === 0 ? "active-filter" : ""}`;
      allBtn.style.padding = "3px 8px";
      allBtn.style.fontSize = "11px";
      allBtn.textContent = "All (No Filter)";
      allBtn.onclick = () => {
        CONSOLE_STATE[stateKey] = [];
        renderPhraseChips(chipContainerId, stateKey, chipClass);
        renderQuickButtons(container, items, stateKey, chipContainerId, chipClass);
        updateDirtyUi();
      };
      container.appendChild(allBtn);

      items.forEach((name) => {
        const isSelected = CONSOLE_STATE[stateKey].some((x) => x.toLowerCase() === name.toLowerCase());
        const b = document.createElement("button");
        b.type = "button";
        b.className = `btn ${isSelected ? "active-filter" : ""}`;
        b.style.padding = "3px 8px";
        b.style.fontSize = "11px";
        b.textContent = name;
        b.onclick = () => {
          const idx = CONSOLE_STATE[stateKey].findIndex((x) => x.toLowerCase() === name.toLowerCase());
          if (idx >= 0) {
            CONSOLE_STATE[stateKey].splice(idx, 1);
          } else {
            CONSOLE_STATE[stateKey].push(name);
          }
          renderPhraseChips(chipContainerId, stateKey, chipClass);
          renderQuickButtons(container, items, stateKey, chipContainerId, chipClass);
          updateDirtyUi();
        };
        container.appendChild(b);
      });
    }

    renderQuickButtons(profWrap, data.profiles || [], "sfxAllowedProfiles", "sfxProfileChips", "");
    renderQuickButtons(catWrap, data.categories || [], "sfxAllowedCategories", "sfxCategoryChips", "sleep-chip");
  } catch (err) {
    // Ignore if offline
  }
}

async function loadAll() {
  try {
    const [cfgRes, healthRes, usersRes] = await Promise.all([
      fetch(`${agentUrl()}/api/config`),
      fetch(`${agentUrl()}/api/health`),
      fetch(`${agentUrl()}/api/users`)
    ]);

    const cfg = await cfgRes.json();
    const health = await healthRes.json();
    const usersData = await usersRes.json();

    CONSOLE_STATE.pendingAvatarDataUri = null;
    CONSOLE_STATE.pendingAvatarCleared = false;
    CONSOLE_STATE.avatarCacheBust = Date.now();

    CONSOLE_STATE.profiles = cfg.profiles || {};
    CONSOLE_STATE.activeProfileId = cfg.active_profile_id || "blunt_res";
    CONSOLE_STATE.selectedProfileId = CONSOLE_STATE.activeProfileId;
    CONSOLE_STATE.modelProfiles = cfg.model_profiles || {};
    CONSOLE_STATE.activeModelProfileId = cfg.active_model_profile_id || "default_openai";

    renderApiKeysVault(cfg.api_keys_masked);
    applyGoogleTierUi(cfg.google_api_tier || "paid");

    const hasVaultKeys = Object.keys(cfg.api_keys_masked || {}).length > 0;
    const keyBadge = $("llmKeyStatusBadge");
    if (keyBadge) {
      keyBadge.textContent = hasVaultKeys
        ? `API Vault: ${Object.keys(cfg.api_keys_masked).join(", ")}`
        : "No API keys in vault";
    }

    applyCharacterToUi(cfg, cfg.active_profile_id);
    await applyModelFieldsFromConfig(cfg);

    $("ttsRoutingMode").value = cfg.tts_routing_mode || "bot";
    $("ttsLocalMonitor").checked = Boolean(cfg.tts_local_monitor);

    CONSOLE_STATE.sfxAllowedProfiles = [...(cfg.sfx_allowed_profiles || [])];
    CONSOLE_STATE.sfxAllowedCategories = [...(cfg.sfx_allowed_categories || [])];
    renderPhraseChips("sfxProfileChips", "sfxAllowedProfiles");
    renderPhraseChips("sfxCategoryChips", "sfxAllowedCategories", "sleep-chip");
    await loadSoundboardFacets();

    $("sfxObserverEnabled").checked = Boolean(cfg.sfx_observer_enabled);
    $("sfxCooldownSec").value = cfg.sfx_observer_cooldown_sec || 12;
    $("timezoneInput").value = cfg.timezone || "UTC";

    $("conversationScope").value = cfg.conversation_scope || "user";
    $("conversationTimeoutSec").value = cfg.conversation_timeout_sec || 45;

    $("bargeInEnabled").checked = Boolean(cfg.barge_in_enabled);
    $("bargeInMode").value = cfg.barge_in_mode || "wake_word";
    $("bargeInHoldMs").value = cfg.barge_in_hold_ms || 700;
    $("bargeInRms").value = cfg.barge_in_rms || 900;

    $("botBaseUrl").value = cfg.bot_base_url || "";
    $("enableSoundboardTools").checked = Boolean(cfg.enable_soundboard_tools);

    $("historyN").value = cfg.history_n;
    $("historyTtl").value = cfg.history_ttl_minutes;
    $("ambientN").value = cfg.ambient_n;
    $("includeAmbient").checked = cfg.include_ambient_context;

    $("pillAgent").className = "badge ok";
    $("pillAgent").textContent = "AGENT: ONLINE";
    applyAgentEarState(health.ear, true);

    applyLlmHealthUi(cfg, health.llm);

    $("pillBot").className = `badge ${health.bot?.ok ? "ok" : "err"}`;
    $("pillBot").textContent = health.bot?.ok
      ? `BOT: ${health.bot.vcConnected ? "VC " + health.bot.channelName : "READY"}`
      : "BOT: UNREACHABLE";

    $("statTtsState").textContent = `${cfg.tts_provider.toUpperCase()} (${cfg.tts_voice})`;
    $("statTtsMeta").textContent = `Route: ${cfg.tts_routing_mode === "bot" ? "Discord VC" : "Direct Browser"}`;

    $("statBotState").textContent = health.bot?.ok
      ? (health.bot.vcConnected ? `VC: ${health.bot.channelName}` : "Connected (No VC)")
      : "Unreachable";
    $("statBotMeta").textContent = cfg.bot_base_url;

    if ($("reminderVcCatchupHours")) {
      $("reminderVcCatchupHours").value = cfg.reminder_vc_catchup_hours || 24;
    }
    if ($("gratificationExpiryHours")) {
      $("gratificationExpiryHours").value = cfg.gratification_expiry_hours || 72;
    }
    if ($("gratificationJoinDelaySec")) {
      $("gratificationJoinDelaySec").value = cfg.gratification_join_delay_sec ?? 3.0;
    }
    if ($("gratificationSilenceSec")) {
      $("gratificationSilenceSec").value = cfg.gratification_silence_sec ?? 2.5;
    }
    await loadReminders();
    await loadGratifications();

    const sel = $("userSelect");
    sel.innerHTML = "";
    (usersData.users || []).forEach((u) => {
      const opt = document.createElement("option");
      opt.value = u.user_id;
      opt.textContent = `${u.user_name} (${u.user_id}) — ${u.turn_count} turns`;
      sel.appendChild(opt);
    });

    captureSavedBaseline(["character", "model", "global"]);
    updateDirtyUi();
  } catch (err) {
    applyAgentEarState(null, false);
  }
}

async function pollAgentEarState() {
  try {
    const res = await fetch(`${agentUrl()}/api/health`);
    if (!res.ok) {
      applyAgentEarState(null, false);
      return;
    }
    const health = await res.json();
    const pillAgent = $("pillAgent");
    if (pillAgent) {
      pillAgent.className = "badge ok";
      pillAgent.textContent = "AGENT: ONLINE";
    }
    applyAgentEarState(health.ear, true);
    if (health.activeCharacterId) {
      handleExternalActiveCharacterChange(health.activeCharacterId);
    }
  } catch (err) {
    applyAgentEarState(null, false);
  }
}

function bindGlobalDirtyListeners() {
  ["page-characters", "page-models", "page-reminders", "page-memory"].forEach((panelId) => {
    const el = $(panelId);
    if (!el) return;
    const handler = (e) => {
      const target = e.target;
      if (!target || target.type === "file") return;
      if (
        target.id === "newProfileNameInput" ||
        target.id === "newModelProfileNameInput" ||
        target.id === "newModelProfileIdInput" ||
        target.id === "userSelect"
      ) {
        return;
      }
      scheduleDirtyCheck();
    };
    el.addEventListener("input", handler);
    el.addEventListener("change", handler);
  });
}

function bindGlobalActions() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("wakeSleepToggleBtn").addEventListener("click", async () => {
    if (CONSOLE_STATE.isMuted) {
      showToast("Transcription is muted — resume via /listen or Bot Gateway first");
      return;
    }
    const btn = $("wakeSleepToggleBtn");
    btn.disabled = true;
    try {
      if (CONSOLE_STATE.isAwake) {
        stopBrowserTts();
        const res = await fetch(`${agentUrl()}/api/sleep`, { method: "POST" });
        if (res.ok) {
          updateWakeSleepButton(false, true, false);
          showToast("Res put to sleep");
        }
      } else {
        const res = await fetch(`${agentUrl()}/api/wake`, { method: "POST" });
        if (res.ok) {
          updateWakeSleepButton(true, true, false);
          showToast("Res is awake and listening");
        } else {
          const errData = await res.json().catch(() => ({}));
          showToast(errData.detail || "Could not wake Agent");
        }
      }
      notifyParentAgentStateChanged();
      await pollAgentEarState();
    } catch (err) {
      showToast("Could not reach Agent: " + err.message);
    } finally {
      setTimeout(() => {
        if ($("pillAgent")?.textContent !== "AGENT: OFFLINE" && !CONSOLE_STATE.isMuted) {
          btn.disabled = false;
        }
      }, 500);
    }
  });

  $("interruptBtn").addEventListener("click", async () => {
    stopBrowserTts();
    await fetch(`${agentUrl()}/api/interrupt`, { method: "POST" });
    showToast("Stopped active TTS");
  });

  $("saveAllBtn").addEventListener("click", async () => {
    const avatarUrl = CONSOLE_STATE.pendingAvatarDataUri
      ? ""
      : ($("discordAvatarUrl")?.value || "").trim();

    const flags = computeDirtyFlags();
    const selectedCharMp = $("characterModelProfileSelect")?.value || CONSOLE_STATE.activeModelProfileId;
    const rePointingCharMpOnly = Boolean(
      !flags.modelDirty && selectedCharMp && selectedCharMp !== CONSOLE_STATE.activeModelProfileId
    );

    const ttsProv = $("ttsProvider").value;
    let safeTtsVoice = ($("ttsVoice")?.value || "").trim();
    if (ttsProv !== "disabled" && !safeTtsVoice) {
      const firstOpt = Array.from($("ttsVoice")?.options || []).find((o) => (o.value || "").trim());
      safeTtsVoice = firstOpt ? firstOpt.value.trim() : defaultVoiceForProvider(ttsProv);
    }

    const payload = {
      active_profile_id: CONSOLE_STATE.selectedProfileId || CONSOLE_STATE.activeProfileId,
      model_profile_id: selectedCharMp,
      discord_nickname: ($("discordNickname")?.value || "").trim().slice(0, 32),
      discord_avatar_url: CONSOLE_STATE.pendingAvatarCleared ? "" : avatarUrl,
      system_prompt: $("systemPrompt").value,
      anchor_description: $("anchorDescription").value.trim(),
      personality_traits: CONSOLE_STATE.personalityTraits,
      speech_quirks: CONSOLE_STATE.speechQuirks,
      knowledge_focus: CONSOLE_STATE.knowledgeFocus,
      positive_prompts: CONSOLE_STATE.positivePrompts,
      negative_prompts: CONSOLE_STATE.negativePrompts,
      conversation_examples: CONSOLE_STATE.conversationExamples.filter(
        (ex) => (ex.user || "").trim() && (ex.assistant || "").trim()
      ),
      wake_phrases: CONSOLE_STATE.wakePhrases,
      sleep_phrases: CONSOLE_STATE.sleepPhrases,
      wake_acknowledgments: CONSOLE_STATE.wakeAcks,

      tts_routing_mode: $("ttsRoutingMode").value,
      tts_local_monitor: $("ttsLocalMonitor").checked,
      conversation_scope: $("conversationScope").value,
      conversation_timeout_sec: parseInt($("conversationTimeoutSec").value, 10),

      sfx_observer_enabled: $("sfxObserverEnabled").checked,
      sfx_observer_cooldown_sec: parseInt($("sfxCooldownSec").value, 10),
      sfx_allowed_profiles: CONSOLE_STATE.sfxAllowedProfiles,
      sfx_allowed_categories: CONSOLE_STATE.sfxAllowedCategories,
      timezone: $("timezoneInput").value.trim() || "UTC",

      barge_in_enabled: $("bargeInEnabled").checked,
      barge_in_mode: $("bargeInMode").value,
      barge_in_hold_ms: parseInt($("bargeInHoldMs").value, 10),
      barge_in_rms: parseInt($("bargeInRms").value, 10),

      reminder_vc_catchup_hours: parseInt($("reminderVcCatchupHours")?.value || "24", 10),
      gratification_expiry_hours: parseInt($("gratificationExpiryHours")?.value || "72", 10),
      gratification_join_delay_sec: parseFloat($("gratificationJoinDelaySec")?.value || "3.0"),
      gratification_silence_sec: parseFloat($("gratificationSilenceSec")?.value || "2.5"),

      bot_base_url: $("botBaseUrl").value.trim(),
      enable_soundboard_tools: $("enableSoundboardTools").checked,
      history_n: parseInt($("historyN").value, 10),
      history_ttl_minutes: parseInt($("historyTtl").value, 10),
      ambient_n: parseInt($("ambientN").value, 10),
      include_ambient_context: $("includeAmbient").checked
    };

    if (!rePointingCharMpOnly) {
      payload.active_model_profile_id = CONSOLE_STATE.activeModelProfileId;
      payload.llm_provider = $("llmProvider").value;
      payload.llm_base_url = $("llmBaseUrl").value.trim();
      payload.llm_model = $("llmModel").value.trim();
      payload.temperature = parseFloat($("temperature").value);
      payload.max_tokens = parseInt($("maxTokens").value, 10);

      payload.tts_provider = ttsProv;
      payload.tts_voice = ttsProv === "disabled" ? "" : safeTtsVoice;
      payload.tts_style = $("ttsStyle").value.trim();
      payload.tts_model = ($("ttsModel")?.value || "").trim() || defaultTtsModelForProvider(ttsProv) || "tts-1";

      payload.stt_provider = $("sttProvider").value;
      payload.stt_model = $("sttProvider").value === "openai" ? $("sttModel").value : undefined;
      payload.whisper_model = $("sttProvider").value === "local" ? $("sttModel").value : undefined;
      payload.vad_silence_ms = parseInt($("vadSilenceMs").value, 10);
    }

    if (CONSOLE_STATE.pendingAvatarDataUri) {
      payload.avatar_data = CONSOLE_STATE.pendingAvatarDataUri;
    }
    if (CONSOLE_STATE.pendingAvatarCleared) {
      payload.clear_avatar = true;
    }

    try {
      const res = await fetch(`${agentUrl()}/api/config`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Could not save settings (HTTP ${res.status})`);
        return;
      }
      const data = await res.json();
      CONSOLE_STATE.pendingAvatarDataUri = null;
      CONSOLE_STATE.pendingAvatarCleared = false;
      CONSOLE_STATE.avatarCacheBust = Date.now();
      showToast(formatDiscordSyncToast("Agent configuration saved", data.discord_sync), 3400);
      await loadAll();
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  });

  $("exportConfigBtn")?.addEventListener("click", () => {
    const keyCount = Object.keys(CONSOLE_STATE.apiKeysMasked || {}).length;
    openAgentTransferModal({
      title: "Export Agent Runtime Config",
      description: "Exports shared Agent runtime settings (Bot bridge, TTS routing, barge-in, ambient SFX observer, reminders, and memory windows) without character or model profiles.",
      confirmText: "Download JSON",
      checkbox: {
        defaultChecked: false,
        label: "Include API Keys Vault (unredacted)",
        sub: keyCount > 0
          ? `Unchecked by default so ${keyCount} stored provider key(s) stay redacted when sharing.`
          : "No provider keys are currently stored in the vault."
      },
      getSummary: (state) => [
        "Format: resonance.agent.config (v1)",
        "Scope: 24 shared runtime parameters",
        state.checked
          ? `Secrets: ${keyCount} API key(s) will be included in plain text`
          : `Secrets: Redacted (${keyCount} key(s) omitted)`
      ],
      onConfirm: async (state) => {
        try {
          const res = await fetch(`${agentUrl()}/api/export/config?include_secrets=${state.checked ? "true" : "false"}`);
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            showToast(err.detail || `Export failed (HTTP ${res.status})`);
            return false;
          }
          const bundle = await res.json();
          const suffix = state.checked ? "with-keys" : "redacted";
          downloadJsonBundle(`resonance-agent-config-${suffix}-${todayFileStamp()}.json`, bundle);
          showToast(state.checked ? "Exported Agent config with API keys" : "Exported Agent config (API keys redacted)");
          return true;
        } catch (err) {
          showToast(`Agent unreachable: ${err.message}`);
          return false;
        }
      }
    });
  });

  $("importConfigBtn")?.addEventListener("click", () => {
    const input = $("importConfigFileInput");
    if (!input) return;
    input.value = "";
    input.click();
  });

  $("importConfigFileInput")?.addEventListener("change", async (e) => {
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

    if (!payload || payload.format !== "resonance.agent.config" || typeof payload.config !== "object" || Array.isArray(payload.config)) {
      showToast("File is not a valid Resonance Agent Config export (expected resonance.agent.config)", 4000);
      return;
    }

    const fieldCount = Object.keys(payload.config).length;
    const hasSecrets = Boolean(payload.secrets_included && payload.api_keys && typeof payload.api_keys === "object");
    const incomingKeyNames = hasSecrets ? Object.keys(payload.api_keys).filter((k) => String(payload.api_keys[k] || "").trim()) : [];

    openAgentTransferModal({
      title: "Import Agent Runtime Config",
      description: `Apply settings from "${file.name}" to this Agent host.`,
      confirmText: "Apply Config",
      summaryLines: [
        `Exported: ${payload.exported_at || "Unknown timestamp"}`,
        `Runtime fields: ${fieldCount} setting(s)`,
        hasSecrets
          ? `API keys included: ${incomingKeyNames.length} (${incomingKeyNames.join(", ") || "none"}) — merges into vault`
          : "API keys redacted: existing API Keys Vault will be preserved"
      ],
      warnings: hasSecrets
        ? ["Included API keys will overwrite matching providers in your vault."]
        : [],
      onConfirm: async () => {
        try {
          const res = await fetch(`${agentUrl()}/api/import/config`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              format: payload.format,
              schema_version: payload.schema_version || 1,
              secrets_included: hasSecrets,
              config: payload.config,
              api_keys: hasSecrets ? payload.api_keys : null
            })
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToast(data.detail || `Import failed (HTTP ${res.status})`, 4000);
            return false;
          }
          await loadAll();
          notifyParentAgentStateChanged();
          const keyNote = data.keys_imported > 0 ? ` + ${data.keys_imported} API key(s)` : "";
          showToast(`Imported ${data.updated_fields?.length || 0} Agent config field(s)${keyNote}`, 3400);
          return true;
        } catch (err) {
          showToast(`Agent unreachable: ${err.message}`);
          return false;
        }
      }
    });
  });

  $("refreshBtn").addEventListener("click", () => {
    loadAll();
    refreshBackendLogs();
  });

  let lastSyncedAgentEndpoint = "";
  window.addEventListener("resonance:sync", (e) => {
    const nextAgent = e.detail?.endpoints?.agent || "";
    if (nextAgent && nextAgent !== lastSyncedAgentEndpoint) {
      lastSyncedAgentEndpoint = nextAgent;
      loadAll();
      refreshBackendLogs();
    }
  });

  window.addEventListener("resonance:agent_state", (e) => {
    const snap = e.detail;
    if (!snap || typeof snap !== "object") return;
    applyAgentEarState(snap, Boolean(snap.online));
  });
}

function bootstrap() {
  const sharedActions = {
    loadAll,
    switchTab,
    applyModelFieldsFromConfig,
    renderModelProfileSelect,
    renderProfileSelect,
    updateModelGoogleTierBadge
  };

  initCharactersPage(sharedActions);
  initModelProfilesPage(sharedActions);
  initApiKeysPage(sharedActions);
  initMemoryPage(sharedActions);
  initRemindersPage();
  initSandboxPage(sharedActions);
  initLogsPage();
  initTtsControls({ updateModelGoogleTierBadge });
  bindGlobalActions();
  bindGlobalDirtyListeners();

  loadAll();
  refreshBackendLogs();
  if (window.__RESONANCE_AGENT_STATE) {
    applyAgentEarState(window.__RESONANCE_AGENT_STATE, Boolean(window.__RESONANCE_AGENT_STATE.online));
  }
  setInterval(() => {
    if (!window.__RESONANCE_PARENT_CONNECTED) {
      pollAgentEarState();
    }
  }, 4000);
}

if (document.readyState === "loading") {
  window.addEventListener("DOMContentLoaded", bootstrap);
} else {
  bootstrap();
}