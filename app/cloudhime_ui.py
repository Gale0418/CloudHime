# ==========================================
# 🌟 雲朵翻譯姬 v3.0 - 螢幕 OCR 即時翻譯工具 (邏輯修正版) (｀・ω・´)ゞ
# ==========================================
# 核心引擎: Windows OCR 優先、可選 OCR 後端
# 翻譯引擎: Google + Gemma (多模態支援)
# 架構優化: 移除多餘引用，清理過期的 Argos 備援邏輯
# ==========================================

import os
import sys
from cloudhime_logging import logger
import ctypes
import ctypes.wintypes
import hashlib
import difflib
import random
import re
import json
import time
import math
import traceback
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib import request, error
import numpy as np
import cv2
import mss

# Windows API 相關
import win32con 

# 繁簡轉換
try:
    from opencc import OpenCC
    OPENCC_AVAILABLE = True
except ImportError:
    OPENCC_AVAILABLE = False
    logger.error("⚠️ 未安裝 opencc。")

from PySide6.QtWidgets import (
    QGraphicsDropShadowEffect, QApplication, QWidget, QLabel, QVBoxLayout, QMessageBox, QFileDialog,
                               QPushButton, QToolButton, QFrame, QHBoxLayout, QButtonGroup,
                               QSlider, QLineEdit, QCheckBox, QComboBox, QPlainTextEdit,
                               QSpinBox, QSizePolicy, QSplitter, QScrollArea,
                               QGraphicsOpacityEffect, QGridLayout)
from PySide6.QtCore import (Qt, QTimer, Signal, QThread, QObject, 
                            QAbstractNativeEventFilter, QEvent, Slot)
from PySide6.QtGui import QCursor, QFontMetrics, QIcon, QPixmap, QColor, QPainter, QFont, QBrush, QFontDatabase, QLinearGradient, QShortcut, QKeySequence
from provider_health import local_model_failure_message, local_model_progress_message
from marquee_label import MarqueeLabel
from vertical_text import should_use_vertical, layout_vertical_text, paint_layout
from ui_copy import get_copy as get_visible_copy
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF
from PySide6.QtGui import QPainterPath, QPen, QRadialGradient

_ACTIVE_SHUTDOWN_THREADS = set()
_ACTIVE_REMOTE_SHUTDOWN_THREADS = set()


def _qt_object_is_valid(obj):
    if obj is None:
        return False
    try:
        from shiboken6 import isValid
    except ImportError:
        return True
    return isValid(obj)


class _ShutdownCleanupThread(QThread):
    """Run potentially blocking provider and knowledge cleanup off the GUI thread."""

    def __init__(self, worker, knowledge_worker):
        super().__init__()
        self._worker = worker
        self._knowledge_worker = knowledge_worker

    def run(self):
        if self._worker is not None:
            try:
                self._worker.cleanup()
            except Exception as exc:
                logger.error(f"[Shutdown] worker cleanup failed: {type(exc).__name__}")
        if self._knowledge_worker is not None:
            try:
                # Knowledge builds use cooperative cancellation. Keep shutdown
                # pending until their callback path and worker thread have
                # actually drained; never tear down the controller underneath
                # a still-running build.
                self._knowledge_worker.wait_for_all()
            except Exception as exc:
                logger.error(f"[Shutdown] knowledge wait failed: {type(exc).__name__}")

from themes import (
    ThemeRegistry,
    build_bubble_style,
    build_charge_bar_colors,
    build_controller_styles,
    build_selection_colors,
    build_settings_styles,
    resolve_theme,
)
from ocr_backends import discover_backends
from ocr_quality import (
    score_ocr_items as quality_score_ocr_items,
    summarize_threshold_candidate as quality_summarize_threshold_candidate,
)
from ocr_backend_installer import detect_backend_state
from ocr_refinement import (
    normalize_translation_compare_text,
    should_fallback_to_text_translation,
    is_suspiciously_short_translation,
    score_ocr_candidate_text,
    choose_better_ocr_candidate,
    merge_google_lines_into_items
)
import translation_helpers as translation_tools
import localization
from google_translation_transport import google_cooldown_remaining_seconds
from model_catalog import (
    LOCAL_MODEL_IDS,
    WORKER_DEFAULT_MODEL,
    WORKER_MODEL_CHOICES,
    WORKER_MODEL_IDS,
    get_model_spec,
)
from translation_registry import TranslationProviderRegistry, TranslationProviderRegistryConfig
from translation_providers import GemmaTranslationProvider, GoogleTranslationProvider
from openai_translation_provider import DEFAULT_OPENAI_MODEL
from settings_store import (
    RELIEF_OFFSET_MAX,
    appdata_companion_path,
    model_availability_snapshot_path,
    create_settings_paths,
    extract_backend_chain,
    load_settings_data,
    normalize_settings_payload,
    resolve_relief_offsets,
    resolve_region_opacity,
    resolve_ui_language,
    save_settings_data,
    should_migrate_to_appdata,
)
from ocr_backend_panel import OcrBackendSettingsPanel
from translation_settings_panel import TranslationSettingsPanel
from remote_model_availability_worker import RemoteModelAvailabilityWorker
from openai_connection_check import LunaConnectionResult
from remote_model_discovery import (
    DISCOVERY_STATUS_NO_KEY,
    DISCOVERY_STATUS_UNVERIFIED,
    ModelDiscoveryResult,
    filter_model_choices_for_availability,
)

from local_runtime_coordinator import LocalVisionRuntimeCoordinator
from knowledge_pack_store import KnowledgePackStore, create_knowledge_pack_paths
from knowledge_builder_worker import KnowledgeBuildWorker
from knowledge_research_service import (
    DEFAULT_GEMMA4_MODEL,
    RESEARCH_MODEL_IDS,
    KnowledgeResearchService,
)
from celestial_ui import (
    CelestialBackdropPanel,
    CelestialChevronButton,
    CelestialRemoteFrame,
    PrincessAvatar,
    chrome_icon,
    compose_settings,
    localize_settings,
    style_combo_chevrons,
    style_settings,
)
from secret_store import SecretStore, SecretStoreError
# 防止高 DPI 縮放導致座標錯位
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "0"
os.environ["QT_SCALE_FACTOR"] = "1"
STARTUP_T0 = time.perf_counter()

TRANSLATION_CACHE_LIMIT = 512
HUD_MEMORY_LIMIT = 160
HUD_OBSERVATION_LIMIT = 6
PREFERRED_TEXT_MEMORY_LIMIT = 256
API_KEY_ENV_VAR = "CLOUDHIME_GOOGLE_API_KEY"
AUTO_THRESHOLD_MIN = 50
AUTO_THRESHOLD_MAX = 250
AUTO_THRESHOLD_CANDIDATES = (50, 70, 90, 110, 130, 150, 170, 190, 220, 250)
AUTO_THRESHOLD_LOCAL_OFFSETS = (-10, 0, 10)
MAX_OCR_SCALE_FACTOR = 3.0
STREAM_RENDER_INTERVAL_MS = 40
OVERLAY_MAPPING_RETRY_INTERVAL_SECONDS = 0.5
MIN_OCR_SCALE_FACTOR = 1.0
AI_IMAGE_MAX_WIDTH = 1536
AI_TOP_CONTEXT_RATIO = 0.22
NOISE_ONLY_PATTERN = re.compile(r'^[-_=.,|/\\:;~^]+$')
HAS_CJK_PATTERN = re.compile(r'[\u3040-\u30ff\u4e00-\u9fff]')
GOOGLE_API_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_GEMMA_MODEL = WORKER_DEFAULT_MODEL
SETTINGS_PATHS = create_settings_paths(os.path.dirname(__file__))
API_KEY_SECRET_PATH = appdata_companion_path(SETTINGS_PATHS, "google_api_key.dpapi")
# Read this legacy location only during migration; no secondary credential is
# exposed in the UI or retained in the runtime model.
LEGACY_GOOGLE_API_KEY_SECONDARY_SECRET_PATH = appdata_companion_path(
    SETTINGS_PATHS, "google_api_key_secondary.dpapi"
)
OPENAI_API_KEY_SECRET_PATH = appdata_companion_path(SETTINGS_PATHS, "openai_api_key.dpapi")
APPDATA_ENV_PATH = appdata_companion_path(SETTINGS_PATHS, ".env")
LEGACY_ENV_PATH = os.path.join(os.path.dirname(__file__), ".env")
UI_ERROR_LOG_PATH = appdata_companion_path(SETTINGS_PATHS, "cloudhime_ui_errors.log")


def _read_api_key_from_env_files(env_paths) -> str:
    for env_path in env_paths:
        try:
            if not os.path.exists(env_path):
                continue
            with open(env_path, "r", encoding="utf-8") as env_file:
                for line in env_file:
                    if line.startswith(f"{API_KEY_ENV_VAR}="):
                        api_key = line.strip().split("=", 1)[1].strip()
                        if api_key:
                            return api_key
                        break
        except (OSError, UnicodeError) as exc:
            logger.warning("Failed to read API key file %s: %s", env_path, exc)
            continue
    return ""


MIN_BUBBLE_FONT_PT = 8
MIN_BUBBLE_WIDTH = 96
MIN_BUBBLE_HEIGHT = 42
LOCAL_SHRINK_MIN_TEXT_LENGTH = 32
SUPPORTED_AI_MODELS = list(WORKER_MODEL_CHOICES)
SUPPORTED_GEMMA_MODEL_NAMES = WORKER_MODEL_IDS
SCAN_MODE_FULLSCREEN = "fullscreen"
SCAN_MODE_REGION = "region"
REGION_RENDER_BUBBLE = "bubble"
REGION_RENDER_RELIEF = "relief"
REGION_RENDER_SCREENSHOT = "screenshot"

GOOGLE_BATCH_SIZE = 12
SMART_FULLSCREEN_MAX_REGIONS = 3
SMART_FULLSCREEN_MIN_AREA_RATIO = 0.015
SMART_FULLSCREEN_MAX_AREA_RATIO = 0.82
DEFAULT_AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES = 10
AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN = 1
AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX = 60
GEMMA_RATE_LIMIT_WINDOW_SEC = 60
GEMMA_RATE_LIMIT_MAX_CALLS = 15
RELIEF_BUBBLE_OPACITY = 40
RELIEF_MAX_OFFSET_PX = RELIEF_OFFSET_MAX


class _BoundedRectGrid:
    """Broad-phase index for placed caption rectangles; exact checks stay with callers."""

    def __init__(self, cell_size=128, max_cells=64):
        self.cell_size = max(1, int(cell_size))
        self.max_cells = max(1, int(max_cells))
        self.cells = {}
        self.large_rect_indices = []

    def _cell_range(self, rect):
        if not rect.isValid():
            return None
        left = rect.left() // self.cell_size
        right = rect.right() // self.cell_size
        top = rect.top() // self.cell_size
        bottom = rect.bottom() // self.cell_size
        cell_count = (right - left + 1) * (bottom - top + 1)
        if cell_count > self.max_cells:
            return None
        return left, right, top, bottom

    def insert(self, index, rect):
        cell_range = self._cell_range(rect)
        if cell_range is None:
            self.large_rect_indices.append(index)
            return
        left, right, top, bottom = cell_range
        for cell_x in range(left, right + 1):
            for cell_y in range(top, bottom + 1):
                self.cells.setdefault((cell_x, cell_y), []).append(index)

    def query(self, rect, item_count):
        cell_range = self._cell_range(rect)
        if cell_range is None:
            return range(item_count)
        left, right, top, bottom = cell_range
        candidates = set(self.large_rect_indices)
        for cell_x in range(left, right + 1):
            for cell_y in range(top, bottom + 1):
                candidates.update(self.cells.get((cell_x, cell_y), ()))
        return sorted(candidates)


def startup_log(stage, detail=""):
    elapsed_ms = (time.perf_counter() - STARTUP_T0) * 1000.0
    message = f"[Startup][{elapsed_ms:8.1f} ms] {stage}"
    if detail:
        message += f" | {detail}"
    logger.info(message)

# ==========================================
# 🛡️ 核心：Windows 原生熱鍵過濾器
# ==========================================
from cloudhime_core import is_valid_content, needs_cjk_tight_join, merge_horizontal_lines
from cloudhime_workers import OCRWorker

class GlobalHotKeyFilter(QAbstractNativeEventFilter):
    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.hotkey_id = 101  # 自定義 ID
        self.is_registered = False
        self.registered_vk = None
        self.registered_label = None

    def register_hotkey(self, hwnd):
        if self.is_registered:
            return

        user32 = ctypes.windll.user32
        modifiers_no_repeat = 0x4000
        vk_candidates = [
            (0xC0, "~"),
            (0x78, "F9"),
            (0x77, "F8"),
        ]

        for vk, label in vk_candidates:
            success = user32.RegisterHotKey(
                int(hwnd),
                self.hotkey_id,
                modifiers_no_repeat,
                vk,
            )
            if success:
                self.is_registered = True
                self.registered_vk = vk
                self.registered_label = label
                logger.info(f"[Hotkey] Registered [{label}] successfully (HWND: {hwnd})")
                return

        for vk, label in vk_candidates:
            success = user32.RegisterHotKey(
                int(hwnd),
                self.hotkey_id,
                0,
                vk,
            )
            if success:
                self.is_registered = True
                self.registered_vk = vk
                self.registered_label = label
                logger.info(f"[Hotkey] Registered [{label}] without MOD_NOREPEAT (HWND: {hwnd})")
                return

        err = ctypes.GetLastError()
        logger.error(f"[Hotkey] Registration failed after fallbacks (Error: {err})")
        owner = getattr(self.callback, "__self__", None)
        language = translation_tools.get_ui_language(owner)
        QMessageBox.warning(
            None,
            get_visible_copy("hotkey_conflict_title", language),
            get_visible_copy("hotkey_conflict_body", language, error=err),
        )

    def unregister_hotkey(self, hwnd):
        if self.is_registered:
            ctypes.windll.user32.UnregisterHotKey(int(hwnd), self.hotkey_id)
            logger.info("[Hotkey] Unregistered.")
            logger.info("🛑 快捷鍵已解除註冊")
        self.is_registered = False
        self.registered_vk = None
        self.registered_label = None

    def nativeEventFilter(self, eventType, message):
        # 攔截 Windows 系統消息
        if eventType == b"windows_generic_MSG":
            # 這裡直接用 ctypes.wintypes，不需要額外 import wintypes
            msg = ctypes.wintypes.MSG.from_address(message.__int__())
            if msg.message == win32con.WM_HOTKEY:
                if msg.wParam == self.hotkey_id:
                    self.callback() # 觸發回呼
                    return True, 0
        return False, 0

# ==========================================
# 🧹 工具函式
# ==========================================
# ==========================================
# 💬 氣泡與覆蓋層
# ==========================================
def _resource_path(relative_path):
    return os.path.abspath(
        os.path.join(os.path.dirname(__file__), relative_path)
    ).replace("\\", "/")


def _linked_numeric_input(slider, label, suffix):
    """Keep typed values and slider gestures on the same settings signal path."""
    spin = QSpinBox()
    spin.setRange(slider.minimum(), slider.maximum())
    spin.setSuffix(suffix)
    spin.setMinimumWidth(110)
    spin.setKeyboardTracking(False)
    spin.setValue(slider.value())
    label.setBuddy(spin)
    spin.valueChanged.connect(slider.setValue)
    slider.valueChanged.connect(spin.setValue)
    return spin


def _sync_numeric_inputs(window):
    for name in ("offset_x", "offset_y", "opacity"):
        spin = getattr(window, f"spin_relief_{name}")
        slider = getattr(window, f"slider_relief_{name}")
        blocked = spin.blockSignals(True)
        try:
            spin.setValue(slider.value())
        finally:
            spin.blockSignals(blocked)
        spin.setAccessibleName(getattr(window, f"lbl_relief_{name}").text())


class TransBubble(QLabel):
    def __init__(self, parent, text, x, y, w, h, is_dark_mode=False, render_mode=REGION_RENDER_BUBBLE,
                 relief_offset_x=0, relief_offset_y=0, relief_font_pt=18, relief_opacity=40, region_rect=None,
                 text_direction="horizontal"):
        super().__init__(parent)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.text_padding = 0
        self.source_rect = QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
        self.source_global_rect = QRect(self.source_rect)
        self._desired_layout_cache = None
        self.text_direction = text_direction if text_direction in ("horizontal", "auto", "vertical") else "horizontal"
        self.is_vertical_text = False
        self._vertical_paint_cache = None
        self.render_mode = render_mode if render_mode in (REGION_RENDER_BUBBLE, REGION_RENDER_RELIEF, REGION_RENDER_SCREENSHOT) else REGION_RENDER_BUBBLE
        self.relief_offset_x = max(-RELIEF_MAX_OFFSET_PX, min(RELIEF_MAX_OFFSET_PX, int(relief_offset_x)))
        self.relief_offset_y = max(-RELIEF_MAX_OFFSET_PX, min(RELIEF_MAX_OFFSET_PX, int(relief_offset_y)))
        self.relief_font_pt = max(MIN_BUBBLE_FONT_PT, int(relief_font_pt))
        self.relief_opacity = max(0, min(100, int(relief_opacity)))
        # 浮雕模式定位用的掃描框（若有，以整體掃描大框為 anchor）
        self.region_rect = QRect(int(region_rect[0]), int(region_rect[1]), max(1, int(region_rect[2])), max(1, int(region_rect[3]))) if region_rect else None
        self.setTextFormat(Qt.PlainText)
        self.setText(text)
        self.set_theme(is_dark_mode)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(self.render_mode != REGION_RENDER_RELIEF)
        self.setMargin(self.text_padding)
        self.setMouseTracking(True)
        bubble_rect, best_size = self.compute_text_layout(text, x, y, w, h)
        self.setFont(self._get_bubble_font(best_size))
        self.setGeometry(bubble_rect)
        self.show()

    def _get_bubble_font(self, size=None):
        parent = self.parentWidget()
        font = QFont(parent.font() if parent is not None else QApplication.font())
        font.setBold(True)
        if size is not None:
            font.setPointSizeF(float(size))
        return font

    def set_theme(self, theme_mode):
        theme = resolve_theme(theme_mode)
        self.theme_mode = theme.key
        self.is_dark_mode = theme.key != "light"
        if self.render_mode == REGION_RENDER_RELIEF:
            self.setStyleSheet(theme.bubble_qss(relief=True))
            self.bubble_fill_color = theme.bubble_relief_fg
            self.bubble_outline_color = theme.bubble_relief_outline
            try:
                self.style().unpolish(self)
                self.style().polish(self)
            except Exception:
                pass
            self.update()
        else:
            self.setStyleSheet(theme.bubble_qss(relief=False))
            self.bubble_fill_color = theme.bubble_fg
            self.bubble_outline_color = theme.bubble_border
            try:
                self.style().unpolish(self)
                self.style().polish(self)
            except Exception:
                pass
        self.update()
        self.repaint()

    def fit_text_strictly(self, text, w, h, max_size=30):
        font = self._get_bubble_font()
        # 扣掉 Padding，確保文字有足夠的內縮空間不會被截斷
        text_w = max(1, w - self.text_padding * 2)
        text_h = max(1, h - self.text_padding * 2)
        
        # Google Lens 風格：從氣泡高度推算起始字型大小 (1px ≈ 0.75pt)
        start_size = max(MIN_BUBBLE_FONT_PT, min(int(text_h * 0.75), 72))
        for size in range(start_size, MIN_BUBBLE_FONT_PT - 1, -1):
            font.setPointSizeF(float(size))
            measured = QFontMetrics(font).boundingRect(0, 0, max(1, text_w - 6), 0, Qt.TextWordWrap, text)
            if measured.height() <= text_h and measured.width() <= max(1, text_w - 6):
                return float(size)
        return float(MIN_BUBBLE_FONT_PT)

    def measure_text_height(self, text, w, point_size):
        font = self._get_bubble_font(point_size)
        return QFontMetrics(font).boundingRect(
            0,
            0,
            max(1, w - self.text_padding * 2),
            0,
            Qt.TextWordWrap,
            text,
        ).height()

    def text_fits_horizontal_width(self, text, width, point_size):
        # WordWrap may keep a long Latin word intact and report a taller layout
        # that still extends past the label's right edge. Include QSS padding.
        available = max(1, int(width) - self.text_padding * 2 - 6)
        metrics = QFontMetrics(self._get_bubble_font(point_size))
        return metrics.boundingRect(0, 0, available, 0, Qt.TextWordWrap, text).width() <= available

    def measure_label_height(self, text, w, point_size):
        """Measure the wrapped label through Qt's active QSS content rect."""
        original_font = self.font()
        original_text = self.text()
        try:
            if original_text != text:
                self.setText(str(text))
            self.setFont(self._get_bubble_font(point_size))
            return max(1, self.heightForWidth(max(1, int(w))))
        finally:
            self.setFont(original_font)
            if original_text != text:
                self.setText(original_text)

    def compute_bubble_layout(self, text, x, y, w, h, fixed_font_size=None, tight=False):
        parent_rect = self.parent().rect()
        fullscreen_tight = (
            tight
            and fixed_font_size is not None
            and getattr(self.parent(), "scan_mode", None) == SCAN_MODE_FULLSCREEN
        )
        viewport_w = max(1, parent_rect.width())
        viewport_h = max(1, parent_rect.height())
        extra_w = 2 if tight else 10
        extra_h = 2 if tight else 10
        base_w = max(MIN_BUBBLE_WIDTH, w + extra_w)
        base_h = max(MIN_BUBBLE_HEIGHT, h + extra_h)
        if fullscreen_tight:
            # A stale/global OCR box may be larger than the current overlay.
            # Keep every later width/height candidate inside this viewport.
            base_w = min(viewport_w, base_w)
            base_h = min(viewport_h, base_h)
        max_w_limit = 360 if tight else 460
        max_h_limit = 260 if tight else 320
        max_w = min(max(base_w, int(parent_rect.width() * (0.45 if tight else 0.55))), max(base_w, max_w_limit))
        max_h = min(max(base_h, int(parent_rect.height() * (0.25 if tight else 0.32))), max(base_h, max_h_limit))
        if fullscreen_tight:
            max_w = min(viewport_w, max_w)
            max_h = min(viewport_h, max_h)

        width_candidates = []
        width_scales = (1.0, 1.1, 1.25, 1.45, 1.75, 2.1) if tight else (1.0, 1.2, 1.45, 1.75, 2.1, 2.5, 3.0)
        for scale in width_scales:
            width_candidates.append(min(max_w, int(base_w * scale)))
        width_candidates.append(max_w)
        width_candidates = sorted(set(width_candidates))

        best_rect = QRect(x - 1, y - 1, base_w, base_h)
        best_size = float(fixed_font_size) if fixed_font_size is not None else self.fit_text_strictly(text, base_w, base_h)
        best_score = (-1, -1, 0)
        source_center_x = x + w / 2
        source_center_y = y + h / 2

        for candidate_w in width_candidates:
            if fixed_font_size is None:
                min_font_h = self.measure_text_height(text, candidate_w, MIN_BUBBLE_FONT_PT)
                candidate_h = max(base_h, min_font_h + self.text_padding * 2)
                candidate_h = min(max_h, candidate_h)
                font_size = self.fit_text_strictly(text, candidate_w, candidate_h)
                fits_min_font = self.measure_text_height(text, candidate_w, MIN_BUBBLE_FONT_PT) <= max(1, candidate_h - self.text_padding * 2)
                fits_min_font = fits_min_font and self.text_fits_horizontal_width(text, candidate_w, MIN_BUBBLE_FONT_PT)
                score = (
                    1 if fits_min_font else 0,
                    font_size,
                    -(candidate_w * candidate_h),
                )
            else:
                font_size = float(fixed_font_size)
                required_h = self.measure_text_height(text, candidate_w, font_size) + self.text_padding * 2
                candidate_h = max(base_h, required_h)
                candidate_h = min(max_h, candidate_h)
                fits_fixed_font = self.measure_text_height(text, candidate_w, font_size) <= max(1, candidate_h - self.text_padding * 2)
                fits_fixed_font = fits_fixed_font and self.text_fits_horizontal_width(text, candidate_w, font_size)
                score = (
                    1 if fits_fixed_font else 0,
                    -abs(candidate_w - base_w),
                    -(candidate_w * candidate_h),
                )
            if score > best_score:
                left = int(round(source_center_x - candidate_w / 2))
                top = int(round(source_center_y - candidate_h / 2))
                left = max(0, min(left, parent_rect.width() - candidate_w))
                top = max(0, min(top, parent_rect.height() - candidate_h))
                best_rect = QRect(left, top, candidate_w, candidate_h)
                best_size = font_size
                best_score = score

        if fullscreen_tight and best_score[0] == 1:
            # QSS border/padding can make QLabel need more height than the
            # QFontMetrics estimate. Use the already bounded tight viewport
            # height before reducing the requested font size.
            local_max_h = min(parent_rect.height(), max_h)
            original_width = best_rect.width()
            required_h = self.measure_label_height(text, best_rect.width(), best_size)
            if required_h <= local_max_h:
                candidate_h = max(base_h, required_h)
                if candidate_h > best_rect.height():
                    left = int(round(source_center_x - best_rect.width() / 2))
                    top = int(round(source_center_y - candidate_h / 2))
                    left = max(0, min(left, parent_rect.width() - best_rect.width()))
                    top = max(0, min(top, parent_rect.height() - candidate_h))
                    best_rect = QRect(left, top, best_rect.width(), candidate_h)
            if original_width > int(base_w * 1.25):
                # Height growth above is the safe fallback. Independently try
                # a small font reduction to recover width when it still yields
                # a narrower, fully fitting QLabel layout within the same cap.
                minimum_local_size = max(MIN_BUBBLE_FONT_PT, int(fixed_font_size) - 4)
                local_width_limit = min(
                    original_width - 1,
                    max(base_w, int(base_w * 1.45)),
                )
                local_widths = [width for width in width_candidates if width <= local_width_limit]
                if base_w not in local_widths:
                    local_widths.insert(0, base_w)
                fitted_size = None
                for size in range(int(fixed_font_size) - 1, minimum_local_size - 1, -1):
                    for candidate_w in sorted(set(local_widths)):
                        required_h = self.measure_label_height(text, candidate_w, size)
                        candidate_h = max(base_h, required_h)
                        if candidate_h > local_max_h:
                            continue
                        if not self.text_fits_horizontal_width(text, candidate_w, size):
                            continue

                        left = int(round(source_center_x - candidate_w / 2))
                        top = int(round(source_center_y - candidate_h / 2))
                        left = max(0, min(left, parent_rect.width() - candidate_w))
                        top = max(0, min(top, parent_rect.height() - candidate_h))
                        best_rect = QRect(left, top, candidate_w, candidate_h)
                        best_size = float(size)
                        best_score = (1, -abs(candidate_w - base_w), -(candidate_w * candidate_h))
                        fitted_size = size
                        break
                    if fitted_size is not None:
                        break

            # QFontMetrics may have marked the original candidate as fitting
            # even though the styled QLabel still clips. If the tight height
            # cap was not enough, lower the font one point at a time and accept
            # only a size whose real QLabel height fits the same bounded box.
            if self.measure_label_height(text, best_rect.width(), best_size) > best_rect.height():
                for size in range(int(best_size) - 1, MIN_BUBBLE_FONT_PT - 1, -1):
                    required_h = self.measure_label_height(text, best_rect.width(), size)
                    candidate_h = max(base_h, required_h)
                    if candidate_h > local_max_h:
                        continue
                    best_size = float(size)
                    best_rect = QRect(best_rect)
                    best_rect.setHeight(candidate_h)
                    left = int(round(source_center_x - best_rect.width() / 2))
                    top = int(round(source_center_y - candidate_h / 2))
                    best_rect.moveTo(
                        max(0, min(left, parent_rect.width() - best_rect.width())),
                        max(0, min(top, parent_rect.height() - candidate_h)),
                    )
                    break

        if (
            fixed_font_size is not None
            and best_score[0] == 0
            and len("".join(str(text).split())) >= LOCAL_SHRINK_MIN_TEXT_LENGTH
        ):
            # Keep an oversized translation near its OCR anchor by reducing the
            # requested size only for long text that no local candidate can fit.
            for size in range(int(fixed_font_size) - 1, MIN_BUBBLE_FONT_PT - 1, -1):
                fitted_rect = None
                fitted_score = None
                for candidate_w in width_candidates:
                    required_h = self.measure_text_height(text, candidate_w, size)
                    candidate_h = max(base_h, required_h + self.text_padding * 2)
                    candidate_h = min(max_h, candidate_h)
                    if required_h > max(1, candidate_h - self.text_padding * 2):
                        continue

                    score = (-abs(candidate_w - base_w), -(candidate_w * candidate_h))
                    if fitted_score is None or score > fitted_score:
                        left = int(round(source_center_x - candidate_w / 2))
                        top = int(round(source_center_y - candidate_h / 2))
                        left = max(0, min(left, parent_rect.width() - candidate_w))
                        top = max(0, min(top, parent_rect.height() - candidate_h))
                        fitted_rect = QRect(left, top, candidate_w, candidate_h)
                        fitted_score = score

                if fitted_rect is not None:
                    best_rect = fitted_rect
                    best_size = float(size)
                    best_score = (1, *fitted_score)
                    break

        if fixed_font_size is not None and best_score[0] == 0:
            # Prefer the requested size, expanding before reducing an oversized caption.
            expanded_w = max(1, parent_rect.width())
            expanded_h = max(1, parent_rect.height())
            for size in range(int(fixed_font_size), MIN_BUBBLE_FONT_PT - 1, -1):
                required_h = self.measure_text_height(text, expanded_w, size) + self.text_padding * 2
                if required_h <= expanded_h or size == MIN_BUBBLE_FONT_PT:
                    best_size = float(size)
                    height = min(expanded_h, max(MIN_BUBBLE_HEIGHT, required_h))
                    top = max(0, min(int(round(source_center_y - height / 2)), expanded_h - height))
                    best_rect = QRect(0, top, expanded_w, height)
                    break

        if fullscreen_tight:
            # Enforce the final geometry against QLabel's real wrapping result,
            # including the full-overlay fallback above. Reflow can then avoid
            # neighboring captions using this final, fitted rectangle.
            is_full_width = best_rect.width() >= viewport_w
            fit_h_limit = viewport_h if is_full_width else min(max_h, viewport_h)

            def set_fitted_rect(width, height):
                width = min(viewport_w, max(1, int(width)))
                height = min(viewport_h, max(1, int(height)))
                left = int(round(source_center_x - width / 2))
                top = int(round(source_center_y - height / 2))
                left = max(0, min(left, viewport_w - width))
                top = max(0, min(top, viewport_h - height))
                return QRect(left, top, width, height)

            required_h = self.measure_label_height(text, best_rect.width(), best_size)
            candidate_h = max(base_h, required_h)
            if candidate_h <= fit_h_limit:
                if candidate_h > best_rect.height():
                    best_rect = set_fitted_rect(best_rect.width(), candidate_h)
            else:
                fitted = False
                for size in range(int(best_size) - 1, MIN_BUBBLE_FONT_PT - 1, -1):
                    required_h = self.measure_label_height(text, best_rect.width(), size)
                    candidate_h = max(base_h, required_h)
                    if candidate_h > fit_h_limit:
                        continue
                    best_size = float(size)
                    best_rect = set_fitted_rect(best_rect.width(), candidate_h)
                    fitted = True
                    break

                if not fitted and not is_full_width:
                    # Keep the existing last-resort full-viewport placement,
                    # but only claim a fit when QLabel confirms it at that width.
                    for size in range(int(best_size), MIN_BUBBLE_FONT_PT - 1, -1):
                        required_h = self.measure_label_height(text, viewport_w, size)
                        if required_h > viewport_h:
                            continue
                        best_size = float(size)
                        best_rect = set_fitted_rect(viewport_w, max(base_h, required_h))
                        fitted = True
                        break

        return best_rect, best_size

    def compute_relief_layout(self, text, x, y, w, h):
        parent_rect = self.parent().rect()
        font_size = float(self.relief_font_pt)

        # 單行量測：用實際字型寬度決定氣泡大小，不換行
        font = self._get_bubble_font(font_size)
        fm = QFontMetrics(font)
        bubble_w = fm.horizontalAdvance(text) + self.text_padding * 2
        bubble_h = fm.height() + self.text_padding * 2
        bubble_w = max(bubble_w, max(MIN_BUBBLE_WIDTH, w))
        bubble_h = max(bubble_h, max(MIN_BUBBLE_HEIGHT, h))

        source_center_x = x + w / 2
        source_center_y = y + h / 2
        left = int(round(source_center_x - bubble_w / 2))
        top = int(round(source_center_y - bubble_h / 2))
        left = max(0, min(left, parent_rect.width() - bubble_w))
        top = max(0, min(top, parent_rect.height() - bubble_h))
        cand = QRect(left, top, bubble_w, bubble_h)
        cand.translate(self.relief_offset_x, self.relief_offset_y)
        cand = QRect(
            max(0, min(cand.x(), parent_rect.width() - cand.width())),
            max(0, min(cand.y(), parent_rect.height() - cand.height())),
            cand.width(),
            cand.height(),
        )
        return cand, font_size

    def _offset_text_rect(self, rect):
        parent_rect = self.parent().rect()
        return QRect(
            max(0, min(rect.x() + self.relief_offset_x, parent_rect.width() - rect.width())),
            max(0, min(rect.y() + self.relief_offset_y, parent_rect.height() - rect.height())),
            rect.width(), rect.height(),
        )

    def compute_text_layout(self, text, x, y, w, h):
        """Use the saved text controls for both streaming and completed captions."""
        self.is_vertical_text = False
        anchor = self.region_rect if self.render_mode == REGION_RENDER_SCREENSHOT and self.region_rect else QRect(x, y, w, h)
        if self.render_mode != REGION_RENDER_RELIEF and len(str(text)) <= 2000 and should_use_vertical(
            text, anchor.width(), anchor.height(), self.text_direction,
        ):
            vertical = self.compute_vertical_bubble_layout(text, anchor)
            if vertical is not None:
                self.is_vertical_text = True
                return vertical
        if self.render_mode == REGION_RENDER_RELIEF:
            return self.compute_relief_layout(text, x, y, w, h)
        if self.render_mode == REGION_RENDER_SCREENSHOT:
            return self.compute_screenshot_layout(text, x, y, w, h)
        rect, size = self.compute_bubble_layout(
            text, x, y, w, h, fixed_font_size=self.relief_font_pt, tight=True,
        )
        return self._offset_text_rect(rect), size

    def compute_vertical_bubble_layout(self, text, anchor):
        """Try a bounded source-sized vertical caption, then fall back to horizontal."""
        if len(str(text)) > 2000:
            return None
        bounds = self.parentWidget().rect()
        if bounds.width() <= 12 or bounds.height() <= 12:
            return None
        base_w = min(bounds.width(), max(28, anchor.width()))
        base_h = min(bounds.height(), max(36, anchor.height()))
        widths = sorted({base_w, min(bounds.width(), max(base_w, int(base_w * 1.5))),
                         min(bounds.width(), max(base_w, int(base_w * 2)))})
        heights = sorted({base_h, min(bounds.height(), max(base_h, int(base_h * 1.25)))})
        # If the largest allowed box cannot fit at minimum size, every smaller
        # box/larger font will also fail. Avoid repeated GUI-thread layout work.
        if not layout_vertical_text(str(text), self._get_bubble_font(MIN_BUBBLE_FONT_PT),
                                    widths[-1] - 12, heights[-1] - 12).fits:
            return None
        sizes = range(min(72, int(self.relief_font_pt)), MIN_BUBBLE_FONT_PT - 1, -1)
        for size in sizes:
            for width, height in sorted(((cw, ch) for cw in widths for ch in heights), key=lambda v: v[0] * v[1]):
                layout = layout_vertical_text(str(text), self._get_bubble_font(size), width - 12, height - 12)
                if not layout.fits:
                    continue
                left = round(anchor.center().x() - width / 2)
                top = round(anchor.center().y() - height / 2)
                rect = QRect(max(0, min(left, bounds.width() - width)),
                             max(0, min(top, bounds.height() - height)), width, height)
                return self._offset_text_rect(rect), float(size)
        return None

    def _desired_layout_cache_key(self, text, x, y, w, h):
        """Describe every live Qt input that can change a bubble/relief layout."""
        try:
            if self.render_mode not in (REGION_RENDER_BUBBLE, REGION_RENDER_RELIEF):
                return None
            parent = self.parentWidget()
            app = QApplication.instance()
            if parent is None or app is None:
                return None

            def screen_signature(screen):
                if screen is None:
                    return None
                return (
                    str(screen.name()),
                    float(screen.devicePixelRatio()),
                    float(screen.logicalDotsPerInchX()),
                    float(screen.logicalDotsPerInchY()),
                )

            def style_signature(style):
                from shiboken6 import getCppPointer

                meta_object = style.metaObject()
                return (
                    str(meta_object.className()),
                    str(style.objectName()),
                    tuple(int(pointer) for pointer in getCppPointer(style)),
                )

            return (
                str(text),
                (int(x), int(y), int(w), int(h)),
                tuple(int(value) for value in self.source_rect.getRect()),
                tuple(int(value) for value in parent.rect().getRect()),
                getattr(parent, "scan_mode", None),
                getattr(parent, "render_mode", None), self.render_mode,
                self.text_direction,
                tuple(getattr(parent, "scan_region", None) or ()),
                tuple(self.region_rect.getRect()) if self.region_rect is not None else None,
                int(self.relief_font_pt), int(self.relief_offset_x), int(self.relief_offset_y),
                str(self.theme_mode), str(self.styleSheet()),
                bool(self.wordWrap()), int(self.margin()), int(self.indent()),
                int(self.text_padding), str(self.textFormat()),
                tuple(
                    int(value)
                    for value in (
                        self.contentsMargins().left(),
                        self.contentsMargins().top(),
                        self.contentsMargins().right(),
                        self.contentsMargins().bottom(),
                    )
                ),
                str(self.alignment()), str(self.layoutDirection()),
                parent.font().toString(), QApplication.font().toString(),
                self._get_bubble_font(self.relief_font_pt).toString(),
                str(parent.styleSheet()), str(app.styleSheet()),
                style_signature(self.style()), style_signature(parent.style()),
                style_signature(app.style()),
                float(self.devicePixelRatioF()), float(parent.devicePixelRatioF()),
                screen_signature(self.screen()), screen_signature(app.primaryScreen()),
            )
        except Exception:
            # Qt can briefly expose incomplete style/screen state during
            # teardown or monitor changes. Layout remains correct without cache.
            return None

    def compute_cached_text_layout(self, text, x, y, w, h):
        """Cache only the anchor-relative layout, never the reflow placement."""
        key = self._desired_layout_cache_key(text, x, y, w, h)
        cached = self._desired_layout_cache
        if key is not None and cached is not None and key == cached[0]:
            return QRect(cached[1]), float(cached[2])

        self._desired_layout_cache = None
        rect, size = self.compute_text_layout(text, x, y, w, h)
        if key is not None:
            self._desired_layout_cache = (key, QRect(rect), float(size))
        return QRect(rect), float(size)

    def clear_desired_layout_cache(self):
        self._desired_layout_cache = None

    def compute_screenshot_layout(self, text, x, y, w, h):
        parent_rect = self.parent().rect()
        anchor = self.region_rect if self.region_rect is not None else QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
        width = min(anchor.width(), parent_rect.width())
        height = min(anchor.height(), parent_rect.height())
        font_size = float(self.relief_font_pt)
        if (self.measure_text_height(text, width, font_size) + self.text_padding * 2 > height
                or not self.text_fits_horizontal_width(text, width, font_size)):
            # Keep the selection as the viewport, expanding around its center
            # only when the requested font cannot fit the translated text.
            expanded, font_size = self.compute_bubble_layout(
                text, *anchor.getRect(), fixed_font_size=self.relief_font_pt,
            )
            width = min(parent_rect.width(), max(width, expanded.width()))
            height = min(parent_rect.height(), max(height, expanded.height()))

        # The styled QLabel can need more height than QFontMetrics predicts.
        # Measure the live widget at its final width before centering it in the
        # selection. For text beyond the viewport's capacity, use the widest
        # viewport layout and minimum font, while keeping geometry bounded.
        required_height = self.measure_label_height(text, width, font_size)
        if required_height > parent_rect.height():
            width = parent_rect.width()
            fitted_size = None
            for size in range(int(font_size), MIN_BUBBLE_FONT_PT - 1, -1):
                required_height = self.measure_label_height(text, width, size)
                if required_height <= parent_rect.height():
                    fitted_size = float(size)
                    break
            if fitted_size is None:
                font_size = float(MIN_BUBBLE_FONT_PT)
                height = parent_rect.height()
            else:
                font_size = fitted_size
                height = max(height, required_height)
        elif required_height > height:
            height = required_height

        left = int(round(anchor.x() + (anchor.width() - width) / 2))
        top = int(round(anchor.y() + (anchor.height() - height) / 2))
        base_rect = QRect(
            max(0, min(left, parent_rect.width() - width)),
            max(0, min(top, parent_rect.height() - height)),
            width, height,
        )
        return self._offset_text_rect(base_rect), font_size

    def _rect_overlap_area(self, first, second):
        ix1 = max(first.left(), second.left())
        iy1 = max(first.top(), second.top())
        ix2 = min(first.right(), second.right())
        iy2 = min(first.bottom(), second.bottom())
        if ix2 <= ix1 or iy2 <= iy1:
            return 0
        return (ix2 - ix1) * (iy2 - iy1)

    def paintEvent(self, event):
        if self.is_vertical_text:
            # Draw the same styled background as QLabel without its horizontal text.
            from PySide6.QtWidgets import QStyle, QStyleOption
            painter = QPainter(self)
            option = QStyleOption()
            option.initFrom(self)
            self.style().drawPrimitive(QStyle.PE_Widget, option, painter, self)
            painter.setRenderHint(QPainter.Antialiasing)
            rect = self.rect().adjusted(6, 6, -6, -6)
            key = (self.text(), self.font().toString(), rect.width(), rect.height(), self.logicalDpiY())
            if self._vertical_paint_cache is None or self._vertical_paint_cache[0] != key:
                self._vertical_paint_cache = (key, layout_vertical_text(
                    self.text(), self.font(), rect.width(), rect.height(),
                ))
            paint_layout(painter, rect, self._vertical_paint_cache[1], self.font(), QColor(self.bubble_fill_color))
            painter.end()
            return
        if self.render_mode != REGION_RENDER_RELIEF:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(self.text_padding, self.text_padding, -self.text_padding, -self.text_padding)
        font = self.font()
        painter.setFont(font)
        fill = QColor(getattr(self, "bubble_fill_color", "#FFFFFF"))
        outline = QColor(getattr(self, "bubble_outline_color", "rgba(0, 0, 0, 220)"))
        painter.setBrush(Qt.NoBrush)
        flags = Qt.AlignCenter | Qt.TextWordWrap
        offsets = [(-2, 0), (2, 0), (0, -2), (0, 2), (-1, -1), (1, -1), (-1, 1), (1, 1)]
        painter.setPen(outline)
        for dx, dy in offsets:
            painter.drawText(rect.translated(dx, dy), flags, self.text())
        painter.setPen(fill)
        painter.drawText(rect, flags, self.text())
        painter.end()

class OverlayWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._global_desktop_mapping_verified = False
        self._global_desktop_origin = QPoint(0, 0)
        self._global_desktop_rect = QRect()
        self._mss_desktop_rect = QRect()
        self._desktop_scale_x = 1.0
        self._desktop_scale_y = 1.0
        self._last_mss_geometry_check_at = None
        self._refresh_desktop_geometry()
        self.bubbles = []
        self._bubble_render_key = None
        self.is_dark = False
        self.theme_mode = "light"
        self.scan_mode = SCAN_MODE_FULLSCREEN
        self.render_mode = REGION_RENDER_BUBBLE
        self.manga_text_direction = "horizontal"
        self.relief_offset_x = 0
        self.relief_offset_y = 0
        self.relief_font_pt = 18
        self.relief_opacity = RELIEF_BUBBLE_OPACITY
        self.scan_region = None  # 浮雕模式定位用的掃描框
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), 0x00000011)
        except Exception:
            pass
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.ghost_mode)
        self.timer.start(50)

    def _query_desktop_geometry(self):
        """Return Qt desktop geometry when a safe Qt-to-MSS mapping is known."""
        screens = list(QApplication.screens() or ())
        primary = QApplication.primaryScreen()
        if not screens or primary is None:
            return False, QRect(), QRect(0, 0, 0, 0)

        qt_rects = []
        try:
            for screen in screens:
                rect = QRect(screen.geometry())
                if rect.width() <= 0 or rect.height() <= 0:
                    raise ValueError("invalid_qt_screen_geometry")
                qt_rects.append(rect)
            qt_bounds = QRect(qt_rects[0])
            for rect in qt_rects[1:]:
                qt_bounds = qt_bounds.united(rect)

            with mss.mss() as capture:
                monitors = list(capture.monitors or ())
            if len(monitors) != len(qt_rects) + 1:
                raise ValueError("mss_qt_screen_count_mismatch")
            virtual = monitors[0]
            mss_bounds = QRect(
                int(virtual["left"]), int(virtual["top"]),
                int(virtual["width"]), int(virtual["height"]),
            )
            mss_rects = sorted(
                (
                    int(item["left"]), int(item["top"]),
                    int(item["width"]), int(item["height"]),
                )
                for item in monitors[1:]
            )
            qt_rect_values = sorted(rect.getRect() for rect in qt_rects)
            ratios = [float(screen.devicePixelRatio()) for screen in screens]
            one_to_one = (
                all(math.isclose(ratio, 1.0, abs_tol=1e-6) for ratio in ratios)
                and qt_bounds == mss_bounds
                and qt_rect_values == mss_rects
            )
            single_scaled = False
            scale_x = scale_y = 1.0
            if len(screens) == 1 and math.isfinite(ratios[0]) and ratios[0] > 0:
                ratio = ratios[0]
                screen_rect = qt_rects[0]
                single_mss = monitors[1]
                single_scaled = (
                    math.isclose(
                        int(single_mss["width"]), screen_rect.width() * ratio,
                        abs_tol=0.5 + 1e-6,
                    )
                    and math.isclose(
                        int(single_mss["height"]), screen_rect.height() * ratio,
                        abs_tol=0.5 + 1e-6,
                    )
                    and mss_bounds == QRect(
                        int(single_mss["left"]), int(single_mss["top"]),
                        int(single_mss["width"]), int(single_mss["height"]),
                    )
                )
                if single_scaled:
                    # Qt screen extents are integer device-independent pixels;
                    # allow their subpixel rounding while keeping a single
                    # reported DPR for both axes.
                    scale_x = scale_y = ratio
            if not one_to_one and not single_scaled:
                raise ValueError("qt_mss_geometry_mismatch")
            self._mss_desktop_rect = mss_bounds
            self._desktop_scale_x = scale_x
            self._desktop_scale_y = scale_y
            return True, qt_bounds, QRect(primary.geometry())
        except Exception:
            # Keep the legacy primary-screen geometry when mixed-DPI or runtime
            # screen metadata cannot establish a shared physical pixel space.
            self._mss_desktop_rect = QRect()
            self._desktop_scale_x = self._desktop_scale_y = 1.0
            primary_rect = QRect(primary.geometry())
            return False, QRect(0, 0, primary_rect.width(), primary_rect.height()), QRect(0, 0, 0, 0)

    def _current_qt_screen_state(self):
        try:
            return tuple(sorted(
                (
                    QRect(screen.geometry()).getRect(),
                    round(float(screen.devicePixelRatio()), 6),
                )
                for screen in QApplication.screens()
            ))
        except Exception:
            return None

    def _monotonic_now(self):
        return time.monotonic()

    def _refresh_desktop_geometry(self, *, force_mss_check=False):
        screen_state = self._current_qt_screen_state()
        state_unchanged = (
            hasattr(self, "_qt_screen_state")
            and screen_state == self._qt_screen_state
        )
        if not force_mss_check and state_unchanged:
            if self._global_desktop_mapping_verified:
                return False
            last_check = self._last_mss_geometry_check_at
            if (
                last_check is not None
                and self._monotonic_now() - last_check
                < OVERLAY_MAPPING_RETRY_INTERVAL_SECONDS
            ):
                return False
        old_mss_rect = QRect(self._mss_desktop_rect)
        old_scale = (self._desktop_scale_x, self._desktop_scale_y)
        verified, desktop_rect, _primary_rect = self._query_desktop_geometry()
        self._last_mss_geometry_check_at = self._monotonic_now()
        self._qt_screen_state = screen_state
        changed = (
            verified != self._global_desktop_mapping_verified
            or desktop_rect != self._global_desktop_rect
            or self._mss_desktop_rect != old_mss_rect
            or (self._desktop_scale_x, self._desktop_scale_y) != old_scale
        )
        old_global_rects = [
            QRect(getattr(bubble, "source_global_rect", bubble.source_rect))
            for bubble in getattr(self, "bubbles", ())
        ]
        self._global_desktop_mapping_verified = verified
        self._global_desktop_rect = QRect(desktop_rect)
        self._global_desktop_origin = (
            desktop_rect.topLeft() if verified else QPoint(0, 0)
        )
        if changed:
            self.setGeometry(desktop_rect)
        if changed:
            for bubble, global_rect in zip(getattr(self, "bubbles", ()), old_global_rects):
                bubble.source_global_rect = global_rect
                bubble.source_rect = self._global_to_overlay_rect(global_rect)
                bubble._mapping_visible = not self._global_rect_outside_scaled_mapping(global_rect)
                bubble.setVisible(bubble._mapping_visible)
                if bubble.region_rect is not None and self.scan_region:
                    bubble.region_rect = self._global_to_overlay_rect(
                        QRect(*self.scan_region)
                    )
        return changed

    def _global_to_overlay_rect(self, rect):
        rect = QRect(rect)
        if self._global_desktop_mapping_verified:
            rect = self._map_rect_edges(
                rect, self._mss_desktop_rect.topLeft(), QPoint(0, 0),
                1.0 / self._desktop_scale_x, 1.0 / self._desktop_scale_y,
            )
            rect = self._clip_rect_edges(
                rect, QRect(0, 0, self._global_desktop_rect.width(), self._global_desktop_rect.height())
            )
        return rect

    def _global_rect_outside_scaled_mapping(self, rect):
        if not self._global_desktop_mapping_verified:
            return False
        if (
            math.isclose(self._desktop_scale_x, 1.0, abs_tol=1e-6)
            and math.isclose(self._desktop_scale_y, 1.0, abs_tol=1e-6)
        ):
            return False
        return not QRect(rect).intersects(self._mss_desktop_rect)

    def _overlay_to_global_rect(self, rect):
        rect = QRect(rect)
        if self._global_desktop_mapping_verified:
            rect = self._map_rect_edges(
                rect.translated(self._global_desktop_origin), self._global_desktop_rect.topLeft(),
                self._mss_desktop_rect.topLeft(),
                self._desktop_scale_x, self._desktop_scale_y,
            )
            rect = self._clip_rect_edges(rect, self._mss_desktop_rect)
        return rect

    @staticmethod
    def _map_rect_edges(rect, source_origin, target_origin, scale_x, scale_y):
        rect = QRect(rect)
        left = math.floor((rect.x() - source_origin.x()) * scale_x) + target_origin.x()
        top = math.floor((rect.y() - source_origin.y()) * scale_y) + target_origin.y()
        right = math.ceil((rect.x() + rect.width() - source_origin.x()) * scale_x) + target_origin.x()
        bottom = math.ceil((rect.y() + rect.height() - source_origin.y()) * scale_y) + target_origin.y()
        return QRect(left, top, max(1, right - left), max(1, bottom - top))

    @staticmethod
    def _clip_rect_edges(rect, bounds):
        rect = QRect(rect)
        left = max(bounds.x(), min(rect.x(), bounds.x() + bounds.width()))
        top = max(bounds.y(), min(rect.y(), bounds.y() + bounds.height()))
        right = max(left, min(rect.x() + rect.width(), bounds.x() + bounds.width()))
        bottom = max(top, min(rect.y() + rect.height(), bounds.y() + bounds.height()))
        return QRect(left, top, right - left, bottom - top)

    def _qt_global_to_mss_rect(self, rect):
        rect = QRect(rect)
        if not self._global_desktop_mapping_verified:
            return rect
        mapped = self._map_rect_edges(
            rect, self._global_desktop_rect.topLeft(), self._mss_desktop_rect.topLeft(),
            self._desktop_scale_x, self._desktop_scale_y,
        )
        return self._clip_rect_edges(mapped, self._mss_desktop_rect)

    def _selection_to_mss_rect(self, rect, selection_overlay):
        """Convert a selection overlay's local Qt rect to physical MSS pixels."""
        rect = QRect(rect)
        if not self._global_desktop_mapping_verified:
            return rect
        top_left = selection_overlay.mapToGlobal(rect.topLeft())
        bottom_right = selection_overlay.mapToGlobal(
            QPoint(rect.x() + rect.width(), rect.y() + rect.height())
        )
        global_qt_rect = QRect(
            top_left.x(), top_left.y(),
            bottom_right.x() - top_left.x(),
            bottom_right.y() - top_left.y(),
        )
        return self._qt_global_to_mss_rect(global_qt_rect)

    def _mss_global_to_qt_global_rect(self, rect):
        rect = QRect(rect)
        if not self._global_desktop_mapping_verified:
            return rect
        mapped = self._map_rect_edges(
            rect, self._mss_desktop_rect.topLeft(), self._global_desktop_rect.topLeft(),
            1.0 / self._desktop_scale_x, 1.0 / self._desktop_scale_y,
        )
        return self._clip_rect_edges(mapped, self._global_desktop_rect)

    def set_theme_mode(self, theme_mode):
        theme = resolve_theme(theme_mode)
        self.theme_mode = theme.key
        self.is_dark = theme.key != "light"
        for b in self.bubbles:
            b.clear_desired_layout_cache()
            b.set_theme(theme.key)
            b.update()
        self.update()
        self.repaint()

    def set_render_context(self, scan_mode, render_mode, relief_offset_x=None, relief_offset_y=None, relief_font_pt=None, relief_opacity=None, scan_region=None):
        self.scan_mode = scan_mode if scan_mode in (SCAN_MODE_FULLSCREEN, SCAN_MODE_REGION) else SCAN_MODE_FULLSCREEN
        self.render_mode = render_mode if render_mode in (REGION_RENDER_BUBBLE, REGION_RENDER_RELIEF, REGION_RENDER_SCREENSHOT) else REGION_RENDER_BUBBLE
        if relief_offset_x is not None:
            self.relief_offset_x = max(-RELIEF_MAX_OFFSET_PX, min(RELIEF_MAX_OFFSET_PX, int(relief_offset_x)))
        if relief_offset_y is not None:
            self.relief_offset_y = max(-RELIEF_MAX_OFFSET_PX, min(RELIEF_MAX_OFFSET_PX, int(relief_offset_y)))
        if relief_font_pt is not None:
            self.relief_font_pt = max(MIN_BUBBLE_FONT_PT, int(relief_font_pt))
        if relief_opacity is not None:
            self.relief_opacity = max(0, min(100, int(relief_opacity)))
        self.scan_region = scan_region if (scan_region and len(scan_region) == 4) else None

    def set_text_direction(self, direction):
        visible_results = self.snapshot_results()
        self.manga_text_direction = direction if direction in ("horizontal", "auto", "vertical") else "horizontal"
        self._bubble_render_key = None
        if visible_results:
            self.update_bubbles(visible_results)

    def update_bubbles(self, results, *, _refresh_geometry=True):
        if _refresh_geometry:
            self._refresh_desktop_geometry(force_mss_check=True)
        results = [tuple(result) for result in results]
        render_key = (
            tuple(results), self.theme_mode, self.scan_mode, self.render_mode,
            self.manga_text_direction,
            self.relief_offset_x, self.relief_offset_y, self.relief_font_pt, self.relief_opacity,
            tuple(self.scan_region or ()), self.font().toString(), self.devicePixelRatioF(),
            self._global_desktop_mapping_verified,
            self._global_desktop_origin.x(), self._global_desktop_origin.y(),
            self._global_desktop_rect.getRect(),
            self._mss_desktop_rect.getRect(),
            self._desktop_scale_x, self._desktop_scale_y,
            QApplication.primaryScreen().availableGeometry().getRect(),
        )
        if render_key == self._bubble_render_key:
            self.setVisible(True)
            self.raise_()
            return
        self.clear_all()
        for t, x, y, w, h in results:
            global_rect = QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
            local_rect = self._global_to_overlay_rect(global_rect)
            mode = self.render_mode if self.scan_mode == SCAN_MODE_REGION else REGION_RENDER_BUBBLE
            # 截圖以整個選區為零位移覆蓋基準，浮雕保留來源文字定位。
            region_rect = self.scan_region if (mode in (REGION_RENDER_RELIEF, REGION_RENDER_SCREENSHOT) and self.scan_mode == SCAN_MODE_REGION and self.scan_region) else None
            local_region_rect = (
                self._global_to_overlay_rect(QRect(*region_rect))
                if region_rect else None
            )
            bubble = TransBubble(
                    self,
                    t,
                    local_rect.x(),
                    local_rect.y(),
                    local_rect.width(),
                    local_rect.height(),
                    self.theme_mode,
                    mode,
                    self.relief_offset_x,
                    self.relief_offset_y,
                    self.relief_font_pt,
                    self.relief_opacity,
                    local_region_rect.getRect() if local_region_rect else None,
                    text_direction=self.manga_text_direction,
                )
            bubble.source_global_rect = global_rect
            bubble._mapping_visible = not self._global_rect_outside_scaled_mapping(global_rect)
            if not bubble._mapping_visible:
                bubble.hide()
            self.bubbles.append(bubble)
        if any(b.render_mode == REGION_RENDER_SCREENSHOT for b in self.bubbles):
            self.arrange_bubbles()
        else:
            self._reflow_bubble_mode_bubbles()
        self._bubble_render_key = render_key
        self.setVisible(True)
        self.raise_()

    def _reflow_bubble_mode_bubbles(self):
        """Rebuild caption geometry from capture boxes, then avoid local overlaps."""
        adjustable_modes = (REGION_RENDER_BUBBLE, REGION_RENDER_RELIEF)
        bubbles = [b for b in self.bubbles if getattr(b, "_mapping_visible", True)]
        if not bubbles or any(b.render_mode not in adjustable_modes for b in bubbles):
            return

        bounds = self.rect()
        if bounds.width() <= 0 or bounds.height() <= 0:
            return

        gap = 6
        max_nearby_conflicts = 12
        placed = []
        padded_placed = []
        placed_grid = _BoundedRectGrid(cell_size=128, max_cells=64)
        ordered = sorted(
            bubbles,
            key=lambda bubble: (bubble.source_rect.top(), bubble.source_rect.left()),
        )
        for bubble in ordered:
            source = QRect(bubble.source_rect)
            desired, font_size = bubble.compute_cached_text_layout(
                bubble.text(), source.x(), source.y(), source.width(), source.height(),
            )
            bubble.setFont(bubble._get_bubble_font(font_size))
            desired = QRect(desired)

            nearby_conflicts = []
            for index in placed_grid.query(desired, len(placed)):
                occupied = placed[index]
                if not desired.intersects(padded_placed[index]):
                    continue
                distance = (
                    abs(occupied.center().x() - desired.center().x())
                    + abs(occupied.center().y() - desired.center().y())
                )
                item = (distance, occupied.top(), occupied.left(), index, occupied)
                insert_at = next(
                    (
                        position
                        for position, current in enumerate(nearby_conflicts)
                        if item[:4] < current[:4]
                    ),
                    len(nearby_conflicts),
                )
                if insert_at < max_nearby_conflicts:
                    nearby_conflicts.insert(insert_at, item)
                    del nearby_conflicts[max_nearby_conflicts:]
                elif len(nearby_conflicts) < max_nearby_conflicts:
                    nearby_conflicts.append(item)
            if not nearby_conflicts:
                bubble.setGeometry(desired)
                placed.append(desired)
                padded = desired.adjusted(-gap, -gap, gap, gap)
                padded_placed.append(padded)
                placed_grid.insert(len(placed) - 1, padded)
                continue

            # Only captions touching this desired box contribute candidates.
            # Cap that neighborhood and use a fixed set of edge placements so a
            # dense OCR frame cannot trigger an unbounded combinatorial search.
            candidates = {(desired.x(), desired.y())}
            for *_key, occupied in nearby_conflicts:
                left = occupied.left() - gap - desired.width()
                right = occupied.right() + gap + 1
                top = occupied.top() - gap - desired.height()
                bottom = occupied.bottom() + gap + 1
                candidates.update({
                    (desired.x(), top), (desired.x(), bottom),
                    (left, desired.y()), (right, desired.y()),
                    (left, top), (right, top), (left, bottom), (right, bottom),
                })

            best_rect = QRect(desired)
            best_score = None
            for x, y in candidates:
                candidate = QRect(x, y, desired.width(), desired.height())
                if not bounds.contains(candidate):
                    continue
                overlap = sum(
                    self._rect_overlap_area(candidate, padded_placed[index])
                    for index in placed_grid.query(candidate, len(placed))
                )
                distance = abs(x - desired.x()) + abs(y - desired.y())
                score = (overlap, distance, y, x)
                if best_score is None or score < best_score:
                    best_score = score
                    best_rect = candidate

            bubble.setGeometry(best_rect)
            placed.append(best_rect)
            padded = best_rect.adjusted(-gap, -gap, gap, gap)
            padded_placed.append(padded)
            placed_grid.insert(len(placed) - 1, padded)

    def snapshot_results(self):
        """Return indexed translations in original capture coordinates, including hidden slots."""
        return [
            (bubble.text(), *getattr(bubble, "source_global_rect", self._overlay_to_global_rect(bubble.source_rect)).getRect())
            for bubble in self.bubbles
        ]

    def clear_all(self):
        self._bubble_render_key = None
        for b in self.bubbles:
            b.clear_desired_layout_cache()
            b.hide()
            b.deleteLater()
        self.bubbles = []

    def update_translation_stream(self, index, partial_text, provider, x, y, w, h):
        geometry_changed = self._refresh_desktop_geometry()
        if geometry_changed and self.bubbles:
            self.update_bubbles(self.snapshot_results(), _refresh_geometry=False)
        self._bubble_render_key = None
        if not self.isVisible():
            self.show()
            self.raise_()
        
        mode = self.render_mode if self.scan_mode == SCAN_MODE_REGION else 0 # fallback
        region_rect = self.scan_region if getattr(self, "scan_region", None) else None
        local_rect = self._global_to_overlay_rect(
            QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
        )
        local_region_rect = (
            self._global_to_overlay_rect(QRect(*region_rect))
            if region_rect else None
        )

        while len(self.bubbles) <= index:
            bubble = TransBubble(self, "", local_rect.x(), local_rect.y(), local_rect.width(), local_rect.height(), self.theme_mode, mode, self.relief_offset_x, self.relief_offset_y, self.relief_font_pt, self.relief_opacity, local_region_rect.getRect() if local_region_rect else None, text_direction=self.manga_text_direction)
            bubble.source_global_rect = QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
            self.bubbles.append(bubble)
            
        bubble = self.bubbles[index]
        bubble.setText(str(partial_text))
        bubble.source_rect = local_rect
        bubble.source_global_rect = QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
        bubble._mapping_visible = not self._global_rect_outside_scaled_mapping(
            bubble.source_global_rect
        )
        bubble.setVisible(bubble._mapping_visible)

        if not bubble._mapping_visible:
            self._reflow_bubble_mode_bubbles()
            return
        
        bubble_rect, best_size = bubble.compute_cached_text_layout(
            partial_text, local_rect.x(), local_rect.y(), local_rect.width(), local_rect.height()
        )
            
        font = bubble.font()
        font.setPointSizeF(best_size)
        bubble.setFont(font)
        bubble.setGeometry(bubble_rect)
        self._reflow_bubble_mode_bubbles()
        bubble.repaint()

    def update_bubble_text_only(self, results):
        """串流更新：只更新現有氣泡的文字，不重建（打字機效果用）"""
        geometry_changed = self._refresh_desktop_geometry()
        if geometry_changed and self.bubbles:
            self.update_bubbles(self.snapshot_results(), _refresh_geometry=False)
        if not self.bubbles or not results:
            return
        self._bubble_render_key = None
        for i, (t, x, y, w, h) in enumerate(results):
            if i < len(self.bubbles):
                bubble = self.bubbles[i]
                bubble.setText(str(t))
                global_rect = QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
                bubble._mapping_visible = not self._global_rect_outside_scaled_mapping(global_rect)
                bubble.setVisible(bubble._mapping_visible)
                if bubble.render_mode in (REGION_RENDER_BUBBLE, REGION_RENDER_RELIEF):
                    bubble.source_rect = self._global_to_overlay_rect(global_rect)
                    bubble.source_global_rect = global_rect
                elif bubble.render_mode == REGION_RENDER_SCREENSHOT:
                    # A screenshot caption can outgrow its original selection
                    # while several OCR translations stream into one label.
                    # Recompute against the saved selection anchor so the
                    # visible widget follows the same layout as the final pass.
                    bubble_rect, font_size = bubble.compute_text_layout(
                        str(t), *bubble.source_rect.getRect()
                    )
                    font = bubble.font()
                    font.setPointSizeF(font_size)
                    bubble.setFont(font)
                    bubble.setGeometry(bubble_rect)
                bubble.repaint()
            else:
                # 氣泡數量不足時，補建新氣泡
                mode = self.render_mode if self.scan_mode == SCAN_MODE_REGION else REGION_RENDER_BUBBLE
                region_rect = self.scan_region if (mode in (REGION_RENDER_RELIEF, REGION_RENDER_SCREENSHOT) and self.scan_mode == SCAN_MODE_REGION and self.scan_region) else None
                local_rect = self._global_to_overlay_rect(QRect(int(x), int(y), max(1, int(w)), max(1, int(h))))
                local_region_rect = self._global_to_overlay_rect(QRect(*region_rect)) if region_rect else None
                bubble = TransBubble(self, t, local_rect.x(), local_rect.y(), local_rect.width(), local_rect.height(), self.theme_mode, mode, self.relief_offset_x, self.relief_offset_y, self.relief_font_pt, self.relief_opacity, local_region_rect.getRect() if local_region_rect else None, text_direction=self.manga_text_direction)
                bubble.source_global_rect = QRect(int(x), int(y), max(1, int(w)), max(1, int(h)))
                bubble._mapping_visible = not self._global_rect_outside_scaled_mapping(
                    bubble.source_global_rect
                )
                if not bubble._mapping_visible:
                    bubble.hide()
                self.bubbles.append(bubble)
        self._reflow_bubble_mode_bubbles()

    def _rect_overlap_area(self, first, second):
        ix1 = max(first.left(), second.left())
        iy1 = max(first.top(), second.top())
        ix2 = min(first.right(), second.right())
        iy2 = min(first.bottom(), second.bottom())
        if ix2 <= ix1 or iy2 <= iy1:
            return 0
        return (ix2 - ix1) * (iy2 - iy1)

    def _clamp_rect_to_screen(self, rect):
        if self._global_desktop_mapping_verified:
            bounds = self.rect()
            x = max(bounds.left(), min(rect.x(), bounds.right() - rect.width() + 1))
            y = max(bounds.top(), min(rect.y(), bounds.bottom() - rect.height() + 1))
            return QRect(x, y, rect.width(), rect.height())
        screen = QApplication.primaryScreen().availableGeometry()
        x = max(screen.left(), min(rect.x(), screen.right() - rect.width() + 1))
        y = max(screen.top(), min(rect.y(), screen.bottom() - rect.height() + 1))
        return QRect(x, y, rect.width(), rect.height())

    def arrange_bubbles(self):
        bubbles = [b for b in self.bubbles if getattr(b, "_mapping_visible", True)]
        if not bubbles or all(b.render_mode == REGION_RENDER_SCREENSHOT for b in bubbles):
            return

        screen = (
            self.rect()
            if self._global_desktop_mapping_verified
            else QApplication.primaryScreen().availableGeometry()
        )
        gap = 10
        placed = []
        bubbles = sorted(bubbles, key=lambda b: (b.source_rect.y(), b.source_rect.x()))

        for bubble in bubbles:
            original = QRect(bubble.geometry())
            source = QRect(bubble.source_rect)
            max_shift = max(160, min(screen.width(), screen.height()) // 4)
            step = max(18, min(original.height(), original.width()) // 3)
            offsets = [(0, 0)]
            for delta in range(step, max_shift + 1, step):
                offsets.extend([
                    (0, -delta),
                    (0, delta),
                    (delta, 0),
                    (-delta, 0),
                    (delta, -delta),
                    (-delta, -delta),
                    (delta, delta),
                    (-delta, delta),
                ])

            best_rect = QRect(original)
            best_score = None
            for dx, dy in offsets:
                cand = QRect(original)
                cand.translate(dx, dy)
                cand = self._clamp_rect_to_screen(cand)
                overlap = sum(self._rect_overlap_area(cand, placed_rect.adjusted(-gap, -gap, gap, gap)) for placed_rect in placed)
                offscreen_penalty = 0
                if cand.left() <= screen.left() or cand.right() >= screen.right() or cand.top() <= screen.top() or cand.bottom() >= screen.bottom():
                    offscreen_penalty = 5000
                if bubble.render_mode == REGION_RENDER_RELIEF:
                    anchor_distance = abs(cand.center().x() - original.center().x()) + abs(cand.center().y() - original.center().y())
                    score = (overlap + offscreen_penalty, anchor_distance, cand.width() * cand.height())
                else:
                    source_distance = abs(cand.center().x() - source.center().x()) + abs(cand.center().y() - source.center().y())
                    score = (overlap + offscreen_penalty, source_distance, cand.width() * cand.height())
                if best_score is None or score < best_score:
                    best_score = score
                    best_rect = cand

            bubble.setGeometry(best_rect)
            placed.append(best_rect)

    def ghost_mode(self):
        if not self.isVisible():
            return
        pos = self.mapFromGlobal(QCursor.pos())
        for b in self.bubbles:
            if not getattr(b, "_mapping_visible", True):
                continue
            b.setVisible(not b.geometry().adjusted(-20,-20,20,20).contains(pos))

class SelectionOverlay(QWidget):
    selection_made = Signal(object)

    def __init__(self):
        super().__init__()
        self.start_point = None
        self.current_rect = QRect()
        self.is_selecting = False
        self.theme_mode = "light"
        self.ui_language = localization.DEFAULT_UI_LANGUAGE
        self.selection_hint = QLabel(self)
        self.selection_hint.setWordWrap(True)
        self.selection_hint.setAlignment(Qt.AlignCenter)
        self.selection_hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setCursor(Qt.CrossCursor)
        self.set_theme_mode(self.theme_mode)
        # Native Windows fullscreen changes may dispatch resizeEvent immediately.
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowState(Qt.WindowFullScreen)
        self.hide()

    def set_theme_mode(self, theme_mode):
        theme = resolve_theme(theme_mode)
        self.theme_mode = theme.key
        self.selection_hint.setStyleSheet(
            f"color:{theme.text}; background:{theme.card_bg}; border:1px solid {theme.accent}; "
            "border-radius:8px; padding:10px 16px; font-size:14px;"
        )
        self.update()

    def set_ui_language(self, language):
        self.ui_language = localization.normalize_ui_language(language)
        self._refresh_selection_hint()

    def _refresh_selection_hint(self):
        text = localization.tr("selection.hint.drag", self.ui_language)
        if not self.current_rect.isNull():
            rect = self.current_rect.normalized()
            key = "selection.hint.too_small" if rect.width() < 20 or rect.height() < 20 else "selection.hint.size"
            text += "\n" + localization.tr(key, self.ui_language, width=rect.width(), height=rect.height())
        self.selection_hint.setText(text)
        self.selection_hint.setAccessibleName(text)
        self._position_selection_hint()

    def _position_selection_hint(self):
        width = max(1, min(580, self.width() - 32))
        self.selection_hint.setFixedWidth(width)
        self.selection_hint.adjustSize()
        self.selection_hint.move((self.width() - width) // 2, 16)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._position_selection_hint()

    def begin_selection(self):
        self.start_point = None
        self.current_rect = QRect()
        self.is_selecting = False
        self._refresh_selection_hint()
        self.showFullScreen()
        self.raise_()
        self.activateWindow()

    def paintEvent(self, event):
        if not self.isVisible():
            return
        painter = QPainter(self)
        theme = resolve_theme(getattr(self, "theme_mode", "light"))
        overlay_bg = QColor(theme.bg)
        overlay_bg.setAlpha(90)
        painter.fillRect(self.rect(), overlay_bg)
        if not self.current_rect.isNull():
            painter.setCompositionMode(QPainter.CompositionMode_Clear)
            painter.fillRect(self.current_rect, Qt.transparent)
            painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
            painter.setPen(QPen(QColor(theme.accent), 2))
            painter.drawRect(self.current_rect)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.start_point = event.position().toPoint()
            self.current_rect = QRect(self.start_point, self.start_point)
            self.is_selecting = True
            self._refresh_selection_hint()
            self.update()

    def mouseMoveEvent(self, event):
        if self.is_selecting and self.start_point is not None:
            current = event.position().toPoint()
            self.current_rect = QRect(self.start_point, current).normalized()
            self._refresh_selection_hint()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.is_selecting:
            self.is_selecting = False
            rect = self.current_rect.normalized()
            self.hide()
            if rect.width() < 20 or rect.height() < 20:
                self.selection_made.emit(None)
            else:
                self.selection_made.emit((rect.x(), rect.y(), rect.width(), rect.height()))

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.hide()
            self.selection_made.emit(None)
        else:
            super().keyPressEvent(event)

class RegionSelectionFrame(QWidget):
    region_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.margin = 10
        self.min_size = 60
        self.region_rect = None
        self.drag_mode = None
        self.drag_start_global = None
        self.drag_start_rect = None
        self.is_dark = False
        self.theme_mode = "light"
        self.frame_opacity = 40
        self.region_pass_through = False
        self.coordinate_mapper = None
        self.hide()

    def set_region_pass_through(self, pass_through):
        self.region_pass_through = bool(pass_through)
        flags = self.windowFlags()
        if self.region_pass_through:
            flags |= Qt.WindowTransparentForInput
        else:
            flags &= ~Qt.WindowTransparentForInput
        self.setWindowFlags(flags)
        if self.isVisible():
            self.show()

    def set_theme_mode(self, theme_mode):
        theme = resolve_theme(theme_mode)
        self.theme_mode = theme.key
        self.is_dark = theme.key != "light"
        self.update()

    def set_frame_opacity(self, opacity):
        self.frame_opacity = max(0, min(100, int(opacity)))
        self.update()

    def show_region(self, rect):
        if not rect:
            self.hide()
            self.region_rect = None
            return
        x, y, w, h = [int(v) for v in rect]
        self.region_rect = QRect(x, y, max(self.min_size, w), max(self.min_size, h))
        self._sync_geometry_from_region()
        self.show()
        self.raise_()

    def clear_region(self):
        self.region_rect = None
        self.hide()

    def _sync_geometry_from_region(self):
        if self.region_rect is None:
            return
        display_rect = QRect(self.region_rect)
        mapper = self.coordinate_mapper
        if mapper is not None and mapper._global_desktop_mapping_verified:
            display_rect = mapper._mss_global_to_qt_global_rect(display_rect)
        outer = display_rect.adjusted(-self.margin, -self.margin, self.margin, self.margin)
        self.setGeometry(outer)
        self.update()

    def paintEvent(self, event):
        if self.region_rect is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        alpha = int(255 * max(0, min(100, self.frame_opacity)) / 100.0)
        theme = resolve_theme(getattr(self, "theme_mode", "dark" if self.is_dark else "light"))
        selection_colors = build_selection_colors(theme)
        border_color = QColor(selection_colors["border"])
        fill_color = QColor(selection_colors["fill"])
        border_color.setAlpha(alpha)
        fill_color.setAlpha(alpha)
        inner = QRect(self.margin, self.margin, self.width() - self.margin * 2, self.height() - self.margin * 2)
        painter.fillRect(inner, fill_color)
        pen = QPen(border_color, 3)
        painter.setPen(pen)
        painter.drawRoundedRect(inner, 8, 8)

        if theme.key != "high_contrast":
            bracket_color = QColor(theme.get("selection_handle", selection_colors["border"]))
            bracket_color.setAlpha(min(255, int(alpha * 1.45)))
            bracket_pen = QPen(bracket_color, 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(bracket_pen)
            arm = max(8, min(18, min(inner.width(), inner.height()) // 5))
            l, t, r, b = inner.left(), inner.top(), inner.right(), inner.bottom()
            for x0, y0, dx, dy in (
                (l, t, arm, arm),
                (r, t, -arm, arm),
                (l, b, arm, -arm),
                (r, b, -arm, -arm),
            ):
                painter.drawLine(x0, y0, x0 + dx, y0)
                painter.drawLine(x0, y0, x0, y0 + dy)

        handle_size = 8
        painter.setBrush(border_color)
        painter.setPen(Qt.NoPen)
        for point in self._handle_points(inner):
            painter.drawEllipse(point, handle_size // 2, handle_size // 2)
        painter.end()

    def _handle_points(self, inner):
        return [
            QPoint(inner.left(), inner.top()),
            QPoint(inner.center().x(), inner.top()),
            QPoint(inner.right(), inner.top()),
            QPoint(inner.right(), inner.center().y()),
            QPoint(inner.right(), inner.bottom()),
            QPoint(inner.center().x(), inner.bottom()),
            QPoint(inner.left(), inner.bottom()),
            QPoint(inner.left(), inner.center().y()),
        ]

    def _hit_test(self, pos):
        if self.region_rect is None:
            return None
        inner = QRect(self.margin, self.margin, self.width() - self.margin * 2, self.height() - self.margin * 2)
        edge = 12
        left = abs(pos.x() - inner.left()) <= edge
        right = abs(pos.x() - inner.right()) <= edge
        top = abs(pos.y() - inner.top()) <= edge
        bottom = abs(pos.y() - inner.bottom()) <= edge
        if top and left:
            return "top_left"
        if top and right:
            return "top_right"
        if bottom and left:
            return "bottom_left"
        if bottom and right:
            return "bottom_right"
        if top:
            return "top"
        if bottom:
            return "bottom"
        if left:
            return "left"
        if right:
            return "right"
        return "move"

    def _cursor_for_mode(self, mode):
        mapping = {
            "top_left": Qt.SizeFDiagCursor,
            "bottom_right": Qt.SizeFDiagCursor,
            "top_right": Qt.SizeBDiagCursor,
            "bottom_left": Qt.SizeBDiagCursor,
            "left": Qt.SizeHorCursor,
            "right": Qt.SizeHorCursor,
            "top": Qt.SizeVerCursor,
            "bottom": Qt.SizeVerCursor,
            "move": Qt.SizeAllCursor,
        }
        return mapping.get(mode, Qt.ArrowCursor)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.region_rect is not None:
            self.drag_mode = self._hit_test(event.position().toPoint())
            self.drag_start_global = event.globalPosition().toPoint()
            self.drag_start_rect = QRect(self.region_rect)
            self.setCursor(self._cursor_for_mode(self.drag_mode))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if self.drag_mode and self.drag_start_rect is not None:
            delta = event.globalPosition().toPoint() - self.drag_start_global
            mapper = self.coordinate_mapper
            if mapper is not None and mapper._global_desktop_mapping_verified:
                delta = QPoint(
                    round(delta.x() * mapper._desktop_scale_x),
                    round(delta.y() * mapper._desktop_scale_y),
                )
            rect = QRect(self.drag_start_rect)
            if self.drag_mode == "move":
                rect.translate(delta)
            else:
                if "left" in self.drag_mode:
                    rect.setLeft(rect.left() + delta.x())
                if "right" in self.drag_mode:
                    rect.setRight(rect.right() + delta.x())
                if "top" in self.drag_mode:
                    rect.setTop(rect.top() + delta.y())
                if "bottom" in self.drag_mode:
                    rect.setBottom(rect.bottom() + delta.y())
                if rect.width() < self.min_size:
                    if "left" in self.drag_mode:
                        rect.setLeft(rect.right() - self.min_size)
                    else:
                        rect.setRight(rect.left() + self.min_size)
                if rect.height() < self.min_size:
                    if "top" in self.drag_mode:
                        rect.setTop(rect.bottom() - self.min_size)
                    else:
                        rect.setBottom(rect.top() + self.min_size)
            self.region_rect = rect.normalized()
            self._sync_geometry_from_region()
            self.region_changed.emit((self.region_rect.x(), self.region_rect.y(), self.region_rect.width(), self.region_rect.height()))
            event.accept()
            return

        self.setCursor(self._cursor_for_mode(self._hit_test(pos)))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.drag_mode = None
        self.drag_start_global = None
        self.drag_start_rect = None
        self.setCursor(Qt.ArrowCursor)
        super().mouseReleaseEvent(event)

class CooldownButton(QPushButton):
    """Celestial aurora primary action button with silky shimmer & cooldown wave."""

    def __init__(self, text=""):
        super().__init__(text)
        self.cooldown_progress = 0
        self.base_bg = QColor("#7B5CE6")
        self.base_fg = QColor("#FFFFFF")
        self.border_color = QColor("#5D3EC8")
        self.hover_bg = QColor("#8D70F5")
        self.fill_color = QColor("#AD9AFF")
        self.disabled_bg = QColor("#888888")
        self.disabled_fg = QColor("#CCCCCC")
        self._theme_key = "light"
        self._hover_level = 0.0
        self._press_level = 0.0
        self._hovered = False
        self._shimmer_phase = 0.0
        self._anim_timer = QTimer(self)
        self._anim_timer.setInterval(33)
        self._anim_timer.timeout.connect(self._tick_animation)

    def set_theme_key(self, theme_key):
        self._theme_key = str(theme_key or "light")
        self._sync_anim_timer()
        self.update()

    def _sync_anim_timer(self):
        if self._theme_key == "high_contrast" or not self.isVisible():
            if self._anim_timer.isActive():
                self._anim_timer.stop()
        elif not self._anim_timer.isActive():
            self._anim_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_anim_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._anim_timer.isActive():
            self._anim_timer.stop()

    def enterEvent(self, event):
        self._hovered = True
        if self._theme_key != "high_contrast" and self._shimmer_phase > 1.2:
            self._shimmer_phase = 0.0
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _tick_animation(self):
        target_hover = 1.0 if (self._hovered and self.isEnabled()) else 0.0
        target_press = 1.0 if (self.isDown() and self.isEnabled()) else 0.0
        self._hover_level += (target_hover - self._hover_level) * 0.22
        self._press_level += (target_press - self._press_level) * 0.35
        self._shimmer_phase = (self._shimmer_phase + 0.018) % 3.2
        self.update()

    def _parse_color(self, c_str):
        c_str = str(c_str).strip()
        if c_str.startswith("rgba("):
            try:
                parts = c_str.replace("rgba(", "").replace(")", "").split(",")
                r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
                a = int(float(parts[3])) if len(parts) > 3 else 255
                return QColor(r, g, b, a)
            except Exception:
                pass
        return QColor(c_str)

    def set_theme_colors(self, base_bg, base_fg, border_color, hover_bg, fill_color, disabled_bg, disabled_fg):
        self.base_bg = self._parse_color(base_bg)
        self.base_fg = self._parse_color(base_fg)
        self.border_color = self._parse_color(border_color)
        self.hover_bg = self._parse_color(hover_bg)
        self.fill_color = self._parse_color(fill_color)
        self.disabled_bg = self._parse_color(disabled_bg)
        self.disabled_fg = self._parse_color(disabled_fg)
        self.update()

    def set_cooldown_progress(self, progress):
        self.cooldown_progress = max(0, min(100, int(progress)))
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        high = self._theme_key == "high_contrast"
        dark = self._theme_key == "dark"
        y_shift = 1.0 * self._press_level if not high else 0.0
        rect = QRectF(self.rect()).adjusted(1.5, 1.5 + y_shift, -1.5, -1.5 + y_shift * 0.3)
        radius = 12.0 if not high else 8.0

        fg = self.base_fg if self.isEnabled() else self.disabled_fg

        if high or not self.isEnabled():
            bg = self.base_bg if self.isEnabled() else self.disabled_bg
            if self.underMouse() and self.isEnabled():
                bg = self.hover_bg
            if self.isDown() and self.isEnabled():
                bg = bg.darker(115)
            painter.setPen(QPen(self.border_color if self.isEnabled() else self.disabled_bg, 1.4))
            painter.setBrush(QBrush(bg))
            painter.drawRoundedRect(rect, radius, radius)
        else:
            clip = QPainterPath()
            clip.addRoundedRect(rect, radius, radius)
            painter.save()
            painter.setClipPath(clip)

            grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
            if dark:
                c0 = QColor("#B79EFF").lighter(100 + int(8 * self._hover_level))
                c1 = QColor("#8664EA").lighter(100 + int(9 * self._hover_level))
                c2 = QColor("#5F3EC4").lighter(100 + int(8 * self._hover_level))
            else:
                c0 = QColor("#9C7EFF").lighter(100 + int(7 * self._hover_level))
                c1 = QColor("#7452DC").lighter(100 + int(8 * self._hover_level))
                c2 = QColor("#5938BC").lighter(100 + int(7 * self._hover_level))
            if self._press_level > 0.15:
                c0, c1, c2 = c0.darker(108), c1.darker(108), c2.darker(108)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(0.52, c1)
            grad.setColorAt(1.0, c2)
            painter.fillRect(rect, grad)

            top_sheen = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + rect.height() * 0.52))
            top_sheen.setColorAt(0.0, QColor(255, 255, 255, int(68 + 30 * self._hover_level)))
            top_sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.52), top_sheen)

            if self._shimmer_phase <= 1.0:
                sweep_x = rect.left() - rect.width() * 0.35 + (rect.width() * 1.7) * self._shimmer_phase
                band = rect.width() * 0.28
                shimmer = QLinearGradient(QPointF(sweep_x - band, rect.top()), QPointF(sweep_x + band, rect.bottom()))
                shimmer.setColorAt(0.0, QColor(255, 255, 255, 0))
                shimmer.setColorAt(0.45, QColor(255, 244, 214, int(52 + 34 * self._hover_level)))
                shimmer.setColorAt(0.55, QColor(255, 255, 255, int(64 + 34 * self._hover_level)))
                shimmer.setColorAt(1.0, QColor(255, 255, 255, 0))
                painter.fillRect(rect, shimmer)

            painter.restore()

            rim = QLinearGradient(rect.topLeft(), rect.bottomRight())
            if self._hover_level > 0.25:
                rim.setColorAt(0.0, QColor("#FFE394"))
                rim.setColorAt(0.5, QColor("#E2D4FF"))
                rim.setColorAt(1.0, QColor("#F2C65E"))
            else:
                rim.setColorAt(0.0, QColor(238, 224, 255, 195))
                rim.setColorAt(0.5, QColor(156, 132, 238, 170))
                rim.setColorAt(1.0, QColor(94, 62, 188, 210))
            painter.setPen(QPen(QBrush(rim), 1.4 + 0.5 * self._hover_level))
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect, radius, radius)

        if self.cooldown_progress > 0:
            clip = QPainterPath()
            clip.addRoundedRect(rect, radius, radius)
            painter.save()
            painter.setClipPath(clip)
            fill_w = max(2.0, rect.width() * (self.cooldown_progress / 100.0))
            fill_rect = QRectF(rect.left(), rect.top(), fill_w, rect.height())
            if high:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QBrush(self.fill_color))
                painter.drawRoundedRect(fill_rect, radius, radius)
            else:
                wave = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
                wave.setColorAt(0.0, QColor(152, 122, 255, 155))
                wave.setColorAt(0.85, QColor(210, 184, 255, 195))
                wave.setColorAt(1.0, QColor(255, 232, 152, 235))
                painter.setPen(Qt.NoPen)
                painter.setBrush(wave)
                painter.drawRect(fill_rect)
            painter.restore()

        font = QFont(self.font())
        font.setWeight(QFont.Bold)
        painter.setFont(font)
        if not high and self.isEnabled():
            painter.setPen(QColor(24, 14, 60, 120))
            painter.drawText(rect.translated(0, 1), Qt.AlignCenter, self.text())
        painter.setPen(fg)
        painter.drawText(rect, Qt.AlignCenter, self.text())
        if self.hasFocus():
            focus_pen = QPen(QColor("#FFE596") if not high else fg, 1.5, Qt.DashLine)
            painter.setPen(focus_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(rect.adjusted(4, 4, -4, -4), max(4.0, radius - 4.0), max(4.0, radius - 4.0))
        painter.end()


class StatusChargeBar(QWidget):
    """Frosted celestial engine status bar with breathing beacon & smooth shimmer."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.progress = 0
        self._display_progress = 0.0
        self.label = ""
        self.engine_summary = ""
        self._theme_key = "light"
        self._scanning = False
        self._pulse_phase = 0.0
        self.summary_label = MarqueeLabel(parent=self)
        self.summary_label.setAlignment(Qt.AlignCenter)
        summary_layout = QHBoxLayout(self)
        summary_layout.setContentsMargins(24, 0, 12, 3)
        summary_layout.addWidget(self.summary_label)
        self.base_bg = QColor(243, 240, 255, 236)
        self.border_color = QColor(148, 128, 224, 142)
        self.fill_color = QColor("#4FC3F7")
        self.text_color = QColor("#342962")
        self.indeterminate = False
        self.indeterminate_offset = 0
        self._animation_timer = QTimer(self)
        self._animation_timer.timeout.connect(self._update_animation)
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setInterval(45)
        self._pulse_timer.timeout.connect(self._tick_pulse)
        self.setFixedHeight(30)
        self._refresh_text()

    def set_theme_key(self, theme_key):
        self._theme_key = str(theme_key or "light")
        self._sync_pulse_timer()
        self.update()

    def set_scanning(self, scanning):
        self._scanning = bool(scanning)
        self._sync_pulse_timer()
        self.update()

    def _sync_pulse_timer(self):
        if self._theme_key == "high_contrast" or not self.isVisible():
            if self._pulse_timer.isActive():
                self._pulse_timer.stop()
        elif not self._pulse_timer.isActive():
            self._pulse_timer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self._sync_pulse_timer()

    def hideEvent(self, event):
        super().hideEvent(event)
        if self._pulse_timer.isActive():
            self._pulse_timer.stop()

    def _tick_pulse(self):
        step = 0.14 if (self._scanning or self.indeterminate) else 0.055
        self._pulse_phase = (self._pulse_phase + step) % (math.tau * 4.0)
        diff = float(self.progress) - self._display_progress
        if abs(diff) > 0.25:
            self._display_progress += diff * 0.22
        else:
            self._display_progress = float(self.progress)
        self.update()

    def set_engine_summary(self, text):
        self.engine_summary = str(text or "")
        self._refresh_text()

    def _refresh_text(self):
        text = self.engine_summary or self.label or f"{self.progress}%"
        if self.engine_summary and "/" in self.label:
            text += f" · {self.label}"
        elif self.engine_summary and not self.indeterminate and 0 < self.progress < 100:
            text += f" · {self.progress}%"
        self.summary_label.setText(text)
        detail = "\n".join(dict.fromkeys(value for value in (self.engine_summary, self.label) if value))
        self.setToolTip(detail)
        self.summary_label.setToolTip(detail)
        self.setAccessibleName(text)

    def _update_animation(self):
        self.indeterminate_offset = (self.indeterminate_offset + 4) % 100
        self.update()

    def set_indeterminate(self, is_indeterminate, label=""):
        self.indeterminate = is_indeterminate
        if label:
            self.label = label
        if self.indeterminate:
            if not self._animation_timer.isActive():
                self._animation_timer.start(30)
        else:
            self._animation_timer.stop()
        self._refresh_text()
        self.update()

    def _parse_color(self, c_str):
        c_str = str(c_str).strip()
        if c_str.startswith("rgba("):
            try:
                parts = c_str.replace("rgba(", "").replace(")", "").split(",")
                r, g, b = int(parts[0]), int(parts[1]), int(parts[2])
                a = int(float(parts[3])) if len(parts) > 3 else 255
                return QColor(r, g, b, a)
            except Exception:
                pass
        return QColor(c_str)

    def set_theme_colors(self, base_bg, border_color, fill_color, text_color):
        self.base_bg = self._parse_color(base_bg)
        self.border_color = self._parse_color(border_color)
        self.fill_color = self._parse_color(fill_color)
        self.text_color = self._parse_color(text_color)
        self.summary_label.setStyleSheet(
            f"color: {self.text_color.name()}; font-size:12px; font-weight:600; background: transparent; border: none;"
        )
        self.update()

    def set_progress(self, progress, label=""):
        if getattr(self, "indeterminate", False):
            self.set_indeterminate(False)
        self.progress = max(0, min(100, int(progress)))
        if self._theme_key == "high_contrast" or not self.isVisible():
            self._display_progress = float(self.progress)
        self.label = label or self.label
        self._refresh_text()
        self.update()

    def set_label(self, label):
        self.label = label
        self._refresh_text()
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        high = self._theme_key == "high_contrast"
        dark = self._theme_key == "dark"
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        radius = 12.0 if not high else 8.0

        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(clip)

        painter.setPen(Qt.NoPen)
        painter.setBrush(self.base_bg)
        painter.drawRect(rect)

        if not high:
            sheen = QLinearGradient(rect.topLeft(), QPointF(rect.left(), rect.top() + rect.height() * 0.55))
            sheen.setColorAt(0.0, QColor(255, 255, 255, 30 if dark else 115))
            sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.fillRect(QRectF(rect.left(), rect.top(), rect.width(), rect.height() * 0.55), sheen)

        track_h = 3.5
        track_y = rect.bottom() - track_h
        if getattr(self, "indeterminate", False) or (self._scanning and not high):
            bar_width = rect.width() * 0.34
            phase = (
                self.indeterminate_offset / 100.0 * math.tau
                if getattr(self, "indeterminate", False)
                else self._pulse_phase
            )
            pos = (math.sin(phase) + 1.0) / 2.0
            x = rect.left() + (rect.width() - bar_width) * pos
            fill_rect = QRectF(x, track_y, bar_width, track_h)
            if high:
                painter.setBrush(self.fill_color)
            else:
                comet = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
                c_mid = QColor(self.fill_color)
                comet.setColorAt(0.0, QColor(c_mid.red(), c_mid.green(), c_mid.blue(), 0))
                comet.setColorAt(0.5, QColor("#F2CA6B") if self._scanning else c_mid)
                comet.setColorAt(1.0, QColor(c_mid.red(), c_mid.green(), c_mid.blue(), 0))
                painter.setBrush(comet)
            painter.drawRoundedRect(fill_rect, 2.0, 2.0)
        else:
            shown = float(self.progress) if high else self._display_progress
            fill_w = rect.width() * max(0.0, min(100.0, shown)) / 100.0
            if fill_w > 0.5:
                fill_rect = QRectF(rect.left(), track_y, fill_w, track_h)
                if high:
                    painter.setBrush(self.fill_color)
                else:
                    bar_grad = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
                    bar_grad.setColorAt(0.0, QColor("#8D6CF2"))
                    bar_grad.setColorAt(1.0, self.fill_color)
                    painter.setBrush(bar_grad)
                painter.drawRoundedRect(fill_rect, 2.0, 2.0)

        painter.restore()

        painter.setPen(QPen(self.border_color, 1.15))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(rect, radius, radius)

        dot_x = rect.left() + 13.0
        dot_y = rect.center().y() - 0.5
        beacon = QColor(self.fill_color)
        if not high:
            pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)
            halo = QRadialGradient(QPointF(dot_x, dot_y), 7.5 + 2.0 * pulse)
            halo.setColorAt(0.0, QColor(beacon.red(), beacon.green(), beacon.blue(), int(120 + 60 * pulse)))
            halo.setColorAt(1.0, QColor(beacon.red(), beacon.green(), beacon.blue(), 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(halo)
            painter.drawEllipse(QPointF(dot_x, dot_y), 7.5 + 2.0 * pulse, 7.5 + 2.0 * pulse)
        painter.setPen(Qt.NoPen)
        painter.setBrush(beacon)
        painter.drawEllipse(QPointF(dot_x, dot_y), 3.6, 3.6)

        painter.end()


class SettingsWindow(QWidget):
    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.setWindowTitle(translation_tools.ui_text(self.controller, "settings_title"))
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.old_pos = None
        self.resize(800, 1000)
        self.setMinimumSize(800, 1000)
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(14, 14, 14, 14)

        self.frame = QFrame()
        root_layout.addWidget(self.frame)

        layout = QVBoxLayout(self.frame)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)

        self.header_panel = QFrame()
        header_layout = QVBoxLayout(self.header_panel)
        header_layout.setContentsMargins(16, 16, 16, 16)
        header_layout.setSpacing(10)

        header_row = QHBoxLayout()
        header_text_layout = QVBoxLayout()
        header_text_layout.setSpacing(2)
        self.lbl_title = QLabel("設定頁面")
        self.lbl_title.setStyleSheet("font-size: 18px; font-weight: 800; background: transparent; border: none;")
        self.lbl_subtitle = QLabel("把常用項目收整，少一點雜訊，多一點順手喔～ (◍•ᴗ•◍)")
        self.lbl_subtitle.setStyleSheet("font-size: 11px; background: transparent; border: none;")
        header_text_layout.addWidget(self.lbl_title)
        header_text_layout.addWidget(self.lbl_subtitle)
        header_row.addLayout(header_text_layout)
        header_row.addStretch()
        self.btn_close = QPushButton("Close")
        self.btn_close.setFixedSize(56, 28)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.hide)
        header_row.addWidget(self.btn_close)
        header_layout.addLayout(header_row)

        badge_row = QHBoxLayout()
        badge_row.setSpacing(8)
        self.lbl_autosave = QLabel("自動儲存")
        self.lbl_sync_state = QLabel("已同步到主程式囉 (๑•̀ㅂ•́)و✧")
        badge_row.addWidget(self.lbl_autosave)
        badge_row.addWidget(self.lbl_sync_state)
        badge_row.addStretch()
        header_layout.addLayout(badge_row)
        layout.addWidget(self.header_panel)

        self.card_translate = QFrame()
        translate_layout = QVBoxLayout(self.card_translate)
        translate_layout.setContentsMargins(16, 16, 16, 16)
        translate_layout.setSpacing(12)
        self.lbl_translate = QLabel("翻譯")
        self.lbl_translate.setStyleSheet("font-weight: bold;")
        self.lbl_translate_hint = QLabel("Google 翻譯免 Key 但需網路，本機 Gemma 免雲端 Key，線上 AI 則需設定 API Key (｡•̀ᴗ-)✧")
        self.lbl_translate_hint.setWordWrap(True)
        translate_layout.addWidget(self.lbl_translate)
        translate_layout.addWidget(self.lbl_translate_hint)

        self.lbl_translate_summary = QLabel("目前：Google 翻譯")
        self.lbl_translate_summary.setWordWrap(True)
        translate_layout.addWidget(self.lbl_translate_summary)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(8)
        self.lbl_translate_mode = QLabel("翻譯模式")
        mode_row.addWidget(self.lbl_translate_mode)
        mode_row.addStretch()
        self.translate_mode_group = QButtonGroup(self)
        self.translate_mode_group.setExclusive(True)
        self.btn_translate_google = QPushButton("Google 翻譯")
        self.btn_translate_google.setCheckable(True)
        self.btn_translate_google.setCursor(Qt.PointingHandCursor)
        self.btn_translate_google.clicked.connect(lambda: self.on_translate_mode_clicked(False))
        self.translate_mode_group.addButton(self.btn_translate_google)
        mode_row.addWidget(self.btn_translate_google)
        self.btn_translate_ai = QPushButton("Gemma AI 翻譯")
        self.btn_translate_ai.setCheckable(True)
        self.btn_translate_ai.setCursor(Qt.PointingHandCursor)
        self.btn_translate_ai.clicked.connect(lambda: self.on_translate_mode_clicked(True))
        self.translate_mode_group.addButton(self.btn_translate_ai)
        mode_row.addWidget(self.btn_translate_ai)
        translate_layout.addLayout(mode_row)

        self.advanced_translate_frame = QFrame()
        advanced_translate_layout = QVBoxLayout(self.advanced_translate_frame)
        advanced_translate_layout.setContentsMargins(14, 14, 14, 14)
        advanced_translate_layout.setSpacing(10)
        self.lbl_advanced_translate = QLabel("進階翻譯設定")
        self.lbl_advanced_hint = QLabel("只有 AI 模式會用到這些欄位喔～ (・ω・)ノ")
        self.lbl_advanced_hint.setWordWrap(True)
        advanced_translate_layout.addWidget(self.lbl_advanced_translate)
        advanced_translate_layout.addWidget(self.lbl_advanced_hint)

        self.lbl_api_key = QLabel("Google API KEY")
        advanced_translate_layout.addWidget(self.lbl_api_key)
        self.input_api_key = QLineEdit()
        self.input_api_key.setEchoMode(QLineEdit.Password)
        self.input_api_key.setPlaceholderText("請在此輸入 Google API KEY (・ω・)")
        self.input_api_key.textChanged.connect(self.on_api_key_text_changed)
        advanced_translate_layout.addWidget(self.input_api_key)

        self.lbl_ai_model = QLabel("AI 模型")
        advanced_translate_layout.addWidget(self.lbl_ai_model)
        self.cmb_ai_model = QComboBox()
        for label, model_name in SUPPORTED_AI_MODELS:
            self.cmb_ai_model.addItem(label, model_name)
        self.cmb_ai_model.currentIndexChanged.connect(self.on_ai_model_changed)
        advanced_translate_layout.addWidget(self.cmb_ai_model)

        self.chk_auto_switch = QCheckBox("自動切換")
        self.chk_auto_switch.toggled.connect(self.on_auto_switch_toggled)
        advanced_translate_layout.addWidget(self.chk_auto_switch)
        translate_layout.addWidget(self.advanced_translate_frame)
        self.advanced_translate_frame.setVisible(False)

        self.card_ocr = QFrame()
        self.card_ocr.setObjectName("settingsOcrCard")
        ocr_layout = QVBoxLayout(self.card_ocr)
        ocr_layout.setContentsMargins(16, 16, 16, 16)
        ocr_layout.setSpacing(10)
        self.lbl_ocr = QLabel("OCR")
        self.lbl_ocr.setStyleSheet("font-weight: bold;")
        self.lbl_ocr_hint = QLabel("閥值與字元清理會直接影響辨識品質喔～ (｡•ㅅ•｡)")
        self.lbl_ocr_hint.setWordWrap(True)
        ocr_layout.addWidget(self.lbl_ocr)
        ocr_layout.addWidget(self.lbl_ocr_hint)

        self.auto_scan_panel = QFrame()
        auto_scan_layout = QVBoxLayout(self.auto_scan_panel)
        auto_scan_layout.setContentsMargins(14, 14, 14, 14)
        auto_scan_layout.setSpacing(10)
        self.lbl_auto_scan = QLabel("10 秒按鈕")
        self.lbl_auto_scan.setStyleSheet("font-weight: bold;")
        self.lbl_auto_scan_hint = QLabel("中心秒數與偏移幅度會同步到主畫面喔～ (◍•ᴗ•◍)")
        self.lbl_auto_scan_hint.setWordWrap(True)
        auto_scan_layout.addWidget(self.lbl_auto_scan)
        auto_scan_layout.addWidget(self.lbl_auto_scan_hint)

        center_row = QHBoxLayout()
        self.lbl_random_scan_center = QLabel("中心秒數")
        center_row.addWidget(self.lbl_random_scan_center)
        center_row.addStretch()
        self.spin_random_scan_center = QSpinBox()
        self.spin_random_scan_center.setRange(1, 300)
        self.spin_random_scan_center.setSuffix(" 秒")
        self.spin_random_scan_center.valueChanged.connect(self.on_random_scan_settings_changed)
        center_row.addWidget(self.spin_random_scan_center)
        auto_scan_layout.addLayout(center_row)
        self.slider_random_scan_center = QSlider(Qt.Horizontal)
        self.slider_random_scan_center.setRange(1, 300)
        self.slider_random_scan_center.setTickPosition(QSlider.TicksBelow)
        self.slider_random_scan_center.setTickInterval(60)
        self.slider_random_scan_center.valueChanged.connect(self.spin_random_scan_center.setValue)
        auto_scan_layout.addWidget(self.slider_random_scan_center)

        jitter_row = QHBoxLayout()
        self.lbl_random_scan_jitter = QLabel("偏移幅度")
        jitter_row.addWidget(self.lbl_random_scan_jitter)
        jitter_row.addStretch()
        self.spin_random_scan_jitter = QSpinBox()
        self.spin_random_scan_jitter.setRange(0, 100)
        self.spin_random_scan_jitter.setSuffix(" %")
        self.spin_random_scan_jitter.valueChanged.connect(self.on_random_scan_settings_changed)
        jitter_row.addWidget(self.spin_random_scan_jitter)
        auto_scan_layout.addLayout(jitter_row)
        self.slider_random_scan_jitter = QSlider(Qt.Horizontal)
        self.slider_random_scan_jitter.setRange(0, 100)
        self.slider_random_scan_jitter.setTickPosition(QSlider.TicksBelow)
        self.slider_random_scan_jitter.setTickInterval(25)
        self.slider_random_scan_jitter.valueChanged.connect(self.spin_random_scan_jitter.setValue)
        auto_scan_layout.addWidget(self.slider_random_scan_jitter)

        threshold_row = QHBoxLayout()
        self.lbl_auto_threshold_refresh = QLabel("閥值刷新")
        threshold_row.addWidget(self.lbl_auto_threshold_refresh)
        threshold_row.addStretch()
        self.spin_auto_threshold_refresh_minutes = QSpinBox()
        self.spin_auto_threshold_refresh_minutes.setRange(
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN,
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX,
        )
        self.spin_auto_threshold_refresh_minutes.setSuffix(" 分鐘")
        self.spin_auto_threshold_refresh_minutes.valueChanged.connect(self.on_auto_threshold_refresh_changed)
        threshold_row.addWidget(self.spin_auto_threshold_refresh_minutes)
        auto_scan_layout.addLayout(threshold_row)
        self.slider_auto_threshold_refresh = QSlider(Qt.Horizontal)
        self.slider_auto_threshold_refresh.setRange(
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN,
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX,
        )
        self.slider_auto_threshold_refresh.setTickPosition(QSlider.TicksBelow)
        self.slider_auto_threshold_refresh.setTickInterval(5)
        self.slider_auto_threshold_refresh.valueChanged.connect(self.spin_auto_threshold_refresh_minutes.setValue)
        auto_scan_layout.addWidget(self.slider_auto_threshold_refresh)

        self.lbl_random_scan_summary = QLabel("目前：10s 附近 · 約 8 ~ 12 秒")
        self.lbl_random_scan_summary.setWordWrap(True)
        auto_scan_layout.addWidget(self.lbl_random_scan_summary)
        self.lbl_auto_threshold_refresh_summary = QLabel("狀態：每 10 分鐘重新評估一次閥值")
        self.lbl_auto_threshold_refresh_summary.setWordWrap(True)
        auto_scan_layout.addWidget(self.lbl_auto_threshold_refresh_summary)
        ocr_layout.addWidget(self.auto_scan_panel)

        self.card_region_render = QFrame()
        self.card_region_render.setObjectName("settingsRegionRenderCard")
        region_render_layout = QVBoxLayout(self.card_region_render)
        region_render_layout.setContentsMargins(16, 16, 16, 16)
        region_render_layout.setSpacing(10)
        self.lbl_region_render = QLabel("框選顯示")
        self.lbl_region_render.setStyleSheet("font-weight: bold;")
        self.lbl_region_render_hint = QLabel("氣泡模式保留原本樣式，浮雕模式會貼近原文位置喔～ (´▽｀)")
        self.lbl_region_render_hint.setWordWrap(True)
        region_render_layout.addWidget(self.lbl_region_render)
        region_render_layout.addWidget(self.lbl_region_render_hint)

        render_row = QHBoxLayout()
        self.lbl_region_render_mode = QLabel("顯示方式")
        render_row.addWidget(self.lbl_region_render_mode)
        render_row.addStretch()
        self.cmb_region_render_mode = QComboBox()
        self.cmb_region_render_mode.addItem("氣泡功能", REGION_RENDER_BUBBLE)
        self.cmb_region_render_mode.addItem("浮雕功能", REGION_RENDER_RELIEF)
        self.cmb_region_render_mode.addItem("截圖模式", REGION_RENDER_SCREENSHOT)
        self.cmb_region_render_mode.currentIndexChanged.connect(self.on_region_render_mode_changed)
        render_row.addWidget(self.cmb_region_render_mode)
        region_render_layout.addLayout(render_row)

        self.lbl_region_render_summary = QLabel("目前：氣泡功能")
        self.lbl_region_render_summary.setWordWrap(True)
        region_render_layout.addWidget(self.lbl_region_render_summary)

        self.card_relief = QFrame()
        self.card_relief.setObjectName("settingsReliefCard")
        relief_layout = QVBoxLayout(self.card_relief)
        relief_layout.setContentsMargins(16, 16, 16, 16)
        relief_layout.setSpacing(10)
        self.lbl_relief = QLabel("浮雕細節")
        self.lbl_relief.setStyleSheet("font-weight: bold;")
        self.lbl_relief_hint = QLabel("只在浮雕模式下啟用，X 與 Y 設為 0 會精準對齊原位喔～ (・ω・)ノ")
        self.lbl_relief_hint.setWordWrap(True)
        relief_layout.addWidget(self.lbl_relief)
        relief_layout.addWidget(self.lbl_relief_hint)

        offset_x_row = QHBoxLayout()
        self.lbl_relief_offset_x = QLabel("X 軸位移")
        offset_x_row.addWidget(self.lbl_relief_offset_x)
        self.slider_relief_offset_x = QSlider(Qt.Horizontal)
        self.slider_relief_offset_x.setRange(-RELIEF_MAX_OFFSET_PX, RELIEF_MAX_OFFSET_PX)
        self.slider_relief_offset_x.valueChanged.connect(self.on_relief_setting_changed)
        offset_x_row.addWidget(self.slider_relief_offset_x)
        self.spin_relief_offset_x = _linked_numeric_input(self.slider_relief_offset_x, self.lbl_relief_offset_x, " px")
        offset_x_row.addWidget(self.spin_relief_offset_x)
        relief_layout.addLayout(offset_x_row)

        font_row = QHBoxLayout()
        self.lbl_relief_font = QLabel("文字大小")
        font_row.addWidget(self.lbl_relief_font)
        font_row.addStretch()
        self.spin_relief_font = QSpinBox()
        self.spin_relief_font.setRange(8, 48)
        self.spin_relief_font.setSuffix(" pt")
        self.spin_relief_font.setKeyboardTracking(False)
        self.spin_relief_font.valueChanged.connect(self.on_relief_setting_changed)
        font_row.addWidget(self.spin_relief_font)
        relief_layout.addLayout(font_row)

        offset_y_row = QHBoxLayout()
        self.lbl_relief_offset_y = QLabel("Y 軸位移")
        offset_y_row.addWidget(self.lbl_relief_offset_y)
        self.slider_relief_offset_y = QSlider(Qt.Horizontal)
        self.slider_relief_offset_y.setRange(-RELIEF_MAX_OFFSET_PX, RELIEF_MAX_OFFSET_PX)
        self.slider_relief_offset_y.valueChanged.connect(self.on_relief_setting_changed)
        offset_y_row.addWidget(self.slider_relief_offset_y)
        self.spin_relief_offset_y = _linked_numeric_input(self.slider_relief_offset_y, self.lbl_relief_offset_y, " px")
        offset_y_row.addWidget(self.spin_relief_offset_y)
        relief_layout.addLayout(offset_y_row)

        opacity_row = QHBoxLayout()
        self.lbl_relief_opacity = QLabel("選區框透明度")
        opacity_row.addWidget(self.lbl_relief_opacity)
        self.slider_relief_opacity = QSlider(Qt.Horizontal)
        self.slider_relief_opacity.setRange(0, 100)
        self.slider_relief_opacity.valueChanged.connect(self.on_relief_setting_changed)
        opacity_row.addWidget(self.slider_relief_opacity)
        self.spin_relief_opacity = _linked_numeric_input(self.slider_relief_opacity, self.lbl_relief_opacity, "%")
        opacity_row.addWidget(self.spin_relief_opacity)
        relief_layout.addLayout(opacity_row)

        self.lbl_relief_summary = QLabel("目前：自動 · 18 pt · 選區框透明度 40%")
        self.lbl_relief_summary.setWordWrap(True)
        relief_layout.addWidget(self.lbl_relief_summary)

        self.card_appearance = QFrame()
        appearance_layout = QVBoxLayout(self.card_appearance)
        appearance_layout.setContentsMargins(16, 16, 16, 16)
        appearance_layout.setSpacing(10)
        self.lbl_appearance = QLabel("外觀")
        self.lbl_appearance.setStyleSheet("font-weight: bold;")
        self.chk_dark_mode = QCheckBox("深色模式")
        self.chk_dark_mode.toggled.connect(self.controller.set_theme_mode)
        appearance_layout.addWidget(self.lbl_appearance)
        appearance_layout.addWidget(self.chk_dark_mode)

        content_row = QHBoxLayout()
        content_row.setSpacing(14)

        left_panel = QWidget()
        left_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        left_col = QVBoxLayout(left_panel)
        left_col.setSpacing(12)
        left_col.addWidget(self.card_ocr)
        left_col.addWidget(self.card_region_render)
        left_col.addWidget(self.card_relief)
        left_col.addStretch()

        right_panel = QWidget()
        right_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        right_col = QVBoxLayout(right_panel)
        right_col.setSpacing(12)
        right_col.addWidget(self.card_translate)
        right_col.addWidget(self.card_appearance)
        right_col.addStretch()

        self.settings_splitter = QSplitter(Qt.Horizontal)
        self.settings_splitter.setChildrenCollapsible(False)
        self.settings_splitter.setHandleWidth(8)
        self.settings_splitter.addWidget(left_panel)
        self.settings_splitter.addWidget(right_panel)
        self.settings_splitter.setStretchFactor(0, 1)
        self.settings_splitter.setStretchFactor(1, 1)
        self.settings_splitter.setSizes([2, 1])
        content_row.addWidget(self.settings_splitter)
        layout.addLayout(content_row)
        layout.addStretch()
        self.left_panel = left_panel
        self.right_panel = right_panel
        self.auto_scan_panel.setStyleSheet("QFrame { background: transparent; border: none; }")
        self.advanced_translate_frame.setStyleSheet("QFrame { background: transparent; border: none; }")

    def on_translate_mode_clicked(self, use_ai):
        self._ai_requested = bool(use_ai)
        self.controller.toggle_ai_translation(use_ai)
        self.sync_from_controller()

    def on_api_key_text_changed(self, text):
        self.controller.on_api_key_changed(text)
        if text.strip() and self._ai_requested and not getattr(self.controller.worker, "use_gemma_translation", False):
            self.controller.toggle_ai_translation(True)
        self.update_translate_summary()

    def on_ai_model_changed(self, index):
        self.controller.on_ai_model_changed(index)
        self.update_translate_summary()

    def on_auto_switch_toggled(self, checked):
        self.controller.set_gemma_auto_switch_mode(checked)
        self.update_translate_summary()

    def set_translate_mode(self, use_ai):
        self.btn_translate_google.blockSignals(True)
        self.btn_translate_ai.blockSignals(True)
        self.btn_translate_google.setChecked(not use_ai)
        self.btn_translate_ai.setChecked(use_ai)
        self.btn_translate_google.blockSignals(False)
        self.btn_translate_ai.blockSignals(False)
        self.set_translate_advanced_visible(True)
        self.update_key_state(use_ai)
        if use_ai and not self.input_api_key.text().strip():
            self.input_api_key.setFocus()
        self.update_translate_summary()

    def on_random_scan_settings_changed(self, *_):
        self.controller.on_random_scan_settings_changed(
            self.spin_random_scan_center.value(),
            self.spin_random_scan_jitter.value(),
        )
        self.update_random_scan_summary()

    def on_auto_threshold_refresh_changed(self, *_):
        self.controller.set_auto_threshold_refresh_minutes(self.spin_auto_threshold_refresh_minutes.value())
        self.update_auto_threshold_refresh_summary()

    def on_region_render_mode_clicked(self, mode):
        self.controller.on_region_render_mode_changed(mode)
        self.update_region_render_summary()

    def on_relief_setting_changed(self, *_):
        self.controller.on_region_relief_settings_changed(
            self.slider_relief_offset_x.value(),
            self.slider_relief_offset_y.value(),
            self.spin_relief_font.value(),
            self.slider_relief_opacity.value(),
        )
        self.update_relief_summary()

    def set_translate_advanced_visible(self, visible):
        self.advanced_translate_frame.setVisible(visible)
        self.adjustSize()
        QTimer.singleShot(0, self._lock_settings_columns)

    def update_random_scan_summary(self):
        center = max(1, int(self.spin_random_scan_center.value()))
        jitter = max(0, int(self.spin_random_scan_jitter.value()))
        spread = max(0, int(round(center * jitter / 100.0)))
        low = max(1, center - spread)
        high = max(low, center + spread)
        self.lbl_random_scan_summary.setText(translation_tools.ui_text(
            self._current_ui_language(), "settings_random_scan_summary",
            center=center, low=low, high=high,
        ))

    def update_auto_threshold_refresh_summary(self):
        minutes = max(1, int(self.spin_auto_threshold_refresh_minutes.value()))
        self.lbl_auto_threshold_refresh_summary.setText(translation_tools.ui_text(
            self._current_ui_language(), "settings_auto_threshold_refresh_summary", minutes=minutes,
        ))

    def update_region_render_summary(self):
        mode = self.cmb_region_render_mode.itemData(self.cmb_region_render_mode.currentIndex())
        if mode == REGION_RENDER_RELIEF:
            key = "settings_region_render_summary_relief"
            self.card_relief.setVisible(True)
        elif mode == REGION_RENDER_SCREENSHOT:
            key = "settings_region_render_summary_screenshot"
            self.card_relief.setVisible(False)
        else:
            key = "settings_region_render_summary_bubble"
            self.card_relief.setVisible(False)
        self.lbl_region_render_summary.setText(
            translation_tools.ui_text(self._current_ui_language(), key)
        )
        self.adjustSize()

    def update_relief_summary(self):
        font_pt = int(self.spin_relief_font.value())
        offset_x = int(self.slider_relief_offset_x.value())
        offset_y = int(self.slider_relief_offset_y.value())
        opacity = int(self.slider_relief_opacity.value())
        _sync_numeric_inputs(self)
        self.lbl_relief_summary.setText(translation_tools.ui_text(
            self._current_ui_language(), "settings_relief_summary",
            font_pt=font_pt, offset_x=offset_x, offset_y=offset_y, opacity=opacity,
        ))
    def update_translate_summary(self):
        use_ai = self.btn_translate_ai.isChecked()
        model_name = self.cmb_ai_model.currentText() if self.cmb_ai_model.count() else "Gemma"
        lang = self._current_ui_language()
        if use_ai:
            auto_state = ("自動切替 ON" if self.chk_auto_switch.isChecked() else "自動切替 OFF") if lang == "ja" else (("Auto switch ON" if self.chk_auto_switch.isChecked() else "Auto switch OFF") if lang == "en" else ("自動切換 ON" if self.chk_auto_switch.isChecked() else "自動切換 OFF"))
            self.lbl_translate_summary.setText(
                f"AI 翻訳 · {model_name} · {auto_state}" if lang == "ja" else (
                    f"AI translation · {model_name} · {auto_state}" if lang == "en" else f"狀態：AI 翻譯 · {model_name} · {auto_state}"
                )
            )
        else:
            self.lbl_translate_summary.setText(
                "Google 翻訳 · API キー不要" if lang == "ja" else (
                    "Google Translate · no API key required" if lang == "en" else "狀態：Google 翻譯 · 免 API KEY"
                )
            )

    def update_key_state(self, enabled):
        self.input_api_key.setEnabled(enabled)
        self.cmb_ai_model.setEnabled(enabled)
        self.chk_auto_switch.setEnabled(enabled)

    def sync_from_controller(self):
        self.chk_dark_mode.blockSignals(True)
        self.chk_dark_mode.setChecked(self.controller.is_dark_mode)
        self.chk_dark_mode.blockSignals(False)

        self.spin_random_scan_center.blockSignals(True)
        self.spin_random_scan_center.setValue(self.controller.random_scan_center_seconds)
        self.spin_random_scan_center.blockSignals(False)
        self.slider_random_scan_center.blockSignals(True)
        self.slider_random_scan_center.setValue(self.controller.random_scan_center_seconds)
        self.slider_random_scan_center.blockSignals(False)

        self.spin_random_scan_jitter.blockSignals(True)
        self.spin_random_scan_jitter.setValue(self.controller.random_scan_jitter_percent)
        self.spin_random_scan_jitter.blockSignals(False)
        self.slider_random_scan_jitter.blockSignals(True)
        self.slider_random_scan_jitter.setValue(self.controller.random_scan_jitter_percent)
        self.slider_random_scan_jitter.blockSignals(False)

        self.spin_auto_threshold_refresh_minutes.blockSignals(True)
        self.spin_auto_threshold_refresh_minutes.setValue(self.controller.auto_threshold_refresh_minutes)
        self.spin_auto_threshold_refresh_minutes.blockSignals(False)
        self.slider_auto_threshold_refresh.blockSignals(True)
        self.slider_auto_threshold_refresh.setValue(self.controller.auto_threshold_refresh_minutes)
        self.slider_auto_threshold_refresh.blockSignals(False)

        self.cmb_region_render_mode.blockSignals(True)
        if self.controller.region_render_mode == REGION_RENDER_RELIEF:
            render_index = 1
        elif self.controller.region_render_mode == REGION_RENDER_SCREENSHOT:
            render_index = 2
        else:
            render_index = 0
        self.cmb_region_render_mode.setCurrentIndex(render_index)
        self.cmb_region_render_mode.blockSignals(False)

        self.slider_relief_offset_x.blockSignals(True)
        self.slider_relief_offset_x.setValue(self.controller.region_relief_offset_x)
        self.slider_relief_offset_x.blockSignals(False)

        self.spin_relief_font.blockSignals(True)
        self.spin_relief_font.setValue(self.controller.region_relief_font_pt)
        self.spin_relief_font.blockSignals(False)

        self.slider_relief_offset_y.blockSignals(True)
        self.slider_relief_offset_y.setValue(self.controller.region_relief_offset_y)
        self.slider_relief_offset_y.blockSignals(False)

        self.slider_relief_opacity.blockSignals(True)
        self.slider_relief_opacity.setValue(self.controller.region_frame_opacity)
        self.slider_relief_opacity.blockSignals(False)

        self.input_api_key.blockSignals(True)
        self.input_api_key.setText(self.controller.worker.google_api_key)
        self.input_api_key.blockSignals(False)

        self.cmb_ai_model.blockSignals(True)
        self.cmb_ai_model.setCurrentIndex(self.controller.cmb_ai_model.currentIndex())
        self.cmb_ai_model.blockSignals(False)

        self.chk_auto_switch.blockSignals(True)
        self.chk_auto_switch.setChecked(self.controller.worker.gemma_auto_switch_enabled)
        self.chk_auto_switch.blockSignals(False)

        self.btn_translate_google.blockSignals(True)
        self.btn_translate_ai.blockSignals(True)
        ai_enabled = bool(getattr(self.controller.worker, "use_gemma_translation", False))
        if ai_enabled:
            self._ai_requested = True
        self.btn_translate_google.setChecked(not ai_enabled)
        self.btn_translate_ai.setChecked(ai_enabled)
        self.btn_translate_google.blockSignals(False)
        self.btn_translate_ai.blockSignals(False)
        self.set_translate_advanced_visible(bool(ai_enabled or self._ai_requested))
        self.update_translate_summary()
        self.update_random_scan_summary()
        self.update_auto_threshold_refresh_summary()
        self.update_region_render_summary()
        self.update_relief_summary()
        QTimer.singleShot(0, self._lock_settings_columns)

    def _lock_settings_columns(self):
        if not hasattr(self, "settings_splitter"):
            return
        total_width = self.settings_splitter.width()
        if total_width <= 0:
            return
        handle_width = self.settings_splitter.handleWidth()
        available_width = max(0, total_width - handle_width)
        left_width = int(available_width * 0.60)
        right_width = available_width - left_width
        if hasattr(self, "left_panel") and hasattr(self, "right_panel"):
            self.left_panel.setMinimumWidth(left_width)
            self.left_panel.setMaximumWidth(left_width)
            self.right_panel.setMinimumWidth(right_width)
            self.right_panel.setMaximumWidth(right_width)
        self.settings_splitter.blockSignals(True)
        self.settings_splitter.setSizes([left_width, right_width])
        self.settings_splitter.blockSignals(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._lock_settings_columns()

    def update_theme(self, theme_mode):
        theme = resolve_theme(theme_mode)
        settings_styles = build_settings_styles(theme)
        self.setStyleSheet(theme.base_qss())
        import os
        is_dark = theme.key != "light"
        bg_image = "assets/bg_dark.png" if is_dark else "assets/bg_light.png"
        bg_image_path = _resource_path(bg_image)
        base_style = theme.window_qss(radius=20, border_width=2).strip().rstrip('}')
        style_with_bg = base_style + f" background-image: url('{bg_image_path}'); background-position: center; background-repeat: no-repeat; }}"
        self.frame.setStyleSheet(style_with_bg)
        self.header_panel.setStyleSheet(theme.header_qss(radius=16))
        self.card_translate.setStyleSheet(theme.panel_qss("primary", radius=16))
        self.card_ocr.setStyleSheet(theme.panel_qss("subtle", radius=16))
        self.card_region_render.setStyleSheet(theme.panel_qss("subtle", radius=16))
        self.card_relief.setStyleSheet(theme.panel_qss("subtle", radius=16))
        self.card_appearance.setStyleSheet(theme.panel_qss("subtle", radius=16))
        self.advanced_translate_frame.setStyleSheet(f"QFrame {{ background-color: {theme.accent_soft}; border: 1px solid {theme.border}; border-radius: 12px; }}")
        self.lbl_title.setStyleSheet(f"font-size: 18px; font-weight: 600; color: {theme.text}; background: transparent; border: none;")
        self.lbl_subtitle.setStyleSheet(f"font-size: 11px; color: {theme.subtext}; background: transparent; border: none;")
        self.lbl_autosave.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_sync_state.setStyleSheet(f"color: {theme.text}; background-color: {theme.card_bg}; border: 1px solid {theme.border}; border-radius: 999px; padding: 4px 10px;")
        self.lbl_appearance.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.text};")
        self.lbl_ocr.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.text};")
        self.lbl_region_render.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.text};")
        self.lbl_region_render_hint.setStyleSheet(f"color: {theme.subtext};")
        self.lbl_region_render_mode.setStyleSheet(f"color: {theme.text};")
        self.lbl_region_render_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_relief.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.text};")
        self.lbl_relief_hint.setStyleSheet(f"color: {theme.subtext};")
        self.lbl_relief_offset_x.setStyleSheet(f"color: {theme.text};")
        self.lbl_relief_font.setStyleSheet(f"color: {theme.text};")
        self.lbl_relief_offset_y.setStyleSheet(f"color: {theme.text};")
        self.lbl_relief_opacity.setStyleSheet(f"color: {theme.text};")
        self.lbl_relief_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_translate.setStyleSheet(f"font-size: 14px; font-weight: 700; color: {theme.text};")
        self.lbl_advanced_translate.setStyleSheet(f"font-size: 12px; font-weight: 700; color: {theme.accent};")
        self.lbl_advanced_hint.setStyleSheet(f"color: {theme.subtext};")
        self.lbl_ocr_hint.setStyleSheet(f"color: {theme.subtext};")
        self.lbl_translate_hint.setStyleSheet(f"color: {theme.subtext};")
        self.lbl_random_scan_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_auto_threshold_refresh.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_auto_threshold_refresh_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_translate_summary.setStyleSheet(theme.pill_qss("accent"))
        spinbox_style = (
            f"QSpinBox {{ background-color: {theme.input_bg}; color: {theme.text}; border: 1px solid {theme.border}; "
            f"border-top-color: {settings_styles.get('settings_card_highlight', theme.border)}; "
            f"border-bottom: 2px solid {settings_styles.get('settings_card_edge', theme.border)}; "
            f"border-radius: 8px; padding: 3px 8px; }} "
            f"QSpinBox:focus {{ border: 2px solid {theme.accent}; }} "
            f"QSpinBox:disabled {{ background-color: {theme.control_disabled_bg}; color: {theme.control_disabled_fg}; border-color: {theme.control_disabled_bg}; }} "
            "QSpinBox::up-button, QSpinBox::down-button { width: 16px; border: none; background: transparent; }"
        )
        self.spin_auto_threshold_refresh_minutes.setStyleSheet(spinbox_style)
        for spin in (self.spin_relief_offset_x, self.spin_relief_offset_y, self.spin_relief_opacity, self.spin_relief_font):
            spin.setStyleSheet(spinbox_style)
        self.btn_close.setStyleSheet(theme.button_qss("ghost"))

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.old_pos = event.globalPosition().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.old_pos is not None and event.buttons() & Qt.LeftButton:
            delta = event.globalPosition().toPoint() - self.old_pos
            self.move(self.x() + delta.x(), self.y() + delta.y())
            self.old_pos = event.globalPosition().toPoint()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.old_pos = None
        super().mouseReleaseEvent(event)

HISTORY_EXPORT_SCHEMA_VERSION = 1


def _json_safe_history_value(value):
    if isinstance(value, tuple):
        return [_json_safe_history_value(item) for item in value]
    if isinstance(value, list):
        return [_json_safe_history_value(item) for item in value]
    if isinstance(value, dict):
        safe_value = {}
        for key, item in value.items():
            safe_key = str(key)
            if safe_key in safe_value:
                raise TypeError("translation_history_not_serializable")
            safe_value[safe_key] = _json_safe_history_value(item)
        return safe_value
    return value


def build_translation_history_export_payload(cache):
    records = []
    for key, value in (cache or {}).items():
        records.append({
            "key": _json_safe_history_value(key),
            "value": _json_safe_history_value(value),
        })
    payload = {"schema_version": HISTORY_EXPORT_SCHEMA_VERSION, "records": records}
    try:
        json.dumps(payload, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError("translation_history_not_serializable") from exc
    return payload


def write_translation_history_export(path, cache):
    payload = build_translation_history_export_payload(cache)
    with open(path, "w", encoding="utf-8") as fp:
        json.dump(payload, fp, ensure_ascii=False, indent=2, allow_nan=False)

class SettingsWindowRevamp(QWidget):
    def closeEvent(self, event):
        self.on_cancel_clicked()
        event.accept()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "princess_portrait"):
            from celestial_ui import adapt_settings
            adapt_settings(self)

    def toggle_screenshot_prompt(self, expanded):
        if not expanded and self.input_screenshot_gemma_prompt.hasFocus():
            self.screenshot_prompt_toggle.setFocus()
        self.screenshot_prompt_body.setVisible(expanded)
        self.screenshot_prompt_toggle.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)

    def __init__(self, controller):
        super().__init__(controller)
        self.controller = controller
        self.setWindowTitle("設定頁面")
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setObjectName("settingsWindowRevamp")
        self.old_pos = None
        self._ai_requested = False
        self._knowledge_title_dirty = False
        self.controller.knowledge_build_progress.connect(self.on_knowledge_build_progress)
        self.controller.knowledge_build_candidate_ready.connect(self.on_knowledge_build_candidate_ready)
        self.controller.knowledge_build_finished.connect(self.on_knowledge_build_finished)
        self.controller.knowledge_build_error.connect(self.on_knowledge_build_error)
        self.controller.knowledge_build_cancelled.connect(self.on_knowledge_build_cancelled)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        # Match the compact desktop layout before child widgets negotiate
        # their size hints; the legacy three-column form is hidden below.
        self.setMinimumSize(760, 520)
        self.resize(1422, 800)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(0)

        self.backdrop_panel = CelestialBackdropPanel()
        self.backdrop_panel.setObjectName("settingsBackdropPanel")
        self.backdrop_panel.setAttribute(Qt.WA_StyledBackground, True)

        # Apple-style subtle drop shadow from the legacy settings surface.
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(30)
        shadow.setColor(QColor(0, 0, 0, 60))
        shadow.setOffset(0, 10)
        self.backdrop_panel.setGraphicsEffect(shadow)

        backdrop = QVBoxLayout(self.backdrop_panel)
        backdrop.setContentsMargins(0, 0, 0, 0)
        backdrop.setSpacing(12)

        self.top_panel = QWidget()
        self.top_panel.setObjectName("settingsTopPanel")
        self.top_panel.setAttribute(Qt.WA_StyledBackground, True)
        top = QVBoxLayout(self.top_panel)
        top.setContentsMargins(22, 18, 22, 8)
        top.setSpacing(14)

        top_row = QHBoxLayout()
        top_row.setSpacing(12)

        self.btn_export_history = QPushButton("匯出翻譯歷史")
        self.btn_export_history.setObjectName("settingsNavBtn")
        self.btn_export_history.clicked.connect(self.export_history)
        top_row.addWidget(self.btn_export_history)
        self.lbl_brand_icon = QLabel("☁️")
        self.lbl_brand_icon.setFixedSize(40, 40)
        self.lbl_brand_icon.setAlignment(Qt.AlignCenter)
        top_row.addWidget(self.lbl_brand_icon)
        title_box = QHBoxLayout()
        title_box.setSpacing(18)
        self.lbl_page_title = QLabel("")
        self.lbl_page_subtitle = QLabel("")
        self.lbl_page_title.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.lbl_page_subtitle.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        title_box.addWidget(self.lbl_page_title)
        title_box.addWidget(self.lbl_page_subtitle)
        top_row.addLayout(title_box)
        top_row.addStretch()
        self.btn_close = QPushButton("✕")
        self.btn_close.setText("✕")
        self.btn_close.setFixedSize(36, 36)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.on_cancel_clicked)
        top_row.addWidget(self.btn_close)
        top.addLayout(top_row)

        chip_row = QHBoxLayout()
        chip_row.setSpacing(10)
        self.ocr_backend_panel = OcrBackendSettingsPanel(self.controller, self)
        self.ocr_backend_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.ocr_backend_panel.setVisible(False)
        theme_chip = QWidget()
        theme_chip_layout = QHBoxLayout(theme_chip)
        theme_chip_layout.setContentsMargins(0, 0, 0, 0)
        theme_chip_layout.setSpacing(4)
        self.lbl_theme_mode = QLabel("🎨")
        self.lbl_theme_mode.setFixedWidth(24)
        self.lbl_theme_mode.setAlignment(Qt.AlignCenter)
        theme_chip_layout.addWidget(self.lbl_theme_mode)
        self.cmb_theme_mode_chip = QComboBox()
        self.cmb_theme_mode_chip.setCursor(Qt.PointingHandCursor)
        self.cmb_theme_mode_chip.setMinimumWidth(150)
        self.cmb_theme_mode_chip.currentIndexChanged.connect(self.on_theme_mode_changed)
        theme_chip_layout.addWidget(self.cmb_theme_mode_chip)
        chip_row.addWidget(theme_chip)

        language_chip = QWidget()
        language_chip_layout = QHBoxLayout(language_chip)
        language_chip_layout.setContentsMargins(0, 0, 0, 0)
        language_chip_layout.setSpacing(4)
        self.lbl_ui_language = QLabel("🌐")
        self.lbl_ui_language.setFixedWidth(24)
        self.lbl_ui_language.setAlignment(Qt.AlignCenter)
        language_chip_layout.addWidget(self.lbl_ui_language)
        self.cmb_ui_language_chip = QComboBox()
        self.cmb_ui_language_chip.setCursor(Qt.PointingHandCursor)
        self.cmb_ui_language_chip.setMinimumWidth(170)
        self.cmb_ui_language_chip.currentIndexChanged.connect(self.on_ui_language_changed)
        language_chip_layout.addWidget(self.cmb_ui_language_chip)
        chip_row.addWidget(language_chip)

        knowledge_chip = QWidget()
        knowledge_chip_layout = QHBoxLayout(knowledge_chip)
        knowledge_chip_layout.setContentsMargins(0, 0, 0, 0)
        knowledge_chip_layout.setSpacing(4)
        self.lbl_knowledge_work = QLabel("📖")
        self.lbl_knowledge_work.setFixedWidth(24)
        self.lbl_knowledge_work.setAlignment(Qt.AlignCenter)
        knowledge_chip_layout.addWidget(self.lbl_knowledge_work)
        self.input_knowledge_title = QLineEdit()
        self.input_knowledge_title.setMinimumWidth(180)
        self.input_knowledge_title.setMaximumWidth(420)
        self.input_knowledge_title.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.input_knowledge_title.textChanged.connect(self.on_knowledge_title_changed)
        knowledge_chip_layout.addWidget(self.input_knowledge_title)
        self.lbl_knowledge_status = QLabel("")
        self.lbl_knowledge_status.setMinimumWidth(112)
        self.lbl_knowledge_status.setMaximumWidth(190)
        self.lbl_knowledge_status.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.lbl_knowledge_status.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        knowledge_chip_layout.addWidget(self.lbl_knowledge_status)
        self.btn_knowledge_action = QPushButton("")
        self.btn_knowledge_action.setCursor(Qt.PointingHandCursor)
        self.btn_knowledge_action.setMinimumWidth(124)
        self.btn_knowledge_action.clicked.connect(self.on_knowledge_action_clicked)
        knowledge_chip_layout.addWidget(self.btn_knowledge_action)
        chip_row.addWidget(knowledge_chip, 1)
        chip_row.addStretch()
        top.addLayout(chip_row)

        knowledge_options_row = QHBoxLayout()
        knowledge_options_row.setSpacing(8)
        knowledge_options_row.addSpacing(24)
        self.cmb_knowledge_model = QComboBox()
        self.cmb_knowledge_model.setCursor(Qt.PointingHandCursor)
        for model_id in RESEARCH_MODEL_IDS:
            self.cmb_knowledge_model.addItem(model_id, model_id)
        default_model_index = self.cmb_knowledge_model.findData(DEFAULT_GEMMA4_MODEL)
        self.cmb_knowledge_model.setCurrentIndex(max(0, default_model_index))
        self.cmb_knowledge_model.setMinimumWidth(190)
        knowledge_options_row.addWidget(self.cmb_knowledge_model)
        self.input_knowledge_sources = QLineEdit()
        self.input_knowledge_sources.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        knowledge_options_row.addWidget(self.input_knowledge_sources, 1)
        top.addLayout(knowledge_options_row)

        self.shell_panel = QFrame()
        self.shell_panel.setObjectName("settingsShellPanel")
        shell = QVBoxLayout(self.shell_panel)
        shell.setContentsMargins(22, 8, 22, 0)
        shell.setSpacing(0)

        self.frame = QFrame()
        shell.addWidget(self.frame)
        main = QVBoxLayout(self.frame)
        main.setContentsMargins(0, 0, 0, 0)
        main.setSpacing(0)
        backdrop.addWidget(self.top_panel)
        backdrop.addWidget(self.shell_panel)
        root.addWidget(self.backdrop_panel)

        self.translation_panel = TranslationSettingsPanel(self.controller, SUPPORTED_AI_MODELS, self)
        self.translation_panel.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.card_translate = self.translation_panel.card_translate
        self.lbl_translate = self.translation_panel.lbl_translate
        self.lbl_translate_hint = self.translation_panel.lbl_translate_hint
        self.lbl_translate_summary = self.translation_panel.lbl_translate_summary
        self.lbl_translate_mode = self.translation_panel.lbl_translate_mode
        self.btn_translate_google = self.translation_panel.btn_translate_google
        self.btn_translate_ai = self.translation_panel.btn_translate_ai
        self.lbl_api_key = self.translation_panel.lbl_api_key
        self.input_api_key = self.translation_panel.input_api_key
        self.lbl_ai_model = self.translation_panel.lbl_ai_model
        self.cmb_ai_model = self.translation_panel.cmb_ai_model
        self.lbl_gemma_prompt = self.translation_panel.lbl_gemma_prompt
        self.input_gemma_prompt = self.translation_panel.input_gemma_prompt
        self.chk_auto_switch = self.translation_panel.chk_auto_switch

        self.card_ocr = QFrame()
        self.card_ocr.setObjectName("settingsOcrCard")
        ocr = QVBoxLayout(self.card_ocr)
        ocr.setContentsMargins(17, 15, 17, 15)
        ocr.setSpacing(8)
        ocr.setAlignment(Qt.AlignTop)
        self.lbl_ocr = QLabel("自動掃描")
        self.lbl_ocr_hint = QLabel("主人可以依喜好調整自動掃描的秒數與偏移幅度喔～ (◍•ᴗ•◍)")
        self.lbl_ocr_hint.setWordWrap(True)
        self.lbl_ocr_hint.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.lbl_ocr.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.lbl_ocr.setStyleSheet("background: transparent; border: none;")
        ocr.addWidget(self.lbl_ocr)
        ocr.addWidget(self.lbl_ocr_hint)
        ocr.addWidget(self.ocr_backend_panel)
        self.ocr_backend_panel.setVisible(True)

        self.lbl_windows_ocr_language = QLabel()
        self.lbl_windows_ocr_language_hint = QLabel()
        self.lbl_windows_ocr_language_hint.setWordWrap(True)
        self.cmb_windows_ocr_language = QComboBox()
        self.cmb_windows_ocr_language.setMinimumWidth(220)
        for key, locale in (("ja", "ja-JP"), ("zh_tw", "zh-Hant-TW")):
            self.cmb_windows_ocr_language.addItem(
                localization.tr(f"settings_windows_ocr_language.{key}", self._current_ui_language()),
                locale,
            )
        selected_ocr_language = getattr(self.controller, "windows_ocr_language", "ja-JP")
        selected_index = self.cmb_windows_ocr_language.findData(selected_ocr_language)
        self.cmb_windows_ocr_language.setCurrentIndex(max(0, selected_index))
        self.cmb_windows_ocr_language.currentIndexChanged.connect(
            self.on_windows_ocr_language_changed
        )
        ocr_language_row = QHBoxLayout()
        ocr_language_row.addWidget(self.lbl_windows_ocr_language)
        ocr_language_row.addStretch()
        ocr_language_row.addWidget(self.cmb_windows_ocr_language)
        ocr.addLayout(ocr_language_row)
        self.lbl_windows_ocr_language_status = QLabel()
        self.lbl_windows_ocr_language_status.setWordWrap(True)
        ocr.addWidget(self.lbl_windows_ocr_language_status)
        ocr.addWidget(self.lbl_windows_ocr_language_hint)

        self.chk_manga_mode = QCheckBox()
        self.chk_manga_mode.setChecked(getattr(self.controller, "manga_mode_enabled", True))
        self.chk_manga_mode.toggled.connect(self.controller.on_manga_mode_changed)
        ocr.addWidget(self.chk_manga_mode)

        self.chk_region_pass_through = QCheckBox("允許滑鼠穿透框選區 (可直接點擊背景遊戲) (・ω・)")
        self.chk_region_pass_through.setChecked(getattr(self.controller, "region_pass_through", False))
        self.chk_region_pass_through.toggled.connect(self.controller.on_region_pass_through_changed)
        ocr.addWidget(self.chk_region_pass_through)

        self.auto_scan_panel = QWidget()
        self.lbl_auto_scan = QLabel("掃描設定")
        self.lbl_auto_scan_hint = QLabel("中心秒數與偏移幅度會同步到主畫面喔～ (◍•ᴗ•◍)")
        ocr.addWidget(self.lbl_auto_scan)
        ocr.addWidget(self.lbl_auto_scan_hint)
        center_row = QHBoxLayout()
        center_row.setSpacing(8)
        self.lbl_random_scan_center = QLabel("中心秒數")
        center_row.addWidget(self.lbl_random_scan_center)
        center_row.addStretch()
        self.spin_random_scan_center = QSpinBox()
        self.spin_random_scan_center.setRange(1, 300)
        self.spin_random_scan_center.setSuffix(" 秒")
        self.spin_random_scan_center.valueChanged.connect(self.on_random_scan_settings_changed)
        center_row.addWidget(self.spin_random_scan_center)
        ocr.addLayout(center_row)
        self.slider_random_scan_center = QSlider(Qt.Horizontal)
        self.slider_random_scan_center.setRange(1, 300)
        self.slider_random_scan_center.setTickPosition(QSlider.TicksBelow)
        self.slider_random_scan_center.setTickInterval(60)
        self.slider_random_scan_center.valueChanged.connect(self.spin_random_scan_center.setValue)
        ocr.addWidget(self.slider_random_scan_center)
        jitter_row = QHBoxLayout()
        jitter_row.setSpacing(8)
        self.lbl_random_scan_jitter = QLabel("偏移幅度")
        jitter_row.addWidget(self.lbl_random_scan_jitter)
        jitter_row.addStretch()
        self.spin_random_scan_jitter = QSpinBox()
        self.spin_random_scan_jitter.setRange(0, 100)
        self.spin_random_scan_jitter.setSuffix(" %")
        self.spin_random_scan_jitter.valueChanged.connect(self.on_random_scan_settings_changed)
        jitter_row.addWidget(self.spin_random_scan_jitter)
        ocr.addLayout(jitter_row)
        self.slider_random_scan_jitter = QSlider(Qt.Horizontal)
        self.slider_random_scan_jitter.setRange(0, 100)
        self.slider_random_scan_jitter.setTickPosition(QSlider.TicksBelow)
        self.slider_random_scan_jitter.setTickInterval(25)
        self.slider_random_scan_jitter.valueChanged.connect(self.spin_random_scan_jitter.setValue)
        ocr.addWidget(self.slider_random_scan_jitter)
        self.lbl_random_scan_summary = QLabel("狀態：10s 附近 · 約 8 ~ 12 秒")
        self.lbl_random_scan_summary.setWordWrap(False)
        self.lbl_random_scan_summary.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        ocr.addWidget(self.lbl_random_scan_summary)
        threshold_row = QHBoxLayout()
        threshold_row.setSpacing(8)
        self.lbl_auto_threshold_refresh = QLabel("閥值刷新")
        threshold_row.addWidget(self.lbl_auto_threshold_refresh)
        threshold_row.addStretch()
        self.spin_auto_threshold_refresh_minutes = QSpinBox()
        self.spin_auto_threshold_refresh_minutes.setRange(
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN,
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX,
        )
        self.spin_auto_threshold_refresh_minutes.setSuffix(" 分鐘")
        self.spin_auto_threshold_refresh_minutes.valueChanged.connect(self.on_auto_threshold_refresh_changed)
        threshold_row.addWidget(self.spin_auto_threshold_refresh_minutes)
        ocr.addLayout(threshold_row)
        self.slider_auto_threshold_refresh = QSlider(Qt.Horizontal)
        self.slider_auto_threshold_refresh.setRange(
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN,
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX,
        )
        self.slider_auto_threshold_refresh.setTickPosition(QSlider.TicksBelow)
        self.slider_auto_threshold_refresh.setTickInterval(5)
        self.slider_auto_threshold_refresh.valueChanged.connect(self.spin_auto_threshold_refresh_minutes.setValue)
        ocr.addWidget(self.slider_auto_threshold_refresh)
        self.lbl_auto_threshold_refresh_summary = QLabel("狀態：每 10 分鐘重新評估一次閥值")
        self.lbl_auto_threshold_refresh_summary.setWordWrap(True)
        ocr.addWidget(self.lbl_auto_threshold_refresh_summary)

        self.card_region_render = QFrame()
        self.card_region_render.setObjectName("settingsRegionRenderCard")
        render = QVBoxLayout(self.card_region_render)
        render.setContentsMargins(18, 16, 18, 16)
        render.setSpacing(8)
        render.setAlignment(Qt.AlignTop)
        self.lbl_region_render = QLabel("文字模式")
        self.lbl_region_render_hint = QLabel("在框選模式下啟用，提供三種文字顯示方式供主人切換喔～ (´▽｀)")
        self.lbl_region_render_hint.setWordWrap(True)
        self.lbl_region_render_hint.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.lbl_region_render.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.lbl_region_render.setStyleSheet("background: transparent; border: none;")
        render.addWidget(self.lbl_region_render)
        render.addWidget(self.lbl_region_render_hint)
        render_row = QHBoxLayout()
        render_row.setSpacing(8)
        self.lbl_region_render_mode = QLabel("顯示方式")
        self.lbl_region_render_mode.setStyleSheet("background: transparent; border: none; padding: 0px;")
        render_row.addWidget(self.lbl_region_render_mode)
        render_row.addStretch()
        self.render_mode_group = QButtonGroup(self)
        self.render_mode_group.setExclusive(True)
        self.btn_render_bubble = QPushButton("氣泡模式")
        self.btn_render_bubble.setCheckable(True)
        self.btn_render_bubble.setCursor(Qt.PointingHandCursor)
        self.btn_render_bubble.clicked.connect(lambda: self.on_region_render_mode_clicked(REGION_RENDER_BUBBLE))
        self.render_mode_group.addButton(self.btn_render_bubble)
        render_row.addWidget(self.btn_render_bubble)
        self.btn_render_relief = QPushButton("浮雕模式")
        self.btn_render_relief.setCheckable(True)
        self.btn_render_relief.setCursor(Qt.PointingHandCursor)
        self.btn_render_relief.clicked.connect(lambda: self.on_region_render_mode_clicked(REGION_RENDER_RELIEF))
        self.render_mode_group.addButton(self.btn_render_relief)
        render_row.addWidget(self.btn_render_relief)
        self.btn_render_screenshot = QPushButton("截圖模式")
        self.btn_render_screenshot.setCheckable(True)
        self.btn_render_screenshot.setCursor(Qt.PointingHandCursor)
        self.btn_render_screenshot.clicked.connect(lambda: self.on_region_render_mode_clicked(REGION_RENDER_SCREENSHOT))
        self.render_mode_group.addButton(self.btn_render_screenshot)
        render_row.addWidget(self.btn_render_screenshot)
        render.addLayout(render_row)
        direction_row = QHBoxLayout()
        self.lbl_manga_text_direction = QLabel()
        self.cmb_manga_text_direction = QComboBox()
        for direction in ("horizontal", "auto", "vertical"):
            self.cmb_manga_text_direction.addItem("", direction)
        direction_index = self.cmb_manga_text_direction.findData(
            getattr(self.controller, "manga_text_direction", "horizontal")
        )
        self.cmb_manga_text_direction.setCurrentIndex(max(0, direction_index))
        self.cmb_manga_text_direction.currentIndexChanged.connect(
            lambda _index: self.controller.on_manga_text_direction_changed(
                self.cmb_manga_text_direction.currentData()
            )
        )
        self.lbl_manga_text_direction.setBuddy(self.cmb_manga_text_direction)
        direction_row.addWidget(self.lbl_manga_text_direction)
        direction_row.addStretch()
        direction_row.addWidget(self.cmb_manga_text_direction)
        render.addLayout(direction_row)
        self.lbl_region_render_summary = QLabel("狀態：氣泡模式")
        self.lbl_region_render_summary.setWordWrap(False)
        self.lbl_region_render_summary.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        render.addWidget(self.lbl_region_render_summary)

        self.input_screenshot_gemma_prompt = QPlainTextEdit()
        self.input_screenshot_gemma_prompt.setPlaceholderText("此為截圖模式專用的系統提示詞（選填）。\n留空則自動使用預設的截圖翻譯指令喔～ (・ω・)")
        self.input_screenshot_gemma_prompt.setTabChangesFocus(True)
        self.input_screenshot_gemma_prompt.setMinimumHeight(122)
        self.input_screenshot_gemma_prompt.textChanged.connect(self.controller.on_screenshot_gemma_prompt_changed)
        self.input_screenshot_gemma_prompt.setVisible(True)
        render.addWidget(self.input_screenshot_gemma_prompt)

        self.card_relief = QFrame()
        self.card_relief.setObjectName("settingsReliefCard")
        relief = QVBoxLayout(self.card_relief)
        relief.setContentsMargins(18, 16, 18, 16)
        relief.setSpacing(10)
        relief.setAlignment(Qt.AlignTop)
        self.lbl_relief = QLabel("浮雕細節")
        self.lbl_relief_hint = QLabel("只在浮雕模式下啟用，X 與 Y 為 0 會精準對齊原位喔～ (・ω・)ノ")
        self.lbl_relief_hint.setWordWrap(True)
        self.lbl_relief_hint.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.lbl_relief.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Fixed)
        self.lbl_relief.setStyleSheet("background: transparent; border: none;")
        relief.addWidget(self.lbl_relief)
        relief.addWidget(self.lbl_relief_hint)

        offset_x_row = QHBoxLayout()
        self.lbl_relief_offset_x = QLabel("X 軸位移")
        self.lbl_relief_offset_x.setStyleSheet("background: transparent; border: none; padding: 0px;")
        offset_x_row.addWidget(self.lbl_relief_offset_x)
        offset_x_row.addStretch()
        self.slider_relief_offset_x = QSlider(Qt.Horizontal)
        self.slider_relief_offset_x.setRange(-RELIEF_MAX_OFFSET_PX, RELIEF_MAX_OFFSET_PX)
        self.slider_relief_offset_x.setMinimumWidth(72)
        self.slider_relief_offset_x.setMaximumWidth(130)
        self.slider_relief_offset_x.valueChanged.connect(self.on_relief_setting_changed)
        offset_x_row.addWidget(self.slider_relief_offset_x)
        self.spin_relief_offset_x = _linked_numeric_input(self.slider_relief_offset_x, self.lbl_relief_offset_x, " px")
        offset_x_row.addWidget(self.spin_relief_offset_x)
        relief.addLayout(offset_x_row)

        font_row = QHBoxLayout()
        self.lbl_relief_font = QLabel("文字大小")
        self.lbl_relief_font.setStyleSheet("background: transparent; border: none; padding: 0px;")
        font_row.addWidget(self.lbl_relief_font)
        font_row.addStretch()
        self.spin_relief_font = QSpinBox()
        self.spin_relief_font.setRange(8, 48)
        self.spin_relief_font.setSuffix(" pt")
        self.spin_relief_font.setMinimumWidth(110)
        self.spin_relief_font.setKeyboardTracking(False)
        self.spin_relief_font.valueChanged.connect(self.on_relief_setting_changed)
        font_row.addWidget(self.spin_relief_font)
        relief.addLayout(font_row)

        offset_y_row = QHBoxLayout()
        self.lbl_relief_offset_y = QLabel("Y 軸位移")
        self.lbl_relief_offset_y.setStyleSheet("background: transparent; border: none; padding: 0px;")
        offset_y_row.addWidget(self.lbl_relief_offset_y)
        offset_y_row.addStretch()
        self.slider_relief_offset_y = QSlider(Qt.Horizontal)
        self.slider_relief_offset_y.setRange(-RELIEF_MAX_OFFSET_PX, RELIEF_MAX_OFFSET_PX)
        self.slider_relief_offset_y.setMinimumWidth(72)
        self.slider_relief_offset_y.setMaximumWidth(130)
        self.slider_relief_offset_y.valueChanged.connect(self.on_relief_setting_changed)
        offset_y_row.addWidget(self.slider_relief_offset_y)
        self.spin_relief_offset_y = _linked_numeric_input(self.slider_relief_offset_y, self.lbl_relief_offset_y, " px")
        offset_y_row.addWidget(self.spin_relief_offset_y)
        relief.addLayout(offset_y_row)

        opacity_row = QHBoxLayout()
        self.lbl_relief_opacity = QLabel("邊框透明度")
        self.lbl_relief_opacity.setStyleSheet("background: transparent; border: none; padding: 0px;")
        opacity_row.addWidget(self.lbl_relief_opacity)
        opacity_row.addStretch()
        self.slider_relief_opacity = QSlider(Qt.Horizontal)
        self.slider_relief_opacity.setRange(0, 100)
        self.slider_relief_opacity.setMinimumWidth(72)
        self.slider_relief_opacity.setMaximumWidth(130)
        self.slider_relief_opacity.valueChanged.connect(self.on_relief_setting_changed)
        opacity_row.addWidget(self.slider_relief_opacity)
        self.spin_relief_opacity = _linked_numeric_input(self.slider_relief_opacity, self.lbl_relief_opacity, "%")
        opacity_row.addWidget(self.spin_relief_opacity)
        relief.addLayout(opacity_row)
        self.lbl_relief_summary = QLabel("狀態：自動 · 18 pt · 選區框透明度 40%")
        self.lbl_relief_summary.setWordWrap(False)
        self.lbl_relief_summary.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        relief.addWidget(self.lbl_relief_summary)
        body = QWidget()
        body.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        body_grid = QGridLayout(body)
        body_grid.setContentsMargins(0, 0, 0, 0)
        body_grid.setHorizontalSpacing(14)
        body_grid.setVerticalSpacing(14)
        body_grid.setColumnStretch(0, 1)
        body_grid.setColumnStretch(1, 1)
        body_grid.setColumnStretch(2, 1)
        # Preserve the legacy near-equal three-column composition.  Without a
        # floor, the Translation card's flexible labels can collapse while the
        # denser OCR/render cards claim the available width.
        for column in range(3):
            body_grid.setColumnMinimumWidth(column, 300)
        body_grid.setRowStretch(0, 1)
        body_grid.setRowStretch(1, 1)

        # The legacy shell is intentionally three columns.  The modern
        # TranslationSettingsPanel remains the source of provider/model state;
        # only its host layout changes here.
        for card in (self.translation_panel, self.card_ocr, self.card_region_render, self.card_relief):
            card.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.translation_panel.setMinimumWidth(300)
        self.card_ocr.setMinimumWidth(300)
        self.card_region_render.setMinimumWidth(300)
        self.card_relief.setMinimumWidth(300)
        body_grid.addWidget(self.translation_panel, 0, 0, 2, 1)
        body_grid.addWidget(self.card_ocr, 0, 1, 2, 1)
        body_grid.addWidget(self.card_region_render, 0, 2)
        body_grid.addWidget(self.card_relief, 1, 2)
        # Keep the legacy three-column cluster compact and left-aligned so the
        # character remains visible in the right-side safe area.  The host is
        # full width; only the card cluster has a bounded width.
        self.body_host = QWidget()
        self.body_host.setObjectName("settingsBodyHost")
        self.body_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        body_host_layout = QHBoxLayout(self.body_host)
        body_host_layout.setContentsMargins(0, 0, 0, 0)
        body_host_layout.setSpacing(0)
        body.setMinimumWidth(928)
        body.setMaximumWidth(1040)
        body.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        body_host_layout.addWidget(body, 0, Qt.AlignLeft)
        body_host_layout.addStretch(1)
        main.addWidget(self.body_host)

        footer = QWidget()
        footer.setObjectName("settingsFooter")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(0, 16, 0, 0)
        footer_layout.setSpacing(10)
        footer_layout.addStretch()
        self.btn_reset_defaults = QPushButton("↻")
        self.btn_reset_defaults.setCursor(Qt.PointingHandCursor)
        self.btn_reset_defaults.setMinimumWidth(170)
        self.btn_cancel = QPushButton("")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setMinimumWidth(110)
        self.btn_cancel.clicked.connect(self.on_cancel_clicked)
        self.btn_save = QPushButton("✓")
        self.btn_save.setCursor(Qt.PointingHandCursor)
        self.btn_save.setMinimumWidth(120)
        self.btn_save.clicked.connect(self.on_save_clicked)
        footer_layout.addWidget(self.btn_reset_defaults)
        footer_layout.addWidget(self.btn_cancel)
        footer_layout.addWidget(self.btn_save)
        main.addWidget(footer)

        self.auto_scan_panel.setStyleSheet("QFrame { background: transparent; border: none; }")
        compose_settings(self, top, theme_chip, language_chip, knowledge_chip,
                         knowledge_options_row, body, footer_layout)
        self.close_shortcut = QShortcut(QKeySequence("Escape"), self)
        self.close_shortcut.activated.connect(self.on_cancel_clicked)
        self.save_shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        self.save_shortcut.activated.connect(self.on_save_clicked)
        self.refresh_localized_texts()

    def on_translate_mode_clicked(self, use_ai):
        self.translation_panel.on_translate_mode_clicked(use_ai)

    def on_api_key_text_changed(self, text):
        self.translation_panel.on_api_key_text_changed(text)

    def on_ai_model_changed(self, index):
        self.translation_panel.on_ai_model_changed(index)

    def on_auto_switch_toggled(self, checked):
        self.translation_panel.on_auto_switch_toggled(checked)

    def on_gemma_prompt_changed(self):
        if hasattr(self.translation_panel, "on_gemma_prompt_changed"):
            self.translation_panel.on_gemma_prompt_changed()

    def set_translate_mode(self, use_ai):
        self.translation_panel.set_translate_mode(use_ai)

    def set_translate_advanced_visible(self, visible):
        self.translation_panel.set_translate_advanced_visible(visible)

    def on_random_scan_settings_changed(self, *_):
        self.controller.on_random_scan_settings_changed(self.spin_random_scan_center.value(), self.spin_random_scan_jitter.value())
        self.update_random_scan_summary()

    def on_windows_ocr_language_changed(self, index):
        language = self.cmb_windows_ocr_language.itemData(index)
        if language:
            self.controller.set_windows_ocr_language(language)

    def refresh_windows_ocr_language_status(self):
        lang = self._current_ui_language()
        status = getattr(self.controller, "windows_ocr_language_status", "pending")
        if status == "pending":
            message = localization.tr("settings_windows_ocr_language.pending", lang)
        elif status == "actual":
            effective = getattr(self.controller, "windows_ocr_effective_language", None)
            language = self._windows_ocr_language_label(effective, lang)
            message = localization.tr(
                "settings_windows_ocr_language.actual", lang, actual_language=language
            )
        elif status == "fallback":
            effective = getattr(self.controller, "windows_ocr_effective_language", None)
            language = self._windows_ocr_language_label(effective, lang)
            message = localization.tr(
                "settings_windows_ocr_language.fallback", lang, actual_language=language
            )
        else:
            message = localization.tr("settings_windows_ocr_language.unverified", lang)
        self.lbl_windows_ocr_language_status.setText(message)

    @staticmethod
    def _windows_ocr_language_label(language, ui_language):
        labels = {
            "ja-JP": "settings_windows_ocr_language.ja",
            "zh-Hant-TW": "settings_windows_ocr_language.zh_tw",
        }
        key = labels.get(language)
        if key:
            return localization.tr(key, ui_language)
        return language if Controller._is_safe_windows_language_tag(language) else localization.tr(
            "settings_windows_ocr_language.unverified", ui_language
        )

    def on_auto_threshold_refresh_changed(self, *_):
        self.controller.set_auto_threshold_refresh_minutes(self.spin_auto_threshold_refresh_minutes.value())
        self.update_auto_threshold_refresh_summary()

    def on_region_render_mode_clicked(self, mode):
        self.controller.on_region_render_mode_changed(mode)
        self.update_region_render_summary()

    def on_relief_setting_changed(self, *_):
        self.controller.on_region_relief_settings_changed(
            self.slider_relief_offset_x.value(),
            self.slider_relief_offset_y.value(),
            self.spin_relief_font.value(),
            self.slider_relief_opacity.value(),
        )
        self.update_relief_summary()

    def _current_ui_language(self):
        return translation_tools.get_ui_language(self.controller)

    def _sync_theme_mode_combo(self):
        current_theme = getattr(self.controller, "theme_mode", "dark" if self.controller.is_dark_mode else "light")
        lang = self._current_ui_language()
        self.cmb_theme_mode_chip.blockSignals(True)
        self.cmb_theme_mode_chip.clear()
        for theme in ThemeRegistry.available():
            self.cmb_theme_mode_chip.addItem(translation_tools.theme_label(theme.key, lang), theme.key)
        index = self.cmb_theme_mode_chip.findData(current_theme)
        if index < 0:
            index = 0
        self.cmb_theme_mode_chip.setCurrentIndex(index)
        self.cmb_theme_mode_chip.blockSignals(False)

    def _sync_ui_language_combo(self):
        current_language = self._current_ui_language()
        self.cmb_ui_language_chip.blockSignals(True)
        self.cmb_ui_language_chip.clear()
        for label, code in translation_tools.ui_language_options(current_language):
            self.cmb_ui_language_chip.addItem(label, code)
        index = self.cmb_ui_language_chip.findData(current_language)
        if index < 0:
            index = 0
        self.cmb_ui_language_chip.setCurrentIndex(index)
        self.cmb_ui_language_chip.blockSignals(False)

    def refresh_localized_texts(self):
        lang = self._current_ui_language()
        if hasattr(self, "translation_panel"):
            self.translation_panel.refresh_localized_texts()
        self.setWindowTitle(translation_tools.ui_text(lang, "settings_title"))
        self.btn_export_history.setText(translation_tools.ui_text(lang, "settings_export_history"))
        self.lbl_page_title.setText("CloudHime")
        self.lbl_page_subtitle.setText(translation_tools.ui_text(lang, "settings_subtitle"))
        self.btn_close.setToolTip(translation_tools.ui_text(lang, "settings_close"))
        self.btn_close.setText("")
        self.btn_close.setAccessibleName(self.btn_close.toolTip())
        self.lbl_theme_mode.setText("🎨")
        self.lbl_theme_mode.setToolTip(translation_tools.ui_text(lang, "settings_theme_mode"))
        self.lbl_ui_language.setText("🌐")
        self.lbl_ui_language.setToolTip(translation_tools.ui_text(lang, "settings_ui_language"))
        self.lbl_knowledge_work.setText("📖")
        self.lbl_knowledge_work.setToolTip(translation_tools.ui_text(lang, "settings_knowledge_placeholder"))
        self.input_knowledge_title.setPlaceholderText(
            translation_tools.ui_text(lang, "settings_knowledge_placeholder")
        )
        self.cmb_knowledge_model.setToolTip(
            translation_tools.ui_text(lang, "settings_knowledge_model_hint")
        )
        self.input_knowledge_sources.setPlaceholderText(
            translation_tools.ui_text(lang, "settings_knowledge_sources_placeholder")
        )
        if not self._knowledge_is_building():
            self.btn_knowledge_action.setText(self._knowledge_action_text())
            self._refresh_knowledge_status()
        self.btn_reset_defaults.setText(translation_tools.ui_text(lang, "settings_reset_defaults"))
        self.btn_cancel.setText(translation_tools.ui_text(lang, "settings_close"))
        self.btn_cancel.setToolTip(self.lbl_page_subtitle.text())
        self.btn_save.setText(translation_tools.ui_text(lang, "settings_save"))
        self.spin_random_scan_center.setSuffix(" sec" if lang == "en" else " 秒")
        self.spin_auto_threshold_refresh_minutes.setSuffix(" min" if lang == "en" else (" 分" if lang == "ja" else " 分鐘"))
        self.lbl_ocr.setText(translation_tools.ui_text(lang, "settings_ocr_title"))
        self.lbl_ocr_hint.setText(translation_tools.ui_text(lang, "settings_ocr_hint"))
        self.lbl_windows_ocr_language.setText(
            localization.tr("settings_windows_ocr_language", lang)
        )
        self.lbl_windows_ocr_language_hint.setText(
            localization.tr("settings_windows_ocr_language_hint", lang)
        )
        for index, key in enumerate(("ja", "zh_tw")):
            self.cmb_windows_ocr_language.setItemText(
                index, localization.tr(f"settings_windows_ocr_language.{key}", lang)
            )
        self.refresh_windows_ocr_language_status()
        self.chk_manga_mode.setText(localization.tr("settings_manga_mode", lang))
        self.chk_manga_mode.setToolTip(localization.tr("settings_manga_mode_hint", lang))
        self.lbl_manga_text_direction.setText(localization.tr("settings_manga_text_direction", lang))
        self.cmb_manga_text_direction.setAccessibleName(self.lbl_manga_text_direction.text())
        self.cmb_manga_text_direction.setToolTip(localization.tr("settings_manga_text_direction_hint", lang))
        for index, direction in enumerate(("horizontal", "auto", "vertical")):
            self.cmb_manga_text_direction.setItemText(index, localization.tr(f"settings_manga_text_direction.{direction}", lang))
        self.chk_region_pass_through.setText(translation_tools.ui_text(lang, "settings_pass_through"))
        self.lbl_auto_scan.setText(translation_tools.ui_text(lang, "settings_auto_scan_title"))
        self.lbl_auto_scan_hint.setText(translation_tools.ui_text(lang, "settings_auto_scan_hint"))
        self.lbl_random_scan_center.setText(translation_tools.ui_text(lang, "settings_random_scan_center"))
        self.lbl_random_scan_jitter.setText(translation_tools.ui_text(lang, "settings_random_scan_jitter"))
        self.lbl_auto_threshold_refresh.setText(translation_tools.ui_text(lang, "settings_threshold_refresh"))
        self.lbl_region_render.setText(translation_tools.ui_text(lang, "settings_region_render_title"))
        self.lbl_region_render_hint.setText(translation_tools.ui_text(lang, "settings_region_render_hint"))
        self.lbl_region_render_mode.setText(translation_tools.ui_text(lang, "settings_region_render_mode"))
        self.btn_render_bubble.setText(translation_tools.ui_text(lang, "settings_render_bubble"))
        self.btn_render_relief.setText(translation_tools.ui_text(lang, "settings_render_relief"))
        self.btn_render_screenshot.setText(translation_tools.ui_text(lang, "settings_render_screenshot"))
        self.input_screenshot_gemma_prompt.setPlaceholderText(
            translation_tools.ui_text(lang, "settings_screenshot_prompt_placeholder")
        )
        self.lbl_relief.setText(translation_tools.ui_text(lang, "settings_relief_title"))
        self.lbl_relief_hint.setText(translation_tools.ui_text(lang, "settings_relief_hint"))
        self.lbl_relief_offset_x.setText(translation_tools.ui_text(lang, "settings_relief_offset_x"))
        self.lbl_relief_font.setText(translation_tools.ui_text(lang, "settings_relief_font"))
        self.lbl_relief_offset_y.setText(translation_tools.ui_text(lang, "settings_relief_offset_y"))
        self.lbl_relief_opacity.setText(translation_tools.ui_text(lang, "settings_relief_opacity"))
        self._sync_theme_mode_combo()
        self._sync_ui_language_combo()
        self.update_random_scan_summary()
        self.update_auto_threshold_refresh_summary()
        self.update_region_render_summary()
        self.update_relief_summary()
        localize_settings(self, lang)

    def on_theme_mode_changed(self, index):
        combo = self.sender()
        if combo is None or not hasattr(combo, "itemData"):
            return
        theme_mode = combo.itemData(index)
        if not theme_mode:
            return
        self.controller.set_theme_mode(theme_mode)

    def on_ui_language_changed(self, index):
        combo = self.sender()
        if combo is None or not hasattr(combo, "itemData"):
            return
        language_code = combo.itemData(index)
        if not language_code:
            return
        if hasattr(self.controller, "set_ui_language"):
            self.controller.set_ui_language(language_code)
        else:
            self.controller.ui_language = localization.normalize_ui_language(language_code)
            self.refresh_localized_texts()

    def on_save_clicked(self):
        if getattr(self.controller, "pending_translation_provider_id", None):
            self.controller._open_required_provider_setup()
            return
        previous_title = str(
            getattr(self.controller, "active_work_title", "") or ""
        )
        commit = getattr(self.controller, "commit_active_work_title", None)
        save = getattr(self.controller, "save_settings", None)
        committed = False
        try:
            if callable(commit):
                commit(self.input_knowledge_title.text())
                committed = True
            saved = bool(save()) if callable(save) else True
        except Exception:
            saved = False
        if not saved:
            if committed and callable(commit):
                try:
                    commit(previous_title)
                except Exception:
                    pass
            status = getattr(self, "lbl_knowledge_status", None)
            if status is not None:
                status.setText(
                    translation_tools.ui_text(
                        self._current_ui_language(),
                        "settings_save_failed",
                    )
                )
                self.settings_tabs.setCurrentIndex(2)
            return
        self._knowledge_title_dirty = False
        self.hide()
    def on_cancel_clicked(self):
        cancel_setup = getattr(self.controller, "cancel_translation_provider_setup", None)
        if callable(cancel_setup):
            cancel_setup()
        if self._knowledge_is_building():
            cancel = getattr(self.controller, "cancel_knowledge_research", None)
            if callable(cancel):
                cancel()
        self._knowledge_title_dirty = False
        self._sync_knowledge_from_controller(force=True)
        self.hide()

    def _knowledge_is_building(self):
        return bool(self.btn_knowledge_action.property("knowledgeBuilding"))

    def _knowledge_action_text(self):
        lang = self._current_ui_language()
        if self._knowledge_pack_for_title(self.input_knowledge_title.text()) is not None:
            return translation_tools.ui_text(lang, "settings_knowledge_update")
        return translation_tools.ui_text(lang, "settings_knowledge_research")

    def _knowledge_pack_for_title(self, title):
        finder = getattr(self.controller, "find_knowledge_pack", None)
        return finder(title) if callable(finder) else None

    def _refresh_knowledge_status(self):
        title = self.input_knowledge_title.text().strip()
        lang = self._current_ui_language()
        if self._knowledge_is_building():
            self.input_knowledge_title.setEnabled(False)
            self.cmb_knowledge_model.setEnabled(False)
            self.input_knowledge_sources.setEnabled(False)
            self.btn_knowledge_action.setEnabled(False)
            return
        self.input_knowledge_title.setEnabled(True)
        self.cmb_knowledge_model.setEnabled(True)
        self.input_knowledge_sources.setEnabled(True)
        pack = self._knowledge_pack_for_title(title)
        self.btn_knowledge_action.setEnabled(bool(title))
        self.btn_knowledge_action.setText(self._knowledge_action_text())
        if not title:
            self.lbl_knowledge_status.setText("")
        elif pack is not None:
            self.lbl_knowledge_status.setText(translation_tools.ui_text(lang, "settings_knowledge_ready"))
        else:
            self.lbl_knowledge_status.setText(translation_tools.ui_text(lang, "settings_knowledge_missing"))

    def on_knowledge_title_changed(self, _text):
        if self._knowledge_is_building():
            return
        self._knowledge_title_dirty = True
        self._refresh_knowledge_status()

    def on_knowledge_action_clicked(self):
        title = self.input_knowledge_title.text().strip()
        if not title or self._knowledge_is_building():
            self._refresh_knowledge_status()
            return
        starter = getattr(self.controller, "start_knowledge_research", None)
        self.btn_knowledge_action.setProperty("knowledgeBuilding", True)
        self.input_knowledge_title.setEnabled(False)
        self.cmb_knowledge_model.setEnabled(False)
        self.input_knowledge_sources.setEnabled(False)
        self.btn_knowledge_action.setEnabled(False)
        self.btn_knowledge_action.setText(
            translation_tools.ui_text(self._current_ui_language(), "settings_knowledge_building")
        )
        self.lbl_knowledge_status.setText(
            translation_tools.ui_text(self._current_ui_language(), "settings_knowledge_building")
        )
        started = False
        try:
            source_urls = tuple(self.input_knowledge_sources.text().split())
            model_name = str(self.cmb_knowledge_model.currentData() or DEFAULT_GEMMA4_MODEL)
            started = bool(
                starter(title, source_urls=source_urls, model_name=model_name)
            ) if callable(starter) else False
        except Exception:
            started = False
        if not started:
            self.btn_knowledge_action.setProperty("knowledgeBuilding", False)
            self._refresh_knowledge_status()
            self.lbl_knowledge_status.setText(
                translation_tools.ui_text(self._current_ui_language(), "settings_knowledge_unavailable")
            )

    def on_knowledge_build_progress(self, progress):
        if not self._knowledge_is_building():
            return
        try:
            percent = max(0, min(100, int(getattr(progress, "percent", 0) or 0)))
        except (TypeError, ValueError):
            percent = 0
        self.lbl_knowledge_status.setText(
            translation_tools.ui_text(
                self._current_ui_language(),
                "settings_knowledge_progress",
                percent=percent,
            )
        )

    def _finish_knowledge_build_ui(self):
        self.btn_knowledge_action.setProperty("knowledgeBuilding", False)
        self.input_knowledge_title.setEnabled(True)
        self.cmb_knowledge_model.setEnabled(True)
        self.input_knowledge_sources.setEnabled(True)
        self._refresh_knowledge_status()

    def on_knowledge_build_candidate_ready(self, title, result):
        self._finish_knowledge_build_ui()
        draft = getattr(result, "research_draft", {})
        candidate = getattr(result, "candidate", {})
        sources = draft.get("sources", []) if isinstance(draft, dict) else []
        readable_count = sum(
            1 for source in sources
            if isinstance(source, dict) and source.get("status") == "read"
        )
        entry_count = len(candidate.get("entries", [])) if isinstance(candidate, dict) else 0
        conflict_count = len(candidate.get("conflicts", [])) if isinstance(candidate, dict) else 0
        rejected_count = len(candidate.get("rejected", [])) if isinstance(candidate, dict) else 0
        lang = self._current_ui_language()
        answer = QMessageBox.question(
            self,
            translation_tools.ui_text(lang, "settings_knowledge_review_title"),
            translation_tools.ui_text(
                lang,
                "settings_knowledge_review_message",
                title=title,
                sources=readable_count,
                entries=entry_count,
                conflicts=conflict_count,
                rejected=rejected_count,
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            confirmer = getattr(self.controller, "confirm_knowledge_candidate", None)
            if callable(confirmer) and confirmer():
                return
            self.lbl_knowledge_status.setText(
                translation_tools.ui_text(lang, "settings_knowledge_failed")
            )
            return
        discarder = getattr(self.controller, "discard_knowledge_candidate", None)
        if callable(discarder):
            discarder()
        self.lbl_knowledge_status.setText(
            translation_tools.ui_text(lang, "settings_knowledge_not_saved")
        )

    def on_knowledge_build_finished(self, _title, _pack):
        self._finish_knowledge_build_ui()
        self.lbl_knowledge_status.setText(
            translation_tools.ui_text(self._current_ui_language(), "settings_knowledge_ready")
        )

    def on_knowledge_build_error(self, _job_id, _error):
        self._finish_knowledge_build_ui()
        self.lbl_knowledge_status.setText(
            translation_tools.ui_text(self._current_ui_language(), "settings_knowledge_failed")
        )

    def on_knowledge_build_cancelled(self, _job_id):
        self._finish_knowledge_build_ui()

    def _sync_knowledge_from_controller(self, force=False):
        if self._knowledge_is_building():
            return
        if not force and getattr(self, "_knowledge_title_dirty", False):
            self._refresh_knowledge_status()
            return
        title = str(getattr(self.controller, "active_work_title", "") or "")
        self.input_knowledge_title.blockSignals(True)
        self.input_knowledge_title.setText(title)
        self.input_knowledge_title.blockSignals(False)
        self._refresh_knowledge_status()

    def eventFilter(self, obj, event):
        return super().eventFilter(obj, event)

    def set_translate_advanced_visible(self, visible):
        self.translation_panel.set_translate_advanced_visible(visible)

    def update_random_scan_summary(self):
        lang = self._current_ui_language()
        center = max(1, int(self.spin_random_scan_center.value()))
        jitter = max(0, int(self.spin_random_scan_jitter.value()))
        spread = max(0, int(round(center * jitter / 100.0)))
        low = max(1, center - spread)
        high = max(low, center + spread)
        self.lbl_random_scan_summary.setText(
            translation_tools.ui_text(lang, "settings_random_scan_summary").format(
                center=center,
                low=low,
                high=high,
            )
        )

    def update_auto_threshold_refresh_summary(self):
        lang = self._current_ui_language()
        minutes = max(1, int(self.spin_auto_threshold_refresh_minutes.value()))
        self.lbl_auto_threshold_refresh_summary.setText(
            translation_tools.ui_text(lang, "settings_auto_threshold_refresh_summary").format(minutes=minutes)
        )

    def update_region_render_summary(self):
        lang = self._current_ui_language()
        mode = self.controller.region_render_mode
        if mode == REGION_RENDER_RELIEF:
            self.lbl_region_render_summary.setText(
                translation_tools.ui_text(lang, "settings_region_render_summary_relief")
            )
            self.update_relief_state(True)
            self.input_screenshot_gemma_prompt.setVisible(True)
        elif mode == REGION_RENDER_SCREENSHOT:
            self.lbl_region_render_summary.setText(
                translation_tools.ui_text(lang, "settings_region_render_summary_screenshot")
            )
            self.update_relief_state(False)
            self.input_screenshot_gemma_prompt.setVisible(True)
        else:
            self.lbl_region_render_summary.setText(
                translation_tools.ui_text(lang, "settings_region_render_summary_bubble")
            )
            self.update_relief_state(False)
            self.input_screenshot_gemma_prompt.setVisible(True)

    def update_relief_summary(self):
        lang = self._current_ui_language()
        font_pt = int(self.spin_relief_font.value())
        offset_x = int(self.slider_relief_offset_x.value())
        offset_y = int(self.slider_relief_offset_y.value())
        opacity = int(self.slider_relief_opacity.value())
        _sync_numeric_inputs(self)
        self.lbl_relief_summary.setText(
            translation_tools.ui_text(lang, "settings_relief_summary").format(
                font_pt=font_pt,
                offset_x=offset_x,
                offset_y=offset_y,
                opacity=opacity,
            )
        )

    def update_translate_summary(self):
        self.translation_panel.update_translate_summary()

    def update_key_state(self, enabled):
        self.translation_panel.update_key_state(enabled)

    def update_relief_state(self, enabled):
        # The stored relief_* keys are shared text controls; retain old profiles.
        self.card_relief.setEnabled(True)
        self.slider_relief_offset_x.setEnabled(True)
        self.spin_relief_font.setEnabled(True)
        self.slider_relief_offset_y.setEnabled(True)
        self.slider_relief_opacity.setEnabled(True)
        self.card_relief.setGraphicsEffect(None)

    def sync_from_controller(self):
        theme_mode = getattr(self.controller, "theme_mode", "dark" if self.controller.is_dark_mode else "light")
        self.refresh_localized_texts()
        self._sync_knowledge_from_controller()
        ocr_backend_panel = getattr(self, "ocr_backend_panel", None)
        if ocr_backend_panel is not None:
            ocr_backend_panel.sync_from_controller()
        self.chk_manga_mode.blockSignals(True)
        self.chk_manga_mode.setChecked(getattr(self.controller, "manga_mode_enabled", True))
        self.chk_manga_mode.blockSignals(False)
        self.cmb_manga_text_direction.blockSignals(True)
        self.cmb_manga_text_direction.setCurrentIndex(max(0, self.cmb_manga_text_direction.findData(
            getattr(self.controller, "manga_text_direction", "horizontal")
        )))
        self.cmb_manga_text_direction.blockSignals(False)
        self.spin_random_scan_center.blockSignals(True)
        self.spin_random_scan_center.setValue(self.controller.random_scan_center_seconds)
        self.spin_random_scan_center.blockSignals(False)
        self.spin_random_scan_jitter.blockSignals(True)
        self.spin_random_scan_jitter.setValue(self.controller.random_scan_jitter_percent)
        self.spin_random_scan_jitter.blockSignals(False)
        self.spin_auto_threshold_refresh_minutes.blockSignals(True)
        self.spin_auto_threshold_refresh_minutes.setValue(self.controller.auto_threshold_refresh_minutes)
        self.spin_auto_threshold_refresh_minutes.blockSignals(False)
        self.slider_relief_offset_x.blockSignals(True)
        self.slider_relief_offset_x.setValue(self.controller.region_relief_offset_x)
        self.slider_relief_offset_x.blockSignals(False)
        self.spin_relief_font.blockSignals(True)
        self.spin_relief_font.setValue(self.controller.region_relief_font_pt)
        self.spin_relief_font.blockSignals(False)
        self.slider_relief_offset_y.blockSignals(True)
        self.slider_relief_offset_y.setValue(self.controller.region_relief_offset_y)
        self.slider_relief_offset_y.blockSignals(False)
        self.slider_relief_opacity.blockSignals(True)
        self.slider_relief_opacity.setValue(self.controller.region_frame_opacity)
        self.slider_relief_opacity.blockSignals(False)
        self.input_screenshot_gemma_prompt.blockSignals(True)
        screenshot_prompt = (
            getattr(self.controller, "screenshot_gemma_prompt", "")
            or self.controller.get_default_screenshot_gemma_prompt()
        )
        self.input_screenshot_gemma_prompt.setPlainText(screenshot_prompt)
        self.input_screenshot_gemma_prompt.blockSignals(False)
        translation_panel = getattr(self, "translation_panel", None)
        if translation_panel is not None:
            translation_panel.sync_from_controller()
        self._sync_theme_mode(theme_mode)
        self._sync_render_mode()
        self.update_random_scan_summary()
        self.update_auto_threshold_refresh_summary()
        self.update_region_render_summary()
        self.update_relief_summary()

    def _sync_theme_mode(self, theme_mode):
        theme_mode = str(theme_mode or "light")
        for combo in (getattr(self, "cmb_theme_mode_chip", None),):
            if combo is None:
                continue
            combo.blockSignals(True)
            index = combo.findData(theme_mode)
            if index < 0:
                index = 0
            combo.setCurrentIndex(index)
            combo.blockSignals(False)

    def _sync_render_mode(self):
        mode = getattr(self.controller, "region_render_mode", REGION_RENDER_BUBBLE)
        for button, button_mode in (
            (self.btn_render_bubble, REGION_RENDER_BUBBLE),
            (self.btn_render_relief, REGION_RENDER_RELIEF),
            (self.btn_render_screenshot, REGION_RENDER_SCREENSHOT),
        ):
            button.blockSignals(True)
            button.setChecked(mode == button_mode)
            button.blockSignals(False)

    def update_theme(self, theme_mode):
        theme = resolve_theme(theme_mode)
        is_dark = theme.key != "light"
        card_bg = "#202020" if theme.key == "high_contrast" else ("rgba(24, 24, 48, 174)" if is_dark else "rgba(255, 255, 255, 188)")
        top_bg = "#121212" if theme.key == "high_contrast" else ("rgba(20, 21, 47, 146)" if is_dark else "rgba(255, 255, 255, 140)")
        high_contrast = theme.key == "high_contrast"
        translation_border = theme.border if high_contrast else ("rgba(173, 154, 255, 118)" if is_dark else "rgba(136, 114, 224, 96)")
        ocr_border = theme.border if high_contrast else ("rgba(154, 146, 232, 112)" if is_dark else "rgba(130, 116, 214, 92)")
        render_border = theme.border if high_contrast else ("rgba(186, 160, 255, 118)" if is_dark else "rgba(144, 114, 226, 98)")
        self.refresh_localized_texts()
        self.setStyleSheet(
            theme.base_qss()
            + f"\nQWidget#settingsWindowRevamp {{ background: transparent; }}"
        )
        bg_image = "assets/bg_dark.png" if is_dark else "assets/bg_light.png"
        bg_image_path = _resource_path(bg_image)
        self.backdrop_panel.setStyleSheet(
            f"QFrame#settingsBackdropPanel {{ background-color: {theme.shell_bg}; border: 2px solid {theme.shell_border}; border-radius: 20px; "
            f"background-image: url('{bg_image_path}'); background-position: center; background-repeat: no-repeat; }}"
        )
        self.top_panel.setStyleSheet(
            f"QWidget#settingsTopPanel {{ background-color: {top_bg}; border: none; }}"
        )
        self.shell_panel.setStyleSheet(
            f"QFrame#settingsShellPanel {{ background: transparent; border: none; }}"
        )
        self.frame.setStyleSheet("QFrame { background: transparent; border: none; }")
        self.ocr_backend_panel.update_theme(theme_mode)
        self.card_translate.setStyleSheet(
            f"QFrame#translationCardHost {{ background-color: {card_bg}; border: 1px solid {translation_border}; "
            f"border-top-color: {theme.get('settings_card_highlight', translation_border)}; "
            f"border-bottom: 2px solid {theme.get('settings_card_edge', translation_border)}; border-radius: 14px; }}"
        )
        self.card_ocr.setStyleSheet(f"QFrame#settingsOcrCard {{ background-color: {card_bg}; border: 1px solid {ocr_border}; border-radius: 14px; }}")
        self.card_region_render.setStyleSheet(f"QFrame#settingsRegionRenderCard {{ background-color: {card_bg}; border: 1px solid {render_border}; border-radius: 14px; }}")
        self.card_relief.setStyleSheet(f"QFrame#settingsReliefCard {{ background-color: {card_bg}; border: 1px solid {render_border}; border-radius: 14px; }}")
        self.auto_scan_panel.setStyleSheet(theme.panel_qss("transparent"))
        self.lbl_brand_icon.setStyleSheet(f"background-color: {theme.accent_soft}; border: 1px solid {theme.border}; border-radius: 20px;")
        self.lbl_page_title.setStyleSheet(f"font-size: 20px; font-weight: 900; color: {theme.text}; background: transparent; border: none;")
        self.lbl_page_subtitle.setStyleSheet(f"font-size: 14px; color: {theme.subtext}; background: transparent; border: none;")
        self.btn_export_history.setStyleSheet(theme.jelly_button_qss())
        self.btn_close.setStyleSheet(
            f"QPushButton {{ background-color: transparent; color: {theme.subtext}; border: none; font-size: 16px; font-weight: 900; }}"
            f"QPushButton:hover {{ background-color: {theme.accent_soft}; color: {theme.text}; border-radius: 15px; }}"
            f"QPushButton:focus {{ border: 2px solid {theme.accent}; border-radius: 15px; }}"
        )
        self.lbl_ocr.setStyleSheet(f"font-size: 20px; font-weight: 900; color: {ocr_border}; background: transparent; border: none;")
        self.lbl_ocr_hint.setStyleSheet(f"font-size: 11px; color: {theme.subtext}; background: transparent; border: none;")
        self.lbl_auto_scan.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {theme.text}; background: transparent; border: none;")
        self.lbl_auto_scan_hint.setStyleSheet(f"font-size: 11px; color: {theme.subtext}; background: transparent; border: none;")
        self.lbl_auto_threshold_refresh.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_random_scan_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_auto_threshold_refresh_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_random_scan_center.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_random_scan_jitter.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_region_render.setStyleSheet(f"font-size: 20px; font-weight: 900; color: {render_border}; background: transparent; border: none;")
        self.lbl_region_render_hint.setStyleSheet(f"font-size: 11px; color: {theme.subtext}; background: transparent; border: none;")
        self.lbl_region_render_mode.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_region_render_summary.setStyleSheet(theme.pill_qss("accent"))
        self.lbl_relief.setStyleSheet(f"font-size: 14px; font-weight: 800; color: {render_border}; background: transparent; border: none;")
        self.lbl_relief_hint.setStyleSheet(f"font-size: 11px; color: {theme.subtext}; background: transparent; border: none;")
        self.lbl_relief_offset_x.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_relief_font.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_relief_offset_y.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        self.lbl_relief_opacity.setStyleSheet(f"font-size: 12px; font-weight: 600; color: {theme.subtext}; background: transparent; border: none; padding: 0px;")
        celestial_accent = theme.accent if high_contrast else ("#AD9AFF" if is_dark else "#7254DC")
        celestial_gold = theme.accent if high_contrast else ("#F2CA6B" if is_dark else "#D8AF56")
        spin_bg = theme.input_bg if high_contrast else ("rgba(36, 36, 68, 214)" if is_dark else "rgba(255, 255, 255, 236)")
        spin_border = theme.border if high_contrast else ("rgba(164, 146, 230, 112)" if is_dark else "rgba(142, 122, 214, 108)")
        spinbox_style = (
            f"QSpinBox {{ background-color: {spin_bg}; color: {theme.text}; border: 1px solid {spin_border}; "
            f"border-radius: 9px; padding: 4px 10px; font-weight: 600; }} "
            f"QSpinBox:hover {{ border-color: {celestial_accent}; }} "
            f"QSpinBox:focus {{ border: 2px solid {theme.focus}; }} "
            "QSpinBox::up-button, QSpinBox::down-button { width: 16px; border: none; background: transparent; }"
        )
        groove_bg = theme.accent_soft if high_contrast else ("rgba(173, 154, 255, 42)" if is_dark else "rgba(114, 84, 220, 32)")
        sub_page_bg = (
            theme.accent if high_contrast
            else f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {celestial_accent}, stop:1 {celestial_gold})"
        )
        slider_style = (
            f"QSlider::groove:horizontal {{ height: 7px; border-radius: 3px; background: {groove_bg}; }} "
            f"QSlider::sub-page:horizontal {{ height: 7px; border-radius: 3px; background: {sub_page_bg}; }} "
            f"QSlider::handle:horizontal {{ width: 18px; height: 18px; margin: -6px 0; border-radius: 9px; "
            f"background: {celestial_accent}; border: 2px solid #FFFFFF; }} "
            f"QSlider::handle:horizontal:hover {{ background: {celestial_gold}; }}"
        )
        self.spin_random_scan_center.setStyleSheet(spinbox_style)
        self.spin_random_scan_jitter.setStyleSheet(spinbox_style)
        self.spin_auto_threshold_refresh_minutes.setStyleSheet(spinbox_style)
        self.slider_random_scan_center.setStyleSheet(slider_style)
        self.slider_random_scan_jitter.setStyleSheet(slider_style)
        self.slider_auto_threshold_refresh.setStyleSheet(slider_style)
        self.spin_relief_font.setStyleSheet(spinbox_style)
        for spin in (self.spin_relief_offset_x, self.spin_relief_offset_y, self.spin_relief_opacity):
            spin.setStyleSheet(spinbox_style)
        self.slider_relief_offset_y.setStyleSheet(slider_style)
        self.slider_relief_opacity.setStyleSheet(slider_style)
        self.lbl_relief_summary.setStyleSheet(theme.pill_qss("accent"))
        self.cmb_theme_mode_chip.setStyleSheet(theme.combo_qss(radius=6))
        self.cmb_ui_language_chip.setStyleSheet(theme.combo_qss(radius=6))
        self.cmb_windows_ocr_language.setStyleSheet(theme.combo_qss(radius=6))
        self.input_knowledge_title.setStyleSheet(
            f"QLineEdit {{ background-color: {spin_bg}; color: {theme.text}; border: 1px solid {spin_border}; border-radius: 9px; padding: 6px 11px; }}"
            f"QLineEdit:hover {{ border-color: {celestial_accent}; }}"
            f"QLineEdit:focus {{ border: 2px solid {theme.focus}; }}"
        )
        self.input_knowledge_sources.setStyleSheet(self.input_knowledge_title.styleSheet())
        self.cmb_knowledge_model.setStyleSheet(theme.combo_qss(radius=6))
        self.lbl_knowledge_status.setStyleSheet(
            f"color: {theme.subtext}; background: transparent; border: none; font-size: 11px;"
        )
        self.btn_knowledge_action.setStyleSheet(theme.jelly_button_qss(radius=8))
        self.slider_relief_offset_x.setStyleSheet(slider_style)
        render_button_style = theme.jelly_button_qss()
        self.btn_render_bubble.setStyleSheet(render_button_style)
        self.btn_render_relief.setStyleSheet(render_button_style)
        self.btn_render_screenshot.setStyleSheet(render_button_style)
        self._sync_theme_mode(theme.key)
        self._sync_render_mode()
        self.translation_panel.update_theme(theme_mode)
        self.card_translate.setStyleSheet(
            f"QFrame#translationCardHost {{ background-color: {card_bg}; border: 1px solid {translation_border}; "
            f"border-top-color: {theme.get('settings_card_highlight', translation_border)}; "
            f"border-bottom: 2px solid {theme.get('settings_card_edge', translation_border)}; border-radius: 14px; }}"
        )
        self.lbl_translate.setStyleSheet(f"font-size: 20px; font-weight: 900; color: {translation_border}; background: transparent; border: none;")
        footer_button_style = theme.jelly_button_qss()
        self.btn_reset_defaults.setStyleSheet(footer_button_style)
        self.btn_cancel.setStyleSheet(footer_button_style)
        self.btn_save.setStyleSheet(theme.jelly_button_qss("primary"))
        self.update_relief_state(self.controller.region_render_mode == REGION_RENDER_RELIEF)
        style_settings(self, theme, bg_image_path)
        footer = self.btn_save.parentWidget()
        if footer is not None:
            footer.setStyleSheet("QWidget#settingsFooter { background: transparent; border: none; }")
        # Invalidate the full settings surface after all nested styles and
        # effects change; native Windows may otherwise keep pixels until hover.
        self.update()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)

# ==========================================
# 設定與同步
# ==========================================
    def export_history(self):
        try:
            cache = getattr(self.controller.worker, "translation_cache", {})
            if not cache:
                lang = self._current_ui_language()
                QMessageBox.information(self, translation_tools.ui_text(lang, "settings_export_history"), translation_tools.ui_text(lang, "settings_export_history_empty"))
                return
            lang = self._current_ui_language()
            path, _ = QFileDialog.getSaveFileName(
                self,
                translation_tools.ui_text(lang, "settings_export_history_dialog"),
                "cloudhime_history.json",
                "JSON Files (*.json)",
            )
            if path:
                write_translation_history_export(path, cache)
                QMessageBox.information(
                    self,
                    translation_tools.ui_text(lang, "settings_export_history"),
                    translation_tools.ui_text(lang, "settings_export_history_success", path=path),
                )
        except Exception as exc:
            lang = self._current_ui_language()
            QMessageBox.warning(
                self,
                translation_tools.ui_text(lang, "settings_export_history"),
                translation_tools.ui_text(lang, "settings_export_history_failed", error=exc),
            )

class Controller(QWidget):

    DEFAULT_GEMMA_PROMPT = translation_tools.DEFAULT_SYSTEM_PROMPT
    DEFAULT_SCREENSHOT_GEMMA_PROMPT = translation_tools.DEFAULT_SCREENSHOT_SYSTEM_PROMPT

    request_scan = Signal()
    ocr_backend_chain_request = Signal(int, object)
    windows_ocr_language_request = Signal(str)
    knowledge_build_progress = Signal(object)
    knowledge_build_candidate_ready = Signal(str, object)
    knowledge_build_finished = Signal(str, object)
    knowledge_build_error = Signal(str, object)
    knowledge_build_cancelled = Signal(str)
    remote_model_availability_request = Signal(str, int)
    luna_connection_request = Signal(str, int)

    def __init__(self, overlay):
        super().__init__()
        controller_t0 = time.perf_counter()
        last_mark = controller_t0

        def mark(stage, detail=""):
            nonlocal last_mark
            now = time.perf_counter()
            elapsed_ms = (now - last_mark) * 1000.0
            total_ms = (now - controller_t0) * 1000.0
            suffix = f"{detail} | " if detail else ""
            startup_log(f"Controller.{stage}", f"{suffix}+{elapsed_ms:.1f} ms / {total_ms:.1f} ms total")
            last_mark = now

        mark("__init__ start")
        self.overlay = overlay
        self.selection_overlay = SelectionOverlay()
        self.selection_overlay.selection_made.connect(self.on_region_selected)
        self.region_frame = RegionSelectionFrame()
        self.region_frame.coordinate_mapper = self.overlay
        self.region_frame.region_changed.connect(self.on_region_frame_changed)
        self.settings_window = None
        self.google_ocr_enabled = False
        # Keep the UI's desired OCR configuration separate from worker-owned
        # runtime state; applying it is queued to the OCR thread.
        self._desired_ocr_backend_chain = ["windows"]
        self._ocr_backend_chain_request_id = 0
        self.windows_ocr_language = "ja-JP"
        self.windows_ocr_effective_language = None
        self.windows_ocr_language_status = "pending"
        self.is_dark_mode = False
        self.theme_mode = "light"
        self.current_auto_interval = 0 
        self.countdown_seconds = 0
        self.random_scan_center_seconds = 10
        self.random_scan_jitter_percent = 20
        self.auto_threshold_refresh_minutes = DEFAULT_AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES
        self.manga_mode_enabled = True
        self.manga_text_direction = "horizontal"
        self.region_render_mode = REGION_RENDER_BUBBLE
        self.region_relief_offset_x = 0
        self.region_relief_offset_y = 0
        self.region_relief_font_pt = 18
        self.region_frame_opacity = 40
        self.region_pass_through = False
        self.gemma_prompt = ""
        self.local_multimodal_enabled = False
        self.local_multimodal_base_url = "http://127.0.0.1:8080/v1"
        self.local_multimodal_model = "gemma-3-4b-it"
        self.local_multimodal_timeout_seconds = 20
        self.local_multimodal_cpu_only = False
        self.local_model_state = "stopped"
        self.local_model_detail = ""
        self.remote_model_availability = ModelDiscoveryResult(
            status=DISCOVERY_STATUS_NO_KEY,
            error_code="no_key",
        )
        self._remote_model_availability_generation = 0
        self._remote_model_availability_checking = False
        self.luna_connection_result = LunaConnectionResult(status="unchecked")
        self._luna_connection_generation = 0
        self._luna_connection_active_generation = None
        self._luna_connection_checking = False
        self.remote_model_availability_thread = None
        self.remote_model_availability_worker = None
        self.knowledge_build_worker = None
        self.knowledge_build_service = None
        self.knowledge_build_title = ""
        self.knowledge_build_pack_id = None
        self.knowledge_pending_result = None
        self.local_vision_state = "stopped"
        self.local_vision_detail = ""
        self.was_minimized = False
        self.scan_mode = SCAN_MODE_FULLSCREEN
        self.selected_region = None
        self._auto_scan_on_accept_interval = None
        self._selection_cancelled = False
        self.last_scan_results = []
        self.settings_data = {}
        self.active_work_title = ""
        self.active_knowledge_pack = None
        self.knowledge_pack_store = KnowledgePackStore(create_knowledge_pack_paths(SETTINGS_PATHS))
        self.secret_store = SecretStore(API_KEY_SECRET_PATH)
        self.openai_secret_store = SecretStore(
            OPENAI_API_KEY_SECRET_PATH,
            description="CloudHime OpenAI secret",
        )
        self.openai_api_key_store = self.openai_secret_store
        # Controller attributes include provider metadata and runtime
        # credential values. Secret values are kept in memory for runtime
        # wiring and are never handed to settings_store.
        self.google_api_key = ""
        self.online_gemma_enabled = False
        self.openai_api_key = ""
        self.luna_api_key = ""
        self.openai_enabled = False
        self.luna_enabled = False
        self.openai_model = DEFAULT_OPENAI_MODEL
        self.openai_reasoning_effort = "none"
        self.openai_timeout_seconds = 60
        self.luna_reasoning_effort = "none"
        self.luna_timeout_seconds = 60
        self.provider_chain = ()
        self.pending_translation_provider_id = None
        self.pending_api_key = None
        self.pending_openai_api_key = None
        self.ui_language = localization.DEFAULT_UI_LANGUAGE
        self.cooldown_total_ms = 5000
        self.cooldown_end_time = 0.0
        self.scan_in_progress = False
        self.scan_generation = 0
        self._google_rate_limited_generation = None
        self._provider_rate_limited_generation = None
        self._google_rate_limit_cooldown_seconds = None
        self._paused_auto_interval = 0
        self._pending_stream_updates = {}
        self._stream_render_timer = QTimer(self)
        self._stream_render_timer.setSingleShot(True)
        self._stream_render_timer.setInterval(STREAM_RENDER_INTERVAL_MS)
        self._stream_render_timer.timeout.connect(self._flush_stream_updates)
        # Connect the shutdown poll before any worker QThread starts. Teardown
        # must not create Python signal connections while a worker is entering
        # or leaving Python through the GIL.
        self._shutdown_poll_timer = QTimer(self)
        self._shutdown_poll_timer.setInterval(10)
        self._shutdown_poll_timer.timeout.connect(self._poll_app_shutdown_threads)
        self._hotkey_activation_timer = QTimer(self)
        self._hotkey_activation_timer.setSingleShot(True)
        self._hotkey_activation_timer.timeout.connect(self.enable_hotkey)
        self.local_runtime_coordinator = LocalVisionRuntimeCoordinator()
        
        self.setWindowTitle("雲朵翻譯姬")
        self.setMinimumWidth(380)
        self.resize(420, 280)
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        
        self.set_cloud_icon()
        mark("ui shell ready")

        self.setup_ui()
        mark("setup_ui done")
        self.setup_worker()
        self.save_timer = QTimer(self)
        self.save_timer.setSingleShot(True)
        self.save_timer.timeout.connect(self.save_settings)
        self.api_key_save_timer = QTimer(self)
        self.api_key_save_timer.setSingleShot(True)
        self.api_key_save_timer.timeout.connect(self._persist_pending_api_key)
        self.openai_api_key_save_timer = QTimer(self)
        self.openai_api_key_save_timer.setSingleShot(True)
        self.openai_api_key_save_timer.timeout.connect(self._persist_pending_openai_api_key)
        self.gemma_prompt_timer = QTimer(self)
        self.gemma_prompt_timer.setSingleShot(True)
        self.gemma_prompt_timer.timeout.connect(self._apply_pending_gemma_prompt)
        self.screenshot_gemma_prompt_timer = QTimer(self)
        self.screenshot_gemma_prompt_timer.setSingleShot(True)
        self.screenshot_gemma_prompt_timer.timeout.connect(self._apply_pending_screenshot_gemma_prompt)
        self.load_settings()
        
        self.hotkey_filter = GlobalHotKeyFilter(self.on_hotkey_pressed)
        QApplication.instance().installNativeEventFilter(self.hotkey_filter)
        self._hotkey_activation_timer.start(500)

        self.old_pos = None
        mark("__init__ end")

    def set_cloud_icon(self):
        product_icon = QIcon(_resource_path("assets/cloudhime_logo.png"))
        if not product_icon.isNull():
            self.setWindowIcon(product_icon)
            return
        size = 64
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor("#FFFFFF"), 3))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(8, 28, 48, 23)
        painter.drawEllipse(16, 16, 25, 25)
        painter.drawEllipse(31, 20, 25, 27)
        painter.end()
        self.setWindowIcon(QIcon(pixmap))

    def setup_ui(self):
        self.frame = CelestialRemoteFrame()
        self.frame.setObjectName("translationRemote")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self.frame)
        inner_layout = QVBoxLayout(self.frame)
        inner_layout.setContentsMargins(12, 11, 12, 11)
        inner_layout.setSpacing(8)
        
        title_bar = QHBoxLayout()
        self.princess_avatar = PrincessAvatar()
        self.lbl_title = QLabel("CloudHime")
        self.lbl_title.setStyleSheet("font-weight: bold; border: none; background: transparent;")
        
        self.btn_min = QPushButton("－")
        self.btn_min.setFixedSize(24,24)
        self.btn_min.setCursor(Qt.PointingHandCursor)
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_min.setStyleSheet("background:transparent; color:#888; border:none; font-weight:900;")
        
        self.btn_close = QPushButton("×")
        self.btn_close.setFixedSize(28, 28)
        self.btn_close.setCursor(Qt.PointingHandCursor)
        self.btn_close.clicked.connect(self.close_app)
        self.btn_close.setStyleSheet("background:transparent; color:#888; border:none; font-weight:900;")
        
        title_bar.addWidget(self.princess_avatar)
        title_bar.addWidget(self.lbl_title)
        title_bar.addStretch()
        title_bar.addWidget(self.btn_min) 
        title_bar.addWidget(self.btn_close)
        inner_layout.addLayout(title_bar)

        self.lbl_engine_data = QLabel()
        self.lbl_engine_data.setTextFormat(Qt.PlainText)
        self.lbl_engine_data.setWordWrap(True)
        self.lbl_engine_data.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.lbl_engine_data.hide()

        status_row = QHBoxLayout()
        self.lbl_status = MarqueeLabel("歡迎回來，雲朵已就緒 (*´▽`*)")
        self.lbl_status.setTextFormat(Qt.PlainText)
        self.lbl_status.setObjectName("translationStatus")
        self.lbl_status.setProperty("semanticRole", "translation-status")
        self.lbl_status.setAccessibleDescription("顯示目前擷取、翻譯與錯誤狀態")
        self.lbl_status.setAlignment(Qt.AlignVCenter | Qt.AlignLeft)
        self.lbl_status.setMinimumHeight(30)
        self.lbl_status.hide()
        self.charge_bar = StatusChargeBar()
        self.lbl_engine_summary = self.charge_bar.summary_label
        self.charge_bar.setObjectName("translationQuotaCharge")
        self.charge_bar.setProperty("semanticRole", "quota-usage")
        self.charge_bar.setAccessibleName("翻譯額度狀態")
        self.charge_bar.setAccessibleDescription("顯示已驗證的 Provider 使用量；不代表即時剩餘額度")
        self.btn_theme = QPushButton("設定")
        self.btn_theme.setObjectName("settingsButton")
        self.btn_theme.setAccessibleName("開啟設定")
        self.btn_theme.setAccessibleDescription("開啟設定中心")
        self.btn_theme.setMinimumSize(62, 32)
        self.btn_theme.setCursor(Qt.PointingHandCursor)
        self.btn_theme.clicked.connect(self.toggle_settings_window)
        status_row.addWidget(self.lbl_status)
        title_bar.insertWidget(title_bar.count() - 2, self.btn_theme)
        inner_layout.addLayout(status_row)
        engine_row = QHBoxLayout()
        engine_row.setSpacing(4)
        engine_row.addWidget(self.charge_bar, 1)
        self.btn_engine_details = CelestialChevronButton()
        self.btn_engine_details.setCheckable(True)
        self.btn_engine_details.setArrowType(Qt.RightArrow)
        self.btn_engine_details.setFixedSize(30, 30)
        self.btn_engine_details.setCursor(Qt.PointingHandCursor)
        self.btn_engine_details.toggled.connect(self._toggle_engine_details)
        engine_row.addWidget(self.btn_engine_details)
        inner_layout.addLayout(engine_row)
        inner_layout.addWidget(self.lbl_engine_data)

        ai_key_row = QHBoxLayout()
        self.input_api_key = QLineEdit()
        self.input_api_key.setPlaceholderText("Google API KEY")
        self.input_api_key.setEchoMode(QLineEdit.Password)
        self.input_api_key.textChanged.connect(self.on_api_key_changed)
        ai_key_row.addWidget(self.input_api_key)
        inner_layout.addLayout(ai_key_row)
        self.input_api_key.hide()

        ai_mode_row = QHBoxLayout()
        self.cmb_ai_model = QComboBox()
        for label, model_name in SUPPORTED_AI_MODELS:
            self.cmb_ai_model.addItem(label, model_name)
        self.cmb_ai_model.currentIndexChanged.connect(self.on_ai_model_changed)
        self.btn_ai_mode = QPushButton("AI 翻譯")
        self.btn_ai_mode.setCheckable(True)
        self.btn_ai_mode.setCursor(Qt.PointingHandCursor)
        self.btn_ai_mode.clicked.connect(self.toggle_ai_translation)
        ai_mode_row.addWidget(self.cmb_ai_model)
        ai_mode_row.addWidget(self.btn_ai_mode)
        inner_layout.addLayout(ai_mode_row)
        self.cmb_ai_model.hide()
        self.btn_ai_mode.hide()

        scan_mode_row = QHBoxLayout()
        scan_mode_row.setSpacing(6)
        self.scan_mode_group = QButtonGroup(self)
        self.scan_mode_group.setExclusive(True)
        self.btn_mode_full = QPushButton("全螢幕翻譯")
        self.btn_mode_full.setCheckable(True)
        self.btn_mode_full.setChecked(True)
        self.btn_mode_full.setCursor(Qt.PointingHandCursor)
        self.btn_mode_full.clicked.connect(lambda: self.set_scan_mode(SCAN_MODE_FULLSCREEN))
        self.scan_mode_group.addButton(self.btn_mode_full)
        self.btn_mode_region = QPushButton("框選翻譯")
        self.btn_mode_region.setCheckable(True)
        self.btn_mode_region.setCursor(Qt.PointingHandCursor)
        self.btn_mode_region.clicked.connect(self.activate_region_translation)
        self.scan_mode_group.addButton(self.btn_mode_region)
        scan_mode_row.addWidget(self.btn_mode_full, 4)
        scan_mode_row.addWidget(self.btn_mode_region, 6)
        inner_layout.addLayout(scan_mode_row)

        self.lbl_scan_hint = MarqueeLabel()
        self.lbl_scan_hint.setObjectName("scanHint")
        inner_layout.addWidget(self.lbl_scan_hint)

        translate_row = QHBoxLayout()
        translate_row.setSpacing(8)
        self.btn_now = CooldownButton("立即翻譯 (~)")
        self.btn_now.setCursor(Qt.PointingHandCursor)
        self.btn_now.clicked.connect(self.on_immediate_click)
        self.btn_hotkey = QPushButton("~", self)
        self.btn_hotkey.setFixedSize(36, 44)
        self.btn_hotkey.setCursor(Qt.PointingHandCursor)
        self.btn_hotkey.clicked.connect(self.on_immediate_click)
        self.btn_hotkey.setAccessibleName("翻譯快捷鍵")
        translate_row.addWidget(self.btn_now, 1)
        # Keep the legacy control as an internal compatibility handle. The
        # primary action and registered global shortcut share one visible entry.
        self.btn_hotkey.hide()

        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(6)
        self.btn_30 = QPushButton()
        self.btn_30.setCheckable(True)
        self.btn_30.setCursor(Qt.PointingHandCursor)
        self.btn_30.clicked.connect(self.on_auto_scan_toggled)
        self.cmb_scan_interval = QComboBox()
        self.cmb_scan_interval.setMinimumWidth(92)
        self.cmb_scan_interval.setSizeAdjustPolicy(QComboBox.AdjustToContents)
        self.cmb_scan_interval.currentIndexChanged.connect(self.on_main_scan_interval_changed)
        self.btn_now.setMinimumHeight(44)
        inner_layout.addLayout(translate_row)
        btn_layout.addWidget(self.btn_30, 1)
        btn_layout.addWidget(self.cmb_scan_interval)
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setMinimumWidth(62)
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.clicked.connect(self.stop_scan)
        btn_layout.addWidget(self.btn_stop)
        inner_layout.addLayout(btn_layout)
        for button in (self.btn_mode_full, self.btn_mode_region, self.btn_30, self.btn_stop):
            button.setMinimumHeight(32)

        self.stop_shortcut = QShortcut(QKeySequence("Escape"), self)
        self.stop_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self.stop_shortcut.activated.connect(self.stop_scan)
        self.settings_shortcut = QShortcut(QKeySequence("Ctrl+,"), self)
        self.settings_shortcut.setContext(Qt.WidgetWithChildrenShortcut)
        self.settings_shortcut.activated.connect(self.toggle_settings_window)

        self.update_frame_style()
        self.refresh_main_ui_texts()

    def setup_worker(self):
        worker_t0 = time.perf_counter()
        startup_log("Controller.setup_worker start")
        self.ocr_thread = QThread()
        self.worker = OCRWorker(local_runtime_coordinator=self.local_runtime_coordinator)
        self.worker.set_scan_mode(self.scan_mode)
        self.worker.set_manga_mode_enabled(self.manga_mode_enabled)
        self.worker.set_scan_generation(self.scan_generation)
        self.worker.moveToThread(self.ocr_thread)
        self.request_scan.connect(self.worker.run_scan_once)
        self.ocr_backend_chain_request.connect(
            self.worker.apply_ocr_backend_chain,
            Qt.QueuedConnection,
        )
        self.worker.ocr_backend_chain_reload_finished.connect(
            self.on_ocr_backend_chain_reload_finished,
            Qt.QueuedConnection,
        )
        self.windows_ocr_language_request.connect(
            self.worker.set_windows_ocr_language,
            Qt.QueuedConnection,
        )
        self.worker.windows_ocr_language_status.connect(
            self.on_windows_ocr_language_status,
            Qt.QueuedConnection,
        )
        self.worker.scan_finished.connect(self.on_scan_complete_for_generation)
        self.worker.scan_provider_rate_limited.connect(
            self.on_scan_provider_rate_limited_for_generation
        )
        self.worker.scan_screenshot_provider_rate_limited.connect(
            self.on_scan_screenshot_provider_rate_limited_for_generation
        )
        self.worker.streaming_update.connect(self.on_streaming_update)
        self.worker.scan_translation_stream_update.connect(
            self.on_translation_stream_update_for_generation
        )
        self.worker.scan_status_msg.connect(self.update_scan_status_for_generation)
        self.worker.hide_ui.connect(self.hide_ui_for_scan)
        self.worker.show_ui.connect(self.show_ui_after_scan)
        self.worker.threshold_suggested.connect(self.apply_auto_threshold)
        self.worker.gemma_model_changed.connect(self.on_worker_gemma_model_changed)
        self.worker.local_model_status.connect(self.on_local_model_status)
        self.worker.local_vision_status.connect(self.on_local_vision_status)
        self.ocr_thread.start()
        self._setup_remote_model_availability()
        
        self.auto_timer = QTimer(self)
        self.auto_timer.setSingleShot(True)
        self.auto_timer.timeout.connect(self.trigger_scan_sequence)
        
        self.display_timer = QTimer(self)
        self.display_timer.setInterval(1000)
        self.display_timer.timeout.connect(self.update_countdown_label)
        
        self.cooldown_timer = QTimer(self)
        self.cooldown_timer.setSingleShot(True)
        self.cooldown_timer.timeout.connect(self.reset_immediate_btn)
        self.cooldown_progress_timer = QTimer(self)
        self.cooldown_progress_timer.setInterval(80)
        self.cooldown_progress_timer.timeout.connect(self.update_cooldown_progress)
        self.gemma_rate_timer = QTimer(self)
        self.gemma_rate_timer.setInterval(1000)
        self.gemma_rate_timer.timeout.connect(self.update_gemma_rate_indicator)
        self.gemma_rate_timer.start()
        startup_log(
            "Controller.setup_worker done",
            f"+{(time.perf_counter() - worker_t0) * 1000.0:.1f} ms",
        )

    def _setup_remote_model_availability(self):
        thread = QThread(self)
        worker = RemoteModelAvailabilityWorker(
            snapshot_path=model_availability_snapshot_path(SETTINGS_PATHS),
            timeout_seconds=5,
        )
        worker.moveToThread(thread)
        self.remote_model_availability_request.connect(
            worker.refresh,
            Qt.QueuedConnection,
        )
        worker.finished.connect(
            self.on_remote_model_availability_finished,
            Qt.QueuedConnection,
        )
        self.luna_connection_request.connect(worker.check_luna, Qt.QueuedConnection)
        worker.luna_finished.connect(self.on_luna_connection_finished, Qt.QueuedConnection)
        thread.finished.connect(worker.deleteLater)
        self.remote_model_availability_thread = thread
        self.remote_model_availability_worker = worker
        thread.start()

    def _set_model_combo_choices(self, combo, choices, current_model):
        if combo is None:
            return
        combo.blockSignals(True)
        combo.clear()
        for label, model_id in choices:
            combo.addItem(label, model_id)
        selected_index = combo.findData(current_model)
        if selected_index >= 0:
            combo.setCurrentIndex(selected_index)
        combo.blockSignals(False)

    def _apply_remote_model_availability(self, result):
        self.remote_model_availability = result
        current_model = str(getattr(self.worker, "gemma_model", "") or "").strip()
        choices = filter_model_choices_for_availability(
            SUPPORTED_AI_MODELS,
            result,
            current_model=current_model,
        )
        self._set_model_combo_choices(getattr(self, "cmb_ai_model", None), choices, current_model)
        settings_window = getattr(self, "settings_window", None)
        panel = getattr(settings_window, "translation_panel", None)
        if panel is not None:
            panel.set_model_availability_result(result)
        updater = getattr(settings_window, "update_translate_summary", None)
        if callable(updater):
            updater()
        self._refresh_main_engine_summary()

    def refresh_remote_model_availability(self):
        self._remote_model_availability_generation += 1
        generation = self._remote_model_availability_generation
        api_key = str(getattr(self.worker, "google_api_key", "") or "").strip()
        if not api_key:
            self._remote_model_availability_checking = False
            self._apply_remote_model_availability(
                ModelDiscoveryResult(status=DISCOVERY_STATUS_NO_KEY, error_code="no_key")
            )
            return False
        thread = self.remote_model_availability_thread
        if thread is None or not thread.isRunning():
            self._remote_model_availability_checking = False
            self._apply_remote_model_availability(
                ModelDiscoveryResult(
                    status=DISCOVERY_STATUS_UNVERIFIED,
                    error_code="availability_thread_unavailable",
                )
            )
            return False
        self._remote_model_availability_checking = True
        self._refresh_main_engine_summary()
        settings_window = getattr(self, "settings_window", None)
        panel = getattr(settings_window, "translation_panel", None)
        if panel is not None:
            panel.set_model_availability_checking(True)
        self.remote_model_availability_request.emit(api_key, generation)
        return True

    def on_remote_model_availability_finished(self, generation, result):
        if int(generation) != self._remote_model_availability_generation:
            return
        self._remote_model_availability_checking = False
        if not isinstance(result, ModelDiscoveryResult):
            result = ModelDiscoveryResult(
                status=DISCOVERY_STATUS_UNVERIFIED,
                error_code="invalid_worker_result",
            )
        self._apply_remote_model_availability(result)

    def _update_luna_connection_panel(self):
        self._refresh_main_engine_summary()
        panel = getattr(getattr(self, "settings_window", None), "translation_panel", None)
        if panel is not None:
            panel.set_luna_connection_state(self.luna_connection_result.status, self._luna_connection_checking)

    def request_luna_connection_check(self):
        if self._luna_connection_checking:
            return False
        self._luna_connection_generation += 1
        generation = self._luna_connection_generation
        key = str(getattr(self, "openai_api_key", "") or "").strip()
        thread = self.remote_model_availability_thread
        if not key or not _qt_object_is_valid(thread) or not thread.isRunning():
            self.luna_connection_result = LunaConnectionResult(status="no_key" if not key else "network_error")
            self._update_luna_connection_panel()
            return False
        self._luna_connection_active_generation = generation
        self._luna_connection_checking = True
        self.luna_connection_result = LunaConnectionResult(status="checking")
        self._update_luna_connection_panel()
        self.luna_connection_request.emit(key, generation)
        return True

    def on_luna_connection_finished(self, generation, result):
        if int(generation) != self._luna_connection_active_generation:
            return
        self._luna_connection_active_generation = None
        self._luna_connection_checking = False
        if int(generation) == self._luna_connection_generation:
            self.luna_connection_result = result if isinstance(result, LunaConnectionResult) else LunaConnectionResult(status="invalid_response")
        self._update_luna_connection_panel()

    def _shutdown_remote_model_availability(self):
        self._remote_model_availability_generation += 1
        thread = self.remote_model_availability_thread
        if not _qt_object_is_valid(thread):
            self._remote_model_shutdown_finished = True
            return
        if thread.wait(0):
            self._remote_model_shutdown_finished = True
            return
        self._remote_model_shutdown_finished = False
        # An in-flight request may still be returning. Retain the thread until
        # the GUI-side poll confirms its native shutdown join.
        thread.setParent(None)
        self._remote_model_shutdown_thread = thread
        _ACTIVE_REMOTE_SHUTDOWN_THREADS.add(thread)
        thread.quit()

    def _on_remote_model_availability_shutdown_finished(self):
        thread = getattr(self, "_remote_model_shutdown_thread", None)
        if _qt_object_is_valid(thread) and not thread.wait(0):
            return
        if thread is not None:
            _ACTIVE_REMOTE_SHUTDOWN_THREADS.discard(thread)
        self._remote_model_shutdown_thread = None
        self._remote_model_shutdown_finished = True
        self.remote_model_availability_thread = None
        self.remote_model_availability_worker = None
        self._maybe_finish_app_shutdown()

    @Slot()
    def enable_hotkey(self):
        if getattr(self, "_shutdown_pending", False):
            return
        self.hotkey_filter.register_hotkey(self.winId())
        self.refresh_hotkey_button_text()
        # 讓主視窗在截圖時隱形 (WDA_EXCLUDEFROMCAPTURE = 0x11)
        # 如此一來掃描時就不需要再 hide/show 視窗，消除閃爍
        try:
            ctypes.windll.user32.SetWindowDisplayAffinity(int(self.winId()), 0x00000011)
        except Exception:
            pass

    def get_hotkey_button_text(self):
        if self._required_provider_setup():
            return self._tr("controller.button.setup")
        return self._tr("controller.button.now", fallback="Translate Now")

    def refresh_hotkey_button_text(self):
        if hasattr(self, "btn_now"):
            self.btn_now.setText(self.get_hotkey_button_text())
        if hasattr(self, "btn_hotkey"):
            label = getattr(getattr(self, "hotkey_filter", None), "registered_label", None) or "~"
            self.btn_hotkey.setText(label)
            self.btn_hotkey.setToolTip(
                self._tr("controller.tooltip.hotkey", fallback="Shortcut: {shortcut}", shortcut=label)
            )
            self.btn_now.setToolTip(self.btn_hotkey.toolTip())

    def schedule_save_settings(self):
        if hasattr(self, "save_timer"):
            self.save_timer.start(250)

    def _update_key_save_warning(self, provider, failed):
        failures = set(getattr(self, "_key_save_failures", set()))
        if failed:
            failures.add(provider)
        else:
            failures.discard(provider)
        self._key_save_failures = failures
        names = ", ".join(name for name in ("Google", "Luna") if name in failures)
        language = str(getattr(self, "ui_language", "zh-TW") or "zh-TW")
        if language == "ja":
            message = f"{names} API キーを保存できませんでした。設定を開いたまま、キーを編集して再試行してください。" if names else ""
        elif language.startswith("en"):
            message = f"Could not save the {names} API key. Keep settings open and edit the key to retry." if names else ""
        else:
            message = f"{names} API Key 儲存失敗。請保持設定頁開啟，編輯金鑰後重試。" if names else ""
        previous = getattr(self, "_key_save_warning", "")
        self._key_save_warning = message
        settings_window = getattr(self, "settings_window", None)
        panel = getattr(settings_window, "translation_panel", None)
        setter = getattr(panel, "set_key_save_warning", None)
        if callable(setter):
            setter(message)
        status = getattr(self, "lbl_status", None)
        if status is not None and (message or status.text() == previous):
            status.setText(message)

    def _persist_pending_api_key(self):
        pending = getattr(self, "pending_api_key", None)
        if pending is None:
            return True
        try:
            if pending:
                self.secret_store.set(pending)
                self.secret_store.mark_legacy_sources_disabled()
            else:
                self.secret_store.mark_legacy_sources_disabled()
                self.secret_store.delete()
        except SecretStoreError as exc:
            logger.error("Failed to persist encrypted API key: %s", type(exc).__name__)
            self._update_key_save_warning("Google", True)
            return False
        self.pending_api_key = None
        self._update_key_save_warning("Google", False)
        return True

    def _persist_secret_value(self, store_attr, pending_attr):
        pending = getattr(self, pending_attr, None)
        if pending is None:
            return True
        store = getattr(self, store_attr, None)
        if store is None:
            self._update_key_save_warning("Luna", True)
            return False
        try:
            if pending:
                store.set(pending)
            else:
                store.delete()
        except SecretStoreError as exc:
            logger.error(
                "Failed to persist encrypted provider secret (%s): %s",
                pending_attr,
                type(exc).__name__,
            )
            self._update_key_save_warning("Luna", True)
            return False
        setattr(self, pending_attr, None)
        self._update_key_save_warning("Luna", False)
        return True

    def _persist_pending_openai_api_key(self):
        return self._persist_secret_value(
            "openai_secret_store", "pending_openai_api_key"
        )

    def _apply_google_credentials_to_worker(self):
        worker = getattr(self, "worker", None)
        if worker is None:
            return
        api_key = str(getattr(self, "google_api_key", "") or "").strip()
        try:
            setter = getattr(worker, "set_google_api_key", None)
            if callable(setter):
                setter(api_key)
        except Exception as exc:
            logger.warning("Google provider runtime update failed: %s", type(exc).__name__)

    def on_online_gemma_enabled_changed(self, enabled):
        self.online_gemma_enabled = bool(enabled)
        self._refresh_translation_provider_health()
        self.schedule_save_settings()

    # Compatibility spelling used by early panel builds.
    on_gemma_online_enabled_changed = on_online_gemma_enabled_changed

    def on_luna_api_key_changed(self, text):
        if str(text or "").strip() != getattr(self, "openai_api_key", ""):
            self._luna_connection_generation += 1
            self.luna_connection_result = LunaConnectionResult(status="unchecked")
        self.openai_api_key = str(text or "").strip()
        self.luna_api_key = self.openai_api_key
        self.pending_openai_api_key = self.openai_api_key
        self._update_luna_connection_panel()
        timer = getattr(self, "openai_api_key_save_timer", None)
        if timer is not None:
            timer.start(500)
        self._apply_openai_config()
        self._refresh_translation_provider_health()
        self.schedule_save_settings()

    on_openai_api_key_changed = on_luna_api_key_changed

    def on_luna_enabled_changed(self, enabled):
        self.openai_enabled = bool(enabled)
        self.luna_enabled = self.openai_enabled
        self._apply_openai_config()
        self._refresh_translation_provider_health()
        self.schedule_save_settings()

    on_openai_enabled_changed = on_luna_enabled_changed

    def on_luna_reasoning_changed(self, value):
        self.openai_reasoning_effort = "none"
        self.luna_reasoning_effort = "none"
        self._apply_openai_config()
        self.schedule_save_settings()

    on_openai_reasoning_changed = on_luna_reasoning_changed

    def on_luna_timeout_changed(self, value):
        try:
            self.openai_timeout_seconds = max(1, min(300, int(value)))
        except (TypeError, ValueError):
            self.openai_timeout_seconds = 60
        self.luna_timeout_seconds = self.openai_timeout_seconds
        self._apply_openai_config()
        self.schedule_save_settings()

    on_openai_timeout_changed = on_luna_timeout_changed

    def _apply_openai_config(self):
        worker = getattr(self, "worker", None)
        if worker is None:
            return
        setter = getattr(worker, "set_openai_config", None)
        try:
            if callable(setter):
                setter(
                    enabled=bool(getattr(self, "openai_enabled", False)),
                    api_key=str(getattr(self, "openai_api_key", "") or ""),
                    model=DEFAULT_OPENAI_MODEL,
                    reasoning_effort="none",
                    timeout_seconds=int(getattr(self, "openai_timeout_seconds", 60)),
                )
                return
            for method_name, value in (
                ("set_openai_api_key", getattr(self, "openai_api_key", "")),
                ("set_openai_enabled", getattr(self, "openai_enabled", False)),
                ("set_openai_reasoning_effort", "none"),
                ("set_openai_timeout_seconds", getattr(self, "openai_timeout_seconds", 60)),
            ):
                method = getattr(worker, method_name, None)
                if callable(method):
                    method(value)
        except Exception as exc:
            logger.warning("OpenAI provider runtime update failed: %s", type(exc).__name__)

    def _tr(self, key, fallback=None, **params):
        text = localization.tr(key, self.ui_language, fallback=fallback, **params)
        # Keep the compact HUD legible with one consistent vector icon system;
        # localized legacy strings may still carry emoji prefixes.
        return str(text).translate(
            {ord(char): None for char in "☁️🎨🌐📖⚡🎲⏹🖥🧩🖼💬💡⚠️♻️"}
        )

    def _set_status_text(self, key, fallback=None, **params):
        if hasattr(self, "lbl_status"):
            text = self._tr(key, fallback=fallback, **params)
            self._set_status_message(text)
            self._localized_status = (key, fallback, params, text)
            if key == "controller.status.ready" or key in {
                "controller.mode.fullscreen", "controller.mode.bubble",
                "controller.mode.relief", "controller.mode.screenshot",
            }:
                self.lbl_status.hide()

    def _set_status_message(self, text):
        self._localized_status = None
        self.lbl_status.setText(text)
        self.lbl_status.setVisible(bool(text))
        for name in ("setToolTip", "setStatusTip"):
            setter = getattr(self.lbl_status, name, None)
            if callable(setter):
                setter(text)

    def _toggle_engine_details(self, expanded):
        self.lbl_engine_data.setVisible(expanded)
        self.btn_engine_details.setArrowType(Qt.DownArrow if expanded else Qt.RightArrow)

    def _refresh_translation_provider_health(self):
        self._refresh_main_engine_summary()
        settings_window = getattr(self, "settings_window", None)
        updater = getattr(settings_window, "update_translate_summary", None)
        if not callable(updater):
            return
        try:
            updater()
        except (AttributeError, RuntimeError):
            pass

    def get_ui_language(self):
        return localization.normalize_ui_language(
            getattr(self, "ui_language", localization.DEFAULT_UI_LANGUAGE)
        )

    def set_ui_language(self, language, *, persist=True, refresh=True):
        normalized = localization.normalize_ui_language(language)
        import ui_fonts
        ui_fonts.apply_ui_font(normalized)
        changed = normalized != getattr(self, "ui_language", localization.DEFAULT_UI_LANGUAGE)
        self.ui_language = normalized
        if hasattr(self, "selection_overlay"):
            self.selection_overlay.set_ui_language(normalized)
        if hasattr(self, "worker") and hasattr(self.worker, "set_translation_target_lang"):
            self.worker.set_translation_target_lang(localization.get_translation_target_lang(normalized))
        if refresh and hasattr(self, "lbl_title"):
            self.refresh_main_ui_texts()
        if self.settings_window is not None:
            self.settings_window.refresh_localized_texts()
            if refresh:
                self.settings_window.sync_from_controller()
        if persist and changed:
            self.schedule_save_settings()

    def refresh_main_ui_texts(self):
        status = getattr(self, "_localized_status", None)
        if status and self.lbl_status.text() == status[3]:
            self._set_status_text(status[0], fallback=status[1], **status[2])
        if hasattr(self, "setWindowTitle"):
            self.setWindowTitle(self._tr("controller.window_title", fallback="CloudHime"))
        if hasattr(self, "lbl_title"):
            self.lbl_title.setText(self._tr("controller.title", fallback="CloudHime"))
        if hasattr(self, "input_api_key"):
            self.input_api_key.setPlaceholderText(
                self._tr("controller.placeholder.google_api_key", fallback="Google API KEY")
            )
        if hasattr(self, "btn_ai_mode"):
            self.btn_ai_mode.setText(self._tr("controller.button.ai_translation", fallback="AI 翻譯"))
        if hasattr(self, "btn_mode_full"):
            self.btn_mode_full.setText(self._tr("controller.button.fullscreen", fallback="全螢幕翻譯"))
        if hasattr(self, "btn_mode_region"):
            # Qt treats a single ampersand as a mnemonic, not visible copy.
            self.btn_mode_region.setText(self._tr("controller.button.region", fallback="區域翻譯").replace("&", "&&"))
        if hasattr(self, "btn_stop"):
            self.btn_stop.setText(self._tr("controller.button.stop", fallback="停止"))
        if hasattr(self, "btn_theme"):
            self.btn_theme.setText(self._tr("controller.tooltip.settings", fallback="Settings"))
            self.btn_theme.setAccessibleName(self.btn_theme.text())
            self.btn_theme.setToolTip(self._tr("controller.tooltip.settings", fallback="設定"))
        for name, key in (("btn_min", "controller.tooltip.minimize"), ("btn_close", "controller.tooltip.close"),
                          ("btn_stop", "controller.tooltip.stop"), ("cmb_scan_interval", "controller.tooltip.interval")):
            control = getattr(self, name, None)
            if control is not None:
                text = self._tr(key)
                control.setToolTip(text)
                control.setAccessibleName(text)
        self._refresh_scan_hint()
        self._refresh_main_engine_summary()
        if hasattr(self, "btn_close"):
            self.btn_close.setToolTip(self._tr("controller.tooltip.close", fallback="關閉"))
        if hasattr(self, "btn_30"):
            self._refresh_auto_scan_button()
            self._sync_main_scan_interval()
        if hasattr(self, "btn_now") and self.btn_now.isEnabled():
            self.refresh_hotkey_button_text()
        setup_provider = self._required_provider_setup()
        if setup_provider:
            name = "Luna" if setup_provider == "luna" else "Online Gemma"
            if self.ui_language == "en":
                status_text = f"{name}: API Key required"
            elif self.ui_language == "ja":
                status_text = f"{name}：API キーを入力してください"
            else:
                status_text = f"{name}：需要設定 API Key"
            self._set_status_message(status_text)
            if hasattr(self, "charge_bar"):
                self.charge_bar.set_progress(0, name)

    def _selected_translation_provider(self):
        """Describe the selected primary engine; requests may use configured fallbacks."""
        worker = getattr(self, "worker", None)
        if worker is None or not getattr(worker, "use_gemma_translation", False):
            return "google"
        if tuple(getattr(self, "provider_chain", ()) or ())[:1] == ("openai",):
            return "luna"
        if getattr(worker, "gemma_model", "") in LOCAL_MODEL_IDS:
            return "local_gemma"
        return "online_gemma"

    def _selected_local_runtime_state(self):
        state_attr = "local_vision_state" if getattr(self, "local_multimodal_enabled", False) else "local_model_state"
        return getattr(self, state_attr, "")

    def _refresh_main_engine_summary(self):
        if not hasattr(self, "lbl_engine_summary"):
            return
        provider = self._selected_translation_provider()
        name = self._tr(f"controller.engine.{provider}")
        if provider == "google":
            state = "internet"
        elif provider == "local_gemma":
            model_state = self._selected_local_runtime_state()
            state = {"ready": "ready", "starting": "preparing", "loading": "preparing",
                     "progress": "preparing", "failed": "failed"}.get(model_state, "unverified")
        else:
            key = self.openai_api_key if provider == "luna" else self.worker.google_api_key
            state = "configured" if key.strip() else "setup"
            if provider == "luna" and key.strip():
                result = getattr(self, "luna_connection_result", None)
                status = getattr(result, "status", "unchecked")
                if getattr(self, "_luna_connection_checking", False):
                    state = "connection_checking"
                elif status == "verified":
                    state = "connection_verified"
                elif status not in {"unchecked", "checking"}:
                    state = "connection_failed"
            elif provider == "online_gemma" and key.strip():
                result = getattr(self, "remote_model_availability", None)
                if getattr(self, "_remote_model_availability_checking", False):
                    state = "connection_checking"
                elif getattr(result, "verified", False):
                    state = ("connection_verified" if self.worker.gemma_model in result.available_model_ids
                             else "connection_failed")
                elif getattr(result, "status", "") in {"invalid_key", "rate_limited"}:
                    state = "connection_failed"
        pending = getattr(self, "pending_translation_provider_id", None)
        state_text = self._tr(f"controller.engine.state.{state}")
        if pending in {"luna", "online_gemma"}:
            state_text = self._tr("controller.engine.pending", name=self._tr(f"controller.engine.{pending}"))
        self.charge_bar.set_engine_summary(self._tr("controller.engine.summary", name=name, state=state_text))
        self.lbl_engine_data.setText(self._tr(f"controller.engine.data.{provider}"))
        details = self._tr("controller.engine.details")
        self.btn_engine_details.setAccessibleName(details)
        self.btn_engine_details.setToolTip(details)
        self.btn_engine_details.setAccessibleDescription(self.lbl_engine_data.text())
        if self.btn_now.isEnabled() and not self.scan_in_progress:
            self.refresh_hotkey_button_text()

    def show_translation_engine_settings(self):
        if self._open_required_provider_setup():
            return
        if self.settings_window is None or not self.settings_window.isVisible():
            self.toggle_settings_window()
        self.settings_window.settings_tabs.setCurrentIndex(0)
        self.settings_window.raise_()
        self.settings_window.activateWindow()

    def _required_provider_setup(self):
        pending = getattr(self, "pending_translation_provider_id", None)
        if pending in {"online_gemma", "luna"}:
            return pending
        worker = getattr(self, "worker", None)
        if worker is None or not getattr(worker, "use_gemma_translation", False):
            return None
        chain = tuple(getattr(self, "provider_chain", ()) or ())
        if (chain[:1] == ("openai",) and (
                not getattr(self, "openai_api_key", "").strip()
                or not getattr(self, "openai_enabled", False))):
            return "luna"
        if (chain[:1] == ("gemma",) and getattr(worker, "gemma_model", "") not in LOCAL_MODEL_IDS
                and not getattr(worker, "google_api_key", "").strip()):
            return "online_gemma"
        return None

    def _open_required_provider_setup(self):
        provider = self._required_provider_setup()
        if not provider:
            return False
        if self.settings_window is None or not self.settings_window.isVisible():
            self.toggle_settings_window()
        self.settings_window.settings_tabs.setCurrentIndex(0)
        self.settings_window.translation_panel.on_provider_selected(provider)
        self.settings_window.raise_()
        return True

    def find_knowledge_pack(self, title):
        try:
            return self.knowledge_pack_store.find_pack_for_title(title)
        except Exception as exc:
            logger.warning(f"[Knowledge] local pack lookup failed: {type(exc).__name__}")
            return None

    def _load_knowledge_pack_for_title(self, title, *, invalidate_scan=True):
        normalized = " ".join(str(title or "").split())
        pack = self.find_knowledge_pack(normalized) if normalized else None
        previous = getattr(self, "active_knowledge_pack", None)
        previous_identity = (
            previous.get("pack_id"),
            previous.get("revision"),
        ) if isinstance(previous, dict) else None
        next_identity = (
            pack.get("pack_id"),
            pack.get("revision"),
        ) if isinstance(pack, dict) else None
        if (
            invalidate_scan
            and previous_identity != next_identity
            and hasattr(self, "scan_generation")
        ):
            advance = getattr(self, "_advance_scan_generation", None)
            if callable(advance):
                advance(cancel_active=True, rearm_auto=True)

        self.active_knowledge_pack = pack
        setter = getattr(self.worker, "set_knowledge_pack", None)
        if callable(setter):
            try:
                setter(pack)
            except Exception as exc:
                logger.warning(
                    f"[Knowledge] runtime pack load failed: {type(exc).__name__}"
                )
                self.active_knowledge_pack = None
                pack = None
                try:
                    setter(None)
                except Exception as clear_exc:
                    logger.warning(
                        "[Knowledge] runtime pack clear failed: "
                        f"{type(clear_exc).__name__}"
                    )

        try:
            if isinstance(pack, dict):
                self.knowledge_pack_store.activate(
                    pack.get("pack_id"),
                    pack.get("revision"),
                )
            else:
                self.knowledge_pack_store.clear_active()
        except Exception as exc:
            logger.warning(
                f"[Knowledge] active catalog sync failed: {type(exc).__name__}"
            )
        return pack
    def commit_active_work_title(self, title):
        normalized = normalize_settings_payload(
            {"active_work_title": title},
            int(self.region_frame_opacity),
            self.get_ui_language(),
        ).get("active_work_title", "")
        self.active_work_title = normalized
        self._load_knowledge_pack_for_title(normalized)
        return self.active_knowledge_pack

    def start_knowledge_research(
        self,
        title,
        *,
        source_urls=(),
        model_name=DEFAULT_GEMMA4_MODEL,
    ):
        """Start an explicit DDGS -> Jina -> Gemma4 candidate build."""
        if (
            getattr(self, "_shutdown_pending", False)
            or getattr(self, "_close_app_started", False)
            or getattr(self, "_close_app_finished", False)
        ):
            return False
        normalized_title = " ".join(str(title or "").split())[:240]
        if not normalized_title:
            return False
        current_worker = getattr(self, "knowledge_build_worker", None)
        if current_worker is not None and current_worker.is_running():
            return False
        api_key = str(getattr(self.worker, "google_api_key", "") or "").strip()
        openai_api_key = str(getattr(self, "openai_api_key", "") or "").strip()
        if model_name.startswith("gemma-4-") and not api_key:
            return False
        if model_name.startswith("gpt-") and not openai_api_key:
            return False
        existing_pack = self.find_knowledge_pack(normalized_title)
        existing_pack_id = (
            str(existing_pack.get("pack_id", "") or "").strip()
            if isinstance(existing_pack, dict)
            else ""
        )
        try:
            service = KnowledgeResearchService(
                google_api_key=api_key,
                openai_api_key=openai_api_key,
                model_name=model_name,
                max_sources=8,
            )
            builder = KnowledgeBuildWorker(
                research_builder=lambda cancel_event: service.build_research_draft(
                    normalized_title,
                    cancel_event,
                    source_urls=source_urls,
                ),
                extractor=lambda draft, cancel_event: service.extract_candidate(
                    draft,
                    cancel_event,
                ),
                store=self.knowledge_pack_store,
                on_progress=self.knowledge_build_progress.emit,
                on_finished=self._on_knowledge_build_finished,
                on_error=self._on_knowledge_build_error,
                on_cancelled=self.knowledge_build_cancelled.emit,
            )
        except Exception as exc:
            logger.warning(f"[Knowledge] research setup failed: {type(exc).__name__}")
            return False
        self.knowledge_build_service = service
        self.knowledge_build_worker = builder
        self.knowledge_build_title = normalized_title
        self.knowledge_build_pack_id = existing_pack_id or None
        self.knowledge_pending_result = None
        builder.start()
        return True

    def cancel_knowledge_research(self):
        worker = getattr(self, "knowledge_build_worker", None)
        return bool(worker is not None and worker.cancel())

    def _on_knowledge_build_finished(self, result):
        if getattr(self, "knowledge_build_worker", None) is None:
            return
        self.knowledge_pending_result = result
        draft = getattr(result, "research_draft", None)
        draft = draft if isinstance(draft, dict) else {}
        title = str(draft.get("title", "") or self.knowledge_build_title or "")
        self.knowledge_build_candidate_ready.emit(title, result)

    def confirm_knowledge_candidate(self):
        worker = getattr(self, "knowledge_build_worker", None)
        result = getattr(self, "knowledge_pending_result", None)
        if worker is None or result is None:
            return False
        try:
            saved = worker.promote(
                result,
                owner_confirmed=True,
                pack_id=getattr(self, "knowledge_build_pack_id", None),
            )
            pack = self.knowledge_pack_store.get_pack(
                saved.get("pack_id"), saved.get("revision")
            ) or saved
            draft = getattr(result, "research_draft", None)
            draft = draft if isinstance(draft, dict) else {}
            title = str(draft.get("title", "") or self.knowledge_build_title or "")
            self.knowledge_pending_result = None
            self.knowledge_build_finished.emit(title, pack)
            return True
        except Exception as exc:
            self._on_knowledge_build_error(getattr(result, "job_id", ""), exc)
            return False

    def discard_knowledge_candidate(self):
        had_candidate = getattr(self, "knowledge_pending_result", None) is not None
        self.knowledge_pending_result = None
        return had_candidate

    def _on_knowledge_build_error(self, job_id, error):
        self.knowledge_build_error.emit(str(job_id), error)

    def get_settings_payload(self):
        payload = {
            "gemma_model": self.worker.gemma_model,
            "gemma_prompt": self.gemma_prompt,
            "local_gemma_temperature": float(
                getattr(self, "local_gemma_temperature", 0.2)
            ),
            "local_gemma_repeat_penalty": float(
                getattr(self, "local_gemma_repeat_penalty", 1.15)
            ),
            "screenshot_gemma_prompt": self.screenshot_gemma_prompt,
            "use_gemma_translation": self.worker.use_gemma_translation,
            "auto_threshold_enabled": self.worker.auto_threshold_enabled,
            "manga_mode_enabled": bool(getattr(self, "manga_mode_enabled", True)),
            "manga_text_direction": getattr(self, "manga_text_direction", "horizontal"),
            "auto_threshold_refresh_minutes": int(self.auto_threshold_refresh_minutes),
            "google_ocr_enabled": self.google_ocr_enabled,
            "windows_ocr_language": getattr(self, "windows_ocr_language", "ja-JP"),
            "gemma_auto_switch_enabled": self.worker.gemma_auto_switch_enabled,
            "local_multimodal_enabled": bool(getattr(self.worker, "local_multimodal_enabled", getattr(self, "local_multimodal_enabled", False))),
            "local_multimodal_base_url": str(getattr(self.worker, "local_multimodal_base_url", getattr(self, "local_multimodal_base_url", "http://127.0.0.1:8080/v1")) or "http://127.0.0.1:8080/v1"),
            "local_multimodal_model": str(getattr(self.worker, "local_multimodal_model", getattr(self, "local_multimodal_model", "gemma-3-4b-it")) or "gemma-3-4b-it"),
            "local_multimodal_timeout_seconds": int(getattr(self.worker, "local_multimodal_timeout_seconds", getattr(self, "local_multimodal_timeout_seconds", 20))),
            "local_multimodal_cpu_only": bool(getattr(self.worker, "local_multimodal_cpu_only", getattr(self, "local_multimodal_cpu_only", False))),
            "ocr_backend_chain": self.get_ocr_backend_chain() or None,
            "random_scan_center_seconds": int(self.random_scan_center_seconds),
            "random_scan_jitter_percent": int(self.random_scan_jitter_percent),
            "region_pass_through": getattr(self, "region_pass_through", False),
            "region_render_mode": self.region_render_mode,
            "region_relief_offset_x": int(self.region_relief_offset_x),
            "region_relief_offset_y": int(self.region_relief_offset_y),
            "region_relief_font_pt": int(self.region_relief_font_pt),
            "scan_mode": self.scan_mode,
            "selected_region": list(self.selected_region) if self.selected_region else None,
            "is_dark_mode": self.is_dark_mode,
            "theme_mode": self.theme_mode,
            "binary_threshold": int(self.worker.binary_threshold),
            "ui_language": self.get_ui_language(),
            "active_work_title": getattr(self, "active_work_title", ""),
            "online_gemma_enabled": bool(getattr(self, "online_gemma_enabled", False)),
            "openai_enabled": bool(getattr(self, "openai_enabled", False)),
            "openai_model": DEFAULT_OPENAI_MODEL,
            "openai_reasoning_effort": "none",
            "openai_timeout_seconds": int(getattr(self, "openai_timeout_seconds", 60)),
            "provider_chain": list(getattr(self, "provider_chain", ()) or ()),
        }
        normalized = normalize_settings_payload(payload, int(self.region_frame_opacity), self.get_ui_language())
        # settings_store normalizes old payloads with a compatibility default;
        # runtime state is authoritative here so a missing chain stays opt-in.
        normalized["provider_chain"] = list(getattr(self, "provider_chain", ()) or ())
        return normalized

    def save_settings(self):
        try:
            payload = self.get_settings_payload()
            save_settings_data(SETTINGS_PATHS, payload)
        except Exception as exc:
            logger.error(f"[Settings] save failed: {exc}")
            try:
                log_path = UI_ERROR_LOG_PATH
                with open(log_path, "a", encoding="utf-8") as fp:
                    fp.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] save_settings failed: {exc}\n")
                    fp.write(traceback.format_exc())
                    fp.write("\n")
            except Exception:
                pass
            return False
        return True

    def load_settings(self):
        load_t0 = time.perf_counter()
        startup_log("Controller.load_settings start")
        raw_settings, loaded_from_path = load_settings_data(SETTINGS_PATHS)
        raw_settings = raw_settings if isinstance(raw_settings, dict) else {}
        settings = dict(raw_settings)
        settings = normalize_settings_payload(
            settings,
            resolve_region_opacity(settings, self.region_frame_opacity),
            resolve_ui_language(settings, self.ui_language),
        )
        self.settings_data = settings
        self.manga_text_direction = settings.get("manga_text_direction", "horizontal")
        self.overlay.set_text_direction(self.manga_text_direction)
        self.set_windows_ocr_language(
            settings.get("windows_ocr_language", "ja-JP"),
            persist=False,
            rescan=False,
        )
        # A missing chain is intentionally different from an explicit chain:
        # OpenAI is never inserted into the runtime fallback implicitly.
        raw_provider_chain = raw_settings.get(
            "provider_chain", raw_settings.get("translation_provider_chain")
        )
        if isinstance(raw_provider_chain, (list, tuple)):
            self.provider_chain = [
                str(provider).strip().casefold()
                for provider in raw_provider_chain
                if str(provider).strip()
            ]
        else:
            self.provider_chain = []
        self.active_work_title = str(settings.get("active_work_title", "") or "").strip()
        self._load_knowledge_pack_for_title(
            self.active_work_title,
            invalidate_scan=False,
        )
        self.worker.begin_translation_registry_batch()
        self.set_ui_language(resolve_ui_language(settings, self.ui_language), persist=False, refresh=True)

        def safe_int(value, fallback, lower=None, upper=None):
            try:
                numeric = int(value)
            except Exception:
                numeric = int(fallback)
            if lower is not None:
                numeric = max(lower, numeric)
            if upper is not None:
                numeric = min(upper, numeric)
            return numeric

        def safe_choice(value, fallback, *allowed):
            candidate = str(value or "").strip()
            return candidate if candidate in allowed else fallback

        try:
            threshold = safe_int(settings.get("binary_threshold", self.worker.binary_threshold), self.worker.binary_threshold, AUTO_THRESHOLD_MIN, AUTO_THRESHOLD_MAX)
            self.update_threshold(threshold)


            self.worker.set_auto_threshold_enabled(bool(settings.get("auto_threshold_enabled", self.worker.auto_threshold_enabled)))
            self.manga_mode_enabled = settings.get("manga_mode_enabled", True)
            self.worker.set_manga_mode_enabled(self.manga_mode_enabled)
            auto_threshold_minutes = safe_int(
                settings.get("auto_threshold_refresh_minutes", self.auto_threshold_refresh_minutes),
                self.auto_threshold_refresh_minutes,
                AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN,
                AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX,
            )
            self.set_auto_threshold_refresh_minutes(auto_threshold_minutes, persist=False)
            backend_chain = extract_backend_chain(settings)
            if backend_chain is None:
                backend_chain = ["windows"]
            backend_chain = self.worker.normalize_ocr_backend_chain(backend_chain)
            if "windows" not in backend_chain:
                backend_chain.insert(0, "windows")
            self._queue_ocr_backend_chain(backend_chain)
            startup_log(
                "Controller.load_settings backends",
                f"chain={','.join(backend_chain) if backend_chain else 'none'}",
            )

            center_seconds = safe_int(settings.get("random_scan_center_seconds", self.random_scan_center_seconds), self.random_scan_center_seconds, 1, 300)
            self.random_scan_center_seconds = center_seconds

            jitter_percent = safe_int(settings.get("random_scan_jitter_percent", self.random_scan_jitter_percent), self.random_scan_jitter_percent, 0, 100)
            self.random_scan_jitter_percent = jitter_percent

            self.region_render_mode = safe_choice(
                settings.get("region_render_mode", REGION_RENDER_BUBBLE),
                REGION_RENDER_BUBBLE,
                REGION_RENDER_BUBBLE,
                REGION_RENDER_RELIEF,
                REGION_RENDER_SCREENSHOT,
            )
            self.worker.set_region_render_mode(self.region_render_mode)

            self.region_relief_offset_x, self.region_relief_offset_y = resolve_relief_offsets(settings)
            self.region_relief_font_pt = safe_int(settings.get("region_relief_font_pt", self.region_relief_font_pt), self.region_relief_font_pt, MIN_BUBBLE_FONT_PT, 48)
            self.region_frame_opacity = resolve_region_opacity(settings, self.region_frame_opacity)

            # The single Google credential is protected by DPAPI.  Legacy
            # primary/secondary fields are migration-only and never persisted.
            self.online_gemma_enabled = bool(settings.get("online_gemma_enabled", False))
            self.openai_enabled = bool(settings.get("openai_enabled", False))
            self.luna_enabled = self.openai_enabled
            self.openai_model = DEFAULT_OPENAI_MODEL
            self.openai_reasoning_effort = "none"
            self.luna_reasoning_effort = self.openai_reasoning_effort
            self.openai_timeout_seconds = safe_int(settings.get("openai_timeout_seconds", 60), 60, 1, 300)
            self.luna_timeout_seconds = self.openai_timeout_seconds

            secret_api_key = ""
            legacy_secondary_secret = ""
            openai_api_key = ""
            legacy_sources_disabled = False
            try:
                secret_api_key = self.secret_store.get()
            except SecretStoreError as exc:
                logger.warning("Failed to read encrypted API key store: %s", exc)
            if not secret_api_key:
                try:
                    legacy_secondary_secret = SecretStore(
                        LEGACY_GOOGLE_API_KEY_SECONDARY_SECRET_PATH,
                        description="CloudHime Google secondary secret",
                    ).get()
                except SecretStoreError as exc:
                    logger.warning("Failed to read legacy secondary Google secret: %s", type(exc).__name__)
            try:
                legacy_sources_disabled = self.secret_store.legacy_sources_disabled()
            except SecretStoreError as exc:
                logger.warning("Failed to read API key migration state: %s", exc)

            try:
                openai_api_key = self.openai_secret_store.get()
            except SecretStoreError as exc:
                logger.warning("Failed to read OpenAI secret: %s", type(exc).__name__)

            process_api_key = str(os.getenv(API_KEY_ENV_VAR, "") or "").strip()
            legacy_api_key = ""
            if not legacy_sources_disabled and not process_api_key:
                legacy_api_key = _read_api_key_from_env_files(
                    (APPDATA_ENV_PATH, LEGACY_ENV_PATH)
                )
            if not legacy_sources_disabled:
                # Preserve legacy ordering: primary/first key wins; secondary
                # is considered only when the earlier fields are empty.
                legacy_key_names = (
                    "google_api_key_primary", "google_api_key_1", "google_key_primary",
                    "google_api_key_secondary", "google_api_key_2", "google_key_secondary",
                    "google_api_key", "google_key", "gemma_api_key",
                )
                legacy_api_key = legacy_api_key or next(
                    (
                        str(raw_settings.get(name, "") or "").strip()
                        for name in legacy_key_names
                        if str(raw_settings.get(name, "") or "").strip()
                    ),
                    "",
                )
            api_key = secret_api_key or legacy_secondary_secret or process_api_key or legacy_api_key
            if not secret_api_key and api_key:
                try:
                    self.secret_store.set(api_key)
                    self.secret_store.mark_legacy_sources_disabled()
                except SecretStoreError as exc:
                    logger.warning("Failed to migrate legacy API key to encrypted store: %s", exc)
            self.google_api_key = api_key
            self.openai_api_key = openai_api_key
            self.luna_api_key = openai_api_key
            self._apply_google_credentials_to_worker()
            self._apply_openai_config()
            provider_setter = getattr(self.worker, "set_provider_chain", None)
            if callable(provider_setter):
                provider_setter(self.provider_chain)
            if self.input_api_key.text() != api_key:
                self.input_api_key.blockSignals(True)
                self.input_api_key.setText(api_key)
                self.input_api_key.blockSignals(False)

            model_name = safe_choice(settings.get("gemma_model", DEFAULT_GEMMA_MODEL), DEFAULT_GEMMA_MODEL, *SUPPORTED_GEMMA_MODEL_NAMES)
            model_index = self.cmb_ai_model.findData(model_name)
            if model_index < 0:
                model_index = 0
            self.cmb_ai_model.blockSignals(True)
            self.cmb_ai_model.setCurrentIndex(model_index)
            self.cmb_ai_model.blockSignals(False)
            self.worker.set_gemma_model(self.cmb_ai_model.itemData(model_index))
            settings_model_index = (
                self.settings_window.cmb_ai_model.findData(model_name)
                if self.settings_window is not None
                else -1
            )
            if self.settings_window is not None and settings_model_index >= 0 and self.settings_window.cmb_ai_model.currentIndex() != settings_model_index:
                self.settings_window.cmb_ai_model.blockSignals(True)
                self.settings_window.cmb_ai_model.setCurrentIndex(settings_model_index)
                self.settings_window.cmb_ai_model.blockSignals(False)
                self.settings_window.update_translate_summary()

            self.gemma_prompt = (
                translation_tools.normalize_saved_translation_prompt(settings.get("gemma_prompt"))
                or self.get_default_gemma_prompt()
            )
            self.worker.set_gemma_prompt(self.gemma_prompt)

            self.screenshot_gemma_prompt = (
                translation_tools.normalize_saved_translation_prompt(
                    settings.get("screenshot_gemma_prompt"), screenshot=True
                )
                or self.get_default_screenshot_gemma_prompt()
            )
            self.worker.set_screenshot_gemma_prompt(self.screenshot_gemma_prompt)
            if self.settings_window is not None and self.settings_window.input_screenshot_gemma_prompt.toPlainText() != self.screenshot_gemma_prompt:
                self.settings_window.input_screenshot_gemma_prompt.blockSignals(True)
                self.settings_window.input_screenshot_gemma_prompt.setPlainText(self.screenshot_gemma_prompt)
                self.settings_window.input_screenshot_gemma_prompt.blockSignals(False)
            if self.settings_window is not None and self.settings_window.input_gemma_prompt.toPlainText() != self.gemma_prompt:
                self.settings_window.input_gemma_prompt.blockSignals(True)
                self.settings_window.input_gemma_prompt.setPlainText(self.gemma_prompt)
                self.settings_window.input_gemma_prompt.blockSignals(False)

            self.local_gemma_temperature = float(settings.get("local_gemma_temperature", 0.2))
            self.local_gemma_repeat_penalty = float(settings.get("local_gemma_repeat_penalty", 1.15))
            self.worker.set_local_gemma_params(self.local_gemma_temperature, self.local_gemma_repeat_penalty)

            self.local_multimodal_enabled = bool(settings.get("local_multimodal_enabled", False))
            self.local_multimodal_base_url = str(settings.get("local_multimodal_base_url", "http://127.0.0.1:8080/v1") or "http://127.0.0.1:8080/v1").rstrip("/")
            self.local_multimodal_model = str(settings.get("local_multimodal_model", "gemma-3-4b-it") or "gemma-3-4b-it").strip()
            self.local_multimodal_timeout_seconds = safe_int(settings.get("local_multimodal_timeout_seconds", 20), 20, 1, 300)
            self.local_multimodal_cpu_only = bool(settings.get("local_multimodal_cpu_only", False))
            self.worker.set_local_multimodal_config(
                enabled=self.local_multimodal_enabled,
                base_url=self.local_multimodal_base_url,
                model_name=self.local_multimodal_model,
                timeout_seconds=self.local_multimodal_timeout_seconds,
                cpu_only=bool(getattr(self, "local_multimodal_cpu_only", False)),
            )

            saved_theme_mode = str(settings.get("theme_mode", "") or "").strip()
            if not saved_theme_mode:
                saved_theme_mode = "dark" if bool(settings.get("is_dark_mode", False)) else "light"
            saved_theme_mode = ThemeRegistry.normalize_mode(saved_theme_mode)
            self.set_theme_mode(saved_theme_mode)
            self.region_frame.set_theme_mode(saved_theme_mode)
            self.region_frame.set_frame_opacity(self.region_frame_opacity)
            self.region_pass_through = bool(settings.get("region_pass_through", False))
            self.region_frame.set_region_pass_through(self.region_pass_through)
            if self.settings_window is not None:
                self.settings_window.chk_region_pass_through.blockSignals(True)
                self.settings_window.chk_region_pass_through.setChecked(self.region_pass_through)
                self.settings_window.chk_region_pass_through.blockSignals(False)

            saved_region = settings.get("selected_region")
            if isinstance(saved_region, list) and len(saved_region) == 4:
                try:
                    self.selected_region = tuple(int(v) for v in saved_region)
                    self.worker.set_scan_region(self.selected_region)
                except Exception:
                    self.selected_region = None

            saved_scan_mode = safe_choice(settings.get("scan_mode", SCAN_MODE_FULLSCREEN), SCAN_MODE_FULLSCREEN, SCAN_MODE_FULLSCREEN, SCAN_MODE_REGION)
            if saved_scan_mode == SCAN_MODE_REGION and self.selected_region:
                self.btn_mode_region.setChecked(True)
                self.set_scan_mode(SCAN_MODE_REGION)
            else:
                self.btn_mode_full.setChecked(True)
                self.set_scan_mode(SCAN_MODE_FULLSCREEN)

            use_gemma_translation = bool(settings.get("use_gemma_translation", False))
            self.btn_ai_mode.setChecked(use_gemma_translation)
            self.worker.set_gemma_enabled(use_gemma_translation)
            if self.settings_window is not None:
                self.settings_window.set_translate_mode(use_gemma_translation)
            self.google_ocr_enabled = bool(settings.get("google_ocr_enabled", False))
            self.worker.google_ocr_enabled = self.google_ocr_enabled
            if self.settings_window is not None:
                self.settings_window.ocr_backend_panel.sync_from_controller()
            self.worker.set_gemma_auto_switch_enabled(bool(settings.get("gemma_auto_switch_enabled", False)))
            if self.settings_window is not None:
                self.settings_window.chk_auto_switch.blockSignals(True)
                self.settings_window.chk_auto_switch.setChecked(self.worker.gemma_auto_switch_enabled)
                self.settings_window.chk_auto_switch.blockSignals(False)
            self.update_random_scan_button_text()
            if use_gemma_translation and api_key:
                self._set_status_text(
                    "controller.status.ai_model_ready",
                    fallback="AI model: {model}",
                    model=self.cmb_ai_model.currentText(),
                )
            else:
                self._set_status_text("controller.status.ready", fallback="Ready and waiting (*´▽`*)")
            self.overlay.set_render_context(
                self.scan_mode,
                self.region_render_mode,
                self.region_relief_offset_x,
                self.region_relief_offset_y,
                self.region_relief_font_pt,
                self.region_frame_opacity,
                self.selected_region,
            )
            self.refresh_main_ui_texts()
            if should_migrate_to_appdata(SETTINGS_PATHS, loaded_from_path):
                self.save_settings()
            if legacy_api_key:
                self.save_settings()
        finally:
            self.worker.end_translation_registry_batch()
            startup_log(
                "Controller.load_settings done",
                f"+{(time.perf_counter() - load_t0) * 1000.0:.1f} ms",
            )

    def update_threshold(self, val):
        self.worker.set_binary_threshold(val)
        self.schedule_save_settings()

    def apply_auto_threshold(self, val):
        self.worker.set_binary_threshold(val)
        self.schedule_save_settings()

    def on_random_scan_settings_changed(self, center_seconds, jitter_percent):
        self.random_scan_center_seconds = max(1, min(300, int(center_seconds)))
        self.random_scan_jitter_percent = max(0, min(100, int(jitter_percent)))
        self.update_random_scan_button_text()
        if getattr(self, "_paused_auto_interval", 0) > 0:
            self._paused_auto_interval = self.random_scan_center_seconds * 1000
        if self.current_auto_interval > 0:
            self.current_auto_interval = self.random_scan_center_seconds * 1000
            if self.auto_timer.isActive():
                self.schedule_next_scan()
        if self.settings_window is not None:
            self.settings_window.update_random_scan_summary()
        self.schedule_save_settings()

    def set_windows_ocr_language(self, language, *, persist=True, rescan=True):
        language = (
            language
            if isinstance(language, str) and language in {"ja-JP", "zh-Hant-TW"}
            else "ja-JP"
        )
        if language == getattr(self, "windows_ocr_language", "ja-JP"):
            return False
        if rescan:
            self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.windows_ocr_language = language
        self.windows_ocr_effective_language = None
        self.windows_ocr_language_status = "pending"
        self._refresh_windows_ocr_language_status()
        self.windows_ocr_language_request.emit(language)
        if self.settings_window is not None:
            combo = getattr(self.settings_window, "cmb_windows_ocr_language", None)
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentIndex(combo.findData(language))
                combo.blockSignals(False)
        if rescan:
            self.last_scan_results = []
            self.overlay.clear_all()
        if persist:
            self.schedule_save_settings()
        return True

    def on_windows_ocr_language_status(self, selected, effective):
        if selected != getattr(self, "windows_ocr_language", "ja-JP"):
            return False
        if not Controller._is_safe_windows_language_tag(effective):
            self.windows_ocr_effective_language = None
            self.windows_ocr_language_status = "unverified"
        else:
            self.windows_ocr_effective_language = effective
            self.windows_ocr_language_status = (
                "actual"
                if Controller._windows_ocr_language_matches(selected, effective)
                else "fallback"
            )
        self._refresh_windows_ocr_language_status()
        return True

    @staticmethod
    def _is_safe_windows_language_tag(language):
        return (
            isinstance(language, str)
            and len(language) <= 35
            and re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3}", language)
            is not None
        )

    @staticmethod
    def _windows_ocr_language_matches(selected, effective):
        normalized = effective.casefold().split("-")
        if selected == "ja-JP":
            return normalized[0] == "ja"
        if selected == "zh-Hant-TW":
            subtags = set(normalized[1:])
            return normalized[0] == "zh" and (
                "hant" in subtags or "tw" in subtags
            )
        return effective.casefold() == str(selected).casefold()

    def _refresh_windows_ocr_language_status(self):
        window = getattr(self, "settings_window", None)
        refresh = getattr(window, "refresh_windows_ocr_language_status", None)
        if callable(refresh):
            refresh()

    def get_random_scan_button_text(self):
        prefix = self._tr("controller.button.random_scan_prefix", fallback="自動掃描")
        return f"{prefix} {int(self.random_scan_center_seconds)}s~"

    def update_random_scan_button_text(self):
        if hasattr(self, "cmb_scan_interval"):
            self._sync_main_scan_interval()

    def _refresh_auto_scan_button(self):
        indicator = "●" if self.btn_30.isChecked() else "○"
        language = getattr(self, "ui_language", localization.DEFAULT_UI_LANGUAGE)
        key = "controller.button.auto_scan"
        params = {}
        paused = getattr(self, "_paused_auto_interval", 0) > 0
        if not self.btn_30.isChecked() and paused:
            key = "controller.button.auto_resume"
        if self.btn_30.isChecked():
            if getattr(self, "scan_in_progress", False):
                key = "controller.button.auto_busy"
            elif getattr(self, "auto_timer", None) is not None and self.auto_timer.isActive():
                key = "controller.button.auto_wait"
                params["seconds"] = max(0, math.ceil(self.auto_timer.remainingTime() / 1000))
        label = localization.tr(
            key,
            language,
            fallback="自動掃描",
            **params,
        )
        self.btn_30.setText(f"{indicator} {label}")
        self.btn_30.setAccessibleName(label)
        tooltip_key = "controller.tooltip.auto_resume" if paused else "controller.tooltip.auto_scan"
        self.btn_30.setToolTip(localization.tr(tooltip_key, language))

    def _sync_main_scan_interval(self):
        combo = self.cmb_scan_interval
        selected = int(self.random_scan_center_seconds)
        values = (10, 15, 30, 60)
        if selected not in values:
            values = tuple(sorted((*values, selected)))
        combo.blockSignals(True)
        combo.clear()
        for seconds in values:
            combo.addItem(
                self._tr("controller.scan_interval.approx", fallback="約 {seconds} 秒", seconds=seconds),
                seconds,
            )
        combo.setCurrentIndex(combo.findData(selected))
        combo.blockSignals(False)

    def on_main_scan_interval_changed(self, index):
        if index < 0:
            return
        seconds = self.cmb_scan_interval.itemData(index)
        if seconds is None:
            return
        self.on_random_scan_settings_changed(seconds, self.random_scan_jitter_percent)
        if self.settings_window is not None:
            self.settings_window.sync_from_controller()

    def get_random_scan_delay_ms(self):
        center_ms = max(1000, int(self.random_scan_center_seconds) * 1000)
        jitter_percent = max(0, int(self.random_scan_jitter_percent))
        spread_ms = int(round(center_ms * jitter_percent / 100.0))
        low = max(1000, center_ms - spread_ms)
        high = max(low, center_ms + spread_ms)
        return random.randint(low, high)

    def on_region_pass_through_changed(self, checked):
        self.region_pass_through = checked
        if hasattr(self, 'region_frame'):
            self.region_frame.set_region_pass_through(checked)
        self.schedule_save_settings()

    def on_manga_mode_changed(self, checked):
        enabled = bool(checked)
        if getattr(self, "manga_mode_enabled", True) == enabled:
            return
        self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.manga_mode_enabled = enabled
        self.worker.set_manga_mode_enabled(enabled)
        self.schedule_save_settings()

    def on_region_render_mode_changed(self, mode):
        mode = str(mode or REGION_RENDER_BUBBLE)
        if mode not in (REGION_RENDER_BUBBLE, REGION_RENDER_RELIEF, REGION_RENDER_SCREENSHOT):
            mode = REGION_RENDER_BUBBLE
        if getattr(self, "region_render_mode", None) != mode:
            self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.region_render_mode = mode
        self.worker.set_region_render_mode(mode)
        self.overlay.set_render_context(
            self.scan_mode,
            self.region_render_mode,
            self.region_relief_offset_x,
            self.region_relief_offset_y,
            self.region_relief_font_pt,
            self.region_frame_opacity,
            self.selected_region,
        )
        if self.settings_window is not None:
            self.settings_window.update_region_render_summary()
        self.update_mode_status_text()
        self.schedule_save_settings()

    def on_manga_text_direction_changed(self, direction):
        direction = str(direction or "horizontal")
        self.manga_text_direction = direction if direction in ("horizontal", "auto", "vertical") else "horizontal"
        self.overlay.set_text_direction(self.manga_text_direction)
        self.schedule_save_settings()

    def update_mode_status_text(self):
        self._refresh_scan_hint()
        if self.scan_mode == SCAN_MODE_FULLSCREEN:
            self._set_status_text("controller.mode.fullscreen", fallback="Mode: Full screen")
            return

        if self.region_render_mode == REGION_RENDER_RELIEF:
            self._set_status_text("controller.mode.relief", fallback="Mode: Relief")
        elif self.region_render_mode == REGION_RENDER_SCREENSHOT:
            self._set_status_text("controller.mode.screenshot", fallback="Mode: Screenshot")
        else:
            self._set_status_text("controller.mode.bubble", fallback="Mode: Bubble")

    def _refresh_scan_hint(self):
        label = getattr(self, "lbl_scan_hint", None)
        if label is None:
            return
        key = "controller.hint.fullscreen"
        if self.scan_mode == SCAN_MODE_REGION:
            key = "controller.hint.region" if self.selected_region else "controller.hint.region_empty"
        label.setText(self._tr("controller.hint.select_area"))
        label.setVisible(self.scan_mode == SCAN_MODE_REGION and not self.selected_region)
        self.btn_now.setAccessibleDescription(self._tr(key))
        self.btn_mode_full.setToolTip(self._tr("controller.hint.fullscreen"))
        self.btn_mode_region.setToolTip(self._tr("controller.tooltip.region"))

    def on_region_relief_settings_changed(self, offset_x, offset_y, font_pt, opacity):
        self.region_relief_offset_x = max(-RELIEF_MAX_OFFSET_PX, min(RELIEF_MAX_OFFSET_PX, int(offset_x)))
        self.region_relief_offset_y = max(-RELIEF_MAX_OFFSET_PX, min(RELIEF_MAX_OFFSET_PX, int(offset_y)))
        self.region_relief_font_pt = max(MIN_BUBBLE_FONT_PT, min(48, int(font_pt)))
        self.region_frame_opacity = max(0, min(100, int(opacity)))
        self.region_frame.set_theme_mode(self.theme_mode)
        self.region_frame.set_frame_opacity(self.region_frame_opacity)
        self.overlay.set_render_context(
            self.scan_mode,
            self.region_render_mode,
            self.region_relief_offset_x,
            self.region_relief_offset_y,
            self.region_relief_font_pt,
            self.region_frame_opacity,
            self.selected_region,
        )
        self.refresh_overlay_from_last_results()
        self.schedule_save_settings()
    def set_auto_threshold_mode(self, enabled):
        self.worker.set_auto_threshold_enabled(enabled)
        self.schedule_save_settings()

    def set_auto_threshold_refresh_minutes(self, minutes, persist=True):
        minutes = max(
            AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MIN,
            min(AUTO_THRESHOLD_REFRESH_INTERVAL_MINUTES_MAX, int(minutes)),
        )
        self.auto_threshold_refresh_minutes = minutes
        self.worker.set_auto_threshold_refresh_interval_minutes(minutes)
        if persist:
            self.schedule_save_settings()

    def set_gemma_auto_switch_mode(self, enabled):
        self.worker.set_gemma_auto_switch_enabled(enabled)
        if self.settings_window is not None and self.settings_window.chk_auto_switch.isChecked() != enabled:
            self.settings_window.chk_auto_switch.blockSignals(True)
            self.settings_window.chk_auto_switch.setChecked(enabled)
            self.settings_window.chk_auto_switch.blockSignals(False)
        if self.settings_window is not None:
            self.settings_window.update_translate_summary()
        self.schedule_save_settings()
        self.save_settings()

    def get_ocr_backend_chain(self):
        chain = list(
            getattr(
                self,
                "_desired_ocr_backend_chain",
                getattr(self.worker, "ocr_backend_chain", []),
            )
            or []
        )
        if "windows" not in chain:
            chain.insert(0, "windows")
        return chain

    def _queue_ocr_backend_chain(self, chain):
        normalized = self.worker.normalize_ocr_backend_chain(chain)
        if "windows" not in normalized:
            normalized.insert(0, "windows")
        self._desired_ocr_backend_chain = normalized
        self._ocr_backend_chain_request_id += 1
        request_id = self._ocr_backend_chain_request_id
        self.ocr_backend_chain_request.emit(request_id, list(normalized))
        return normalized

    @Slot(int, object, str)
    def on_ocr_backend_chain_reload_finished(self, request_id, attempted_chain, outcome):
        if int(request_id) != getattr(self, "_ocr_backend_chain_request_id", -1):
            return False
        normalized_chain = self.worker.normalize_ocr_backend_chain(attempted_chain)
        if normalized_chain != self.get_ocr_backend_chain():
            return False
        if outcome == "failed":
            self._set_status_text("controller.status.ocr_backend_reload_failed")
        elif outcome == "partial":
            self._set_status_text("controller.status.ocr_backend_partial")
        elif outcome == "loaded":
            localized_status = getattr(self, "_localized_status", None)
            status_key = (
                localized_status[0]
                if isinstance(localized_status, (tuple, list)) and localized_status
                else None
            )
            if status_key not in {
                "controller.status.ocr_backend_reload_failed",
                "controller.status.ocr_backend_partial",
            }:
                return False
            self._set_status_text("controller.status.ready")
        else:
            return False
        return True

    def set_ocr_backend_chain(self, chain):
        self._queue_ocr_backend_chain(chain)
        self.save_settings()

    def set_ocr_backend_enabled(self, backend_name, enabled):
        backend_name = str(backend_name or "").strip().lower()
        if not backend_name:
            return
        if backend_name == "windows":
            enabled = True
        chain = self.get_ocr_backend_chain()
        if enabled:
            if backend_name not in chain:
                chain.append(backend_name)
        else:
            chain = [item for item in chain if item != backend_name]
        if not chain:
            chain = ["windows"]
        self.set_ocr_backend_chain(chain)

    def on_worker_gemma_model_changed(self, old_model, new_model):
        old_model = str(old_model or "")
        new_model = str(new_model or "")
        model_index = self.cmb_ai_model.findData(new_model)
        if model_index < 0:
            model_index = 0
        if self.cmb_ai_model.currentIndex() != model_index:
            self.cmb_ai_model.blockSignals(True)
            self.cmb_ai_model.setCurrentIndex(model_index)
            self.cmb_ai_model.blockSignals(False)
        if self.settings_window is not None and self.settings_window.cmb_ai_model.currentIndex() != model_index:
            self.settings_window.cmb_ai_model.blockSignals(True)
            self.settings_window.cmb_ai_model.setCurrentIndex(model_index)
            self.settings_window.cmb_ai_model.blockSignals(False)
            self.settings_window.update_translate_summary()
        elif self.settings_window is not None:
            self.settings_window.update_translate_summary()
        if getattr(self.worker, "use_gemma_translation", False):
            old_index = self.cmb_ai_model.findData(old_model)
            old_label = self.cmb_ai_model.itemText(old_index) if old_index >= 0 else old_model
            new_label = self.cmb_ai_model.itemText(model_index) if model_index >= 0 else new_model
            language = self.get_ui_language()
            if language == "ja":
                self._set_status_message(f"AI モデルを自動切替：{old_label} → {new_label}")
            elif language == "en":
                self._set_status_message(f"AI model switched automatically: {old_label} → {new_label}")
            else:
                self._set_status_message(f"AI模型自動切換：{old_label} -> {new_label}")
        self._refresh_main_engine_summary()
        self.schedule_save_settings()

    def on_api_key_changed(self, text):
        value = str(text or "").strip()
        changed = value != getattr(self, "google_api_key", "")
        self.google_api_key = value
        self.pending_api_key = value
        self._apply_google_credentials_to_worker()
        if changed:
            self._remote_model_availability_generation = getattr(self, "_remote_model_availability_generation", 0) + 1
            self._remote_model_availability_checking = False
            self._apply_remote_model_availability(ModelDiscoveryResult(
                status=DISCOVERY_STATUS_UNVERIFIED if value else DISCOVERY_STATUS_NO_KEY,
            ))
        if hasattr(self, "api_key_save_timer"):
            self.api_key_save_timer.start(500)

        if self.input_api_key.text() != text:
            self.input_api_key.blockSignals(True)
            self.input_api_key.setText(text)
            self.input_api_key.blockSignals(False)
        provider_chain = tuple(getattr(self, "provider_chain", ()) or ())
        if (getattr(self.worker, "use_gemma_translation", False) and not text.strip()
                and (not provider_chain or provider_chain[0] == "gemma")):
            model_spec = get_model_spec(getattr(self.worker, "gemma_model", ""))
            if model_spec is None or model_spec.locality != "local":
                self.toggle_ai_translation(False)
        if self.settings_window is not None and self.settings_window.input_api_key.text() != text:
            self.settings_window.input_api_key.blockSignals(True)
            self.settings_window.input_api_key.setText(text)
            self.settings_window.input_api_key.blockSignals(False)
        if self.settings_window is not None and hasattr(self.settings_window, "ocr_backend_panel"):
            self.settings_window.ocr_backend_panel.sync_from_controller()
        self.schedule_save_settings()

    # Explicit Online Gemma spelling for the single-key settings contract.
    on_google_api_key_changed = on_api_key_changed

    def on_ai_model_changed(self, index):
        model_name = self.cmb_ai_model.itemData(index)
        self.worker.set_gemma_model(model_name)
        if self.cmb_ai_model.currentIndex() != index:
            self.cmb_ai_model.blockSignals(True)
            self.cmb_ai_model.setCurrentIndex(index)
            self.cmb_ai_model.blockSignals(False)
        if self.settings_window is not None:
            settings_index = self.settings_window.cmb_ai_model.findData(model_name)
            if settings_index >= 0 and self.settings_window.cmb_ai_model.currentIndex() != settings_index:
                self.settings_window.cmb_ai_model.blockSignals(True)
                self.settings_window.cmb_ai_model.setCurrentIndex(settings_index)
                self.settings_window.cmb_ai_model.blockSignals(False)
        if self.settings_window is not None:
            self.settings_window.update_translate_summary()
        self._refresh_main_engine_summary()
        self.schedule_save_settings()

    def on_gemma_prompt_changed(self, text):
        self.gemma_prompt = (text or "").strip()
        self._pending_gemma_prompt = self.gemma_prompt
        if hasattr(self, "gemma_prompt_timer"):
            self.gemma_prompt_timer.start(350)

    def on_local_gemma_temp_changed(self, value):
        self.local_gemma_temperature = value
        self.worker.set_local_gemma_params(self.local_gemma_temperature, getattr(self, "local_gemma_repeat_penalty", 1.15))
        self.schedule_save_settings()

    def on_local_gemma_repeat_changed(self, value):
        self.local_gemma_repeat_penalty = value
        self.worker.set_local_gemma_params(getattr(self, "local_gemma_temperature", 0.2), self.local_gemma_repeat_penalty)
        self.schedule_save_settings()

    def get_default_gemma_prompt(self):
        return self.DEFAULT_GEMMA_PROMPT

    def get_default_screenshot_gemma_prompt(self):
        return self.DEFAULT_SCREENSHOT_GEMMA_PROMPT

    def set_google_ocr_enabled(self, enabled):
        self.google_ocr_enabled = bool(enabled)
        if hasattr(self, "worker"):
            self.worker.google_ocr_enabled = self.google_ocr_enabled
        self.schedule_save_settings()

    def _score_ocr_candidate_text(self, text):
        normalized = normalize_ocr_text(text)
        if not normalized:
            return -10_000
        kana_count = len(re.findall(r"[\u3040-\u30ff]", normalized))
        cjk_count = len(re.findall(r"[\u4e00-\u9fff]", normalized))
        ascii_count = sum(ch.isascii() and ch.isalpha() for ch in normalized)
        digit_count = sum(ch.isdigit() for ch in normalized)
        punct_count = sum(ch in "。、，,.!?！？:：;；()[]{}<>/\\|~`" for ch in normalized)
        noise_count = sum(ch in "=_-*" for ch in normalized)
        basic_punct = set("。、，,.!?！？:：;；()（）[]【】{}<>/\\|~`'\"-—・…")
        weird_count = sum(
            1
            for ch in normalized
            if not (ch.isascii() and ch.isalnum())
            and not re.match(r"[\u3040-\u30ff\u4e00-\u9fff]", ch)
            and ch not in basic_punct
            and not ch.isspace()
        )
        return (
            (len(normalized) * 2)
            + (cjk_count * 3)
            + (kana_count * 2)
            + ascii_count
            + digit_count
            - (punct_count * 2)
            - (noise_count * 3)
            - (weird_count * 4)
        )

    def _choose_better_ocr_candidate(self, local_text, google_text):
        local_norm = normalize_ocr_text(local_text)
        google_norm = normalize_ocr_text(google_text)
        if not local_norm:
            return google_norm
        if not google_norm:
            return local_norm
        if local_norm == google_norm:
            return local_norm
        local_score = self._score_ocr_candidate_text(local_norm)
        google_score = self._score_ocr_candidate_text(google_norm)
        if google_score >= local_score + 1:
            return google_norm
        if len(google_norm) > len(local_norm) and google_score >= local_score:
            return google_norm
        return local_norm

    def _apply_pending_gemma_prompt(self):
        self.worker.set_gemma_prompt(self._pending_gemma_prompt)
        self.schedule_save_settings()

    def _apply_pending_screenshot_gemma_prompt(self):
        self.worker.set_screenshot_gemma_prompt(self._pending_screenshot_gemma_prompt)
        self.schedule_save_settings()

    def on_screenshot_gemma_prompt_changed(self):
        if not self.settings_window:
            return
        self.screenshot_gemma_prompt = self.settings_window.input_screenshot_gemma_prompt.toPlainText().strip()
        self._pending_screenshot_gemma_prompt = self.screenshot_gemma_prompt
        self.screenshot_gemma_prompt_timer.start(1000)

    def _push_local_multimodal_config(self):
        self.worker.set_local_multimodal_config(
            enabled=self.local_multimodal_enabled,
            base_url=self.local_multimodal_base_url,
            model_name=self.local_multimodal_model,
            timeout_seconds=self.local_multimodal_timeout_seconds,
            cpu_only=bool(getattr(self, "local_multimodal_cpu_only", False)),
        )
        self.schedule_save_settings()

    def on_local_multimodal_enabled_changed(self, enabled):
        self.local_multimodal_enabled = bool(enabled)
        self._push_local_multimodal_config()


    def on_local_multimodal_base_url_changed(self, base_url):
        self.local_multimodal_base_url = str(base_url or "").strip().rstrip("/")
        self._push_local_multimodal_config()

    def on_local_multimodal_model_changed(self, model_name):
        self.local_multimodal_model = str(model_name or "").strip()
        self._push_local_multimodal_config()

    def on_local_multimodal_timeout_changed(self, timeout_seconds):
        self.local_multimodal_timeout_seconds = max(1, min(300, int(timeout_seconds)))
        self._push_local_multimodal_config()

    def on_local_multimodal_cpu_only_changed(self, cpu_only):
        self.local_multimodal_cpu_only = bool(cpu_only)
        self._push_local_multimodal_config()

    def stage_translation_provider_setup(self, provider_id):
        """Keep a missing-key choice visible without sending scans to the old route."""
        if provider_id not in {"online_gemma", "luna"}:
            return False
        self.pending_translation_provider_id = provider_id
        self.stop_scan()
        return True

    def cancel_translation_provider_setup(self):
        """Abandon an unconfigured choice; its previous runtime route is intact."""
        if not self.pending_translation_provider_id:
            return
        self.pending_translation_provider_id = None
        self.update_mode_status_text()
        self.refresh_main_ui_texts()
        self.update_gemma_rate_indicator()
        if self.settings_window is not None:
            self.settings_window.translation_panel.sync_from_controller()

    def select_translation_provider(self, provider_id):
        """Commit the UI choice to the persisted runtime route, not only its label."""
        provider_id = {"openai": "luna", "gemma": "online_gemma", "local_multimodal": "local_gemma"}.get(provider_id, provider_id)
        if provider_id not in {"google", "local_gemma", "online_gemma", "luna"}:
            return False
        if provider_id == "luna" and not self.openai_api_key.strip():
            return False
        if provider_id == "online_gemma" and not self.worker.google_api_key.strip():
            return False
        if provider_id == "local_gemma" and self.worker.gemma_model not in LOCAL_MODEL_IDS:
            return False
        if provider_id == "luna" and not getattr(self, "openai_enabled", False):
            self.on_luna_enabled_changed(True)
        self.pending_translation_provider_id = None
        self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.provider_chain = ["openai"] if provider_id == "luna" else (
            ["google"] if provider_id == "google" else (
                ["local_multimodal"] if provider_id == "local_gemma" else ["gemma", "google"]
            )
        )
        self.worker.set_provider_chain(self.provider_chain)
        self.toggle_ai_translation(provider_id != "google")
        self.update_gemma_rate_indicator()
        return True

    def toggle_ai_translation(self, checked):
        desired_enabled = bool(checked)
        has_key = bool(self.worker.google_api_key.strip())
        is_local_model = (
            (getattr(self.worker, "gemma_model", "") or "").strip()
            in LOCAL_MODEL_IDS
        )
        is_luna = tuple(getattr(self, "provider_chain", ()) or ())[:1] == ("openai",)
        has_luna_key = bool(getattr(self, "openai_api_key", "").strip())
        if desired_enabled and not (has_luna_key if is_luna else (has_key or is_local_model)):
            language = self.get_ui_language()
            if language == "ja":
                self._set_status_message("Luna 用の OpenAI API キーを入力してくださいね (｡•ㅅ•｡)" if is_luna else "Google API キーを入力するか、ローカルモデル（キー不要）に切り替えてね (｡•ㅅ•｡)")
            elif language == "en":
                self._set_status_message("Please enter your OpenAI API key for Luna (｡•ㅅ•｡)" if is_luna else "Enter a Google API key, or switch to the local model (no key needed) (｡•ㅅ•｡)")
            else:
                self._set_status_message("請先為 Luna 輸入 OpenAI API 金鑰喔 (｡•ㅅ•｡)" if is_luna else "請先輸入 Google API KEY，或切換到本機模型（免金鑰）喔 (｡•ㅅ•｡)")
            desired_enabled = False
        self.worker.set_gemma_enabled(desired_enabled)
        if self.btn_ai_mode.isChecked() != desired_enabled:
            self.btn_ai_mode.blockSignals(True)
            self.btn_ai_mode.setChecked(desired_enabled)
            self.btn_ai_mode.blockSignals(False)
        if self.settings_window is not None:
            self.settings_window.set_translate_mode(desired_enabled)
            if hasattr(self.settings_window, "ocr_backend_panel"):
                self.settings_window.ocr_backend_panel.sync_from_controller()
        if desired_enabled:
            language = self.get_ui_language()
            if language == "ja":
                self._set_status_message("AI：Luna" if is_luna else f"AI モデル：{self.cmb_ai_model.currentText()}")
            elif language == "en":
                self._set_status_message("AI: Luna" if is_luna else f"AI model: {self.cmb_ai_model.currentText()}")
            else:
                self._set_status_message("AI: Luna" if is_luna else f"AI模型: {self.cmb_ai_model.currentText()}")
        self.schedule_save_settings()

    def set_scan_mode(self, scan_mode, invalidate=True):
        if getattr(self, "selection_overlay", None) is not None and self.selection_overlay.isVisible():
            self._cancel_pending_region_selection(restore_state=True)
        if invalidate and getattr(self, "scan_mode", None) != scan_mode:
            self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.scan_mode = scan_mode
        self.worker.set_scan_mode(scan_mode)
        self.overlay.set_render_context(
            self.scan_mode,
            self.region_render_mode,
            self.region_relief_offset_x,
            self.region_relief_offset_y,
            self.region_relief_font_pt,
            self.region_frame_opacity,
            self.selected_region,
        )
        if scan_mode == SCAN_MODE_FULLSCREEN:
            self.region_frame.clear_region()
        elif self.selected_region:
            self.region_frame.set_theme_mode(self.theme_mode)
            self.region_frame.set_frame_opacity(self.region_frame_opacity)
            self.region_frame.show_region(self.selected_region)
        else:
            self.region_frame.clear_region()
        self.refresh_overlay_from_last_results()
        self.update_mode_status_text()
        self.schedule_save_settings()

    def activate_region_translation(self):
        if getattr(self, "_shutdown_pending", False) or self._open_required_provider_setup():
            self.btn_mode_full.setChecked(self.scan_mode == SCAN_MODE_FULLSCREEN)
            self.btn_mode_region.setChecked(self.scan_mode == SCAN_MODE_REGION)
            return
        self.begin_region_selection(translate_on_accept=True)

    def begin_region_selection(self, *, translate_on_accept=False):
        if self.selection_overlay.isVisible():
            return False
        visible_results = self.overlay.snapshot_results()
        results = self.last_scan_results
        if visible_results != Controller._overlay_display_results(self, results):
            results = visible_results
        self._selection_restore_state = (
            list(results), self.current_auto_interval,
            getattr(self, "_paused_auto_interval", 0),
        )
        self.stop_scan()
        # Only an explicitly named translation action may submit a selection.
        # Merely editing/selecting a region keeps the existing non-submit path.
        self._translate_selection_on_accept = bool(translate_on_accept)
        self._auto_scan_on_accept_interval = None
        self._selection_cancelled = False
        self.hide()
        self.overlay.hide()
        self.region_frame.hide()
        self.selection_overlay.begin_selection()
        return True

    def _cancel_pending_region_selection(self, *, restore_state):
        selection = getattr(self, "selection_overlay", None)
        if selection is None or not selection.isVisible():
            return False
        selection.hide()
        self._selection_cancelled = True
        self._translate_selection_on_accept = False
        self._auto_scan_on_accept_interval = None
        if restore_state:
            # Consume a late signal as cancelled, then reuse the established
            # cancellation path to restore captions and the prior cadence.
            self._selection_cancelled = False
            self.on_region_selected(None)
            self._selection_cancelled = True
        else:
            self._selection_restore_state = None
            if not getattr(self, "_shutdown_pending", False):
                self.show()
                self.raise_()
        return True

    def on_region_selected(self, rect):
        if getattr(self, "_selection_cancelled", False):
            self._selection_cancelled = False
            return
        translate_on_accept = getattr(self, "_translate_selection_on_accept", False)
        self._translate_selection_on_accept = False
        auto_scan_interval = getattr(self, "_auto_scan_on_accept_interval", None)
        self._auto_scan_on_accept_interval = None
        if getattr(self, "_shutdown_pending", False):
            self._selection_restore_state = None
            return
        restore_state = getattr(self, "_selection_restore_state", None)
        self._selection_restore_state = None
        self.show()
        self.raise_()
        self.activateWindow()
        if not rect:
            self.btn_mode_full.setChecked(self.scan_mode == SCAN_MODE_FULLSCREEN)
            self.btn_mode_region.setChecked(self.scan_mode == SCAN_MODE_REGION)
            if self.scan_mode == SCAN_MODE_REGION and self.selected_region:
                self.region_frame.show_region(self.selected_region)
            if restore_state is not None:
                self.last_scan_results, auto_interval, paused_interval = restore_state
                self._paused_auto_interval = paused_interval
                self.refresh_overlay_from_last_results()
                if auto_interval > 0:
                    self.start_auto_scan(
                        base_interval=auto_interval,
                        scan_immediately=False,
                        _restore_existing_state=True,
                    )
                else:
                    self._refresh_auto_scan_button()
            self._refresh_scan_hint()
            self._set_status_text("controller.status.selection_cancelled")
            return
        if getattr(self.overlay, "_global_desktop_mapping_verified", False):
            rect = self.overlay._selection_to_mss_rect(
                QRect(*rect), self.selection_overlay
            ).getRect()
        if tuple(rect) != tuple(self.selected_region or ()) or self.scan_mode != SCAN_MODE_REGION:
            self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.selected_region = rect
        self.worker.set_scan_region(rect)
        self.btn_mode_region.setChecked(True)
        self.set_scan_mode(SCAN_MODE_REGION, invalidate=False)
        x, y, w, h = rect
        self._set_status_text(
            "controller.status.region_ready",
            fallback="Scan region set: {size}",
            size=f"{w}x{h}",
        )
        self.refresh_overlay_from_last_results()
        self.schedule_save_settings()
        if translate_on_accept:
            self.on_immediate_click()
        elif auto_scan_interval is not None:
            self.start_auto_scan(
                base_interval=auto_scan_interval,
                scan_immediately=True,
            )

    def on_region_frame_changed(self, rect):
        if not rect:
            return
        if tuple(rect) != tuple(self.selected_region or ()):
            self._advance_scan_generation(cancel_active=True, rearm_auto=True)
        self.selected_region = rect
        self.worker.set_scan_region(rect)
        if self.scan_mode == SCAN_MODE_REGION:
            self.region_frame.set_theme_mode(self.theme_mode)
            self.region_frame.set_frame_opacity(self.region_frame_opacity)
            self.region_frame.show_region(rect)
        self.refresh_overlay_from_last_results()
        self.schedule_save_settings()

    def _overlay_display_results(self, results):
        display_results = list(results) if results else []
        if self.scan_mode == SCAN_MODE_REGION and self.region_render_mode == REGION_RENDER_SCREENSHOT and display_results:
            combined_text = "\n".join(str(text).strip() for text, *_ in display_results if str(text).strip())
            if combined_text:
                first = display_results[0]
                anchor = self.selected_region or (first[1], first[2], first[3], first[4])
                return [(combined_text, int(anchor[0]), int(anchor[1]), max(1, int(anchor[2])), max(1, int(anchor[3])))]
        return display_results

    def refresh_overlay_from_last_results(self):
        if not self.last_scan_results:
            return
        self.overlay.set_render_context(
            self.scan_mode,
            self.region_render_mode,
            self.region_relief_offset_x,
            self.region_relief_offset_y,
            self.region_relief_font_pt,
            self.region_frame_opacity,
            self.selected_region,
        )
        self.overlay.update_bubbles(Controller._overlay_display_results(self, self.last_scan_results))
        self.overlay.raise_()

    def toggle_settings_window(self):
        if self.selection_overlay.isVisible():
            self._cancel_pending_region_selection(restore_state=True)
        if self.settings_window is None:
            self.settings_window = SettingsWindowRevamp(self)
            self.settings_window.translation_panel.set_key_save_warning(
                getattr(self, "_key_save_warning", "")
            )
        if self.settings_window.isVisible():
            self.settings_window.on_cancel_clicked()
        else:
            try:
                screen = self.screen().availableGeometry()
                width = min(1120, screen.width() - 32)
                height = min(760, screen.height() - 28)
                self.settings_window.resize(width, height)
                x = screen.left() + max(0, (screen.width() - self.settings_window.width()) // 2)
                y = screen.top() + max(0, (screen.height() - self.settings_window.height()) // 2)
                self.settings_window.move(x, y)
            except Exception:
                pass
            # Set the final geometry before the first paint. Showing first
            # briefly lays out the stale constructor size on smaller desktops.
            self.settings_window.show()
            try:
                self.settings_window.sync_from_controller()
                self.settings_window.update_theme(self.theme_mode)
            except Exception as exc:
                self.log_ui_error("settings_window_sync", exc)
            self.settings_window.raise_()
            self.settings_window.activateWindow()
            QTimer.singleShot(0, self.settings_window.raise_)
            QTimer.singleShot(0, self.settings_window.activateWindow)

    def log_ui_error(self, context, exc):
        try:
            log_path = UI_ERROR_LOG_PATH
            with open(log_path, "a", encoding="utf-8") as fp:
                fp.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {context}: {exc}\n")
                fp.write(traceback.format_exc())
                fp.write("\n")
        except Exception:
            pass

    def log_ai_debug(self, message):
        from cloudhime_logging import log_ai_debug
        log_ai_debug(message)

    def log_translation_debug(self, message):
        from cloudhime_logging import log_translation_debug
        log_translation_debug(message)

    def on_hotkey_pressed(self):
        QTimer.singleShot(0, self.on_immediate_click)

    def on_immediate_click(self):
        if getattr(self, "_shutdown_pending", False):
            return
        if self._open_required_provider_setup():
            return
        if self.scan_in_progress:
            return
        if self.cooldown_timer.isActive():
            logger.info("[Hotkey] Cooldown active, please wait")
            return
        if self.scan_mode == SCAN_MODE_REGION and not self.selected_region:
            self._set_status_text("controller.status.need_region", fallback="Please set a scan region first")
            self.begin_region_selection(translate_on_accept=True)
            return
        self.display_timer.stop()
        self._set_status_text("controller.status.immediate_scanning", fallback="Scanning now...")
        self.worker.last_auto_threshold_refresh_ms = 0.0
        self.trigger_scan_sequence()
        self.btn_now.setEnabled(False)
        self.btn_hotkey.setEnabled(False)
        self.btn_now.set_cooldown_progress(0)
        self.cooldown_end_time = time.monotonic() + (self.cooldown_total_ms / 1000.0)
        self.cooldown_progress_timer.start()
        self.cooldown_timer.start(self.cooldown_total_ms)
        self.update_cooldown_progress()

    def reset_immediate_btn(self):
        self.cooldown_progress_timer.stop()
        self.btn_now.set_cooldown_progress(0)
        self.cooldown_end_time = 0.0
        busy = self.scan_in_progress
        self.btn_now.setEnabled(not busy)
        self.btn_hotkey.setEnabled(not busy)
        if busy:
            self.btn_now.setText(self._tr("controller.button.translating"))
        else:
            self.refresh_hotkey_button_text()

    def update_cooldown_progress(self):
        if self.cooldown_end_time <= 0:
            self.cooldown_progress_timer.stop()
            return
        remaining = max(0.0, self.cooldown_end_time - time.monotonic())
        progress = int(round((1.0 - (remaining / (self.cooldown_total_ms / 1000.0))) * 100))
        progress = max(0, min(100, progress))
        self.btn_now.set_cooldown_progress(progress)
        self.btn_now.setText(self._tr("controller.button.wait", seconds=math.ceil(remaining)))

    def on_auto_scan_toggled(self, checked):
        if checked:
            self.start_auto_scan()
        else:
            self.pause_auto_scan()

    def pause_auto_scan(
        self,
        *,
        rate_limited=False,
        preserve_last_scan_results=False,
        rate_limit_provider="google",
    ):
        if self.current_auto_interval <= 0:
            return
        cooldown_seconds = getattr(
            self, "_google_rate_limit_cooldown_seconds", None
        )
        is_openai_rate_limited = (
            str(rate_limit_provider or "").strip().casefold() == "openai"
        )
        self._paused_auto_interval = self.current_auto_interval
        self.current_auto_interval = 0
        self.auto_timer.stop()
        self.display_timer.stop()
        visible_results = self.overlay.snapshot_results()
        # Completed screenshot captions combine several capture boxes for
        # display. Preserve those boxes unless a visible stream has changed.
        if (
            not preserve_last_scan_results
            and visible_results
            != Controller._overlay_display_results(self, self.last_scan_results)
        ):
            self.last_scan_results = visible_results
        self._advance_scan_generation(cancel_active=True)
        self.btn_30.setChecked(False)
        self._refresh_auto_scan_button()
        if rate_limited:
            if is_openai_rate_limited:
                status_key = "controller.status.auto_paused_openai_rate_limited"
            elif cooldown_seconds is not None:
                status_key = "controller.status.auto_paused_rate_limited_cooldown"
            else:
                status_key = "controller.status.auto_paused_rate_limited"
        else:
            status_key = "controller.status.auto_paused"
        if rate_limited and not is_openai_rate_limited and cooldown_seconds is not None:
            self._set_status_text(status_key, seconds=cooldown_seconds)
        else:
            self._set_status_text(status_key)
        self._google_rate_limit_cooldown_seconds = None

    def start_auto_scan(
        self,
        checked=False,
        base_interval=None,
        *,
        scan_immediately=True,
        _restore_existing_state=False,
    ):
        if getattr(self, "_shutdown_pending", False):
            return
        if self._open_required_provider_setup():
            if hasattr(self, "btn_30"):
                self.btn_30.setChecked(False)
                self._refresh_auto_scan_button()
            return
        if base_interval is None:
            base_interval = getattr(self, "_paused_auto_interval", 0) or max(1000, int(self.random_scan_center_seconds) * 1000)
        if (
            self.scan_mode == SCAN_MODE_REGION
            and not self.selected_region
            and not _restore_existing_state
        ):
            self._set_status_text("controller.status.need_region", fallback="Please set a scan region first")
            if not self.selection_overlay.isVisible() and self.begin_region_selection():
                self._auto_scan_on_accept_interval = base_interval
            if hasattr(self, "btn_30"):
                self.btn_30.setChecked(False)
                self._refresh_auto_scan_button()
            return
        self._paused_auto_interval = 0
        self.current_auto_interval = base_interval
        if hasattr(self, "btn_30"):
            self.btn_30.setChecked(True)
            self._refresh_auto_scan_button()
        self._set_status_text(
            "controller.status.auto_scanning",
            fallback="{prefix} auto-scanning",
            prefix=self.get_random_scan_button_text(),
        )
        if self.scan_in_progress:
            # Join the current scan; its completion starts the next interval.
            self.auto_timer.stop()
            self.display_timer.stop()
        elif not scan_immediately:
            # Cancelling a selection restores the cadence, not a new request.
            self.schedule_next_scan()
        elif self.cooldown_timer.isActive():
            self.schedule_next_scan(delay_ms=max(1, self.cooldown_timer.remainingTime()))
        else:
            self.trigger_scan_sequence()

    def schedule_next_scan(self, *, delay_ms=None):
        if (getattr(self, "_shutdown_pending", False)
                or self.current_auto_interval == 0 or self.scan_in_progress):
            return
        if delay_ms is not None:
            delay = max(1, int(delay_ms))
        elif self.current_auto_interval == 5000:
            delay = 5000
        else:
            delay = self.get_random_scan_delay_ms()
        self.auto_timer.start(delay)
        self.countdown_seconds = delay // 1000
        self.update_countdown_label()
        self.display_timer.start()

    def update_countdown_label(self):
        if self.current_auto_interval == 0: 
            self.display_timer.stop()
            return
        self.countdown_seconds = max(0, math.ceil(self.auto_timer.remainingTime() / 1000))
        self._refresh_auto_scan_button()
        if self.countdown_seconds == 0:
            self.display_timer.stop()

    def _flush_stream_updates(self, generation=None):
        timer = getattr(self, '_stream_render_timer', None)
        if timer is not None:
            timer.stop()
        pending = getattr(self, '_pending_stream_updates', None)
        if not pending:
            return
        self._pending_stream_updates = {}
        current_generation = int(getattr(self, 'scan_generation', 0))
        expected_generation = current_generation if generation is None else int(generation)
        if expected_generation != current_generation:
            return
        for (item_generation, _item_index), payload in pending.items():
            if int(item_generation) == current_generation:
                self.on_translation_stream_update(*payload)

    def _clear_stream_updates(self):
        timer = getattr(self, '_stream_render_timer', None)
        if timer is not None:
            timer.stop()
        pending = getattr(self, '_pending_stream_updates', None)
        if pending is not None:
            pending.clear()

    def on_translation_stream_update_for_generation(
        self, generation, index, partial_text, provider, x, y, w, h
    ):
        if getattr(self, "_shutdown_pending", False):
            return
        if int(generation) != self.scan_generation:
            return
        timer = getattr(self, '_stream_render_timer', None)
        if timer is None:
            self.on_translation_stream_update(index, partial_text, provider, x, y, w, h)
            return
        pending = getattr(self, '_pending_stream_updates', None)
        if pending is None:
            pending = {}
            self._pending_stream_updates = pending
        pending[(int(generation), int(index))] = (
            index, partial_text, provider, x, y, w, h
        )
        if not timer.isActive():
            timer.start(STREAM_RENDER_INTERVAL_MS)

    def on_translation_stream_update(self, index, partial_text, provider, x, y, w, h):
        if getattr(self, "overlay", None):
            self.overlay.update_translation_stream(index, partial_text, provider, x, y, w, h)

    def on_streaming_update(self, partial_results):
        """接收串流翻譯的中間結果，即時更新氣泡文字（打字機效果）"""
        if getattr(self, "_shutdown_pending", False) or not partial_results:
            return
        display_results = Controller._overlay_display_results(self, partial_results)
        if not self.overlay.bubbles:
            # 還沒建立氣泡時，先用 update_bubbles 建立框架
            self.overlay.set_render_context(
                self.scan_mode, self.region_render_mode, self.region_relief_offset_x,
                self.region_relief_offset_y, self.region_relief_font_pt, self.region_frame_opacity,
                self.selected_region,
            )
            self.overlay.update_bubbles(display_results)
            self.overlay.raise_()
        else:
            self.overlay.update_bubble_text_only(display_results)

    def on_scan_complete_for_generation(self, generation, results):
        if getattr(self, "_shutdown_pending", False) or int(generation) != self.scan_generation:
            return
        self._flush_stream_updates(generation)
        rate_limit_event = getattr(
            self, "_provider_rate_limited_generation", None
        )
        if rate_limit_event is None:
            legacy_google_event = getattr(
                self, "_google_rate_limited_generation", None
            )
            if legacy_google_event is not None:
                rate_limit_event = (
                    legacy_google_event[0],
                    "google",
                    legacy_google_event[1],
                )
        should_pause_auto = (
            rate_limit_event is not None
            and int(generation) == int(rate_limit_event[0])
            and getattr(self, "current_auto_interval", 0) > 0
        )
        rate_limit_provider = (
            str(rate_limit_event[1] or "google").strip().casefold()
            if should_pause_auto
            else "google"
        )
        self._provider_rate_limited_generation = None
        self._google_rate_limited_generation = None
        has_translation_success = (
            bool(rate_limit_event[2]) if should_pause_auto else True
        )
        if should_pause_auto and not has_translation_success:
            # The rate-limited scan has no translated caption to commit.
            # Keep both the previous subtitles and any visible partial stream.
            self.scan_in_progress = False
            if not self.cooldown_timer.isActive():
                self.reset_immediate_btn()
        else:
            self.on_scan_complete(results)
        if should_pause_auto and self.current_auto_interval > 0:
            pause_options = {
                "rate_limited": True,
                "preserve_last_scan_results": not has_translation_success,
            }
            if rate_limit_provider != "google":
                pause_options["rate_limit_provider"] = rate_limit_provider
            self.pause_auto_scan(**pause_options)

    def on_scan_provider_rate_limited_for_generation(
        self, generation, provider, had_translation_success
    ):
        normalized_provider = str(provider or "").strip().casefold()
        if (
            getattr(self, "_shutdown_pending", False)
            or int(generation) != self.scan_generation
            or normalized_provider != "google"
            or getattr(self, "current_auto_interval", 0) <= 0
        ):
            return
        self._provider_rate_limited_generation = (
            int(generation),
            normalized_provider,
            bool(had_translation_success),
        )
        self._google_rate_limit_cooldown_seconds = (
            google_cooldown_remaining_seconds()
        )
        self._google_rate_limited_generation = (
            (int(generation), bool(had_translation_success))
            if normalized_provider == "google"
            else None
        )

    def on_scan_screenshot_provider_rate_limited_for_generation(
        self, generation, provider, had_translation_success
    ):
        if (
            getattr(self, "_shutdown_pending", False)
            or int(generation) != self.scan_generation
            or str(provider or "").strip().casefold() != "openai"
            or getattr(self, "current_auto_interval", 0) <= 0
        ):
            return
        self._provider_rate_limited_generation = (
            int(generation),
            "openai",
            bool(had_translation_success),
        )
        self._google_rate_limited_generation = None

    def _set_visual_activity(self, active):
        if hasattr(self, "princess_avatar") and hasattr(self.princess_avatar, "set_active"):
            self.princess_avatar.set_active(active)
        if hasattr(self, "frame") and hasattr(self.frame, "set_active"):
            self.frame.set_active(active)
        if hasattr(self, "charge_bar") and hasattr(self.charge_bar, "set_scanning"):
            self.charge_bar.set_scanning(active)

    def on_scan_complete(self, results):
        if getattr(self, "_shutdown_pending", False):
            return
        self.scan_in_progress = False
        self._set_visual_activity(False)
        if not self.cooldown_timer.isActive():
            self.reset_immediate_btn()
        self.last_scan_results = list(results) if results else []
        self.overlay.set_render_context(
            self.scan_mode,
            self.region_render_mode,
            self.region_relief_offset_x,
            self.region_relief_offset_y,
            self.region_relief_font_pt,
            self.region_frame_opacity,
            self.selected_region,
        )
        self.overlay.update_bubbles(Controller._overlay_display_results(self, results))
        self.overlay.raise_()
        if self.current_auto_interval > 0:
            self.schedule_next_scan()

    def _advance_scan_generation(self, cancel_active=False, rearm_auto=False):
        self._clear_stream_updates()
        self.scan_generation = max(0, int(getattr(self, "scan_generation", 0))) + 1
        self._google_rate_limited_generation = None
        self._provider_rate_limited_generation = None
        self._google_rate_limit_cooldown_seconds = None
        worker = getattr(self, "worker", None)
        if worker is not None and hasattr(worker, "set_scan_generation"):
            worker.set_scan_generation(self.scan_generation)
        if cancel_active:
            self.scan_in_progress = False
            self._set_visual_activity(False)
            if hasattr(self, "cooldown_timer"):
                self.cooldown_timer.stop()
                self.reset_immediate_btn()
            if rearm_auto and getattr(self, "current_auto_interval", 0) > 0:
                self.schedule_next_scan()
        return self.scan_generation

    def stop_scan(self):
        self._cancel_pending_region_selection(restore_state=False)
        self._translate_selection_on_accept = False
        self._auto_scan_on_accept_interval = None
        self._advance_scan_generation(cancel_active=True)
        self.current_auto_interval = 0
        self._paused_auto_interval = 0
        self.last_scan_results = []
        self.auto_timer.stop()
        self.display_timer.stop()
        self.btn_30.setChecked(False)
        self._refresh_auto_scan_button()
        self._set_status_text("controller.status.auto_stopped", fallback="⏸ Auto stopped")
        self.overlay.clear_all()

    def trigger_scan_sequence(self):
        if getattr(self, "_shutdown_pending", False):
            return
        if self._open_required_provider_setup():
            return
        if self.scan_in_progress:
            return
        if (
            self._selected_translation_provider() == "local_gemma"
            and not self.worker._google_translation_fallback_allowed()
            and not self.worker.has_ai_text_provider()
        ):
            state = self._selected_local_runtime_state()
            if state == "failed":
                detail = self.local_vision_detail if self.local_multimodal_enabled else self.local_model_detail
                self._set_status_message(local_model_failure_message(detail, self.get_ui_language()))
            else:
                self._set_status_message({
                    "en": "Local Gemma is still warming up. Keeping subtitles intact—please translate again once ready. (*´∀`)",
                    "ja": "Local Gemma はウォームアップ中です。元の字幕を残していますので、準備完了後にもう一度翻訳を押してね (*´∀`)",
                }.get(self.get_ui_language(), "Local Gemma 還在準備中；等模型就緒後，請再按一次翻譯喔 (｡•́︿•̀｡)"))
            if self.current_auto_interval > 0:
                self.schedule_next_scan()
            return
        self.scan_in_progress = True
        self._set_visual_activity(True)
        self.auto_timer.stop()
        self.display_timer.stop()
        self._refresh_auto_scan_button()
        if not self.cooldown_timer.isActive():
            self.reset_immediate_btn()
        # 截圖隱身術已啟用，不需要在掃描時隱藏 UI，保留舊字幕達成無縫更新
        generation = self.scan_generation
        QTimer.singleShot(
            50,
            lambda generation=generation: self._emit_scan_signal(generation),
        )

    def _emit_scan_signal(self, generation=None):
        if getattr(self, "_shutdown_pending", False):
            return
        if getattr(self, "pending_translation_provider_id", None):
            return
        generation = self.scan_generation if generation is None else int(generation)
        if not self.scan_in_progress or generation != self.scan_generation:
            return
        self.worker.enqueue_scan_request(generation)
        self.request_scan.emit()

    def update_scan_status_for_generation(self, generation, message):
        if int(generation) != self.scan_generation:
            return
        self.update_status(message)

    def update_status(self, msg):
        if msg in {
            localization.tr("worker.status.exact_frame_cache", language)
            for language in localization.SUPPORTED_UI_LANGUAGES
        }:
            msg = self._tr("worker.status.exact_frame_cache").strip()
        self._set_status_message(msg)
        self.update_gemma_rate_indicator()

    def _local_vision_stopped_label(self):
        return {
            "en": "Vision stopped",
            "ja": "Vision を停止しました",
        }.get(self.get_ui_language(), "Vision 已停止")

    def update_gemma_rate_indicator(self):
        self._refresh_main_engine_summary()
        if not hasattr(self, "charge_bar") or not hasattr(self, "worker"):
            return
        if tuple(getattr(self, "provider_chain", ()) or ())[:1] == ("openai",):
            colors = build_charge_bar_colors(resolve_theme(self.theme_mode), "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(0, "Luna")
            return
        self.worker.prune_gemma_call_timestamps()
        if self.worker.has_multimodal_ai():
            selected_model = self.worker.normalize_gemma_model(self.worker.gemma_model)
            if self.worker.can_call_gemma(selected_model):
                self.worker.active_gemma_model = selected_model
            current_index = self.cmb_ai_model.findData(selected_model)
            current_label = self.cmb_ai_model.itemText(current_index) if current_index >= 0 else selected_model
            used = len(self.worker.gemma_call_timestamps.get(selected_model, []))
            limit = self.worker.get_gemma_model_call_limit(selected_model)
            progress = int(round((used / limit) * 100)) if limit else 0
            progress = max(0, min(100, progress))
            backup_model = self.worker.get_other_gemma_model(selected_model)
            backup_index = self.cmb_ai_model.findData(backup_model)
            backup_label = self.cmb_ai_model.itemText(backup_index) if backup_index >= 0 else backup_model
            backup_used = len(self.worker.gemma_call_timestamps.get(backup_model, []))
            backup_limit = self.worker.get_gemma_model_call_limit(backup_model)
            backup_ready = self.worker.gemma_auto_switch_enabled and used >= limit and backup_used < backup_limit
            theme = resolve_theme(self.theme_mode)
            if used >= limit and backup_ready:
                colors = build_charge_bar_colors(theme, "warning")
                self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
                self.charge_bar.set_progress(100, f"{current_label} {used}/{limit} -> {backup_label} {backup_used}/{backup_limit}")
                self._set_status_text(
                    "controller.status.ai_model_full_switch",
                    fallback="{current} is full; next run will switch to {backup}",
                    current=current_label,
                    backup=backup_label,
                )
                return
            if used >= limit:
                colors = build_charge_bar_colors(theme, "danger")
                self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
                self.charge_bar.set_progress(100, f"{current_label} {used}/{limit}")
                self._set_status_text(
                    "controller.status.ai_model_full_google",
                    fallback="{current} is full {limit}/{limit}; using Google for now",
                    current=current_label,
                    limit=limit,
                )
                return
            if used >= 10:
                colors = build_charge_bar_colors(theme, "warning")
            else:
                colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(progress, f"{current_label} {used}/{limit}")
        else:
            if self._selected_translation_provider() == "local_gemma":
                runtime_state = self._selected_local_runtime_state()
                if getattr(self, "local_multimodal_enabled", False) and runtime_state == "stopped":
                    colors = build_charge_bar_colors(resolve_theme(self.theme_mode), "off")
                    self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
                    self.charge_bar.set_progress(0, self._local_vision_stopped_label())
                    return
                if runtime_state in {"loading", "ready", "failed", "starting", "progress", "missing"}:
                    return
                colors = build_charge_bar_colors(resolve_theme(self.theme_mode), "off")
                self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
                self.charge_bar.set_progress(0, "Local Gemma3")
                return
            colors = build_charge_bar_colors(resolve_theme(self.theme_mode), "off")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(0, "Google")

    def hide_ui_for_scan(self):
        if getattr(self, "_shutdown_pending", False):
            return
        # 由於部分環境下截圖 API 仍可能無視 DisplayAffinity 拍到氣泡，
        # 在這裡做毫秒級的瞬間隱藏，截完圖立刻恢復。
        self.overlay.hide()
        QApplication.processEvents()

    def show_ui_after_scan(self):
        if getattr(self, "_shutdown_pending", False):
            return
        self.overlay.show()
        QApplication.processEvents()

    def toggle_theme(self):
        self.set_theme_mode("dark" if not self.is_dark_mode else "light")

    def set_theme_mode(self, theme_mode):
        theme = resolve_theme(theme_mode)
        self.theme_mode = theme.key
        self.is_dark_mode = theme.key != "light"
        self.update_frame_style()
        self.selection_overlay.set_theme_mode(theme.key)
        self.overlay.set_theme_mode(theme.key)
        self.region_frame.set_theme_mode(theme.key)
        if self.settings_window is not None:
            self.settings_window.update_theme(theme.key)
        self.refresh_overlay_from_last_results()
        self.schedule_save_settings()

    def update_frame_style(self):
        theme = resolve_theme(self.theme_mode)
        high = theme.key == "high_contrast"
        dark = theme.key == "dark"
        surface = "#121212" if high else ("#1C1D3B" if dark else "#F9F7FF")
        if hasattr(self.frame, "set_theme_key"):
            self.frame.set_theme_key(theme.key)
        self.frame.setStyleSheet(
            theme.window_qss(radius=18, border_width=2)
            + f"QFrame#translationRemote {{background:{surface};}}"
        )
        self.lbl_title.setStyleSheet(f"color: {theme.text}; font-weight: 800; background: transparent; border: none;")
        self.lbl_status.setStyleSheet(f"color: {theme.text}; background-color: {theme.card_bg}; border: 1px solid {theme.border}; border-radius: 6px;")
        self.input_api_key.setStyleSheet(f"background-color: {theme.card_bg}; color: {theme.text}; border: 1px solid {theme.border}; border-radius: 8px; padding: 6px;")
        self.cmb_ai_model.setStyleSheet(theme.combo_qss(radius=8))

        accent = theme.accent if high else ("#AD9AFF" if dark else "#7052D6")
        gold = theme.accent if high else ("#F2CA6B" if dark else "#D8AF56")
        soft_surface = (
            theme.control_bg if high
            else ("rgba(44, 43, 78, 210)" if dark else "rgba(255, 255, 255, 224)")
        )
        soft_hover = (
            theme.control_hover if high
            else ("rgba(62, 58, 106, 232)" if dark else "rgba(241, 236, 255, 246)")
        )
        soft_border = (
            theme.border if high
            else ("rgba(164, 146, 230, 108)" if dark else "rgba(146, 128, 216, 104)")
        )

        self.btn_now.set_theme_key(theme.key)
        self.charge_bar.set_theme_key(theme.key)
        self.cmb_scan_interval.setStyleSheet(
            theme.combo_qss(radius=10).replace("padding: 6px 8px 6px 10px;", "padding: 5px 4px 5px 8px;")
        )
        self.btn_ai_mode.setStyleSheet(theme.jelly_button_qss())

        settings_btn_bg = "transparent" if high else soft_surface
        self.btn_theme.setStyleSheet(
            f"QPushButton {{ background:{settings_btn_bg}; color:{theme.text}; border:1px solid {soft_border}; "
            f"border-radius:11px; padding:5px 11px; font-weight:700; }} "
            f"QPushButton:hover {{ background:{soft_hover}; border-color:{gold}; }} "
            f"QPushButton:focus {{ border:2px solid {theme.focus}; }}"
        )
        for button in (self.btn_min, self.btn_close):
            button.setText("")
            button.setIcon(chrome_icon("close" if button is self.btn_close else "minimize", theme.text))
            hover_tint = (
                theme.accent_soft if high
                else ("rgba(255, 86, 102, 70)" if button is self.btn_close else ("rgba(173, 154, 255, 42)" if dark else "rgba(114, 84, 220, 26)"))
            )
            button.setStyleSheet(
                f"QPushButton {{ background: transparent; color: {theme.subtext}; border: none; border-radius: 13px; }} "
                f"QPushButton:hover {{ background: {hover_tint}; color: {theme.text}; border-radius: 13px; }} "
                f"QPushButton:focus {{ border:2px solid {theme.focus}; border-radius:13px; }}"
            )
        self.princess_avatar.set_art(_resource_path("assets/bg_light.png" if theme.key == "light" else "assets/bg_dark.png"))
        self.princess_avatar.set_theme_key(theme.key)
        self.princess_avatar.setVisible(not high)

        accent_fg = "#FFFFFF" if theme.key == "light" else ("#121212" if high else "#16132B")
        main_control_style = (
            f"QPushButton {{background:{soft_surface}; color:{theme.text}; border:1px solid {soft_border}; "
            f"border-radius:10px; padding:5px 10px; font-weight:600;}}"
            f"QPushButton:hover {{background:{soft_hover}; border-color:{gold};}}"
            f"QPushButton:checked {{background:{accent}; color:{accent_fg}; border-color:{gold}; font-weight:700;}}"
            f"QPushButton:focus {{border:2px solid {theme.focus};}}"
            f"QPushButton:disabled {{background:{theme.control_disabled_bg}; color:{theme.control_disabled_fg};}}"
        )
        for button in (self.btn_30, self.btn_stop, self.btn_hotkey):
            button.setStyleSheet(main_control_style)

        segmented_checked_border = theme.accent if high else accent
        segmented_mode_style = (
            f"QPushButton {{background:{soft_surface}; color:{theme.text}; "
            f"border:1px solid {soft_border}; border-radius:10px; padding:5px 6px; font-weight:600;}}"
            f"QPushButton:hover {{background:{soft_hover}; border-color:{gold};}}"
            f"QPushButton:checked {{background:{theme.accent_soft}; color:{theme.text}; "
            f"border:1.5px solid {segmented_checked_border}; font-weight:700;}}"
            f"QPushButton:focus {{border:2px solid {theme.focus};}}"
            f"QPushButton:checked:focus {{background:{theme.accent_soft}; color:{theme.text}; "
            f"border:2px solid {theme.focus};}}"
            f"QPushButton:disabled {{background:{theme.control_disabled_bg}; "
            f"color:{theme.control_disabled_fg};}}"
        )
        for button in (self.btn_mode_full, self.btn_mode_region):
            button.setStyleSheet(segmented_mode_style)

        now_fg = "#121212" if high else "#FFFFFF"
        self.btn_now.set_theme_colors(
            accent, now_fg, accent, accent, accent, theme.control_disabled_bg, theme.control_disabled_fg
        )
        self.lbl_title.setStyleSheet(
            f"color:{theme.text}; font-size:19px; font-weight:800; letter-spacing:0.3px; background:transparent; border:none;"
        )
        status_pill_bg = (
            "#000000" if high
            else ("rgba(42, 34, 74, 185)" if dark else "rgba(255, 245, 232, 224)")
        )
        status_pill_border = (
            theme.border if high
            else ("rgba(242, 202, 107, 118)" if dark else "rgba(218, 174, 82, 128)")
        )
        self.lbl_status.setStyleSheet(
            f"color:{theme.text}; background:{status_pill_bg}; border:1px solid {status_pill_border}; "
            "border-radius:9px; padding:4px 10px; font-size:12px;"
        )
        hint_color = theme.text if high else ("#C5C2D7" if dark else "#615B72")
        self.lbl_scan_hint.setStyleSheet(f"color:{hint_color}; font-size:12px; background:transparent; border:none;")
        self.lbl_engine_summary.setStyleSheet(
            f"color:{self.charge_bar.text_color.name()}; font-size:12px; font-weight:600; background:transparent; border:none;"
        )
        self.lbl_engine_data.setStyleSheet(
            f"color:{hint_color}; font-size:11px; background:transparent; border:none; padding:2px 4px;"
        )
        self.btn_engine_details.setStyleSheet(
            f"QToolButton {{color:{theme.text}; background:{soft_surface}; border:1px solid {soft_border}; border-radius:10px;}}"
            f"QToolButton:hover, QToolButton:checked {{background:{soft_hover}; border-color:{gold};}}"
            f"QToolButton:focus {{border:2px solid {theme.focus};}}"
        )
        if hasattr(self.btn_engine_details, "set_chevron_color"):
            self.btn_engine_details.set_chevron_color(
                theme.text if high else ("#E2D8FF" if dark else "#4C3799"),
                high_contrast=high,
            )
        style_combo_chevrons(self, theme.text if high else ("#D4C6FF" if dark else "#5E46B8"))
        charge_colors = build_charge_bar_colors(theme, "normal")
        self.charge_bar.set_theme_colors(
            charge_colors["base_bg"],
            charge_colors["border_color"],
            charge_colors["fill_color"],
            charge_colors["text_color"],
        )
        if self.settings_window is not None:
            self.settings_window.update_theme(theme.key)
            self.settings_window.sync_from_controller()
        self.region_frame.set_theme_mode(theme.key)

    def _local_status_is_active(self, *, vision):
        worker = getattr(self, "worker", None)
        if worker is None:
            return True
        return (
            bool(getattr(worker, "use_gemma_translation", False))
            and getattr(worker, "gemma_model", "") in LOCAL_MODEL_IDS
            and tuple(getattr(self, "provider_chain", ()) or ())[:1] != ("openai",)
            and bool(getattr(self, "local_multimodal_enabled", False)) == vision
        )

    def on_local_model_status(self, state, detail=""):
        state = str(state or "failed")
        detail = str(detail or "")
        self.local_model_state = state
        self.local_model_detail = detail
        self._refresh_translation_provider_health()
        if not self._local_status_is_active(vision=False):
            return
        theme = resolve_theme(self.theme_mode)
        language = self.get_ui_language()

        if state == "progress":
            label = local_model_progress_message(
                detail, language, cpu_only=bool(getattr(self.worker, "local_multimodal_cpu_only", False))
            )
            try:
                progress = max(0, min(100, int(detail.split("|", 1)[0])))
            except (TypeError, ValueError):
                progress = 0
            colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(progress, label)
            self._set_status_message(label)
            return
        if state == "loading":
            colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            label = {
                "en": "Loading Local Gemma3",
                "ja": "Local Gemma3 を読み込み中",
            }.get(language, "Local Gemma3 載入中")
            self.charge_bar.set_indeterminate(True, label)
            self._set_status_message({
                "en": "Checking model assets and preparing local inference... (｡•ㅅ•｡)",
                "ja": "モデルファイルを確認し、ローカル推論を準備しています… (｡•ㅅ•｡)",
            }.get(language, "正在檢查本機模型並準備推論環境..."))
            return
        if state == "ready":
            colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(100, {
                "en": "Local Gemma3 is ready",
                "ja": "Local Gemma3 の準備ができました",
            }.get(language, "Local Gemma3 已就緒"))
            self._set_status_message({
                "en": "Local Gemma3 is ready for translation! (๑•̀ㅂ•́)و✧",
                "ja": "Local Gemma3 の準備が完了しました！いつでも翻訳できますよ (๑•̀ㅂ•́)و✧",
            }.get(language, "本機 Local Gemma3 已就緒"))
            return

        colors = build_charge_bar_colors(theme, "danger")
        self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
        if language == "ja":
            failed = "Local Gemma3 の読み込みに失敗しました"
        elif language == "en":
            failed = "Local Gemma3 failed to load"
        else:
            failed = "Local Gemma3 載入失敗"
        self._set_status_message(local_model_failure_message(detail, language))
        self.charge_bar.set_progress(0, failed)

    def on_local_vision_status(self, state, detail=""):
        state = str(state or "failed")
        detail = str(detail or "")
        self.local_vision_state = state
        self.local_vision_detail = detail
        self._refresh_translation_provider_health()
        if not self._local_status_is_active(vision=True):
            return
        theme = resolve_theme(self.theme_mode)
        lang = self.get_ui_language()
        english = lang == "en"
        japanese = lang == "ja"

        def localized(english_text, chinese_text, japanese_text):
            if english:
                return english_text
            if japanese:
                return japanese_text
            return chinese_text

        if state == "progress":
            try:
                progress_text, phase = detail.split("|", 1)
                progress = max(0, min(100, int(progress_text)))
            except (TypeError, ValueError):
                progress, phase = 0, "starting_server"
            phase_labels = {
                "checking_disk": localized("Checking disk space", "檢查磁碟空間", "ディスク容量を確認中"),
                "checking_assets": localized("Checking model files", "檢查模型檔案", "モデルファイルを確認中"),
                "downloading": localized("Downloading Gemma model", "下載 Gemma 模型", "Gemma モデルをダウンロード中"),
                "verifying": localized("Verifying model files", "驗證模型檔案", "モデルファイルを検証中"),
                "starting_server": localized("Starting embedded server", "啟動內嵌伺服器", "組み込みサーバーを起動中"),
                "loading_model": localized("Reading Gemma model", "讀取 Gemma 模型", "Gemma モデルを読み込み中"),
                "loading_tensors": localized("Loading model weights", "載入模型權重", "モデルの重みを読み込み中"),
                "initializing": localized("Initializing inference runtime and context", "初始化推論環境與上下文", "推論環境とコンテキストを初期化中"),
                "warming_up": localized("Warming up model", "模型暖身中", "モデルをウォームアップ中"),
                "model_loaded": localized("Model loaded, checking service", "模型已載入，確認服務中", "モデルを読み込みました。サービスを確認中"),
                "ready": localized("Model warm-up complete", "模型暖身完成囉！ (๑•̀ㅂ•́)و", "モデルのウォームアップが完了しました！ (๑•̀ㅂ•́)و"),
            }
            label = phase_labels.get(
                phase,
                localized("Loading Gemma Vision", "載入 Gemma Vision", "Gemma Vision を読み込み中"),
            )
            colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(progress, f"{label} {progress}%")
            suffix = "..." if progress < 100 else ""
            self._set_status_message(f"{label}{suffix} ({progress}%)" if progress < 100 else label)
            return

        if state == "starting":
            colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            label = localized("Loading Gemma Vision", "Gemma Vision 載入中", "Gemma Vision を読み込み中")
            self.charge_bar.set_indeterminate(True, label)
            self._set_status_message(
                localized("Preparing embedded multimodal engine... (｡•ㅅ•｡)", "正在準備內嵌多模態引擎，請稍候一下喔～ (｡•ㅅ•｡)", "組み込みマルチモーダルエンジンを準備中…少々お待ちくださいね (｡•ㅅ•｡)")
            )
            return
        if state == "ready":
            colors = build_charge_bar_colors(theme, "normal")
            self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])
            self.charge_bar.set_progress(100, localized("Gemma Vision ready", "Gemma Vision 已就緒", "Gemma Vision の準備ができました"))
            self._set_status_message(
                localized("Embedded Gemma Vision is ready! (๑•̀ㅂ•́)و✧", "內嵌 Gemma Vision 已就緒，隨時可以為主人辨識囉！ (๑•̀ㅂ•́)و✧", "組み込み Gemma Vision の準備が完了しました！いつでも使えますよ (๑•̀ㅂ•́)و✧")
            )
            return

        colors = build_charge_bar_colors(theme, "off" if state == "stopped" else "danger")
        self.charge_bar.set_theme_colors(colors["base_bg"], colors["border_color"], colors["fill_color"], colors["text_color"])

        if state == "missing":
            failure_kind = "runtime_missing" if "server" in detail.lower() or ".exe" in detail.lower() else "model_missing"
            if failure_kind == "runtime_missing":
                bar_text = localized("Vision runtime missing", "缺少 Vision 執行元件", "Vision ランタイムが見つかりません")
                status_text = localized("Embedded multimodal runtime files were not found. Please verify asset setup. (｡•́︿•̀｡)", "找不到內嵌多模態執行元件，請確認組件安裝完整喔 (｡•́︿•̀｡)", "組み込みマルチモーダルランタイムが見つかりません。導入状況をご確認くださいね (｡•́︿•̀｡)")
            else:
                bar_text = localized("Vision model missing", "缺少 Vision 模型", "Vision モデルが見つかりません")
                status_text = localized("Embedded multimodal model files were not found. Please verify model files. (｡•́︿•̀｡)", "找不到內嵌多模態模型檔案，請確認模型檔案是否存在喔 (｡•́︿•̀｡)", "組み込みマルチモーダルモデルが見つかりません。モデルファイルをご確認くださいね (｡•́︿•̀｡)")
            status_text += " — " + local_model_failure_message(failure_kind, lang)
        elif state == "stopped":
            bar_text = self._local_vision_stopped_label()
            status_text = localized("Embedded multimodal server stopped (・∀・)", "內嵌多模態伺服器已停止 (・∀・)", "組み込みマルチモーダルサーバーが停止しました (・∀・)")
        else:
            bar_text = localized("Gemma Vision failed", "Gemma Vision 啟動失敗", "Gemma Vision の起動に失敗しました")
            status_text = local_model_failure_message(detail, lang)

        self.charge_bar.set_progress(0, bar_text)
        self._set_status_message(status_text)

    def close_app(self):
        if getattr(self, "_close_app_started", False) or getattr(self, "_close_app_finished", False):
            return
        self._close_app_started = True
        google_saved = self._persist_pending_api_key()
        luna_saved = self._persist_pending_openai_api_key()
        if not (google_saved and luna_saved):
            choice = QMessageBox.question(
                self,
                self._tr("settings_save_failed"),
                self._tr("settings_save_failed_exit_prompt"),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if choice != QMessageBox.Yes:
                self._close_app_started = False
                return
        if not self.save_settings():
            self._set_status_text("settings_save_failed", fallback="Settings could not be saved")
            choice = QMessageBox.question(
                self,
                self._tr("settings_save_failed"),
                self._tr("settings_save_failed_exit_prompt"),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if choice != QMessageBox.Yes:
                self._close_app_started = False
                return
        self._shutdown_pending = True
        self._set_status_text(
            "controller.status.shutting_down",
            fallback="Waiting for background work to finish before closing...",
        )
        self.cancel_knowledge_research()
        # Stop admission first, then invalidate queued and active scan results.
        self._advance_scan_generation(cancel_active=True)
        self.current_auto_interval = 0
        for button_name in (
            "btn_now", "btn_hotkey", "btn_30", "btn_stop",
            "btn_mode_full", "btn_mode_region",
        ):
            button = getattr(self, button_name, None)
            if _qt_object_is_valid(button):
                button.setEnabled(False)
        for timer_name in (
            "auto_timer", "display_timer", "cooldown_timer",
            "cooldown_progress_timer", "gemma_rate_timer", "_stream_render_timer",
            "_hotkey_activation_timer",
        ):
            timer = getattr(self, timer_name, None)
            if timer is not None:
                timer.stop()
        if hasattr(self, 'hotkey_filter'):
            self.hotkey_filter.unregister_hotkey(self.winId())
            if QApplication.instance():
                QApplication.instance().removeNativeEventFilter(self.hotkey_filter)
        self._shutdown_remote_model_availability()
        thread = getattr(self, "ocr_thread", None)
        if not _qt_object_is_valid(thread):
            self._begin_shutdown_cleanup()
        elif thread.wait(0):
            self._begin_shutdown_cleanup()
        elif thread.isRunning():
            thread.quit()
        self._shutdown_poll_timer.start()
        self._poll_app_shutdown_threads()

    def _on_ocr_thread_finished(self):
        thread = getattr(self, "ocr_thread", None)
        if thread is not None and not thread.wait(0):
            return
        self._begin_shutdown_cleanup()

    def _begin_shutdown_cleanup(self):
        if getattr(self, "_shutdown_cleanup_started", False):
            return
        self._shutdown_cleanup_started = True
        thread = _ShutdownCleanupThread(
            getattr(self, "worker", None),
            getattr(self, "knowledge_build_worker", None),
        )
        self._shutdown_cleanup_thread = thread
        _ACTIVE_SHUTDOWN_THREADS.add(thread)
        thread.start()

    def _on_shutdown_cleanup_finished(self):
        thread = getattr(self, "_shutdown_cleanup_thread", None)
        if _qt_object_is_valid(thread) and not thread.wait(0):
            return
        if thread is not None:
            _ACTIVE_SHUTDOWN_THREADS.discard(thread)
        self._shutdown_cleanup_thread = None
        self._shutdown_cleanup_finished = True
        self._maybe_finish_app_shutdown()

    @Slot()
    def _poll_app_shutdown_threads(self):
        if not getattr(self, "_shutdown_pending", False):
            self._shutdown_poll_timer.stop()
            return

        ocr_thread = getattr(self, "ocr_thread", None)
        if (
            not getattr(self, "_shutdown_cleanup_started", False)
            and (not _qt_object_is_valid(ocr_thread) or ocr_thread.wait(0))
        ):
            self._begin_shutdown_cleanup()

        remote_thread = getattr(self, "_remote_model_shutdown_thread", None)
        if remote_thread is not None:
            self._on_remote_model_availability_shutdown_finished()
        elif not _qt_object_is_valid(getattr(self, "remote_model_availability_thread", None)):
            self._remote_model_shutdown_finished = True

        cleanup_thread = getattr(self, "_shutdown_cleanup_thread", None)
        if cleanup_thread is not None:
            self._on_shutdown_cleanup_finished()

        self._maybe_finish_app_shutdown()
        if getattr(self, "_close_app_finished", False):
            self._shutdown_poll_timer.stop()

    def _maybe_finish_app_shutdown(self):
        if (
            getattr(self, "_shutdown_cleanup_finished", False)
            and getattr(self, "_remote_model_shutdown_finished", False)
        ):
            self._finish_app_shutdown()

    def _finish_app_shutdown(self):
        if getattr(self, "_close_app_finished", False):
            return
        self._close_app_finished = True
        for name in ("settings_window", "region_frame", "selection_overlay", "overlay"):
            widget = getattr(self, name, None)
            if _qt_object_is_valid(widget):
                timer = getattr(widget, "timer", None)
                if _qt_object_is_valid(timer):
                    timer.stop()
                widget.close()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event):
        # Native close (Alt+F4 / taskbar) must take the same shutdown path.
        if getattr(self, "_close_app_finished", False):
            event.accept()
            return
        event.ignore()
        if not getattr(self, "_close_app_started", False):
            self.close_app()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.old_pos = event.globalPosition().toPoint()
    def mouseMoveEvent(self, event):
        if self.old_pos:
            delta = event.globalPosition().toPoint() - self.old_pos
            self.move(self.x()+delta.x(), self.y()+delta.y())
            self.old_pos = event.globalPosition().toPoint()
    def mouseReleaseEvent(self, event): self.old_pos = None
