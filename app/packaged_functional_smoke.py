"""Run the functional Vision smoke from the frozen CloudHime executable."""

from __future__ import annotations

import json
import os
from pathlib import Path
import ctypes
import ipaddress
import stat
import sys
import tempfile
import threading
from typing import Any, Callable, Mapping


PACKAGED_FUNCTIONAL_SMOKE_ENV = "CLOUDHIME_PACKAGED_FUNCTIONAL_SMOKE"
PACKAGED_KNOWLEDGE_SMOKE_ENV = "CLOUDHIME_PACKAGED_KNOWLEDGE_SMOKE"
PACKAGED_WINDOWS_OCR_SMOKE_ENV = "CLOUDHIME_PACKAGED_WINDOWS_OCR_SMOKE"
PACKAGED_PAGE_E2E_SMOKE_ENV = "CLOUDHIME_PACKAGED_PAGE_E2E_SMOKE"
PACKAGED_SMOKE_RESULT_PATH_ENV = "CLOUDHIME_PACKAGED_SMOKE_RESULT_PATH"
PACKAGED_KNOWLEDGE_TITLE_ENV = "CLOUDHIME_PACKAGED_KNOWLEDGE_TITLE"
PACKAGED_KNOWLEDGE_MODEL_ENV = "CLOUDHIME_PACKAGED_KNOWLEDGE_MODEL"
PACKAGED_KNOWLEDGE_SOURCE_URLS_ENV = "CLOUDHIME_PACKAGED_KNOWLEDGE_SOURCE_URLS"
PACKAGED_KNOWLEDGE_OPENAI_KEY_ENV = "CLOUDHIME_PACKAGED_KNOWLEDGE_OPENAI_KEY"
PACKAGED_KNOWLEDGE_GOOGLE_KEY_ENV = "CLOUDHIME_PACKAGED_KNOWLEDGE_GOOGLE_KEY"
PACKAGED_SMOKE_RUNTIME_DIR_ENV = "CLOUDHIME_PACKAGED_SMOKE_RUNTIME_DIR"
PACKAGED_SMOKE_MODEL_PATH_ENV = "CLOUDHIME_PACKAGED_SMOKE_MODEL_PATH"
PACKAGED_SMOKE_PROJECTOR_PATH_ENV = "CLOUDHIME_PACKAGED_SMOKE_PROJECTOR_PATH"
PACKAGED_SMOKE_IMAGE_PATH_ENV = "CLOUDHIME_PACKAGED_SMOKE_IMAGE_PATH"
PACKAGED_SMOKE_REQUIRE_GPU_ENV = "CLOUDHIME_PACKAGED_SMOKE_REQUIRE_GPU"
PACKAGED_SMOKE_FORCE_CPU_ENV = "CLOUDHIME_PACKAGED_SMOKE_FORCE_CPU"
PACKAGED_SMOKE_TIMEOUT_ENV = "CLOUDHIME_PACKAGED_SMOKE_TIMEOUT_SECONDS"
PACKAGED_SMOKE_STARTUP_TIMEOUT_ENV = "CLOUDHIME_PACKAGED_SMOKE_STARTUP_TIMEOUT_SECONDS"
PACKAGED_SMOKE_CONTEXT_SIZE_ENV = "CLOUDHIME_PACKAGED_SMOKE_CONTEXT_SIZE"
PACKAGED_SMOKE_GPU_LAYERS_ENV = "CLOUDHIME_PACKAGED_SMOKE_GPU_LAYERS"
PACKAGED_PAGE_E2E_OVERLAY_PATH_ENV = "CLOUDHIME_PACKAGED_PAGE_E2E_OVERLAY_PATH"
PACKAGED_PAGE_E2E_MAX_IMAGE_BYTES = 64 * 1024 * 1024
PACKAGED_PAGE_E2E_MAX_IMAGE_PIXELS = 20_000_000

_NETWORK_AUDIT_INSTALLED = False
_NETWORK_AUDIT_ACTIVE = False
_NETWORK_ATTEMPTS: list[str] = []


def _env_text(environ: Mapping[str, str], name: str) -> str:
    value = str(environ.get(name, "") or "").strip()
    if not value:
        raise ValueError(f"missing_{name.lower()}")
    return value


def _env_bool(environ: Mapping[str, str], name: str) -> bool:
    value = str(environ.get(name, "") or "").strip().lower()
    return value in {"1", "true", "yes", "on"}


def _env_int(environ: Mapping[str, str], name: str, default: int, *, minimum: int = 1) -> int:
    value = str(environ.get(name, "") or "").strip()
    if not value:
        return default
    parsed = int(value)
    if parsed < minimum:
        raise ValueError(f"invalid_{name.lower()}")
    return parsed


def _summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the result machine-readable without persisting OCR/model text."""
    keys = (
        "runtime_mode",
        "evaluation_mode",
        "image_count",
        "case_count",
        "successful_images",
        "successful_cases",
        "request_success_images",
        "request_success_cases",
    )
    summary: dict[str, Any] = {
        "schema_version": 1,
        "status": "passed",
    }
    for key in keys:
        value = result.get(key, "")
        if key.endswith("_count") or key.endswith("_images") or key.endswith("_cases"):
            try:
                value = int(value or 0)
            except (TypeError, ValueError):
                value = 0
        summary[key] = value
    return summary


def _page_e2e_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    """Allowlist page-smoke evidence; never persist OCR or translation text."""
    image_width = _safe_nonnegative_int(result.get("image_width"))
    image_height = _safe_nonnegative_int(result.get("image_height"))
    ocr_count = _safe_nonnegative_int(result.get("ocr_result_count"))
    overlay_count = _safe_nonnegative_int(result.get("overlay_bubble_count"))
    association_count = _safe_nonnegative_int(result.get("overlay_association_count"))
    mock_translation_count = _safe_nonnegative_int(result.get("mock_translation_item_count"))
    blocked_attempt_count = _safe_nonnegative_int(result.get("blocked_network_attempt_count"))
    boxes = []
    raw_boxes = result.get("boxes", [])
    if isinstance(raw_boxes, list):
        for item in raw_boxes:
            if not isinstance(item, Mapping):
                continue
            raw_bbox = item.get("bbox_xywh", [])
            if not isinstance(raw_bbox, (list, tuple)) or len(raw_bbox) != 4:
                continue
            try:
                bbox = [int(value) for value in raw_bbox]
                index = int(item.get("index", len(boxes) + 1))
            except (TypeError, ValueError, OverflowError):
                continue
            x, y, width, height = bbox
            within_image = (
                width > 0 and height > 0 and x >= 0 and y >= 0
                and x + width <= image_width and y + height <= image_height
            )
            if not within_image or not bool(item.get("within_image", False)):
                continue
            boxes.append({
                "index": index,
                "bbox_xywh": bbox,
                "within_image": True,
            })
    if (
        result.get("status") != "passed"
        or image_width <= 0
        or image_height <= 0
        or ocr_count <= 0
        or overlay_count != ocr_count
        or association_count != ocr_count
        or len(boxes) != ocr_count
        or result.get("ocr_overlay_counts_match") is not True
        or result.get("all_boxes_within_image") is not True
        or result.get("translation") != "deterministic_mock"
        or result.get("translation_is_real") is not False
        or result.get("qt_platform") != "offscreen"
        or result.get("python_network_policy") != "non_loopback_denied"
        or mock_translation_count <= 0
        or blocked_attempt_count != 0
    ):
        raise ValueError("invalid_packaged_page_e2e_result")
    summary = {
        "schema_version": 1,
        "status": "passed",
        "smoke_kind": "packaged_page_e2e",
        "image_width": image_width,
        "image_height": image_height,
        "ocr_result_count": ocr_count,
        "overlay_bubble_count": overlay_count,
        "overlay_association_count": association_count,
        "ocr_overlay_counts_match": True,
        "all_boxes_within_image": True,
        "boxes": boxes,
        "translation": "deterministic_mock",
        "translation_is_real": False,
        "python_network_policy": "non_loopback_denied",
        "blocked_network_attempt_count": blocked_attempt_count,
        "overlay_image_saved": bool(result.get("overlay_image_saved", False)),
        "qt_platform": str(result.get("qt_platform", ""))[:40],
        "mock_translation_item_count": mock_translation_count,
    }
    return summary


def _safe_nonnegative_int(value: object) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, parsed)


def _clear_proxy_environment() -> dict[str, str]:
    saved = {name: value for name, value in os.environ.items() if "proxy" in name.casefold()}
    for name in saved:
        os.environ.pop(name, None)
    return saved


def _restore_proxy_environment(saved: Mapping[str, str]) -> None:
    for name in tuple(os.environ):
        if "proxy" in name.casefold():
            os.environ.pop(name, None)
    os.environ.update(saved)


def _write_result(path: str, payload: Mapping[str, Any]) -> None:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(dict(payload), ensure_ascii=False, sort_keys=True),
        encoding="utf-8",
    )


def _normalized_path_key(path: Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _windows_drive_type(root_path: str) -> int:
    if os.name != "nt":
        return 0
    try:
        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        get_drive_type.argtypes = [ctypes.c_wchar_p]
        get_drive_type.restype = ctypes.c_uint
        return int(get_drive_type(root_path))
    except Exception:
        return 0


def _path_is_reparse_point(path: Path) -> bool:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ValueError("packaged_page_e2e_path_cannot_be_validated") from exc
    attributes = int(getattr(metadata, "st_file_attributes", 0))
    return stat.S_ISLNK(metadata.st_mode) or bool(attributes & 0x400)


def _assert_no_reparse_components(raw_path: str) -> None:
    """Walk from the drive root so a local junction cannot hide a UNC target."""
    absolute = Path(os.path.abspath(os.path.expanduser(str(raw_path))))
    parts = absolute.parts
    if not parts:
        raise ValueError("packaged_page_e2e_path_not_drive_qualified")
    current = Path(parts[0])
    components = [current]
    for part in parts[1:]:
        current = current / part
        components.append(current)
    for component in components:
        if _path_is_reparse_point(component):
            raise ValueError("packaged_page_e2e_reparse_path_not_allowed")


def _is_loopback_address(value: object) -> bool:
    if isinstance(value, tuple) and value:
        value = value[0]
    host = str(value or "").strip().strip("[]").casefold()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _assert_local_windows_path(raw_path: str) -> None:
    """Reject network paths before any filesystem resolution or access."""
    value = str(raw_path or "").strip()
    normalized = value.replace("/", "\\")
    if normalized.startswith("\\\\"):
        raise ValueError("packaged_page_e2e_unc_path_not_allowed")
    if os.name != "nt":
        raise ValueError("packaged_page_e2e_windows_volume_check_unavailable")
    absolute = os.path.abspath(os.path.expanduser(value))
    if absolute.replace("/", "\\").startswith("\\\\"):
        raise ValueError("packaged_page_e2e_unc_path_not_allowed")
    drive, tail = os.path.splitdrive(absolute)
    if len(drive) != 2 or not drive.endswith(":") or not tail.startswith(("\\", "/")):
        raise ValueError("packaged_page_e2e_path_not_drive_qualified")
    # DRIVE_REMOVABLE, DRIVE_FIXED and DRIVE_RAMDISK are local. Unknown,
    # no-root, remote and optical volumes fail closed.
    if _windows_drive_type(drive + "\\") not in {2, 3, 6}:
        raise ValueError("packaged_page_e2e_nonlocal_or_unknown_volume")


def _validate_page_e2e_paths(environment: Mapping[str, str]) -> str:
    """Resolve all page-smoke paths and refuse aliases or existing outputs."""
    raw_image = _env_text(environment, PACKAGED_SMOKE_IMAGE_PATH_ENV)
    raw_result = _env_text(environment, PACKAGED_SMOKE_RESULT_PATH_ENV)
    overlay_text = str(environment.get(PACKAGED_PAGE_E2E_OVERLAY_PATH_ENV, "") or "").strip()
    raw_paths = (raw_image, raw_result, overlay_text)
    for value in raw_paths:
        if value and value.replace("/", "\\").startswith("\\\\"):
            raise ValueError("packaged_page_e2e_unc_path_not_allowed")
    for value in raw_paths:
        if value:
            _assert_local_windows_path(value)
    for value in raw_paths:
        if value:
            _assert_no_reparse_components(value)
    image_path = Path(raw_image).expanduser().resolve(strict=True)
    raw_result_path = Path(raw_result).expanduser()
    if raw_result_path.exists() or raw_result_path.is_symlink():
        raise ValueError("packaged_page_e2e_result_path_exists")
    result_path = raw_result_path.resolve(strict=False)
    raw_overlay_path = Path(overlay_text).expanduser() if overlay_text else None
    if raw_overlay_path is not None and (raw_overlay_path.exists() or raw_overlay_path.is_symlink()):
        raise ValueError("packaged_page_e2e_overlay_path_exists")
    overlay_path = raw_overlay_path.resolve(strict=False) if raw_overlay_path is not None else None
    for canonical_path in (image_path, result_path, overlay_path):
        if canonical_path is not None:
            _assert_local_windows_path(str(canonical_path))
    if not image_path.is_file():
        raise ValueError("packaged_page_e2e_image_not_file")
    if result_path.exists():
        raise ValueError("packaged_page_e2e_result_path_exists")
    image_key = _normalized_path_key(image_path)
    result_key = _normalized_path_key(result_path)
    overlay_key = _normalized_path_key(overlay_path) if overlay_path is not None else None
    if result_key == image_key or (overlay_key is not None and overlay_key in {image_key, result_key}):
        raise ValueError("packaged_page_e2e_paths_must_be_distinct")
    return str(result_path)


def _write_page_e2e_result_exclusive(path: str, payload: Mapping[str, Any]) -> None:
    """Write page-smoke JSON only to a new file; never overwrite an input/output."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("x", encoding="utf-8") as stream:
        json.dump(dict(payload), stream, ensure_ascii=False, sort_keys=True)


def _write_overlay_image_exclusive(path: Path, payload: bytes) -> None:
    if not payload:
        raise ValueError("packaged_page_e2e_overlay_empty")
    with path.open("xb") as stream:
        stream.write(payload)


def _run_windows_ocr_smoke(environment: Mapping[str, str]) -> dict[str, Any]:
    """Run native OCR in the frozen app, retaining counts instead of recognized text."""
    import cv2
    import numpy as np
    from ocr_backends import WindowsOCRBackend

    # Python reads Unicode Windows paths reliably; OpenCV decodes the bytes.
    encoded = Path(_env_text(environment, PACKAGED_SMOKE_IMAGE_PATH_ENV)).read_bytes()
    image = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_COLOR) if encoded else None
    if image is None:
        raise ValueError("invalid_windows_ocr_smoke_image")
    backend = WindowsOCRBackend()
    if not backend.available():
        raise ValueError("windows_ocr_unavailable")
    result = backend.recognize(image)
    if result.error or not result.lines:
        raise ValueError("windows_ocr_smoke_failed")
    return {
        "schema_version": 1,
        "status": "passed",
        "smoke_kind": "windows_ocr",
        "image_count": 1,
        "line_count": len(result.lines),
    }


def _install_page_e2e_network_guard() -> int:
    """Deny non-loopback Python socket/DNS access during the opt-in smoke."""
    global _NETWORK_AUDIT_INSTALLED, _NETWORK_AUDIT_ACTIVE
    start_index = len(_NETWORK_ATTEMPTS)
    if _NETWORK_AUDIT_ACTIVE:
        raise RuntimeError("packaged_page_e2e_network_guard_already_active")

    network_events = {
        "socket.connect",
        "socket.connect_ex",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyname_ex",
        "socket.gethostbyaddr",
        "socket.getnameinfo",
    }

    def deny_non_loopback_python_network(event: str, args: tuple[object, ...]) -> None:
        if not _NETWORK_AUDIT_ACTIVE or event not in network_events:
            return
        target = args[-1] if event in {"socket.connect", "socket.connect_ex"} and args else (args[0] if args else "")
        if _is_loopback_address(target):
            return
        _NETWORK_ATTEMPTS.append(event)
        raise RuntimeError("non-loopback Python network disabled by packaged page smoke")

    if not _NETWORK_AUDIT_INSTALLED:
        sys.addaudithook(deny_non_loopback_python_network)
        _NETWORK_AUDIT_INSTALLED = True
    _NETWORK_AUDIT_ACTIVE = True
    return start_index


def _deactivate_page_e2e_network_guard() -> None:
    """Leave the permanent audit hook inert after the opt-in call completes."""
    global _NETWORK_AUDIT_ACTIVE
    _NETWORK_AUDIT_ACTIVE = False


def _run_packaged_page_e2e_smoke(environment: Mapping[str, str]) -> dict[str, Any]:
    """Exercise the frozen worker, native OCR and overlay using a supplied image."""
    import cv2
    import numpy as np
    from PySide6.QtCore import QByteArray, QBuffer, QCoreApplication, QEvent, QIODevice, QRect
    from PySide6.QtGui import QImageReader, QPainter, QPixmap
    from PySide6.QtWidgets import QApplication, QWidget

    from cloudhime_ui import OverlayWindow
    from cloudhime_workers import OCRWorker, SCAN_MODE_FULLSCREEN
    import cloudhime_workers as worker_module
    from ui_fonts import apply_ui_font

    _validate_page_e2e_paths(environment)
    image_path = Path(_env_text(environment, PACKAGED_SMOKE_IMAGE_PATH_ENV)).expanduser().resolve(strict=True)
    result_path = Path(_env_text(environment, PACKAGED_SMOKE_RESULT_PATH_ENV)).expanduser().resolve()
    overlay_path_text = str(environment.get(PACKAGED_PAGE_E2E_OVERLAY_PATH_ENV, "") or "").strip()
    overlay_path = Path(overlay_path_text).expanduser().resolve() if overlay_path_text else None
    if image_path == result_path or (overlay_path is not None and overlay_path in {image_path, result_path}):
        raise ValueError("packaged_page_e2e_paths_must_be_distinct")
    if overlay_path is not None and overlay_path.exists():
        raise ValueError("packaged_page_e2e_overlay_path_exists")

    image_size_bytes = image_path.stat().st_size
    if image_size_bytes <= 0 or image_size_bytes > PACKAGED_PAGE_E2E_MAX_IMAGE_BYTES:
        raise ValueError("invalid_packaged_page_e2e_image_size")
    with image_path.open("rb") as stream:
        encoded = stream.read(PACKAGED_PAGE_E2E_MAX_IMAGE_BYTES + 1)
    if len(encoded) != image_size_bytes or len(encoded) > PACKAGED_PAGE_E2E_MAX_IMAGE_BYTES:
        raise ValueError("invalid_packaged_page_e2e_image_size")
    image_buffer_data = QByteArray(encoded)
    image_buffer = QBuffer(image_buffer_data)
    if not image_buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        raise ValueError("invalid_packaged_page_e2e_image")
    image_reader = QImageReader(image_buffer)
    image_reader.setDecideFormatFromContent(True)
    header_size = image_reader.size()
    if (
        not header_size.isValid()
        or header_size.width() <= 0
        or header_size.height() <= 0
        or header_size.width() * header_size.height() > PACKAGED_PAGE_E2E_MAX_IMAGE_PIXELS
    ):
        image_buffer.close()
        raise ValueError("invalid_packaged_page_e2e_image_dimensions")
    image_buffer.close()
    image = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("invalid_packaged_page_e2e_image")
    height, width = image.shape[:2]
    if (
        width <= 0
        or height <= 0
        or width * height > PACKAGED_PAGE_E2E_MAX_IMAGE_PIXELS
        or width != header_size.width()
        or height != header_size.height()
    ):
        raise ValueError("invalid_packaged_page_e2e_image_dimensions")

    sandbox = tempfile.TemporaryDirectory(prefix="cloudhime-packaged-page-e2e-")
    sandbox_root = Path(sandbox.name)
    for name in ("appdata", "localappdata", "temp", "tmp", "userprofile"):
        (sandbox_root / name).mkdir()
    isolated_environment = {
        "APPDATA": sandbox_root / "appdata",
        "LOCALAPPDATA": sandbox_root / "localappdata",
        "TEMP": sandbox_root / "temp",
        "TMP": sandbox_root / "tmp",
        "USERPROFILE": sandbox_root / "userprofile",
    }
    previous_environment = {name: os.environ.get(name) for name in isolated_environment}
    previous_platform = os.environ.get("QT_QPA_PLATFORM")
    for name, path in isolated_environment.items():
        os.environ[name] = str(path)

    app = None
    owns_app = True
    worker = None
    overlay = None
    preview = None
    emitted: list[list[tuple]] = []
    mock_translation_item_count = 0
    previous_worker_settings_paths = None
    audit_start = None

    def deterministic_mock(source_texts, *args, **kwargs):
        nonlocal mock_translation_item_count
        texts = [str(text) for text in source_texts]
        mock_translation_item_count += len(texts)
        return [f"MOCK {index:02d}" for index in range(1, len(texts) + 1)], [
            "deterministic_mock"
        ] * len(texts)

    class Preview(QWidget):
        def __init__(self, source: QPixmap, overlay_pixmap: QPixmap):
            super().__init__()
            self.source = source
            self.overlay_pixmap = overlay_pixmap
            self.setFixedSize(source.size())

        def paintEvent(self, _event):
            painter = QPainter(self)
            painter.drawPixmap(0, 0, self.source)
            painter.drawPixmap(0, 0, self.overlay_pixmap)
            painter.end()

    try:
        from settings_store import create_settings_paths

        previous_worker_settings_paths = worker_module.SETTINGS_PATHS
        worker_module.SETTINGS_PATHS = create_settings_paths(
            str(Path(worker_module.__file__).resolve().parent),
            appdata_root=str(isolated_environment["APPDATA"]),
        )
        audit_start = _install_page_e2e_network_guard()

        if QApplication.instance() is not None:
            raise RuntimeError("packaged_page_e2e_must_run_before_qapplication")
        # The packaged entry point calls this before creating its normal GUI.
        # Offscreen mode prevents the overlay from appearing on the user's desktop.
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        app = QApplication(["cloudhime-packaged-page-e2e-smoke"])

        app.setQuitOnLastWindowClosed(False)
        apply_ui_font("ja", app)
        worker = OCRWorker(
            google_api_key="",
            google_api_keys=(),
            google_credential_metadata=(),
            openai_api_key="",
            openai_enabled=False,
            provider_chain=(),
        )
        worker.scan_mode = SCAN_MODE_FULLSCREEN
        worker.google_ocr_enabled = False
        worker.google_api_key = ""
        worker.google_api_keys = ()
        worker.openai_api_key = ""
        worker.openai_enabled = False
        worker.use_gemma_translation = False
        worker.gemma_auto_switch_enabled = False
        worker.local_multimodal_enabled = False
        worker.provider_chain = ()
        worker.auto_threshold_enabled = False
        worker.drain_deadline_futures = True
        worker.reload_ocr_backends(["windows"], log=False)
        windows_backends = [backend for backend in worker.ocr_backends if getattr(backend, "name", "") == "windows"]
        if not windows_backends or not windows_backends[0].available():
            raise RuntimeError("windows_ocr_unavailable")
        worker.capture_scan_area = lambda: (image.copy(), 0, 0)
        worker.translate_items_with_ai_and_providers = deterministic_mock
        worker.translate_items_in_batches_with_providers = deterministic_mock
        worker.translate_text_preferred_with_provider = lambda text: (
            f"MOCK {len(str(text))}", "deterministic_mock"
        )
        worker.scan_finished.connect(lambda _generation, results: emitted.append(list(results)))
        worker.run_scan_once()
        app.processEvents()
        results = list(worker.last_results or [])
        if not results and emitted:
            results = emitted[-1]
        if not results:
            raise RuntimeError("packaged_page_e2e_no_scan_results")

        overlay = OverlayWindow()
        overlay._global_desktop_mapping_verified = False
        overlay._global_desktop_origin.setX(0)
        overlay._global_desktop_origin.setY(0)
        overlay._global_desktop_rect = QRect(0, 0, width, height)
        overlay.setGeometry(0, 0, width, height)
        overlay.set_render_context(SCAN_MODE_FULLSCREEN, 0)
        overlay.update_bubbles(results, _refresh_geometry=False)
        app.processEvents()
        if len(results) != len(overlay.bubbles):
            raise RuntimeError("packaged_page_e2e_overlay_count_mismatch")
        for (text, x, y, box_width, box_height), bubble in zip(results, overlay.bubbles):
            if bubble.text() != text or bubble.source_global_rect != QRect(
                int(x), int(y), int(box_width), int(box_height)
            ):
                raise RuntimeError("packaged_page_e2e_overlay_association_mismatch")
        overlay_pixmap = overlay.grab(QRect(0, 0, width, height))
        if overlay_pixmap.isNull():
            raise RuntimeError("packaged_page_e2e_overlay_grab_failed")

        if overlay_path is not None:
            overlay_path.parent.mkdir(parents=True, exist_ok=True)
            source_pixmap = QPixmap()
            if not source_pixmap.loadFromData(encoded):
                raise RuntimeError("packaged_page_e2e_source_pixmap_failed")
            preview = Preview(source_pixmap, overlay_pixmap)
            preview.show()
            app.processEvents()
            overlay_buffer = QBuffer()
            if not overlay_buffer.open(QIODevice.OpenModeFlag.WriteOnly):
                raise RuntimeError("packaged_page_e2e_overlay_buffer_failed")
            if not preview.grab().save(overlay_buffer, "PNG"):
                overlay_buffer.close()
                raise RuntimeError("packaged_page_e2e_overlay_save_failed")
            overlay_bytes = bytes(overlay_buffer.data())
            overlay_buffer.close()
            try:
                _write_overlay_image_exclusive(overlay_path, overlay_bytes)
            except FileExistsError as exc:
                raise RuntimeError("packaged_page_e2e_overlay_path_exists") from exc

        boxes = []
        for index, result in enumerate(results, 1):
            _text, x, y, box_width, box_height = result
            x, y, box_width, box_height = int(x), int(y), max(1, int(box_width)), max(1, int(box_height))
            boxes.append({
                "index": index,
                "bbox_xywh": [x, y, box_width, box_height],
                "within_image": x >= 0 and y >= 0 and x + box_width <= width and y + box_height <= height,
            })
        counts_match = len(results) == len(overlay.bubbles)
        all_boxes_within_image = all(box["within_image"] for box in boxes)
        if not counts_match or not all_boxes_within_image or mock_translation_item_count <= 0:
            raise RuntimeError("packaged_page_e2e_validation_failed")
        blocked_attempts = len(_NETWORK_ATTEMPTS) - audit_start
        if blocked_attempts:
            raise RuntimeError("packaged_page_e2e_blocked_network_attempt")
        return {
            "schema_version": 1,
            "status": "passed",
            "smoke_kind": "packaged_page_e2e",
            "image_width": width,
            "image_height": height,
            "ocr_result_count": len(results),
            "overlay_bubble_count": len(overlay.bubbles),
            "overlay_association_count": len(results),
            "ocr_overlay_counts_match": counts_match,
            "all_boxes_within_image": all_boxes_within_image,
            "boxes": boxes,
            "translation": "deterministic_mock",
            "translation_is_real": False,
            "python_network_policy": "non_loopback_denied",
            "blocked_network_attempt_count": blocked_attempts,
            "overlay_image_saved": overlay_path is not None,
            "qt_platform": str(app.platformName()),
            "mock_translation_item_count": mock_translation_item_count,
        }
    finally:
        try:
            if preview is not None:
                preview.close()
                preview.deleteLater()
            if overlay is not None:
                overlay.close()
                overlay.deleteLater()
            if worker is not None:
                worker.cleanup()
            if app is not None:
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
                app.processEvents()
                if owns_app:
                    app.quit()
        finally:
            if previous_worker_settings_paths is not None:
                worker_module.SETTINGS_PATHS = previous_worker_settings_paths
            if audit_start is not None:
                _deactivate_page_e2e_network_guard()
            for name, value in previous_environment.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
            if owns_app:
                if previous_platform is None:
                    os.environ.pop("QT_QPA_PLATFORM", None)
                else:
                    os.environ["QT_QPA_PLATFORM"] = previous_platform
            sandbox.cleanup()


def _run_knowledge_smoke(environment: Mapping[str, str]) -> dict[str, Any]:
    """Exercise frozen Research dependencies while persisting only redacted counts."""
    from knowledge_extraction import parse_extraction_response, validate_extraction_payload
    from knowledge_research_service import KnowledgeResearchService

    title = _env_text(environment, PACKAGED_KNOWLEDGE_TITLE_ENV)
    model_name = _env_text(environment, PACKAGED_KNOWLEDGE_MODEL_ENV)
    raw_urls = str(environment.get(PACKAGED_KNOWLEDGE_SOURCE_URLS_ENV, "") or "").strip()
    source_urls = None
    if raw_urls:
        decoded = json.loads(raw_urls)
        if not isinstance(decoded, list) or not all(isinstance(item, str) for item in decoded):
            raise ValueError("invalid_packaged_knowledge_source_urls")
        source_urls = decoded

    service = KnowledgeResearchService(
        google_api_key=str(environment.get(PACKAGED_KNOWLEDGE_GOOGLE_KEY_ENV, "") or ""),
        openai_api_key=str(environment.get(PACKAGED_KNOWLEDGE_OPENAI_KEY_ENV, "") or ""),
        model_name=model_name,
    )
    cancel_event = threading.Event()
    draft = service.build_research_draft(
        title,
        cancel_event,
        source_urls=source_urls,
    )
    raw = service.extract_candidate(draft, cancel_event)
    allowed_source_ids = [
        source.get("source_id", "")
        for source in draft.get("sources", [])
        if isinstance(source, dict) and source.get("status") == "read"
    ]
    candidate = validate_extraction_payload(
        parse_extraction_response(raw),
        allowed_source_ids=allowed_source_ids,
        expected_title=title,
    )
    return {
        "schema_version": 1,
        "status": "passed",
        "smoke_kind": "knowledge_research",
        "source_mode": draft.get("source_mode", "search"),
        "source_count": len(draft.get("sources", [])),
        "readable_source_count": len(allowed_source_ids),
        "alias_count": len(candidate["aliases"]),
        "entry_count": len(candidate["entries"]),
        "model_name": model_name,
    }


def run_packaged_functional_smoke(
    *,
    environ: Mapping[str, str] | None = None,
    runner: Callable[..., Mapping[str, Any]] | None = None,
    page_runner: Callable[[Mapping[str, str]], Mapping[str, Any]] | None = None,
) -> int | None:
    """Return an exit code when opted in, otherwise ``None`` for normal GUI startup."""
    environment = os.environ if environ is None else environ
    vision_enabled = str(environment.get(PACKAGED_FUNCTIONAL_SMOKE_ENV, "")).strip() == "1"
    knowledge_enabled = str(environment.get(PACKAGED_KNOWLEDGE_SMOKE_ENV, "")).strip() == "1"
    windows_ocr_enabled = str(environment.get(PACKAGED_WINDOWS_OCR_SMOKE_ENV, "")).strip() == "1"
    page_e2e_enabled = str(environment.get(PACKAGED_PAGE_E2E_SMOKE_ENV, "")).strip() == "1"
    if not vision_enabled and not knowledge_enabled and not windows_ocr_enabled and not page_e2e_enabled:
        return None

    result_path = str(environment.get(PACKAGED_SMOKE_RESULT_PATH_ENV, "") or "").strip()
    page_result_path_safe = False
    try:
        if not result_path:
            raise ValueError("missing_packaged_smoke_result_path")
        if page_e2e_enabled:
            result_path = _validate_page_e2e_paths(environment)
            page_result_path_safe = True
        if sum((vision_enabled, knowledge_enabled, windows_ocr_enabled, page_e2e_enabled)) > 1:
            raise ValueError("conflicting_packaged_smoke_modes")
        if page_e2e_enabled:
            if page_runner is None:
                page_runner = _run_packaged_page_e2e_smoke
            saved_proxy_environment = _clear_proxy_environment()
            try:
                result = page_runner(environment)
                _write_page_e2e_result_exclusive(result_path, _page_e2e_summary(result))
                return 0
            finally:
                _restore_proxy_environment(saved_proxy_environment)
        if windows_ocr_enabled:
            _write_result(result_path, _run_windows_ocr_smoke(environment))
            return 0
        if knowledge_enabled:
            _write_result(result_path, _run_knowledge_smoke(environment))
            return 0

        runtime_dir = _env_text(environment, PACKAGED_SMOKE_RUNTIME_DIR_ENV)
        model_path = _env_text(environment, PACKAGED_SMOKE_MODEL_PATH_ENV)
        projector_path = _env_text(environment, PACKAGED_SMOKE_PROJECTOR_PATH_ENV)
        image_path = _env_text(environment, PACKAGED_SMOKE_IMAGE_PATH_ENV)
        if runner is None:
            from release_functional_smoke import run_release_smoke

            runner = run_release_smoke
        result = runner(
            runtime_dir,
            model_path,
            projector_path,
            image_path,
            require_gpu=_env_bool(environment, PACKAGED_SMOKE_REQUIRE_GPU_ENV),
            force_cpu=_env_bool(environment, PACKAGED_SMOKE_FORCE_CPU_ENV),
            timeout_seconds=_env_int(environment, PACKAGED_SMOKE_TIMEOUT_ENV, 120),
            startup_timeout_seconds=_env_int(
                environment, PACKAGED_SMOKE_STARTUP_TIMEOUT_ENV, 90
            ),
            context_size=_env_int(environment, PACKAGED_SMOKE_CONTEXT_SIZE_ENV, 4096),
            gpu_layers=_env_int(environment, PACKAGED_SMOKE_GPU_LAYERS_ENV, 999, minimum=0),
        )
        _write_result(result_path, _summary(result))
        return 0
    except Exception:
        if result_path and page_e2e_enabled and page_result_path_safe:
            try:
                _write_page_e2e_result_exclusive(
                    result_path,
                    {
                        "error_code": "packaged_functional_smoke_failed",
                        "schema_version": 1,
                        "status": "failed",
                    },
                )
            except OSError:
                pass
        elif result_path and not page_e2e_enabled:
            try:
                _write_result(
                    result_path,
                    {
                        "error_code": "packaged_functional_smoke_failed",
                        "schema_version": 1,
                        "status": "failed",
                    },
                )
            except OSError:
                pass
        return 2
