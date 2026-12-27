from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import cloudhime_workers as workers_module
from cloudhime_workers import OCRWorker


@pytest.fixture
def wide_page_call():
    image = np.zeros((913, 1153, 3), dtype=np.uint8)
    page_region = (0, 0, 546, 913)
    original = [
        {"text": "既有標題", "x": 210, "y": 40, "w": 120, "h": 32},
        {"text": "既有對白", "x": 235, "y": 650, "w": 180, "h": 42},
    ]
    ocr = Mock(return_value=(180, [{"text": "補讀候選", "x": 540, "y": 300, "w": 90, "h": 35}]))
    worker = SimpleNamespace(
        _is_sparse_wide_page_crop=OCRWorker._is_sparse_wide_page_crop,
        run_ocr_with_best_threshold=ocr,
    )
    return worker, image, page_region, original, ocr


def test_wide_page_supplement_merges_candidates_without_committing_threshold(
    monkeypatch, wide_page_call
):
    worker, image, page_region, original, ocr = wide_page_call
    supplement = {"text": "補讀對白", "x": 640, "y": 300, "w": 90, "h": 35}
    collect = Mock(return_value=[supplement])
    monkeypatch.setattr(workers_module, "collect_supplement_candidates", collect)

    threshold, result = OCRWorker._supplement_wide_page_ocr(
        worker, image, 17, 23, page_region, 100, original
    )

    assert threshold == 100
    assert result == original + [supplement]
    ocr.assert_called_once_with(
        image,
        17,
        23,
        [(519, 0, 634, 913)],
        candidate_thresholds=[100],
        orientation_candidates=[0],
        silent=True,
        commit_threshold=False,
    )
    collect.assert_called_once_with(
        image, page_region, original, 17, 23, ocr.return_value[1]
    )


@pytest.mark.parametrize(
    ("shape", "page_region", "item_count"),
    [
        ((913, 1153, 3), (0, 0, 546, 913), 1),
        ((913, 1153, 3), (0, 0, 546, 913), 4),
        ((913, 800, 3), (0, 0, 400, 913), 2),
    ],
)
def test_supplement_skips_noneligible_item_counts_and_nonwide_crops(
    wide_page_call, shape, page_region, item_count
):
    worker, _image, _page_region, _original, ocr = wide_page_call
    image = np.zeros(shape, dtype=np.uint8)
    original = [{"text": str(index)} for index in range(item_count)]

    threshold, result = OCRWorker._supplement_wide_page_ocr(
        worker, image, 0, 0, page_region, 125, original
    )

    assert threshold == 125
    assert result is original
    ocr.assert_not_called()


def test_supplement_ocr_failure_falls_back_to_original_results(wide_page_call):
    worker, image, page_region, original, ocr = wide_page_call
    ocr.side_effect = RuntimeError("mock OCR failure")

    threshold, result = OCRWorker._supplement_wide_page_ocr(
        worker, image, 0, 0, page_region, 110, original
    )

    assert threshold == 110
    assert result is original
    ocr.assert_called_once()


@pytest.fixture
def closed_dialogue_worker():
    return SimpleNamespace(
        ocr_backends=[SimpleNamespace(name="windows")],
        has_cjk_manga_text=OCRWorker.has_cjk_manga_text,
        rect_overlap_ratio=lambda first, second: OCRWorker.rect_overlap_ratio(None, first, second),
        _abort_stale_scan=Mock(return_value=False),
        _read_closed_manga_balloon=Mock(),
    )


def test_closed_dialogue_recovers_uncovered_balloon_without_rereading_existing(
    monkeypatch, closed_dialogue_worker,
):
    image = np.zeros((800, 700, 3), dtype=np.uint8)
    crop = np.zeros((140, 65), dtype=np.uint8)
    existing, missing = (110, 100, 65, 140), (260, 400, 65, 140)
    monkeypatch.setattr(workers_module, "find_tall_balloon_crops", lambda _: [(existing, crop), (missing, crop)])
    before = [{"text": "既有對白保留", "x": 126, "y": 140, "w": 25, "h": 80}]
    extra = {"text": "拜託救救我", "x": 276, "y": 440, "w": 25, "h": 80}
    closed_dialogue_worker._read_closed_manga_balloon.return_value = extra
    result = OCRWorker._recover_closed_manga_dialogue(closed_dialogue_worker, image, 10, 20, before)
    assert result == before + [extra]
    assert closed_dialogue_worker._read_closed_manga_balloon.call_count == 1
    assert closed_dialogue_worker._read_closed_manga_balloon.call_args.args[2:] == (missing, 10, 20)


@pytest.mark.parametrize("second_read_valid", [True, False])
def test_cross_balloon_ocr_requires_both_local_reads_before_replacing(
    monkeypatch, closed_dialogue_worker, second_read_valid,
):
    image = np.zeros((800, 700, 3), dtype=np.uint8)
    crop = np.zeros((140, 70), dtype=np.uint8)
    right, left = (245, 100, 70, 140), (145, 100, 70, 140)
    monkeypatch.setattr(workers_module, "find_tall_balloon_crops", lambda _: [(right, crop), (left, crop)])
    before = [
        {"text": "原句完整", "x": 253, "y": 105, "w": 35, "h": 45},
        {"text": "左邊完整對白右側", "x": 160, "y": 150, "w": 130, "h": 40},
    ]
    repaired_right = {"text": "右側原句完整", "x": 254, "y": 113, "w": 38, "h": 80}
    repaired_left = {"text": "左邊完整對白", "x": 154, "y": 113, "w": 35, "h": 80}
    closed_dialogue_worker._read_closed_manga_balloon.side_effect = [
        repaired_right, repaired_left if second_read_valid else None
    ]
    result = OCRWorker._recover_closed_manga_dialogue(closed_dialogue_worker, image, 0, 0, before)
    assert result == ([repaired_right, repaired_left] if second_read_valid else before)
