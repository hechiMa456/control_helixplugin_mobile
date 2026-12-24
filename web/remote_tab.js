const MIN_ZOOM = 1.0;
const MAX_ZOOM = 4.0;
const POINTER_DOWN_DELAY_MS = 60;
const DOUBLE_TAP_MAX_MS = 360;
const DOUBLE_TAP_MAX_DIST_PX = 24;

export function initRemoteTab({
  sendPointer,
  sendRightClick,
  sendShiftClick = () => {},
  sendDoubleClick = () => {},
  sendText = () => {},
  sendKey = () => {},
  sendSetRemoteMode = () => {},
  sendOpenEffectBrowser = () => {},
  sendAlignWindow,
  sendRestartStadium,
}) {
  const stage = document.getElementById("remote-stage");
  const canvas = document.getElementById("remote-canvas");
  const placeholder = document.getElementById("remote-placeholder");
  const ctx = canvas.getContext("2d", { alpha: false });

  const modeBtn = document.getElementById("btn-remote-mode");
  const doubleClickBtn = document.getElementById("btn-double-click");
  const rightClickBtn = document.getElementById("btn-right-click");
  const shiftClickBtn = document.getElementById("btn-shift-click");
  const keyboardBtn = document.getElementById("btn-remote-keyboard");
  const keyboardInput = document.getElementById("remote-keyboard-input");
  const specialKeysBtn = document.getElementById("btn-special-keys");
  const specialKeysBar = document.getElementById("remote-keys-bar");
  const alignBtn = document.getElementById("btn-align-window");
  const restartBtn = document.getElementById("btn-restart-stadium");
  const openBrowserBtn = document.getElementById("btn-open-effect-browser");

  let isActive = false;
  let remoteMode = "app"; // "app" | "desktop"
  let armedMode = "none"; // "none" | "right" | "shift" | "double"
  let specialKeysOpen = false;
  let lastQuickTap = null; // { at, clientX, clientY, nx, ny }
  let zoom = 1.0;
  let panX = 0; // CSS px offset from centered image
  let panY = 0;

  let sourceWidth = 985;
  let sourceHeight = 1033;
  let latestBitmap = null;
  let decoding = false;

  // Multi-touch state: pointerId -> { clientX, clientY }
  const activePointers = new Map();
  let controlPointerId = null;
  let pendingDownTimer = null;
  let pendingDownCoords = null; // { nx, ny }
  let pcDragging = false;
  let lastSentCoords = { nx: 0.5, ny: 0.5 };
  let lastMoveSentAt = 0;

  // Pinch / 2-finger pan state
  let inPinchGesture = false;
  let pinchStartDist = 1;
  let pinchStartZoom = 1.0;
  let pinchStartRelX = 0;
  let pinchStartRelY = 0;

  function resizeCanvas() {
    const rect = stage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    draw();
  }

  function getImageTransform() {
    const stageW = stage.clientWidth || 1;
    const stageH = stage.clientHeight || 1;
    const imgW = latestBitmap ? latestBitmap.width : sourceWidth;
    const imgH = latestBitmap ? latestBitmap.height : sourceHeight;

    const baseScale = Math.min(stageW / imgW, stageH / imgH);
    const drawW = imgW * baseScale * zoom;
    const drawH = imgH * baseScale * zoom;

    const maxPanX = Math.max(0, (drawW - stageW) / 2);
    const maxPanY = Math.max(0, (drawH - stageH) / 2);
    panX = Math.max(-maxPanX, Math.min(maxPanX, panX));
    panY = Math.max(-maxPanY, Math.min(maxPanY, panY));

    const drawX = (stageW - drawW) / 2 + panX;
    const drawY = (stageH - drawH) / 2 + panY;
    return { stageW, stageH, drawX, drawY, drawW, drawH };
  }

  function draw() {
    const dpr = window.devicePixelRatio || 1;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const stageW = stage.clientWidth || 1;
    const stageH = stage.clientHeight || 1;

    ctx.fillStyle = "#05070a";
    ctx.fillRect(0, 0, stageW, stageH);

    if (!latestBitmap) return;
    const { drawX, drawY, drawW, drawH } = getImageTransform();
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "medium";
    ctx.drawImage(latestBitmap, drawX, drawY, drawW, drawH);
  }

  function clientToNormalized(clientX, clientY) {
    const rect = canvas.getBoundingClientRect();
    const cx = clientX - rect.left;
    const cy = clientY - rect.top;
    const { drawX, drawY, drawW, drawH } = getImageTransform();

    const nx = Math.max(0, Math.min(1, (cx - drawX) / Math.max(1, drawW)));
    const ny = Math.max(0, Math.min(1, (cy - drawY) / Math.max(1, drawH)));
    return { nx, ny };
  }

  function setArmedMode(mode) {
    armedMode = mode === "right" || mode === "shift" || mode === "double" ? mode : "none";
    if (doubleClickBtn) {
      const on = armedMode === "double";
      doubleClickBtn.classList.toggle("armed", on);
      doubleClickBtn.setAttribute("aria-pressed", String(on));
    }
    if (rightClickBtn) {
      const on = armedMode === "right";
      rightClickBtn.classList.toggle("armed", on);
      rightClickBtn.setAttribute("aria-pressed", String(on));
    }
    if (shiftClickBtn) {
      const on = armedMode === "shift";
      shiftClickBtn.classList.toggle("armed", on);
      shiftClickBtn.setAttribute("aria-pressed", String(on));
    }
  }

  function setSpecialKeysOpen(open) {
    specialKeysOpen = Boolean(open);
    if (specialKeysBar) {
      specialKeysBar.classList.toggle("hidden", !specialKeysOpen);
    }
    if (specialKeysBtn) {
      specialKeysBtn.classList.toggle("armed", specialKeysOpen);
      specialKeysBtn.setAttribute("aria-pressed", String(specialKeysOpen));
    }
    if (isActive) {
      requestAnimationFrame(resizeCanvas);
    }
  }

  function setRemoteModeUi(mode) {
    const next = mode === "desktop" ? "desktop" : "app";
    const changed = next !== remoteMode;
    remoteMode = next;
    const isDesktop = remoteMode === "desktop";
    if (modeBtn) {
      modeBtn.textContent = isDesktop ? "全体" : "アプリ";
      modeBtn.classList.toggle("is-desktop", isDesktop);
      modeBtn.setAttribute("aria-pressed", String(isDesktop));
    }
    if (alignBtn) {
      alignBtn.disabled = isDesktop;
    }
    syncOpenBrowserDisabled();
    if (changed) {
      zoom = 1.0;
      panX = 0;
      panY = 0;
      lastQuickTap = null;
      if (isActive) draw();
    }
  }

  function cancelPendingDown() {
    if (pendingDownTimer !== null) {
      clearTimeout(pendingDownTimer);
      pendingDownTimer = null;
    }
    pendingDownCoords = null;
  }

  function releasePcIfDragging() {
    if (pcDragging) {
      sendPointer("pointer_up", lastSentCoords.nx, lastSentCoords.ny);
      pcDragging = false;
    }
  }

  function beginPinch() {
    const pts = Array.from(activePointers.values());
    if (pts.length < 2) return;
    const [p1, p2] = pts;
    const rect = canvas.getBoundingClientRect();
    const stageW = stage.clientWidth || 1;
    const stageH = stage.clientHeight || 1;

    const midX = (p1.clientX + p2.clientX) / 2 - rect.left;
    const midY = (p1.clientY + p2.clientY) / 2 - rect.top;
    pinchStartDist = Math.max(10, Math.hypot(p2.clientX - p1.clientX, p2.clientY - p1.clientY));
    pinchStartZoom = zoom;
    // Anchor the image point currently under the two-finger midpoint
    pinchStartRelX = midX - stageW / 2 - panX;
    pinchStartRelY = midY - stageH / 2 - panY;
  }

  function updatePinch() {
    const pts = Array.from(activePointers.values());
    if (pts.length < 2) return;
    const [p1, p2] = pts;
    const rect = canvas.getBoundingClientRect();
    const stageW = stage.clientWidth || 1;
    const stageH = stage.clientHeight || 1;

    const curMidX = (p1.clientX + p2.clientX) / 2 - rect.left;
    const curMidY = (p1.clientY + p2.clientY) / 2 - rect.top;
    const curDist = Math.max(10, Math.hypot(p2.clientX - p1.clientX, p2.clientY - p1.clientY));

    const nextZoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, pinchStartZoom * (curDist / pinchStartDist)));
    const ratio = nextZoom / Math.max(0.01, pinchStartZoom);

    zoom = nextZoom;
    if (zoom <= 1.005) {
      zoom = 1.0;
      panX = 0;
      panY = 0;
    } else {
      panX = curMidX - stageW / 2 - pinchStartRelX * ratio;
      panY = curMidY - stageH / 2 - pinchStartRelY * ratio;
    }
    draw();
  }

  if (modeBtn) {
    modeBtn.addEventListener("click", () => {
      const next = remoteMode === "desktop" ? "app" : "desktop";
      setArmedMode("none");
      releasePcIfDragging();
      setRemoteModeUi(next);
      sendSetRemoteMode(next);
    });
  }

  if (doubleClickBtn) {
    doubleClickBtn.addEventListener("click", () => {
      setArmedMode(armedMode === "double" ? "none" : "double");
    });
  }

  if (rightClickBtn) {
    rightClickBtn.addEventListener("click", () => {
      setArmedMode(armedMode === "right" ? "none" : "right");
    });
  }

  if (shiftClickBtn) {
    shiftClickBtn.addEventListener("click", () => {
      setArmedMode(armedMode === "shift" ? "none" : "shift");
    });
  }

  if (specialKeysBtn && specialKeysBar) {
    specialKeysBtn.addEventListener("mousedown", (e) => e.preventDefault());
    specialKeysBtn.addEventListener("click", () => {
      setSpecialKeysOpen(!specialKeysOpen);
    });
    specialKeysBar.querySelectorAll("[data-key]").forEach((btn) => {
      btn.addEventListener("mousedown", (e) => e.preventDefault());
      btn.addEventListener("click", () => {
        const key = btn.getAttribute("data-key");
        if (key) sendKey(key);
      });
    });
  }

  // Real-time ASCII keyboard bridge (sentinel space ensures Backspace works even when empty)
  const KB_SENTINEL = " ";
  const KB_SHRINK_THRESHOLD_PX = 100;
  const KB_RESTORE_TOLERANCE_PX = 60;
  let kbActive = false;
  let kbComposing = false;
  let kbSentState = KB_SENTINEL;
  let kbClosingByEnter = false;
  let kbViewportBaseline = 0;
  let kbOpenWidth = 0;
  let kbSawShrink = false;

  function getViewportHeight() {
    return window.visualViewport ? window.visualViewport.height : window.innerHeight;
  }

  function getViewportWidth() {
    return window.visualViewport ? window.visualViewport.width : window.innerWidth;
  }

  function filterAsciiWithSentinel(raw) {
    let s = String(raw || "");
    if (s.startsWith(KB_SENTINEL)) {
      s = s.slice(1);
    } else if (s.endsWith(KB_SENTINEL)) {
      s = s.slice(0, -1);
    }
    return KB_SENTINEL + s.replace(/[^\x20-\x7E]/g, "");
  }

  function resetKeyboardSentinel() {
    if (!keyboardInput) return;
    keyboardInput.value = KB_SENTINEL;
    kbSentState = KB_SENTINEL;
    try {
      keyboardInput.setSelectionRange(1, 1);
    } catch {
      // ignore if browser disallows selection update
    }
  }

  function setKeyboardButtonState(active) {
    kbActive = Boolean(active);
    if (keyboardBtn) {
      keyboardBtn.classList.toggle("armed", kbActive);
      keyboardBtn.setAttribute("aria-pressed", String(kbActive));
    }
  }

  function syncKeyboardDiff(rawValue) {
    // Pure Backspace deletes the sentinel itself -> value becomes ""
    if (rawValue === "") {
      if (kbSentState.length > 1) {
        for (let i = 0; i < kbSentState.length - 1; i++) {
          sendKey("backspace");
        }
      }
      sendKey("backspace");
      kbSentState = KB_SENTINEL;
      return;
    }

    const next = filterAsciiWithSentinel(rawValue);
    let prefix = 0;
    const minLen = Math.min(kbSentState.length, next.length);
    while (prefix < minLen && kbSentState[prefix] === next[prefix]) {
      prefix += 1;
    }
    const deletions = kbSentState.length - prefix;
    const insertions = next.slice(prefix);

    for (let i = 0; i < deletions; i++) {
      sendKey("backspace");
    }
    if (insertions) {
      sendText(insertions);
    }
    kbSentState = next;
  }

  function closeRemoteKeyboard() {
    kbComposing = false;
    kbSawShrink = false;
    setKeyboardButtonState(false);
    if (keyboardInput) {
      resetKeyboardSentinel();
      keyboardInput.blur();
    }
  }

  function checkAndroidKeyboardDismissed() {
    if (!kbActive) return;
    const curW = getViewportWidth();
    const curH = getViewportHeight();
    if (Math.abs(curW - kbOpenWidth) > 40) {
      kbOpenWidth = curW;
      kbViewportBaseline = Math.max(curH, kbViewportBaseline);
      return;
    }
    const delta = kbViewportBaseline - curH;
    if (delta >= KB_SHRINK_THRESHOLD_PX) {
      kbSawShrink = true;
    } else if (kbSawShrink && delta <= KB_RESTORE_TOLERANCE_PX) {
      // Android "hide keyboard" down-arrow restores viewport without firing blur
      closeRemoteKeyboard();
    }
  }

  function onViewportResize() {
    checkAndroidKeyboardDismissed();
    if (isActive) {
      resizeCanvas();
    }
  }

  if (keyboardBtn && keyboardInput) {
    resetKeyboardSentinel();
    // Prevent focus theft on press so clicking the button while active toggles it closed cleanly
    keyboardBtn.addEventListener("mousedown", (e) => e.preventDefault());
    keyboardBtn.addEventListener("click", () => {
      if (kbActive) {
        closeRemoteKeyboard();
      } else {
        setArmedMode("none");
        kbClosingByEnter = false;
        kbViewportBaseline = getViewportHeight();
        kbOpenWidth = getViewportWidth();
        kbSawShrink = false;
        resetKeyboardSentinel();
        setKeyboardButtonState(true);
        keyboardInput.focus({ preventScroll: true });
        try {
          keyboardInput.setSelectionRange(1, 1);
        } catch {
          // ignore
        }
      }
    });

    keyboardInput.addEventListener("focus", () => {
      setKeyboardButtonState(true);
    });

    keyboardInput.addEventListener("blur", () => {
      kbComposing = false;
      kbClosingByEnter = false;
      kbSawShrink = false;
      setKeyboardButtonState(false);
      resetKeyboardSentinel();
    });

    keyboardInput.addEventListener("compositionstart", () => {
      kbComposing = true;
    });

    keyboardInput.addEventListener("compositionend", () => {
      kbComposing = false;
      if (kbClosingByEnter) return;
      syncKeyboardDiff(keyboardInput.value);
      resetKeyboardSentinel();
    });

    keyboardInput.addEventListener("input", () => {
      if (kbClosingByEnter) return;
      const val = keyboardInput.value;
      syncKeyboardDiff(val);
      if (!kbComposing || val === "") {
        resetKeyboardSentinel();
      }
    });

    keyboardInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.keyCode === 13) {
        e.preventDefault();
        kbClosingByEnter = true;
        sendKey("enter");
        closeRemoteKeyboard();
      }
    });
  }

  alignBtn.addEventListener("click", () => {
    sendAlignWindow();
  });

  if (restartBtn) {
    restartBtn.addEventListener("click", () => {
      if (confirm("Helix Stadium Native を再起動しますか？")) {
        sendRestartStadium();
      }
    });
  }

  let openBrowserAllowed = true;
  let openBrowserBusy = false;

  function syncOpenBrowserDisabled() {
    if (!openBrowserBtn) return;
    openBrowserBtn.disabled = remoteMode === "desktop" || !openBrowserAllowed || openBrowserBusy;
  }

  if (openBrowserBtn) {
    openBrowserBtn.addEventListener("click", () => {
      if (openBrowserBtn.disabled) return;
      setArmedMode("none");
      openBrowserBusy = true;
      syncOpenBrowserDisabled();
      sendOpenEffectBrowser();
      setTimeout(() => {
        openBrowserBusy = false;
        syncOpenBrowserDisabled();
      }, 450);
    });
  }

  // Keep soft keyboard open while tapping/dragging/pinching the remote canvas
  canvas.addEventListener("mousedown", (e) => {
    if (isActive && e.button === 0) e.preventDefault();
  });

  canvas.addEventListener("pointerdown", (e) => {
    if (!isActive) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    e.preventDefault();

    activePointers.set(e.pointerId, { clientX: e.clientX, clientY: e.clientY });
    try {
      canvas.setPointerCapture(e.pointerId);
    } catch {
      // ignore
    }

    if (activePointers.size >= 2) {
      // Transition into 2-finger pinch/pan: cancel pending click or active PC drag
      cancelPendingDown();
      releasePcIfDragging();
      setArmedMode("none");
      controlPointerId = null;
      inPinchGesture = true;
      beginPinch();
      return;
    }

    // First finger down
    if (inPinchGesture) return;
    controlPointerId = e.pointerId;

    if (armedMode !== "none") {
      return;
    }

    // Delay pointer_down briefly (60ms) so a 2nd finger for pinch cancels the click cleanly
    const coords = clientToNormalized(e.clientX, e.clientY);
    cancelPendingDown();
    pendingDownCoords = coords;
    lastSentCoords = coords;
    pendingDownTimer = setTimeout(() => {
      pendingDownTimer = null;
      if (inPinchGesture || controlPointerId !== e.pointerId || !pendingDownCoords) {
        pendingDownCoords = null;
        return;
      }
      const { nx, ny } = pendingDownCoords;
      pendingDownCoords = null;
      lastSentCoords = { nx, ny };
      sendPointer("pointer_down", nx, ny);
      pcDragging = true;
    }, POINTER_DOWN_DELAY_MS);
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!isActive || !activePointers.has(e.pointerId)) return;
    activePointers.set(e.pointerId, { clientX: e.clientX, clientY: e.clientY });

    if (inPinchGesture) {
      if (activePointers.size >= 2) {
        updatePinch();
      }
      return;
    }

    if (e.pointerId !== controlPointerId || armedMode !== "none") return;

    const coords = clientToNormalized(e.clientX, e.clientY);
    if (pendingDownTimer !== null) {
      // Keep latest coords while still within the 60ms debounce window
      pendingDownCoords = coords;
      return;
    }

    if (!pcDragging) return;
    const now = performance.now();
    if (now - lastMoveSentAt >= 18) {
      lastMoveSentAt = now;
      lastSentCoords = coords;
      sendPointer("pointer_move", coords.nx, coords.ny);
    }
  });

  function handlePointerEnd(e, isCancel) {
    activePointers.delete(e.pointerId);

    if (inPinchGesture) {
      if (activePointers.size === 0) {
        inPinchGesture = false;
      }
      return;
    }

    if (e.pointerId !== controlPointerId) return;
    controlPointerId = null;

    if (armedMode !== "none") {
      const mode = armedMode;
      setArmedMode("none");
      lastQuickTap = null;
      if (!isCancel) {
        const { nx, ny } = clientToNormalized(e.clientX, e.clientY);
        if (mode === "right") {
          sendRightClick(nx, ny);
        } else if (mode === "shift") {
          sendShiftClick(nx, ny);
        } else if (mode === "double") {
          sendDoubleClick(nx, ny);
        }
      }
      return;
    }

    if (pendingDownTimer !== null) {
      const start = pendingDownCoords || clientToNormalized(e.clientX, e.clientY);
      cancelPendingDown();
      if (!isCancel) {
        // Quick tap completed within 60ms -> send crisp click.
        // If this is a fast 2nd tap near the 1st tap, snap to the 1st tap's exact coords
        // so Windows reliably registers a native double-click without jitter.
        const now = performance.now();
        const end = clientToNormalized(e.clientX, e.clientY);
        if (
          lastQuickTap &&
          now - lastQuickTap.at <= DOUBLE_TAP_MAX_MS &&
          Math.hypot(e.clientX - lastQuickTap.clientX, e.clientY - lastQuickTap.clientY) <= DOUBLE_TAP_MAX_DIST_PX
        ) {
          sendPointer("pointer_down", lastQuickTap.nx, lastQuickTap.ny);
          sendPointer("pointer_up", lastQuickTap.nx, lastQuickTap.ny);
          lastQuickTap = null;
        } else {
          sendPointer("pointer_down", start.nx, start.ny);
          sendPointer("pointer_up", end.nx, end.ny);
          lastQuickTap = { at: now, clientX: e.clientX, clientY: e.clientY, nx: start.nx, ny: start.ny };
        }
      }
      return;
    }

    if (pcDragging) {
      const end = clientToNormalized(e.clientX, e.clientY);
      sendPointer("pointer_up", end.nx, end.ny);
      pcDragging = false;
      lastQuickTap = null;
    }
  }

  canvas.addEventListener("pointerup", (e) => handlePointerEnd(e, false));
  canvas.addEventListener("pointercancel", (e) => handlePointerEnd(e, true));

  async function onFrame(blob) {
    if (!isActive || decoding) return;
    decoding = true;
    try {
      const bmp = await createImageBitmap(blob);
      if (!isActive) {
        bmp.close();
        return;
      }
      if (latestBitmap) {
        latestBitmap.close();
      }
      latestBitmap = bmp;
      placeholder.classList.add("hidden");
      draw();
    } catch {
      // ignore decode error on corrupted/aborted frame
    } finally {
      decoding = false;
    }
  }

  function setSourceSize(w, h) {
    if (w > 0 && h > 0) {
      sourceWidth = w;
      sourceHeight = h;
      if (isActive) draw();
    }
  }

  function onActivate() {
    isActive = true;
    placeholder.classList.toggle("hidden", Boolean(latestBitmap));
    requestAnimationFrame(resizeCanvas);
  }

  function onDeactivate() {
    isActive = false;
    activePointers.clear();
    controlPointerId = null;
    inPinchGesture = false;
    cancelPendingDown();
    setArmedMode("none");
    closeRemoteKeyboard();
    releasePcIfDragging();
  }

  function setRestarting(restarting) {
    if (!restartBtn) return;
    restartBtn.disabled = Boolean(restarting);
    restartBtn.textContent = restarting ? "再起動中..." : "再起動";
  }

  function setTargetKind(kind) {
    openBrowserAllowed = !(kind && kind !== "main");
    syncOpenBrowserDisabled();
  }

  return {
    onFrame,
    setSourceSize,
    onActivate,
    onDeactivate,
    onViewportResize,
    setRestarting,
    setTargetKind,
    setRemoteMode: setRemoteModeUi,
  };
}
