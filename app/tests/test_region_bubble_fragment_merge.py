import cv2
import numpy as np
import pytest
from unittest.mock import Mock

import cloudhime_workers as workers_module
from cloudhime_workers import (
    MAX_REGION_BUBBLE_EVIDENCE_PAIRS,
    OCRWorker,
    REGION_RENDER_BUBBLE,
    REGION_RENDER_RELIEF,
    SCAN_MODE_REGION,
)


def _worker():
    worker = OCRWorker.__new__(OCRWorker)
    return worker


def _balloon(*, divider=False, broken=False):
    image = np.full((220, 220, 3), 150, dtype=np.uint8)
    cv2.rectangle(image, (7, 7), (102, 102), (0, 0, 0), 2)
    cv2.rectangle(image, (9, 9), (100, 100), (255, 255, 255), -1)
    if divider:
        cv2.line(image, (54, 18), (54, 92), (0, 0, 0), 1)
    if broken:
        cv2.line(image, (7, 55), (48, 55), (0, 0, 0), 10)
    return image


def _items(offset=(0, 0)):
    ox, oy = offset
    return [
        {"text": "建物の中には", "x": ox + 24, "y": oy + 25, "w": 24, "h": 55},
        {"text": "ほ・本当ナンダ", "x": ox + 58, "y": oy + 25, "w": 12, "h": 55},
        {"text": "あの悪魔", "x": ox + 75, "y": oy + 25, "w": 12, "h": 48},
    ]


def test_merges_single_column_into_existing_group_with_enclosed_balloon_proof():
    image = _balloon()
    items = _items()

    merged = _worker().merge_region_bubble_fragments(image, items)

    assert len(merged) == 2
    assert merged[0]["text"] == "ほ・本当ナンダ建物の中には"
    assert (merged[0]["x"], merged[0]["y"], merged[0]["w"], merged[0]["h"]) == (24, 25, 46, 55)
    assert merged[1] is items[2]


def test_single_character_column_is_not_blocked_by_the_geometry_prefilter():
    items = _items()[:2]
    items[1] = dict(items[1], text="火")

    merged = _worker().merge_region_bubble_fragments(_balloon(), items)

    assert len(merged) == 1
    assert merged[0]["text"] == "火建物の中には"


@pytest.mark.parametrize("image", [_balloon(divider=True), _balloon(broken=True)])
def test_rejects_dark_divider_or_broken_balloon(image):
    items = _items()[:2]

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_rejects_one_pixel_divider_across_maximum_allowed_gap():
    image = _balloon()
    cv2.line(image, (48, 18), (48, 92), (0, 0, 0), 1)
    items = [
        {"text": "建物の中には", "x": 23, "y": 25, "w": 19, "h": 55},
        {"text": "ほ・本当ナンダ", "x": 55, "y": 25, "w": 13, "h": 55},
    ]
    # The image-aware gate permits a one-character gap of 13 px here. A single
    # dark column is only 1/13 of the band, below the 8% area-only threshold.
    assert items[1]["x"] - (items[0]["x"] + items[0]["w"]) == 13
    assert 1 / 13 < 0.08

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_rejects_adjacent_separate_balloons():
    image = np.full((220, 220, 3), 150, dtype=np.uint8)
    cv2.rectangle(image, (7, 7), (48, 102), (0, 0, 0), 2)
    cv2.rectangle(image, (9, 9), (46, 100), (255, 255, 255), -1)
    cv2.rectangle(image, (53, 7), (102, 102), (0, 0, 0), 2)
    cv2.rectangle(image, (55, 9), (100, 100), (255, 255, 255), -1)
    items = _items()[:2]

    assert _worker().merge_region_bubble_fragments(image, items) is items


@pytest.mark.parametrize(
    "bridge_top, bridge_bottom", [(23, 78), (20, 81), (18, 82), (15, 87)]
)
def test_rejects_separate_balloons_with_a_white_bridge_between_text_boxes(
    bridge_top, bridge_bottom
):
    image = np.full((220, 220, 3), 150, dtype=np.uint8)
    cv2.rectangle(image, (7, 7), (48, 102), (0, 0, 0), 2)
    cv2.rectangle(image, (9, 9), (46, 100), (255, 255, 255), -1)
    cv2.rectangle(image, (53, 7), (102, 102), (0, 0, 0), 2)
    cv2.rectangle(image, (55, 9), (100, 100), (255, 255, 255), -1)
    # The gap erases the divider across nearly the whole OCR text band. Its
    # remnants above and below still show that these are separate balloons.
    cv2.rectangle(image, (46, bridge_top), (55, bridge_bottom), (255, 255, 255), -1)
    items = [
        {"text": "建物の中には", "x": 23, "y": 25, "w": 19, "h": 55},
        {"text": "ほ本当ナンダ", "x": 55, "y": 25, "w": 13, "h": 55},
    ]

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_rejects_unoutlined_white_panel_on_gray_background():
    image = np.full((220, 220, 3), 150, dtype=np.uint8)
    cv2.rectangle(image, (9, 9), (100, 100), (255, 255, 255), -1)
    items = _items()[:2]

    assert _worker().merge_region_bubble_fragments(image, items) is items


@pytest.mark.parametrize("column_x", [47, 48])
def test_rejects_touching_or_overlapping_boxes_with_divider(column_x):
    image = _balloon()
    cv2.line(image, (47, 18), (47, 92), (0, 0, 0), 1)
    items = _items()[:2]
    items[1] = dict(items[1], x=column_x)

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_rejects_full_white_background_component():
    image = np.full((220, 220, 3), 255, dtype=np.uint8)
    items = _items()[:2]

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_black_background_does_not_merge():
    image = np.zeros((220, 220, 3), dtype=np.uint8)
    items = _items()[:2]

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_offset_is_used_for_image_evidence_but_output_geometry_stays_global():
    image = _balloon()
    items = _items(offset=(120, 230))[:2]

    merged = _worker().merge_region_bubble_fragments(image, items, 120, 230)

    assert len(merged) == 1
    assert (merged[0]["x"], merged[0]["y"], merged[0]["w"], merged[0]["h"]) == (144, 255, 46, 55)


def test_does_not_merge_two_complete_groups_or_change_input_items():
    image = _balloon()
    items = [
        {"text": "右側完整泡泡群文字", "x": 58, "y": 25, "w": 24, "h": 55},
        {"text": "左側另一組泡泡群", "x": 24, "y": 25, "w": 24, "h": 55},
    ]
    before = [dict(item) for item in items]

    merged = _worker().merge_region_bubble_fragments(image, items)

    assert merged is items
    assert items == before


def test_skips_connected_components_when_geometry_has_no_candidate(monkeypatch):
    image = _balloon()
    items = [
        {"text": "一般橫排", "x": 20, "y": 25, "w": 45, "h": 20},
        {"text": "另一段", "x": 70, "y": 25, "w": 40, "h": 20},
    ]
    monkeypatch.setattr(
        workers_module.cv2,
        "connectedComponentsWithStats",
        lambda *args, **kwargs: pytest.fail("geometry gate should avoid connected components"),
    )

    assert _worker().merge_region_bubble_fragments(image, items) is items


def test_skips_pair_search_for_more_than_128_items():
    worker = _worker()
    worker._bubble_item_text_is_cjk = lambda _text: pytest.fail(
        "item cap should return before geometry parsing"
    )
    items = [{"text": "x"}] * 129

    assert worker.merge_region_bubble_fragments(_balloon(), items) is items


def test_returns_original_items_when_evidence_pair_budget_is_exceeded(monkeypatch):
    worker = _worker()
    image = _balloon()
    group = {"text": "建物の中には", "x": 24, "y": 25, "w": 24, "h": 55}
    column = {"text": "ほ・本当ナンダ", "x": 58, "y": 25, "w": 12, "h": 55}
    items = [dict(group)] + [dict(column) for _ in range(MAX_REGION_BUBBLE_EVIDENCE_PAIRS + 1)]
    original_dilate = workers_module.cv2.dilate
    dilation_calls = []

    def count_dilate(*args, **kwargs):
        dilation_calls.append(1)
        return original_dilate(*args, **kwargs)

    monkeypatch.setattr(workers_module.cv2, "dilate", count_dilate)

    assert worker.merge_region_bubble_fragments(image, items) is items
    assert len(dilation_calls) == MAX_REGION_BUBBLE_EVIDENCE_PAIRS


def _run_mock_region_scan(items, monkeypatch, *, image=None, offset=(0, 0), render_mode=REGION_RENDER_BUBBLE):
    image = image if image is not None else np.zeros((140, 320, 3), dtype=np.uint8)
    offset_x, offset_y = offset
    worker = OCRWorker()
    worker.ocr_backends = [object()]
    worker.set_scan_mode(SCAN_MODE_REGION)
    worker.set_region_render_mode(render_mode)
    worker.set_scan_region((offset_x, offset_y, image.shape[1], image.shape[0]))
    worker.capture_scan_area = lambda: (image, offset_x, offset_y)
    worker.run_ocr_with_best_threshold = Mock(return_value=(110, items))
    worker.has_any_multimodal_ai = lambda: False
    worker.has_ai_text_provider = lambda: False
    worker.auto_threshold_enabled = False
    worker.google_ocr_enabled = False
    worker.translate_items_with_ai_and_providers = Mock(
        side_effect=lambda texts, _parts, _merged: (
            [f"mock-{index}" for index, _text in enumerate(texts)],
            ["mock"] * len(texts),
        )
    )
    worker.set_scan_generation(1)
    worker.enqueue_scan_request(1)
    monkeypatch.setattr(workers_module.time, "sleep", lambda _seconds: None)
    try:
        worker.run_scan_once()
        return worker.last_results, worker.translate_items_with_ai_and_providers.call_args.args[0]
    finally:
        worker.cleanup()


@pytest.mark.parametrize("count", [2, 3])
def test_region_scan_keeps_same_height_vertical_cjk_bubbles_separate(monkeypatch, count):
    items = [
        {"text": f"泡泡{index}", "x": 18 + index * 135, "y": 24, "w": 12, "h": 60}
        for index in range(count)
    ]
    results, translated_sources = _run_mock_region_scan(items, monkeypatch)

    assert len(results) == count
    assert len(translated_sources) == count
    assert [(item[1], item[2], item[3], item[4]) for item in results] == [
        (item["x"], item["y"], item["w"], item["h"]) for item in items
    ]


@pytest.mark.parametrize("count", [2, 3])
def test_region_scan_keeps_single_character_vertical_bubbles_separate(monkeypatch, count):
    chars = ["中", "日", "文"]
    items = [
        {"text": chars[index], "x": 18 + index * 135, "y": 24, "w": 12, "h": 60}
        for index in range(count)
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch)

    assert len(results) == count
    assert len(translated_sources) == count
    assert [(item[1], item[2], item[3], item[4]) for item in results] == [
        (item["x"], item["y"], item["w"], item["h"]) for item in items
    ]


def test_region_scan_keeps_vertical_and_horizontal_mixed_items_separate(monkeypatch):
    items = [
        {"text": "中", "x": 18, "y": 24, "w": 12, "h": 60},
        {"text": "日", "x": 180, "y": 24, "w": 12, "h": 60},
        {"text": "side note", "x": 80, "y": 45, "w": 45, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch)

    assert len(results) == 3
    assert len(translated_sources) == 3


def test_region_scan_still_collapses_a_horizontal_single_line(monkeypatch):
    items = [
        {"text": "first", "x": 18, "y": 24, "w": 40, "h": 18},
        {"text": "second", "x": 64, "y": 25, "w": 45, "h": 18},
        {"text": "third", "x": 115, "y": 24, "w": 35, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch)

    assert len(results) == 1
    assert len(translated_sources) == 1
    assert results[0][1:] == (18, 24, 132, 19)


def test_region_scan_keeps_overlapping_same_line_fragments_together(monkeypatch):
    items = [
        {"text": "long fragment", "x": 18, "y": 24, "w": 112, "h": 18},
        {"text": "overlap", "x": 30, "y": 24, "w": 25, "h": 18},
        {"text": "tail", "x": 136, "y": 24, "w": 20, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch)

    assert len(results) == 1
    assert len(translated_sources) == 1
    assert results[0][1:] == (18, 24, 138, 18)


@pytest.mark.parametrize(
    "background, fill, outline",
    [
        ((150, 150, 150), (255, 255, 255), (0, 0, 0)),
        ((0, 0, 0), (25, 25, 25), (255, 255, 255)),
        ((70, 90, 120), (235, 220, 190), (30, 80, 210)),
    ],
)
def test_region_scan_keeps_nearby_horizontal_dialogues_separate_when_boundary_is_visible(
    monkeypatch, background, fill, outline
):
    image = np.full((120, 120, 3), background, dtype=np.uint8)
    cv2.rectangle(image, (12, 25), (44, 80), outline, 2)
    cv2.rectangle(image, (14, 27), (42, 78), fill, -1)
    cv2.rectangle(image, (47, 25), (82, 80), outline, 2)
    cv2.rectangle(image, (49, 27), (80, 78), fill, -1)
    items = [
        {"text": "左邊的話", "x": 22, "y": 43, "w": 20, "h": 18},
        {"text": "右邊的話", "x": 48, "y": 43, "w": 20, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch, image=image)

    assert len(results) == 2
    assert translated_sources == [item["text"] for item in items]


def test_region_scan_does_not_treat_disconnected_dots_as_a_balloon_boundary(monkeypatch):
    image = np.full((120, 120, 3), 150, dtype=np.uint8)
    for y in range(28, 82, 2):
        cv2.rectangle(image, (43, y), (44, y), (0, 0, 0), -1)
    items = [
        {"text": "通常文字", "x": 22, "y": 43, "w": 20, "h": 18},
        {"text": "同一行", "x": 48, "y": 43, "w": 20, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch, image=image)

    assert len(results) == 1
    assert translated_sources == ["通常文字\n同一行"]


def test_region_scan_detects_nearby_balloon_boundary_with_negative_offset(monkeypatch):
    image = np.full((120, 120, 3), 150, dtype=np.uint8)
    cv2.rectangle(image, (12, 25), (44, 80), (0, 0, 0), 2)
    cv2.rectangle(image, (14, 27), (42, 78), (255, 255, 255), -1)
    cv2.rectangle(image, (47, 25), (82, 80), (0, 0, 0), 2)
    cv2.rectangle(image, (49, 27), (80, 78), (255, 255, 255), -1)
    offset = (-120, -230)
    items = [
        {"text": "左邊對話", "x": offset[0] + 22, "y": offset[1] + 43, "w": 20, "h": 18},
        {"text": "右邊對話", "x": offset[0] + 48, "y": offset[1] + 43, "w": 20, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(
        items, monkeypatch, image=image, offset=offset
    )

    assert len(results) == 2
    assert translated_sources == [item["text"] for item in items]


def test_region_scan_keeps_overlapping_same_line_boxes_together_with_visible_edge(monkeypatch):
    image = np.full((120, 120, 3), 150, dtype=np.uint8)
    cv2.line(image, (50, 25), (50, 80), (0, 0, 0), 2)
    items = [
        {"text": "long fragment", "x": 22, "y": 43, "w": 30, "h": 18},
        {"text": "overlap", "x": 48, "y": 43, "w": 20, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(items, monkeypatch, image=image)

    assert len(results) == 1
    assert translated_sources == ["long fragment\noverlap"]


@pytest.mark.parametrize(
    "items",
    [
        [
            {"text": "左邊的話", "x": 18, "y": 24, "w": 45, "h": 18},
            {"text": "右邊的話", "x": 220, "y": 25, "w": 45, "h": 18},
        ],
        [
            {"text": "第三句", "x": 250, "y": 24, "w": 45, "h": 18},
            {"text": "第一句", "x": 18, "y": 24, "w": 40, "h": 18},
            {"text": "第二句", "x": 64, "y": 25, "w": 45, "h": 18},
        ],
    ],
)
def test_region_scan_keeps_far_apart_horizontal_dialogues_separate(monkeypatch, items):
    results, translated_sources = _run_mock_region_scan(items, monkeypatch)

    assert len(results) == len(items)
    assert len(translated_sources) == len(items)
    assert translated_sources == [item["text"] for item in items]
    assert [result[1:] for result in results] == [
        (item["x"], item["y"], item["w"], item["h"]) for item in items
    ]


def test_region_relief_keeps_previous_horizontal_collapse(monkeypatch):
    items = [
        {"text": "first", "x": 18, "y": 24, "w": 45, "h": 18},
        {"text": "second", "x": 220, "y": 25, "w": 45, "h": 18},
    ]

    results, translated_sources = _run_mock_region_scan(
        items, monkeypatch, render_mode=REGION_RENDER_RELIEF
    )

    assert len(results) == 1
    assert len(translated_sources) == 1


def test_complete_mock_region_scan_keeps_merged_bbox_integer_with_negative_offset(monkeypatch):
    offset = (-120, -230)
    image = _balloon()
    items = _items(offset=offset)[:2]

    results, translated_sources = _run_mock_region_scan(
        items, monkeypatch, image=image, offset=offset
    )

    assert len(results) == 1
    assert len(translated_sources) == 1
    bbox = results[0][1:]
    assert bbox == (-96, -205, 46, 55)
    assert all(type(value) is int for value in bbox)
