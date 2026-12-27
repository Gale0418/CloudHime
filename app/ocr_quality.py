from __future__ import annotations

import difflib
import heapq
import math
import re
from collections import Counter
from typing import Any

NOISE_ONLY_PATTERN = re.compile(r"^[-_=.,|/\\:;~^]+$")
REPEATED_DIAMOND_TEXTURE_PATTERN = re.compile(r"^(?:◆\s*){24,}$")
HAS_CJK_PATTERN = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
HORIZONTAL_SPACE_PATTERN = re.compile(r"[^\S\r\n]+")
MAX_CONTAINED_OCR_DEDUP_ITEMS = 128
_OCR_DUPLICATE_FRAGMENT_SEPARATORS = frozenset(",， \t\r\n\u3000")
CLOSING_PUNCTUATION = "，。！？：；、﹐﹒﹔﹕﹖﹗)]}〉》」』】〕］〉〉,.!?;:"
OPENING_PUNCTUATION = "「『（【〔［〈《([{"


def _normalize_confidence(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    if confidence > 1.0:
        confidence = confidence / 100.0 if confidence > 1.5 else 1.0
    return max(0.0, min(confidence, 1.0))


def normalize_ocr_confidence(value: Any) -> float | None:
    """Normalize backend confidence values to the inclusive 0..1 range."""
    return _normalize_confidence(value)


def weighted_ocr_confidence(items: list[dict[str, Any]]) -> float | None:
    weighted_total = 0.0
    total_weight = 0
    for item in items or []:
        confidence = _normalize_confidence(item.get("confidence"))
        if confidence is None:
            continue
        weight = max(1, len(normalize_ocr_text(item.get("text", ""))))
        weighted_total += confidence * weight
        total_weight += weight
    if total_weight == 0:
        return None
    return weighted_total / total_weight


def _score_text_fragment(text: str, confidence: Any) -> int:
    normalized_text = normalize_ocr_text(text)
    if not normalized_text:
        return 0
    text_len = len(normalized_text)
    confidence_value = _normalize_confidence(confidence)
    if confidence_value is None:
        confidence_value = 0.5
    confidence_bonus = round(confidence_value * 8)
    short_penalty = max(0, 6 - text_len) * 2
    noise_chars = sum(
        1
        for char in normalized_text
        if not (char.isalnum() or HAS_CJK_PATTERN.search(char) or char.isspace())
    )
    noise_penalty = round((noise_chars / max(1, text_len)) * 6)
    cjk_bonus = 3 if HAS_CJK_PATTERN.search(normalized_text) else 0
    return text_len + confidence_bonus + cjk_bonus - short_penalty - noise_penalty


def normalize_ocr_text(text: Any) -> str:
    """Normalize OCR spacing while preserving meaningful Latin word spacing/newlines."""
    if not text:
        return ""
    normalized = str(text).strip()
    normalized = HORIZONTAL_SPACE_PATTERN.sub(" ", normalized)
    normalized = re.sub(
        r"(?<=[\u3040-\u30ff\u4e00-\u9fff])[^\S\r\n]+(?=[\u3040-\u30ff\u4e00-\u9fff])",
        "",
        normalized,
    )
    closing = re.escape(CLOSING_PUNCTUATION)
    opening = re.escape(OPENING_PUNCTUATION)
    normalized = re.sub(rf"[^\S\r\n]+([{closing}])", r"\1", normalized)
    normalized = re.sub(rf"([{opening}])[^\S\r\n]+", r"\1", normalized)
    normalized = re.sub(
        rf"(?<=[\u3040-\u30ff\u4e00-\u9fff])([{closing}])[^\S\r\n]+(?=[\u3040-\u30ff\u4e00-\u9fff])",
        r"\1",
        normalized,
    )
    return normalized


def is_valid_content(text: Any) -> bool:
    if not text:
        return False
    text = str(text).strip()
    if len(text) == 0:
        return False
    if NOISE_ONLY_PATTERN.match(text):
        return False
    has_cjk = HAS_CJK_PATTERN.search(text)
    if len(text) < 2 and not has_cjk and not text.isdigit():
        return False
    if text.lower() in {"ii", "ll", "rr", "..."}:
        return False
    return True


def _is_repeated_diamond_texture(item: dict[str, Any]) -> bool:
    """Drop only dense, square OCR runs of ornamental diamonds, never mixed text."""
    text = normalize_ocr_text(item.get("text", ""))
    if not REPEATED_DIAMOND_TEXTURE_PATTERN.fullmatch(text):
        return False
    try:
        width = float(item["w"])
        height = float(item["h"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    if not math.isfinite(width) or not math.isfinite(height) or width < 1 or height < 1:
        return False
    aspect_ratio = width / height
    # A compact, nearly square repeated pattern matches the real clothing
    # texture false positive; ordinary line-shaped symbols remain.
    return 0.70 <= aspect_ratio <= 1.60


def filter_repeated_diamond_texture_items(
    items: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Filter only obvious repeated-diamond texture boxes after OCR selection."""
    return [
        item for item in (items or [])
        if not _is_repeated_diamond_texture(item)
    ]


def deduplicate_contained_overlapping_ocr_items(
    items: list[dict[str, Any]] | None,
    *,
    min_containment: float = 0.85,
    max_area_ratio: float = 0.50,
    max_text_ratio: float = 0.50,
) -> list[dict[str, Any]]:
    """Drop a small OCR fragment only when a larger overlapping item contains it.

    Require near-complete box containment and a multiset subset of at least
    three CJK characters; this targets duplicate fragments while keeping
    nearby dialogue and overlapping annotations that carry different text.
    """
    if items is None:
        return []
    if len(items) > MAX_CONTAINED_OCR_DEDUP_ITEMS:
        return items
    candidates = list(items or ())
    valid: list[
        tuple[int, dict[str, Any], tuple[float, float, float, float], str, Counter[str], bool]
    ] = []
    for index, item in enumerate(candidates):
        if not isinstance(item, dict):
            continue
        try:
            x, y, width, height = (float(item[key]) for key in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(value) for value in (x, y, width, height)) or width <= 0 or height <= 0:
            continue
        normalized_text = normalize_ocr_text(item.get("text", ""))
        cjk_text = "".join(character for character in normalized_text if HAS_CJK_PATTERN.fullmatch(character))
        if len(cjk_text) < 3:
            continue
        safe_fragment_text = not any(
            not HAS_CJK_PATTERN.fullmatch(character)
            and character not in _OCR_DUPLICATE_FRAGMENT_SEPARATORS
            for character in normalized_text
        )
        valid.append((index, item, (x, y, x + width, y + height), cjk_text, Counter(cjk_text), safe_fragment_text))

    removed: set[int] = set()
    larger_first = sorted(
        valid,
        key=lambda row: (row[2][2] - row[2][0]) * (row[2][3] - row[2][1]),
        reverse=True,
    )
    for small_pos, (small_index, _small_item, small_box, small_text, small_signature, safe_fragment_text) in enumerate(larger_first):
        if not safe_fragment_text:
            continue
        small_area = max(1.0, (small_box[2] - small_box[0]) * (small_box[3] - small_box[1]))
        small_text_length = sum(small_signature.values())
        for _large_index, _large_item, large_box, large_text, large_signature, _large_safe in larger_first[:small_pos]:
            large_area = (large_box[2] - large_box[0]) * (large_box[3] - large_box[1])
            if small_area / max(1.0, large_area) > max_area_ratio:
                continue
            intersection = max(0.0, min(small_box[2], large_box[2]) - max(small_box[0], large_box[0])) * max(
                0.0, min(small_box[3], large_box[3]) - max(small_box[1], large_box[1])
            )
            if intersection / small_area < min_containment:
                continue
            large_text_length = sum(large_signature.values())
            if small_text_length / max(1, large_text_length) > max_text_ratio:
                continue
            if small_text in large_text:
                continue
            if not all(count <= large_signature[character] for character, count in small_signature.items()):
                continue
            removed.add(small_index)
            break

    return [item for index, item in enumerate(candidates) if index not in removed]


def needs_cjk_tight_join(left_text: str, right_text: str) -> bool:
    if not left_text or not right_text:
        return False
    left_char = left_text[-1]
    right_char = right_text[0]
    return bool(
        HAS_CJK_PATTERN.search(left_char)
        or HAS_CJK_PATTERN.search(right_char)
        or left_char in OPENING_PUNCTUATION
        or right_char in CLOSING_PUNCTUATION + ")]"
    )


def _vertical_overlap_ratio(first: dict[str, Any], second: dict[str, Any]) -> float:
    first_top = float(first["y"])
    first_bottom = first_top + float(first["h"])
    second_top = float(second["y"])
    second_bottom = second_top + float(second["h"])
    overlap = max(0.0, min(first_bottom, second_bottom) - max(first_top, second_top))
    return overlap / max(1.0, min(float(first["h"]), float(second["h"])))


def _same_horizontal_line(anchor: dict[str, Any], candidate: dict[str, Any]) -> bool:
    anchor_height = float(anchor["h"])
    candidate_height = float(candidate["h"])
    anchor_center = float(anchor["y"]) + anchor_height / 2.0
    candidate_center = float(candidate["y"]) + candidate_height / 2.0
    center_delta = abs(anchor_center - candidate_center)
    min_height = min(anchor_height, candidate_height)
    return center_delta < min_height * 0.5 or _vertical_overlap_ratio(anchor, candidate) >= 0.8


def _group_horizontal_lines(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group items against a stable, largest-height anchor to avoid chain merges."""
    if not isinstance(items, (list, tuple)):
        items = list(items)

    # The general implementation below is intentionally retained for unusual
    # coordinates. The sweep is safe only when float rounding cannot make two
    # disjoint vertical spans appear compatible through the center comparison.
    safe_items: list[tuple[float, float]] = []
    try:
        for item in items:
            y_value, x_value, h_value = item["y"], item["x"], item["h"]
            if (
                type(y_value) not in (int, float)
                or type(x_value) not in (int, float)
                or type(h_value) not in (int, float)
            ):
                raise ValueError("non-native numeric bbox")
            if (
                isinstance(y_value, int) and abs(y_value) > 2**53
                or isinstance(x_value, int) and abs(x_value) > 2**53
            ):
                raise ValueError("inexact integer sort coordinate")
            y, x, height = float(y_value), float(x_value), float(h_value)
            if not math.isfinite(y) or not math.isfinite(x) or not math.isfinite(height) or height <= 0:
                raise ValueError("non-finite or non-positive bbox")
            bottom = y + height
            center = y + height / 2.0
            if (
                bottom <= y
                or not math.isfinite(bottom)
                or not math.isfinite(center)
                or math.ulp(y) > height / 16.0
                or math.ulp(center) > height / 16.0
                or math.ulp(bottom) > height / 16.0
            ):
                raise ValueError("bbox precision is too coarse for sweep pruning")
            safe_items.append((y, bottom))
    except (KeyError, TypeError, ValueError, OverflowError):
        safe_items = []

    if safe_items and len(safe_items) == len(items):
        lines: list[dict[str, Any]] = []
        line_ids_by_identity: dict[int, int] = {}
        line_min_bottom: list[float] = []
        line_versions: list[int] = []
        line_active: list[bool] = []
        active_ids: list[int] = []
        expired_count = 0
        expirations: list[tuple[float, int, int]] = []

        ordered = sorted(items, key=lambda value: (value["y"], value["x"]))
        # Map object identity to its prevalidated span. Input items are dicts,
        # and this avoids redoing conversions in the hot loop.
        spans = {id(item): span for item, span in zip(items, safe_items)}
        for item in ordered:
            item_y, item_bottom = spans[id(item)]
            while expirations and expirations[0][0] <= item_y:
                _, version, line_id = heapq.heappop(expirations)
                if line_active[line_id] and line_versions[line_id] == version:
                    line_active[line_id] = False
                    expired_count += 1

            matching_lines = [
                lines[line_id]
                for line_id in active_ids
                if line_active[line_id]
                and all(_same_horizontal_line(member, item) for member in lines[line_id]["items"])
            ]
            if not matching_lines:
                line_id = len(lines)
                lines.append({"anchor": item, "items": [item]})
                line_ids_by_identity[id(lines[-1])] = line_id
                line_min_bottom.append(item_bottom)
                line_versions.append(0)
                line_active.append(True)
                active_ids.append(line_id)
                heapq.heappush(expirations, (item_bottom, 0, line_id))
            else:
                line = min(
                    matching_lines,
                    key=lambda value: abs(
                        (float(value["anchor"]["y"]) + float(value["anchor"]["h"]) / 2.0)
                        - (float(item["y"]) + float(item["h"]) / 2.0)
                    ),
                )
                line["items"].append(item)
                if float(item["h"]) > float(line["anchor"]["h"]):
                    line["anchor"] = item
                line_id = line_ids_by_identity[id(line)]
                if item_bottom < line_min_bottom[line_id]:
                    line_min_bottom[line_id] = item_bottom
                    line_versions[line_id] += 1
                    heapq.heappush(
                        expirations,
                        (item_bottom, line_versions[line_id], line_id),
                    )

            if expired_count > len(active_ids) // 2:
                active_ids = [line_id for line_id in active_ids if line_active[line_id]]
                expired_count = 0
        return [line["items"] for line in lines]

    # Compatibility path for malformed or numerically fragile coordinates.
    lines: list[dict[str, Any]] = []
    for item in sorted(items, key=lambda value: (value["y"], value["x"])):
        matching_lines = [
            line
            for line in lines
            if all(_same_horizontal_line(member, item) for member in line["items"])
        ]
        if not matching_lines:
            lines.append({"anchor": item, "items": [item]})
            continue
        line = min(
            matching_lines,
            key=lambda value: abs(
                (float(value["anchor"]["y"]) + float(value["anchor"]["h"]) / 2.0)
                - (float(item["y"]) + float(item["h"]) / 2.0)
            ),
        )
        line["items"].append(item)
        if float(item["h"]) > float(line["anchor"]["h"]):
            line["anchor"] = item
    return [line["items"] for line in lines]


def _is_vertical_cjk_column(item: dict[str, Any]) -> bool:
    text = normalize_ocr_text(item.get("text", ""))
    width = float(item.get("w", 0))
    height = float(item.get("h", 0))
    return bool(
        text
        and HAS_CJK_PATTERN.search(text)
        and width > 0
        and not _is_vertical_group(item)
        and (
            height >= width * 2.5
            or (len(text) >= 3 and height >= width * 1.8)
        )
    )


def _is_vertical_group(item: dict[str, Any]) -> bool:
    """Recognize already-merged vertical paragraphs to keep repeated scoring stable."""
    text = normalize_ocr_text(item.get("text", ""))
    width = float(item.get("w", 0))
    height = float(item.get("h", 0))
    return bool(
        len(text) >= 5
        and HAS_CJK_PATTERN.search(text)
        and width > 0
        and height >= width * 1.5
        and (len(text) * width / max(1.0, height)) >= 2.5
    )


def _vertical_columns_compatible(first: dict[str, Any], second: dict[str, Any]) -> bool:
    first_left, first_right = float(first["x"]), float(first["x"]) + float(first["w"])
    second_left, second_right = float(second["x"]), float(second["x"]) + float(second["w"])
    horizontal_gap = max(0.0, max(first_left, second_left) - min(first_right, second_right))
    max_gap = math.ceil(min(float(first["w"]), float(second["w"])) * 0.8)
    vertical_overlap = _vertical_overlap_ratio(first, second)
    # A short vertical gap alone also occurs between adjacent speech bubbles.
    # An already merged paragraph needs stronger alignment before absorbing
    # another column; otherwise rescoring can join neighboring balloons.
    premerged = any(
        _is_vertical_group(item) and not _is_vertical_cjk_column(item)
        for item in (first, second)
    )
    min_overlap = 0.80 if premerged else 0.35
    return horizontal_gap <= max_gap and vertical_overlap >= min_overlap


def _group_vertical_columns(items: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Cluster adjacent CJK columns with compatible vertical spans."""
    groups: list[list[dict[str, Any]]] = []
    for item in sorted(items, key=lambda value: (-float(value["x"]), float(value["y"]))):
        # Compare with the adjacent column only. A whole-group comparison
        # would incorrectly split ordinary three-column dialogue balloons.
        matches = [
            group
            for group in groups
            if not (
                _is_vertical_group(group[-1])
                and not _is_vertical_cjk_column(group[-1])
                and _is_vertical_group(item)
                and not _is_vertical_cjk_column(item)
            )
            and _vertical_columns_compatible(group[-1], item)
        ]
        if not matches:
            groups.append([item])
        else:
            matches[0].append(item)
    return groups


def _merge_vertical_columns(columns: list[dict[str, Any]]) -> dict[str, Any]:
    ordered = sorted(columns, key=lambda item: (-float(item["x"]), float(item["y"])))
    text = "".join(normalize_ocr_text(item.get("text", "")) for item in ordered)
    x1 = min(item["x"] for item in ordered)
    y1 = min(item["y"] for item in ordered)
    x2 = max(item["x"] + item["w"] for item in ordered)
    y2 = max(item["y"] + item["h"] for item in ordered)
    weighted_confidence = [
        (
            _normalize_confidence(item.get("confidence")),
            len(normalize_ocr_text(item.get("text", ""))),
        )
        for item in ordered
    ]
    weighted_confidence = [(value, weight) for value, weight in weighted_confidence if value is not None]
    total_weight = sum(weight for _, weight in weighted_confidence)
    confidence = (
        sum(value * weight for value, weight in weighted_confidence) / total_weight
        if total_weight
        else None
    )
    return {
        "text": normalize_ocr_text(text),
        "x": x1,
        "y": y1,
        "w": x2 - x1,
        "h": y2 - y1,
        "confidence": confidence,
    }


def _vertical_reading_order(item: dict[str, Any], row_height: float) -> tuple[int, float]:
    return (round(float(item["y"]) / max(1.0, row_height * 2.0)), -float(item["x"]))


def _order_mixed_vertical_and_horizontal(
    vertical_items: list[dict[str, Any]],
    horizontal_items: list[dict[str, Any]],
    row_height: float,
) -> list[dict[str, Any]]:
    row_scale = max(1.0, row_height * 2.0)
    rows: dict[int, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    for item in vertical_items:
        row = round(float(item["y"]) / row_scale)
        rows.setdefault(row, ([], []))[0].append(item)
    for item in horizontal_items:
        row = round(float(item["y"]) / row_scale)
        rows.setdefault(row, ([], []))[1].append(item)

    ordered: list[dict[str, Any]] = []
    for row in sorted(rows):
        vertical_row, horizontal_row = rows[row]
        vertical_row.sort(key=lambda item: -float(item["x"]))
        # A coarse row bucket can contain several stacked horizontal lines.
        # Preserve top-to-bottom line order before sorting within each line;
        # x alone can invert vertically adjacent OCR fragments.
        horizontal_row = [
            item
            for line in _group_horizontal_lines(horizontal_row)
            for item in sorted(line, key=lambda value: float(value["x"]))
        ]
        for index in range(max(len(vertical_row), len(horizontal_row))):
            if index < len(vertical_row):
                ordered.append(vertical_row[index])
            if index < len(horizontal_row):
                ordered.append(horizontal_row[index])
    return ordered


def merge_horizontal_lines(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge horizontal OCR items without mutating input, preserving bbox/confidence."""
    if not items:
        return []

    vertical_columns = [item for item in items if _is_vertical_cjk_column(item)]
    vertical_groups = [
        item for item in items
        if _is_vertical_group(item) and not _is_vertical_cjk_column(item)
    ]
    vertical_mode = bool(vertical_columns or vertical_groups)
    if vertical_mode:
        # Previously merged paragraphs stay atomic, but can accept an adjacent
        # column left over from an earlier per-region scoring pass.
        vertical_units = vertical_columns + vertical_groups
        grouped_columns = _group_vertical_columns(vertical_units)
        merged_vertical = [
            _merge_vertical_columns(group) if len(group) > 1 else dict(group[0])
            for group in grouped_columns
        ]
        other_items = [
            item for item in items
            if item not in vertical_units
        ]
        merged_other = merge_horizontal_lines(other_items) if other_items else []
        combined = merged_vertical + merged_other
        row_height = sorted(float(item["h"]) for item in combined)[len(combined) // 2]
        if merged_other:
            # Keep each writing direction's subsequence intact. Alternate
            # vertical and horizontal items within a row for stable mixed order.
            return _order_mixed_vertical_and_horizontal(
                merged_vertical,
                merged_other,
                row_height,
            )
        return sorted(combined, key=lambda item: _vertical_reading_order(item, row_height))

    merged: list[dict[str, Any]] = []
    for line in _group_horizontal_lines(items):
        ordered_line = sorted(line, key=lambda item: (item["x"], item["y"]))
        line_height = max(float(item["h"]) for item in ordered_line)
        idx = 0
        while idx < len(ordered_line):
            base = ordered_line[idx]
            text = base["text"]
            x1, y1 = base["x"], base["y"]
            x2 = base["x"] + base["w"]
            y2 = base["y"] + base["h"]
            confidence_sum = 0.0
            confidence_weight = 0.0

            def add_confidence(item: dict[str, Any]) -> None:
                nonlocal confidence_sum, confidence_weight
                normalized_text = normalize_ocr_text(item.get("text", ""))
                confidence = _normalize_confidence(item.get("confidence"))
                if not normalized_text or confidence is None:
                    return
                weight = float(len(normalized_text))
                confidence_sum += confidence * weight
                confidence_weight += weight

            add_confidence(base)
            next_idx = idx + 1
            while next_idx < len(ordered_line):
                candidate = ordered_line[next_idx]
                if candidate["x"] - x2 < line_height * 2.0:
                    joiner = "" if needs_cjk_tight_join(text, candidate["text"]) else " "
                    text += joiner + candidate["text"]
                    x2 = max(x2, candidate["x"] + candidate["w"])
                    y2 = max(y2, candidate["y"] + candidate["h"])
                    y1 = min(y1, candidate["y"])
                    add_confidence(candidate)
                    next_idx += 1
                else:
                    break
            merged.append(
                {
                    "text": normalize_ocr_text(text),
                    "x": x1,
                    "y": y1,
                    "w": x2 - x1,
                    "h": y2 - y1,
                    "confidence": confidence_sum / confidence_weight if confidence_weight else None,
                }
            )
            idx = next_idx
    return merged


def score_ocr_items(
    raw_items: list[dict[str, Any]],
    *,
    allow_relaxed: bool = False,
) -> tuple[int, list[dict[str, Any]]]:
    if not raw_items:
        return -1, []
    merged_items = merge_horizontal_lines(raw_items)
    filtered_items = [item for item in merged_items if is_valid_content(item["text"])]
    if allow_relaxed:
        filtered_items = [
            item
            for item in merged_items
            if normalize_ocr_text(item.get("text", ""))
            and not NOISE_ONLY_PATTERN.fullmatch(normalize_ocr_text(item.get("text", "")))
        ]
    if not filtered_items:
        return 0, []
    score = sum(
        _score_text_fragment(item["text"], item.get("confidence"))
        for item in filtered_items
    )
    return score, filtered_items


def deduplicate_cross_region_ocr_items(
    region_items: list[tuple[Any, list[dict[str, Any]]]],
) -> list[Any]:
    """Drop only exact OCR item duplicates reported by different regions.

    The item text and bounding box must match exactly. Repeated items from the
    same region, malformed items, and items with non-scalar geometry are kept.
    The first occurrence and input order are preserved.
    """
    deduplicated: list[Any] = []
    seen_regions_by_key: dict[tuple[Any, ...], set[Any]] = {}

    for entry in region_items or ():
        if not isinstance(entry, (tuple, list)) or len(entry) != 2:
            continue
        region_index, items = entry
        if not isinstance(items, (tuple, list)):
            continue

        try:
            hash(region_index)
        except (TypeError, ValueError):
            region_is_hashable = False
        else:
            region_is_hashable = True

        for item in items:
            if not isinstance(item, dict):
                deduplicated.append(item)
                continue
            try:
                text = item["text"]
                x, y, width, height = (
                    item["x"], item["y"], item["w"], item["h"]
                )
            except (KeyError, TypeError):
                deduplicated.append(item)
                continue

            geometry = (x, y, width, height)
            if (
                type(text) is not str
                or any(type(value) not in (int, float) for value in geometry)
            ):
                deduplicated.append(item)
                continue
            try:
                if (
                    not all(math.isfinite(value) for value in geometry)
                    or width <= 0
                    or height <= 0
                ):
                    deduplicated.append(item)
                    continue
            except (OverflowError, TypeError, ValueError):
                deduplicated.append(item)
                continue

            key = (text, *geometry)
            if not region_is_hashable:
                deduplicated.append(item)
                continue

            seen_regions = seen_regions_by_key.setdefault(key, set())
            if seen_regions and region_index not in seen_regions:
                continue
            deduplicated.append(item)
            seen_regions.add(region_index)

    return deduplicated


def should_try_bounded_ocr_rescue(
    items: list[dict[str, Any]],
    *,
    allow_nonempty: bool = False,
    low_confidence_threshold: float = 0.45,
) -> bool:
    """Request empty rescue by default; nonempty low-confidence rescue is opt-in."""
    if not items:
        return True
    if not allow_nonempty:
        return False
    confidence = weighted_ocr_confidence(items)
    return confidence is not None and confidence < low_confidence_threshold


def select_bounded_ocr_rescue_items(
    baseline_items: list[dict[str, Any]],
    candidate_items: list[dict[str, Any]],
    *,
    minimum_candidate_confidence: float = 0.60,
    minimum_confidence_gain: float = 0.15,
) -> list[dict[str, Any]]:
    """Adopt a nonempty rescue only when confidence and local score both improve."""
    baseline = list(baseline_items or [])
    candidate = list(candidate_items or [])
    if not candidate:
        return baseline
    if not baseline:
        return candidate

    baseline_confidence = weighted_ocr_confidence(baseline)
    candidate_confidence = weighted_ocr_confidence(candidate)
    if baseline_confidence is None or candidate_confidence is None:
        return baseline
    if candidate_confidence < minimum_candidate_confidence:
        return baseline
    if candidate_confidence < baseline_confidence + minimum_confidence_gain:
        return baseline

    baseline_score, _ = score_ocr_items(baseline, allow_relaxed=True)
    candidate_score, filtered_candidate = score_ocr_items(candidate, allow_relaxed=True)
    if not filtered_candidate or candidate_score <= baseline_score:
        return baseline
    return filtered_candidate


def summarize_threshold_candidate(items: list[dict[str, Any]], max_items: int = 8, max_chars: int = 240) -> str:
    if not items:
        return ""
    snippets: list[str] = []
    current_chars = 0
    for item in items[:max_items]:
        text = normalize_ocr_text(item.get("text", ""))
        if not text:
            continue
        snippets.append(text)
        current_chars += len(text)
        if current_chars >= max_chars:
            break
    summary = "\n".join(snippets).strip()
    return summary[:max_chars].strip()


def are_ocr_texts_consistent(text1: str, text2: str) -> bool:
    """Check whether two OCR text candidates are consistent.

    Short strings (< 4 chars) require exact match or substring inclusion
    where the length difference is small (len ratio >= 0.4).
    Longer strings (>= 4 chars) allow inclusion or fuzzy ratio >= 0.6.
    """
    t1 = normalize_ocr_text(text1)
    t2 = normalize_ocr_text(text2)
    if not t1 or not t2:
        return False
    if t1 == t2:
        return True

    len1 = len(t1)
    len2 = len(t2)
    min_len = min(len1, len2)
    max_len = max(len1, len2)

    if min_len / max_len < 0.4:
        return False

    if min_len < 4:
        return t1 in t2 or t2 in t1

    if t1 in t2 or t2 in t1:
        return True

    return difflib.SequenceMatcher(None, t1, t2).ratio() >= 0.6


def evaluate_ocr_hint_consensus(
    variant_outputs: list[dict[str, Any]],
) -> tuple[str, list[dict[str, Any]]]:
    """Evaluate consensus among OCR preprocessing variant outputs.

    variant_outputs format:
    [
        {
            "name": "color_scaled",
            "is_primary": True,
            "score": score_int,
            "items": filtered_items_list,
            "summary": summary_str,
        },
        ...
    ]

    Returns (hint_text, winning_items).
    Returns ("", []) if consensus fails or inputs are invalid.
    """
    valid_variants = [
        v
        for v in variant_outputs
        if v
        and v.get("summary")
        and is_valid_content(v.get("summary"))
        and v.get("items")
    ]
    if len(valid_variants) < 2:
        return "", []

    n = len(valid_variants)
    consensus_indices = set()
    for i in range(n):
        for j in range(i + 1, n):
            v1 = valid_variants[i]
            v2 = valid_variants[j]
            if are_ocr_texts_consistent(v1["summary"], v2["summary"]):
                if v1.get("is_primary") or v2.get("is_primary"):
                    consensus_indices.add(i)
                    consensus_indices.add(j)

    if not consensus_indices:
        return "", []

    matching_variants = [valid_variants[i] for i in sorted(consensus_indices)]

    primary_matches = [v for v in matching_variants if v.get("is_primary")]
    candidates_to_pick = primary_matches if primary_matches else matching_variants

    winning_variant = max(
        candidates_to_pick,
        key=lambda v: (v.get("score", 0), len(v.get("summary", ""))),
    )
    items = winning_variant.get("items", [])
    hint = summarize_threshold_candidate(items, max_items=6, max_chars=180).strip()

    if not is_valid_content(hint):
        return "", []

    if len(hint) < 4 and not (
        HAS_CJK_PATTERN.search(hint) or hint.isdigit()
    ):
        return "", []

    return hint[:400], items
