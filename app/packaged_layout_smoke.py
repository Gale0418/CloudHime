"""Frozen-app visual QA for supplied translations and source anchors.

The default path only renders supplied text. Optional settings captures start
and drain the normal controller workers without scans or provider requests;
the verification runner supplies an isolated profile and disables settings writes.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import time
from pathlib import Path
from typing import Any, Mapping


PACKAGED_LAYOUT_SMOKE_ENV = "CLOUDHIME_PACKAGED_LAYOUT_SMOKE"
PACKAGED_LAYOUT_CASE_PATH_ENV = "CLOUDHIME_PACKAGED_LAYOUT_CASE_PATH"
PACKAGED_LAYOUT_OUTPUT_DIR_ENV = "CLOUDHIME_PACKAGED_LAYOUT_OUTPUT_DIR"
PACKAGED_SETTINGS_LAYOUT_ENV = "CLOUDHIME_PACKAGED_SETTINGS_LAYOUT_SMOKE"
MAX_CASE_BYTES = 1_000_000
MAX_IMAGE_BYTES = 64 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
MAX_CASES = 8
MAX_ITEMS = 50
MAX_TEXT_LENGTH = 2000
MODES = ("horizontal", "vertical", "auto")


def _local_path(raw: object, label: str) -> Path:
    value = str(raw or "").strip()
    if not value:
        raise ValueError(f"missing_{label}")
    if value.startswith(("\\\\", "//")):
        raise ValueError(f"unc_{label}_not_allowed")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{label}_must_be_absolute")
    _assert_no_reparse(path)
    return path.resolve(strict=False)


def _assert_no_reparse(path: Path) -> None:
    """Reject symlinks/junctions in every existing component (fail closed)."""
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        if not current.exists():
            continue
        if (current.is_symlink() or
                getattr(current.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("reparse_path_not_allowed")


def _load_cases(environment: Mapping[str, str]) -> tuple[Path, Path, list[dict[str, Any]]]:
    case_path = _local_path(environment.get(PACKAGED_LAYOUT_CASE_PATH_ENV), "case_path")
    output_dir = _local_path(environment.get(PACKAGED_LAYOUT_OUTPUT_DIR_ENV), "output_dir")
    if not case_path.is_file():
        raise ValueError("case_path_not_file")
    if case_path.stat().st_size > MAX_CASE_BYTES:
        raise ValueError("case_file_too_large")
    if output_dir.exists():
        raise ValueError("output_dir_exists")
    try:
        payload = json.loads(case_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("invalid_case_json") from exc
    cases = payload.get("cases") if isinstance(payload, dict) else None
    if not isinstance(cases, list) or not 1 <= len(cases) <= MAX_CASES:
        raise ValueError("invalid_case_count")
    seen_ids: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    image_paths: list[Path] = []
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("invalid_case")
        case_id = str(case.get("id", "")).strip()
        if not case_id or len(case_id) > 80 or case_id in seen_ids or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in case_id):
            raise ValueError("invalid_case_id")
        seen_ids.add(case_id)
        image_path = _local_path(case.get("image_path"), "image_path")
        if not image_path.is_file() or image_path.stat().st_size <= 0 or image_path.stat().st_size > MAX_IMAGE_BYTES:
            raise ValueError("invalid_image_file")
        results = case.get("results")
        if not isinstance(results, list) or not 1 <= len(results) <= MAX_ITEMS:
            raise ValueError("invalid_item_count")
        validated_results = []
        for item in results:
            if not isinstance(item, list) or len(item) != 5:
                raise ValueError("invalid_result_item")
            text, *box = item
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT_LENGTH:
                raise ValueError("invalid_result_text")
            if any(isinstance(value, bool) or not isinstance(value, int) for value in box):
                raise ValueError("invalid_result_geometry")
            x, y, width, height = box
            if x < 0 or y < 0 or width <= 0 or height <= 0:
                raise ValueError("invalid_result_geometry")
            validated_results.append([text, x, y, width, height])
        cleaned.append({"id": case_id, "image_path": image_path, "results": validated_results})
        image_paths.append(image_path)
    protected = [case_path, *image_paths]
    for source in protected:
        for candidate in (output_dir,):
            if source == candidate or source in candidate.parents or candidate in source.parents:
                raise ValueError("source_output_alias")
    return case_path, output_dir, cleaned


def _image_info(path: Path):
    from PySide6.QtGui import QImageReader

    reader = QImageReader(str(path))
    reader.setDecideFormatFromContent(True)
    size = reader.size()
    if not size.isValid() or size.width() <= 0 or size.height() <= 0 or size.width() * size.height() > MAX_IMAGE_PIXELS:
        raise ValueError("invalid_image_dimensions")
    image = reader.read()
    if image.isNull() or image.width() != size.width() or image.height() != size.height():
        raise ValueError("invalid_image_data")
    return image


def _render_settings(app, output_dir: Path) -> list[dict[str, Any]]:
    """Capture the real settings pages without scanning or provider requests."""
    from PySide6.QtCore import Qt
    import cloudhime_ui as ui

    saved = [
        (ui, "load_settings_data", ui.load_settings_data),
        (ui.Controller, "save_settings", ui.Controller.save_settings),
        (ui.Controller, "_setup_remote_model_availability", ui.Controller._setup_remote_model_availability),
        (ui.GlobalHotKeyFilter, "register_hotkey", ui.GlobalHotKeyFilter.register_hotkey),
        (ui.GlobalHotKeyFilter, "unregister_hotkey", ui.GlobalHotKeyFilter.unregister_hotkey),
    ]
    overlay = controller = None
    try:
        ui.load_settings_data = lambda _paths: ({}, None)
        ui.Controller.save_settings = lambda _self: True
        ui.Controller._setup_remote_model_availability = lambda _self: None
        ui.GlobalHotKeyFilter.register_hotkey = lambda *_args: None
        ui.GlobalHotKeyFilter.unregister_hotkey = lambda *_args: None
        overlay = ui.OverlayWindow()
        overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        controller = ui.Controller(overlay)
        controller.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        controller.ui_language = "zh-TW"
        controller.refresh_main_ui_texts()
        settings = ui.SettingsWindowRevamp(controller)
        controller.settings_window = settings
        settings.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        settings.resize(1120, 760)
        settings.refresh_localized_texts()
        settings.show()
        # Drain deferred controller-to-settings synchronization before capturing
        # the first page, so snapshots reflect the same settled initial state.
        ready_at = time.monotonic() + 0.3
        while time.monotonic() < ready_at:
            app.processEvents()
            time.sleep(0.01)
        captured = []
        for theme in ("light", "dark", "high_contrast"):
            settings.cmb_theme_mode_chip.setCurrentIndex(settings.cmb_theme_mode_chip.findData(theme))
            settings.update_theme(theme)
            for index in range(settings.settings_pages.count()):
                settings.settings_tabs.setCurrentIndex(index)
                app.processEvents()
                name = f"settings-{theme}-{index}.png"
                if not settings.grab().save(str(output_dir / name), "PNG"):
                    raise RuntimeError("settings_render_image_save_failed")
                captured.append({"theme": theme, "tab": index, "png": name})
        combo = settings.cmb_manga_text_direction
        directions = [combo.itemData(i) for i in range(combo.count())]
        if set(directions) != set(MODES):
            raise RuntimeError("settings_direction_options_missing")
        for direction in MODES:
            combo.setCurrentIndex(combo.findData(direction))
            if controller.manga_text_direction != direction or overlay.manga_text_direction != direction:
                raise RuntimeError("settings_direction_not_applied")
        return captured
    finally:
        try:
            if controller is not None:
                controller.close_app()
                deadline = time.monotonic() + 10
                while not getattr(controller, "_close_app_finished", False) and time.monotonic() < deadline:
                    app.processEvents()
                    time.sleep(0.01)
                if not getattr(controller, "_close_app_finished", False):
                    raise RuntimeError("settings_smoke_cleanup_timeout")
        finally:
            for owner, name, original in saved:
                setattr(owner, name, original)


def _render(environment: Mapping[str, str]) -> dict[str, Any]:
    from PySide6.QtCore import Qt, QRect
    from PySide6.QtGui import QFont, QFontMetrics, QPixmap
    from PySide6.QtWidgets import QApplication, QLabel
    from cloudhime_ui import OverlayWindow
    from vertical_text import layout_vertical_text

    case_path, output_dir, cases = _load_cases(environment)
    if QApplication.instance() is not None:
        raise RuntimeError("layout_smoke_must_run_before_qapplication")
    app = QApplication(["cloudhime-packaged-layout-smoke"])
    if app.platformName().casefold() != "windows":
        app.quit()
        raise RuntimeError("native_windows_qt_platform_required")
    app.setFont(QFont("Microsoft JhengHei", 12))
    output_dir.mkdir(parents=False, exist_ok=False)
    report: dict[str, Any] = {
        "schema_version": 2,
        "status": "passed",
        "smoke_kind": "packaged_layout",
        "translation_source": "manual_case_input",
        "ocr_or_translation_executed": False,
        "runtime": {
            "frozen": bool(getattr(sys, "frozen", False)),
            "executable": sys.executable,
            "executable_sha256": hashlib.sha256(Path(sys.executable).read_bytes()).hexdigest(),
        },
        "case_file_sha256": hashlib.sha256(case_path.read_bytes()).hexdigest(),
        "cases": [],
    }
    try:
        for case in cases:
            image_path: Path = case["image_path"]
            image = _image_info(image_path)
            width, height = image.width(), image.height()
            if any(x + w > width or y + h > height for _text, x, y, w, h in case["results"]):
                raise ValueError("anchor_outside_image")
            case_report = {
                "id": case["id"],
                "image_sha256": hashlib.sha256(image_path.read_bytes()).hexdigest(),
                "image_width": width,
                "image_height": height,
                "item_count": len(case["results"]),
                "modes": {},
            }
            for mode in MODES:
                overlay = OverlayWindow()
                overlay.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
                overlay._refresh_desktop_geometry = lambda **_kwargs: False
                overlay._global_desktop_mapping_verified = False
                overlay._global_desktop_origin.setX(0)
                overlay._global_desktop_origin.setY(0)
                overlay._global_desktop_rect = QRect(0, 0, width, height)
                overlay.resize(width, height)
                backdrop = QLabel(overlay)
                backdrop.setPixmap(QPixmap.fromImage(image))
                backdrop.setGeometry(0, 0, width, height)
                backdrop.lower()
                overlay.set_text_direction(mode)
                overlay.update_bubbles(case["results"], _refresh_geometry=False)
                app.processEvents()
                if len(overlay.bubbles) != len(case["results"]):
                    raise RuntimeError("bubble_count_mismatch")
                bubbles = []
                rects = []
                for expected, bubble in zip(case["results"], overlay.bubbles):
                    text = expected[0]
                    if bubble.text() != text:
                        raise RuntimeError("text_not_preserved")
                    rect = bubble.geometry()
                    if not overlay.rect().contains(rect):
                        raise RuntimeError("bubble_outside_viewport")
                    if bubble.is_vertical_text:
                        measured = layout_vertical_text(text, bubble.font(), rect.width() - 12, rect.height() - 12)
                        fits = measured.fits
                    else:
                        metrics = QFontMetrics(bubble.font())
                        available_w = max(1, rect.width() - 6)
                        measured = metrics.boundingRect(0, 0, available_w, 0, Qt.TextFlag.TextWordWrap, text)
                        fits = measured.height() <= max(1, rect.height()) and measured.width() <= available_w
                    if not fits:
                        raise RuntimeError("rendered_text_does_not_fit")
                    rects.append(QRect(rect))
                    bubbles.append({
                        "text_preserved": True,
                        "anchor_xywh": expected[1:],
                        "bubble_xywh": list(rect.getRect()),
                        "effective_direction": "vertical" if bubble.is_vertical_text else "horizontal",
                        "text_fits": True,
                    })
                for index, first in enumerate(rects):
                    if any(first.intersects(other) for other in rects[index + 1:]):
                        raise RuntimeError("bubble_rectangles_overlap")
                overlay.show()
                app.processEvents()
                png_path = output_dir / f"{case['id']}-{mode}.png"
                if not overlay.grab().save(str(png_path), "PNG"):
                    raise RuntimeError("render_image_save_failed")
                case_report["modes"][mode] = {"bubbles": bubbles, "png": png_path.name}
                overlay.close()
                overlay.deleteLater()
            app.processEvents()
            report["cases"].append(case_report)
        if environment.get(PACKAGED_SETTINGS_LAYOUT_ENV) == "1":
            report["settings"] = _render_settings(app, output_dir)
    finally:
        app.quit()
    report_path = output_dir / "report.json"
    with report_path.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, sort_keys=True, indent=2)
    return report


def run_packaged_layout_smoke(*, environ: Mapping[str, str] | None = None) -> int | None:
    """Run the opt-in native Qt layout smoke, returning an exit code or None."""
    environment = os.environ if environ is None else environ
    if str(environment.get(PACKAGED_LAYOUT_SMOKE_ENV, "")).strip() != "1":
        return None
    owned_output = None
    try:
        _case, owned_output, _cases = _load_cases(environment)
        _render(environment)
        return 0
    except Exception as exc:
        # An exclusive output path belongs to this attempt. Keep a bounded
        # diagnostic without touching an existing result or a source image.
        if owned_output is not None:
            target = owned_output / "failure.json"
            try:
                with target.open("x", encoding="utf-8") as stream:
                    json.dump({"status": "failed", "error": str(exc)[:300],
                               "exception": type(exc).__name__}, stream)
            except OSError:
                pass
        return 2
