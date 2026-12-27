from __future__ import annotations

import numpy as np

from manga_supplement import MAX_IMAGE_PIXELS, collect_supplement_candidates


def _fixture(offset_x: int = 0):
    image = np.full((800, 1200, 3), 255, dtype=np.uint8)
    # Enclosed white balloon area; its inner contour supports the OCR box.
    image[190:290, 790:880] = 0
    image[194:286, 794:876] = 255
    region = (0, 50, 560, 700)
    baseline = [
        {"text": "甲", "x": 100 + offset_x, "y": 180, "w": 20, "h": 48},
        {"text": "乙", "x": 300 + offset_x, "y": 400, "w": 20, "h": 48},
    ]
    supplement = [{"text": "補讀", "x": 820 + offset_x, "y": 205, "w": 20, "h": 70, "confidence": 0.8}]
    return image, region, baseline, supplement


def test_accepts_supported_opposite_vertical_item_and_preserves_global_format():
    image, region, baseline, supplement = _fixture(offset_x=100)
    result = collect_supplement_candidates(image, region, baseline, 100, 0, supplement)
    assert result == supplement
    assert result[0] is not supplement[0]


def test_rejects_nonvertical_inside_region_and_unsupported_items():
    image, region, baseline, supplement = _fixture()
    nonvertical = {**supplement[0], "w": 55, "h": 60}
    inside = {**supplement[0], "x": 200}
    unsupported = {**supplement[0], "x": 1000}
    empty_text = {**supplement[0], "text": None}
    result = collect_supplement_candidates(
        image, region, baseline, 0, 0, [nonvertical, inside, unsupported, empty_text]
    )
    assert result == []


def test_deduplicates_against_baseline_and_prior_supplement():
    image, region, baseline, supplement = _fixture()
    baseline[0] = {"text": "舊框", "x": 818, "y": 207, "w": 22, "h": 68}
    assert collect_supplement_candidates(image, region, baseline, 0, 0, supplement) == []

    image, region, baseline, supplement = _fixture()
    twin = {**supplement[0], "x": 821}
    assert collect_supplement_candidates(image, region, baseline, 0, 0, [*supplement, twin]) == [supplement[0]]


def test_rejects_nonfinite_out_of_bounds_and_oversized_inputs():
    image, region, baseline, supplement = _fixture()
    invalid = {**supplement[0], "x": float("nan")}
    outside = {**supplement[0], "x": 1190}
    assert collect_supplement_candidates(image, region, baseline, 0, 0, [invalid, outside]) == []
    assert collect_supplement_candidates(image, region, baseline, 0, 0, supplement) == supplement

    too_large = np.zeros((MAX_IMAGE_PIXELS // 2 + 1, 2, 3), dtype=np.uint8)
    assert collect_supplement_candidates(
        too_large, (0, 0, 1, 1), baseline, 0, 0, supplement
    ) == []
