from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import QApplication

from vertical_text import layout_vertical_text, paint_layout, should_use_vertical

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def font():
    return QFont("Microsoft JhengHei", 12)


def test_auto_selection_respects_content_and_shape():
    assert should_use_vertical("這是一段中文漫畫文字", 100, 140)
    assert not should_use_vertical("An English sentence", 100, 140)
    assert not should_use_vertical("中文", 100, 120)
    assert not should_use_vertical("中文", 100, 300, "horizontal")
    assert should_use_vertical("English", 100, 20, "vertical")
    assert not should_use_vertical("", 100, 300, "vertical")


def test_layout_keeps_text_and_columns_flow_right_to_left(font):
    text = "春風拂過山林春風拂過山林"
    layout = layout_vertical_text(text, font, 200, 60)
    assert "".join(run.text for run in layout.runs) == text
    xs = [run.x for run in layout.runs]
    assert xs[0] > xs[-1]
    assert layout.runs[0].y == 0
    assert layout.fits


def test_vertical_punctuation_mapping_and_ascii_runs(font):
    layout = layout_vertical_text("「你好，ABC 12 😀」", font, 240, 180)
    by_text = {run.text: run for run in layout.runs}
    assert by_text["「"].draw_text == "﹁"
    assert by_text["，"].draw_text == "︐"
    assert by_text["ABC"].kind == "rotate"
    assert by_text["12"].kind == "tcy"
    assert any("😀" in run.text for run in layout.runs)
    # ASCII words stay together as one drawable item.
    assert by_text["ABC"].text == "ABC"


def test_utf16_boundaries_preserve_emoji_and_following_cjk(font):
    text = "前😀後🧑‍🚀再見"
    layout = layout_vertical_text(text, font, 200, 300)
    assert "".join(run.text for run in layout.runs) == text
    assert any("🧑‍🚀" == run.text for run in layout.runs)


def test_family_emoji_ink_has_a_wide_column_and_does_not_overlap_neighbor(font):
    family = "👨‍👩‍👧‍👦"
    text = family + "12甲"
    probe = layout_vertical_text(text, font, 1000, 1000)
    column_width = probe.runs[0].column_width
    cell = probe.runs[0].advance
    layout = layout_vertical_text(text, font, column_width * 4, cell * 1.5)

    assert layout.fits
    assert "".join(run.text for run in layout.runs) == text
    family_run, digits_run, cjk_run = layout.runs
    metrics = QFontMetricsF(font)
    bounds = metrics.tightBoundingRect(family)
    advance = metrics.horizontalAdvance(family)
    ink_span = 2 * max(advance / 2, abs(bounds.left() - advance / 2), abs(bounds.right() - advance / 2))
    assert family_run.column_width >= ink_span + 2
    assert family_run.x >= digits_run.x + family_run.column_width
    assert digits_run.x >= cjk_run.x + digits_run.column_width


def test_opening_and_closing_punctuation_do_not_dangle_or_overlap(font):
    closing = layout_vertical_text("甲乙丙丁戊己」", font, 200, 45)
    assert "".join(run.text for run in closing.runs) == "甲乙丙丁戊己」"
    previous, close = closing.runs[-2:]
    assert previous.x == close.x
    assert close.y >= previous.y + previous.advance

    opening = layout_vertical_text("甲乙丙丁「戊己", font, 200, 45)
    opener_i = next(i for i, run in enumerate(opening.runs) if run.text == "「")
    opener, following = opening.runs[opener_i:opener_i + 2]
    assert opener.x == following.x
    assert following.y >= opener.y + opener.advance


def test_long_rotated_run_stays_inside_layout_and_paint_clip(font):
    text = "Supercalifragilisticexpialidocious"
    layout = layout_vertical_text(text, font, 100, 700)
    assert layout.fits
    run = layout.runs[0]
    assert run.kind == "rotate"
    assert run.advance > 100
    assert 0 <= run.x and run.x + run.column_width <= layout.width
    assert 0 <= run.y and run.y + run.advance <= layout.height

    image = QImage(120, 720, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    paint_layout(painter, QRectF(10, 10, 100, 700), layout, font, QColor("black"))
    painter.end()
    colored = [
        (x, y) for y in range(image.height()) for x in range(image.width())
        if image.pixelColor(x, y) != QColor("white")
    ]
    # Some CI machines have no usable font fallback, so raster output can be
    # empty; when Qt paints ink, the explicit clip must keep it in the rect.
    assert all(10 <= x < 110 and 10 <= y < 710 for x, y in colored)


def test_long_text_and_narrow_box_report_overflow(font):
    narrow = layout_vertical_text("漢字漢字漢字漢字", font, 1, 10)
    assert not narrow.fits
    long_layout = layout_vertical_text("漢" * 25_000, font, 100, 100)
    assert not long_layout.fits
    assert long_layout.truncated
    assert len(long_layout.runs) <= 20_000


def test_paint_layout_uses_supplied_layout(font):
    layout = layout_vertical_text("縦書き", font, 100, 120)
    image = QImage(120, 140, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))

    drawn = []

    class RecordingPainter(QPainter):
        def drawText(self, *args):
            drawn.append(args[-1])
            return super().drawText(*args)

    painter = RecordingPainter(image)
    try:
        paint_layout(painter, QRectF(10, 10, 100, 120), layout, font, QColor("black"))
    finally:
        painter.end()
    assert drawn
    assert drawn == [run.draw_text or run.text for run in layout.runs]
    assert all(
        10 <= x < 110 and 10 <= y < 130
        for y in range(image.height()) for x in range(image.width())
        if image.pixelColor(x, y) != QColor("white")
    )
