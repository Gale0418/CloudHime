from __future__ import annotations

import math
import json
from threading import Event, Thread

import pytest
import requests
from deep_translator.exceptions import RequestError, TooManyRequests, TranslationNotFound
from translation_orchestrator import TranslationCancelled

import google_translation_transport as transport


class FakeResponse:
    def __init__(self, status_code=200, chunks=(), encoding="utf-8", headers=None):
        self.status_code = status_code
        self.chunks = chunks
        self.encoding = encoding
        self.headers = headers or {}
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.closed = True

    def iter_content(self, chunk_size):
        assert chunk_size == transport.READ_CHUNK_BYTES
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def json_response(*texts):
    return json.dumps(
        [[[text, "source"] for text in texts]], ensure_ascii=False
    ).encode("utf-8")


@pytest.fixture(autouse=True)
def reset_global_cooldown():
    with transport._cooldown_lock:
        transport._cooldown_until = 0.0
    with transport._request_gate:
        transport._request_active = False
        transport._request_waiters.clear()
    yield
    with transport._cooldown_lock:
        transport._cooldown_until = 0.0
    with transport._request_gate:
        assert transport._request_active is False
        assert not transport._request_waiters


def test_success_uses_bounded_stream_and_closes_response(monkeypatch):
    response = FakeResponse(chunks=[json_response("你好")])
    calls = []

    def get(*args, **kwargs):
        calls.append((args, kwargs))
        return response

    monkeypatch.setattr(transport.requests, "get", get)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    assert translator.translate("hello") == "你好"
    assert calls[0][0][0] == transport.TRANSLATE_API_URL
    assert calls[0][1]["params"] == {
        "client": "gtx",
        "sl": "en",
        "tl": "zh-TW",
        "dt": "t",
        "q": "hello",
    }
    assert calls[0][1]["timeout"] == (5, 20)
    assert calls[0][1]["stream"] is True
    assert calls[0][1]["allow_redirects"] is False
    assert response.closed


def test_429_closes_response_before_raising(monkeypatch):
    response = FakeResponse(status_code=429)
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(TooManyRequests):
        translator.translate("hello")
    assert response.closed


@pytest.mark.parametrize(
    ("status_code", "headers", "category"),
    [
        (429, {"Retry-After": "120", "X-Diagnostic-Secret": "header-secret"}, "http_429"),
        (
            302,
            {
                "Location": "https://www.google.com/sorry/index?secret=location-secret",
                "X-Diagnostic-Secret": "header-secret",
            },
            "traffic_challenge_redirect",
        ),
    ],
)
def test_remote_rate_limit_diagnostics_are_classified_and_redacted(
    monkeypatch, caplog, status_code, headers, category
):
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    response = FakeResponse(
        status_code=status_code,
        headers=headers,
        chunks=[b"response-body-secret"],
    )
    calls = []
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *args, **kwargs: calls.append((args, kwargs)) or response,
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    sensitive_text = "source-text-secret"

    with caplog.at_level("INFO", logger="CloudHime"):
        with pytest.raises(TooManyRequests):
            translator.translate(sensitive_text)

    assert len(calls) == 1
    assert calls[0][1]["allow_redirects"] is False
    assert response.closed
    assert f"category={category}" in caplog.text
    assert f"status={status_code}" in caplog.text
    expected_cooldown = 120 if status_code == 429 else 60
    assert f"cooldown_seconds={expected_cooldown}" in caplog.text
    for secret in (
        sensitive_text,
        "location-secret",
        "header-secret",
        "response-body-secret",
        transport.TRANSLATE_API_URL,
    ):
        assert secret not in caplog.text
    assert transport._cooldown_until == 100.0 + (120.0 if status_code == 429 else 60.0)


def test_local_cooldown_diagnostic_reports_only_bounded_remaining_seconds(
    monkeypatch, caplog
):
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    with transport._cooldown_lock:
        transport._cooldown_until = 100.0 + float("inf")
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_args, **_kwargs: pytest.fail("local cooldown must not dispatch HTTP"),
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with caplog.at_level("INFO", logger="CloudHime"):
        with pytest.raises(TooManyRequests):
            translator.translate("private-source-text")

    assert "category=local_cooldown" in caplog.text
    assert "cooldown_remaining_seconds=86400" in caplog.text
    assert "inf" not in caplog.text
    assert "private-source-text" not in caplog.text


def test_queued_requests_observe_429_before_dispatch(monkeypatch):
    entered_request = Event()
    release_request = Event()
    calls = []
    errors = []

    class Blocking429Response(FakeResponse):
        def __enter__(self):
            entered_request.set()
            assert release_request.wait(timeout=2)
            return self

    response = Blocking429Response(status_code=429)
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_args, **_kwargs: calls.append(True) or response,
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    def translate():
        try:
            translator.translate("hello")
        except TooManyRequests as exc:
            errors.append(exc)

    first = Thread(target=translate)
    second = Thread(target=translate)
    third = Thread(target=translate)
    first.start()
    assert entered_request.wait(timeout=2)
    second.start()
    third.start()
    with transport._request_gate:
        assert transport._request_gate.wait_for(
            lambda: len(transport._request_waiters) == 2, timeout=2
        )

    release_request.set()
    first.join(timeout=2)
    second.join(timeout=2)
    third.join(timeout=2)

    assert all(not thread.is_alive() for thread in (first, second, third))
    assert len(calls) == 1
    assert len(errors) == 3
    assert all(isinstance(error, TooManyRequests) for error in errors)
    assert response.closed


def test_queue_full_and_timeout_are_local_busy_errors(monkeypatch):
    entered_request = Event()
    release_request = Event()
    calls = []

    class BlockingResponse(FakeResponse):
        def __enter__(self):
            entered_request.set()
            assert release_request.wait(timeout=2)
            return self

    response = BlockingResponse(chunks=[json_response("你好")])
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_args, **_kwargs: calls.append(True) or response,
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    first_result = []
    first = Thread(target=lambda: first_result.append(translator.translate("first")))
    first.start()
    assert entered_request.wait(timeout=2)

    monkeypatch.setattr(transport, "MAX_QUEUED_REQUESTS", 0)
    with pytest.raises(transport.GoogleTranslationQueueBusyError, match="queue is full") as full:
        translator.translate("queued")
    assert isinstance(full.value, RequestError)
    assert not isinstance(full.value, TooManyRequests)

    monkeypatch.setattr(transport, "MAX_QUEUED_REQUESTS", 8)
    monkeypatch.setattr(transport, "MAX_REQUEST_QUEUE_WAIT_SECONDS", 0.0)
    with pytest.raises(transport.GoogleTranslationQueueBusyError, match="wait timed out") as timeout:
        translator.translate("timed out")
    assert not isinstance(timeout.value, TooManyRequests)

    release_request.set()
    first.join(timeout=2)
    assert not first.is_alive()
    assert first_result == ["你好"]
    assert len(calls) == 1
    assert response.closed


def test_waiter_woken_after_deadline_does_not_dispatch(monkeypatch):
    entered_request = Event()
    release_request = Event()
    waiter_done = Event()
    calls = []
    waiter_errors = []
    fake_now = [100.0]

    class BlockingResponse(FakeResponse):
        def __enter__(self):
            entered_request.set()
            assert release_request.wait(timeout=2)
            return self

    response = BlockingResponse(chunks=[json_response("active translated")])
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_args, **_kwargs: calls.append(True) or response,
    )
    monkeypatch.setattr(transport, "MAX_REQUEST_QUEUE_WAIT_SECONDS", 1.0)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    first = Thread(target=lambda: translator.translate("active"))

    def queued_translate():
        try:
            translator.translate("expired")
        except Exception as exc:
            waiter_errors.append(exc)
        finally:
            waiter_done.set()

    waiter = Thread(target=queued_translate)
    first.start()
    assert entered_request.wait(timeout=2)
    monkeypatch.setattr(transport.time, "monotonic", lambda: fake_now[0])
    waiter.start()
    with transport._request_gate:
        assert transport._request_gate.wait_for(
            lambda: len(transport._request_waiters) == 1, timeout=2
        )

    # The active request completes only after the queued caller's deadline.
    fake_now[0] = 102.0
    release_request.set()
    assert waiter_done.wait(timeout=2)
    first.join(timeout=2)
    waiter.join(timeout=2)

    assert not first.is_alive()
    assert not waiter.is_alive()
    assert len(calls) == 1
    assert len(waiter_errors) == 1
    assert isinstance(waiter_errors[0], transport.GoogleTranslationQueueBusyError)
    assert "wait timed out" in str(waiter_errors[0])
    assert response.closed


def test_cancelled_waiter_is_removed_and_never_dispatched(monkeypatch):
    entered_request = Event()
    release_request = Event()
    cancelled = Event()
    waiter_done = Event()
    calls = []
    waiter_errors = []

    class BlockingResponse(FakeResponse):
        def __enter__(self):
            entered_request.set()
            assert release_request.wait(timeout=2)
            return self

    response = BlockingResponse(chunks=[json_response("你好")])
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_args, **_kwargs: calls.append(True) or response,
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    translator.set_cancellation_checker(cancelled.is_set)
    holder = transport.GoogleTranslator(source="en", target="zh-TW")
    first = Thread(target=lambda: holder.translate("first"))

    def wait_for_translation():
        try:
            translator.translate("cancel me")
        except TranslationCancelled as exc:
            waiter_errors.append(exc)
        finally:
            waiter_done.set()

    waiter = Thread(target=wait_for_translation)
    first.start()
    assert entered_request.wait(timeout=2)
    waiter.start()
    with transport._request_gate:
        assert transport._request_gate.wait_for(
            lambda: len(transport._request_waiters) == 1, timeout=2
        )
    cancelled.set()
    assert waiter_done.wait(timeout=2)
    with transport._request_gate:
        assert not transport._request_waiters
    release_request.set()
    first.join(timeout=2)
    waiter.join(timeout=2)

    assert not first.is_alive()
    assert not waiter.is_alive()
    assert len(calls) == 1
    assert len(waiter_errors) == 1
    assert isinstance(waiter_errors[0], TranslationCancelled)
    assert response.closed


def test_cancellation_after_slot_acquisition_prevents_dispatch(monkeypatch):
    cancelled = Event()
    monotonic_calls = [0]
    calls = []

    def fake_monotonic():
        monotonic_calls[0] += 1
        if monotonic_calls[0] == 2:
            cancelled.set()
        return 100.0

    monkeypatch.setattr(transport.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_args, **_kwargs: calls.append(True)
        or pytest.fail("cancelled request must not be dispatched"),
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    translator.set_cancellation_checker(cancelled.is_set)

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        translator.translate("cancel before dispatch")

    assert calls == []


def test_concurrent_translate_calls_keep_cancellation_checkers_independent(monkeypatch):
    cancel_first = Event()
    cancel_second = Event()
    first_chunk_ready = Event()
    release_first_chunk = Event()
    calls = []
    results = []
    errors = []

    class BlockingResponse(FakeResponse):
        def iter_content(self, chunk_size):
            assert chunk_size == transport.READ_CHUNK_BYTES
            first_chunk_ready.set()
            assert release_first_chunk.wait(timeout=2)
            yield json_response("cancelled first")

    responses = [
        BlockingResponse(),
        FakeResponse(chunks=[json_response("second survives")]),
    ]

    def get(*_args, **_kwargs):
        calls.append(True)
        return responses.pop(0)

    monkeypatch.setattr(transport.requests, "get", get)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    def translate(text, checker):
        try:
            results.append(
                translator.translate(text, cancellation_checker=checker)
            )
        except BaseException as exc:
            errors.append(exc)

    first = Thread(target=translate, args=("first", cancel_first.is_set))
    second = Thread(target=translate, args=("second", cancel_second.is_set))
    first.start()
    assert first_chunk_ready.wait(timeout=2)
    second.start()
    with transport._request_gate:
        assert transport._request_gate.wait_for(
            lambda: len(transport._request_waiters) == 1, timeout=2
        )

    cancel_first.set()
    release_first_chunk.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert len(calls) == 2
    assert len(errors) == 1
    assert isinstance(errors[0], TranslationCancelled)
    assert results == ["second survives"]
    with transport._request_gate:
        assert transport._request_active is False
        assert not transport._request_waiters


@pytest.mark.parametrize("cancel_after_chunk", [True, False])
def test_cancellation_while_reading_closes_response_releases_slot_and_allows_next_request(
    monkeypatch, cancel_after_chunk
):
    cancelled = Event()
    responses = []
    calls = []

    class CancellingResponse(FakeResponse):
        def iter_content(self, chunk_size):
            assert chunk_size == transport.READ_CHUNK_BYTES
            cancelled.set()
            if cancel_after_chunk:
                yield json_response("should not be parsed")

    cancelled_response = CancellingResponse()
    successful_response = FakeResponse(chunks=[json_response("後續成功")])
    responses.extend([cancelled_response, successful_response])

    def get(*_args, **_kwargs):
        calls.append(True)
        return responses.pop(0)

    monkeypatch.setattr(transport.requests, "get", get)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    translator.set_cancellation_checker(cancelled.is_set)

    with pytest.raises(TranslationCancelled, match="translation_cancelled"):
        translator.translate("cancel during response")

    assert cancelled_response.closed
    with transport._request_gate:
        assert transport._request_active is False
        assert not transport._request_waiters

    cancelled.clear()
    assert translator.translate("next request") == "後續成功"
    assert successful_response.closed
    assert len(calls) == 2


def test_request_slot_releases_after_transport_exception(monkeypatch):
    calls = []

    def get(*_args, **_kwargs):
        calls.append(True)
        if len(calls) == 1:
            raise requests.exceptions.ConnectionError("offline")
        return FakeResponse(chunks=[json_response("你好")])

    monkeypatch.setattr(transport.requests, "get", get)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(requests.exceptions.ConnectionError):
        translator.translate("first")
    assert translator.translate("second") == "你好"
    assert len(calls) == 2


@pytest.mark.parametrize("location", [
    "https://www.google.com/sorry/index?continue=ignored",
    "/sorry/index",
])
def test_google_traffic_challenge_starts_cooldown_without_following(monkeypatch, location):
    response = FakeResponse(status_code=302, headers={"Location": location})
    calls = []

    def get(*args, **kwargs):
        calls.append(kwargs)
        return response

    monkeypatch.setattr(transport.requests, "get", get)
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(TooManyRequests):
        translator.translate("hello")
    with pytest.raises(TooManyRequests):
        translator.translate("hello again")
    assert len(calls) == 1
    assert calls[0]["allow_redirects"] is False
    assert response.closed
    assert transport._cooldown_until == 160.0


@pytest.mark.parametrize("location", [
    "https://example.com/sorry/index",
    "https://www.google.com/other",
    "http://www.google.com/sorry/index",
])
def test_other_redirects_are_rejected_without_starting_cooldown(monkeypatch, location):
    response = FakeResponse(status_code=302, headers={"Location": location})
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(RequestError):
        translator.translate("hello")
    assert response.closed
    assert transport._cooldown_until == 0.0


def test_non_200_closes_response_before_raising(monkeypatch):
    response = FakeResponse(status_code=503)
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(RequestError):
        translator.translate("hello")
    assert response.closed


def test_read_timeout_closes_response(monkeypatch):
    response = FakeResponse(chunks=[requests.exceptions.ReadTimeout("slow read")])
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(requests.exceptions.ReadTimeout):
        translator.translate("hello")
    assert response.closed


def test_invalid_json_raises_and_closes(monkeypatch):
    response = FakeResponse(chunks=[b"not-json"])
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(RequestError, match="invalid JSON"):
        translator.translate("hello")
    assert response.closed


def test_response_size_limit_closes(monkeypatch):
    response = FakeResponse(chunks=[b"x" * (transport.MAX_RESPONSE_BYTES + 1)])
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(transport.GoogleTranslationResponseLimitError):
        translator.translate("hello")
    assert response.closed


def test_elapsed_budget_closes_empty_slow_response(monkeypatch):
    response = FakeResponse(chunks=[])
    times = iter([0.0, 0.0, transport.MAX_ELAPSED_SECONDS + 0.1])
    monkeypatch.setattr(transport.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(RequestError, match="elapsed-time budget"):
        translator.translate("hello")
    assert response.closed


def test_429_cooldown_is_shared_by_instances_and_expires(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    responses = [FakeResponse(status_code=429, headers={"Retry-After": "120"})]
    calls = []

    def get(*_args, **_kwargs):
        calls.append(True)
        return responses.pop(0)

    monkeypatch.setattr(transport.requests, "get", get)
    first = transport.GoogleTranslator(source="en", target="zh-TW")
    second = transport.GoogleTranslator(source="en", target="ja")

    with pytest.raises(TooManyRequests):
        first.translate("hello")
    with pytest.raises(TooManyRequests):
        second.translate("hello")
    assert len(calls) == 1

    now[0] = 220.0
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_a, **_kw: FakeResponse(chunks=[json_response("你好")]),
    )
    assert second.translate("hello") == "你好"


@pytest.mark.parametrize(
    ("retry_after", "expected_delay"),
    [
        ("15", 15.0),
        ("Mon, 05 Oct 2026 00:00:30 GMT", 30.0),
        ("0", 0.0),
        ("Sun, 04 Oct 2026 00:00:00 GMT", 0.0),
        ("not a date", transport.DEFAULT_429_COOLDOWN_SECONDS),
        ("١٥", transport.DEFAULT_429_COOLDOWN_SECONDS),
    ],
)
def test_retry_after_parsing_and_invalid_fallback(monkeypatch, retry_after, expected_delay):
    now = [100.0]
    wall = 1791158400.0  # 2026-10-05 00:00:00 UTC
    monkeypatch.setattr(transport.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(transport.time, "time", lambda: wall)
    response = FakeResponse(status_code=429, headers={"Retry-After": retry_after})
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(TooManyRequests):
        translator.translate("hello")
    assert response.closed
    assert transport._cooldown_until == pytest.approx(
        100.0 + max(transport.DEFAULT_429_COOLDOWN_SECONDS, expected_delay)
    )


def test_429_without_retry_after_uses_default_cooldown(monkeypatch):
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    response = FakeResponse(status_code=429)
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(TooManyRequests):
        translator.translate("hello")
    assert transport._cooldown_until == 100.0 + transport.DEFAULT_429_COOLDOWN_SECONDS


def test_cooldown_does_not_block_same_source_shortcut(monkeypatch):
    with transport._cooldown_lock:
        transport._cooldown_until = 200.0
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_a, **_kw: pytest.fail("same-source translation must not perform HTTP"),
    )
    translator = transport.GoogleTranslator(source="en", target="en")

    assert translator.translate("hello") == "hello"


def test_start_cooldown_never_shortens_existing_deadline():
    transport._start_cooldown(120.0, 100.0)
    transport._start_cooldown(60.0, 110.0)

    assert transport._cooldown_until == 220.0


def test_503_does_not_start_cooldown(monkeypatch):
    response = FakeResponse(status_code=503)
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(RequestError):
        translator.translate("hello")
    assert response.closed
    assert transport._cooldown_until == 0.0


def test_unrepresentable_retry_after_is_not_shortened():
    assert math.isinf(transport._retry_after_seconds("9" * 5000, 0.0))


@pytest.mark.parametrize(
    ("deadline", "expected"),
    [
        (100.0, 0),
        (101.01, 2),
        (100.0 + transport.MAX_DISPLAY_COOLDOWN_SECONDS, transport.MAX_DISPLAY_COOLDOWN_SECONDS),
        (100.0 + transport.MAX_DISPLAY_COOLDOWN_SECONDS + 0.01, None),
        (float("inf"), None),
    ],
)
def test_public_cooldown_snapshot_is_bounded_and_rounded_up(
    monkeypatch, deadline, expected
):
    monkeypatch.setattr(transport.time, "monotonic", lambda: 100.0)
    with transport._cooldown_lock:
        transport._cooldown_until = deadline

    assert transport.google_cooldown_remaining_seconds() == expected


def test_same_source_short_circuits_http(monkeypatch):
    def unexpected_get(*_args, **_kwargs):
        pytest.fail("same-source translation must not perform HTTP")

    monkeypatch.setattr(transport.requests, "get", unexpected_get)
    translator = transport.GoogleTranslator(source="en", target="en")

    assert translator.translate("  hello  ") == "hello"


def test_empty_input_short_circuits_http(monkeypatch):
    monkeypatch.setattr(
        transport.requests,
        "get",
        lambda *_a, **_kw: pytest.fail("empty translation must not perform HTTP"),
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    assert translator.translate("  ") == ""


def test_input_limit_is_explicit_and_does_not_dispatch_http(monkeypatch):
    calls = []

    def get(*_a, **_kw):
        calls.append(True)
        return FakeResponse(chunks=[json_response("translated")])

    monkeypatch.setattr(
        transport.requests,
        "get",
        get,
    )
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    assert translator.translate("x" * 4999) == "translated"
    with pytest.raises(transport.GoogleTranslationInputLimitError):
        translator.translate("x" * 5000)
    assert calls == [True]


def test_multipart_translation_preserves_newlines(monkeypatch):
    response = FakeResponse(chunks=[json_response("第一段\n", " 第二段")])
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    assert translator.translate("hello") == "第一段\n 第二段"
    assert response.closed


def test_unchanged_punctuation_returns_text_without_retry(monkeypatch):
    response = FakeResponse(chunks=[json_response("...")])
    calls = []

    def get(*_args, **_kwargs):
        calls.append(True)
        return response

    monkeypatch.setattr(transport.requests, "get", get)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")
    assert translator.translate(" ... ") == "..."
    assert calls == [True]
    assert response.closed


@pytest.mark.parametrize(
    ("body", "error"),
    [
        (b"{}", RequestError),
        (b"[]", RequestError),
        (b"[{}]", RequestError),
        (b"[[]]", TranslationNotFound),
        (b"[[null]]", RequestError),
        (b"[[[]]]", RequestError),
        (b"[[[null]]]", RequestError),
        (b'[[["ok"], [null]]]', RequestError),
        (b'[[[""]]]', TranslationNotFound),
        (b'[[["  \\n  "]]]', TranslationNotFound),
    ],
)
def test_invalid_json_structure_or_empty_translation_raises(monkeypatch, body, error):
    response = FakeResponse(chunks=[body])
    monkeypatch.setattr(transport.requests, "get", lambda *_a, **_kw: response)
    translator = transport.GoogleTranslator(source="en", target="zh-TW")

    with pytest.raises(error):
        translator.translate("hello")
    assert response.closed
