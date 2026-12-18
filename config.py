"""Configuration settings for ControlGUI V0.0."""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SONGS_DIR = os.path.join(BASE_DIR, "songs")
WEB_DIR = os.path.join(BASE_DIR, "web")
ASSETS_DIR = os.path.join(BASE_DIR, "assets")

# External tools and target plugin host
LOOPMIDI_PATH = r"C:\EffectSystem\TobiasErichsen\loopMIDI\loopMIDI.exe"
LOOPMIDI_EXE_NAME = "loopMIDI.exe"

STADIUM_EXE_PATH = r"C:\EffectSystem\HelixStadiumNative\Helix Stadium Native (x64).exe"
STADIUM_EXE_NAME = "Helix Stadium Native (x64).exe"
STADIUM_TITLE_KEYWORDS = ("Helix Stadium Native",)

# Target window alignment & auto-resize via plugin bottom-right handle drag
WINDOW_TARGET_POS = (0, 0)
WINDOW_AUTO_RESIZE = True
WINDOW_TARGET_CLIENT_SIZE = (980, 1080)  # Clamped automatically to monitor work area
CAPTURE_CLIENT_AREA_ONLY = True
CAPTURE_USE_PRINT_WINDOW = True

# MIDI port matching
SEARCH_INPUT_PORT_NAME = "Midi Captain"
SEARCH_OUTPUT_PORT_NAME = "loopPYtoHX"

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

# Web server & streaming settings
WEB_HOST = "0.0.0.0"
WEB_PORT = 8080
STREAM_FPS = 12
STREAM_JPEG_QUALITY = 65

# Startup waits (seconds)
LOOPMIDI_WAIT_TIMEOUT = 6.0
STADIUM_WAIT_TIMEOUT = 15.0

DEBUG_MODE = False
