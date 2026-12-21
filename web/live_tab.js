import { renderChordLyrics, resolveChordCollisions } from "/chord_renderer.js";
import { createTunerOverlay } from "/tuner_overlay.js";

const STORAGE_KEY_LAST_SONG = "helix_ctrl_last_song_id";

const MIN_SPEED = 5;
const MAX_SPEED = 20;
const DEFAULT_SPEED = 10;
const SPEED_STEP = 1;

function clampSpeed(value) {
  return Math.max(MIN_SPEED, Math.min(MAX_SPEED, Math.round(Number(value ?? DEFAULT_SPEED) || DEFAULT_SPEED)));
}

export function initLiveTab({ sendToggleTuner = () => {}, sendTunerPointer = () => {} } = {}) {
  const tabLivePanel = document.getElementById("tab-live");
  const viewport = document.getElementById("lyrics-viewport");
  const content = document.getElementById("lyrics-content");
  const editorPanel = document.getElementById("lyrics-editor-panel");
  const editorStatus = document.getElementById("editor-status");
  const titleEl = document.getElementById("current-song-title");
  const speedLabel = document.getElementById("speed-label");
  const statusBar = document.getElementById("scroll-status-bar");
  const statusText = document.getElementById("scroll-status-text");
  const btnToggleMode = document.getElementById("btn-toggle-mode");

  const btnOpenSongs = document.getElementById("btn-open-songs");
  const toolbarMetaInputs = document.getElementById("toolbar-meta-inputs");
  const toolbarScroll = tabLivePanel ? tabLivePanel.querySelector(".live-toolbar-scroll") : null;
  const btnSpeedDown = document.getElementById("btn-speed-down");
  const btnSpeedUp = document.getElementById("btn-speed-up");

  const modal = document.getElementById("song-modal");
  const btnCloseModal = document.getElementById("btn-close-modal");
  const songListEl = document.getElementById("song-list");
  const btnNewSong = document.getElementById("btn-new-song");

  const editTitleInput = document.getElementById("edit-song-title");
  const editArtistInput = document.getElementById("edit-song-artist");
  const editBodyInput = document.getElementById("edit-song-body");

  let songs = [];
  let currentSong = null;
  let scrollSpeed = DEFAULT_SPEED;
  let isScrolling = false;
  let isEditing = false;
  let isNewDraft = false;
  let lastSavedSnapshot = null;
  let isSaving = false;
  let statusNotice = "";
  let statusNoticeTimer = null;
  let rafId = null;
  let lastFrameTs = 0;
  let scrollAccumulator = 0;
  let relayoutRaf = null;

  const tunerOverlay = createTunerOverlay({
    btnLiveTuner: document.getElementById("btn-live-tuner"),
    tunerModal: document.getElementById("tuner-modal"),
    btnCloseTuner: document.getElementById("btn-close-tuner"),
    tunerStage: document.getElementById("tuner-stage"),
    tunerCanvas: document.getElementById("tuner-canvas"),
    tunerPlaceholder: document.getElementById("tuner-placeholder"),
    onBeforeOpen: stopAutoScroll,
    sendToggleTuner,
    sendTunerPointer,
  });

  function scheduleRelayoutChords() {
    if (isEditing) return;
    if (relayoutRaf !== null) cancelAnimationFrame(relayoutRaf);
    relayoutRaf = requestAnimationFrame(() => {
      relayoutRaf = null;
      resolveChordCollisions(content);
    });
  }

  if (typeof ResizeObserver === "function" && viewport) {
    const ro = new ResizeObserver(() => scheduleRelayoutChords());
    ro.observe(viewport);
  }
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => scheduleRelayoutChords()).catch(() => {});
  }

  window.addEventListener("resize", () => {
    if (tunerOverlay.isOpen()) tunerOverlay.resize();
    scheduleRelayoutChords();
  });

  function setEditorStatus(msg) {
    if (!editorStatus) return;
    if (!msg) {
      editorStatus.textContent = "";
      editorStatus.classList.add("hidden");
    } else {
      editorStatus.textContent = msg;
      editorStatus.classList.remove("hidden");
    }
  }

  function updateToolbarTitle() {
    if (isEditing && isNewDraft) {
      const draftTitle = editTitleInput.value.trim();
      titleEl.textContent = draftTitle ? `${draftTitle}（新規）` : "新規曲";
      return;
    }
    if (!currentSong) {
      titleEl.textContent = "曲を選択";
      return;
    }
    titleEl.textContent = currentSong.artist
      ? `${currentSong.title} - ${currentSong.artist}`
      : currentSong.title;
  }

  function updateScrollUi() {
    statusBar.classList.toggle("scrolling", !isEditing && isScrolling);
    statusBar.classList.toggle("editing", isEditing);
    if (btnToggleMode) {
      btnToggleMode.textContent = isEditing ? "表示" : "編集";
      btnToggleMode.classList.toggle("active", isEditing);
      btnToggleMode.setAttribute("aria-pressed", String(isEditing));
    }
    if (statusNotice && !isEditing) {
      statusText.textContent = statusNotice;
      return;
    }
    if (isEditing) {
      statusText.textContent = isNewDraft
        ? "新規作成中（「表示」で保存）"
        : "編集中（「表示」で保存）";
    } else {
      statusText.textContent = isScrolling
        ? `自動スクロール中 (${Math.round(scrollSpeed)} px/s) — タップで停止`
        : "停止中（歌詞エリアをタップで開始）";
    }
  }

  function showStatusNotice(msg) {
    statusNotice = msg;
    if (statusNoticeTimer) clearTimeout(statusNoticeTimer);
    updateScrollUi();
    statusNoticeTimer = setTimeout(() => {
      statusNotice = "";
      statusNoticeTimer = null;
      updateScrollUi();
    }, 1400);
  }

  function getEditorPayload() {
    return {
      title: editTitleInput.value.trim(),
      artist: editArtistInput.value.trim(),
      speed: scrollSpeed,
      body: editBodyInput.value,
    };
  }

  function isEditorDirty() {
    const p = getEditorPayload();
    if (!lastSavedSnapshot) {
      return Boolean(p.title || p.artist || p.body.trim());
    }
    return (
      p.title !== lastSavedSnapshot.title ||
      p.artist !== lastSavedSnapshot.artist ||
      p.speed !== lastSavedSnapshot.speed ||
      p.body !== lastSavedSnapshot.body
    );
  }

  function setEditingDom(editing) {
    isEditing = editing;
    if (tabLivePanel) tabLivePanel.classList.toggle("editing", editing);
    if (btnOpenSongs) btnOpenSongs.classList.toggle("hidden", editing);
    if (toolbarMetaInputs) toolbarMetaInputs.classList.toggle("hidden", !editing);
    if (toolbarScroll) toolbarScroll.scrollLeft = 0;
    viewport.classList.toggle("hidden", editing);
    editorPanel.classList.toggle("hidden", !editing);
    updateScrollUi();
  }

  function renderCurrentSong() {
    if (!currentSong) {
      content.innerHTML = "";
      const empty = document.createElement("div");
      empty.className = "empty-lyrics-hint";
      empty.textContent = "「＋ 新規追加」または「編集」から曲を追加してください";
      content.appendChild(empty);
      updateToolbarTitle();
      return;
    }
    updateToolbarTitle();
    renderChordLyrics(currentSong.body, content);
    scheduleRelayoutChords();
  }

  function enterEditMode(asNew = false) {
    stopAutoScroll();
    setEditorStatus("");
    isNewDraft = asNew || !currentSong;
    if (isNewDraft) {
      editTitleInput.value = "";
      editArtistInput.value = "";
      editBodyInput.value = "";
      setSpeed(DEFAULT_SPEED);
      lastSavedSnapshot = null;
    } else {
      editTitleInput.value = currentSong.title || "";
      editArtistInput.value = currentSong.artist || "";
      editBodyInput.value = currentSong.body || "";
      // Preserve any temporary speed adjustment made in view mode so toggling 編集 → 表示 saves it
      lastSavedSnapshot = {
        id: currentSong.id,
        title: (currentSong.title || "").trim(),
        artist: (currentSong.artist || "").trim(),
        speed: clampSpeed(currentSong.speed),
        body: currentSong.body || "",
      };
    }
    setEditingDom(true);
    updateToolbarTitle();
    if (isNewDraft) {
      editTitleInput.focus();
    } else {
      editBodyInput.focus();
    }
  }

  async function saveEditorSong({ allowDiscardEmptyNew = false } = {}) {
    if (isSaving) return false;
    const payload = getEditorPayload();
    if (!payload.title) {
      if (isNewDraft && allowDiscardEmptyNew && !payload.artist && !payload.body.trim()) {
        // Empty new draft — discard cleanly without creating a blank file
        isNewDraft = false;
        setEditorStatus("");
        return true;
      }
      setEditorStatus("曲名を入力してください");
      editTitleInput.focus();
      return false;
    }

    if (!isNewDraft && currentSong && !isEditorDirty()) {
      setEditorStatus("");
      return true;
    }

    isSaving = true;
    setEditorStatus("");
    let saved = false;
    try {
      const url = isNewDraft || !currentSong
        ? "/api/songs"
        : `/api/songs/${encodeURIComponent(currentSong.id)}`;
      const method = isNewDraft || !currentSong ? "POST" : "PUT";
      const res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        let errText = "保存に失敗しました";
        try {
          const errData = await res.json();
          if (errData && errData.error) errText = `保存に失敗しました: ${errData.error}`;
        } catch {
          // keep fallback
        }
        setEditorStatus(errText);
        return false;
      }
      const data = await res.json();
      currentSong = data.song;
      isNewDraft = false;
      localStorage.setItem(STORAGE_KEY_LAST_SONG, currentSong.id);
      lastSavedSnapshot = {
        id: currentSong.id,
        title: (currentSong.title || "").trim(),
        artist: (currentSong.artist || "").trim(),
        speed: scrollSpeed,
        body: currentSong.body || "",
      };
      saved = true;
      updateToolbarTitle();
      showStatusNotice("保存しました");
    } catch {
      setEditorStatus("通信エラーで保存できませんでした");
      return false;
    } finally {
      isSaving = false;
    }

    if (saved) {
      await refreshSongList({ autoLoad: false });
    }
    return true;
  }

  async function exitEditMode() {
    if (!isEditing) return true;
    const ok = await saveEditorSong({ allowDiscardEmptyNew: true });
    if (!ok) return false;
    setEditingDom(false);
    renderCurrentSong();
    return true;
  }

  if (btnToggleMode) {
    btnToggleMode.addEventListener("click", async () => {
      if (isEditing) {
        await exitEditMode();
      } else {
        enterEditMode(!currentSong);
      }
    });
  }

  editTitleInput.addEventListener("input", () => {
    setEditorStatus("");
    if (isNewDraft) updateToolbarTitle();
  });

  function stopAutoScroll() {
    isScrolling = false;
    if (rafId !== null) {
      cancelAnimationFrame(rafId);
      rafId = null;
    }
    updateScrollUi();
  }

  function startAutoScroll() {
    if (isScrolling) return;
    isScrolling = true;
    lastFrameTs = performance.now();
    scrollAccumulator = viewport.scrollTop;
    updateScrollUi();

    const step = (ts) => {
      if (!isScrolling) return;
      const dt = Math.min(0.1, Math.max(0, (ts - lastFrameTs) / 1000));
      lastFrameTs = ts;
      scrollAccumulator += scrollSpeed * dt;
      viewport.scrollTop = scrollAccumulator;

      // Sync accumulator if user manually dragged while scrolling or hit bottom
      if (Math.abs(viewport.scrollTop - scrollAccumulator) > 4) {
        scrollAccumulator = viewport.scrollTop;
      }
      const atBottom = viewport.scrollTop + viewport.clientHeight >= viewport.scrollHeight - 1;
      if (atBottom) {
        stopAutoScroll();
        return;
      }
      rafId = requestAnimationFrame(step);
    };
    rafId = requestAnimationFrame(step);
  }

  function toggleAutoScroll() {
    if (isEditing) return;
    if (isScrolling) {
      stopAutoScroll();
    } else {
      startAutoScroll();
    }
  }

  // Tap-only detection on lyrics viewport (ignore scroll drags and canceled pointers)
  let activeTapPointerId = null;
  let tapStartX = 0;
  let tapStartY = 0;
  let tapStartTime = 0;
  let tapMoved = false;

  viewport.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    activeTapPointerId = e.pointerId;
    tapStartX = e.clientX;
    tapStartY = e.clientY;
    tapStartTime = performance.now();
    tapMoved = false;
  });

  viewport.addEventListener("pointermove", (e) => {
    if (e.pointerId !== activeTapPointerId) return;
    if (Math.hypot(e.clientX - tapStartX, e.clientY - tapStartY) > 10) {
      tapMoved = true;
    }
  });

  viewport.addEventListener("pointercancel", (e) => {
    if (e.pointerId === activeTapPointerId) {
      activeTapPointerId = null;
      tapMoved = true;
    }
  });

  viewport.addEventListener("pointerup", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    if (e.pointerId !== activeTapPointerId) return;
    activeTapPointerId = null;
    const elapsed = performance.now() - tapStartTime;
    const dist = Math.hypot(e.clientX - tapStartX, e.clientY - tapStartY);
    if (!tapMoved && dist <= 10 && elapsed < 400) {
      toggleAutoScroll();
    }
  });

  function setSpeed(nextSpeed) {
    scrollSpeed = clampSpeed(nextSpeed);
    speedLabel.textContent = String(scrollSpeed);
    updateScrollUi();
  }

  btnSpeedDown.addEventListener("click", () => setSpeed(scrollSpeed - SPEED_STEP));
  btnSpeedUp.addEventListener("click", () => setSpeed(scrollSpeed + SPEED_STEP));

  async function loadSong(songId) {
    let data;
    try {
      const res = await fetch(`/api/songs/${encodeURIComponent(songId)}`);
      if (!res.ok) return;
      data = await res.json();
    } catch {
      return;
    }
    currentSong = data.song;
    isNewDraft = false;
    localStorage.setItem(STORAGE_KEY_LAST_SONG, currentSong.id);
    stopAutoScroll();
    setEditingDom(false);
    viewport.scrollTop = 0;
    setSpeed(currentSong.speed ?? DEFAULT_SPEED);
    lastSavedSnapshot = {
      id: currentSong.id,
      title: (currentSong.title || "").trim(),
      artist: (currentSong.artist || "").trim(),
      speed: scrollSpeed,
      body: currentSong.body || "",
    };
    renderCurrentSong();
  }

  async function refreshSongList({ autoLoad = true } = {}) {
    let data;
    try {
      const res = await fetch("/api/songs");
      if (!res.ok) return;
      data = await res.json();
    } catch {
      return;
    }
    songs = data.songs || [];
    renderSongList();

    if (autoLoad && !currentSong && songs.length > 0) {
      const savedId = localStorage.getItem(STORAGE_KEY_LAST_SONG);
      const initial = songs.find((s) => s.id === savedId) || songs[0];
      await loadSong(initial.id);
    } else if (!currentSong && songs.length === 0) {
      renderCurrentSong();
    }
  }

  function renderSongList() {
    songListEl.innerHTML = "";
    for (const song of songs) {
      const li = document.createElement("li");
      li.className = "song-item" + (currentSong && currentSong.id === song.id && !isNewDraft ? " active" : "");

      const info = document.createElement("div");
      info.className = "song-item-info";
      const name = document.createElement("div");
      name.className = "song-item-title";
      name.textContent = song.title;
      const meta = document.createElement("div");
      meta.className = "song-item-meta";
      meta.textContent = `${song.artist || "アーティスト未設定"} / 速度 ${song.speed}`;
      info.appendChild(name);
      info.appendChild(meta);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "song-delete-btn";
      delBtn.textContent = "削除";
      delBtn.addEventListener("click", async (e) => {
        e.stopPropagation();
        if (!confirm(`「${song.title}」を削除しますか？`)) return;
        let ok = false;
        try {
          const res = await fetch(`/api/songs/${encodeURIComponent(song.id)}`, { method: "DELETE" });
          ok = res.ok;
        } catch {
          return;
        }
        if (!ok) return;
        const deletedCurrent = currentSong && currentSong.id === song.id;
        if (deletedCurrent) {
          currentSong = null;
          lastSavedSnapshot = null;
          if (!isNewDraft) {
            setEditingDom(false);
          }
        }
        await refreshSongList({ autoLoad: deletedCurrent });
        if (deletedCurrent && songs.length === 0) {
          renderCurrentSong();
        }
      });

      li.appendChild(info);
      li.appendChild(delBtn);
      li.addEventListener("click", async () => {
        if (isEditing && (!currentSong || currentSong.id !== song.id || isNewDraft)) {
          const ok = await saveEditorSong({ allowDiscardEmptyNew: true });
          if (!ok) {
            closeModal();
            return;
          }
        }
        await loadSong(song.id);
        closeModal();
      });
      songListEl.appendChild(li);
    }
  }

  function openModal() {
    stopAutoScroll();
    renderSongList();
    modal.classList.remove("hidden");
    refreshSongList({ autoLoad: false });
  }

  function closeModal() {
    modal.classList.add("hidden");
  }

  btnOpenSongs.addEventListener("click", openModal);
  btnCloseModal.addEventListener("click", closeModal);
  btnNewSong.addEventListener("click", async () => {
    if (isEditing && isEditorDirty()) {
      const ok = await saveEditorSong({ allowDiscardEmptyNew: true });
      if (!ok) {
        closeModal();
        return;
      }
    }
    closeModal();
    enterEditMode(true);
  });

  refreshSongList();
  updateScrollUi();

  return {
    stopAutoScroll,
    setTunerOpen: (open) => tunerOverlay.setOpen(open),
    setTunerSize: (w, h) => tunerOverlay.setSize(w, h),
    isTunerOpen: () => tunerOverlay.isOpen(),
    onTunerFrame: (blob) => tunerOverlay.onFrame(blob),
    onActivate: () => scheduleRelayoutChords(),
  };
}
