export function initRemoteTab({ sendPointer, sendAlignWindow }) {
  const stage = document.getElementById("remote-stage");
  const canvas = document.getElementById("remote-canvas");
  const placeholder = document.getElementById("remote-placeholder");
  const ctx = canvas.getContext("2d", { alpha: false });

  const zoomButtons = Array.from(document.querySelectorAll(".zoom-btn"));
  const modeBtn = document.getElementById("btn-remote-mode");
  const alignBtn = document.getElementById("btn-align-window");

  let isActive = false;
  let mode = "control"; // "control" | "pan"
  let zoom = 1.0;
  let panX = 0; // CSS px offset from centered image
  let panY = 0;

  let sourceWidth = 875;
  let sourceHeight = 975;
  let latestBitmap = null;
  let decoding = false;

  let activePointerId = null;
  let lastPanClientX = 0;
  let lastPanClientY = 0;
  let lastMoveSentAt = 0;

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

  function setZoom(nextZoom) {
    zoom = Number(nextZoom) || 1.0;
    if (zoom <= 1.0) {
      panX = 0;
      panY = 0;
    }
    for (const btn of zoomButtons) {
      btn.classList.toggle("active", Number(btn.dataset.zoom) === zoom);
    }
    draw();
  }

  for (const btn of zoomButtons) {
    btn.addEventListener("click", () => setZoom(btn.dataset.zoom));
  }

  modeBtn.addEventListener("click", () => {
    mode = mode === "control" ? "pan" : "control";
    modeBtn.textContent = mode === "control" ? "操作モード" : "移動モード";
    modeBtn.classList.toggle("control-mode", mode === "control");
    modeBtn.classList.toggle("pan-mode", mode === "pan");
  });

  alignBtn.addEventListener("click", () => {
    sendAlignWindow();
  });

  canvas.addEventListener("pointerdown", (e) => {
    if (!isActive) return;
    if (e.pointerType === "mouse" && e.button !== 0) return;
    if (activePointerId !== null) return; // Enforce 1-finger interaction only

    activePointerId = e.pointerId;
    try {
      canvas.setPointerCapture(e.pointerId);
    } catch {
      // ignore
    }

    if (mode === "pan") {
      lastPanClientX = e.clientX;
      lastPanClientY = e.clientY;
    } else {
      const { nx, ny } = clientToNormalized(e.clientX, e.clientY);
      sendPointer("pointer_down", nx, ny);
    }
  });

  canvas.addEventListener("pointermove", (e) => {
    if (!isActive || e.pointerId !== activePointerId) return;

    if (mode === "pan") {
      panX += e.clientX - lastPanClientX;
      panY += e.clientY - lastPanClientY;
      lastPanClientX = e.clientX;
      lastPanClientY = e.clientY;
      draw();
      return;
    }

    const now = performance.now();
    if (now - lastMoveSentAt >= 18) {
      lastMoveSentAt = now;
      const { nx, ny } = clientToNormalized(e.clientX, e.clientY);
      sendPointer("pointer_move", nx, ny);
    }
  });

  function finishPointer(e) {
    if (e.pointerId !== activePointerId) return;
    activePointerId = null;
    if (mode === "control") {
      const { nx, ny } = clientToNormalized(e.clientX, e.clientY);
      sendPointer("pointer_up", nx, ny);
    }
  }

  canvas.addEventListener("pointerup", finishPointer);
  canvas.addEventListener("pointercancel", finishPointer);

  window.addEventListener("resize", () => {
    if (isActive) resizeCanvas();
  });

  async function onFrame(blob) {
    if (!isActive || decoding) return;
    decoding = true;
    try {
      const bmp = await createImageBitmap(blob);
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
    if (activePointerId !== null && mode === "control") {
      sendPointer("pointer_up", 0.5, 0.5);
    }
    activePointerId = null;
  }

  return {
    onFrame,
    setSourceSize,
    onActivate,
    onDeactivate,
  };
}
