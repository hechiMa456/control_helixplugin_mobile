const MIN_ZOOM = 1.0;
const MAX_ZOOM = 4.0;
const POINTER_DOWN_DELAY_MS = 60;

export function initRemoteTab({
  sendPointer,
  sendRightClick,
  sendShiftClick = () => {},
  sendOpenEffectBrowser = () => {},
  sendAlignWindow,
  sendRestartStadium,
}) {
  const stage = document.getElementById("remote-stage");
  const canvas = document.getElementById("remote-canvas");
  const placeholder = document.getElementById("remote-placeholder");
  const ctx = canvas.getContext("2d", { alpha: false });

  const rightClickBtn = document.getElementById("btn-right-click");
  const shiftClickBtn = document.getElementById("btn-shift-click");
  const alignBtn = document.getElementById("btn-align-window");
  const restartBtn = document.getElementById("btn-restart-stadium");
  const openBrowserBtn = document.getElementById("btn-open-effect-browser");

  let isActive = false;
  let armedMode = "none"; // "none" | "right" | "shift"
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
    armedMode = mode === "right" || mode === "shift" ? mode : "none";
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
    openBrowserBtn.disabled = !openBrowserAllowed || openBrowserBusy;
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

  canvas.addEventListener("pointerdown", (e) => {
    if (!isActive) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;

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
      if (!isCancel) {
        const { nx, ny } = clientToNormalized(e.clientX, e.clientY);
        if (mode === "right") {
          sendRightClick(nx, ny);
        } else if (mode === "shift") {
          sendShiftClick(nx, ny);
        }
      }
      return;
    }

    if (pendingDownTimer !== null) {
      const start = pendingDownCoords || clientToNormalized(e.clientX, e.clientY);
      cancelPendingDown();
      if (!isCancel) {
        // Quick tap completed within 60ms -> send crisp click
        const end = clientToNormalized(e.clientX, e.clientY);
        sendPointer("pointer_down", start.nx, start.ny);
        sendPointer("pointer_up", end.nx, end.ny);
      }
      return;
    }

    if (pcDragging) {
      const end = clientToNormalized(e.clientX, e.clientY);
      sendPointer("pointer_up", end.nx, end.ny);
      pcDragging = false;
    }
  }

  canvas.addEventListener("pointerup", (e) => handlePointerEnd(e, false));
  canvas.addEventListener("pointercancel", (e) => handlePointerEnd(e, true));

  window.addEventListener("resize", () => {
    if (isActive) resizeCanvas();
  });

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
    setRestarting,
    setTargetKind,
  };
}
