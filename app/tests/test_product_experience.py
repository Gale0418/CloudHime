"""User-facing recovery and lifecycle contracts; no live services or secrets."""
from unittest.mock import Mock

import os
from pathlib import Path
from types import SimpleNamespace
import time

import pytest
import celestial_ui
from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QMessageBox

from cloudhime_ui import Controller, OverlayWindow, SelectionOverlay
from celestial_ui import chrome_icon
from ocr_backend_catalog import optional_backend_names
from ocr_backend_panel import OcrBackendSettingsPanel
from provider_health import local_model_failure_message
from openai_connection_check import LunaConnectionResult
from remote_model_discovery import ModelDiscoveryResult


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_manga_text_direction_setting_is_live_and_persisted(controller, qtbot, language):
    controller.set_ui_language(language, persist=False)
    controller.toggle_settings_window()
    settings = controller.settings_window
    settings.settings_tabs.setCurrentIndex(1)
    combo = settings.cmb_manga_text_direction
    assert combo.currentData() == "horizontal"
    assert settings.lbl_manga_text_direction.text()
    assert combo.toolTip()
    generation = controller.scan_generation
    combo.setCurrentIndex(combo.findData("vertical"))
    assert controller.manga_text_direction == "vertical"
    assert controller.overlay.manga_text_direction == "vertical"
    assert controller.get_settings_payload()["manga_text_direction"] == "vertical"
    assert controller.scan_generation == generation
    settings.sync_from_controller()
    assert combo.currentData() == "vertical"
    screenshot_dir = os.environ.get("CLOUDHIME_VERTICAL_SCREENSHOT_DIR")
    if screenshot_dir:
        destination = Path(screenshot_dir)
        destination.mkdir(parents=True, exist_ok=True)
        from PySide6.QtWidgets import QScrollArea
        for area in settings.findChildren(QScrollArea):
            if area.widget() is not None and area.widget().isAncestorOf(combo):
                area.ensureWidgetVisible(combo, 20, 80)
        qtbot.wait(30)
        assert settings.grab().save(str(destination / f"settings-vertical-{language}.png"))


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_manga_mode_setting_updates_worker_and_invalidates_scan(controller, qtbot, language):
    controller.set_ui_language(language, persist=False)
    controller.toggle_settings_window()
    view = controller.settings_window
    view.settings_tabs.setCurrentIndex(1)
    qtbot.wait(50)
    assert view.chk_manga_mode.text()
    assert view.chk_manga_mode.toolTip()
    assert view.chk_manga_mode.isVisible()
    assert view.chk_manga_mode.isChecked() is True
    previous_generation = controller.scan_generation
    screenshot_dir = os.environ.get("CLOUDHIME_MANGA_SETTING_SCREENSHOT_DIR")
    if screenshot_dir and language == "zh-TW":
        destination = Path(screenshot_dir)
        destination.mkdir(parents=True, exist_ok=True)
        assert view.grab().save(str(destination / "settings-manga-zh-TW-checked.png"))
        controller.set_theme_mode("dark")
        qtbot.wait(50)
        assert view.grab().save(str(destination / "settings-manga-zh-TW-dark-checked.png"))
        controller.set_theme_mode("light")
        qtbot.wait(50)

    view.chk_manga_mode.click()

    assert controller.manga_mode_enabled is False
    assert controller.worker.manga_mode_enabled is False
    assert controller.scan_generation == previous_generation + 1
    assert controller.get_settings_payload()["manga_mode_enabled"] is False
    view.sync_from_controller()
    assert view.chk_manga_mode.isChecked() is False
    if screenshot_dir:
        destination = Path(screenshot_dir)
        destination.mkdir(parents=True, exist_ok=True)
        assert view.grab().save(str(destination / f"settings-manga-{language}.png"))
        controller.set_theme_mode("dark")
        qtbot.wait(50)
        assert view.grab().save(str(destination / f"settings-manga-{language}-dark.png"))


@pytest.mark.parametrize("language,expected", [
    ("zh-TW", "翻成繁體中文"), ("en", "Translate to English"), ("ja", "日本語に翻訳"),
])
def test_select_translate_delivers_result_without_second_click(controller, qtbot, monkeypatch, language, expected):
    calls = []
    translated = {"zh-TW": "門已打開。", "en": "The gate is open.", "ja": "門が開いています。"}[language]
    def scan(worker):
        calls.append((worker.scan_region, worker.translation_target_lang))
        worker._emit_scan_status(worker._scan_status_text("worker.status.translation_done"))
        worker._emit_scan_finished([(translated, 60, 150, 200, 35)])

    monkeypatch.setattr("cloudhime_workers.OCRWorker._run_scan_once", scan)
    controller.set_ui_language(language, persist=False)
    assert controller.btn_now.text() == expected
    assert controller.btn_mode_region.text().replace("&&", "&") == controller._tr("controller.button.region")
    qtbot.mouseClick(controller.btn_mode_region, Qt.LeftButton)
    selector = controller.selection_overlay
    assert selector.isVisible()
    assert calls == []
    qtbot.mousePress(selector, Qt.LeftButton, pos=QPoint(50, 140))
    qtbot.mouseMove(selector, QPoint(300, 220))
    qtbot.mouseRelease(selector, Qt.LeftButton, pos=QPoint(300, 220))
    qtbot.waitUntil(lambda: bool(controller.last_scan_results), timeout=2000)
    assert calls == [(controller.selected_region, language)]
    assert controller.overlay.snapshot_results()[0][0] == translated
    assert controller.lbl_status.text() == controller._tr("worker.status.translation_done")
    assert not controller._translate_selection_on_accept
    assert controller.current_auto_interval == 0
    controller.reset_immediate_btn()
    assert controller.btn_now.text() == expected
    out_dir = os.environ.get("CLOUDHIME_FIRST_VALUE_RENDER_DIR")
    if out_dir:
        controller.set_theme_mode({"zh-TW":"light", "en":"dark", "ja":"high_contrast"}[language])
        controller.btn_now.setFocus()
        qtbot.wait(30)
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        assert controller.grab().save(str(out / f"first-result-{language}.png"))


def test_cancel_select_translate_preserves_reading_without_submission(controller, qtbot, monkeypatch):
    emit = Mock()
    controller.request_scan.disconnect()
    controller.request_scan.connect(emit)
    controller.on_scan_complete([("Existing translation", 50, 150, 200, 30)])
    controller.start_auto_scan(base_interval=5000)
    controller.pause_auto_scan()
    qtbot.mouseClick(controller.btn_mode_region, Qt.LeftButton)
    qtbot.keyClick(controller.selection_overlay, Qt.Key_Escape)
    qtbot.wait(80)
    emit.assert_not_called()
    assert controller.overlay.snapshot_results()[0][0] == "Existing translation"
    assert controller._paused_auto_interval == 5000
    assert not controller._translate_selection_on_accept


def test_primary_missing_region_continues_once_and_stop_revokes_intent(controller, qtbot, monkeypatch):
    controller.scan_mode = "region"
    controller.selected_region = None
    scan = Mock()
    monkeypatch.setattr(controller, "trigger_scan_sequence", scan)
    qtbot.mouseClick(controller.btn_now, Qt.LeftButton)
    assert controller._translate_selection_on_accept
    controller.selection_overlay.hide()
    controller.on_region_selected((20, 100, 220, 80))
    scan.assert_called_once()
    controller.begin_region_selection(translate_on_accept=True)
    controller.stop_scan()
    controller.selection_overlay.hide()
    controller.on_region_selected((30, 100, 220, 80))
    scan.assert_called_once()


def test_pending_setup_action_does_not_start_selection_or_change_mode(controller, qtbot, monkeypatch):
    controller.pending_translation_provider_id = "luna"
    controller._refresh_main_engine_summary()
    assert controller.btn_now.text() == controller._tr("controller.button.setup")
    setup = Mock(return_value=True)
    monkeypatch.setattr(controller, "_open_required_provider_setup", setup)
    qtbot.mouseClick(controller.btn_mode_region, Qt.LeftButton)
    assert not controller.selection_overlay.isVisible()
    assert controller.btn_mode_full.isChecked()
    assert not controller.btn_mode_region.isChecked()
    assert not controller.scan_in_progress
    qtbot.mouseClick(controller.btn_now, Qt.LeftButton)
    assert setup.call_count == 2
    controller.pending_translation_provider_id = None
    controller._refresh_main_engine_summary()
    assert controller.btn_now.text() == controller._tr("controller.button.now")


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_compact_main_keeps_details_errors_and_shortcuts_accessible(controller, qtbot, language):
    controller.set_ui_language(language, persist=False)
    assert controller.btn_hotkey.isHidden()
    assert controller.btn_now.toolTip() == controller.btn_hotkey.toolTip()
    assert controller.lbl_engine_data.isHidden()
    assert controller.btn_engine_details.accessibleName() == controller._tr("controller.engine.details")
    controller.btn_engine_details.setFocus()
    qtbot.keyClick(controller.btn_engine_details, Qt.Key_Space)
    assert controller.lbl_engine_data.isVisible()
    assert controller.lbl_engine_data.text() == controller._tr("controller.engine.data.google")
    assert controller.btn_engine_details.accessibleDescription() == controller.lbl_engine_data.text()
    qtbot.keyClick(controller.btn_engine_details, Qt.Key_Space)
    assert controller.lbl_engine_data.isHidden()
    controller._set_status_text("controller.status.ready")
    assert controller.lbl_status.isHidden()
    controller.update_status("Provider unavailable — retry")
    assert controller.lbl_status.isVisible()
    assert "unavailable" in controller.lbl_status.text()
    controller._set_status_text("worker.status.translation_rate_limited")
    assert controller.lbl_status.isVisible()


def test_compact_scan_hint_only_guides_unselected_region(controller):
    from cloudhime_ui import SCAN_MODE_FULLSCREEN, SCAN_MODE_REGION

    controller.scan_mode = SCAN_MODE_FULLSCREEN
    controller._refresh_scan_hint()
    assert controller.lbl_scan_hint.isHidden()
    assert controller.btn_mode_full.toolTip()
    controller.scan_mode = SCAN_MODE_REGION
    controller.selected_region = None
    controller._refresh_scan_hint()
    assert controller.lbl_scan_hint.isVisible()
    controller.selected_region = (10, 20, 300, 200)
    controller._refresh_scan_hint()
    assert controller.lbl_scan_hint.isHidden()
    assert controller.btn_now.accessibleDescription()


@pytest.mark.parametrize("language,theme", [("zh-TW", "light"), ("en", "dark"), ("ja", "high_contrast")])
def test_distilled_controls_fit_and_render(controller, qtbot, language, theme):
    import ui_fonts

    controller.set_ui_language(language, persist=False)
    ui_fonts.apply_ui_font(language)
    controller.theme_mode = theme
    controller.update_frame_style()
    controller._set_status_text("controller.status.ready")
    controller.resize(440, 280)
    qtbot.wait(30)
    assert controller.btn_now.width() > 300
    assert controller.btn_engine_details.isVisible()
    for button in (controller.btn_now, controller.btn_stop, controller.btn_mode_region, controller.btn_theme):
        assert controller.rect().contains(button.mapTo(controller, button.rect().bottomRight()))
    render_dir = os.environ.get("CLOUDHIME_DISTILL_RENDER_DIR")
    if render_dir:
        out = Path(render_dir)
        out.mkdir(parents=True, exist_ok=True)
        assert controller.grab().save(str(out / f"main-{language}-{theme}-ready.png"))
        controller._set_status_text("worker.status.translation_rate_limited")
        controller.btn_engine_details.setChecked(True)
        qtbot.wait(30)
        assert controller.grab().save(str(out / f"main-{language}-{theme}-details-error.png"))
        controller.toggle_settings_window()
        settings = controller.settings_window
        settings.resize(760, 520)
        for tab in range(4):
            settings.settings_tabs.setCurrentIndex(tab)
            qtbot.wait(30)
            assert settings.grab().save(str(out / f"settings-{language}-{theme}-{tab}.png"))


def test_local_only_warmup_keeps_captions_and_does_not_request_scan(controller, monkeypatch, qtbot):
    controller.worker.use_gemma_translation = True
    controller.worker.gemma_model = "gemma-3-4b-it-local"
    controller.worker.provider_chain = controller.provider_chain = ("local_multimodal",)
    controller.local_model_state = "loading"
    controller.set_ui_language("en", persist=False)
    monkeypatch.setattr(controller.worker, "has_ai_text_provider", lambda: False)
    emit = Mock()
    monkeypatch.setattr(controller, "_emit_scan_signal", emit)
    controller.on_scan_complete([("Existing caption", 100, 100, 180, 40)])
    captions = list(controller.overlay.bubbles)
    controller.trigger_scan_sequence()
    qtbot.wait(80)
    assert not controller.scan_in_progress
    assert not emit.called
    assert controller.overlay.bubbles == captions
    assert "still warming up" in controller.lbl_status.text()


@pytest.mark.parametrize("ready,chain", [(True, ("local_multimodal",)), (False, ("local_multimodal", "google"))])
def test_local_ready_or_explicit_google_fallback_can_request_scan(controller, monkeypatch, qtbot, ready, chain):
    controller.worker.use_gemma_translation = True
    controller.worker.gemma_model = "gemma-3-4b-it-local"
    controller.worker.provider_chain = controller.provider_chain = chain
    monkeypatch.setattr(controller.worker, "has_ai_text_provider", lambda: ready)
    emit = Mock()
    monkeypatch.setattr(controller, "_emit_scan_signal", emit)
    controller.trigger_scan_sequence()
    qtbot.wait(80)
    assert controller.scan_in_progress
    emit.assert_called_once()


def test_local_text_progress_shows_verification_and_cpu_initialization(controller):
    controller.set_ui_language("en", persist=False)
    controller.worker.use_gemma_translation = True
    controller.worker.gemma_model = "gemma-3-4b-it-local"
    controller.worker.local_multimodal_cpu_only = True
    controller.local_multimodal_enabled = False
    controller.provider_chain = ("local_multimodal",)
    controller.on_local_model_status("progress", "42|verifying")
    assert controller.lbl_status.text() == "Verifying local Gemma 42%"
    controller.on_local_model_status("progress", "90|initializing")
    assert controller.lbl_status.text() == "Initializing CPU 90%"
    controller.update_gemma_rate_indicator()
    assert "Google" not in controller.charge_bar.label


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
@pytest.mark.parametrize("vision", [False, True])
def test_local_startup_failure_shows_safe_recovery(controller, language, vision):
    controller.set_ui_language(language, persist=False)
    controller.worker.use_gemma_translation = True
    controller.worker.gemma_model = "gemma-3-4b-it-local"
    controller.local_multimodal_enabled = vision
    controller.provider_chain = ()
    detail = "health_timeout: PRIVATE_USER_PATH <b>RAW_STDERR</b> " * 100
    controller.update_status("Previous message")
    handler = controller.on_local_vision_status if vision else controller.on_local_model_status
    handler("failed", detail)
    message = controller.lbl_status.text()
    assert local_model_failure_message(detail, language) in message
    assert "PRIVATE_USER_PATH" not in message
    assert "RAW_STDERR" not in message
    assert len(message) < 500
    assert controller.lbl_status.toolTip() == message
    assert controller.lbl_status.statusTip() == message
    assert controller.lbl_status.textFormat() == Qt.PlainText


@pytest.mark.parametrize("state", ["starting", "progress", "ready", "failed", "stopped"])
def test_inactive_local_engine_cannot_replace_current_translation_status(controller, state):
    controller.update_status("Google translation failed — retry")
    controller.on_local_vision_status(state, "40|downloading")
    controller.on_local_model_status(state, "PRIVATE_DIAGNOSTICS")
    assert controller.local_vision_state == state
    assert controller.local_model_state == state
    assert controller.lbl_status.text() == "Google translation failed — retry"


def test_localized_status_keeps_accessible_hints_current(controller):
    controller.update_status("Previous error")
    controller._set_status_text("controller.status.ready")
    assert controller.lbl_status.toolTip() == controller.lbl_status.text()
    assert controller.lbl_status.statusTip() == controller.lbl_status.text()


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
@pytest.mark.parametrize("provider", ["google", "local_gemma", "online_gemma", "luna"])
def test_main_window_explains_current_engine_and_data_destination(controller, language, provider):
    controller.btn_engine_details.setChecked(True)
    controller.set_ui_language(language, persist=False)
    controller.worker.use_gemma_translation = provider != "google"
    controller.worker.gemma_model = "gemma-3-4b-it-local" if provider == "local_gemma" else "gemma-3-27b-it"
    controller.provider_chain = ("openai",) if provider == "luna" else ("gemma", "google")
    controller.worker.google_api_key = "PRIVATE_GOOGLE_KEY"
    controller.openai_api_key = "PRIVATE_OPENAI_KEY"
    controller.local_multimodal_enabled = False
    controller.local_model_state = "ready"
    controller.update_status("Translation error — retry")
    assert controller._tr(f"controller.engine.{provider}") in controller.lbl_engine_summary.text()
    assert controller.lbl_engine_data.text() == controller._tr(f"controller.engine.data.{provider}")
    assert controller.lbl_engine_data.isVisible()
    assert controller.btn_engine_details.accessibleDescription() == controller.lbl_engine_data.text()
    if provider in {"online_gemma", "luna"}:
        assert controller._tr("controller.engine.state.configured") in controller.lbl_engine_summary.text()
    assert "PRIVATE_" not in controller.lbl_engine_summary.text() + controller.lbl_engine_data.text()
    assert controller.lbl_status.text() == "Translation error — retry"


def test_pending_engine_keeps_actual_route_and_data_destination_visible(controller):
    controller.worker.use_gemma_translation = False
    controller.pending_translation_provider_id = "luna"
    controller._refresh_main_engine_summary()
    assert controller._tr("controller.engine.google") in controller.lbl_engine_summary.text()
    assert controller._tr("controller.engine.pending", name="Luna") in controller.lbl_engine_summary.text()
    assert controller.lbl_engine_data.text() == controller._tr("controller.engine.data.google")


def test_single_settings_entry_opens_and_closes_without_switching_route(controller, qtbot):
    controller.worker.use_gemma_translation = False
    chain = controller.provider_chain
    assert not hasattr(controller, "btn_engine_settings")
    assert controller.lbl_engine_summary.parent() is controller.charge_bar
    qtbot.mouseClick(controller.btn_theme, Qt.LeftButton)
    assert controller.settings_window.isVisible()
    controller.settings_window.settings_tabs.setCurrentIndex(2)
    qtbot.mouseClick(controller.btn_theme, Qt.LeftButton)
    assert not controller.settings_window.isVisible()
    qtbot.mouseClick(controller.btn_theme, Qt.LeftButton)
    assert controller.settings_window.isVisible()
    assert controller.provider_chain == chain
    assert not controller.worker.use_gemma_translation


def test_compact_engine_summary_keeps_progress_and_usage_visible(controller):
    bar = controller.charge_bar
    summary = bar.engine_summary
    bar.set_progress(42, "Downloading model")
    assert summary in bar.summary_label.text()
    assert "42%" in bar.summary_label.text()
    assert "Downloading model" in bar.summary_label.toolTip()
    bar.set_progress(50, "Gemma 5/10")
    assert "5/10" in bar.summary_label.text()
    bar.set_indeterminate(True, "Loading model")
    assert bar._animation_timer.isActive()
    assert "Loading model" in bar.summary_label.toolTip()
    bar.set_progress(100, "Ready")
    assert not bar._animation_timer.isActive()
    assert "42%" not in bar.summary_label.text()


def test_selection_overlay_handles_synchronous_fullscreen_resize(qtbot, monkeypatch):
    states = []

    def synchronous_resize(overlay, state):
        states.append(state)
        overlay.resizeEvent(QResizeEvent(QSize(800, 600), overlay.size()))

    monkeypatch.setattr(SelectionOverlay, "setWindowState", synchronous_resize)
    overlay = SelectionOverlay()
    qtbot.addWidget(overlay)
    assert states == [Qt.WindowFullScreen]
    assert overlay.selection_hint.parent() is overlay
    assert overlay.selection_hint.y() == 16
    assert not overlay.isVisible()


@pytest.fixture
def controller(qtbot, monkeypatch):
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda paths: ({}, None))
    monkeypatch.setattr("cloudhime_ui.SecretStore.get", lambda self: "")
    monkeypatch.setattr("cloudhime_ui.SecretStore.legacy_sources_disabled", lambda self: True)
    monkeypatch.delenv("CLOUDHIME_GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(Controller, "save_settings", lambda self: True)
    monkeypatch.setattr("PySide6.QtWidgets.QApplication.quit", lambda *args: None)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    window = Controller(overlay)
    qtbot.addWidget(window)
    window.show()
    yield window
    monkeypatch.setattr(window, "_persist_pending_api_key", lambda: True)
    monkeypatch.setattr(window, "_persist_pending_openai_api_key", lambda: True)
    monkeypatch.setattr(window, "save_settings", lambda: True)
    window.close_app()


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_online_gemma_verified_discovery_refreshes_main_summary(controller, language):
    controller.set_ui_language(language, persist=False)
    controller.worker.use_gemma_translation = True
    controller.provider_chain = ("gemma",)
    controller.worker.gemma_model = "gemma-4-26b-a4b-it"
    controller.worker.google_api_key = "PRIVATE_TEST_KEY"
    controller._remote_model_availability_generation = 5
    controller._remote_model_availability_checking = True
    controller.on_remote_model_availability_finished(5, ModelDiscoveryResult(
        status="verified", verified=True,
        available_model_ids=("gemma-4-26b-a4b-it",),
    ))
    assert controller._tr("controller.engine.state.connection_verified") in controller.lbl_engine_summary.text()
    assert "PRIVATE_" not in controller.lbl_engine_summary.text()
    controller.worker.gemma_model = "gemma-4-31b-it"
    controller._refresh_main_engine_summary()
    assert controller._tr("controller.engine.state.connection_verified") not in controller.lbl_engine_summary.text()


@pytest.mark.parametrize("status,verified", [("offline_snapshot", False), ("unverified", False)])
def test_online_gemma_offline_or_unknown_discovery_is_not_live_verified(controller, status, verified):
    controller.worker.use_gemma_translation = True
    controller.provider_chain = ("gemma",)
    controller.worker.gemma_model = "gemma-4-26b-a4b-it"
    controller.worker.google_api_key = "PRIVATE_TEST_KEY"
    controller._apply_remote_model_availability(ModelDiscoveryResult(
        status=status, verified=verified, available_model_ids=(controller.worker.gemma_model,),
    ))
    assert controller._tr("controller.engine.state.configured") in controller.lbl_engine_summary.text()


def test_online_gemma_key_change_revokes_discovery_and_rejects_stale_result(controller):
    controller.worker.use_gemma_translation = True
    controller.provider_chain = ("gemma",)
    controller.worker.gemma_model = "gemma-4-26b-a4b-it"
    controller.on_api_key_changed("PRIVATE_OLD_KEY")
    generation = controller._remote_model_availability_generation
    result = ModelDiscoveryResult(status="verified", verified=True,
                                  available_model_ids=(controller.worker.gemma_model,))
    controller.on_remote_model_availability_finished(generation, result)
    assert controller._tr("controller.engine.state.connection_verified") in controller.lbl_engine_summary.text()
    controller.on_api_key_changed("PRIVATE_NEW_KEY")
    controller.on_remote_model_availability_finished(generation, result)
    assert not controller.remote_model_availability.verified
    assert controller._tr("controller.engine.state.configured") in controller.lbl_engine_summary.text()


@pytest.mark.parametrize("worker_change", [False, True])
def test_model_change_rechecks_summary_against_verified_model_list(controller, worker_change):
    old_model, new_model = "gemma-4-26b-a4b-it", "gemma-4-31b-it"
    controller.worker.use_gemma_translation = True
    controller.provider_chain = ("gemma",)
    controller.worker.google_api_key = "PRIVATE_TEST_KEY"
    controller.worker.gemma_model = old_model
    controller._apply_remote_model_availability(ModelDiscoveryResult(
        status="verified", verified=True, available_model_ids=(old_model,),
    ))
    assert controller._tr("controller.engine.state.connection_verified") in controller.lbl_engine_summary.text()
    controller.cmb_ai_model.addItem("Other model", new_model)
    if worker_change:
        controller.worker.gemma_model = new_model
        controller.on_worker_gemma_model_changed(old_model, new_model)
    else:
        controller.on_ai_model_changed(controller.cmb_ai_model.findData(new_model))
    assert controller._tr("controller.engine.state.connection_verified") not in controller.lbl_engine_summary.text()


def test_screenshot_setting_change_keeps_combined_caption_and_raw_results(controller):
    controller.scan_mode = "region"
    controller.region_render_mode = "screenshot"
    controller.selected_region = (400, 260, 200, 120)
    results = [("First line", 420, 280, 90, 30), ("Second line", 420, 320, 90, 30)]
    controller.on_scan_complete(results)
    assert len(controller.overlay.bubbles) == 1
    text = controller.overlay.bubbles[0].text()
    controller.on_region_relief_settings_changed(18, -12, 32, 40)
    assert len(controller.overlay.bubbles) == 1
    assert controller.overlay.bubbles[0].text() == text == "First line\nSecond line"
    assert controller.last_scan_results == results
    controller.region_render_mode = "bubble"
    controller.refresh_overlay_from_last_results()
    assert len(controller.overlay.bubbles) == 2


def test_pause_completed_screenshot_preserves_individual_capture_positions(controller):
    controller.scan_mode = "region"
    controller.region_render_mode = "screenshot"
    controller.selected_region = (400, 260, 200, 120)
    results = [("First line", 420, 280, 90, 30), ("Second line", 420, 320, 90, 30)]
    controller.on_scan_complete(results)
    controller.start_auto_scan(base_interval=5000)
    controller.pause_auto_scan()
    assert controller.last_scan_results == results
    controller.region_render_mode = "bubble"
    controller.refresh_overlay_from_last_results()
    assert controller.overlay.snapshot_results() == results


def test_luna_connection_uses_background_worker_and_invalidates_changed_key(controller, monkeypatch, qtbot):
    probe_keys = []
    def probe(key, **kwargs):
        probe_keys.append(key)
        return LunaConnectionResult(status="verified")
    monkeypatch.setattr(controller.remote_model_availability_worker, "_luna_probe", probe)
    controller.openai_api_key = "FAKE_FIRST_KEY"
    assert controller.request_luna_connection_check()
    assert not controller.request_luna_connection_check()
    # No GUI-loop processing yet: invalidate the queued request before completion.
    controller.on_luna_api_key_changed("FAKE_SECOND_KEY")
    controller.openai_api_key_save_timer.stop()
    qtbot.waitUntil(lambda: not controller._luna_connection_checking, timeout=5000)
    assert probe_keys == ["FAKE_FIRST_KEY"]
    assert controller.luna_connection_result.status == "unchecked"
    assert controller.request_luna_connection_check()
    qtbot.waitUntil(lambda: not controller._luna_connection_checking, timeout=5000)
    assert controller.luna_connection_result.status == "verified"
    assert probe_keys == ["FAKE_FIRST_KEY", "FAKE_SECOND_KEY"]
    controller.on_luna_connection_finished(-1, LunaConnectionResult(status="invalid_key"))
    assert controller.luna_connection_result.status == "verified"


def test_luna_connection_without_key_never_dispatches(controller):
    requests = []
    controller.luna_connection_request.connect(lambda *args: requests.append(args))
    controller.openai_api_key = ""
    assert not controller.request_luna_connection_check()
    assert requests == []
    assert controller.luna_connection_result.status == "no_key"


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_luna_verification_refreshes_every_status_and_key_change_resets_it(controller, language):
    controller.set_ui_language(language, persist=False)
    controller.worker.use_gemma_translation = True
    controller.provider_chain = ("openai",)
    controller.openai_enabled = True
    controller.openai_api_key = "PRIVATE_TEST_KEY"
    controller.toggle_settings_window()
    panel = controller.settings_window.translation_panel
    panel.sync_from_controller()
    controller._luna_connection_generation = 1
    controller._luna_connection_active_generation = 1
    controller._luna_connection_checking = True
    controller.on_luna_connection_finished(1, LunaConnectionResult(status="verified"))
    verified = {"zh-TW": "已驗證", "en": "Verified", "ja": "確認済み"}[language]
    assert panel.provider_status_rows["luna"]["status"].text() == verified
    assert panel.provider_choice_rows["luna"].status_label.text() == verified
    assert verified in panel.provider_disclosures["luna"].header.text()
    assert controller._tr("controller.engine.state.connection_verified") in controller.lbl_engine_summary.text()
    panel.input_luna_api_key.setText("PRIVATE_REPLACEMENT_KEY")
    controller.openai_api_key_save_timer.stop()
    assert controller.luna_connection_result.status == "unchecked"
    assert controller._tr("controller.engine.state.configured") in controller.lbl_engine_summary.text()
    assert panel.provider_status_rows["luna"]["status"].text() != verified
    assert "PRIVATE_" not in controller.lbl_engine_summary.text()
    controller._luna_connection_checking = True
    controller._update_luna_connection_panel()
    assert controller._tr("controller.engine.state.connection_checking") in controller.lbl_engine_summary.text()
    assert panel.provider_status_rows["luna"]["status"].text() != verified
    controller._luna_connection_checking = False
    controller.luna_connection_result = LunaConnectionResult(status="invalid_key")
    controller._update_luna_connection_panel()
    assert controller._tr("controller.engine.state.connection_failed") in controller.lbl_engine_summary.text()
    assert panel.provider_status_rows["luna"]["status"].text() != verified


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_cooldown_preserves_progress_and_terminal_status(controller, monkeypatch, language):
    # Keep exact countdown assertions independent of runner clock resolution.
    # Patch only the UI's clock so fixture shutdown deadlines still advance.
    clock = SimpleNamespace(now=100.0)
    monkeypatch.setattr("cloudhime_ui.time", SimpleNamespace(
        monotonic=lambda: clock.now,
        perf_counter=time.perf_counter,
        strftime=time.strftime,
    ))
    controller.set_ui_language(language, persist=False)
    monkeypatch.setattr(controller, "trigger_scan_sequence", lambda: setattr(controller, "scan_in_progress", True))
    controller.on_immediate_click()
    assert controller.cooldown_timer.isActive()
    controller.update_status("Network unavailable — retry")
    controller.update_cooldown_progress()
    assert controller.lbl_status.text() == "Network unavailable — retry"
    assert controller.btn_now.text() == controller._tr("controller.button.wait", seconds=5)
    clock.now += 1.25
    controller.update_cooldown_progress()
    assert controller.btn_now.text() == controller._tr("controller.button.wait", seconds=4)
    assert controller.btn_now.cooldown_progress == 25
    assert controller.lbl_status.text() == "Network unavailable — retry"
    controller.scan_in_progress = False
    controller.cooldown_timer.stop()
    controller.reset_immediate_btn()
    assert controller.lbl_status.text() == "Network unavailable — retry"
    assert controller.btn_now.isEnabled()


def test_stop_releases_cooldown_and_busy_buttons(controller, monkeypatch):
    monkeypatch.setattr(controller, "trigger_scan_sequence", lambda: setattr(controller, "scan_in_progress", True))
    controller.on_immediate_click()
    controller.stop_scan()
    assert not controller.scan_in_progress
    assert not controller.cooldown_timer.isActive()
    assert not controller.cooldown_progress_timer.isActive()
    assert controller.btn_now.isEnabled()
    assert controller.btn_hotkey.isEnabled()
    assert controller.btn_now.text() == controller.get_hotkey_button_text()


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_auto_scan_can_pause_to_read_and_resume_without_erasing_captions(controller, qtbot, language):
    controller.set_ui_language(language, persist=False)
    result = [("慢慢讀完這一句", 100, 100, 180, 40)]
    controller.on_scan_complete(result)
    bubble = controller.overlay.bubbles[0]
    controller.start_auto_scan(base_interval=5000)
    generation = controller.scan_generation
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    assert not controller.auto_timer.isActive()
    assert not controller.display_timer.isActive()
    assert controller.current_auto_interval == 0
    assert controller.scan_generation > generation
    assert controller.overlay.bubbles[0] is bubble
    assert controller.last_scan_results == result
    assert controller._tr("controller.button.auto_resume") in controller.btn_30.text()
    assert controller.lbl_status.text() == controller._tr("controller.status.auto_paused")
    controller.set_ui_language(language, persist=False)
    assert controller.lbl_status.text() == controller._tr("controller.status.auto_paused")
    controller.on_scan_complete_for_generation(generation, [("晚到的下一句", 100, 100, 180, 40)])
    assert controller.overlay.bubbles[0] is bubble
    controller.btn_30.setFocus()
    qtbot.keyClick(controller.btn_30, Qt.Key_Space)
    assert controller.current_auto_interval == 5000
    assert not controller.auto_timer.isActive()
    assert controller.scan_in_progress
    assert controller.overlay.bubbles[0] is bubble


def test_pause_freezes_visible_stream_and_discards_pending_or_late_chunks(controller, qtbot):
    controller.on_scan_complete([("上一段完整翻譯", 100, 100, 180, 40)])
    controller.start_auto_scan()
    generation = controller.scan_generation
    controller.scan_in_progress = True
    controller.on_translation_stream_update(0, "目前看得到的半句", "google", 100, 100, 180, 40)
    controller.on_translation_stream_update_for_generation(generation, 0, "還沒顯示的句子", "google", 100, 100, 180, 40)
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    controller.on_translation_stream_update_for_generation(generation, 0, "晚到的串流", "google", 100, 100, 180, 40)
    controller.set_theme_mode("dark")
    assert controller.overlay.bubbles[0].text() == "目前看得到的半句"
    assert not controller._pending_stream_updates
    assert not controller.scan_in_progress
    assert controller.btn_now.isEnabled()
    assert controller.btn_hotkey.isEnabled()


@pytest.mark.parametrize("theme", ["light", "dark", "high_contrast"])
def test_stop_clears_reading_state_so_theme_changes_cannot_restore_old_captions(controller, theme):
    controller.on_scan_complete([("已經停止閱讀的舊句子", 100, 100, 180, 40)])
    controller.stop_scan()
    controller.set_theme_mode(theme)
    assert not controller.overlay.bubbles
    assert controller.last_scan_results == []
    assert controller._tr("controller.button.auto_scan") in controller.btn_30.text()


def test_stop_after_pause_returns_to_idle_and_clears_frozen_caption(controller, qtbot):
    controller.on_scan_complete([("暫停中的句子", 100, 100, 180, 40)])
    controller.start_auto_scan()
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    qtbot.mouseClick(controller.btn_stop, Qt.LeftButton)
    assert not controller.overlay.bubbles
    assert controller.last_scan_results == []
    assert controller._tr("controller.button.auto_scan") in controller.btn_30.text()


def test_pause_before_capture_prevents_the_delayed_scan_request(controller, qtbot):
    requests = []
    controller.request_scan.connect(lambda: requests.append(True))
    controller.start_auto_scan(base_interval=5000)
    controller.trigger_scan_sequence()
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    qtbot.wait(80)
    assert requests == []
    assert not controller.scan_in_progress


def test_resume_honors_interval_changed_while_paused(controller, qtbot):
    controller.start_auto_scan(base_interval=5000)
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    controller.cmb_scan_interval.setCurrentIndex(controller.cmb_scan_interval.findData(15))
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    assert controller.current_auto_interval == 15000
    assert controller.random_scan_center_seconds == 15
    assert controller.scan_in_progress
    assert not controller.auto_timer.isActive()
    controller.on_scan_complete([])
    assert controller.auto_timer.isActive()


def test_manual_translation_while_paused_updates_caption_without_restarting_auto_scan(controller, qtbot, monkeypatch):
    def scan(worker):
        worker._emit_scan_finished([("手動翻譯的下一句", 100, 100, 180, 40)])

    monkeypatch.setattr("cloudhime_workers.OCRWorker._run_scan_once", scan)
    controller.on_scan_complete([("慢慢閱讀中的句子", 100, 100, 180, 40)])
    controller.start_auto_scan()
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    qtbot.mouseClick(controller.btn_now, Qt.LeftButton)
    qtbot.waitUntil(lambda: controller.last_scan_results[0][0] == "手動翻譯的下一句", timeout=2000)
    assert controller.current_auto_interval == 0
    assert not controller.auto_timer.isActive()
    assert not controller.btn_30.isChecked()
    assert controller._tr("controller.button.auto_resume") in controller.btn_30.text()


def test_completion_releases_busy_buttons_after_cooldown(controller):
    controller.scan_in_progress = True
    controller.reset_immediate_btn()
    assert not controller.btn_now.isEnabled()
    controller.on_scan_complete([])
    assert controller.btn_now.isEnabled()


@pytest.mark.parametrize("message", ["Network error: retry", "文字が検出されませんでした", "沒有偵測到文字"])
def test_auto_scan_accepts_status_in_every_language(controller, message):
    controller.display_timer.start()
    controller.update_status(message)
    assert controller.lbl_status.text() == message


def test_language_switch_updates_idle_status_and_preserves_worker_error(controller):
    controller._set_status_text("controller.status.ready")
    for language in ("zh-TW", "en", "ja"):
        controller.set_ui_language(language, persist=False)
        assert controller.lbl_status.text() == controller._tr("controller.status.ready")
    controller.update_status("Service unavailable")
    controller.set_ui_language("zh-TW", persist=False)
    assert controller.lbl_status.text() == "Service unavailable"


def test_scan_requests_are_not_queued_while_busy(controller, monkeypatch, qtbot):
    dispatch = Mock()
    monkeypatch.setattr(controller, "_emit_scan_signal", dispatch)
    controller.trigger_scan_sequence()
    controller.trigger_scan_sequence()
    controller.on_immediate_click()
    qtbot.waitUntil(lambda: dispatch.call_count == 1)
    qtbot.wait(60)
    assert dispatch.call_count == 1


def test_translate_button_dispatches_worker_and_displays_result(controller, monkeypatch, qtbot):
    calls = []

    def scan(worker):
        calls.append(worker._active_scan_request.generation)
        worker._emit_scan_finished([("測試翻譯", 100, 100, 180, 40)])

    monkeypatch.setattr("cloudhime_workers.OCRWorker._run_scan_once", scan)
    controller.select_translation_provider("google")
    qtbot.mouseClick(controller.btn_now, Qt.LeftButton)
    qtbot.waitUntil(lambda: bool(calls), timeout=2000)
    qtbot.waitUntil(lambda: bool(controller.overlay.bubbles), timeout=2000)
    assert not controller.scan_in_progress
    assert controller.last_scan_results[0][0] == "測試翻譯"


def test_taskbar_icon_uses_product_artwork(controller):
    image = controller.windowIcon().pixmap(64, 64).toImage()
    assert not image.isNull()
    assert any(
        image.pixelColor(x, y).blue() > image.pixelColor(x, y).red() + 40
        for y in range(image.height()) for x in range(image.width())
    )


@pytest.mark.parametrize("provider", ["luna", "online_gemma"])
@pytest.mark.parametrize("exit_path", ["button", "toggle", "native"])
def test_abandoned_key_setup_keeps_previous_route(controller, provider, exit_path):
    controller.toggle_settings_window()
    settings = controller.settings_window
    original_chain = tuple(controller.provider_chain)
    settings.translation_panel.on_provider_selected(provider)
    assert controller._required_provider_setup() == provider
    if exit_path == "button":
        settings.btn_cancel.click()
    elif exit_path == "toggle":
        controller.toggle_settings_window()
    else:
        settings.close()
    assert not settings.isVisible()
    assert controller.pending_translation_provider_id is None
    assert controller._required_provider_setup() is None
    assert tuple(controller.provider_chain) == original_chain


def test_save_keeps_unconfigured_provider_visible(controller):
    controller.toggle_settings_window()
    settings = controller.settings_window
    settings.translation_panel.on_provider_selected("luna")
    settings.btn_save.click()
    assert settings.isVisible()
    assert controller.pending_translation_provider_id == "luna"
    assert settings.settings_tabs.currentIndex() == 0


def test_settings_fit_short_desktop_and_keep_portrait_visible(controller, monkeypatch, qtbot):
    available = QRect(1000, 0, 800, 600)
    monkeypatch.setattr(controller, "screen", lambda: type("Screen", (), {"availableGeometry": lambda self: available})())
    controller.toggle_settings_window()
    settings = controller.settings_window
    qtbot.wait(10)
    assert available.contains(settings.geometry())
    assert settings.princess_portrait.isVisible()
    assert settings.btn_save.isHidden()
    settings.settings_tabs.setCurrentIndex(2)
    assert settings.btn_save.isVisible()
    settings.resize(1120, 760)
    qtbot.wait(10)
    assert settings.princess_portrait.isVisible()
    controller.set_theme_mode("high_contrast")
    assert not settings.princess_portrait.isVisible()


def test_native_close_stops_threads_and_overlay(controller, qtbot):
    controller.overlay.show()
    controller.close()
    qtbot.waitUntil(lambda: getattr(controller, "_close_app_finished", False))
    assert not controller.ocr_thread.isRunning()
    assert not controller.isVisible()
    assert not controller.overlay.isVisible()


@pytest.mark.parametrize(
    "failed_saver", ["_persist_pending_api_key", "_persist_pending_openai_api_key"]
)
def test_native_close_asks_before_exiting_when_secret_save_fails(
    controller, monkeypatch, qtbot, failed_saver
):
    monkeypatch.setattr(controller, failed_saver, lambda: False)
    prompt = Mock(return_value=QMessageBox.No)
    monkeypatch.setattr(QMessageBox, "question", prompt)
    controller.close()
    prompt.assert_called_once()
    assert controller.isVisible()
    assert not controller._close_app_started
    assert controller.ocr_thread.isRunning()
    assert controller.btn_now.isEnabled()
    assert controller.btn_hotkey.isEnabled()
    assert controller.btn_30.isEnabled()
    assert not getattr(controller, "_close_app_finished", False)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.Yes)
    monkeypatch.setattr(controller, failed_saver, lambda: True)
    controller.close_app()
    # Async shutdown follows the rejected-close assertions so qtbot can drain
    # all owned Qt objects before its widget teardown.
    qtbot.waitUntil(lambda: getattr(controller, "_close_app_finished", False))


def test_dark_window_icons_resolve_css_rgba_foreground(qapp):
    image = chrome_icon("close", "rgba(255, 255, 255, 220)").pixmap(16, 16).toImage()
    ink = image.pixelColor(8, 8)
    assert ink.red() > 240
    assert ink.green() > 240
    assert ink.blue() > 240
    assert ink.alpha() > 0


@pytest.mark.parametrize(
    ("alpha", "expected"),
    [("0.5", 128), ("1.0", 255), ("1", 1), ("220", 220)],
)
def test_chrome_icon_rgba_alpha_supports_fractional_and_qt_integer_values(qapp, monkeypatch, alpha, expected):
    captured = []
    original_qpen = celestial_ui.QPen

    def record_pen(color, width):
        captured.append(color.alpha())
        return original_qpen(color, width)

    monkeypatch.setattr(celestial_ui, "QPen", record_pen)
    chrome_icon("close", f"rgba(255, 255, 255, {alpha})")
    assert captured == [expected]


def test_ocr_backend_unknown_state_still_starts_install(qtbot, monkeypatch):
    panel = OcrBackendSettingsPanel(SimpleNamespace(ui_language="en"))
    qtbot.addWidget(panel)
    backend_name = optional_backend_names()[0]
    started = []
    warnings = []
    monkeypatch.setattr("ocr_backend_panel.detect_backend_state", lambda _name: None)
    monkeypatch.setattr("ocr_backend_panel.QMessageBox.warning", lambda *_args: warnings.append(_args[-1]))
    monkeypatch.setattr(panel, "_start_backend_install", lambda name: started.append(name))
    monkeypatch.setattr(panel, "_set_controller_backend_enabled", lambda *_args: None)
    monkeypatch.setattr(panel, "sync_from_controller", lambda: None)

    panel.on_backend_toggled(backend_name, True)
    panel._on_install_finished(backend_name, True, "Install succeeded but backend state is unknown.")

    assert started == [backend_name]
    assert warnings == ["Install succeeded but backend state is unknown."]


def test_native_close_is_rejected_when_settings_save_fails(controller, monkeypatch, qtbot):
    monkeypatch.setattr(controller, "save_settings", lambda: False)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.No)
    controller.close()
    assert controller.isVisible()
    assert not controller._close_app_started
    assert controller.ocr_thread.isRunning()
    assert controller.lbl_status.text() == controller._tr("settings_save_failed")
    assert controller.btn_now.isEnabled()
    assert controller.btn_hotkey.isEnabled()
    assert controller.btn_30.isEnabled()
    monkeypatch.setattr(controller, "save_settings", lambda: True)
    controller.close_app()
    qtbot.waitUntil(lambda: getattr(controller, "_close_app_finished", False))


def test_native_close_can_discard_settings_after_save_failure(controller, monkeypatch, qtbot):
    monkeypatch.setattr(controller, "save_settings", lambda: False)
    prompt = Mock(return_value=QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "question", prompt)
    controller.close()
    prompt.assert_called_once()
    assert prompt.call_args.args[-1] == QMessageBox.No
    qtbot.waitUntil(lambda: getattr(controller, "_close_app_finished", False))
    assert not controller.isVisible()
    assert not controller.ocr_thread.isRunning()


@pytest.mark.parametrize(
    "failed_saver", ["_persist_pending_api_key", "_persist_pending_openai_api_key"]
)
def test_secret_save_failure_can_be_confirmed_before_exit(
    controller, monkeypatch, qtbot, failed_saver
):
    monkeypatch.setattr(controller, failed_saver, lambda: False)
    prompt = Mock(return_value=QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "question", prompt)
    controller.close()
    prompt.assert_called_once()
    qtbot.waitUntil(lambda: getattr(controller, "_close_app_finished", False))
    assert not controller.isVisible()
    assert not controller.ocr_thread.isRunning()


@pytest.mark.parametrize(
    ("raw_temperature", "raw_repeat", "expected_temperature", "expected_repeat"),
    [
        ("oops", None, 0.2, 1.15),
        (float("nan"), float("inf"), 0.2, 1.15),
        (-1, 0.5, 0.0, 1.0),
        (2, 3, 1.0, 2.0),
    ],
)
def test_load_settings_sanitizes_local_gemma_values_for_controller_and_worker(
    controller, monkeypatch, raw_temperature, raw_repeat, expected_temperature, expected_repeat
):
    raw = {
        "local_gemma_temperature": raw_temperature,
        "local_gemma_repeat_penalty": raw_repeat,
    }
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda paths: (raw, None))
    controller.load_settings()

    assert controller.local_gemma_temperature == expected_temperature
    assert controller.local_gemma_repeat_penalty == expected_repeat
    assert controller.worker.local_gemma_temperature == expected_temperature
    assert controller.worker.local_gemma_repeat_penalty == expected_repeat


@pytest.mark.parametrize("mode", ["region", "fullscreen"])
@pytest.mark.parametrize("cancel_action", ["escape", "small_drag"])
def test_cancelled_reselection_keeps_previous_area_and_mode(controller, qtbot, mode, cancel_action):
    original = (40, 120, 220, 100)
    controller.on_region_selected(original)
    controller.set_scan_mode(mode)
    generation = controller.scan_generation
    controller.begin_region_selection()
    selection = controller.selection_overlay
    if cancel_action == "escape":
        qtbot.keyClick(selection, Qt.Key_Escape)
    else:
        qtbot.mousePress(selection, Qt.LeftButton, pos=QPoint(60, 150))
        qtbot.mouseMove(selection, QPoint(62, 152))
        qtbot.mouseRelease(selection, Qt.LeftButton, pos=QPoint(62, 152))
    assert not selection.isVisible()
    assert controller.isVisible()
    assert controller.selected_region == original
    assert controller.worker.scan_region == original
    assert controller.scan_mode == mode
    assert controller.btn_mode_region.isChecked() == (mode == "region")
    assert controller.region_frame.isVisible() == (mode == "region")
    assert controller.scan_generation == generation + 1
    assert controller.current_auto_interval == 0
    assert controller.lbl_status.text() == controller._tr("controller.status.selection_cancelled")


def test_first_selection_cancel_stays_in_fullscreen(controller, qtbot):
    controller.begin_region_selection()
    qtbot.keyClick(controller.selection_overlay, Qt.Key_Escape)
    assert controller.selected_region is None
    assert controller.scan_mode == "fullscreen"
    assert controller.btn_mode_full.isChecked()


@pytest.mark.parametrize("auto_state", ["running", "paused", "idle"])
def test_cancelled_reselection_restores_reading_and_scan_state(controller, qtbot, auto_state):
    controller.on_region_selected((40, 120, 220, 100))
    controller.region_render_mode = "screenshot"
    results = [("First", 50, 130, 100, 20), ("Second", 50, 160, 100, 20)]
    controller.on_scan_complete(results)
    if auto_state != "idle":
        controller.start_auto_scan(base_interval=5000)
        if auto_state == "paused":
            controller.pause_auto_scan()
    old_generation = controller.scan_generation
    controller.begin_region_selection()
    assert not controller.overlay.isVisible()
    qtbot.keyClick(controller.selection_overlay, Qt.Key_Escape)
    assert controller.overlay.isVisible()
    assert controller.last_scan_results == results
    assert controller.scan_generation == old_generation + 1
    assert controller.current_auto_interval == (5000 if auto_state == "running" else 0)
    assert controller._paused_auto_interval == (5000 if auto_state == "paused" else 0)
    assert controller.auto_timer.isActive() == (auto_state == "running")
    controller.region_render_mode = "bubble"
    controller.refresh_overlay_from_last_results()
    assert controller.overlay.snapshot_results() == results


@pytest.mark.parametrize(
    ("language", "theme", "render_mode", "expected_bubbles"),
    [
        ("zh-TW", "dark", "bubble", 2),
        ("en", "light", "screenshot", 1),
        ("ja", "dark", "relief", 2),
    ],
)
def test_localized_render_modes_keep_captions_through_auto_scan_and_cancelled_selection(
    controller, qtbot, language, theme, render_mode, expected_bubbles,
):
    controller.on_region_selected((40, 120, 420, 180))
    controller.toggle_settings_window()
    settings = controller.settings_window

    language_index = settings.cmb_ui_language_chip.findData(language)
    assert language_index >= 0
    settings.cmb_ui_language_chip.setCurrentIndex(language_index)
    theme_index = settings.cmb_theme_mode_chip.findData(theme)
    assert theme_index >= 0
    settings.cmb_theme_mode_chip.setCurrentIndex(theme_index)
    render_button = {
        "bubble": settings.btn_render_bubble,
        "screenshot": settings.btn_render_screenshot,
        "relief": settings.btn_render_relief,
    }[render_mode]
    render_button.click()
    settings.slider_relief_offset_x.setValue(18)
    settings.slider_relief_offset_y.setValue(-12)
    settings.spin_relief_font.setValue(32)

    assert controller.ui_language == language
    assert controller.theme_mode == theme
    assert controller.region_render_mode == render_mode
    assert controller.region_relief_offset_x == 18
    assert controller.region_relief_offset_y == -12
    assert controller.region_relief_font_pt == 32
    assert controller.overlay.relief_offset_x == 18
    assert controller.overlay.relief_offset_y == -12
    assert controller.overlay.relief_font_pt == 32

    results = [
        ("第一行 / First line / 一行目", 60, 140, 180, 32),
        ("第二行 / Second line / 二行目", 60, 180, 190, 32),
    ]
    controller.on_scan_complete(results)
    assert len(controller.overlay.bubbles) == expected_bubbles
    assert controller.last_scan_results == results
    original_texts = [bubble.text() for bubble in controller.overlay.bubbles]

    settings.hide()
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    assert controller.current_auto_interval > 0
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    assert controller.current_auto_interval == 0
    assert controller._paused_auto_interval > 0
    assert [bubble.text() for bubble in controller.overlay.bubbles] == original_texts

    controller.btn_30.setFocus()
    qtbot.keyClick(controller.btn_30, Qt.Key_Space)
    assert controller.current_auto_interval > 0
    controller.begin_region_selection()
    qtbot.keyClick(controller.selection_overlay, Qt.Key_Escape)

    assert controller.overlay.isVisible()
    assert controller.last_scan_results == results
    assert [bubble.text() for bubble in controller.overlay.bubbles] == original_texts
    assert controller.region_render_mode == render_mode
    assert controller.theme_mode == theme
    assert controller.ui_language == language
    assert controller.overlay.relief_offset_x == 18
    assert controller.overlay.relief_offset_y == -12
    assert controller.overlay.relief_font_pt == 32
    assert controller.current_auto_interval > 0

    render_dir = os.environ.get("CLOUDHIME_TEST_RENDER_DIR")
    if render_dir:
        output_dir = Path(render_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        stem = f"reading-{language}-{theme}-{render_mode}"
        assert controller.grab().save(str(output_dir / f"{stem}-controller.png"))
        assert controller.overlay.grab().save(str(output_dir / f"{stem}-captions.png"))


def test_accepting_new_region_discards_old_caption_restore_state(controller):
    controller.on_region_selected((40, 120, 220, 100))
    controller.on_scan_complete([("Old region", 50, 130, 100, 20)])
    controller.begin_region_selection()
    controller.on_region_selected((400, 200, 100, 100))
    assert not controller.last_scan_results
    assert not controller.overlay.bubbles
    assert controller._selection_restore_state is None


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_selection_feedback_tracks_drag_and_commits_the_shown_area(controller, qtbot, language):
    controller.set_ui_language(language, persist=False)
    controller.begin_region_selection()
    selection = controller.selection_overlay
    assert "Esc" in selection.selection_hint.text()
    assert selection.selection_hint.testAttribute(Qt.WA_TransparentForMouseEvents)
    qtbot.mousePress(selection, Qt.LeftButton, pos=QPoint(320, 280))
    qtbot.mouseMove(selection, QPoint(100, 150))
    rect = selection.current_rect.normalized()
    assert f"{rect.width()} × {rect.height()}" in selection.selection_hint.text()
    assert selection.selection_hint.accessibleName() == selection.selection_hint.text()
    qtbot.mouseRelease(selection, Qt.LeftButton, pos=QPoint(100, 150))
    assert controller.selected_region == (rect.x(), rect.y(), rect.width(), rect.height())
    assert controller.scan_mode == "region"
    assert not selection.isVisible()


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_auto_scan_feedback_follows_timer_and_preserves_worker_status(controller, monkeypatch, language):
    controller.set_ui_language(language, persist=False)
    monkeypatch.setattr(controller, "get_random_scan_delay_ms", lambda: 2400)
    monkeypatch.setattr(controller, "_emit_scan_signal", lambda *args: None)
    controller.start_auto_scan()
    assert controller.scan_in_progress
    assert not controller.auto_timer.isActive()
    controller.on_scan_complete([])
    assert controller.auto_timer.isActive()
    assert controller.countdown_seconds == 3
    assert controller._tr("controller.button.auto_wait", seconds=3) in controller.btn_30.text()
    controller.update_status("Service unavailable — retry")
    controller.update_countdown_label()
    assert controller.lbl_status.text() == "Service unavailable — retry"
    controller.trigger_scan_sequence()
    assert controller._tr("controller.button.auto_busy") in controller.btn_30.text()
    assert not controller.btn_now.isEnabled()
    assert not controller.btn_hotkey.isEnabled()
    assert controller.btn_now.text() == controller._tr("controller.button.translating")
    controller.on_scan_complete([])
    assert controller._tr("controller.button.auto_wait", seconds=3) in controller.btn_30.text()
    assert controller.btn_now.isEnabled()
    controller.stop_scan()
    assert not controller.auto_timer.isActive()
    assert controller._tr("controller.button.auto_scan") in controller.btn_30.text()


@pytest.mark.parametrize("language,theme", [("zh-TW", "light"), ("en", "dark"), ("ja", "high_contrast")])
def test_auto_start_and_resume_submit_once_before_interval(controller, qtbot, monkeypatch, language, theme):
    requests = []
    controller.request_scan.disconnect()
    controller.request_scan.connect(lambda: requests.append(controller.scan_generation))
    controller.set_ui_language(language, persist=False)
    controller.set_theme_mode(theme)
    monkeypatch.setattr(controller, "get_random_scan_delay_ms", lambda: 10000)
    caption = [("A quiet moment to read", 100, 100, 200, 40)]
    controller.on_scan_complete(caption)
    bubble = controller.overlay.bubbles[0]

    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    assert controller.scan_in_progress
    assert not controller.auto_timer.isActive()
    qtbot.waitUntil(lambda: len(requests) == 1, timeout=1500)
    assert controller.overlay.bubbles[0] is bubble
    controller.start_auto_scan()  # Repeated command joins the existing work.
    qtbot.wait(80)
    assert len(requests) == 1
    assert not controller.auto_timer.isActive()
    controller.on_scan_complete(caption)
    assert 9000 <= controller.auto_timer.remainingTime() <= 10000

    controller.btn_30.setFocus()
    qtbot.keyClick(controller.btn_30, Qt.Key_Space)
    assert not controller.auto_timer.isActive()
    assert controller.overlay.snapshot_results() == caption
    render_dir = os.environ.get("CLOUDHIME_PLAY_FLOW_RENDER_DIR")
    if render_dir:
        out = Path(render_dir)
        out.mkdir(parents=True, exist_ok=True)
        assert controller.grab().save(str(out / f"paused-{language}.png"))
    qtbot.keyClick(controller.btn_30, Qt.Key_Space)
    assert controller.scan_in_progress
    assert not controller.auto_timer.isActive()
    qtbot.waitUntil(lambda: len(requests) == 2, timeout=1500)
    assert requests[1] > requests[0]
    controller.on_scan_complete_for_generation(requests[0], [("Stale", 0, 0, 100, 30)])
    assert controller.scan_in_progress
    assert controller.overlay.snapshot_results() == caption
    if render_dir:
        assert controller.grab().save(str(out / f"resuming-{language}.png"))
    controller.stop_scan()
    assert not controller.auto_timer.isActive()
    assert not controller.scan_in_progress


def test_auto_start_during_manual_cooldown_uses_remaining_wait(controller, qtbot):
    requests = []
    controller.request_scan.disconnect()
    controller.request_scan.connect(lambda: requests.append(True))
    controller.cooldown_timer.start(300)
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    assert not controller.scan_in_progress
    assert 0 < controller.auto_timer.remainingTime() <= 300
    assert requests == []
    qtbot.waitUntil(lambda: len(requests) == 1, timeout=1500)
    assert controller.scan_in_progress
    assert not controller.auto_timer.isActive()
    controller.stop_scan()


def test_auto_can_join_manual_scan_without_adding_a_request(controller, qtbot):
    requests = []
    controller.request_scan.disconnect()
    controller.request_scan.connect(lambda: requests.append(True))
    qtbot.mouseClick(controller.btn_now, Qt.LeftButton)
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    qtbot.waitUntil(lambda: len(requests) == 1, timeout=1500)
    qtbot.wait(80)
    assert len(requests) == 1
    assert not controller.auto_timer.isActive()
    controller.on_scan_complete([])
    assert controller.auto_timer.isActive()


def test_quick_pause_resume_cancels_old_delayed_dispatch(controller, qtbot):
    requests = []
    controller.request_scan.disconnect()
    controller.request_scan.connect(lambda: requests.append(controller.scan_generation))
    for _ in range(3):
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
    qtbot.wait(100)
    assert requests == [controller.scan_generation]
    controller.stop_scan()
    controller._shutdown_pending = True
    controller.start_auto_scan()
    assert controller.current_auto_interval == 0
    assert not controller.scan_in_progress


def test_resume_during_slow_worker_keeps_ui_responsive_and_discards_old_result(controller, qtbot, monkeypatch):
    from threading import Event

    entered, release = Event(), Event()
    generations = []

    def scan(worker):
        generations.append(worker._active_scan_request.generation)
        if len(generations) == 1:
            entered.set()
            release.wait(3)
            worker._emit_scan_finished([("Old result", 100, 100, 200, 40)])
        else:
            worker._emit_scan_finished([("Current result", 100, 100, 200, 40)])

    monkeypatch.setattr("cloudhime_workers.OCRWorker._run_scan_once", scan)
    caption = [("Keep reading", 100, 100, 200, 40)]
    controller.on_scan_complete(caption)
    try:
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
        qtbot.waitUntil(entered.is_set, timeout=1500)
        qtbot.mouseClick(controller.btn_theme, Qt.LeftButton)
        assert controller.settings_window.isVisible()
        controller.settings_window.close()
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
        qtbot.wait(80)
        assert len(generations) == 1  # Existing worker remains serial.
        assert controller.overlay.snapshot_results() == caption
        assert controller.scan_in_progress
        release.set()
        qtbot.waitUntil(lambda: controller.last_scan_results[0][0] == "Current result", timeout=2000)
        assert len(generations) == 2
        assert generations[0] < generations[1]
        assert controller.auto_timer.isActive()
        qtbot.mouseClick(controller.btn_stop, Qt.LeftButton)
        assert not controller.overlay.bubbles
    finally:
        release.set()
