"""Experimental local detector for whole-page manga OCR.

The model's complete training-data provenance is not established; it is not
distributed, automatically downloaded, or enabled in the product. The model
card declares Apache-2.0 and the research artifact is pinned to revision
``16e8a622f91fabc6b5b65c96d32d1183f8843546``; isolated experiments can
provide a local ``model_path`` explicitly.
The detector never downloads assets and validates the pinned SHA-256 before
loading. ``detect_regions`` accepts a Pillow image or RGB/RGBA NumPy array and
returns source-pixel xyxy boxes. Empty output lets callers use full-page OCR.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

MODEL_FILENAME = "comic-detector-v4_s_int8.onnx"
MODEL_SHA256 = "5fe9e4f576e49d4e7e8b0e029d6d3cdc252abd4694113e1cae120e62c931ea79"
MODEL_REVISION = "16e8a622f91fabc6b5b65c96d32d1183f8843546"
MODEL_LICENSE = "Apache-2.0"
INPUT_SIZE = 640
SCORE_THRESHOLD = 0.30
MAX_IMAGE_PIXELS = 24_000_000
MAX_IMAGE_SIDE = 8_192
MAX_DETECTIONS = 128
MAX_THREADS = 4

_BUBBLE, _BUBBLE_TEXT, _FREE_TEXT = 0, 1, 2


@dataclass(frozen=True)
class ComicRegion:
    """OCR candidate in source-image coordinates."""

    box: tuple[float, float, float, float]
    score: float
    kind: str
    bubble_box: tuple[float, float, float, float] | None = None


@dataclass(frozen=True)
class _Detection:
    label: int
    box: tuple[float, float, float, float]
    score: float


class ComicRegionDetector:
    """Lazy CPU ONNX detector; ``session`` injection supports tests/fakes."""

    def __init__(self, model_path: str | Path | None = None, *, session: Any | None = None,
                 score_threshold: float = SCORE_THRESHOLD, max_threads: int = MAX_THREADS) -> None:
        self.model_path = Path(model_path) if model_path is not None else Path(__file__).resolve().parent / "assets" / "models" / MODEL_FILENAME
        self._session = session
        self._session_attempted = session is not None
        self.score_threshold = _bounded_float(score_threshold, SCORE_THRESHOLD, 0.0, 1.0)
        self.max_threads = max(1, min(int(max_threads), MAX_THREADS))

    @property
    def available(self) -> bool:
        return self._get_session() is not None

    def detect_regions(self, image: Any) -> list[ComicRegion]:
        """Return text boxes only; empty balloons are excluded, free text kept."""
        session = self._get_session()
        if session is None:
            return []
        prepared = _prepare_image(image)
        if prepared is None:
            return []
        pixels, width, height = prepared
        try:
            import numpy as np

            raw = session.run(None, {
                "images": pixels,
                "orig_target_sizes": np.asarray([[width, height]], dtype=np.int64),
            })
        except Exception:
            return []
        return _build_regions(_parse_outputs(raw, width, height, self.score_threshold))

    def _get_session(self) -> Any | None:
        if self._session_attempted:
            return self._session
        self._session_attempted = True
        if not self.model_path.is_file() or not _has_expected_digest(self.model_path):
            return None
        try:
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = self.max_threads
            options.inter_op_num_threads = 1
            self._session = ort.InferenceSession(str(self.model_path), options, providers=["CPUExecutionProvider"])
        except Exception:
            self._session = None
        return self._session


def detect_comic_regions(image: Any, *, model_path: str | Path | None = None) -> list[ComicRegion]:
    """Convenience one-shot API; reuse the detector for multiple pages."""
    return ComicRegionDetector(model_path=model_path).detect_regions(image)


def _prepare_image(image: Any) -> tuple[Any, int, int] | None:
    try:
        import numpy as np

        if callable(getattr(image, "convert", None)) and callable(getattr(image, "resize", None)):
            width, height = image.size
            if not _valid_dimensions(width, height):
                return None
            resized = image.convert("RGB").resize((INPUT_SIZE, INPUT_SIZE))
            array = np.asarray(resized, dtype=np.float32)
        else:
            array = np.asarray(image)
            if array.ndim != 3 or array.shape[2] not in (3, 4):
                return None
            height, width = array.shape[:2]
            if not _valid_dimensions(width, height) or not np.issubdtype(array.dtype, np.number):
                return None
            array = array[:, :, :3]
            if np.issubdtype(array.dtype, np.floating) and array.size and float(np.nanmax(array)) <= 1.0:
                array = array * 255.0
            import cv2

            array = cv2.resize(
                np.clip(array, 0, 255).astype(np.uint8),
                (INPUT_SIZE, INPUT_SIZE),
                interpolation=cv2.INTER_CUBIC,
            ).astype(np.float32)
        pixels = np.transpose(array / 255.0, (2, 0, 1))[None, ...]
        if pixels.shape != (1, 3, INPUT_SIZE, INPUT_SIZE) or not np.isfinite(pixels).all():
            return None
        return pixels, int(width), int(height)
    except Exception:
        return None


def _valid_dimensions(width: Any, height: Any) -> bool:
    try:
        width, height = int(width), int(height)
    except (TypeError, ValueError, OverflowError):
        return False
    return 0 < width <= MAX_IMAGE_SIDE and 0 < height <= MAX_IMAGE_SIDE and width * height <= MAX_IMAGE_PIXELS


def _has_expected_digest(path: Path) -> bool:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return False
    return digest.hexdigest() == MODEL_SHA256


def _parse_outputs(raw: Any, width: int, height: int, threshold: float) -> list[_Detection]:
    try:
        labels, boxes, scores = (_first_batch(value) for value in raw[:3])
        if len(labels) != len(boxes) or len(labels) != len(scores):
            return []
        parsed = []
        for label, box, score in zip(labels, boxes, scores):
            if len(parsed) >= MAX_DETECTIONS:
                break
            if isinstance(label, bool):
                continue
            label_value, score_value = float(label), float(score)
            if not math.isfinite(label_value) or not label_value.is_integer() or int(label_value) not in (0, 1, 2):
                continue
            if not math.isfinite(score_value) or score_value < threshold:
                continue
            coords = tuple(float(value) for value in box)
            if len(coords) != 4 or not all(math.isfinite(value) for value in coords):
                continue
            x1, y1, x2, y2 = coords
            x1, x2 = max(0.0, min(float(width), x1)), max(0.0, min(float(width), x2))
            y1, y2 = max(0.0, min(float(height), y1)), max(0.0, min(float(height), y2))
            if x2 - x1 < 1 or y2 - y1 < 1:
                continue
            parsed.append(_Detection(int(label_value), (x1, y1, x2, y2), min(1.0, max(0.0, score_value))))
        return _deduplicate(parsed)
    except (TypeError, ValueError, IndexError, OverflowError):
        return []


def _first_batch(values: Any) -> Any:
    return values[0] if getattr(values, "ndim", 0) > 0 and values.shape[0] == 1 else values


def _deduplicate(detections: Iterable[_Detection]) -> list[_Detection]:
    kept: list[_Detection] = []
    for candidate in sorted(detections, key=lambda item: item.score, reverse=True):
        if any(old.label == candidate.label and _iou(old.box, candidate.box) >= 0.85 for old in kept):
            continue
        kept.append(candidate)
    return kept


def _build_regions(detections: list[_Detection]) -> list[ComicRegion]:
    bubbles = [item for item in detections if item.label == _BUBBLE]
    texts = [item for item in detections if item.label == _BUBBLE_TEXT]
    free = [item for item in detections if item.label == _FREE_TEXT]
    possible = []
    for text in texts:
        for bubble in bubbles:
            containment = _intersection_over_area(text.box, bubble.box)
            if containment >= 0.80:
                possible.append((containment, text.score, bubble.score, text, bubble))
    used_text: set[int] = set()
    used_bubble: set[int] = set()
    regions = []
    for _, _, _, text, bubble in sorted(possible, key=lambda row: row[:3], reverse=True):
        if id(text) in used_text or id(bubble) in used_bubble:
            continue
        used_text.add(id(text))
        used_bubble.add(id(bubble))
        regions.append(ComicRegion(text.box, text.score, "bubble_text", bubble.box))
    regions.extend(ComicRegion(item.box, item.score, "free_text") for item in free)
    regions.sort(key=lambda region: (region.box[1], region.box[0], region.kind))
    return regions[:MAX_DETECTIONS]


def _intersection_over_area(inner: tuple[float, ...], outer: tuple[float, ...]) -> float:
    x1, y1, x2, y2 = max(inner[0], outer[0]), max(inner[1], outer[1]), min(inner[2], outer[2]), min(inner[3], outer[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area = max(0.0, inner[2] - inner[0]) * max(0.0, inner[3] - inner[1])
    return intersection / area if area else 0.0


def _iou(left: tuple[float, ...], right: tuple[float, ...]) -> float:
    x1, y1, x2, y2 = max(left[0], right[0]), max(left[1], right[1]), min(left[2], right[2]), min(left[3], right[3])
    intersection = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (left[2] - left[0]) * (left[3] - left[1]) + (right[2] - right[0]) * (right[3] - right[1]) - intersection
    return intersection / union if union else 0.0


def _bounded_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return min(high, max(low, result)) if math.isfinite(result) else default
