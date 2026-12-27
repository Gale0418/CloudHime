from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = ROOT.parent
_SPEC = importlib.util.spec_from_file_location(
    "cloudhime_dependency_contract",
    ROOT / "packaging" / "dependency_contract.py",
)
assert _SPEC is not None and _SPEC.loader is not None
contract = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(contract)


def _item(
    name: str,
    version: str,
    *,
    requested: bool,
    sha256: str,
    requires_dist: list[str] | None = None,
    license_expression: str | None = "MIT",
) -> dict:
    metadata = {
        "name": name,
        "version": version,
        "requires_dist": requires_dist or [],
    }
    if license_expression is not None:
        metadata["license_expression"] = license_expression
    return {
        "download_info": {
            "url": f"https://files.example.test/{name}-{version}-py3-none-any.whl",
            "archive_info": {"hashes": {"sha256": sha256}},
        },
        "requested": requested,
        "metadata": metadata,
    }


def _report() -> dict:
    return {
        "version": "1",
        "pip_version": "26.0",
        "environment": {
            "implementation_name": "cpython",
            "platform_machine": "AMD64",
            "python_version": "3.10",
            "sys_platform": "win32",
        },
        "install": [
            _item(
                "alpha-pkg",
                "1.0.0",
                requested=True,
                sha256="a" * 64,
                requires_dist=["beta_pkg>=2"],
            ),
            _item(
                "beta_pkg",
                "2.0.0",
                requested=False,
                sha256="b" * 64,
            ),
        ],
    }


def test_target_marker_dependencies_are_required_by_lock_and_sbom_contract(tmp_path: Path):
    report = _report()
    report["install"][0]["metadata"]["requires_dist"] = [
        "exceptiongroup>=1.0.2; python_version < '3.11'"
    ]

    with pytest.raises(contract.ContractError, match="marker dependencies missing.*exceptiongroup"):
        contract.render_lock(report)

    report["install"].append(
        _item("exceptiongroup", "1.2.2", requested=False, sha256="c" * 64)
    )
    rendered = contract.render_lock(report)
    canonical = contract._canonical_with_items(
        report, contract.read_requirements(_requirements(tmp_path))
    )
    sbom = contract.build_sbom(canonical)

    assert "exceptiongroup==1.2.2 --hash=sha256:" + "c" * 64 in rendered
    assert sbom["dependencies"][0]["dependsOn"] == ["pkg:pypi/exceptiongroup@1.2.2"]


def test_marker_evaluation_uses_target_environment_not_host_python(tmp_path: Path):
    report = _report()
    report["install"][0]["metadata"]["requires_dist"] = [
        "host-only>=1; python_full_version >= '3.13'"
    ]
    report["environment"]["python_full_version"] = "3.10.14"

    contract.render_lock(report)
    canonical = contract._canonical_with_items(
        report, contract.read_requirements(_requirements(tmp_path))
    )
    assert contract.build_sbom(canonical)["dependencies"][0]["dependsOn"] == []


def test_marker_environment_missing_a_referenced_key_fails_closed():
    report = _report()
    report["install"][0]["metadata"]["requires_dist"] = [
        "host-only>=1; python_full_version >= '3.13'"
    ]

    with pytest.raises(contract.ContractError, match="incomplete.*python_full_version"):
        contract.render_lock(report)


def test_sbom_omits_unsatisfied_and_extra_marker_dependencies(tmp_path: Path):
    report = _report()
    report["install"][0]["metadata"]["requires_dist"] = [
        "beta_pkg>=2; python_version >= '3.11'",
        "extra-only>=1; extra == 'feature'",
    ]
    report["install"].append(
        _item("extra-only", "1.0.0", requested=False, sha256="c" * 64)
    )

    canonical = contract._canonical_with_items(
        report, contract.read_requirements(_requirements(tmp_path))
    )
    assert contract.build_sbom(canonical)["dependencies"][0]["dependsOn"] == []


def test_committed_py310_locks_include_anyio_marker_dependency():
    for filename in (
        "requirements-lock-win-amd64-py310.txt",
        "requirements-ci-lock-win-amd64-py310.txt",
    ):
        assert "exceptiongroup" in contract.read_lock(ROOT / filename)


def test_pure_python_opencc_dependencies_are_locked_with_supplied_wheel_hashes():
    expected = {
        "opencc-py": "ffdfd8cec7cd7661fcf959188c37b59e9e9bf9cea6c6a60b777396fb3117568f",
        "opencc-data": "60aa561acd3f0a122fad71ba141356a877bb3305c72573177c76ecb0b26e26ef",
    }
    for filename in ("requirements.txt", "requirements-ci.txt"):
        requirements = contract.read_requirements(ROOT / filename)
        assert {name: requirements[name] for name in expected} == {
            name: "1.4.2" for name in expected
        }
    for filename in (
        "requirements-lock-win-amd64-py310.txt",
        "requirements-ci-lock-win-amd64-py310.txt",
    ):
        lock = contract.read_lock(ROOT / filename)
        for name, expected_hash in expected.items():
            assert lock[name]["version"] == "1.4.2"
            assert lock[name]["hashes"] == {expected_hash}


def _requirements(tmp_path: Path, content: str = "alpha-pkg==1.0.0\n") -> Path:
    path = tmp_path / "requirements.txt"
    path.write_text(content, encoding="utf-8")
    return path


def test_report_to_cyclonedx_is_deterministic_and_preserves_graph(tmp_path: Path):
    report = _report()
    canonical = contract._canonical_with_items(report, contract.read_requirements(_requirements(tmp_path)))
    sbom = contract.build_sbom(canonical)

    assert [item["name"] for item in sbom["components"]] == ["alpha-pkg", "beta_pkg"]
    assert sbom["specVersion"] == "1.6"
    assert sbom["dependencies"][0]["dependsOn"] == ["pkg:pypi/beta-pkg@2.0.0"]
    contract.verify_sbom(sbom, canonical)
    first = json.dumps(sbom, ensure_ascii=False, sort_keys=True)
    second = json.dumps(contract.build_sbom(canonical), ensure_ascii=False, sort_keys=True)
    assert first == second


def test_missing_wheel_hash_is_rejected(tmp_path: Path):
    report = _report()
    del report["install"][0]["download_info"]["archive_info"]["hashes"]["sha256"]

    with pytest.raises(contract.ContractError, match="SHA-256"):
        contract._canonical_with_items(report, contract.read_requirements(_requirements(tmp_path)))


def test_direct_requirement_version_drift_is_rejected(tmp_path: Path):
    requirements = _requirements(tmp_path, "alpha-pkg==1.1.0\n")

    with pytest.raises(contract.ContractError, match="direct requirements mismatch"):
        contract._canonical_with_items(_report(), contract.read_requirements(requirements))


def test_missing_license_metadata_is_rejected(tmp_path: Path):
    report = _report()
    report["install"][1]["metadata"].pop("license_expression")
    report["install"][1]["metadata"]["classifier"] = []
    report["install"][1]["metadata"]["license"] = ""

    with pytest.raises(contract.ContractError, match="license metadata"):
        contract._canonical_with_items(report, contract.read_requirements(_requirements(tmp_path)))


def test_sbom_tampering_is_rejected(tmp_path: Path):
    canonical = contract._canonical_with_items(
        _report(), contract.read_requirements(_requirements(tmp_path))
    )
    sbom = contract.build_sbom(canonical)
    sbom["components"][0]["hashes"][0]["content"] = "c" * 64

    with pytest.raises(contract.ContractError, match="component drift"):
        contract.verify_sbom(sbom, canonical)


def test_direct_requirements_are_checked_against_transitive_lock_graph():
    report = _report()
    contract.validate_direct_requirements(report, {"alpha-pkg": "1.0.0"})

    with pytest.raises(contract.ContractError, match="direct requirements mismatch"):
        contract.validate_direct_requirements(report, {"alpha-pkg": "9.9.9"})


def test_committed_target_locks_are_hash_complete():
    for filename in (
        "requirements-lock-win-amd64-py310.txt",
        "requirements-ci-lock-win-amd64-py310.txt",
    ):
        lock = contract.read_lock(ROOT / filename)
        assert len(lock) > 10
        assert all(entry["hashes"] for entry in lock.values())

def test_hash_lock_matches_every_resolved_report_component(tmp_path: Path):
    report = _report()
    lock_path = tmp_path / "requirements.lock"
    lock_path.write_text(
        "alpha-pkg==1.0.0 --hash=sha256:" + "a" * 64 + "\n"
        "beta_pkg==2.0.0 --hash=sha256:" + "b" * 64 + "\n",
        encoding="utf-8",
    )

    lock = contract.read_lock(lock_path)
    contract.validate_lock(report, lock)
    rendered = contract.render_lock(report)
    assert "alpha-pkg==1.0.0 --hash=sha256:" + "a" * 64 in rendered
    assert "beta_pkg==2.0.0 --hash=sha256:" + "b" * 64 in rendered


def test_hash_lock_rejects_wrong_or_missing_artifact(tmp_path: Path):
    report = _report()
    lock_path = tmp_path / "requirements.lock"
    lock_path.write_text(
        "alpha-pkg==1.0.0 --hash=sha256:" + "c" * 64 + "\n",
        encoding="utf-8",
    )

    with pytest.raises(contract.ContractError, match="lock mismatch"):
        contract.validate_lock(report, contract.read_lock(lock_path))

def test_matrix_install_fails_fast_after_hash_lock_failure():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    start = workflow.index("  build-and-test:")
    end = workflow.index("  dependency-contract:", start)
    matrix_job = workflow[start:end]
    command = "pip install --require-hashes -r requirements-ci-lock-win-amd64-py310.txt"
    position = matrix_job.index(command) + len(command)
    following = matrix_job[position : position + 180]
    assert "if ($LASTEXITCODE -ne 0)" in following

def test_ci_fails_fast_after_dependency_install_commands():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    start = workflow.index("  dependency-contract:")
    end = workflow.index("  msix-contract:", start)
    contract_job = workflow[start:end]

    for command in (
        "& $venvPython -m pip install --upgrade pip",
        "& $venvPython -m pip install --require-hashes --report $report -r requirements-ci-lock-win-amd64-py310.txt",
    ):
        position = contract_job.index(command) + len(command)
        next_command = contract_job.find("& $venvPython -m pip", position)
        boundary = next_command if next_command >= 0 else position + 180
        following = contract_job[position:boundary]
        assert "if ($LASTEXITCODE -ne 0)" in following

def test_ci_report_is_emitted_by_the_install_under_test():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    start = workflow.index("  dependency-contract:")
    end = workflow.index("  msix-contract:", start)
    contract_job = workflow[start:end]
    install_line = next(
        line.strip()
        for line in contract_job.splitlines()
        if "pip install --require-hashes --report $report -r requirements-ci-lock-win-amd64-py310.txt" in line
    )

    assert "--report $report" in install_line
    assert "--dry-run" not in install_line
    assert "--ignore-installed" not in install_line


def test_production_and_ci_locks_keep_distinct_graphs():
    production = contract.read_lock(ROOT / "requirements-lock-win-amd64-py310.txt")
    ci = contract.read_lock(ROOT / "requirements-ci-lock-win-amd64-py310.txt")

    assert set(production) < set(ci)
    assert set(ci) - set(production) == {
        "iniconfig",
        "packaging",
        "pillow",
        "pluggy",
        "pygments",
        "pytest",
        "pytest-qt",
        "pyyaml",
        "tomli",
    }


def test_ci_produces_separate_production_dependency_contract():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    start = workflow.index("  dependency-contract:")
    end = workflow.index("  msix-contract:", start)
    contract_job = workflow[start:end]

    assert "python -m venv $prodVenv" in contract_job
    assert "--require-hashes --report $prodReport -r requirements-lock-win-amd64-py310.txt" in contract_job
    assert "--direct-requirements requirements.txt" in contract_job
    assert "--lock requirements-lock-win-amd64-py310.txt" in contract_job
    assert "--sbom-output $prodSbom" in contract_job
    assert "--sbom $prodSbom" in contract_job
    assert "cloudhime-production-pip-report.json" in contract_job
    assert "cloudhime-production-sbom.cdx.json" in contract_job

    install_start = contract_job.index("& $prodPython -m pip install --require-hashes")
    install_end = contract_job.index("& $prodPython -m pip check", install_start)
    assert "if ($LASTEXITCODE -ne 0)" in contract_job[install_start:install_end]

def test_production_dependency_commands_fail_fast():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    start = workflow.index("  dependency-contract:")
    end = workflow.index("  msix-contract:", start)
    contract_job = workflow[start:end]

    commands = (
        "& $prodPython -m pip install --upgrade pip",
        "& $prodPython -m pip install --require-hashes --report $prodReport -r requirements-lock-win-amd64-py310.txt",
        "& $prodPython -m pip check",
    )
    for command in commands:
        position = contract_job.index(command) + len(command)
        following_lines = contract_job[position:].splitlines()
        assert len(following_lines) > 1
        assert "if ($LASTEXITCODE -ne 0)" in following_lines[1]
def test_ci_declares_dependency_contract_gate():
    workflow = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "dependency-contract:" in workflow
    assert "-m pip check" in workflow
    assert "dependency_contract.py validate" in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "--direct-requirements requirements-ci.txt" in workflow
    assert "--require-hashes" in workflow
