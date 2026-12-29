"""Pure PIL/numpy detectors for Helix Stadium Native UI elements."""

from __future__ import annotations

import os
import threading
from typing import Dict, Optional, Tuple

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from PIL import Image

import config

_template_lock = threading.Lock()
_template_cache: Dict[str, Tuple[float, Image.Image]] = {}


def _load_cached_template(path: str) -> Optional[Image.Image]:
    if not os.path.isfile(path):
        return None
    try:
        mtime = os.path.getmtime(path)
        with _template_lock:
            cached = _template_cache.get(path)
            if cached is not None and cached[0] == mtime:
                return cached[1]
        with Image.open(path) as tmpl_file:
            gray = tmpl_file.convert("L").copy()
        with _template_lock:
            _template_cache[path] = (mtime, gray)
        return gray
    except Exception:
        return None


def detect_plugin_bounds(img: Image.Image) -> Tuple[int, int]:
    """Detect (width, height) of the dark Helix Stadium Native UI inside a client-area image."""
    gray = img.convert("L")
    w, h = gray.size
    px = gray.load()

    # Sample the upper plugin band (anchored at top-left) so tall portrait canvases
    # where plug_h < h still detect plug_w accurately before measuring plug_h.
    y_start = min(20, max(0, h // 10))
    y_end = min(h, max(y_start + 1, min(h - 20, max(360, h // 4))))
    y_step = max(1, (y_end - y_start) // 20)

    min_x = max(0, min(w // 2, 200))
    plug_w = w
    for x in range(w - 1, min_x, -1):
        samples = [px[x, y] for y in range(y_start, y_end, y_step)]
        if samples and sum(1 for v in samples if v < 100) >= len(samples) * 0.6:
            plug_w = x + 1
            break

    min_y = max(0, min(h // 2, 200))
    plug_h = h
    for y in range(h - 1, min_y, -1):
        samples = [px[x, y] for x in range(20, max(21, min(plug_w, w) - 20), max(1, plug_w // 20))]
        if samples and sum(1 for v in samples if v < 100) >= len(samples) * 0.6:
            plug_h = y + 1
            break

    return (plug_w, plug_h)


def find_resize_handle(
    img: Image.Image,
    plugin_bounds: Optional[Tuple[int, int]] = None,
) -> Optional[Tuple[int, int, int, int]]:
    """Locate Helix Stadium Native's bottom-right ':::' resize handle.

    Returns (handle_x, handle_y, plugin_w, plugin_h) in image coordinates, or None if not found.
    """
    if plugin_bounds is not None:
        plug_w = min(img.size[0], int(plugin_bounds[0]))
        plug_h = min(img.size[1], int(plugin_bounds[1]))
    else:
        plug_w, plug_h = detect_plugin_bounds(img)
    if plug_w < 100 or plug_h < 100:
        return None

    gray = img.convert("L")
    px = gray.load()
    x0 = max(0, plug_w - 28)
    y0 = max(0, plug_h - 28)
    vals = sorted(px[x, y] for y in range(y0, plug_h) for x in range(x0, plug_w))
    if not vals:
        return None

    bg = vals[len(vals) // 3]
    if bg > 90:
        return None

    dots = [
        (x, y)
        for y in range(y0, max(y0, plug_h - 2))
        for x in range(x0, max(x0, plug_w - 2))
        if bg + 35 <= px[x, y] <= 210
    ]
    if len(dots) < 4:
        return None

    max_x = max(p[0] for p in dots)
    max_y = max(p[1] for p in dots)
    cluster = [p for p in dots if max_x - p[0] <= 16 and max_y - p[1] <= 16]
    if len(cluster) < 4:
        return None

    cx = int(round(sum(p[0] for p in cluster) / len(cluster)))
    cy = int(round(sum(p[1] for p in cluster) / len(cluster)))
    return (cx, cy, plug_w, plug_h)


def _find_button_by_template(
    img: Image.Image,
    *,
    template_path: str,
    template_img: Optional[Image.Image] = None,
    threshold: float = 0.70,
    search_roi: Tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    scales: Tuple[float, ...] = (0.8, 0.9, 1.0, 1.1, 1.2),
) -> Optional[Tuple[int, int, float]]:
    """Locate a UI button center (x, y, score) via multi-scale NCC template matching."""
    if template_img is None:
        template_img = _load_cached_template(template_path)
        if template_img is None:
            return None
    else:
        template_img = template_img.convert("L")

    plug_w, plug_h = detect_plugin_bounds(img)
    if plug_w < 100 or plug_h < 100:
        return None

    rx0 = max(0, min(plug_w - 1, int(plug_w * search_roi[0])))
    ry0 = max(0, min(plug_h - 1, int(plug_h * search_roi[1])))
    rx1 = max(rx0 + 1, min(plug_w, int(plug_w * search_roi[2])))
    ry1 = max(ry0 + 1, min(plug_h, int(plug_h * search_roi[3])))

    roi_gray = img.crop((rx0, ry0, rx1, ry1)).convert("L")
    roi_arr = np.asarray(roi_gray, dtype=np.float32)
    roi_h, roi_w = roi_arr.shape

    base_tw, base_th = template_img.size
    best_score = -1.0
    best_center: Optional[Tuple[int, int]] = None

    for scale in scales:
        tw = max(8, int(round(base_tw * scale)))
        th = max(8, int(round(base_th * scale)))
        if tw >= roi_w or th >= roi_h:
            continue

        resized = template_img.resize((tw, th), Image.Resampling.BILINEAR)
        tmpl_arr = np.asarray(resized, dtype=np.float32)
        tmpl_norm = tmpl_arr - tmpl_arr.mean()
        tmpl_denom = float(np.sqrt(np.sum(tmpl_norm * tmpl_norm)))
        if tmpl_denom < 1e-6:
            continue

        windows = sliding_window_view(roi_arr, (th, tw))
        win_means = windows.mean(axis=(2, 3), keepdims=True)
        win_centered = windows - win_means
        numer = np.sum(win_centered * tmpl_norm, axis=(2, 3))
        win_denom = np.sqrt(np.sum(win_centered * win_centered, axis=(2, 3)))

        valid = win_denom > 1e-6
        scores = np.zeros_like(numer, dtype=np.float32)
        scores[valid] = numer[valid] / (win_denom[valid] * tmpl_denom)

        idx = int(np.argmax(scores))
        py, px = np.unravel_index(idx, scores.shape)
        score = float(scores[py, px])
        if score > best_score:
            best_score = score
            best_center = (rx0 + int(px) + tw // 2, ry0 + int(py) + th // 2)

    if best_center is None or best_score < threshold:
        return None
    return (best_center[0], best_center[1], best_score)


def find_tuner_button(
    img: Image.Image,
    template_img: Optional[Image.Image] = None,
    threshold: float = config.TUNER_MATCH_THRESHOLD,
    search_roi: Tuple[float, float, float, float] = config.TUNER_SEARCH_ROI,
    scales: Tuple[float, ...] = (0.8, 0.9, 1.0, 1.1, 1.2),
) -> Optional[Tuple[int, int, float]]:
    """Locate the tuner button center (x, y, score) via multi-scale NCC template matching."""
    return _find_button_by_template(
        img,
        template_path=config.TUNER_TEMPLATE_PATH,
        template_img=template_img,
        threshold=threshold,
        search_roi=search_roi,
        scales=scales,
    )


def find_tap_tempo_button(
    img: Image.Image,
    template_img: Optional[Image.Image] = None,
    threshold: float = config.TAP_TEMPO_MATCH_THRESHOLD,
    search_roi: Tuple[float, float, float, float] = config.TAP_TEMPO_SEARCH_ROI,
    scales: Tuple[float, ...] = (0.8, 0.9, 1.0, 1.1, 1.2, 1.25, 1.3),
) -> Optional[Tuple[int, int, float]]:
    """Locate the TAP tempo button center (x, y, score) via multi-scale NCC template matching."""
    return _find_button_by_template(
        img,
        template_path=config.TAP_TEMPO_TEMPLATE_PATH,
        template_img=template_img,
        threshold=threshold,
        search_roi=search_roi,
        scales=scales,
    )


def _find_horizontal_border(
    arr: np.ndarray,
    y_min: int,
    y_max: int,
    hx0: int,
    hx1: int,
    *,
    is_top: bool,
) -> Optional[int]:
    """Scan [y_min, y_max] for a crisp horizontal gray popover border line."""
    h = arr.shape[0]
    best_y: Optional[int] = None
    best_contrast = -1.0
    for y in range(y_min, y_max + 1):
        seg = arr[y, hx0:hx1]
        med = float(np.median(seg))
        if not (65.0 <= med <= 150.0):
            continue
        if float((np.abs(seg - med) <= 12.0).mean()) < 0.85:
            continue
        above = float(np.median(arr[max(0, y - 2), hx0:hx1]))
        below = float(np.median(arr[min(h - 1, y + 2), hx0:hx1]))
        inner, outer = (below, above) if is_top else (above, below)
        if inner <= 50.0 and (med - inner) >= 40.0 and (med - outer) >= 25.0:
            contrast = (med - inner) + (med - outer)
            if contrast > best_contrast:
                best_contrast = contrast
                best_y = y
    return best_y


def detect_tuner_popover(
    img: Image.Image,
    icon_rel_pos: Optional[Tuple[float, float]] = None,
) -> Optional[Tuple[int, int, int, int]]:
    """Detect the open Helix Stadium Native tuner popover rect (left, top, width, height).

    Looks for the popover's uniform crisp gray horizontal/vertical borders directly below
    the tuning-fork icon. Returns None when the tuner popover is closed.
    """
    arr = np.asarray(img.convert("L"), dtype=np.float32)
    h, w = arr.shape
    if w < 300 or h < 250:
        return None

    rel_x, rel_y = icon_rel_pos if icon_rel_pos is not None else config.TUNER_ICON_REL_POS
    icon_x = int(round(max(0.0, min(1.0, rel_x)) * (w - 1)))
    icon_y = int(round(max(0.0, min(1.0, rel_y)) * (h - 1)))

    # Horizontal span left of the upward triangle notch pointing at the tuning-fork icon
    hx1 = max(20, min(w - 20, icon_x - 50))
    hx0 = max(10, min(hx1 - 80, icon_x - 320))
    if hx1 - hx0 < 80:
        return None

    top_min = max(10, icon_y + 12)
    top_max = min(h - 150, icon_y + max(90, int(0.10 * h)))
    top_y = _find_horizontal_border(arr, top_min, top_max, hx0, hx1, is_top=True)
    if top_y is None:
        return None

    bot_min = top_y + 140
    bot_max = min(h - 2, top_y + int(h * 0.75))
    bottom_y = _find_horizontal_border(arr, bot_min, bot_max, hx0, hx1, is_top=False)
    if bottom_y is None:
        return None

    vy0 = min(h - 2, top_y + 20)
    vy1 = max(vy0 + 20, bottom_y - 20)
    if vy1 - vy0 < 40:
        return None

    left_x: Optional[int] = None
    for x in range(max(0, hx0), -1, -1):
        col = arr[vy0:vy1, x]
        med = float(np.median(col))
        if not (65.0 <= med <= 150.0):
            continue
        if float((np.abs(col - med) <= 12.0).mean()) < 0.80:
            continue
        right_v = float(np.median(arr[vy0:vy1, min(w - 1, x + 2)]))
        left_v = float(np.median(arr[vy0:vy1, max(0, x - 2)]))
        if right_v <= 55.0 and (med - right_v) >= 35.0 and (med - left_v) >= 25.0:
            left_x = x
            break

    if left_x is None:
        return None

    right_x = w - 1
    rx_start = max(left_x + 100, min(w - 1, icon_x + 40))
    for x in range(rx_start, w):
        col = arr[vy0:vy1, x]
        med = float(np.median(col))
        if med < 45.0 or med > 160.0:
            continue
        left_v = float(np.median(arr[vy0:vy1, max(0, x - 2)]))
        if left_v <= 45.0 and (med - left_v) >= 25.0 and float((col >= 40.0).mean()) >= 0.60:
            right_x = x
            break

    # Crop strictly inside the 1px popover border to exclude border lines and speech-bubble notch
    inset = 2
    left = max(0, left_x + inset)
    top = max(0, top_y + inset)
    right = min(w, right_x + 1 - inset)
    bottom = min(h, bottom_y + 1 - inset)
    rw = right - left
    rh = bottom - top
    if rw < 200 or rh < 150:
        return None
    return (left, top, rw, rh)


def find_left_edge_reveal_bar(img: Image.Image) -> Optional[Tuple[int, int]]:
    """Detect the white vertical reveal bar shown when hovering SAVIHost's bottom-left edge.

    Returns (bar_x, click_y) in image coordinates, or None if not visible.
    """
    arr = np.asarray(img.convert("L"))
    h, w = arr.shape
    if h < 100 or w < 4:
        return None

    y0 = int(h * 0.45)
    y1 = max(y0 + 1, int(h * 0.96))
    x_max = min(24, w)
    strip = arr[y0:y1, :x_max]
    if strip.size == 0:
        return None

    # Solid white vertical handle (luminance >= 200 over >= 60% of lower pane height)
    ratios = (strip >= 200).mean(axis=0)
    best_x = int(np.argmax(ratios))
    if float(ratios[best_x]) < 0.60:
        return None

    ys = np.where(strip[:, best_x] >= 200)[0]
    click_y = y0 + int(np.median(ys)) if ys.size else int(h * 0.70)
    return (best_x, click_y)
