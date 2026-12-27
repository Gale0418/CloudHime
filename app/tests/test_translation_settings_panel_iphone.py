"""Focused interaction checks for the translation engine settings surface."""

from types import SimpleNamespace

import pytest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLineEdit

from translation_settings_panel import ONLINE_GEMMA_MODEL_IDS, TranslationSettingsPanel


class _DummyWorker:
    google_api_key = ""
    use_gemma_translation = True
    gemma_auto_switch_enabled = False


class _DummyController:
    gemma_prompt = "test prompt"
    local_gemma_temperature = 0.2
    local_gemma_repeat_penalty = 1.15
    local_multimodal_enabled = True
    local_multimodal_base_url = "http://127.0.0.1:8080/v1"
    local_multimodal_model = "translategemma-4b-it-local"
    local_multimodal_timeout_seconds = 20

    def __init__(self):
        self.worker = _DummyWorker()
        self.pending_translation_provider_id = None

    class cmb_ai_model:
        @staticmethod
        def currentIndex():
            return 0

    def toggle_ai_translation(self, _value):
        pass

    def on_api_key_changed(self, _value):
        pass

    def on_ai_model_changed(self, _index):
        pass

    def stage_translation_provider_setup(self, provider_id):
        self.pending_translation_provider_id = provider_id

    def set_gemma_auto_switch_mode(self, _value):
        pass

    def get_default_gemma_prompt(self):
        return "default prompt"


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
@pytest.mark.parametrize("theme", ["light", "dark"])
def test_engine_selection_keeps_status_privacy_and_controls_clear(qtbot, language, theme):
    controller = _DummyController()
    controller.ui_language = language
    panel = TranslationSettingsPanel(
        controller,
        [
            ("Local", "gemma-3-4b-it-local"),
            ("Gemma 4 26B", "gemma-4-26b-a4b-it"),
            ("Gemma 4 31B", "gemma-4-31b-it"),
        ],
    )
    qtbot.addWidget(panel)
    panel.update_theme(theme)
    panel.resize(337, 720)
    panel.show()
    qtbot.wait(10)

    assert panel.provider_choice_buttons["google"].isChecked()
    assert panel.provider_choice_rows["google"].status_label.isVisible()
    assert panel.provider_choice_rows["google"].status_label.text()
    assert panel.provider_choice_rows["online_gemma"].status_label.isVisible()
    assert panel.lbl_translate_mode.text()
    assert panel.lbl_translate_hint.text()

    # Choose Online Gemma as a user would. Its selected status lives in the
    # disclosure header, while the unselected choices retain comparison status.
    panel.provider_choice_buttons["online_gemma"].setFocus()
    qtbot.keyClick(panel.provider_choice_buttons["online_gemma"], Qt.Key_Space)
    qtbot.wait(10)
    assert panel._selected_provider_id == "online_gemma"
    assert controller.pending_translation_provider_id == "online_gemma"
    assert panel.provider_choice_rows["online_gemma"].status_label.isVisible()
    assert panel.provider_choice_rows["online_gemma"].status_label.text()
    online_choice = panel.provider_choice_rows["online_gemma"]
    assert panel.lbl_translate_summary.text() == (
        f"{online_choice.name_label.text()} · {online_choice.status_label.text()}"
    )
    online = panel.provider_disclosures["online_gemma"]
    assert online.isVisible()
    assert online.header.text()
    status_row = panel.provider_status_rows["online_gemma"]
    assert status_row["name"].isHidden()
    assert status_row["status"].isHidden()
    assert status_row["detail"].isVisible()
    assert panel.lbl_online_gemma.isHidden()
    assert panel.provider_choice_rows["online_gemma"].status_label.text() in online.header.accessibleName()
    assert len(ONLINE_GEMMA_MODEL_IDS) == 2
    assert {row["name"].text() for row in panel.online_gemma_model_rows.values()} == set(
        ONLINE_GEMMA_MODEL_IDS
    )

    note = panel.lbl_data_use.text()
    disclosure_terms = {
        "zh-TW": ("免費服務", "人工審閱", "地區及條款"),
        "en": ("Free services", "people review", "region and terms"),
        "ja": ("無料サービス", "人による確認", "地域や規約"),
    }[language]
    assert all(term in note for term in disclosure_terms)
    assert panel.lbl_data_use.isVisible()
    assert panel.lbl_data_use.accessibleName() == note

    # Keep the disclosure header in the native focus viewport for the keyboard
    # activation check; the compact viewport is verified after it is expanded.
    panel.resize(500, 900)
    qtbot.wait(10)
    panel.translation_scroll_area.ensureWidgetVisible(online.header, 12, 12)
    qtbot.wait(10)
    assert online.expanded
    online.header.setFocus()
    qtbot.keyClick(online.header, Qt.Key_Space)
    qtbot.wait(10)
    assert not online.body.isVisible()
    qtbot.keyClick(online.header, Qt.Key_Space)
    qtbot.wait(10)
    assert online.body.isVisible()
    assert panel.input_api_key.isVisible()
    assert all(row["status"].isVisible() for row in panel.online_gemma_model_rows.values())
    panel.input_api_key.setText("fake-ui-test-secret")
    assert "fake-ui-test-secret" not in online.header.accessibleName()
    assert "fake-ui-test-secret" not in online.header.accessibleDescription()
    assert "fake-ui-test-secret" not in panel.input_api_key.accessibleName()
    assert {row["name"].text() for row in panel.online_gemma_model_rows.values()} == set(
        ONLINE_GEMMA_MODEL_IDS
    )

    panel.resize(337, 720)
    panel.translation_scroll_area.ensureWidgetVisible(panel.input_api_key, 12, 24)
    qtbot.wait(10)
    viewport_width = panel.translation_scroll_area.viewport().width()
    assert panel.translation_content.width() <= viewport_width
    assert panel.lbl_data_use.width() <= viewport_width
    assert panel.lbl_data_use.heightForWidth(panel.lbl_data_use.width()) <= panel.lbl_data_use.height()
    assert panel.input_api_key.width() > 0
    assert panel.btn_api_key_visible.width() >= 60
    qtbot.mouseClick(panel.btn_api_key_visible, Qt.LeftButton)
    assert panel.input_api_key.echoMode() == QLineEdit.Normal
    assert "fake-ui-test-secret" not in online.header.accessibleName()
    qtbot.mouseClick(panel.btn_api_key_visible, Qt.LeftButton)
    assert panel.input_api_key.echoMode() == QLineEdit.Password

    # Switching away replaces the provider-specific disclosure; the free
    # service notice must not remain in another provider's visible copy.
    panel._set_provider_choice("google")
    assert panel._selected_provider_id == "google"
    assert panel.provider_disclosures["online_gemma"].isHidden()
    assert panel.provider_choice_rows["google"].status_label.isVisible()
    assert panel.provider_choice_rows["online_gemma"].status_label.isVisible()
    assert not any(term in panel.lbl_data_use.text() for term in disclosure_terms)


def test_pending_summary_keeps_loading_errors_verification_and_cancel_state(qtbot, monkeypatch):
    controller = _DummyController()
    controller.ui_language = "en"
    panel = TranslationSettingsPanel(
        controller,
        [("Local", "gemma-3-4b-it-local"), ("Remote", "gemma-4-31b-it")],
    )
    qtbot.addWidget(panel)
    panel.show()
    panel.on_provider_selected("online_gemma")
    assert controller.pending_translation_provider_id == "online_gemma"
    assert panel.lbl_translate_summary.text() == "Online Gemma · Needs setup"

    # An in-progress availability check retains the provider health summary.
    panel._model_availability_checking = True
    loading_summary = panel._provider_health().summary
    panel.update_translate_summary()
    assert panel.lbl_translate_summary.text() == loading_summary

    # A real health error must not be overwritten by the pending setup pill.
    panel._model_availability_checking = False
    error_health = SimpleNamespace(
        code="active_error",
        summary="The active engine failed",
        detail="Retry the active engine.",
        tone="danger",
    )
    monkeypatch.setattr(panel, "_provider_health", lambda **_kwargs: error_health)
    panel.update_translate_summary()
    assert panel.lbl_translate_summary.text() == error_health.summary
    assert panel.lbl_translate_health_detail.text() == error_health.detail

    # Verified is a distinct provider state and remains visible in its header.
    monkeypatch.undo()
    controller.pending_translation_provider_id = "luna"
    panel._set_provider_choice("luna")
    controller.openai_enabled = True
    panel.chk_luna_enabled.setChecked(True)
    panel.input_luna_api_key.setText("fake-luna-test-key")
    panel.set_luna_connection_state("verified")
    assert panel.provider_choice_rows["luna"].status_label.text() == "Verified"
    assert "Verified" in panel.provider_disclosures["luna"].header.accessibleName()

    # Canceling the staged change restores the persisted Google route and note.
    controller.pending_translation_provider_id = None
    controller.provider_chain = ("google",)
    controller.worker.use_gemma_translation = False
    panel.sync_from_controller()
    assert panel.provider_choice_buttons["google"].isChecked()
    assert "Online Gemma · Needs setup" != panel.lbl_translate_summary.text()
    assert "Google" in panel.lbl_data_use.text()

