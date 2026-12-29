"""Configuration settings for ControlGUI V0.0."""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EFFECT_SYSTEM_DIR = os.path.dirname(BASE_DIR)
SONGS_DIR = os.path.join(BASE_DIR, "songs")
PRESETS_DIR = os.path.join(BASE_DIR, "presets")
PRESET_STATE_FILE = os.path.join(PRESETS_DIR, ".state.json")
WEB_DIR = os.path.join(BASE_DIR, "web")
ASSETS_DIR = os.path.join(BASE_DIR, "assets")
LOG_DIR = os.path.join(BASE_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "controlgui.log")
LOG_MAX_BYTES = 2 * 1024 * 1024
LOG_BACKUP_COUNT = 5

# External tools and target plugin host
LOOPMIDI_PATH = r"C:\Program Files (x86)\Tobias Erichsen\loopMIDI\loopMIDI.exe"
LOOPMIDI_EXE_NAME = "loopMIDI.exe"

STADIUM_EXE_PATH = os.path.join(
    EFFECT_SYSTEM_DIR,
    "HelixStadiumNative",
    "Helix Stadium Native (x64).exe",
)
STADIUM_EXE_NAME = "Helix Stadium Native (x64).exe"
STADIUM_TITLE_KEYWORDS = ("Helix Stadium Native",)
SAVIHOST_LOAD_REG_PATH = r"Software\Seib\Helix Stadium Native (x64)\Load"
SAVIHOST_CMD_SAVE_BANK = 32783  # &PlugIn -> &Save Bank (verified from PE menu resource 128)
SAVE_BANK_TIMEOUT_SEC = 2.5
# External audio/MIDI control panel executables to auto-focus during remote streaming
AUX_DIALOG_EXE_NAMES = ("zmuac2audiocp.exe",)

# Target window alignment & auto-resize via plugin bottom-right handle drag
WINDOW_TARGET_POS = (0, 0)
WINDOW_AUTO_RESIZE = True
WINDOW_MAX_PORTRAIT = False  # Use WINDOW_TARGET_CLIENT_SIZE for balanced mobile aspect ratio
WINDOW_MIN_WIDTH_TARGET = 980  # Just below Helix Stadium Native's 985px min width (avoids unnecessary drag when already aligned)
WINDOW_TARGET_CLIENT_SIZE = (1080, 1580)  # Used when WINDOW_MAX_PORTRAIT is False (clamped to monitor work area)
CAPTURE_CLIENT_AREA_ONLY = True
CAPTURE_USE_PRINT_WINDOW = False

# MIDI port matching
SEARCH_INPUT_PORT_NAME = "Midi Captain"
SEARCH_OUTPUT_PORT_NAME = "PYtoHSN"
SEARCH_MC_OUTPUT_PORT_NAME = "Midi Captain"

# Audio interface PnP matching & startup device polling
AUDIO_DEVICE_KEYWORD = "ZOOM UAC-2"
DEVICE_WAIT_TIMEOUT = 15.0
MIDI_RECONNECT_INTERVAL = 3.0

# CC#20 expression curve & threshold settings
CC20_THRESHOLD = 5
CC20_TIMER_DELAY = 0.5

# Remote / MIDI CC settings
OUTPUT_LEVEL_CC = 22
DEFAULT_OUTPUT_LEVEL = 100

# Tuner long-press CC trigger (e.g., TS/down long-press CC#19 or SS4 CC#10)
TUNER_TOGGLE_CC = 19
TUNER_TOGGLE_VALUES = (0,)
# Normalized (x, y) fallback inside Helix Stadium Native client area (Tuning fork icon)
TUNER_ICON_REL_POS = (0.814, 0.026)
TUNER_TEMPLATE_PATH = os.path.join(ASSETS_DIR, "tuner_icon.png")
TUNER_MATCH_THRESHOLD = 0.70
# Search ROI within detected plugin bounds: (x_min, y_min, x_max, y_max)
TUNER_SEARCH_ROI = (0.55, 0.0, 0.98, 0.14)

# Tap Tempo consecutive downstroke CC trigger (TS: short_down CC#9=127, long_down CC#19=0)
TAP_TEMPO_CC = 9
TAP_TEMPO_DOWN_VALUE = 127
TAP_TEMPO_MIN_PERIOD_MS = 120
TAP_TEMPO_MAX_PERIOD_MS = 1500
TAP_TEMPO_SEQUENCE_TIMEOUT_SEC = 1.5  # 40 BPM (matched with MIDI Captain TAP_MAX_PERIOD_MS)
TAP_TEMPO_AVG_WINDOW = 3
TAP_TEMPO_LOG_INTERVALS = True
# PC -> MIDI Captain LED tempo sync (14-bit period_ms on ch15 / MIDI ch16)
TAP_TEMPO_LED_SYNC_ENABLED = True
TAP_TEMPO_LED_SYNC_CHANNEL = 15
TAP_TEMPO_LED_SYNC_CC_MSB = 118
TAP_TEMPO_LED_SYNC_CC_LSB = 119
# Normalized (x, y) fallback inside Helix Stadium Native client area (instancebar TAP button)
TAP_TEMPO_ICON_REL_POS = (0.930, 0.054)
TAP_TEMPO_TEMPLATE_PATH = os.path.join(ASSETS_DIR, "tap_tempo_icon.png")
TAP_TEMPO_MATCH_THRESHOLD = 0.70
# Search ROI within detected plugin bounds: (x_min, y_min, x_max, y_max)
TAP_TEMPO_SEARCH_ROI = (0.70, 0.02, 0.99, 0.22)

# Web server & streaming settings
WEB_HOST = "0.0.0.0"
WEB_PORT = 8080
STREAM_FPS = 12
STREAM_JPEG_QUALITY = 65

# Startup waits and alignment retries (seconds)
LOOPMIDI_WAIT_TIMEOUT = 6.0
STADIUM_WAIT_TIMEOUT = 60.0
RESIZE_HANDLE_WAIT_TIMEOUT = 15.0
ALIGN_RETRY_INTERVAL = 2.0
ALIGN_MAX_ATTEMPTS = 3

DEBUG_MODE = False
