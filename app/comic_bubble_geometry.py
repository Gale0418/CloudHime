"""Conservative OCR item grouping using closed speech-bubble geometry.

This module deliberately uses only image geometry and classic OpenCV / NumPy
operations. It does not recognize text or infer bubbles from learned models.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any
from collections.abc import Sequence

import cv2
import numpy as np


MAX_IMAGE_PIXELS = 6_000_000
MAX_ITEMS = 128
# At most two full-frame-equivalents of pixels are scanned across OCR boxes.
MAX_CUMULATIVE_BOX_PIXELS = 12_000_000
# Bounds Python scans over component stats for each ambiguous two-column group.
MAX_COMPONENTS = 20_000
_BRIGHT_THRESHOLD = 215
_DARK_THRESHOLD = 100


def group_items_by_closed_bubble(
    image: np.ndarray | None,
    items: Sequence[dict[str, Any]] | None,
    offset_x: int = 0,
    offset_y: int = 0,
) -> list[tuple[int, ...]]:
    """Return OCR item-index groups supported by the same enclosed paper area.

    Every input index appears exactly once for a sequence input. A multi-item
    group is emitted only when OCR boxes lie in the same bright connected
    component and that component has a dark, closed outer boundary. Coordinates
    in items are in the global frame; offsets map them into ``image``. Invalid
    or ambiguous inputs fail closed to singleton groups. Non-sequence iterables
    return an empty result without being consumed.
    """
    if items is None:
        return []
    if not isinstance(items, Sequence):
        return []
    if len(items) > MAX_ITEMS:
        return [(index,) for index in range(len(items))]
    item_list = list(items)
    try:
        item_count = len(item_list)
    except TypeError:
        return []
    singleton = [(index,) for index in range(item_count)]
    if item_count < 2 or image is None:
        return singleton

    try:
        array = np.asarray(image)
        if array.ndim == 2:
            height, width = array.shape
            gray = array
        elif array.ndim == 3 and array.shape[2] == 3:
            height, width = array.shape[:2]
            if height < 8 or width < 8 or height * width > MAX_IMAGE_PIXELS:
                return singleton
            gray = cv2.cvtColor(array, cv2.COLOR_BGR2GRAY)
        elif array.ndim == 3 and array.shape[2] == 4:
            height, width = array.shape[:2]
            if height < 8 or width < 8 or height * width > MAX_IMAGE_PIXELS:
                return singleton
            gray = cv2.cvtColor(array, cv2.COLOR_BGRA2GRAY)
        else:
            return singleton
        if height < 8 or width < 8 or height * width > MAX_IMAGE_PIXELS:
            return singleton
        if gray.dtype != np.uint8:
            if not np.issubdtype(gray.dtype, np.number) or not np.isfinite(gray).all():
                return singleton
            gray = np.clip(gray, 0, 255).astype(np.uint8)

        # Bound repeated per-box label scans before creating the component map.
        # OCR boxes often overlap, so sum their clipped area rather than only
        # counting boxes or checking each one independently.
        item_boxes: list[tuple[int, int, int, int] | None] = []
        invalid_geometry = 0
        cumulative_box_pixels = 0
        for item in item_list:
            if not isinstance(item, dict):
                item_boxes.append(None)
                invalid_geometry += 1
                continue
            try:
                x = int(round(float(item["x"]) - int(offset_x)))
                y = int(round(float(item["y"]) - int(offset_y)))
                w = int(round(float(item["w"])))
                h = int(round(float(item["h"])))
            except (KeyError, TypeError, ValueError, OverflowError):
                item_boxes.append(None)
                invalid_geometry += 1
                continue
            x1, y1 = max(0, x), max(0, y)
            x2, y2 = min(width, x + w), min(height, y + h)
            if w <= 0 or h <= 0 or x2 <= x1 or y2 <= y1:
                item_boxes.append(None)
                invalid_geometry += 1
                continue
            cumulative_box_pixels += (x2 - x1) * (y2 - y1)
            if cumulative_box_pixels > MAX_CUMULATIVE_BOX_PIXELS:
                return singleton
            item_boxes.append((x1, y1, x2, y2))
        if invalid_geometry > 1:
            return singleton

        # Do not close gaps: a broken outline must not become grouping proof.
        bright = cv2.threshold(gray, _BRIGHT_THRESHOLD, 255, cv2.THRESH_BINARY)[1]
        component_count, labels, stats, _centroids = cv2.connectedComponentsWithStats(
            bright, connectivity=8
        )
        if component_count - 1 > MAX_COMPONENTS:
            return singleton
    except (cv2.error, TypeError, ValueError, OverflowError):
        return singleton

    by_component: dict[int, list[int]] = defaultdict(list)
    for index, box in enumerate(item_boxes):
        if box is None:
            continue
        x1, y1, x2, y2 = box
        box_labels = labels[y1:y2, x1:x2]
        ids, counts = np.unique(box_labels, return_counts=True)
        if not ids.size:
            continue
        # Label 0 is the unclassified/dark background, not an enclosed bubble.
        positive = ids > 0
        if not np.any(positive):
            continue
        positive_ids = ids[positive]
        positive_counts = counts[positive]
        best_pos = int(np.argmax(positive_counts))
        component_id = int(positive_ids[best_pos])
        coverage = float(positive_counts[best_pos]) / float(box_labels.size)
        if component_id <= 0 or coverage < 0.30:
            continue
        by_component[component_id].append(index)

    groups: list[tuple[int, ...]] = []
    for component_id, indexes in by_component.items():
        if len(indexes) < 2 or not _has_closed_dark_boundary(gray, labels, stats, component_id):
            continue
        # OCR boxes must form a tight, aligned column group. This prevents a
        # large connected white area from joining separate balloons far apart.
        remaining = set(indexes)
        while remaining:
            seed = min(remaining)
            stack = [seed]
            remaining.remove(seed)
            cluster = []
            while stack:
                current = stack.pop()
                cluster.append(current)
                neighbors = [
                    other for other in sorted(remaining)
                    if _are_neighboring_columns(item_boxes[current], item_boxes[other])
                ]
                for other in neighbors:
                    remaining.remove(other)
                    stack.append(other)
            if len(cluster) < 2:
                continue
            if _has_ambiguous_bubble_topology(
                gray, labels, stats, component_id,
                [item_boxes[index] for index in cluster],
                check_overlapping_components=len(cluster) == 2,
                ignore_roi_edge_peaks=len(cluster) > 2,
            ):
                continue
            # A divider that ends just short of the bubble outline may leave the
            # paper connected. Do not let that topology alone join the OCR boxes.
            remaining_cluster = set(cluster)
            while remaining_cluster:
                seed = min(remaining_cluster)
                stack = [seed]
                remaining_cluster.remove(seed)
                accepted = []
                while stack:
                    current = stack.pop()
                    accepted.append(current)
                    neighbors = [
                        other for other in sorted(remaining_cluster)
                        if not _has_vertical_divider(gray, item_boxes[current], item_boxes[other])
                        and not _has_horizontal_divider(gray, item_boxes[current], item_boxes[other])
                    ]
                    for other in neighbors:
                        remaining_cluster.remove(other)
                        stack.append(other)
                if len(accepted) > 1:
                    groups.append(tuple(sorted(accepted)))

    merged_groups = {index for group in groups for index in group}
    result = groups + [(index,) for index in range(len(item_list)) if index not in merged_groups]
    return sorted(result, key=lambda group: group[0])


def _has_ambiguous_bubble_topology(
    gray: np.ndarray,
    labels: np.ndarray,
    stats: np.ndarray,
    component_id: int,
    item_boxes: Sequence[tuple[int, int, int, int]],
    *,
    check_overlapping_components: bool = True,
    ignore_roi_edge_peaks: bool = False,
) -> bool:
    """Reject a connected paper region with evidence of multiple bubble lobes.

    A bright bridge can connect two balloons while their dark outlines remain
    visible. Detect either multiple separated distance-transform cores in the
    same component, or two separately enclosed components with substantially
    overlapping bounds. Both cases fail closed because the OCR boxes alone do
    not prove which balloon owns each column.
    """
    x, y, w, h, _area = (int(value) for value in stats[component_id])
    if min(w, h) < 32 or len(item_boxes) < 2:
        return False
    box_area = w * h

    item_x1 = min(box[0] for box in item_boxes)
    item_y1 = min(box[1] for box in item_boxes)
    item_x2 = max(box[2] for box in item_boxes)
    item_y2 = max(box[3] for box in item_boxes)
    # Restrict topology evidence to the OCR cluster's neighborhood. Full-page
    # connected white regions can span unrelated panels and create false cores.
    pad_x = max(12, int(round(w * 0.35)))
    pad_y = max(12, int(round((item_y2 - item_y1) * 0.5)))
    # A crop centered on three or more columns can cut off one lobe of a
    # bridged component, creating an artificial distance-transform peak at
    # the crop edge. For this bounded topology check, retain the component's
    # full horizontal extent and keep the vertical neighborhood local.
    roi_x1 = x if ignore_roi_edge_peaks else max(x, item_x1 - pad_x)
    roi_y1 = max(y, item_y1 - pad_y)
    roi_x2 = x + w if ignore_roi_edge_peaks else min(x + w, item_x2 + pad_x)
    roi_y2 = min(y + h, item_y2 + pad_y)
    if roi_x2 - roi_x1 < 32 or roi_y2 - roi_y1 < 32:
        return False
    component = (labels[roi_y1:roi_y2, roi_x1:roi_x2] == component_id).astype(np.uint8)
    local_h, local_w = component.shape
    distance = cv2.distanceTransform(component, cv2.DIST_L2, 5)
    # Local maxima must be prominent and separated at the scale of the bubble.
    # A size-relative neighborhood absorbs small raster/antialias fluctuations.
    peak_window = max(9, min(41, int(round(min(local_w, local_h) * 0.16)) | 1))
    boundary_margin = max(2, peak_window // 2)
    if ignore_roi_edge_peaks:
        if local_w <= 2 * boundary_margin or local_h <= 2 * boundary_margin:
            return False
        interior = distance[
            boundary_margin : local_h - boundary_margin,
            boundary_margin : local_w - boundary_margin,
        ]
        maximum = float(interior.max())
    else:
        maximum = float(distance.max())
    if maximum <= 0:
        return False
    local_max = cv2.dilate(distance, np.ones((peak_window, peak_window), np.uint8))
    peak_mask = ((distance >= local_max - 0.01) & (distance >= maximum * 0.60)).astype(np.uint8)
    if ignore_roi_edge_peaks:
        peak_mask[:boundary_margin, :] = 0
        peak_mask[local_h - boundary_margin :, :] = 0
        peak_mask[:, :boundary_margin] = 0
        peak_mask[:, local_w - boundary_margin :] = 0
    peak_count, _peak_labels, peak_stats, peak_centroids = cv2.connectedComponentsWithStats(
        peak_mask, connectivity=8
    )
    peaks = [
        (float(peak_centroids[index][0]), float(peak_centroids[index][1]))
        for index in range(1, peak_count)
        if int(peak_stats[index, cv2.CC_STAT_AREA]) >= 1
        and (
            not ignore_roi_edge_peaks
            or (
                boundary_margin <= float(peak_centroids[index][0]) < local_w - boundary_margin
                and boundary_margin <= float(peak_centroids[index][1]) < local_h - boundary_margin
            )
        )
    ]
    min_horizontal_separation = (0.35 if ignore_roi_edge_peaks else 0.45) * local_w
    max_vertical_drift = 0.25 * local_h
    for first_index, first in enumerate(peaks):
        for second in peaks[first_index + 1 :]:
            if (
                abs(first[0] - second[0]) >= min_horizontal_separation
                and abs(first[1] - second[1]) <= max_vertical_drift
            ):
                return True

    # A short white bridge may connect only one side of a second balloon, so
    # also look for another independently enclosed bright component whose box
    # overlaps this one. Tiny text holes and isolated highlights fail the
    # existing closed-boundary size/rim checks and are ignored. This check is
    # limited to the local OCR cluster, so unrelated page text cannot create
    # an ambiguity signal.
    if not check_overlapping_components:
        return False
    for other_id in range(1, len(stats)):
        if other_id == component_id:
            continue
        ox, oy, ow, oh, _other_area = (int(value) for value in stats[other_id])
        if (
            ow > 1.75 * w or oh > 1.75 * h
            or w > 1.75 * ow or h > 1.75 * oh
        ):
            continue
        intersection_w = max(0, min(x + w, ox + ow) - max(x, ox))
        intersection_h = max(0, min(y + h, oy + oh) - max(y, oy))
        intersection_area = intersection_w * intersection_h
        other_box_area = ow * oh
        if intersection_area < 0.15 * min(box_area, other_box_area):
            continue
        if not any(
            box[0] < min(x + w, ox + ow)
            and box[2] > max(x, ox)
            and box[1] < min(y + h, oy + oh)
            and box[3] > max(y, oy)
            for box in item_boxes
        ):
            continue
        if _has_closed_dark_boundary(gray, labels, stats, other_id):
            return True
    return False


def _has_closed_dark_boundary(
    gray: np.ndarray, labels: np.ndarray, stats: np.ndarray, component_id: int
) -> bool:
    """Require an interior-sized component plus dark support around its rim."""
    x, y, w, h, area = (int(value) for value in stats[component_id])
    image_h, image_w = gray.shape
    if (
        area <= 0
        or x <= 0
        or y <= 0
        or x + w >= image_w
        or y + h >= image_h
        or area / float(image_w * image_h) >= 0.35
        or w < 8
        or h < 8
    ):
        return False
    fill_ratio = area / float(max(1, w * h))
    # A uniformly filled rectangle is more likely a panel than a balloon.
    if fill_ratio >= 0.94:
        return False

    component = (labels[y : y + h, x : x + w] == component_id).astype(np.uint8)
    expanded = cv2.dilate(component, np.ones((5, 5), np.uint8))
    ring = (expanded > 0) & (component == 0)
    if not np.any(ring):
        return False
    local_gray = gray[y : y + h, x : x + w]
    ring_y, ring_x = np.nonzero(ring)
    center_x, center_y = (w - 1) / 2.0, (h - 1) / 2.0
    # Normalize for eccentric bubbles so a tall oval still covers all sectors.
    angles = np.arctan2(
        (ring_y - center_y) / max(1.0, h),
        (ring_x - center_x) / max(1.0, w),
    )
    sectors = np.floor((angles + np.pi) * (8.0 / (2.0 * np.pi))).astype(int)
    sectors = np.clip(sectors, 0, 7)
    dark = local_gray[ring] < _DARK_THRESHOLD
    sector_support = []
    missing_sectors = 0
    for sector in range(8):
        in_sector = sectors == sector
        if int(in_sector.sum()) < 4:
            missing_sectors += 1
            continue
        sector_support.append(float(dark[in_sector].mean()))
    if missing_sectors or not sector_support:
        return False
    ordered = sorted(sector_support)
    median = float(np.median(ordered))
    return (
        ordered[0] >= 0.25
        and ordered[0] / max(0.01, median) >= 0.55
        and float(dark.mean()) >= 0.25
    )


def _has_vertical_divider(
    gray: np.ndarray,
    first: tuple[int, int, int, int],
    second: tuple[int, int, int, int],
) -> bool:
    """Detect a dark stroke crossing the shared vertical reading band."""
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    top, bottom = max(ay1, by1), min(ay2, by2)
    if bottom <= top or (bottom - top) < 0.55 * min(ay2 - ay1, by2 - by1):
        return False
    if ax2 <= bx1:
        left, right = ax2, bx1
    elif bx2 <= ax1:
        left, right = bx2, ax1
    else:
        return False
    if right <= left or right - left > max(4, min(ax2 - ax1, bx2 - bx1)):
        return False
    band = gray[top:bottom, left:right]
    if not band.size:
        return False
    dark = band < _DARK_THRESHOLD
    return (
        float(np.count_nonzero(dark)) / float(band.size) >= 0.08
        or float(np.mean(dark, axis=0).max()) >= 0.70
        or float(np.mean(dark, axis=1).max()) >= 0.70
    )


def _has_horizontal_divider(
    gray: np.ndarray,
    first: tuple[int, int, int, int],
    second: tuple[int, int, int, int],
) -> bool:
    """Detect a dark stroke crossing a shared horizontal reading band."""
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    left, right = max(ax1, bx1), min(ax2, bx2)
    if right <= left or (right - left) < 0.55 * min(ax2 - ax1, bx2 - bx1):
        return False
    if ay2 <= by1:
        top, bottom = ay2, by1
    elif by2 <= ay1:
        top, bottom = by2, ay1
    else:
        return False
    if bottom <= top or bottom - top > max(4, min(ay2 - ay1, by2 - by1)):
        return False
    band = gray[top:bottom, left:right]
    if not band.size:
        return False
    dark = band < _DARK_THRESHOLD
    return (
        float(np.count_nonzero(dark)) / float(band.size) >= 0.08
        or float(np.mean(dark, axis=1).max()) >= 0.70
    )


def _are_neighboring_columns(
    first: tuple[int, int, int, int], second: tuple[int, int, int, int]
) -> bool:
    """Keep candidate groups to close, similarly aligned OCR columns."""
    ax1, ay1, ax2, ay2 = first
    bx1, by1, bx2, by2 = second
    if ax2 <= bx1:
        gap = bx1 - ax2
    elif bx2 <= ax1:
        gap = ax1 - bx2
    else:
        gap = -min(ax2, bx2) + max(ax1, bx1)
    if gap > max(4, 2 * min(ax2 - ax1, bx2 - bx1)):
        return False
    vertical_overlap = max(0, min(ay2, by2) - max(ay1, by1))
    min_height = min(ay2 - ay1, by2 - by1)
    tops_aligned = abs(ay1 - by1) <= max(12, int(0.20 * min_height))
    return vertical_overlap >= 0.45 * min_height or tops_aligned


__all__ = [
    "MAX_IMAGE_PIXELS",
    "MAX_ITEMS",
    "MAX_CUMULATIVE_BOX_PIXELS",
    "MAX_COMPONENTS",
    "group_items_by_closed_bubble",
]
