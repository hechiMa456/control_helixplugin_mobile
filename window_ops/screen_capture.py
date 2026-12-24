"""Screen capture (mss / Win32 PrintWindow) and JPEG encoding helpers."""

from __future__ import annotations

import ctypes
import io
import threading
from typing import Optional, Tuple

import mss
import win32gui
import win32ui
from PIL import Image, ImageDraw

import config
from window_ops.win32_input import PW_CLIENTONLY, PW_RENDERFULLCONTENT


def encode_jpeg(img: Image.Image, quality: int = config.STREAM_JPEG_QUALITY) -> Optional[bytes]:
    """Encode a PIL Image as JPEG bytes."""
    try:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality, optimize=False)
        return buf.getvalue()
    except Exception as exc:
        if config.DEBUG_MODE:
            print(f"[Capture] JPEG encode error: {exc}")
        return None


def _draw_cursor_overlay(img: Image.Image, rect: Tuple[int, int, int, int]) -> None:
    """Draw a lightweight mouse cursor arrow onto img if cursor lies inside rect."""
    try:
        cx, cy = win32gui.GetCursorPos()
    except Exception:
        return
    left, top, width, height = rect
    rx = cx - left
    ry = cy - top
    if not (0 <= rx < width and 0 <= ry < height):
        return
    scale = max(1.0, min(2.5, width / 1280.0))
    pts = [
        (rx, ry),
        (rx, ry + int(round(18 * scale))),
        (rx + int(round(4.5 * scale)), ry + int(round(13.5 * scale))),
        (rx + int(round(8 * scale)), ry + int(round(20 * scale))),
        (rx + int(round(10.5 * scale)), ry + int(round(19 * scale))),
        (rx + int(round(7 * scale)), ry + int(round(12.5 * scale))),
        (rx + int(round(12.5 * scale)), ry + int(round(12.5 * scale))),
    ]
    try:
        draw = ImageDraw.Draw(img)
        draw.polygon(pts, fill=(255, 255, 255), outline=(0, 0, 0))
    except Exception:
        pass


class ScreenCapturer:
    """Thread-safe mss and Win32 PrintWindow capture wrapper."""

    def __init__(self) -> None:
        self._tls = threading.local()

    def _get_sct(self) -> mss.mss:
        sct = getattr(self._tls, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._tls.sct = sct
        return sct

    def capture_client_image(self, hwnd: int) -> Optional[Image.Image]:
        """Capture the full client area of hwnd as a PIL Image via PrintWindow."""
        cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
        width, height = cr - cl, cb - ct
        if width <= 0 or height <= 0:
            return None

        hwnd_dc = None
        mfc_dc = None
        save_dc = None
        bmp = None
        try:
            hwnd_dc = win32gui.GetWindowDC(hwnd)
            if not hwnd_dc:
                return None
            mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
            save_dc = mfc_dc.CreateCompatibleDC()
            bmp = win32ui.CreateBitmap()
            bmp.CreateCompatibleBitmap(mfc_dc, width, height)
            save_dc.SelectObject(bmp)

            flags = PW_RENDERFULLCONTENT | (PW_CLIENTONLY if config.CAPTURE_CLIENT_AREA_ONLY else 0)
            ok = ctypes.windll.user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), flags)
            if not ok:
                return None

            bmp_bits = bmp.GetBitmapBits(True)
            return Image.frombuffer("RGB", (width, height), bmp_bits, "raw", "BGRX", 0, 1).copy()
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[PrintWindow] error: {exc}")
            return None
        finally:
            if bmp is not None:
                try:
                    win32gui.DeleteObject(bmp.GetHandle())
                except Exception:
                    pass
            if save_dc is not None:
                try:
                    save_dc.DeleteDC()
                except Exception:
                    pass
            if mfc_dc is not None:
                try:
                    mfc_dc.DeleteDC()
                except Exception:
                    pass
            if hwnd_dc:
                try:
                    win32gui.ReleaseDC(hwnd, hwnd_dc)
                except Exception:
                    pass

    def capture_print_window(self, hwnd: int, quality: int) -> Optional[bytes]:
        """Capture window buffer directly via Win32 PrintWindow as JPEG bytes."""
        img = self.capture_client_image(hwnd)
        if img is None:
            return None
        return encode_jpeg(img, quality)

    def capture_mss_pil(self, rect: Tuple[int, int, int, int]) -> Optional[Image.Image]:
        """Capture a screen rect as a PIL RGB Image via mss."""
        left, top, width, height = rect
        monitor = {"left": left, "top": top, "width": width, "height": height}
        try:
            sct = self._get_sct()
            raw = sct.grab(monitor)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception as exc:
            if config.DEBUG_MODE:
                print(f"[Capture] error: {exc}")
            return None

    def capture_mss(
        self,
        rect: Tuple[int, int, int, int],
        quality: int,
        *,
        draw_cursor: bool = False,
    ) -> Optional[bytes]:
        """Capture a screen rect as JPEG bytes via mss."""
        img = self.capture_mss_pil(rect)
        if img is None:
            return None
        if draw_cursor:
            _draw_cursor_overlay(img, rect)
        return encode_jpeg(img, quality)
