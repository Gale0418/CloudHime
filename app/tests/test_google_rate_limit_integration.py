from __future__ import annotations

from threading import Event, Thread

import numpy as np
from PySide6.QtCore import Qt
from unittest.mock import Mock

import google_translation_transport as transport
import localization
from CloudHime import Controller
from cloudhime_workers import (
    OCRWorker,
    REGION_RENDER_BUBBLE,
    REGION_RENDER_SCREENSHOT,
    SCAN_MODE_REGION,
)


class ChallengeResponse:
    status_code = 302
    headers = {"Location": "https://www.google.com/sorry/index?continue=ignored"}
    encoding = "utf-8"

    def __init__(self):
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.closed = True

    def iter_content(self, chunk_size):
        assert chunk_size == transport.READ_CHUNK_BYTES
        return iter(())


class Http429Response(ChallengeResponse):
    status_code = 429
    headers = {}


def _auto_scan_controller(worker, generation=4):
    controller = Controller.__new__(Controller)
    controller._shutdown_pending = False
    controller.scan_generation = generation
    controller._google_rate_limited_generation = None
    controller.current_auto_interval = 10
    controller._paused_auto_interval = 0
    controller.scan_in_progress = True
    controller.scan_mode = "fullscreen"
    controller.region_render_mode = "bubble"
    controller.last_scan_results = [("previous caption", 1, 2, 3, 4)]
    controller.overlay = Mock()
    controller.overlay.snapshot_results.return_value = [("previous caption", 1, 2, 3, 4)]
    controller.auto_timer = Mock()
    controller.display_timer = Mock()
    controller.cooldown_timer = Mock()
    controller.cooldown_timer.isActive.return_value = False
    controller.reset_immediate_btn = Mock()
    controller._clear_stream_updates = Mock()
    controller.btn_30 = Mock()
    controller._refresh_auto_scan_button = Mock()
    controller._set_status_text = Mock()
    controller.on_scan_complete = Mock()
    controller.worker = worker
    return controller


def test_google_429_pauses_auto_scan_with_local_cooldown_snapshot(
    monkeypatch, qtbot
):
    # Keep the shared cooldown isolated from other tests in the same process.
    monkeypatch.setattr(transport, "_cooldown_until", 0.0)
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    response = Http429Response()
    response.headers = {"Retry-After": "120"}
    http_calls = []

    def fake_get(*args, **kwargs):
        http_calls.append((args, kwargs))
        return response

    monkeypatch.setattr(transport.requests, "get", fake_get)
    worker = OCRWorker()
    worker.set_scan_generation(4)
    worker.scan_mode = SCAN_MODE_REGION
    worker.region_render_mode = REGION_RENDER_SCREENSHOT
    worker.ocr_backends = []
    worker.google_ocr_enabled = False
    worker.auto_threshold_enabled = False
    worker.capture_scan_area = lambda: (np.zeros((80, 160, 3), dtype=np.uint8), 7, 11)
    worker.has_any_multimodal_ai = lambda: False
    worker.has_ai_text_provider = lambda: False
    worker.get_current_ai_provider = lambda: "google"
    worker.build_screenshot_text_hint = lambda _image: "hello"
    worker.translation_target_lang = "zh-TW"

    controller = _auto_scan_controller(worker)
    rate_limit_signals = []
    worker.scan_provider_rate_limited.connect(
        lambda generation, provider, had_success: rate_limit_signals.append(
            (generation, provider, had_success)
        )
    )
    worker.scan_provider_rate_limited.connect(
        controller.on_scan_provider_rate_limited_for_generation,
        Qt.QueuedConnection,
    )
    worker.scan_finished.connect(
        controller.on_scan_complete_for_generation,
        Qt.QueuedConnection,
    )

    try:
        worker.run_scan_once()
        qtbot.waitUntil(lambda: controller.current_auto_interval == 0, timeout=2000)

        assert len(http_calls) == 1
        assert http_calls[0][0][0] == transport.TRANSLATE_API_URL
        assert http_calls[0][1]["allow_redirects"] is False
        assert response.closed
        assert rate_limit_signals == [(4, "google", False)]
        assert controller._google_rate_limited_generation is None
        assert controller.scan_generation == 5
        assert controller._paused_auto_interval == 10
        assert controller.last_scan_results == [("previous caption", 1, 2, 3, 4)]
        controller.on_scan_complete.assert_not_called()
        controller.auto_timer.stop.assert_called_once()
        controller.display_timer.stop.assert_called_once()
        controller._set_status_text.assert_called_once()
        status_key = controller._set_status_text.call_args.args[0]
        seconds = controller._set_status_text.call_args.kwargs["seconds"]
        assert status_key == "controller.status.auto_paused_rate_limited_cooldown"
        assert seconds == 120
        for language in localization.SUPPORTED_UI_LANGUAGES:
            message = localization.tr(status_key, language, seconds=seconds)
            assert str(seconds) in message
            assert "Google" in message
    finally:
        worker.cleanup()


def test_local_google_queue_busy_scan_falls_back_without_retry_or_rate_limit(
    monkeypatch, qtbot
):
    monkeypatch.setattr(transport, "_cooldown_until", 0.0)
    monkeypatch.setattr(transport, "MAX_QUEUED_REQUESTS", 0)
    entered_request = Event()
    release_request = Event()
    response_closed = Event()
    http_queries = []
    holder_results = []
    holder_errors = []

    class BlockingSuccessResponse:
        status_code = 200
        headers = {}
        encoding = "utf-8"

        def __enter__(self):
            entered_request.set()
            assert release_request.wait(timeout=10)
            return self

        def __exit__(self, *_exc):
            response_closed.set()

        def iter_content(self, chunk_size):
            assert chunk_size == transport.READ_CHUNK_BYTES
            yield b'[[["held translation", "source"]]]'

    response = BlockingSuccessResponse()

    def fake_get(_url, *, params, **_kwargs):
        http_queries.append(params["q"])
        return response

    monkeypatch.setattr(transport.requests, "get", fake_get)
    holder = transport.GoogleTranslator(source="en", target="zh-TW")

    def occupy_transport_slot():
        try:
            holder_results.append(holder.translate("holder"))
        except BaseException as exc:
            holder_errors.append(exc)

    with transport._request_gate:
        assert transport._request_active is False
        assert not transport._request_waiters


    holder_thread = Thread(target=occupy_transport_slot)
    image = np.zeros((40, 80, 3), dtype=np.uint8)
    worker = OCRWorker()
    worker.scan_mode = SCAN_MODE_REGION
    worker.region_render_mode = REGION_RENDER_BUBBLE
    worker.scan_region = (20, 10, 80, 40)
    worker.ocr_backends = [object()]
    worker.google_ocr_enabled = False
    worker.auto_threshold_enabled = False
    worker.capture_scan_area = lambda: (image, 7, 11)
    worker.detect_manga_page_region = lambda _img: None
    worker.get_ocr_regions = Mock(return_value=[(0, 0, 80, 40)])
    worker.run_ocr_with_best_threshold = Mock(return_value=(
        100,
        [
            {"text": "First", "x": 10, "y": 12, "w": 40, "h": 16},
            {"text": "Second", "x": 10, "y": 32, "w": 40, "h": 16},
        ],
    ))
    worker.has_any_multimodal_ai = lambda: False
    worker.has_ai_text_provider = lambda: False
    worker.get_current_ai_provider = lambda: "google"
    worker.translation_target_lang = "zh-TW"
    worker.trigger_background_threshold_refresh = lambda *args, **kwargs: None

    finished = []
    status_messages = []
    rate_limit_signals = []
    worker.finished.connect(finished.append)
    worker.status_msg.connect(status_messages.append)
    worker.scan_provider_rate_limited.connect(
        lambda generation, provider, had_success: rate_limit_signals.append(
            (generation, provider, had_success)
        )
    )
    try:
        holder_thread.start()
        assert entered_request.wait(timeout=3)
        worker.run_scan_once()

        translation_event = next(
            event for event in worker.last_scan_trace.events
            if event.stage.value == "translation"
        )
        assert translation_event.outcome.value == "fallback"
        assert translation_event.fallback_reason == "translation_source_fallback"
        assert finished == [[
            ["First", 10, 12, 40, 16],
            ["Second", 10, 32, 40, 16],
        ]]
        assert status_messages[-1] == worker._scan_status_text(
            "worker.status.translation_incomplete"
        )
        assert status_messages[-1] != worker._scan_status_text(
            "worker.status.translation_done"
        )
        assert worker._google_translation_busy_scan is True
        assert worker._google_rate_limited_scan is False
        assert rate_limit_signals == []
        # Only the holder reached requests.get; the scan was rejected locally,
        # including its later per-item fallback attempts.
        assert http_queries == ["holder"]
    finally:
        release_request.set()
        holder_thread.join(timeout=5)
        worker.cleanup()

    assert not holder_thread.is_alive()
    assert holder_errors == []
    assert holder_results == ["held translation"]
    assert response_closed.is_set()
    with transport._request_gate:
        assert transport._request_active is False
        assert not transport._request_waiters


def test_fullscreen_google_429_stops_google_fallback_requests(monkeypatch):
    monkeypatch.setattr(transport, "_cooldown_until", 0.0)
    response = Http429Response()
    http_calls = []

    def fake_get(*args, **kwargs):
        http_calls.append((args, kwargs))
        return response

    monkeypatch.setattr(transport.requests, "get", fake_get)
    image = np.zeros((40, 80, 3), dtype=np.uint8)
    worker = OCRWorker()
    worker.set_scan_generation(4)
    worker.scan_mode = SCAN_MODE_REGION
    worker.region_render_mode = REGION_RENDER_BUBBLE
    worker.scan_region = (20, 10, 80, 40)
    worker.ocr_backends = [object()]
    worker.google_ocr_enabled = False
    worker.auto_threshold_enabled = False
    worker.capture_scan_area = lambda: (image, 7, 11)
    worker.detect_manga_page_region = lambda _img: None
    worker.get_ocr_regions = lambda _img: [(0, 0, 80, 40)]
    worker.run_ocr_with_best_threshold = lambda *_args, **_kwargs: (
        100,
        [
            {"text": "First", "x": 10, "y": 12, "w": 40, "h": 16},
            {"text": "Second", "x": 10, "y": 32, "w": 40, "h": 16},
        ],
    )
    worker.has_any_multimodal_ai = lambda: False
    worker.has_ai_text_provider = lambda: False
    worker.get_current_ai_provider = lambda: "google"
    worker.translation_target_lang = "zh-TW"
    worker.trigger_background_threshold_refresh = lambda *args, **kwargs: None
    finished = []
    worker.finished.connect(finished.append)

    try:
        worker.run_scan_once()

        assert len(http_calls) == 1
        assert response.closed
        assert finished == [[
            ["First", 10, 12, 40, 16],
            ["Second", 10, 32, 40, 16],
        ]]
        assert worker._google_rate_limited_scan is True
    finally:
        worker.cleanup()
