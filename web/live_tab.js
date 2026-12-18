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

function renderInlineBracketLine(line) {
  const container = document.createElement("div");
  container.className = "lyric-line";

  const regex = /\[([^\]]+)\]/g;
  let lastIndex = 0;
  let match;
  let hasBracket = false;

  while ((match = regex.exec(line)) !== null) {
    hasBracket = true;
    if (match.index > lastIndex) {
      const plain = line.slice(lastIndex, match.index);
      const span = document.createElement("span");
      span.className = "chord-text";
      span.textContent = plain;
      container.appendChild(span);
    }

    const chordName = match[1];
    const afterIdx = regex.lastIndex;
    const nextChar = afterIdx < line.length && line[afterIdx] !== "[" ? line[afterIdx] : " ";
    if (afterIdx < line.length && line[afterIdx] !== "[") {
      lastIndex = afterIdx + 1;
    } else {
      lastIndex = afterIdx;
    }

    const pair = document.createElement("span");
    pair.className = "chord-pair";

    const chordEl = document.createElement("span");
    chordEl.className = "chord-tag";
    chordEl.textContent = chordName;

    const textEl = document.createElement("span");
    textEl.className = "chord-text";
    textEl.textContent = nextChar;

    pair.appendChild(chordEl);
    pair.appendChild(textEl);
    container.appendChild(pair);
  }

  if (!hasBracket) {
    container.textContent = line;
    return container;
  }

  if (lastIndex < line.length) {
    const tail = document.createElement("span");
    tail.className = "chord-text";
    tail.textContent = line.slice(lastIndex);
    container.appendChild(tail);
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

export function initLiveTab() {
  const viewport = document.getElementById("lyrics-viewport");
  const content = document.getElementById("lyrics-content");
  const titleEl = document.getElementById("current-song-title");
  const speedLabel = document.getElementById("speed-label");
  const statusBar = document.getElementById("scroll-status-bar");
  const statusText = document.getElementById("scroll-status-text");

  const btnOpenSongs = document.getElementById("btn-open-songs");
  const btnSpeedDown = document.getElementById("btn-speed-down");
  const btnSpeedUp = document.getElementById("btn-speed-up");
  const btnSpeedSave = document.getElementById("btn-speed-save");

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
  let scrollSpeed = 35;
  let isScrolling = false;
  let rafId = null;
  let lastFrameTs = 0;
  let scrollAccumulator = 0;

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
    scrollSpeed = Math.max(5, Math.min(200, Math.round(Number(nextSpeed) || 35)));
    speedLabel.textContent = String(scrollSpeed);
    updateScrollUi();
  }

  btnSpeedDown.addEventListener("click", () => setSpeed(scrollSpeed - 5));
  btnSpeedUp.addEventListener("click", () => setSpeed(scrollSpeed + 5));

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
    setSpeed(currentSong.speed ?? 35);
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
      speed: Number(editSpeedInput.value) || 35,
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
  };
}
