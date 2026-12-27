from __future__ import annotations

import numpy as np
import pytest
from PySide6.QtCore import Qt
from types import SimpleNamespace
from unittest.mock import Mock

import localization
from CloudHime import Controller
from cloudhime_workers import (
    OCRWorker,
    REGION_RENDER_SCREENSHOT,
    SCAN_MODE_REGION,
    LocalRequestCancelled,
)
from scan_pipeline import ScanErrorCode, ScanOutcome, ScanStage
from translation_contracts import TranslationResult
from translation_registry import TranslationProviderRegistry


class FakeOpenAIProvider:
    name = "openai"

    def __init__(self, *, screenshot_error="openai_http_429", text_error=None):
        self.screenshot_error = screenshot_error
        self.text_error = text_error
        self.screenshot_calls = 0
        self.text_calls = 0

    def available(self):
        return True

    def translate_screenshot(self, *_args, **_kwargs):
        self.screenshot_calls += 1
        if self.screenshot_error is not None:
            raise self.screenshot_error
        return TranslationResult(
            text="OpenAI screenshot translation",
            provider=self.name,
            model="gpt-6-luna",
        )

    def translate_multimodal(self, *_args, **_kwargs):
        raise AssertionError("screenshot mode should use translate_screenshot")

    def translate(self, text, **_kwargs):
        self.text_calls += 1
        if self.text_error is not None:
            raise self.text_error
        return TranslationResult(
            text=f"OpenAI text: {text}",
            provider=self.name,
            model="gpt-6-luna",
        )

    def translate_batch(self, *_args, **_kwargs):
        raise AssertionError("screenshot recovery should use text translate")


class FakeGoogleProvider:
    name = "google"

    def __init__(self):
        self.text_calls = 0

    def available(self):
        return True

    def translate(self, _text, **_kwargs):
        self.text_calls += 1
        return TranslationResult(text="Google fallback", provider=self.name)

    def translate_batch(self, texts, **_kwargs):
        self.text_calls += 1
        return [TranslationResult(text="Google fallback", provider=self.name) for _ in texts]


class FakeGemmaProvider(FakeOpenAIProvider):
    name = "gemma"

    def translate(self, text, **_kwargs):
        self.text_calls += 1
        return TranslationResult(
            text=f"Gemma text: {text}",
            provider=self.name,
            model="gemma-4-31b-it",
        )


def _run_screenshot_scan(
    *,
    openai_provider,
    google_provider=None,
    chain=("openai", "google"),
    text_hint="OCR source hint",
    google_api_key="",
):
    worker = OCRWorker()
    providers = [openai_provider]
    if google_provider is not None:
        providers.append(google_provider)
    worker.translation_registry = TranslationProviderRegistry(
        providers,
        provider_chain=chain,
    )
    worker.provider_chain = tuple(chain)
    worker.use_gemma_translation = True
    worker.openai_enabled = True
    worker.openai_api_key = "offline-test-key"
    worker.google_api_key = google_api_key
    worker.google_api_keys = ()
    worker.translation_target_lang = "zh-TW"
    worker.gemma_model = "gemma-4-31b-it"
    worker.active_gemma_model = worker.gemma_model
    worker.scan_mode = SCAN_MODE_REGION
    worker.region_render_mode = REGION_RENDER_SCREENSHOT
    worker.ocr_backends = []
    worker.google_ocr_enabled = False
    worker.auto_threshold_enabled = False
    worker.capture_scan_area = lambda: (
        np.zeros((80, 160, 3), dtype=np.uint8),
        7,
        11,
    )
    worker.build_screenshot_text_hint = lambda _image: text_hint
    worker.log_ai_debug = lambda _message: None
    worker.persistent_translation_cache = None
    finished = []
    statuses = []
    worker.finished.connect(finished.append)
    worker.status_msg.connect(statuses.append)
    return worker, finished, statuses


def _translation_event(worker):
    return next(
        event
        for event in worker.last_scan_trace.events
        if event.stage is ScanStage.TRANSLATION
    )


def test_openai_screenshot_429_stops_text_and_other_provider_calls():
    openai = FakeOpenAIProvider(screenshot_error=ValueError("openai_http_429"))
    google = FakeGoogleProvider()
    worker, finished, statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
    )
    try:
        worker.run_scan_once()

        assert openai.screenshot_calls == 1
        assert openai.text_calls == 0
        assert google.text_calls == 0
        assert finished == [[]]
        assert statuses[-1] == localization.tr(
            "worker.status.openai_rate_limited", "zh-TW"
        )
        event = _translation_event(worker)
        assert event.outcome is ScanOutcome.FAILURE
        assert event.error_code is ScanErrorCode.TRANSLATION_FAILED
        assert event.detail == "translation_failed"
        assert event.exception_token == "ValueError"
    finally:
        worker.cleanup()


def test_openai_screenshot_429_without_ocr_hint_keeps_empty_failure_result():
    openai = FakeOpenAIProvider(screenshot_error=ValueError("openai_http_429"))
    google = FakeGoogleProvider()
    worker, finished, statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
        text_hint="",
    )
    try:
        worker.run_scan_once()

        assert openai.screenshot_calls == 1
        assert openai.text_calls == 0
        assert google.text_calls == 0
        assert finished == [[]]
        assert statuses[-1] == localization.tr(
            "worker.status.openai_rate_limited", "zh-TW"
        )
        assert _translation_event(worker).detail == "translation_failed"
    finally:
        worker.cleanup()


def test_openai_screenshot_non_rate_limit_error_keeps_text_fallback():
    openai = FakeOpenAIProvider(
        screenshot_error=ValueError("openai_timeout"),
        text_error=ValueError("openai_timeout"),
    )
    google = FakeGoogleProvider()
    worker, finished, statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
    )
    try:
        worker.run_scan_once()

        assert openai.screenshot_calls == 1
        assert openai.text_calls == 1
        assert google.text_calls == 1
        assert finished == [[['Google fallback', 7, 11, 160, 80]]]
        assert statuses[-1] == "✅ 截圖翻譯完成"
        event = _translation_event(worker)
        assert event.outcome is ScanOutcome.FALLBACK
        assert event.fallback_reason == "translation_provider_fallback"
    finally:
        worker.cleanup()


def test_gemma_screenshot_rate_limit_keeps_existing_text_fallback():
    gemma = FakeGemmaProvider(
        screenshot_error=ValueError("gemma_rate_limited")
    )
    google = FakeGoogleProvider()
    worker, finished, _statuses = _run_screenshot_scan(
        openai_provider=gemma,
        google_provider=google,
        chain=("gemma", "google"),
        google_api_key="offline-test-google-key",
    )
    try:
        worker.run_scan_once()

        assert gemma.screenshot_calls == 1
        assert gemma.text_calls == 1
        assert google.text_calls == 0
        assert finished == [[['Gemma text: OCR source hint', 7, 11, 160, 80]]]
    finally:
        worker.cleanup()


def test_openai_screenshot_cancellation_does_not_start_text_fallback():
    openai = FakeOpenAIProvider(
        screenshot_error=LocalRequestCancelled("scan_cancelled")
    )
    google = FakeGoogleProvider()
    worker, finished, _statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
    )
    try:
        worker.run_scan_once()

        assert openai.screenshot_calls == 1
        assert openai.text_calls == 0
        assert google.text_calls == 0
        assert finished == [[]]
        assert _translation_event(worker).outcome is ScanOutcome.CANCELLED
    finally:
        worker.cleanup()


@pytest.mark.parametrize("error_token", ["openai_http_429", "openai_rate_limited"])
def test_only_explicit_openai_rate_limit_tokens_use_rate_limit_status(error_token):
    openai = FakeOpenAIProvider(screenshot_error=ValueError(error_token))
    worker, _finished, statuses = _run_screenshot_scan(
        openai_provider=openai,
        chain=("openai",),
    )
    try:
        worker.run_scan_once()

        assert openai.text_calls == 0
        assert statuses[-1] == localization.tr(
            "worker.status.openai_rate_limited", "zh-TW"
        )
    finally:
        worker.cleanup()


def _rate_limit_controller(worker, generation=4):
    controller = Controller.__new__(Controller)
    controller._shutdown_pending = False
    controller.scan_generation = generation
    controller._google_rate_limited_generation = None
    controller._provider_rate_limited_generation = None
    controller.current_auto_interval = 10
    controller._paused_auto_interval = 0
    controller.scan_in_progress = True
    controller.scan_mode = SCAN_MODE_REGION
    controller.region_render_mode = REGION_RENDER_SCREENSHOT
    controller.last_scan_results = [("previous Luna caption", 1, 2, 3, 4)]
    controller.overlay = SimpleNamespace(
        snapshot_results=Mock(return_value=[("previous Luna caption", 1, 2, 3, 4)])
    )
    controller.auto_timer = Mock()
    controller.display_timer = Mock()
    controller.btn_30 = Mock()
    controller.btn_30.isChecked.return_value = True
    controller.cooldown_timer = Mock()
    controller.cooldown_timer.isActive.return_value = False
    controller.reset_immediate_btn = Mock()
    controller._refresh_auto_scan_button = Mock()
    controller._set_status_text = Mock()
    controller._pending_stream_updates = {}
    controller._stream_render_timer = Mock()
    controller.worker = worker
    controller.on_scan_complete = Mock()
    return controller


def _connect_worker_to_controller(worker, controller):
    worker.scan_provider_rate_limited.connect(
        controller.on_scan_provider_rate_limited_for_generation,
        Qt.QueuedConnection,
    )
    worker.scan_screenshot_provider_rate_limited.connect(
        controller.on_scan_screenshot_provider_rate_limited_for_generation,
        Qt.QueuedConnection,
    )
    worker.scan_finished.connect(
        controller.on_scan_complete_for_generation,
        Qt.QueuedConnection,
    )


def test_openai_screenshot_429_pauses_auto_scan_and_preserves_existing_caption(qtbot):
    openai = FakeOpenAIProvider(screenshot_error=ValueError("openai_http_429"))
    google = FakeGoogleProvider()
    worker, finished, worker_statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
    )
    worker.set_scan_generation(4)
    controller = _rate_limit_controller(worker)
    _connect_worker_to_controller(worker, controller)
    rate_limit_signals = []
    worker.scan_provider_rate_limited.connect(
        lambda generation, provider, had_success: rate_limit_signals.append(
            (generation, provider, had_success)
        )
    )
    try:
        worker.run_scan_once()
        qtbot.waitUntil(lambda: controller.current_auto_interval == 0, timeout=2000)

        assert openai.screenshot_calls == 1
        assert openai.text_calls == 0
        assert google.text_calls == 0
        assert finished == [[]]
        assert rate_limit_signals == [(4, "openai", False)]
        controller.on_scan_complete.assert_not_called()
        assert controller.last_scan_results == [
            ("previous Luna caption", 1, 2, 3, 4)
        ]
        assert controller._paused_auto_interval == 10
        controller._set_status_text.assert_called_once_with(
            "controller.status.auto_paused_openai_rate_limited"
        )
        assert "OpenAI" in worker_statuses[-1]
        assert "Google" not in worker_statuses[-1]
        for language in localization.SUPPORTED_UI_LANGUAGES:
            message = localization.tr(
                "controller.status.auto_paused_openai_rate_limited", language
            )
            assert "Google" not in message
            assert "Luna" in message or "OpenAI" in message
    finally:
        worker.cleanup()


def test_stale_openai_rate_limit_signal_does_not_pause_current_auto_scan(qtbot):
    worker = OCRWorker()
    worker.set_scan_generation(4)
    controller = _rate_limit_controller(worker)
    _connect_worker_to_controller(worker, controller)
    try:
        worker.scan_provider_rate_limited.emit(3, "openai", False)
        worker.scan_screenshot_provider_rate_limited.emit(3, "openai", False)
        worker._emit_scan_finished([["current scan result", 0, 0, 10, 10]])
        qtbot.waitUntil(lambda: controller.on_scan_complete.called, timeout=2000)

        assert controller.current_auto_interval == 10
        assert controller._paused_auto_interval == 0
        controller.on_scan_complete.assert_called_once_with(
            [["current scan result", 0, 0, 10, 10]]
        )
        controller._set_status_text.assert_not_called()
    finally:
        worker.cleanup()


def test_queued_screenshot_rate_limit_survives_next_same_generation_scan(qtbot):
    openai = FakeOpenAIProvider(screenshot_error=ValueError("openai_http_429"))
    google = FakeGoogleProvider()
    worker, finished, _worker_statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
    )
    worker.set_scan_generation(4)
    controller = _rate_limit_controller(worker)
    _connect_worker_to_controller(worker, controller)
    try:
        # Complete both requests synchronously before servicing Qt's queued
        # UI signals, matching a pending same-generation worker request.
        worker.run_scan_once()
        openai.screenshot_error = None
        worker.run_scan_once()
        assert len(finished) == 2

        qtbot.waitUntil(lambda: controller.current_auto_interval == 0, timeout=2000)

        assert openai.screenshot_calls == 2
        assert openai.text_calls == 0
        assert google.text_calls == 0
        assert controller.last_scan_results == [
            ("previous Luna caption", 1, 2, 3, 4)
        ]
        controller._set_status_text.assert_called_once_with(
            "controller.status.auto_paused_openai_rate_limited"
        )
    finally:
        worker.cleanup()


def test_openai_screenshot_general_error_does_not_pause_auto_scan(qtbot):
    openai = FakeOpenAIProvider(
        screenshot_error=ValueError("openai_timeout"),
        text_error=ValueError("openai_timeout"),
    )
    google = FakeGoogleProvider()
    worker, finished, _worker_statuses = _run_screenshot_scan(
        openai_provider=openai,
        google_provider=google,
    )
    worker.set_scan_generation(4)
    controller = _rate_limit_controller(worker)
    _connect_worker_to_controller(worker, controller)
    try:
        worker.run_scan_once()
        qtbot.waitUntil(lambda: controller.on_scan_complete.called, timeout=2000)

        assert openai.screenshot_calls == 1
        assert openai.text_calls == 1
        assert google.text_calls == 1
        assert controller.current_auto_interval == 10
        assert controller._paused_auto_interval == 0
        controller._set_status_text.assert_not_called()
        assert finished == [[['Google fallback', 7, 11, 160, 80]]]
    finally:
        worker.cleanup()
