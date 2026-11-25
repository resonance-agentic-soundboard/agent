import { $, STT_MODELS, TTS_MODELS, agentUrl, scheduleDirtyCheck, showToast } from "./state.js";

const ttsQueue = [];
let isPlayingTts = false;
let activeAudioEl = null;
let playbackErrorHandler = null;

export function setTtsErrorReporter(fn) {
  playbackErrorHandler = typeof fn === "function" ? fn : null;
}

export function enqueueBrowserTts(item) {
  if (item && item.kind === "audio" && item.audioData && typeof Audio === "function") {
    try {
      const preloaded = new Audio(item.audioData);
      preloaded.preload = "auto";
      item._audioEl = preloaded;
    } catch (_) {}
  }
  ttsQueue.push(item);
  if (!isPlayingTts) playNextTts();
}

export function stopBrowserTts() {
  while (ttsQueue.length > 0) {
    const queued = ttsQueue.shift();
    if (queued && queued._audioEl) {
      queued._audioEl.pause();
      queued._audioEl.src = "";
      queued._audioEl = null;
    }
  }
  isPlayingTts = false;
  if (activeAudioEl) {
    activeAudioEl.pause();
    activeAudioEl.src = "";
    activeAudioEl = null;
  }
  if ("speechSynthesis" in window) {
    window.speechSynthesis.cancel();
  }
}

function reportTtsPlaybackError(msg) {
  if (!msg) return;
  if (playbackErrorHandler) {
    playbackErrorHandler(msg);
  }
  showToast(msg, 3400);
}

export function defaultVoiceForProvider(provider) {
  if (provider === "disabled") return "";
  if (provider === "openai") return "onyx";
  if (provider === "google") return "Charon";
  if (provider === "browser") return "browser-default";
  return "en-GB-RyanNeural";
}

export function defaultTtsModelForProvider(provider) {
  if (provider === "google") return "gemini-2.5-flash-preview-tts";
  if (provider === "openai") return "tts-1";
  return "";
}

export function populateTtsModels(provider, preferredModel = "") {
  const sel = $("ttsModel");
  if (!sel) return;
  const prov = String(provider || "edge").trim().toLowerCase();
  const models = TTS_MODELS[prov] || null;
  sel.innerHTML = "";

  if (!models) {
    sel.disabled = true;
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = prov === "disabled"
      ? "TTS Disabled"
      : (prov === "browser" ? "Not used by Browser Web Speech" : "Not used by Edge TTS");
    sel.appendChild(opt);
    sel.value = "";
    return;
  }

  sel.disabled = false;
  models.forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m.id;
    opt.textContent = m.label;
    sel.appendChild(opt);
  });

  const cleanPref = String(preferredModel || "").trim();
  const hasExactMatch = cleanPref && Array.from(sel.options).some((o) => o.value === cleanPref);
  if (hasExactMatch) {
    sel.value = cleanPref;
  } else if (prov === "google" && cleanPref.startsWith("gemini-") && cleanPref.includes("tts")) {
    const customOpt = document.createElement("option");
    customOpt.value = cleanPref;
    customOpt.textContent = `${cleanPref} (Custom)`;
    sel.appendChild(customOpt);
    sel.value = cleanPref;
  } else {
    sel.value = defaultTtsModelForProvider(prov);
  }
}

function playNextTts() {
  if (ttsQueue.length === 0) {
    isPlayingTts = false;
    return;
  }
  isPlayingTts = true;
  const next = ttsQueue.shift();

  if (next.kind === "audio") {
    const audio = next._audioEl || new Audio(next.audioData);
    next._audioEl = null;
    audio.volume = Math.min(1.0, Math.max(0, next.volume ?? 1.0));
    activeAudioEl = audio;
    audio.onended = () => { activeAudioEl = null; playNextTts(); };
    audio.onerror = () => {
      activeAudioEl = null;
      reportTtsPlaybackError("Browser failed to decode or play TTS audio chunk");
      playNextTts();
    };
    audio.play().catch((err) => {
      activeAudioEl = null;
      reportTtsPlaybackError(`Browser audio playback blocked: ${err?.message || err || "autoplay rejected"}`);
      playNextTts();
    });
  } else if (next.kind === "speech" && "speechSynthesis" in window) {
    const utter = new SpeechSynthesisUtterance(next.text);
    if (next.voice) {
      const match = window.speechSynthesis.getVoices().find((v) => v.name === next.voice);
      if (match) utter.voice = match;
    }
    utter.volume = Math.min(1.0, Math.max(0, next.volume ?? 1.0));
    if (typeof next.emotionHints?.rate === "number") {
      utter.rate = Math.min(2.0, Math.max(0.5, next.emotionHints.rate));
    }
    if (typeof next.emotionHints?.pitch === "number") {
      utter.pitch = Math.min(2.0, Math.max(0.5, next.emotionHints.pitch));
    }
    utter.onend = () => playNextTts();
    utter.onerror = (ev) => {
      const code = ev?.error || "unknown";
      if (code !== "interrupted" && code !== "canceled") {
        reportTtsPlaybackError(`Web Speech synthesis error: ${code}`);
      }
      playNextTts();
    };
    window.speechSynthesis.speak(utter);
  } else {
    if (next.kind === "speech") {
      reportTtsPlaybackError("Browser Web Speech API is unavailable in this browser");
    }
    playNextTts();
  }
}

export async function loadVoicesForProvider(provider, preferredVoice = "") {
  const voiceSel = $("ttsVoice");
  if (!voiceSel) return;
  voiceSel.innerHTML = `<option value="">Loading voices...</option>`;
  voiceSel.disabled = provider === "disabled";

  if (provider === "disabled") {
    voiceSel.innerHTML = `<option value="">TTS Disabled</option>`;
    return;
  }

  try {
    const res = await fetch(`${agentUrl()}/api/tts/voices?provider=${encodeURIComponent(provider)}`);
    const data = await res.json();
    voiceSel.innerHTML = "";

    if (provider === "browser" && "speechSynthesis" in window) {
      window.speechSynthesis.getVoices().forEach((v) => {
        const opt = document.createElement("option");
        opt.value = v.name;
        opt.textContent = `${v.name} (${v.lang})`;
        voiceSel.appendChild(opt);
      });
    }

    if (voiceSel.options.length === 0) {
      (data.voices || []).forEach((v) => {
        const opt = document.createElement("option");
        opt.value = v.id;
        opt.textContent = v.description ? `${v.name} — ${v.description}` : v.name;
        voiceSel.appendChild(opt);
      });
    }

    if (preferredVoice && Array.from(voiceSel.options).some((o) => o.value === preferredVoice)) {
      voiceSel.value = preferredVoice;
    } else if (voiceSel.options.length > 0 && !voiceSel.value) {
      voiceSel.selectedIndex = 0;
    } else if (voiceSel.options.length === 0) {
      const fallback = defaultVoiceForProvider(provider);
      const opt = document.createElement("option");
      opt.value = fallback;
      opt.textContent = fallback;
      voiceSel.appendChild(opt);
      voiceSel.value = fallback;
    }
  } catch (err) {
    voiceSel.innerHTML = "";
    const opt = document.createElement("option");
    const fallback = preferredVoice || defaultVoiceForProvider(provider);
    opt.value = fallback;
    opt.textContent = fallback;
    voiceSel.appendChild(opt);
    voiceSel.value = fallback;
  }
}

export function populateSttModels(provider, preferredModel = "") {
  const sel = $("sttModel");
  if (!sel) return;
  sel.innerHTML = "";
  (STT_MODELS[provider] || STT_MODELS.openai).forEach((m) => {
    const opt = document.createElement("option");
    opt.value = m.id;
    opt.textContent = m.label;
    sel.appendChild(opt);
  });
  if (preferredModel && Array.from(sel.options).some((o) => o.value === preferredModel)) {
    sel.value = preferredModel;
  }
}

export function initTtsControls({ updateModelGoogleTierBadge } = {}) {
  if ("speechSynthesis" in window) {
    window.speechSynthesis.addEventListener("voiceschanged", () => {
      const provSel = $("ttsProvider");
      const voiceSel = $("ttsVoice");
      if (provSel && provSel.value === "browser" && voiceSel) {
        loadVoicesForProvider("browser", voiceSel.value);
      }
    });
  }

  $("ttsProvider")?.addEventListener("change", async (e) => {
    const nextProv = e.target.value;
    populateTtsModels(nextProv, $("ttsModel")?.value || "");
    updateModelGoogleTierBadge?.();
    await loadVoicesForProvider(nextProv);
    scheduleDirtyCheck();
  });

  $("fetchVoicesBtn")?.addEventListener("click", async () => {
    await loadVoicesForProvider($("ttsProvider").value, $("ttsVoice").value);
    scheduleDirtyCheck();
    showToast("Refreshed voices for " + $("ttsProvider").value);
  });

  $("sttProvider")?.addEventListener("change", (e) => {
    populateSttModels(e.target.value);
    scheduleDirtyCheck();
  });
}