import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from packaged_layout_smoke import (
    PACKAGED_LAYOUT_CASE_PATH_ENV,
    PACKAGED_LAYOUT_OUTPUT_DIR_ENV,
    PACKAGED_LAYOUT_SMOKE_ENV,
    _load_cases,
    run_packaged_layout_smoke,
)


def _write_case(tmp_path: Path, *, results=None):
    image_path = tmp_path / "page.png"
    from PySide6.QtGui import QImage

    image = QImage(600, 400, QImage.Format.Format_RGB32)
    image.fill(0xFFFFFFFF)
    assert image.save(str(image_path), "PNG")
    case_path = tmp_path / "cases.json"
    case_path.write_text(json.dumps({"cases": [{
        "id": "sample",
        "image_path": str(image_path),
        "results": results or [["手動提供譯文", 30, 30, 90, 220], ["下一句。", 380, 40, 90, 180]],
    }]}), encoding="utf-8")
    return case_path, image_path


def test_not_opted_in_returns_none():
    assert run_packaged_layout_smoke(environ={}) is None


def test_rejects_unc_source(tmp_path):
    case_path = tmp_path / "cases.json"
    case_path.write_text(json.dumps({"cases": [{
        "id": "unc", "image_path": r"\\server\share\page.png",
        "results": [["x", 0, 0, 1, 1]],
    }]}), encoding="utf-8")
    with pytest.raises(ValueError, match="unc_image_path_not_allowed"):
        _load_cases({
            PACKAGED_LAYOUT_CASE_PATH_ENV: str(case_path),
            PACKAGED_LAYOUT_OUTPUT_DIR_ENV: str(tmp_path / "new-output"),
        })


def test_rejects_existing_output_and_invalid_boxes(tmp_path):
    case_path, _ = _write_case(tmp_path, results=[["bad", -1, 0, 1, 1]])
    output_dir = tmp_path / "new-output"
    with pytest.raises(ValueError, match="invalid_result_geometry"):
        _load_cases({PACKAGED_LAYOUT_CASE_PATH_ENV: str(case_path), PACKAGED_LAYOUT_OUTPUT_DIR_ENV: str(output_dir)})
    output_dir.mkdir()
    case_path.write_text(json.dumps({"cases": [{
        "id": "sample", "image_path": str(tmp_path / "page.png"),
        "results": [["ok", 0, 0, 10, 10]],
    }]}), encoding="utf-8")
    with pytest.raises(ValueError, match="output_dir_exists"):
        _load_cases({PACKAGED_LAYOUT_CASE_PATH_ENV: str(case_path), PACKAGED_LAYOUT_OUTPUT_DIR_ENV: str(output_dir)})


@pytest.mark.skipif(os.name != "nt", reason="Frozen layout QA requires native Windows Qt fonts/platform")
def test_renders_all_three_modes_and_preserves_manual_text(tmp_path):
    case_path, _ = _write_case(tmp_path)
    output_dir = tmp_path / "qa-output"
    environment = {
        PACKAGED_LAYOUT_SMOKE_ENV: "1",
        PACKAGED_LAYOUT_CASE_PATH_ENV: str(case_path),
        PACKAGED_LAYOUT_OUTPUT_DIR_ENV: str(output_dir),
    }
    code = "from packaged_layout_smoke import run_packaged_layout_smoke; import json; raise SystemExit(run_packaged_layout_smoke(environ=json.loads(" + repr(json.dumps(environment)) + ")))"
    proc = subprocess.run([sys.executable, "-X", "utf8", "-c", code],
                          cwd=Path(__file__).resolve().parents[1], capture_output=True,
                          text=True, timeout=30, env={**os.environ, "QT_QPA_PLATFORM": "windows"})
    assert proc.returncode == 0, proc.stderr
    report = json.loads((output_dir / "report.json").read_text(encoding="utf-8"))
    assert report["translation_source"] == "manual_case_input"
    assert report["ocr_or_translation_executed"] is False
    assert report["runtime"]["frozen"] is False
    assert len(report["runtime"]["executable_sha256"]) == 64
    modes = report["cases"][0]["modes"]
    assert set(modes) == {"horizontal", "vertical", "auto"}
    for mode in modes.values():
        assert all(bubble["text_preserved"] and bubble["text_fits"] for bubble in mode["bubbles"])
        assert (output_dir / mode["png"]).is_file()
