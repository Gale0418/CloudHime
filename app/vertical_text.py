"""Small PySide6 helper for readable vertical comic text."""
from __future__ import annotations

from dataclasses import dataclass
import unicodedata
from typing import List, Optional, Tuple

from PySide6.QtCore import QPointF, QRectF, QTextBoundaryFinder, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter


MAX_GRAPHEMES = 20_000
_OPEN = set("([{｛〔〈《「『【〖〘〚（")
_CLOSE = set(")]｝〕〉》」』】〗〙〛）.,，。､、；;：:？！!?…‥—―")
_VERTICAL = {
    "，": "︐", ",": "︐", "。": "︒", ".": "︒", "、": "︑",
    "；": "︔", ";": "︔", "：": "︓", ":": "︓", "！": "︕",
    "!": "︕", "？": "︖", "?": "︖", "…": "︙", "‥": "︰",
    "—": "︱", "―": "︱", "-": "︱", "(": "︵", ")": "︶",
    "（": "︵", "）": "︶", "[": "﹇", "]": "﹈", "「": "﹁",
    "」": "﹂", "『": "﹃", "』": "﹄",
}


@dataclass(frozen=True)
class VerticalRun:
    """A drawable item; x/y are its top-left anchor in layout coordinates."""
    text: str
    x: float
    y: float
    kind: str = "glyph"  # glyph, tcy (1-2 digits), or rotate (Latin/number run)
    advance: float = 0.0
    draw_text: Optional[str] = None
    column_width: float = 0.0


@dataclass(frozen=True)
class VerticalLayout:
    glyphs: Tuple[VerticalRun, ...]
    runs: Tuple[VerticalRun, ...]
    width: float
    height: float
    fits: bool
    truncated: bool = False


def _graphemes(text: str) -> Tuple[List[str], bool]:
    """Split with Qt Unicode grapheme boundaries, with a hard work limit."""
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    result: List[str] = []
    encoded = text.encode("utf-16-le")
    start = 0
    finder.setPosition(0)
    while len(result) < MAX_GRAPHEMES:
        end = finder.toNextBoundary()
        if end < 0:
            break
        # QTextBoundaryFinder reports UTF-16 code units; Python indexes code points.
        result.append(encoded[start * 2:end * 2].decode("utf-16-le"))
        start = end
    return result, start * 2 < len(encoded)


def _is_cjk(char: str) -> bool:
    n = ord(char)
    return (0x2E80 <= n <= 0x9FFF or 0xF900 <= n <= 0xFAFF or
            0x20000 <= n <= 0x3134F or 0x3040 <= n <= 0x30FF or
            0x3100 <= n <= 0x312F)


def should_use_vertical(text: str, width: float, height: float, mode: str = "auto") -> bool:
    mode = str(mode or "auto").lower()
    if mode == "horizontal":
        return False
    if mode == "vertical":
        return bool(text)
    if mode != "auto" or not text or width <= 0 or height <= 0 or height < 1.25 * width:
        return False
    chars = [c for c in text if not c.isspace() and unicodedata.category(c)[0] not in "PMS"]
    if not chars:
        return False
    return sum(_is_cjk(c) for c in chars) / len(chars) >= 0.60


def layout_vertical_text(text: str, font: QFont, width: float, height: float) -> VerticalLayout:
    """Lay text top-to-bottom, columns right-to-left, reporting overflow via fits."""
    width, height = max(0.0, float(width)), max(0.0, float(height))
    if not text or width <= 0 or height <= 0:
        return VerticalLayout((), (), width, height, not bool(text))

    parts, truncated = _graphemes(text)
    metrics = QFontMetricsF(font)
    pad = max(1.0, metrics.height() * 0.12)
    cell = max(1.0, metrics.height() + 2.0 * pad,
               metrics.tightBoundingRect("漢").height() + 2.0 * pad)
    col_width = cell
    # Fallback fonts can render emoji graphemes much wider than a CJK cell.
    # Measure every source grapheme and its vertical punctuation form before
    # packing, so one wide ink run determines a safe shared column width.
    for grapheme in parts:
        painted = _VERTICAL.get(grapheme, grapheme)
        advance_x = max(0.0, metrics.horizontalAdvance(painted))
        ink = metrics.tightBoundingRect(painted)
        centered_ink_width = 2.0 * max(
            advance_x / 2.0,
            abs(ink.left() - advance_x / 2.0),
            abs(ink.right() - advance_x / 2.0),
        )
        cell = max(cell, metrics.height() + 2 * pad, ink.height() + 2 * pad)
        col_width = max(col_width, centered_ink_width + 2 * pad,
                        advance_x + 2 * pad)
    col_width = max(col_width, cell, metrics.horizontalAdvance("00") + 2 * pad)
    max_cols = int(width // col_width)
    # Keep computational and memory use bounded even for pathological dimensions.
    max_cols = min(max_cols, MAX_GRAPHEMES)
    items: List[Tuple[str, str, float, Optional[str]]] = []
    i = 0
    while i < len(parts):
        g = parts[i]
        if g in "\r\n":
            items.append((g, "newline", 0.0, None)); i += 1; continue
        # Keep contiguous Latin words / numbers together as one rotated run.
        if g and all((ord(c) < 128 and (c.isalnum() or c in "'’.-+%")) for c in g):
            j = i + 1
            while j < len(parts) and parts[j] and all(
                ord(c) < 128 and (c.isalnum() or c in "'’.-+%") for c in parts[j]
            ):
                j += 1
            word = "".join(parts[i:j])
            if word.isdigit() and len(word) <= 2:
                items.append((word, "tcy", cell, word))
            else:
                items.append((word, "rotate", max(cell, metrics.horizontalAdvance(word) + 2 * pad), word))
            i = j; continue
        mapped = _VERTICAL.get(g, g)
        items.append((g, "glyph", cell, mapped))
        i += 1

    runs: List[VerticalRun] = []
    col = 0
    y = 0.0
    consumed = 0
    for idx, (value, kind, advance, draw_text) in enumerate(items):
        if kind == "newline":
            col += 1; y = 0.0; continue
        # Do not end a column with opening punctuation or begin with closing punctuation.
        next_y = y + advance
        # An opening bracket needs room for at least one following glyph; move it
        # with that glyph instead of leaving it dangling at a column's foot.
        following_advance = items[idx + 1][2] if idx + 1 < len(items) and items[idx + 1][1] != "newline" else cell
        if kind == "glyph" and value in _OPEN:
            if y > 0 and y + advance + following_advance > height:
                col += 1; y = 0.0
            if advance + following_advance > height:
                # There is no room for this opener and its following glyph.
                break
        elif next_y > height and y > 0:
            col += 1; y = 0.0
        if (kind == "glyph" and value in _CLOSE and y == 0 and runs and idx > 0
                and items[idx - 1][1] != "newline"):
            # Keep closing punctuation with the previous glyph by moving that
            # glyph into this column; never overprint the previous column.
            prev = runs.pop()
            consumed -= 1
            y = 0.0
            if col >= max_cols or prev.advance + advance > height:
                runs.append(prev)
                consumed += 1
                break
            x = width - (col + 1) * col_width
            runs.append(VerticalRun(prev.text, x, y, prev.kind, prev.advance, prev.draw_text, col_width))
            consumed += 1
            y += prev.advance
        if col >= max_cols or y + advance > height:
            break
        x = width - (col + 1) * col_width
        runs.append(VerticalRun(value, x, y, kind, advance, draw_text, col_width))
        consumed += 1
        y += advance
    fits = not truncated and consumed == len([it for it in items if it[1] != "newline"])
    return VerticalLayout(tuple(runs), tuple(runs), width, height, fits, truncated)


def paint_layout(painter: QPainter, rect: QRectF, layout: VerticalLayout, font: QFont, color: QColor) -> None:
    """Paint a previously computed layout; painter state is restored afterward."""
    painter.save()
    painter.setFont(font)
    painter.setPen(color)
    # This is the final safety net for font-specific ink bounds: drawing can
    # never touch pixels outside the supplied bubble rectangle.
    painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
    try:
        for run in layout.runs:
            x, y = rect.x() + run.x, rect.y() + run.y
            if run.kind == "rotate":
                painter.save()
                painter.translate(x + run.column_width / 2.0, y + run.advance / 2.0)
                painter.rotate(90)
                fm = QFontMetricsF(font)
                text = run.draw_text or run.text
                painter.drawText(QPointF(-fm.horizontalAdvance(text) / 2.0,
                                         (fm.ascent() - fm.descent()) / 2.0), text)
                painter.restore()
            elif run.kind == "tcy":
                painter.drawText(QRectF(x, y, max(1.0, run.column_width), run.advance),
                                 Qt.AlignmentFlag.AlignCenter, run.draw_text or run.text)
            else:
                metrics = QFontMetricsF(font)
                text = run.draw_text or run.text
                text_advance = metrics.horizontalAdvance(text)
                baseline_x = x + (run.column_width - text_advance) / 2.0
                baseline_y = y + (run.advance - metrics.height()) / 2.0 + metrics.ascent()
                painter.drawText(QPointF(baseline_x, baseline_y), text)
    finally:
        painter.restore()


def paint_vertical_text(painter: QPainter, rect: QRectF, text: str, font: QFont, color: QColor) -> None:
    layout = layout_vertical_text(text, font, rect.width(), rect.height())
    paint_layout(painter, rect, layout, font, color)

