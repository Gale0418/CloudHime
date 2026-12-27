from types import SimpleNamespace

import numpy as np

from exact_image_cache import ExactImageCache
from cloudhime_workers import OCRWorker
from ocr_quality import deduplicate_cross_region_ocr_items


def test_deduplicate_cross_region_ocr_items_removes_only_exact_cross_region_duplicates():
    first = {"text": "HELLO", "x": 10, "y": 20, "w": 40, "h": 12}
    same_text_different_box = {**first, "x": 11}
    different_text_same_box = {**first, "text": "WORLD"}
    separate_box = {**first, "x": 100}
    exact_duplicate = dict(first)

    result = deduplicate_cross_region_ocr_items(
        [
            (0, [first, same_text_different_box]),
            (1, [exact_duplicate, different_text_same_box, separate_box]),
        ]
    )

    assert result == [
        first,
        same_text_different_box,
        different_text_same_box,
        separate_box,
    ]
    assert result[0] is first


def test_deduplicate_cross_region_ocr_items_keeps_same_region_repeats():
    first = {"text": "HELLO", "x": 10, "y": 20, "w": 40, "h": 12}
    same_region_repeat = dict(first)
    other_region_duplicate = dict(first)

    result = deduplicate_cross_region_ocr_items(
        [(0, [first, same_region_repeat]), (0, [dict(first)]), (1, [other_region_duplicate])]
    )

    assert result == [first, same_region_repeat, dict(first)]
    assert result[0] is first
    assert result[1] is same_region_repeat


def test_deduplicate_cross_region_ocr_items_preserves_malformed_items():
    non_mapping = None
    missing_geometry = {"text": "HELLO"}
    non_scalar_geometry = {
        "text": "HELLO",
        "x": [10],
        "y": 20,
        "w": 40,
        "h": 12,
    }
    invalid_size = {"text": "HELLO", "x": 10, "y": 20, "w": 0, "h": 12}

    result = deduplicate_cross_region_ocr_items(
        [
            (0, [non_mapping, missing_geometry, non_scalar_geometry, invalid_size]),
            (1, [None, dict(missing_geometry), dict(non_scalar_geometry), dict(invalid_size)]),
        ]
    )

    assert result == [
        non_mapping,
        missing_geometry,
        non_scalar_geometry,
        invalid_size,
        None,
        dict(missing_geometry),
        dict(non_scalar_geometry),
        dict(invalid_size),
    ]


def test_deduplicate_cross_region_ocr_items_keeps_items_for_unhashable_region_ids():
    item = {"text": "HELLO", "x": 10, "y": 20, "w": 40, "h": 12}
    same_item = dict(item)

    result = deduplicate_cross_region_ocr_items(
        [([0], [item]), (1, [same_item])]
    )

    assert result == [item, same_item]


def test_deduplicate_cross_region_ocr_items_handles_many_distinct_items():
    items_by_region = []
    expected = []
    for region_index in range(4):
        region_items = [
            {
                "text": f"line-{region_index}-{item_index}",
                "x": item_index * 3,
                "y": region_index * 20,
                "w": 30,
                "h": 12,
            }
            for item_index in range(250)
        ]
        items_by_region.append((region_index, region_items))
        expected.extend(region_items)

    result = deduplicate_cross_region_ocr_items(items_by_region)

    assert result == expected


def test_threshold_region_aggregation_deduplicates_identical_overlap_results():
    worker = OCRWorker.__new__(OCRWorker)
    worker.binary_threshold = 100
    worker.auto_threshold_enabled = False
    worker.google_api_key = ""
    worker.scan_mode = "fullscreen"
    worker.last_auto_threshold_refresh_ms = 0.0
    worker.exact_image_cache = ExactImageCache()
    worker.threshold_suggested = SimpleNamespace(emit=lambda _value: None)
    worker.rotate_crop_for_ocr = lambda crop, _orientation: crop
    worker._recognize_with_backends = lambda _image: object()

    regions = OCRWorker.split_region_into_tiles(
        worker, (0, 0, 100, 180), cols=1, rows=2, overlap=0.10
    )

    def extract_same_global_line(_result, _scale_factor, offset_x, offset_y):
        if offset_y not in {region[1] for region in regions}:
            return []
        local_y = 90 - offset_y
        return [
            {
                "text": "HELLO",
                "x": 10 + offset_x,
                "y": local_y + offset_y,
                "w": 60,
                "h": 18,
            }
        ]

    worker.extract_raw_items = extract_same_global_line
    worker.remap_items_from_orientation = lambda items, *_args: items

    _threshold, items = OCRWorker.run_ocr_with_best_threshold(
        worker,
        np.zeros((180, 100, 3), dtype=np.uint8),
        0,
        0,
        regions,
        candidate_thresholds=[100],
        orientation_candidates=[0],
    )

    assert [item["text"] for item in items] == ["HELLO"]
