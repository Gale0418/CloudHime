from concurrent.futures import ThreadPoolExecutor
import builtins
import threading
import time
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from ocr_backends import (
    OCRBox,
    OCRResult,
    TesseractBackend,
    WindowsOCRBackend,
    discover_backends,
)


@pytest.mark.parametrize(
    "missing_module",
    ["winrt.windows.foundation", "winrt.windows.foundation.collections"],
)
def test_windows_ocr_backend_fails_fast_without_winrt_async_modules(
    monkeypatch, missing_module
):
    real_import = builtins.__import__
    module_attributes = {
        "winrt.windows.media.ocr": {"OcrEngine": object},
        "winrt.windows.globalization": {"Language": object},
        "winrt.windows.graphics.imaging": {"BitmapDecoder": object},
        "winrt.windows.storage.streams": {
            "InMemoryRandomAccessStream": object,
            "DataWriter": object,
        },
    }
    fake_modules = {}
    for name, attributes in module_attributes.items():
        module = ModuleType(name)
        for attribute, value in attributes.items():
            setattr(module, attribute, value)
        fake_modules[name] = module
    fake_modules["winrt.windows.foundation"] = ModuleType(
        "winrt.windows.foundation"
    )
    fake_modules["winrt.windows.foundation.collections"] = ModuleType(
        "winrt.windows.foundation.collections"
    )

    def isolated_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name.startswith("winsdk."):
            raise ModuleNotFoundError("winsdk fallback unavailable", name=name)
        if name == missing_module:
            raise ModuleNotFoundError("simulated missing WinRT module", name=name)
        if name in fake_modules:
            return fake_modules[name]
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", isolated_import)
    async_starts = []

    def fail_if_async_starts(coroutine):
        async_starts.append(coroutine)
        coroutine.close()
        pytest.fail("WinRT async must not start when a required module is absent")

    monkeypatch.setattr("ocr_backends.asyncio.run", fail_if_async_starts)

    backend = WindowsOCRBackend()

    assert backend.available() is False
    assert discover_backends(["windows"]) == []
    assert async_starts == []


def test_windows_ocr_backend_serializes_engine_access(monkeypatch):
    backend = WindowsOCRBackend()
    active = 0
    max_active = 0
    state_lock = threading.Lock()

    def fake_recognize(_image):
        nonlocal active, max_active
        with state_lock:
            active += 1
            max_active = max(max_active, active)
        time.sleep(0.03)
        with state_lock:
            active -= 1
        return OCRResult("windows", ())

    monkeypatch.setattr(backend, "_recognize_once", fake_recognize)
    image = np.zeros((8, 8, 3), dtype=np.uint8)

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(backend.recognize, [image] * 4))

    assert len(results) == 4
    assert max_active == 1


def test_windows_ocr_backend_uses_available_language_after_profile_fallback(monkeypatch):
    backend = WindowsOCRBackend()
    language_attempts = []
    engine = object()

    class FakeOcrEngine:
        available_recognizer_languages = [SimpleNamespace(language_tag="en-US")]

        @staticmethod
        def is_language_supported(language):
            return language == "ja-JP"

        @staticmethod
        def try_create_from_language(language):
            language_attempts.append(language)
            return engine if language == "en-US" else None

        @staticmethod
        def try_create_from_user_profile_languages():
            return None

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine

    assert backend.available() is True
    assert backend._init_engine() is engine
    assert language_attempts == ["ja-JP", "en-US"]


@pytest.mark.parametrize("preferred", ["ja-JP", "zh-Hant-TW"])
def test_windows_ocr_backend_uses_configured_preferred_language(preferred):
    backend = WindowsOCRBackend()
    engine = object()
    attempts = []

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(language):
            return language == preferred

        @staticmethod
        def try_create_from_language(language):
            attempts.append(language)
            return engine

        @staticmethod
        def try_create_from_user_profile_languages():
            pytest.fail("profile fallback should not precede an available preference")

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine
    assert backend.set_preferred_language(preferred) == preferred

    assert backend._init_engine() is engine
    assert attempts == [preferred]


def test_windows_ocr_backend_falls_back_to_japanese_when_preferred_missing():
    backend = WindowsOCRBackend()
    engine = object()
    attempts = []

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(language):
            return language == "ja-JP"

        @staticmethod
        def try_create_from_language(language):
            attempts.append(language)
            return engine

        @staticmethod
        def try_create_from_user_profile_languages():
            pytest.fail("Japanese fallback should run before profile fallback")

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine
    backend.set_preferred_language("zh-Hant-TW")

    assert backend._init_engine() is engine
    assert attempts == ["ja-JP"]


def test_windows_ocr_backend_reports_engine_language_alias():
    backend = WindowsOCRBackend()
    engine = SimpleNamespace(
        recognizer_language=SimpleNamespace(language_tag="zh-TW")
    )

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(language):
            return language == "zh-Hant-TW"

        @staticmethod
        def try_create_from_language(_language):
            return engine

        @staticmethod
        def try_create_from_user_profile_languages():
            return None

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine
    backend.set_preferred_language("zh-Hant-TW")

    assert backend._init_engine() is engine
    assert backend.effective_language == "zh-TW"


@pytest.mark.parametrize(
    ("profile_engine", "expected_language"),
    [
        (SimpleNamespace(recognizer_language=SimpleNamespace(language_tag="en-US")), "en-US"),
        (object(), ""),
    ],
)
def test_windows_ocr_backend_reports_profile_engine_language(
    profile_engine, expected_language
):
    backend = WindowsOCRBackend()

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(_language):
            return False

        @staticmethod
        def try_create_from_language(_language):
            return None

        @staticmethod
        def try_create_from_user_profile_languages():
            return profile_engine

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine

    assert backend._init_engine() is profile_engine
    assert backend.effective_language == expected_language


def test_windows_ocr_backend_language_change_invalidates_engine_cache():
    backend = WindowsOCRBackend()
    engines = {"ja-JP": object(), "zh-Hant-TW": object()}
    attempts = []

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(language):
            return language in engines

        @staticmethod
        def try_create_from_language(language):
            attempts.append(language)
            return engines[language]

        @staticmethod
        def try_create_from_user_profile_languages():
            return None

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine
    assert backend.effective_language == ""
    assert backend._init_engine() is engines["ja-JP"]
    assert backend.effective_language == "ja-JP"

    assert backend.set_preferred_language("ja-JP") == "ja-JP"
    assert backend._init_engine() is engines["ja-JP"]
    assert attempts == ["ja-JP"]

    assert backend.set_preferred_language("zh-Hant-TW") == "zh-Hant-TW"
    assert backend._engine is None
    assert backend.effective_language == ""
    assert backend._init_error == ""
    assert backend._init_engine() is engines["zh-Hant-TW"]
    assert attempts == ["ja-JP", "zh-Hant-TW"]
    assert backend.set_preferred_language("not-a-locale") == "ja-JP"


def test_windows_ocr_backend_serializes_language_reset_with_recognition(monkeypatch):
    backend = WindowsOCRBackend()
    started = threading.Event()
    finish = threading.Event()
    reset_finished = threading.Event()
    recognition_results = []
    backend._engine = object()

    def fake_recognize(_image):
        started.set()
        assert finish.wait(timeout=2)
        recognition_results.append(backend._engine)
        return OCRResult("windows", ())

    monkeypatch.setattr(backend, "_recognize_once", fake_recognize)
    image = np.zeros((8, 8, 3), dtype=np.uint8)

    with ThreadPoolExecutor(max_workers=2) as executor:
        recognition = executor.submit(backend.recognize, image)
        assert started.wait(timeout=2)

        def change_language():
            backend.set_preferred_language("zh-Hant-TW")
            reset_finished.set()

        reset = executor.submit(change_language)
        assert not reset_finished.wait(timeout=0.05)
        assert backend._engine is not None
        finish.set()
        assert recognition.result(timeout=2).error == ""
        reset.result(timeout=2)

    assert reset_finished.is_set()
    assert recognition_results[0] is not None
    assert backend._engine is None
    assert backend._preferred_language == "zh-Hant-TW"


def test_windows_ocr_backend_retries_when_language_support_becomes_available():
    backend = WindowsOCRBackend()
    engine = object()

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(_language):
            return False

        @staticmethod
        def try_create_from_language(_language):
            return engine

        @staticmethod
        def try_create_from_user_profile_languages():
            return None

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine

    assert backend._init_engine() is None
    FakeOcrEngine.available_recognizer_languages = [SimpleNamespace(language_tag="en-US")]
    assert backend._init_engine() is engine


def test_windows_ocr_backend_reports_when_no_language_engine_can_be_created():
    backend = WindowsOCRBackend()

    class FakeOcrEngine:
        available_recognizer_languages = [SimpleNamespace(language_tag="en-US")]

        @staticmethod
        def is_language_supported(_language):
            return False

        @staticmethod
        def try_create_from_language(_language):
            return None

        @staticmethod
        def try_create_from_user_profile_languages():
            return None

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine
    result = backend.recognize(np.zeros((8, 8, 3), dtype=np.uint8))

    assert backend.available() is True
    assert result.lines == ()
    assert result.error == "windows_ocr_engine_unavailable"


def test_windows_ocr_backend_bounds_engine_initialization_exception():
    backend = WindowsOCRBackend()

    class FakeOcrEngine:
        available_recognizer_languages = []

        @staticmethod
        def is_language_supported(_language):
            raise RuntimeError("simulated engine failure " + "x" * 500)

        @staticmethod
        def try_create_from_user_profile_languages():
            return None

    backend._available = True
    backend._Language = lambda language_tag: language_tag
    backend._OcrEngine = FakeOcrEngine
    result = backend.recognize(np.zeros((8, 8, 3), dtype=np.uint8))

    assert result.error.startswith("windows_ocr_engine_init_failed: RuntimeError:")
    assert len(result.error) <= 192


def test_windows_ocr_backend_keeps_real_empty_recognition_as_empty(monkeypatch):
    backend = WindowsOCRBackend()

    async def empty_result(_image):
        return SimpleNamespace(lines=[])

    monkeypatch.setattr(backend, "_recognize_async", empty_result)
    result = backend.recognize(np.zeros((8, 8, 3), dtype=np.uint8))

    assert result.lines == ()
    assert result.error == ""


def test_windows_ocr_backend_encloses_fractional_word_rects_and_worker_scaling(
    monkeypatch,
):
    from cloudhime_workers import OCRWorker

    backend = WindowsOCRBackend()
    winrt_result = SimpleNamespace(
        lines=[
            SimpleNamespace(
                text="小数框",
                words=[
                    SimpleNamespace(
                        text="小数",
                        bounding_rect=SimpleNamespace(
                            x=1.25, y=2.5, width=2.25, height=3.5
                        ),
                    ),
                    SimpleNamespace(
                        text="框",
                        bounding_rect=SimpleNamespace(
                            x=4.5, y=1.25, width=1.25, height=4.5
                        ),
                    ),
                ],
            ),
            SimpleNamespace(
                text="負座標",
                words=[
                    SimpleNamespace(
                        text="負座標",
                        bounding_rect=SimpleNamespace(
                            x=-4, y=-2, width=3, height=2
                        ),
                    ),
                ],
            ),
        ]
    )

    async def recognize_fractional_rects(_image):
        return winrt_result

    monkeypatch.setattr(backend, "_recognize_async", recognize_fractional_rects)
    result = backend.recognize(np.zeros((8, 8, 3), dtype=np.uint8))

    assert result.error == ""
    assert [line.box for line in result.lines] == [
        # Union of [1,2,4,6] and [4,1,6,6], enclosing every fractional edge.
        OCRBox(1, 1, 5, 5),
        # Integral coordinates, including negative origins, remain unchanged.
        OCRBox(-4, -2, 3, 2),
    ]
    assert [word.box for word in result.lines[0].words] == [
        OCRBox(1, 2, 3, 4),
        OCRBox(4, 1, 2, 5),
    ]

    worker = OCRWorker.__new__(OCRWorker)
    scaled = worker.extract_raw_items(
        OCRResult("windows", result.lines), 3.0, -120, -230
    )
    assert [
        (item["x"], item["y"], item["w"], item["h"]) for item in scaled
    ] == [(-120, -230, 2, 2), (-122, -231, 2, 1)]


def test_windows_ocr_backend_fallback_rect_encloses_fractional_edges(monkeypatch):
    backend = WindowsOCRBackend()

    async def recognize_line_with_legacy_rect(_image):
        # Compatibility fallback for result adapters that expose a line rect;
        # WinRT OcrLine itself has no BoundingRect property.
        return SimpleNamespace(
            lines=[
                SimpleNamespace(
                    text="fallback",
                    words=[],
                    bounding_rect=SimpleNamespace(
                        x=-1.2, y=0.8, width=1.3, height=2.5
                    ),
                )
            ]
        )

    monkeypatch.setattr(backend, "_recognize_async", recognize_line_with_legacy_rect)
    result = backend.recognize(np.zeros((8, 8, 3), dtype=np.uint8))

    assert len(result.lines) == 1
    assert (result.lines[0].box.x, result.lines[0].box.y,
            result.lines[0].box.w, result.lines[0].box.h) == (-2, 0, 3, 4)


def test_tesseract_backend_caches_version_probe_for_available_and_recognize(monkeypatch):
    backend = TesseractBackend()
    probes = []
    recognitions = []

    def get_version():
        probes.append(True)
        return "5.3.0"

    def image_to_data(_image, *, output_type, lang):
        recognitions.append((output_type, lang))
        return {"text": [], "conf": [], "left": [], "top": [], "width": [], "height": []}

    backend._available = True
    backend._pytesseract = SimpleNamespace(
        get_tesseract_version=get_version,
        image_to_data=image_to_data,
    )
    backend._output_type = SimpleNamespace(DICT="dict")

    assert backend.available() is True
    assert backend.available() is True
    image = np.zeros((8, 8, 3), dtype=np.uint8)
    assert backend.recognize(image).error == ""
    assert backend.recognize(image).error == ""

    assert len(probes) == 1
    assert len(recognitions) == 2


def test_tesseract_backend_keeps_disabled_backend_unavailable(monkeypatch):
    backend = TesseractBackend()
    backend._available = False
    backend._pytesseract = SimpleNamespace(
        get_tesseract_version=lambda: pytest.fail("disabled backend must not probe")
    )

    assert backend.available() is False
