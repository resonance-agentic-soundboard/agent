import { $, CONSOLE_STATE, agentUrl, showToast, updateDirtyUi } from "../state.js";

function getCharacterMonogram(name, nick) {
  const raw = (nick || name || "RE").trim();
  if (!raw) return "RE";
  const parts = raw.split(/\s+/).filter(Boolean);
  if (parts.length >= 2) {
    return (parts[0][0] + parts[1][0]).toUpperCase();
  }
  return raw.slice(0, 2).toUpperCase();
}

export function updateNicknameCounter() {
  const input = $("discordNickname");
  const counter = $("discordNicknameCounter");
  if (!input || !counter) return;
  const len = input.value.length;
  counter.textContent = `${len} / 32`;
  counter.classList.toggle("at-limit", len >= 32);
}

export function updateAvatarPreviewUi(getSelectedProfileId) {
  const circle = $("discordAvatarPreviewCircle");
  const img = $("discordAvatarPreviewImg");
  const fallback = $("discordAvatarFallback");
  const sourceLabel = $("discordAvatarSourceLabel");
  const clearBtn = $("clearAvatarBtn");
  if (!circle || !img || !fallback || !sourceLabel) return;

  const pid = getSelectedProfileId();
  const prof = CONSOLE_STATE.profiles?.[pid] || {};
  const urlVal = ($("discordAvatarUrl")?.value || "").trim();
  const nickVal = ($("discordNickname")?.value || "").trim();
  fallback.textContent = getCharacterMonogram(prof.name || pid, nickVal);

  let previewSrc = "";
  let sourceText = "Bot Default";

  if (CONSOLE_STATE.pendingAvatarCleared) {
    previewSrc = "";
    sourceText = "Reset to Default";
  } else if (CONSOLE_STATE.pendingAvatarDataUri) {
    previewSrc = CONSOLE_STATE.pendingAvatarDataUri;
    sourceText = "Uploaded (unsaved)";
  } else if (urlVal) {
    previewSrc = urlVal;
    sourceText = "Image URL";
  } else if (prof.discord_avatar_file) {
    previewSrc = `${agentUrl()}/api/profiles/${encodeURIComponent(pid)}/avatar?v=${CONSOLE_STATE.avatarCacheBust}`;
    sourceText = "Saved Upload";
  }

  if (previewSrc) {
    img.onload = () => {
      img.style.display = "block";
      fallback.style.display = "none";
      circle.classList.add("has-image");
    };
    img.onerror = () => {
      img.style.display = "none";
      fallback.style.display = "block";
      circle.classList.remove("has-image");
      if (sourceText === "Image URL") {
        sourceLabel.textContent = "Unreachable URL";
      }
    };
    img.src = previewSrc;
    img.style.display = "block";
    fallback.style.display = "none";
    circle.classList.add("has-image");
  } else {
    img.onload = null;
    img.onerror = null;
    img.removeAttribute("src");
    img.style.display = "none";
    fallback.style.display = "block";
    circle.classList.remove("has-image");
  }

  sourceLabel.textContent = sourceText;

  if (clearBtn) {
    const hasAnyCustom = Boolean(
      !CONSOLE_STATE.pendingAvatarCleared &&
      (CONSOLE_STATE.pendingAvatarDataUri || urlVal || prof.discord_avatar_file)
    );
    clearBtn.disabled = !hasAnyCustom;
  }
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(new Error("Could not read selected file"));
    reader.readAsDataURL(file);
  });
}

function loadImageElement(src) {
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("Selected file is not a valid image"));
    image.src = src;
  });
}

export async function processAvatarUpload(file, getSelectedProfileId) {
  if (!file) return;
  const allowedTypes = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);
  const nameLower = (file.name || "").toLowerCase();
  const inferredGif = file.type === "image/gif" || nameLower.endsWith(".gif");
  const hasAllowedExt = /\.(png|jpe?g|webp|gif)$/.test(nameLower);
  if (file.type && !allowedTypes.has(file.type) && !hasAllowedExt) {
    showToast("Unsupported image format — use PNG, JPEG, WebP, or GIF");
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    showToast("Image exceeds 8 MB limit");
    return;
  }

  try {
    let dataUri = "";
    if (inferredGif) {
      if (file.size > 6 * 1024 * 1024) {
        showToast("Animated GIF must be under 6 MB");
        return;
      }
      dataUri = await readFileAsDataUrl(file);
    } else {
      const rawUrl = await readFileAsDataUrl(file);
      const img = await loadImageElement(rawUrl);
      const maxDim = 512;
      let w = img.naturalWidth || img.width || maxDim;
      let h = img.naturalHeight || img.height || maxDim;
      if (w > maxDim || h > maxDim) {
        const scale = Math.min(maxDim / w, maxDim / h);
        w = Math.max(1, Math.round(w * scale));
        h = Math.max(1, Math.round(h * scale));
      }
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0, w, h);

      const isJpeg = file.type === "image/jpeg" || /\.jpe?g$/.test(nameLower);
      dataUri = isJpeg ? canvas.toDataURL("image/jpeg", 0.9) : canvas.toDataURL("image/png");
      if (dataUri.length > 5_500_000) {
        dataUri = canvas.toDataURL("image/jpeg", 0.85);
      }
    }

    CONSOLE_STATE.pendingAvatarDataUri = dataUri;
    CONSOLE_STATE.pendingAvatarCleared = false;
    if ($("discordAvatarUrl")) {
      $("discordAvatarUrl").value = "";
    }
    updateAvatarPreviewUi(getSelectedProfileId);
    updateDirtyUi();
    showToast("Avatar staged — click Save Character or Save All to apply");
  } catch (err) {
    showToast(err.message || "Could not process avatar image");
  }
}
