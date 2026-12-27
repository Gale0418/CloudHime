from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
from PIL import Image

from comic_region_detector import ComicRegionDetector


class FakeSession:
    def __init__(self, labels, boxes, scores):
        self.outputs = (np.asarray([labels]), np.asarray([boxes], dtype=np.float32), np.asarray([scores], dtype=np.float32))
        self.calls = []

    def run(self, output_names, inputs):
        self.calls.append((output_names, inputs))
        return self.outputs


def test_injected_session_preprocesses_full_page_and_returns_rgb_pixel_regions():
    session = FakeSession(
        [0, 1, 2],
        [[10, 20, 90, 100], [20, 30, 80, 90], [100, 50, 160, 110]],
        [0.9, 0.8, 0.7],
    )
    detector = ComicRegionDetector(session=session)

    regions = detector.detect_regions(Image.new("RGB", (200, 120), "white"))

    assert [(region.kind, region.box) for region in regions] == [
        ("bubble_text", (20.0, 30.0, 80.0, 90.0)),
        ("free_text", (100.0, 50.0, 160.0, 110.0)),
    ]
    assert regions[0].bubble_box == (10.0, 20.0, 90.0, 100.0)
    _, inputs = session.calls[0]
    assert inputs["images"].shape == (1, 3, 640, 640)
    assert inputs["images"].dtype == np.float32
    assert inputs["orig_target_sizes"].tolist() == [[200, 120]]


def test_empty_bubbles_are_not_returned_and_pairing_is_one_to_one():
    session = FakeSession(
        [0, 0, 1, 1],
        [
            [0, 0, 100, 100],  # Stronger outer balloon.
            [1, 1, 101, 101],  # Highly overlapping duplicate of the same class.
            [20, 20, 60, 60],
            [22, 22, 62, 62],  # Similar text, but only one balloon pair is allowed.
        ],
        [0.95, 0.70, 0.90, 0.85],
    )

    regions = ComicRegionDetector(session=session).detect_regions(np.zeros((120, 120, 3), dtype=np.uint8))

    assert len(regions) == 1
    assert regions[0].kind == "bubble_text"
    assert regions[0].box == (20.0, 20.0, 60.0, 60.0)
    assert regions[0].bubble_box == (0.0, 0.0, 100.0, 100.0)


def test_deduplication_keeps_overlapping_different_classes_and_free_text():
    session = FakeSession(
        [0, 1, 2, 2],
        [
            [0, 0, 100, 100],
            [10, 10, 90, 90],
            [120, 10, 180, 50],
            [121, 11, 179, 49],
        ],
        [0.9, 0.8, 0.75, 0.6],
    )

    regions = ComicRegionDetector(session=session).detect_regions(np.zeros((200, 200, 3), dtype=np.uint8))

    assert [region.kind for region in regions] == ["bubble_text", "free_text"]


def test_missing_or_bad_model_fails_closed_without_runtime_import_or_download(tmp_path, monkeypatch):
    def forbidden_import(name, *args, **kwargs):
        if name == "onnxruntime":
            raise AssertionError("runtime should not be imported for a missing model")
        return original_import(name, *args, **kwargs)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", forbidden_import)
    detector = ComicRegionDetector(model_path=tmp_path / "missing.onnx")

    assert detector.detect_regions(Image.new("RGB", (10, 10))) == []
    assert detector.available is False


def test_session_is_lazy_and_configured_for_bounded_cpu_threads(tmp_path, monkeypatch):
    model = tmp_path / "model.onnx"
    model.write_bytes(b"fake model")
    monkeypatch.setattr("comic_region_detector._has_expected_digest", lambda path: True)
    options_seen = []

    class FakeRuntimeSession:
        def __init__(self, path, options, providers):
            options_seen.append((path, options, providers))

    class FakeOptions:
        intra_op_num_threads = None
        inter_op_num_threads = None

    fake_ort = SimpleNamespace(
        SessionOptions=FakeOptions,
        InferenceSession=FakeRuntimeSession,
    )
    monkeypatch.setitem(sys.modules, "onnxruntime", fake_ort)
    detector = ComicRegionDetector(model_path=model, max_threads=99)

    assert options_seen == []
    assert detector.available is True
    _, options, providers = options_seen[0]
    assert options.intra_op_num_threads == 4
    assert options.inter_op_num_threads == 1
    assert providers == ["CPUExecutionProvider"]


def test_input_and_output_caps_reject_unsafe_dimensions_or_invalid_boxes():
    session = FakeSession(
        [0, 2, 2],
        [[0, 0, 20, 20], [float("nan"), 0, 10, 10], [10, 10, 10, 30]],
        [0.9, 0.9, 0.9],
    )
    detector = ComicRegionDetector(session=session)

    assert detector.detect_regions(np.zeros((9000, 2, 3), dtype=np.uint8)) == []
    regions = detector.detect_regions(np.zeros((30, 30, 3), dtype=np.uint8))
    assert regions == []  # A bubble without text is not an OCR region.
