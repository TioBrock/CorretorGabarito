"""Detecção dos marcadores e retificação para as coordenadas do layout."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np
from numpy.typing import NDArray


class OMRError(ValueError):
    """Erro legível de entrada ou de leitura OMR."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class RectifiedPage:
    image: NDArray[np.uint8]
    marker_ids: tuple[int, ...]
    pixels_per_mm: float


def rectify_page(image: NDArray[np.uint8], layout: dict[str, Any], pixels_per_mm: float) -> RectifiedPage:
    if image.ndim == 2:
        gray = image
    elif image.ndim == 3 and image.shape[2] in (3, 4):
        gray = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY if image.shape[2] == 4 else cv2.COLOR_BGR2GRAY)
    else:
        raise OMRError("invalid_image", "Formato de imagem não suportado.")

    aruco = cv2.aruco
    dictionary = aruco.getPredefinedDictionary(aruco.DICT_4X4_50)
    detector = aruco.ArucoDetector(dictionary, aruco.DetectorParameters())
    corners, ids, _ = detector.detectMarkers(gray)
    found: dict[int, NDArray[np.float32]] = {}
    if ids is not None:
        for marker_id, marker_corners in zip(ids.flatten(), corners, strict=True):
            found[int(marker_id)] = marker_corners.reshape(4, 2).astype(np.float32)

    expected = {int(marker["marker_id"]): marker for marker in layout["markers"]}
    missing = sorted(set(expected) - set(found))
    if missing:
        raise OMRError("markers_missing", f"Marcadores ausentes ou ilegíveis: {missing}. Refaça a foto com os quatro cantos visíveis.")

    source_points: list[NDArray[np.float32]] = []
    target_points: list[NDArray[np.float32]] = []
    for marker_id, marker in expected.items():
        x = float(marker["x_mm"])
        y = float(marker["y_mm"])
        size = float(marker["size_mm"])
        source_points.append(found[marker_id])
        target_points.append(np.asarray(
            [[x, y], [x + size, y], [x + size, y + size], [x, y + size]], dtype=np.float32
        ) * pixels_per_mm)

    homography, inliers = cv2.findHomography(np.concatenate(source_points), np.concatenate(target_points), 0)
    if homography is None or inliers is None:
        raise OMRError("rectification_failed", "Não foi possível alinhar a folha pelos marcadores.")
    page = layout["page"]
    width = round(float(page["width_mm"]) * pixels_per_mm)
    height = round(float(page["height_mm"]) * pixels_per_mm)
    rectified = cv2.warpPerspective(gray, homography, (width, height), flags=cv2.INTER_LINEAR, borderValue=255)
    return RectifiedPage(rectified, tuple(sorted(found)), pixels_per_mm)
