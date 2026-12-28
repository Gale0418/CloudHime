import json
import time
from threading import Event, Thread
from urllib import error
from unittest.mock import Mock

import pytest
from deep_translator.exceptions import TooManyRequests

from dev_local_gemma_provider import LocalGemmaProvider

from translation_providers import GoogleTranslationProvider
from translation_providers import (
    GemmaTranslationProvider,
    GemmaRateLimitError,
    LocalMultimodalProvider,
    LocalRequestCancelled,
    SUPPORTED_GEMMA_MODEL_NAMES,
    classify_region_vision_failure,
)
from translation_helpers import build_gemma_prompt
from translation_contracts import TranslationResult
from provider_runtime import RuntimeCredentialPool
import google_translation_transport as google_transport


def test_google_provider_does_not_expose_stream_translation():
    provider = GoogleTranslationProvider()

    assert not hasattr(provider, "translate_stream")


def test_provider_target_defaults_use_configured_language(monkeypatch):
    google_targets = []
    google = GoogleTranslationProvider(target_lang="en")
    google._get_translator = lambda source, target: google_targets.append(target) or FakeTranslator("ok")
    google.translate("你好")
    google.translate_batch(["你好"])
    assert google_targets == ["en"]

    gemma_prompts = []
    gemma = GemmaTranslationProvider(
        google_api_key="test-key", target_lang="en", gemma_model="gemma-4-31b-it",
    )
    gemma._request = lambda _model, prompt, **_kwargs: (
        gemma_prompts.append(prompt)
        or {"candidates": [{"content": {"parts": [{"text": "Hello"}]}}]}
    )
    gemma.translate("你好")
    assert "into natural English" in gemma_prompts[0]

    local_prompts = []
    local = LocalMultimodalProvider(
        base_url="http://127.0.0.1:8080/v1", model_name="local-test",
        enabled=True, target_lang="en",
    )
    local._request_chat_completion = lambda payload: (
        local_prompts.append(payload["messages"][0]["content"][0]["text"]) or "Hello"
    )
    local.translate_multimodal(["你好"], [{"inline_data": {"data": "AA=="}}])
    assert "English" in local_prompts[0]

    explicit = []
    google._get_translator = lambda source, target: explicit.append(target) or FakeTranslator("ok")
    google.translate("你好", target_lang="ja")
    assert explicit == ["ja"]


class FakeTranslator:
    def __init__(self, response=None):
        self.calls = []
        self.response = response

    def translate(self, text):
        self.calls.append(text)
        return self.response if self.response is not None else text


def test_google_provider_injects_transport_checker_and_cancellation_skips_cache(monkeypatch):
    entered_request = Event()
    release_request = Event()
    cancelled = Event()
    provider_done = Event()
    provider_errors = []
    calls = []

    class BlockingResponse:
        status_code = 200
        headers = {}
        encoding = "utf-8"

        def __enter__(self):
            entered_request.set()
            assert release_request.wait(timeout=2)
            return self

        def __exit__(self, *_exc):
            return None

        def iter_content(self, chunk_size):
            assert chunk_size == google_transport.READ_CHUNK_BYTES
            yield json.dumps([[['holder translated', 'src']]]).encode()

    response = BlockingResponse()
    monkeypatch.setattr(
        google_transport.requests,
        "get",
        lambda *_args, **_kwargs: calls.append(True) or response,
    )
    translator = google_transport.GoogleTranslator(source="en", target="zh-TW")
    provider = GoogleTranslationProvider(cancelled=cancelled.is_set)
    provider._get_translator = lambda *_args: translator
    first = Thread(target=lambda: translator.translate("holder"))

    def translate_batch():
        try:
            provider.translate_batch(["hello"], source_lang="en")
        except Exception as exc:
            provider_errors.append(exc)
        finally:
            provider_done.set()

    waiting = Thread(target=translate_batch)
    first.start()
    assert entered_request.wait(timeout=2)
    waiting.start()
    with google_transport._request_gate:
        assert google_transport._request_gate.wait_for(
            lambda: len(google_transport._request_waiters) == 1, timeout=2
        )
    cancelled.set()
    assert provider_done.wait(timeout=2)
    with google_transport._request_gate:
        assert not google_transport._request_waiters
    release_request.set()
    first.join(timeout=2)
    waiting.join(timeout=2)

    from translation_orchestrator import TranslationCancelled

    assert not first.is_alive()
    assert not waiting.is_alive()
    assert len(calls) == 1
    assert len(provider_errors) == 1
    assert isinstance(provider_errors[0], TranslationCancelled)
    assert provider._translation_cache == {}


@pytest.mark.parametrize("target", ["en", "ja"])
def test_google_provider_keeps_han_only_source_automatic_for_chinese_or_japanese(target):
    provider = GoogleTranslationProvider(target_lang=target)
    routes = []
    provider._get_translator = lambda source, dest: routes.append((source, dest)) or FakeTranslator("translated")

    provider.translate("我們出發吧")
    assert routes == [("auto", target)]


def test_google_provider_recognizes_japanese_kana_and_preserves_explicit_source():
    provider = GoogleTranslationProvider(target_lang="en")
    routes = []
    provider._get_translator = lambda source, dest: routes.append((source, dest)) or FakeTranslator("translated")

    provider.translate("気を付けて")
    provider.translate("戦闘開始", source_lang="ja")
    assert routes == [("ja", "en"), ("ja", "en")]


def test_google_provider_applies_dictionary_before_single_translation():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    result = provider.translate("Shares of Leader Harmonious Drive Systems jumped.")

    assert "綠的諧波" in translator.calls[0]
    assert "Leader Harmonious" not in translator.calls[0]
    assert "綠的諧波" in result.text


def test_google_provider_applies_dictionary_before_batch_translation():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator("雙點博物館\n葡萄酒俱樂部")
    provider._get_translator = lambda source_lang, target_lang: translator

    results = provider.translate_batch(["TWO POINT MUSEUM", "Wine Club"])

    assert "雙點博物館" in translator.calls[0]
    assert "TWO POINT MUSEUM" not in translator.calls[0]
    assert [result.text for result in results] == ["雙點博物館", "葡萄酒俱樂部"]


def test_google_provider_chunks_long_single_text_without_dropping_characters():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator
    source = ("Sentence with words. " * 300)[:6200]

    result = provider.translate(source, source_lang="en")

    assert all(0 < len(chunk) <= 4999 for chunk in translator.calls)
    assert result.text == source


def test_google_provider_packs_batch_by_dictionary_expanded_length_and_caches_hits():
    provider = GoogleTranslationProvider()
    provider._dictionary = {"term": "T" * 3000}
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator
    source = ["term1", "term2", "term3"]

    first = provider.translate_batch(source, source_lang="en")
    call_count = len(translator.calls)
    second = provider.translate_batch(source, source_lang="en")

    assert len(translator.calls) == 3
    assert all(len(call) <= 4999 for call in translator.calls)
    assert [result.text for result in first] == ["T" * 3000 + str(i) for i in range(1, 4)]
    assert [result.text for result in second] == [result.text for result in first]
    assert all(result.from_cache for result in second)
    assert len(translator.calls) == call_count


def test_google_batch_reuses_individual_translation_cache_entries():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    individual = provider.translate("hello", source_lang="en")
    results = provider.translate_batch(["hello", "world"], source_lang="en")

    assert individual.text == "hello"
    assert [result.text for result in results] == ["hello", "world"]
    assert [result.from_cache for result in results] == [True, False]
    assert translator.calls == ["hello", "world"]


def test_google_batch_reuses_partial_cache_and_preserves_original_order():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    first = provider.translate_batch(["first", "second"], source_lang="en")
    call_count = len(translator.calls)
    results = provider.translate_batch(
        ["second", "new", "first", "second"],
        source_lang="en",
    )

    assert [result.text for result in results] == ["second", "new", "first", "second"]
    assert [result.from_cache for result in results] == [True, False, True, True]
    assert len(translator.calls) == call_count + 1
    assert translator.calls[-1] == "new"
    assert all(result.text for result in first)


def test_google_batch_deduplicates_repeated_uncached_items():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    results = provider.translate_batch(
        ["repeat", "other", "repeat", "repeat"],
        source_lang="en",
    )

    assert [result.text for result in results] == ["repeat", "other", "repeat", "repeat"]
    assert translator.calls == ["repeat\nother"]
    assert not any(result.from_cache for result in results)


def test_google_provider_rejects_extreme_input_before_translation():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    with pytest.raises(ValueError, match="google_input_too_large"):
        provider.translate("x" * 100001, source_lang="en")
    assert translator.calls == []

    with pytest.raises(ValueError, match="google_input_too_large"):
        provider.translate_batch(["x" * 50001, "y" * 50000], source_lang="en")
    assert translator.calls == []


def test_google_provider_preflights_long_single_request_budget():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator
    source = ("a" * 2598 + ". ") * 38 + "a" * 1200

    with pytest.raises(ValueError, match="google_request_limit_exceeded"):
        provider.translate(source, source_lang="en")
    assert translator.calls == []


def test_google_provider_does_not_cache_batch_after_later_chunk_failure():
    provider = GoogleTranslationProvider()
    provider._dictionary = {"term": "T" * 3000}

    class FailsOnSecondCall(FakeTranslator):
        def translate(self, text):
            self.calls.append(text)
            if len(self.calls) == 2:
                raise RuntimeError("temporary failure")
            return text

    translator = FailsOnSecondCall()
    provider._get_translator = lambda source_lang, target_lang: translator

    with pytest.raises(RuntimeError, match="temporary failure"):
        provider.translate_batch(["term1", "term2"], source_lang="en")
    assert len(translator.calls) == 2
    assert provider._translation_cache == {}


def test_google_provider_cancellation_stops_before_second_long_text_chunk():
    cancelled = {"value": False}

    class CancelsAfterFirstCall(FakeTranslator):
        def translate(self, text):
            self.calls.append(text)
            cancelled["value"] = True
            return text

    provider = GoogleTranslationProvider(cancelled=lambda: cancelled["value"])
    translator = CancelsAfterFirstCall()
    provider._get_translator = lambda source_lang, target_lang: translator

    from translation_orchestrator import TranslationCancelled

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        provider.translate("word " * 3000, source_lang="en")
    assert len(translator.calls) == 1
    assert provider._translation_cache == {}


def test_google_provider_cancellation_prevents_single_cache_hit_return():
    cancelled = {"value": False}
    provider = GoogleTranslationProvider(cancelled=lambda: cancelled["value"])
    provider._remember(("en", "hello", "zh-TW"), "cached translation")
    cache_before = dict(provider._translation_cache)
    get_cached = provider._get_cached

    def cancel_after_cache_lookup(cache_key):
        cached = get_cached(cache_key)
        cancelled["value"] = True
        return cached

    provider._get_cached = cancel_after_cache_lookup
    provider._get_translator = lambda *_args: pytest.fail("cancelled cache hit must not dispatch")

    from translation_orchestrator import TranslationCancelled

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        provider.translate("hello", source_lang="en")
    assert provider._translation_cache == cache_before


@pytest.mark.parametrize("operation", ["single", "batch"])
def test_google_provider_cancellation_before_cache_processing_avoids_requests(operation):
    provider = GoogleTranslationProvider(cancelled=lambda: True)
    provider._get_translator = lambda *_args: pytest.fail("cancelled input must not dispatch")

    from translation_orchestrator import TranslationCancelled

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        if operation == "single":
            provider.translate("hello", source_lang="en")
        else:
            provider.translate_batch(["hello"], source_lang="en")
    assert provider._translation_cache == {}


@pytest.mark.parametrize("cache_kind", ["batch", "partial"])
def test_google_provider_cancellation_prevents_batch_cache_hit_return(cache_kind):
    cancelled = {"value": False}
    provider = GoogleTranslationProvider(cancelled=lambda: cancelled["value"])
    if cache_kind == "batch":
        provider._remember(
            ("google-batch", "en", ("hello",), "zh-TW"),
            ["cached translation"],
        )
        texts = ["hello"]
    else:
        provider._remember(("en", "hello", "zh-TW"), "cached translation")
        texts = ["hello", "world"]
    cache_before = dict(provider._translation_cache)
    get_cached = provider._get_cached

    def cancel_after_cache_lookup(cache_key):
        cached = get_cached(cache_key)
        cancelled["value"] = True
        return cached

    provider._get_cached = cancel_after_cache_lookup
    provider._get_translator = lambda *_args: pytest.fail("cancelled cache hit must not dispatch")

    from translation_orchestrator import TranslationCancelled

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        provider.translate_batch(texts, source_lang="en")
    assert provider._translation_cache == cache_before


def test_google_provider_cancellation_before_cache_commit_does_not_write_single_result(
    monkeypatch,
):
    cancelled = {"value": False}
    provider = GoogleTranslationProvider(cancelled=lambda: cancelled["value"])
    monkeypatch.setattr(
        "translation_providers._translate_google_bounded",
        lambda *_args, **_kwargs: cancelled.__setitem__("value", True) or "translated",
    )

    from translation_orchestrator import TranslationCancelled

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        provider.translate("hello", source_lang="en")
    assert provider._translation_cache == {}


def test_google_provider_batch_cancellation_before_cache_commit_writes_nothing():
    cancelled = {"value": False}

    class CancelsAfterRequest(FakeTranslator):
        def translate(self, text):
            self.calls.append(text)
            cancelled["value"] = True
            return "translated first\ntranslated second"

    provider = GoogleTranslationProvider(cancelled=lambda: cancelled["value"])
    translator = CancelsAfterRequest()
    provider._get_translator = lambda source, target: translator

    from translation_orchestrator import TranslationCancelled

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        provider.translate_batch(["first", "second"], source_lang="en")
    assert translator.calls == ["first\nsecond"]
    assert provider._translation_cache == {}


def test_google_provider_preserves_empty_input_shortcuts_when_cancelled():
    provider = GoogleTranslationProvider(cancelled=lambda: True)

    assert provider.translate("   ").text == ""
    assert provider.translate_batch([]) == []
    assert provider.translate_batch([""]) == []


def test_google_provider_ignores_early_punctuation_when_splitting():
    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    provider.translate(".x" + "a" * 6000, source_lang="en")

    assert len(translator.calls[0]) == 4999


def test_google_provider_propagates_rate_limit_from_batch_transport():
    class RateLimitedTranslator(FakeTranslator):
        def translate(self, text):
            self.calls.append(text)
            raise TooManyRequests()

    provider = GoogleTranslationProvider()
    translator = RateLimitedTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator

    with pytest.raises(TooManyRequests):
        provider.translate_batch(["hello", "world"], source_lang="en")
    assert len(translator.calls) == 1
    assert provider._translation_cache == {}


def test_google_provider_preflights_request_budget_and_exempts_cache_hits(monkeypatch):
    monkeypatch.setattr(
        "translation_providers.detect_source_language",
        lambda text: "ja" if text.startswith("ja:") else "en",
    )
    texts = [f"{'ja' if index % 2 == 0 else 'en'}:{index}" for index in range(33)]

    provider = GoogleTranslationProvider()
    translator = FakeTranslator()
    provider._get_translator = lambda source_lang, target_lang: translator
    provider._remember(
        ("google-batch", "ja", (texts[0],), "zh-TW"),
        ["cached"],
    )
    results = provider.translate_batch(texts)
    assert len(results) == len(texts)
    assert results[0].from_cache is True
    assert all(not result.from_cache for result in results[1:])
    assert len(translator.calls) == 32

    limited_provider = GoogleTranslationProvider()
    limited_translator = FakeTranslator()
    limited_provider._get_translator = lambda source_lang, target_lang: limited_translator
    with pytest.raises(ValueError, match="google_request_limit_exceeded"):
        limited_provider.translate_batch(texts)
    assert limited_translator.calls == []


def test_gemma_provider_prompt_includes_dictionary_hint():
    provider = GemmaTranslationProvider(google_api_key="test-key", gemma_model="gemma-4-31b-it")

    prompt = provider._build_prompt("Leader Harmonious Drive Systems")

    assert "'Leader Harmonious' -> '綠的諧波'" in prompt


def test_gemma_prompt_accepts_model_name_argument():
    prompt = build_gemma_prompt("hello", "zh-TW", "gemma-4-31b-it")

    assert "hello" in prompt


def test_local_gemma_provider_exposes_explicit_load_model():
    provider = LocalGemmaProvider(model_path="fake.gguf", enabled=False)
    provider.enabled = True
    provider._load_model = lambda: setattr(provider, "_llm", object())

    assert provider.load_model() is True
    assert provider.available() is True
class RecordingGoogleTranslator(FakeTranslator):
    def __init__(self, source, target):
        super().__init__()
        self.source = source
        self.target = target


def test_google_translator_cache_is_scoped_by_source_and_target(monkeypatch):
    created = []

    def factory(source, target):
        translator = RecordingGoogleTranslator(source, target)
        created.append(translator)
        return translator

    monkeypatch.setattr("translation_providers.GoogleTranslator", factory)
    provider = GoogleTranslationProvider(target_lang="zh-TW")

    first = provider._get_translator("en", "en")
    same = provider._get_translator("en", "en")
    other_target = provider._get_translator("en", "zh-TW")

    assert first is same
    assert first.target == "en"
    assert other_target.target == "zh-TW"
    assert len(created) == 2


def test_local_gemma_prompt_and_context_use_resolved_target():
    class FakeLocalLlm:
        def __init__(self):
            self.prompts = []
            self.responses = iter(["英文結果", "中文結果", "另一個英文結果"])

        def create_completion(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return {"choices": [{"text": next(self.responses)}]}

    provider = LocalGemmaProvider(enabled=False)
    provider.enabled = True
    provider._llm = FakeLocalLlm()

    provider.translate("first source", target_lang="en")
    provider.translate("second source", target_lang="zh-TW")
    provider.translate("third source", target_lang="en")

    assert "natural English" in provider._llm.prompts[0]
    assert "natural Traditional Chinese" in provider._llm.prompts[1]
    assert "first source" not in provider._llm.prompts[1]
    assert "first source" in provider._llm.prompts[2]


def test_local_gemma_update_config_loads_on_disabled_to_enabled():
    provider = LocalGemmaProvider(enabled=False)
    load_calls = []
    provider._load_model = lambda: load_calls.append(True)

    provider.update_config(enabled=True)

    assert load_calls == [True]


def test_local_gemma_cache_isolated_when_generation_params_change():
    class FakeLocalLlm:
        def __init__(self):
            self.prompts = []
            self.responses = iter(("first", "second"))

        def create_completion(self, prompt, **kwargs):
            self.prompts.append(prompt)
            return {"choices": [{"text": next(self.responses)}]}

    provider = LocalGemmaProvider(
        enabled=False,
        temperature=0.2,
        repeat_penalty=1.15,
    )
    provider.enabled = True
    provider._llm = FakeLocalLlm()

    first = provider.translate("hello")
    provider.update_config(temperature=0.35)
    second = provider.translate("hello")

    assert first.from_cache is False
    assert second.from_cache is False
    assert second.text == "second"
    assert len(provider._llm.prompts) == 2
    assert "first" not in provider._llm.prompts[1]

def test_local_multimodal_translate_checks_availability_before_empty_input():
    provider = LocalMultimodalProvider(enabled=False)
    provider._request_chat_completion = lambda payload: pytest.fail("request should not run")

    with pytest.raises(ValueError, match="local_multimodal_unavailable"):
        provider.translate("")


@pytest.mark.parametrize("operation", [
    "translate_multimodal",
    "interpret_regions",
    "transcribe_screenshot",
    "translate_screenshot",
])
def test_local_multimodal_image_apis_check_availability(operation):
    provider = LocalMultimodalProvider(enabled=False)
    provider._request_chat_completion = lambda *args, **kwargs: pytest.fail(
        "request should not run"
    )
    image_parts = [{"inline_data": {"data": "image"}}]

    calls = {
        "translate_multimodal": lambda: provider.translate_multimodal(
            ["source"], image_parts
        ),
        "interpret_regions": lambda: provider.interpret_regions(
            image_parts,
            [{"id": "region-1", "x": 0, "y": 0, "w": 10, "h": 10, "text": "source"}],
            image_width=100,
            image_height=100,
        ),
        "transcribe_screenshot": lambda: provider.transcribe_screenshot(image_parts),
        "translate_screenshot": lambda: provider.translate_screenshot(image_parts),
    }

    with pytest.raises(ValueError, match="local_multimodal_unavailable"):
        calls[operation]()

@pytest.mark.parametrize("operation", [
    "translate_multimodal",
    "transcribe_screenshot",
    "translate_screenshot",
])
def test_local_multimodal_image_apis_reject_missing_image_context(operation):
    provider = LocalMultimodalProvider(
        base_url="http://127.0.0.1:8080/v1",
        model_name="gemma-local",
        enabled=True,
    )
    provider._request_chat_completion = lambda *args, **kwargs: pytest.fail(
        "request should not run"
    )

    calls = {
        "translate_multimodal": lambda: provider.translate_multimodal(
            ["source"], []
        ),
        "transcribe_screenshot": lambda: provider.transcribe_screenshot([]),
        "translate_screenshot": lambda: provider.translate_screenshot([]),
    }

    with pytest.raises(ValueError, match="missing_image_context"):
        calls[operation]()

def test_local_multimodal_translate_uses_target_for_prompt_and_cache():
    provider = LocalMultimodalProvider(
        base_url="http://127.0.0.1:8080/v1",
        model_name="gemma-local",
        enabled=True,
    )
    payloads = []

    def fake_request(payload):
        payloads.append(payload)
        return "Translation result"

    provider._request_chat_completion = fake_request

    first = provider.translate("hello", target_lang="en")
    second = provider.translate("hello", target_lang="en")

    assert "natural English" in payloads[0]["messages"][0]["content"][0]["text"]
    assert first.from_cache is False
    assert second.from_cache is True
    assert len(payloads) == 1

def test_local_multimodal_cache_is_isolated_by_runtime_endpoint():
    provider = LocalMultimodalProvider(
        base_url="http://127.0.0.1:8080/v1",
        model_name="gemma-local",
        enabled=True,
    )
    responses = iter(("first endpoint", "second endpoint"))
    provider._request_chat_completion = lambda payload: next(responses)

    first = provider.translate("hello", target_lang="en")
    provider.update_runtime("http://127.0.0.1:9090/v1", "gemma-local", True)
    second = provider.translate("hello", target_lang="en")

    assert first.text == "first endpoint"
    assert second.text == "second endpoint"
    assert second.from_cache is False

def test_local_gemma_fallback_reports_google_and_preserves_attribution_on_cache_hit(monkeypatch):
    class EchoLlm:
        def create_completion(self, prompt, **kwargs):
            return {"choices": [{"text": "same source"}]}

    monkeypatch.setattr(
        "dev_local_gemma_provider.GoogleTranslator",
        lambda source, target: FakeTranslator("翻譯結果"),
    )
    provider = LocalGemmaProvider(enabled=False)
    provider.enabled = True
    provider._llm = EchoLlm()

    first = provider.translate("same source")
    second = provider.translate("same source")

    assert first.provider == "google"
    assert first.requested_provider == "local_gemma"
    assert first.fallback_reason == "bad_translation"
    assert second.provider == "google"
    assert second.requested_provider == "local_gemma"
    assert second.fallback_reason == "bad_translation"
    assert second.from_cache is True


def test_local_gemma_close_is_idempotent_and_releases_reference_on_close_failure():
    class ClosableLlm:
        def __init__(self, raises=False):
            self.calls = 0
            self.raises = raises

        def close(self):
            self.calls += 1
            if self.raises:
                raise RuntimeError("close failed")

    provider = LocalGemmaProvider(enabled=False)
    provider.enabled = True
    provider._llm = ClosableLlm(raises=True)
    provider._translation_cache["key"] = "value"
    provider._context_buffer.append(("source", "translation", "zh-TW"))

    provider.close()
    provider.close()

    assert provider.enabled is False
    assert provider._llm is None
    assert not provider._translation_cache
    assert not provider._context_buffer
    assert provider.last_load_error == "model_close_failed: RuntimeError"

def test_local_gemma_update_config_disable_releases_model():
    class ClosableLlm:
        def __init__(self):
            self.calls = 0

        def close(self):
            self.calls += 1

    provider = LocalGemmaProvider(enabled=False)
    provider.enabled = True
    llm = ClosableLlm()
    provider._llm = llm
    provider._translation_cache["key"] = "value"
    provider._context_buffer.append(("source", "translation", "zh-TW"))

    provider.update_config(enabled=False)

    assert provider.enabled is False
    assert provider._llm is None
    assert llm.calls == 1
    assert not provider._translation_cache
    assert not provider._context_buffer

def test_screenshot_debug_log_reports_lengths_without_model_or_ocr_text():
    secret = "OCR_SECRET prompt=PRIVATE api-key=SECRET"
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-31b-it",
    )
    provider._resolve_model = lambda: "gemma-4-31b-it"
    provider._can_call = lambda _model: True
    provider._request = lambda *_args, **_kwargs: {
        "candidates": [{"content": {"parts": [{"text": secret}]}}]
    }
    logs = []

    with pytest.raises(ValueError, match="empty_gemma_screenshot_response"):
        provider.translate_screenshot(
            [{"inline_data": {"data": "ignored"}}],
            debug_log=logs.append,
        )

    rendered = "\n".join(logs)
    assert "raw_len=" in rendered
    assert "last_raw_len=" in rendered
    assert secret not in rendered
    assert "OCR_SECRET" not in rendered


def _empty_gemma_screenshot_provider(monkeypatch):
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-31b-it",
    )
    provider._resolve_model = lambda: "gemma-4-31b-it"
    provider._can_call = lambda _model: True
    provider._request = lambda *_args, **_kwargs: {
        "candidates": [{"content": {"parts": [{"text": ""}]}}]
    }
    provider.translate = lambda *_args, **_kwargs: TranslationResult(
        text="", provider="gemma", model="gemma-4-31b-it"
    )
    monkeypatch.setattr(
        "translation_providers.GoogleTranslator",
        lambda **_kwargs: (_ for _ in ()).throw(
            AssertionError("screenshot provider must not create an ungated Google translator")
        ),
    )
    return provider


def test_gemma_screenshot_google_fallback_uses_injected_callback_and_records_provenance(monkeypatch):
    provider = _empty_gemma_screenshot_provider(monkeypatch)
    google_calls = []

    result = provider.translate_screenshot(
        [{"inline_data": {"data": "offline"}}],
        target_lang="zh-TW",
        source_text_hint="Good morning",
        google_fallback_allowed=True,
        google_fallback=lambda text: google_calls.append(text) or "早安",
    )

    assert google_calls == ["Good morning"]
    assert result.text == "早安"
    assert result.provider == "google"
    assert result.requested_provider == "gemma"
    assert result.fallback_reason == "screenshot_fallback"


def test_gemma_screenshot_without_ocr_hint_never_uses_google_fallback(monkeypatch):
    provider = _empty_gemma_screenshot_provider(monkeypatch)
    google_calls = []

    with pytest.raises(ValueError, match="empty_gemma_screenshot_response"):
        provider.translate_screenshot(
            [{"inline_data": {"data": "offline"}}],
            target_lang="zh-TW",
            google_fallback_allowed=True,
            google_fallback=lambda text: google_calls.append(text) or "早安",
        )

    assert google_calls == []


def test_gemma_screenshot_empty_response_does_not_call_disallowed_google_callback(monkeypatch):
    provider = _empty_gemma_screenshot_provider(monkeypatch)
    google_fallback = Mock(return_value="早安")

    with pytest.raises(ValueError, match="empty_gemma_screenshot_response"):
        provider.translate_screenshot(
            [{"inline_data": {"data": "offline"}}],
            target_lang="zh-TW",
            source_text_hint="Good morning",
            google_fallback_allowed=False,
            google_fallback=google_fallback,
        )

    google_fallback.assert_not_called()


@pytest.mark.parametrize(
    ("allowed", "expected_provider", "expected_text"),
    [
        (False, "gemma", "Gemma 翻譯"),
        (True, "google", "早安"),
    ],
)
def test_gemma_screenshot_valid_output_honors_google_callback_permission(
    monkeypatch, allowed, expected_provider, expected_text
):
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-31b-it",
    )
    provider._resolve_model = lambda: "gemma-4-31b-it"
    provider._can_call = lambda _model: True
    provider._request = lambda *_args, **_kwargs: {
        "candidates": [{"content": {"parts": [{"text": "今天過得很好"}]}}]
    }
    provider._should_fallback_to_text_translation = lambda *_args: True
    provider.translate = lambda *_args, **_kwargs: TranslationResult(
        text="Gemma 翻譯", provider="gemma", model="gemma-4-31b-it"
    )
    google_fallback = Mock(return_value="早安")

    result = provider.translate_screenshot(
        [{"inline_data": {"data": "offline"}}],
        target_lang="zh-TW",
        source_text_hint="Good morning",
        google_fallback_allowed=allowed,
        google_fallback=google_fallback,
    )

    assert result.provider == expected_provider
    assert result.text == expected_text
    if allowed:
        google_fallback.assert_called_once_with("Good morning")
    else:
        google_fallback.assert_not_called()


def test_gemma_screenshot_cache_does_not_cross_google_route_toggle(monkeypatch):
    provider = _empty_gemma_screenshot_provider(monkeypatch)
    empty_payload = {"candidates": [{"content": {"parts": [{"text": ""}]}}]}
    gemma_payload = {
        "candidates": [{"content": {"parts": [{"text": "今天過得很好"}]}}]
    }
    requests = iter((empty_payload, empty_payload, empty_payload, gemma_payload))
    provider._request = lambda *_args, **_kwargs: next(requests)
    google_calls = []

    allowed_result = provider.translate_screenshot(
        [{"inline_data": {"data": "same-image"}}],
        target_lang="zh-TW",
        source_text_hint="Good morning",
        google_fallback_allowed=True,
        google_fallback=lambda text: google_calls.append(text) or "早安",
    )
    denied_callback_calls = []
    denied_result = provider.translate_screenshot(
        [{"inline_data": {"data": "same-image"}}],
        target_lang="zh-TW",
        source_text_hint="Good morning",
        google_fallback_allowed=False,
        google_fallback=lambda text: denied_callback_calls.append(text) or "早安",
    )

    assert allowed_result.text == "早安"
    assert allowed_result.provider == "google"
    assert denied_result.text == "今天過得很好"
    assert denied_result.provider == "gemma"
    assert denied_callback_calls == []
    assert google_calls == ["Good morning"]
def test_remote_provider_rejects_gemini_and_keeps_free_gemma_sampling_policy(monkeypatch):
    payloads = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b'{"candidates": []}'[:size]

    def fake_urlopen(req, timeout):
        payloads.append(json.loads(req.data.decode("utf-8")))
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(google_api_key="test-key")
    with pytest.raises(ValueError, match="unsupported_google_model"):
        provider._request("gemini-3.5-flash", "hello")
    provider._request("gemma-4-31b-it", "hello")

    assert len(payloads) == 1
    gemma_config = payloads[0]["generationConfig"]
    assert gemma_config["temperature"] == 0.2
    assert gemma_config["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_untrusted_google_model_names_are_not_sent_from_direct_request_boundaries(monkeypatch):
    calls = []
    monkeypatch.setattr("translation_providers.request.urlopen", lambda *a, **k: calls.append((a, k)))
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemini-3.5-flash",
        supported_models=("gemini-3.5-flash", "attacker-model"),
    )

    assert provider.supported_models == ()
    assert provider.gemma_model == "gemma-4-31b-it"
    for model in ("gemini-3.5-flash", "attacker-model", "gemma-3-27b-it"):
        with pytest.raises(ValueError, match="unsupported_google_model"):
            provider._request(model, "hello")
        with pytest.raises(ValueError, match="unsupported_google_model"):
            list(provider._stream_request(model, "hello"))
    assert calls == []


def test_explicit_empty_google_allowlist_fails_closed_on_construction_and_update(monkeypatch):
    calls = []
    monkeypatch.setattr("translation_providers.request.urlopen", lambda *a, **k: calls.append((a, k)))

    empty_at_construction = GemmaTranslationProvider(
        google_api_key="test-key",
        supported_models=(),
    )
    assert empty_at_construction.supported_models == ()
    assert empty_at_construction.available() is False
    with pytest.raises(ValueError, match="missing_google_api_key"):
        empty_at_construction.translate("hello")
    with pytest.raises(ValueError, match="missing_google_api_key"):
        list(empty_at_construction.translate_stream("hello"))

    empty_after_update = GemmaTranslationProvider(google_api_key="test-key")
    assert empty_after_update.supported_models == SUPPORTED_GEMMA_MODEL_NAMES
    empty_after_update.update_config(supported_models=())
    assert empty_after_update.supported_models == ()
    assert empty_after_update.available() is False
    with pytest.raises(ValueError, match="missing_google_api_key"):
        empty_after_update.translate("hello")
    with pytest.raises(ValueError, match="missing_google_api_key"):
        list(empty_after_update.translate_stream("hello"))
    assert calls == []


def test_gemma_multimodal_request_places_image_before_text(monkeypatch):
    payloads = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b'{"candidates": []}'[:size]

    def fake_urlopen(req, timeout):
        payloads.append(json.loads(req.data.decode("utf-8")))
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-31b-it",
    )

    provider._request(
        "gemma-4-31b-it",
        "Caption this image.",
        image_parts=[{"inline_data": {"mime_type": "image/png", "data": "encoded"}}],
    )

    parts = payloads[0]["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/png"
    assert parts[1] == {"text": "Caption this image."}


def test_gemma_multimodal_stream_request_places_image_before_text(monkeypatch):
    payloads = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}\n'

    def fake_urlopen(req, timeout):
        payloads.append(json.loads(req.data.decode("utf-8")))
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-31b-it",
    )

    assert list(provider._stream_request(
        "gemma-4-31b-it",
        "Caption this image.",
        image_parts=[{"inline_data": {"mime_type": "image/png", "data": "encoded"}}],
    )) == ["ok"]

    parts = payloads[0]["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/png"
    assert parts[1] == {"text": "Caption this image."}


def test_gemma_screenshot_ocr_reports_the_model_used_after_rotation():
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-26b-a4b-it",
    )
    provider._resolve_model = lambda: "gemma-4-26b-a4b-it"
    provider._can_call = lambda _model: True
    provider._request = lambda *_args, **_kwargs: (
        {"candidates": [{"content": {"parts": [{"text": "原文"}]}}]},
        "gemma-4-31b-it",
    )

    result = provider.transcribe_screenshot(
        [{"inline_data": {"data": "ignored"}}]
    )

    assert result.text == "原文"
    assert result.model == "gemma-4-31b-it"


def test_gemma_remote_request_uses_leased_multi_key_and_makes_one_attempt(monkeypatch):
    captured = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b'{"candidates": []}'[:size]

    def fake_urlopen(req, timeout):
        captured.append(req.get_header("X-goog-api-key"))
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        google_api_keys=["secret-a", "secret-b"],
        gemma_model="gemma-4-31b-it",
    )

    provider._request("gemma-4-31b-it", "hello")

    assert captured == ["secret-a"]
    assert all(item["active"] is False for item in provider._credential_pool.snapshot())
    assert all("secret-" not in repr(item) for item in provider._credential_pool.snapshot())


def test_gemma_auth_key_prefix_and_period_reach_header_unchanged(monkeypatch):
    fake_auth_key = "AQ." + "X" * 50
    captured = []

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b'{"candidates": []}'[:size]

    def fake_urlopen(req, timeout):
        captured.append(req.get_header("X-goog-api-key"))
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(google_api_key=fake_auth_key)
    provider._request("gemma-4-31b-it", "test")
    assert captured == [fake_auth_key]


def test_gemma_update_config_migrates_first_key_and_keeps_model_states_independent():
    provider = GemmaTranslationProvider(
        google_api_keys=["secret-a", "secret-b"],
        credential_metadata=[{"key_id": "a"}, {"key_id": "b"}],
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )

    provider.update_config(
        credential_metadata=[{"key_id": "a", "project_id": "project-a"}]
    )

    assert provider.google_api_key == "secret-a"
    assert provider.google_api_keys == ("secret-a",)
    snapshot = provider._credential_pool.snapshot()
    assert {
        (item["key_id"], item["model"])
        for item in snapshot
    } == {
        ("a", "gemma-4-26b-a4b-it"),
        ("a", "gemma-4-31b-it"),
    }
    assert all(item["project_id"] == "project-a" for item in snapshot)
    assert all("secret-b" not in repr(item) for item in snapshot)

    lease = provider._credential_pool.acquire(
        "google", "gemma-4-26b-a4b-it", wait=False
    )
    lease.release(status_code=429, retry_after="60")
    state_by_model = {item["model"]: item for item in provider._credential_pool.snapshot()}
    assert state_by_model["gemma-4-26b-a4b-it"]["status"] == "cooldown"
    assert state_by_model["gemma-4-31b-it"]["status"] == "ready"


def test_gemma_invalid_json_releases_once_without_leaking_body(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b'{"private": "secret-a"'

    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])
    monkeypatch.setattr("translation_providers.request.urlopen", lambda *_args, **_kwargs: Response())
    provider = GemmaTranslationProvider(credential_pool=pool, gemma_model="gemma-4-31b-it", supported_models=("gemma-4-31b-it",))

    with pytest.raises(ValueError, match="invalid_gemma_response") as exc_info:
        provider._request("gemma-4-31b-it", "hello")

    assert "secret-a" not in str(exc_info.value)
    assert pool.snapshot()[0]["active"] is False
    assert pool.snapshot()[0]["last_outcome"] == "provider_error"


def test_gemma_oversized_response_is_bounded_and_released(monkeypatch):
    read_sizes = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            read_sizes.append(size)
            return b"x" * size

    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])
    monkeypatch.setattr("translation_providers.request.urlopen", lambda *_args, **_kwargs: Response())
    provider = GemmaTranslationProvider(credential_pool=pool, gemma_model="gemma-4-31b-it", supported_models=("gemma-4-31b-it",))

    with pytest.raises(ValueError, match="gemma_response_too_large"):
        provider._request("gemma-4-31b-it", "hello")

    assert read_sizes == [4 * 1024 * 1024 + 1]
    assert pool.snapshot()[0]["active"] is False
    assert pool.snapshot()[0]["last_outcome"] == "provider_error"


def test_gemma_429_rotates_to_the_other_model_with_the_same_key(monkeypatch):
    calls = []
    response = type("Response", (), {"read": lambda self: b"", "close": lambda self: None})()
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-26b-a4b-it", "project_id": "p"},
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it", "project_id": "p"},
    ], rate_limit_cooldown=60)

    def fake_urlopen(req, timeout):
        calls.append((req.full_url, req.get_header("X-goog-api-key")))
        if len(calls) == 1:
            raise error.HTTPError(req.full_url, 429, "rate limited", {"Retry-After": "60"}, response)
        return type(
            "SuccessResponse",
            (),
            {
                "__enter__": lambda self: self,
                "__exit__": lambda self, *_args: False,
                "read": lambda self: b'{"candidates": []}',
            },
        )()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        credential_pool=pool,
        google_api_key="placeholder",
        auto_switch_enabled=True,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )

    provider._request("gemma-4-26b-a4b-it", "hello")

    assert calls == [
        ("https://generativelanguage.googleapis.com/v1beta/models/gemma-4-26b-a4b-it:generateContent", "secret-a"),
        ("https://generativelanguage.googleapis.com/v1beta/models/gemma-4-31b-it:generateContent", "secret-a"),
    ]
    state_by_model = {item["model"]: item for item in pool.snapshot()}
    assert state_by_model["gemma-4-26b-a4b-it"]["status"] == "cooldown"
    assert state_by_model["gemma-4-31b-it"]["last_outcome"] == "success"


@pytest.mark.parametrize("status_code", [404, 503])
def test_gemma_explicit_model_availability_failures_rotate(status_code, monkeypatch):
    calls = []
    response = type("Response", (), {"read": lambda self: b"", "close": lambda self: None})()
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-26b-a4b-it"},
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise error.HTTPError(req.full_url, status_code, "model unavailable", {}, response)
        return type(
            "SuccessResponse",
            (),
            {
                "__enter__": lambda self: self,
                "__exit__": lambda self, *_args: False,
                "read": lambda self: b'{"candidates": []}',
            },
        )()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        credential_pool=pool,
        google_api_key="placeholder",
        auto_switch_enabled=True,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )

    provider._request("gemma-4-26b-a4b-it", "hello")

    assert calls == [
        "https://generativelanguage.googleapis.com/v1beta/models/gemma-4-26b-a4b-it:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemma-4-31b-it:generateContent",
    ]


@pytest.mark.parametrize("status_code", [404, 429, 503])
def test_gemma_stream_explicit_failure_rotates_before_any_output(status_code, monkeypatch):
    calls = []
    response = type("Response", (), {"read": lambda self: b"", "close": lambda self: None})()
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-26b-a4b-it"},
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])

    class SuccessResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}\n'

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise error.HTTPError(req.full_url, status_code, "model unavailable", {}, response)
        return SuccessResponse()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        credential_pool=pool,
        auto_switch_enabled=True,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )

    assert list(provider._stream_request("gemma-4-26b-a4b-it", "hello")) == ["ok"]
    assert calls == [
        "https://generativelanguage.googleapis.com/v1beta/models/gemma-4-26b-a4b-it:streamGenerateContent?alt=sse",
        "https://generativelanguage.googleapis.com/v1beta/models/gemma-4-31b-it:streamGenerateContent?alt=sse",
    ]


@pytest.mark.parametrize("streaming", [False, True])
def test_gemma_model_rotation_obeys_auto_switch_config_refresh(streaming, monkeypatch):
    calls = []
    failure_response = type("Response", (), {"read": lambda self: b"", "close": lambda self: None})()
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-26b-a4b-it"},
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ], rate_limit_cooldown=0)

    class SuccessResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self, size):
            return b'{"candidates": []}'[:size]

        def __iter__(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}\n'

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        if len(calls) in {1, 2, 4}:
            raise error.HTTPError(req.full_url, 429, "rate limited", {}, failure_response)
        return SuccessResponse()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        credential_pool=pool,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )

    def request_once():
        if streaming:
            return list(provider._stream_request("gemma-4-26b-a4b-it", "hello"))
        return provider._request("gemma-4-26b-a4b-it", "hello")

    with pytest.raises(error.HTTPError):
        request_once()
    assert len(calls) == 1

    provider.update_config(auto_switch_enabled=True)
    assert request_once() == (["ok"] if streaming else {"candidates": []})
    assert calls[2].endswith("gemma-4-31b-it:streamGenerateContent?alt=sse" if streaming else "gemma-4-31b-it:generateContent")

    provider.update_config(auto_switch_enabled=False)
    with pytest.raises(error.HTTPError):
        request_once()
    assert len(calls) == 4


@pytest.mark.parametrize("streaming", [False, True])
def test_gemma_model_rotation_with_one_supported_model_stays_single_attempt(streaming, monkeypatch):
    calls = []
    failure = error.HTTPError("https://example.invalid", 429, "rate limited", {}, None)

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        raise failure

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        google_api_key="placeholder",
        auto_switch_enabled=True,
        gemma_model="gemma-4-31b-it",
        supported_models=("gemma-4-31b-it",),
    )

    with pytest.raises(error.HTTPError) as raised:
        if streaming:
            list(provider._stream_request("gemma-4-31b-it", "hello"))
        else:
            provider._request("gemma-4-31b-it", "hello")

    assert raised.value is failure
    assert len(calls) == 1
    assert "gemma-4-31b-it" in calls[0]


def test_gemma_stream_explicit_failure_after_output_does_not_replay(monkeypatch):
    calls = []
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-26b-a4b-it"},
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])

    class PartialFailureResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}\n'
            raise error.HTTPError("https://example.invalid", 503, "late failure", {}, None)

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        return PartialFailureResponse()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        credential_pool=pool,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )
    stream = provider._stream_request("gemma-4-26b-a4b-it", "hello")

    assert next(stream) == "partial"
    with pytest.raises(error.HTTPError):
        next(stream)
    assert calls == [
        "https://generativelanguage.googleapis.com/v1beta/models/gemma-4-26b-a4b-it:streamGenerateContent?alt=sse",
    ]


def test_gemma_image_http500_is_not_replayed_or_rotated(monkeypatch):
    calls = []
    failure = error.HTTPError("https://example.invalid", 500, "internal", {}, None)

    def fake_urlopen(req, timeout):
        calls.append(json.loads(req.data))
        raise failure

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        google_api_key="test-key", gemma_enabled=True, auto_switch_enabled=True,
        gemma_model="gemma-4-31b-it",
        supported_models=("gemma-4-31b-it", "gemma-4-26b-a4b-it"),
    )
    with pytest.raises(error.HTTPError) as raised:
        provider.translate_multimodal(
            ["Good morning."], [{"inline_data": {"mime_type": "image/png", "data": "fixture"}}]
        )
    assert raised.value is failure
    assert len(calls) == 1
    assert calls[0]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_gemma_timeout_does_not_replay_against_the_other_model(monkeypatch):
    calls = []
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-26b-a4b-it"},
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])

    def fake_urlopen(req, timeout):
        calls.append(req.full_url)
        raise TimeoutError("private timeout")

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(
        credential_pool=pool,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )

    with pytest.raises(TimeoutError):
        provider._request("gemma-4-26b-a4b-it", "hello")

    assert calls == [
        "https://generativelanguage.googleapis.com/v1beta/models/gemma-4-26b-a4b-it:generateContent",
    ]
    state_by_model = {item["model"]: item for item in pool.snapshot()}
    assert state_by_model["gemma-4-26b-a4b-it"]["last_outcome"] == "ambiguous"
    assert state_by_model["gemma-4-31b-it"]["last_outcome"] is None


@pytest.mark.parametrize(
    ("failure", "expected_outcome"),
    [(TimeoutError("private timeout"), "ambiguous"), (error.URLError("private transport"), "ambiguous")],
)
def test_gemma_remote_transport_failure_is_single_attempt_and_released(monkeypatch, failure, expected_outcome):
    calls = []
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])

    def fake_urlopen(req, timeout):
        calls.append(req.get_header("X-goog-api-key"))
        raise failure

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(credential_pool=pool, gemma_model="gemma-4-31b-it", supported_models=("gemma-4-31b-it",))

    with pytest.raises(type(failure)):
        provider._request("gemma-4-31b-it", "hello")

    assert len(calls) == 1
    assert pool.snapshot()[0]["active"] is False
    assert pool.snapshot()[0]["last_outcome"] == expected_outcome


def test_gemma_stream_partial_transport_failure_is_ambiguous_without_replay(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}\n'
            raise error.URLError("private transport")

    calls = []
    pool = RuntimeCredentialPool([
        {"provider": "google", "key_id": "a", "secret": "secret-a", "model": "gemma-4-31b-it"},
    ])

    def fake_urlopen(req, timeout):
        calls.append(req.get_header("X-goog-api-key"))
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = GemmaTranslationProvider(credential_pool=pool, gemma_model="gemma-4-31b-it", supported_models=("gemma-4-31b-it",))
    stream = provider.translate_stream("hello")

    assert next(stream) == "partial"
    with pytest.raises(error.URLError):
        next(stream)
    assert calls == ["secret-a"]
    assert pool.snapshot()[0]["last_outcome"] == "ambiguous"


def test_gemma_stream_uses_configured_target_when_omitted_and_keeps_explicit_target():
    prompts = []

    def fake_stream(_model, prompt, **_kwargs):
        prompts.append(prompt)
        yield "translated"

    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-31b-it",
        target_lang="en",
    )
    provider._stream_request = fake_stream

    assert list(provider.translate_stream("omitted")) == ["translated"]
    assert list(provider.translate_stream("explicit", target_lang="ja")) == ["translated"]
    assert list(provider.translate_stream("omitted", target_lang=None)) == ["translated"]
    assert list(provider.translate_stream("omitted", target_lang="")) == ["translated"]
    assert "into natural English" in prompts[0]
    assert "into natural Japanese" in prompts[1]
    assert len(prompts) == 2


def test_local_multimodal_request_after_close_raises_cancellation():
    provider = LocalMultimodalProvider(enabled=False)
    provider.close()

    with pytest.raises(LocalRequestCancelled, match="local_request_scheduler_closed"):
        provider._request_chat_completion({"messages": []})



def test_local_multimodal_request_uses_runtime_bearer_key(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"choices":[{"message":{"content":"ok"}}]}'

    def fake_urlopen(req, timeout):
        captured["authorization"] = req.get_header("Authorization")
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = LocalMultimodalProvider(
        base_url="http://127.0.0.1:43123/v1",
        model_name="gemma-local",
        enabled=True,
    )
    provider.update_runtime(
        "http://127.0.0.1:43123/v1",
        "gemma-local",
        ready=True,
        api_key="runtime-test-key",
    )

    assert provider._perform_chat_completion({"messages": []}) == "ok"
    assert captured["authorization"] == "Bearer runtime-test-key"
    provider.update_runtime("", "", ready=False)
    assert provider._runtime_api_key == ""

def test_local_multimodal_constructor_accepts_runtime_bearer_key(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return b'{"choices":[{"message":{"content":"ok"}}]}'

    def fake_urlopen(req, timeout):
        captured["authorization"] = req.get_header("Authorization")
        return Response()

    monkeypatch.setattr("translation_providers.request.urlopen", fake_urlopen)
    provider = LocalMultimodalProvider(
        base_url="http://127.0.0.1:43123/v1",
        model_name="gemma-local",
        api_key="constructor-test-key",
        enabled=True,
    )

    assert provider._perform_chat_completion({"messages": []}) == "ok"
    assert captured["authorization"] == "Bearer constructor-test-key"

def test_local_multimodal_sampling_settings_reach_payload_and_cache_key():
    provider = LocalMultimodalProvider(
        base_url="http://127.0.0.1:8080/v1",
        model_name="gemma-local",
        enabled=True,
        temperature=0.35,
        repeat_penalty=1.2,
    )
    payloads = []
    provider._request_chat_completion = (
        lambda payload: payloads.append(payload) or "translated"
    )

    first = provider.translate("hello")
    provider.update_generation_config(temperature=0.4, repeat_penalty=1.25)
    second = provider.translate("hello")

    assert first.from_cache is False
    assert second.from_cache is False
    assert payloads[0]["temperature"] == 0.35
    assert payloads[0]["repeat_penalty"] == 1.2
    assert payloads[1]["temperature"] == 0.4
    assert payloads[1]["repeat_penalty"] == 1.25


@pytest.mark.parametrize(
    ("provider_factory", "configure_response"),
    [
        (
            lambda: GemmaTranslationProvider(google_api_key="test-key", gemma_model="gemma-4-31b-it"),
            lambda provider: setattr(provider, "_request", lambda *_args, **_kwargs: {"candidates": [{"content": {"parts": [{"text": '{"regions":[{"id":7,"source_text":"Actual text","translation":"translated","confidence":0.9}]}'}]}}]}),
        ),
        (
            lambda: LocalMultimodalProvider(base_url="http://127.0.0.1:8080/v1", model_name="gemma-local", enabled=True),
            lambda provider: setattr(provider, "_request_chat_completion", lambda _payload: '{"regions":[{"id":7,"source_text":"Actual text","translation":"translated","confidence":0.9}]}'),
        ),
    ],
)
def test_interpret_regions_uses_image_to_correct_ocr_hint(provider_factory, configure_response):
    provider = provider_factory()
    configure_response(provider)

    results = provider.interpret_regions(
        [{"inline_data": {"data": "ignored"}}],
        [{"id": 7, "x": 1, "y": 2, "w": 30, "h": 12, "text": "Wrong OCR"}],
        image_width=320,
        image_height=240,
    )

    assert results[0].source_text == "Actual text"
    assert results[0].source_text != "Wrong OCR"
    assert results[0].translation == "translated"


@pytest.mark.parametrize(
    "provider",
    [
        GemmaTranslationProvider(google_api_key="test-key"),
        LocalMultimodalProvider(base_url="http://127.0.0.1:8080/v1", model_name="gemma-local", enabled=True),
    ],
)
def test_interpret_regions_rejects_missing_image_hints_and_empty_regions(provider):
    provider._request = lambda *_args, **_kwargs: {"candidates": [{"content": {"parts": [{"text": '{"regions":[]}'}]}}]}
    provider._request_chat_completion = lambda _payload: '{"regions":[]}'
    hint = {"id": 7, "x": 1, "y": 2, "w": 30, "h": 12, "text": "OCR"}

    with pytest.raises(ValueError):
        provider.interpret_regions([], [hint], image_width=320, image_height=240)
    with pytest.raises(ValueError):
        provider.interpret_regions([{"inline_data": {"data": "ignored"}}], [], image_width=320, image_height=240)
    with pytest.raises(ValueError, match="empty_region"):
        provider.interpret_regions([{"inline_data": {"data": "ignored"}}], [hint], image_width=320, image_height=240)


def test_interpret_regions_uses_text_response_for_allowed_free_model():
    provider = GemmaTranslationProvider(
        google_api_key="test-key",
        gemma_model="gemma-4-26b-a4b-it",
    )
    requests = []

    def fake_request(model_name, prompt, **kwargs):
        requests.append((model_name, prompt, kwargs))
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": (
                                    '{"regions":[{"id":0,"source_text":"source",'
                                    '"translation":"translated","confidence":0.8}]}'
                                )
                            }
                        ]
                    }
                }
            ]
        }

    provider._request = fake_request
    provider.interpret_regions(
        [{"inline_data": {"data": "ignored"}}],
        [{"id": 0, "x": 0, "y": 0, "w": 20, "h": 10, "text": "hint"}],
        image_width=20,
        image_height=10,
    )

    assert requests[0][0] == "gemma-4-26b-a4b-it"
    assert requests[0][2]["response_mime_type"] == "application/json"


@pytest.mark.parametrize(
    ("exception", "expected"),
    [
        (ValueError("Response is not valid JSON."), "response_json_invalid"),
        (ValueError("empty_region_vision_response"), "response_empty"),
        (ValueError("incomplete_region_vision_response"), "response_region_mismatch"),
        (ValueError("Response contains an id outside allowed_ids."), "response_region_mismatch"),
        (ValueError("source_text and translation must be non-empty strings."), "response_schema_invalid"),
        (TimeoutError("private timeout details"), "request_timeout"),
        (RuntimeError("prompt and OCR text must never be logged"), "provider_error"),
    ],
)
def test_region_vision_failure_classification_is_bounded(exception, expected):
    assert classify_region_vision_failure(exception) == expected


def test_region_vision_http_failure_classification_keeps_only_status_code():
    response = type(
        "Response",
        (),
        {
            "read": lambda self: b"secret prompt",
            "close": lambda self: None,
        },
    )()
    exception = error.HTTPError(
        "http://127.0.0.1/private", 400, "private response", {}, response
    )

    assert classify_region_vision_failure(exception) == "request_http_400"
class LocalGemmaStreamLlm:
    def __init__(self, streamed_text='translated'):
        self.streamed_text = streamed_text
        self.prompts = []

    def create_completion(self, prompt, **kwargs):
        self.prompts.append(prompt)
        if kwargs.get('stream'):
            return iter([{'choices': [{'text': self.streamed_text}]}])
        return {'choices': [{'text': self.streamed_text}]}


def test_local_gemma_uses_configured_target_when_target_is_omitted():
    llm = LocalGemmaStreamLlm('translated')
    provider = LocalGemmaProvider(target_lang='en', enabled=False)
    provider.enabled = True
    provider._llm = llm

    result = provider.translate('こんにちは')

    assert result.text == 'translated'
    assert provider._context_buffer[-1][2] == 'en'


def test_local_gemma_stream_buffers_bad_candidate_and_preserves_fallback_cache_attribution(monkeypatch):
    llm = LocalGemmaStreamLlm('same source')
    provider = LocalGemmaProvider(enabled=False)
    provider.enabled = True
    provider._llm = llm
    monkeypatch.setattr(
        'dev_local_gemma_provider.GoogleTranslator',
        lambda source, target: FakeTranslator('翻譯結果'),
    )

    chunks = list(provider.translate_stream('same source'))
    cached_chunks = list(provider.translate_stream('same source'))
    cached = provider.translate('same source')

    assert chunks == ['翻譯結果']
    assert cached_chunks == ['翻譯結果']
    assert provider.last_stream_result.from_cache is True
    assert cached.text == '翻譯結果'
    assert cached.provider == 'google'
    assert cached.requested_provider == 'local_gemma'
    assert cached.fallback_reason == 'bad_translation'
    assert provider.last_stream_result.provider == 'google'
    assert provider.last_stream_result.requested_provider == 'local_gemma'
    assert provider.last_stream_result.fallback_reason == 'bad_translation'
    assert cached.from_cache is True


def test_local_gemma_stream_emits_only_validated_result():
    llm = LocalGemmaStreamLlm('valid translation')
    provider = LocalGemmaProvider(enabled=False)
    provider.enabled = True
    provider._llm = llm

    assert list(provider.translate_stream('source text')) == ['valid translation']


def _structured_gemma_with_call_timestamps(*, auto_switch_enabled):
    provider = GemmaTranslationProvider(
        google_api_key="placeholder",
        gemma_enabled=True,
        auto_switch_enabled=auto_switch_enabled,
        gemma_model="gemma-4-26b-a4b-it",
        supported_models=("gemma-4-26b-a4b-it", "gemma-4-31b-it"),
    )
    now = time.monotonic()
    provider._call_timestamps["gemma-4-26b-a4b-it"] = [
        now - 1 for _ in range(provider._max_calls_for_model("gemma-4-26b-a4b-it"))
    ]
    return provider


def test_gemma_structured_text_switches_to_available_model_at_local_limit():
    provider = _structured_gemma_with_call_timestamps(auto_switch_enabled=True)
    requests = []

    def fake_request(model, _prompt, **_kwargs):
        requests.append(model)
        return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}

    provider._request = fake_request

    assert provider.generate_structured_text("return JSON") == '{"ok": true}'
    assert requests == ["gemma-4-31b-it"]


def test_gemma_structured_text_does_not_switch_when_auto_switch_is_disabled():
    provider = _structured_gemma_with_call_timestamps(auto_switch_enabled=False)
    requests = []
    provider._request = lambda model, *_args, **_kwargs: requests.append(model)

    with pytest.raises(GemmaRateLimitError):
        provider.generate_structured_text("return JSON")

    assert requests == []


def test_gemma_structured_text_stops_when_both_models_reach_local_limit():
    provider = _structured_gemma_with_call_timestamps(auto_switch_enabled=True)
    now = time.monotonic()
    provider._call_timestamps["gemma-4-31b-it"] = [
        now - 1 for _ in range(provider._max_calls_for_model("gemma-4-31b-it"))
    ]
    requests = []
    provider._request = lambda model, *_args, **_kwargs: requests.append(model)

    with pytest.raises(GemmaRateLimitError):
        provider.generate_structured_text("return JSON")

    assert requests == []
