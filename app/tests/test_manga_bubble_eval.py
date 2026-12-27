from __future__ import annotations

import pytest

import manga_bubble_eval as evaluator


def _roi(roi_id: str, x: int, anchor: str | None = None, *, width: int = 10) -> dict:
    item = {"id": roi_id, "xywh": [x, 0, width, 10]}
    if anchor is not None:
        item["anchor"] = anchor
    return item


def _prediction(text: str, x: int, *, y: int = 2, width: int = 2) -> dict:
    return {"text": text, "xywh": [x, y, width, 2]}


def test_repeated_anchor_only_matches_rois_with_locally_assigned_boxes():
    rois = [_roi(f"r{i}", i * 20, "呼") for i in range(4)]
    result = evaluator.evaluate_bubble_ocr(
        rois,
        [_prediction("呼", 2), _prediction("呼", 42)],
    )

    assert result["roi_coverage_count"] == 2
    assert result["anchor_exact_match_count"] == 2
    assert result["anchor_ordered_match_count"] == 2
    assert [roi["has_ocr_box"] for roi in result["rois"]] == [True, False, True, False]
    assert result["rois"][0]["prediction_indices"] == [0]
    assert result["rois"][2]["prediction_indices"] == [1]


def test_overlapping_rois_make_center_ambiguous_and_assign_to_neither():
    result = evaluator.evaluate_bubble_ocr(
        [_roi("left", 0, "字", width=20), _roi("right", 10, "字", width=20)],
        [_prediction("字", 14)],
    )

    assert result["ambiguous_prediction_count"] == 1
    assert result["ambiguous_prediction_indices"] == [0]
    assert result["assigned_prediction_count"] == 0
    assert result["roi_coverage_count"] == 0
    assert all(roi["has_ocr_box"] is False for roi in result["rois"])


def test_invalid_and_unmatched_boxes_are_not_false_positives():
    result = evaluator.evaluate_bubble_ocr(
        [
            _roi("valid", 0, "字"),
            {"id": "bad-roi", "xywh": [5, 5, 0, 10], "anchor": "字"},
        ],
        [
            _prediction("字", -2),
            _prediction("字", 1000),  # Positive coordinates may be off-page; dimensions are unknown.
        ],
    )

    assert result["invalid_roi_count"] == 1
    assert result["invalid_prediction_count"] == 1
    assert result["invalid_prediction_indices"] == [0]
    assert result["unmatched_prediction_count"] == 1
    assert result["unmatched_prediction_indices"] == [1]
    assert result["roi_coverage_count"] == 0
    assert "precision" not in result
    assert "false_positive_count" not in result


def test_empty_or_whitespace_only_normalized_anchor_has_no_text_score():
    result = evaluator.evaluate_bubble_ocr(
        [{"id": "blank", "xywh": [0, 0, 10, 10], "anchor": "　 \t"}],
        [_prediction("anything", 2)],
    )

    roi = result["rois"][0]
    assert roi["has_ocr_box"] is True
    assert roi["anchor"] is None
    assert roi["anchor_exact_match"] is None
    assert roi["anchor_ordered_match"] is None
    assert roi["anchor_lcs_chars"] is None


def test_multiple_prediction_boxes_are_joined_in_input_order_for_anchor_matching():
    roi = _roi("whole", 0, "ABC", width=30)
    forward = evaluator.evaluate_bubble_ocr(
        [roi], [_prediction("A", 1), _prediction("BC", 10)]
    )["rois"][0]
    reversed_items = evaluator.evaluate_bubble_ocr(
        [roi], [_prediction("BC", 10), _prediction("A", 1)]
    )["rois"][0]

    assert forward["assigned_text_in_prediction_order"] == "ABC"
    assert forward["anchor_exact_match"] is True
    assert forward["anchor_ordered_match"] is True
    assert forward["anchor_lcs_chars"] == 3
    assert reversed_items["assigned_text_in_prediction_order"] == "BCA"
    assert reversed_items["anchor_exact_match"] is False
    assert reversed_items["anchor_ordered_match"] is False
    assert reversed_items["anchor_lcs_chars"] == 2


def test_invalid_roi_is_reported_without_becoming_a_scored_target():
    result = evaluator.evaluate_bubble_ocr(
        [{"id": "bad", "xywh": [0, 0, -1, 8], "anchor": "文字"}], []
    )

    assert result["valid_roi_count"] == 0
    assert result["roi_coverage"] is None
    assert result["rois"][0]["valid"] is False
    assert result["rois"][0]["has_ocr_box"] is None


def test_input_caps_and_duplicate_ids_fail_closed():
    too_many = [_roi(str(index), 0) for index in range(evaluator.MAX_ROIS + 1)]
    with pytest.raises(ValueError, match="too many annotated ROIs"):
        evaluator.evaluate_bubble_ocr(too_many, [])

    with pytest.raises(ValueError, match="duplicate ROI id"):
        evaluator.evaluate_bubble_ocr([_roi("same", 0), _roi("same", 20)], [])


def test_lcs_work_budget_limits_large_text_comparisons():
    anchor = "甲" * 1000
    rois = [_roi("a", 0, anchor, width=10), _roi("b", 20, anchor, width=10)]
    predictions = [
        {"text": "乙" * 1000, "xywh": [1, 1, 2, 2]},
        {"text": "乙" * 1000, "xywh": [21, 1, 2, 2]},
    ]

    with pytest.raises(ValueError, match="work limit"):
        evaluator.evaluate_bubble_ocr(rois, predictions)
