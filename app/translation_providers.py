from __future__ import annotations

import json
import hashlib
import difflib
import re
import time
import math
import os
import threading
from collections import Counter, OrderedDict, deque
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable, Sequence
from urllib import error, request

from google_translation_transport import GOOGLE_MAX_INPUT_CHARS, GoogleTranslator
from translation_orchestrator import TranslationCancelled

from model_catalog import (
    GOOGLE_FREE_MODEL_IDS,
    get_model_spec,
    REGISTRY_DEFAULT_MODEL,
    REMOTE_TRANSLATION_MODEL_IDS,
)
from provider_runtime import CredentialUnavailable, RuntimeCredentialPool
from translation_contracts import TranslationProvider, TranslationResult
from knowledge_prompt_context import KnowledgePromptContext
from vision_region import (
    VisionRegionResult,
    build_region_vision_prompt,
    parse_region_vision_response,
)
from translation_helpers import (
    append_missing_dictionary_terms,
    apply_dictionary_pre_translation,
    build_gemma_prompt,
    build_gemma_prompt_conservative,
    build_gemma_prompt_with_override,
    build_gemma_multimodal_prompt,
    build_dictionary_prompt_hint,
    clean_model_output,
    clean_model_output_multiline,
    build_gemma_screenshot_prompt_v3,
    build_screenshot_prompt_with_override,
    clean_screenshot_translation_output,
    is_valid_screenshot_translation,
    detect_source_language,
    extract_gemma_text,
    load_translation_dictionary,
    parse_segmented_translation_json,
    split_translated_lines,
)

GOOGLE_API_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GOOGLE_STREAM_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
DEFAULT_GEMMA_MODEL = REGISTRY_DEFAULT_MODEL
SUPPORTED_GEMMA_MODEL_NAMES = REMOTE_TRANSLATION_MODEL_IDS
GEMMA_RATE_LIMIT_WINDOW_SEC = 60
GEMMA_RATE_LIMIT_MAX_CALLS_BY_MODEL = {
    "gemma-4-26b-a4b-it": 15,
    "gemma-4-31b-it": 15,
}
GEMMA_THINKING_LEVEL_MODELS = frozenset({
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
})
TRANSLATION_CACHE_LIMIT = 512
MAX_GOOGLE_TRANSLATION_INPUT_CHARS = 100_000
MAX_GOOGLE_REQUESTS_PER_OPERATION = 32
LOCAL_MULTIMODAL_BATCH_SIZE = 4
LOCAL_MULTIMODAL_OCR_TEMPERATURE = 0.1
LOCAL_MULTIMODAL_OCR_REPEAT_PENALTY = 1.15
# Full-page OCR can legitimately exceed the old 384-token cap. Keep the
# budget bounded while allowing long Japanese pages to complete.
LOCAL_MULTIMODAL_OCR_MAX_TOKENS = 768
LOCAL_MULTIMODAL_OCR_RETRY_MAX_TOKENS = 1024
LOCAL_MULTIMODAL_DEFAULT_OCR_PROMPT = (
    "You are a meticulous OCR engine.\n"
    "Transcribe every visible text line exactly as it appears in the image.\n"
    "Do not translate, summarize, correct, complete, or infer text.\n"
    "Preserve the original line order, line breaks, punctuation, capitalization, Latin letters, "
    "and Japanese hiragana, katakana, and kanji.\n"
    "Copy uncertain characters as seen instead of substituting a likely word.\n"
    "Return plain OCR text only, with no explanation."
)
from ocr_refinement import translation_fallback_reason

LOCAL_RUNTIME_METRIC_KEYS = frozenset({
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "prompt_n",
    "predicted_n",
    "prompt_ms",
    "predicted_ms",
})


_REGION_VISION_VALUE_ERROR_CODES = {
    "missing_image_context": "request_missing_image",
    "missing_region_hints": "request_missing_hints",
    "missing_google_api_key": "provider_unavailable",
    "gemma_rate_limited": "provider_rate_limited",
    "local_multimodal_unavailable": "provider_unavailable",
    "empty_region_vision_response": "response_empty",
    "empty_local_multimodal_screenshot_response": "response_empty",
    "empty_fullscreen_crop_vision_response": "response_empty",
    "fullscreen_crop_vision_no_crops": "request_invalid_geometry",
    "fullscreen_grid_crop_vision_no_crops": "request_invalid_geometry",
    "empty_fullscreen_grid_crop_vision_response": "response_empty",
    "fullscreen_grid_crop_vision_unavailable": "provider_unavailable",
    "fullscreen_crop_vision_unavailable": "provider_unavailable",
    "incomplete_region_vision_response": "response_region_mismatch",
    "Response is not valid JSON.": "response_json_invalid",
    "Response contains text outside the JSON value.": "response_json_invalid",
    "Response must be text.": "response_schema_invalid",
    "Response must be a JSON object containing only regions.": "response_schema_invalid",
    "regions must be a JSON array.": "response_schema_invalid",
    "Each region must contain exactly id, source_text, translation, and confidence.": "response_schema_invalid",
    "source_text and translation must be non-empty strings.": "response_schema_invalid",
    "confidence must be a finite number.": "response_schema_invalid",
    "Region id must be an integer.": "response_region_mismatch",
    "Response contains an id outside allowed_ids.": "response_region_mismatch",
    "Response contains a duplicate region id.": "response_region_mismatch",
}
GEMMA_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class GemmaRateLimitError(ValueError):
    """A bounded, retryable failure after all Gemma model slots are cooling."""

    def __init__(self, message: str = "gemma_rate_limited", *, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


def classify_region_vision_failure(exception: BaseException | None) -> str:
    """Return a bounded diagnostic token without exposing exception text."""
    if exception is None:
        return "unknown"
    if isinstance(exception, error.HTTPError):
        status = getattr(exception, "code", None)
        if isinstance(status, int) and 100 <= status <= 599:
            return f"request_http_{status}"
        return "request_http_error"
    if isinstance(exception, TimeoutError):
        return "request_timeout"
    if isinstance(exception, error.URLError):
        return "request_transport"
    if isinstance(exception, json.JSONDecodeError):
        return "response_json_invalid"
    if isinstance(exception, (KeyError, IndexError, TypeError)):
        return "response_schema_invalid"
    if isinstance(exception, ValueError):
        # Only exact, internal sentinel messages are classified; arbitrary
        # provider text is intentionally collapsed to the generic token.
        return _REGION_VISION_VALUE_ERROR_CODES.get(str(exception), "provider_error")
    return "provider_error"


@dataclass(frozen=True)
class TranslationProviderConfig:
    google_api_key: str = ""
    gemma_model: str = DEFAULT_GEMMA_MODEL
    gemma_auto_switch_enabled: bool = False
    target_lang: str = "zh-TW"


class GoogleTranslationResultError(ValueError):
    """Raised when a successful transport response has no usable translation."""


def _raise_if_google_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise TranslationCancelled()


def _translate_google_request(
    translator: GoogleTranslator,
    text: str,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> str:
    """Use transport cancellation when supported, preserving legacy doubles."""
    _raise_if_google_cancelled(cancelled)
    if isinstance(translator, GoogleTranslator):
        # Cancellation belongs to this request. The cached translator may be
        # shared by concurrent scans with independent cancellation state.
        result = translator.translate(text, cancellation_checker=cancelled)
    else:
        setter = getattr(type(translator), "set_cancellation_checker", None)
        if callable(setter):
            setter(translator, cancelled)
        result = translator.translate(text)
    _raise_if_google_cancelled(cancelled)
    return result


def _split_google_translation_text(text: str) -> list[tuple[str, str]]:
    """Split text into bounded pieces and preserved inter-piece separators."""
    pieces: list[tuple[str, str]] = []
    remaining = text
    while len(remaining) > GOOGLE_MAX_INPUT_CHARS:
        window = remaining[:GOOGLE_MAX_INPUT_CHARS]
        minimum_semantic_cut = GOOGLE_MAX_INPUT_CHARS // 2
        punctuation_ends = [
            match.end()
            for match in re.finditer(r"[.!?。！？…]+", window)
            if match.end() >= minimum_semantic_cut
        ]
        cut = punctuation_ends[-1] if punctuation_ends else 0
        if not cut:
            whitespace = [
                match.start()
                for match in re.finditer(r"\s", window)
                if match.start() >= minimum_semantic_cut
            ]
            cut = whitespace[-1] if whitespace else 0
        if not cut:
            cut = GOOGLE_MAX_INPUT_CHARS

        piece = remaining[:cut]
        rest = remaining[cut:]
        separator_match = re.match(r"\s+", rest)
        separator = separator_match.group(0) if separator_match else ""
        if separator:
            rest = rest[len(separator):]
        pieces.append((piece, separator))
        remaining = rest
    if remaining:
        pieces.append((remaining, ""))
    return pieces


def _translate_google_bounded(
    translator: GoogleTranslator,
    text: str,
    *,
    cancelled: Callable[[], bool] | None = None,
) -> str:
    """Translate one prepared text with bounded requests and preserved separators."""
    if len(text) > MAX_GOOGLE_TRANSLATION_INPUT_CHARS:
        raise ValueError("google_input_too_large")
    request_count = (
        len(_split_google_translation_text(text))
        if len(text) > GOOGLE_MAX_INPUT_CHARS
        else 1
    )
    if request_count > MAX_GOOGLE_REQUESTS_PER_OPERATION:
        raise ValueError("google_request_limit_exceeded")
    if len(text) <= GOOGLE_MAX_INPUT_CHARS:
        _raise_if_google_cancelled(cancelled)
        translated = _translate_google_request(
            translator, text, cancelled=cancelled
        )
        if not isinstance(translated, str) or not translated.strip():
            raise GoogleTranslationResultError("empty_google_translation")
        return translated.strip()

    translated_pieces: list[str] = []
    separators: list[str] = []
    for piece, separator in _split_google_translation_text(text):
        if not piece.strip():
            continue
        _raise_if_google_cancelled(cancelled)
        translated = _translate_google_request(
            translator, piece.strip(), cancelled=cancelled
        )
        if not isinstance(translated, str) or not translated.strip():
            raise GoogleTranslationResultError("empty_google_translation")
        translated_pieces.append(translated.strip())
        separators.append(separator)
    if not translated_pieces:
        raise GoogleTranslationResultError("empty_google_translation")
    return "".join(
        piece + (separators[index] if index < len(separators) else "")
        for index, piece in enumerate(translated_pieces)
    ).strip()


def _iter_google_batch_groups(texts: Sequence[str], prepared: Sequence[str], source_lang: str):
    index = 0
    while index < len(texts):
        resolved_source = source_lang if source_lang != "auto" else detect_source_language(texts[index])
        group_start = index
        index += 1
        while index < len(texts):
            current_source = source_lang if source_lang != "auto" else detect_source_language(texts[index])
            if current_source != resolved_source:
                break
            index += 1

        group_prepared = prepared[group_start:index]
        offset = 0
        while offset < len(group_prepared):
            sub_start = group_start + offset
            if len(group_prepared[offset]) > GOOGLE_MAX_INPUT_CHARS:
                sub_end = offset + 1
            else:
                sub_end = offset + 1
                combined_length = len(group_prepared[offset])
                while sub_end < len(group_prepared):
                    next_length = len(group_prepared[sub_end])
                    if next_length > GOOGLE_MAX_INPUT_CHARS:
                        break
                    candidate_length = combined_length + 1 + next_length
                    if candidate_length > GOOGLE_MAX_INPUT_CHARS:
                        break
                    combined_length = candidate_length
                    sub_end += 1

            yield (
                sub_start,
                resolved_source,
                list(texts[sub_start:group_start + sub_end]),
                list(group_prepared[offset:sub_end]),
            )
            offset = sub_end


class GoogleTranslationProvider:
    name = "google"

    def __init__(
        self,
        *,
        target_lang: str = "zh-TW",
        cancelled: Callable[[], bool] | None = None,
    ):
        self.target_lang = target_lang
        self._cancelled = cancelled
        self._translators: dict[tuple[str, str], GoogleTranslator] = {}
        self._translation_cache: OrderedDict[Any, Any] = OrderedDict()
        self._dictionary = load_translation_dictionary()

    def set_target_lang(self, target_lang: str) -> None:
        target_lang = (target_lang or "").strip() or "zh-TW"
        if target_lang != self.target_lang:
            self.target_lang = target_lang
            self._translators.clear()

    def available(self) -> bool:
        return True

    def _get_translator(self, source_lang: str, target_lang: str) -> GoogleTranslator:
        cache_key = (source_lang, target_lang)
        translator = self._translators.get(cache_key)
        if translator is None:
            translator = GoogleTranslator(source=source_lang, target=target_lang)
            self._translators[cache_key] = translator
        return translator

    def _get_cached(self, cache_key: Any):
        cached = self._translation_cache.get(cache_key)
        if cached is not None:
            self._translation_cache.move_to_end(cache_key)
        return cached

    def _remember(self, cache_key: Any, translated_text: Any) -> None:
        self._translation_cache[cache_key] = translated_text
        self._translation_cache.move_to_end(cache_key)
        if len(self._translation_cache) > TRANSLATION_CACHE_LIMIT:
            self._translation_cache.popitem(last=False)

    def translate(
        self,
        text: str,
        *,
        source_lang: str = "auto",
        target_lang: str | None = None,
    ) -> TranslationResult:
        normalized = clean_model_output_multiline(text).strip() if text else ""
        if not normalized:
            return TranslationResult(text="", provider=self.name)
        _raise_if_google_cancelled(self._cancelled)
        resolved_target = target_lang or self.target_lang
        source_lang = source_lang if source_lang != "auto" else detect_source_language(normalized)
        cache_key = (source_lang, normalized, resolved_target)
        cached = self._get_cached(cache_key)
        if cached is not None:
            _raise_if_google_cancelled(self._cancelled)
            return TranslationResult(text=str(cached), provider=self.name, from_cache=True)
        translator = self._get_translator(source_lang, resolved_target)
        source_for_translation = apply_dictionary_pre_translation(normalized, self._dictionary)
        translated = _translate_google_bounded(
            translator,
            source_for_translation,
            cancelled=self._cancelled,
        )
        _raise_if_google_cancelled(self._cancelled)
        self._remember(cache_key, translated)
        return TranslationResult(text=translated, provider=self.name)

    def translate_batch(
        self,
        texts: Sequence[str],
        *,
        source_lang: str = "auto",
        target_lang: str | None = None,
    ) -> list[TranslationResult]:
        normalized_texts = [clean_model_output(text).strip() if text else "" for text in texts]
        if not normalized_texts or any(not text for text in normalized_texts):
            return []
        _raise_if_google_cancelled(self._cancelled)
        resolved_target = target_lang or self.target_lang

        prepared_texts = [
            apply_dictionary_pre_translation(item, self._dictionary)
            for item in normalized_texts
        ]
        total_input_chars = sum(len(item) for item in prepared_texts) + max(
            0, len(prepared_texts) - 1
        )
        if total_input_chars > MAX_GOOGLE_TRANSLATION_INPUT_CHARS:
            raise ValueError("google_input_too_large")

        translated: list[TranslationResult | None] = [None] * len(normalized_texts)
        pending_cache: list[tuple[Any, Any]] = []
        request_groups: list[tuple[str, list[str], list[str], Any, dict[str, list[int]]]] = []

        # Resolve exact batch hits first, then reuse individual entries for
        # partial hits. Deduplicate misses within each source-language group
        # so repeated OCR lines are sent only once and can be mapped back to
        # every original position after the response is validated.
        for group_start, batch_source_lang, group_texts, prepared_group_texts in _iter_google_batch_groups(
            normalized_texts,
            prepared_texts,
            source_lang,
        ):
            cache_key = (
                "google-batch",
                batch_source_lang,
                tuple(group_texts),
                resolved_target,
            )
            batch_result = self._get_cached(cache_key)
            if batch_result is not None:
                if not isinstance(batch_result, (list, tuple)) or len(batch_result) != len(group_texts):
                    return []
                for item_offset, line in enumerate(batch_result):
                    if not isinstance(line, str) or not line.strip():
                        return []
                    translated[group_start + item_offset] = TranslationResult(
                        text=line,
                        provider=self.name,
                        from_cache=True,
                    )
                continue

            unique_misses: OrderedDict[str, tuple[str, list[int]]] = OrderedDict()
            for item_offset, (item, prepared_item) in enumerate(
                zip(group_texts, prepared_group_texts)
            ):
                item_cache_key = (batch_source_lang, item, resolved_target)
                cached_item = self._get_cached(item_cache_key)
                original_index = group_start + item_offset
                if cached_item is not None:
                    translated[original_index] = TranslationResult(
                        text=str(cached_item),
                        provider=self.name,
                        from_cache=True,
                    )
                    continue

                entry = unique_misses.get(item)
                if entry is None:
                    unique_misses[item] = (prepared_item, [original_index])
                else:
                    entry[1].append(original_index)

            if not unique_misses:
                continue

            unique_texts = list(unique_misses)
            unique_prepared = [unique_misses[item][0] for item in unique_texts]
            for _sub_start, sub_source_lang, miss_texts, miss_prepared in _iter_google_batch_groups(
                unique_texts,
                unique_prepared,
                batch_source_lang,
            ):
                miss_cache_key = (
                    "google-batch",
                    sub_source_lang,
                    tuple(miss_texts),
                    resolved_target,
                )
                cached_misses = self._get_cached(miss_cache_key)
                if cached_misses is not None:
                    if not isinstance(cached_misses, (list, tuple)) or len(cached_misses) != len(miss_texts):
                        return []
                    for offset, line in enumerate(cached_misses):
                        if not isinstance(line, str) or not line.strip():
                            return []
                        item = miss_texts[offset]
                        for original_index in unique_misses[item][1]:
                            translated[original_index] = TranslationResult(
                                text=line,
                                provider=self.name,
                                from_cache=True,
                            )
                    continue

                request_groups.append(
                    (
                        sub_source_lang,
                        miss_texts,
                        miss_prepared,
                        miss_cache_key,
                        {item: unique_misses[item][1] for item in miss_texts},
                    )
                )

        _raise_if_google_cancelled(self._cancelled)
        request_count = 0
        for _batch_source_lang, _group_texts, prepared_group_texts, _cache_key, _index_map in request_groups:
            if len(prepared_group_texts) == 1 and len(prepared_group_texts[0]) > GOOGLE_MAX_INPUT_CHARS:
                request_count += len(_split_google_translation_text(prepared_group_texts[0]))
            else:
                request_count += 1
            if request_count > MAX_GOOGLE_REQUESTS_PER_OPERATION:
                raise ValueError("google_request_limit_exceeded")

        for batch_source_lang, group_texts, prepared_group_texts, cache_key, index_map in request_groups:
            translator = self._get_translator(batch_source_lang, resolved_target)
            if len(prepared_group_texts) == 1 and len(prepared_group_texts[0]) > GOOGLE_MAX_INPUT_CHARS:
                try:
                    batch_result = [
                        _translate_google_bounded(
                            translator,
                            prepared_group_texts[0],
                            cancelled=self._cancelled,
                        )
                    ]
                except GoogleTranslationResultError:
                    return []
            else:
                _raise_if_google_cancelled(self._cancelled)
                combined_translated_raw = _translate_google_request(
                    translator,
                    "\n".join(prepared_group_texts),
                    cancelled=self._cancelled,
                )
                if not isinstance(combined_translated_raw, str):
                    return []
                combined_translated = combined_translated_raw.strip()
                if not combined_translated:
                    return []
                batch_result = split_translated_lines(
                    combined_translated,
                    len(group_texts),
                )
                if len(batch_result) != len(group_texts):
                    return []

            if not isinstance(batch_result, (list, tuple)) or len(batch_result) != len(group_texts):
                return []
            for item, line in zip(group_texts, batch_result):
                if not isinstance(line, str) or not line.strip():
                    return []
                pending_cache.append(((batch_source_lang, item, resolved_target), line))
                for original_index in index_map[item]:
                    translated[original_index] = TranslationResult(
                        text=line,
                        provider=self.name,
                        from_cache=False,
                    )
            pending_cache.append((cache_key, list(batch_result)))

        if any(item is None for item in translated):
            return []
        _raise_if_google_cancelled(self._cancelled)
        for cache_key, cache_value in pending_cache:
            self._remember(cache_key, cache_value)
        return [item for item in translated if item is not None]


class GemmaTranslationProvider(KnowledgePromptContext):
    name = "gemma"

    def __init__(
        self,
        *,
        google_api_key: str = "",
        google_api_keys: Sequence[str] | Mapping[str, str] | None = None,
        credential_metadata: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] | None = None,
        google_api_key_metadata: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] | None = None,
        credential_pool: RuntimeCredentialPool | None = None,
        runtime_credential_pool: RuntimeCredentialPool | None = None,
        gemma_model: str = DEFAULT_GEMMA_MODEL,
        gemma_prompt: str = "",
        screenshot_gemma_prompt: str = "",
        target_lang: str = "zh-TW",
        gemma_enabled: bool = False,
        auto_switch_enabled: bool = False,
        supported_models: Sequence[str] | None = None,
    ):
        self.google_api_key = ""
        self.google_api_keys: tuple[str, ...] = ()
        self._credential_specs: tuple[dict[str, Any], ...] = ()
        self._credential_metadata: tuple[dict[str, Any], ...] = ()
        self._credential_pool = (
            credential_pool if credential_pool is not None else runtime_credential_pool
        )
        self._owns_credential_pool = self._credential_pool is None
        self.target_lang = target_lang
        self.enabled = bool(gemma_enabled)
        self.auto_switch_enabled = bool(auto_switch_enabled)
        self.gemma_prompt = (gemma_prompt or "").strip()
        self.screenshot_gemma_prompt = (screenshot_gemma_prompt or "").strip()
        self.supported_models = self._filter_supported_models(supported_models)
        self.last_config_warning = ""
        self.gemma_model = self.normalize_gemma_model(gemma_model)
        self._configure_google_credentials(
            google_api_key=google_api_key,
            google_api_keys=google_api_keys,
            credential_metadata=credential_metadata if credential_metadata is not None else google_api_key_metadata,
        )
        self._translation_cache: OrderedDict[Any, Any] = OrderedDict()
        self._rate_limit_lock = threading.RLock()
        self._call_timestamps: dict[str, list[float]] = {name: [] for name in self.supported_models}
        self._init_knowledge_prompt_context()
        self._dictionary = load_translation_dictionary()

    def update_config(
        self,
        *,
        google_api_key: str | None = None,
        google_api_keys: Sequence[str] | Mapping[str, str] | None = None,
        credential_metadata: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] | None = None,
        credential_pool: RuntimeCredentialPool | None = None,
        google_api_key_metadata: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] | None = None,
        runtime_credential_pool: RuntimeCredentialPool | None = None,
        gemma_model: str | None = None,
        gemma_prompt: str | None = None,
        screenshot_gemma_prompt: str | None = None,
        target_lang: str | None = None,
        gemma_enabled: bool | None = None,
        auto_switch_enabled: bool | None = None,
        supported_models: Sequence[str] | None = None,
    ) -> str | None:
        self.last_config_warning = ""
        selected_pool = (
            credential_pool if credential_pool is not None else runtime_credential_pool
        )
        if selected_pool is not None and selected_pool is not self._credential_pool:
            self._credential_pool = selected_pool
            self._owns_credential_pool = False
        if (
            google_api_key is not None
            or google_api_keys is not None
            or credential_metadata is not None
            or google_api_key_metadata is not None
        ):
            existing_keys = (
                self.google_api_keys
                if google_api_key is None and google_api_keys is None
                else google_api_keys
            )
            effective_metadata = (
                credential_metadata
                if credential_metadata is not None
                else google_api_key_metadata
            )
            if (
                effective_metadata is not None
                and google_api_key is None
                and google_api_keys is None
                and self._credential_specs
            ):
                merged_metadata = [dict(item) for item in self._credential_specs]
                incoming_metadata = self._metadata_items(effective_metadata)
                for index, item in enumerate(incoming_metadata):
                    target_index = next(
                        (
                            candidate_index
                            for candidate_index, existing in enumerate(merged_metadata)
                            if item.get("key_id") is not None
                            and existing.get("key_id") == item.get("key_id")
                        ),
                        index,
                    )
                    if target_index < len(merged_metadata):
                        merged_metadata[target_index].update(item)
                effective_metadata = merged_metadata
            self._configure_google_credentials(
                google_api_key=google_api_key,
                google_api_keys=existing_keys,
                credential_metadata=effective_metadata,
            )
        if supported_models is not None:
            new_supported_models = self._filter_supported_models(supported_models)
            if new_supported_models != self.supported_models:
                with self._rate_limit_lock:
                    previous_timestamps = self._call_timestamps
                    self.supported_models = new_supported_models
                    self._call_timestamps = {
                        name: list(previous_timestamps.get(name, []))
                        for name in self.supported_models
                    }
                if self._owns_credential_pool and self.google_api_keys:
                    self._configure_google_credentials(
                        google_api_key=None,
                        google_api_keys=tuple(item["secret"] for item in self._credential_specs),
                        credential_metadata=self._credential_specs,
                    )
        if gemma_model is not None:
            self.gemma_model = self.normalize_gemma_model(gemma_model)
        if gemma_prompt is not None:
            self.gemma_prompt = (gemma_prompt or "").strip()
        if screenshot_gemma_prompt is not None:
            self.screenshot_gemma_prompt = (screenshot_gemma_prompt or "").strip()
        if target_lang is not None:
            self.target_lang = (target_lang or "").strip() or self.target_lang
        if gemma_enabled is not None:
            self.enabled = bool(gemma_enabled)
        if auto_switch_enabled is not None:
            self.auto_switch_enabled = bool(auto_switch_enabled)
        return self.last_config_warning or None

    def available(self) -> bool:
        if not self.supported_models:
            return False
        if self.google_api_keys:
            return True
        pool = self._credential_pool
        if pool is None:
            return False
        try:
            return any(item.get("provider") == "google" for item in pool.snapshot())
        except (AttributeError, TypeError):
            # Injectable test/runtime pools only need to implement acquire().
            return True

    @staticmethod
    def _clean_secret(value: Any) -> str:
        return value.strip() if isinstance(value, str) else ""

    @staticmethod
    def _metadata_items(
        credential_metadata: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]]
    ) -> list[dict[str, Any]]:
        if isinstance(credential_metadata, Mapping):
            if "secret" in credential_metadata or "key_id" in credential_metadata:
                return [dict(credential_metadata)]
            return [
                dict(item, key_id=str(key_id))
                for key_id, item in credential_metadata.items()
                if isinstance(item, Mapping)
            ]
        return [dict(item) for item in credential_metadata]

    def _configure_google_credentials(
        self,
        *,
        google_api_key: str | None,
        google_api_keys: Sequence[str] | Mapping[str, str] | None,
        credential_metadata: Sequence[Mapping[str, Any]] | Mapping[str, Mapping[str, Any]] | None,
    ) -> None:
        """Normalize the singular key contract and build the owned pool.

        ``google_api_keys`` remains readable for migration of old settings, but
        only its first usable secret is accepted.  A single key is registered
        once per supported model so model quota/cooldown state stays separate.
        """
        entries: list[dict[str, Any]] = []
        if google_api_key is not None and self._clean_secret(google_api_key):
            entries.append({"secret": google_api_key})
        elif isinstance(google_api_keys, Mapping):
            if "secret" in google_api_keys or "api_key" in google_api_keys:
                entries.append(dict(google_api_keys))
            else:
                entries.extend(
                    {"key_id": str(key_id), "secret": secret}
                    for key_id, secret in google_api_keys.items()
                )
        elif isinstance(google_api_keys, str):
            entries.append({"secret": google_api_keys})
        elif google_api_keys is not None:
            entries.extend(
                dict(secret) if isinstance(secret, Mapping) else {"secret": secret}
                for secret in google_api_keys
            )
        elif google_api_key is not None:
            entries.append({"secret": google_api_key})

        metadata_items = self._metadata_items(credential_metadata) if credential_metadata is not None else []

        if metadata_items:
            by_key_id = {
                str(item["key_id"]): item
                for item in metadata_items
                if item.get("key_id") is not None
            }
            for index, entry in enumerate(entries):
                metadata = by_key_id.get(str(entry.get("key_id")))
                if metadata is None and index < len(metadata_items):
                    metadata = metadata_items[index]
                if metadata:
                    entry.update(metadata)
            if not entries:
                entries = metadata_items

        normalized: list[dict[str, Any]] = []
        for index, entry in enumerate(entries):
            secret = self._clean_secret(entry.get("secret", entry.get("api_key", "")))
            if not secret:
                continue
            normalized.append({
                "secret": secret,
                "key_id": self._clean_secret(entry.get("key_id")) or f"google-key-{index + 1}",
                "project_id": entry.get("project_id"),
                "quota_scope": entry.get("quota_scope"),
                "model": entry.get("model"),
            })
        # New behavior is deliberately single-key.  Keep legacy metadata
        # migration deterministic by retaining only the first usable entry.
        normalized = normalized[:1]
        self._credential_specs = tuple(normalized)
        self._credential_metadata = tuple(
            {key: value for key, value in item.items() if key != "secret"}
            for item in normalized
        )
        self.google_api_keys = tuple(item["secret"] for item in normalized)
        self.google_api_key = self.google_api_keys[0] if self.google_api_keys else ""
        if self._owns_credential_pool:
            credentials = []
            models = tuple(self.supported_models) or (self.gemma_model,)
            for item in normalized:
                item_models = (item["model"],) if item.get("model") else models
                for model in item_models:
                    credentials.append({
                        "provider": "google",
                        "key_id": item["key_id"],
                        "secret": item["secret"],
                        "model": model,
                        "project_id": item.get("project_id"),
                        "quota_scope": item.get("quota_scope"),
                    })
            self._credential_pool = RuntimeCredentialPool(credentials)

    def _acquire_credential(self, model_name: str):
        pool = self._credential_pool
        if pool is None:
            raise CredentialUnavailable("no matching runtime credential")
        return pool.acquire("google", model_name, wait=False)

    def _credential_retry_after(self, model_name: str) -> float | None:
        pool = self._credential_pool
        retry_after = getattr(pool, "retry_after", None)
        if not callable(retry_after):
            return None
        try:
            value = retry_after("google", model_name)
            return max(0.0, min(3600.0, float(value))) if value is not None else None
        except (TypeError, ValueError, OverflowError):
            return None

    def _candidate_models(self, preferred_model: str) -> tuple[str, ...]:
        preferred = (preferred_model or "").strip()
        if preferred not in self.supported_models or preferred not in GOOGLE_FREE_MODEL_IDS:
            raise ValueError("unsupported_google_model")
        if not self.auto_switch_enabled:
            return (preferred,)
        # Google requests are restricted to the two free Gemma 4 variants;
        # rate-limit rotation stays within that same allowlist.
        rotation_models = tuple(
            model for model in ("gemma-4-26b-a4b-it", "gemma-4-31b-it")
            if model in self.supported_models
        )
        if preferred in rotation_models:
            return tuple(dict.fromkeys((preferred, *rotation_models)))
        return (preferred,)

    @staticmethod
    def _filter_supported_models(models: Sequence[str] | None) -> tuple[str, ...]:
        """Keep injectable provider configuration within the free Google allowlist."""
        requested = SUPPORTED_GEMMA_MODEL_NAMES if models is None else tuple(models)
        return tuple(model for model in GOOGLE_FREE_MODEL_IDS if model in requested)

    @staticmethod
    def _safe_model_switch_error(exc: BaseException) -> bool:
        if not isinstance(exc, error.HTTPError):
            return False
        # 429 is quota/rate exhaustion; 404/503 are explicit model availability
        # failures.  Other statuses may represent auth, malformed requests, or
        # provider-side uncertainty and must not replay against another model.
        return getattr(exc, "code", None) in {404, 429, 503}

    def _bounded_rate_limit_error(self, model_names: Sequence[str]) -> GemmaRateLimitError:
        waits = [
            wait
            for model_name in model_names
            if (wait := self._credential_retry_after(model_name)) is not None
        ]
        retry_after = min(waits) if waits else None
        return GemmaRateLimitError(retry_after=retry_after)

    @staticmethod
    def _request_result(result: Any, requested_model: str) -> tuple[dict[str, Any], str]:
        """Accept legacy injectable request doubles that return payload only."""
        if isinstance(result, tuple) and len(result) == 2:
            return result[0], str(result[1])
        return result, requested_model

    def normalize_gemma_model(self, model_name: str | None) -> str:
        requested = (model_name or "").strip()
        if requested in self.supported_models and requested in GOOGLE_FREE_MODEL_IDS:
            return requested
        fallback = DEFAULT_GEMMA_MODEL
        if fallback not in self.supported_models and self.supported_models:
            fallback = self.supported_models[0]
        self.last_config_warning = (
            f"invalid_model:{requested or '<empty>'};fallback={fallback}"
        )
        return fallback

    def _get_cached(self, cache_key: Any):
        cached = self._translation_cache.get(cache_key)
        if cached is not None:
            self._translation_cache.move_to_end(cache_key)
        return cached

    def _remember(self, cache_key: Any, translated_text: Any) -> None:
        self._translation_cache[cache_key] = translated_text
        self._translation_cache.move_to_end(cache_key)
        if len(self._translation_cache) > TRANSLATION_CACHE_LIMIT:
            self._translation_cache.popitem(last=False)

    def _build_prompt(self, text: str, target_lang: str | None = None) -> str:
        """用自訂 prompt 結合模型特定的預設 prompt。"""
        resolved_target = target_lang or self.target_lang
        dictionary_hint = build_dictionary_prompt_hint(text, self._dictionary)
        custom_prompt = "\n\n".join(part for part in (self.gemma_prompt, dictionary_hint) if part)
        base_prompt = build_gemma_prompt_with_override(text, custom_prompt, resolved_target, self.gemma_model)
        evidence = self._knowledge_evidence_for_texts((text,), max_chars=1_800)
        return self._prepend_knowledge_evidence(base_prompt, evidence)

    def _build_multimodal_prompt(self, texts, target_lang: str | None = None) -> str:
        """多模態版，自訂 prompt 附加在前面（保留原有格式）。"""
        resolved_target = target_lang or self.target_lang
        base = build_gemma_multimodal_prompt(texts, target_lang=resolved_target)
        dictionary_hint = build_dictionary_prompt_hint(texts, self._dictionary)
        custom = "\n\n".join(part for part in (self.gemma_prompt.strip(), dictionary_hint) if part)
        if custom:
            base = f"{custom}\n\n{base}"
        evidence = self._knowledge_evidence_for_texts(texts, max_chars=2_400)
        return self._prepend_knowledge_evidence(base, evidence)

    def _normalize_compare_text(self, text: Any) -> str:
        normalized = clean_model_output(text)
        if not normalized:
            return ""
        normalized = re.sub(r"[\s\(\)（）\[\]【】「」『』《》<>“”\"'、，。！？!?…：;；\-—~]+", "", normalized)
        return normalized.lower()

    def _should_fallback_to_text_translation(self, source_text_hint: Any, translated_text: Any) -> bool:
        """
        截圖模式fallback：極度保守，幾乎不切換到文字翻譯
        因為截圖模式有專用prompt，應該信任AI模型的輸出
        """
        translated_str = str(translated_text or "")

        # 只有在完全沒有輸出時才fallback
        if len(translated_str.strip()) < 1:
            return True

        # 其他情況都信任截圖模式的輸出
        return False

    def _prune_timestamps(self, model_name: str) -> None:
        cutoff = time.monotonic() - GEMMA_RATE_LIMIT_WINDOW_SEC
        with self._rate_limit_lock:
            self._call_timestamps[model_name] = [
                ts for ts in self._call_timestamps.get(model_name, []) if ts >= cutoff
            ]

    def _max_calls_for_model(self, model_name: str) -> int:
        model_name = (model_name or "").strip().lower()
        return GEMMA_RATE_LIMIT_MAX_CALLS_BY_MODEL.get(model_name, 15)

    def _can_call(self, model_name: str) -> bool:
        with self._rate_limit_lock:
            self._prune_timestamps(model_name)
            current_calls = len(self._call_timestamps.get(model_name, []))
            return current_calls < self._max_calls_for_model(model_name)

    def _record_call(self, model_name: str) -> None:
        with self._rate_limit_lock:
            self._prune_timestamps(model_name)
            self._call_timestamps.setdefault(model_name, []).append(time.monotonic())

    def _wait_if_needed(self, model_name: str) -> None:
        """如果需要，等待直到可以進行下一次調用。"""
        with self._rate_limit_lock:
            self._prune_timestamps(model_name)
            timestamps = list(self._call_timestamps.get(model_name, []))
            wait_time = 0.0
            if len(timestamps) >= self._max_calls_for_model(model_name):
                wait_time = GEMMA_RATE_LIMIT_WINDOW_SEC - (time.monotonic() - timestamps[0])

        if wait_time > 0:
            print(f"⏳ 速率限制：等待 {wait_time:.1f} 秒避免429錯誤...")
            time.sleep(wait_time + 1)
            self._prune_timestamps(model_name)

    def _request_timeout_seconds(self, model_name: str) -> int:
        spec = get_model_spec(model_name)
        return spec.timeout_seconds if spec is not None else 30

    @staticmethod
    def _read_bounded_response(response: Any) -> bytes:
        """Read at most the bounded remote response size."""
        try:
            raw_body = response.read(GEMMA_MAX_RESPONSE_BYTES + 1)
        except TypeError:
            # Small test doubles and a few compatible response wrappers expose
            # read() without the optional size argument; cap after reading.
            raw_body = response.read()
        if not isinstance(raw_body, (bytes, bytearray)):
            raise ValueError("invalid_gemma_response")
        if len(raw_body) > GEMMA_MAX_RESPONSE_BYTES:
            raise ValueError("gemma_response_too_large")
        return bytes(raw_body)

    def _resolve_model(self) -> str:
        model = self.normalize_gemma_model(self.gemma_model)
        if self._can_call(model):
            return model
        for candidate in self._candidate_models(model):
            if candidate != model and self._can_call(candidate):
                return candidate
        return model

    def _generation_config(
        self,
        model_name: str,
        *,
        max_output_tokens: int,
        temperature: float,
        response_mime_type: str | None = None,
    ) -> dict[str, Any]:
        config: dict[str, Any] = {
            "maxOutputTokens": max_output_tokens,
        }
        # Gemma 4 uses thinkingLevel. Other remote models have different
        # thinkingConfig schemas (or do not accept this field at all).
        if model_name in GEMMA_THINKING_LEVEL_MODELS:
            config["thinkingConfig"] = {"thinkingLevel": "minimal"}
        if response_mime_type:
            config["responseMimeType"] = response_mime_type
        spec = get_model_spec(model_name)
        if spec is None or spec.accepts_sampling_params:
            config.update({
                "temperature": temperature,
                "topP": 0.9,
                "topK": 32,
            })
        return config
    def _request(
        self,
        model_name: str,
        prompt: str,
        *,
        image_parts: Sequence[dict[str, Any]] | None = None,
        max_output_tokens: int = 1024,
        temperature: float = 0.2,
        response_mime_type: str = "text/plain",
        _return_model: bool = False,
    ) -> dict[str, Any] | tuple[dict[str, Any], str]:
        candidates = self._candidate_models(model_name)
        attempted: set[str] = set()
        last_safe_error: BaseException | None = None
        while True:
            candidate = next((item for item in candidates if item not in attempted), None)
            if candidate is None:
                if last_safe_error is not None and len(candidates) == 1:
                    raise last_safe_error
                raise self._bounded_rate_limit_error(candidates) from last_safe_error
            attempted.add(candidate)
            try:
                lease = self._acquire_credential(candidate)
            except CredentialUnavailable as exc:
                last_safe_error = exc
                continue
            req_body = {
                # Gemma 4's current multimodal guidance places image content
                # before the text instruction. Keep REST and SSE identical.
                "contents": [{"parts": ([*image_parts] if image_parts else []) + [{"text": prompt}]}],
                "generationConfig": self._generation_config(
                    candidate,
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                    response_mime_type=response_mime_type,
                ),
            }
            try:
                req = request.Request(
                    GOOGLE_API_ENDPOINT.format(model=candidate),
                    data=json.dumps(req_body).encode("utf-8"),
                    headers={"Content-Type": "application/json", "x-goog-api-key": lease.secret},
                    method="POST",
                )
                self._record_call(candidate)
                with request.urlopen(req, timeout=self._request_timeout_seconds(candidate)) as response:
                    raw_body = self._read_bounded_response(response)
                payload = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                lease.release(outcome="provider_error")
                raise ValueError("invalid_gemma_response") from None
            except error.HTTPError as exc:
                headers = getattr(exc, "headers", None)
                retry_after = headers.get("Retry-After") if headers is not None else None
                lease.release(status_code=getattr(exc, "code", None), retry_after=retry_after, error=exc)
                if self._safe_model_switch_error(exc):
                    last_safe_error = exc
                    if any(item not in attempted for item in candidates):
                        continue
                    if len(candidates) > 1:
                        raise self._bounded_rate_limit_error(candidates) from exc
                raise
            except (TimeoutError, error.URLError) as exc:
                lease.release(error=exc, ambiguous=True)
                raise
            except Exception as exc:
                lease.release(outcome="provider_error", error=exc)
                if isinstance(exc, ValueError) and str(exc) in {"invalid_gemma_response", "gemma_response_too_large"}:
                    raise
                raise ValueError("gemma_response_error") from None
            lease.release(outcome="success")
            return (payload, candidate) if _return_model else payload

    def generate_structured_text(
        self,
        prompt: str,
        *,
        max_output_tokens: int = 4096,
        temperature: float = 0.1,
    ) -> str:
        """Request bounded JSON text for explicit Knowledge research operations."""
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            raise ValueError("knowledge_prompt_empty")
        if not self.available():
            raise ValueError("missing_google_api_key")
        # Match the translation routes: when the selected model reaches the
        # local per-model request cap, use the other allowlisted model if
        # automatic switching is enabled and it still has capacity.
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))
        payload = self._request(
            model_name,
            normalized_prompt,
            max_output_tokens=max(1, min(8192, int(max_output_tokens))),
            temperature=max(0.0, min(1.0, float(temperature))),
            response_mime_type="application/json",
        )
        raw_text = extract_gemma_text(payload).strip()
        if not raw_text:
            raise ValueError("empty_structured_response")
        return raw_text

    def _stream_request(self, model_name: str, prompt: str, *, image_parts=None, max_output_tokens: int = 1024, temperature: float = 0.2):
        """Generator: 以 SSE 串流方式逐段 yield 文字 chunk。"""
        candidates = self._candidate_models(model_name)
        attempted: set[str] = set()
        last_safe_error: BaseException | None = None
        while True:
            candidate = next((item for item in candidates if item not in attempted), None)
            if candidate is None:
                if last_safe_error is not None and len(candidates) == 1:
                    raise last_safe_error
                raise self._bounded_rate_limit_error(candidates) from last_safe_error
            attempted.add(candidate)
            try:
                lease = self._acquire_credential(candidate)
            except CredentialUnavailable as exc:
                last_safe_error = exc
                continue
            emitted = False
            req_body = {
                "contents": [{"parts": ([*image_parts] if image_parts else []) + [{"text": prompt}]}],
                "generationConfig": self._generation_config(
                    candidate,
                    max_output_tokens=max_output_tokens,
                    temperature=temperature,
                ),
            }
            try:
                req = request.Request(
                    GOOGLE_STREAM_ENDPOINT.format(model=candidate),
                    data=json.dumps(req_body).encode("utf-8"),
                    headers={"Content-Type": "application/json", "x-goog-api-key": lease.secret},
                    method="POST",
                )
                self._record_call(candidate)
                with request.urlopen(req, timeout=self._request_timeout_seconds(candidate)) as response:
                    for raw_line in response:
                        line = raw_line.decode("utf-8").strip()
                        if not line.startswith("data: "):
                            continue
                        try:
                            chunk_data = json.loads(line[6:])
                            parts = chunk_data.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])
                            for part in parts:
                                text = part.get("text", "")
                                if text:
                                    emitted = True
                                    yield text
                        except (json.JSONDecodeError, IndexError, KeyError):
                            pass
                lease.release(outcome="success")
                return
            except GeneratorExit:
                lease.release(ambiguous=True)
                raise
            except error.HTTPError as exc:
                headers = getattr(exc, "headers", None)
                retry_after = headers.get("Retry-After") if headers is not None else None
                lease.release(status_code=getattr(exc, "code", None), retry_after=retry_after, error=exc)
                # A stream that emitted anything is already externally visible;
                # replaying it with another model would duplicate output.
                if not emitted and self._safe_model_switch_error(exc):
                    last_safe_error = exc
                    if any(item not in attempted for item in candidates):
                        continue
                    if len(candidates) > 1:
                        raise self._bounded_rate_limit_error(candidates) from exc
                raise
            except (TimeoutError, error.URLError) as exc:
                lease.release(error=exc, ambiguous=True)
                raise
            except Exception as exc:
                lease.release(error=exc, ambiguous=emitted)
                raise

    def translate_stream(self, text: str, *, target_lang: str | None = None):
        """Generator: 串流翻譯，每次 yield 一個文字 chunk（打字機效果用）。"""
        normalized = clean_model_output(text).strip() if text else ""
        if not normalized:
            return
        resolved_target = target_lang or self.target_lang
        if not self.available():
            raise ValueError("missing_google_api_key")
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))
        # 快取命中時直接 yield 完整結果
        cache_key = ("gemma", model_name, normalized, resolved_target, self.gemma_prompt, self.knowledge_revision_token)
        cached = self._get_cached(cache_key)
        if cached is not None:
            yield str(cached)
            return
        prompt = self._build_prompt(normalized, resolved_target)
        accumulated = ""
        for chunk in self._stream_request(model_name, prompt, max_output_tokens=1024, temperature=0.2):
            accumulated += chunk
            yield chunk
        final = clean_model_output(accumulated)
        if final:
            self._remember(cache_key, final)

    def translate(
        self,
        text: str,
        *,
        source_lang: str = "auto",
        target_lang: str | None = None,
    ) -> TranslationResult:
        normalized = clean_model_output_multiline(text).strip() if text else ""
        if not normalized:
            return TranslationResult(text="", provider=self.name, model=self.gemma_model)
        resolved_target = target_lang or self.target_lang
        if not self.available():
            raise ValueError("missing_google_api_key")
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))
        cache_key = (
            "gemma",
            model_name,
            normalized,
            resolved_target,
            self.gemma_prompt,
            self.knowledge_revision_token,
        )
        cached = self._get_cached(cache_key)
        if cached is not None:
            return TranslationResult(text=str(cached), provider=self.name, model=model_name, from_cache=True)
        request_result = self._request(
            model_name,
            self._build_prompt(normalized, resolved_target),
            max_output_tokens=1024,
            temperature=0.2,
            _return_model=True,
        )
        payload, model_name = self._request_result(request_result, model_name)
        translated = clean_model_output_multiline(extract_gemma_text(payload))
        if not translated:
            raise ValueError("empty_gemma_response")
        self._remember(cache_key, translated)
        return TranslationResult(text=translated, provider=self.name, model=model_name, raw_text=extract_gemma_text(payload))

    def translate_batch(
        self,
        texts: Sequence[str],
        *,
        source_lang: str = "auto",
        target_lang: str | None = None,
    ) -> list[TranslationResult]:
        normalized_texts = [clean_model_output(text).strip() if text else "" for text in texts]
        if not normalized_texts or any(not text for text in normalized_texts):
            return []
        combined_source = "\n".join(normalized_texts)
        result = self.translate(combined_source, source_lang=source_lang, target_lang=target_lang)
        split = split_translated_lines(result.text, len(normalized_texts))
        if len(split) != len(normalized_texts):
            return []
        return [TranslationResult(text=line, provider=self.name, model=result.model, raw_text=result.raw_text) for line in split]

    def translate_multimodal(
        self,
        texts: Sequence[str],
        image_parts: Sequence[dict[str, Any]],
        *,
        target_lang: str | None = None,
    ) -> list[TranslationResult]:
        if not texts:
            return []
        if not image_parts:
            raise ValueError("missing_image_context")
        if not self.available():
            raise ValueError("missing_google_api_key")
        resolved_target = target_lang or self.target_lang
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))
        normalized_texts = tuple(clean_model_output(text).strip() if text else "" for text in texts)
        image_seed = json.dumps(image_parts, sort_keys=True, ensure_ascii=False)
        cache_key = (
            "gemma-mm",
            model_name,
            normalized_texts,
            hashlib.sha1(image_seed.encode("utf-8")).hexdigest(),
            resolved_target,
            self.gemma_prompt,
            self.knowledge_revision_token,
        )
        cached = self._get_cached(cache_key)
        if cached is not None:
            translated_items, raw_text = cached
            return [
                TranslationResult(text=item, provider=self.name, model=model_name, raw_text=raw_text, from_cache=True)
                for item in translated_items
            ]

        request_result = self._request(
            model_name,
            self._build_multimodal_prompt(texts, resolved_target),
            image_parts=image_parts,
            max_output_tokens=2048,
            temperature=0.1,
            _return_model=True,
        )
        payload, model_name = self._request_result(request_result, model_name)
        raw_text = extract_gemma_text(payload)
        translated = parse_segmented_translation_json(raw_text, len(texts))
        if not translated:
            translated = split_translated_lines(clean_model_output(raw_text), len(texts))
        if len(translated) != len(texts):
            raise ValueError("empty_gemma_multimodal_response")
        self._remember(cache_key, (translated, raw_text))
        return [TranslationResult(text=line, provider=self.name, model=model_name, raw_text=raw_text) for line in translated]

    def interpret_regions(
        self,
        image_parts: Sequence[dict[str, Any]],
        hints: Sequence[dict[str, Any]],
        *,
        image_width: int,
        image_height: int,
        target_lang: str | None = None,
    ) -> list[VisionRegionResult]:
        if not image_parts:
            raise ValueError("missing_image_context")
        if not hints:
            raise ValueError("missing_region_hints")
        if not self.available():
            raise ValueError("missing_google_api_key")

        resolved_target = target_lang or self.target_lang
        hint_texts = tuple(str(hint.get("text") or "") for hint in hints)
        dictionary_hint = build_dictionary_prompt_hint(hint_texts, self._dictionary)
        evidence = self._knowledge_evidence_for_texts(hint_texts, max_chars=1_800)
        knowledge_context = "  ".join(
            part for part in (dictionary_hint, evidence) if part
        )
        prompt = build_region_vision_prompt(
            hints,
            image_width=image_width,
            image_height=image_height,
            target_lang=resolved_target,
            knowledge_context=knowledge_context,
        )
        allowed_ids = [hint["id"] for hint in hints]
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))
        model_spec = get_model_spec(model_name)
        response_mime_type = (
            "application/json"
            if model_spec is None or model_spec.structured_json
            else "text/plain"
        )
        request_result = self._request(
            model_name,
            prompt,
            image_parts=image_parts,
            max_output_tokens=2048,
            temperature=0.1,
            response_mime_type=response_mime_type,
            _return_model=True,
        )
        payload, model_name = self._request_result(request_result, model_name)
        results = parse_region_vision_response(
            extract_gemma_text(payload),
            allowed_ids=allowed_ids,
        )
        if not results:
            raise ValueError("empty_region_vision_response")
        return results

    def translate_screenshot(
        self,
        image_parts: Sequence[dict[str, Any]],
        *,
        target_lang: str | None = None,
        source_text_hint: str | None = None,
        debug_log: Callable[[str], None] | None = None,
        google_fallback: Callable[[str], str] | None = None,
        google_fallback_allowed: bool = False,
    ) -> TranslationResult:
        if not image_parts:
            raise ValueError("missing_image_context")
        if not self.available():
            raise ValueError("missing_google_api_key")
        resolved_target = target_lang or self.target_lang
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))

        cache_seed = json.dumps(image_parts, sort_keys=True, ensure_ascii=False)
        cache_key = (
            "gemma-screenshot",
            model_name,
            hashlib.sha1(cache_seed.encode("utf-8")).hexdigest(),
            resolved_target,
            self.screenshot_gemma_prompt,
            hashlib.sha1((source_text_hint or "").encode("utf-8")).hexdigest(),
            self.knowledge_revision_token,
            bool(google_fallback_allowed),
        )
        cached = self._get_cached(cache_key)
        if cached is not None:
            if isinstance(cached, tuple) and len(cached) >= 5:
                translated_text, raw_text, actual_provider, requested_provider, fallback_reason = cached
            else:
                translated_text, raw_text = cached
                actual_provider, requested_provider, fallback_reason = self.name, None, None
            return TranslationResult(
                text=str(translated_text),
                provider=actual_provider,
                model=model_name,
                raw_text=raw_text,
                from_cache=True,
                requested_provider=requested_provider,
                fallback_reason=fallback_reason,
            )

        last_raw_text = ""
        translated = ""
        payload = None
        ambiguous_failure = False
        for attempt_index in range(3):
            retry_note = None
            if attempt_index >= 1 and last_raw_text:
                retry_note = (
                    "Rewrite the previous answer as translation only. "
                    f"Previous answer was: {last_raw_text[:600]}"
                )
            dictionary_hint = build_dictionary_prompt_hint(source_text_hint or "", self._dictionary)
            custom_prompt = "\n\n".join(part for part in (self.screenshot_gemma_prompt, dictionary_hint) if part)
            prompt = build_screenshot_prompt_with_override(
                source_text_hint, retry_note, custom_prompt, target_lang=resolved_target
            )
            evidence = self._knowledge_evidence_for_texts((source_text_hint or "",), max_chars=1_800)
            prompt = self._prepend_knowledge_evidence(prompt, evidence)
            try:
                request_result = self._request(
                    model_name, prompt, image_parts=image_parts, max_output_tokens=2048,
                    temperature=0.0 if attempt_index else 0.1,
                    # gemma-3-27b-it does not support JSON mode for screenshot requests.
                    # Keep the prompt JSON-shaped, but let the model answer in plain text so
                    # the existing cleaner can extract JSON or fallback text safely.
                    response_mime_type="text/plain",
                    _return_model=True,
                )
                payload, model_name = self._request_result(request_result, model_name)
            except error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    body = ""
                if "Image input modality is not enabled" in body and source_text_hint:
                    return self.translate(source_text_hint, target_lang=resolved_target)
                if exc.code == 404 and source_text_hint:
                    break
                raise
            except (TimeoutError, error.URLError):
                ambiguous_failure = True
                if source_text_hint:
                    break
                raise
            last_raw_text = extract_gemma_text(payload)
            translated = clean_screenshot_translation_output(last_raw_text, target_lang=resolved_target)
            is_valid = is_valid_screenshot_translation(translated, target_lang=resolved_target)
            if debug_log is not None:
                debug_log(f"[screenshot attempt {attempt_index + 1}] model={model_name} valid={is_valid} raw_len={len(last_raw_text)} cleaned_len={len(translated)}")
            if is_valid:
                break
            translated = ""
        if not translated:
            actual_provider = self.name
            requested_provider = None
            fallback_reason = None
            if source_text_hint:
                if not ambiguous_failure:
                    try:
                        translated_result = self.translate(source_text_hint, target_lang=resolved_target)
                        translated = translated_result.text if translated_result else ""
                        actual_provider = translated_result.provider if translated_result else self.name
                        requested_provider = (
                            (translated_result.requested_provider or self.name)
                            if translated_result else self.name
                        )
                        fallback_reason = (
                            (translated_result.fallback_reason or "screenshot_fallback")
                            if translated_result else "screenshot_fallback"
                        )
                    except Exception:
                        pass
                if (
                    not translated
                    and google_fallback_allowed
                    and google_fallback is not None
                ):
                    translated = str(google_fallback(clean_model_output(source_text_hint)) or "").strip()
                    if translated:
                        actual_provider = "google"
                        requested_provider = self.name
                        fallback_reason = "screenshot_fallback"
            if debug_log is not None:
                debug_log(f"[screenshot failed] model={model_name} last_raw_len={len(last_raw_text)}")
            if translated:
                self._remember(cache_key, (translated, last_raw_text, actual_provider, requested_provider, fallback_reason))
                return TranslationResult(text=translated, provider=actual_provider, model=model_name, raw_text=last_raw_text, requested_provider=requested_provider, fallback_reason=fallback_reason)
            raise ValueError("empty_gemma_screenshot_response")
        actual_provider = self.name
        requested_provider = None
        fallback_reason = None
        if source_text_hint and self._should_fallback_to_text_translation(source_text_hint, translated):
            candidate = ""
            if google_fallback_allowed and google_fallback is not None:
                candidate = clean_model_output(
                    str(google_fallback(clean_model_output(source_text_hint)) or "").strip()
                )
            if candidate:
                translated = candidate
                actual_provider = "google"
                requested_provider = self.name
                fallback_reason = "screenshot_fallback"
            else:
                try:
                    translated_result = self.translate(source_text_hint, target_lang=resolved_target)
                    translated = translated_result.text or translated
                    actual_provider = translated_result.provider
                    requested_provider = translated_result.requested_provider
                    fallback_reason = translated_result.fallback_reason
                except Exception:
                    pass
        self._remember(cache_key, (translated, last_raw_text, actual_provider, requested_provider, fallback_reason))
        return TranslationResult(text=translated, provider=actual_provider, model=model_name, raw_text=last_raw_text, requested_provider=requested_provider, fallback_reason=fallback_reason)

    def transcribe_screenshot(
        self,
        image_parts: Sequence[dict[str, Any]],
        *,
        source_text_hint: str | None = None,
    ) -> TranslationResult:
        if not image_parts:
            raise ValueError("missing_image_context")
        if not self.available():
            raise ValueError("missing_google_api_key")
        model_name = self._resolve_model()
        if not self._can_call(model_name):
            raise self._bounded_rate_limit_error(self._candidate_models(model_name))

        cache_seed = json.dumps(image_parts, sort_keys=True, ensure_ascii=False)
        hint_seed = clean_model_output_multiline(source_text_hint or "").strip()
        cache_key = (
            "gemma-ocr",
            model_name,
            hashlib.sha1(cache_seed.encode("utf-8")).hexdigest(),
            hashlib.sha1(hint_seed.encode("utf-8")).hexdigest() if hint_seed else "",
        )
        cached = self._get_cached(cache_key)
        if cached is not None:
            transcription, raw_text = cached
            return TranslationResult(text=str(transcription), provider=self.name, model=model_name, raw_text=raw_text, from_cache=True)

        prompt = (
            "You are an OCR engine.\n"
            "Read every visible line of text in the image exactly as it appears.\n"
            "Do not translate, summarize, or explain.\n"
            "Preserve line breaks when possible.\n"
            "Return plain text only.\n"
            "If the image has no readable text, return an empty string."
        )
        if hint_seed:
            prompt += f"\n\nOCR hint:\n{hint_seed[:1200]}"

        request_result = self._request(
            model_name,
            prompt,
            image_parts=image_parts,
            max_output_tokens=2048,
            temperature=0.0,
            response_mime_type="text/plain",
            _return_model=True,
        )
        payload, model_name = self._request_result(request_result, model_name)
        raw_text = extract_gemma_text(payload)
        transcription = clean_model_output_multiline(raw_text).strip()
        if not transcription:
            raise ValueError("empty_gemma_ocr_response")
        self._remember(cache_key, (transcription, raw_text))
        return TranslationResult(text=transcription, provider=self.name, model=model_name, raw_text=raw_text)

class LocalRequestCancelled(RuntimeError):
    """A local inference request was cancelled before it reached HTTP."""


class _LocalRequestScheduler:
    """Serialize local inference without merging independent image prompts."""

    def __init__(self):
        self._condition = threading.Condition()
        self._next_ticket = 0
        self._serving_ticket = 0
        self._cancelled_tickets: set[int] = set()
        self._closed = False

    def _skip_cancelled_locked(self):
        while self._serving_ticket in self._cancelled_tickets:
            self._cancelled_tickets.remove(self._serving_ticket)
            self._serving_ticket += 1

    def run(self, callback: Callable[[], Any], *, cancel_predicate=None):
        with self._condition:
            if self._closed:
                raise LocalRequestCancelled("local_request_scheduler_closed")
            ticket = self._next_ticket
            self._next_ticket += 1
            while ticket != self._serving_ticket:
                if self._closed:
                    raise LocalRequestCancelled("local_request_scheduler_closed")
                if cancel_predicate is not None and cancel_predicate():
                    self._cancelled_tickets.add(ticket)
                    self._condition.notify_all()
                    raise LocalRequestCancelled("local_request_cancelled_before_dispatch")
                self._condition.wait(timeout=0.05)
            if self._closed:
                raise LocalRequestCancelled("local_request_scheduler_closed")
            if cancel_predicate is not None and cancel_predicate():
                self._serving_ticket += 1
                self._skip_cancelled_locked()
                self._condition.notify_all()
                raise LocalRequestCancelled("local_request_cancelled_before_dispatch")

        try:
            return callback()
        finally:
            with self._condition:
                self._serving_ticket += 1
                self._skip_cancelled_locked()
                self._condition.notify_all()

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify_all()


class LocalMultimodalProvider(KnowledgePromptContext):
    name = "local_multimodal"

    def __init__(
        self,
        *,
        base_url: str = "",
        model_name: str = "",
        target_lang: str = "zh-TW",
        enabled: bool = False,
        timeout_seconds: int = 20,
        api_key: str = "",
        temperature: float = 0.2,
        repeat_penalty: float = 1.15,
        gemma_prompt: str = "",
    ):
        self.base_url = (base_url or "").rstrip("/")
        self.model_name = (model_name or "").strip()
        self.target_lang = target_lang
        self.gemma_prompt = str(gemma_prompt or "").strip()
        self.enabled = bool(enabled)
        self.timeout_seconds = int(timeout_seconds)
        self.temperature = float(temperature)
        self.repeat_penalty = float(repeat_penalty)
        self._runtime_ready = bool(self.base_url and self.model_name)
        self._runtime_api_key = str(api_key or "").strip()
        self._closed = False
        self._dictionary = load_translation_dictionary()
        self._translation_cache: OrderedDict[Any, TranslationResult] = OrderedDict()
        self._last_request_metrics: dict[str, int | float] = {}
        self._request_scheduler = _LocalRequestScheduler()
        self._init_knowledge_prompt_context()

    def available(self) -> bool:
        return (
            not self._closed
            and self.enabled
            and self._runtime_ready
            and bool(self.base_url)
            and bool(self.model_name)
        )

    def clear_cache(self) -> None:
        """Clear translation results without changing local runtime state."""
        self._translation_cache.clear()

    def close(self) -> None:
        # Closing is terminal for this provider instance; never advertise stale readiness.
        self.enabled = False
        self._runtime_ready = False
        self._closed = True
        self._request_scheduler.close()
        self._translation_cache.clear()
        self._last_request_metrics = {}
        self._runtime_api_key = ""

    def get_last_request_metrics(self) -> dict[str, int | float]:
        """Return bounded numeric server timing/token metrics only."""
        return dict(self._last_request_metrics)

    def update_runtime(
        self,
        base_url: str,
        model_name: str,
        ready: bool,
        *,
        api_key: str = "",
    ) -> None:
        if self._closed:
            self._runtime_api_key = ""
            self._runtime_ready = False
            return
        self.base_url = (base_url or "").rstrip("/")
        self.model_name = (model_name or "").strip()
        self._runtime_api_key = str(api_key or "").strip() if ready else ""
        self._runtime_ready = bool(ready and self.base_url and self.model_name)

    def update_generation_config(self, *, temperature: float, repeat_penalty: float) -> None:
        normalized_temperature = float(temperature)
        normalized_repeat_penalty = float(repeat_penalty)
        if (
            normalized_temperature == self.temperature
            and normalized_repeat_penalty == self.repeat_penalty
        ):
            return
        self.temperature = normalized_temperature
        self.repeat_penalty = normalized_repeat_penalty
        self._translation_cache.clear()

    def _inline_part_to_content(self, image_part: dict[str, Any]) -> dict[str, Any]:
        inline_data = image_part.get("inline_data") or {}
        mime_type = inline_data.get("mime_type", "image/png")
        encoded = inline_data.get("data", "")
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{mime_type};base64,{encoded}"},
        }

    def _build_chat_payload(
        self,
        *,
        prompt: str,
        image_parts: Sequence[dict[str, Any]],
        response_format: str,
        max_tokens: int = 1024,
        temperature: float | None = None,
        repeat_penalty: float | None = None,
    ) -> dict[str, Any]:
        content = [{"type": "text", "text": prompt}]
        content.extend(self._inline_part_to_content(part) for part in image_parts)
        return {
            "model": self.model_name,
            "messages": [{"role": "user", "content": content}],
            "temperature": self.temperature if temperature is None else float(temperature),
            "repeat_penalty": self.repeat_penalty if repeat_penalty is None else float(repeat_penalty),
            "stream": False,
            "max_tokens": max(64, int(max_tokens)),
            "response_format": {"type": response_format},
        }

    def _perform_chat_completion(self, payload: dict[str, Any]) -> str:
        self._last_request_metrics = {}
        headers = {"Content-Type": "application/json"}
        if self._runtime_api_key:
            headers["Authorization"] = f"Bearer {self._runtime_api_key}"
        req = request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with request.urlopen(req, timeout=self.timeout_seconds) as response:
            body = json.loads(response.read().decode("utf-8"))
        metrics: dict[str, int | float] = {}
        for container_name in ("usage", "timings"):
            container = body.get(container_name)
            if not isinstance(container, Mapping):
                continue
            for key in LOCAL_RUNTIME_METRIC_KEYS:
                value = container.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                if not math.isfinite(float(value)) or value < 0:
                    continue
                metrics[key] = value
        self._last_request_metrics = metrics
        choice = body["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError("truncated_local_multimodal_response")
        return choice["message"]["content"]

    def _request_chat_completion(self, payload: dict[str, Any], *, cancel_predicate=None) -> str:
        return self._request_scheduler.run(
            lambda: self._perform_chat_completion(payload),
            cancel_predicate=cancel_predicate,
        )

    def _parse_segmented_response(self, raw_text: str, expected_count: int) -> list[str]:
        translated = parse_segmented_translation_json(raw_text, expected_count)
        if len(translated) != expected_count:
            translated = split_translated_lines(clean_model_output(raw_text), expected_count)
        if len(translated) != expected_count:
            raise ValueError("empty_local_multimodal_response")
        return translated

    def translate(
        self,
        text: str,
        *,
        source_lang: str = "auto",
        target_lang: str | None = None,
    ) -> TranslationResult:
        if not self.available():
            raise ValueError("local_multimodal_unavailable")
        normalized = clean_model_output_multiline(text).strip() if text else ""
        if not normalized:
            return TranslationResult(text="", provider=self.name, model=self.model_name)
        resolved_target = target_lang or self.target_lang
        cache_key = (
            self.base_url,
            self.model_name,
            normalized,
            resolved_target,
            self.gemma_prompt,
            self.temperature,
            self.repeat_penalty,
            self.knowledge_revision_token,
        )
        cached = self._translation_cache.get(cache_key)
        if cached is not None:
            if not translation_fallback_reason(
                normalized, cached.text, target_lang=resolved_target
            ):
                self._translation_cache.move_to_end(cache_key)
                return TranslationResult(
                    text=cached.text,
                    provider=self.name,
                    model=self.model_name,
                    raw_text=cached.raw_text,
                    from_cache=True,
                )
            self._translation_cache.pop(cache_key, None)

        dictionary_hint = build_dictionary_prompt_hint(normalized, self._dictionary)
        prompt = build_gemma_prompt_with_override(
            normalized,
            "\n\n".join(part for part in (self.gemma_prompt, dictionary_hint) if part),
            resolved_target,
            self.model_name,
        )
        evidence = self._knowledge_evidence_for_texts((normalized,), max_chars=1_800)
        prompt = self._prepend_knowledge_evidence(prompt, evidence)
        payload = self._build_chat_payload(
            prompt=prompt,
            image_parts=(),
            response_format="text",
            max_tokens=512,
        )
        for attempt in range(2):
            raw_text = self._request_chat_completion(payload)
            translated = clean_model_output_multiline(raw_text).strip()
            if not translated:
                raise ValueError("empty_local_multimodal_response")
            quality_reason = translation_fallback_reason(
                normalized, translated, target_lang=resolved_target
            )
            if not quality_reason:
                break
            if attempt:
                raise ValueError(
                    "low_quality_local_multimodal_translation: " + quality_reason
                )
            payload["messages"].extend(
                [
                    {"role": "assistant", "content": translated},
                    {
                        "role": "user",
                        "content": (
                            f"The previous answer left source text untranslated ({quality_reason}). "
                            f"Translate every source line into {resolved_target}. "
                            "Keep short names or brand names only when needed; do not copy full source phrases.\n"
                            f"Source text:\n{normalized}\nPrevious answer:\n{translated}"
                        ),
                    },
                ]
            )
        result = TranslationResult(
            text=translated,
            provider=self.name,
            model=self.model_name,
            raw_text=raw_text,
        )
        self._translation_cache[cache_key] = result
        self._translation_cache.move_to_end(cache_key)
        if len(self._translation_cache) > TRANSLATION_CACHE_LIMIT:
            self._translation_cache.popitem(last=False)
        return result
    def translate_multimodal(self, texts: Sequence[str], image_parts: Sequence[dict[str, Any]], *, target_lang: str | None = None) -> list[TranslationResult]:
        if not self.available():
            raise ValueError("local_multimodal_unavailable")
        if not image_parts:
            raise ValueError("missing_image_context")
        if len(texts) > LOCAL_MULTIMODAL_BATCH_SIZE:
            translated: list[TranslationResult] = []
            for start in range(0, len(texts), LOCAL_MULTIMODAL_BATCH_SIZE):
                translated.extend(
                    self.translate_multimodal(
                        texts[start:start + LOCAL_MULTIMODAL_BATCH_SIZE],
                        image_parts,
                        target_lang=target_lang,
                    )
                )
            return translated
        resolved_target = target_lang or self.target_lang
        dictionary_hint = build_dictionary_prompt_hint(texts, self._dictionary)
        base_prompt = build_gemma_multimodal_prompt(texts, target_lang=resolved_target)
        preferences = "\n\n".join(part for part in (self.gemma_prompt, dictionary_hint) if part)
        prompt = f"{preferences}\n\n{base_prompt}" if preferences else base_prompt
        evidence = self._knowledge_evidence_for_texts(texts, max_chars=2_400)
        prompt = self._prepend_knowledge_evidence(prompt, evidence)
        payload = self._build_chat_payload(
            prompt=prompt,
            image_parts=image_parts,
            response_format="json_object",
            max_tokens=1024,
        )
        try:
            raw_text = self._request_chat_completion(payload)
        except error.HTTPError as exc:
            # llama-server builds without JSON response-format support still accept the same multimodal request as text.
            if exc.code != 400:
                raise
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            body_lower = body.lower()
            format_error = not body or any(
                marker in body_lower
                for marker in ("response format", "json_object", "structured output", "json mode")
            )
            if not format_error:
                raise
            payload["response_format"] = {"type": "text"}
            raw_text = self._request_chat_completion(payload)
        translated = self._parse_segmented_response(raw_text, len(texts))
        return [TranslationResult(text=item, provider=self.name, model=self.model_name, raw_text=raw_text) for item in translated]

    def interpret_regions(
        self,
        image_parts: Sequence[dict[str, Any]],
        hints: Sequence[dict[str, Any]],
        *,
        image_width: int,
        image_height: int,
        target_lang: str | None = None,
        cancel_predicate=None,
    ) -> list[VisionRegionResult]:
        if not self.available():
            raise ValueError("local_multimodal_unavailable")
        if not image_parts:
            raise ValueError("missing_image_context")
        if not hints:
            raise ValueError("missing_region_hints")

        resolved_target = target_lang or self.target_lang
        hint_texts = tuple(str(hint.get("text") or "") for hint in hints)
        dictionary_hint = build_dictionary_prompt_hint(hint_texts, self._dictionary)
        evidence = self._knowledge_evidence_for_texts(hint_texts, max_chars=1_800)
        knowledge_context = "  ".join(
            part for part in (dictionary_hint, evidence) if part
        )
        prompt = build_region_vision_prompt(
            hints,
            image_width=image_width,
            image_height=image_height,
            target_lang=resolved_target,
            knowledge_context=knowledge_context,
        )
        allowed_ids = [hint["id"] for hint in hints]
        output_token_budget = min(2048, max(768, len(hints) * 256 + 256))
        payload = self._build_chat_payload(
            prompt=prompt,
            image_parts=image_parts,
            response_format="json_object",
            max_tokens=output_token_budget,
        )
        request_kwargs = (
            {"cancel_predicate": cancel_predicate}
            if cancel_predicate is not None
            else {}
        )
        try:
            raw_text = self._request_chat_completion(payload, **request_kwargs)
        except error.HTTPError as exc:
            if exc.code != 400:
                raise
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            body_lower = body.lower()
            format_error = not body or any(
                marker in body_lower
                for marker in (
                    "response format",
                    "json_object",
                    "structured output",
                    "json mode",
                )
            )
            if not format_error:
                raise
            payload["response_format"] = {"type": "text"}
            raw_text = self._request_chat_completion(payload, **request_kwargs)
        results = parse_region_vision_response(
            raw_text,
            allowed_ids=allowed_ids,
        )
        if not results:
            raise ValueError("empty_region_vision_response")
        return results

    @staticmethod
    def _has_degenerate_repetition(text: str) -> bool:
        lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
        if len(lines) >= 8:
            counts = Counter(lines)
            most_common = max(counts.values(), default=0)
            if most_common >= 4 and (len(counts) / len(lines)) < 0.45:
                return True

        compact = re.sub(r"\s+", "", str(text or ""))
        max_unit = min(32, len(compact) // 4)
        for unit_size in range(1, max_unit + 1):
            if len(compact) % unit_size:
                continue
            repeats = len(compact) // unit_size
            unit = compact[:unit_size]
            if repeats >= 4 and unit * repeats == compact:
                return True
        return False

    def _parse_transcription_response(self, raw_text: str) -> str:
        transcription = clean_model_output_multiline(raw_text).strip()
        if not transcription:
            raise ValueError("empty_local_multimodal_ocr_response")
        if self._has_degenerate_repetition(transcription):
            raise ValueError("degenerate_local_multimodal_ocr_response")
        return transcription

    def transcribe_screenshot(
        self,
        image_parts: Sequence[dict[str, Any]],
        *,
        source_text_hint: str | None = None,
        ocr_prompt: str | None = None,
    ) -> TranslationResult:
        if not self.available():
            raise ValueError("local_multimodal_unavailable")
        if not image_parts:
            raise ValueError("missing_image_context")
        prompt = (ocr_prompt or "").strip() or LOCAL_MULTIMODAL_DEFAULT_OCR_PROMPT
        if source_text_hint:
            prompt += (
                "\n\nThe OCR hint below may contain recognition errors. "
                "Use the image as the source of truth and return one final transcription."
                f"\n\nOCR hint:\n{source_text_hint[:1200]}"
            )
        payload = self._build_chat_payload(
            prompt=prompt,
            image_parts=image_parts,
            response_format="text",
            max_tokens=LOCAL_MULTIMODAL_OCR_MAX_TOKENS,
            temperature=LOCAL_MULTIMODAL_OCR_TEMPERATURE,
            repeat_penalty=LOCAL_MULTIMODAL_OCR_REPEAT_PENALTY,
        )
        try:
            raw_text = self._request_chat_completion(payload)
        except ValueError as exc:
            if str(exc) != "truncated_local_multimodal_response":
                raise
            retry_payload = dict(payload)
            retry_payload["max_tokens"] = LOCAL_MULTIMODAL_OCR_RETRY_MAX_TOKENS
            raw_text = self._request_chat_completion(retry_payload)
        return TranslationResult(text=self._parse_transcription_response(raw_text), provider=self.name, model=self.model_name, raw_text=raw_text)

    def translate_screenshot(self, image_parts: Sequence[dict[str, Any]], *, target_lang: str | None = None, source_text_hint: str | None = None, debug_log=None) -> TranslationResult:
        if not self.available():
            raise ValueError("local_multimodal_unavailable")
        if not image_parts:
            raise ValueError("missing_image_context")
        resolved_target = target_lang or self.target_lang
        dictionary_hint = build_dictionary_prompt_hint(source_text_hint or "", self._dictionary)
        custom_prompt = dictionary_hint
        if not source_text_hint:
            custom_prompt = (
                "Use the attached image as the only source of truth. "
                "Inspect it directly and translate every readable text line in the image. "
                "Do not wait for an OCR hint, and do not describe the image. "
                "Return only the translation."
            )
        prompt = build_screenshot_prompt_with_override(
            source_text_hint,
            None,
            custom_prompt=custom_prompt,
            target_lang=resolved_target,
        )
        evidence = self._knowledge_evidence_for_texts((source_text_hint or "",), max_chars=1_800)
        prompt = self._prepend_knowledge_evidence(prompt, evidence)
        raw_text = self._request_chat_completion(
            self._build_chat_payload(prompt=prompt, image_parts=image_parts, response_format="text", max_tokens=1024)
        )
        translated = clean_screenshot_translation_output(
            raw_text, target_lang=resolved_target
        )
        if not translated:
            raise ValueError("empty_local_multimodal_screenshot_response")
        return TranslationResult(text=translated, provider=self.name, model=self.model_name, raw_text=raw_text)
