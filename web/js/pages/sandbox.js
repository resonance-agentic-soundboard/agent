import { $, agentUrl, showToast } from "../state.js";
import { enqueueBrowserTts, setTtsErrorReporter, stopBrowserTts } from "../tts.js";

export function initSandboxPage(deps = {}) {
  $("page-sandbox").innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">Prompt Sandbox &amp; Full Voice Pipeline Gateway</div>
        <span class="card-sub">Test Mic STT, Wake/Sleep Gate, LLM, Web Search &amp; TTS</span>
      </div>

      <div class="grid-2">
        <div class="field">
          <label>Simulated Discord User ID</label>
          <input id="testUserId" type="text" value="100000000000000001">
        </div>
        <div class="field">
          <label>Simulated Display Name</label>
          <input id="testUserName" type="text" value="Alex">
        </div>
      </div>

      <div class="mic-bar">
        <div class="mic-controls">
          <button id="sandboxMicBtn" type="button" class="btn btn-sky">🎙️ Start Mic</button>
          <button id="sandboxMicCancelBtn" type="button" class="btn" style="display: none;">Cancel</button>
          <span id="sandboxMicStatus" class="card-sub">Idle — click Start Mic to test STT</span>
        </div>

        <div class="rms-meter-wrap" title="Amber tick marks the 580 RMS voice gate used in Discord VC">
          <span>RMS: <strong id="sandboxRmsVal" style="color: #fff;">0</strong></span>
          <div class="rms-meter-track">
            <div id="sandboxRmsFill" class="rms-meter-fill"></div>
            <div class="rms-threshold-tick"></div>
          </div>
        </div>

        <label class="check-row" title="When checked, mic speech obeys your Wake Phrases and Sleep Phrases just like Discord VC">
          <input id="sandboxVcGateToggle" type="checkbox">
          <span>Simulate VC Wake/Sleep Gate (<strong id="sandboxGateState" style="color: var(--amber);">SLEEPING</strong>)</span>
        </label>

        <label class="check-row" title="When checked, Sandbox replies also stream into Discord VC if Bot is connected (otherwise browser audio only)">
          <input id="sandboxVcRelayToggle" type="checkbox">
          <span>Relay to Discord VC</span>
        </label>
      </div>

      <div id="streamLog" class="log-box" style="height: 350px;">
        <div class="msg-line meta">Ready. Type a message or use the microphone above to test STT transcription, active character profile, web search, and TTS playback.</div>
      </div>

      <form id="testForm" style="display: flex; gap: 8px;">
        <input id="testPromptInput" type="text" placeholder="e.g. Define totalitarianism..." required>
        <button type="submit" class="btn btn-primary">Send</button>
      </form>
    </div>
  `;

  let isRecording = false;
  let mediaStream = null;
  let audioCtx = null;
  let processorNode = null;
  let sourceNode = null;
  let recordedPcmChunks = [];
  let recordStartTs = 0;
  let timerInterval = null;
  let sandboxConvoAwake = false;

  function setSandboxGateAwake(awake) {
    sandboxConvoAwake = Boolean(awake);
    const badge = $("sandboxGateState");
    badge.textContent = sandboxConvoAwake ? "AWAKE" : "SLEEPING";
    badge.style.color = sandboxConvoAwake ? "var(--brand)" : "var(--amber)";
  }

  function appendMetaLine(text, extraClass = "meta") {
    const log = $("streamLog");
    const div = document.createElement("div");
    div.className = `msg-line ${extraClass}`;
    div.textContent = text;
    log.appendChild(div);
    log.scrollTop = log.scrollHeight;
    return div;
  }

  setTtsErrorReporter((msg) => {
    appendMetaLine(`[TTS Playback Notice] ${msg}`);
  });

  function downsampleFloat32ToInt16(float32Buf, inputRate, targetRate = 16000) {
    if (inputRate === targetRate) {
      const out = new Int16Array(float32Buf.length);
      for (let i = 0; i < float32Buf.length; i++) {
        const s = Math.max(-1, Math.min(1, float32Buf[i]));
        out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
      }
      return out;
    }
    const ratio = inputRate / targetRate;
    const outLen = Math.round(float32Buf.length / ratio);
    const out = new Int16Array(outLen);
    for (let i = 0; i < outLen; i++) {
      const pos = i * ratio;
      const idx = Math.floor(pos);
      const frac = pos - idx;
      const s0 = float32Buf[idx] || 0;
      const s1 = float32Buf[idx + 1] !== undefined ? float32Buf[idx + 1] : s0;
      const interp = s0 + (s1 - s0) * frac;
      const clamped = Math.max(-1, Math.min(1, interp));
      out[i] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
    }
    return out;
  }

  function cleanupAudioGraph() {
    if (timerInterval) {
      clearInterval(timerInterval);
      timerInterval = null;
    }
    if (processorNode) {
      processorNode.disconnect();
      processorNode = null;
    }
    if (sourceNode) {
      sourceNode.disconnect();
      sourceNode = null;
    }
    if (mediaStream) {
      mediaStream.getTracks().forEach((t) => t.stop());
      mediaStream = null;
    }
    if (audioCtx) {
      audioCtx.close().catch(() => {});
      audioCtx = null;
    }
    $("sandboxRmsVal").textContent = "0";
    $("sandboxRmsFill").style.width = "0%";
  }

  function resetMicUi(statusText = "Idle — click Start Mic to test STT") {
    isRecording = false;
    const btn = $("sandboxMicBtn");
    btn.className = "btn btn-sky";
    btn.textContent = "🎙️ Start Mic";
    $("sandboxMicCancelBtn").style.display = "none";
    $("sandboxMicStatus").textContent = statusText;
  }

  async function startMicRecording() {
    stopBrowserTts();
    try {
      mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true
        }
      });
    } catch (err) {
      const hint = window.location.protocol === "file:"
        ? " (Tip: if your browser blocks mic on file:///, open http://127.0.0.1:8444 instead)"
        : "";
      showToast(`Mic access blocked: ${err.message}`);
      appendMetaLine(`[Mic Error] ${err.message}${hint}`);
      return;
    }

    audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    if (audioCtx.state === "suspended") {
      await audioCtx.resume();
    }

    recordedPcmChunks = [];
    recordStartTs = performance.now();
    isRecording = true;

    sourceNode = audioCtx.createMediaStreamSource(mediaStream);
    processorNode = audioCtx.createScriptProcessor(4096, 1, 1);

    const silentGain = audioCtx.createGain();
    silentGain.gain.value = 0;

    processorNode.onaudioprocess = (e) => {
      if (!isRecording) return;
      const channel = e.inputBuffer.getChannelData(0);

      let sumSq = 0;
      for (let i = 0; i < channel.length; i++) {
        const scaled = channel[i] * 32768;
        sumSq += scaled * scaled;
      }
      const rms = Math.round(Math.sqrt(sumSq / channel.length));
      $("sandboxRmsVal").textContent = rms;
      const pct = Math.min(100, Math.round((rms / 2500) * 100));
      const fill = $("sandboxRmsFill");
      fill.style.width = `${pct}%`;
      fill.style.backgroundColor = rms >= 580 ? "var(--brand)" : "var(--text-dim)";

      const pcm16 = downsampleFloat32ToInt16(channel, audioCtx.sampleRate, 16000);
      recordedPcmChunks.push(pcm16);
    };

    sourceNode.connect(processorNode);
    processorNode.connect(silentGain);
    silentGain.connect(audioCtx.destination);

    const btn = $("sandboxMicBtn");
    btn.className = "btn btn-mic-recording";
    btn.textContent = "⏹️ Stop & Transcribe";
    $("sandboxMicCancelBtn").style.display = "inline-block";

    timerInterval = setInterval(() => {
      const sec = ((performance.now() - recordStartTs) / 1000).toFixed(1);
      $("sandboxMicStatus").textContent = `Recording... ${sec}s`;
    }, 100);
  }

  async function stopAndTranscribeRecording() {
    if (!isRecording) return;
    isRecording = false;
    const chunks = recordedPcmChunks.slice();
    recordedPcmChunks = [];
    cleanupAudioGraph();
    resetMicUi("Transcribing audio...");

    const totalSamples = chunks.reduce((acc, c) => acc + c.length, 0);
    if (totalSamples < 4000) {
      resetMicUi("Clip too short (<0.25s) — ignored");
      return;
    }

    const merged = new Int16Array(totalSamples);
    let offset = 0;
    for (const c of chunks) {
      merged.set(c, offset);
      offset += c.length;
    }

    const userName = $("testUserName").value.trim() || "User";
    try {
      const url = `${agentUrl()}/api/stt/test?sample_rate=16000&user_name=${encodeURIComponent(userName)}`;
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: merged.buffer
      });
      const data = await res.json();
      if (!res.ok) {
        resetMicUi("STT failed");
        appendMetaLine(`[STT Error] ${data.detail || "HTTP " + res.status}`);
        return;
      }

      resetMicUi(`Last STT: ${data.latency_ms}ms (${data.provider}/${data.model})`);

      const rawText = (data.transcript || "").trim();
      if (!rawText) {
        appendMetaLine(`[STT • ${data.provider}/${data.model} • ${data.latency_ms}ms] (Empty / silence)`);
        return;
      }

      const gateEnabled = $("sandboxVcGateToggle").checked;
      const flags = [];
      if (data.matched_wake) flags.push("WAKE");
      if (data.matched_sleep) flags.push("SLEEP");
      const flagSuffix = flags.length ? ` [${flags.join(" + ")}]` : "";

      appendMetaLine(
        `[STT • ${data.provider}/${data.model} • ${data.latency_ms}ms] "${rawText}"${flagSuffix}`,
        "stt"
      );

      if (!gateEnabled) {
        const promptToSend = (data.matched_wake && data.stripped_prompt) ? data.stripped_prompt : rawText;
        await sendSandboxPrompt(promptToSend);
        return;
      }

      if (data.matched_sleep) {
        setSandboxGateAwake(false);
        stopBrowserTts();
        appendMetaLine("[VC Gate] Sleep phrase matched — conversation closed.");
        return;
      }

      if (data.matched_wake) {
        setSandboxGateAwake(true);
        if (!data.stripped_prompt) {
          const quip = data.ack_quip || "(silent wake)";
          appendMetaLine(`[VC Gate] Line opened — Wake Ack: "${quip}"`);
          if (data.ack_audio_data) {
            enqueueBrowserTts({ kind: "audio", audioData: data.ack_audio_data, volume: data.tts_volume });
          }
          return;
        }
        await sendSandboxPrompt(data.stripped_prompt);
        return;
      }

      if (sandboxConvoAwake) {
        await sendSandboxPrompt(rawText);
      } else {
        appendMetaLine("[VC Gate] Ignored (Res is sleeping — say a wake phrase first).");
      }
    } catch (err) {
      resetMicUi("STT connection error");
      appendMetaLine(`[STT Error] ${err.message}`);
    }
  }

  $("sandboxMicBtn").addEventListener("click", () => {
    if (isRecording) {
      stopAndTranscribeRecording();
    } else {
      startMicRecording();
    }
  });

  $("sandboxMicCancelBtn").addEventListener("click", () => {
    recordedPcmChunks = [];
    cleanupAudioGraph();
    resetMicUi("Recording cancelled");
  });

  async function sendSandboxPrompt(prompt) {
    const cleanPrompt = prompt.trim();
    if (!cleanPrompt) return;
    stopBrowserTts();

    const log = $("streamLog");
    const userLine = document.createElement("div");
    userLine.className = "msg-line user";
    userLine.textContent = `[${$("testUserName").value}]: ${cleanPrompt}`;
    log.appendChild(userLine);

    const botLine = document.createElement("div");
    botLine.className = "msg-line assistant";
    botLine.textContent = "[Resonance]: ";
    log.appendChild(botLine);
    log.scrollTop = log.scrollHeight;

    const resp = await fetch(`${agentUrl()}/api/chat/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        user_id: $("testUserId").value.trim() || "dev_user",
        user_name: $("testUserName").value.trim() || "User",
        prompt: cleanPrompt,
        speak_in_vc: Boolean($("sandboxVcRelayToggle")?.checked)
      })
    });

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n\n");
      buffer = lines.pop() || "";

      for (const block of lines) {
        if (!block.startsWith("data: ")) continue;
        const ev = JSON.parse(block.slice(6));
        if (ev.type === "context") {
          const meta = document.createElement("div");
          meta.className = "msg-line meta";
          meta.textContent = `Injected ${ev.injected_turns} prior user turns + ${ev.ambient_turns} ambient turns`;
          log.insertBefore(meta, botLine);
        } else if (ev.type === "text") {
          botLine.textContent += ev.text;
        } else if (ev.type === "tts_audio") {
          enqueueBrowserTts({ kind: "audio", audioData: ev.audioData, volume: ev.volume });
        } else if (ev.type === "tts_browser") {
          enqueueBrowserTts({
            kind: "speech",
            text: ev.text,
            voice: ev.voice,
            volume: ev.volume,
            emotionHints: ev.emotionHints
          });
        } else if (ev.type === "tts_warn") {
          const warnDiv = document.createElement("div");
          warnDiv.className = "msg-line meta";
          warnDiv.textContent = `[TTS Notice] ${ev.detail}`;
          log.insertBefore(warnDiv, botLine);
        } else if (ev.type === "tool_call") {
          const toolDiv = document.createElement("div");
          toolDiv.className = "msg-line meta";
          toolDiv.textContent = `Tool: ${ev.sound_id} (HTTP ${ev.result.status_code})`;
          log.insertBefore(toolDiv, botLine);
        } else if (ev.type === "error") {
          botLine.textContent += ` [ERROR: ${ev.detail}]`;
        }
        log.scrollTop = log.scrollHeight;
      }
    }
    await deps.loadAll?.();
  }

  $("testForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const prompt = $("testPromptInput").value.trim();
    if (!prompt) return;
    $("testPromptInput").value = "";
    await sendSandboxPrompt(prompt);
  });
}