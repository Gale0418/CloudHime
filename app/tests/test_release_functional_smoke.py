from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

import release_functional_smoke as smoke
import vision_smoke_benchmark as benchmark


def _write_runtime(root: Path, *, version: str = "b314", server_size: int = 100_000) -> Path:
    runtime = root / "runtime"
    runtime.mkdir()
    server = runtime / "llama-server.exe"
    server.write_bytes(b"server-binary" * ((server_size // 13) + 1))
    manifest = {
        "schema_version": 1,
        "runtime": "llama-server",
        "server": {"path": "llama-server.exe", "version": version},
        "build": {
            "source_commit": "b314",
            "backend": "cuda",
            "architecture": "x64",
        },
        "files": [{
            "path": "llama-server.exe",
            "size": server.stat().st_size,
            "sha256": smoke._sha256(server),
        }],
    }
    (runtime / "runtime-manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    return runtime


def _write_assets(root: Path) -> tuple[Path, Path]:
    model = root / "model.gguf"
    projector = root / "projector.gguf"
    model.write_bytes(b"m" * 1_048_576)
    projector.write_bytes(b"p" * 1_048_576)
    return model, projector


def test_validate_release_inputs_rejects_ci_placeholder(tmp_path: Path) -> None:
    runtime = _write_runtime(tmp_path, version="CloudHime CI placeholder")
    model, projector = _write_assets(tmp_path)
    image = tmp_path / "sample.png"
    assert cv2.imwrite(str(image), np.zeros((16, 16, 3), dtype=np.uint8))

    with pytest.raises(smoke.ReleaseSmokeError, match="placeholder"):
        smoke.validate_release_inputs(runtime, model, projector, image)


def test_validate_release_inputs_accepts_real_contract(tmp_path: Path) -> None:
    runtime = _write_runtime(tmp_path)
    model, projector = _write_assets(tmp_path)
    image = tmp_path / "sample.png"
    assert cv2.imwrite(str(image), np.zeros((16, 16, 3), dtype=np.uint8))

    assets = smoke.validate_release_inputs(runtime, model, projector, image)

    assert assets.server_path == runtime / "llama-server.exe"
    assert assets.model_path == model
    assert assets.projector_path == projector


def test_release_smoke_passes_explicit_assets_and_image_to_benchmark(monkeypatch, tmp_path: Path) -> None:
    runtime = _write_runtime(tmp_path)
    model, projector = _write_assets(tmp_path)
    image = tmp_path / "sample.png"
    assert cv2.imwrite(str(image), np.zeros((16, 16, 3), dtype=np.uint8))
    captured = {}

    def fake_run(manifest_path, **kwargs):
        captured["manifest_path"] = Path(manifest_path)
        captured["manifest"] = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
        captured.update(kwargs)
        return {
            "runtime_mode": "cpu",
            "image_count": 1,
            "case_count": 1,
            "successful_images": 1,
            "successful_cases": 1,
            "request_success_images": 1,
            "request_success_cases": 1,
            "evaluation_mode": "technical_coverage",
            "quality_basis": "coverage_only",
            "image_results": [{"actual": "read", "error": ""}],
        }

    monkeypatch.setattr(smoke, "run_smoke", fake_run)
    original_mkdir = Path.mkdir
    def readonly_install_mkdir(path, *args, **kwargs):
        if path.parent == smoke.PROJECT_ROOT:
            raise PermissionError("Read-only installation directory")
        return original_mkdir(path, *args, **kwargs)
    monkeypatch.setattr(Path, "mkdir", readonly_install_mkdir)
    result = smoke.run_release_smoke(
        runtime,
        model,
        projector,
        image,
        require_gpu=False,
    )

    assert result["successful_images"] == 1
    assert captured["assets"].server_path == runtime / "llama-server.exe"
    assert captured["assets"].model_path == model
    assert captured["assets"].projector_path == projector
    manifest = captured["manifest"]
    assert manifest["evaluation_mode"] == "technical_coverage"
    assert manifest["cases"][0]["sample_source"] == str(image)
    assert captured["manifest_path"].parent.parent != smoke.PROJECT_ROOT
    assert not captured["manifest_path"].parent.exists()


def test_release_smoke_runs_with_absolute_sample_source(monkeypatch, tmp_path: Path) -> None:
    image = tmp_path / "sample.png"
    image.write_bytes(b"controlled fixture")
    captured_paths = []

    class FakeVisionRuntime:
        def __init__(self, *args, **kwargs):
            self.state = SimpleNamespace(name="ready", detail="", mode="cpu", base_url="http://vision")

        def start(self):
            return self.state

        def stop(self):
            pass

    class FakeProvider:
        def __init__(self, **kwargs):
            pass

        def transcribe_screenshot(self, parts, **kwargs):
            return SimpleNamespace(text="recognized")

    monkeypatch.setattr(
        smoke,
        "validate_release_inputs",
        lambda *_args: SimpleNamespace(server_path=tmp_path / "server", model_path=tmp_path / "model", projector_path=tmp_path / "projector"),
    )
    monkeypatch.setattr(smoke, "run_smoke", benchmark.run_smoke)
    monkeypatch.setattr(benchmark, "LocalVisionRuntime", FakeVisionRuntime)
    monkeypatch.setattr(benchmark, "LocalMultimodalProvider", FakeProvider)
    monkeypatch.setattr(benchmark, "build_windows_ocr_hint", lambda *_args: "")
    monkeypatch.setattr(
        benchmark,
        "image_parts",
        lambda path, **_kwargs: captured_paths.append(Path(path).resolve()) or [],
    )

    result = smoke.run_release_smoke(
        tmp_path / "runtime",
        tmp_path / "model.gguf",
        tmp_path / "projector.gguf",
        image,
    )

    assert captured_paths == [image.resolve()]
    assert result["successful_images"] == 1
    assert result["manifest"] == "generated_ephemeral"


def test_functional_complete_rejects_missing_image_results() -> None:
    result = {
        "evaluation_mode": "technical_coverage",
        "image_count": 1,
        "case_count": 1,
        "request_success_images": 1,
        "request_success_cases": 1,
        "successful_images": 1,
        "successful_cases": 1,
        "image_results": [],
    }

    assert smoke._functional_complete(result) is False


def test_parser_requires_release_asset_arguments() -> None:
    parser = smoke.build_parser()

    with pytest.raises(SystemExit):
        parser.parse_args([])

    args = parser.parse_args([
        "--runtime-dir", "runtime",
        "--model", "model.gguf",
        "--projector", "projector.gguf",
        "--image", "sample.png",
    ])
    assert args.runtime_dir == Path("runtime")
    assert args.require_gpu is False


def test_parser_exposes_validate_only() -> None:
    args = smoke.build_parser().parse_args([
        "--runtime-dir", "runtime",
        "--model", "model.gguf",
        "--projector", "projector.gguf",
        "--image", "sample.png",
        "--validate-only",
    ])

    assert args.validate_only is True


def test_packaged_functional_smoke_is_noop_without_opt_in():
    import packaged_functional_smoke as packaged

    assert packaged.run_packaged_functional_smoke(environ={}) is None


def test_packaged_windows_ocr_smoke_preserves_counts_without_text(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    import cv2
    import ocr_backends
    import packaged_functional_smoke as packaged

    class Backend:
        def available(self):
            return True

        def recognize(self, image):
            assert image.shape == (16, 16, 3)
            return SimpleNamespace(error="", lines=[SimpleNamespace(text="PRIVATE OCR TEXT")])

    image_path = tmp_path / "測試畫面.png"
    ok, encoded = cv2.imencode(".png", np.zeros((16, 16, 3), dtype=np.uint8))
    assert ok
    image_path.write_bytes(encoded.tobytes())
    monkeypatch.setattr(cv2, "imread", lambda *_: pytest.fail("Unicode paths must use byte decoding"))
    monkeypatch.setattr(ocr_backends, "WindowsOCRBackend", Backend)
    result_path = tmp_path / "ocr.json"
    environment = {
        packaged.PACKAGED_WINDOWS_OCR_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    assert packaged.run_packaged_functional_smoke(environ=environment) == 0
    result = json.loads(result_path.read_text(encoding="utf-8"))
    assert result["status"] == "passed"
    assert result["line_count"] == 1
    assert "PRIVATE OCR TEXT" not in result_path.read_text(encoding="utf-8")


@pytest.mark.parametrize("content", [b"", b"not an image"])
def test_packaged_windows_ocr_rejects_invalid_image_before_backend(tmp_path, monkeypatch, content):
    import ocr_backends
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "無效畫面.png"
    image_path.write_bytes(content)
    monkeypatch.setattr(ocr_backends, "WindowsOCRBackend", lambda: pytest.fail("Invalid image reached OCR"))
    result_path = tmp_path / "failed.json"
    environment = {
        packaged.PACKAGED_WINDOWS_OCR_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert json.loads(result_path.read_text(encoding="utf-8"))["status"] == "failed"


def test_packaged_knowledge_smoke_writes_only_redacted_counts(tmp_path, monkeypatch):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "knowledge-result.json"
    captured = {}

    class FakeService:
        def __init__(self, **kwargs):
            captured["init"] = kwargs

        def build_research_draft(self, title, cancel_event, *, source_urls=None):
            captured["title"] = title
            captured["source_urls"] = source_urls
            return {
                "source_mode": "explicit",
                "sources": [
                    {"status": "read", "source_id": "0123456789abcdef", "content": "secret page"}
                ],
            }

        def extract_candidate(self, draft, cancel_event):
            return json.dumps({
                "schema_version": 1,
                "title": "閃刀姬",
                "aliases": [],
                "entries": [{
                    "name": "零衣",
                    "aliases": [],
                    "kind": "character",
                    "description": "secret model text",
                    "confidence": 0.9,
                    "source_ids": ["0123456789abcdef"],
                }],
            }, ensure_ascii=False)

    import knowledge_research_service
    monkeypatch.setattr(knowledge_research_service, "KnowledgeResearchService", FakeService)
    environ = {
        packaged.PACKAGED_KNOWLEDGE_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
        packaged.PACKAGED_KNOWLEDGE_TITLE_ENV: "閃刀姬",
        packaged.PACKAGED_KNOWLEDGE_MODEL_ENV: "gpt-6-luna",
        packaged.PACKAGED_KNOWLEDGE_SOURCE_URLS_ENV: json.dumps(["https://example.test/wiki"]),
        packaged.PACKAGED_KNOWLEDGE_OPENAI_KEY_ENV: "sk-secret",
    }

    assert packaged.run_packaged_functional_smoke(environ=environ) == 0
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload == {
        "alias_count": 0,
        "entry_count": 1,
        "model_name": "gpt-6-luna",
        "readable_source_count": 1,
        "schema_version": 1,
        "smoke_kind": "knowledge_research",
        "source_count": 1,
        "source_mode": "explicit",
        "status": "passed",
    }
    persisted = result_path.read_text(encoding="utf-8")
    assert "sk-secret" not in persisted
    assert "secret page" not in persisted
    assert "secret model text" not in persisted
    assert captured["source_urls"] == ["https://example.test/wiki"]
    assert captured["init"]["model_name"] == "gpt-6-luna"
    assert captured["init"]["openai_api_key"] == "sk-secret"


def test_packaged_smoke_rejects_conflicting_modes(tmp_path):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "conflicting-result.json"
    environ = {
        packaged.PACKAGED_FUNCTIONAL_SMOKE_ENV: "1",
        packaged.PACKAGED_KNOWLEDGE_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }

    assert packaged.run_packaged_functional_smoke(environ=environ) == 2
    assert json.loads(result_path.read_text(encoding="utf-8")) == {
        "error_code": "packaged_functional_smoke_failed",
        "schema_version": 1,
        "status": "failed",
    }


def test_packaged_page_e2e_smoke_is_opt_in_and_writes_only_bbox_evidence(tmp_path, monkeypatch):
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "page-result.json"
    captured = {}
    proxy_values = {
        "HTTP_PROXY": "http://proxy.invalid:3128",
        "https_proxy": "http://proxy.invalid:3128",
        "ALL_PROXY": "socks5://proxy.invalid:1080",
        "no_proxy": "localhost,127.0.0.1",
        "CUSTOM_PROXY_HINT": "must also be removed",
    }
    for name, value in proxy_values.items():
        monkeypatch.setenv(name, value)

    def fake_page_runner(environment):
        captured["environment"] = environment
        captured["proxy_values"] = {name: os.environ.get(name) for name in proxy_values}
        return {
            "status": "passed",
            "image_width": 970,
            "image_height": 1187,
            "ocr_result_count": 1,
            "overlay_bubble_count": 1,
            "overlay_association_count": 1,
            "ocr_overlay_counts_match": True,
            "all_boxes_within_image": True,
            "boxes": [{
                "index": 1,
                "bbox_xywh": [12, 34, 56, 78],
                "within_image": True,
                "ocr_text": "PRIVATE OCR TEXT",
            }],
            "translation": "deterministic_mock",
            "translation_is_real": False,
            "python_network_policy": "non_loopback_denied",
            "translation_text": "PRIVATE TRANSLATION",
            "blocked_network_attempt_count": 0,
            "overlay_image_saved": True,
            "mock_translation_item_count": 1,
            "qt_platform": "offscreen",
            "secret": "must not persist",
        }

    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(tmp_path / "sample.png"),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    Path(environment[packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV]).write_bytes(b"image fixture")
    assert packaged.run_packaged_functional_smoke(environ={}, page_runner=fake_page_runner) is None
    assert not result_path.exists()
    assert packaged.run_packaged_functional_smoke(environ=environment, page_runner=fake_page_runner) == 0
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload == {
        "schema_version": 1,
        "status": "passed",
        "smoke_kind": "packaged_page_e2e",
        "image_width": 970,
        "image_height": 1187,
        "ocr_result_count": 1,
        "overlay_bubble_count": 1,
        "overlay_association_count": 1,
        "ocr_overlay_counts_match": True,
        "all_boxes_within_image": True,
        "boxes": [{"index": 1, "bbox_xywh": [12, 34, 56, 78], "within_image": True}],
        "translation": "deterministic_mock",
        "translation_is_real": False,
        "python_network_policy": "non_loopback_denied",
        "blocked_network_attempt_count": 0,
        "overlay_image_saved": True,
        "qt_platform": "offscreen",
        "mock_translation_item_count": 1,
    }
    persisted = result_path.read_text(encoding="utf-8")
    assert "PRIVATE OCR TEXT" not in persisted
    assert "PRIVATE TRANSLATION" not in persisted
    assert "must not persist" not in persisted
    assert captured["environment"] is environment
    assert all(value is None for value in captured["proxy_values"].values())
    assert {name: os.environ.get(name) for name in proxy_values} == proxy_values


def test_packaged_page_e2e_smoke_is_mutually_exclusive(tmp_path):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "conflicting-page-result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_WINDOWS_OCR_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(tmp_path / "sample.png"),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    Path(environment[packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV]).write_bytes(b"image fixture")
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert json.loads(result_path.read_text(encoding="utf-8")) == {
        "error_code": "packaged_functional_smoke_failed",
        "schema_version": 1,
        "status": "failed",
    }


def test_packaged_page_e2e_smoke_fails_closed_without_persisting_exception(tmp_path):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "failed-page-result.json"

    def fail_page_runner(_environment):
        raise RuntimeError("PRIVATE OCR TEXT must not persist")

    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(tmp_path / "sample.png"),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    Path(environment[packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV]).write_bytes(b"image fixture")
    assert packaged.run_packaged_functional_smoke(
        environ=environment,
        page_runner=fail_page_runner,
    ) == 2
    assert json.loads(result_path.read_text(encoding="utf-8")) == {
        "error_code": "packaged_functional_smoke_failed",
        "schema_version": 1,
        "status": "failed",
    }
    assert "PRIVATE OCR TEXT" not in result_path.read_text(encoding="utf-8")


def test_packaged_page_e2e_smoke_does_not_mark_empty_runner_result_passed(tmp_path):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "empty-page-result.json"
    image_path = tmp_path / "sample.png"
    image_path.write_bytes(b"image fixture")
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    assert packaged.run_packaged_functional_smoke(
        environ=environment,
        page_runner=lambda _environment: {},
    ) == 2
    assert json.loads(result_path.read_text(encoding="utf-8")) == {
        "error_code": "packaged_functional_smoke_failed",
        "schema_version": 1,
        "status": "failed",
    }


def test_packaged_page_e2e_rejects_result_path_alias_of_input_without_overwrite(tmp_path):
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "Page.PNG"
    image_bytes = b"original input image bytes"
    image_path.write_bytes(image_bytes)
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(tmp_path / "page.png"),
    }
    runner_called = False

    def fail_if_called(_environment):
        nonlocal runner_called
        runner_called = True
        pytest.fail("path conflict must be rejected before invoking the smoke runner")

    assert packaged.run_packaged_functional_smoke(
        environ=environment,
        page_runner=fail_if_called,
    ) == 2
    assert image_path.read_bytes() == image_bytes
    assert runner_called is False


def test_packaged_page_e2e_rejects_result_symlink_to_input_without_overwrite(tmp_path):
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "source.png"
    image_bytes = b"original input image bytes"
    image_path.write_bytes(image_bytes)
    result_path = tmp_path / "result-link.json"
    try:
        result_path.symlink_to(image_path)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is unavailable in this Windows environment")
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert image_path.read_bytes() == image_bytes


def test_packaged_page_e2e_rejects_overlay_path_alias_of_input(tmp_path):
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "source.png"
    image_bytes = b"original input image bytes"
    image_path.write_bytes(image_bytes)
    result_path = tmp_path / "result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
        packaged.PACKAGED_PAGE_E2E_OVERLAY_PATH_ENV: str(tmp_path / "." / "source.png"),
    }
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert image_path.read_bytes() == image_bytes
    assert not result_path.exists()


def test_packaged_page_e2e_rejects_ancestor_junction_before_resolve_or_read(tmp_path, monkeypatch):
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "source.png"
    image_bytes = b"original image bytes"
    image_path.write_bytes(image_bytes)
    result_path = tmp_path / "result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    checked = []

    def simulated_reparse_point(path):
        checked.append(path)
        return Path(path) == image_path.parent

    original_resolve = Path.resolve
    resolved = []

    def track_resolve(path, *args, **kwargs):
        resolved.append(path)
        return original_resolve(path, *args, **kwargs)

    monkeypatch.setattr(packaged, "_path_is_reparse_point", simulated_reparse_point)
    monkeypatch.setattr(Path, "resolve", track_resolve)
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert image_path.parent in checked
    assert resolved == []
    assert image_path.read_bytes() == image_bytes
    assert not result_path.exists()


@pytest.mark.parametrize("path_role", ["image", "result", "overlay"])
def test_packaged_page_e2e_rejects_unc_path_before_filesystem_access(tmp_path, monkeypatch, path_role):
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "source.png"
    image_path.write_bytes(b"image fixture")
    result_path = tmp_path / "result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    if path_role == "image":
        environment[packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV] = r"\\server\share\source.png"
    elif path_role == "result":
        environment[packaged.PACKAGED_SMOKE_RESULT_PATH_ENV] = r"\\server\share\result.json"
    else:
        environment[packaged.PACKAGED_PAGE_E2E_OVERLAY_PATH_ENV] = r"\\server\share\overlay.png"
    monkeypatch.setattr(
        packaged,
        "_windows_drive_type",
        lambda _root: pytest.fail("UNC paths must be rejected before volume lookup"),
    )
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert not result_path.exists()


@pytest.mark.parametrize("path_role", ["image", "result", "overlay"])
def test_packaged_page_e2e_rejects_remote_volume_before_path_access(tmp_path, monkeypatch, path_role):
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "source.png"
    image_path.write_bytes(b"image fixture")
    result_path = tmp_path / "result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    if path_role == "image":
        environment[packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV] = r"Z:\source.png"
    elif path_role == "result":
        environment[packaged.PACKAGED_SMOKE_RESULT_PATH_ENV] = r"Z:\result.json"
    else:
        environment[packaged.PACKAGED_PAGE_E2E_OVERLAY_PATH_ENV] = r"Z:\overlay.png"
    checked_roots = []

    def drive_type(root):
        checked_roots.append(root)
        return 4 if root.casefold() == "z:\\" else 3

    monkeypatch.setattr(packaged, "_windows_drive_type", drive_type)
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert "Z:\\" in checked_roots
    assert not result_path.exists()


def test_packaged_page_e2e_network_audit_guard_allows_loopback_only_per_call():
    import sys
    import packaged_functional_smoke as packaged

    start_index = packaged._install_page_e2e_network_guard()
    try:
        sys.audit("socket.connect", object(), ("127.0.0.1", 8080))
        sys.audit("socket.getaddrinfo", "localhost", 8080, 0, 0)
        with pytest.raises(RuntimeError, match="non-loopback Python network disabled"):
            sys.audit("socket.connect", object(), ("203.0.113.7", 443))
        with pytest.raises(RuntimeError, match="non-loopback Python network disabled"):
            sys.audit("socket.getaddrinfo", "proxy.example.test", 443, 0, 0)
        assert len(packaged._NETWORK_ATTEMPTS) == start_index + 2
    finally:
        packaged._deactivate_page_e2e_network_guard()

    assert packaged._NETWORK_AUDIT_ACTIVE is False
    # sys.addaudithook is permanent, so prove it is inert after this smoke call.
    sys.audit("socket.connect", object(), ("203.0.113.8", 443))
    assert len(packaged._NETWORK_ATTEMPTS) == start_index + 2


def test_packaged_page_e2e_rejects_oversized_file_before_read_or_decode(tmp_path, monkeypatch):
    import cv2
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "oversized.png"
    image_path.write_bytes(b"12345")
    result_path = tmp_path / "oversized-result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    monkeypatch.setattr(packaged, "PACKAGED_PAGE_E2E_MAX_IMAGE_BYTES", 4)
    monkeypatch.setattr(cv2, "imdecode", lambda *_args, **_kwargs: pytest.fail("oversized input reached decoder"))
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert image_path.read_bytes() == b"12345"
    assert json.loads(result_path.read_text(encoding="utf-8"))["status"] == "failed"


def test_packaged_page_e2e_rejects_oversized_header_before_opencv_decode(tmp_path, monkeypatch):
    import cv2
    import packaged_functional_smoke as packaged

    image_path = tmp_path / "oversized-header.png"
    ok, encoded = cv2.imencode(".png", np.zeros((2, 2, 3), dtype=np.uint8))
    assert ok
    image_path.write_bytes(encoded.tobytes())
    result_path = tmp_path / "oversized-header-result.json"
    environment = {
        packaged.PACKAGED_PAGE_E2E_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: str(image_path),
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }
    monkeypatch.setattr(packaged, "PACKAGED_PAGE_E2E_MAX_IMAGE_PIXELS", 1)
    monkeypatch.setattr(cv2, "imdecode", lambda *_args, **_kwargs: pytest.fail("oversized image reached OpenCV"))
    assert packaged.run_packaged_functional_smoke(environ=environment) == 2
    assert json.loads(result_path.read_text(encoding="utf-8"))["status"] == "failed"


def test_packaged_page_e2e_overlay_writer_never_overwrites_existing_file(tmp_path):
    import packaged_functional_smoke as packaged

    overlay_path = tmp_path / "overlay.png"
    original = b"existing output"
    overlay_path.write_bytes(original)
    with pytest.raises(FileExistsError):
        packaged._write_overlay_image_exclusive(overlay_path, b"new image")
    assert overlay_path.read_bytes() == original


def test_packaged_functional_smoke_writes_redacted_success_summary(tmp_path):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "packaged-result.json"
    captured = {}

    def fake_runner(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return {
            "runtime_mode": "gpu",
            "evaluation_mode": "technical_coverage",
            "image_count": 1,
            "case_count": 1,
            "successful_images": 1,
            "successful_cases": 1,
            "request_success_images": 1,
            "request_success_cases": 1,
            "image_results": [{"actual": "不要寫入結果的原文", "error": ""}],
        }

    environ = {
        packaged.PACKAGED_FUNCTIONAL_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
        packaged.PACKAGED_SMOKE_RUNTIME_DIR_ENV: "runtime",
        packaged.PACKAGED_SMOKE_MODEL_PATH_ENV: "model.gguf",
        packaged.PACKAGED_SMOKE_PROJECTOR_PATH_ENV: "mmproj.gguf",
        packaged.PACKAGED_SMOKE_IMAGE_PATH_ENV: "sample.png",
        packaged.PACKAGED_SMOKE_REQUIRE_GPU_ENV: "1",
    }

    assert packaged.run_packaged_functional_smoke(environ=environ, runner=fake_runner) == 0
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload["status"] == "passed"
    assert payload["evaluation_mode"] == "technical_coverage"
    assert payload["successful_images"] == 1
    assert "不要寫入結果的原文" not in result_path.read_text(encoding="utf-8")
    assert captured["kwargs"]["require_gpu"] is True

    # CPU-only sandbox explicitly sets zero GPU layers; positive-only parsing
    # must remain in force for timeouts and context size, not this field.
    environ[packaged.PACKAGED_SMOKE_REQUIRE_GPU_ENV] = "0"
    environ[packaged.PACKAGED_SMOKE_FORCE_CPU_ENV] = "1"
    environ[packaged.PACKAGED_SMOKE_GPU_LAYERS_ENV] = "0"
    assert packaged.run_packaged_functional_smoke(environ=environ, runner=fake_runner) == 0
    assert captured["kwargs"]["gpu_layers"] == 0
    assert captured["kwargs"]["force_cpu"] is True
    environ[packaged.PACKAGED_SMOKE_GPU_LAYERS_ENV] = "-1"
    assert packaged.run_packaged_functional_smoke(environ=environ, runner=fake_runner) == 2
    environ[packaged.PACKAGED_SMOKE_GPU_LAYERS_ENV] = "0"
    environ[packaged.PACKAGED_SMOKE_TIMEOUT_ENV] = "0"
    assert packaged.run_packaged_functional_smoke(environ=environ, runner=fake_runner) == 2


def test_packaged_functional_smoke_writes_fail_closed_result(tmp_path):
    import json
    import packaged_functional_smoke as packaged

    result_path = tmp_path / "packaged-result.json"
    environ = {
        packaged.PACKAGED_FUNCTIONAL_SMOKE_ENV: "1",
        packaged.PACKAGED_SMOKE_RESULT_PATH_ENV: str(result_path),
    }

    def fail_runner(*args, **kwargs):
        raise RuntimeError("raw prompt must not be persisted")

    assert packaged.run_packaged_functional_smoke(environ=environ, runner=fail_runner) == 2
    payload = json.loads(result_path.read_text(encoding="utf-8"))
    assert payload == {
        "error_code": "packaged_functional_smoke_failed",
        "schema_version": 1,
        "status": "failed",
    }
    assert "raw prompt" not in result_path.read_text(encoding="utf-8")
