export const $ = (id) => document.getElementById(id);

export const CONSOLE_STATE = {
  activeTab: "characters",
  isAwake: false,
  isMuted: false,

  // Active Character Profile state (activeProfileId = committed backend, selectedProfileId = previewed in UI)
  profiles: {},
  activeProfileId: "blunt_res",
  selectedProfileId: "blunt_res",
  builtinProfileIds: ["blunt_res", "zizek_chaos"],
  personalityTraits: [],
  speechQuirks: [],
  knowledgeFocus: [],
  positivePrompts: [],
  negativePrompts: [],
  conversationExamples: [],
  wakePhrases: ["hey res", "hey resonance", "hi res"],
  sleepPhrases: ["shut up", "shut up now", "thanks res", "never mind", "go to sleep"],
  wakeAcks: ["What.", "What do you want.", "Speak.", "Make it quick."],

  // Staged Discord Avatar state (persisted only on explicit Save Character / Save All)
  pendingAvatarDataUri: null,
  pendingAvatarCleared: false,
  avatarCacheBust: Date.now(),

  // Active Model Profile state
  modelProfiles: {},
  activeModelProfileId: "default_openai",
  builtinModelProfileIds: ["default_openai", "local_ollama"],

  // Runtime Soundboard filters & API key vault
  sfxAllowedProfiles: [],
  sfxAllowedCategories: [],
  apiKeysMasked: {},
  googleApiTier: "paid",

  // Snapshot-diff dirty tracking baseline
  savedBaseline: null
};

export const TTS_MODELS = {
  openai: [
    { id: "tts-1", label: "tts-1 (Standard Low-Latency)" },
    { id: "tts-1-hd", label: "tts-1-hd (High Definition)" },
    { id: "gpt-4o-mini-tts", label: "gpt-4o-mini-tts (Expressive + Style Prompt)" }
  ],
  google: [
    { id: "gemini-2.5-flash-preview-tts", label: "gemini-2.5-flash-preview-tts (Balanced Flash TTS)" },
    { id: "gemini-2.5-pro-preview-tts", label: "gemini-2.5-pro-preview-tts (Expressive Pro TTS)" },
    { id: "gemini-3.8-flash-lite-tts", label: "gemini-3.8-flash-lite-tts (Ultra-Low-Latency)" },
    { id: "gemini-3.8-flash-tts", label: "gemini-3.8-flash-tts (Next-Gen Flash TTS)" }
  ]
};

export const STT_MODELS = {
  openai: [
    { id: "gpt-4o-mini-transcribe", label: "gpt-4o-mini-transcribe (Fast & Low Cost)" },
    { id: "gpt-transcribe", label: "gpt-transcribe (Latest OpenAI STT)" },
    { id: "whisper-1", label: "whisper-1 (Classic Whisper V2)" }
  ],
  local: [
    { id: "tiny.en", label: "tiny.en (Fastest CPU)" },
    { id: "base.en", label: "base.en (Balanced)" },
    { id: "small.en", label: "small.en (Accurate)" },
    { id: "medium.en", label: "medium.en (GPU)" }
  ]
};

const savedAgentUrl = localStorage.getItem("resonance_agent_url");
if (savedAgentUrl && $("agentUrlInput")) {
  $("agentUrlInput").value = savedAgentUrl;
}

export function agentUrl() {
  if (window.__RESONANCE_ENDPOINTS?.agent) {
    return window.__RESONANCE_ENDPOINTS.agent.replace(/\/+$/, "");
  }
  if (window.location.protocol === "https:" || window.location.pathname.startsWith("/modules/")) {
    return `${window.location.origin.replace(/\/+$/, "")}/proxy/agent`;
  }
  const url = ($("agentUrlInput")?.value || "http://127.0.0.1:8444").trim().replace(/\/+$/, "");
  localStorage.setItem("resonance_agent_url", url);
  return url;
}

let _toastTimer = null;
export function showToast(msg, durationMs = 2800) {
  const t = $("toast");
  if (!t) return;
  clearTimeout(_toastTimer);
  t.textContent = msg;
  t.classList.add("show");
  _toastTimer = setTimeout(() => t.classList.remove("show"), durationMs);
}

export function formatDiscordSyncToast(baseMsg, syncResult) {
  if (!syncResult || typeof syncResult !== "object") return baseMsg;
  if (syncResult.status === "bot_offline" || syncResult.status === "bot_unconfigured") {
    return `${baseMsg} · Bot offline (will sync on reconnect)`;
  }
  if (syncResult.status === "bot_not_ready") {
    return `${baseMsg} · Discord gateway not ready yet`;
  }
  if (!syncResult.ok) {
    return `${baseMsg} · Discord sync warning (${syncResult.error || "unreachable"})`;
  }
  const warns = Array.isArray(syncResult.warnings) ? syncResult.warnings : [];
  if (warns.includes("avatar_rate_limited")) {
    return `${baseMsg} · Discord avatar on cooldown (nick & webhook synced)`;
  }
  if (warns.includes("nick_forbidden")) {
    return `${baseMsg} · Missing Change Nickname perm (avatar & webhook synced)`;
  }
  if (warns.includes("avatar_fetch_failed")) {
    return `${baseMsg} · Could not download avatar URL (nick & webhook synced)`;
  }
  if (warns.length) {
    return `${baseMsg} · Synced with warning (${warns.join(", ")})`;
  }
  const nickChanged = syncResult.nickname?.status === "updated";
  const avChanged = syncResult.avatar?.status === "updated" || syncResult.avatar?.status === "restored";
  if (nickChanged || avChanged) {
    return `${baseMsg} · Synced to Discord`;
  }
  return baseMsg;
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function bindArmedAction(btn, { armedText = "Confirm?", defaultText = "Delete", timeoutMs = 3000, canArm = () => true, onConfirm }) {
  if (!btn) return;
  let armed = false;
  let timer = null;

  btn.addEventListener("click", async () => {
    if (!canArm()) return;
    if (!armed) {
      armed = true;
      btn.classList.add("armed");
      btn.textContent = armedText;
      timer = setTimeout(() => {
        armed = false;
        btn.classList.remove("armed");
        btn.textContent = defaultText;
      }, timeoutMs);
      return;
    }

    clearTimeout(timer);
    armed = false;
    btn.classList.remove("armed");
    btn.textContent = defaultText;
    if (onConfirm) await onConfirm();
  });
}

export function downloadJsonBundle(filename, data) {
  const jsonText = JSON.stringify(data, null, 2);
  const blob = new Blob([jsonText], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function todayFileStamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function _normList(arr) {
  return (Array.isArray(arr) ? arr : []).map((v) => String(v ?? "").trim());
}

function _normExamples(arr) {
  return (Array.isArray(arr) ? arr : [])
    .map((ex) => ({
      user: String(ex?.user ?? ""),
      assistant: String(ex?.assistant ?? "")
    }))
    .filter((ex) => ex.user.trim() || ex.assistant.trim());
}

export function readCharacterSnapshot() {
  const selectedPid = CONSOLE_STATE.selectedProfileId || CONSOLE_STATE.activeProfileId || "";
  const savedProf = CONSOLE_STATE.profiles?.[selectedPid] || {};
  return JSON.stringify({
    profileId: selectedPid,
    modelProfileId: $("characterModelProfileSelect")?.value || "",
    discordNickname: ($("discordNickname")?.value || "").trim().slice(0, 32),
    discordAvatarUrl: CONSOLE_STATE.pendingAvatarDataUri
      ? ""
      : ($("discordAvatarUrl")?.value || "").trim(),
    discordAvatarFile: CONSOLE_STATE.pendingAvatarCleared
      ? ""
      : (CONSOLE_STATE.pendingAvatarDataUri ? "__PENDING_UPLOAD__" : (savedProf.discord_avatar_file || "")),
    pendingUploadLen: CONSOLE_STATE.pendingAvatarDataUri ? CONSOLE_STATE.pendingAvatarDataUri.length : 0,
    pendingCleared: Boolean(CONSOLE_STATE.pendingAvatarCleared),
    systemPrompt: $("systemPrompt")?.value || "",
    anchorDescription: ($("anchorDescription")?.value || "").trim(),
    personalityTraits: _normList(CONSOLE_STATE.personalityTraits),
    speechQuirks: _normList(CONSOLE_STATE.speechQuirks),
    knowledgeFocus: _normList(CONSOLE_STATE.knowledgeFocus),
    positivePrompts: _normList(CONSOLE_STATE.positivePrompts),
    negativePrompts: _normList(CONSOLE_STATE.negativePrompts),
    conversationExamples: _normExamples(CONSOLE_STATE.conversationExamples),
    wakePhrases: _normList(CONSOLE_STATE.wakePhrases),
    sleepPhrases: _normList(CONSOLE_STATE.sleepPhrases),
    wakeAcks: _normList(CONSOLE_STATE.wakeAcks)
  });
}

export function readModelSnapshot() {
  return JSON.stringify({
    activeModelProfileId: CONSOLE_STATE.activeModelProfileId || "",
    llmProvider: $("llmProvider")?.value || "",
    llmBaseUrl: ($("llmBaseUrl")?.value || "").trim(),
    llmModel: ($("llmModel")?.value || "").trim(),
    temperature: Number($("temperature")?.value ?? 0.75).toFixed(2),
    maxTokens: String(parseInt($("maxTokens")?.value || "180", 10) || 0),
    ttsProvider: $("ttsProvider")?.value || "",
    ttsVoice: $("ttsVoice")?.value || "",
    ttsStyle: ($("ttsStyle")?.value || "").trim(),
    ttsModel: ($("ttsModel")?.value || "").trim(),
    sttProvider: $("sttProvider")?.value || "",
    sttModel: $("sttModel")?.value || "",
    vadSilenceMs: String(parseInt($("vadSilenceMs")?.value || "450", 10) || 0)
  });
}

export function readGlobalSnapshot() {
  return JSON.stringify({
    ttsRoutingMode: $("ttsRoutingMode")?.value || "",
    ttsLocalMonitor: Boolean($("ttsLocalMonitor")?.checked),
    bargeInMode: $("bargeInMode")?.value || "",
    bargeInHoldMs: String(parseInt($("bargeInHoldMs")?.value || "700", 10) || 0),
    bargeInRms: String(parseInt($("bargeInRms")?.value || "900", 10) || 0),
    bargeInEnabled: Boolean($("bargeInEnabled")?.checked),
    conversationScope: $("conversationScope")?.value || "",
    conversationTimeoutSec: String(parseInt($("conversationTimeoutSec")?.value || "45", 10) || 0),
    sfxObserverEnabled: Boolean($("sfxObserverEnabled")?.checked),
    sfxCooldownSec: String(parseInt($("sfxCooldownSec")?.value || "12", 10) || 0),
    sfxAllowedProfiles: _normList(CONSOLE_STATE.sfxAllowedProfiles),
    sfxAllowedCategories: _normList(CONSOLE_STATE.sfxAllowedCategories),
    timezoneInput: ($("timezoneInput")?.value || "").trim(),
    botBaseUrl: ($("botBaseUrl")?.value || "").trim(),
    enableSoundboardTools: Boolean($("enableSoundboardTools")?.checked),
    reminderVcCatchupHours: String(parseInt($("reminderVcCatchupHours")?.value || "24", 10) || 0),
    gratificationExpiryHours: String(parseInt($("gratificationExpiryHours")?.value || "72", 10) || 0),
    gratificationJoinDelaySec: Number($("gratificationJoinDelaySec")?.value ?? 3.0).toFixed(2),
    gratificationSilenceSec: Number($("gratificationSilenceSec")?.value ?? 2.5).toFixed(2),
    historyN: String(parseInt($("historyN")?.value || "10", 10) || 0),
    historyTtl: String(parseInt($("historyTtl")?.value || "120", 10) || 0),
    ambientN: String(parseInt($("ambientN")?.value || "6", 10) || 0),
    includeAmbient: Boolean($("includeAmbient")?.checked)
  });
}

export function captureSavedBaseline(scopes = ["character", "model", "global"]) {
  if (!CONSOLE_STATE.savedBaseline) {
    CONSOLE_STATE.savedBaseline = { character: "", model: "", global: "" };
  }
  const set = new Set(Array.isArray(scopes) ? scopes : ["character", "model", "global"]);
  if (set.has("character")) CONSOLE_STATE.savedBaseline.character = readCharacterSnapshot();
  if (set.has("model")) CONSOLE_STATE.savedBaseline.model = readModelSnapshot();
  if (set.has("global")) CONSOLE_STATE.savedBaseline.global = readGlobalSnapshot();
}

export function computeDirtyFlags() {
  const base = CONSOLE_STATE.savedBaseline;
  if (!base) {
    return {
      characterDirty: false,
      isSwitchingCharacter: false,
      modelDirty: false,
      globalDirty: false,
      anyDirty: false
    };
  }
  const isSwitchingCharacter = Boolean(
    CONSOLE_STATE.selectedProfileId &&
    CONSOLE_STATE.activeProfileId &&
    CONSOLE_STATE.selectedProfileId !== CONSOLE_STATE.activeProfileId
  );
  const characterDirty = isSwitchingCharacter || readCharacterSnapshot() !== base.character;
  const modelDirty = readModelSnapshot() !== base.model;
  const globalDirty = readGlobalSnapshot() !== base.global;
  return {
    characterDirty,
    isSwitchingCharacter,
    modelDirty,
    globalDirty,
    anyDirty: characterDirty || modelDirty || globalDirty
  };
}

export function updateDirtyUi() {
  const flags = computeDirtyFlags();

  const saveCharBtn = $("saveProfileBtn");
  if (saveCharBtn) {
    saveCharBtn.classList.toggle("btn-dirty-glow", flags.characterDirty);
    if (flags.isSwitchingCharacter) {
      saveCharBtn.textContent = "Apply & Save •";
      saveCharBtn.title = "Activate selected character, save edits, and sync Discord nickname, avatar & webhook";
    } else if (flags.characterDirty) {
      saveCharBtn.textContent = "Save Character •";
      saveCharBtn.title = "Save unsaved character changes and sync Discord identity";
    } else {
      saveCharBtn.textContent = "Save Character";
      saveCharBtn.title = "Save current character profile";
    }
  }

  const previewNotice = $("characterPreviewNotice");
  if (previewNotice) {
    previewNotice.style.display = flags.isSwitchingCharacter ? "flex" : "none";
    const previewText = $("characterPreviewText");
    if (previewText && flags.isSwitchingCharacter) {
      const targetName = CONSOLE_STATE.profiles?.[CONSOLE_STATE.selectedProfileId]?.name || CONSOLE_STATE.selectedProfileId;
      const activeName = CONSOLE_STATE.profiles?.[CONSOLE_STATE.activeProfileId]?.name || CONSOLE_STATE.activeProfileId;
      previewText.textContent = `Previewing "${targetName}" (live: "${activeName}") — click Apply & Save to activate & sync Discord`;
    }
  }

  const saveModelBtn = $("saveModelProfileBtn");
  if (saveModelBtn) {
    saveModelBtn.classList.toggle("btn-dirty-glow", flags.modelDirty);
    saveModelBtn.textContent = flags.modelDirty ? "Save Model Profile •" : "Save Model Profile";
  }

  const saveAllBtn = $("saveAllBtn");
  if (saveAllBtn) {
    saveAllBtn.classList.toggle("btn-dirty-glow", flags.anyDirty);
    saveAllBtn.textContent = flags.anyDirty ? "Save All Settings •" : "Save All Settings";
  }
}

let _dirtyCheckTimer = null;
export function scheduleDirtyCheck() {
  clearTimeout(_dirtyCheckTimer);
  _dirtyCheckTimer = setTimeout(() => {
    updateDirtyUi();
  }, 30);
}

export function renderPhraseChips(containerId, stateKey, extraClass = "") {
  const list = CONSOLE_STATE[stateKey] || [];
  const wrap = $(containerId);
  if (!wrap) return;
  wrap.innerHTML = "";
  list.forEach((phrase, idx) => {
    const span = document.createElement("span");
    span.className = `chip ${extraClass}`.trim();

    const label = document.createElement("span");
    label.textContent = String(phrase ?? "");

    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "×";
    btn.title = "Remove";
    btn.onclick = () => {
      list.splice(idx, 1);
      renderPhraseChips(containerId, stateKey, extraClass);
      updateDirtyUi();
    };

    span.appendChild(label);
    span.appendChild(btn);
    wrap.appendChild(span);
  });
}

export function bindChipInput(inputId, containerId, stateKey, extraClass = "", lowercase = true) {
  const input = $(inputId);
  if (!input) return;
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === ",") {
      e.preventDefault();
      let val = input.value.trim().replace(/,/g, "");
      if (lowercase) val = val.toLowerCase();
      const list = CONSOLE_STATE[stateKey];
      const exists = list.some((item) => item.toLowerCase() === val.toLowerCase());
      if (val && !exists) {
        list.push(val);
        renderPhraseChips(containerId, stateKey, extraClass);
        updateDirtyUi();
      }
      input.value = "";
    }
  });
}