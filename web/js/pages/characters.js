import {
  $,
  CONSOLE_STATE,
  agentUrl,
  bindArmedAction,
  bindChipInput,
  captureSavedBaseline,
  downloadJsonBundle,
  escapeHtml,
  formatDiscordSyncToast,
  renderPhraseChips,
  scheduleDirtyCheck,
  showToast,
  todayFileStamp,
  updateDirtyUi
} from "../state.js";
import { openAgentTransferModal } from "../transfer_modal.js";
import {
  processAvatarUpload,
  updateAvatarPreviewUi,
  updateNicknameCounter
} from "./characters_avatar.js";

let _deps = {};
let previewTimer = null;

function getSelectedProfileId() {
  return CONSOLE_STATE.selectedProfileId || CONSOLE_STATE.activeProfileId || "blunt_res";
}

function cancelPendingPersonaTimers() {
  clearTimeout(previewTimer);
  previewTimer = null;
}

function updateCharacterStatsBadge() {
  const badge = $("characterStatsBadge");
  if (!badge) return;
  const traitCount = (CONSOLE_STATE.personalityTraits || []).length;
  const nuanceCount = (CONSOLE_STATE.speechQuirks || []).length;
  const topicCount = (CONSOLE_STATE.knowledgeFocus || []).length;
  const ruleCount = (CONSOLE_STATE.positivePrompts || []).length + (CONSOLE_STATE.negativePrompts || []).length;
  const exCount = (CONSOLE_STATE.conversationExamples || []).length;
  badge.textContent = `${traitCount} traits · ${nuanceCount} nuances · ${topicCount} topics · ${ruleCount} rules · ${exCount} examples`;
}

function scheduleCompiledPreview() {
  updateCharacterStatsBadge();
  clearTimeout(previewTimer);
  previewTimer = setTimeout(() => {
    refreshCompiledPromptPreview();
  }, 200);
}

function renderPersonaChips(containerId, stateKey, extraClass = "") {
  const list = CONSOLE_STATE[stateKey] || [];
  const wrap = $(containerId);
  if (!wrap) return;
  wrap.innerHTML = "";
  list.forEach((item, idx) => {
    const span = document.createElement("span");
    span.className = `chip ${extraClass}`.trim();

    const label = document.createElement("span");
    label.textContent = String(item ?? "");

    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "×";
    btn.title = "Remove";
    btn.onclick = () => {
      list.splice(idx, 1);
      renderPersonaChips(containerId, stateKey, extraClass);
      scheduleCompiledPreview();
      updateDirtyUi();
    };

    span.appendChild(label);
    span.appendChild(btn);
    wrap.appendChild(span);
  });
}

function bindPersonaChipInput(inputId, containerId, stateKey, extraClass = "", splitComma = true) {
  const input = $(inputId);
  if (!input) return;
  input.addEventListener("keydown", (e) => {
    const isTrigger = e.key === "Enter" || (splitComma && e.key === ",");
    if (!isTrigger) return;
    e.preventDefault();
    let val = input.value.trim();
    if (splitComma) val = val.replace(/,/g, "").trim();
    const list = CONSOLE_STATE[stateKey];
    const exists = list.some((item) => item.toLowerCase() === val.toLowerCase());
    if (val && !exists) {
      list.push(val);
      renderPersonaChips(containerId, stateKey, extraClass);
      scheduleCompiledPreview();
      updateDirtyUi();
    }
    input.value = "";
  });
}

function renderConversationExamples() {
  const wrap = $("conversationExampleList");
  if (!wrap) return;
  wrap.innerHTML = "";
  const examples = CONSOLE_STATE.conversationExamples || [];
  if (!examples.length) {
    wrap.innerHTML = `<div class="persona-empty-hint">No conversation examples added. Click "+ Add Example" to provide few-shot phrasing anchors.</div>`;
    return;
  }

  examples.forEach((ex, idx) => {
    const card = document.createElement("div");
    card.className = "example-card";

    const head = document.createElement("div");
    head.className = "example-card-head";
    head.innerHTML = `<span class="card-sub">Example #${idx + 1}</span>`;

    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "btn btn-danger vector-remove-btn";
    removeBtn.textContent = "Remove";
    removeBtn.onclick = () => {
      CONSOLE_STATE.conversationExamples.splice(idx, 1);
      renderConversationExamples();
      scheduleCompiledPreview();
      updateDirtyUi();
    };
    head.appendChild(removeBtn);

    const userField = document.createElement("div");
    userField.className = "field";
    const userLabel = document.createElement("label");
    userLabel.textContent = "User Says";
    const userInput = document.createElement("input");
    userInput.type = "text";
    userInput.value = ex.user || "";
    userInput.placeholder = "e.g. Hey Res, what's the move tonight?";
    userInput.addEventListener("input", () => {
      CONSOLE_STATE.conversationExamples[idx].user = userInput.value;
      scheduleCompiledPreview();
      scheduleDirtyCheck();
    });
    userField.appendChild(userLabel);
    userField.appendChild(userInput);

    const asstField = document.createElement("div");
    asstField.className = "field";
    const asstLabel = document.createElement("label");
    asstLabel.textContent = "Assistant Replies";
    const asstInput = document.createElement("textarea");
    asstInput.value = ex.assistant || "";
    asstInput.placeholder = "e.g. Same as every night — you pretend you're starting early and queue at midnight.";
    asstInput.addEventListener("input", () => {
      CONSOLE_STATE.conversationExamples[idx].assistant = asstInput.value;
      scheduleCompiledPreview();
      scheduleDirtyCheck();
    });
    asstField.appendChild(asstLabel);
    asstField.appendChild(asstInput);

    card.appendChild(head);
    card.appendChild(userField);
    card.appendChild(asstField);
    wrap.appendChild(card);
  });
}

export function renderCharacterModelReference(selectedMpId) {
  const sel = $("characterModelProfileSelect");
  const summary = $("characterModelSummary");
  if (!sel) return;

  const mps = CONSOLE_STATE.modelProfiles || {};
  const targetId = selectedMpId && mps[selectedMpId]
    ? selectedMpId
    : (CONSOLE_STATE.activeModelProfileId || Object.keys(mps)[0] || "");

  sel.innerHTML = "";
  Object.values(mps).forEach((mp) => {
    const opt = document.createElement("option");
    opt.value = mp.id;
    opt.textContent = `${mp.name} [${mp.id}]`;
    sel.appendChild(opt);
  });
  if (targetId && mps[targetId]) {
    sel.value = targetId;
  }

  const activeMp = mps[sel.value];
  if (summary) {
    if (activeMp) {
      const sttModel = activeMp.stt_provider === "local" ? activeMp.whisper_model : activeMp.stt_model;
      summary.innerHTML = `
        <span>
          <strong>${escapeHtml(activeMp.id)}</strong> ·
          Chat: <strong>${escapeHtml(activeMp.llm_provider)}/${escapeHtml(activeMp.llm_model)}</strong> ·
          Voice: <strong>${escapeHtml(activeMp.tts_provider)}/${escapeHtml(activeMp.tts_voice)}</strong> ·
          STT: <strong>${escapeHtml(activeMp.stt_provider)}/${escapeHtml(sttModel)}</strong>
        </span>
      `;
    } else {
      summary.innerHTML = `<span>No model profile selected</span>`;
    }
  }
}

export function renderPersonaBuilder() {
  renderPersonaChips("traitChips", "personalityTraits", "trait-chip");
  renderPersonaChips("quirkChips", "speechQuirks", "nuance-chip");
  renderPersonaChips("topicChips", "knowledgeFocus", "topic-chip");
  renderPersonaChips("posPromptChips", "positivePrompts", "pos-chip");
  renderPersonaChips("negPromptChips", "negativePrompts", "neg-chip");
  renderPhraseChips("wakeChips", "wakePhrases");
  renderPhraseChips("sleepChips", "sleepPhrases", "sleep-chip");
  renderPhraseChips("ackChips", "wakeAcks");
  renderConversationExamples();
  updateCharacterStatsBadge();
  scheduleCompiledPreview();
}

export function renderProfileSelect(profilesMap, activeId, builtinIds, selectedId = null) {
  CONSOLE_STATE.profiles = profilesMap || {};
  CONSOLE_STATE.activeProfileId = activeId || CONSOLE_STATE.activeProfileId || "blunt_res";
  const resolvedSelected = (selectedId && CONSOLE_STATE.profiles[selectedId])
    ? selectedId
    : (CONSOLE_STATE.profiles[CONSOLE_STATE.activeProfileId]
      ? CONSOLE_STATE.activeProfileId
      : Object.keys(CONSOLE_STATE.profiles)[0] || "blunt_res");
  CONSOLE_STATE.selectedProfileId = resolvedSelected;

  if (Array.isArray(builtinIds)) {
    CONSOLE_STATE.builtinProfileIds = builtinIds;
  }
  const sel = $("profileSelect");
  if (!sel) return;
  sel.innerHTML = "";
  Object.values(CONSOLE_STATE.profiles).forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    const mpName = CONSOLE_STATE.modelProfiles?.[p.model_profile_id]?.name || p.model_profile_id || "default";
    const isActive = p.id === CONSOLE_STATE.activeProfileId;
    opt.textContent = isActive
      ? `★ ${p.name} — Active (model: ${mpName})`
      : `${p.name} (model: ${mpName})`;
    sel.appendChild(opt);
  });
  if (CONSOLE_STATE.profiles[CONSOLE_STATE.selectedProfileId]) {
    sel.value = CONSOLE_STATE.selectedProfileId;
  }
  const resetBtn = $("resetProfileDefaultBtn");
  if (resetBtn) {
    const isBuiltin = (CONSOLE_STATE.builtinProfileIds || []).includes(CONSOLE_STATE.selectedProfileId);
    resetBtn.style.display = isBuiltin ? "inline-flex" : "none";
  }
}

export function applyCharacterToUi(cfg, explicitCharId = null) {
  if (!cfg || typeof cfg !== "object") return;

  if (cfg.profiles) {
    CONSOLE_STATE.profiles = cfg.profiles;
  }
  const activeId = cfg.active_profile_id || CONSOLE_STATE.activeProfileId || "blunt_res";
  const targetId = (explicitCharId && CONSOLE_STATE.profiles?.[explicitCharId])
    ? explicitCharId
    : activeId;

  CONSOLE_STATE.pendingAvatarDataUri = null;
  CONSOLE_STATE.pendingAvatarCleared = false;

  renderProfileSelect(CONSOLE_STATE.profiles, activeId, cfg.builtin_profile_ids, targetId);

  const charObj = CONSOLE_STATE.profiles?.[targetId] || cfg;
  const assignedMpId = charObj.model_profile_id || cfg.model_profile_id || cfg.active_model_profile_id;
  renderCharacterModelReference(assignedMpId);

  if ($("discordNickname")) {
    $("discordNickname").value = charObj.discord_nickname ?? cfg.discord_nickname ?? "";
    updateNicknameCounter();
  }
  if ($("discordAvatarUrl")) {
    $("discordAvatarUrl").value = charObj.discord_avatar_url ?? cfg.discord_avatar_url ?? "";
  }
  updateAvatarPreviewUi(getSelectedProfileId);

  $("systemPrompt").value = charObj.system_prompt ?? cfg.system_prompt ?? "";
  $("anchorDescription").value = charObj.anchor_description ?? cfg.anchor_description ?? "";

  CONSOLE_STATE.personalityTraits = [...(charObj.personality_traits ?? cfg.personality_traits ?? [])];
  CONSOLE_STATE.speechQuirks = [...(charObj.speech_quirks ?? cfg.speech_quirks ?? [])];
  CONSOLE_STATE.knowledgeFocus = [...(charObj.knowledge_focus ?? cfg.knowledge_focus ?? [])];
  CONSOLE_STATE.positivePrompts = [...(charObj.positive_prompts ?? cfg.positive_prompts ?? [])];
  CONSOLE_STATE.negativePrompts = [...(charObj.negative_prompts ?? cfg.negative_prompts ?? [])];
  CONSOLE_STATE.conversationExamples = (charObj.conversation_examples ?? cfg.conversation_examples ?? []).map((ex) => ({
    user: ex.user || "",
    assistant: ex.assistant || ""
  }));
  CONSOLE_STATE.wakePhrases = [...(charObj.wake_phrases ?? cfg.wake_phrases ?? [])];
  CONSOLE_STATE.sleepPhrases = [...(charObj.sleep_phrases ?? cfg.sleep_phrases ?? [])];
  CONSOLE_STATE.wakeAcks = [...(charObj.wake_acknowledgments ?? cfg.wake_acknowledgments ?? [])];

  renderPersonaBuilder();
}

export async function refreshCompiledPromptPreview() {
  const out = $("compiledPromptOutput");
  const stats = $("compiledPromptStats");
  const summaryStats = $("compiledPromptSummaryStats");
  if (!out) return;
  try {
    const payload = {
      system_prompt: $("systemPrompt").value,
      anchor_description: $("anchorDescription").value,
      personality_traits: CONSOLE_STATE.personalityTraits,
      speech_quirks: CONSOLE_STATE.speechQuirks,
      knowledge_focus: CONSOLE_STATE.knowledgeFocus,
      positive_prompts: CONSOLE_STATE.positivePrompts,
      negative_prompts: CONSOLE_STATE.negativePrompts,
      conversation_examples: CONSOLE_STATE.conversationExamples.filter(
        (ex) => (ex.user || "").trim() && (ex.assistant || "").trim()
      ),
      include_runtime_notes: true
    };
    const res = await fetch(`${agentUrl()}/api/prompt/preview`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    out.textContent = data.compiled_prompt || "(Empty prompt)";
    const statLine = `${data.char_count} chars (~${data.approx_tokens} tokens)`;
    if (stats) stats.textContent = statLine;
    if (summaryStats) summaryStats.textContent = statLine;
  } catch (err) {
    out.textContent = `Could not preview compiled prompt: ${err.message}`;
  }
}

export function initCharactersPage(deps = {}) {
  _deps = deps;
  $("page-characters").innerHTML = `
    <div class="card">
      <div class="card-header">
        <div class="card-title">Character Profiles &amp; Persona</div>
        <span id="characterStatsBadge" class="card-sub">Identity, Anchors, Phrases &amp; Model Reference</span>
      </div>

      <div class="profile-bar">
        <div class="profile-bar-top">
          <label style="color: var(--brand);">Character Profile</label>
          <span class="card-sub">Personalises prompt, anchors, phrases &amp; few-shot examples</span>
        </div>
        <div class="profile-bar-controls">
          <select id="profileSelect" style="flex: 1; min-width: 200px;"></select>
          <button id="saveProfileBtn" type="button" class="btn">Save Character</button>
          <button id="toggleNewProfileBtn" type="button" class="btn btn-primary">+ Save As New</button>
          <button id="exportCharactersBtn" type="button" class="btn" title="Export selected or all characters as JSON">Export</button>
          <button id="importCharactersBtn" type="button" class="btn" title="Import characters from JSON">Import</button>
          <input id="importCharactersFileInput" type="file" accept=".json,application/json" style="display: none;">
          <button id="resetProfileDefaultBtn" type="button" class="btn btn-warn" style="display: none;" title="Restore this built-in character's default prompt, anchor, descriptors, phrases, and examples">Reset Default</button>
          <button id="deleteProfileBtn" type="button" class="btn btn-danger">Delete</button>
        </div>
        <div id="characterPreviewNotice" class="preview-banner" style="display: none;">
          <span id="characterPreviewText">Previewing character — click Apply &amp; Save to activate &amp; sync Discord</span>
          <button id="revertCharacterPreviewBtn" type="button" class="btn" style="padding: 4px 9px; font-size: 11px;">Back to Active</button>
        </div>
        <div id="newProfileRow" class="profile-bar-controls" style="display: none;">
          <input id="newProfileNameInput" type="text" placeholder="Character name (e.g. Blunt Aussie Res or Žižek)...">
          <button id="confirmNewProfileBtn" type="button" class="btn btn-primary">Create</button>
          <button id="cancelNewProfileBtn" type="button" class="btn">Cancel</button>
        </div>
      </div>

      <!-- Discord Identity (Nickname, Bot Avatar & Transcript Webhook) -->
      <div class="persona-section">
        <div class="persona-section-head">
          <div class="persona-section-title">Discord Identity</div>
          <span class="card-sub">Updates server nickname, bot avatar &amp; VC transcript webhook on Save (reminders stay neutral)</span>
        </div>
        <div class="discord-identity-grid">
          <div class="avatar-preview-wrap">
            <div id="discordAvatarPreviewCircle" class="avatar-circle">
              <img id="discordAvatarPreviewImg" alt="Character Discord avatar preview" referrerpolicy="no-referrer" style="display: none;">
              <span id="discordAvatarFallback" class="avatar-fallback">RE</span>
            </div>
            <span id="discordAvatarSourceLabel" class="avatar-source-tag">Bot Default</span>
          </div>
          <div class="discord-identity-fields">
            <div class="field">
              <div class="label-row">
                <label for="discordNickname">Discord Nickname <span class="card-sub" style="font-weight: 400; text-transform: none;">(Blank resets to bot default username)</span></label>
                <span id="discordNicknameCounter" class="char-counter">0 / 32</span>
              </div>
              <input id="discordNickname" type="text" maxlength="32" placeholder="e.g. Res or Slavoj Žižek (max 32 chars)">
            </div>
            <div class="field">
              <label for="discordAvatarUrl">Discord Avatar <span class="card-sub" style="font-weight: 400; text-transform: none;">(Upload PNG / JPG / WebP / GIF or paste an https:// image URL)</span></label>
              <div class="avatar-input-row">
                <input id="discordAvatarUrl" type="url" placeholder="https://example.com/avatar.png">
                <input id="discordAvatarFileInput" type="file" accept="image/png,image/jpeg,image/webp,image/gif" style="display: none;">
                <button id="uploadAvatarBtn" type="button" class="btn">Upload Image</button>
                <button id="clearAvatarBtn" type="button" class="btn btn-danger">Clear</button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Model Profile Reference -->
      <div class="persona-section">
        <div class="persona-section-head">
          <div class="persona-section-title">Model Profile Reference</div>
          <div class="persona-section-actions">
            <span class="card-sub">Links this character to a reusable Completion / Speech / Transcription arrangement</span>
            <button id="jumpToModelProfileBtn" type="button" class="btn btn-sky" title="Open selected Model Profile in the Model Profiles tab">Edit Model Profile →</button>
          </div>
        </div>
        <div class="grid-2">
          <div class="field">
            <label>Assigned Model Profile (ID)</label>
            <select id="characterModelProfileSelect"></select>
          </div>
          <div class="field">
            <label>Resolved Capabilities</label>
            <div id="characterModelSummary" class="tts-emo-strip" style="min-height: 36px; display: flex; align-items: center;">
              <span>Loading model profile...</span>
            </div>
          </div>
        </div>
      </div>

      <div class="field">
        <label>Core System Persona Prompt <span class="card-sub" style="font-weight: 400; text-transform: none;">(Brief 2–3 line identity anchor — derive detailed behavior from pills below)</span></label>
        <textarea id="systemPrompt" rows="3" style="min-height: 68px;" placeholder="Define the core character identity, voice cadence, and framing..."></textarea>
      </div>

      <div class="field">
        <label>Character Anchor Description <span class="card-sub" style="font-weight: 400; text-transform: none;">(2–3 lines of character flavour, backstory, or situational framing)</span></label>
        <textarea id="anchorDescription" rows="3" style="min-height: 68px;" placeholder="e.g. A reluctant digital presence idling in a late-night Discord voice channel. Treats every trivial question as a mild waste of electricity."></textarea>
      </div>

      <div class="persona-builder">
        <!-- Character Wake / Sleep / Acknowledgment Phrases -->
        <div class="persona-section">
          <div class="persona-section-head">
            <div class="persona-section-title">Character Voice Triggers &amp; Acknowledgments</div>
            <span class="card-sub">Press Enter or comma to add — scoped to this character</span>
          </div>
          <div class="grid-2">
            <div class="field">
              <label>Wake Phrases (Starts open chat)</label>
              <div id="wakeChipBox" class="chip-box">
                <div id="wakeChips" class="chip-list"></div>
                <input id="wakeInput" class="chip-input" placeholder="e.g. hey res">
              </div>
            </div>
            <div class="field">
              <label>Sleep Phrases (Ends open chat)</label>
              <div id="sleepChipBox" class="chip-box">
                <div id="sleepChips" class="chip-list"></div>
                <input id="sleepInput" class="chip-input" placeholder="e.g. shut up">
              </div>
            </div>
          </div>
          <div class="field">
            <label>Wake Acknowledgments (Spoken when line opens on wake phrase)</label>
            <div id="ackChipBox" class="chip-box">
              <div id="ackChips" class="chip-list"></div>
              <input id="ackInput" class="chip-input" placeholder="e.g. What., Speak.">
            </div>
          </div>
        </div>

        <!-- Short Descriptors (Pill Tags) -->
        <div class="persona-section">
          <div class="persona-section-head">
            <div class="persona-section-title">Structured Descriptors</div>
            <span class="card-sub">Press Enter or comma to add — compiled into bulleted system sections</span>
          </div>
          <div class="grid-3">
            <div class="field">
              <label>Personality Traits</label>
              <div class="chip-box">
                <div id="traitChips" class="chip-list"></div>
                <input id="traitInput" class="chip-input" placeholder="e.g. blunt, dry wit">
              </div>
            </div>
            <div class="field">
              <label>Speech &amp; Delivery Nuances</label>
              <div class="chip-box">
                <div id="quirkChips" class="chip-list"></div>
                <input id="quirkInput" class="chip-input" placeholder="e.g. deadpan, clipped phrasing">
              </div>
            </div>
            <div class="field">
              <label>Topical Leanings</label>
              <div class="chip-box">
                <div id="topicChips" class="chip-list"></div>
                <input id="topicInput" class="chip-input" placeholder="e.g. gaming, tech banter">
              </div>
            </div>
          </div>
        </div>

        <!-- Positive & Negative Directives -->
        <div class="persona-section">
          <div class="persona-section-head">
            <div class="persona-section-title">Positive &amp; Negative Directives</div>
            <span class="card-sub">Press Enter to add full behavioral rules</span>
          </div>
          <div class="grid-2">
            <div class="field">
              <label style="color: var(--brand);">Positive Directives (Always)</label>
              <div class="chip-box">
                <div id="posPromptChips" class="chip-list"></div>
                <input id="posPromptInput" class="chip-input" placeholder="e.g. Keep spoken replies to 1-2 sentences (Enter)">
              </div>
            </div>
            <div class="field">
              <label style="color: #fca5a5;">Negative Directives (Never)</label>
              <div class="chip-box">
                <div id="negPromptChips" class="chip-list"></div>
                <input id="negPromptInput" class="chip-input" placeholder="e.g. Never use markdown or emojis (Enter)">
              </div>
            </div>
          </div>
        </div>

        <!-- Few-Shot Conversation Examples -->
        <div class="persona-section">
          <div class="persona-section-head">
            <div class="persona-section-title">Conversation Examples (Few-Shot)</div>
            <div class="persona-section-actions">
              <span class="card-sub">Anchor phrasing and tone with sample exchanges</span>
              <button id="addExampleBtn" type="button" class="btn">+ Add Example</button>
            </div>
          </div>
          <div id="conversationExampleList" class="example-list"></div>
        </div>

        <!-- Collapsible Live Compiled System Prompt Preview -->
        <details id="compiledPromptDetails" class="compiled-prompt-details">
          <summary>
            <span style="display: inline-flex; align-items: center; gap: 8px;">
              <span class="compiled-chevron">&#9654;</span>
              <span>Live Compiled System Prompt Preview</span>
            </span>
            <span id="compiledPromptSummaryStats" class="card-sub">Collapsed — click to inspect stitched backend prompt</span>
          </summary>
          <div class="compiled-preview-body">
            <div class="compiled-preview-meta">
              <span id="compiledPromptStats">0 chars (~0 tokens)</span>
              <div style="display: flex; gap: 6px;">
                <button id="refreshCompiledPromptBtn" type="button" class="btn">Refresh</button>
                <button id="copyCompiledPromptBtn" type="button" class="btn btn-sky">Copy</button>
              </div>
            </div>
            <pre id="compiledPromptOutput" class="compiled-preview-pre">Open this preview to inspect the backend-compiled system prompt.</pre>
          </div>
        </details>
      </div>
    </div>
  `;

  function buildProfilePayload(profileId, profileName, { copyAvatarFrom = null } = {}) {
    const urlVal = CONSOLE_STATE.pendingAvatarDataUri
      ? ""
      : ($("discordAvatarUrl")?.value || "").trim();
    const payload = {
      profile_id: profileId,
      name: profileName,
      model_profile_id: $("characterModelProfileSelect").value || CONSOLE_STATE.activeModelProfileId,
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
      discord_nickname: ($("discordNickname")?.value || "").trim().slice(0, 32),
      discord_avatar_url: CONSOLE_STATE.pendingAvatarCleared ? "" : urlVal,
      clear_avatar: Boolean(CONSOLE_STATE.pendingAvatarCleared)
    };
    if (CONSOLE_STATE.pendingAvatarDataUri) {
      payload.avatar_data = CONSOLE_STATE.pendingAvatarDataUri;
    }
    if (copyAvatarFrom) {
      payload.copy_avatar_from = copyAvatarFrom;
    }
    return payload;
  }

  async function syncPostCharacterSave(cfg, displayPid, prevMpId) {
    CONSOLE_STATE.pendingAvatarDataUri = null;
    CONSOLE_STATE.pendingAvatarCleared = false;
    CONSOLE_STATE.avatarCacheBust = Date.now();
    if (!cfg) return;

    applyCharacterToUi(cfg, displayPid || cfg.active_profile_id);

    const isViewingActive = (displayPid || cfg.active_profile_id) === cfg.active_profile_id;
    const mpChanged = cfg.active_model_profile_id && cfg.active_model_profile_id !== prevMpId;

    if (mpChanged && _deps.applyModelFieldsFromConfig) {
      await _deps.applyModelFieldsFromConfig(cfg);
      if (isViewingActive) {
        captureSavedBaseline(["character", "model"]);
      } else {
        captureSavedBaseline(["model"]);
      }
    } else {
      if (cfg.model_profiles) {
        CONSOLE_STATE.modelProfiles = cfg.model_profiles;
        _deps.renderModelProfileSelect?.(
          cfg.model_profiles,
          CONSOLE_STATE.activeModelProfileId,
          cfg.builtin_model_profile_ids
        );
      }
      if (isViewingActive) {
        captureSavedBaseline(["character"]);
      }
    }
    updateDirtyUi();
  }

  async function createNewProfileFromInput() {
    const name = $("newProfileNameInput").value.trim();
    if (!name) {
      showToast("Enter a character name first");
      return;
    }
    cancelPendingPersonaTimers();
    const prevMpId = CONSOLE_STATE.activeModelProfileId;
    const sourcePid = getSelectedProfileId();
    const sourceProf = CONSOLE_STATE.profiles?.[sourcePid];
    const shouldCopyAvatar = Boolean(
      sourceProf?.discord_avatar_file &&
      !CONSOLE_STATE.pendingAvatarCleared &&
      !CONSOLE_STATE.pendingAvatarDataUri &&
      !($("discordAvatarUrl")?.value || "").trim()
    );
    try {
      const res = await fetch(`${agentUrl()}/api/profiles`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(
          buildProfilePayload(null, name, { copyAvatarFrom: shouldCopyAvatar ? sourcePid : null })
        )
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Error HTTP ${res.status}`);
        return;
      }
      const data = await res.json();
      $("newProfileNameInput").value = "";
      $("newProfileRow").style.display = "none";
      await syncPostCharacterSave(data.config, data.config?.active_profile_id, prevMpId);
      showToast(formatDiscordSyncToast(`Created character "${name}"`, data.discord_sync), 3400);
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  }

  bindPersonaChipInput("traitInput", "traitChips", "personalityTraits", "trait-chip", true);
  bindPersonaChipInput("quirkInput", "quirkChips", "speechQuirks", "nuance-chip", true);
  bindPersonaChipInput("topicInput", "topicChips", "knowledgeFocus", "topic-chip", true);
  bindPersonaChipInput("posPromptInput", "posPromptChips", "positivePrompts", "pos-chip", false);
  bindPersonaChipInput("negPromptInput", "negPromptChips", "negativePrompts", "neg-chip", false);
  bindChipInput("wakeInput", "wakeChips", "wakePhrases");
  bindChipInput("sleepInput", "sleepChips", "sleepPhrases", "sleep-chip");
  bindChipInput("ackInput", "ackChips", "wakeAcks", "", false);

  $("systemPrompt").addEventListener("input", () => {
    scheduleCompiledPreview();
    scheduleDirtyCheck();
  });
  $("anchorDescription").addEventListener("input", () => {
    scheduleCompiledPreview();
    scheduleDirtyCheck();
  });

  $("discordNickname").addEventListener("input", () => {
    updateNicknameCounter();
    updateAvatarPreviewUi(getSelectedProfileId);
    scheduleDirtyCheck();
  });

  $("discordAvatarUrl").addEventListener("input", () => {
    const val = $("discordAvatarUrl").value.trim();
    if (val) {
      CONSOLE_STATE.pendingAvatarDataUri = null;
      CONSOLE_STATE.pendingAvatarCleared = false;
    }
    updateAvatarPreviewUi(getSelectedProfileId);
    scheduleDirtyCheck();
  });

  $("uploadAvatarBtn").addEventListener("click", () => {
    const fileInput = $("discordAvatarFileInput");
    if (fileInput) {
      fileInput.value = "";
      fileInput.click();
    }
  });

  $("discordAvatarFileInput").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (file) {
      await processAvatarUpload(file, getSelectedProfileId);
    }
  });

  $("clearAvatarBtn").addEventListener("click", () => {
    CONSOLE_STATE.pendingAvatarDataUri = null;
    CONSOLE_STATE.pendingAvatarCleared = true;
    if ($("discordAvatarUrl")) {
      $("discordAvatarUrl").value = "";
    }
    updateAvatarPreviewUi(getSelectedProfileId);
    updateDirtyUi();
  });

  $("characterModelProfileSelect").addEventListener("change", (e) => {
    renderCharacterModelReference(e.target.value);
    updateDirtyUi();
  });

  $("jumpToModelProfileBtn").addEventListener("click", async () => {
    const targetMpId = $("characterModelProfileSelect").value;
    if (targetMpId && targetMpId !== CONSOLE_STATE.activeModelProfileId) {
      try {
        const res = await fetch(`${agentUrl()}/api/model-profiles/${encodeURIComponent(targetMpId)}/activate`, {
          method: "POST"
        });
        if (res.ok) {
          const data = await res.json();
          if (data.config && _deps.applyModelFieldsFromConfig) {
            await _deps.applyModelFieldsFromConfig(data.config);
            captureSavedBaseline(["model"]);
            updateDirtyUi();
          }
        }
      } catch (err) {
        showToast(`Could not load model profile: ${err.message}`);
      }
    }
    _deps.switchTab?.("models");
  });

  $("addExampleBtn").addEventListener("click", () => {
    CONSOLE_STATE.conversationExamples.push({ user: "", assistant: "" });
    renderConversationExamples();
    updateCharacterStatsBadge();
    updateDirtyUi();
  });

  $("compiledPromptDetails").addEventListener("toggle", (e) => {
    if (e.target.open) {
      refreshCompiledPromptPreview();
    }
  });
  $("refreshCompiledPromptBtn").addEventListener("click", () => refreshCompiledPromptPreview());
  $("copyCompiledPromptBtn").addEventListener("click", async () => {
    const text = $("compiledPromptOutput").textContent || "";
    try {
      await navigator.clipboard.writeText(text);
      showToast("Copied compiled prompt to clipboard");
    } catch (err) {
      showToast("Clipboard copy unavailable in this browser context");
    }
  });

  $("profileSelect").addEventListener("change", (e) => {
    cancelPendingPersonaTimers();
    const pid = e.target.value;
    if (CONSOLE_STATE.profiles?.[pid]) {
      applyCharacterToUi(
        { profiles: CONSOLE_STATE.profiles, active_profile_id: CONSOLE_STATE.activeProfileId },
        pid
      );
    }
    updateDirtyUi();
  });

  $("revertCharacterPreviewBtn").addEventListener("click", () => {
    cancelPendingPersonaTimers();
    applyCharacterToUi(
      { profiles: CONSOLE_STATE.profiles, active_profile_id: CONSOLE_STATE.activeProfileId },
      CONSOLE_STATE.activeProfileId
    );
    updateDirtyUi();
  });

  $("saveProfileBtn").addEventListener("click", async () => {
    cancelPendingPersonaTimers();
    const targetPid = getSelectedProfileId();
    const current = CONSOLE_STATE.profiles[targetPid];
    const name = current ? current.name : "Custom Res";
    const wasSwitching = targetPid !== CONSOLE_STATE.activeProfileId;
    const prevMpId = CONSOLE_STATE.activeModelProfileId;
    try {
      const res = await fetch(`${agentUrl()}/api/profiles`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(buildProfilePayload(current ? current.id : null, name))
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        showToast(err.detail || `Could not save character (HTTP ${res.status})`);
        return;
      }
      const data = await res.json();
      await syncPostCharacterSave(data.config, data.config?.active_profile_id, prevMpId);
      const baseMsg = wasSwitching ? `Activated & saved "${name}"` : `Updated character "${name}"`;
      showToast(formatDiscordSyncToast(baseMsg, data.discord_sync), 3400);
    } catch (err) {
      showToast(`Agent unreachable: ${err.message}`);
    }
  });

  bindArmedAction($("resetProfileDefaultBtn"), {
    armedText: "Confirm Reset?",
    defaultText: "Reset Default",
    timeoutMs: 3500,
    canArm: () => (CONSOLE_STATE.builtinProfileIds || []).includes(getSelectedProfileId()),
    onConfirm: async () => {
      cancelPendingPersonaTimers();
      const pid = getSelectedProfileId();
      const prevMpId = CONSOLE_STATE.activeModelProfileId;
      try {
        const res = await fetch(`${agentUrl()}/api/profiles/${encodeURIComponent(pid)}/reset`, { method: "POST" });
        if (res.ok) {
          const data = await res.json();
          await syncPostCharacterSave(data.config, pid, prevMpId);
          const cname = CONSOLE_STATE.profiles[pid]?.name || pid;
          showToast(formatDiscordSyncToast(`Restored defaults for "${cname}"`, data.discord_sync), 3400);
        } else {
          const err = await res.json().catch(() => ({}));
          showToast(err.detail || "Could not reset character");
        }
      } catch (err) {
        showToast(`Agent unreachable: ${err.message}`);
      }
    }
  });

  $("toggleNewProfileBtn").addEventListener("click", () => {
    const row = $("newProfileRow");
    const isHidden = row.style.display === "none";
    row.style.display = isHidden ? "flex" : "none";
    if (isHidden) {
      $("newProfileNameInput").value = "";
      $("newProfileNameInput").focus();
    }
  });

  $("cancelNewProfileBtn").addEventListener("click", () => {
    $("newProfileNameInput").value = "";
    $("newProfileRow").style.display = "none";
  });

  $("confirmNewProfileBtn").addEventListener("click", createNewProfileFromInput);
  $("newProfileNameInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      createNewProfileFromInput();
    }
  });

  bindArmedAction($("deleteProfileBtn"), {
    armedText: "Confirm?",
    defaultText: "Delete",
    timeoutMs: 3000,
    canArm: () => Boolean(CONSOLE_STATE.profiles[getSelectedProfileId()]),
    onConfirm: async () => {
      const targetPid = getSelectedProfileId();
      const current = CONSOLE_STATE.profiles[targetPid];
      if (!current) return;
      const prevMpId = CONSOLE_STATE.activeModelProfileId;
      try {
        const res = await fetch(`${agentUrl()}/api/profiles/${encodeURIComponent(current.id)}`, { method: "DELETE" });
        if (res.ok) {
          const data = await res.json();
          await syncPostCharacterSave(data.config, data.config?.active_profile_id, prevMpId);
          showToast(formatDiscordSyncToast(`Deleted "${current.name}"`, data.discord_sync), 3400);
        } else {
          const err = await res.json().catch(() => ({}));
          showToast(err.detail || "Cannot delete character");
        }
      } catch (err) {
        showToast(`Agent unreachable: ${err.message}`);
      }
    }
  });

  $("exportCharactersBtn").addEventListener("click", () => {
    const selectedPid = getSelectedProfileId();
    const selectedProf = CONSOLE_STATE.profiles?.[selectedPid];
    const allCount = Object.keys(CONSOLE_STATE.profiles || {}).length;
    const selectedLabel = selectedProf ? `${selectedProf.name} (${selectedProf.id})` : selectedPid;

    openAgentTransferModal({
      title: "Export Character Profiles",
      description: "Exports character prompts, structured persona pills, voice wake/sleep triggers, Discord identity, and inline Base64 avatar images.",
      confirmText: "Download JSON",
      defaultChoice: "all",
      choices: [
        {
          value: "all",
          label: `All Characters (${allCount})`,
          sub: "Bundle every character profile in this Agent console."
        },
        {
          value: "selected",
          label: `Selected Character Only ("${selectedProf?.name || selectedPid}")`,
          sub: `Exports only "${selectedLabel}".`
        }
      ],
      getSummary: (state) => {
        const count = state.choice === "selected" ? 1 : allCount;
        const scopeText = state.choice === "selected" ? `Single character (${selectedLabel})` : `All ${allCount} characters`;
        return [
          "Format: resonance.agent.characters (v1)",
          `Scope: ${scopeText}`,
          `Items: ${count} profile(s) with inline uploaded avatar data`
        ];
      },
      onConfirm: async (state) => {
        try {
          const qs = state.choice === "selected" && selectedPid
            ? `?profile_id=${encodeURIComponent(selectedPid)}`
            : "";
          const res = await fetch(`${agentUrl()}/api/export/characters${qs}`);
          if (!res.ok) {
            const err = await res.json().catch(() => ({}));
            showToast(err.detail || `Export failed (HTTP ${res.status})`);
            return false;
          }
          const bundle = await res.json();
          const slug = state.choice === "selected" ? (selectedPid || "character") : "all";
          downloadJsonBundle(`resonance-characters-${slug}-${todayFileStamp()}.json`, bundle);
          const count = Array.isArray(bundle.characters) ? bundle.characters.length : 0;
          showToast(`Exported ${count} character profile(s)`);
          return true;
        } catch (err) {
          showToast(`Agent unreachable: ${err.message}`);
          return false;
        }
      }
    });
  });

  $("importCharactersBtn").addEventListener("click", () => {
    const input = $("importCharactersFileInput");
    if (!input) return;
    input.value = "";
    input.click();
  });

  $("importCharactersFileInput").addEventListener("change", async (e) => {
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

    if (!payload || payload.format !== "resonance.agent.characters" || !Array.isArray(payload.characters) || payload.characters.length === 0) {
      showToast("File is not a valid Resonance Character export (expected resonance.agent.characters)", 4000);
      return;
    }

    const existingProfiles = CONSOLE_STATE.profiles || {};
    const existingModels = CONSOLE_STATE.modelProfiles || {};
    const collisions = payload.characters.filter((c) => {
      const id = String(c?.id || "").trim();
      return id && Object.prototype.hasOwnProperty.call(existingProfiles, id);
    });
    const missingModels = payload.characters.filter((c) => {
      const mpId = String(c?.model_profile_id || "").trim();
      return mpId && !Object.prototype.hasOwnProperty.call(existingModels, mpId);
    });
    const withAvatars = payload.characters.filter((c) => Boolean(c?.avatar_data || c?.discord_avatar_url)).length;

    const previewWarnings = [];
    if (collisions.length > 0) {
      previewWarnings.push(`${collisions.length} character ID(s) already exist (${collisions.map((c) => c.id).slice(0, 4).join(", ")}).`);
    }
    if (missingModels.length > 0) {
      previewWarnings.push(`${missingModels.length} character(s) reference missing model profile ID(s); they will fall back to "${CONSOLE_STATE.activeModelProfileId}".`);
    }

    openAgentTransferModal({
      title: "Import Character Profiles",
      description: `Import ${payload.characters.length} character(s) from "${file.name}".`,
      confirmText: "Import Characters",
      defaultChoice: "overwrite",
      choices: [
        {
          value: "overwrite",
          label: "Overwrite matching IDs",
          sub: "Update existing characters with matching IDs and add new ones."
        },
        {
          value: "skip",
          label: "Skip matching IDs",
          sub: "Keep existing characters untouched; only import new IDs."
        },
        {
          value: "duplicate",
          label: "Import duplicates as new copies",
          sub: "Assign fresh IDs so colliding characters are imported alongside originals."
        }
      ],
      getSummary: (state) => [
        `Exported: ${payload.exported_at || "Unknown timestamp"}`,
        `Characters in bundle: ${payload.characters.length} (${withAvatars} with avatar)`,
        `ID collisions: ${collisions.length} · Conflict mode: ${state.choice}`
      ],
      warnings: previewWarnings,
      onConfirm: async (state) => {
        try {
          const res = await fetch(`${agentUrl()}/api/import/characters`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              format: payload.format,
              schema_version: payload.schema_version || 1,
              characters: payload.characters,
              conflict_mode: state.choice || "overwrite",
              active_profile_id: payload.active_profile_id || null
            })
          });
          const data = await res.json().catch(() => ({}));
          if (!res.ok) {
            showToast(data.detail || `Import failed (HTTP ${res.status})`, 4000);
            return false;
          }
          await _deps.loadAll?.();
          const summaryMsg = `Characters imported: ${data.imported || 0} new, ${data.updated || 0} updated, ${data.skipped || 0} skipped`;
          const withWarn = Array.isArray(data.warnings) && data.warnings.length > 0
            ? `${summaryMsg} (${data.warnings.length} fallback warning)`
            : summaryMsg;
          showToast(data.active_changed ? formatDiscordSyncToast(withWarn, data.discord_sync) : withWarn, 4200);
          return true;
        } catch (err) {
          showToast(`Agent unreachable: ${err.message}`);
          return false;
        }
      }
    });
  });
}