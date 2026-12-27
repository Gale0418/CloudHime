from CloudHime import Controller, OverlayWindow
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication
from themes import resolve_theme
from unittest.mock import Mock
import pytest
import re


def _make_window(qtbot, monkeypatch):
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.register_hotkey",
        lambda self, hwnd: None,
    )
    monkeypatch.setattr(
        "cloudhime_ui.GlobalHotKeyFilter.unregister_hotkey",
        lambda self, hwnd: None,
    )
    monkeypatch.setattr("cloudhime_ui.load_settings_data", lambda _paths: ({}, None))
    monkeypatch.setattr(Controller, "save_settings", lambda _self: True)
    monkeypatch.setattr(
        "PySide6.QtWidgets.QApplication.quit", lambda *args, **kwargs: None
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    window = Controller(overlay)
    qtbot.addWidget(window)
    window.show()
    qtbot.wait(50)
    return window


def _assert_main_controls_fit(window):
    controls = (
        window.btn_theme,
        window.btn_mode_full,
        window.btn_mode_region,
        window.lbl_engine_summary,
        window.btn_engine_details,
        window.btn_now,
        window.btn_30,
        window.cmb_scan_interval,
        window.btn_stop,
    )
    for control in controls:
        assert control.isVisible(), control.objectName() or type(control).__name__
        top_left = control.mapTo(window, control.rect().topLeft())
        bottom_right = control.mapTo(window, control.rect().bottomRight())
        assert top_left.x() >= 0
        assert top_left.y() >= 0
        assert bottom_right.x() < window.width()
        assert bottom_right.y() < window.height()


def _assert_visible_button_copy_fits(window):
    for button in (
        window.btn_mode_full,
        window.btn_mode_region,
        window.btn_now,
        window.btn_30,
        window.btn_stop,
    ):
        text_width = QFontMetrics(button.font()).horizontalAdvance(button.text())
        # Leave room for the native/theme button insets around the label.
        assert text_width + 20 <= button.contentsRect().width(), (
            button.text(),
            text_width,
            button.contentsRect().width(),
        )


def _composite_color(foreground, background):
    alpha = foreground.alpha() / 255.0
    return tuple(
        round(foreground_component * alpha + background_component * (1.0 - alpha))
        for foreground_component, background_component in zip(
            foreground.getRgb()[:3], background.getRgb()[:3]
        )
    )


def _qss_color(value):
    rgba_match = re.fullmatch(
        r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)",
        value,
    )
    if rgba_match:
        return QColor(*(int(channel) for channel in rgba_match.groups()))
    color = QColor(value)
    assert color.isValid(), value
    return color


def _relative_luminance(rgb):
    channels = []
    for component in rgb:
        normalized = component / 255.0
        channels.append(
            normalized / 12.92
            if normalized <= 0.04045
            else ((normalized + 0.055) / 1.055) ** 2.4
        )
    return sum(weight * channel for weight, channel in zip((0.2126, 0.7152, 0.0722), channels))


def _contrast_ratio(first, second):
    high, low = sorted(
        (_relative_luminance(first), _relative_luminance(second)), reverse=True
    )
    return (high + 0.05) / (low + 0.05)


def test_main_window_normal_and_narrow_layout_remains_operable(
    qtbot, monkeypatch, tmp_path
):
    window = _make_window(qtbot, monkeypatch)
    try:
        assert window.width() == 420
        _assert_main_controls_fit(window)
        assert window.grab().save(str(tmp_path / "main-normal.png"))

        window.resize(380, 280)
        qtbot.wait(50)
        _assert_main_controls_fit(window)
        for language in ("zh-TW", "en", "ja"):
            window.set_ui_language(language, persist=False)
            qtbot.wait(20)
            _assert_main_controls_fit(window)
            _assert_visible_button_copy_fits(window)
        assert window.grab().save(str(tmp_path / "main-narrow.png"))

        scaled_controls = (
            window.btn_mode_full,
            window.btn_mode_region,
            window.btn_now,
            window.btn_30,
            window.btn_stop,
            window.cmb_scan_interval,
        )
        for control in scaled_controls:
            font = control.font()
            font.setPointSizeF(font.pointSizeF() * 1.25)
            control.setFont(font)
        qtbot.wait(50)
        _assert_main_controls_fit(window)
        _assert_visible_button_copy_fits(window)
        assert window.grab().save(str(tmp_path / "main-large-text.png"))

        window.btn_engine_details.setFocus()
        qtbot.keyClick(window.btn_engine_details, Qt.Key_Space)
        assert window.btn_engine_details.isChecked()

        window.btn_30.setFocus()
        qtbot.keyClick(window.btn_30, Qt.Key_Space)
        assert window.btn_30.isChecked()
        assert window.current_auto_interval > 0
        qtbot.keyClick(window.btn_30, Qt.Key_Space)
        assert not window.btn_30.isChecked()
        assert window.current_auto_interval == 0
    finally:
        window.close_app()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)


def _select_region(qtbot, selection, *, small=False):
    selection.activateWindow()
    selection.setFocus()
    qtbot.wait(20)
    start = QPoint(80, 100)
    end = QPoint(82, 102) if small else QPoint(240, 180)
    for event_type, point, button, buttons in (
        (QEvent.MouseButtonPress, start, Qt.LeftButton, Qt.LeftButton),
        (QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton),
        (QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton),
    ):
        local_pos = QPointF(point)
        global_pos = QPointF(selection.mapToGlobal(point))
        event = QMouseEvent(
            event_type,
            local_pos,
            global_pos,
            button,
            buttons,
            Qt.NoModifier,
        )
        QApplication.sendEvent(selection, event)


def test_auto_scan_from_unselected_region_starts_once_after_selection(
    qtbot, monkeypatch
):
    window = _make_window(qtbot, monkeypatch)
    scans = Mock()
    scheduled = []
    original_schedule = window.schedule_next_scan
    monkeypatch.setattr(window, "trigger_scan_sequence", scans)
    monkeypatch.setattr(
        window,
        "schedule_next_scan",
        lambda **kwargs: scheduled.append(kwargs) or original_schedule(**kwargs),
    )
    try:
        window.set_scan_mode("region")
        qtbot.mouseClick(window.btn_30, Qt.LeftButton)
        interval = window.random_scan_center_seconds * 1000
        assert window.selection_overlay.isVisible()
        assert window._auto_scan_on_accept_interval == interval
        assert not window.btn_30.isChecked()

        _select_region(qtbot, window.selection_overlay)

        assert window.selected_region is not None
        assert window.current_auto_interval == interval
        assert window._auto_scan_on_accept_interval is None
        scans.assert_called_once_with()
        assert scheduled == []

        window.on_scan_complete([("one completed scan", 80, 100, 160, 80)])
        assert len(scheduled) == 1
        assert window.auto_timer.isActive()
    finally:
        window.close_app()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)


@pytest.mark.parametrize("cancel_action", ["escape", "small_drag"])
def test_auto_scan_selection_cancel_restores_previous_captions_and_cadence(
    qtbot, monkeypatch, cancel_action
):
    window = _make_window(qtbot, monkeypatch)
    results = [("keep reading", 80, 100, 160, 30)]
    scans = Mock()
    monkeypatch.setattr(window, "trigger_scan_sequence", scans)
    try:
        window.on_scan_complete(results)
        window.start_auto_scan(base_interval=5000, scan_immediately=False)
        window.set_scan_mode("region")

        # Cancelling must restore an existing cadence without reopening selection.
        window.start_auto_scan()
        assert window.selection_overlay.isVisible()
        assert window._auto_scan_on_accept_interval is not None
        if cancel_action == "escape":
            QApplication.sendEvent(
                window.selection_overlay,
                QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier),
            )
        else:
            _select_region(qtbot, window.selection_overlay, small=True)

        assert not window.selection_overlay.isVisible()
        assert window._auto_scan_on_accept_interval is None
        assert not window._translate_selection_on_accept
        assert window.last_scan_results == results
        assert window.overlay.snapshot_results()[0][0] == "keep reading"
        assert window.current_auto_interval == 5000
        assert window._paused_auto_interval == 0
        assert window.auto_timer.isActive()
        scans.assert_not_called()
    finally:
        window.close_app()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)


def test_stop_mode_change_and_settings_cancel_pending_auto_selection(
    qtbot, monkeypatch
):
    window = _make_window(qtbot, monkeypatch)
    scans = Mock()
    monkeypatch.setattr(window, "trigger_scan_sequence", scans)
    try:
        window.on_scan_complete([("clear when stopped", 80, 100, 160, 30)])
        window.set_scan_mode("region")
        window.start_auto_scan(base_interval=7000)
        assert window.selection_overlay.isVisible()
        first_session_interval = window._auto_scan_on_accept_interval
        window.start_auto_scan(base_interval=19000)
        assert window._auto_scan_on_accept_interval == first_session_interval

        window.stop_scan()
        assert not window.selection_overlay.isVisible()
        assert window._auto_scan_on_accept_interval is None
        assert window.current_auto_interval == 0
        assert not window.auto_timer.isActive()
        assert window.last_scan_results == []
        assert window.overlay.snapshot_results() == []
        window.on_region_selected((80, 100, 160, 80))  # stale completion is ignored
        scans.assert_not_called()
        assert window.selected_region is None

        window.start_auto_scan(base_interval=7000)
        assert window.selection_overlay.isVisible()
        window.set_scan_mode("fullscreen")
        assert not window.selection_overlay.isVisible()
        assert window._auto_scan_on_accept_interval is None
        window.on_region_selected((80, 100, 160, 80))
        scans.assert_not_called()
        assert window.scan_mode == "fullscreen"

        window.set_scan_mode("region")
        window.start_auto_scan(base_interval=7000)
        assert window.selection_overlay.isVisible()
        window.toggle_settings_window()
        assert not window.selection_overlay.isVisible()
        assert window._auto_scan_on_accept_interval is None
        window.on_region_selected((80, 100, 160, 80))
        scans.assert_not_called()
        assert window.settings_window.isVisible()
    finally:
        window.close_app()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)


def test_scan_mode_segmented_selection_and_focus_follow_theme_tokens(
    qtbot, monkeypatch, tmp_path
):
    window = _make_window(qtbot, monkeypatch)
    try:
        for theme_name in ("light", "dark", "high_contrast"):
            window.set_theme_mode(theme_name)
            window.activateWindow()
            window.btn_mode_full.setFocus()
            qtbot.wait(20)
            theme = resolve_theme(theme_name)
            style = window.btn_mode_full.styleSheet()
            checked_rules = re.findall(
                r"QPushButton:checked(?:\:focus)?\s*\{([^}]*)\}", style
            )
            assert "QPushButton:checked" in style
            assert "QPushButton:focus" in style
            assert theme.accent_soft in style
            assert theme.focus in style
            assert checked_rules
            assert all(f"color:{theme.text}" in rule for rule in checked_rules)
            assert window.btn_mode_full.isChecked()
            assert not window.btn_mode_region.isChecked()
            assert window.btn_mode_full.hasFocus()
            window_image = window.grab().toImage()
            sample_point = window.btn_mode_full.mapTo(
                window,
                QPoint(8, window.btn_mode_full.height() // 2),
            )
            background = window_image.pixelColor(sample_point)
            foreground = _qss_color(theme.text)
            foreground_rgb = _composite_color(foreground, background)
            ratio = _contrast_ratio(foreground_rgb, background.getRgb()[:3])
            assert ratio >= 4.5, (
                theme_name,
                background.getRgb(),
                foreground.getRgb(),
                foreground_rgb,
                ratio,
                style,
            )
            assert window_image.save(str(tmp_path / f"main-mode-{theme_name}.png"))
    finally:
        window.close_app()
        qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)
