"""Bounded HTTP transport for Google's public JSON translation endpoint."""

from __future__ import annotations

import json
import math
import time
from collections import deque
from contextlib import contextmanager
from datetime import timezone
from email.utils import parsedate_to_datetime
from threading import Condition, Lock
from typing import Callable, List, Optional
from urllib.parse import urljoin, urlsplit

import requests
from deep_translator import GoogleTranslator as _DeepTranslatorGoogleTranslator
from deep_translator.exceptions import RequestError, TooManyRequests, TranslationNotFound
from deep_translator.validate import is_empty, is_input_valid, request_failed
from translation_orchestrator import TranslationCancelled
from cloudhime_logging import logger


REQUEST_TIMEOUT = (5, 20)
TRANSLATE_API_URL = "https://translate.googleapis.com/translate_a/single"
MAX_RESPONSE_BYTES = 1024 * 1024
GOOGLE_MAX_INPUT_CHARS = 4999
# Preserve the earlier constant for callers that inspect this transport.
MAX_HTML_BYTES = MAX_RESPONSE_BYTES
# This threshold is checked when a chunk is returned; it is not a hard
# deadline because requests may block in DNS or an individual socket read.
MAX_ELAPSED_SECONDS = 30.0
READ_CHUNK_BYTES = 8192
DEFAULT_429_COOLDOWN_SECONDS = 60
MAX_QUEUED_REQUESTS = 8
MAX_REQUEST_QUEUE_WAIT_SECONDS = 30.0
REQUEST_QUEUE_CANCEL_POLL_SECONDS = 0.05
MAX_DIAGNOSTIC_SECONDS = 86400
MAX_DISPLAY_COOLDOWN_SECONDS = 86400
_USE_CONFIGURED_CANCELLATION_CHECKER = object()
_cooldown_lock = Lock()
_cooldown_until = 0.0
_request_gate = Condition(Lock())
_request_active = False
_request_waiters = deque()


def _retry_after_seconds(value: Optional[str], wall_time: float) -> Optional[float]:
    """Parse Retry-After as delay-seconds or an HTTP date."""
    if value is None:
        return None

    value = value.strip()
    if value.isascii() and value.isdigit():
        try:
            return float(int(value))
        except (ValueError, OverflowError):
            # A syntactically valid but unrepresentably large delay must not
            # be shortened to the fallback and retried before Google's limit.
            return float("inf")

    try:
        retry_at = parsedate_to_datetime(value)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0.0, retry_at.timestamp() - wall_time)
    except (TypeError, ValueError, OverflowError):
        return None


def _cooldown_remaining(now: float) -> float:
    with _cooldown_lock:
        return max(0.0, _cooldown_until - now)


def google_cooldown_remaining_seconds() -> Optional[int]:
    """Return a bounded same-process cooldown snapshot, or None if unknown."""
    with _cooldown_lock:
        remaining = _cooldown_until - time.monotonic()
    if remaining <= 0:
        return 0
    if not math.isfinite(remaining) or remaining > MAX_DISPLAY_COOLDOWN_SECONDS:
        return None
    return math.ceil(remaining)


def _start_cooldown(seconds: float, now: float) -> None:
    global _cooldown_until
    with _cooldown_lock:
        # Concurrent 429 responses must never shorten an existing cooldown.
        _cooldown_until = max(_cooldown_until, now + seconds)


def _diagnostic_seconds(seconds: float) -> int:
    """Return a finite, bounded integer for privacy-safe diagnostics."""
    if not seconds > 0:
        return 0
    if seconds >= MAX_DIAGNOSTIC_SECONDS:
        return MAX_DIAGNOSTIC_SECONDS
    return min(int(seconds), MAX_DIAGNOSTIC_SECONDS)


@contextmanager
def _serialized_request_slot(cancelled: Optional[Callable[[], bool]] = None):
    """Serialize endpoint traffic with a bounded, cancellable FIFO queue."""
    global _request_active
    if cancelled is not None and cancelled():
        raise TranslationCancelled()

    ticket = object()
    queued = False
    queue_full = False
    with _request_gate:
        if _request_active or _request_waiters:
            if len(_request_waiters) >= MAX_QUEUED_REQUESTS:
                queue_full = True
            else:
                _request_waiters.append(ticket)
                queued = True
        else:
            _request_active = True

    if queue_full:
        if cancelled is not None and cancelled():
            raise TranslationCancelled()
        raise GoogleTranslationQueueBusyError(
            "Google Translate local request queue is full; request was not sent"
        )

    if queued:
        deadline = time.monotonic() + MAX_REQUEST_QUEUE_WAIT_SECONDS
        try:
            while True:
                # Run application cancellation callbacks outside the gate lock:
                # scan state may acquire its own lock and must not invert locks.
                if cancelled is not None and cancelled():
                    raise TranslationCancelled()
                timed_out = False
                with _request_gate:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                    elif not _request_active and _request_waiters[0] is ticket:
                        _request_waiters.popleft()
                        _request_active = True
                        break
                    else:
                        _request_gate.wait(
                            min(remaining, REQUEST_QUEUE_CANCEL_POLL_SECONDS)
                        )
                if timed_out:
                    if cancelled is not None and cancelled():
                        raise TranslationCancelled()
                    raise GoogleTranslationQueueBusyError(
                        "Google Translate local request queue wait timed out; request was not sent"
                    )
        except BaseException:
            with _request_gate:
                if ticket in _request_waiters:
                    _request_waiters.remove(ticket)
                    _request_gate.notify_all()
            raise

    try:
        if cancelled is not None and cancelled():
            raise TranslationCancelled()
        cooldown_remaining = _cooldown_remaining(time.monotonic())
        if cooldown_remaining > 0:
            logger.info(
                "Google Translate rate limit category=local_cooldown cooldown_remaining_seconds=%d",
                _diagnostic_seconds(cooldown_remaining),
            )
            raise TooManyRequests()
        yield
    finally:
        with _request_gate:
            _request_active = False
            _request_gate.notify_all()


def _is_google_traffic_challenge(location: Optional[str]) -> bool:
    """Recognize a Google traffic challenge without following the redirect."""
    if not isinstance(location, str) or not location:
        return False
    try:
        target = urlsplit(urljoin(TRANSLATE_API_URL, location))
        return (
            target.scheme == "https"
            and target.hostname in {"google.com", "www.google.com", "translate.googleapis.com"}
            and target.path.startswith("/sorry/")
        )
    except ValueError:
        return False


class GoogleTranslationResponseLimitError(RequestError):
    """Raised when Google returns a response beyond the configured budget."""


class GoogleTranslationInputLimitError(RequestError):
    """Raised when a single Google request exceeds its character budget."""


class GoogleTranslationQueueBusyError(RequestError):
    """Raised when local request contention prevents dispatch to Google."""


class GoogleTranslator(_DeepTranslatorGoogleTranslator):
    """Google JSON translator with scoped time, size, and cleanup bounds."""

    def __init__(
        self,
        source: str = "auto",
        target: str = "en",
        proxies: Optional[dict] = None,
        **kwargs,
    ) -> None:
        self.proxies = proxies
        self._cancellation_checker: Optional[Callable[[], bool]] = None
        super().__init__(source=source, target=target, proxies=proxies, **kwargs)
        self._base_url = TRANSLATE_API_URL

    def set_cancellation_checker(
        self, checker: Optional[Callable[[], bool]]
    ) -> None:
        self._cancellation_checker = checker

    def translate(
        self,
        text: str,
        *,
        cancellation_checker=_USE_CONFIGURED_CANCELLATION_CHECKER,
        **kwargs,
    ) -> str:
        checker = (
            self._cancellation_checker
            if cancellation_checker is _USE_CONFIGURED_CANCELLATION_CHECKER
            else cancellation_checker
        )
        if isinstance(text, str) and len(text) > GOOGLE_MAX_INPUT_CHARS:
            raise GoogleTranslationInputLimitError("Google Translate input exceeded 4999 characters")
        if is_input_valid(text, max_chars=5000):
            text = text.strip()
            if self._same_source_target() or is_empty(text):
                return text

            params = {
                "client": "gtx",
                "sl": self._source,
                "tl": self._target,
                "dt": "t",
                "q": text,
            }

            with _serialized_request_slot(checker):
                started = time.monotonic()
                if (
                    checker is not None
                    and checker()
                ):
                    raise TranslationCancelled()
                with requests.get(
                    self._base_url,
                    params=params,
                    proxies=self.proxies,
                    timeout=REQUEST_TIMEOUT,
                    stream=True,
                    allow_redirects=False,
                ) as response:
                    is_http_429 = response.status_code == 429
                    is_traffic_challenge = (
                        response.status_code in {301, 302, 303, 307, 308}
                        and _is_google_traffic_challenge(response.headers.get("Location"))
                    )
                    if is_http_429 or is_traffic_challenge:
                        wall_time = time.time()
                        delay = _retry_after_seconds(
                            response.headers.get("Retry-After"), wall_time
                        )
                        if delay is None:
                            delay = DEFAULT_429_COOLDOWN_SECONDS
                        else:
                            delay = max(DEFAULT_429_COOLDOWN_SECONDS, delay)
                        _start_cooldown(delay, time.monotonic())
                        category = "http_429" if is_http_429 else "traffic_challenge_redirect"
                        logger.info(
                            "Google Translate rate limit category=%s status=%d cooldown_seconds=%d",
                            category,
                            response.status_code,
                            _diagnostic_seconds(delay),
                        )
                        raise TooManyRequests()
                    if request_failed(status_code=response.status_code):
                        raise RequestError()

                    body = bytearray()
                    for chunk in response.iter_content(chunk_size=READ_CHUNK_BYTES):
                        if (
                            checker is not None
                            and checker()
                        ):
                            raise TranslationCancelled()
                        if time.monotonic() - started > MAX_ELAPSED_SECONDS:
                            raise RequestError("Google Translate response exceeded elapsed-time budget")
                        if not chunk:
                            continue
                        if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                            raise GoogleTranslationResponseLimitError(
                                "Google Translate response exceeded 1 MiB"
                            )
                        body.extend(chunk)

                    # Check once more after iteration so cancellation during a
                    # final/empty read prevents JSON parsing and cache updates.
                    if (
                        checker is not None
                        and checker()
                    ):
                        raise TranslationCancelled()
                    if time.monotonic() - started > MAX_ELAPSED_SECONDS:
                        raise RequestError("Google Translate response exceeded elapsed-time budget")

                    encoding = response.encoding or "utf-8"
                    try:
                        payload = json.loads(bytes(body).decode(encoding))
                    except (LookupError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise RequestError("Google Translate returned invalid JSON") from exc

            if not isinstance(payload, list) or not payload:
                raise RequestError("Google Translate returned an invalid response structure")
            segments = payload[0]
            if not isinstance(segments, list):
                raise RequestError("Google Translate returned an invalid response structure")
            if not segments:
                raise TranslationNotFound(text)

            translated_parts = []
            for segment in segments:
                if (
                    not isinstance(segment, list)
                    or not segment
                    or not isinstance(segment[0], str)
                ):
                    raise RequestError("Google Translate returned an invalid translation segment")
                translated_parts.append(segment[0])

            translated = "".join(translated_parts)
            if not translated.strip():
                raise TranslationNotFound(text)
            return translated

    def translate_file(self, path: str, **kwargs) -> str:
        return self._translate_file(path, **kwargs)

    def translate_batch(self, batch: List[str], **kwargs) -> List[str]:
        return self._translate_batch(batch, **kwargs)
