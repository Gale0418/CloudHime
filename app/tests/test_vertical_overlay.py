import pytest
from PySide6.QtCore import QRect

from cloudhime_ui import (
    OverlayWindow, SCAN_MODE_REGION, REGION_RENDER_BUBBLE,
    REGION_RENDER_SCREENSHOT, REGION_RENDER_RELIEF,
)
from vertical_text import layout_vertical_text


def overlay_for(qtbot, direction, render_mode=REGION_RENDER_BUBBLE):
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    overlay.setGeometry(0, 0, 800, 600)
    overlay._refresh_desktop_geometry = lambda **_kw: False
    overlay.set_text_direction(direction)
    overlay.set_render_context(SCAN_MODE_REGION, render_mode, relief_font_pt=18,
                               scan_region=(200, 100, 100, 280))
    return overlay


@pytest.mark.parametrize("mode, text, expected", [
    ("auto", "我們一起去冒險吧！", True),
    ("auto", "Let's go on an adventure!", False),
    ("auto", "함께 모험을 떠나요!", False),
    ("horizontal", "我們一起去冒險吧！", False),
    ("vertical", "我們一起去冒險吧！", True),
])
def test_direction_switch_preserves_full_translation_and_fits(qtbot, mode, text, expected):
    overlay = overlay_for(qtbot, mode)
    overlay.update_bubbles([(text, 210, 110, 64, 240)])
    bubble = overlay.bubbles[0]
    assert bubble.text() == text
    assert bubble.is_vertical_text is expected
    assert overlay.rect().contains(bubble.geometry())
    if expected:
        assert layout_vertical_text(text, bubble.font(), bubble.width() - 12, bubble.height() - 12).fits


@pytest.mark.parametrize("render_mode", [REGION_RENDER_BUBBLE, REGION_RENDER_SCREENSHOT])
def test_vertical_stream_and_final_have_same_layout(qtbot, render_mode):
    overlay = overlay_for(qtbot, "vertical", render_mode)
    text = "「冒險者，準備好了嗎？」HP 12……"
    for partial in (text[:3], text[:10], text):
        overlay.update_translation_stream(0, partial, "test", 210, 110, 64, 240)
    geometry = QRect(overlay.bubbles[0].geometry())
    font_size = overlay.bubbles[0].font().pointSizeF()
    overlay.update_bubbles([(text, 210, 110, 64, 240)])
    bubble = overlay.bubbles[0]
    assert bubble.is_vertical_text
    assert bubble.geometry() == geometry
    assert bubble.font().pointSizeF() == font_size
    assert bubble.text() == text


def test_direction_invalidation_rebuilds_identical_results(qtbot):
    overlay = overlay_for(qtbot, "horizontal")
    result = [("直排譯文的多欄測試", 210, 110, 64, 240)]
    overlay.update_bubbles(result)
    assert not overlay.bubbles[0].is_vertical_text
    overlay.set_text_direction("vertical")
    overlay.update_bubbles(result)
    assert overlay.bubbles[0].is_vertical_text


def test_switch_during_stream_keeps_current_partial_text(qtbot):
    overlay = overlay_for(qtbot, "horizontal")
    text = "目前正在產生的對話"
    overlay.update_translation_stream(0, text, "test", 210, 110, 64, 240)
    overlay.set_text_direction("vertical")
    assert overlay.bubbles[0].text() == text
    assert overlay.bubbles[0].is_vertical_text


def test_translation_with_angle_brackets_is_plain_text(qtbot):
    overlay = overlay_for(qtbot, "vertical")
    text = "<技能發動>我來了！"
    overlay.update_bubbles([(text, 210, 110, 64, 240)])
    from PySide6.QtCore import Qt
    assert overlay.bubbles[0].textFormat() == Qt.PlainText
    assert overlay.bubbles[0].text() == text


def test_relief_keeps_its_existing_layout(qtbot):
    overlay = overlay_for(qtbot, "vertical", REGION_RENDER_RELIEF)
    overlay.update_bubbles([("浮雕翻譯", 210, 110, 64, 240)])
    assert not overlay.bubbles[0].is_vertical_text


def test_very_long_vertical_text_falls_back_without_losing_content(qtbot):
    overlay = overlay_for(qtbot, "vertical")
    text = "長文仍然保留完整內容" * 250
    overlay.update_bubbles([(text, 210, 110, 64, 240)])
    bubble = overlay.bubbles[0]
    assert not bubble.is_vertical_text
    assert bubble.text() == text
    assert overlay.rect().contains(bubble.geometry())


def test_horizontal_fallback_fits_unbreakable_english_word(qtbot):
    overlay = overlay_for(qtbot, "auto")
    text = "Let's go on an adventure!"
    overlay.update_bubbles([(text, 210, 110, 90, 240)])
    bubble = overlay.bubbles[0]
    assert not bubble.is_vertical_text
    assert bubble.text_fits_horizontal_width(text, bubble.width(), bubble.font().pointSizeF())


def test_impossible_vertical_layout_is_rejected_before_font_search(qtbot, monkeypatch):
    import cloudhime_ui
    calls = []
    real = cloudhime_ui.layout_vertical_text
    def record(*args):
        calls.append(args)
        return real(*args)
    monkeypatch.setattr(cloudhime_ui, "layout_vertical_text", record)
    overlay = overlay_for(qtbot, "auto")
    overlay.update_bubbles([("冒險" * 200, 210, 110, 64, 240)])
    assert not overlay.bubbles[0].is_vertical_text
    # Construction and one reflow can each make one minimum-size feasibility probe.
    assert len(calls) <= 2
