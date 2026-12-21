import { initLiveTab } from "/live_tab.js";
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

const wsBadge = document.getElementById("ws-badge");
const midiInBadge = document.getElementById("midi-in-badge");
const midiOutBadge = document.getElementById("midi-out-badge");
const audioBadge = document.getElementById("audio-badge");
const tabBtnLive = document.getElementById("tab-btn-live");
const tabBtnRemote = document.getElementById("tab-btn-remote");
const tabLivePanel = document.getElementById("tab-live");
const tabRemotePanel = document.getElementById("tab-remote");
const outputSlider = document.getElementById("output-level-slider");
const outputValueLabel = document.getElementById("output-level-value");

let ws = null;
let currentTab = "live";
let isSliderDragging = false;
let lastLevelSentAt = 0;
let pendingLevelTimer = null;

function sendJson(payload) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
  }
}

const liveTab = initLiveTab({
  sendToggleTuner: () => sendJson({ type: "toggle_tuner" }),
  sendTunerPointer: (type, x, y) => sendJson({ type, x, y, target: "tuner" }),
});
const remoteTab = initRemoteTab({
  sendPointer: (type, x, y) => sendJson({ type, x, y }),
  sendRightClick: (x, y) => sendJson({ type: "right_click", x, y }),
  sendShiftClick: (x, y) => sendJson({ type: "shift_click", x, y }),
  sendOpenEffectBrowser: () => sendJson({ type: "open_effect_browser" }),
  sendAlignWindow: () => sendJson({ type: "align_window" }),
  sendRestartStadium: () => sendJson({ type: "restart_stadium" }),
});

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
    liveTab.stopAutoScroll();
    liveTab.setTunerOpen(false);
    remoteTab.onActivate();
  } else {
    remoteTab.onDeactivate();
  }
  sendJson({ type: "set_tab", tab: currentTab });
}

tabBtnLive.addEventListener("click", () => setActiveTab("live"));
tabBtnRemote.addEventListener("click", () => setActiveTab("remote"));

function setBadge(el, online) {
  el.classList.toggle("online", Boolean(online));
  el.classList.toggle("offline", !online);
}

function sendOutputLevel(val, immediate = false) {
  const level = Math.max(0, Math.min(127, Number(val) || 0));
  outputValueLabel.textContent = String(level);

  const now = performance.now();
  if (immediate || now - lastLevelSentAt >= 35) {
    lastLevelSentAt = now;
    if (pendingLevelTimer) {
      clearTimeout(pendingLevelTimer);
      pendingLevelTimer = null;
    }
    sendJson({ type: "output_level", value: level });
  } else if (!pendingLevelTimer) {
    pendingLevelTimer = setTimeout(() => {
      pendingLevelTimer = null;
      lastLevelSentAt = performance.now();
      sendJson({ type: "output_level", value: Number(outputSlider.value) });
    }, 35);
  }
}

outputSlider.addEventListener("pointerdown", () => {
  isSliderDragging = true;
});
outputSlider.addEventListener("pointerup", () => {
  isSliderDragging = false;
  sendOutputLevel(outputSlider.value, true);
});
outputSlider.addEventListener("pointercancel", () => {
  isSliderDragging = false;
});
outputSlider.addEventListener("input", () => {
  sendOutputLevel(outputSlider.value, false);
});
outputSlider.addEventListener("change", () => {
  isSliderDragging = false;
  sendOutputLevel(outputSlider.value, true);
});

function connectWebSocket() {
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
          if (typeof data.remote_target === "string") {
            remoteTab.setTargetKind(data.remote_target);
          }
          if (data.tuner_size) {
            liveTab.setTunerSize(data.tuner_size.width, data.tuner_size.height);
          }
          if (typeof data.tuner_open === "boolean") {
            liveTab.setTunerOpen(currentTab === "live" && data.tuner_open);
          }
          if (!isSliderDragging && typeof data.output_level === "number") {
            outputSlider.value = String(data.output_level);
            outputValueLabel.textContent = String(data.output_level);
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
    setBadge(wsBadge, false);
    setBadge(midiInBadge, false);
    setBadge(midiOutBadge, false);
    setBadge(audioBadge, false);
    remoteTab.setRestarting(false);
    liveTab.setTunerOpen(false);
    setTimeout(connectWebSocket, 1200);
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
