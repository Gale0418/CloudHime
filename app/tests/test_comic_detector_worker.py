from types import SimpleNamespace

import numpy as np
import pytest

from cloudhime_workers import OCRWorker


class FakeDetector:
    def __init__(self, regions):
        self.regions = regions
        self.calls = 0

    def detect_regions(self, image):
        self.calls += 1
        assert image.shape[2] == 3
        return list(self.regions)


def _region(box, kind="bubble_text", bubble_box=None):
    return SimpleNamespace(kind=kind, box=box, bubble_box=bubble_box or box)


def _worker(detector, *, recognized_text="修正後的句子"):
    worker = OCRWorker.__new__(OCRWorker)
    worker.scan_mode = "fullscreen"
    worker.region_render_mode = "bubble"
    worker._comic_region_detector = detector
    worker._abort_stale_scan = lambda _stage: False
    worker._recognize_with_backends = lambda crop: recognized_text
    worker.extract_raw_items = lambda result, _scale, x, y: [
        {"text": result, "x": x + 1, "y": y + 1, "w": 6, "h": 6}
    ] if result else []
    worker.score_ocr_items = lambda items: (1, list(items)) if items else (0, [])
    return worker


def test_experimental_detector_is_not_loaded_automatically():
    worker = _worker(None)
    original = [{"text": "原文", "x": 12, "y": 12, "w": 20, "h": 20}]
    worker._recognize_with_backends = lambda _crop: pytest.fail("experimental path must stay disabled")

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((80, 80, 3), dtype=np.uint8), 0, 0, original
    ) == original


def test_repairs_four_of_eleven_paired_bubbles_and_maps_capture_offset():
    regions = []
    original = []
    for index in range(11):
        x = 10 + index * 24
        regions.append(_region((x, 10, x + 10, 20)))
        if index in {0, 3, 7, 10}:
            original.append({"text": "修正前的句子", "x": x + 2 + 100, "y": 12 + 200, "w": 6, "h": 6})
    detector = FakeDetector(regions)
    worker = _worker(detector)

    repaired = worker.repair_items_with_paired_bubble_ocr(
        np.zeros((60, 300, 3), dtype=np.uint8), 100, 200, original
    )

    assert len(repaired) == 4
    assert [item["text"] for item in repaired] == ["修正後的句子"] * 4
    assert [(item["x"], item["y"]) for item in repaired] == [
        (111, 211), (183, 211), (279, 211), (351, 211)
    ]
    assert detector.calls == 1


def test_overlapping_neighbor_proposal_and_free_text_are_not_used():
    detector = FakeDetector([
        _region((10, 10, 30, 30)),
        _region((25, 10, 45, 30)),
        SimpleNamespace(kind="bubble_text", box=(48, 10, 58, 30), bubble_box=None),
        _region((60, 10, 90, 30), kind="free_text", bubble_box=None),
    ])
    worker = _worker(detector)
    worker._recognize_with_backends = lambda _crop: (_ for _ in ()).throw(
        AssertionError("ambiguous/free text must not invoke OCR")
    )
    original = [{"text": "保留", "x": 12, "y": 12, "w": 8, "h": 8}]

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((100, 100, 3), dtype=np.uint8), 0, 0, original
    ) == original


def test_three_vertical_japanese_crop_lines_can_replace_one_paired_bubble_group():
    detector = FakeDetector([_region((10, 10, 50, 50))])
    worker = _worker(detector)
    original = [
        {"text": "三", "x": 12, "y": 12, "w": 8, "h": 30},
        {"text": "欄成", "x": 24, "y": 12, "w": 8, "h": 30},
        {"text": "段", "x": 36, "y": 12, "w": 8, "h": 30},
    ]
    worker.extract_raw_items = lambda _result, _scale, x, y: [
        {"text": f"欄{index}", "x": x + 2 + index * 10, "y": y + 2, "w": 6, "h": 30}
        for index in range(3)
    ]
    worker.score_ocr_items = lambda _items: (10, [{"text": "三欄成段", "x": 12, "y": 12, "w": 30, "h": 30}])

    repaired = worker.repair_items_with_paired_bubble_ocr(
        np.zeros((80, 80, 3), dtype=np.uint8), 0, 0, original
    )

    assert [item["text"] for item in repaired] == ["三欄成段"]
    assert (repaired[0]["x"], repaired[0]["y"], repaired[0]["w"], repaired[0]["h"]) == (12, 12, 30, 30)


def test_multiple_scored_crop_paragraphs_fall_back_to_original_group():
    detector = FakeDetector([_region((10, 10, 50, 50))])
    worker = _worker(detector)
    original = [
        {"text": "舊一", "x": 12, "y": 12, "w": 10, "h": 10},
        {"text": "舊二", "x": 24, "y": 12, "w": 10, "h": 10},
    ]
    worker.extract_raw_items = lambda _result, _scale, x, y: [
        {"text": "新一", "x": x + 2, "y": y + 2, "w": 10, "h": 10},
        {"text": "新二", "x": x + 14, "y": y + 2, "w": 10, "h": 10},
    ]
    worker.score_ocr_items = lambda items: (10, list(items))

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((80, 80, 3), dtype=np.uint8), 0, 0, original
    ) == original


@pytest.mark.parametrize(
    ("baseline_text", "crop_text"),
    [
        ("這是一句完整台詞", "0"),
        ("我想回家", "你要去哪裡"),
        ("おはようございます", "おはよう"),
    ],
    ids=["numeric-noise", "unrelated-dialogue", "truncated-prefix"],
)
def test_unsupported_or_meaningless_crop_text_preserves_baseline(baseline_text, crop_text):
    detector = FakeDetector([_region((10, 10, 50, 50))])
    worker = _worker(detector, recognized_text=crop_text)
    original = [{"text": baseline_text, "x": 12, "y": 12, "w": 20, "h": 20}]

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((80, 80, 3), dtype=np.uint8), 0, 0, original
    ) == original


@pytest.mark.parametrize(
    ("candidate_confidence", "expected_text"),
    [(0.10, "ABCDE"), (0.99, "ABCDF")],
    ids=["lower-confidence-falls-back", "nondecreasing-confidence-can-pass"],
)
def test_lower_crop_confidence_never_overwrites_supported_baseline(
    candidate_confidence, expected_text
):
    detector = FakeDetector([_region((10, 10, 50, 50))])
    worker = _worker(detector, recognized_text="ABCDF")
    original = [{
        "text": "ABCDE", "x": 12, "y": 12, "w": 20, "h": 20,
        "confidence": 0.99,
    }]
    worker.score_ocr_items = lambda raw: (1, [{
        **raw[0], "confidence": candidate_confidence,
    }])

    repaired = worker.repair_items_with_paired_bubble_ocr(
        np.zeros((80, 80, 3), dtype=np.uint8), 0, 0, original
    )

    assert repaired[0]["text"] == expected_text


def test_empty_existing_ocr_does_not_promote_detector_text():
    detector = FakeDetector([_region((10, 10, 30, 30))])
    worker = _worker(detector)
    worker._recognize_with_backends = lambda _crop: (_ for _ in ()).throw(
        AssertionError("empty page OCR must remain conservative")
    )

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((50, 50, 3), dtype=np.uint8), 0, 0, []
    ) == []
    assert detector.calls == 0


def test_missing_model_empty_detection_and_empty_crop_ocr_preserve_original():
    original = [{"text": "原始段", "x": 12, "y": 12, "w": 6, "h": 6}]
    missing_model_detector = FakeDetector([])
    worker = _worker(missing_model_detector)

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((50, 50, 3), dtype=np.uint8), 0, 0, original
    ) == original

    worker._comic_region_detector = FakeDetector([_region((10, 10, 30, 30))])
    worker._recognize_with_backends = lambda _crop: None
    worker.extract_raw_items = lambda *_args: []
    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((50, 50, 3), dtype=np.uint8), 0, 0, original
    ) == original


def test_unavailable_model_skips_detector_input_conversion():
    original = [{"text": "原始段", "x": 12, "y": 12, "w": 6, "h": 6}]

    class UnavailableDetector(FakeDetector):
        available = False

    detector = UnavailableDetector([])
    worker = _worker(detector)

    assert worker.repair_items_with_paired_bubble_ocr(
        np.zeros((50, 50, 3), dtype=np.uint8), 0, 0, original
    ) == original
    assert detector.calls == 0


def test_cancelled_and_repeated_calls_reuse_detector_and_keep_original():
    original = [{"text": "修正前的句子", "x": 12, "y": 12, "w": 6, "h": 6}]
    detector = FakeDetector([_region((10, 10, 30, 30))])
    worker = _worker(detector)
    states = iter((True,))
    worker._abort_stale_scan = lambda _stage: next(states)
    image = np.zeros((50, 50, 3), dtype=np.uint8)

    assert worker.repair_items_with_paired_bubble_ocr(image, 0, 0, original) == original
    assert detector.calls == 0
    worker._abort_stale_scan = lambda _stage: False
    assert worker.repair_items_with_paired_bubble_ocr(image, 0, 0, original) != original
    assert worker.repair_items_with_paired_bubble_ocr(image, 0, 0, original) != original
    assert detector.calls == 2
