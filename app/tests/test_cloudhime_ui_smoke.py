from pathlib import Path
import json
import localization
import pytest
import threading
from types import SimpleNamespace
from unittest.mock import Mock

from CloudHime import Controller, OverlayWindow
from cloudhime_ui import StatusChargeBar, _resource_path
from PySide6.QtCore import QTimer, Qt
from cloudhime_workers import OCRWorker
from themes import build_charge_bar_colors, resolve_theme


def test_controller_scan_and_hotkey_labels_follow_ui_language_before_hotkey_setup():
    controller = Controller.__new__(Controller)
    controller.ui_language = "ja"
    controller.random_scan_center_seconds = 30

    assert Controller.get_random_scan_button_text(controller) == "ランダム 30s~"
    assert Controller.get_hotkey_button_text(controller) == "日本語に翻訳"


def test_luna_route_requires_enabled_config_and_enables_it_on_selection():
    controller = Controller.__new__(Controller)
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        google_api_key="",
        set_provider_chain=Mock(),
    )
    controller.provider_chain = ["openai"]
    controller.openai_api_key = "test-key"
    controller.openai_enabled = False
    controller.pending_translation_provider_id = None
    controller._advance_scan_generation = Mock()
    controller.on_luna_enabled_changed = Mock(side_effect=lambda enabled: setattr(controller, "openai_enabled", enabled))
    controller.toggle_ai_translation = Mock()
    controller.update_gemma_rate_indicator = Mock()

    assert Controller._required_provider_setup(controller) == "luna"
    assert Controller.select_translation_provider(controller, "luna")
    controller.on_luna_enabled_changed.assert_called_once_with(True)
    assert Controller._required_provider_setup(controller) is None


def _rate_limit_controller(auto_interval=10):
    controller = Controller.__new__(Controller)
    controller._shutdown_pending = False
    controller.scan_generation = 4
    controller._google_rate_limited_generation = None
    controller.current_auto_interval = auto_interval
    controller.scan_in_progress = True
    controller.overlay = SimpleNamespace(snapshot_results=Mock(return_value=[]))
    controller.cooldown_timer = SimpleNamespace(isActive=Mock(return_value=False))
    controller.reset_immediate_btn = Mock()
    controller.on_scan_complete = Mock()
    controller.pause_auto_scan = Mock()
    return controller


def _configure_real_rate_limit_pause(controller, visible_results):
    controller.scan_mode = "fullscreen"
    controller.region_render_mode = "bubble"
    controller.last_scan_results = [("previous complete caption", 1, 2, 3, 4)]
    controller.overlay = SimpleNamespace(
        snapshot_results=Mock(return_value=visible_results)
    )
    controller.auto_timer = SimpleNamespace(stop=Mock())
    controller.display_timer = SimpleNamespace(stop=Mock())
    controller.btn_30 = SimpleNamespace(setChecked=Mock())
    controller.cooldown_timer = SimpleNamespace(
        isActive=Mock(return_value=False), stop=Mock()
    )
    controller._refresh_auto_scan_button = Mock()
    controller._set_status_text = Mock()
    controller._pending_stream_updates = {}
    controller._stream_render_timer = SimpleNamespace(stop=Mock())
    controller.worker = None
    return controller


def test_google_rate_limit_pauses_auto_scan_after_committing_results():
    controller = _rate_limit_controller()
    results = [("partial caption", 1, 2, 3, 4)]

    Controller.on_scan_provider_rate_limited_for_generation(
        controller, 4, "google", True
    )
    Controller.on_scan_complete_for_generation(controller, 4, results)

    controller.on_scan_complete.assert_called_once_with(results)
    controller.pause_auto_scan.assert_called_once_with(
        rate_limited=True, preserve_last_scan_results=False
    )
    assert controller._google_rate_limited_generation is None
    for language in localization.SUPPORTED_UI_LANGUAGES:
        message = localization.tr(
            "controller.status.auto_paused_rate_limited", language
        )
        assert "Google" in message
        assert message != localization.tr("controller.status.auto_paused", language)


def test_google_rate_limit_empty_result_keeps_existing_caption_and_pauses(monkeypatch):
    import cloudhime_ui

    monkeypatch.setattr(cloudhime_ui, "google_cooldown_remaining_seconds", lambda: None)
    controller = _rate_limit_controller()
    visible_partial = [("visible partial stream", 1, 2, 3, 4)]
    _configure_real_rate_limit_pause(controller, visible_partial)
    controller.pause_auto_scan = lambda **kwargs: Controller.pause_auto_scan(
        controller, **kwargs
    )

    Controller.on_scan_provider_rate_limited_for_generation(
        controller, 4, "google", False
    )
    Controller.on_scan_complete_for_generation(controller, 4, [])

    controller.on_scan_complete.assert_not_called()
    assert controller.current_auto_interval == 0
    assert controller._paused_auto_interval == 10
    assert controller.scan_generation == 5
    assert controller.last_scan_results == [("previous complete caption", 1, 2, 3, 4)]
    assert controller.overlay.snapshot_results() == visible_partial
    controller._set_status_text.assert_called_once_with(
        "controller.status.auto_paused_rate_limited"
    )
    assert controller.reset_immediate_btn.call_count == 2

    controller._open_required_provider_setup = Mock(return_value=False)
    controller.schedule_next_scan = Mock()
    controller.ui_language = "en"
    controller.random_scan_center_seconds = 10
    Controller.start_auto_scan(controller, scan_immediately=False)
    assert controller.current_auto_interval == 10
    controller.schedule_next_scan.assert_called_once_with()


def test_google_rate_limit_without_translation_keeps_old_results_with_raw_ocr_output():
    controller = _rate_limit_controller()
    _configure_real_rate_limit_pause(
        controller, [("old visible caption", 1, 2, 3, 4)]
    )
    controller.pause_auto_scan = lambda **kwargs: Controller.pause_auto_scan(
        controller, **kwargs
    )
    raw_ocr_results = [("untranslated source", 5, 6, 7, 8)]

    Controller.on_scan_provider_rate_limited_for_generation(
        controller, 4, "google", False
    )
    Controller.on_scan_complete_for_generation(controller, 4, raw_ocr_results)

    controller.on_scan_complete.assert_not_called()
    assert controller.last_scan_results == [("previous complete caption", 1, 2, 3, 4)]
    assert controller.current_auto_interval == 0


def test_queued_worker_rate_limit_precedes_scan_completion_for_same_generation(qtbot):
    worker = OCRWorker()
    controller = _rate_limit_controller()
    order = []
    controller.on_scan_complete = Mock(
        side_effect=lambda results: order.append(("complete", results))
    )
    controller.pause_auto_scan = Mock(
        side_effect=lambda **kwargs: order.append(("pause", kwargs))
    )
    worker.set_scan_generation(4)
    worker.scan_provider_rate_limited.connect(
        controller.on_scan_provider_rate_limited_for_generation,
        Qt.QueuedConnection,
    )
    worker.scan_finished.connect(
        controller.on_scan_complete_for_generation,
        Qt.QueuedConnection,
    )
    results = [("translated caption", 1, 2, 3, 4)]

    try:
        worker._emit_scan_provider_rate_limited(
            "google", had_translation_success=True
        )
        worker._emit_scan_finished(results)
        qtbot.waitUntil(lambda: len(order) == 2, timeout=2000)

        assert order == [
            ("complete", [list(results[0])]),
            (
                "pause",
                {
                    "rate_limited": True,
                    "preserve_last_scan_results": False,
                },
            ),
        ]
    finally:
        worker.cleanup()


def test_google_rate_limit_ignores_other_provider_stale_and_manual_scans():
    other_provider = _rate_limit_controller()
    Controller.on_scan_provider_rate_limited_for_generation(
        other_provider, 4, "openai", True
    )
    Controller.on_scan_complete_for_generation(other_provider, 4, [("ok", 0, 0, 1, 1)])
    other_provider.pause_auto_scan.assert_not_called()

    stale = _rate_limit_controller()
    Controller.on_scan_provider_rate_limited_for_generation(stale, 3, "google", True)
    Controller.on_scan_complete_for_generation(stale, 4, [("new scan", 0, 0, 1, 1)])
    stale.pause_auto_scan.assert_not_called()

    manual = _rate_limit_controller(auto_interval=0)
    Controller.on_scan_provider_rate_limited_for_generation(manual, 4, "google", True)
    Controller.on_scan_complete_for_generation(manual, 4, [("manual", 0, 0, 1, 1)])
    manual.on_scan_complete.assert_called_once()
    manual.pause_auto_scan.assert_not_called()


@pytest.mark.parametrize(
    ("cooldown_seconds", "expected_key"),
    [
        (0, "controller.status.auto_paused_rate_limited_cooldown"),
        (None, "controller.status.auto_paused_rate_limited"),
    ],
)
def test_google_rate_limit_status_uses_only_a_bounded_snapshot(
    monkeypatch, cooldown_seconds, expected_key
):
    import cloudhime_ui

    monkeypatch.setattr(
        cloudhime_ui,
        "google_cooldown_remaining_seconds",
        lambda: cooldown_seconds,
    )
    controller = _rate_limit_controller()
    _configure_real_rate_limit_pause(controller, [])
    controller.pause_auto_scan = lambda **kwargs: Controller.pause_auto_scan(
        controller, **kwargs
    )

    Controller.on_scan_provider_rate_limited_for_generation(
        controller, 4, "google", True
    )
    Controller.on_scan_complete_for_generation(controller, 4, [("translated", 1, 2, 3, 4)])

    assert controller._set_status_text.call_args.args[0] == expected_key
    if cooldown_seconds is None:
        assert controller._set_status_text.call_args.kwargs == {}
    else:
        assert controller._set_status_text.call_args.kwargs == {"seconds": 0}


def test_stale_and_manual_google_rate_limits_do_not_read_local_cooldown(monkeypatch):
    import cloudhime_ui

    read_cooldown = Mock(return_value=30)
    monkeypatch.setattr(cloudhime_ui, "google_cooldown_remaining_seconds", read_cooldown)

    stale = _rate_limit_controller()
    Controller.on_scan_provider_rate_limited_for_generation(stale, 3, "google", True)
    manual = _rate_limit_controller(auto_interval=0)
    Controller.on_scan_provider_rate_limited_for_generation(manual, 4, "google", True)

    read_cooldown.assert_not_called()


def test_resource_path_resolves_bundled_assets():
    asset_path = Path(_resource_path("assets/bg_dark.png"))

    assert asset_path == (Path(__file__).resolve().parents[1] / "assets/bg_dark.png")
    assert asset_path.is_file()


def test_cloudhime_startup(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda paths: ({}, None), raising=False)
    monkeypatch.setattr(Controller, "save_settings", lambda self: True, raising=False)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None, raising=False)

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)

    window = Controller(overlay)
    qtbot.addWidget(window)

    assert overlay is not None
    assert window is not None

    overlay.show()
    window.show()
    assert window.isVisible()
    assert overlay.isVisible()

    window.close_app()
    qtbot.waitUntil(lambda: not window.isVisible() and not overlay.isVisible(), timeout=2000)


def test_windows_ocr_language_load_and_switch_are_independent(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr(
        "cloudhime_ui.load_settings_data",
        lambda paths: ({"windows_ocr_language": "zh-Hant-TW"}, None),
        raising=False,
    )
    monkeypatch.setattr(Controller, "save_settings", lambda self: True, raising=False)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None, raising=False)

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = Controller(overlay)
    qtbot.addWidget(controller)
    controller.trigger_scan_sequence = Mock()

    qtbot.waitUntil(lambda: controller.worker.windows_ocr_language == "zh-Hant-TW")
    assert controller.windows_ocr_language == "zh-Hant-TW"
    assert controller.settings_window is None
    assert controller.worker.translation_target_lang == localization.get_translation_target_lang("en")

    # The real settings UI exposes only Windows OCR source-language choices.
    controller.toggle_settings_window()
    window = controller.settings_window
    assert [window.cmb_windows_ocr_language.itemData(i) for i in range(window.cmb_windows_ocr_language.count())] == [
        "ja-JP", "zh-Hant-TW"
    ]
    controller.openai_enabled = True
    controller.worker.openai_enabled = True
    prior_target = controller.worker.translation_target_lang
    prior_generation = controller.scan_generation
    window.cmb_windows_ocr_language.setCurrentIndex(0)

    assert controller.windows_ocr_language == "ja-JP"
    assert controller.scan_generation == prior_generation + 1
    assert controller.last_scan_results == []
    assert controller.windows_ocr_language_status == "pending"
    assert window.lbl_windows_ocr_language_status.text() == localization.tr(
        "settings_windows_ocr_language.pending", controller.ui_language
    )
    assert controller.openai_enabled and controller.worker.openai_enabled
    assert controller.worker.translation_target_lang == prior_target
    # Changing an OCR setting must not silently start a network translation.
    controller.trigger_scan_sequence.assert_not_called()
    qtbot.waitUntil(lambda: controller.worker.windows_ocr_language == "ja-JP")

    unchanged_generation = controller.scan_generation
    assert not controller.set_windows_ocr_language("ja-JP")
    assert controller.scan_generation == unchanged_generation
    assert controller.trigger_scan_sequence.call_count == 0

    # A late status for the previously selected locale must not replace the
    # pending state for the current selection.
    assert not controller.on_windows_ocr_language_status("zh-Hant-TW", "zh-Hant-TW")
    assert controller.windows_ocr_language_status == "pending"
    assert controller.on_windows_ocr_language_status("ja-JP", "unknown-locale")
    assert controller.windows_ocr_language_status == "unverified"
    assert window.lbl_windows_ocr_language_status.text() == localization.tr(
        "settings_windows_ocr_language.unverified", controller.ui_language
    )
    assert controller.on_windows_ocr_language_status("ja-JP", "<script>alert(1)</script>")
    assert controller.windows_ocr_language_status == "unverified"
    assert controller.on_windows_ocr_language_status("ja-JP", "ja")
    assert controller.windows_ocr_language_status == "actual"
    assert "ja" in window.lbl_windows_ocr_language_status.text()
    assert controller.on_windows_ocr_language_status("ja-JP", "en-US")
    assert controller.windows_ocr_language_status == "fallback"
    assert "en-US" in window.lbl_windows_ocr_language_status.text()
    assert controller.on_windows_ocr_language_status("ja-JP", "zh-Hant-TW")
    assert controller.windows_ocr_language_status == "fallback"
    assert "zh-Hant-TW" in window.lbl_windows_ocr_language_status.text()
    assert controller.windows_ocr_effective_language == "zh-Hant-TW"

    controller.close_app()
    qtbot.waitUntil(lambda: not controller.isVisible() and not overlay.isVisible(), timeout=2000)


def test_ocr_backend_reload_waits_for_active_scan_and_persists_desired_chain(
    qtbot, monkeypatch
):
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.register_hotkey",
        lambda self, hwnd: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey",
        lambda self, hwnd: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_ui.load_settings_data",
        lambda _paths: ({"ocr_backend_chain": ["windows"]}, None),
        raising=False,
    )
    saved_chains = []
    monkeypatch.setattr(
        Controller,
        "save_settings",
        lambda self: saved_chains.append(
            self.get_settings_payload()["ocr_backend_chain"]
        ) or True,
        raising=False,
    )
    monkeypatch.setattr(
        "PySide6.QtWidgets.QApplication.quit",
        lambda *args, **kwargs: None,
        raising=False,
    )

    reload_events = []

    def fake_discover_backends(chain):
        reload_events.append((list(chain or []), threading.get_ident()))
        return []

    monkeypatch.setattr(
        "cloudhime_workers.discover_backends", fake_discover_backends
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = Controller(overlay)
    qtbot.addWidget(controller)
    controller.trigger_scan_sequence = Mock()
    worker = controller.worker
    scan_entered = threading.Event()
    release_scan = threading.Event()

    try:
        qtbot.waitUntil(
            lambda: (
                worker.ocr_backend_chain == ["windows"]
                and bool(reload_events)
                and reload_events[-1][0] == ["windows"]
            ),
            timeout=2000,
        )
        assert reload_events[-1][1] != threading.get_ident()
        reload_events.clear()
        saved_chains.clear()

        def blocked_scan():
            scan_entered.set()
            if not release_scan.wait(timeout=3):
                raise AssertionError("test scan barrier was not released")

        worker._run_scan_once = blocked_scan
        controller.request_scan.emit()
        assert scan_entered.wait(timeout=2)

        desired_chain = ["windows", "tesseract"]
        controller.set_ocr_backend_chain(desired_chain)

        # The controller and persistence view update synchronously, while the
        # worker-owned backend state waits behind the active scan's Qt slot.
        assert controller.get_ocr_backend_chain() == desired_chain
        assert controller.get_settings_payload()["ocr_backend_chain"] == desired_chain
        assert saved_chains == [desired_chain]
        assert worker.ocr_backend_chain == ["windows"]
        assert reload_events == []

        release_scan.set()
        qtbot.waitUntil(
            lambda: (
                worker.ocr_backend_chain == desired_chain
                and bool(reload_events)
                and reload_events[-1][0] == desired_chain
            ),
            timeout=2000,
        )
        assert reload_events[-1][0] == desired_chain
        assert reload_events[-1][1] != threading.get_ident()
        assert controller.ocr_thread.isRunning()
    finally:
        release_scan.set()
        controller.close_app()
        qtbot.waitUntil(
            lambda: not controller.isVisible() and not overlay.isVisible(),
            timeout=3000,
        )


def _make_backend_reload_status_controller(
    qtbot, monkeypatch, discover_backends, backend_chain=("windows",)
):
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.register_hotkey",
        lambda self, hwnd: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey",
        lambda self, hwnd: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_ui.load_settings_data",
        lambda _paths: ({"ocr_backend_chain": list(backend_chain)}, None),
        raising=False,
    )
    monkeypatch.setattr(Controller, "save_settings", lambda _self: True, raising=False)
    monkeypatch.setattr(
        "PySide6.QtWidgets.QApplication.quit",
        lambda *args, **kwargs: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_workers.discover_backends", discover_backends
    )

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = Controller(overlay)
    qtbot.addWidget(controller)
    qtbot.waitUntil(
        lambda: controller.worker.ocr_backend_chain == list(backend_chain),
        timeout=2000,
    )
    messages = []
    controller._set_status_message = lambda text: messages.append(
        (threading.get_ident(), text)
    )
    return controller, overlay, messages


def test_backend_install_finish_retries_partial_same_chain_on_worker_thread(
    qtbot, monkeypatch
):
    from ocr_backend_panel import OcrBackendSettingsPanel

    chain = ["windows", "tesseract"]
    install_ready = False
    discovery_calls = []
    windows_backend = SimpleNamespace(name="windows")
    tesseract_backend = SimpleNamespace(name="tesseract")

    def discover(requested_chain):
        discovery_calls.append(list(requested_chain))
        if "tesseract" in requested_chain and install_ready:
            return [windows_backend, tesseract_backend]
        return [windows_backend]

    controller, overlay, _messages = _make_backend_reload_status_controller(
        qtbot,
        monkeypatch,
        discover,
        backend_chain=chain,
    )
    panel = OcrBackendSettingsPanel(controller)
    qtbot.addWidget(panel)
    panel._cache_backend_state = lambda _name: SimpleNamespace(
        available=True, detail="Ready"
    )
    panel._busy_backend = "tesseract"
    panel._install_jobs["tesseract"] = (None, None)

    try:
        qtbot.waitUntil(
            lambda: [
                backend.name for backend in controller.worker.ocr_backends
            ] == ["windows"],
            timeout=2000,
        )
        initial_generation = controller.worker._ocr_backend_reload_generation
        initial_discovery_count = len(discovery_calls)
        install_ready = True

        # The install callback re-submits the already-selected chain. Its
        # queued worker reload must retry a chain that was only partially found.
        panel._on_install_finished("tesseract", True, "")
        qtbot.waitUntil(
            lambda: [
                backend.name for backend in controller.worker.ocr_backends
            ] == ["windows", "tesseract"],
            timeout=2000,
        )

        assert controller.get_ocr_backend_chain() == chain
        assert controller.worker.ocr_backend_chain == chain
        assert controller.worker._ocr_backend_reload_generation == initial_generation + 1
        assert discovery_calls[initial_discovery_count:] == [chain]
    finally:
        controller.close_app()
        qtbot.waitUntil(
            lambda: not controller.isVisible() and not overlay.isVisible(),
            timeout=3000,
        )


def test_current_ocr_backend_reload_failure_is_queued_localized_and_safe(
    qtbot, monkeypatch
):
    def discover(chain):
        if "tesseract" in chain:
            raise RuntimeError("sensitive raw diagnostic")
        return [SimpleNamespace(name="windows")]

    controller, overlay, messages = _make_backend_reload_status_controller(
        qtbot, monkeypatch, discover
    )
    main_thread_id = threading.get_ident()
    old_worker_chain = list(controller.worker.ocr_backend_chain)
    desired_chain = ["windows", "tesseract"]

    try:
        controller.set_ocr_backend_chain(desired_chain)
        qtbot.waitUntil(lambda: bool(messages), timeout=2000)

        assert messages == [
            (
                main_thread_id,
                localization.tr(
                    "controller.status.ocr_backend_reload_failed",
                    controller.ui_language,
                ),
            )
        ]
        assert "sensitive raw diagnostic" not in messages[0][1]
        assert controller.get_ocr_backend_chain() == desired_chain
        assert controller.worker.ocr_backend_chain == old_worker_chain
    finally:
        controller.close_app()
        qtbot.waitUntil(
            lambda: not controller.isVisible() and not overlay.isVisible(),
            timeout=3000,
        )


def test_stale_ocr_backend_failure_is_ignored_after_aba_chain_change(
    qtbot, monkeypatch
):
    first_a_started = threading.Event()
    release_first_a = threading.Event()
    a_attempts = 0

    def discover(chain):
        nonlocal a_attempts
        if chain == ["windows", "tesseract"]:
            a_attempts += 1
            if a_attempts == 1:
                first_a_started.set()
                assert release_first_a.wait(timeout=3)
                raise RuntimeError("stale raw diagnostic")
            return [SimpleNamespace(name="windows")]
        if chain == ["windows", "rapidocr"]:
            return [
                SimpleNamespace(name="windows"),
                SimpleNamespace(name="rapidocr"),
            ]
        return [SimpleNamespace(name="windows")]

    controller, overlay, messages = _make_backend_reload_status_controller(
        qtbot, monkeypatch, discover
    )
    main_thread_id = threading.get_ident()
    chain_a = ["windows", "tesseract"]
    chain_b = ["windows", "rapidocr"]

    try:
        controller.set_ocr_backend_chain(chain_a)
        assert first_a_started.wait(timeout=2)
        first_request_id = controller._ocr_backend_chain_request_id

        controller.set_ocr_backend_chain(chain_b)
        controller.set_ocr_backend_chain(chain_a)
        latest_request_id = controller._ocr_backend_chain_request_id
        assert latest_request_id == first_request_id + 2
        assert controller.get_ocr_backend_chain() == chain_a

        release_first_a.set()
        qtbot.waitUntil(
            lambda: (
                controller.worker.ocr_backend_chain == chain_a
                and bool(messages)
            ),
            timeout=3000,
        )

        assert messages == [
            (
                main_thread_id,
                localization.tr(
                    "controller.status.ocr_backend_partial",
                    controller.ui_language,
                ),
            )
        ]
        assert "stale raw diagnostic" not in messages[0][1]
        current_status = controller._localized_status
        assert not controller.on_ocr_backend_chain_reload_finished(
            first_request_id, chain_a, "loaded"
        )
        assert controller._localized_status == current_status
    finally:
        release_first_a.set()
        controller.close_app()
        qtbot.waitUntil(
            lambda: not controller.isVisible() and not overlay.isVisible(),
            timeout=3000,
        )


def test_loaded_backend_response_clears_only_current_ocr_status(
    qtbot, monkeypatch
):
    def discover(chain):
        if "rapidocr" in chain:
            return [
                SimpleNamespace(name="windows"),
                SimpleNamespace(name="rapidocr"),
            ]
        return [SimpleNamespace(name="windows")]

    controller, overlay, messages = _make_backend_reload_status_controller(
        qtbot, monkeypatch, discover
    )
    desired_chain = ["windows", "rapidocr"]

    try:
        controller._set_status_text("controller.status.ocr_backend_partial")
        assert controller._localized_status[0] == "controller.status.ocr_backend_partial"

        controller.set_ocr_backend_chain(desired_chain)
        qtbot.waitUntil(
            lambda: (
                controller.worker.ocr_backend_chain == desired_chain
                and controller._localized_status is not None
                and controller._localized_status[0] == "controller.status.ready"
            ),
            timeout=2000,
        )
        assert messages[-1][1] == controller._tr("controller.status.ready")

        controller._set_status_text("controller.status.immediate_scanning")
        scanning_status = controller._localized_status
        request_id = controller._ocr_backend_chain_request_id
        assert not controller.on_ocr_backend_chain_reload_finished(
            request_id, desired_chain, "loaded"
        )
        assert controller._localized_status == scanning_status
        assert messages[-1][1] == scanning_status[3]
    finally:
        controller.close_app()
        qtbot.waitUntil(
            lambda: not controller.isVisible() and not overlay.isVisible(),
            timeout=3000,
        )


def test_ocr_backend_reload_status_copy_is_localized_for_all_languages():
    expected_failure = {
        "en": "The new OCR engine could not be loaded; the previous settings remain active.",
        "ja": "新しい OCR エンジンを読み込めませんでした。以前の設定を引き続き使用します。",
        "zh-TW": "新 OCR 引擎載入失敗，仍使用原設定。",
    }
    expected_partial = {
        "en": "Some selected OCR engines are unavailable; using the engines that loaded.",
        "ja": "選択した OCR エンジンの一部を利用できません。読み込めたエンジンを使用します。",
        "zh-TW": "所選 OCR 引擎未全部載入，將使用可用引擎。",
    }

    for language in localization.SUPPORTED_UI_LANGUAGES:
        assert localization.tr(
            "controller.status.ocr_backend_reload_failed", language
        ) == expected_failure[language]
        assert localization.tr(
            "controller.status.ocr_backend_partial", language
        ) == expected_partial[language]


def test_windows_ocr_status_copy_is_localized_for_all_ui_languages():
    for language in localization.SUPPORTED_UI_LANGUAGES:
        pending = localization.tr("settings_windows_ocr_language.pending", language)
        actual = localization.tr(
            "settings_windows_ocr_language.actual",
            language,
            actual_language="Japanese",
        )
        unverified = localization.tr(
            "settings_windows_ocr_language.unverified", language
        )
        assert pending and actual and "Japanese" in actual and unverified


def test_controller_main_controls_match_available_actions(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None)
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda paths: ({}, None))
    monkeypatch.setattr(Controller, "save_settings", lambda self: True)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    window = Controller(overlay)
    qtbot.addWidget(window)
    window.show()

    assert not window.btn_close.icon().isNull()
    assert window.btn_hotkey.text() == "~"
    assert window.btn_hotkey.isHidden()
    assert window.btn_now.toolTip() == window.btn_hotkey.toolTip()

    interval_index = window.cmb_scan_interval.findData(30)
    window.cmb_scan_interval.setCurrentIndex(interval_index)
    assert window.random_scan_center_seconds == 30
    assert window.cmb_scan_interval.currentData() == 30

    window.btn_30.click()
    assert window.btn_30.isChecked()
    assert window.btn_30.text().startswith("● ")
    assert window.current_auto_interval == 30_000
    assert window.scan_in_progress
    assert not window.auto_timer.isActive()
    window.cmb_scan_interval.setCurrentIndex(window.cmb_scan_interval.findData(60))
    assert window.current_auto_interval == 60_000
    assert not window.auto_timer.isActive()
    window.on_scan_complete([])
    assert window.auto_timer.isActive()
    window.btn_30.click()
    assert not window.btn_30.isChecked()
    assert window.btn_30.text().startswith("○ ")
    assert window.current_auto_interval == 0
    assert not window.auto_timer.isActive()

    window.on_random_scan_settings_changed(23, 20)
    assert window.cmb_scan_interval.currentData() == 23
    window.set_ui_language("ja", persist=False)
    assert window.btn_30.text().startswith("○ 自動スキャン")
    assert window.cmb_scan_interval.currentText() == "約 23 秒"
    window.btn_stop.click()
    assert window.btn_30.text() == "○ 自動スキャン"

    window.close_app()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=2000)


def test_cloudhime_startup_loads_local_multimodal_settings(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr(
        "cloudhime_ui.load_settings_data",
        lambda paths: (
            {
                "local_multimodal_enabled": True,
                "local_multimodal_base_url": "http://localhost:11434/v1",
                "local_multimodal_model": "vision-local",
                "local_multimodal_timeout_seconds": 45,
            },
            None,
        ),
        raising=False,
    )
    monkeypatch.setattr(Controller, "save_settings", lambda self: True, raising=False)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None, raising=False)

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    window = Controller(overlay)
    qtbot.addWidget(window)

    assert window.local_multimodal_enabled is True
    assert window.local_multimodal_base_url == "http://localhost:11434/v1"
    assert window.local_multimodal_model == "vision-local"
    assert window.local_multimodal_timeout_seconds == 45
    assert window.worker.local_multimodal_enabled is True
    assert window.worker.local_multimodal_base_url == "http://localhost:11434/v1"
    assert window.worker.local_multimodal_model == "vision-local"
    assert window.worker.local_multimodal_timeout_seconds == 45

    window.close_app()
    qtbot.waitUntil(lambda: not window.isVisible() and not overlay.isVisible(), timeout=2000)


def test_controller_settings_payload_includes_local_multimodal_config():
    controller = Controller.__new__(Controller)
    controller.worker = SimpleNamespace(
        gemma_model="gemma-3-4b-it-local",
        use_gemma_translation=True,
        auto_threshold_enabled=True,
        gemma_auto_switch_enabled=False,
        google_api_key="",
        ocr_backend_chain=["windows"],
        binary_threshold=100,
        local_multimodal_enabled=True,
        local_multimodal_base_url="http://localhost:11434/v1",
        local_multimodal_model="vision-local",
        local_multimodal_timeout_seconds=45,
    )
    controller.gemma_prompt = "prompt"
    controller.screenshot_gemma_prompt = "screenshot prompt"
    controller.auto_threshold_refresh_minutes = 10
    controller.google_ocr_enabled = False
    controller.random_scan_center_seconds = 10
    controller.random_scan_jitter_percent = 20
    controller.region_pass_through = False
    controller.region_render_mode = "bubble"
    controller.region_relief_offset_x = 0
    controller.region_relief_offset_y = 0
    controller.region_relief_font_pt = 18
    controller.region_frame_opacity = 40
    controller.scan_mode = "fullscreen"
    controller.selected_region = None
    controller.is_dark_mode = False
    controller.theme_mode = "light"
    controller.ui_language = "zh-TW"

    payload = Controller.get_settings_payload(controller)

    assert payload["local_multimodal_enabled"] is True
    assert payload["local_multimodal_base_url"] == "http://localhost:11434/v1"
    assert payload["local_multimodal_model"] == "vision-local"
    assert payload["local_multimodal_timeout_seconds"] == 45


def test_controller_provider_metadata_payload_excludes_all_secret_slots():
    controller = Controller.__new__(Controller)
    controller.worker = SimpleNamespace(
        gemma_model="gemma-3-4b-it-local",
        use_gemma_translation=False,
        auto_threshold_enabled=False,
        gemma_auto_switch_enabled=False,
        google_api_key="primary-secret",
        ocr_backend_chain=["windows"],
        binary_threshold=100,
    )
    controller.gemma_prompt = "prompt"
    controller.screenshot_gemma_prompt = "screenshot"
    controller.auto_threshold_refresh_minutes = 10
    controller.google_ocr_enabled = False
    controller.random_scan_center_seconds = 10
    controller.random_scan_jitter_percent = 20
    controller.region_pass_through = False
    controller.region_render_mode = "bubble"
    controller.region_relief_offset_x = 0
    controller.region_relief_offset_y = 0
    controller.region_relief_font_pt = 18
    controller.region_frame_opacity = 40
    controller.scan_mode = "fullscreen"
    controller.selected_region = None
    controller.is_dark_mode = False
    controller.theme_mode = "light"
    controller.ui_language = "zh-TW"
    controller.online_gemma_enabled = True
    controller.google_api_key = "primary-secret"
    controller.openai_enabled = True
    controller.openai_reasoning_effort = "none"
    controller.openai_timeout_seconds = 30
    controller.provider_chain = ["gemma", "openai"]

    payload = Controller.get_settings_payload(controller)

    assert payload["schema_version"] == 7
    assert "google_api_key_slots" not in payload
    assert "primary-secret" not in json.dumps(payload)
    assert "openai_api_key" not in payload


def test_controller_applies_single_google_credential():
    calls = []
    controller = Controller.__new__(Controller)
    controller.worker = SimpleNamespace(
        set_google_api_key=lambda value: calls.append(value)
    )
    controller.google_api_key = "single-secret"

    Controller._apply_google_credentials_to_worker(controller)

    assert calls == ["single-secret"]


def test_controller_select_translation_provider_commits_expected_route():
    def make_controller(*, openai_api_key=""):
        calls = []
        controller = Controller.__new__(Controller)
        controller.openai_api_key = openai_api_key
        controller.provider_chain = ["gemma", "google"]
        controller.worker = SimpleNamespace(
            google_api_key="test-google-key",
            gemma_model="gemma-test",
            set_provider_chain=lambda chain: calls.append(("chain", list(chain))),
            set_gemma_enabled=lambda enabled: calls.append(("gemma_enabled", enabled)),
        )
        controller._advance_scan_generation = lambda **kwargs: calls.append(
            ("invalidate", kwargs)
        )
        controller.toggle_ai_translation = Controller.toggle_ai_translation.__get__(
            controller, Controller
        )
        controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda text: calls.append(("status", text)))
        controller.btn_ai_mode = SimpleNamespace(
            isChecked=lambda: False,
            blockSignals=lambda _blocked: None,
            setChecked=lambda checked: calls.append(("ai_mode", checked)),
        )
        controller.settings_window = None
        controller.cmb_ai_model = SimpleNamespace(currentText=lambda: "Gemma test")
        controller.update_gemma_rate_indicator = lambda: calls.append(("rate",))
        controller.schedule_save_settings = lambda: calls.append(("save",))
        return controller, calls

    controller, calls = make_controller()
    assert Controller.select_translation_provider(controller, "luna") is False
    assert controller.provider_chain == ["gemma", "google"]
    assert calls == []

    controller, calls = make_controller(openai_api_key="test-openai-key")
    assert Controller.select_translation_provider(controller, "luna") is True
    assert controller.provider_chain == ["openai"]
    assert ("chain", ["openai"]) in calls
    assert ("gemma_enabled", True) in calls

    controller, calls = make_controller(openai_api_key="test-openai-key")
    assert Controller.select_translation_provider(controller, "google") is True
    assert controller.provider_chain == ["google"]
    assert ("chain", ["google"]) in calls
    assert ("gemma_enabled", False) in calls


def test_explicit_missing_key_route_requests_setup_but_google_does_not():
    controller = SimpleNamespace(
        worker=SimpleNamespace(use_gemma_translation=True, google_api_key="", gemma_model="gemma-4-31b-it"),
        openai_api_key="", provider_chain=["openai"],
    )
    assert Controller._required_provider_setup(controller) == "luna"
    controller.provider_chain = ["gemma", "google"]
    assert Controller._required_provider_setup(controller) == "online_gemma"
    controller.worker.gemma_model = "gemma-3-4b-it-local"
    assert Controller._required_provider_setup(controller) is None
    controller.provider_chain = ["google"]
    assert Controller._required_provider_setup(controller) is None


def test_scan_actions_stop_when_setup_is_required():
    controller = SimpleNamespace(_open_required_provider_setup=lambda: True)
    Controller.on_immediate_click(controller)
    Controller.start_auto_scan(controller)


def test_settings_revamp_tabs_preserve_model_route(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda paths: ({}, None), raising=False)
    monkeypatch.setattr(Controller, "save_settings", lambda self: True, raising=False)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None, raising=False)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = Controller(overlay)
    qtbot.addWidget(controller)
    controller.toggle_settings_window()
    settings = controller.settings_window
    settings.show()
    assert settings.minimumWidth() == 760
    assert settings.minimumHeight() == 520
    assert settings.settings_tabs.count() == 4
    assert settings.settings_pages.count() == 4

    panel = settings.translation_panel
    initial_worker_model = controller.worker.gemma_model
    initial_panel_model = panel.cmb_ai_model.currentData()
    for index in range(settings.settings_tabs.count()):
        settings.settings_tabs.setCurrentIndex(index)
        qtbot.wait(5)
        assert settings.settings_pages.currentIndex() == index
        assert controller.worker.gemma_model == initial_worker_model
        assert panel.cmb_ai_model.currentData() == initial_panel_model

    assert settings.settings_pages.widget(0).isAncestorOf(panel)
    capture_page = settings.settings_pages.widget(1)
    assert all(
        capture_page.isAncestorOf(control)
        for control in (settings.card_ocr, settings.card_region_render, settings.card_relief)
    )
    controller.close_app()


def test_real_controller_ai_mode_defaults_to_local_gemma_without_key(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None, raising=False)
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda paths: ({}, None), raising=False)
    monkeypatch.setattr("cloudhime_ui.SecretStore.get", lambda self: "", raising=False)
    monkeypatch.setattr("cloudhime_ui.SecretStore.legacy_sources_disabled", lambda self: True, raising=False)
    monkeypatch.delenv("CLOUDHIME_GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(Controller, "save_settings", lambda self: True, raising=False)
    monkeypatch.setattr("cloudhime_workers.OCRWorker.request_local_vision_start", lambda self: None, raising=False)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None, raising=False)

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = Controller(overlay)
    qtbot.addWidget(controller)
    controller.toggle_settings_window()
    settings = controller.settings_window
    panel = settings.translation_panel

    assert not controller.worker.google_api_key
    assert controller.worker.gemma_model != "gemma-3-4b-it-local"

    panel.btn_translate_ai.click()
    qtbot.wait(100)

    assert controller.worker.gemma_model == "gemma-3-4b-it-local"
    assert controller.worker.use_gemma_translation
    assert controller.btn_ai_mode.isChecked()
    assert panel.btn_translate_ai.isChecked()
    assert panel.cmb_ai_model.currentData() == "gemma-3-4b-it-local"
    controller.close_app()


def test_controller_local_gemma_tuning_schedules_save():
    controller = Controller.__new__(Controller)
    calls = []
    controller.worker = SimpleNamespace(
        set_local_gemma_params=lambda temperature, repeat_penalty: calls.append(
            (temperature, repeat_penalty)
        )
    )
    controller.local_gemma_repeat_penalty = 1.15
    controller.save_count = 0
    controller.schedule_save_settings = lambda: setattr(controller, "save_count", controller.save_count + 1)

    Controller.on_local_gemma_temp_changed(controller, 0.3)

    assert calls == [(0.3, 1.15)]
    assert controller.save_count == 1


def test_controller_local_multimodal_toggle_pushes_complete_config():
    controller = Controller.__new__(Controller)
    calls = []
    controller.worker = SimpleNamespace(
        set_local_multimodal_config=lambda **config: calls.append(config)
    )
    controller.local_multimodal_base_url = "http://localhost:11434/v1"
    controller.local_multimodal_model = "vision-local"
    controller.local_multimodal_timeout_seconds = 45
    controller.save_count = 0
    controller.schedule_save_settings = lambda: setattr(controller, "save_count", controller.save_count + 1)

    Controller.on_local_multimodal_enabled_changed(controller, True)

    assert controller.local_multimodal_enabled is True
    assert calls == [{
        "enabled": True,
        "base_url": "http://localhost:11434/v1",
        "model_name": "vision-local",
        "timeout_seconds": 45,
        "cpu_only": False,
    }]
    assert controller.save_count == 1


@pytest.mark.parametrize("state, detail, expected_label, expected_progress, indeterminate", [
    ("starting", "", "Loading Gemma Vision", 0, True),
    ("progress", "85|warming_up", "Warming up model 85%", 85, False),
])
def test_local_vision_status_survives_local_indicator_tick_when_multimodal_is_configured(qtbot, state, detail, expected_label, expected_progress, indeterminate):
    controller = Controller.__new__(Controller)
    controller.provider_chain = ["local_multimodal"]
    controller.local_multimodal_enabled = True
    controller.local_model_state = "stopped"
    controller.theme_mode = "light"
    controller.ui_language = "en"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda _text: None)
    controller._refresh_translation_provider_health = lambda: None
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        gemma_model="gemma-3-4b-it-local",
        prune_gemma_call_timestamps=lambda: None,
        has_multimodal_ai=lambda: False,
    )
    Controller.on_local_vision_status(controller, state, detail)

    Controller.update_gemma_rate_indicator(controller)

    assert controller.charge_bar.label == expected_label
    assert controller.charge_bar.progress == expected_progress
    assert controller.charge_bar.indeterminate is indeterminate


def test_local_text_gemma_indicator_keeps_local_label(qtbot):
    controller = Controller.__new__(Controller)
    controller.provider_chain = ["local_multimodal"]
    controller.local_model_state = "stopped"
    controller.theme_mode = "light"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        gemma_model="gemma-3-4b-it-local",
        prune_gemma_call_timestamps=lambda: None,
        has_multimodal_ai=lambda: False,
    )

    Controller.update_gemma_rate_indicator(controller)

    assert controller.charge_bar.label == "Local Gemma3"
    assert controller.charge_bar.progress == 0


@pytest.mark.parametrize("notify_status", [True, False])
def test_local_vision_stopped_status_survives_local_indicator_tick(qtbot, notify_status):
    controller = Controller.__new__(Controller)
    controller.provider_chain = ["local_multimodal"]
    controller.local_multimodal_enabled = True
    controller.local_model_state = "stopped"
    controller.theme_mode = "light"
    controller.ui_language = "en"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda _text: None)
    controller._refresh_translation_provider_health = lambda: None
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        gemma_model="gemma-3-4b-it-local",
        prune_gemma_call_timestamps=lambda: None,
        has_multimodal_ai=lambda: False,
    )
    if notify_status:
        Controller.on_local_vision_status(controller, "stopped", "")
    else:
        controller.local_vision_state = "stopped"
        controller.charge_bar.set_progress(0, "Google")

    Controller.update_gemma_rate_indicator(controller)

    assert controller.charge_bar.label == "Vision stopped"
    assert controller.charge_bar.progress == 0


def test_local_text_gemma_indicator_preserves_loading_marquee(qtbot):
    controller = Controller.__new__(Controller)
    controller.provider_chain = ["local_multimodal"]
    controller.theme_mode = "light"
    controller.ui_language = "en"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda _text: None)
    controller._refresh_translation_provider_health = lambda: None
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        gemma_model="gemma-3-4b-it-local",
        prune_gemma_call_timestamps=lambda: None,
        has_multimodal_ai=lambda: False,
    )
    Controller.on_local_model_status(controller, "loading", "")

    Controller.update_gemma_rate_indicator(controller)

    assert controller.charge_bar.indeterminate is True
    assert controller.charge_bar.label == "Loading Local Gemma3"


def test_local_text_gemma_indicator_preserves_ready_progress(qtbot):
    controller = Controller.__new__(Controller)
    controller.provider_chain = ["local_multimodal"]
    controller.theme_mode = "light"
    controller.ui_language = "en"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda _text: None)
    controller._refresh_translation_provider_health = lambda: None
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        gemma_model="gemma-3-4b-it-local",
        prune_gemma_call_timestamps=lambda: None,
        has_multimodal_ai=lambda: False,
    )
    Controller.on_local_model_status(controller, "ready", "")

    Controller.update_gemma_rate_indicator(controller)

    assert controller.charge_bar.progress == 100
    assert controller.charge_bar.label == "Local Gemma3 is ready"


def test_status_charge_bar_indeterminate_starts_and_stops(qtbot):
    bar = StatusChargeBar()
    qtbot.addWidget(bar)

    bar.set_indeterminate(True, "載入中")

    assert bar.indeterminate is True
    assert bar._animation_timer.isActive() is True

    bar.set_progress(100, "完成")

    assert bar.indeterminate is False
    assert bar._animation_timer.isActive() is False


def test_controller_local_model_loading_uses_indeterminate_charge_bar(qtbot):
    controller = Controller.__new__(Controller)
    controller.ui_language = "zh-TW"
    controller.theme_mode = "light"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    messages = []
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda text: messages.append(text))
    health_refreshes = []
    controller._refresh_translation_provider_health = lambda: health_refreshes.append(True)

    Controller.on_local_model_status(controller, "loading", "")

    assert controller.local_model_state == "loading"
    assert controller.charge_bar.indeterminate is True
    assert "Local Gemma3" in controller.charge_bar.label
    assert messages
    assert health_refreshes == [True]


def test_controller_local_vision_states_update_ui(qtbot):
    controller = Controller.__new__(Controller)
    controller.ui_language = "zh-TW"
    controller.theme_mode = "light"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    messages = []
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda text: messages.append(text))
    health_refreshes = []
    controller._refresh_translation_provider_health = lambda: health_refreshes.append(True)

    Controller.on_local_vision_status(controller, "starting", "")
    assert controller.charge_bar.indeterminate is True
    assert messages[-1].startswith("正在準備內嵌多模態引擎")

    Controller.on_local_vision_status(controller, "progress", "85|warming_up")
    assert controller.charge_bar.indeterminate is False
    assert controller.charge_bar.progress == 85
    assert "模型暖身中" in controller.charge_bar.label
    assert messages[-1].startswith("模型暖身中")
    assert "85%" in messages[-1]

    Controller.on_local_vision_status(controller, "ready", "")
    assert controller.charge_bar.indeterminate is False
    assert controller.charge_bar.progress == 100
    assert "Gemma Vision" in messages[-1]
    assert "就緒" in messages[-1]

    Controller.on_local_vision_status(controller, "missing", "path/to/model")
    assert controller.charge_bar.progress == 0
    assert "找不到內嵌多模態模型檔案" in messages[-1]
    assert "path/to/model" not in messages[-1]
    assert "下載" in messages[-1]

    Controller.on_local_vision_status(controller, "stopped", "")
    assert controller.charge_bar.progress == 0
    assert "多模態伺服器" in messages[-1]
    assert "停止" in messages[-1]
    colors = build_charge_bar_colors(resolve_theme("light"), "off")
    assert controller.charge_bar.fill_color == controller.charge_bar._parse_color(colors["fill_color"])
    assert len(health_refreshes) == 5


@pytest.mark.parametrize("language, label, heading", [
    ("zh-TW", "缺少 Vision 執行元件", "找不到內嵌多模態執行元件"),
    ("en", "Vision runtime missing", "Embedded multimodal runtime files were not found"),
    ("ja", "Vision ランタイムが見つかりません", "組み込みマルチモーダルランタイムが見つかりません"),
])
def test_missing_vision_runtime_does_not_ask_for_model_files(qtbot, language, label, heading):
    controller = Controller.__new__(Controller)
    controller.ui_language = language
    controller.theme_mode = "light"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    messages = []
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=messages.append)
    controller._refresh_translation_provider_health = lambda: None
    Controller.on_local_vision_status(controller, "missing", "PRIVATE_PATH/runtime/llama-server.exe")
    assert controller.charge_bar.label == label
    assert heading in messages[-1]
    assert "PRIVATE_PATH" not in messages[-1]


def test_controller_local_vision_download_status_is_localized(qtbot):
    for language, expected in (
        ("zh-TW", "下載 Gemma 模型"),
        ("en", "Downloading Gemma model"),
        ("ja", "Gemma モデルをダウンロード中"),
    ):
        controller = Controller.__new__(Controller)
        controller.ui_language = language
        controller.theme_mode = "light"
        controller.charge_bar = StatusChargeBar()
        qtbot.addWidget(controller.charge_bar)
        messages = []
        controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=lambda text: messages.append(text))

        Controller.on_local_vision_status(controller, "progress", "40|downloading")

        assert controller.charge_bar.progress == 40
        assert expected in controller.charge_bar.label
        assert expected in messages[-1]


def test_ui_language_sets_persistent_locale_and_matching_translation_target(qtbot):
    targets = []
    saves = []
    controller = Controller.__new__(Controller)
    controller.ui_language = "en"
    controller.worker = SimpleNamespace(set_translation_target_lang=targets.append)
    controller.settings_window = None
    controller.schedule_save_settings = lambda: saves.append(True)

    Controller.set_ui_language(controller, "ja-JP", refresh=False)
    assert controller.get_ui_language() == "ja"
    assert targets[-1] == "ja"
    assert saves == [True]

    Controller.set_ui_language(controller, "zh-TW", refresh=False)
    assert targets[-1] == "zh-TW"
    assert saves == [True, True]


def test_api_key_uses_encrypted_store_and_does_not_write_plaintext_env(monkeypatch, tmp_path):
    import cloudhime_ui

    class FakeLineEdit:
        def __init__(self):
            self.value = ""

        def text(self):
            return self.value

        def blockSignals(self, _blocked):
            return None

        def setText(self, value):
            self.value = value

    class FakeSecretStore:
        def __init__(self):
            self.value = None

        def set(self, value):
            self.value = value

        def delete(self):
            self.value = None

        def mark_legacy_sources_disabled(self):
            self.legacy_sources_disabled = True

    store = FakeSecretStore()
    env_path = tmp_path / "CloudHime" / ".env"
    monkeypatch.setattr(cloudhime_ui, "APPDATA_ENV_PATH", str(env_path))

    controller = Controller.__new__(Controller)
    controller.secret_store = store
    controller.worker = SimpleNamespace(
        google_api_key="",
        use_gemma_translation=False,
        set_google_api_key=lambda value: setattr(controller.worker, "google_api_key", value),
    )
    controller.input_api_key = FakeLineEdit()
    controller.settings_window = None
    controller.schedule_save_settings = lambda: None
    controller.toggle_ai_translation = lambda _enabled: None

    Controller.on_api_key_changed(controller, "secret-key")
    assert store.value is None
    assert not env_path.exists()
    Controller._persist_pending_api_key(controller)
    assert store.value == "secret-key"
    assert store.legacy_sources_disabled is True
    assert controller.worker.google_api_key == "secret-key"


@pytest.mark.parametrize("provider", ["Google", "Luna"])
def test_failed_key_save_stays_pending_and_visible_until_retry(provider):
    from cloudhime_ui import SecretStoreError

    class FailingStore:
        fail = True

        def set(self, value):
            if self.fail:
                raise SecretStoreError("private failure")
            self.value = value

        def mark_legacy_sources_disabled(self):
            pass

    store = FailingStore()
    label = SimpleNamespace(text_value="", setText=lambda text: setattr(label, "text_value", text), text=lambda: label.text_value)
    panel = SimpleNamespace(warning="", set_key_save_warning=lambda text: setattr(panel, "warning", text))
    controller = Controller.__new__(Controller)
    controller.ui_language = "en"
    controller.lbl_status = label
    controller.settings_window = SimpleNamespace(translation_panel=panel)
    if provider == "Google":
        controller.secret_store = store
        controller.pending_api_key = "private-key"
        persist = Controller._persist_pending_api_key
        pending_attr = "pending_api_key"
    else:
        controller.openai_secret_store = store
        controller.pending_openai_api_key = "private-key"
        persist = Controller._persist_pending_openai_api_key
        pending_attr = "pending_openai_api_key"

    assert persist(controller) is False
    assert getattr(controller, pending_attr) == "private-key"
    assert provider in panel.warning
    assert "Could not save" in label.text_value
    assert "private-key" not in panel.warning

    store.fail = False
    assert persist(controller) is True
    assert store.value == "private-key"
    assert getattr(controller, pending_attr) is None
    assert panel.warning == ""


def test_close_stays_open_when_key_save_fails(monkeypatch):
    import cloudhime_ui

    controller = Controller.__new__(Controller)
    controller.cancel_knowledge_research = Mock()
    controller.knowledge_build_worker = None
    controller._persist_pending_api_key = Mock(return_value=False)
    controller._persist_pending_openai_api_key = Mock(return_value=True)
    controller.save_settings = Mock()
    controller._tr = lambda key, **_kwargs: key
    question = Mock(return_value=cloudhime_ui.QMessageBox.No)
    monkeypatch.setattr(cloudhime_ui.QMessageBox, "question", question)

    Controller.close_app(controller)

    assert controller._close_app_started is False
    question.assert_called_once()
    controller.save_settings.assert_not_called()


def test_google_and_luna_keys_survive_restart_in_user_scoped_encrypted_store(
    qtbot, monkeypatch, tmp_path
):
    import cloudhime_ui

    monkeypatch.setattr(cloudhime_ui, "API_KEY_SECRET_PATH", str(tmp_path / "google.secret"))
    monkeypatch.setattr(cloudhime_ui, "OPENAI_API_KEY_SECRET_PATH", str(tmp_path / "luna.secret"))
    monkeypatch.setattr(
        cloudhime_ui,
        "LEGACY_GOOGLE_API_KEY_SECONDARY_SECRET_PATH",
        str(tmp_path / "legacy.secret"),
    )
    monkeypatch.setattr(cloudhime_ui, "APPDATA_ENV_PATH", str(tmp_path / "missing-appdata.env"))
    monkeypatch.setattr(cloudhime_ui, "LEGACY_ENV_PATH", str(tmp_path / "missing-legacy.env"))
    monkeypatch.delenv(cloudhime_ui.API_KEY_ENV_VAR, raising=False)
    monkeypatch.setattr(cloudhime_ui, "load_settings_data", lambda paths: ({}, None))
    monkeypatch.setattr(Controller, "save_settings", lambda self: True)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.register_hotkey", lambda self, hwnd: None)
    monkeypatch.setattr("cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey", lambda self, hwnd: None)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None)

    first_overlay = OverlayWindow()
    qtbot.addWidget(first_overlay)
    first = Controller(first_overlay)
    qtbot.addWidget(first)
    first.on_api_key_changed("test-only-google-key")
    first.on_luna_api_key_changed("test-only-luna-key")
    first.close_app()

    second_overlay = OverlayWindow()
    qtbot.addWidget(second_overlay)
    second = Controller(second_overlay)
    qtbot.addWidget(second)
    assert second.worker.google_api_key == "test-only-google-key"
    assert second.openai_api_key == "test-only-luna-key"
    assert second.worker.openai_api_key == "test-only-luna-key"
    assert (tmp_path / "google.secret").read_bytes() != b"test-only-google-key"
    assert (tmp_path / "luna.secret").read_bytes() != b"test-only-luna-key"
    second.close_app()


@pytest.mark.parametrize(
    ("model", "provider_chain"),
    [
        ("gemma-3-4b-it-local", ("local_multimodal",)),
        ("gemma-4-31b-it", ("openai",)),
    ],
)
def test_clearing_google_api_key_does_not_disable_independent_ai_route(
    monkeypatch, model, provider_chain
):
    import cloudhime_ui

    class FakeLineEdit:
        def __init__(self):
            self.value = "secret-key"

        def text(self):
            return self.value

        def blockSignals(self, _blocked):
            return None

        def setText(self, value):
            self.value = value

    class FakeSecretStore:
        def set(self, _value):
            return None

        def delete(self):
            return None

        def mark_legacy_sources_disabled(self):
            return None

    toggles = []
    controller = Controller.__new__(Controller)
    controller.secret_store = FakeSecretStore()
    controller.worker = SimpleNamespace(
        google_api_key="secret-key",
        use_gemma_translation=True,
        gemma_model=model,
        set_google_api_key=lambda value: setattr(controller.worker, "google_api_key", value),
    )
    controller.provider_chain = provider_chain
    controller.input_api_key = FakeLineEdit()
    controller.settings_window = None
    controller.schedule_save_settings = lambda: None
    controller.toggle_ai_translation = lambda enabled: toggles.append(enabled)

    Controller.on_api_key_changed(controller, "")

    assert controller.worker.google_api_key == ""
    assert toggles == []


def test_missing_key_stage_cancels_scan_and_blocks_old_provider_request():
    controller = Controller.__new__(Controller)
    cancelled = []
    requests = []
    controller.stop_scan = lambda: cancelled.append(True)
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        enqueue_scan_request=lambda generation: requests.append(generation),
    )
    controller.provider_chain = ("openai",)
    controller.scan_generation = 7
    controller.scan_in_progress = True

    assert Controller.stage_translation_provider_setup(controller, "online_gemma")
    assert Controller._required_provider_setup(controller) == "online_gemma"
    Controller._emit_scan_signal(controller, 7)

    assert cancelled == [True]
    assert requests == []
    assert controller.provider_chain == ("openai",)


def test_explicit_local_route_has_no_cloud_fallback():
    controller = Controller.__new__(Controller)
    applied = []
    controller.worker = SimpleNamespace(
        gemma_model="gemma-3-4b-it-local",
        google_api_key="",
        set_provider_chain=lambda chain: applied.append(tuple(chain)),
    )
    controller._advance_scan_generation = lambda **_kwargs: None
    controller.toggle_ai_translation = lambda _enabled: None
    controller.update_gemma_rate_indicator = lambda: None
    controller.pending_translation_provider_id = "luna"

    assert Controller.select_translation_provider(controller, "local_multimodal")
    assert applied == [("local_multimodal",)]
    assert controller.provider_chain == ["local_multimodal"]
    assert controller.pending_translation_provider_id is None


def test_api_key_reader_skips_corrupt_appdata_for_legacy(monkeypatch, tmp_path):
    import cloudhime_ui

    appdata_path = tmp_path / "appdata.env"
    legacy_path = tmp_path / "legacy.env"
    appdata_path.write_bytes(b"CLOUDHIME_GOOGLE_API_KEY=\xff")
    legacy_path.write_text(
        f"{cloudhime_ui.API_KEY_ENV_VAR}=legacy-key\n",
        encoding="utf-8",
    )

    assert cloudhime_ui._read_api_key_from_env_files(
        (str(appdata_path), str(legacy_path))
    ) == "legacy-key"


def test_history_export_payload_is_json_safe_and_preserves_unicode():
    from cloudhime_ui import build_translation_history_export_payload

    payload = build_translation_history_export_payload({("日文", "zh-TW"): "繁體中文"})

    assert payload == {
        "schema_version": 1,
        "records": [{"key": ["日文", "zh-TW"], "value": "繁體中文"}],
    }
    json.dumps(payload, ensure_ascii=False)


def test_history_export_payload_supports_empty_history():
    from cloudhime_ui import build_translation_history_export_payload

    assert build_translation_history_export_payload({}) == {
        "schema_version": 1,
        "records": [],
    }


def test_history_export_payload_rejects_colliding_nested_dict_keys():
    from cloudhime_ui import build_translation_history_export_payload

    with pytest.raises(TypeError, match="translation_history_not_serializable"):
        build_translation_history_export_payload({("key",): {1: "A", "1": "B"}})

def test_history_export_payload_rejects_unserializable_value():
    from cloudhime_ui import build_translation_history_export_payload

    with pytest.raises(TypeError, match="translation_history_not_serializable"):
        build_translation_history_export_payload({("key",): object()})


def test_history_export_payload_rejects_non_finite_value():
    from cloudhime_ui import build_translation_history_export_payload

    with pytest.raises(TypeError, match="translation_history_not_serializable"):
        build_translation_history_export_payload({("key",): float("nan")})


def test_history_export_write_failure_is_explicit(monkeypatch, tmp_path):
    from cloudhime_ui import write_translation_history_export

    def fail_open(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("builtins.open", fail_open)

    with pytest.raises(OSError, match="disk full"):
        write_translation_history_export(tmp_path / "history.json", {("key",): "value"})


def test_emit_scan_signal_enqueues_current_generation_before_signal():
    controller = Controller.__new__(Controller)
    controller.scan_in_progress = True
    controller.scan_generation = 3
    calls = []
    controller.worker = SimpleNamespace(
        enqueue_scan_request=lambda generation: calls.append(("enqueue", generation))
    )
    controller.request_scan = SimpleNamespace(
        emit=lambda: calls.append(("emit", None))
    )

    Controller._emit_scan_signal(controller)

    assert calls == [("enqueue", 3), ("emit", None)]


def test_emit_scan_signal_ignores_pending_single_shot_after_stop():
    controller = Controller.__new__(Controller)
    controller.scan_in_progress = False
    controller.scan_generation = 3
    controller.worker = SimpleNamespace(enqueue_scan_request=Mock())
    controller.request_scan = SimpleNamespace(emit=Mock())

    Controller._emit_scan_signal(controller)

    controller.worker.enqueue_scan_request.assert_not_called()
    controller.request_scan.emit.assert_not_called()


def test_controller_rejects_stale_generation_at_render_admission():
    controller = Controller.__new__(Controller)
    controller.scan_generation = 5
    controller.on_scan_complete = Mock()

    controller.scan_in_progress = True
    Controller.on_scan_complete_for_generation(controller, 4, [["stale"]])
    assert controller.scan_in_progress is True
    Controller.on_scan_complete_for_generation(controller, 5, [["current"]])

    controller.on_scan_complete.assert_called_once_with([["current"]])


def test_stop_scan_invalidates_worker_generation_and_clears_overlay():
    controller = Controller.__new__(Controller)
    controller.scan_generation = 8
    controller.scan_in_progress = True
    controller.current_auto_interval = 1000
    controller.auto_timer = Mock()
    controller.display_timer = Mock()
    controller.auto_group = Mock()
    controller.btn_30 = Mock()
    controller.btn_30.isChecked.return_value = False
    controller.worker = SimpleNamespace(set_scan_generation=Mock())
    controller.overlay = SimpleNamespace(clear_all=Mock())
    controller._set_status_text = Mock()

    Controller.stop_scan(controller)

    assert controller.scan_generation == 9
    controller.worker.set_scan_generation.assert_called_once_with(9)
    assert controller.scan_in_progress is False
    assert controller.current_auto_interval == 0
    assert controller.last_scan_results == []
    assert controller._paused_auto_interval == 0
    controller.overlay.clear_all.assert_called_once()


def test_controller_rejects_stale_stream_chunk_at_render_admission():
    controller = Controller.__new__(Controller)
    controller.scan_generation = 5
    controller.on_translation_stream_update = Mock()

    Controller.on_translation_stream_update_for_generation(
        controller, 4, 0, "stale", "google", 1, 2, 3, 4
    )
    Controller.on_translation_stream_update_for_generation(
        controller, 5, 0, "current", "google", 1, 2, 3, 4
    )

    controller.on_translation_stream_update.assert_called_once_with(
        0, "current", "google", 1, 2, 3, 4
    )


def test_controller_coalesces_stream_updates_until_render_flush(qtbot):
    controller = Controller.__new__(Controller)
    controller.scan_generation = 5
    controller._pending_stream_updates = {}
    controller._stream_render_timer = QTimer()
    controller._stream_render_timer.setSingleShot(True)
    controller._stream_render_timer.setInterval(1000)
    controller.on_translation_stream_update = Mock()

    Controller.on_translation_stream_update_for_generation(
        controller, 5, 0, 'first', 'google', 1, 2, 3, 4
    )
    Controller.on_translation_stream_update_for_generation(
        controller, 5, 0, 'latest', 'google', 1, 2, 3, 4
    )

    controller.on_translation_stream_update.assert_not_called()
    Controller._flush_stream_updates(controller)

    controller.on_translation_stream_update.assert_called_once_with(
        0, 'latest', 'google', 1, 2, 3, 4
    )
    controller._stream_render_timer.deleteLater()


def test_controller_flushes_latest_stream_chunk_before_scan_complete(qtbot):
    controller = Controller.__new__(Controller)
    controller.scan_generation = 5
    controller._pending_stream_updates = {}
    controller._stream_render_timer = QTimer()
    controller._stream_render_timer.setSingleShot(True)
    controller._stream_render_timer.setInterval(1000)
    events = []
    controller.on_translation_stream_update = lambda *args: events.append(('stream', args))
    controller.on_scan_complete = lambda results: events.append(('complete', results))

    Controller.on_translation_stream_update_for_generation(
        controller, 5, 0, 'latest', 'google', 1, 2, 3, 4
    )
    Controller.on_scan_complete_for_generation(controller, 5, [['final']])

    assert [kind for kind, _payload in events] == ['stream', 'complete']
    assert events[0][1][1] == 'latest'
    controller._stream_render_timer.deleteLater()


def test_controller_rejects_stale_status_at_generation_admission():
    controller = Controller.__new__(Controller)
    controller.scan_generation = 5
    controller.update_status = Mock()

    Controller.update_scan_status_for_generation(controller, 4, "stale")
    Controller.update_scan_status_for_generation(controller, 5, "current")

    controller.update_status.assert_called_once_with("current")


@pytest.mark.parametrize("source_language", ["zh-TW", "en", "ja"])
def test_english_ui_localizes_exact_frame_cache_status(qtbot, source_language):
    controller = Controller.__new__(Controller)
    controller.scan_generation = 5
    controller.ui_language = "en"
    controller.provider_chain = ["local_multimodal"]
    controller.theme_mode = "light"
    controller.charge_bar = StatusChargeBar()
    qtbot.addWidget(controller.charge_bar)
    messages = []
    controller.lbl_status = SimpleNamespace(setVisible=lambda visible: None, hide=lambda: None, setText=messages.append)
    controller._refresh_translation_provider_health = lambda: None
    controller.worker = SimpleNamespace(
        use_gemma_translation=True,
        gemma_model="gemma-3-4b-it-local",
        prune_gemma_call_timestamps=lambda: None,
        has_multimodal_ai=lambda: False,
    )
    Controller.on_local_model_status(controller, "ready", "")
    messages.clear()

    Controller.update_scan_status_for_generation(
        controller, 5, localization.tr("worker.status.exact_frame_cache", source_language)
    )

    assert len(messages) == 1
    assert messages[0].startswith("Same screen as before (cached)")
    assert controller.charge_bar.label == "Local Gemma3 is ready"


def test_emit_scan_signal_rejects_old_timer_after_new_generation_started():
    controller = Controller.__new__(Controller)
    controller.scan_in_progress = True
    controller.scan_generation = 3
    controller.worker = SimpleNamespace(enqueue_scan_request=Mock())
    controller.request_scan = SimpleNamespace(emit=Mock())

    Controller._emit_scan_signal(controller, 2)

    controller.worker.enqueue_scan_request.assert_not_called()
    controller.request_scan.emit.assert_not_called()

def test_generation_invalidation_cancels_active_scan_and_rearms_auto_scan():
    controller = Controller.__new__(Controller)
    controller.scan_generation = 2
    controller.scan_in_progress = True
    controller.current_auto_interval = 1000
    controller.worker = SimpleNamespace(set_scan_generation=Mock())
    controller.schedule_next_scan = Mock()

    generation = Controller._advance_scan_generation(
        controller, cancel_active=True, rearm_auto=True
    )

    assert generation == controller.scan_generation == 3
    assert controller.scan_in_progress is False
    controller.worker.set_scan_generation.assert_called_once_with(3)
    controller.schedule_next_scan.assert_called_once_with()

def test_controller_keeps_knowledge_result_as_candidate_until_confirmation():
    promoted = []
    emitted = []
    saved = {"pack_id": "existing-pack", "revision": 2}

    class Builder:
        def promote(self, result, **kwargs):
            promoted.append(kwargs)
            return saved

    controller = Controller.__new__(Controller)
    controller.knowledge_build_worker = Builder()
    controller.knowledge_build_pack_id = "existing-pack"
    controller.knowledge_build_title = "Princess Synergy"
    controller.knowledge_pack_store = SimpleNamespace(
        get_pack=lambda pack_id, revision: {
            "pack_id": pack_id,
            "revision": revision,
            "title": "Princess Synergy",
        }
    )
    controller.knowledge_build_finished = SimpleNamespace(
        emit=lambda title, pack: emitted.append((title, pack))
    )
    candidate_emitted = []
    controller.knowledge_build_candidate_ready = SimpleNamespace(
        emit=lambda title, result: candidate_emitted.append((title, result))
    )
    controller._on_knowledge_build_error = Mock()
    result = SimpleNamespace(
        job_id="job",
        research_draft={"title": "Princess Synergy"},
    )

    Controller._on_knowledge_build_finished(controller, result)

    assert promoted == []
    assert emitted == []
    assert candidate_emitted == [("Princess Synergy", result)]
    assert controller.knowledge_pending_result is result

    assert Controller.confirm_knowledge_candidate(controller) is True

    assert promoted == [{"owner_confirmed": True, "pack_id": "existing-pack"}]
    assert emitted[0][1]["revision"] == 2
    assert controller.knowledge_pending_result is None
    controller._on_knowledge_build_error.assert_not_called()


def test_controller_discarded_candidate_is_never_promoted():
    promoted = []

    class Builder:
        def promote(self, result, **kwargs):
            promoted.append(kwargs)
            return {"pack_id": "generated", "revision": 1}

    controller = Controller.__new__(Controller)
    controller.knowledge_build_worker = Builder()
    controller.knowledge_build_pack_id = None
    controller.knowledge_build_title = "New Work"
    controller.knowledge_pack_store = SimpleNamespace(get_pack=lambda *_args: None)
    controller.knowledge_build_finished = SimpleNamespace(emit=lambda *_args: None)
    controller.knowledge_build_candidate_ready = SimpleNamespace(emit=lambda *_args: None)
    controller._on_knowledge_build_error = Mock()
    result = SimpleNamespace(job_id="job", research_draft={"title": "New Work"})

    Controller._on_knowledge_build_finished(controller, result)

    assert promoted == []
    assert Controller.discard_knowledge_candidate(controller) is True
    assert Controller.confirm_knowledge_candidate(controller) is False
    assert promoted == []
    controller._on_knowledge_build_error.assert_not_called()

def test_loading_new_pack_invalidates_scan_before_runtime_context_change():
    events = []
    old_pack = {"pack_id": "work", "revision": 1, "title": "Work"}
    new_pack = {"pack_id": "work", "revision": 2, "title": "Work"}
    controller = Controller.__new__(Controller)
    controller.active_knowledge_pack = old_pack
    controller.knowledge_pack_store = SimpleNamespace(
        find_pack_for_title=lambda _title: new_pack,
        activate=lambda pack_id, revision: events.append(("activate", pack_id, revision)) or True,
        clear_active=lambda: events.append(("clear",)),
    )
    controller.worker = SimpleNamespace(
        set_knowledge_pack=lambda pack: events.append(("set", pack["revision"]))
    )
    controller.scan_generation = 3
    controller._advance_scan_generation = lambda **kwargs: events.append(("cancel", kwargs))

    loaded = Controller._load_knowledge_pack_for_title(controller, "Work")

    assert loaded == new_pack
    assert events[0] == (
        "cancel",
        {"cancel_active": True, "rearm_auto": True},
    )
    assert events[1] == ("set", 2)
    assert events[2] == ("activate", "work", 2)


def test_failed_runtime_pack_load_clears_worker_context_and_active_catalog():
    events = []
    pack = {"pack_id": "work", "revision": 2, "title": "Work"}
    controller = Controller.__new__(Controller)
    controller.active_knowledge_pack = {"pack_id": "old", "revision": 1}
    controller.knowledge_pack_store = SimpleNamespace(
        find_pack_for_title=lambda _title: pack,
        activate=lambda *_args: events.append(("activate",)),
        clear_active=lambda: events.append(("clear",)),
    )

    def set_knowledge_pack(value):
        events.append(("set", value))
        if value is pack:
            raise RuntimeError("invalid pack")

    controller.worker = SimpleNamespace(set_knowledge_pack=set_knowledge_pack)
    controller.scan_generation = 3
    controller._advance_scan_generation = lambda **_kwargs: None

    loaded = Controller._load_knowledge_pack_for_title(controller, "Work")

    assert loaded is None
    assert controller.active_knowledge_pack is None
    assert events == [("set", pack), ("set", None), ("clear",)]


def test_clearing_work_pack_invalidates_scan_and_clears_active_catalog():
    events = []
    controller = Controller.__new__(Controller)
    controller.active_knowledge_pack = {"pack_id": "work", "revision": 1, "title": "Work"}
    controller.knowledge_pack_store = SimpleNamespace(
        find_pack_for_title=lambda _title: None,
        activate=lambda *_args: False,
        clear_active=lambda: events.append(("clear",)),
    )
    controller.worker = SimpleNamespace(
        set_knowledge_pack=lambda pack: events.append(("set", pack))
    )
    controller.scan_generation = 3
    controller._advance_scan_generation = lambda **kwargs: events.append(("cancel", kwargs))

    Controller._load_knowledge_pack_for_title(controller, "")

    assert events[0][0] == "cancel"
    assert events[1] == ("set", None)
    assert events[2] == ("clear",)


def test_settings_save_failure_rolls_back_work_context_and_stays_open():
    from cloudhime_ui import SettingsWindowRevamp

    calls = []
    controller = SimpleNamespace(active_work_title="Old Work")

    def commit(title):
        calls.append(title)
        controller.active_work_title = title.strip()

    controller.commit_active_work_title = commit
    controller.save_settings = lambda: False
    view = SimpleNamespace(
        controller=controller,
        input_knowledge_title=SimpleNamespace(text=lambda: "New Work"),
        _knowledge_title_dirty=True,
        lbl_knowledge_status=SimpleNamespace(setText=lambda text: calls.append(("status", text))),
        settings_tabs=Mock(),
        _current_ui_language=lambda: "en",
        hide=Mock(),
    )

    SettingsWindowRevamp.on_save_clicked(view)

    assert calls[:2] == ["New Work", "Old Work"]
    assert calls[2][0] == "status"
    assert calls[2][1].startswith("Settings could not be saved")
    view.settings_tabs.setCurrentIndex.assert_called_once_with(2)
    assert view._knowledge_title_dirty is True
    view.hide.assert_not_called()


def test_settings_save_success_commits_work_context_and_closes():
    from cloudhime_ui import SettingsWindowRevamp

    calls = []
    controller = SimpleNamespace(
        active_work_title="Old Work",
        commit_active_work_title=lambda title: calls.append(title),
        save_settings=lambda: True,
    )
    view = SimpleNamespace(
        controller=controller,
        input_knowledge_title=SimpleNamespace(text=lambda: "New Work"),
        _knowledge_title_dirty=True,
        hide=Mock(),
    )

    SettingsWindowRevamp.on_save_clicked(view)

    assert calls == ["New Work"]
    assert view._knowledge_title_dirty is False
    view.hide.assert_called_once_with()

def test_editing_work_title_only_refreshes_local_status_without_research():
    from cloudhime_ui import SettingsWindowRevamp

    research = Mock()
    view = SimpleNamespace(
        controller=SimpleNamespace(start_knowledge_research=research),
        _knowledge_is_building=lambda: False,
        _knowledge_title_dirty=False,
        _refresh_knowledge_status=Mock(),
    )

    SettingsWindowRevamp.on_knowledge_title_changed(view, "Princess Synergy")

    assert view._knowledge_title_dirty is True
    view._refresh_knowledge_status.assert_called_once_with()
    research.assert_not_called()


def test_settings_candidate_dialog_requires_explicit_yes(monkeypatch):
    import cloudhime_ui
    from cloudhime_ui import SettingsWindowRevamp

    confirm = Mock(return_value=True)
    discard = Mock()
    status = []
    view = SimpleNamespace(
        controller=SimpleNamespace(
            confirm_knowledge_candidate=confirm,
            discard_knowledge_candidate=discard,
        ),
        _finish_knowledge_build_ui=Mock(),
        _current_ui_language=lambda: "en",
        lbl_knowledge_status=SimpleNamespace(setText=status.append),
    )
    result = SimpleNamespace(
        research_draft={"sources": [{"status": "read"}, {"status": "read_failed"}]},
        candidate={"entries": [{"name": "A"}]},
    )
    monkeypatch.setattr(
        cloudhime_ui.QMessageBox,
        "question",
        lambda *_args, **_kwargs: cloudhime_ui.QMessageBox.Yes,
    )

    SettingsWindowRevamp.on_knowledge_build_candidate_ready(view, "Work", result)

    confirm.assert_called_once_with()
    discard.assert_not_called()
    assert status == []


def test_settings_candidate_dialog_no_discards_without_promotion(monkeypatch):
    import cloudhime_ui
    from cloudhime_ui import SettingsWindowRevamp

    confirm = Mock(return_value=True)
    discard = Mock(return_value=True)
    status = []
    view = SimpleNamespace(
        controller=SimpleNamespace(
            confirm_knowledge_candidate=confirm,
            discard_knowledge_candidate=discard,
        ),
        _finish_knowledge_build_ui=Mock(),
        _current_ui_language=lambda: "en",
        lbl_knowledge_status=SimpleNamespace(setText=status.append),
    )
    result = SimpleNamespace(research_draft={"sources": []}, candidate={"entries": []})
    monkeypatch.setattr(
        cloudhime_ui.QMessageBox,
        "question",
        lambda *_args, **_kwargs: cloudhime_ui.QMessageBox.No,
    )

    SettingsWindowRevamp.on_knowledge_build_candidate_ready(view, "Work", result)

    confirm.assert_not_called()
    discard.assert_called_once_with()
    assert len(status) == 1
    assert status[0].startswith("Candidate was not saved")


def test_explicit_research_remembers_existing_local_pack_id(monkeypatch):
    import cloudhime_ui

    created = []

    class Service:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        def build_research_draft(self, *_args):
            raise AssertionError("background work is owned by the builder")

        def extract_candidate(self, *_args):
            raise AssertionError("background work is owned by the builder")

    class Builder:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            created.append(self)

        def is_running(self):
            return False

        def start(self):
            return "job"

    monkeypatch.setattr(cloudhime_ui, "KnowledgeResearchService", Service)
    monkeypatch.setattr(cloudhime_ui, "KnowledgeBuildWorker", Builder)
    controller = Controller.__new__(Controller)
    controller.worker = SimpleNamespace(google_api_key="key")
    controller.knowledge_build_worker = None
    controller.knowledge_pack_store = object()
    controller.find_knowledge_pack = lambda title: {
        "pack_id": "existing-pack",
        "revision": 3,
        "title": title,
    }
    controller.knowledge_build_progress = SimpleNamespace(emit=lambda *_args: None)
    controller.knowledge_build_candidate_ready = SimpleNamespace(emit=lambda *_args: None)
    controller.knowledge_build_finished = SimpleNamespace(emit=lambda *_args: None)
    controller.knowledge_build_error = SimpleNamespace(emit=lambda *_args: None)
    controller.knowledge_build_cancelled = SimpleNamespace(emit=lambda *_args: None)

    assert Controller.start_knowledge_research(
        controller,
        " Princess   Synergy ",
        source_urls=("https://example.com/work",),
        model_name="gemma-4-26b-a4b-it",
    ) is True

    assert controller.knowledge_build_title == "Princess Synergy"
    assert controller.knowledge_build_pack_id == "existing-pack"
    assert created[0].kwargs["research_builder"] is not None
    assert controller.knowledge_build_service.kwargs["model_name"] == "gemma-4-26b-a4b-it"
    assert len(created) == 1


def test_controller_ignores_stale_remote_model_availability_result(qtbot):
    from PySide6.QtWidgets import QComboBox
    from remote_model_discovery import DISCOVERY_STATUS_VERIFIED, ModelDiscoveryResult

    controller = Controller.__new__(Controller)
    controller._remote_model_availability_generation = 2
    controller.remote_model_availability = ModelDiscoveryResult(
        status="no_key",
        error_code="no_key",
    )
    controller.worker = SimpleNamespace(gemma_model="gemini-2.5-pro")
    controller.cmb_ai_model = QComboBox()
    controller.cmb_ai_model.addItem("Gemini", "gemini-2.5-pro")
    controller.settings_window = None

    stale = ModelDiscoveryResult(
        status=DISCOVERY_STATUS_VERIFIED,
        available_model_ids=("gemma-4-31b-it",),
        verified=True,
    )
    Controller.on_remote_model_availability_finished(controller, 1, stale)

    assert controller.remote_model_availability.error_code == "no_key"
    assert controller.cmb_ai_model.currentData() == "gemini-2.5-pro"


def test_controller_applies_availability_without_switching_worker_model(qtbot):
    from PySide6.QtWidgets import QComboBox
    from remote_model_discovery import DISCOVERY_STATUS_VERIFIED, ModelDiscoveryResult

    controller = Controller.__new__(Controller)
    controller._remote_model_availability_generation = 2
    controller.remote_model_availability = ModelDiscoveryResult(
        status="no_key",
        error_code="no_key",
    )
    controller.worker = SimpleNamespace(gemma_model="gemma-4-26b-a4b-it")
    controller.cmb_ai_model = QComboBox()
    controller.cmb_ai_model.addItem("Gemma 4 26B A4B", "gemma-4-26b-a4b-it")
    controller.settings_window = None

    result = ModelDiscoveryResult(
        status=DISCOVERY_STATUS_VERIFIED,
        available_model_ids=("gemma-4-31b-it",),
        verified=True,
    )
    Controller.on_remote_model_availability_finished(controller, 2, result)

    ids = [controller.cmb_ai_model.itemData(i) for i in range(controller.cmb_ai_model.count())]
    assert "gemma-4-31b-it" in ids
    assert "gemma-4-26b-a4b-it" in ids
    assert "gemini-2.5-pro" not in ids
    assert controller.cmb_ai_model.currentData() == "gemma-4-26b-a4b-it"
    assert controller.worker.gemma_model == "gemma-4-26b-a4b-it"


def test_controller_without_api_key_does_not_emit_remote_refresh(qtbot):
    from PySide6.QtWidgets import QComboBox
    from remote_model_discovery import DISCOVERY_STATUS_NO_KEY

    controller = Controller.__new__(Controller)
    controller._remote_model_availability_generation = 0
    controller.remote_model_availability = None
    controller.worker = SimpleNamespace(
        google_api_key="",
        gemma_model="gemma-3-4b-it-local",
    )
    controller.cmb_ai_model = QComboBox()
    controller.cmb_ai_model.addItem("Local", "gemma-3-4b-it-local")
    controller.settings_window = None
    controller.remote_model_availability_thread = None

    assert Controller.refresh_remote_model_availability(controller) is False
    assert controller.remote_model_availability.status == DISCOVERY_STATUS_NO_KEY
