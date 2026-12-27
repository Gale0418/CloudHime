"""Keep captions stable during repeated cached frames, using real Qt widgets."""
import random

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QProxyStyle

import cloudhime_ui
from cloudhime_ui import MIN_BUBBLE_FONT_PT, OverlayWindow


@pytest.fixture
def overlay(qtbot):
    window = OverlayWindow()
    qtbot.addWidget(window)
    yield window
    window.timer.stop()


@pytest.mark.parametrize("mode", ["bubble", "relief", "screenshot"])
def test_identical_frame_keeps_caption_widgets(overlay, mode):
    overlay.set_render_context("region", mode, scan_region=(100, 100, 240, 100))
    result = [("Stay on this page", 100, 100, 180, 40)]
    overlay.update_bubbles(result)
    caption = overlay.bubbles[0]
    geometry = caption.geometry()
    overlay.update_bubbles([list(row) for row in result])
    assert overlay.bubbles[0] is caption
    assert caption.geometry() == geometry
    assert caption.text() == result[0][0]


def test_changed_text_or_position_replaces_caption(overlay):
    overlay.update_bubbles([("First sentence", 100, 100, 180, 40)])
    first = overlay.bubbles[0]
    overlay.update_bubbles([("Next sentence", 100, 100, 180, 40)])
    second = overlay.bubbles[0]
    assert second is not first
    assert second.text() == "Next sentence"
    overlay.update_bubbles([("Next sentence", 200, 100, 180, 40)])
    assert overlay.bubbles[0] is not second
    assert overlay.bubbles[0].source_rect.x() == 200


def test_changed_render_context_relayouts_identical_caption(overlay):
    result = [("Same text, different placement", 100, 100, 180, 40)]
    overlay.update_bubbles(result)
    first = overlay.bubbles[0]
    overlay.set_render_context("region", "relief", scan_region=(100, 100, 240, 100))
    overlay.update_bubbles(result)
    assert overlay.bubbles[0] is not first
    assert overlay.bubbles[0].render_mode == "relief"


@pytest.mark.parametrize("stream_api", ["chunk", "batch"])
def test_final_result_replaces_stream_text_even_when_it_matches_previous_frame(overlay, stream_api):
    result = [("Previous final result", 100, 100, 180, 40)]
    overlay.update_bubbles(result)
    if stream_api == "chunk":
        overlay.update_translation_stream(0, "New partial text", "google", 100, 100, 180, 40)
    else:
        overlay.update_bubble_text_only([("New partial text", 100, 100, 180, 40)])
    assert overlay.bubbles[0].text() == "New partial text"
    overlay.update_bubbles(result)
    assert overlay.bubbles[0].text() == "Previous final result"


def test_clear_invalidates_cached_caption(overlay):
    result = [("Show it again after clearing", 100, 100, 180, 40)]
    overlay.update_bubbles(result)
    first = overlay.bubbles[0]
    overlay.clear_all()
    assert not overlay.bubbles
    assert not first.isVisible()
    overlay.update_bubbles(result)
    assert overlay.bubbles[0] is not first
    assert overlay.bubbles[0].text() == result[0][0]


@pytest.mark.parametrize("change", ["theme", "font"])
def test_display_style_changes_refresh_identical_caption(overlay, change):
    result = [("Read in the new display style", 100, 100, 180, 40)]
    overlay.update_bubbles(result)
    first = overlay.bubbles[0]
    if change == "theme":
        overlay.set_theme_mode("dark")
    else:
        font = overlay.font()
        font.setPointSizeF(font.pointSizeF() + 2)
        overlay.setFont(font)
    overlay.update_bubbles(result)
    assert overlay.bubbles[0] is not first


def test_long_caption_shrinks_before_expanding_to_full_overlay(overlay):
    overlay.setGeometry(0, 0, 970, 1187)
    overlay.set_render_context("region", "bubble", relief_font_pt=32)
    # Escapes keep the source UTF-8-safe across Windows console code pages.
    text = "\u7ffb\u8b6f\u6587\u5b57\u6e2c\u8a66" * 20

    overlay.update_bubbles([(text, 231, 435, 69, 235)])

    bubble = overlay.bubbles[0]
    rect = bubble.geometry()
    assert rect.width() < overlay.width()
    assert MIN_BUBBLE_FONT_PT <= bubble.font().pointSizeF() < 32
    assert bubble.measure_text_height(text, rect.width(), bubble.font().pointSizeF()) <= rect.height()
    assert rect.left() >= 0 and rect.top() >= 0
    assert rect.right() < overlay.width() and rect.bottom() < overlay.height()
    assert overlay.snapshot_results() == [(text, 231, 435, 69, 235)]


def test_bubble_at_bottom_right_edge_stays_inside_overlay(overlay):
    overlay.setGeometry(0, 0, 970, 1187)
    overlay.set_render_context("region", "bubble", relief_font_pt=18)

    overlay.update_bubbles([("Edge caption", 930, 1140, 35, 40)])

    rect = overlay.bubbles[0].geometry()
    assert rect.left() >= 0 and rect.top() >= 0
    assert rect.right() < overlay.width() and rect.bottom() < overlay.height()


def test_caption_keeps_full_overlay_fallback_when_minimum_size_cannot_fit_locally(overlay):
    overlay.setGeometry(0, 0, 970, 1187)
    overlay.set_render_context("region", "bubble", relief_font_pt=18)
    text = "\u7ffb\u8b6f\u6587\u5b57\u6e2c\u8a66" * 333

    overlay.update_bubbles([(text, 231, 435, 69, 235)])

    bubble = overlay.bubbles[0]
    assert bubble.measure_text_height(text, 360, MIN_BUBBLE_FONT_PT) > 260
    assert bubble.geometry().width() == overlay.width()
    assert MIN_BUBBLE_FONT_PT <= bubble.font().pointSizeF() <= 18
    assert bubble.measure_text_height(
        text, bubble.width(), bubble.font().pointSizeF()
    ) <= bubble.height()


def test_four_bubble_page_preserves_font_and_fits_qss_content(qtbot):
    import ui_fonts

    app = QApplication.instance()
    original_app_font = app.font()
    ui_fonts.apply_ui_font("zh-TW", app)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    overlay._refresh_desktop_geometry = lambda **_kwargs: False
    overlay.setFont(app.font())
    overlay.setGeometry(0, 0, 474, 510)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    results = [
        ("寶物庫一定就在前方那座建築物裡。", 411, 57, 42, 152),
        ("快說出真相吧。要不然，你就會和同伴走上同一條道路。", 158, 63, 67, 231),
        ("那傢伙說的話，我不認為會是謊言。", 393, 303, 67, 163),
        ("建築物裡有一大堆寶物，而且都是珍貴的收藏。", 14, 295, 67, 136),
    ]

    try:
        overlay.update_bubbles(results, _refresh_geometry=False)

        assert len(overlay.bubbles) == 4
        for bubble in overlay.bubbles:
            rect = bubble.geometry()
            assert bubble.measure_label_height(
                bubble.text(), rect.width(), bubble.font().pointSizeF()
            ) <= rect.height()
        old_scan_mode = overlay.scan_mode
        overlay.scan_mode = "region"  # Bypass only the new fullscreen shrink branch.
        try:
            legacy_layouts = []
            for bubble in overlay.bubbles:
                legacy_rect, legacy_size = bubble.compute_bubble_layout(
                    bubble.text(), *bubble.source_rect.getRect(),
                    fixed_font_size=18, tight=True,
                )
                assert legacy_size == 18
                legacy_layouts.append(legacy_rect)
        finally:
            overlay.scan_mode = old_scan_mode
        for bubble, legacy_rect in zip(overlay.bubbles, legacy_layouts):
            assert MIN_BUBBLE_FONT_PT <= bubble.font().pointSizeF() <= 18
            assert bubble.measure_label_height(
                bubble.text(), bubble.width(), bubble.font().pointSizeF()
            ) <= bubble.height()
            if bubble.font().pointSizeF() == 18:
                assert bubble.geometry().height() >= legacy_rect.height()
        lower_left = overlay.bubbles[-1]
        assert lower_left.geometry().width() < legacy_layouts[-1].width()
        assert 14 <= lower_left.font().pointSizeF() < 18
        assert all(
            not first.geometry().intersects(second.geometry())
            for index, first in enumerate(overlay.bubbles)
            for second in overlay.bubbles[index + 1:]
        )
        assert overlay.snapshot_results() == results
    finally:
        app.setFont(original_app_font)


def test_tight_bubble_keeps_fixed_size_when_source_width_already_fits(overlay):
    overlay.setGeometry(0, 0, 474, 510)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    text = "短句"

    overlay.update_bubbles([(text, 100, 100, 140, 120)])

    bubble = overlay.bubbles[0]
    assert bubble.font().pointSizeF() == 18
    assert bubble.geometry().width() == 142
    assert bubble.measure_text_height(
        text, bubble.width(), bubble.font().pointSizeF()
    ) <= bubble.height()


def test_fullscreen_009_translation_fits_actual_label_and_keeps_neighbor_count(qtbot):
    import ui_fonts

    app = QApplication.instance()
    original_app_font = app.font()
    ui_fonts.apply_ui_font("zh-TW", app)
    window = OverlayWindow()
    qtbot.addWidget(window)
    window.timer.stop()
    window._refresh_desktop_geometry = lambda **_kwargs: False
    window.setFont(app.font())
    window.setGeometry(0, 0, 1124, 1600)
    window.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    translation = "幸好是在館內啊，要是在外面丟這種大臉的話……"
    results = [
        (translation, 517, 901, 63, 146),
        ("艾德凡家會變成怎樣啊……!!", 450, 906, 34, 118),
    ]

    try:
        window.update_bubbles(results, _refresh_geometry=False)

        assert len(window.bubbles) == len(results)
        bubble = next(item for item in window.bubbles if item.text() == translation)
        rect = bubble.geometry()
        assert bubble.measure_label_height(
            translation, rect.width(), bubble.font().pointSizeF()
        ) <= rect.height()
        assert MIN_BUBBLE_FONT_PT <= bubble.font().pointSizeF() <= 18
        assert rect.left() >= 0 and rect.top() >= 0
        assert rect.right() < window.width() and rect.bottom() < window.height()
        assert abs(rect.center().x() - (517 + 63 // 2)) <= 1
        assert abs(rect.center().y() - (901 + 146 // 2)) <= 1
        assert window.snapshot_results() == results
    finally:
        app.setFont(original_app_font)


def test_fullscreen_tall_edge_caption_shrinks_and_stays_in_viewport(overlay):
    overlay.setGeometry(0, 0, 1124, 1600)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    text = "幸好是在館內啊要是在外面丟這種大臉的話" * 10
    source = (text, 900, 1420, 63, 146)

    overlay.update_bubbles([source])

    bubble = overlay.bubbles[0]
    rect = bubble.geometry()
    assert MIN_BUBBLE_FONT_PT <= bubble.font().pointSizeF() < 18
    assert bubble.measure_label_height(
        text, rect.width(), bubble.font().pointSizeF()
    ) <= rect.height()
    assert rect.left() >= 0 and rect.top() >= 0
    assert rect.right() < overlay.width() and rect.bottom() < overlay.height()
    assert overlay.snapshot_results() == [source]


def test_fullscreen_tight_layout_clamps_negative_and_oversized_source_boxes(overlay):
    overlay._refresh_desktop_geometry = lambda **_kwargs: False
    overlay.setGeometry(0, 0, 128, 96)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    results = [
        ("短句可完整顯示", -30, -12, 800, 400),
        ("第二個短句", 6, 50, 40, 30),
    ]

    overlay.update_bubbles(results, _refresh_geometry=False)

    assert overlay.snapshot_results() == results
    assert len(overlay.bubbles) == len(results)
    for bubble in overlay.bubbles:
        rect = bubble.geometry()
        assert 0 <= rect.left() and 0 <= rect.top()
        assert rect.right() < overlay.width() and rect.bottom() < overlay.height()
        assert rect.width() <= overlay.width()
        assert rect.height() <= overlay.height()
        assert bubble.measure_label_height(
            bubble.text(), rect.width(), bubble.font().pointSizeF()
        ) <= rect.height()


def test_fullscreen_bubble_keeps_fixed_size_for_small_width_growth(overlay, monkeypatch):
    overlay.setGeometry(0, 0, 474, 510)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    overlay.update_bubbles([("small growth probe", 100, 100, 94, 80)])
    bubble = overlay.bubbles[0]

    def measured_height(_text, width, size):
        if size == 18 and width >= 105:
            return 40
        return 1000

    monkeypatch.setattr(bubble, "measure_text_height", measured_height)
    rect, size = bubble.compute_bubble_layout(
        bubble.text(), 100, 100, 94, 80, fixed_font_size=18, tight=True
    )

    assert rect.width() == 105
    assert size == 18


def test_tight_bubble_keeps_expanded_fixed_size_when_four_point_shrink_wont_fit(overlay, monkeypatch):
    overlay.setGeometry(0, 0, 474, 510)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    overlay.update_bubbles([("fallback probe", 100, 100, 67, 80)])
    bubble = overlay.bubbles[0]

    def measured_height(_text, width, size):
        if width >= 139 and size == 18:
            return 48
        return 1000

    def measured_label_height(_text, width, size):
        return 1000

    monkeypatch.setattr(bubble, "measure_text_height", measured_height)
    monkeypatch.setattr(bubble, "measure_label_height", measured_label_height)
    rect, size = bubble.compute_bubble_layout(
        bubble.text(), 100, 100, 67, 80, fixed_font_size=18, tight=True
    )

    assert rect.width() == 139
    assert size == 18


def test_tight_bubble_shrinks_only_when_label_rendering_fits(overlay, monkeypatch):
    overlay.setGeometry(0, 0, 474, 510)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    overlay.update_bubbles([("fallback probe", 100, 100, 67, 80)])
    bubble = overlay.bubbles[0]

    def measured_height(_text, width, size):
        if width >= 139 and size == 18:
            return 48
        return 1000

    def measured_label_height(_text, width, size):
        if size == 14 and width <= 138:
            return 100
        return 1000

    monkeypatch.setattr(bubble, "measure_text_height", measured_height)
    monkeypatch.setattr(bubble, "measure_label_height", measured_label_height)
    rect, size = bubble.compute_bubble_layout(
        bubble.text(), 100, 100, 67, 80, fixed_font_size=18, tight=True
    )

    assert rect.width() == 96
    assert rect.height() == 100
    assert size == 14


@pytest.mark.parametrize("mode", ["bubble", "relief"])
def test_adjacent_long_captions_avoid_overlap_and_keep_capture_geometry(overlay, mode):
    overlay.setGeometry(0, 0, 3000, 800)
    overlay.set_render_context(
        "region", mode, relief_offset_x=18, relief_offset_y=-12,
        relief_font_pt=32, scan_region=(400, 260, 200, 120),
    )
    results = [
        ("第一行 / First line / 一行目", 60, 140, 180, 32),
        ("第二行 / Second line / 二行目", 60, 180, 190, 32),
    ]

    overlay.update_bubbles(results)
    first, second = overlay.bubbles
    assert not first.geometry().intersects(second.geometry())
    assert overlay.snapshot_results() == results
    assert [bubble.font().pointSizeF() for bubble in overlay.bubbles] == [32, 32]
    assert [bubble.source_rect.getRect() for bubble in overlay.bubbles] == [
        row[1:] for row in results
    ]

    stable_widgets = tuple(overlay.bubbles)
    stable_geometry = tuple(bubble.geometry() for bubble in overlay.bubbles)
    overlay.update_bubbles([list(row) for row in results])
    assert tuple(overlay.bubbles) == stable_widgets
    assert tuple(bubble.geometry() for bubble in overlay.bubbles) == stable_geometry

    streamed_results = [
        ("Updated first caption with a longer translation", *results[0][1:]),
        ("Updated second caption with a longer translation", *results[1][1:]),
    ]
    overlay.update_translation_stream(0, streamed_results[0][0], "test", *results[0][1:])
    assert not overlay.bubbles[0].geometry().intersects(overlay.bubbles[1].geometry())
    stream_geometry = tuple(bubble.geometry() for bubble in overlay.bubbles)
    for _ in range(3):
        overlay.update_translation_stream(0, streamed_results[0][0], "test", *results[0][1:])
    assert tuple(bubble.geometry() for bubble in overlay.bubbles) == stream_geometry

    overlay.update_bubble_text_only(streamed_results)
    assert not overlay.bubbles[0].geometry().intersects(overlay.bubbles[1].geometry())
    text_only_geometry = tuple(bubble.geometry() for bubble in overlay.bubbles)
    overlay.update_bubbles(streamed_results)
    assert tuple(bubble.geometry() for bubble in overlay.bubbles) == text_only_geometry
    assert overlay.snapshot_results() == streamed_results


class _ScreenGeometry:
    def __init__(self, rect, device_pixel_ratio=1.0):
        self._rect = QRect(*rect)
        self._device_pixel_ratio = device_pixel_ratio

    def geometry(self):
        return QRect(self._rect)

    def availableGeometry(self):
        return QRect(self._rect)

    def devicePixelRatio(self):
        return self._device_pixel_ratio


class _MssMonitors:
    def __init__(self, monitors):
        self.monitors = monitors

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _mock_desktop(monkeypatch, screens, monitors):
    monkeypatch.setattr(
        QApplication, "screens", staticmethod(lambda: list(screens))
    )
    monkeypatch.setattr(
        QApplication, "primaryScreen", staticmethod(lambda: screens[0])
    )
    monkeypatch.setattr(cloudhime_ui.mss, "mss", lambda: _MssMonitors(monitors))


@pytest.mark.parametrize(
    "screens, monitors, source_rect, expected_origin",
    [
        (
            [((0, 0, 1000, 700), 1.0), ((1000, 0, 800, 700), 1.0)],
            [
                {"left": 0, "top": 0, "width": 1800, "height": 700},
                {"left": 0, "top": 0, "width": 1000, "height": 700},
                {"left": 1000, "top": 0, "width": 800, "height": 700},
            ],
            (1120, 90, 120, 40),
            (0, 0),
        ),
        (
            [((0, 0, 1000, 700), 1.0), ((-800, 0, 800, 700), 1.0)],
            [
                {"left": -800, "top": 0, "width": 1800, "height": 700},
                {"left": 0, "top": 0, "width": 1000, "height": 700},
                {"left": -800, "top": 0, "width": 800, "height": 700},
            ],
            (-680, 90, 120, 40),
            (-800, 0),
        ),
    ],
    ids=["right-side-monitor", "negative-origin-monitor"],
)
def test_verified_virtual_desktop_maps_fullscreen_and_stream_boxes(
    qtbot, monkeypatch, screens, monitors, source_rect, expected_origin
):
    mocked_screens = [_ScreenGeometry(*screen) for screen in screens]
    _mock_desktop(monkeypatch, mocked_screens, monitors)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)

    x, y, width, height = source_rect
    overlay.update_bubbles([("Global box", x, y, width, height)])

    assert overlay._global_desktop_mapping_verified is True
    assert overlay.geometry() == QRect(-800 if expected_origin[0] < 0 else 0, 0, 1800, 700)
    assert overlay.bubbles[0].source_rect == QRect(
        x - expected_origin[0], y - expected_origin[1], width, height
    )
    assert overlay.snapshot_results() == [("Global box", x, y, width, height)]

    overlay.update_translation_stream(
        0, "Streamed", "test", x + 12, y + 7, width + 3, height + 2
    )
    assert overlay.bubbles[0].source_rect == QRect(
        x + 12 - expected_origin[0],
        y + 7 - expected_origin[1],
        width + 3,
        height + 2,
    )
    assert overlay.snapshot_results() == [
        ("Streamed", x + 12, y + 7, width + 3, height + 2)
    ]
    text_only = [("Batch update", x + 20, y + 11, width + 5, height + 4)]
    overlay.update_bubble_text_only(text_only)
    assert overlay.bubbles[0].source_rect == QRect(
        x + 20 - expected_origin[0],
        y + 11 - expected_origin[1],
        width + 5,
        height + 4,
    )
    assert overlay.snapshot_results() == text_only


def test_verified_virtual_desktop_maps_region_anchor_and_single_screen_is_unchanged(
    qtbot, monkeypatch
):
    screen = _ScreenGeometry((0, 0, 1000, 700), 1.0)
    _mock_desktop(
        monkeypatch,
        [screen],
        [
            {"left": 0, "top": 0, "width": 1000, "height": 700},
            {"left": 0, "top": 0, "width": 1000, "height": 700},
        ],
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    overlay.set_render_context(
        "region", "screenshot", scan_region=(100, 120, 400, 240)
    )
    result = ("Selection text", 130, 150, 80, 30)
    overlay.update_bubbles([result])

    assert overlay.geometry() == QRect(0, 0, 1000, 700)
    assert overlay._global_desktop_mapping_verified is True
    assert overlay.bubbles[0].region_rect == QRect(100, 120, 400, 240)
    assert overlay.bubbles[0].geometry() == QRect(100, 120, 400, 240)
    assert overlay.snapshot_results() == [result]
    overlay.update_translation_stream(0, "Streamed selection", "test", 140, 160, 90, 35)
    assert overlay.bubbles[0].region_rect == QRect(100, 120, 400, 240)
    assert overlay.bubbles[0].geometry() == QRect(100, 120, 400, 240)
    assert overlay.snapshot_results() == [("Streamed selection", 140, 160, 90, 35)]


def test_single_scaled_screen_maps_physical_ocr_edges_and_roundtrips(qtbot, monkeypatch):
    screen = _ScreenGeometry((0, 0, 2048, 1152), 1.25)
    _mock_desktop(
        monkeypatch,
        [screen],
        [
            {"left": 0, "top": 0, "width": 2560, "height": 1440},
            {"left": 0, "top": 0, "width": 2560, "height": 1440},
        ],
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    physical_boxes = [
        (0, 0, 100, 80),
        (2460, 0, 100, 80),
        (0, 1360, 100, 80),
        (2470, 1370, 70, 50),
    ]

    overlay._refresh_desktop_geometry(force_mss_check=True)

    assert overlay._global_desktop_mapping_verified is True
    assert overlay.geometry() == QRect(0, 0, 2048, 1152)
    for physical in physical_boxes:
        logical = overlay._global_to_overlay_rect(QRect(*physical))
        assert logical.left() >= 0 and logical.top() >= 0
        assert logical.x() + logical.width() <= 2048
        assert logical.y() + logical.height() <= 1152
        roundtrip = overlay._overlay_to_global_rect(logical)
        assert roundtrip.left() <= physical[0]
        assert roundtrip.top() <= physical[1]
        assert roundtrip.x() + roundtrip.width() >= physical[0] + physical[2]
        assert roundtrip.y() + roundtrip.height() >= physical[1] + physical[3]

    result = [(f"Corner {index}", *box) for index, box in enumerate(physical_boxes)]
    overlay.update_bubbles(result, _refresh_geometry=False)
    assert len(overlay.bubbles) == 4
    assert overlay.bubbles[-1].source_rect == QRect(1976, 1096, 56, 40)
    assert all(
        bubble.geometry().intersects(QRect(0, 0, 2048, 1152))
        for bubble in overlay.bubbles
    )
    assert overlay.snapshot_results() == result


def test_single_scaled_screen_maps_nonzero_origins_and_rejects_inconsistent_scale(
    qtbot, monkeypatch
):
    screen = _ScreenGeometry((100, 50, 2048, 1152), 1.25)
    _mock_desktop(
        monkeypatch,
        [screen],
        [
            {"left": 125, "top": 63, "width": 2560, "height": 1440},
            {"left": 125, "top": 63, "width": 2560, "height": 1440},
        ],
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    overlay._refresh_desktop_geometry(force_mss_check=True)
    assert overlay._global_desktop_mapping_verified is True
    assert overlay.geometry() == QRect(100, 50, 2048, 1152)
    physical = QRect(1375, 688, 125, 63)
    logical = overlay._global_to_overlay_rect(physical)
    assert logical == QRect(1000, 500, 100, 51)
    assert overlay._overlay_to_global_rect(logical).contains(physical)

    class _SelectionOrigin:
        def mapToGlobal(self, point):
            return point + QPoint(100, 50)

    selected = overlay._selection_to_mss_rect(QRect(1000, 500, 100, 51), _SelectionOrigin())
    assert selected == QRect(1375, 688, 125, 64)

    frame = cloudhime_ui.RegionSelectionFrame()
    qtbot.addWidget(frame)
    frame.coordinate_mapper = overlay
    frame.show_region((1375, 688, 125, 63))
    assert frame.region_rect == QRect(1375, 688, 125, 63)
    assert frame.geometry() == QRect(1090, 540, 120, 71)

    def drag(local_start, logical_delta):
        global_start = frame.geometry().topLeft() + local_start
        press = QMouseEvent(
            QEvent.MouseButtonPress, QPointF(local_start), QPointF(global_start),
            Qt.LeftButton, Qt.LeftButton, Qt.NoModifier,
        )
        frame.mousePressEvent(press)
        global_end = global_start + logical_delta
        move = QMouseEvent(
            QEvent.MouseMove, QPointF(local_start + logical_delta), QPointF(global_end),
            Qt.NoButton, Qt.LeftButton, Qt.NoModifier,
        )
        frame.mouseMoveEvent(move)
        return frame.region_rect

    emitted = []
    frame.region_changed.connect(emitted.append)
    cases = [
        (QPoint(10, 35), QPoint(-8, 0), QRect(1365, 688, 135, 63)),
        (QPoint(110, 35), QPoint(8, 0), QRect(1375, 688, 135, 63)),
        (QPoint(60, 10), QPoint(0, -8), QRect(1375, 678, 125, 73)),
        (QPoint(60, 61), QPoint(0, 8), QRect(1375, 688, 125, 73)),
        (QPoint(60, 35), QPoint(8, -8), QRect(1385, 678, 125, 63)),
    ]
    for local_start, delta, expected in cases:
        frame.show_region((1375, 688, 125, 63))
        assert drag(local_start, delta) == expected
        assert emitted[-1] == expected.getRect()

    _mock_desktop(
        monkeypatch,
        [screen],
        [
            {"left": 125, "top": 63, "width": 2500, "height": 1400},
            {"left": 125, "top": 63, "width": 2500, "height": 1400},
        ],
    )
    assert overlay._query_desktop_geometry()[0] is False
    # Unknown scale retains the established identity behavior and never
    # partially applies the stale 1.25x mapping.
    overlay._global_desktop_mapping_verified = False
    assert overlay._selection_to_mss_rect(QRect(10, 20, 30, 40), _SelectionOrigin()) == QRect(10, 20, 30, 40)


def test_single_screen_accepts_subpixel_geometry_rounding_with_one_axis_scale(
    qtbot, monkeypatch
):
    screen = _ScreenGeometry((0, 0, 1093, 614), 1.25)
    monitors = [
        {"left": 0, "top": 0, "width": 1366, "height": 768},
        {"left": 0, "top": 0, "width": 1366, "height": 768},
    ]
    _mock_desktop(monkeypatch, [screen], monitors)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)

    overlay._refresh_desktop_geometry(force_mss_check=True)

    assert overlay._global_desktop_mapping_verified is True
    assert overlay.geometry() == QRect(0, 0, 1093, 614)
    assert overlay._desktop_scale_x == overlay._desktop_scale_y == 1.25
    edge_rect = overlay._global_to_overlay_rect(QRect(1350, 750, 16, 18))
    assert edge_rect == QRect(1080, 600, 13, 14)
    assert edge_rect.x() + edge_rect.width() <= 1093
    assert edge_rect.y() + edge_rect.height() <= 614
    logical_fullscreen = overlay._overlay_to_global_rect(QRect(0, 0, 1093, 614))
    assert logical_fullscreen == QRect(0, 0, 1366, 768)

    mismatched = [dict(monitors[0], height=769), dict(monitors[1], height=769)]
    _mock_desktop(monkeypatch, [screen], mismatched)
    assert overlay._query_desktop_geometry()[0] is False


def test_scaled_mapping_keeps_outside_bubble_slots_and_stream_indices(qtbot, monkeypatch):
    screen = _ScreenGeometry((0, 0, 100, 100), 1.25)
    _mock_desktop(
        monkeypatch,
        [screen],
        [
            {"left": 0, "top": 0, "width": 125, "height": 125},
            {"left": 0, "top": 0, "width": 125, "height": 125},
        ],
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    results = [
        ("Outside", 150, 20, 10, 10),
        ("Partial", -5, 30, 10, 10),
        ("Inside", 30, 40, 10, 10),
    ]

    overlay.update_bubbles(results)

    assert len(overlay.bubbles) == 3
    assert not overlay.bubbles[0].isVisible()
    assert overlay.bubbles[1].isVisible()
    assert overlay.bubbles[2].isVisible()
    assert overlay.snapshot_results() == results
    visible_geometry = QRect(overlay.bubbles[2].geometry())
    overlay._reflow_bubble_mode_bubbles()
    assert overlay.bubbles[2].geometry() == visible_geometry

    overlay.update_translation_stream(1, "Partial became outside", "test", 150, 30, 10, 10)
    assert not overlay.bubbles[1].isVisible()
    assert overlay.bubbles[0].text() == "Outside"
    assert overlay.bubbles[1].text() == "Partial became outside"
    assert overlay.snapshot_results() == [
        results[0], ("Partial became outside", 150, 30, 10, 10), results[2]
    ]

    overlay.update_translation_stream(1, "Partial returned", "test", -5, 30, 10, 10)
    assert overlay.bubbles[1].isVisible()
    assert overlay.bubbles[1].source_global_rect == QRect(-5, 30, 10, 10)
    assert overlay.bubbles[0].text() == "Outside"

    overlay.update_bubble_text_only([
        ("Outside text update", 150, 20, 10, 10),
        ("Partial text update", 30, 30, 10, 10),
        ("Inside text update", 30, 40, 10, 10),
    ])
    assert not overlay.bubbles[0].isVisible()
    assert overlay.bubbles[1].isVisible()
    assert overlay.bubbles[1].source_global_rect == QRect(30, 30, 10, 10)
    assert overlay.snapshot_results() == [
        ("Outside text update", 150, 20, 10, 10),
        ("Partial text update", 30, 30, 10, 10),
        ("Inside text update", 30, 40, 10, 10),
    ]


def test_exact_one_to_one_mapping_keeps_existing_outside_box_behavior(qtbot, monkeypatch):
    screen = _ScreenGeometry((0, 0, 100, 100), 1.0)
    _mock_desktop(
        monkeypatch,
        [screen],
        [
            {"left": 0, "top": 0, "width": 100, "height": 100},
            {"left": 0, "top": 0, "width": 100, "height": 100},
        ],
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)

    overlay.update_bubbles([("Legacy outside", 150, 20, 10, 10)])

    assert overlay._global_desktop_mapping_verified is True
    assert overlay._desktop_scale_x == overlay._desktop_scale_y == 1.0
    assert overlay.bubbles[0].isVisible()
    assert overlay.snapshot_results() == [("Legacy outside", 150, 20, 10, 10)]


def test_unverified_mixed_dpi_keeps_legacy_primary_screen_geometry(qtbot, monkeypatch):
    screens = [
        _ScreenGeometry((0, 0, 1000, 700), 1.0),
        _ScreenGeometry((1000, 0, 1200, 840), 1.2),
    ]
    _mock_desktop(
        monkeypatch,
        screens,
        [
            {"left": 0, "top": 0, "width": 2200, "height": 840},
            {"left": 0, "top": 0, "width": 1000, "height": 700},
            {"left": 1000, "top": 0, "width": 1200, "height": 840},
        ],
    )
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    overlay.update_bubbles([("Legacy placement", 1100, 100, 80, 32)])

    assert overlay._global_desktop_mapping_verified is False
    assert overlay.geometry() == QRect(0, 0, 1000, 700)
    assert overlay.bubbles[0].source_rect == QRect(1100, 100, 80, 32)
    assert overlay.snapshot_results() == [("Legacy placement", 1100, 100, 80, 32)]


@pytest.mark.parametrize("recovery_update", ["stream", "text_only"])
def test_unverified_mapping_retries_after_throttle_and_remaps_global_rects(
    qtbot, monkeypatch, recovery_update
):
    primary = _ScreenGeometry((0, 0, 1000, 700), 1.0)
    secondary = _ScreenGeometry((-800, 0, 800, 700), 1.0)
    screens = [primary]
    monitor_snapshot = [
        [
            {"left": 0, "top": 0, "width": 1000, "height": 700},
            {"left": 0, "top": 0, "width": 1000, "height": 700},
        ]
    ]
    mss_calls = []
    monkeypatch.setattr(
        QApplication, "screens", staticmethod(lambda: list(screens))
    )
    monkeypatch.setattr(
        QApplication, "primaryScreen", staticmethod(lambda: primary)
    )

    def make_mss():
        mss_calls.append(None)
        return _MssMonitors(monitor_snapshot[0])

    monkeypatch.setattr(cloudhime_ui.mss, "mss", make_mss)
    overlay = OverlayWindow()
    qtbot.addWidget(overlay)
    now = [1.0]
    overlay._monotonic_now = lambda: now[0]
    overlay._last_mss_geometry_check_at = 0.0
    overlay.set_render_context(
        "region", "relief", scan_region=(-700, 100, 300, 200)
    )

    # Qt sees the added left-hand monitor before MSS reports the new topology.
    screens.append(secondary)
    overlay.update_translation_stream(0, "Initial", "test", -650, 140, 100, 30)
    assert overlay._global_desktop_mapping_verified is False
    assert overlay.geometry() == QRect(0, 0, 1000, 700)
    assert len(mss_calls) == 2

    # MSS catches up, but a stream update inside the retry window does not open
    # another MSS session for each partial text event.
    monitor_snapshot[0] = [
        {"left": -800, "top": 0, "width": 1800, "height": 700},
        {"left": 0, "top": 0, "width": 1000, "height": 700},
        {"left": -800, "top": 0, "width": 800, "height": 700},
    ]
    now[0] = 1.2
    overlay.update_translation_stream(0, "Still waiting", "test", -645, 143, 100, 30)
    assert overlay._global_desktop_mapping_verified is False
    assert len(mss_calls) == 2

    now[0] = 1.6
    if recovery_update == "stream":
        overlay.update_translation_stream(
            0, "Recovered stream", "test", -640, 145, 105, 34
        )
        expected = ("Recovered stream", -640, 145, 105, 34)
    else:
        expected = ("Recovered batch", -635, 150, 110, 36)
        overlay.update_bubble_text_only([expected])

    assert overlay._global_desktop_mapping_verified is True
    assert overlay.geometry() == QRect(-800, 0, 1800, 700)
    assert overlay.bubbles[0].source_rect == QRect(
        expected[1] + 800, expected[2], expected[3], expected[4]
    )
    assert overlay.bubbles[0].source_global_rect == QRect(*expected[1:])
    assert overlay.bubbles[0].region_rect == QRect(100, 100, 300, 200)
    assert overlay.snapshot_results() == [expected]
    assert len(mss_calls) == 3


def _reference_reflow_bubble_mode_bubbles(window):
    """Independent copy of the pre-grid placement loop for differential tests."""
    gap = 6
    max_nearby_conflicts = 12
    placed = []
    ordered = sorted(
        window.bubbles,
        key=lambda bubble: (bubble.source_rect.top(), bubble.source_rect.left()),
    )
    for bubble in ordered:
        source = QRect(bubble.source_rect)
        desired, font_size = bubble.compute_cached_text_layout(
            bubble.text(), source.x(), source.y(), source.width(), source.height(),
        )
        bubble.setFont(bubble._get_bubble_font(font_size))
        desired = QRect(desired)
        nearby_conflicts = []
        for index, occupied in enumerate(placed):
            if not desired.intersects(occupied.adjusted(-gap, -gap, gap, gap)):
                continue
            distance = (
                abs(occupied.center().x() - desired.center().x())
                + abs(occupied.center().y() - desired.center().y())
            )
            item = (distance, occupied.top(), occupied.left(), index, occupied)
            insert_at = next(
                (position for position, current in enumerate(nearby_conflicts)
                 if item[:4] < current[:4]),
                len(nearby_conflicts),
            )
            if insert_at < max_nearby_conflicts:
                nearby_conflicts.insert(insert_at, item)
                del nearby_conflicts[max_nearby_conflicts:]
            elif len(nearby_conflicts) < max_nearby_conflicts:
                nearby_conflicts.append(item)
        if not nearby_conflicts:
            bubble.setGeometry(desired)
            placed.append(desired)
            continue

        candidates = {(desired.x(), desired.y())}
        for *_key, occupied in nearby_conflicts:
            left = occupied.left() - gap - desired.width()
            right = occupied.right() + gap + 1
            top = occupied.top() - gap - desired.height()
            bottom = occupied.bottom() + gap + 1
            candidates.update({
                (desired.x(), top), (desired.x(), bottom),
                (left, desired.y()), (right, desired.y()),
                (left, top), (right, top), (left, bottom), (right, bottom),
            })

        best_rect = QRect(desired)
        best_score = None
        for x, y in candidates:
            candidate = QRect(x, y, desired.width(), desired.height())
            if not window.rect().contains(candidate):
                continue
            overlap = sum(
                window._rect_overlap_area(
                    candidate, previous.adjusted(-gap, -gap, gap, gap),
                )
                for previous in placed
            )
            distance = abs(x - desired.x()) + abs(y - desired.y())
            score = (overlap, distance, y, x)
            if best_score is None or score < best_score:
                best_score = score
                best_rect = candidate
        bubble.setGeometry(best_rect)
        placed.append(best_rect)


def test_bounded_rect_grid_caps_cells_and_preserves_candidate_order():
    grid = cloudhime_ui._BoundedRectGrid(cell_size=10, max_cells=64)
    exact_limit_rect = QRect(-70, -70, 80, 80)  # 8 x 8 signed-coordinate cells.
    grid.insert(5, exact_limit_rect)
    grid.insert(2, exact_limit_rect)
    assert len(grid.cells) == 64
    assert not grid.large_rect_indices
    assert list(grid.query(exact_limit_rect, 6)) == [2, 5]

    oversized = QRect(0, 0, 81, 81)  # 9 x 9 cells: must use overflow path.
    grid.insert(4, oversized)
    assert grid.large_rect_indices == [4]
    assert list(grid.query(QRect(0, 0, 1000, 1000), 6)) == list(range(6))
    assert 4 in grid.query(QRect(0, 0, 10, 10), 6)


@pytest.mark.parametrize("distribution", ["sparse", "dense", "overlap", "negative", "oversized"])
def test_reflow_grid_matches_independent_reference_randomized(qtbot, monkeypatch, distribution):
    rng = random.Random(9102026)
    inputs = []
    for index in range(72):
        if distribution == "sparse":
            x, y = (index % 9) * 100 + 5, (index // 9) * 70 + 5
            w, h = rng.randint(30, 75), rng.randint(24, 58)
        elif distribution == "dense":
            x, y = rng.randint(30, 380), rng.randint(25, 300)
            w, h = rng.randint(55, 150), rng.randint(35, 92)
        elif distribution == "overlap":
            x, y = 170 + rng.randint(-8, 8), 150 + rng.randint(-8, 8)
            w, h = rng.randint(40, 180), rng.randint(28, 110)
        elif distribution == "negative":
            x, y = rng.randint(-700, 450), rng.randint(-500, 350)
            w, h = rng.randint(24, 170), rng.randint(20, 105)
        else:
            x, y = rng.randint(-160, 400), rng.randint(-120, 300)
            w, h = rng.choice([3000, 700, 130]), rng.choice([2200, 400, 80])
        inputs.append((f"case-{index}", x, y, w, h, QRect(x, y, w, h)))

    def make_window():
        window = OverlayWindow()
        qtbot.addWidget(window)
        window.timer.stop()
        window._refresh_desktop_geometry = lambda **_kwargs: False
        window.setGeometry(0, 0, 640, 480)
        window.set_render_context("region", "bubble", scan_region=(0, 0, 640, 480))
        window.update_bubbles([row[:5] for row in inputs], _refresh_geometry=False)
        desired_by_text = {row[0]: row[5] for row in inputs}
        for bubble in window.bubbles:
            desired = desired_by_text[bubble.text()]
            monkeypatch.setattr(
                bubble, "compute_cached_text_layout",
                lambda *_args, _desired=QRect(desired): (QRect(_desired), 18.0),
            )
        return window

    reference = make_window()
    optimized = make_window()
    _reference_reflow_bubble_mode_bubbles(reference)
    optimized._reflow_bubble_mode_bubbles()
    expected = {bubble.text(): bubble.geometry().getRect() for bubble in reference.bubbles}
    actual = {bubble.text(): bubble.geometry().getRect() for bubble in optimized.bubbles}
    assert actual == expected


def test_grid_reflow_stream_content_geometry_and_viewport_bounds(overlay):
    overlay._refresh_desktop_geometry = lambda **_kwargs: False
    overlay.setGeometry(0, 0, 640, 480)
    overlay.set_render_context("fullscreen", "bubble", relief_font_pt=18)
    inputs = [
        (f"caption-{index}", 20 + (index % 5) * 115, 18 + (index // 5) * 77, 80, 48)
        for index in range(25)
    ]
    overlay.update_bubbles(inputs, _refresh_geometry=False)
    source_rects = {bubble.text(): bubble.source_rect.getRect() for bubble in overlay.bubbles}
    overlay.update_translation_stream(12, "caption-12 partial", "google", *inputs[12][1:])

    snapshot = overlay.snapshot_results()
    assert len(snapshot) == len(inputs)
    assert any(row[0] == "caption-12 partial" for row in snapshot)
    for bubble in overlay.bubbles:
        assert bubble.source_rect.getRect() == (
            source_rects.get(bubble.text(), inputs[12][1:])
            if bubble.text() != "caption-12 partial" else inputs[12][1:]
        )
        rect = bubble.geometry()
        assert 0 <= rect.left() and 0 <= rect.top()
        assert rect.right() < overlay.width() and rect.bottom() < overlay.height()


def _count_layout_calls(monkeypatch, bubbles):
    calls = [0] * len(bubbles)
    for index, bubble in enumerate(bubbles):
        original = bubble.compute_text_layout

        def counted(text, x, y, w, h, *, _index=index, _original=original):
            calls[_index] += 1
            return _original(text, x, y, w, h)

        monkeypatch.setattr(bubble, "compute_text_layout", counted)
    return calls


def test_stream_reflow_reuses_unchanged_desired_layouts_and_repositions_neighbors(
    overlay, monkeypatch
):
    overlay.setGeometry(0, 0, 700, 500)
    overlay.set_render_context("region", "bubble", relief_font_pt=24)
    results = [
        ("短句", 100, 100, 96, 40),
        ("另一段短句", 260, 100, 96, 40),
        ("遠處字幕", 540, 100, 96, 40),
    ]
    overlay.update_bubbles(results)
    bubbles = tuple(overlay.bubbles)
    initial_neighbor_rect = QRect(bubbles[1].geometry())
    assert all(bubble._desired_layout_cache is not None for bubble in bubbles)
    calls = _count_layout_calls(monkeypatch, bubbles)

    long_text = "這是一段會變長的串流字幕，用來確認後面字幕仍會重新避讓。" * 2
    overlay.update_translation_stream(0, long_text, "test", *results[0][1:])

    assert calls == [1, 0, 0]
    assert not bubbles[0].geometry().intersects(bubbles[1].geometry())
    assert bubbles[1].geometry() != initial_neighbor_rect
    assert not bubbles[1].geometry().intersects(bubbles[2].geometry())

    calls[:] = [0, 0, 0]
    overlay.update_translation_stream(0, "短句", "test", *results[0][1:])

    assert calls == [1, 0, 0]
    assert bubbles[1].geometry() == initial_neighbor_rect
    assert all(
        not first.geometry().intersects(second.geometry())
        for index, first in enumerate(bubbles)
        for second in bubbles[index + 1:]
    )


@pytest.mark.parametrize(
    "change",
    ["text", "source_rect", "viewport", "font", "qss", "dpi", "mode"],
)
def test_desired_layout_cache_misses_when_layout_inputs_change(
    overlay, monkeypatch, change
):
    overlay.setGeometry(0, 0, 700, 500)
    overlay.set_render_context("region", "bubble", relief_font_pt=18)
    source = ("Cache key probe", 120, 100, 110, 46)
    overlay.update_bubbles([source])
    bubble = overlay.bubbles[0]
    calls = _count_layout_calls(monkeypatch, [bubble])

    text, x, y, w, h = source
    if change == "text":
        text += " changed"
    elif change == "source_rect":
        x += 1
    elif change == "viewport":
        overlay.resize(701, 500)
    elif change == "font":
        font = overlay.font()
        font.setPointSizeF(font.pointSizeF() + 1)
        overlay.setFont(font)
    elif change == "qss":
        bubble.setStyleSheet(bubble.styleSheet() + "\nQLabel { padding: 1px; }")
    elif change == "dpi":
        current_dpi = bubble.devicePixelRatioF()
        monkeypatch.setattr(bubble, "devicePixelRatioF", lambda: current_dpi + 0.25)
    elif change == "mode":
        overlay.set_render_context("fullscreen", "relief", relief_font_pt=19)

    bubble.compute_cached_text_layout(text, x, y, w, h)

    assert calls == [1]


def test_desired_layout_cache_fails_closed_and_returns_rect_copies(
    overlay, monkeypatch
):
    overlay.update_bubbles([("Rect copy", 120, 100, 110, 46)])
    bubble = overlay.bubbles[0]
    first, first_size = bubble.compute_cached_text_layout(
        bubble.text(), *bubble.source_rect.getRect()
    )
    expected = QRect(first)
    first.translate(100, 100)
    second, second_size = bubble.compute_cached_text_layout(
        bubble.text(), *bubble.source_rect.getRect()
    )
    assert second == expected
    assert second_size == first_size

    calls = _count_layout_calls(monkeypatch, [bubble])
    monkeypatch.setattr(
        bubble, "styleSheet", lambda: (_ for _ in ()).throw(RuntimeError("style unavailable"))
    )
    for _ in range(2):
        bubble.compute_cached_text_layout(
            bubble.text(), *bubble.source_rect.getRect()
        )
    assert calls == [2]
    assert bubble._desired_layout_cache is None


def test_desired_layout_cache_misses_when_same_kind_qstyle_object_changes(
    overlay, monkeypatch
):
    overlay.update_bubbles([("Replace QStyle instance", 120, 100, 110, 46)])
    bubble = overlay.bubbles[0]
    first_style = QProxyStyle()
    second_style = QProxyStyle()
    first_style.setObjectName("same-layout-style")
    second_style.setObjectName("same-layout-style")
    assert type(first_style) is type(second_style)

    try:
        monkeypatch.setattr(bubble, "style", lambda: first_style)
        bubble.clear_desired_layout_cache()
        bubble.compute_cached_text_layout(
            bubble.text(), *bubble.source_rect.getRect()
        )
        calls = _count_layout_calls(monkeypatch, [bubble])

        monkeypatch.setattr(bubble, "style", lambda: second_style)
        bubble.compute_cached_text_layout(
            bubble.text(), *bubble.source_rect.getRect()
        )

        assert calls == [1]
    finally:
        monkeypatch.undo()


def test_clearing_overlay_drops_per_bubble_layout_cache(overlay):
    overlay.update_bubbles([("Clear this cached layout", 120, 100, 110, 46)])
    old_bubble = overlay.bubbles[0]
    assert old_bubble._desired_layout_cache is not None

    overlay.clear_all()

    assert old_bubble._desired_layout_cache is None
    assert overlay.bubbles == []
    overlay.update_bubbles([("Clear this cached layout", 120, 100, 110, 46)])
    assert overlay.bubbles[0] is not old_bubble
    assert overlay.bubbles[0]._desired_layout_cache is not None
