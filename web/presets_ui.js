const DEFAULT_PRESET_NAME = "Default";
const TOAST_DURATION_MS = 2800;

const timeFormatter = new Intl.DateTimeFormat("ja-JP", {
  hour: "2-digit",
  minute: "2-digit",
});

const dateTimeFormatter = new Intl.DateTimeFormat("ja-JP", {
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
  hour: "2-digit",
  minute: "2-digit",
});

function formatTime(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return timeFormatter.format(dt);
}

function formatDateTime(iso) {
  if (!iso) return "";
  const dt = new Date(iso);
  if (Number.isNaN(dt.getTime())) return "";
  return dateTimeFormatter.format(dt);
}

function formatSizeKB(bytes) {
  const n = Number(bytes) || 0;
  return `${Math.max(1, Math.round(n / 1024))} KB`;
}

export function initPresetsUi() {
  const selectBtn = document.getElementById("btn-open-presets");
  const nameEl = document.getElementById("current-preset-name");
  const subEl = document.getElementById("current-preset-sub");
  const saveBtn = document.getElementById("btn-save-bank");
  const saveLabel = document.getElementById("save-bank-label");
  const menuBtn = document.getElementById("btn-preset-menu");
  const menu = document.getElementById("preset-dropdown");
  const menuSaveAsBtn = document.getElementById("btn-menu-save-as");
  const menuLoadBtn = document.getElementById("btn-menu-load-preset");
  const toastEl = document.getElementById("preset-toast");

  const saveAsModal = document.getElementById("preset-save-as-modal");
  const saveAsForm = document.getElementById("preset-save-as-form");
  const saveAsInput = document.getElementById("preset-name-input");
  const saveAsCloseBtn = document.getElementById("btn-close-save-as");
  const saveAsCancelBtn = document.getElementById("btn-cancel-save-as");
  const saveAsSubmitBtn = document.getElementById("btn-submit-save-as");
  const saveAsError = document.getElementById("preset-save-as-error");
  const saveAsWarning = document.getElementById("preset-overwrite-warning");

  const loadModal = document.getElementById("preset-load-modal");
  const loadCloseBtn = document.getElementById("btn-close-preset-load");
  const presetListEl = document.getElementById("preset-list");
  const presetEmptyEl = document.getElementById("preset-list-empty");
  const presetLoadError = document.getElementById("preset-load-error");

  let currentName = DEFAULT_PRESET_NAME;
  let lastSavedAt = null;
  let busy = false;
  let restarting = false;
  let pendingOverwriteName = null;
  let toastTimer = null;
  let menuOpen = false;
  let pendingDeleteName = null;
  let pendingLoadName = null;
  let confirmResetTimer = null;
  let lastTriggerEl = null;

  function clearConfirmTimer() {
    if (confirmResetTimer) {
      clearTimeout(confirmResetTimer);
      confirmResetTimer = null;
    }
  }

  function showToast(message, kind = "ok") {
    if (!toastEl) return;
    if (toastTimer) {
      clearTimeout(toastTimer);
      toastTimer = null;
    }
    toastEl.textContent = message;
    toastEl.classList.remove("hidden", "is-ok", "is-error");
    toastEl.classList.add(kind === "error" ? "is-error" : "is-ok");
    toastTimer = setTimeout(() => {
      toastEl.classList.add("hidden");
      toastTimer = null;
    }, TOAST_DURATION_MS);
  }

  function updateControls() {
    const locked = busy || restarting;
    if (saveBtn) saveBtn.disabled = locked;
    if (menuBtn) menuBtn.disabled = locked;
    if (selectBtn) selectBtn.disabled = locked;
    if (saveAsSubmitBtn) {
      saveAsSubmitBtn.disabled = locked;
      if (busy) {
        saveAsSubmitBtn.textContent = "保存中…";
      } else {
        saveAsSubmitBtn.textContent = pendingOverwriteName ? "上書き保存" : "保存";
      }
    }
    if (saveLabel) {
      if (busy) {
        saveLabel.textContent = "保存中…";
      } else if (restarting) {
        saveLabel.textContent = "読込中…";
      } else {
        saveLabel.textContent = "保存";
      }
    }
  }

  function applyState(state) {
    if (!state || typeof state !== "object") return;
    if (typeof state.current_name === "string" && state.current_name.trim()) {
      currentName = state.current_name.trim();
    }
    if (typeof state.last_saved_at === "string" && state.last_saved_at.trim()) {
      lastSavedAt = state.last_saved_at.trim();
    }
    if (nameEl) nameEl.textContent = currentName;
    if (subEl) {
      const t = formatTime(lastSavedAt);
      subEl.textContent = t ? `タップで読込 · ${t} 保存` : "タップで一覧読込";
    }
  }

  function setMenuOpen(open, { restoreFocus = false } = {}) {
    menuOpen = Boolean(open);
    if (menu) menu.classList.toggle("hidden", !menuOpen);
    if (menuBtn) menuBtn.setAttribute("aria-expanded", String(menuOpen));
    if (menuOpen && menuSaveAsBtn) {
      menuSaveAsBtn.focus();
    } else if (!menuOpen && restoreFocus && menuBtn) {
      menuBtn.focus();
    }
  }

  function resetSaveAsFeedback() {
    pendingOverwriteName = null;
    if (saveAsError) {
      saveAsError.textContent = "";
      saveAsError.classList.add("hidden");
    }
    if (saveAsWarning) {
      saveAsWarning.textContent = "";
      saveAsWarning.classList.add("hidden");
    }
    if (saveAsSubmitBtn) saveAsSubmitBtn.textContent = "保存";
  }

  function openSaveAsModal() {
    setMenuOpen(false);
    lastTriggerEl = menuBtn;
    resetSaveAsFeedback();
    if (saveAsInput) {
      saveAsInput.value = currentName === DEFAULT_PRESET_NAME ? "" : currentName;
    }
    if (saveAsModal) saveAsModal.classList.remove("hidden");
    if (saveAsInput) {
      // Single explicit text input inside a user-opened modal
      setTimeout(() => saveAsInput.focus(), 20);
    }
  }

  function closeSaveAsModal({ restoreFocus = true } = {}) {
    if (saveAsModal) saveAsModal.classList.add("hidden");
    resetSaveAsFeedback();
    if (restoreFocus && lastTriggerEl) {
      lastTriggerEl.focus();
      lastTriggerEl = null;
    }
  }

  function setLoadError(msg) {
    if (!presetLoadError) return;
    if (!msg) {
      presetLoadError.textContent = "";
      presetLoadError.classList.add("hidden");
    } else {
      presetLoadError.textContent = msg;
      presetLoadError.classList.remove("hidden");
    }
  }

  async function fetchPresets() {
    const res = await fetch("/api/presets", { cache: "no-store" });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "一覧を取得できませんでした");
    if (data.state) applyState(data.state);
    return Array.isArray(data.presets) ? data.presets : [];
  }

  function scheduleConfirmReset(presets) {
    clearConfirmTimer();
    confirmResetTimer = setTimeout(() => {
      confirmResetTimer = null;
      if (pendingDeleteName !== null || pendingLoadName !== null) {
        pendingDeleteName = null;
        pendingLoadName = null;
        renderPresetList(presets);
      }
    }, 4000);
  }

  function renderPresetList(presets) {
    if (!presetListEl || !presetEmptyEl) return;
    presetListEl.textContent = "";
    presetEmptyEl.classList.toggle("hidden", presets.length > 0);
    if (presets.length === 0) return;

    for (const item of presets) {
      const li = document.createElement("li");
      li.className = `preset-item${item.is_current ? " current" : ""}`;

      const loadBtn = document.createElement("button");
      loadBtn.type = "button";
      const isLoadConfirm = pendingLoadName === item.name;
      loadBtn.className = `preset-item-load${isLoadConfirm ? " is-confirm" : ""}`;
      loadBtn.disabled = busy || restarting;

      const title = document.createElement("span");
      title.className = "preset-item-title";
      title.textContent = item.name;

      const meta = document.createElement("span");
      meta.className = "preset-item-meta";
      if (isLoadConfirm) {
        meta.textContent = "もう一度タップで Default を上書き読込（約 2〜3 秒）";
      } else {
        const dtText = formatDateTime(item.mtime_iso);
        meta.textContent = dtText ? `${dtText} · ${formatSizeKB(item.size)}` : formatSizeKB(item.size);
      }

      loadBtn.append(title, meta);
      loadBtn.addEventListener("click", () => {
        if (pendingLoadName !== item.name) {
          pendingDeleteName = null;
          pendingLoadName = item.name;
          renderPresetList(presets);
          scheduleConfirmReset(presets);
          return;
        }
        clearConfirmTimer();
        pendingLoadName = null;
        handleLoadPreset(item.name);
      });

      const right = document.createElement("div");
      right.className = "preset-item-actions";

      if (item.is_current) {
        const badge = document.createElement("span");
        badge.className = "preset-current-badge";
        badge.textContent = "使用中";
        right.appendChild(badge);
      } else {
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "preset-delete-btn";
        const isConfirming = pendingDeleteName === item.name;
        delBtn.textContent = isConfirming ? "本当に削除" : "削除";
        delBtn.setAttribute("aria-label", `${item.name} を削除`);
        if (isConfirming) delBtn.classList.add("is-confirm");
        delBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          if (pendingDeleteName !== item.name) {
            pendingLoadName = null;
            pendingDeleteName = item.name;
            renderPresetList(presets);
            scheduleConfirmReset(presets);
            return;
          }
          clearConfirmTimer();
          handleDeletePreset(item.name);
        });
        right.appendChild(delBtn);
      }

      li.append(loadBtn, right);
      presetListEl.appendChild(li);
    }
  }

  async function openLoadModal(triggerEl = selectBtn) {
    setMenuOpen(false);
    lastTriggerEl = triggerEl;
    clearConfirmTimer();
    pendingDeleteName = null;
    pendingLoadName = null;
    setLoadError("");
    if (loadModal) loadModal.classList.remove("hidden");
    if (presetEmptyEl) {
      presetEmptyEl.textContent = "読込中…";
      presetEmptyEl.classList.remove("hidden");
    }
    try {
      const presets = await fetchPresets();
      if (presetEmptyEl) {
        presetEmptyEl.textContent = "保存済みのプリセットはまだありません。「▾ → 名前を付けて保存」で作成できます。";
      }
      renderPresetList(presets);
    } catch (err) {
      setLoadError(err.message || "一覧を取得できませんでした");
      if (presetEmptyEl) presetEmptyEl.classList.add("hidden");
    }
    if (loadCloseBtn) loadCloseBtn.focus();
  }

  function closeLoadModal({ restoreFocus = true } = {}) {
    clearConfirmTimer();
    pendingDeleteName = null;
    pendingLoadName = null;
    if (loadModal) loadModal.classList.add("hidden");
    setLoadError("");
    if (restoreFocus && lastTriggerEl) {
      lastTriggerEl.focus();
      lastTriggerEl = null;
    }
  }

  async function handleQuickSave() {
    if (busy || restarting) return;
    setMenuOpen(false);
    busy = true;
    updateControls();
    try {
      const res = await fetch("/api/presets/save", { method: "POST" });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        showToast(data.error || "保存に失敗しました", "error");
        return;
      }
      if (data.state) applyState(data.state);
      const t = formatTime(data.state && data.state.last_saved_at);
      showToast(t ? `保存しました（${t}）` : "保存しました", "ok");
    } catch {
      showToast("通信エラー：保存できませんでした", "error");
    } finally {
      busy = false;
      updateControls();
    }
  }

  async function handleSaveAsSubmit(e) {
    e.preventDefault();
    if (busy || restarting) return;
    const rawName = (saveAsInput ? saveAsInput.value : "").trim();
    if (!rawName) {
      if (saveAsError) {
        saveAsError.textContent = "プリセット名を入力してください";
        saveAsError.classList.remove("hidden");
      }
      if (saveAsInput) saveAsInput.focus();
      return;
    }
    const overwrite = pendingOverwriteName === rawName;
    busy = true;
    updateControls();
    if (saveAsError) saveAsError.classList.add("hidden");
    try {
      const res = await fetch("/api/presets/save-as", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: rawName, overwrite }),
      });
      const data = await res.json();
      if (res.status === 409 && data.exists) {
        pendingOverwriteName = data.name || rawName;
        if (saveAsWarning) {
          saveAsWarning.textContent = `同名の「${pendingOverwriteName}.vstpreset」が既にあります。上書きして保存しますか？`;
          saveAsWarning.classList.remove("hidden");
        }
        if (saveAsSubmitBtn) saveAsSubmitBtn.textContent = "上書き保存";
        return;
      }
      if (!res.ok || !data.ok) {
        if (saveAsError) {
          saveAsError.textContent = data.error || "保存に失敗しました";
          saveAsError.classList.remove("hidden");
        }
        if (saveAsInput) saveAsInput.focus();
        return;
      }
      if (data.state) applyState(data.state);
      closeSaveAsModal();
      showToast(`「${data.name}」を保存しました`, "ok");
    } catch {
      if (saveAsError) {
        saveAsError.textContent = "通信エラー：保存できませんでした";
        saveAsError.classList.remove("hidden");
      }
    } finally {
      busy = false;
      updateControls();
    }
  }

  async function handleLoadPreset(name) {
    if (busy || restarting) return;
    busy = true;
    updateControls();
    setLoadError("");
    closeLoadModal({ restoreFocus: false });
    showToast(`「${name}」を読み込んでいます…`, "ok");
    try {
      const res = await fetch("/api/presets/load", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      const data = await res.json();
      if (data.state) applyState(data.state);
      if (!res.ok || !data.ok) {
        showToast(data.error || "読込に失敗しました", "error");
        return;
      }
      showToast(`「${data.name}」を読み込みました`, "ok");
    } catch {
      showToast("通信エラー：読み込みできませんでした", "error");
    } finally {
      busy = false;
      updateControls();
    }
  }

  async function handleDeletePreset(name) {
    pendingDeleteName = null;
    setLoadError("");
    try {
      const res = await fetch(`/api/presets/${encodeURIComponent(name)}`, { method: "DELETE" });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        setLoadError(data.error || "削除できませんでした");
        return;
      }
      if (data.state) applyState(data.state);
      const presets = await fetchPresets();
      renderPresetList(presets);
      showToast(`「${name}」を削除しました`, "ok");
    } catch {
      setLoadError("通信エラー：削除できませんでした");
    }
  }

  if (selectBtn) selectBtn.addEventListener("click", () => openLoadModal(selectBtn));
  if (saveBtn) saveBtn.addEventListener("click", handleQuickSave);
  if (menuBtn) {
    menuBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      setMenuOpen(!menuOpen);
    });
  }
  if (menuSaveAsBtn) menuSaveAsBtn.addEventListener("click", openSaveAsModal);
  if (menuLoadBtn) menuLoadBtn.addEventListener("click", () => openLoadModal(menuBtn));

  if (saveAsForm) saveAsForm.addEventListener("submit", handleSaveAsSubmit);
  if (saveAsInput) {
    saveAsInput.addEventListener("input", () => {
      if (pendingOverwriteName !== null && saveAsInput.value.trim() !== pendingOverwriteName) {
        resetSaveAsFeedback();
      }
    });
  }
  if (saveAsCloseBtn) saveAsCloseBtn.addEventListener("click", () => closeSaveAsModal());
  if (saveAsCancelBtn) saveAsCancelBtn.addEventListener("click", () => closeSaveAsModal());
  if (saveAsModal) {
    saveAsModal.addEventListener("click", (e) => {
      if (e.target === saveAsModal) closeSaveAsModal();
    });
  }

  if (loadCloseBtn) loadCloseBtn.addEventListener("click", () => closeLoadModal());
  if (loadModal) {
    loadModal.addEventListener("click", (e) => {
      if (e.target === loadModal) closeLoadModal();
    });
  }

  document.addEventListener("click", (e) => {
    if (!menuOpen) return;
    if (menu && menu.contains(e.target)) return;
    if (menuBtn && menuBtn.contains(e.target)) return;
    setMenuOpen(false);
  });

  if (menu) {
    menu.addEventListener("keydown", (e) => {
      const items = [menuSaveAsBtn, menuLoadBtn].filter(Boolean);
      const idx = items.indexOf(document.activeElement);
      if (e.key === "ArrowDown") {
        e.preventDefault();
        items[(idx + 1) % items.length].focus();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        items[(idx - 1 + items.length) % items.length].focus();
      } else if (e.key === "Home") {
        e.preventDefault();
        items[0].focus();
      } else if (e.key === "End") {
        e.preventDefault();
        items[items.length - 1].focus();
      }
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (saveAsModal && !saveAsModal.classList.contains("hidden")) {
      closeSaveAsModal();
    } else if (loadModal && !loadModal.classList.contains("hidden")) {
      closeLoadModal();
    } else if (menuOpen) {
      setMenuOpen(false, { restoreFocus: true });
    }
  });

  // Initial metadata hydrate
  fetchPresets().catch(() => {});

  return {
    applyState,
    setRestarting(flag) {
      restarting = Boolean(flag);
      updateControls();
    },
    closePopovers() {
      setMenuOpen(false);
    },
  };
}
