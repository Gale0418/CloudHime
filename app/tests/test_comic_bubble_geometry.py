import json
from pathlib import Path

import cv2
import numpy as np
import pytest

import comic_bubble_geometry as geometry_module
from comic_bubble_geometry import group_items_by_closed_bubble


def _bubble_page():
    image = np.full((500, 500, 3), 150, dtype=np.uint8)
    for center, axes in [
        ((420, 130), (48, 100)),
        ((195, 175), (65, 145)),
        ((50, 380), (46, 108)),
        ((425, 385), (53, 105)),
    ]:
        cv2.ellipse(image, center, axes, 0, 0, 360, (0, 0, 0), 2)
        cv2.ellipse(image, center, (axes[0] - 2, axes[1] - 2), 0, 0, 360, (255, 255, 255), -1)
    return image


def _recorded_ocr_items():
    # OCR boxes recorded from the private 2026-10-30 manga page. The source
    # image is not redistributed; geometry tests draw only the four outlines.
    return [
        {"text": "宝 物 庫 は こ の 先 の", "x": 437, "y": 57, "w": 17, "h": 146},
        {"text": "建 造 物 に 必 ず あ る", "x": 411, "y": 56, "w": 18, "h": 148},
        {"text": "さ あ 真 実 を 言 わ な け れ ば い / 一", "x": 208, "y": 63, "w": 19, "h": 234},
        {"text": "仲 間 と 同 じ 道 を 辿 る ぞ 。", "x": 183, "y": 63, "w": 19, "h": 192},
        {"text": "早 く し ろ 。", "x": 158, "y": 63, "w": 18, "h": 81},
        {"text": "2", "x": 76, "y": 116, "w": 21, "h": 12},
        {"text": "ほ : ・ 本 当 ナ ン ダ :", "x": 65, "y": 296, "w": 18, "h": 144},
        {"text": "建 物 の 中 に は", "x": 39, "y": 294, "w": 18, "h": 110},
        {"text": "宝 の 山 が あ っ て : ・", "x": 13, "y": 295, "w": 19, "h": 146},
        {"text": "あ の 悪 魔 が", "x": 443, "y": 303, "w": 18, "h": 90},
        {"text": "嘘 を 言 っ て い る と は", "x": 418, "y": 302, "w": 17, "h": 165},
        {"text": "思 え ね え か ら な", "x": 392, "y": 303, "w": 17, "h": 128},
    ]


def _outlined_bubble(*, broken=False, divider=False):
    image = np.full((180, 180, 3), 150, dtype=np.uint8)
    cv2.ellipse(image, (90, 90), (75, 75), 0, 0, 360, (0, 0, 0), 2)
    cv2.ellipse(image, (90, 90), (73, 73), 0, 0, 360, (255, 255, 255), -1)
    if broken:
        cv2.line(image, (15, 82), (45, 82), (150, 150, 150), 8)
    if divider:
        cv2.line(image, (90, 25), (90, 155), (0, 0, 0), 2)
    return image


def test_recorded_eleven_text_segments_group_into_four_closed_bubbles_and_keep_noise():
    groups = group_items_by_closed_bubble(_bubble_page(), _recorded_ocr_items())

    assert groups == [(0, 1), (2, 3, 4), (5,), (6, 7, 8), (9, 10, 11)]
    assert sum(len(group) for group in groups) == 12


def test_rejects_adjacent_bubbles_and_does_not_merge_across_a_divider():
    image = np.full((180, 180, 3), 150, dtype=np.uint8)
    cv2.ellipse(image, (58, 90), (48, 70), 0, 0, 360, (0, 0, 0), 2)
    cv2.ellipse(image, (56, 90), (46, 68), 0, 0, 360, (255, 255, 255), -1)
    cv2.ellipse(image, (122, 90), (48, 70), 0, 0, 360, (0, 0, 0), 2)
    cv2.ellipse(image, (124, 90), (46, 68), 0, 0, 360, (255, 255, 255), -1)
    items = [
        {"text": "left", "x": 35, "y": 60, "w": 12, "h": 60},
        {"text": "right", "x": 135, "y": 60, "w": 12, "h": 60},
    ]
    assert group_items_by_closed_bubble(image, items) == [(0,), (1,)]

    divided = _outlined_bubble(divider=True)
    columns = [
        {"text": "left", "x": 55, "y": 60, "w": 15, "h": 60},
        {"text": "right", "x": 82, "y": 60, "w": 15, "h": 60},
    ]
    assert group_items_by_closed_bubble(divided, columns) == [(0,), (1,)]

    horizontal = _outlined_bubble()
    cv2.line(horizontal, (25, 75), (155, 75), (0, 0, 0), 2)
    assert group_items_by_closed_bubble(horizontal, columns) == [(0,), (1,)]


@pytest.mark.parametrize(
    "bridge",
    [
        (225, 238, 274, 262),  # reported 49 x 25 antialias bridge
        (225, 230, 274, 270),  # taller bridge
        (220, 238, 279, 262),  # wider bridge
    ],
)
def test_refuses_to_join_two_bubbles_connected_by_a_white_bridge(bridge):
    image = np.full((500, 500, 3), 150, dtype=np.uint8)
    for center_x in (200, 300):
        cv2.ellipse(image, (center_x, 250), (75, 130), 0, 0, 360, (0, 0, 0), 2)
        cv2.ellipse(image, (center_x, 250), (73, 128), 0, 0, 360, (255, 255, 255), -1)
    cv2.rectangle(image, bridge[:2], bridge[2:], (255, 255, 255), -1)
    items = [
        {"text": "left bubble", "x": 232, "y": 220, "w": 12, "h": 55},
        {"text": "right bubble", "x": 256, "y": 220, "w": 12, "h": 55},
    ]

    assert group_items_by_closed_bubble(image, items) == [(0,), (1,)]


def test_single_closed_bubble_still_groups_neighboring_columns():
    image = np.full((180, 180, 3), 150, dtype=np.uint8)
    cv2.ellipse(image, (90, 90), (52, 72), 0, 0, 360, (0, 0, 0), 2)
    cv2.ellipse(image, (90, 90), (50, 70), 0, 0, 360, (255, 255, 255), -1)
    items = [
        {"text": "first column", "x": 55, "y": 60, "w": 15, "h": 60},
        {"text": "second column", "x": 82, "y": 60, "w": 15, "h": 60},
    ]

    assert group_items_by_closed_bubble(image, items) == [(0, 1)]


def test_cumulative_ocr_box_pixel_budget_fails_closed_before_labeling(monkeypatch):
    image = np.full((180, 180, 3), 150, dtype=np.uint8)
    items = [
        {"text": "large one", "x": 10, "y": 10, "w": 80, "h": 80},
        {"text": "large two", "x": 90, "y": 90, "w": 80, "h": 80},
    ]
    monkeypatch.setattr(geometry_module, "MAX_CUMULATIVE_BOX_PIXELS", 12_000)
    monkeypatch.setattr(
        geometry_module.cv2,
        "connectedComponentsWithStats",
        lambda *_args, **_kwargs: pytest.fail("over-budget boxes must exit before labeling"),
    )

    assert group_items_by_closed_bubble(image, items) == [(0,), (1,)]


def test_component_count_budget_fails_closed_before_box_label_scans(monkeypatch):
    image = np.full((40, 40, 3), 150, dtype=np.uint8)
    items = [
        {"text": "first", "x": 5, "y": 5, "w": 10, "h": 10},
        {"text": "second", "x": 20, "y": 5, "w": 10, "h": 10},
    ]
    monkeypatch.setattr(geometry_module, "MAX_COMPONENTS", 2)
    monkeypatch.setattr(
        geometry_module.cv2,
        "connectedComponentsWithStats",
        lambda *_args, **_kwargs: (
            4,
            np.zeros((40, 40), dtype=np.int32),
            np.zeros((4, 5), dtype=np.int32),
            np.zeros((4, 2), dtype=np.float64),
        ),
    )
    monkeypatch.setattr(
        geometry_module.np,
        "unique",
        lambda *_args, **_kwargs: pytest.fail("too many components must exit before np.unique"),
    )

    assert group_items_by_closed_bubble(image, items) == [(0,), (1,)]


def test_refuses_to_join_two_bubbles_connected_by_a_white_bridge_with_three_columns():
    image = np.full((500, 500, 3), 150, dtype=np.uint8)
    for center_x in (200, 300):
        cv2.ellipse(image, (center_x, 250), (75, 130), 0, 0, 360, (0, 0, 0), 2)
        cv2.ellipse(image, (center_x, 250), (73, 128), 0, 0, 360, (255, 255, 255), -1)
    cv2.rectangle(image, (225, 238), (274, 262), (255, 255, 255), -1)
    items = [
        {"text": "first left column", "x": 210, "y": 220, "w": 12, "h": 55},
        {"text": "second left column", "x": 232, "y": 220, "w": 12, "h": 55},
        {"text": "right bubble", "x": 256, "y": 220, "w": 12, "h": 55},
    ]

    groups = group_items_by_closed_bubble(image, items)

    # OCR boxes that straddle the bridge stay ungrouped; the left/right split
    # is uncertain, so preserving singleton groups is the safe result.
    assert all(not (2 in group and ({0, 1} & set(group))) for group in groups)


def test_does_not_merge_distinct_bubbles_in_one_three_column_white_bridge_component():
    image = np.full((500, 500, 3), 150, dtype=np.uint8)
    for center_x in (200, 300):
        cv2.ellipse(image, (center_x, 250), (75, 130), 0, 0, 360, (255, 255, 255), -1)
    for center_x in (200, 300):
        cv2.ellipse(image, (center_x, 250), (75, 130), 0, 0, 360, (0, 0, 0), 2)
    # The narrow white bridge makes both clearly separate balloon interiors
    # one connected component, while leaving most of each outline visible.
    cv2.rectangle(image, (200, 238), (300, 262), (255, 255, 255), -1)
    items = [
        {"text": "left column one", "x": 210, "y": 220, "w": 12, "h": 55},
        {"text": "left column two", "x": 232, "y": 220, "w": 12, "h": 55},
        {"text": "right balloon", "x": 256, "y": 220, "w": 12, "h": 55},
    ]

    groups = group_items_by_closed_bubble(image, items)

    # The first two columns may remain separate singletons, but neither may
    # be merged with the text in the distinct right-hand balloon.
    assert all(not (2 in group and ({0, 1} & set(group))) for group in groups)


def test_rejects_broken_unoutlined_and_noisy_regions():
    items = [
        {"text": "one", "x": 52, "y": 58, "w": 15, "h": 55},
        {"text": "two", "x": 110, "y": 58, "w": 15, "h": 55},
    ]
    assert group_items_by_closed_bubble(_outlined_bubble(broken=True), items) == [(0,), (1,)]

    unoutlined = np.full((180, 180, 3), 150, dtype=np.uint8)
    cv2.ellipse(unoutlined, (90, 90), (73, 73), 0, 0, 360, (255, 255, 255), -1)
    assert group_items_by_closed_bubble(unoutlined, items) == [(0,), (1,)]

    framed_panel = np.full((180, 180, 3), 150, dtype=np.uint8)
    cv2.rectangle(framed_panel, (15, 15), (165, 165), (0, 0, 0), 2)
    cv2.rectangle(framed_panel, (17, 17), (163, 163), (255, 255, 255), -1)
    assert group_items_by_closed_bubble(framed_panel, items) == [(0,), (1,)]

    noisy = np.full((180, 180, 3), 255, dtype=np.uint8)
    assert group_items_by_closed_bubble(noisy, items) == [(0,), (1,)]


def test_offsets_are_respected_without_mutating_items_and_bad_or_large_inputs_fail_closed():
    image = np.full((240, 240, 3), 150, dtype=np.uint8)
    image[30:210, 30:210] = _outlined_bubble()
    items = [
        {"text": "first", "x": 180, "y": 90, "w": 15, "h": 60},
        {"text": "second", "x": 208, "y": 90, "w": 15, "h": 60},
    ]
    before = [dict(item) for item in items]
    assert group_items_by_closed_bubble(image, items, offset_x=100) == [(0, 1)]
    assert items == before
    assert group_items_by_closed_bubble(np.zeros((3000, 3000), np.uint8), items) == [(0,), (1,)]
    assert group_items_by_closed_bubble(image, items * 65) == [(i,) for i in range(130)]
    assert group_items_by_closed_bubble(image, [{"text": "bad"}, items[0]]) == [(0,), (1,)]

    yielded = []

    def unbounded_items():
        index = 0
        while True:
            yielded.append(index)
            yield {"text": "item", "x": 0, "y": 0, "w": 1, "h": 1}
            index += 1

    assert group_items_by_closed_bubble(image, unbounded_items()) == []
    assert yielded == []


def test_real_four_bubble_page_uses_only_labels_with_closed_local_evidence():
    root = Path(__file__).resolve().parents[2]
    image_path = root / "example" / "2026-10-30 00 13 08.png"
    ocr_path = root / "output" / "openai-ocr-assist-validation-20261030" / "four_bubble_direct_windows_ocr.json"
    if not image_path.is_file() or not ocr_path.is_file():
        pytest.skip("local real-page validation fixture is not present")
    image = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    payload = json.loads(ocr_path.read_text(encoding="utf-8"))
    items = [
        {
            "text": line["text"],
            "x": line["bbox_xywh"][0],
            "y": line["bbox_xywh"][1],
            "w": line["bbox_xywh"][2],
            "h": line["bbox_xywh"][3],
        }
        for line in payload["lines"]
    ]

    # The original crop clips some speech contours. Those groups stay split;
    # only the two clusters with an internal closed-frame proof are joined.
    assert group_items_by_closed_bubble(image, items) == [
        (0, 1), (2,), (3,), (4,), (5,), (6, 7, 8), (9, 10, 11)
    ]
