import { initLiveTab } from "/live_tab.js";
import { initPresetsUi } from "/presets_ui.js";
import { initRemoteTab } from "/remote_tab.js";

// Block multi-touch / pinch-zoom globally EXCEPT on the remote canvas (custom pinch/pan)
document.addEventListener("gesturestart", (e) => e.preventDefault(), { passive: false });
document.addEventListener("gesturechange", (e) => e.preventDefault(), { passive: false });
document.addEventListener("gestureend", (e) => e.preventDefault(), { passive: false });
document.addEventListener(
  "touchstart",
  (e) => {
    if (e.target && e.target.closest && e.target.closest("#remote-canvas")) return;
    if (e.touches && e.touches.length > 1) {
      e.preventDefault();
    }
  },
  { passive: false }
);
document.addEventListener(
  "touchmove",
  (e) => {
    if (e.target && e.target.closest && e.target.closest("#remote-canvas")) return;
    if (e.touches && e.touches.length > 1) {
      e.preventDefault();
    }
  },
  { passive: false }
);

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

const appRoot = document.getElementById("app");
const wsBadge = document.getElementById("ws-badge");
const midiInBadge = document.getElementById("midi-in-badge");
const midiOutBadge = document.getElementById("midi-out-badge");
const audioBadge = document.getElementById("audio-badge");
const tabBtnLive = document.getElementById("tab-btn-live");
const tabBtnRemote = document.getElementById("tab-btn-remote");
const tabLivePanel = document.getElementById("tab-live");
const tabRemotePanel = document.getElementById("tab-remote");
const btnOutputDown = document.getElementById("btn-output-down");
const btnOutputUp = document.getElementById("btn-output-up");
const outputValueLabel = document.getElementById("output-level-value");

const MIN_OUTPUT_LEVEL = 0;
const MAX_OUTPUT_LEVEL = 127;
const HOLD_DELAY_MS = 350;
const HOLD_INTERVAL_SLOW_MS = 90;
const HOLD_INTERVAL_FAST_MS = 45;
const HOLD_FAST_AFTER_TICKS = 8;
const OUTPUT_SEND_THROTTLE_MS = 35;

let ws = null;
let reconnectTimer = null;
let currentTab = "live";
let currentOutputLevel = 100;
let lastSentOutputLevel = null;
let isHoldingOutput = false;
let outputHoldDelayTimer = null;
let outputHoldRepeatTimer = null;
let outputHoldTicks = 0;
let lastLevelSentAt = 0;
let pendingLevelTimer = null;

function sendJson(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
    return true;
  }
  return false;
}

const liveTab = initLiveTab({
  sendToggleTuner: () => sendJson({ type: "toggle_tuner" }),
  sendTunerPointer: (type, x, y) => sendJson({ type, x, y, target: "tuner" }),
});
const presetsUi = initPresetsUi();
const remoteTab = initRemoteTab({
  sendPointer: (type, x, y) => sendJson({ type, x, y }),
  sendRightClick: (x, y) => sendJson({ type: "right_click", x, y }),
  sendShiftClick: (x, y) => sendJson({ type: "shift_click", x, y }),
  sendDoubleClick: (x, y) => sendJson({ type: "double_click", x, y }),
  sendText: (text) => sendJson({ type: "text_input", text }),
  sendKey: (key) => sendJson({ type: "key_input", key }),
  sendSetRemoteMode: (mode) => sendJson({ type: "set_remote_mode", mode }),
  sendOpenEffectBrowser: () => sendJson({ type: "open_effect_browser" }),
  sendAlignWindow: () => sendJson({ type: "align_window" }),
  sendRestartStadium: () => sendJson({ type: "restart_stadium" }),
});

function syncAppViewport() {
  if (appRoot && window.visualViewport) {
    const vv = window.visualViewport;
    appRoot.style.height = `${Math.round(vv.height)}px`;
    if (vv.offsetTop > 0 || window.scrollY > 0) {
      window.scrollTo(0, 0);
    }
  }
  remoteTab.onViewportResize();
}

if (window.visualViewport) {
  window.visualViewport.addEventListener("resize", syncAppViewport);
  window.visualViewport.addEventListener("scroll", syncAppViewport);
  syncAppViewport();
}
window.addEventListener("resize", syncAppViewport);

function setActiveTab(tab) {
  currentTab = tab === "remote" ? "remote" : "live";
  const isRemote = currentTab === "remote";

  tabBtnLive.classList.toggle("active", !isRemote);
  tabBtnLive.setAttribute("aria-selected", String(!isRemote));
  tabBtnRemote.classList.toggle("active", isRemote);
  tabBtnRemote.setAttribute("aria-selected", String(isRemote));

  tabLivePanel.classList.toggle("active", !isRemote);
  tabRemotePanel.classList.toggle("active", isRemote);

  if (isRemote) {
    stopOutputHold({ flush: false });
    liveTab.stopAutoScroll();
    liveTab.setTunerOpen(false);
    remoteTab.onActivate();
  } else {
    remoteTab.onDeactivate();
    presetsUi.closePopovers();
    liveTab.onActivate();
  }
  sendJson({ type: "set_tab", tab: currentTab });
}

tabBtnLive.addEventListener("click", () => setActiveTab("live"));
tabBtnRemote.addEventListener("click", () => setActiveTab("remote"));

function setBadge(el, online) {
  el.classList.toggle("online", Boolean(online));
  el.classList.toggle("offline", !online);
}

function clampOutputLevel(val) {
  return Math.max(MIN_OUTPUT_LEVEL, Math.min(MAX_OUTPUT_LEVEL, Math.round(Number(val) || 0)));
}

function setOutputLevelUi(val) {
  currentOutputLevel = clampOutputLevel(val);
  outputValueLabel.textContent = String(currentOutputLevel);
  if (btnOutputDown) btnOutputDown.disabled = currentOutputLevel <= MIN_OUTPUT_LEVEL;
  if (btnOutputUp) btnOutputUp.disabled = currentOutputLevel >= MAX_OUTPUT_LEVEL;
}

function clearPendingLevelTimer() {
  if (pendingLevelTimer) {
    clearTimeout(pendingLevelTimer);
    pendingLevelTimer = null;
  }
}

function sendOutputLevel(val, immediate = false) {
  const level = clampOutputLevel(val);
  setOutputLevelUi(level);

  // Skip duplicate send when value already matches the last transmitted level
  if (level === lastSentOutputLevel) {
    clearPendingLevelTimer();
    return;
  }

  const now = performance.now();
  if (immediate || now - lastLevelSentAt >= OUTPUT_SEND_THROTTLE_MS) {
    clearPendingLevelTimer();
    if (sendJson({ type: "output_level", value: level })) {
      lastLevelSentAt = now;
      lastSentOutputLevel = level;
    }
  } else if (!pendingLevelTimer) {
    pendingLevelTimer = setTimeout(() => {
      pendingLevelTimer = null;
      if (currentOutputLevel === lastSentOutputLevel) return;
      if (sendJson({ type: "output_level", value: currentOutputLevel })) {
        lastLevelSentAt = performance.now();
        lastSentOutputLevel = currentOutputLevel;
      }
    }, OUTPUT_SEND_THROTTLE_MS);
  }
}

function stepOutputLevel(delta, { immediate = false } = {}) {
  const next = clampOutputLevel(currentOutputLevel + delta);
  if (next === currentOutputLevel) {
    return false;
  }
  sendOutputLevel(next, immediate);
  return true;
}

function stopOutputHold({ flush = false } = {}) {
  const wasHolding = isHoldingOutput;
  isHoldingOutput = false;
  outputHoldTicks = 0;
  if (outputHoldDelayTimer) {
    clearTimeout(outputHoldDelayTimer);
    outputHoldDelayTimer = null;
  }
  if (outputHoldRepeatTimer) {
    clearTimeout(outputHoldRepeatTimer);
    outputHoldRepeatTimer = null;
  }
  if (flush && wasHolding) {
    sendOutputLevel(currentOutputLevel, true);
  } else if (!flush) {
    clearPendingLevelTimer();
  }
}

function scheduleHoldRepeat(delta) {
  if (!isHoldingOutput) return;
  const interval = outputHoldTicks >= HOLD_FAST_AFTER_TICKS
    ? HOLD_INTERVAL_FAST_MS
    : HOLD_INTERVAL_SLOW_MS;
  outputHoldRepeatTimer = setTimeout(() => {
    outputHoldRepeatTimer = null;
    if (!isHoldingOutput) return;
    outputHoldTicks += 1;
    if (!stepOutputLevel(delta)) {
      stopOutputHold({ flush: true });
      return;
    }
    scheduleHoldRepeat(delta);
  }, interval);
}

function bindOutputStepButton(btn, delta) {
  if (!btn) return;
  btn.addEventListener("contextmenu", (e) => e.preventDefault());
  btn.addEventListener("pointerdown", (e) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    if (btn.disabled) return;
    e.preventDefault();
    stopOutputHold();
    isHoldingOutput = true;
    outputHoldTicks = 0;
    try {
      btn.setPointerCapture(e.pointerId);
    } catch {
      // ignore if capture unsupported
    }
    if (!stepOutputLevel(delta)) {
      stopOutputHold();
      return;
    }
    outputHoldDelayTimer = setTimeout(() => {
      outputHoldDelayTimer = null;
      if (!isHoldingOutput) return;
      scheduleHoldRepeat(delta);
    }, HOLD_DELAY_MS);
  });
  const endHold = () => stopOutputHold({ flush: true });
  btn.addEventListener("pointerup", endHold);
  btn.addEventListener("pointercancel", endHold);
  btn.addEventListener("pointerleave", endHold);
  // Keyboard activation (Enter / Space)
  btn.addEventListener("click", (e) => {
    if (e.detail !== 0 || btn.disabled) return;
    stepOutputLevel(delta, { immediate: true });
  });
}

bindOutputStepButton(btnOutputDown, -1);
bindOutputStepButton(btnOutputUp, 1);

window.addEventListener("blur", () => stopOutputHold({ flush: true }));
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    stopOutputHold({ flush: true });
  }
});
setOutputLevelUi(currentOutputLevel);

function connectWebSocket() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  const url = `${proto}//${location.host}/ws`;
  ws = new WebSocket(url);
  ws.binaryType = "blob";

  ws.onopen = () => {
    setBadge(wsBadge, true);
    sendJson({ type: "set_tab", tab: currentTab });
  };

  ws.onmessage = (event) => {
    if (typeof event.data === "string") {
      try {
        const data = JSON.parse(event.data);
        if (data.type === "state") {
          const inOk = typeof data.midi_input_ok === "boolean" ? data.midi_input_ok : data.midi_connected;
          const outOk = typeof data.midi_output_ok === "boolean" ? data.midi_output_ok : data.midi_connected;
          setBadge(midiInBadge, inOk);
          setBadge(midiOutBadge, outOk);
          setBadge(audioBadge, data.audio_ok);
          remoteTab.setRestarting(Boolean(data.restarting));
          presetsUi.setRestarting(Boolean(data.restarting));
          if (data.preset) {
            presetsUi.applyState(data.preset);
          }
          if (typeof data.remote_mode === "string") {
            remoteTab.setRemoteMode(data.remote_mode);
          }
          if (typeof data.remote_target === "string") {
            remoteTab.setTargetKind(data.remote_target);
          }
          if (data.tuner_size) {
            liveTab.setTunerSize(data.tuner_size.width, data.tuner_size.height);
          }
          if (typeof data.tuner_open === "boolean") {
            liveTab.setTunerOpen(currentTab === "live" && data.tuner_open);
          }
          if (!isHoldingOutput && !pendingLevelTimer && typeof data.output_level === "number") {
            setOutputLevelUi(data.output_level);
            lastSentOutputLevel = currentOutputLevel;
          }
          if (data.window) {
            remoteTab.setSourceSize(data.window.width, data.window.height);
          }
        }
      } catch {
        // ignore malformed message
      }
      return;
    }

    if (event.data instanceof Blob) {
      if (currentTab === "remote") {
        remoteTab.onFrame(event.data);
      } else if (currentTab === "live" && liveTab.isTunerOpen()) {
        liveTab.onTunerFrame(event.data);
      }
    }
  };

  ws.onclose = () => {
    stopOutputHold({ flush: false });
    lastSentOutputLevel = null;
    setBadge(wsBadge, false);
    setBadge(midiInBadge, false);
    setBadge(midiOutBadge, false);
    setBadge(audioBadge, false);
    remoteTab.setRestarting(false);
    presetsUi.setRestarting(false);
    liveTab.setTunerOpen(false);
    if (!reconnectTimer) {
      reconnectTimer = setTimeout(connectWebSocket, 1200);
    }
  };

  ws.onerror = () => {
    try {
      ws.close();
    } catch {
      // ignore
    }
  };
}

connectWebSocket();
