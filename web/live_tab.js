const STORAGE_KEY_LAST_SONG = "helix_ctrl_last_song_id";

const MIN_SPEED = 5;
const MAX_SPEED = 20;
const DEFAULT_SPEED = 10;
const SPEED_STEP = 1;
const MIN_CHORD_GAP_PX = 5;

const FURIGANA_CONTENT_RE = /^[ぁ-んァ-ヶー0-9拍\s]+$/;

function isBarOnlyBracket(chordName) {
  return /^\|+$/.test(chordName.trim());
}

/**
 * Parse a ChordWiki line into tokens:
 * - { type: "chord", value: "G#m7" }
 * - { type: "char", value: "あ" } (single UTF-16 code unit / code point safe)
 * Bracket tokens containing only bar lines like [|] are kept as lyric characters.
 */
function tokenizeChordWikiLine(line) {
  const tokens = [];
  const regex = /\[([^\]]+)\]/g;
  let lastIndex = 0;
  let match;
  let hasChord = false;

  const pushChars = (str) => {
    for (const ch of str) {
      tokens.push({ type: "char", value: ch });
    }
  };

  while ((match = regex.exec(line)) !== null) {
    if (match.index > lastIndex) {
      pushChars(line.slice(lastIndex, match.index));
    }
    const rawChord = match[1].trim();
    if (!rawChord) {
      lastIndex = regex.lastIndex;
      continue;
    }
    if (isBarOnlyBracket(rawChord)) {
      pushChars(rawChord);
    } else {
      hasChord = true;
      tokens.push({ type: "chord", value: rawChord });
    }
    lastIndex = regex.lastIndex;
  }

  if (lastIndex < line.length) {
    pushChars(line.slice(lastIndex));
  }

  return { tokens, hasChord };
}

/**
 * Build a flat stream of render units:
 * Each unit is either:
 * - { kind: "bar", char: "|", chords: [...] }
 * - { kind: "glyph", char: "あ", chords: [...], group: null | "word" | "furigana" | "rhythm" }
 * - { kind: "orphan-chord", chords: [...] } (consecutive chords with no lyric char between, or trailing chord)
 *
 * Notice: NEVER drops any lyric character (including l, I, |).
 */
function buildRenderUnits(tokens) {
  const units = [];
  let pendingChords = [];

  for (const tok of tokens) {
    if (tok.type === "chord") {
      pendingChords.push(tok.value);
      continue;
    }
    const ch = tok.value;
    if (ch === "|") {
      // Bar line stays visually distinct as a divider; if a chord immediately precedes |,
      // anchor the chord onto the bar line without discarding either symbol.
      units.push({ kind: "bar", char: "|", chords: pendingChords });
      pendingChords = [];
    } else {
      units.push({ kind: "glyph", char: ch, chords: pendingChords, groupId: -1, groupType: null });
      pendingChords = [];
    }
  }

  if (pendingChords.length > 0) {
    units.push({ kind: "orphan-chord", char: "\u00a0", chords: pendingChords, groupId: -1, groupType: null });
  }

  // Mark short parenthesized furigana spans: (せ[G#m7]ま), (た[F#m7]いくつ), (2拍), etc.
  let nextGroupId = 1;
  for (let i = 0; i < units.length; i++) {
    if (units[i].kind !== "glyph" || units[i].char !== "(") continue;
    let closeIdx = -1;
    let inner = "";
    for (let j = i + 1; j < units.length; j++) {
      const u = units[j];
      if (u.kind !== "glyph") break;
      if (u.char === ")") {
        closeIdx = j;
        break;
      }
      if (u.char === "(") break;
      inner += u.char;
      if (inner.length > 10) break;
    }
    if (closeIdx > i + 1 && FURIGANA_CONTENT_RE.test(inner)) {
      const gid = nextGroupId++;
      for (let k = i; k <= closeIdx; k++) {
        units[k].groupId = gid;
        units[k].groupType = "furigana";
      }
      i = closeIdx;
    }
  }

  // Mark ASCII word runs (so English words like "remember", "shall", "wanna", "lalala" never split mid-word)
  const isWordChar = (ch) => /[A-Za-z0-9'’]/.test(ch);
  for (let i = 0; i < units.length; i++) {
    const u = units[i];
    if (u.kind !== "glyph" || u.groupType !== null || !isWordChar(u.char)) continue;
    let end = i;
    while (end + 1 < units.length) {
      const nxt = units[end + 1];
      if (nxt.kind === "glyph" && nxt.groupType === null && isWordChar(nxt.char)) {
        end++;
      } else if (
        nxt.kind === "glyph" &&
        nxt.groupType === null &&
        nxt.char === "-" &&
        end + 2 < units.length &&
        units[end + 2].kind === "glyph" &&
        units[end + 2].groupType === null &&
        isWordChar(units[end + 2].char)
      ) {
        // Keep hyphenated words like "well-known" together
        end += 2;
      } else {
        break;
      }
    }
    if (end > i) {
      const gid = nextGroupId++;
      for (let k = i; k <= end; k++) {
        units[k].groupId = gid;
        units[k].groupType = "word";
      }
    }
    i = end;
  }

  // Mark rhythm/beat notation runs (-, >) outside words and furigana
  const isRhythmChar = (ch) => ch === "-" || ch === ">";
  for (let i = 0; i < units.length; i++) {
    const u = units[i];
    if (u.kind !== "glyph" || u.groupType !== null || !isRhythmChar(u.char)) continue;
    let end = i;
    while (
      end + 1 < units.length &&
      units[end + 1].kind === "glyph" &&
      units[end + 1].groupType === null &&
      isRhythmChar(units[end + 1].char)
    ) {
      end++;
    }
    const len = end - i + 1;
    let hasGt = false;
    let hasChord = false;
    for (let k = i; k <= end; k++) {
      if (units[k].char === ">") hasGt = true;
      if (units[k].chords.length > 0) hasChord = true;
    }
    const prevIsBoundary = i === 0 || units[i - 1].kind === "bar" || /\s/.test(units[i - 1].char);
    const nextIsBoundary = end === units.length - 1 || units[end + 1].kind === "bar" || /\s/.test(units[end + 1].char);
    const isRhythm = len >= 2 || hasGt || hasChord || prevIsBoundary || nextIsBoundary;
    if (isRhythm) {
      const gid = nextGroupId++;
      for (let k = i; k <= end; k++) {
        units[k].groupId = gid;
        units[k].groupType = "rhythm";
      }
    }
    i = end;
  }

  return units;
}

function appendUnitEl(parent, unit) {
  const hasChords = unit.chords && unit.chords.length > 0;
  if (!hasChords) {
    if (unit.kind === "bar") {
      const bar = document.createElement("span");
      bar.className = "bar-line";
      bar.textContent = "|";
      parent.appendChild(bar);
    } else {
      parent.appendChild(document.createTextNode(unit.char));
    }
    return;
  }

  // Multiple consecutive chords (rare) join cleanly with a space on the tag
  const chordLabel = unit.chords.join(" ");
  const anchor = document.createElement("span");
  anchor.className = unit.kind === "orphan-chord" ? "chord-anchor empty-anchor" : "chord-anchor";

  const tag = document.createElement("span");
  tag.className = "chord-tag";
  tag.textContent = chordLabel;
  anchor.appendChild(tag);

  if (unit.kind === "bar") {
    const bar = document.createElement("span");
    bar.className = "bar-line";
    bar.textContent = "|";
    anchor.appendChild(bar);
  } else {
    anchor.appendChild(document.createTextNode(unit.char));
  }

  parent.appendChild(anchor);
}

function renderChordWikiLine(line) {
  const { tokens, hasChord } = tokenizeChordWikiLine(line);
  const units = buildRenderUnits(tokens);

  const container = document.createElement("div");
  container.className = hasChord ? "lyric-line inline-chord-line" : "lyric-line plain-line";

  let i = 0;
  while (i < units.length) {
    const u = units[i];
    if (u.groupId > 0) {
      const gid = u.groupId;
      const wrapper = document.createElement("span");
      if (u.groupType === "furigana") {
        wrapper.className = "furigana";
      } else if (u.groupType === "word") {
        wrapper.className = "nobreak";
      } else if (u.groupType === "rhythm") {
        wrapper.className = "rhythm-mark";
      }
      while (i < units.length && units[i].groupId === gid) {
        appendUnitEl(wrapper, units[i]);
        i++;
      }
      container.appendChild(wrapper);
    } else {
      appendUnitEl(container, u);
      i++;
    }
  }

  return container;
}

/**
 * Resolve horizontal collisions between consecutive chord tags on the same visual line
 * by adding the minimal margin-left needed ONLY where two chord labels would touch/overlap.
 * Words and Japanese phrases stay completely intact everywhere else.
 */
function resolveChordCollisions(rootEl) {
  if (!rootEl) return;
  const lines = rootEl.querySelectorAll(".lyric-line.inline-chord-line");
  for (const line of lines) {
    const anchors = line.querySelectorAll(".chord-anchor");
    if (anchors.length === 0) continue;

    for (const anchor of anchors) {
      anchor.style.marginLeft = "";
    }
    if (anchors.length < 2) continue;

    // Skip lines that are hidden (0 rect)
    const lineRect = line.getBoundingClientRect();
    if (lineRect.width <= 0) continue;

    let prevTagRect = null;
    for (const anchor of anchors) {
      const tag = anchor.querySelector(".chord-tag");
      if (!tag) continue;
      let tagRect = tag.getBoundingClientRect();
      if (tagRect.width <= 0) continue;

      if (prevTagRect && Math.abs(tagRect.top - prevTagRect.top) < 12) {
        const needed = prevTagRect.right + MIN_CHORD_GAP_PX - tagRect.left;
        if (needed > 0.5) {
          const prevTop = tagRect.top;
          anchor.style.marginLeft = `${Math.ceil(needed)}px`;
          tagRect = tag.getBoundingClientRect();
          // If adding margin pushed this anchor onto a new visual line, clear the stray indent
          if (Math.abs(tagRect.top - prevTop) >= 12) {
            anchor.style.marginLeft = "";
            tagRect = tag.getBoundingClientRect();
          }
        }
      }
      prevTagRect = tagRect;
    }
  }
}

function renderChordLyrics(body, targetEl) {
  targetEl.innerHTML = "";
  const normalized = String(body || "")
    .replace(/\r\n/g, "\n")
    .replace(/\r/g, "\n");

  if (!normalized.trim()) {
    const empty = document.createElement("div");
    empty.className = "empty-lyrics-hint";
    empty.textContent = "「編集」をタップして ChordWiki 形式の歌詞・コードを入力してください";
    targetEl.appendChild(empty);
    return;
  }

  const lines = normalized.split("\n");
  let currentContainer = targetEl;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      const blank = document.createElement("div");
      blank.className = "lyric-line blank";
      currentContainer.appendChild(blank);
      continue;
    }

    if (/^\{(title|t|subtitle|st|artist):/i.test(trimmed)) {
      continue;
    }

    if (/^\{(?:soc|start_of_chorus)\}$/i.test(trimmed)) {
      const chorus = document.createElement("div");
      chorus.className = "chorus-block";
      targetEl.appendChild(chorus);
      currentContainer = chorus;
      continue;
    }

    if (/^\{(?:eoc|end_of_chorus)\}$/i.test(trimmed)) {
      currentContainer = targetEl;
      continue;
    }

    const commentMatch = trimmed.match(/^\{(?:comment|c|ci|comment_italic):\s*(.+?)\}$/i);
    if (commentMatch || trimmed.startsWith("#")) {
      const isItalic = Boolean(commentMatch && /^\{(?:ci|comment_italic):/i.test(trimmed));
      const wrap = document.createElement("div");
      wrap.className = "comment-wrap";
      const el = document.createElement("div");
      el.className = isItalic ? "lyric-line comment italic" : "lyric-line comment";
      el.textContent = commentMatch ? commentMatch[1] : trimmed.replace(/^#+\s*/, "");
      wrap.appendChild(el);
      currentContainer.appendChild(wrap);
      continue;
    }

    currentContainer.appendChild(renderChordWikiLine(rawLine));
  }

  resolveChordCollisions(targetEl);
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

  const btnLiveTuner = document.getElementById("btn-live-tuner");
  const btnOpenSongs = document.getElementById("btn-open-songs");
  const toolbarMetaInputs = document.getElementById("toolbar-meta-inputs");
  const toolbarScroll = tabLivePanel ? tabLivePanel.querySelector(".live-toolbar-scroll") : null;
  const btnSpeedDown = document.getElementById("btn-speed-down");
  const btnSpeedUp = document.getElementById("btn-speed-up");

  const tunerModal = document.getElementById("tuner-modal");
  const btnCloseTuner = document.getElementById("btn-close-tuner");
  const tunerStage = document.getElementById("tuner-stage");
  const tunerCanvas = document.getElementById("tuner-canvas");
  const tunerPlaceholder = document.getElementById("tuner-placeholder");
  const tunerCtx = tunerCanvas ? tunerCanvas.getContext("2d", { alpha: false }) : null;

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
    if (tunerOpen) resizeTunerCanvas();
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
    if (!lastSavedSnapshot) {
      const p = getEditorPayload();
      return Boolean(p.title || p.artist || p.body.trim());
    }
    const p = getEditorPayload();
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
      const savedSpeed = Math.max(
        MIN_SPEED,
        Math.min(MAX_SPEED, Math.round(Number(currentSong.speed ?? DEFAULT_SPEED) || DEFAULT_SPEED))
      );
      lastSavedSnapshot = {
        id: currentSong.id,
        title: (currentSong.title || "").trim(),
        artist: (currentSong.artist || "").trim(),
        speed: savedSpeed,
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
      await refreshSongList({ autoLoad: false });
      updateToolbarTitle();
      showStatusNotice("保存しました");
      return true;
    } catch {
      setEditorStatus("通信エラーで保存できませんでした");
      return false;
    } finally {
      isSaving = false;
    }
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

  async function loadSong(songId) {
    const res = await fetch(`/api/songs/${encodeURIComponent(songId)}`);
    if (!res.ok) return;
    const data = await res.json();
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
    const res = await fetch("/api/songs");
    if (!res.ok) return;
    const data = await res.json();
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
        const res = await fetch(`/api/songs/${encodeURIComponent(song.id)}`, { method: "DELETE" });
        if (!res.ok) return;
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
    setTunerOpen,
    setTunerSize,
    isTunerOpen: () => tunerOpen,
    onTunerFrame,
    onActivate: () => scheduleRelayoutChords(),
  };
}
