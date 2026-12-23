export function createTunerOverlay({
  btnLiveTuner,
  tunerModal,
  btnCloseTuner,
  tunerStage,
  tunerCanvas,
  tunerPlaceholder,
  onBeforeOpen = () => {},
  sendToggleTuner = () => {},
  sendTunerPointer = () => {},
} = {}) {
  const tunerCtx = tunerCanvas ? tunerCanvas.getContext("2d", { alpha: false }) : null;

  let tunerOpen = false;
  let tunerSrcW = 640;
  let tunerSrcH = 400;
  let tunerSizeLocked = false;
  let tunerBitmap = null;
  let tunerDecoding = false;
  let tunerPointerId = null;
  let tunerDragging = false;
  let tunerLastMoveAt = 0;
  let tunerLastNorm = { nx: 0.5, ny: 0.5 };

  function resize() {
    if (!tunerStage || !tunerCanvas) return;
    const rect = tunerStage.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(1, Math.round(rect.width * dpr));
    const h = Math.max(1, Math.round(rect.height * dpr));
    if (tunerCanvas.width !== w || tunerCanvas.height !== h) {
      tunerCanvas.width = w;
      tunerCanvas.height = h;
    }
    draw();
  }

  function getDrawRect() {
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

  function draw() {
    if (!tunerCtx || !tunerStage) return;
    const dpr = window.devicePixelRatio || 1;
    tunerCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const { stageW, stageH, drawX, drawY, drawW, drawH } = getDrawRect();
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

  function clientToNorm(clientX, clientY) {
    const rect = tunerCanvas.getBoundingClientRect();
    const { drawX, drawY, drawW, drawH } = getDrawRect();
    const nx = Math.max(0, Math.min(1, (clientX - rect.left - drawX) / Math.max(1, drawW)));
    const ny = Math.max(0, Math.min(1, (clientY - rect.top - drawY) / Math.max(1, drawH)));
    return { nx, ny };
  }

  function setSize(w, h) {
    if (w > 0 && h > 0) {
      tunerSrcW = w;
      tunerSrcH = h;
      tunerSizeLocked = true;
      if (tunerStage) {
        tunerStage.style.aspectRatio = `${w} / ${h}`;
      }
      if (tunerOpen) requestAnimationFrame(resize);
    }
  }

  function setOpen(open) {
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
      onBeforeOpen();
      if (tunerPlaceholder) {
        tunerPlaceholder.classList.toggle("hidden", Boolean(tunerBitmap));
      }
      requestAnimationFrame(resize);
    } else if (changed) {
      if (tunerDragging) {
        sendTunerPointer("pointer_up", tunerLastNorm.nx, tunerLastNorm.ny);
        tunerDragging = false;
      }
      tunerPointerId = null;
      tunerSizeLocked = false;
      if (tunerBitmap) {
        tunerBitmap.close();
        tunerBitmap = null;
      }
      if (tunerPlaceholder) {
        tunerPlaceholder.classList.remove("hidden");
      }
    }
  }

  async function onFrame(blob) {
    if (!tunerOpen || tunerDecoding) return;
    tunerDecoding = true;
    try {
      const bmp = await createImageBitmap(blob);
      if (!tunerOpen) {
        bmp.close();
        return;
      }
      if (tunerBitmap) tunerBitmap.close();
      tunerBitmap = bmp;
      if (tunerStage && bmp.width > 0 && bmp.height > 0 && !tunerSizeLocked) {
        if (Math.abs(bmp.width - tunerSrcW) > 2 || Math.abs(bmp.height - tunerSrcH) > 2) {
          tunerSrcW = bmp.width;
          tunerSrcH = bmp.height;
          tunerStage.style.aspectRatio = `${bmp.width} / ${bmp.height}`;
          resize();
        }
      }
      if (tunerPlaceholder) tunerPlaceholder.classList.add("hidden");
      draw();
    } catch {
      // ignore decode error
    } finally {
      tunerDecoding = false;
    }
  }

  if (btnLiveTuner) {
    btnLiveTuner.addEventListener("click", () => {
      onBeforeOpen();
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
      const norm = clientToNorm(e.clientX, e.clientY);
      tunerLastNorm = norm;
      sendTunerPointer("pointer_down", norm.nx, norm.ny);
    });
    tunerCanvas.addEventListener("pointermove", (e) => {
      if (!tunerOpen || !tunerDragging || e.pointerId !== tunerPointerId) return;
      const now = performance.now();
      if (now - tunerLastMoveAt < 20) return;
      tunerLastMoveAt = now;
      const norm = clientToNorm(e.clientX, e.clientY);
      tunerLastNorm = norm;
      sendTunerPointer("pointer_move", norm.nx, norm.ny);
    });
    const endTunerPtr = (e) => {
      if (e.pointerId !== tunerPointerId) return;
      tunerPointerId = null;
      if (!tunerDragging) return;
      tunerDragging = false;
      const norm = clientToNorm(e.clientX, e.clientY);
      tunerLastNorm = norm;
      sendTunerPointer("pointer_up", norm.nx, norm.ny);
    };
    tunerCanvas.addEventListener("pointerup", endTunerPtr);
    tunerCanvas.addEventListener("pointercancel", endTunerPtr);
  }

  return {
    isOpen: () => tunerOpen,
    setOpen,
    setSize,
    onFrame,
    resize,
  };
}
