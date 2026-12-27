import pytest

import localization
from settings_store import (
    create_settings_paths,
    load_settings_data,
    normalize_settings_payload,
    save_settings_data,
)


@pytest.mark.parametrize("direction", ["horizontal", "auto", "vertical"])
def test_manga_text_direction_normalizes_and_round_trips(tmp_path, direction):
    paths = create_settings_paths(str(tmp_path / "install"), str(tmp_path / "appdata"))

    normalized = normalize_settings_payload(
        {"manga_text_direction": direction}, region_opacity=40
    )
    assert normalized["manga_text_direction"] == direction

    save_settings_data(paths, normalized)
    restored, _source = load_settings_data(paths)
    assert normalize_settings_payload(restored, region_opacity=40)[
        "manga_text_direction"
    ] == direction


def test_manga_text_direction_legacy_and_invalid_values_default_horizontal():
    assert normalize_settings_payload({}, region_opacity=40)[
        "manga_text_direction"
    ] == "horizontal"
    for invalid in ("Vertical", "rtl", None, 1, [], {}):
        assert normalize_settings_payload(
            {"manga_text_direction": invalid}, region_opacity=40
        )["manga_text_direction"] == "horizontal"


@pytest.mark.parametrize("language", ["zh-TW", "en", "ja"])
def test_manga_text_direction_localization_is_available(language):
    assert localization.tr("settings_manga_text_direction", language)
    assert localization.tr("settings_manga_text_direction.horizontal", language)
    assert localization.tr("settings_manga_text_direction.auto", language)
    assert localization.tr("settings_manga_text_direction.vertical", language)
    hint = localization.tr("settings_manga_text_direction_hint", language).casefold()
    assert hint
    assert "english" in hint or "英文" in hint or "英語" in hint
