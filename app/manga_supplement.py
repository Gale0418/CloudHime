"""Geometry checks for local manga OCR supplements.

This module only validates OCR boxes against enclosed contours. It does not
run OCR, mutate its inputs, or claim that a qualifying contour is a speech
bubble.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import cv2
import numpy as np

from comic_bubble_geometry import _has_closed_dark_boundary


MAX_IMAGE_PIXELS = 6_000_000
MAX_ITEMS = 128
_MIN_IMAGE_SIDE = 700
_KERNEL = np.ones((3, 3), dtype=np.uint8)
_BALLOON_KERNEL = np.ones((5, 5), dtype=np.uint8)
_BALLOON_MAX_COMPONENTS = 20_000
_BALLOON_MAX_PRE_GATE_CANDIDATES = 512


def find_tall_balloon_crops(
    image: np.ndarray,
) -> list[tuple[tuple[int, int, int, int], np.ndarray]]:
    """Find bounded crops of tall, closed bright regions containing ink.

    The returned grayscale crops retain only the eroded filled interior; pixels
    outside it are white. This is a geometry-only proposal function and does
    not classify regions as speech balloons or recognize their text.
    """
    try:
        array = np.asarray(image)
        if array.ndim not in (2, 3):
            return []
        height, width = array.shape[:2]
        if min(height, width) < 8 or height * width > MAX_IMAGE_PIXELS:
            return []
        if array.ndim == 2:
            gray = array
        elif array.ndim == 3 and array.shape[2] == 3:
            gray = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY)
        elif array.ndim == 3 and array.shape[2] == 4:
            gray = cv2.cvtColor(array, cv2.COLOR_BGRA2GRAY)
        else:
            return []
        if gray.dtype != np.uint8:
            if not np.issubdtype(gray.dtype, np.number) or not np.isfinite(gray).all():
                return []
            gray = np.clip(gray, 0, 255).astype(np.uint8)

        bright = cv2.threshold(gray, 215, 255, cv2.THRESH_BINARY)[1]
        bright = cv2.morphologyEx(bright, cv2.MORPH_OPEN, _BALLOON_KERNEL)
        component_count, labels, stats, _centroids = cv2.connectedComponentsWithStats(
            bright, connectivity=8
        )
        if component_count - 1 > _BALLOON_MAX_COMPONENTS:
            return []

        # Apply cheap stat gates first so noisy pages cannot trigger unbounded
        # contour and boundary checks.
        candidates: list[int] = []
        candidate_pixels = 0
        image_area = float(width * height)
        for component_id in range(1, component_count):
            x, y, box_w, box_h, area = (
                int(value) for value in stats[component_id]
            )
            if min(box_w, box_h) < 36 or area <= 0:
                continue
            area_fraction = area / image_area
            aspect = box_w / float(box_h)
            fill = area / float(box_w * box_h)
            if not (
                0.0015 <= area_fraction <= 0.08
                and 0.25 <= aspect <= 1.2
                and 0.44 <= fill <= 0.94
            ):
                continue
            candidates.append(component_id)
            candidate_pixels += box_w * box_h
            if len(candidates) > _BALLOON_MAX_PRE_GATE_CANDIDATES or candidate_pixels > 2 * MAX_IMAGE_PIXELS:
                return []

        ranked: list[tuple[int, tuple[int, int, int, int], np.ndarray]] = []
        for component_id in candidates:
            if not _has_closed_dark_boundary(gray, labels, stats, component_id):
                continue
            x, y, box_w, box_h, _area = (
                int(value) for value in stats[component_id]
            )
            component = (labels[y : y + box_h, x : x + box_w] == component_id).astype(
                np.uint8
            )
            contours, _hierarchy = cv2.findContours(
                component, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
            )
            if not contours:
                continue
            filled = np.zeros_like(component)
            largest = max(contours, key=cv2.contourArea)
            cv2.drawContours(filled, [largest], -1, 255, thickness=cv2.FILLED)
            interior = cv2.erode(
                filled,
                _BALLOON_KERNEL,
                borderType=cv2.BORDER_CONSTANT,
                borderValue=0,
            )
            local_gray = gray[y : y + box_h, x : x + box_w]
            ink_mask = ((local_gray < 100) & (interior > 0)).astype(np.uint8)
            ink_count, _ink_labels, ink_stats, _ink_centroids = (
                cv2.connectedComponentsWithStats(ink_mask, connectivity=8)
            )
            glyph_count = 0
            max_ink_area = 0.07 * box_w * box_h
            for ink_id in range(1, ink_count):
                ink_x, ink_y, ink_w, ink_h, ink_area = (
                    int(value) for value in ink_stats[ink_id]
                )
                if (
                    ink_area >= 6
                    and ink_area <= max_ink_area
                    and ink_w >= 2
                    and ink_h >= 2
                ):
                    glyph_count += 1
            if glyph_count < 3:
                continue

            crop = local_gray.copy()
            crop[interior == 0] = 255
            ranked.append((glyph_count, (x, y, box_w, box_h), crop))

        ranked.sort(key=lambda item: item[0], reverse=True)
        return [(box, crop) for _count, box, crop in ranked[:12]]
    except (cv2.error, TypeError, ValueError, OverflowError):
        return []


def collect_supplement_candidates(
    image: np.ndarray,
    page_region: Sequence[float],
    baseline_items: Sequence[dict[str, Any]],
    offset_x: float,
    offset_y: float,
    supplement_items: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Return safe-to-append opposite-side OCR items in their original format.

    ``image`` and ``page_region`` share a local frame. OCR item coordinates
    are global, and ``offset_x/y`` map those coordinates into the image. Only
    2–3 baseline items on a sparse page crop in a wide spread are eligible.
    Malformed or out-of-frame boxes are rejected; invalid top-level inputs
    return an empty list. Items are shallow-copied so callers can append them
    without this function modifying input mappings.
    """
    try:
        if not isinstance(baseline_items, Sequence) or not 2 <= len(baseline_items) <= 3:
            return []
        if not isinstance(supplement_items, Sequence) or len(supplement_items) > MAX_ITEMS:
            return []
        if len(baseline_items) > MAX_ITEMS:
            return []
        array = np.asarray(image)
        if array.ndim < 2 or array.shape[0] * array.shape[1] > MAX_IMAGE_PIXELS:
            return []
        if array.ndim == 2:
            height, width = array.shape
            gray = array
        elif array.ndim == 3 and array.shape[2] == 3:
            height, width = array.shape[:2]
            gray = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY)
        elif array.ndim == 3 and array.shape[2] == 4:
            height, width = array.shape[:2]
            gray = cv2.cvtColor(array, cv2.COLOR_BGRA2GRAY)
        else:
            return []
        if height < 8 or width < 8 or height * width > MAX_IMAGE_PIXELS:
            return []
        if gray.dtype != np.uint8:
            if not np.issubdtype(gray.dtype, np.number) or not np.isfinite(gray).all():
                return []
            gray = np.clip(gray, 0, 255).astype(np.uint8)

        region = _valid_region(page_region, width, height)
        if region is None:
            return []
        rx, ry, rw, rh = region
        ox, oy = float(offset_x), float(offset_y)
        if not math.isfinite(ox) or not math.isfinite(oy):
            return []
        if not (
            min(width, height) >= _MIN_IMAGE_SIDE
            and width / height >= 1.20
            and 0.25 <= rw / width <= 0.65
            and rh / height >= 0.80
        ):
            return []

        # Validate baseline boxes too: they establish that this is a genuine
        # sparse scan and prevent malformed caller data from widening scope.
        baseline_boxes = [_item_box(item, ox, oy, width, height) for item in baseline_items]
        if any(box is None for box in baseline_boxes):
            return []

        mask = cv2.threshold(gray, 210, 255, cv2.THRESH_BINARY_INV)[1]
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, _KERNEL)
        contours, hierarchy = cv2.findContours(mask, cv2.RETR_TREE, cv2.CHAIN_APPROX_SIMPLE)
        if hierarchy is None:
            return []
        proposals = _contour_boxes(contours, hierarchy[0], width, height)

        accepted: list[tuple[tuple[float, float, float, float], dict[str, Any]]] = []
        for item in supplement_items:
            if not isinstance(item, dict) or not isinstance(item.get("text"), str) or not item["text"].strip():
                continue
            box = _item_box(item, ox, oy, width, height)
            if box is None:
                continue
            x, y, w, h = box
            if h < 1.4 * w:
                continue
            center_x = x + w / 2
            if rx <= center_x <= rx + rw:
                continue
            matches = 0
            for cx, cy, cw, ch in proposals:
                intersection = max(0.0, min(x + w, cx + cw) - max(x, cx)) * max(
                    0.0, min(y + h, cy + ch) - max(y, cy)
                )
                if intersection / (w * h) >= 0.75 and (cw * ch) / (w * h) <= 8.0:
                    matches += 1
                    if matches > 1:
                        break
            if matches != 1:
                continue
            if any(_overlap_fraction(box, prior) >= 0.5 for prior in baseline_boxes):
                continue
            if any(_overlap_fraction(box, prior_box) >= 0.5 for prior_box, _ in accepted):
                continue
            accepted.append((box, dict(item)))
        return [item for _box, item in accepted]
    except (cv2.error, TypeError, ValueError, KeyError, IndexError, OverflowError):
        return []


def _valid_region(region: Sequence[float], width: int, height: int) -> tuple[float, float, float, float] | None:
    if not isinstance(region, Sequence) or len(region) != 4:
        return None
    values = tuple(float(value) for value in region)
    x, y, w, h = values
    if not all(math.isfinite(value) for value in values):
        return None
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
        return None
    return values


def _item_box(item: Any, offset_x: float, offset_y: float, width: int, height: int) -> tuple[float, float, float, float] | None:
    if not isinstance(item, dict):
        return None
    try:
        x, y, w, h = (float(item[key]) for key in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not all(math.isfinite(value) for value in (x, y, w, h)) or w <= 0 or h <= 0:
        return None
    x -= offset_x
    y -= offset_y
    if x < 0 or y < 0 or x + w > width or y + h > height:
        return None
    return x, y, w, h


def _contour_boxes(contours: Sequence[np.ndarray], hierarchy: np.ndarray, width: int, height: int) -> list[tuple[int, int, int, int]]:
    result = []
    for index, contour in enumerate(contours):
        if hierarchy[index][3] < 0:
            continue
        x, y, w, h = cv2.boundingRect(contour)
        area = abs(float(cv2.contourArea(contour)))
        if w < max(34, int(width * 0.045)) or h < max(28, int(height * 0.025)):
            continue
        if not 0.006 <= area / (width * height) <= 0.42 or not 0.22 <= w / h <= 3.4:
            continue
        if cv2.arcLength(contour, True) < 80:
            continue
        result.append((x, y, w, h))
    return result


def _overlap_fraction(first: tuple[float, float, float, float], second: tuple[float, float, float, float]) -> float:
    x, y, w, h = first
    ox, oy, ow, oh = second
    intersection = max(0.0, min(x + w, ox + ow) - max(x, ox)) * max(
        0.0, min(y + h, oy + oh) - max(y, oy)
    )
    return intersection / min(w * h, ow * oh)


__all__ = [
    "MAX_IMAGE_PIXELS",
    "collect_supplement_candidates",
    "find_tall_balloon_crops",
]
