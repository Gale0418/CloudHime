"""Opt-in native desktop smoke for the real Windows OCR path.

Run explicitly with QT_QPA_PLATFORM=windows and
CLOUDHIME_REAL_OCR_E2E=1. The translation provider and settings/secret reads
are replaced before Controller creates its OCRWorker; Windows OCR and MSS
desktop capture remain real.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QLabel, QApplication

import cloudhime_ui
from cloudhime_ui import Controller, OverlayWindow, SCAN_MODE_REGION
from cloudhime_workers import OCRWorker
from ocr_backends import WindowsOCRBackend
from translation_contracts import TranslationResult


EXAMPLE_IMAGE = (
    Path(__file__).resolve().parents[2]
    / "example"
    / "2026-10-30 00 13 08.png"
)
REPORT_PATH = (
    Path(__file__).resolve().parents[1]
    / "output"
    / "real-example-autoscan"
    / "report.json"
)


class OfflineFakeGoogleProvider:
    name = "google"

    TRANSLATION_CASES = (
        (("宝物庫", "この先", "建造物"), "寶物庫一定在前方那棟建築裡。"),
        (("仲間と同じ道を辿る", "早くしろ"), "快說實話，否則你也會走上同伴的後路。快點。"),
        (("あの悪魔が嘘を言っている", "思えねえからな"), "我不覺得那個惡魔會說謊。"),
        (("本当ナンダー", "建物の中には"), "真的啦！建築物裡有一座寶山……"),
    )

    def __init__(self):
        self.target_lang = "zh-TW"
        self.calls = []
        self._lock = threading.Lock()

    def available(self):
        return True

    def set_target_lang(self, target_lang):
        self.target_lang = str(target_lang or "zh-TW")

    @classmethod
    def translation_for_source(cls, text):
        normalized = str(text or "")
        matches = [
            translation
            for markers, translation in cls.TRANSLATION_CASES
            if all(marker in normalized for marker in markers)
        ]
        if len(matches) != 1:
            raise AssertionError(
                "Offline manga fixture has an unknown or ambiguous OCR block: "
                f"{normalized!r}"
            )
        return matches[0]

    def translate(self, text, *, source_lang="auto", target_lang=None):
        if target_lang and str(target_lang).replace("_", "-").casefold() != "zh-tw":
            raise AssertionError(f"Expected Traditional Chinese target, got {target_lang!r}")
        translated = self.translation_for_source(text)
        with self._lock:
            self.calls.append(str(text))
        return TranslationResult(
            text=translated,
            provider=self.name,
            model="offline-fake",
        )

    def translate_batch(self, texts, *, source_lang="auto", target_lang=None):
        if target_lang and str(target_lang).replace("_", "-").casefold() != "zh-tw":
            raise AssertionError(f"Expected Traditional Chinese target, got {target_lang!r}")
        source_texts = [str(text) for text in texts]
        translations = [self.translation_for_source(text) for text in source_texts]
        with self._lock:
            self.calls.extend(source_texts)
        return [
            TranslationResult(
                text=translated,
                provider=self.name,
                model="offline-fake",
            )
            for translated in translations
        ]

    def snapshot_calls(self):
        with self._lock:
            return tuple(self.calls)


def _write_report(report):
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def test_native_controller_selection_runs_real_windows_ocr_offline(
    qtbot, monkeypatch, tmp_path
):
    report = {
        "status": "running",
        "example_image": EXAMPLE_IMAGE.relative_to(
            Path(__file__).resolve().parents[2]
        ).as_posix(),
        "real_components": [
            "Controller and selection overlay",
            "OCRWorker running in Controller's QThread",
            "WindowsOCRBackend / WinRT recognition",
            "MSS capture of the displayed example image",
            "Qt pause, cancellation, and stop controls",
        ],
        "substitutes": [
            "Google translation provider: OfflineFakeGoogleProvider",
            "settings_store load: in-memory deterministic values",
            "SecretStore.get: empty string; no credential files read",
            "network fallback functions: blocked",
            "persistent translation cache: isolated to pytest tmp_path",
        ],
    }
    if os.name != "nt":
        report.update(status="skipped", reason="Windows-only desktop OCR test")
        pytest.skip(report["reason"])
    if os.environ.get("CLOUDHIME_REAL_OCR_E2E") != "1":
        report.update(status="skipped", reason="Set CLOUDHIME_REAL_OCR_E2E=1 to opt in")
        pytest.skip(report["reason"])
    if QApplication.platformName().casefold() != "windows":
        report.update(
            status="skipped",
            reason=(
                "Native Windows Qt platform required; current platform is "
                f"{QApplication.platformName()}"
            ),
        )
        _write_report(report)
        pytest.skip(report["reason"])
    if not EXAMPLE_IMAGE.is_file():
        report.update(status="skipped", reason="Authorized example image is missing")
        _write_report(report)
        pytest.skip(report["reason"])
    if not WindowsOCRBackend().available():
        report.update(status="skipped", reason="WinRT Windows OCR bindings unavailable")
        _write_report(report)
        pytest.skip(report["reason"])

    forbidden_network_calls = []

    def block_network(*_args, **_kwargs):
        forbidden_network_calls.append(True)
        raise AssertionError("Network translation is blocked in this offline e2e test")

    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.register_hotkey",
        lambda self, hwnd: None,
    )
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey",
        lambda self, hwnd: None,
    )
    monkeypatch.setattr(
        "cloudhime_ui.load_settings_data",
        lambda _paths: (
            {
                "ui_language": "zh-TW",
                "ocr_backend_chain": ["windows"],
                "windows_ocr_language": "ja-JP",
                "scan_mode": "fullscreen",
            },
            None,
        ),
    )
    monkeypatch.setattr(cloudhime_ui.SecretStore, "get", lambda _self: "")
    monkeypatch.setattr(cloudhime_ui, "_read_api_key_from_env_files", lambda _paths: "")
    monkeypatch.setattr(Controller, "save_settings", lambda _self: True)
    monkeypatch.setattr(
        "cloudhime_workers.appdata_companion_path",
        lambda _paths, filename: str(tmp_path / Path(filename).name),
    )
    monkeypatch.setattr(
        "PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None
    )
    monkeypatch.setattr("translation_providers._translate_google_bounded", block_network)
    monkeypatch.setattr(
        "cloudhime_workers.translation_tools.translate_text_google",
        block_network,
    )
    monkeypatch.setattr(
        "cloudhime_workers.translation_tools.translate_text_google_batch",
        block_network,
    )

    fake_provider = OfflineFakeGoogleProvider()
    original_worker_type = cloudhime_ui.OCRWorker

    class InjectedProviderOCRWorker(original_worker_type):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.google_translation_provider = fake_provider
            self._refresh_translation_registry()

    monkeypatch.setattr(cloudhime_ui, "OCRWorker", InjectedProviderOCRWorker)

    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    controller = None
    image_host = None
    try:
        controller = Controller(overlay)
        qtbot.addWidget(controller)
        report["controller_type"] = type(controller).__name__
        report["worker_type"] = type(controller.worker).__name__
        report["worker_runs_in_qthread"] = controller.worker.thread() is controller.ocr_thread

        qtbot.waitUntil(
            lambda: any(
                getattr(backend, "name", "") == "windows"
                for backend in getattr(controller.worker, "ocr_backends", ())
            ),
            timeout=15000,
        )
        windows_backend = next(
            backend
            for backend in controller.worker.ocr_backends
            if getattr(backend, "name", "") == "windows"
        )
        report["windows_backend_type"] = type(windows_backend).__name__
        if not windows_backend.available():
            report.update(status="skipped", reason="Loaded Windows OCR backend is unavailable")
            _write_report(report)
            pytest.skip(report["reason"])

        pixmap = QPixmap(str(EXAMPLE_IMAGE))
        assert not pixmap.isNull(), "Qt could not load the authorized example image"
        screen_rect = QApplication.primaryScreen().availableGeometry()
        image_host = QLabel()
        image_host.setWindowFlags(Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        image_host.setPixmap(pixmap)
        image_host.setFixedSize(pixmap.size())
        image_x = screen_rect.left() + max(20, screen_rect.width() - pixmap.width() - 40)
        image_y = screen_rect.top() + 60
        image_host.move(image_x, image_y)
        qtbot.addWidget(image_host)
        image_host.show()
        image_host.raise_()
        qtbot.wait(250)
        report["image_global_rect"] = list(image_host.frameGeometry().getRect())
        controller.set_scan_mode(SCAN_MODE_REGION)
        controller.show()
        controller.raise_()
        qtbot.wait(100)

        # This is the real UI entry point. The overlay asks for a region because
        # this mode has no selected area yet; no test replaces selection logic.
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
        selection = controller.selection_overlay
        assert selection.isVisible()
        image_origin = image_host.mapToGlobal(QPoint(5, 5))
        image_end = image_host.mapToGlobal(
            QPoint(image_host.width() - 5, image_host.height() - 5)
        )
        start = selection.mapFromGlobal(image_origin)
        end = selection.mapFromGlobal(image_end)
        qtbot.mousePress(selection, Qt.LeftButton, pos=start)
        QTest.mouseMove(selection, end, delay=80)
        qtbot.mouseRelease(selection, Qt.LeftButton, pos=end)
        assert not selection.isVisible()
        assert controller.scan_mode == SCAN_MODE_REGION
        assert controller.selected_region is not None
        report["selected_region"] = list(controller.selected_region)

        # Wait for the actual MSS capture, Windows OCR, fake local translation,
        # and Controller subtitle commit. No cloud provider is enabled.
        qtbot.waitUntil(lambda: bool(controller.last_scan_results), timeout=30000)
        qtbot.waitUntil(lambda: controller.auto_timer.isActive(), timeout=5000)
        assert controller.worker.last_scan_trace is not None
        assert controller.worker.ocr_backends[0] is windows_backend
        translated_captions = [text for text, *_rect in controller.last_scan_results]
        fake_calls = fake_provider.snapshot_calls()
        assert translated_captions
        assert fake_calls
        assert any(any("\u3040" <= ch <= "\u30ff" or "\u4e00" <= ch <= "\u9fff" for ch in text) for text in fake_calls)
        expected_fake_translations = {
            translation for _, translation in fake_provider.TRANSLATION_CASES
        }
        assert all(text in expected_fake_translations for text in translated_captions)
        assert fake_provider.target_lang == "zh-TW"

        # Keep the actual OCR-to-overlay mapping in the artifact. The rects in
        # last_scan_results and overlay snapshots are global capture coords;
        # normalize them against the displayed source image for visual review.
        image_global_x, image_global_y, *_image_size = report["image_global_rect"]
        source_by_caption = {
            fake_provider.translation_for_source(source_text): source_text
            for source_text in fake_calls
        }
        overlay_by_caption = {
            caption: (x, y, width, height)
            for caption, x, y, width, height in controller.overlay.snapshot_results()
        }
        visual_rect_by_caption = {}
        for bubble in controller.overlay.bubbles:
            widget_rect = bubble.geometry()
            widget_global_origin = controller.overlay.mapToGlobal(widget_rect.topLeft())
            visual_rect_by_caption[bubble.text()] = (
                widget_global_origin.x(),
                widget_global_origin.y(),
                widget_rect.width(),
                widget_rect.height(),
            )
        ocr_overlay_pairs = []
        for caption, global_x, global_y, width, height in controller.last_scan_results:
            source_text = source_by_caption.get(caption)
            assert source_text is not None, "Overlay caption did not map to a fake OCR input"
            overlay_rect = overlay_by_caption.get(caption)
            assert overlay_rect == (global_x, global_y, width, height)
            visual_rect = visual_rect_by_caption.get(caption)
            assert visual_rect is not None, "Overlay widget geometry was unavailable"
            visual_x, visual_y, visual_width, visual_height = visual_rect
            ocr_overlay_pairs.append(
                {
                    "ocr_text": source_text,
                    "capture_bbox_xywh": [
                        global_x - image_global_x,
                        global_y - image_global_y,
                        width,
                        height,
                    ],
                    "overlay_caption": caption,
                    "overlay_source_bbox_xywh": [
                        overlay_rect[0] - image_global_x,
                        overlay_rect[1] - image_global_y,
                        overlay_rect[2],
                        overlay_rect[3],
                    ],
                    "overlay_widget_rect_on_example_xywh": [
                        visual_x - image_global_x,
                        visual_y - image_global_y,
                        visual_width,
                        visual_height,
                    ],
                    "overlay_widget_center_on_example_xy": [
                        round(visual_x - image_global_x + visual_width / 2, 1),
                        round(visual_y - image_global_y + visual_height / 2, 1),
                    ],
                }
            )
        report.update(
            status="scan_completed",
            ocr_content_accuracy="not_scored; recorded OCR text requires visual review",
            translation_target_language=fake_provider.target_lang,
            offline_test_translations={source: caption for caption, source in source_by_caption.items()},
            overlay_widget_rect_coordinate_note=(
                "Actual TransBubble widget geometry translated to source-image coordinates; "
                "source bbox is reported separately and is not the visible widget rect."
            ),
            overlay_bubble_containment="not_asserted; compare widget rects with the source image visually",
            recognized_texts=list(fake_calls),
            ocr_overlay_pairs=ocr_overlay_pairs,
            recognized_text_block_count=len(fake_calls),
            translated_caption_count=len(translated_captions),
            overlay_bubble_count=len(controller.overlay.bubbles),
            overlay_snapshot_count=len(controller.overlay.snapshot_results()),
            effective_ocr_language=windows_backend.effective_language,
            automatic_next_scan_scheduled=controller.auto_timer.isActive(),
        )
        _write_report(report)

        # Pause must retain the committed subtitles. A manual reselect followed
        # by Esc restores that paused cadence without an extra provider call.
        before_cancel_calls = len(fake_provider.snapshot_calls())
        before_cancel_captions = [
            list(result) for result in controller.last_scan_results
        ]
        qtbot.mouseClick(controller.btn_30, Qt.LeftButton)
        assert controller.current_auto_interval == 0
        assert controller._paused_auto_interval > 0
        assert [list(item) for item in controller.last_scan_results] == before_cancel_captions
        controller.begin_region_selection()
        assert selection.isVisible()
        qtbot.keyClick(selection, Qt.Key_Escape)
        assert not selection.isVisible()
        assert [list(result) for result in controller.last_scan_results] == before_cancel_captions
        assert controller._paused_auto_interval > 0
        assert len(fake_provider.snapshot_calls()) == before_cancel_calls

        controller.btn_stop.click()
        assert not controller.last_scan_results
        assert not controller.overlay.snapshot_results()
        assert not controller.auto_timer.isActive()
        assert controller.current_auto_interval == 0
        assert not forbidden_network_calls
        report.update(
            status="passed",
            pause_kept_captions=True,
            cancelled_reselection_kept_paused_cadence=True,
            stop_cleared_captions_and_timer=True,
            network_fallback_calls=len(forbidden_network_calls),
            cleanup="Controller.close_app and QtBot-owned widgets",
        )
    except Exception as exc:
        report.update(
            status="failed",
            failure_type=type(exc).__name__,
            failure=str(exc)[:400],
            current_status=(
                controller.lbl_status.text()
                if controller is not None and hasattr(controller, "lbl_status")
                else ""
            ),
        )
        raise
    finally:
        if image_host is not None:
            image_host.close()
        if controller is not None:
            controller.close_app()
            qtbot.waitUntil(
                lambda: getattr(controller, "_close_app_finished", False),
                timeout=15000,
            )
        _write_report(report)
