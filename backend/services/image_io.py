"""Unicode-safe OpenCV image I/O helpers (fixes Windows C++ fopen failure on Chinese paths)."""
from __future__ import annotations

from pathlib import Path
from typing import Optional, Union

import cv2
import numpy as np


def cv_imread_unicode(path: Union[str, Path], flags: int = cv2.IMREAD_COLOR) -> Optional[np.ndarray]:
    """Read an image from any path (including non-ASCII/Chinese paths on Windows)."""
    try:
        p = Path(path)
        if not p.exists():
            return None
        buf = np.fromfile(str(p), dtype=np.uint8)
        if buf.size == 0:
            return None
        return cv2.imdecode(buf, flags)
    except Exception:
        return None


def cv_imwrite_unicode(path: Union[str, Path], img: np.ndarray) -> bool:
    """Write an image to any path (including non-ASCII/Chinese paths on Windows)."""
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        ext = p.suffix or ".png"
        ok, encoded = cv2.imencode(ext, img)
        if not ok:
            return False
        encoded.tofile(str(p))
        return True
    except Exception:
        return False
