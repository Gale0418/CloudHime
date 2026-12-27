"""Opt-in startup and graceful-shutdown check, run in an isolated process."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from PySide6.QtCore import QTimer


def lifecycle_result_path() -> Path:
    """Validate the result destination before starting the application's workers."""
    path = Path(os.environ.get("CLOUDHIME_PACKAGED_LIFECYCLE_RESULT", ""))
    if not path.is_absolute() or not path.parent.is_dir() or path.exists():
        raise ValueError("Lifecycle result must be a new absolute file in an existing directory")
    return path


def run_packaged_lifecycle_smoke(app, controller, result_path: Path) -> int:
    started = time.monotonic()
    # QWidget.close() invokes the production closeEvent and shutdown gates.
    # The parent process enforces the timeout. Only production code can quit Qt.
    QTimer.singleShot(0, controller.close)
    qt_exit_code = int(app.exec())
    ocr_thread = controller.ocr_thread
    gates = {
        "controller_closed": controller._close_app_finished,
        "ocr_thread_joined": not ocr_thread.isRunning() and ocr_thread.wait(0),
        "remote_thread_finished": controller._remote_model_shutdown_finished,
        "cleanup_thread_finished": controller._shutdown_cleanup_finished,
    }
    passed = qt_exit_code == 0 and all(gates.values())
    with result_path.open("x", encoding="utf-8") as stream:
        json.dump({
            "schema_version": 1,
            "status": "passed" if passed else "failed",
            "frozen": bool(getattr(sys, "frozen", False)),
            "qt_platform": app.platformName(),
            "qt_exit_code": qt_exit_code,
            "shutdown_gates": gates,
            "event_loop_seconds": round(time.monotonic() - started, 3),
        }, stream, indent=2)
    return 0 if passed else 1
