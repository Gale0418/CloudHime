import json
import os

import pytest
import settings_store
from settings_store import (
    create_settings_paths,
    load_settings_data,
    normalize_settings_payload,
    save_settings_data,
    should_migrate_to_appdata,
)
from translation_registry import build_translation_registry, TranslationProviderRegistryConfig


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False), ("false", False), ("invalid", True)])
def test_manga_mode_settings_preserve_choice_and_legacy_default(value, expected):
    assert normalize_settings_payload({}, region_opacity=40)["manga_mode_enabled"] is True
    assert normalize_settings_payload({"manga_mode_enabled": value}, region_opacity=40)["manga_mode_enabled"] is expected


def test_manga_mode_choice_survives_settings_reload(tmp_path):
    paths = create_settings_paths(str(tmp_path / "install"), str(tmp_path / "appdata"))
    save_settings_data(paths, normalize_settings_payload({"manga_mode_enabled": False}, region_opacity=40))
    restored, _source = load_settings_data(paths)
    assert normalize_settings_payload(restored, region_opacity=40)["manga_mode_enabled"] is False

def test_normalize_settings_payload_applies_local_multimodal_defaults():
    normalized = normalize_settings_payload({}, region_opacity=40)

    assert normalized["local_multimodal_enabled"] is False
    assert normalized["local_multimodal_base_url"] == "http://127.0.0.1:8080/v1"
    assert normalized["local_multimodal_model"] == ""
    assert normalized["local_multimodal_timeout_seconds"] == 20
    assert normalized["local_multimodal_cpu_only"] is False
    assert "japanese_ocr_rescue_enabled" not in normalized

def test_normalize_settings_payload_preserves_cpu_only_preference():
    normalized = normalize_settings_payload({"local_multimodal_cpu_only": True}, region_opacity=40)

    assert normalized["local_multimodal_cpu_only"] is True


def test_normalize_settings_payload_sanitizes_local_multimodal_timeout():
    invalid = normalize_settings_payload({"local_multimodal_timeout_seconds": "oops"}, region_opacity=40)
    low = normalize_settings_payload({"local_multimodal_timeout_seconds": -5}, region_opacity=40)
    high = normalize_settings_payload({"local_multimodal_timeout_seconds": 999}, region_opacity=40)

    assert invalid["local_multimodal_timeout_seconds"] == 20
    assert low["local_multimodal_timeout_seconds"] == 1
    assert high["local_multimodal_timeout_seconds"] == 300

def test_normalize_settings_payload_discards_retired_japanese_rescue_opt_in():
    normalized = normalize_settings_payload(
        {"japanese_ocr_rescue_enabled": True},
        region_opacity=40,
    )

    assert "japanese_ocr_rescue_enabled" not in normalized

def test_registry_registers_local_multimodal():
    config = TranslationProviderRegistryConfig(
        google_api_key="fake-key",
        local_multimodal_enabled=True,
        local_multimodal_model="gemma-3n-local",
        local_runtime_validated=True,
    )
    registry = build_translation_registry(config)
    assert "local_multimodal" in registry._providers
    assert "gemma" in registry._providers
    assert "google" in registry._providers


def test_registry_rejects_unvalidated_or_external_local_endpoint():
    unvalidated = build_translation_registry(
        TranslationProviderRegistryConfig(
            local_multimodal_enabled=True,
            local_multimodal_model="gemma-3n-local",
            local_multimodal_base_url="http://127.0.0.1:8080/v1",
        )
    )
    external = build_translation_registry(
        TranslationProviderRegistryConfig(
            local_multimodal_enabled=True,
            local_multimodal_model="gemma-3n-local",
            local_multimodal_base_url="http://example.test/v1",
            local_runtime_validated=True,
        )
    )

    assert "local_multimodal" not in unvalidated._providers
    assert "local_multimodal" not in external._providers
def test_save_settings_writes_only_to_appdata(tmp_path):
    install_dir = tmp_path / "readonly-install"
    appdata_dir = tmp_path / "appdata"
    install_dir.mkdir()
    paths = create_settings_paths(str(install_dir), str(appdata_dir))

    save_settings_data(paths, {"language": "en"})

    assert json.loads((appdata_dir / "CloudHime" / "cloudhime_settings.json").read_text(encoding="utf-8")) == {
        "language": "en"
    }
    assert not (install_dir / "cloudhime_settings.json").exists()


def test_load_settings_keeps_legacy_file_as_read_only_migration_source(tmp_path):
    install_dir = tmp_path / "install"
    appdata_dir = tmp_path / "appdata"
    install_dir.mkdir()
    legacy_file = install_dir / "cloudhime_settings.json"
    legacy_file.write_text('{"language": "zh-TW"}', encoding="utf-8")
    paths = create_settings_paths(str(install_dir), str(appdata_dir))

    payload, loaded_from = load_settings_data(paths)

    assert payload == {"language": "zh-TW"}
    assert loaded_from == str(legacy_file)


def test_save_settings_does_not_fallback_to_install_directory(monkeypatch, tmp_path):
    install_dir = tmp_path / "install"
    appdata_dir = tmp_path / "appdata"
    install_dir.mkdir()
    paths = create_settings_paths(str(install_dir), str(appdata_dir))

    monkeypatch.setattr(settings_store.os, "makedirs", lambda *args, **kwargs: (_ for _ in ()).throw(PermissionError("blocked")))

    with pytest.raises(PermissionError, match="blocked"):
        save_settings_data(paths, {"language": "en"})

    assert not (install_dir / "cloudhime_settings.json").exists()

def test_normalize_settings_payload_sanitizes_local_gemma_parameters():
    normalized = normalize_settings_payload(
        {
            "local_gemma_temperature": "oops",
            "local_gemma_repeat_penalty": None,
        },
        region_opacity=40,
    )
    low = normalize_settings_payload(
        {"local_gemma_temperature": -1, "local_gemma_repeat_penalty": 0.5},
        region_opacity=40,
    )
    high = normalize_settings_payload(
        {"local_gemma_temperature": 2, "local_gemma_repeat_penalty": 3},
        region_opacity=40,
    )

    assert normalized["local_gemma_temperature"] == 0.2
    assert normalized["local_gemma_repeat_penalty"] == 1.15
    assert low["local_gemma_temperature"] == 0.0
    assert low["local_gemma_repeat_penalty"] == 1.0
    assert high["local_gemma_temperature"] == 1.0
    assert high["local_gemma_repeat_penalty"] == 2.0


def test_corrupt_appdata_settings_are_rebuilt_as_canonical(tmp_path):
    install_dir = tmp_path / "install"
    appdata_dir = tmp_path / "appdata"
    install_dir.mkdir()
    paths = create_settings_paths(str(install_dir), str(appdata_dir))
    appdata_file = appdata_dir / "CloudHime" / "cloudhime_settings.json"
    appdata_file.parent.mkdir(parents=True)
    appdata_file.write_text("{not-json", encoding="utf-8")

    payload, loaded_from = load_settings_data(paths)

    assert payload == {}
    assert loaded_from is None
    assert should_migrate_to_appdata(paths, loaded_from) is True

    save_settings_data(paths, {"schema_version": settings_store.SETTINGS_SCHEMA_VERSION})
    assert json.loads(appdata_file.read_text(encoding="utf-8")) == {
        "schema_version": settings_store.SETTINGS_SCHEMA_VERSION
    }

def test_load_settings_prefers_appdata_when_legacy_is_newer(tmp_path):
    install_dir = tmp_path / "install"
    appdata_dir = tmp_path / "appdata"
    install_dir.mkdir()
    paths = create_settings_paths(str(install_dir), str(appdata_dir))
    appdata_file = appdata_dir / "CloudHime" / "cloudhime_settings.json"
    appdata_file.parent.mkdir(parents=True)
    appdata_file.write_text('{"source": "appdata"}', encoding="utf-8")
    legacy_file = install_dir / "cloudhime_settings.json"
    legacy_file.write_text('{"source": "legacy"}', encoding="utf-8")
    timestamp = 1_700_000_000
    os.utime(appdata_file, (timestamp, timestamp))
    os.utime(legacy_file, (timestamp + 3600, timestamp + 3600))

    payload, loaded_from = load_settings_data(paths)

    assert payload == {"source": "appdata"}
    assert loaded_from == str(appdata_file)
def test_normalize_settings_payload_sanitizes_active_work_title():
    normalized = normalize_settings_payload({"active_work_title": "  Princess   Synergy  "}, region_opacity=40)
    invalid = normalize_settings_payload({"active_work_title": 123}, region_opacity=40)

    assert normalized["active_work_title"] == "Princess Synergy"
    assert invalid["active_work_title"] == ""

@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        ("true", True),
        ("false", False),
        ("yes", True),
        ("no", False),
        ("on", True),
        ("off", False),
        ("unknown", False),
    ],
)
def test_normalize_settings_payload_coerces_boolean_values(value, expected):
    normalized = normalize_settings_payload(
        {
            "use_gemma_translation": value,
            "auto_threshold_enabled": value,
            "google_ocr_enabled": value,
            "gemma_auto_switch_enabled": value,
            "local_multimodal_enabled": value,
            "local_multimodal_cpu_only": value,
            "japanese_ocr_rescue_enabled": value,
            "region_pass_through": value,
            "is_dark_mode": value,
        },
        region_opacity=40,
    )

    assert normalized["use_gemma_translation"] is expected
    assert normalized["auto_threshold_enabled"] is expected
    assert normalized["google_ocr_enabled"] is expected
    assert normalized["gemma_auto_switch_enabled"] is expected
    assert normalized["local_multimodal_enabled"] is expected
    assert normalized["local_multimodal_cpu_only"] is expected
    assert "japanese_ocr_rescue_enabled" not in normalized
    assert normalized["region_pass_through"] is expected
    assert normalized["is_dark_mode"] is expected

def test_active_work_title_round_trips_through_appdata_settings(tmp_path):
    install_dir = tmp_path / "install"
    appdata_dir = tmp_path / "appdata"
    install_dir.mkdir()
    paths = create_settings_paths(str(install_dir), str(appdata_dir))

    payload = normalize_settings_payload(
        {"active_work_title": "  Princess   Synergy  "},
        region_opacity=40,
    )
    save_settings_data(paths, payload)
    loaded, loaded_from = load_settings_data(paths)

    assert loaded_from == paths.appdata_file
    assert loaded["active_work_title"] == "Princess Synergy"


@pytest.mark.parametrize(
    ("gemma_model", "expected"),
    [
        ("translategemma-4b-it-local", "gemma-3-4b-it-local"),
        ("gemma-4-26b-it", "gemma-4-26b-a4b-it"),
        ("gemma-3-1b-it", "gemma-4-31b-it"),
        ("gemma-3-27b-it", "gemma-4-31b-it"),
        ("unknown-model", "unknown-model"),
    ],
)
def test_normalize_settings_payload_migrates_only_explicit_gemma_model_aliases(gemma_model, expected):
    normalized = normalize_settings_payload({"gemma_model": gemma_model}, region_opacity=40)

    assert normalized["gemma_model"] == expected


@pytest.mark.parametrize("gemma_model", [[], {}])
def test_normalize_settings_payload_rejects_unhashable_gemma_model_values(gemma_model):
    normalized = normalize_settings_payload(
        {"gemma_model": gemma_model},
        region_opacity=40,
    )

    assert normalized["gemma_model"] == ""

def test_normalize_settings_payload_migrates_only_local_translategemma_alias():
    migrated = normalize_settings_payload(
        {"local_multimodal_model": "translategemma-4b-it-local"},
        region_opacity=40,
    )
    unknown = normalize_settings_payload(
        {"local_multimodal_model": "custom-local-model"},
        region_opacity=40,
    )

    assert migrated["local_multimodal_model"] == "gemma-3-4b-it-local"
    assert unknown["local_multimodal_model"] == "custom-local-model"


def test_model_availability_snapshot_path_uses_appdata_companion():
    paths = create_settings_paths("D:\\CloudHime-install", appdata_root="D:\\CloudHime-appdata")

    assert settings_store.model_availability_snapshot_path(paths) == os.path.join(
        "D:\\CloudHime-appdata",
        settings_store.SETTINGS_APP_DIR,
        settings_store.MODEL_AVAILABILITY_SNAPSHOT_FILENAME,
    )


def test_normalize_settings_payload_migrates_v5_online_provider_metadata_idempotently():
    source = {
        "schema_version": 5,
        "online_gemma_enabled": "yes",
        "google_api_key_slots": [
            {"slot": "primary", "enabled": 1, "label": "  Work  ", "scope": " project-a "},
            {"slot": "secondary", "enabled": "no", "label": "Backup", "scope": "project-a"},
        ],
        "openai_enabled": "true",
        "openai_model": "gpt-4o",
        "openai_reasoning_effort": "high",
        "openai_timeout_seconds": 999,
        "provider_chain": [" GEMMA ", "openai", "gemma", "unknown"],
    }

    migrated = normalize_settings_payload(source, region_opacity=40)
    again = normalize_settings_payload(migrated, region_opacity=40)

    assert migrated == again
    assert migrated["schema_version"] == 7
    assert migrated["online_gemma_enabled"] is True
    assert "google_api_key_slots" not in migrated
    assert migrated["openai_enabled"] is True
    assert migrated["openai_model"] == "gpt-6-luna"
    assert migrated["openai_reasoning_effort"] == "none"
    assert migrated["openai_timeout_seconds"] == 300
    assert migrated["provider_chain"] == ["gemma", "openai"]


def test_normalize_settings_payload_rejects_unsupported_luna_reasoning_effort():
    normalized = normalize_settings_payload(
        {"openai_reasoning_effort": "ultra"},
        region_opacity=40,
    )

    assert normalized["openai_reasoning_effort"] == "none"


def test_settings_normalization_and_save_scrub_known_secret_fields(tmp_path):
    payload = {
        "google_api_key": "primary-secret",
        "google_api_key_2": "secondary-secret",
        "openai_api_key": "openai-secret",
        "nested": [{"google_api_key": "nested-secret"}],
        "custom_api_key": "unknown-fields-remain-compatible",
    }

    normalized = normalize_settings_payload(payload, region_opacity=40)
    assert "google_api_key" not in normalized
    assert "google_api_key_2" not in normalized
    assert "openai_api_key" not in normalized
    assert normalized["nested"] == [{}]
    assert normalized["custom_api_key"] == "unknown-fields-remain-compatible"

    paths = create_settings_paths(str(tmp_path / "install"), str(tmp_path / "appdata"))
    save_settings_data(paths, payload)
    saved = json.loads((tmp_path / "appdata" / "CloudHime" / settings_store.SETTINGS_FILENAME).read_text(encoding="utf-8"))
    assert "google_api_key" not in saved
    assert "google_api_key_2" not in saved
    assert "openai_api_key" not in saved
    assert saved["custom_api_key"] == "unknown-fields-remain-compatible"


def test_japanese_ui_language_is_persisted_as_canonical_locale():
    normalized = normalize_settings_payload({"ui_language": "ja-JP"}, region_opacity=40)

    assert normalized["ui_language"] == "ja"


def test_windows_ocr_language_roundtrip_and_legacy_default(tmp_path):
    assert normalize_settings_payload({}, region_opacity=40)["windows_ocr_language"] == "ja-JP"
    assert normalize_settings_payload(
        {"windows_ocr_language": "zh-Hant-TW"}, region_opacity=40
    )["windows_ocr_language"] == "zh-Hant-TW"
    for invalid in ("zh-TW", "en-US", None, 42, ["ja-JP"], {"locale": "ja-JP"}):
        assert normalize_settings_payload(
            {"windows_ocr_language": invalid}, region_opacity=40
        )["windows_ocr_language"] == "ja-JP"

    paths = create_settings_paths(str(tmp_path / "install"), str(tmp_path / "appdata"))
    normalized = normalize_settings_payload(
        {"windows_ocr_language": "zh-Hant-TW"}, region_opacity=40
    )
    save_settings_data(paths, normalized)
    loaded, _source = load_settings_data(paths)
    assert normalize_settings_payload(loaded, region_opacity=40)[
        "windows_ocr_language"
    ] == "zh-Hant-TW"
