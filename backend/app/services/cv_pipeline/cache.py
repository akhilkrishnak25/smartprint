from __future__ import annotations

import hashlib
import threading
from collections import OrderedDict
from typing import Any, Optional, Tuple

import numpy as np


def compute_image_fingerprint(bgr: np.ndarray) -> str:
    """
    Fast deterministic fingerprint for an OpenCV BGR array in <0.2ms without
    hashing all 36MB of a 4K image. Combines shape, dtype, and strided samples.
    """
    h, w = bgr.shape[:2]
    ch = bgr.shape[2] if bgr.ndim == 3 else 1
    step_y = max(1, h // 48)
    step_x = max(1, w // 48)
    sample = np.ascontiguousarray(bgr[::step_y, ::step_x]).tobytes()
    digest = hashlib.blake2b(sample, digest_size=16)
    digest.update(f"{h}x{w}x{ch}:{bgr.dtype}".encode("ascii"))
    return digest.hexdigest()


class BoundedLRUCache:
    """Thread-safe bounded LRU cache for intermediate OpenCV maps and results."""

    def __init__(self, max_entries: int = 24) -> None:
        self._max_entries = max(4, max_entries)
        self._store: OrderedDict[Tuple[Any, ...], Any] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Tuple[Any, ...]) -> Optional[Any]:
        with self._lock:
            val = self._store.get(key)
            if val is not None:
                self._store.move_to_end(key)
            return val

    def put(self, key: Tuple[Any, ...], value: Any) -> None:
        with self._lock:
            if key in self._store:
                self._store.move_to_end(key)
            self._store[key] = value
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._store.clear()


cv_edge_cache = BoundedLRUCache(max_entries=24)
cv_corner_cache = BoundedLRUCache(max_entries=24)
cv_crop_cache = BoundedLRUCache(max_entries=16)
