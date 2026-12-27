from __future__ import annotations

import builtins
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QSizePolicy, QVBoxLayout, QWidget

from ocr_backend_catalog import optional_backend_names
from ocr_backend_panel import OcrBackendSettingsPanel
from ui_fonts import apply_ui_font
from ui_copy import get_copy, localize_ocr_detail
from CloudHime import Controller, OverlayWindow


class _Controller:
    def __init__(self, chain, language="en"):
        self.ui_language = language
        self.ocr_backend_chain = list(chain)
        self.google_ocr_enabled = False
        self.chain_updates = []

    def get_ocr_backend_chain(self):
        return list(self.ocr_backend_chain)

    def set_ocr_backend_chain(self, chain):
        self.ocr_backend_chain = list(chain)
        self.chain_updates.append(list(chain))


@pytest.mark.parametrize("language", ["en", "ja", "zh-TW"])
def test_packaged_note_is_visible_and_explains_language_pack(qtbot, monkeypatch, language):
    monkeypatch.setattr("ocr_backend_panel.sys.frozen", True, raising=False)
    panel = OcrBackendSettingsPanel(_Controller(["windows"], language))
    qtbot.addWidget(panel)
    panel.show()

    expected = get_copy("ocr_backend_packaged_availability", language)
    assert panel.lbl_availability.isVisible()
    assert panel.lbl_availability.text() == expected
    assert "Windows" in expected
    assert {"en": "Local OCR", "ja": "ローカル OCR", "zh-TW": "本機 OCR"}[language] in expected
    assert any(word in expected.lower() for word in ("language pack", "言語パック", "語言套件"))
    expected_tooltip = get_copy("ocr_backend_packaged_unavailable", language)
    assert all(
        panel._backend_buttons[name].toolTip() == expected_tooltip
        for name in optional_backend_names()
    )
    assert "source mode" not in expected_tooltip.lower()
    assert "ソースコード" not in expected_tooltip
    assert "原始碼模式" not in expected_tooltip


@pytest.mark.parametrize("language", ["en", "ja", "zh-TW"])
def test_packaged_summary_keeps_google_ocr_visible(qtbot, monkeypatch, language):
    monkeypatch.setattr("ocr_backend_panel.sys.frozen", True, raising=False)
    controller = _Controller(["windows", "tesseract"], language)
    controller.google_ocr_enabled = True
    panel = OcrBackendSettingsPanel(controller)
    qtbot.addWidget(panel)

    assert "Windows OCR + GoogleOCR" in panel.toolTip()
    assert "Tesseract" not in panel.toolTip()
    assert panel.lbl_availability.text() == get_copy("ocr_backend_packaged_availability", language)
    summary = get_copy("ocr_backend_packaged_summary", language)
    assert summary in panel.toolTip()
    assert "source mode" not in summary.lower()
    assert "ソースコード" not in summary
    assert "原始碼模式" not in summary


def test_packaged_optional_buttons_are_inert_and_keep_saved_chain(qtbot, monkeypatch):
    monkeypatch.setattr("ocr_backend_panel.sys.frozen", True, raising=False)
    old_chain = ["windows", "tesseract", "easyocr", "rapidocr"]
    controller = _Controller(old_chain)
    panel = OcrBackendSettingsPanel(controller)
    qtbot.addWidget(panel)
    started = []
    monkeypatch.setattr(panel, "_start_backend_install", lambda name: started.append(name))

    assert all(not panel._backend_buttons[name].isEnabled() for name in optional_backend_names())
    assert all(not panel._backend_buttons[name].isChecked() for name in optional_backend_names())

    panel.on_backend_toggled("tesseract", True)

    assert controller.ocr_backend_chain == old_chain
    assert controller.chain_updates == []
    assert started == []
    assert not panel._backend_buttons["tesseract"].isEnabled()
    assert not panel._backend_buttons["tesseract"].isChecked()
    assert "RapidOCR" not in panel.toolTip()
    assert "Tesseract" not in panel.toolTip()
    assert "EasyOCR" not in panel.toolTip()
    assert "inactive" in panel.toolTip()
    assert "preserved" in panel.toolTip()
    for backend_name in optional_backend_names():
        assert "Unavailable" in panel._backend_buttons[backend_name].toolTip()
        assert "preserved" in panel._backend_buttons[backend_name].toolTip()

    monkeypatch.setattr("ocr_backend_panel.sys.frozen", False, raising=False)
    panel.sync_from_controller()
    assert all(panel._backend_buttons[name].isEnabled() for name in optional_backend_names())
    assert all(panel._backend_buttons[name].isChecked() for name in ("tesseract", "easyocr", "rapidocr"))
    assert controller.ocr_backend_chain == old_chain


def test_source_mode_keeps_optional_backend_toggle_and_install(qtbot, monkeypatch):
    monkeypatch.setattr("ocr_backend_panel.sys.frozen", False, raising=False)
    controller = _Controller(["windows"])
    panel = OcrBackendSettingsPanel(controller)
    qtbot.addWidget(panel)
    started = []
    monkeypatch.setattr(
        "ocr_backend_panel.detect_backend_state",
        lambda _name: SimpleNamespace(available=False, detail="Needs package"),
    )
    monkeypatch.setattr(panel, "_start_backend_install", lambda name: started.append(name))

    assert all(panel._backend_buttons[name].isEnabled() for name in optional_backend_names())
    assert not panel.lbl_availability.isVisible()

    panel.on_backend_toggled("tesseract", True)

    assert controller.ocr_backend_chain == ["windows", "tesseract"]
    assert controller.chain_updates == [["windows", "tesseract"]]
    assert started == ["tesseract"]
    assert "Tesseract" in panel.toolTip()
    assert "packaged version" not in panel.toolTip()


def test_easyocr_ui_probe_checks_dependencies_without_importing_torch(monkeypatch):
    from ocr_backend_panel import _detect_backend_state_for_ui

    real_import = builtins.__import__
    module_specs = {"easyocr", "torch", "torchvision"}
    monkeypatch.setattr(
        "ocr_backend_panel.importlib.util.find_spec",
        lambda name: object() if name in module_specs else None,
    )

    def reject_torch_import(name, *args, **kwargs):
        if name == "torch" or name.startswith("torch."):
            raise AssertionError("UI availability probe must not import torch")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_torch_import)
    detected = _detect_backend_state_for_ui("easyocr")
    assert detected.installed and detected.available
    assert detected.detail == "OCR packages found; runtime not verified."
    assert {
        language: localize_ocr_detail(detected.detail, language)
        for language in ("en", "ja", "zh-TW")
    } == {
        "en": "OCR packages found; runtime not verified.",
        "ja": "OCR パッケージを確認しました。実行環境は未検証です。",
        "zh-TW": "已找到 OCR 套件；執行環境尚未驗證。",
    }

    module_specs.remove("torchvision")
    missing = _detect_backend_state_for_ui("easyocr")
    assert not missing.installed and not missing.available
    assert localize_ocr_detail(missing.detail, "zh-TW") == "需要 easyocr / torch / torchvision"


@pytest.mark.parametrize(
    ("theme", "language", "background", "foreground"),
    [
        ("light", "zh-TW", "#F2F2F7", "#1C1C1E"),
        ("dark", "zh-TW", "#1C1C1E", "#FFFFFF"),
        ("high_contrast", "zh-TW", "#121212", "#FFFFFF"),
        ("light", "en", "#F2F2F7", "#1C1C1E"),
        ("light", "ja", "#F2F2F7", "#1C1C1E"),
    ],
)
def test_embedded_policy_wraps_notice_and_keeps_buttons_visible(
    qtbot, monkeypatch, theme, language, background, foreground
):
    monkeypatch.setattr("ocr_backend_panel.sys.frozen", True, raising=False)
    app = QApplication.instance()
    apply_ui_font(language, app)
    host = QWidget()
    host.setAutoFillBackground(True)
    palette = host.palette()
    palette.setColor(QPalette.Window, QColor(background))
    palette.setColor(QPalette.WindowText, QColor(foreground))
    host.setPalette(palette)
    layout = QVBoxLayout(host)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setAlignment(Qt.AlignTop)
    panel = OcrBackendSettingsPanel(_Controller(["windows", "tesseract"], language))
    panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    panel.update_theme(theme)
    layout.addWidget(panel)
    host.resize(350, 180)
    qtbot.addWidget(host)
    host.show()
    qtbot.wait(1)

    assert panel.width() == 326
    assert panel.lbl_availability.isVisible()
    assert panel.lbl_availability.hasHeightForWidth()
    assert panel.lbl_availability.height() >= panel.lbl_availability.heightForWidth(
        panel.lbl_availability.width()
    )
    assert panel.height() >= panel.layout().heightForWidth(panel.width())
    assert panel.lbl_availability.geometry().bottom() < panel.segment_container.geometry().top()
    assert panel.segment_container.height() >= 48
    assert all(
        button.geometry().bottom() <= panel.segment_container.contentsRect().bottom()
        for button in panel._backend_buttons.values()
    )
    assert panel.segment_container.geometry().bottom() <= panel.rect().bottom()


def test_embedded_source_policy_keeps_compact_height_and_buttons_visible(qtbot, monkeypatch):
    monkeypatch.setattr("ocr_backend_panel.sys.frozen", False, raising=False)
    host = QWidget()
    layout = QVBoxLayout(host)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setAlignment(Qt.AlignTop)
    panel = OcrBackendSettingsPanel(_Controller(["windows", "tesseract"]))
    panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
    layout.addWidget(panel)
    host.resize(350, 180)
    qtbot.addWidget(host)
    host.show()
    qtbot.wait(1)

    assert not panel.lbl_availability.isVisible()
    assert panel.height() < 100
    assert panel.height() >= panel.layout().heightForWidth(panel.width())
    assert panel.segment_container.height() >= 48
    assert all(
        button.geometry().bottom() <= panel.segment_container.contentsRect().bottom()
        for button in panel._backend_buttons.values()
    )
    assert panel.segment_container.geometry().bottom() <= panel.rect().bottom()


def test_real_settings_window_ocr_panel_respects_frozen_layout(qtbot, monkeypatch):
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.register_hotkey",
        lambda *_args: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey",
        lambda *_args: None,
        raising=False,
    )
    monkeypatch.setattr(
        "cloudhime_ui.load_settings_data",
        lambda _paths: ({"ocr_backend_chain": ["windows", "tesseract"]}, None),
        raising=False,
    )
    monkeypatch.setattr(Controller, "save_settings", lambda _self: True, raising=False)
    monkeypatch.setattr(QApplication, "quit", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("cloudhime_ui.SecretStore.get", lambda _self: "")
    monkeypatch.setattr(
        "cloudhime_ui.SecretStore.legacy_sources_disabled",
        lambda _self: True,
    )
    monkeypatch.setattr("cloudhime_ui._read_api_key_from_env_files", lambda _paths: "")
    monkeypatch.delenv("CLOUDHIME_GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr("cloudhime_workers.OCRWorker.request_local_vision_start", lambda _self: None)
    monkeypatch.setattr(
        OcrBackendSettingsPanel,
        "_is_packaged_runtime",
        staticmethod(lambda: True),
    )

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = Controller(overlay)
    qtbot.addWidget(controller)
    controller.toggle_settings_window()
    settings = controller.settings_window
    settings.resize(760, 520)
    settings.settings_tabs.setCurrentIndex(1)
    settings.settings_pages.setCurrentIndex(1)
    controller.set_ui_language("en", persist=False)
    settings.show()
    qtbot.wait(10)

    panel = settings.ocr_backend_panel
    assert panel.isVisible()
    assert settings.width() == 760
    assert 300 <= panel.width() <= 350
    assert panel.sizePolicy().verticalPolicy() == QSizePolicy.Preferred
    assert panel.lbl_availability.text() == get_copy("ocr_backend_packaged_availability", "en")
    assert panel.lbl_availability.isVisible()
    assert settings.card_ocr.width() == panel.width() + 36
    assert panel.height() >= panel.layout().heightForWidth(panel.width())
    assert panel.segment_container.geometry().bottom() <= panel.rect().bottom()
    assert all(
        button.geometry().bottom() <= panel.segment_container.contentsRect().bottom()
        for button in panel._backend_buttons.values()
    )

    controller.close_app()
    qtbot.waitUntil(
        lambda: not controller.isVisible() and not overlay.isVisible(),
        timeout=2000,
    )
