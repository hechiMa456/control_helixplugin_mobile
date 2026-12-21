const STORAGE_KEY_LAST_SONG = "helix_ctrl_last_song_id";

const CHORD_TOKEN_RE =
  /^(?:[A-G](?:#|b|♯|♭)?(?:maj|min|m|dim|aug|sus|add)?[0-9]*(?:[-+][0-9]+)?(?:\([#b0-9,+]+\))?(?:\/[A-G](?:#|b|♯|♭)?)?|N\.C\.|NC|\||\/)$/i;

function isChordOnlyLine(line) {
  const trimmed = line.trim();
  if (!trimmed || trimmed.includes("[") || trimmed.includes("]")) {
    return false;
  }
  const tokens = trimmed.split(/\s+/);
  let hasChord = false;
  for (const tok of tokens) {
    if (!CHORD_TOKEN_RE.test(tok)) {
      return false;
    }
    if (!/^(\||\/)$/.test(tok)) {
      hasChord = true;
    }
  }
  return hasChord;
}

const MIN_SPEED = 5;
const MAX_SPEED = 20;
const DEFAULT_SPEED = 10;
const SPEED_STEP = 1;

function appendChordPair(container, chordName, text) {
  const pair = document.createElement("span");
  pair.className = "chord-pair";

  const chordEl = document.createElement("span");
  chordEl.className = chordName ? "chord-tag" : "chord-tag empty";
  chordEl.textContent = chordName || "\u00a0";

  const textEl = document.createElement("span");
  textEl.className = "chord-text";
  textEl.textContent = text;

  pair.appendChild(chordEl);
  pair.appendChild(textEl);
  container.appendChild(pair);
}

function appendPlainChunk(container, plain) {
  // Group contiguous ASCII word characters so English words wrap cleanly; split CJK/spaces per char
  const parts = plain.match(/[A-Za-z0-9'’-]+|[\s\S]/g) || [];
  for (const part of parts) {
    appendChordPair(container, "", part);
  }
}

function renderInlineBracketLine(line) {
  const container = document.createElement("div");
  container.className = "lyric-line";

  const regex = /\[([^\]]+)\]/g;
  let lastIndex = 0;
  let match;
  let hasBracket = false;

  while ((match = regex.exec(line)) !== null) {
    if (!hasBracket) {
      hasBracket = true;
      container.classList.add("inline-chord-line");
    }
    if (match.index > lastIndex) {
      appendPlainChunk(container, line.slice(lastIndex, match.index));
    }

    const chordName = match[1];
    const afterIdx = regex.lastIndex;
    const nextChar = afterIdx < line.length && line[afterIdx] !== "[" ? line[afterIdx] : " ";
    lastIndex = afterIdx < line.length && line[afterIdx] !== "[" ? afterIdx + 1 : afterIdx;

    appendChordPair(container, chordName, nextChar);
  }

  if (!hasBracket) {
    container.textContent = line;
    return container;
  }

  if (lastIndex < line.length) {
    appendPlainChunk(container, line.slice(lastIndex));
  }
  return container;
}

function renderChordLyrics(body, targetEl) {
  targetEl.innerHTML = "";
  const lines = String(body || "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n")
    .split("\n");

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      const blank = document.createElement("div");
      blank.className = "lyric-line blank";
      targetEl.appendChild(blank);
      continue;
    }

    if (/^\{(title|t|subtitle|st|artist):/i.test(trimmed)) {
      continue;
    }

    const commentMatch = trimmed.match(/^\{(?:comment|c):\s*(.+?)\}$/i);
    if (commentMatch || trimmed.startsWith("#")) {
      const el = document.createElement("div");
      el.className = "lyric-line comment";
      el.textContent = commentMatch ? commentMatch[1] : trimmed.replace(/^#+\s*/, "");
      targetEl.appendChild(el);
      continue;
    }

    if (isChordOnlyLine(rawLine)) {
      const el = document.createElement("div");
      el.className = "lyric-line chord-only";
      el.textContent = rawLine;
      targetEl.appendChild(el);
      continue;
    }

    targetEl.appendChild(renderInlineBracketLine(rawLine));
  }
}

export function initLiveTab({ sendToggleTuner = () => {}, sendTunerPointer = () => {} } = {}) {
  const viewport = document.getElementById("lyrics-viewport");
  const content = document.getElementById("lyrics-content");
  const titleEl = document.getElementById("current-song-title");
  const speedLabel = document.getElementById("speed-label");
  const statusBar = document.getElementById("scroll-status-bar");
  const statusText = document.getElementById("scroll-status-text");

  const btnLiveTuner = document.getElementById("btn-live-tuner");
  const btnOpenSongs = document.getElementById("btn-open-songs");
  const btnSpeedDown = document.getElementById("btn-speed-down");
  const btnSpeedUp = document.getElementById("btn-speed-up");
  const btnSpeedSave = document.getElementById("btn-speed-save");

  const tunerModal = document.getElementById("tuner-modal");
  const btnCloseTuner = document.getElementById("btn-close-tuner");
  const tunerStage = document.getElementById("tuner-stage");
  const tunerCanvas = document.getElementById("tuner-canvas");
  const tunerPlaceholder = document.getElementById("tuner-placeholder");
  const tunerCtx = tunerCanvas ? tunerCanvas.getContext("2d", { alpha: false }) : null;

  const modal = document.getElementById("song-modal");
  const modalTitle = document.getElementById("modal-title");
  const btnCloseModal = document.getElementById("btn-close-modal");
  const listView = document.getElementById("song-list-view");
  const editorView = document.getElementById("song-editor-view");
  const songListEl = document.getElementById("song-list");
  const btnNewSong = document.getElementById("btn-new-song");
  const btnEditCurrent = document.getElementById("btn-edit-current");

  const editIdInput = document.getElementById("edit-song-id");
  const editTitleInput = document.getElementById("edit-song-title");
  const editArtistInput = document.getElementById("edit-song-artist");
  const editSpeedInput = document.getElementById("edit-song-speed");
  const editBodyInput = document.getElementById("edit-song-body");
  const btnDeleteSong = document.getElementById("btn-delete-song");
  const btnCancelEdit = document.getElementById("btn-cancel-edit");

  let songs = [];
  let currentSong = null;
  let scrollSpeed = DEFAULT_SPEED;
  let isScrolling = false;
  let rafId = null;
  let lastFrameTs = 0;
  let scrollAccumulator = 0;

  // Live tuner overlay state
  let tunerOpen = false;
  let tunerSrcW = 640;
  let tunerSrcH = 400;
  let tunerBitmap = null;
  let tunerDecoding = false;
  let tunerPointerId = null;
  let tunerDragging = false;
  let tunerLastMoveAt = 0;

  function resizeTunerCanvas() {
    if (!tunerStage || !tunerCanvas) return;
    const rect = tunerStage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (tunerCanvas.width !== w || tunerCanvas.height !== h) {
      tunerCanvas.width = w;
      tunerCanvas.height = h;
    }
    drawTuner();
  }

  function getTunerDrawRect() {
    const stageW = (tunerStage && tunerStage.clientWidth) || 1;
    const stageH = (tunerStage && tunerStage.clientHeight) || 1;
    const imgW = tunerBitmap ? tunerBitmap.width : tunerSrcW;
    const imgH = tunerBitmap ? tunerBitmap.height : tunerSrcH;
    const scale = Math.min(stageW / imgW, stageH / imgH);
    const drawW = imgW * scale;
    const drawH = imgH * scale;
    const drawX = (stageW - drawW) / 2;
    const drawY = (stageH - drawH) / 2;
    return { stageW, stageH, drawX, drawY, drawW, drawH };
  }

  function drawTuner() {
    if (!tunerCtx || !tunerStage) return;
    const dpr = window.devicePixelRatio || 1;
    tunerCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const { stageW, stageH, drawX, drawY, drawW, drawH } = getTunerDrawRect();
    tunerCtx.fillStyle = "#0b0d12";
    tunerCtx.fillRect(0, 0, stageW, stageH);
    if (!tunerBitmap) return;
    // Clip rounded corners matching the popover interior radius to hide any corner leakage
    const scale = drawW / Math.max(1, tunerBitmap.width);
    const radius = Math.max(0, Math.min(drawW / 2, drawH / 2, 10 * scale));
    tunerCtx.save();
    tunerCtx.beginPath();
    if (typeof tunerCtx.roundRect === "function") {
      tunerCtx.roundRect(drawX, drawY, drawW, drawH, radius);
    } else {
      tunerCtx.rect(drawX, drawY, drawW, drawH);
    }
    tunerCtx.clip();
    tunerCtx.imageSmoothingEnabled = true;
    tunerCtx.imageSmoothingQuality = "medium";
    tunerCtx.drawImage(tunerBitmap, drawX, drawY, drawW, drawH);
    tunerCtx.restore();
  }

  function tunerClientToNorm(clientX, clientY) {
    const rect = tunerCanvas.getBoundingClientRect();
    const { drawX, drawY, drawW, drawH } = getTunerDrawRect();
    const nx = Math.max(0, Math.min(1, (clientX - rect.left - drawX) / Math.max(1, drawW)));
    const ny = Math.max(0, Math.min(1, (clientY - rect.top - drawY) / Math.max(1, drawH)));
    return { nx, ny };
  }

  function setTunerSize(w, h) {
    if (w > 0 && h > 0) {
      tunerSrcW = w;
      tunerSrcH = h;
      if (tunerStage) {
        tunerStage.style.aspectRatio = `${w} / ${h}`;
      }
      if (tunerOpen) requestAnimationFrame(resizeTunerCanvas);
    }
  }

  function setTunerOpen(open) {
    const next = Boolean(open);
    const changed = next !== tunerOpen;
    tunerOpen = next;
    if (btnLiveTuner) {
      btnLiveTuner.classList.toggle("active", tunerOpen);
      btnLiveTuner.setAttribute("aria-pressed", String(tunerOpen));
    }
    if (tunerModal) {
      tunerModal.classList.toggle("hidden", !tunerOpen);
    }
    if (tunerOpen) {
      stopAutoScroll();
      if (tunerPlaceholder) {
        tunerPlaceholder.classList.toggle("hidden", Boolean(tunerBitmap));
      }
      requestAnimationFrame(resizeTunerCanvas);
    } else if (changed) {
      if (tunerDragging) {
        sendTunerPointer("pointer_up", 0.5, 0.5);
        tunerDragging = false;
      }
      tunerPointerId = null;
      if (tunerBitmap) {
        tunerBitmap.close();
        tunerBitmap = null;
      }
      if (tunerPlaceholder) {
        tunerPlaceholder.classList.remove("hidden");
      }
    }
  }

  async function onTunerFrame(blob) {
    if (!tunerOpen || tunerDecoding) return;
    tunerDecoding = true;
    try {
      const bmp = await createImageBitmap(blob);
      if (tunerBitmap) tunerBitmap.close();
      tunerBitmap = bmp;
      if (tunerStage && bmp.width > 0 && bmp.height > 0) {
        if (bmp.width !== tunerSrcW || bmp.height !== tunerSrcH) {
          tunerSrcW = bmp.width;
          tunerSrcH = bmp.height;
          tunerStage.style.aspectRatio = `${bmp.width} / ${bmp.height}`;
          resizeTunerCanvas();
          return;
        }
      }
      if (tunerPlaceholder) tunerPlaceholder.classList.add("hidden");
      drawTuner();
    } catch {
      // ignore decode error
    } finally {
      tunerDecoding = false;
    }
  }

  if (btnLiveTuner) {
    btnLiveTuner.addEventListener("click", () => {
      stopAutoScroll();
      sendToggleTuner();
    });
  }
  if (btnCloseTuner) {
    btnCloseTuner.addEventListener("click", () => {
      sendToggleTuner();
    });
  }
  if (tunerCanvas) {
    tunerCanvas.addEventListener("pointerdown", (e) => {
      if (!tunerOpen) return;
      if (e.pointerType === "mouse" && e.button !== 0) return;
      tunerPointerId = e.pointerId;
      tunerDragging = true;
      try {
        tunerCanvas.setPointerCapture(e.pointerId);
      } catch {
        // ignore
      }
      const { nx, ny } = tunerClientToNorm(e.clientX, e.clientY);
      sendTunerPointer("pointer_down", nx, ny);
    });
    tunerCanvas.addEventListener("pointermove", (e) => {
      if (!tunerOpen || !tunerDragging || e.pointerId !== tunerPointerId) return;
      const now = performance.now();
      if (now - tunerLastMoveAt < 20) return;
      tunerLastMoveAt = now;
      const { nx, ny } = tunerClientToNorm(e.clientX, e.clientY);
      sendTunerPointer("pointer_move", nx, ny);
    });
    const endTunerPtr = (e) => {
      if (e.pointerId !== tunerPointerId) return;
      tunerPointerId = null;
      if (!tunerDragging) return;
      tunerDragging = false;
      const { nx, ny } = tunerClientToNorm(e.clientX, e.clientY);
      sendTunerPointer("pointer_up", nx, ny);
    };
    tunerCanvas.addEventListener("pointerup", endTunerPtr);
    tunerCanvas.addEventListener("pointercancel", endTunerPtr);
  }
  window.addEventListener("resize", () => {
    if (tunerOpen) resizeTunerCanvas();
  });

  function updateScrollUi() {
    statusBar.classList.toggle("scrolling", isScrolling);
    statusText.textContent = isScrolling
      ? `自動スクロール中 (${Math.round(scrollSpeed)} px/s) — タップで停止`
      : "停止中（歌詞エリアをタップで開始）";
  }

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
    if (isScrolling) {
      stopAutoScroll();
    } else {
      startAutoScroll();
    }
  }

  // Tap-only detection on lyrics viewport (ignore scroll drags)
  let tapStartX = 0;
  let tapStartY = 0;
  let tapStartTime = 0;
  let tapMoved = false;

  viewport.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    tapStartX = e.clientX;
    tapStartY = e.clientY;
    tapStartTime = performance.now();
    tapMoved = false;
  });

  viewport.addEventListener("pointermove", (e) => {
    if (Math.hypot(e.clientX - tapStartX, e.clientY - tapStartY) > 10) {
      tapMoved = true;
    }
  });

  viewport.addEventListener("pointerup", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    const elapsed = performance.now() - tapStartTime;
    const dist = Math.hypot(e.clientX - tapStartX, e.clientY - tapStartY);
    if (!tapMoved && dist <= 10 && elapsed < 400) {
      toggleAutoScroll();
    }
  });

  function setSpeed(nextSpeed) {
    scrollSpeed = Math.max(MIN_SPEED, Math.min(MAX_SPEED, Math.round(Number(nextSpeed) || DEFAULT_SPEED)));
    speedLabel.textContent = String(scrollSpeed);
    updateScrollUi();
  }

  btnSpeedDown.addEventListener("click", () => setSpeed(scrollSpeed - SPEED_STEP));
  btnSpeedUp.addEventListener("click", () => setSpeed(scrollSpeed + SPEED_STEP));

  btnSpeedSave.addEventListener("click", async () => {
    if (!currentSong) return;
    const res = await fetch(`/api/songs/${encodeURIComponent(currentSong.id)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ speed: scrollSpeed }),
    });
    if (res.ok) {
      const data = await res.json();
      currentSong = data.song;
      const orig = btnSpeedSave.textContent;
      btnSpeedSave.textContent = "保存済";
      setTimeout(() => {
        btnSpeedSave.textContent = orig;
      }, 900);
    }
  });

  async function loadSong(songId) {
    const res = await fetch(`/api/songs/${encodeURIComponent(songId)}`);
    if (!res.ok) return;
    const data = await res.json();
    currentSong = data.song;
    localStorage.setItem(STORAGE_KEY_LAST_SONG, currentSong.id);
    stopAutoScroll();
    viewport.scrollTop = 0;
    titleEl.textContent = currentSong.artist
      ? `${currentSong.title} - ${currentSong.artist}`
      : currentSong.title;
    setSpeed(currentSong.speed ?? DEFAULT_SPEED);
    renderChordLyrics(currentSong.body, content);
  }

  async function refreshSongList() {
    const res = await fetch("/api/songs");
    if (!res.ok) return;
    const data = await res.json();
    songs = data.songs || [];
    renderSongList();

    const savedId = localStorage.getItem(STORAGE_KEY_LAST_SONG);
    if (!currentSong && songs.length > 0) {
      const initial = songs.find((s) => s.id === savedId) || songs[0];
      await loadSong(initial.id);
    }
  }

  function renderSongList() {
    songListEl.innerHTML = "";
    for (const song of songs) {
      const li = document.createElement("li");
      li.className = "song-item" + (currentSong && currentSong.id === song.id ? " active" : "");

      const left = document.createElement("div");
      const name = document.createElement("div");
      name.className = "song-item-title";
      name.textContent = song.title;
      const meta = document.createElement("div");
      meta.className = "song-item-meta";
      meta.textContent = `${song.artist || "アーティスト未設定"} / 速度 ${song.speed}`;
      left.appendChild(name);
      left.appendChild(meta);

      li.appendChild(left);
      li.addEventListener("click", async () => {
        await loadSong(song.id);
        closeModal();
      });
      songListEl.appendChild(li);
    }
  }

  function showListView() {
    modalTitle.textContent = "曲リスト";
    listView.classList.remove("hidden");
    editorView.classList.add("hidden");
    renderSongList();
  }

  function showEditorView(song) {
    modalTitle.textContent = song ? "曲を編集" : "新しい曲を追加";
    listView.classList.add("hidden");
    editorView.classList.remove("hidden");

    editIdInput.value = song ? song.id : "";
    editTitleInput.value = song ? song.title : "";
    editArtistInput.value = song ? song.artist || "" : "";
    editSpeedInput.value = String(song ? song.speed : scrollSpeed);
    editBodyInput.value = song ? song.body : "";
    btnDeleteSong.style.display = song ? "inline-block" : "none";
  }

  function openModal() {
    stopAutoScroll();
    showListView();
    modal.classList.remove("hidden");
    refreshSongList();
  }

  function closeModal() {
    modal.classList.add("hidden");
  }

  btnOpenSongs.addEventListener("click", openModal);
  btnCloseModal.addEventListener("click", closeModal);
  btnNewSong.addEventListener("click", () => showEditorView(null));
  btnEditCurrent.addEventListener("click", () => {
    if (currentSong) showEditorView(currentSong);
  });
  btnCancelEdit.addEventListener("click", showListView);

  editorView.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = editIdInput.value.trim();
    const payload = {
      title: editTitleInput.value.trim(),
      artist: editArtistInput.value.trim(),
      speed: Number(editSpeedInput.value) || DEFAULT_SPEED,
      body: editBodyInput.value,
    };

    const url = id ? `/api/songs/${encodeURIComponent(id)}` : "/api/songs";
    const method = id ? "PUT" : "POST";
    const res = await fetch(url, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      const data = await res.json();
      await refreshSongList();
      await loadSong(data.song.id);
      closeModal();
    }
  });

  btnDeleteSong.addEventListener("click", async () => {
    const id = editIdInput.value.trim();
    if (!id) return;
    if (!confirm("この曲を削除しますか？")) return;
    const res = await fetch(`/api/songs/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (res.ok) {
      if (currentSong && currentSong.id === id) {
        currentSong = null;
        content.innerHTML = "";
        titleEl.textContent = "曲を選択";
      }
      await refreshSongList();
      showListView();
    }
  });

  refreshSongList();
  updateScrollUi();

  return {
    stopAutoScroll,
    setTunerOpen,
    setTunerSize,
    isTunerOpen: () => tunerOpen,
    onTunerFrame,
  };
}
