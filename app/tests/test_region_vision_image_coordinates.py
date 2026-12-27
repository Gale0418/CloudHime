from __future__ import annotations

import base64
import math
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

import cloudhime_workers as workers_module
from cloudhime_ui import REGION_RENDER_BUBBLE
from cloudhime_workers import OCRWorker, SCAN_MODE_REGION


def _png_dimensions(parts):
    encoded = base64.b64decode(parts[0]["inline_data"]["data"])
    assert encoded[:8] == b"\x89PNG\r\n\x1a\n"
    return int.from_bytes(encoded[16:20], "big"), int.from_bytes(encoded[20:24], "big")


def _outward_scaled_box(box, source_size, target_size):
    source_width, source_height = source_size
    target_width, target_height = target_size
    scale_x = target_width / source_width
    scale_y = target_height / source_height
    x, y, width, height = box
    left = max(0, min(target_width, math.floor(x * scale_x)))
    top = max(0, min(target_height, math.floor(y * scale_y)))
    right = max(left, min(target_width, math.ceil((x + width) * scale_x)))
    bottom = max(top, min(target_height, math.ceil((y + height) * scale_y)))
    return left, top, right - left, bottom - top


def _configured_worker(image, provider_name, provider):
    worker = OCRWorker()
    worker.ocr_backends = [object()]
    worker.google_ocr_enabled = False
    worker.auto_threshold_enabled = False
    worker.scan_mode = SCAN_MODE_REGION
    worker.region_render_mode = REGION_RENDER_BUBBLE
    worker.scan_region = (20, 10, 80, 40)
    worker.capture_scan_area = lambda: (image, -17, -9)
    worker.has_any_multimodal_ai = lambda: True
    worker.resolve_multimodal_provider_name = lambda: provider_name
    worker._get_translation_provider = lambda name: provider if name == provider_name else None
    worker.trigger_background_threshold_refresh = lambda *args, **kwargs: None
    return worker


@pytest.mark.parametrize(
    ("provider_name", "image_shape", "hint_height", "expected_size"),
    [
        ("openai", (1001, 2001), 19, (1536, 768)),
        ("local_multimodal", (1001, 2001), 19, (1536, 768)),
        ("local_multimodal", (1001, 2001), 21, (1280, 640)),
        ("openai", (600, 800), 80, (800, 600)),
    ],
)
def test_region_vision_hints_match_encoded_png_and_keep_output_box(
    monkeypatch, qtbot, provider_name, image_shape, hint_height, expected_size
):
    image = np.zeros((*image_shape, 3), dtype=np.uint8)
    provider = SimpleNamespace(
        interpret_regions=Mock(return_value=[
            SimpleNamespace(id=0, source_text="原文", translation="譯文")
        ])
    )
    worker = _configured_worker(image, provider_name, provider)
    # Keep the box inside both the large and small image cases.
    global_box = (
        min(984, image_shape[1] - 400),
        min(492, image_shape[0] - 100),
        301,
        hint_height,
    )
    worker.run_ocr_with_best_threshold = Mock(return_value=(100, [
        {
            "text": "OCR hint",
            "x": global_box[0],
            "y": global_box[1],
            "w": global_box[2],
            "h": global_box[3],
        }
    ]))
    finished = []
    worker.finished.connect(finished.append)
    monkeypatch.setattr(workers_module.time, "sleep", lambda _seconds: None)

    try:
        worker.run_scan_once()

        image_parts, hints = provider.interpret_regions.call_args.args
        actual_size = _png_dimensions(image_parts)
        assert actual_size == expected_size
        assert provider.interpret_regions.call_args.kwargs["image_width"] == actual_size[0]
        assert provider.interpret_regions.call_args.kwargs["image_height"] == actual_size[1]
        source_box = (global_box[0] + 17, global_box[1] + 9, global_box[2], global_box[3])
        scaled_box = _outward_scaled_box(
            source_box, (image_shape[1], image_shape[0]), actual_size
        )
        assert hints == [{
            "id": 0,
            "x": scaled_box[0],
            "y": scaled_box[1],
            "w": scaled_box[2],
            "h": scaled_box[3],
            "text": "OCR hint",
        }]
        assert finished == [[[("譯文"), *global_box]]]
    finally:
        worker.cleanup()


@pytest.mark.parametrize("provider_name", ["openai", "local_multimodal"])
def test_region_vision_empty_ocr_scales_full_image_hint_but_keeps_full_image_output(
    monkeypatch, qtbot, provider_name
):
    image = np.zeros((1001, 2001, 3), dtype=np.uint8)
    provider = SimpleNamespace(
        interpret_regions=Mock(return_value=[
            SimpleNamespace(id=0, source_text="整頁", translation="整頁譯文")
        ])
    )
    worker = _configured_worker(image, provider_name, provider)
    worker.ocr_backends = []
    worker.run_ocr_with_best_threshold = Mock(side_effect=AssertionError("OCR must be optional"))
    monkeypatch.setattr(workers_module.time, "sleep", lambda _seconds: None)

    try:
        worker.run_scan_once()

        image_parts, hints = provider.interpret_regions.call_args.args
        actual_size = _png_dimensions(image_parts)
        assert hints == [{
            "id": 0,
            "x": 0,
            "y": 0,
            "w": actual_size[0],
            "h": actual_size[1],
            "text": "",
        }]
        assert provider.interpret_regions.call_args.kwargs["image_width"] == actual_size[0]
        assert provider.interpret_regions.call_args.kwargs["image_height"] == actual_size[1]
        assert worker.last_results == [("整頁譯文", -17, -9, 2001, 1001)]
    finally:
        worker.cleanup()
