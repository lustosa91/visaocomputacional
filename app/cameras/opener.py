"""Abertura thread-safe de VideoCapture com lock global para OPENCV_FFMPEG_CAPTURE_OPTIONS (§4.10.2)."""

from __future__ import annotations

import os
import threading

import cv2

_OPEN_CAPTURE_LOCK = threading.Lock()


def open_capture(
    source: str,
    transporte: str = "udp",
    is_webcam: bool = False,
    timeout_ms: int = 8000,
) -> cv2.VideoCapture:
    """Abre VideoCapture garantindo que OPENCV_FFMPEG_CAPTURE_OPTIONS não sofra corrida entre threads."""
    if is_webcam:
        idx = int(source) if str(source).isdigit() else 0
        if os.name == "nt":
            return cv2.VideoCapture(idx, cv2.CAP_DSHOW)
        return cv2.VideoCapture(idx)

    timeout_ms = max(1000, int(timeout_ms))
    params: list[int] = []
    if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
        params.extend([cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, timeout_ms])
    if hasattr(cv2, "CAP_PROP_READ_TIMEOUT_MSEC"):
        params.extend([cv2.CAP_PROP_READ_TIMEOUT_MSEC, timeout_ms])

    with _OPEN_CAPTURE_LOCK:
        if str(source).lower().startswith("rtsp://"):
            os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = f"rtsp_transport;{transporte}"
        if params:
            cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG, params)
        else:
            cap = cv2.VideoCapture(source, cv2.CAP_FFMPEG)
    if hasattr(cv2, "CAP_PROP_BUFFERSIZE") and hasattr(cap, "set"):
        if not hasattr(cap, "isOpened") or cap.isOpened():
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
    return cap
