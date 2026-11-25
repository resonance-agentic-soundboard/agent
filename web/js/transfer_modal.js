import { $ } from "./state.js";

let initialized = false;
let activeHandler = null;
let activeConfig = null;
let busy = false;

function refreshModalElements() {
  return {
    modal: $("agentTransferModal"),
    backdrop: $("agentTransferBackdrop"),
    closeBtn: $("agentTransferClose"),
    cancelBtn: $("agentTransferCancel"),
    confirmBtn: $("agentTransferConfirm"),
    optionsWrap: $("agentTransferOptions"),
    checkRow: $("agentTransferCheckRow"),
    checkInput: $("agentTransferCheckInput"),
    checkTitle: $("agentTransferCheckTitle"),
    checkSub: $("agentTransferCheckSub"),
    summaryBox: $("agentTransferSummary"),
    warningsBox: $("agentTransferWarnings"),
    titleEl: $("agentTransferTitle"),
    descEl: $("agentTransferDesc")
  };
}

function getModalState() {
  const { optionsWrap, checkInput } = refreshModalElements();
  const selectedRadio = optionsWrap?.querySelector("input[name='agentTransferChoice']:checked");
  return {
    choice: selectedRadio ? selectedRadio.value : (activeConfig?.defaultChoice || ""),
    checked: Boolean(checkInput?.checked)
  };
}

function refreshSummaryAndWarnings() {
  if (!activeConfig) return;
  const { summaryBox, warningsBox } = refreshModalElements();
  const state = getModalState();
  const lines = typeof activeConfig.getSummary === "function"
    ? activeConfig.getSummary(state)
    : (activeConfig.summaryLines || []);
  summaryBox.innerHTML = "";
  (Array.isArray(lines) ? lines : []).forEach((line) => {
    const row = document.createElement("div");
    row.textContent = String(line);
    summaryBox.appendChild(row);
  });
  summaryBox.style.display = summaryBox.childElementCount > 0 ? "flex" : "none";

  const warns = typeof activeConfig.getWarnings === "function"
    ? activeConfig.getWarnings(state)
    : (activeConfig.warnings || []);
  warningsBox.innerHTML = "";
  (Array.isArray(warns) ? warns : []).forEach((w) => {
    const row = document.createElement("div");
    row.textContent = `Warning: ${String(w)}`;
    warningsBox.appendChild(row);
  });
  warningsBox.style.display = warningsBox.childElementCount > 0 ? "flex" : "none";
}

function closeModal() {
  const { modal } = refreshModalElements();
  if (busy || !modal) return;
  modal.style.display = "none";
  activeHandler = null;
  activeConfig = null;
}

export function initAgentTransferModal() {
  if (initialized) return;
  initialized = true;
  const { modal, backdrop, closeBtn, cancelBtn, confirmBtn, checkInput } = refreshModalElements();

  backdrop?.addEventListener("click", closeModal);
  closeBtn?.addEventListener("click", closeModal);
  cancelBtn?.addEventListener("click", closeModal);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && modal && modal.style.display !== "none" && !busy) {
      closeModal();
    }
  });

  checkInput?.addEventListener("change", refreshSummaryAndWarnings);

  confirmBtn?.addEventListener("click", async () => {
    if (busy || !activeHandler) return;
    busy = true;
    const origText = confirmBtn.textContent;
    confirmBtn.disabled = true;
    cancelBtn.disabled = true;
    closeBtn.disabled = true;
    confirmBtn.textContent = "Working...";
    try {
      const ok = await activeHandler(getModalState());
      if (ok !== false) {
        busy = false;
        closeModal();
      }
    } finally {
      busy = false;
      confirmBtn.disabled = false;
      cancelBtn.disabled = false;
      closeBtn.disabled = false;
      confirmBtn.textContent = origText;
    }
  });
}

export function openAgentTransferModal(opts) {
  initAgentTransferModal();
  const {
    modal,
    confirmBtn,
    optionsWrap,
    checkRow,
    checkInput,
    checkTitle,
    checkSub,
    titleEl,
    descEl
  } = refreshModalElements();

  if (!modal) return;
  activeConfig = opts || {};
  activeHandler = opts?.onConfirm || null;
  titleEl.textContent = opts?.title || "Export / Import";
  descEl.textContent = opts?.description || "";
  confirmBtn.textContent = opts?.confirmText || "Confirm";

  optionsWrap.innerHTML = "";
  const choices = Array.isArray(opts?.choices) ? opts.choices : [];
  if (choices.length > 0) {
    optionsWrap.style.display = "flex";
    const defVal = opts?.defaultChoice ?? choices[0].value;
    choices.forEach((ch) => {
      const label = document.createElement("label");
      label.className = "transfer-choice-card";
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "agentTransferChoice";
      radio.value = ch.value;
      radio.checked = ch.value === defVal;
      radio.addEventListener("change", refreshSummaryAndWarnings);

      const textWrap = document.createElement("div");
      textWrap.className = "transfer-choice-text";
      const strong = document.createElement("strong");
      strong.textContent = ch.label;
      const small = document.createElement("small");
      small.textContent = ch.sub || "";
      textWrap.appendChild(strong);
      if (ch.sub) textWrap.appendChild(small);

      label.appendChild(radio);
      label.appendChild(textWrap);
      optionsWrap.appendChild(label);
    });
  } else {
    optionsWrap.style.display = "none";
  }

  if (opts?.checkbox) {
    checkRow.style.display = "flex";
    checkInput.checked = Boolean(opts.checkbox.defaultChecked);
    checkTitle.textContent = opts.checkbox.label || "";
    checkSub.textContent = opts.checkbox.sub || "";
  } else {
    checkRow.style.display = "none";
    checkInput.checked = false;
  }

  refreshSummaryAndWarnings();
  modal.style.display = "flex";
}
