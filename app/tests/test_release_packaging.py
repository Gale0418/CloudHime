import ast
import builtins
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import zipfile
from types import SimpleNamespace

import pytest


RUNTIME_FILES = (
    "llama-server.exe",
    "llama-server-impl.dll",
    "llama-common.dll",
    "llama.dll",
    "ggml.dll",
    "ggml-base.dll",
    "ggml-cpu-x64.dll",
    "ggml-cuda.dll",
    "mtmd.dll",
    "libomp140.x86_64.dll",
    "cublas64_12.dll",
    "cublasLt64_12.dll",
    "cudart64_12.dll",
)


def _load_packaged_import_smoke():
    root = Path(__file__).resolve().parents[1]
    source_path = root / "CloudHime.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    wanted_assignments = {"PACKAGED_IMPORT_SMOKE_ENV", "PACKAGED_IMPORT_SMOKE_MODULES"}
    nodes = [
        node for node in tree.body
        if (
            isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id in wanted_assignments for target in node.targets)
        ) or (isinstance(node, ast.FunctionDef) and node.name == "run_packaged_import_smoke")
    ]
    namespace = {"os": os}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source_path), "exec"), namespace)
    return namespace["run_packaged_import_smoke"], namespace["PACKAGED_IMPORT_SMOKE_MODULES"]


def test_packaged_import_smoke_is_disabled_without_environment_flag(monkeypatch):
    smoke, _ = _load_packaged_import_smoke()
    monkeypatch.delenv("CLOUDHIME_PACKAGED_IMPORT_SMOKE", raising=False)

    def unexpected_import(*args, **kwargs):
        pytest.fail("disabled smoke must not import packaged dependencies")

    monkeypatch.setattr(builtins, "__import__", unexpected_import)
    assert smoke() is False


@pytest.mark.parametrize("missing_module", ["cv2", "shiboken6", "opencc"])
def test_packaged_import_smoke_fails_when_required_module_is_missing(monkeypatch, missing_module):
    smoke, modules = _load_packaged_import_smoke()
    monkeypatch.setenv("CLOUDHIME_PACKAGED_IMPORT_SMOKE", "1")
    original_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == missing_module:
            raise ModuleNotFoundError(f"No module named '{name}'", name=name)
        if name == "PySide6.QtCore":
            return SimpleNamespace(QObject=object)
        if name == "shiboken6":
            return SimpleNamespace(getCppPointer=lambda *_: (1,))
        if name in modules:
            return SimpleNamespace()
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ModuleNotFoundError, match=missing_module):
        smoke()


def test_packaged_import_smoke_fails_when_shiboken_cpp_pointer_is_not_callable(monkeypatch):
    smoke, modules = _load_packaged_import_smoke()
    monkeypatch.setenv("CLOUDHIME_PACKAGED_IMPORT_SMOKE", "1")

    original_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "shiboken6":
            return SimpleNamespace(getCppPointer=None)
        if name in modules:
            return SimpleNamespace()
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(
        builtins,
        "__import__",
        fake_import,
    )

    with pytest.raises(ImportError, match=r"shiboken6\.getCppPointer is required"):
        smoke()


@pytest.mark.parametrize("pointer_result", [(), (0,), ("not-a-pointer",)])
def test_packaged_import_smoke_fails_when_shiboken_cpp_pointer_is_invalid(monkeypatch, pointer_result):
    smoke, _ = _load_packaged_import_smoke()
    monkeypatch.setenv("CLOUDHIME_PACKAGED_IMPORT_SMOKE", "1")

    def fake_import(name, *args, **kwargs):
        if name == "PySide6.QtCore":
            return SimpleNamespace(QObject=object)
        return SimpleNamespace(getCppPointer=lambda *_: pointer_result)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="getCppPointer"):
        smoke()


def test_packaged_import_smoke_imports_required_modules_and_accepts_cpp_pointer(monkeypatch):
    smoke, modules = _load_packaged_import_smoke()
    monkeypatch.setenv("CLOUDHIME_PACKAGED_IMPORT_SMOKE", "1")
    imported = []
    pointer_objects = []
    opencc_calls = []
    original_import = builtins.__import__

    class FakeQObject:
        pass

    class FakeOpenCC:
        def __init__(self, config):
            opencc_calls.append(("config", config))

        def convert(self, text):
            opencc_calls.append(("convert", text))
            return "簡體中文" if text == "简体中文" else text

    def fake_import(name, *args, **kwargs):
        if name == "PySide6.QtCore":
            imported.append(name)
            return SimpleNamespace(QObject=FakeQObject)
        if name not in modules:
            return original_import(name, *args, **kwargs)
        imported.append(name)
        if name == "opencc":
            return SimpleNamespace(OpenCC=FakeOpenCC)

        def get_cpp_pointer(obj):
            pointer_objects.append(obj)
            return (1,)

        return SimpleNamespace(getCppPointer=get_cpp_pointer)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    assert smoke() is True
    assert imported == [*modules[:2], "PySide6.QtCore", *modules[2:]]
    assert {"cv2", "shiboken6"}.issubset(modules)
    assert "opencc" in modules
    assert len(pointer_objects) == 1
    assert isinstance(pointer_objects[0], FakeQObject)
    assert opencc_calls == [("config", "s2t"), ("convert", "简体中文")]


def test_packaged_import_smoke_fails_when_opencc_translation_differs(monkeypatch):
    smoke, modules = _load_packaged_import_smoke()
    monkeypatch.setenv("CLOUDHIME_PACKAGED_IMPORT_SMOKE", "1")
    original_import = builtins.__import__

    class FakeQObject:
        pass

    class FakeOpenCC:
        def __init__(self, config):
            assert config == "s2t"

        def convert(self, _text):
            return "简体中文"

    def fake_import(name, *args, **kwargs):
        if name == "PySide6.QtCore":
            return SimpleNamespace(QObject=FakeQObject)
        if name == "opencc":
            return SimpleNamespace(OpenCC=FakeOpenCC)
        if name in modules:
            return SimpleNamespace(getCppPointer=lambda *_: (1,))
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match="OpenCC s2t conversion"):
        smoke()


def test_release_build_contract_has_required_resources():
    root = Path(__file__).resolve().parents[1]
    script = (root / "build_exe.bat").read_text(encoding="utf-8")
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")

    assert "('assets', 'assets')" in spec
    assert "('dictionary.json', '.')" in spec
    assert "('LICENSE', '.')" in spec
    assert "('THIRD_PARTY_NOTICES.md', '.')" in spec
    assert "('build\\\\runtime', 'runtime')" in spec
    for production_module in ("CloudHime.py", "cloudhime_core.py", "cloudhime_ui.py", "cloudhime_workers.py"):
        source = (root / production_module).read_text(encoding="utf-8")
        assert "LocalGemmaProvider" not in source
    assert 'bubble_qss.txt' not in spec
    for optional_module in ('tensorflow', 'keras', 'h5py', 'tensorboard', 'jax', 'jaxlib'):
        assert optional_module in spec
    assert (root / 'LICENSE').is_file()
    assert (root / 'THIRD_PARTY_NOTICES.md').is_file()

    missing_runtime = [
        filename for filename in RUNTIME_FILES
        if not (root / "runtime" / filename).is_file()
    ]
    if missing_runtime:
        pytest.skip("runtime/ is a local release artifact; CI uses the MSIX contract job")
    for filename in RUNTIME_FILES:
        assert (root / "runtime" / filename).is_file()


def test_release_build_isolated_from_incompatible_powershell_module_path():
    root = Path(__file__).resolve().parents[1]
    script = (root / "build_exe.bat").read_text(encoding="utf-8")

    module_guard = 'set "PSModulePath=%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\Modules;%ProgramFiles%\\WindowsPowerShell\\Modules"'
    assert 'set "CLOUDHIME_ORIGINAL_PS_MODULE_PATH=%PSModulePath%"' in script
    assert module_guard in script
    assert script.index(module_guard) < script.index("powershell -NoProfile")
    assert 'set "PSModulePath=%CLOUDHIME_ORIGINAL_PS_MODULE_PATH%"' in script

def test_runtime_manifest_is_generated_and_verified():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    verifier = (root / "packaging" / "verify_release_dist.ps1").read_text(encoding="utf-8")

    assert (root / "packaging" / "runtime_manifest.py").is_file()
    assert "runtime_manifest.py" in build_script
    assert "--version" in (root / "packaging" / "runtime_manifest.py").read_text(
        encoding="utf-8"
    )
    assert "runtime-manifest.json" in verifier
    assert "Get-Sha256Hex" in verifier
    assert "file set mismatch" in verifier

def test_release_verifier_uses_streaming_sha256_without_get_file_hash():
    root = Path(__file__).resolve().parents[1]
    verifier = (root / "packaging" / "verify_release_dist.ps1").read_text(encoding="utf-8")

    assert "function Get-Sha256Hex" in verifier
    assert "SequentialScan" in verifier
    assert "1048576" in verifier
    assert "Get-FileHash" not in verifier

def test_production_requirements_are_exactly_version_pinned():
    root = Path(__file__).resolve().parents[1]
    for filename in ("requirements.txt", "requirements-ci.txt"):
        requirements = (root / filename).read_text(encoding="utf-8").splitlines()
        entries = [
            line.strip()
            for line in requirements
            if line.strip() and not line.lstrip().startswith("#")
        ]
        assert entries
        assert all("==" in entry for entry in entries), filename

def test_release_build_uses_a_separate_hash_pinned_tool_lock():
    root = Path(__file__).resolve().parents[1]
    build_lock_path = root / "requirements-build-win-amd64-py310.txt"
    build_lock = build_lock_path.read_text(encoding="utf-8")
    entries = [
        line.strip()
        for line in build_lock.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    names = {line.split("==", 1)[0].lower().replace("_", "-") for line in entries}

    assert entries
    assert names == {
        "altgraph",
        "packaging",
        "pefile",
        "pillow",
        "pyinstaller",
        "pyinstaller-hooks-contrib",
        "pywin32-ctypes",
        "setuptools",
    }
    assert all("==" in line for line in entries)
    assert all(re.search(r"--hash=sha256:[0-9a-f]{64}$", line) for line in entries)

    production = (root / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "pyinstaller" not in production
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    assert 'set "BUILD_REQUIREMENTS=requirements-build-win-amd64-py310.txt"' in build_script
    assert "%BUILD_REQUIREMENTS%" in build_script
    assert "--require-hashes" in build_script


def test_release_build_confines_pyinstaller_clean_to_build_workspace():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    normalized_script = build_script.replace("\r\n", "\n")
    config_assignment = 'set "PYINSTALLER_CONFIG_DIR=%CD%\\build\\pyinstaller-cache"'
    config_line = next(line for line in build_script.splitlines() if "PYINSTALLER_CONFIG_DIR" in line)

    first_pyinstaller = build_script.index("%PYTHON% -m PyInstaller")
    clean_command = build_script.index("%PYTHON% -m PyInstaller --noconfirm --clean CloudHime.spec")
    assert config_assignment in build_script
    assert build_script.index(config_assignment) < first_pyinstaller < clean_command
    assert "setlocal EnableExtensions" in normalized_script
    assert "endlocal" in normalized_script[clean_command:]
    assert "%LOCALAPPDATA%" not in config_line
    assert "rmdir /s /q \"%CD%\\build\\pyinstaller-cache\"" not in build_script
    assert "rmdir /s /q \"build\\pyinstaller-cache\"" not in build_script
    assert "del /q \"%CD%\\build\\pyinstaller-cache\"" not in build_script


def test_pyinstaller_config_resolves_cache_inside_isolated_config_dir(tmp_path, monkeypatch):
    configure = pytest.importorskip("PyInstaller.configure")
    isolated_config_dir = tmp_path / "pyinstaller-config"
    monkeypatch.setenv("PYINSTALLER_CONFIG_DIR", str(isolated_config_dir))

    cache_dir = Path(configure.get_config()["cachedir"]).resolve()

    assert cache_dir.is_relative_to(isolated_config_dir.resolve())


def _powershell_executable():
    return shutil.which("pwsh") or shutil.which("powershell")


def test_runtime_fetch_gate_stages_a_hash_verified_local_archive(tmp_path):
    powershell = _powershell_executable()
    if not powershell:
        pytest.skip("PowerShell is required for runtime fetch integration coverage")

    root = Path(__file__).resolve().parents[1]
    archive = tmp_path / "llama-runtime.zip"
    output = tmp_path / "runtime"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("llama-runtime/llama-server.exe", b"server-binary")
        bundle.writestr("llama-runtime/llama.dll", b"runtime-binary")
    expected_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()

    result = subprocess.run(
        [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-File",
            str(root / "packaging" / "fetch_runtime_assets.ps1"),
            "-ArchivePath",
            str(archive),
            "-ExpectedSha256",
            expected_sha256,
            "-SourceCommit",
            "a" * 40,
            "-OutputRuntimeDir",
            str(output),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (output / "llama-server.exe").read_bytes() == b"server-binary"
    assert (output / "llama-runtime-commit.txt").read_text(encoding="utf-8").strip() == "a" * 40
    metadata = json.loads((output / "runtime-source.json").read_text(encoding="utf-8"))
    assert metadata == {
        "schema_version": 1,
        "source_commit": "a" * 40,
        "archive_sha256": expected_sha256,
        "backend": "cuda",
        "architecture": "x64",
    }


def test_runtime_fetch_gate_rejects_bad_hash_and_zip_traversal(tmp_path):
    powershell = _powershell_executable()
    if not powershell:
        pytest.skip("PowerShell is required for runtime fetch integration coverage")

    root = Path(__file__).resolve().parents[1]
    script = str(root / "packaging" / "fetch_runtime_assets.ps1")
    archive = tmp_path / "unsafe-runtime.zip"
    output = tmp_path / "runtime"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("../escaped.txt", b"must-not-extract")
        bundle.writestr("llama-runtime/llama-server.exe", b"server-binary")
    expected_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()

    bad_hash = subprocess.run(
        [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-File",
            script,
            "-ArchivePath",
            str(archive),
            "-ExpectedSha256",
            "0" * 64,
            "-SourceCommit",
            "b" * 40,
            "-OutputRuntimeDir",
            str(output),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert bad_hash.returncode != 0
    assert "sha-256 mismatch" in (bad_hash.stdout + bad_hash.stderr).lower()
    assert not output.exists()

    traversal = subprocess.run(
        [
            powershell,
            "-NoLogo",
            "-NoProfile",
            "-File",
            script,
            "-ArchivePath",
            str(archive),
            "-ExpectedSha256",
            expected_sha256,
            "-SourceCommit",
            "b" * 40,
            "-OutputRuntimeDir",
            str(output),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert traversal.returncode != 0
    assert "path traversal" in (traversal.stdout + traversal.stderr).lower()
    assert not output.exists()

def test_production_release_excludes_in_process_llama_binding():
    root = Path(__file__).resolve().parents[1]
    requirements = (root / "requirements.txt").read_text(encoding="utf-8")
    dev_requirements = (root / "requirements-llama-dev.txt").read_text(encoding="utf-8")
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")

    assert "llama-cpp-python" not in requirements
    assert "llama-cpp-python==0.3.16" in dev_requirements
    excludes = spec.split("excludes=[", 1)[1].split("]", 1)[0]
    assert "llama_cpp" in excludes
    assert "_llama_cpp" in excludes
    for dev_only_module in ("PIL", "pytest", "pytest-qt", "pluggy", "iniconfig", "pygments"):
        assert dev_only_module in excludes
    assert "('build\\\\runtime', 'runtime')" in spec
    for production_module in ("CloudHime.py", "cloudhime_core.py", "cloudhime_ui.py", "cloudhime_workers.py"):
        source = (root / production_module).read_text(encoding="utf-8")
        assert "LocalGemmaProvider" not in source


def test_spec_filters_runtime_dependency_duplicates_from_analysis_binaries():
    root = Path(__file__).resolve().parents[1]
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")

    assert "runtime_source_dir" in spec
    assert "a.binaries = [" in spec
    assert "_is_duplicate_runtime_binary" in spec
    assert "source_path.is_relative_to(runtime_source_dir)" in spec
    assert "destination_path.parts[0].casefold() != \"runtime\"" in spec

def test_spec_filters_unrelated_root_icu_binaries_from_frozen_bundle():
    root = Path(__file__).resolve().parents[1]
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")

    assert "_is_conflicting_root_icu_binary" in spec
    assert '"icuuc.dll"' in spec
    assert 'name.startswith("icudt")' in spec
    assert "and not _is_conflicting_root_icu_binary(entry)" in spec

def test_source_bootstrap_does_not_require_external_model_service():
    root = Path(__file__).resolve().parents[1]
    install_script = (root / "install.ps1").read_text(encoding="utf-8")
    run_script = (root.parent / "run.bat").read_text(encoding="utf-8")

    assert "Miniconda" not in install_script
    assert "Ollama" in install_script
    assert "--version" in install_script
    assert "pythonMajor" in install_script
    assert "CONDA_PATH" not in run_script
    assert r".venv\Scripts\python.exe" in run_script

def test_release_bundle_includes_knowledge_search_dependency_and_notice():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")
    notices = (root / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")

    assert "--collect-all ddgs" not in build_script
    assert "import ddgs, lxml, primp, fake_useragent, certifi" in build_script
    assert "--exclude-module lxml" not in spec
    assert "collect_all" not in spec
    assert "collect_submodules" in spec
    assert "collect_data_files" in spec
    assert 'opencc_datas = collect_data_files("opencc_data")' in spec
    assert "*opencc_datas" in spec
    assert "ddgs.ddgs" in spec
    assert "fake_useragent_datas" in spec
    assert "certifi_datas" in spec
    assert "*fake_useragent_datas, *certifi_datas" in spec
    assert "ddgs_datas" not in spec
    assert "ddgs.dht" not in spec
    assert "ddgs.api_server" not in spec
    for argument in ("lxml.html", "lxml.etree"):
        assert argument in spec
    assert "lxml" not in spec.split("excludes=[", 1)[1].split("]", 1)[0]
    assert "ddgs" in notices.lower()
    assert "9.14.4" in notices
    assert "MIT" in notices
    assert "lxml" in notices.lower()
    assert "BSD" in notices
    assert "libxml2" in notices
    assert "libxslt" in notices
    for dependency in ("click", "primp", "httpx", "fake-useragent", "certifi"):
        assert dependency in notices

def test_release_excludes_retired_meiki_dependencies():
    root = Path(__file__).resolve().parents[1]
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")
    excluded = spec.split("excludes=[", 1)[1].split("]", 1)[0]
    hidden = spec.split("hiddenimports=[", 1)[1].split("]", 1)[0]
    app_source = (root / "CloudHime.py").read_text(encoding="utf-8")
    for name in ("meikiocr", "onnxruntime"):
        assert repr(name) in excluded
        assert name not in hidden
        assert name not in app_source
        for filename in (
            "requirements.txt", "requirements-ci.txt",
            "requirements-lock-win-amd64-py310.txt",
            "requirements-ci-lock-win-amd64-py310.txt",
        ):
            assert name not in (root / filename).read_text(encoding="utf-8").lower()
    for module in ("japanese_ocr_assets", "japanese_ocr_runtime", "japanese_ocr_rescue"):
        assert not (root / f"{module}.py").exists()


def test_release_build_runs_frozen_dependency_smoke_before_preflight():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    app_source = (root / "CloudHime.py").read_text(encoding="utf-8")

    smoke_env = "CLOUDHIME_PACKAGED_IMPORT_SMOKE"
    required_modules = (
        "cv2",
        "shiboken6",
        "opencc",
        "ddgs",
        "lxml",
        "primp",
        "fake_useragent",
        "certifi",
    )
    assert smoke_env in app_source
    assert "run_packaged_import_smoke" in app_source
    smoke_call_index = app_source.index("if run_packaged_import_smoke():")
    assert smoke_call_index < app_source.index("QApplication(sys.argv)")
    for module_name in required_modules:
        assert module_name in app_source
    assert "getCppPointer" in app_source
    assert 'OpenCC("s2t")' in app_source

    smoke_index = build_script.index('"%DIST_DIR%\\CloudHime.exe"')
    preflight_index = build_script.index("packaging\\verify_release_dist.ps1")
    assert smoke_index < preflight_index
    assert f'set "{smoke_env}=1"' in build_script
    assert f'set "{smoke_env}="' in build_script[smoke_index:]

def test_release_build_uses_locked_python_major_minor_for_packaging_steps():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")

    assert 'set "PYTHON=py -3.10-64"' in build_script
    python_commands = [
        line.strip()
        for line in build_script.splitlines()
        if line.strip().startswith("python ")
    ]
    assert python_commands == []
    assert "%PYTHON% -m PyInstaller" in build_script
    assert "%PYTHON% packaging\\runtime_manifest.py" in build_script
    assert "%PYTHON% -c \"import platform, sys" in build_script
    assert 'print(sys.executable)' in build_script
    assert build_script.count('-PythonPath "%BUILD_PYTHON_PATH%"') == 2
    assert 'if not defined BUILD_PYTHON_PATH goto :failure' in build_script
    normalized_script = build_script.replace("\r\n", "\n")
    assert 'set "BUILD_EXIT_CODE=0"\nset "BUILD_PYTHON_PROBE="\nset "PYTHON=py -3.10-64"' in normalized_script

def test_release_build_uses_the_spec_as_packaging_source_of_truth():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    build_start = build_script.index("echo Building %APP_NAME% release...")
    build_end = build_script.index("powershell -NoProfile", build_start)
    build_command = build_script[build_start:build_end]

    assert "CloudHime.spec" in build_command
    assert "CloudHime.py" not in build_command


def test_release_build_verifies_dist_and_stages_full_models_without_creating_zip():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")

    pyinstaller_index = build_script.index("%PYTHON% -m PyInstaller --noconfirm --clean CloudHime.spec")
    preflight_index = build_script.index("packaging\\verify_release_dist.ps1")
    assert pyinstaller_index < preflight_index
    assert "Release preflight failed." in build_script[preflight_index:]
    stage_index = build_script.index("packaging\\release_archive.py stage")
    assert preflight_index < stage_index
    assert "release_archive.py zip" not in build_script
    assert "ZIP_FILE" not in build_script
    assert 'echo Done: %DIST_DIR%' in build_script
    assert '-ModelBundle full' in build_script[stage_index:]


def test_release_build_stages_dependency_provenance_before_pyinstaller_and_specs_it():
    root = Path(__file__).resolve().parents[1]
    build_script = (root / "build_exe.bat").read_text(encoding="utf-8")
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")

    prepare = build_script.index("packaging\\prepare_release_provenance.ps1")
    pyinstaller = build_script.index("%PYTHON% -m PyInstaller --noconfirm")
    assert prepare < pyinstaller
    assert "provenance" in spec
    assert (root / "packaging" / "prepare_release_provenance.ps1").is_file()

def test_release_build_requires_explicit_llama_runtime_provenance():
    root = Path(__file__).resolve().parents[1]
    script = (root / "build_exe.bat").read_text(encoding="utf-8")
    normalized = script.replace("\r\n", "\n")

    assert "LLAMA_RUNTIME_COMMIT" in script
    assert "runtime\\llama-runtime-commit.txt" in normalized
    assert "runtime\\runtime-source.json" in normalized
    assert "Missing explicit llama runtime commit provenance." in script
    assert "git rev-parse HEAD" not in script

def test_release_build_uses_explicit_bounded_manifest_timeout_and_resolvable_cleanup():
    root = Path(__file__).resolve().parents[1]
    script = (root / "build_exe.bat").read_text(encoding="utf-8")

    manifest_command = next(
        line for line in script.splitlines() if "packaging\\runtime_manifest.py" in line
    )
    assert "--version-timeout 120" in manifest_command

    failure_label = ":failure"
    cleanup_label = ":cleanup"
    failure_label_index = script.index("\n:failure") + 1
    cleanup_label_index = script.index("\n:cleanup") + 1
    assert script.splitlines().count(failure_label) == 1
    assert script.splitlines().count(cleanup_label) == 1
    assert failure_label_index > script.index(manifest_command)
    assert failure_label_index < cleanup_label_index
    assert script.count("goto :failure") >= 1
    assert "set \"BUILD_EXIT_CODE=1\"" in script[
        failure_label_index:cleanup_label_index
    ]
    assert "goto :cleanup" in script[:failure_label_index]
    assert "goto :cleanup" in script[failure_label_index:cleanup_label_index]
    assert "exit /b 1" in script[cleanup_label_index:]


def test_clean_machine_smoke_script_is_environment_isolated_and_exact_cleanup():
    root = Path(__file__).resolve().parents[1]
    script_path = root / "packaging" / "test_clean_machine.ps1"
    assert script_path.is_file(), "clean-machine smoke script is missing"
    script = script_path.read_text(encoding="utf-8")

    for marker in (
        "ProcessStartInfo",
        "$processEnvironment.Clear()",
        "SystemRoot",
        "LOCALAPPDATA",
        "PATH",
        "LaunchWaitSeconds",
        "Kill()",
        "WaitForExit",
        "Get-Process -Id",
        "InvalidOperationException",
    ):
        assert marker in script
    assert "CLOUDHIME_PACKAGED_IMPORT_SMOKE" not in script
    assert "Start-Process" not in script
    assert "Ollama" not in script
    assert "Conda" not in script
    assert "python.exe" not in script.lower()


def test_production_translation_provider_has_no_inprocess_llama_path():
    root = Path(__file__).resolve().parents[1]
    production_source = (root / "translation_providers.py").read_text(encoding="utf-8")
    dev_source = (root / "dev_local_gemma_provider.py").read_text(encoding="utf-8")

    assert "LocalGemmaProvider" not in production_source
    assert "from llama_cpp import Llama" not in production_source
    assert "class LocalGemmaProvider" in dev_source
    assert "from llama_cpp import Llama" in dev_source


def test_clean_machine_uses_unique_user_sandbox_and_owned_descendant_cleanup():
    root = Path(__file__).resolve().parents[1]
    script = (root / "packaging" / "test_clean_machine.ps1").read_text(encoding="utf-8")

    assert "cloudhime-clean-machine-" in script
    assert "$sandboxRoot" in script
    assert "LOCALAPPDATA = $localAppData" in script
    assert "APPDATA = $appData" in script
    assert "TEMP = $tempRoot" in script
    assert "TMP = $tempRoot" in script
    for process_environment in ("USERPROFILE", "HOMEDRIVE", "HOMEPATH", "ProgramData"):
        assert f'GetEnvironmentVariable("{process_environment}", "Process")' in script
    assert 'GetEnvironmentVariable("ProgramData", "Machine")' not in script
    assert "Get-CimInstance Win32_Process" in script
    assert "CreateToolhelp32Snapshot" in script
    assert "GetParentMap" in script
    assert "Stop-OwnedDescendants" in script
    assert "ParentProcessId" in script
    assert "Stop-Process -Id $descendantId" in script
    assert "Remove-Item -LiteralPath $sandboxRoot" in script


def test_clean_machine_script_exposes_packaged_functional_mode():
    root = Path(__file__).resolve().parents[1]
    script = (root / "packaging" / "test_clean_machine.ps1").read_text(encoding="utf-8")

    assert "FunctionalSmoke" in script
    assert "FunctionalTimeoutSeconds" in script
    assert "AdditionalEnvironmentVariables" in script
    assert "Packaged functional smoke failed" in script


def test_frozen_spec_bundles_runtime_manifest_for_packaged_functional_smoke():
    root = Path(__file__).resolve().parents[1]
    spec = (root / "CloudHime.spec").read_text(encoding="utf-8")
    entry = (root / "CloudHime.py").read_text(encoding="utf-8")

    assert r"packaging\\runtime_manifest.py" in spec
    assert "run_packaged_functional_smoke" in entry
