"""Position-aware OCR checks for partial manga bubble annotations.

This module reports only ROI coverage and per-ROI anchor matches. It does not
infer that unannotated text is negative, and therefore does not report precision.
"""
from __future__ import annotations

import math
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any


MAX_ROIS = 256
MAX_PREDICTIONS = 4096
MAX_TEXT_CHARS = 1024
MAX_TOTAL_LCS_CELLS = 2_000_000


def _is_sequence(value: Any) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _normalize_text(value: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", value).casefold()
        if not char.isspace()
    )


def _box(value: Any) -> tuple[float, float, float, float] | None:
    if not _is_sequence(value) or len(value) != 4:
        return None
    coords: list[float] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return None
        try:
            number = float(item)
        except OverflowError:
            return None
        if not math.isfinite(number):
            return None
        coords.append(number)
    x, y, width, height = coords
    if x < 0 or y < 0 or width <= 0 or height <= 0:
        return None
    return x, y, width, height


def _lcs_length(left: str, right: str) -> int:
    """Return LCS length using O(len(right)) memory."""
    previous = [0] * (len(right) + 1)
    for char in left:
        current = [0]
        for index, other in enumerate(right, 1):
            current.append(
                previous[index - 1] + 1
                if char == other
                else max(previous[index], current[-1])
            )
        previous = current
    return previous[-1]


def evaluate_bubble_ocr(
    annotated_rois: Sequence[Mapping[str, Any]],
    predictions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Match OCR boxes to unique partial-annotation ROIs by their centers.

    Each ROI must provide ``id`` and ``xywh``; optional ``anchor`` text is
    compared only with OCR predictions assigned to that ROI. Predictions must
    provide ``text`` and ``xywh``. Boxes use top-left-origin source pixels.

    A prediction whose center falls in multiple valid ROIs is counted as
    ambiguous and assigned to none. Invalid predictions and valid predictions
    outside all ROIs are reported separately, never counted as false positives.
    Empty/missing anchors get no text score. The function intentionally has no
    completeness switch and never emits precision or a false-positive count.
    No image dimensions are accepted, so the function cannot test whether a
    positive-coordinate box extends past the source image edge; such boxes are
    simply unmatched unless their centers lie inside an annotated ROI.
    """
    if not _is_sequence(annotated_rois) or not _is_sequence(predictions):
        raise TypeError("annotated_rois and predictions must be sequences")
    if len(annotated_rois) > MAX_ROIS:
        raise ValueError(f"too many annotated ROIs (maximum {MAX_ROIS})")
    if len(predictions) > MAX_PREDICTIONS:
        raise ValueError(f"too many OCR predictions (maximum {MAX_PREDICTIONS})")

    roi_records: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    invalid_roi_count = 0
    for index, raw in enumerate(annotated_rois):
        if not isinstance(raw, Mapping):
            raise TypeError(f"ROI at index {index} must be a mapping")
        if "id" not in raw or raw["id"] is None or not str(raw["id"]).strip():
            raise ValueError(f"ROI at index {index} needs a non-empty id")
        roi_id = str(raw["id"])
        if roi_id in seen_ids:
            raise ValueError(f"duplicate ROI id: {roi_id!r}")
        seen_ids.add(roi_id)
        roi_box = _box(raw.get("xywh"))
        anchor_raw = raw.get("anchor")
        if anchor_raw is not None and not isinstance(anchor_raw, str):
            raise TypeError(f"ROI {roi_id!r} anchor must be text or None")
        anchor = anchor_raw.strip() if isinstance(anchor_raw, str) else ""
        if len(anchor) > MAX_TEXT_CHARS:
            raise ValueError(f"ROI {roi_id!r} anchor exceeds {MAX_TEXT_CHARS} characters")
        if anchor and not _normalize_text(anchor):
            anchor = ""
        if roi_box is None:
            invalid_roi_count += 1
        roi_records.append(
            {
                "id": roi_id,
                "xywh": roi_box,
                "valid": roi_box is not None,
                "anchor": anchor or None,
                "prediction_indices": [],
            }
        )

    valid_predictions: list[dict[str, Any]] = []
    invalid_prediction_indices: list[int] = []
    for index, raw in enumerate(predictions):
        if not isinstance(raw, Mapping):
            invalid_prediction_indices.append(index)
            continue
        text = raw.get("text")
        pred_box = _box(raw.get("xywh"))
        if not isinstance(text, str) or len(text) > MAX_TEXT_CHARS or pred_box is None:
            invalid_prediction_indices.append(index)
            continue
        valid_predictions.append(
            {"index": index, "text": text, "xywh": pred_box, "assigned_roi": None}
        )

    unmatched_prediction_indices: list[int] = []
    ambiguous_prediction_indices: list[int] = []
    for prediction in valid_predictions:
        x, y, width, height = prediction["xywh"]
        center_x, center_y = x + width / 2, y + height / 2
        owners = [
            roi
            for roi in roi_records
            if roi["valid"]
            and roi["xywh"][0] <= center_x < roi["xywh"][0] + roi["xywh"][2]
            and roi["xywh"][1] <= center_y < roi["xywh"][1] + roi["xywh"][3]
        ]
        if len(owners) == 1:
            owner = owners[0]
            owner["prediction_indices"].append(prediction["index"])
            prediction["assigned_roi"] = owner["id"]
        elif len(owners) > 1:
            ambiguous_prediction_indices.append(prediction["index"])
        else:
            unmatched_prediction_indices.append(prediction["index"])

    prediction_by_index = {prediction["index"]: prediction for prediction in valid_predictions}

    lcs_cells = 0
    for roi in roi_records:
        if not roi["valid"] or roi["anchor"] is None:
            continue
        anchor_norm = _normalize_text(roi["anchor"])
        assigned_text = "".join(
            prediction_by_index[index]["text"] for index in roi["prediction_indices"]
        )
        text_norm = _normalize_text(assigned_text)
        lcs_cells += (len(anchor_norm) + 1) * (len(text_norm) + 1)
        if lcs_cells > MAX_TOTAL_LCS_CELLS:
            raise ValueError(
                "anchor text comparison exceeds the configured work limit "
                f"({MAX_TOTAL_LCS_CELLS} LCS cells)"
            )

    roi_results: list[dict[str, Any]] = []
    covered_roi_count = 0
    anchor_exact_count = 0
    anchor_ordered_count = 0
    scored_anchor_count = 0
    for roi in roi_records:
        if not roi["valid"]:
            roi_results.append(
                {
                    "id": roi["id"],
                    "valid": False,
                    "has_ocr_box": None,
                    "prediction_count": 0,
                    "prediction_indices": [],
                    "anchor_exact_match": None,
                    "anchor_ordered_match": None,
                    "anchor_lcs_chars": None,
                    "anchor_lcs_recall": None,
                }
            )
            continue
        prediction_indices = roi["prediction_indices"]
        has_box = bool(prediction_indices)
        covered_roi_count += int(has_box)
        assigned_text = "".join(
            prediction_by_index[index]["text"] for index in prediction_indices
        )
        anchor = roi["anchor"]
        if anchor is None:
            exact_match = ordered_match = lcs_chars = lcs_recall = None
        else:
            anchor_norm = _normalize_text(anchor)
            text_norm = _normalize_text(assigned_text)
            exact_match = text_norm == anchor_norm
            ordered_match = anchor_norm in text_norm
            lcs_chars = _lcs_length(anchor_norm, text_norm)
            lcs_recall = lcs_chars / len(anchor_norm) if anchor_norm else None
            if anchor_norm:
                scored_anchor_count += 1
                anchor_exact_count += int(exact_match)
                anchor_ordered_count += int(ordered_match)
        roi_results.append(
            {
                "id": roi["id"],
                "valid": True,
                "has_ocr_box": has_box,
                "prediction_count": len(prediction_indices),
                "prediction_indices": prediction_indices,
                "anchor": anchor,
                "assigned_text_in_prediction_order": assigned_text,
                "anchor_exact_match": exact_match,
                "anchor_ordered_match": ordered_match,
                "anchor_lcs_chars": lcs_chars,
                "anchor_lcs_recall": lcs_recall,
            }
        )

    valid_roi_count = len(roi_records) - invalid_roi_count
    return {
        "evaluation_scope": "partial_roi_annotations_only",
        "precision_reported": False,
        "false_positive_count_reported": False,
        "roi_count": len(roi_records),
        "valid_roi_count": valid_roi_count,
        "invalid_roi_count": invalid_roi_count,
        "roi_coverage_count": covered_roi_count,
        "roi_coverage": covered_roi_count / valid_roi_count if valid_roi_count else None,
        "valid_prediction_count": len(valid_predictions),
        "invalid_prediction_count": len(invalid_prediction_indices),
        "invalid_prediction_indices": invalid_prediction_indices,
        "assigned_prediction_count": sum(len(roi["prediction_indices"]) for roi in roi_records),
        "unmatched_prediction_count": len(unmatched_prediction_indices),
        "unmatched_prediction_indices": unmatched_prediction_indices,
        "ambiguous_prediction_count": len(ambiguous_prediction_indices),
        "ambiguous_prediction_indices": ambiguous_prediction_indices,
        "anchor_scored_roi_count": scored_anchor_count,
        "anchor_exact_match_count": anchor_exact_count,
        "anchor_ordered_match_count": anchor_ordered_count,
        "lcs_cells_evaluated": lcs_cells,
        "rois": roi_results,
    }
