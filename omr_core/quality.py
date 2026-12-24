"""Medições de qualidade da imagem; limites de rejeição aguardam fotos reais."""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray


def assess_quality(image: NDArray[np.uint8]) -> dict[str, Any]:
    if image.ndim == 2:
        gray = image
    else:
        conversion = cv2.COLOR_BGRA2GRAY if image.shape[2] == 4 else cv2.COLOR_BGR2GRAY
        gray = cv2.cvtColor(image, conversion)
    tile_means = []
    for row in np.array_split(gray, 4, axis=0):
        for tile in np.array_split(row, 4, axis=1):
            tile_means.append(float(np.mean(tile)))
    return {
        "state": "unvalidated",
        "width_px": int(gray.shape[1]),
        "height_px": int(gray.shape[0]),
        "laplacian_variance": round(float(cv2.Laplacian(gray, cv2.CV_64F).var()), 2),
        "mean_brightness": round(float(np.mean(gray)), 2),
        "shadow_fraction": round(float(np.mean(gray < 60)), 4),
        "highlight_fraction": round(float(np.mean(gray > 245)), 4),
        "tile_brightness_range": round(max(tile_means) - min(tile_means), 2),
    }
