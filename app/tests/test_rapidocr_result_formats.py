from types import SimpleNamespace
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from ocr_backends import EasyOCRBackend, OCRBox, RapidOCRBackend


def _backend_returning(result):
    backend = RapidOCRBackend.__new__(RapidOCRBackend)
    backend._recognize_lock = threading.Lock()
    backend._get_ocr = lambda: (lambda _image: result)
    return backend


def test_current_rapidocr_output_converts_numpy_boxes_text_and_confidence():
    result = SimpleNamespace(
        boxes=np.array([[[10, 20], [30, 20], [30, 60], [10, 60]]], dtype=np.float32),
        txts=(" 呼 ",), scores=(0.9,),
    )
    parsed = _backend_returning(result).recognize(np.zeros((80, 80, 3), np.uint8))
    assert not parsed.error
    assert len(parsed.lines) == 1
    assert parsed.lines[0].text == "呼"
    assert parsed.lines[0].box == OCRBox(10, 20, 20, 40)
    assert parsed.lines[0].confidence == 0.9


def test_current_rapidocr_empty_and_incomplete_outputs_are_distinguished():
    image = np.zeros((20, 20, 3), np.uint8)
    empty = _backend_returning(SimpleNamespace(boxes=None, txts=None, scores=None)).recognize(image)
    incomplete = _backend_returning(SimpleNamespace(boxes=None, txts=("呼",), scores=None)).recognize(image)
    scores_only = _backend_returning(SimpleNamespace(boxes=None, txts=None, scores=(0.8,))).recognize(image)
    assert empty.is_empty and not empty.error
    assert incomplete.is_empty and incomplete.error == "rapidocr_incomplete_result"
    assert scores_only.is_empty and scores_only.error == "rapidocr_incomplete_result"


def test_current_rapidocr_output_can_omit_confidence():
    boxes = np.array([[[1, 2], [5, 2], [5, 10], [1, 10]]], dtype=np.float32)
    result = SimpleNamespace(boxes=boxes, txts=("字",), scores=None)
    parsed = _backend_returning(result).recognize(np.zeros((20, 20, 3), np.uint8))
    assert parsed.lines[0].text == "字"
    assert parsed.lines[0].confidence is None


def test_fractional_polygon_box_encloses_all_four_edges():
    boxes = np.array([[[1.4, 2.1], [5.2, 2.1], [5.2, 10.7], [1.4, 10.7]]])
    result = SimpleNamespace(boxes=boxes, txts=("字",), scores=(0.9,))
    parsed = _backend_returning(result).recognize(np.zeros((20, 20, 3), np.uint8))
    assert parsed.lines[0].box == OCRBox(1, 2, 5, 9)


def test_easyocr_fractional_polygon_also_preserves_edges():
    box = [[1.4, 2.1], [5.2, 2.1], [5.2, 10.7], [1.4, 10.7]]
    backend = EasyOCRBackend.__new__(EasyOCRBackend)
    backend._get_reader = lambda: SimpleNamespace(readtext=lambda *_a, **_kw: [(box, "字", 0.9)])
    parsed = backend.recognize(np.zeros((20, 20, 3), np.uint8))
    assert parsed.lines[0].box == OCRBox(1, 2, 5, 9)


def test_current_rapidocr_rejects_mismatched_array_lengths():
    result = SimpleNamespace(boxes=np.zeros((1, 4, 2)), txts=("一", "二"), scores=(0.8, 0.9))
    parsed = _backend_returning(result).recognize(np.zeros((20, 20, 3), np.uint8))
    assert parsed.is_empty and parsed.error == "rapidocr_incomplete_result"
    result = SimpleNamespace(boxes=np.zeros((1, 4, 2)), txts=("一",), scores=())
    parsed = _backend_returning(result).recognize(np.zeros((20, 20, 3), np.uint8))
    assert parsed.is_empty and parsed.error == "rapidocr_incomplete_result"


def test_current_rapidocr_skips_malformed_box_without_losing_other_lines():
    valid = [[2, 3], [5, 3], [5, 9], [2, 9]]
    result = SimpleNamespace(boxes=[[], valid], txts=("壞", "好"), scores=(0.2, 0.9))
    parsed = _backend_returning(result).recognize(np.zeros((20, 20, 3), np.uint8))
    assert [line.text for line in parsed.lines] == ["好"]


def test_rapidocr_engine_failure_returns_error():
    backend = RapidOCRBackend.__new__(RapidOCRBackend)
    backend._recognize_lock = threading.Lock()

    def broken(_image):
        raise RuntimeError("recognition failed")

    backend._get_ocr = lambda: broken
    parsed = backend.recognize(np.zeros((20, 20, 3), np.uint8))
    assert parsed.is_empty and parsed.error == "recognition failed"


def test_legacy_rapidocr_tuple_output_still_converts():
    points = [[3, 5], [13, 5], [13, 25], [3, 25]]
    legacy_result = ([[points, "對白", 0.75]], [0.1, 0.2])
    parsed = _backend_returning(legacy_result).recognize(np.zeros((30, 30, 3), np.uint8))
    assert not parsed.error
    assert parsed.lines[0].text == "對白"
    assert parsed.lines[0].box == OCRBox(3, 5, 10, 20)
    assert parsed.lines[0].confidence == 0.75


def test_shared_rapidocr_engine_initializes_once_and_serializes_calls():
    state = {"initializations": 0, "active": 0, "max_active": 0}

    class Engine:
        def __init__(self):
            state["initializations"] += 1
            time.sleep(0.03)

        def __call__(self, _image):
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
            time.sleep(0.03)
            state["active"] -= 1
            return ([], [])

    backend = RapidOCRBackend.__new__(RapidOCRBackend)
    backend._recognize_lock = threading.Lock()
    backend._available = True
    backend._ocr = None
    backend._init_error = None
    backend._RapidOCR = Engine
    image = np.zeros((20, 20, 3), np.uint8)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(backend.recognize, (image, image)))
    assert all(result.is_empty and not result.error for result in results)
    assert state["initializations"] == 1
    assert state["max_active"] == 1
