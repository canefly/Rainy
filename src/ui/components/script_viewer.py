import os
import re
import copy
from typing import List, Dict, Any, Optional
from PySide6.QtCore import Qt, Signal, QMimeData, QUrl, QTimer, QElapsedTimer, QRect, QRectF, QSizeF, QPoint, QPointF, QEvent, QPropertyAnimation
from PySide6.QtGui import (
    QDrag, QPixmap, QCursor, QColor, QPainter, QPen,
    QTextCursor, QTextFormat, QTextCharFormat, QTextBlockFormat,
    QTextBlockUserData, QFont, QKeySequence, QShortcut, QPalette,
    QAbstractTextDocumentLayout, QImage, QImageReader, QTextDocument, QPainterPath, QDesktopServices
)
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QFrame, QTextBrowser, QTextEdit, QAbstractScrollArea, QMenu, QApplication, QColorDialog
)
from qfluentwidgets import Slider, ComboBox, SmoothScrollDelegate, SmoothScrollBar
from ..theme import ThemeManager
from .widgets import GpuSmoothScroller, MiddleClickAutoScroller, get_display_frame_interval_ms, safe_copy_to_clipboard
from .link_embed_card import link_embed_controller
from .find_bar import FindBar
from ...core.timestamp_marks import parse_range, raw_key
from ...core.parser import build_raw_html, SCRIPT_IMAGE_MAX_WIDTH
from ...core.photo_censor import photo_censor, MANUAL_CENSOR, MANUAL_SAFE, MODEL_SIZE_DISPLAY


class ScriptBlockUserData(QTextBlockUserData):
    """Stores original .docx paragraph metadata on each QTextBlock for lossless 2-way editing."""
    def __init__(self, block_dict: Dict[str, Any]):
        super().__init__()
        self.block_id: Optional[int] = block_dict.get("id")
        self.is_header: bool = bool(block_dict.get("isHeader", False))
        self.header_level: Optional[int] = block_dict.get("headerLevel")
        self.images: List[str] = list(block_dict.get("images", []))
        self.orig_text: str = block_dict.get("text", "")
        self.orig_spans: List[Dict[str, Any]] = copy.deepcopy(block_dict.get("spans", []))
        self.formatting_modified: bool = False


_SCRIPT_PHOTO_LOAD_WIDTH = 720   # 2x the 360px display cap, so HiDPI stays crisp
_SCRIPT_PHOTO_CACHE: Dict[tuple, tuple] = {}   # (path, mtime) -> (image, image px per display px)
_SCRIPT_PHOTO_CACHE_MAX = 64
_PHOTO_EYE_SIZE = 26      # eye badge, in display px
_PHOTO_EYE_MARGIN = 8


def _load_script_photo_entry(path: str) -> Optional[tuple]:
    """Decodes a script photo at display resolution (cached), or None if unreadable."""
    try:
        key = (path, os.stat(path).st_mtime_ns)
    except OSError:
        return None
    cached = _SCRIPT_PHOTO_CACHE.get(key)
    if cached is not None:
        return cached
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and size.width() > _SCRIPT_PHOTO_LOAD_WIDTH:
        reader.setScaledSize(size.scaled(_SCRIPT_PHOTO_LOAD_WIDTH, 1_000_000, Qt.KeepAspectRatio))
    img = reader.read()
    if img.isNull():
        return None
    natural_w = size.width() if size.isValid() else img.width()
    display_w = max(1, min(natural_w, SCRIPT_IMAGE_MAX_WIDTH))
    entry = (img, img.width() / display_w)
    if len(_SCRIPT_PHOTO_CACHE) >= _SCRIPT_PHOTO_CACHE_MAX:
        _SCRIPT_PHOTO_CACHE.pop(next(iter(_SCRIPT_PHOTO_CACHE)))
    _SCRIPT_PHOTO_CACHE[key] = entry
    return entry


def _load_script_photo(path: str) -> Optional[QImage]:
    entry = _load_script_photo_entry(path)
    return entry[0] if entry else None


def _draw_photo_eye(painter: QPainter, img_w: int, k: float, crossed: bool):
    """Eye toggle badge in the photo's top-right corner (crossed out while the photo is hidden)."""
    size, margin = _PHOTO_EYE_SIZE * k, _PHOTO_EYE_MARGIN * k
    box = QRectF(img_w - margin - size, margin, size, size)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor(0, 0, 0, 150))
    painter.drawRoundedRect(box, 6 * k, 6 * k)

    cx, cy = box.center().x(), box.center().y()
    half_w, half_h = size * 0.32, size * 0.30
    lid = QPainterPath()
    lid.moveTo(cx - half_w, cy)
    lid.quadTo(cx, cy - half_h * 1.5, cx + half_w, cy)
    lid.quadTo(cx, cy + half_h * 1.5, cx - half_w, cy)
    pen = QPen(QColor("#ffffff"), 1.6 * k)
    pen.setCapStyle(Qt.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(lid)
    painter.setBrush(QColor("#ffffff"))
    painter.drawEllipse(QPointF(cx, cy), size * 0.10, size * 0.10)
    if crossed:
        painter.drawLine(QPointF(cx - half_w, cy + half_h * 1.1), QPointF(cx + half_w, cy - half_h * 1.1))


def _render_script_photo(path: str) -> Optional[QImage]:
    """The photo as the script shows it: blurred behind a warning when censored, plus the eye toggle."""
    entry = _load_script_photo_entry(path)
    if entry is None:
        return None
    img, k = entry
    hidden = photo_censor.is_hidden(path)
    w, h = img.width(), img.height()
    if hidden:
        tiny = img.scaled(max(1, w // 48), max(1, h // 48), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        out = tiny.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    else:
        out = img.copy()
    out = out.convertToFormat(QImage.Format_ARGB32_Premultiplied)

    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    if hidden:
        painter.fillRect(out.rect(), QColor(10, 10, 14, 165))
        if w / k >= 150 and h / k >= 70:
            title = "CHECKING PHOTO…" if photo_censor.is_pending(path) else "SENSITIVE CONTENT"
            font = QFont("Segoe UI")
            font.setBold(True)
            font.setPixelSize(max(1, round(14 * k)))
            painter.setFont(font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(QRectF(0, h / 2 - 22 * k, w, 22 * k), Qt.AlignHCenter | Qt.AlignBottom, title)
            font.setBold(False)
            font.setPixelSize(max(1, round(11 * k)))
            painter.setFont(font)
            painter.setPen(QColor(255, 255, 255, 190))
            painter.drawText(QRectF(0, h / 2 + 2 * k, w, 20 * k), Qt.AlignHCenter | Qt.AlignTop, "Click to view")
    _draw_photo_eye(painter, w, k, crossed=hidden)
    painter.end()
    return out


class ScriptSmoothScrollDelegate(SmoothScrollDelegate):
    """Custom smooth scroll delegate preserving Ctrl+Wheel zoom in Document Mode
    and fixing the QFluentWidgets track-click desync teleportation bug.
    """
    def __init__(self, parent: QAbstractScrollArea, useAni=True):
        super().__init__(parent, useAni=useAni)
        self._patch_scroll_bar(self.vScrollBar)
        self._patch_scroll_bar(self.hScrollBar)

        # Synchronize if parent scrollbars move by programmatic jumps or direct value changes
        if parent.verticalScrollBar():
            parent.verticalScrollBar().valueChanged.connect(self._on_parent_v_scrolled)
        if parent.horizontalScrollBar():
            parent.horizontalScrollBar().valueChanged.connect(self._on_parent_h_scrolled)

    def _patch_scroll_bar(self, bar):
        if not bar:
            return
        orig_release = bar.mouseReleaseEvent

        def patched_mouse_press(e):
            if hasattr(bar, "ani"):
                bar.ani.stop()
            # Call ScrollBar base implementation
            super(SmoothScrollBar, bar).mousePressEvent(e)
            if hasattr(bar, "ani") and bar.ani.state() == QPropertyAnimation.Running:
                target = bar.ani.endValue()
                if target is not None and hasattr(bar, "resetValue"):
                    bar.resetValue(int(target))
            elif hasattr(bar, "resetValue"):
                bar.resetValue(bar.value())

        def patched_mouse_release(e):
            orig_release(e)
            if hasattr(bar, "ani") and bar.ani.state() == QPropertyAnimation.Running:
                target = bar.ani.endValue()
                if target is not None and hasattr(bar, "resetValue"):
                    bar.resetValue(int(target))
            elif hasattr(bar, "resetValue"):
                bar.resetValue(bar.value())

        bar.mousePressEvent = patched_mouse_press
        bar.mouseReleaseEvent = patched_mouse_release
        if hasattr(bar, "ani"):
            bar.ani.finished.connect(lambda: bar.resetValue(bar.value()) if hasattr(bar, "resetValue") else None)

    def _on_parent_v_scrolled(self, val):
        if hasattr(self, "vScrollBar") and hasattr(self.vScrollBar, "resetValue"):
            if not (hasattr(self.vScrollBar, "ani") and self.vScrollBar.ani.state() == QPropertyAnimation.Running):
                self.vScrollBar.resetValue(val)

    def _on_parent_h_scrolled(self, val):
        if hasattr(self, "hScrollBar") and hasattr(self.hScrollBar, "resetValue"):
            if not (hasattr(self.hScrollBar, "ani") and self.hScrollBar.ani.state() == QPropertyAnimation.Running):
                self.hScrollBar.resetValue(val)

    def eventFilter(self, obj, e: QEvent):
        if e.type() == QEvent.Type.Wheel:
            if e.modifiers() & Qt.ControlModifier:
                return False
            # Always ensure internal __value matches actual or target position before wheel scroll is applied
            if hasattr(self, "vScrollBar") and hasattr(self.vScrollBar, "resetValue"):
                if hasattr(self.vScrollBar, "ani") and self.vScrollBar.ani.state() == QPropertyAnimation.Running:
                    target = self.vScrollBar.ani.endValue()
                    if target is not None:
                        self.vScrollBar.resetValue(int(target))
                else:
                    self.vScrollBar.resetValue(self.vScrollBar.value())

            if hasattr(self, "hScrollBar") and hasattr(self.hScrollBar, "resetValue"):
                if hasattr(self.hScrollBar, "ani") and self.hScrollBar.ani.state() == QPropertyAnimation.Running:
                    target = self.hScrollBar.ani.endValue()
                    if target is not None:
                        self.hScrollBar.resetValue(int(target))
                else:
                    self.hScrollBar.resetValue(self.hScrollBar.value())

        return super().eventFilter(obj, e)


class ScriptTextBrowser(QTextBrowser):
    """High-performance text browser supporting fluid Reading Mode, MS Word Print Layout Mode, and Direct Editing."""
    page_info_changed = Signal(int, int)       # (current_page, total_pages)
    zoom_step_requested = Signal(int)          # +10 or -10 from Ctrl+Wheel in Document Mode

    def __init__(self, parent=None):
        super().__init__(parent)
        self.delegate = ScriptSmoothScrollDelegate(self, useAni=True)
        self.viewport().setAttribute(Qt.WA_Hover, True)
        self.viewport().setMouseTracking(True)
        self._is_reflow_held = False
        self._held_width = -1
        self._view_mode = "reading"   # "reading" | "document"
        self._paper_theme = "dark"    # "dark" | "light"
        self._font_size = 14
        self._doc_zoom_pct = 100
        self._is_paginating = False
        self._page_count = 1
        self._current_page = 1
        self._page_gap = 24.0
        self._doc_selecting = False
        self._doc_sel_anchor = 0

        # Authentic 1:1 MS Word Geometry at 96 DPI:
        # US Letter: 8.5 x 11 in = 816 x 1056 px
        # Margins: 1.0 in left/right = 96 px -> Printable Width = 624 px
        # Margins: 1.0 in top/bottom = 96 px -> Printable Height = 704 px (Word body text)
        self._sheet_w = 816.0
        self._sheet_h = 1056.0
        self._margin_left = 96.0
        self._margin_right = 96.0
        self._margin_top = 96.0
        self._margin_bottom = 96.0
        self._printable_w = 624.0
        self._printable_h = 864.0
        self._page_geometry = {
            "width_pt": 612.0,
            "height_pt": 792.0,
            "margin_top_pt": 72.0,
            "margin_bottom_pt": 72.0,
            "margin_left_pt": 72.0,
            "margin_right_pt": 72.0,
        }
        self._hovered_anchor = None
        self._img_drag_path = ""
        self._img_drag_origin = QPoint()
        self._image_drag_active = False
        self._over_image = False
        self._photo_urls: Dict[str, QUrl] = {}
        photo_censor.photo_changed.connect(self.refresh_photo)
        photo_censor.all_photos_changed.connect(self.refresh_all_photos)
        if self.verticalScrollBar():
            self.verticalScrollBar().valueChanged.connect(self._on_scroll_value_changed)

    def set_page_layout(
        self,
        view_mode: str,
        paper_theme: str,
        page_geometry: Dict[str, float],
        font_size: int,
        doc_zoom_pct: int = 100
    ):
        self._view_mode = view_mode
        self._paper_theme = paper_theme
        if page_geometry:
            self._page_geometry = dict(page_geometry)
        self._font_size = font_size
        self._doc_zoom_pct = max(40, min(200, int(doc_zoom_pct)))
        self._apply_document_margins()
        if self.viewport():
            self.viewport().update()

    def set_zoom(self, pct: int):
        """Zero-reflow camera zoom: scales paper sheets graphically and anchors to current page."""
        pct = max(40, min(200, int(pct)))
        if pct == self._doc_zoom_pct:
            return

        # 1. Capture current focal point before changing zoom
        scroll_y = self.verticalScrollBar().value() if self.verticalScrollBar() else 0
        vp_h = self.viewport().height() if self.viewport() else 600
        old_scale = self._doc_zoom_pct / 100.0
        old_stride = (self._sheet_h + self._page_gap) * old_scale
        old_center = scroll_y + (vp_h * 0.4)
        focal_page = max(0, int(old_center // max(1.0, old_stride)))
        focal_ratio = (old_center % max(1.0, old_stride)) / max(1.0, old_stride)

        # 2. Update zoom percentage (ZERO REFLOW: document layout is untouched!)
        self._doc_zoom_pct = pct
        self._update_scroll_ranges()

        # 3. Restore focal point to keep the viewed page anchored
        new_scale = pct / 100.0
        new_stride = (self._sheet_h + self._page_gap) * new_scale
        new_center = focal_page * new_stride + focal_ratio * new_stride
        new_scroll_y = int(new_center - (vp_h * 0.4))
        if self.verticalScrollBar():
            self.verticalScrollBar().setValue(max(0, min(self.verticalScrollBar().maximum(), new_scroll_y)))

        self._update_current_page_from_scroll()
        if self.viewport():
            self.viewport().update()

    def _apply_document_margins(self):
        doc = self.document()
        if not doc or not doc.rootFrame() or self._is_paginating:
            return
        vp_w = self.viewport().width() if self.viewport() else self.width()
        if vp_w <= 0:
            vp_w = 560

        self._is_paginating = True
        was_undo = doc.isUndoRedoEnabled()
        doc.setUndoRedoEnabled(False)
        try:
            root_fmt = doc.rootFrame().frameFormat()
            if self._view_mode != "document":
                self.setLineWrapMode(QTextEdit.WidgetWidth)
                root_fmt.setLeftMargin(0)
                root_fmt.setRightMargin(16)
                root_fmt.setTopMargin(0)
                root_fmt.setBottomMargin(0)
                doc.rootFrame().setFrameFormat(root_fmt)
                doc.setPageSize(QSizeF(vp_w, -1))
                self._page_count = 1
                self._current_page = 1
                return

            self.setLineWrapMode(QTextEdit.FixedPixelWidth)

            # Convert DOCX point geometry to 96 DPI pixel geometry
            dpi_factor = 96.0 / 72.0
            w_pt = float(self._page_geometry.get("width_pt", 612.0))
            h_pt = float(self._page_geometry.get("height_pt", 792.0))
            ml_pt = float(self._page_geometry.get("margin_left_pt", 72.0))
            mr_pt = float(self._page_geometry.get("margin_right_pt", 72.0))
            mt_pt = float(self._page_geometry.get("margin_top_pt", 72.0))
            mb_pt = float(self._page_geometry.get("margin_bottom_pt", 72.0))

            self._sheet_w = w_pt * dpi_factor
            self._sheet_h = h_pt * dpi_factor
            self._margin_left = ml_pt * dpi_factor
            self._margin_right = mr_pt * dpi_factor
            self._margin_top = mt_pt * dpi_factor
            self._margin_bottom = mb_pt * dpi_factor
            self._printable_w = max(200.0, (w_pt - ml_pt - mr_pt) * dpi_factor)
            self._printable_h = max(300.0, (h_pt - mt_pt - mb_pt) * dpi_factor)
            self._page_gap = 24.0

            # Document Mode layout is FIXED at 11.0 pt Arial (authentic MS Word base font)
            doc_font = doc.defaultFont()
            doc_font.setFamily("Arial")
            doc_font.setPointSizeF(11.0)
            doc.setDefaultFont(doc_font)

            doc.setDocumentMargin(0)
            root_fmt.setLeftMargin(0)
            root_fmt.setRightMargin(0)
            root_fmt.setTopMargin(0)
            root_fmt.setBottomMargin(0)
            doc.rootFrame().setFrameFormat(root_fmt)

            self.setLineWrapColumnOrWidth(int(self._printable_w))
            doc.setPageSize(QSizeF(self._printable_w, self._printable_h))
            self._page_count = max(1, doc.pageCount())

            self._update_scroll_ranges()
            self._update_current_page_from_scroll()
        finally:
            doc.setUndoRedoEnabled(was_undo)
            self._is_paginating = False

    def _update_scroll_ranges(self):
        if self._view_mode != "document":
            return
        scale = self._doc_zoom_pct / 100.0
        scaled_w = self._sheet_w * scale
        scaled_h = self._sheet_h * scale
        gap = self._page_gap * scale
        total_h = self._page_count * (scaled_h + gap) + gap

        vp_w = self.viewport().width() if self.viewport() else self.width()
        vp_h = self.viewport().height() if self.viewport() else self.height()

        if self.verticalScrollBar():
            self.verticalScrollBar().setRange(0, max(0, int(total_h - vp_h)))
            self.verticalScrollBar().setPageStep(max(10, vp_h))

        if self.horizontalScrollBar():
            h_excess = max(0, int((scaled_w + 48) - vp_w))
            self.horizontalScrollBar().setRange(0, h_excess)
            self.horizontalScrollBar().setPageStep(max(10, vp_w))

    def _on_scroll_value_changed(self, val):
        self._update_current_page_from_scroll()
        if self._view_mode == "document" and self.viewport():
            self.viewport().update()

    def _update_current_page_from_scroll(self):
        if self._view_mode != "document":
            return
        scale = self._doc_zoom_pct / 100.0
        stride = (self._sheet_h + self._page_gap) * scale
        scroll_y = self.verticalScrollBar().value() if self.verticalScrollBar() else 0
        vp_h = self.viewport().height() if self.viewport() else self.height()
        focal_y = scroll_y + (vp_h * 0.38)
        cur_page = int(focal_y // max(1.0, stride)) + 1
        cur_page = max(1, min(self._page_count, cur_page))
        cur_info = (cur_page, self._page_count)
        if getattr(self, "_last_emitted_page_info", None) != cur_info:
            self._current_page = cur_page
            self._last_emitted_page_info = cur_info
            self.page_info_changed.emit(self._current_page, self._page_count)

    def set_reflow_held(self, hold: bool):
        if self._is_reflow_held == hold:
            return
        self._is_reflow_held = hold
        if hold:
            vp_w = self.viewport().width() if self.viewport() else self.width()
            self._held_width = max(100, vp_w)
        else:
            self._held_width = -1
            if self.viewport():
                target_w = self.viewport().width()
                if target_w > 0:
                    self._apply_document_margins()
                    self.document().setTextWidth(target_w)
                    self.viewport().update()

    def resizeEvent(self, event):
        if self._is_reflow_held and self._held_width > 0:
            QAbstractScrollArea.resizeEvent(self, event)
            return
        super().resizeEvent(event)
        if not getattr(self.parent(), "_updating_programmatically", False):
            if self._view_mode == "document":
                self._update_scroll_ranges()
                self._update_current_page_from_scroll()
            else:
                self._apply_document_margins()

    def wheelEvent(self, event):
        if self._view_mode == "document" and (event.modifiers() & Qt.ControlModifier):
            delta = event.angleDelta().y()
            if delta != 0:
                self.zoom_step_requested.emit(10 if delta > 0 else -10)
                event.accept()
                return
        super().wheelEvent(event)

    def _map_viewport_to_doc_coords(self, vp_pos, clamp: bool = False):
        """Maps viewport mouse position to 1:1 document coordinates for link clicking and text selection in Document Mode."""
        scale = self._doc_zoom_pct / 100.0
        scaled_w = self._sheet_w * scale
        scaled_h = self._sheet_h * scale
        gap = self._page_gap * scale
        stride = scaled_h + gap

        scroll_y = self.verticalScrollBar().value() if self.verticalScrollBar() else 0
        scroll_x = self.horizontalScrollBar().value() if self.horizontalScrollBar() else 0
        vp_w = self.viewport().width() if self.viewport() else self.width()
        sheet_x = max(24.0, (vp_w - scaled_w) / 2.0) - scroll_x

        pos_x = vp_pos.x()
        pos_y = vp_pos.y()

        canvas_y = pos_y + scroll_y
        p_idx = int(canvas_y // max(1.0, stride))

        if clamp:
            p_idx = max(0, min(self._page_count - 1, p_idx))
            page_top = gap + p_idx * stride
            text_left = sheet_x + self._margin_left * scale
            text_top = page_top - scroll_y + self._margin_top * scale
            doc_x = max(0.0, min(self._printable_w, (pos_x - text_left) / scale))
            in_page_y = max(0.0, min(self._printable_h, (pos_y - text_top) / scale))
            doc_y = in_page_y + (p_idx * self._printable_h)
            return p_idx, QPointF(doc_x, doc_y)

        if 0 <= p_idx < self._page_count:
            page_top = gap + p_idx * stride
            if page_top <= canvas_y <= page_top + scaled_h:
                if sheet_x <= pos_x <= sheet_x + scaled_w:
                    text_left = sheet_x + self._margin_left * scale
                    text_top = page_top - scroll_y + self._margin_top * scale
                    doc_x = (pos_x - text_left) / scale
                    doc_y = (pos_y - text_top) / scale + (p_idx * self._printable_h)
                    return p_idx, QPointF(doc_x, doc_y)
        return None, None

    def _handle_anchor_hover(self, anchor: Optional[str], vp_pos: QPoint):
        viewer = self.parent()
        resolved_url = ""
        if anchor:
            if hasattr(viewer, "resolve_link_for_anchor"):
                resolved_url = viewer.resolve_link_for_anchor(anchor)
            elif anchor.startswith(("http://", "https://")):
                resolved_url = anchor

        if resolved_url:
            self.setToolTip("")
            global_pt = self.viewport().mapToGlobal(vp_pos) if self.viewport() else self.mapToGlobal(vp_pos)
            anchor_rect = QRect(global_pt.x() - 12, global_pt.y() - 10, 24, 24)
            link_embed_controller.schedule_show(resolved_url, anchor_rect)
        else:
            link_embed_controller.schedule_hide()
            self.setToolTip(anchor or "")

    def _check_doc_selection_autoscroll(self, vp_y: int):
        if not getattr(self, "_doc_selecting", False):
            return
        sb = self.verticalScrollBar()
        if not sb:
            return
        vp_h = self.viewport().height() if self.viewport() else 600
        margin = 32
        scroll_speed = 22
        if vp_y < margin:
            sb.setValue(max(0, sb.value() - scroll_speed))
        elif vp_y > vp_h - margin:
            sb.setValue(min(sb.maximum(), sb.value() + scroll_speed))

    def loadResource(self, rtype, url):
        # Footage photos can be huge; hand the document a downscaled copy while the <img>
        # keeps pointing at the original file (which is what gets dragged out).
        if rtype == QTextDocument.ImageResource and url.isLocalFile():
            path = url.toLocalFile()
            img = _render_script_photo(path)
            if img is not None:
                self._photo_urls[os.path.normcase(os.path.abspath(path))] = QUrl(url)
                return img
        return super().loadResource(rtype, url)

    def refresh_photo(self, path: str):
        """Re-renders one photo in place (censor state changed) without reflowing the script."""
        url = self._photo_urls.get(os.path.normcase(os.path.abspath(path)))
        if url is None:
            return
        img = _render_script_photo(url.toLocalFile())
        if img is None:
            return
        doc = self.document()
        doc.addResource(QTextDocument.ImageResource, url, img)
        doc.markContentsDirty(0, doc.characterCount())
        self.viewport().update()

    def reset_photo_resources(self):
        """Drops photos pinned by refresh_photo so the next render loads them fresh."""
        doc = self.document()
        for url in self._photo_urls.values():
            doc.addResource(QTextDocument.ImageResource, url, None)
        self._photo_urls.clear()

    def refresh_all_photos(self):
        for url in list(self._photo_urls.values()):
            self.refresh_photo(url.toLocalFile())

    # --- Script photos: drag them out as real files, eye toggle in the corner ---
    def _photo_hit(self, vp_pos) -> tuple:
        """(local file path, is_on_eye_badge) for the photo under a viewport position, else ('', False)."""
        if self._view_mode == "document":
            _, doc_pt = self._map_viewport_to_doc_coords(QPointF(vp_pos), clamp=False)
        else:
            doc_pt = QPointF(
                vp_pos.x() + self.horizontalScrollBar().value(),
                vp_pos.y() + self.verticalScrollBar().value(),
            )
        if doc_pt is None:
            return "", False
        doc = self.document()
        layout = doc.documentLayout()
        name = layout.imageAt(doc_pt)
        if not name:
            return "", False
        url = QUrl(name)
        path = url.toLocalFile() if url.isLocalFile() else name
        if not os.path.isfile(path):
            return "", False
        path = os.path.abspath(path)

        # Locate the image's rect to tell whether the press landed on its corner eye badge.
        on_eye = False
        pos = layout.hitTest(doc_pt, Qt.FuzzyHit)
        for cand in (pos, pos - 1):
            if cand < 0 or doc.characterAt(cand) != '￼':
                continue
            block = doc.findBlock(cand)
            rel = cand - block.position()
            line = block.layout().lineForTextPosition(rel)
            if not line.isValid():
                continue
            origin = layout.blockBoundingRect(block).topLeft()
            x0, _ = line.cursorToX(rel)
            x1, _ = line.cursorToX(rel + 1)
            if not (origin.x() + x0 <= doc_pt.x() <= origin.x() + x1):
                continue
            zone = _PHOTO_EYE_SIZE + 2 * _PHOTO_EYE_MARGIN
            on_eye = (
                doc_pt.x() >= origin.x() + x1 - zone
                and doc_pt.y() <= origin.y() + line.y() + zone
            )
            break
        return path, on_eye

    def _image_file_at(self, vp_pos) -> str:
        """Local file path of the photo under a viewport position, or ''."""
        return self._photo_hit(vp_pos)[0]

    @staticmethod
    def _image_drag_mime(image_path: str) -> QMimeData:
        mime_data = QMimeData()
        mime_data.setUrls([QUrl.fromLocalFile(image_path)])
        return mime_data

    def _start_image_drag(self):
        image_path, self._img_drag_path = self._img_drag_path, ""
        if not image_path:
            return
        drag = QDrag(self)
        drag.setMimeData(self._image_drag_mime(image_path))
        pix = QPixmap(image_path)
        if not pix.isNull():
            drag.setPixmap(pix.scaled(120, 90, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self._image_drag_active = True
        try:
            drag.exec(Qt.CopyAction)
        finally:
            self._image_drag_active = False

    def canInsertFromMimeData(self, source):
        # Don't let a photo dragged out of the script drop back in as a file-URL string.
        if self._image_drag_active:
            return False
        return super().canInsertFromMimeData(source)

    def mouseMoveEvent(self, event):
        pos_pt = event.pos()
        if self._img_drag_path and (event.buttons() & Qt.LeftButton):
            if (pos_pt - self._img_drag_origin).manhattanLength() >= QApplication.startDragDistance():
                self._start_image_drag()
            return
        hover_path, hover_eye = ("", False) if event.buttons() else self._photo_hit(event.position())
        if hover_path:
            if self._hovered_anchor is not None:
                self._hovered_anchor = None
                self._handle_anchor_hover(None, pos_pt)
            self._over_image = True
            clickable = hover_eye or photo_censor.is_hidden(hover_path)
            self.viewport().setCursor(QCursor(Qt.PointingHandCursor if clickable else Qt.OpenHandCursor))
            return
        if self._over_image:
            self._over_image = False
            self.viewport().setCursor(QCursor(Qt.IBeamCursor))

        if self._view_mode == "document":
            p = event.position() if hasattr(event, "position") else pos_pt
            if getattr(self, "_doc_selecting", False) and (event.buttons() & Qt.LeftButton):
                self._check_doc_selection_autoscroll(pos_pt.y())
                p_idx, doc_pt = self._map_viewport_to_doc_coords(p, clamp=True)
                if doc_pt is not None:
                    pos = self.document().documentLayout().hitTest(doc_pt, Qt.FuzzyHit)
                    if pos >= 0:
                        cursor = self.textCursor()
                        cursor.setPosition(self._doc_sel_anchor, QTextCursor.MoveAnchor)
                        cursor.setPosition(pos, QTextCursor.KeepAnchor)
                        self.setTextCursor(cursor)
                        if self.viewport():
                            self.viewport().update()
                return

            p_idx, doc_pt = self._map_viewport_to_doc_coords(p, clamp=False)
            if doc_pt is not None:
                anchor = self.document().documentLayout().anchorAt(doc_pt)
                if anchor:
                    if anchor != self._hovered_anchor:
                        self._hovered_anchor = anchor
                        self.viewport().setCursor(QCursor(Qt.PointingHandCursor))
                    self._handle_anchor_hover(anchor, pos_pt)
                    return
                # Hovering over document text in page: show text selection I-beam cursor
                if self._hovered_anchor is not None:
                    self._hovered_anchor = None
                    self._handle_anchor_hover(None, pos_pt)
                self.viewport().setCursor(QCursor(Qt.IBeamCursor))
                return

            if self._hovered_anchor is not None:
                self._hovered_anchor = None
                self._handle_anchor_hover(None, pos_pt)
            self.viewport().setCursor(QCursor(Qt.ArrowCursor))
            return

        anchor = self.anchorAt(pos_pt)
        if anchor:
            if anchor != self._hovered_anchor:
                self._hovered_anchor = anchor
            self._handle_anchor_hover(anchor, pos_pt)
        elif self._hovered_anchor is not None:
            self._hovered_anchor = None
            self._handle_anchor_hover(None, pos_pt)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        if self._hovered_anchor is not None:
            self._hovered_anchor = None
            self.setToolTip("")
        link_embed_controller.schedule_hide()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            image_path, on_eye = self._photo_hit(event.position())
            if image_path and on_eye:
                photo_censor.toggle_hidden(image_path)
                event.accept()
                return
            if image_path:
                # Arm a file drag; consumed so it doesn't start a text selection.
                self._img_drag_path = image_path
                self._img_drag_origin = event.pos()
                event.accept()
                return

        if self._view_mode == "document" and event.button() == Qt.LeftButton:
            p = event.position() if hasattr(event, "position") else event.pos()
            p_idx, doc_pt = self._map_viewport_to_doc_coords(p, clamp=False)
            if doc_pt is not None:
                anchor = self.document().documentLayout().anchorAt(doc_pt)
                if anchor:
                    self.anchorClicked.emit(QUrl(anchor))
                    event.accept()
                    return

            # Start text selection / cursor positioning in document mode
            p_idx_c, doc_pt_c = self._map_viewport_to_doc_coords(p, clamp=True)
            if doc_pt_c is not None:
                pos = self.document().documentLayout().hitTest(doc_pt_c, Qt.FuzzyHit)
                if pos >= 0:
                    self._doc_selecting = True
                    self._doc_sel_anchor = pos
                    cursor = self.textCursor()
                    if event.modifiers() & Qt.ShiftModifier:
                        cursor.setPosition(pos, QTextCursor.KeepAnchor)
                    else:
                        cursor.setPosition(pos, QTextCursor.MoveAnchor)
                    self.setTextCursor(cursor)
                    self.setFocus(Qt.MouseFocusReason)
                    if self.viewport():
                        self.viewport().update()
                    event.accept()
                    return

        elif not self.isReadOnly() and event.button() == Qt.LeftButton and (event.modifiers() & Qt.ControlModifier):
            href = self.anchorAt(event.pos())
            if href:
                self.anchorClicked.emit(QUrl(href))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self._view_mode == "document" and event.button() == Qt.LeftButton:
            p = event.position() if hasattr(event, "position") else event.pos()
            p_idx, doc_pt = self._map_viewport_to_doc_coords(p, clamp=True)
            if doc_pt is not None:
                pos = self.document().documentLayout().hitTest(doc_pt, Qt.FuzzyHit)
                if pos >= 0:
                    cursor = self.textCursor()
                    cursor.setPosition(pos)
                    cursor.select(QTextCursor.WordUnderCursor)
                    self.setTextCursor(cursor)
                    self.setFocus(Qt.MouseFocusReason)
                    if self.viewport():
                        self.viewport().update()
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    def mouseReleaseEvent(self, event):
        if self._img_drag_path:
            clicked_path, self._img_drag_path = self._img_drag_path, ""
            # A plain click (no drag) on a censored photo reveals it.
            if photo_censor.is_hidden(clicked_path):
                photo_censor.toggle_hidden(clicked_path)
            event.accept()
            return
        if self._view_mode == "document":
            self._doc_selecting = False
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.matches(QKeySequence.Copy) or (event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_C):
            viewer = self.parent()
            if hasattr(viewer, "copy_selection"):
                viewer.copy_selection()
            else:
                self.copy()
            event.accept()
            return
        if event.matches(QKeySequence.SelectAll) or (event.modifiers() == Qt.ControlModifier and event.key() == Qt.Key_A):
            self.selectAll()
            if self._view_mode == "document" and self.viewport():
                self.viewport().update()
            event.accept()
            return
        if event.key() == Qt.Key_Escape:
            cursor = self.textCursor()
            if cursor.hasSelection():
                cursor.clearSelection()
                self.setTextCursor(cursor)
                if self.viewport():
                    self.viewport().update()
                event.accept()
                return
        super().keyPressEvent(event)
        if self._view_mode == "document" and self.viewport():
            self.viewport().update()

    def paintEvent(self, event):
        if self._view_mode != "document":
            super().paintEvent(event)
            return

        if not self.viewport():
            return

        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        vp_rect = self.viewport().rect()
        vp_w = vp_rect.width()
        vp_h = vp_rect.height()

        pal = ThemeManager.get_palette()

        # Canvas backdrop behind pages (match outer card surface grey)
        canvas_bg = QColor(pal["surface"])
        if self._paper_theme == "light":
            paper_bg = QColor("#ffffff")
            paper_border = QColor(148, 163, 184, 180)
            shadow_col = QColor(0, 0, 0, 75)
            crop_col = QColor(148, 163, 184, 140)
        else:
            paper_bg = QColor("#141720")
            paper_border = QColor(255, 255, 255, 35)
            shadow_col = QColor(0, 0, 0, 95)
            crop_col = QColor(255, 255, 255, 45)

        painter.fillRect(vp_rect, canvas_bg)

        scale = self._doc_zoom_pct / 100.0
        scaled_w = self._sheet_w * scale
        scaled_h = self._sheet_h * scale
        gap = self._page_gap * scale
        stride = scaled_h + gap

        scroll_y = self.verticalScrollBar().value() if self.verticalScrollBar() else 0
        scroll_x = self.horizontalScrollBar().value() if self.horizontalScrollBar() else 0
        sheet_x = max(24.0, (vp_w - scaled_w) / 2.0) - scroll_x

        crop_len = max(6.0, 9.0 * scale)

        for p_idx in range(self._page_count):
            page_top = gap + p_idx * stride - scroll_y
            if page_top + scaled_h < -20 or page_top > vp_h + 20:
                continue

            sheet_rect = QRectF(sheet_x, page_top, scaled_w, scaled_h)

            # 1. Page Drop Shadow
            shadow_rect = sheet_rect.adjusted(2, 4, 4, 6)
            painter.setPen(Qt.NoPen)
            painter.setBrush(shadow_col)
            painter.drawRoundedRect(shadow_rect, 3, 3)

            # 2. Page Sheet Surface
            painter.setPen(QPen(paper_border, 1.0))
            painter.setBrush(paper_bg)
            painter.drawRoundedRect(sheet_rect, 2, 2)

            # 3. Four-Corner Margin Crop Marks
            tl_x = sheet_x + self._margin_left * scale
            tr_x = sheet_x + scaled_w - self._margin_right * scale
            top_y = page_top + self._margin_top * scale
            bot_y = page_top + self._margin_top * scale + self._printable_h * scale

            painter.setPen(QPen(crop_col, 1.0))
            painter.drawLine(tl_x - crop_len, top_y, tl_x, top_y)
            painter.drawLine(tl_x, top_y - crop_len, tl_x, top_y)
            painter.drawLine(tr_x, top_y, tr_x + crop_len, top_y)
            painter.drawLine(tr_x, top_y - crop_len, tr_x, top_y)
            painter.drawLine(tl_x - crop_len, bot_y, tl_x, bot_y)
            painter.drawLine(tl_x, bot_y, tl_x, bot_y + crop_len)
            painter.drawLine(tr_x, bot_y, tr_x + crop_len, bot_y)
            painter.drawLine(tr_x, bot_y, tr_x, bot_y + crop_len)

            # 4. Text Rendering with C++ Painter Scaling (ZERO REFLOW)
            text_x = sheet_x + self._margin_left * scale
            text_y = page_top + self._margin_top * scale

            painter.save()
            painter.setClipRect(QRectF(text_x, text_y, self._printable_w * scale, self._printable_h * scale))
            painter.translate(text_x, text_y)
            painter.scale(scale, scale)

            clip_rect = QRectF(0, p_idx * self._printable_h, self._printable_w, self._printable_h)
            painter.translate(0, -p_idx * self._printable_h)

            ctx = QAbstractTextDocumentLayout.PaintContext()
            ctx.clip = clip_rect
            text_col = QColor("#0f172a") if self._paper_theme == "light" else QColor("#f1f5f9")
            p_pal = self.palette()
            p_pal.setColor(QPalette.Text, text_col)
            ctx.palette = p_pal
            selections = []
            for es in self.extraSelections():
                s = QAbstractTextDocumentLayout.Selection()
                s.cursor = es.cursor
                s.format = es.format
                selections.append(s)

            cursor = self.textCursor()
            if cursor.hasSelection():
                s = QAbstractTextDocumentLayout.Selection()
                s.cursor = cursor
                sel_format = QTextCharFormat()
                if self._paper_theme == "light":
                    sel_format.setBackground(QColor(186, 230, 253, 200))  # Light sky blue
                    sel_format.setForeground(QColor("#0369a1"))           # Contrast blue text
                else:
                    sel_format.setBackground(QColor(56, 189, 248, 140))   # Glow cyan
                    sel_format.setForeground(QColor("#ffffff"))
                s.format = sel_format
                selections.append(s)

            ctx.selections = selections

            self.document().documentLayout().draw(painter, ctx)
            painter.restore()

        painter.end()


class ScriptViewer(QFrame):
    """Left Pane: Source Script viewer with Reading/Document Print Layout modes, Direct Edit Mode, and Word status bar."""
    timestamp_clicked = Signal(str)
    timestamp_sync_clicked = Signal(str, int)
    use_timestamp_requested = Signal(int, str)             # script line id, text holding an In-Out pair
    exclude_timestamp_requested = Signal(int, str, bool)   # script line id, timestamp, True = don't use
    add_note_requested = Signal(str, int)
    copy_feedback_requested = Signal(str)
    save_requested = Signal(list)   # edited blocks -> saved to the project file (the .docx is never written)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setObjectName("ScriptViewerPane")
        self.current_font_size = 14
        self.current_doc_zoom = 100
        self._raw_html = ""
        self._blocks: List[Dict[str, Any]] = []
        self._link_colors: Dict[str, str] = {}
        self._linked_footage: Dict[str, str] = {}
        self._page_geometry: Dict[str, float] = {
            "width_pt": 612.0,
            "height_pt": 792.0,
            "margin_top_pt": 72.0,
            "margin_bottom_pt": 72.0,
            "margin_left_pt": 72.0,
            "margin_right_pt": 72.0,
        }
        self.view_mode = "reading"      # "reading" | "document"
        self.paper_theme = "dark"       # "dark" | "light"
        self.is_edit_mode = False
        self.is_dirty = False
        # Set by the workspace: callable(edited_blocks) -> bool. Returning False keeps the editor open (the editor
        # declined, e.g. saving would remove A-roll cards), so nothing the user typed is lost.
        self.pre_save_check = None
        self._updating_programmatically = False
        self._anchor_block_num_cache: Dict[str, int] = {}
        self._sync_link_map: Dict[int, str] = {}
        self._ts_link_map: Dict[str, str] = {}

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 2, 8)
        layout.setSpacing(6)

        # Header Row: File Name + View Mode Toggle + Paper Toggle + Edit/Save Controls + Reading Font Slider
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 14, 0)
        header.setSpacing(6)

        self.title_label = QLabel("SCRIPT")
        self.title_label.setObjectName("PaneTitle")
        header.addWidget(self.title_label)
        header.addStretch(1)

        # 1. Segmented View Mode Pills: Reading | Document
        self.reading_mode_btn = QPushButton("Reading", self)
        self.reading_mode_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.reading_mode_btn.setFixedHeight(24)
        self.reading_mode_btn.setToolTip("Fluid NLE reading layout")
        self.reading_mode_btn.clicked.connect(lambda: self.set_view_mode("reading"))
        header.addWidget(self.reading_mode_btn)

        self.document_mode_btn = QPushButton("Document", self)
        self.document_mode_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.document_mode_btn.setFixedHeight(24)
        self.document_mode_btn.setToolTip("MS Word Print Layout with discrete pages & real margins")
        self.document_mode_btn.clicked.connect(lambda: self.set_view_mode("document"))
        header.addWidget(self.document_mode_btn)

        # 2. Paper Theme Toggle (Only shown in Document Mode)
        self.paper_theme_btn = QPushButton("White Page", self)
        self.paper_theme_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.paper_theme_btn.setFixedHeight(24)
        self.paper_theme_btn.setToolTip("Toggle between Dark Paper and Classic White Paper")
        self.paper_theme_btn.clicked.connect(self.toggle_paper_theme)
        self.paper_theme_btn.hide()
        header.addWidget(self.paper_theme_btn)

        # 3. Direct Edit Mode Toggle + Save / Cancel
        self.edit_btn = QPushButton("Edit", self)
        self.edit_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.edit_btn.setFixedHeight(24)
        self.edit_btn.setToolTip("Toggle Direct Edit Mode (Ctrl+E)")
        self.edit_btn.clicked.connect(self.toggle_edit_mode)
        header.addWidget(self.edit_btn)

        self.save_btn = QPushButton("Save", self)
        self.save_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.save_btn.setFixedHeight(24)
        self.save_btn.setToolTip("Save your script edits to this project (Ctrl+S). The original .docx is read-only and is never changed.")
        self.save_btn.clicked.connect(self.save_edits)
        self.save_btn.hide()
        header.addWidget(self.save_btn)

        self.cancel_edit_btn = QPushButton("Cancel", self)
        self.cancel_edit_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.cancel_edit_btn.setFixedHeight(24)
        self.cancel_edit_btn.setToolTip("Discard unsaved script edits")
        self.cancel_edit_btn.clicked.connect(self.cancel_edit_mode)
        self.cancel_edit_btn.hide()
        header.addWidget(self.cancel_edit_btn)

        # 4. Reading Mode Font Size Slider (Hidden in Document Mode!)
        self.zoom_lbl = QLabel("Aa", self)
        self.zoom_lbl.setStyleSheet("font-size: 11px; font-weight: 700; margin-left: 4px; margin-right: 2px;")
        header.addWidget(self.zoom_lbl)

        self.zoom_slider = Slider(Qt.Horizontal, self)
        self.zoom_slider.setRange(11, 24)
        self.zoom_slider.setValue(14)
        self.zoom_slider.setFixedWidth(74)
        self.zoom_slider.valueChanged.connect(self._on_zoom_changed)
        header.addWidget(self.zoom_slider)

        layout.addLayout(header)

        # Collapsible Direct Edit Formatting Bar
        self.edit_toolbar = QFrame(self)
        self.edit_toolbar.setObjectName("ScriptEditToolbar")
        self.edit_toolbar.setFixedHeight(34)
        tb_layout = QHBoxLayout(self.edit_toolbar)
        tb_layout.setContentsMargins(8, 3, 14, 3)
        tb_layout.setSpacing(6)

        self.style_combo = ComboBox(self.edit_toolbar)
        self.style_combo.addItems(["Normal", "Heading 1", "Heading 2", "Heading 3"])
        self.style_combo.setFixedWidth(108)
        self.style_combo.setFixedHeight(26)
        self.style_combo.currentTextChanged.connect(self._on_heading_style_selected)
        tb_layout.addWidget(self.style_combo)

        self.bold_btn = QPushButton("B", self.edit_toolbar)
        self.bold_btn.setFixedSize(26, 26)
        self.bold_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.bold_btn.setToolTip("Bold (Ctrl+B)")
        self.bold_btn.clicked.connect(self.format_bold)
        tb_layout.addWidget(self.bold_btn)

        self.italic_btn = QPushButton("I", self.edit_toolbar)
        self.italic_btn.setFixedSize(26, 26)
        self.italic_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.italic_btn.setToolTip("Italic (Ctrl+I)")
        self.italic_btn.clicked.connect(self.format_italic)
        tb_layout.addWidget(self.italic_btn)

        self.color_btn = QPushButton("Color", self.edit_toolbar)
        self.color_btn.setFixedHeight(26)
        self.color_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.color_btn.setToolTip("Set text color")
        self.color_btn.clicked.connect(self._show_color_menu)
        tb_layout.addWidget(self.color_btn)

        self.insert_editor_btn = QPushButton("+ @editor", self.edit_toolbar)
        self.insert_editor_btn.setFixedHeight(26)
        self.insert_editor_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.insert_editor_btn.setToolTip("Insert @editor command tag at cursor")
        self.insert_editor_btn.clicked.connect(self.insert_editor_tag)
        tb_layout.addWidget(self.insert_editor_btn)

        self.insert_ts_btn = QPushButton("+ 00:00", self.edit_toolbar)
        self.insert_ts_btn.setFixedHeight(26)
        self.insert_ts_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.insert_ts_btn.setToolTip("Insert timestamp span at cursor")
        self.insert_ts_btn.clicked.connect(self.insert_timestamp_template)
        tb_layout.addWidget(self.insert_ts_btn)

        tb_layout.addStretch(1)
        self.edit_hint_lbl = QLabel("Ctrl+Click links • Ctrl+S to Save", self.edit_toolbar)
        self.edit_hint_lbl.setStyleSheet("color: #94a3b8; font-size: 10px; font-weight: 600;")
        tb_layout.addWidget(self.edit_hint_lbl)

        self.edit_toolbar.hide()
        layout.addWidget(self.edit_toolbar)

        # Rich Text Browser / Editor
        self.browser = ScriptTextBrowser(self)
        self.browser.setOpenLinks(False)
        self.browser.setOpenExternalLinks(False)
        self.browser.setReadOnly(True)
        self.browser.setFocusPolicy(Qt.ClickFocus)
        self.browser.setAutoFillBackground(False)
        if self.browser.viewport():
            self.browser.viewport().setAutoFillBackground(False)
        self.browser.setStyleSheet("""
            QTextBrowser {
                background: transparent;
                border: none;
                outline: none;
                font-family: 'Segoe UI Variable Text', 'Segoe UI', -apple-system, sans-serif;
            }
            QTextBrowser:focus {
                outline: none;
                border: none;
            }
        """)
        self.browser.anchorClicked.connect(self._on_anchor_clicked)
        self.browser.setContextMenuPolicy(Qt.CustomContextMenu)
        self.browser.customContextMenuRequested.connect(self._show_context_menu)
        self.browser.document().contentsChanged.connect(self._on_document_contents_changed)
        self.browser.page_info_changed.connect(self._on_page_info_changed)
        self.browser.zoom_step_requested.connect(self._step_doc_zoom)
        self.smooth_scroller = GpuSmoothScroller(self.browser, self)
        self.middle_scroller = MiddleClickAutoScroller(self.browser, self)
        self._pulse_clock = QElapsedTimer()
        self._pulse_duration_ms = 1050.0
        self._pulse_sel = None
        self._find_sels: List[QTextEdit.ExtraSelection] = []
        layout.addWidget(self.browser, 1)

        # VS Code style find widget (floats over the top-right of the text view)
        self.find_bar = FindBar(self, self)
        self.browser.installEventFilter(self)
        for seq, fwd in (("F3", True), ("Shift+F3", False)):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda f=fwd: self._find_step(f))

        # Bottom MS Word-style Status Bar (Visible in Document Mode: Page X of Y on left, - [slider] + 100% on right)
        self.doc_status_bar = QFrame(self)
        self.doc_status_bar.setObjectName("DocStatusBar")
        self.doc_status_bar.setFixedHeight(26)
        status_layout = QHBoxLayout(self.doc_status_bar)
        status_layout.setContentsMargins(8, 0, 14, 0)
        status_layout.setSpacing(6)

        self.page_indicator_lbl = QLabel("Page 1 of 1", self.doc_status_bar)
        self.page_indicator_lbl.setStyleSheet("font-size: 11px; font-weight: 600;")
        status_layout.addWidget(self.page_indicator_lbl)

        status_layout.addStretch(1)

        self.doc_zoom_out_btn = QPushButton("−", self.doc_status_bar)
        self.doc_zoom_out_btn.setFixedSize(20, 20)
        self.doc_zoom_out_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.doc_zoom_out_btn.setToolTip("Zoom Out (Ctrl + Wheel Down)")
        self.doc_zoom_out_btn.clicked.connect(lambda: self._step_doc_zoom(-10))
        status_layout.addWidget(self.doc_zoom_out_btn)

        self.doc_zoom_slider = Slider(Qt.Horizontal, self.doc_status_bar)
        self.doc_zoom_slider.setRange(40, 200)
        self.doc_zoom_slider.setValue(100)
        self.doc_zoom_slider.setFixedWidth(110)
        self.doc_zoom_slider.setToolTip("Document Page Zoom (40% – 200%)")
        self.doc_zoom_slider.valueChanged.connect(self._on_doc_zoom_changed)
        status_layout.addWidget(self.doc_zoom_slider)

        self.doc_zoom_in_btn = QPushButton("+", self.doc_status_bar)
        self.doc_zoom_in_btn.setFixedSize(20, 20)
        self.doc_zoom_in_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.doc_zoom_in_btn.setToolTip("Zoom In (Ctrl + Wheel Up)")
        self.doc_zoom_in_btn.clicked.connect(lambda: self._step_doc_zoom(10))
        status_layout.addWidget(self.doc_zoom_in_btn)

        self.doc_zoom_pct_btn = QPushButton("100%", self.doc_status_bar)
        self.doc_zoom_pct_btn.setFixedWidth(44)
        self.doc_zoom_pct_btn.setFixedHeight(20)
        self.doc_zoom_pct_btn.setCursor(QCursor(Qt.PointingHandCursor))
        self.doc_zoom_pct_btn.setToolTip("Click to reset zoom to 100%")
        self.doc_zoom_pct_btn.clicked.connect(lambda: self.doc_zoom_slider.setValue(100))
        status_layout.addWidget(self.doc_zoom_pct_btn)

        self.doc_status_bar.hide()
        layout.addWidget(self.doc_status_bar)

        # Keyboard Shortcuts
        self._shortcut_copy = QShortcut(QKeySequence.Copy, self)
        self._shortcut_copy.setContext(Qt.WidgetWithChildrenShortcut)
        self._shortcut_copy.activated.connect(self.copy_selection)
        self._shortcut_select_all = QShortcut(QKeySequence.SelectAll, self)
        self._shortcut_select_all.setContext(Qt.WidgetWithChildrenShortcut)
        self._shortcut_select_all.activated.connect(self._on_select_all)
        self._shortcut_edit = QShortcut(QKeySequence("Ctrl+E"), self)
        self._shortcut_edit.activated.connect(self.toggle_edit_mode)
        self._shortcut_save = QShortcut(QKeySequence("Ctrl+S"), self)
        self._shortcut_save.activated.connect(self._on_ctrl_s)
        self._shortcut_bold = QShortcut(QKeySequence("Ctrl+B"), self.browser)
        self._shortcut_bold.activated.connect(lambda: self.format_bold() if self.is_edit_mode else None)
        self._shortcut_italic = QShortcut(QKeySequence("Ctrl+I"), self.browser)
        self._shortcut_italic.activated.connect(lambda: self.format_italic() if self.is_edit_mode else None)

        self._style_header_controls()

    def _style_header_controls(self):
        if hasattr(self, "find_bar"):
            self.find_bar.apply_theme()
        pal = ThemeManager.get_palette()
        is_dark = pal["is_dark"]
        accent = pal["accent"]
        text_col = pal["text"]
        muted_col = pal["muted"]
        muted_bg = "rgba(255, 255, 255, 0.06)" if is_dark else "rgba(0, 0, 0, 0.06)"
        border_col = "rgba(255, 255, 255, 0.12)" if is_dark else "rgba(0, 0, 0, 0.12)"

        def pill_qss(active: bool, primary: bool = False) -> str:
            if primary:
                return f"""
                    QPushButton {{
                        background-color: #22c55e;
                        color: #0b0f1a;
                        border: none;
                        border-radius: 5px;
                        padding: 0px 10px;
                        font-size: 11px;
                        font-weight: 700;
                    }}
                    QPushButton:hover {{
                        background-color: #4ade80;
                    }}
                """
            if active:
                return f"""
                    QPushButton {{
                        background-color: {accent};
                        color: #0b0f1a;
                        border: none;
                        border-radius: 5px;
                        padding: 0px 9px;
                        font-size: 11px;
                        font-weight: 700;
                    }}
                """
            return f"""
                QPushButton {{
                    background-color: {muted_bg};
                    color: {text_col};
                    border: 1px solid {border_col};
                    border-radius: 5px;
                    padding: 0px 9px;
                    font-size: 11px;
                    font-weight: 600;
                }}
                QPushButton:hover {{
                    border: 1px solid {accent};
                }}
            """

        self.reading_mode_btn.setStyleSheet(pill_qss(self.view_mode == "reading"))
        self.document_mode_btn.setStyleSheet(pill_qss(self.view_mode == "document"))
        self.paper_theme_btn.setStyleSheet(pill_qss(self.paper_theme == "light"))
        self.edit_btn.setStyleSheet(pill_qss(self.is_edit_mode))
        self.save_btn.setStyleSheet(pill_qss(False, primary=True))
        self.cancel_edit_btn.setStyleSheet(pill_qss(False))

        tb_bg = "rgba(255, 255, 255, 0.04)" if is_dark else "rgba(0, 0, 0, 0.04)"
        self.edit_toolbar.setStyleSheet(f"""
            QFrame#ScriptEditToolbar {{
                background-color: {tb_bg};
                border: 1px solid {border_col};
                border-radius: 6px;
            }}
        """)
        self.bold_btn.setStyleSheet(pill_qss(False) + "QPushButton { font-weight: 800; padding: 0px; }")
        self.italic_btn.setStyleSheet(pill_qss(False) + "QPushButton { font-style: italic; font-weight: 700; padding: 0px; }")
        self.color_btn.setStyleSheet(pill_qss(False))
        self.insert_editor_btn.setStyleSheet(pill_qss(False) + "QPushButton { color: #facc15; }")
        self.insert_ts_btn.setStyleSheet(pill_qss(False) + "QPushButton { color: #38bdf8; }")

        # Word-style Bottom Status Bar styling
        status_bg = "rgba(255, 255, 255, 0.04)" if is_dark else "rgba(0, 0, 0, 0.04)"
        self.doc_status_bar.setStyleSheet(f"""
            QFrame#DocStatusBar {{
                background-color: {status_bg};
                border-top: 1px solid {border_col};
                border-radius: 5px;
            }}
        """)
        self.page_indicator_lbl.setStyleSheet(f"color: {muted_col}; font-size: 11px; font-weight: 600; background: transparent; border: none;")
        zoom_btn_qss = f"""
            QPushButton {{
                background: transparent;
                color: {text_col};
                border: none;
                border-radius: 4px;
                font-size: 13px;
                font-weight: 700;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: {muted_bg};
                color: {accent};
            }}
        """
        self.doc_zoom_out_btn.setStyleSheet(zoom_btn_qss)
        self.doc_zoom_in_btn.setStyleSheet(zoom_btn_qss)
        self.doc_zoom_pct_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent;
                color: {muted_col};
                border: none;
                border-radius: 4px;
                font-size: 11px;
                font-weight: 600;
                padding: 0px 2px;
            }}
            QPushButton:hover {{
                color: {accent};
            }}
        """)

    def set_view_mode(self, mode: str):
        if mode not in ("reading", "document"):
            return
        self.view_mode = mode
        is_doc = (mode == "document")
        self.paper_theme_btn.setVisible(is_doc)
        # In Document Mode: hide top Aa font slider and show bottom MS Word Status Bar
        self.zoom_lbl.setVisible(not is_doc)
        self.zoom_slider.setVisible(not is_doc)
        self.doc_status_bar.setVisible(is_doc)
        self._style_header_controls()
        self._update_display()

    def _on_page_info_changed(self, current_page: int, total_pages: int):
        self.page_indicator_lbl.setText(f"Page {current_page} of {total_pages}")

    def _step_doc_zoom(self, delta_pct: int):
        new_val = max(40, min(200, self.current_doc_zoom + delta_pct))
        self.doc_zoom_slider.setValue(new_val)

    def _on_doc_zoom_changed(self, pct: int):
        self.current_doc_zoom = pct
        self.doc_zoom_pct_btn.setText(f"{pct}%")
        if self.view_mode == "document":
            self.browser.set_zoom(pct)

    def toggle_paper_theme(self):
        self.paper_theme = "light" if self.paper_theme == "dark" else "dark"
        self.paper_theme_btn.setText("Dark Page" if self.paper_theme == "light" else "White Page")
        self._style_header_controls()
        self._update_display()

    def toggle_edit_mode(self):
        self.set_edit_mode(not self.is_edit_mode)

    def set_edit_mode(self, enabled: bool):
        if self.is_edit_mode == enabled:
            return
        self._updating_programmatically = True
        try:
            self.is_edit_mode = enabled
            self.browser.setReadOnly(not enabled)
            self.browser.setFocusPolicy(Qt.StrongFocus if enabled else Qt.ClickFocus)
            self.browser.setTextInteractionFlags(
                Qt.TextEditorInteraction if enabled else Qt.TextBrowserInteraction
            )
            self.edit_toolbar.setVisible(enabled)
            self.save_btn.setVisible(enabled)
            self.cancel_edit_btn.setVisible(enabled)
            self.edit_btn.setText("Editing" if enabled else "Edit")
            self.is_dirty = False
            self.save_btn.setText("Save")
            if enabled:
                self.browser.setFocus()
            else:
                self.browser.clearFocus()
            self._style_header_controls()
        finally:
            self._updating_programmatically = False

    def cancel_edit_mode(self):
        self.is_dirty = False
        self.set_edit_mode(False)
        self._update_display()

    def _on_ctrl_s(self):
        if self.is_edit_mode:
            self.save_edits()

    def _on_document_contents_changed(self):
        if self._updating_programmatically or getattr(self.browser, "_is_paginating", False) or not self.is_edit_mode:
            return
        self.is_dirty = True
        self.save_btn.setText("Save *")
        if self.view_mode == "document":
            self.browser._apply_document_margins()
            if self.browser.viewport():
                self.browser.viewport().update()

    def _mark_current_block_formatting_modified(self):
        block = self.browser.textCursor().block()
        if block.isValid() and isinstance(block.userData(), ScriptBlockUserData):
            block.userData().formatting_modified = True

    def format_bold(self):
        if not self.is_edit_mode:
            return
        cursor = self.browser.textCursor()
        if not cursor.hasSelection():
            cursor.select(QTextCursor.WordUnderCursor)
        fmt = QTextCharFormat()
        is_bold = cursor.charFormat().fontWeight() >= QFont.Bold
        fmt.setFontWeight(QFont.Normal if is_bold else QFont.Bold)
        cursor.mergeCharFormat(fmt)
        self.browser.mergeCurrentCharFormat(fmt)
        self._mark_current_block_formatting_modified()

    def format_italic(self):
        if not self.is_edit_mode:
            return
        cursor = self.browser.textCursor()
        if not cursor.hasSelection():
            cursor.select(QTextCursor.WordUnderCursor)
        fmt = QTextCharFormat()
        fmt.setFontItalic(not cursor.charFormat().fontItalic())
        cursor.mergeCharFormat(fmt)
        self.browser.mergeCurrentCharFormat(fmt)
        self._mark_current_block_formatting_modified()

    def format_color(self, hex_color: Optional[str]):
        if not self.is_edit_mode:
            return
        cursor = self.browser.textCursor()
        if not cursor.hasSelection():
            cursor.select(QTextCursor.WordUnderCursor)
        fmt = QTextCharFormat()
        if hex_color:
            fmt.setForeground(QColor(hex_color))
        else:
            fmt.clearForeground()
        cursor.mergeCharFormat(fmt)
        self.browser.mergeCurrentCharFormat(fmt)
        self._mark_current_block_formatting_modified()

    def _show_color_menu(self):
        menu = QMenu(self)
        swatches = [
            ("Default Text", None),
            ("Editor Yellow (#facc15)", "#facc15"),
            ("Sky Blue (#38bdf8)", "#38bdf8"),
            ("Emerald Green (#4ade80)", "#4ade80"),
            ("Rose Pink (#fb7185)", "#fb7185"),
            ("Amber Orange (#fb923c)", "#fb923c"),
            ("Crimson Red (#f87171)", "#f87171"),
        ]
        actions = {}
        for label, col in swatches:
            act = menu.addAction(label)
            actions[act] = col
        menu.addSeparator()
        custom_act = menu.addAction("Custom Color...")

        chosen = menu.exec(self.color_btn.mapToGlobal(self.color_btn.rect().bottomLeft()))
        if chosen in actions:
            self.format_color(actions[chosen])
        elif chosen == custom_act:
            col = QColorDialog.getColor(Qt.white, self, "Select Script Text Color")
            if col.isValid():
                self.format_color(col.name())

    def _on_heading_style_selected(self, style_text: str):
        if not self.is_edit_mode or self._updating_programmatically:
            return
        cursor = self.browser.textCursor()
        block = cursor.block()
        if not block.isValid():
            return

        user_data = block.userData()
        if not isinstance(user_data, ScriptBlockUserData):
            user_data = ScriptBlockUserData({"id": None, "text": block.text()})
            block.setUserData(user_data)
        user_data.formatting_modified = True

        base_pt = self._effective_font_pt()
        char_fmt = QTextCharFormat()
        if style_text.startswith("Heading"):
            lvl = int(style_text.split()[-1])
            user_data.is_header = True
            user_data.header_level = lvl
            scale_map = {1: 1.5, 2: 1.3, 3: 1.15}
            char_fmt.setFontPointSize(round(base_pt * scale_map.get(lvl, 1.2), 1))
            char_fmt.setFontWeight(QFont.Bold)
            char_fmt.setForeground(QColor("#15803d" if (self.view_mode == "document" and self.paper_theme == "light") else "#4ade80"))
        else:
            user_data.is_header = False
            user_data.header_level = None
            char_fmt.setFontPointSize(base_pt)
            char_fmt.setFontWeight(QFont.Normal)
            pal = ThemeManager.get_palette()
            body_col = "#0f172a" if (self.view_mode == "document" and self.paper_theme == "light") else pal["text"]
            char_fmt.setForeground(QColor(body_col))

        cursor.select(QTextCursor.BlockUnderCursor)
        cursor.mergeCharFormat(char_fmt)
        self.is_dirty = True
        self.save_btn.setText("Save *")

    def insert_editor_tag(self):
        if not self.is_edit_mode:
            self.set_edit_mode(True)
        cursor = self.browser.textCursor()
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#facc15"))
        fmt.setFontWeight(QFont.Bold)
        cursor.insertText("@editor: play ", fmt)
        normal_fmt = QTextCharFormat()
        pal = ThemeManager.get_palette()
        body_col = "#0f172a" if (self.view_mode == "document" and self.paper_theme == "light") else (
            "#f1f5f9" if self.view_mode == "document" else pal["text"]
        )
        normal_fmt.setForeground(QColor(body_col))
        normal_fmt.setFontWeight(QFont.Normal)
        self.browser.setCurrentCharFormat(normal_fmt)
        self.browser.setFocus()

    def insert_timestamp_template(self):
        if not self.is_edit_mode:
            self.set_edit_mode(True)
        cursor = self.browser.textCursor()
        fmt = QTextCharFormat()
        fmt.setForeground(QColor("#38bdf8"))
        fmt.setFontWeight(QFont.Bold)
        fmt.setFontUnderline(True)
        cursor.insertText("00:00 - 00:00", fmt)
        self.browser.setFocus()

    def extract_edited_blocks(self) -> List[Dict[str, Any]]:
        """Extracts all blocks and rich text spans from QTextDocument for saving back to .docx."""
        doc = self.browser.document()
        edited_blocks: List[Dict[str, Any]] = []
        pal = ThemeManager.get_palette()
        default_body_colors = {
            pal["text"].lower(),
            "#ffffff",
            "#f8fafc",
            "#f1f5f9",
            "#e2e8f0",
            "#0f172a",
            "#1e1318",
            "#000000",
        }
        synthetic_highlight_colors = {"#facc15", "#b45309", "#38bdf8", "#0284c7", "#4ade80", "#15803d"}

        block = doc.begin()
        while block.isValid():
            # U+FFFC is the placeholder character Qt puts in the text for an inline photo.
            text = block.text().replace('￼', '').strip()
            user_data = block.userData()
            orig_id = user_data.block_id if isinstance(user_data, ScriptBlockUserData) else None
            is_header = user_data.is_header if isinstance(user_data, ScriptBlockUserData) else False
            header_level = user_data.header_level if isinstance(user_data, ScriptBlockUserData) else None
            images = user_data.images if isinstance(user_data, ScriptBlockUserData) else []

            if not text and not images and orig_id is None:
                block = block.next()
                continue

            norm_curr = re.sub(r'\s+', ' ', text)
            norm_orig = re.sub(r'\s+', ' ', (user_data.orig_text or "").strip()) if isinstance(user_data, ScriptBlockUserData) else ""

            # If text (ignoring HTML whitespace collapse) and formatting were NOT modified, keep original spans & text verbatim!
            if (isinstance(user_data, ScriptBlockUserData) and
                norm_curr == norm_orig and
                not user_data.formatting_modified and
                is_header == bool(user_data.is_header) and
                header_level == user_data.header_level and
                user_data.orig_spans):
                spans = copy.deepcopy(user_data.orig_spans)
                text = user_data.orig_text
            else:
                orig_explicit_colors = set()
                if isinstance(user_data, ScriptBlockUserData):
                    for os_span in user_data.orig_spans:
                        if os_span.get("color"):
                            orig_explicit_colors.add(os_span["color"].lower())

                raw_spans = []
                it = block.begin()
                while not it.atEnd():
                    frag = it.fragment()
                    if frag.isValid():
                        frag_text = frag.text().replace('￼', '')
                        if frag_text:
                            fmt = frag.charFormat()
                            bold = fmt.fontWeight() >= QFont.Bold
                            italic = fmt.fontItalic()
                            href = fmt.anchorHref()
                            link = href if (href and not href.startswith("time:") and not href.startswith("#")) else None

                            is_time_anchor = bool(href and href.startswith("time:"))
                            is_editor_token = bool(re.fullmatch(r'@?editor\s*[:;]?', frag_text.strip(), re.IGNORECASE))

                            col_hex = None
                            if fmt.hasProperty(QTextFormat.ForegroundBrush):
                                c_name = fmt.foreground().color().name().lower()
                                if c_name not in default_body_colors:
                                    if c_name in orig_explicit_colors or (c_name not in synthetic_highlight_colors and not link):
                                        col_hex = c_name

                            if is_time_anchor or is_editor_token:
                                bold = False

                            raw_spans.append({
                                "text": frag_text,
                                "color": col_hex,
                                "bold": bool(bold and not is_header),
                                "italic": bool(italic),
                                "size": None,
                                "link": link
                            })
                    it += 1

                # Merge adjacent spans with identical properties
                spans = []
                for sp in raw_spans:
                    if not spans:
                        spans.append(sp)
                    else:
                        prev = spans[-1]
                        if (prev["color"] == sp["color"] and
                            prev["bold"] == sp["bold"] and
                            prev["italic"] == sp["italic"] and
                            prev["size"] == sp["size"] and
                            prev["link"] == sp["link"]):
                            prev["text"] += sp["text"]
                        else:
                            spans.append(sp)

                if not spans and text:
                    spans = [{"text": text, "color": None, "bold": False, "italic": False, "size": None, "link": None}]

            edited_blocks.append({
                "id": orig_id,
                "text": text,
                "spans": spans,
                "images": images,
                "isEditorLine": bool(re.search(r'@?editor', text, re.IGNORECASE)),
                "isHeader": is_header,
                "headerLevel": header_level
            })
            block = block.next()

        return edited_blocks

    def save_edits(self):
        edited_blocks = self.extract_edited_blocks()
        if self.pre_save_check is not None and self.pre_save_check(edited_blocks) is False:
            return
        self.is_dirty = False
        self.set_edit_mode(False)
        self.save_requested.emit(edited_blocks)

    def copy_selection(self):
        """Copies highlighted script text (or full script if no selection) to clipboard with toast feedback."""
        cursor = self.browser.textCursor()
        if cursor.hasSelection():
            raw_text = cursor.selectedText()
            clean_text = raw_text.replace('\u2029', '\n').replace('\ufffc', '').strip('\r')
            safe_copy_to_clipboard(clean_text)
            self.copy_feedback_requested.emit("Copied!")
        elif not self.is_edit_mode:
            full_text = self.browser.toPlainText().replace('\ufffc', '')
            if full_text:
                safe_copy_to_clipboard(full_text)
                self.copy_feedback_requested.emit("Copied Script!")

    def _on_select_all(self):
        self.browser.selectAll()
        if self.view_mode == "document" and self.browser.viewport():
            self.browser.viewport().update()

    def set_hold_reflow(self, hold: bool):
        if hasattr(self, 'browser') and hasattr(self.browser, 'set_reflow_held'):
            self.browser.set_reflow_held(hold)

    def set_file_name(self, name: str):
        if name:
            self.title_label.setText(name)
            self.title_label.setToolTip(name)
        else:
            self.title_label.setText("SCRIPT")
            self.title_label.setToolTip("")

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pal = ThemeManager.get_palette()
        painter.setPen(QColor(pal["border"]))
        painter.setBrush(QColor(pal["surface"]))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 8, 8)

    def load_document_state(self, doc_state):
        """Loads structured blocks, page geometry, link colors, and HTML from DocumentState."""
        self._anchor_block_num_cache.clear()
        self._sync_link_map.clear()
        self._ts_link_map.clear()
        self.set_timestamp_marks(getattr(doc_state, "items", []) or [], redraw=False)
        for item in (getattr(doc_state, "items", []) or []):
            first_link = item.links[0] if getattr(item, "links", None) else ""
            if first_link and first_link != "#":
                if getattr(item, "sync_id", None) is not None:
                    self._sync_link_map.setdefault(int(item.sync_id), first_link)
                raw_ts = re.sub(r'[\s()]+', '', getattr(item, "raw_timestamp", "") or "").lower()
                if raw_ts:
                    self._ts_link_map.setdefault(raw_ts, first_link)

        self._blocks = copy.deepcopy(getattr(doc_state, "blocks", []) or [])
        self._link_colors = dict(getattr(doc_state, "link_colors", {}) or {})
        self._vo_block_diffs = dict(getattr(doc_state, "vo_block_diffs", {}) or {})
        geom = getattr(doc_state, "page_geometry", None)
        if geom:
            self._page_geometry = dict(geom)
        self._raw_html = getattr(doc_state, "raw_html", "")
        self._update_display()

    def set_timestamp_marks(self, items, redraw: bool = True):
        """Which script times are cards, and which the editor marked "Don't use as A-roll"."""
        self._card_marks = {(int(i.sync_id), raw_key(i.raw_timestamp)): bool(i.excluded) for i in items}
        if redraw:
            self._update_display()

    def _strike_excluded_timestamps(self):
        excluded = {key for key, skip in getattr(self, "_card_marks", {}).items() if skip}
        if not excluded or self.is_edit_mode:
            return
        doc = self.browser.document()
        spots = []
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                target = self._time_anchor_target(frag.charFormat().anchorHref()) if frag.isValid() else None
                if target and (target[0], raw_key(target[1])) in excluded:
                    spots.append((frag.position(), frag.length()))
                it += 1
            block = block.next()
        for start, length in spots:
            cursor = QTextCursor(doc)
            cursor.setPosition(start)
            cursor.setPosition(start + length, QTextCursor.KeepAnchor)
            fmt = QTextCharFormat()
            fmt.setFontStrikeOut(True)
            fmt.setForeground(QColor("#8b8f98"))
            cursor.mergeCharFormat(fmt)

    @staticmethod
    def _time_anchor_target(href: str):
        """(script line id, timestamp text) for a "time:" anchor, else None."""
        if not href or not href.startswith("time:") or "?sync=" not in href:
            return None
        raw, _, sync = href[5:].partition("?sync=")
        try:
            return int(sync), raw
        except ValueError:
            return None

    def _line_for_selection(self, position: int, pair):
        """The script line id holding the selected In-Out pair, closest to where it was selected."""
        data = self.browser.document().findBlock(position).userData()
        here = getattr(data, "block_id", None)
        blocks = self._blocks or []
        at = next((n for n, b in enumerate(blocks) if b.get("id") == here), 0)
        matches = [n for n, b in enumerate(blocks) if all(part in (b.get("text") or "") for part in pair)]
        return blocks[min(matches, key=lambda n: abs(n - at))].get("id") if matches else None

    def timestamp_menu_choices(self, pos):
        """[(label, callback)] for right-clicking at `pos`: on a detected time, or on highlighted text."""
        if self.is_edit_mode:
            return []
        cursor = self.browser.textCursor()
        selected = cursor.selectedText().strip()
        marks = getattr(self, "_card_marks", {})
        target = self._time_anchor_target(self.browser.anchorAt(pos))
        if target:
            line_id, raw = target
            key = (line_id, raw_key(raw))
            if key in marks:
                skip = marks[key]
                label = "Use as A-roll again" if skip else "Don't use as A-roll"
                return [(label, lambda: self.exclude_timestamp_requested.emit(line_id, raw, not skip))]
            if not selected:
                selected = raw
        else:
            line_id = None
        pair = parse_range(selected)
        if not pair:
            return []
        if line_id is None:
            line_id = self._line_for_selection(cursor.selectionStart(), pair)
        if line_id is None:
            return []
        key = (line_id, raw_key(f"{pair[0]} - {pair[1]}"))
        if key in marks:
            skip = marks[key]
            label = "Use as A-roll again" if skip else "Don't use as A-roll"
            return [(label, lambda: self.exclude_timestamp_requested.emit(line_id, f"{pair[0]} - {pair[1]}", not skip))]
        return [(f"Use as timestamp: {pair[0]} - {pair[1]}",
                 lambda: self.use_timestamp_requested.emit(line_id, selected))]

    def apply_vo_block_diffs(self, diffs: Dict[str, Dict[str, Any]], scroll_to_last_block: Optional[int] = None):
        """Updates VO alignment diff overlays on script paragraphs and refreshes the viewer."""
        if not hasattr(self, "_vo_block_diffs"):
            self._vo_block_diffs = {}
        for k, v in (diffs or {}).items():
            self._vo_block_diffs[str(k)] = v
        self._update_display()
        if scroll_to_last_block is not None:
            self.scroll_to_anchor(f"block-{scroll_to_last_block}")

    def resolve_link_for_anchor(self, anchor: str) -> str:
        """Resolves an external URL or timestamp anchor to its associated external link."""
        if not anchor:
            return ""
        if anchor.startswith(("http://", "https://")):
            return anchor
        if anchor.startswith("time:"):
            tc_part = anchor.replace("time:", "")
            sync_id = None
            if "?sync=" in tc_part:
                parts = tc_part.split("?sync=")
                tc_str = parts[0]
                try:
                    sync_id = int(parts[1])
                except (ValueError, TypeError):
                    sync_id = None
            else:
                tc_str = tc_part
            if sync_id is not None and sync_id in self._sync_link_map:
                return self._sync_link_map[sync_id]
            norm_tc = re.sub(r'[\s()]+', '', tc_str).lower()
            if norm_tc and norm_tc in self._ts_link_map:
                return self._ts_link_map[norm_tc]
        return ""

    def set_content(self, html_content: str):
        self._raw_html = html_content
        self._update_display()

    def _attach_block_user_data(self):
        if not self._blocks:
            return
        doc = self.browser.document()
        block = doc.begin()
        idx = 0
        while block.isValid() and idx < len(self._blocks):
            block.setUserData(ScriptBlockUserData(self._blocks[idx]))
            block = block.next()
            idx += 1

    def _find_block_by_anchor(self, anchor_name: str):
        doc = self.browser.document()
        if hasattr(self, "_anchor_block_num_cache") and anchor_name in self._anchor_block_num_cache:
            blk_num = self._anchor_block_num_cache[anchor_name]
            if 0 <= blk_num < doc.blockCount():
                b = doc.findBlockByNumber(blk_num)
                if b.isValid():
                    it = b.begin()
                    while not it.atEnd():
                        frag = it.fragment()
                        if frag.isValid():
                            fmt = frag.charFormat()
                            if anchor_name in fmt.anchorNames() or fmt.anchorHref() == f"#{anchor_name}":
                                return b
                        it += 1

        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                if frag.isValid():
                    fmt = frag.charFormat()
                    if anchor_name in fmt.anchorNames() or fmt.anchorHref() == f"#{anchor_name}":
                        if hasattr(self, "_anchor_block_num_cache"):
                            self._anchor_block_num_cache[anchor_name] = block.blockNumber()
                        return block
                it += 1
            block = block.next()
        found = doc.find(anchor_name)
        if not found.isNull():
            return found.block()
        return None

    def _smooth_scroll_to_block(self, target_block, highlight_cursor: Optional[QTextCursor] = None, align_top: bool = False):
        if not target_block or not target_block.isValid():
            return
        doc = self.browser.document()
        if highlight_cursor is not None and not highlight_cursor.isNull():
            clean_cursor = highlight_cursor
        else:
            clean_cursor = QTextCursor(doc)
            clean_cursor.setPosition(target_block.position())
            clean_cursor.setPosition(target_block.position() + max(0, target_block.length() - 1), QTextCursor.KeepAnchor)

        sb = self.browser.verticalScrollBar()
        viewport_h = self.browser.viewport().height()

        if self.view_mode == "document":
            brect = doc.documentLayout().blockBoundingRect(target_block)
            doc_y = brect.y()
            printable_h = self.browser._printable_h
            p_idx = int(doc_y // max(1.0, printable_h))
            in_page_y = doc_y % max(1.0, printable_h)

            scale = self.browser._doc_zoom_pct / 100.0
            scaled_h = self.browser._sheet_h * scale
            gap = self.browser._page_gap * scale
            stride = scaled_h + gap

            canvas_y = gap + p_idx * stride + self.browser._margin_top * scale + in_page_y * scale
            if align_top:
                target_scroll = max(0, min(sb.maximum(), int(canvas_y - 16)))
            else:
                center_y = canvas_y - (viewport_h // 2)
                target_scroll = max(0, min(sb.maximum(), int(center_y)))
        else:
            brect = doc.documentLayout().blockBoundingRect(target_block)
            if align_top:
                target_scroll = max(0, min(sb.maximum(), int(brect.y() - 16)))
            else:
                center_y = brect.y() + (brect.height() / 2.0) - (viewport_h / 2.0)
                target_scroll = max(0, min(sb.maximum(), int(center_y)))

        self.smooth_scroller.scroll_to(target_scroll)
        if not align_top:
            self._pulse_highlight(clean_cursor)

    def scroll_to_sync(self, sync_id: int, meta: str = ""):
        doc = self.browser.document()
        target_block = None
        target_cursor = None

        # 1. Primary Precision Strategy: Locate exact block by sync_id anchor (f"block-{sync_id}")
        if sync_id is not None:
            target_block = self._find_block_by_anchor(f"block-{sync_id}")
            if (target_block is None or not target_block.isValid()) and 0 <= sync_id < doc.blockCount():
                block = doc.findBlockByNumber(sync_id)
                if block.isValid():
                    target_block = block

        # 2. If target_block was located by sync_id, isolate cursor search STRICTLY within that block
        if target_block and target_block.isValid():
            b_txt = target_block.text()
            b_pos = target_block.position()
            if meta:
                candidates = [
                    meta.strip(),
                    meta.replace("(", "").replace(")", "").strip(),
                    re.sub(r'[\s()]+', '', meta),
                    re.sub(r'\s*-\s*', ' - ', meta),
                    re.sub(r'\s*-\s*', '-', meta),
                ]
                for cand in candidates:
                    if not cand:
                        continue
                    idx = b_txt.find(cand)
                    if idx != -1:
                        target_cursor = QTextCursor(doc)
                        target_cursor.setPosition(b_pos + idx)
                        target_cursor.setPosition(b_pos + idx + len(cand), QTextCursor.KeepAnchor)
                        break

            # If metadata substring wasn't found directly, extract timecode pattern inside target block
            if target_cursor is None or target_cursor.isNull():
                m = re.search(r'\(?((?:\d{1,2}:)?\d{1,2}:\d{2}(?::\d{2})?)\)?(?:\s*(?:[-–—]|to)\s*\(?((?:\d{1,2}:)?\d{1,2}:\d{2}(?::\d{2})?)\)?)?', b_txt)
                if m and (m.group(0).strip()):
                    target_cursor = QTextCursor(doc)
                    target_cursor.setPosition(b_pos + m.start())
                    target_cursor.setPosition(b_pos + m.end(), QTextCursor.KeepAnchor)

        # 3. Fallback ONLY if sync_id didn't yield a valid block: search document for meta
        if (target_block is None or not target_block.isValid()) and meta:
            candidates = [
                meta.strip(),
                meta.replace("(", "").replace(")", "").strip(),
                re.sub(r'[\s()]+', '', meta),
                re.sub(r'\s*-\s*', ' - ', meta),
                re.sub(r'\s*-\s*', '-', meta),
            ]
            for cand in candidates:
                if not cand:
                    continue
                found = doc.find(cand)
                if not found.isNull():
                    target_cursor = found
                    target_block = found.block()
                    break

        if target_block and target_block.isValid():
            self._smooth_scroll_to_block(target_block, highlight_cursor=target_cursor)

    def scroll_to_block(self, block_id: int, align_top: bool = False):
        doc = self.browser.document()
        target_block = None
        if 0 <= block_id < doc.blockCount():
            block = doc.findBlockByNumber(block_id)
            if block.isValid():
                target_block = block

        if target_block is None or not target_block.isValid():
            target_block = self._find_block_by_anchor(f"block-{block_id}")
            if (target_block is None or not target_block.isValid()) and f"heading-{block_id}" in self._raw_html:
                target_block = self._find_block_by_anchor(f"heading-{block_id}")

        if target_block and target_block.isValid():
            self._smooth_scroll_to_block(target_block, align_top=align_top)

    def scroll_to_anchor(self, anchor_name: str, align_top: bool = True):
        clean_anchor = anchor_name.lstrip("#")
        target_block = self._find_block_by_anchor(clean_anchor)
        if target_block and target_block.isValid():
            self._smooth_scroll_to_block(target_block, align_top=align_top)
            return

        # Fallback: resolve native anchor offset invisibly and animate smoothly
        sb = self.browser.verticalScrollBar()
        old_val = sb.value()
        self.browser.setUpdatesEnabled(False)
        self.browser.scrollToAnchor(clean_anchor)
        target_val = sb.value()
        sb.setValue(old_val)
        self.browser.setUpdatesEnabled(True)
        self.smooth_scroller.scroll_to(target_val)

    def get_visible_block_id(self) -> int:
        """Returns the block index currently visible at the top of the viewport."""
        doc = self.browser.document()
        if not doc or doc.blockCount() == 0:
            return 0

        if self.view_mode == "document":
            sb = self.browser.verticalScrollBar()
            scroll_y = sb.value()
            sample_offset = 32
            canvas_y = scroll_y + sample_offset
            scale = max(0.1, self.browser._doc_zoom_pct / 100.0)
            scaled_h = self.browser._sheet_h * scale
            gap = self.browser._page_gap * scale
            stride = max(1.0, scaled_h + gap)
            p_idx = int(canvas_y // stride)
            pos_in_page = (canvas_y % stride) - (self.browser._margin_top * scale)
            in_page_y = max(0.0, min(self.browser._printable_h, pos_in_page / scale))
            doc_y = in_page_y + (p_idx * self.browser._printable_h)
            pos = doc.documentLayout().hitTest(QPointF(40, doc_y), Qt.FuzzyHit)
            b = doc.findBlock(pos)
            if b.isValid():
                return b.blockNumber()
        else:
            vp = self.browser.viewport()
            sample_y = max(15, min(60, vp.height() // 10))
            pt = QPoint(max(20, vp.width() // 4), sample_y)
            c = self.browser.cursorForPosition(pt)
            if c and not c.isNull():
                b = c.block()
                if b.isValid():
                    return b.blockNumber()

        return 0

    # ---- Find (Ctrl+F) host interface ------------------------------------------------
    def document(self):
        return self.browser.document()

    def focus_content(self):
        self.browser.setFocus()

    def open_find(self):
        seed = ""
        cur = self.browser.textCursor()
        if cur.hasSelection():
            txt = cur.selectedText()
            if " " not in txt and len(txt) <= 200:
                seed = txt
        self.find_bar.open_bar(seed)

    def locate_link(self, url: str):
        """Jump to where the script uses this link, with the Find bar's count and arrows."""
        self.find_bar.open_link(url)

    def _find_step(self, forward: bool):
        if not self.find_bar.isVisible():
            self.open_find()
            return
        self.find_bar.next_match() if forward else self.find_bar.prev_match()

    def position_find_bar(self):
        bar = self.find_bar
        bar.adjustSize()
        g = self.browser.geometry()
        sb_w = self.browser.verticalScrollBar().width() if self.browser.verticalScrollBar().isVisible() else 0
        bar.move(max(g.left(), g.right() - bar.width() - 18 - sb_w), g.top() + 6)

    def eventFilter(self, obj, event):
        if obj is self.browser and event.type() in (QEvent.Resize, QEvent.Move) and self.find_bar.isVisible():
            slide = getattr(self.find_bar, "_slide", None)
            if slide is None or slide.state() != QPropertyAnimation.Running:
                self.position_find_bar()
        return super().eventFilter(obj, event)

    def view_anchor_position(self) -> int:
        vp = self.browser.viewport()
        c = self.browser.cursorForPosition(QPoint(min(24, max(0, vp.width() - 1)), 8))
        return c.position() if c and not c.isNull() else 0

    def set_find_matches(self, cursors: List[QTextCursor], current: Optional[QTextCursor]):
        is_light = (self.view_mode == "document" and self.paper_theme == "light")
        others = []
        for c in cursors:
            sel = QTextEdit.ExtraSelection()
            sel.cursor = c
            sel.format.setBackground(QColor(234, 92, 0, 85) if is_light else QColor(234, 120, 20, 105))
            others.append(sel)
        if current is not None:
            cur_sel = QTextEdit.ExtraSelection()
            cur_sel.cursor = current
            cur_sel.format.setBackground(QColor(255, 140, 0, 235) if is_light else QColor(255, 165, 30, 235))
            cur_sel.format.setForeground(QColor("#111111"))
            # replace the "other" entry for the current match so it paints on top, not under
            others = [s for s in others if s.cursor.position() != current.position() or s.cursor.anchor() != current.anchor()]
            others.append(cur_sel)
        self._find_sels = others
        self._refresh_selections()

    def _refresh_selections(self):
        sels = list(self._find_sels)
        if self._pulse_sel is not None:
            sels.append(self._pulse_sel)
        self.browser.setExtraSelections(sels)
        if self.browser.viewport():
            self.browser.viewport().update()

    def reveal_find_match(self, cursor: QTextCursor):
        sb = self.browser.verticalScrollBar()
        vh = self.browser.viewport().height()
        if self.view_mode == "document":
            block = cursor.block()
            doc = self.browser.document()
            brect = doc.documentLayout().blockBoundingRect(block)
            printable_h = max(1.0, self.browser._printable_h)
            p_idx = int(brect.y() // printable_h)
            in_page_y = brect.y() % printable_h
            scale = self.browser._doc_zoom_pct / 100.0
            stride = self.browser._sheet_h * scale + self.browser._page_gap * scale
            y = self.browser._page_gap * scale + p_idx * stride + self.browser._margin_top * scale + in_page_y * scale
            h = 18.0 * scale
        else:
            r = self.browser.cursorRect(cursor)
            y = r.y() + sb.value()
            h = r.height()
        top_clear, bottom_clear = 64, 40  # keep out from under the floating bar
        if y - sb.value() >= top_clear and (y + h) - sb.value() <= vh - bottom_clear:
            return
        target = max(0, min(sb.maximum(), int(y + h / 2.0 - vh / 2.0)))
        self.smooth_scroller.scroll_to(target)

    def _pulse_highlight(self, cursor: QTextCursor):
        self._highlight_cursor = cursor
        self._pulse_duration_ms = 1400.0
        self._pulse_clock.restart()
        if not hasattr(self, '_pulse_timer') or self._pulse_timer is None:
            self._pulse_timer = QTimer(self)
            self._pulse_timer.setTimerType(Qt.PreciseTimer)
            self._pulse_timer.timeout.connect(self._step_pulse)
        self._pulse_timer.stop()
        self._last_pulse_alpha = -1
        self._apply_pulse_alpha(230)
        interval = max(16, get_display_frame_interval_ms(self))
        self._pulse_timer.start(interval)

    def _apply_pulse_alpha(self, alpha: int):
        if not hasattr(self, '_highlight_cursor') or self._highlight_cursor is None:
            return
        if getattr(self, '_last_pulse_alpha', None) == alpha:
            return
        self._last_pulse_alpha = alpha
        sel = QTextEdit.ExtraSelection()
        is_exact = self._highlight_cursor.hasSelection()
        is_light = (self.view_mode == "document" and self.paper_theme == "light")
        bg_col = QColor(245, 158, 11, alpha) if is_light else QColor(251, 191, 36, alpha)
        sel.format.setBackground(bg_col)
        if is_exact and alpha > 70:
            sel.format.setForeground(QColor("#000000"))
        sel.format.setProperty(QTextFormat.FullWidthSelection, not is_exact)
        sel.cursor = self._highlight_cursor
        self._pulse_sel = sel
        self._refresh_selections()

    def _step_pulse(self):
        elapsed = self._pulse_clock.nsecsElapsed() / 1_000_000.0
        if elapsed >= self._pulse_duration_ms:
            self._pulse_timer.stop()
            self._last_pulse_alpha = -1
            self._pulse_sel = None
            self._refresh_selections()
            return
        # Hold peak brightness during smooth scroll glide (first 450ms), then quadratic fade
        progress = elapsed / self._pulse_duration_ms
        hold_ratio = 450.0 / self._pulse_duration_ms
        if progress <= hold_ratio:
            alpha = 230
        else:
            fade_t = (progress - hold_ratio) / (1.0 - hold_ratio)
            inv = max(0.0, 1.0 - fade_t)
            alpha = max(0, int(round(230 * (inv * inv))))
        self._apply_pulse_alpha(alpha)

    def _effective_font_pt(self) -> float:
        if self.view_mode == "document":
            return 11.0
        return max(5.0, float(self.current_font_size))

    def set_linked_footage(self, linked_footage: Optional[Dict[str, str]], refresh: bool = True):
        """Footage bindings (link -> local file). Links bound to a photo render it inline."""
        new_map = dict(linked_footage or {})
        if new_map == self._linked_footage:
            return
        self._linked_footage = new_map
        if refresh and self._blocks and not self.is_edit_mode:
            scroll_pos = self.browser.verticalScrollBar().value()
            self._update_display()
            self.browser.verticalScrollBar().setValue(scroll_pos)

    def _on_zoom_changed(self, size: int):
        self.current_font_size = size
        scroll_pos = self.browser.verticalScrollBar().value()
        self._update_display()
        self.browser.verticalScrollBar().setValue(scroll_pos)

    def _update_display(self):
        if not self._raw_html and not self._blocks:
            return
        self._updating_programmatically = True
        try:
            self._style_header_controls()
            pal = ThemeManager.get_palette()
            if self.view_mode == "document":
                use_light_surface = (self.paper_theme == "light")
                body_color = "#0f172a" if use_light_surface else "#f1f5f9"
                font_family = "'Arial', 'Segoe UI Variable Text', 'Segoe UI', sans-serif"
            else:
                use_light_surface = not pal["is_dark"]
                body_color = pal["text"]
                font_family = "'Segoe UI Variable Text', 'Segoe UI', sans-serif"

            if self._blocks:
                inner_html = build_raw_html(
                    self._blocks,
                    self._link_colors,
                    light_paper=use_light_surface,
                    view_mode=self.view_mode,
                    vo_block_diffs=None if self.is_edit_mode else getattr(self, "_vo_block_diffs", None),
                    linked_footage=self._linked_footage,
                )
            else:
                inner_html = self._raw_html

            effective_pt = self._effective_font_pt()
            doc_font = self.browser.font()
            if effective_pt > 0:
                doc_font.setPointSizeF(effective_pt)
            self.browser.setFont(doc_font)
            self.browser.document().setDefaultFont(doc_font)

            b_pal = self.browser.palette()
            b_pal.setColor(QPalette.Text, QColor(body_color))
            b_pal.setColor(QPalette.Highlight, QColor(pal["accent"]))
            b_pal.setColor(QPalette.HighlightedText, QColor("#ffffff" if pal["is_dark"] else "#0b0f1a"))
            self.browser.setPalette(b_pal)

            scroll_pos = self.browser.verticalScrollBar().value()
            body_lh = "1.15" if self.view_mode == "document" else "1.4"
            self.browser.document().setDefaultStyleSheet(f"body, p, span {{ color: {body_color}; }}")
            wrapped = f"""
            <html>
            <head>
            <style>
                body, p, span {{ color: {body_color}; }}
                .active-sync {{ background-color: rgba(251, 191, 36, 0.25); border-left: 4px solid #f59e0b; }}
                .notes-badge {{ background-color: #fbbf24; color: #000; border-radius: 99px; }}
            </style>
            </head>
            <body style='font-family: {font_family}; font-size: {effective_pt}pt; line-height: {body_lh}; color: {body_color};'>
                {inner_html}
            </body>
            </html>
            """
            self.browser.reset_photo_resources()
            self.browser.setHtml(wrapped)
            self._attach_block_user_data()
            self._strike_excluded_timestamps()
            self.browser.set_page_layout(
                self.view_mode,
                self.paper_theme,
                self._page_geometry,
                self.current_font_size,
                self.current_doc_zoom
            )
            self.browser.verticalScrollBar().setValue(scroll_pos)
            self.browser._update_current_page_from_scroll()
        finally:
            self._updating_programmatically = False

    def _on_anchor_clicked(self, url: QUrl):
        if not self.is_edit_mode:
            self.browser.clearFocus()
        raw_url = url.toString()
        if raw_url.startswith("time:"):
            tc_part = raw_url.replace("time:", "")
            sync_id = None
            if "?sync=" in tc_part:
                parts = tc_part.split("?sync=")
                tc_str = parts[0]
                try:
                    sync_id = int(parts[1])
                except (ValueError, TypeError):
                    sync_id = None
            else:
                tc_str = tc_part
            safe_copy_to_clipboard(tc_str)
            self.copy_feedback_requested.emit(tc_str)
            if sync_id is not None:
                self.timestamp_sync_clicked.emit(tc_str, sync_id)
            else:
                self.timestamp_clicked.emit(tc_str)
        elif raw_url.startswith("http://") or raw_url.startswith("https://"):
            import webbrowser
            webbrowser.open(raw_url)
        else:
            self.scroll_to_anchor(raw_url)

    def _show_photo_menu(self, path: str, global_pos):
        """Right-click options for a photo in the script: censor controls and file actions."""
        pal = ThemeManager.get_palette()
        accent = pal.get("accent", "#38bdf8")
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: #1e1b1e;
                color: #ffffff;
                border: 1px solid #4c3d4c;
                border-radius: 8px;
                padding: 4px;
            }}
            QMenu::item:selected {{
                background-color: {accent};
                color: #ffffff;
                border-radius: 4px;
            }}
            QMenu::item:disabled {{ color: #7c7480; }}
            QMenu::separator {{ height: 1px; background: #4c3d4c; margin: 4px 6px; }}
        """)

        manual = photo_censor.manual(path)
        hidden = photo_censor.is_hidden(path)
        model_ready = photo_censor.model_ready()

        act_toggle = menu.addAction("Show Photo" if hidden else "Hide Photo")
        menu.addSeparator()
        act_censor = menu.addAction("Always Censor This Photo")
        act_censor.setCheckable(True)
        act_censor.setChecked(manual == MANUAL_CENSOR)
        act_safe = menu.addAction("Never Censor This Photo")
        act_safe.setCheckable(True)
        act_safe.setChecked(manual == MANUAL_SAFE)
        act_reset = menu.addAction("Reset to Automatic")
        act_reset.setEnabled(manual is not None)
        act_rescan = menu.addAction("Re-check Photo")
        act_rescan.setEnabled(model_ready and photo_censor.auto_enabled())
        menu.addSeparator()
        act_copy = menu.addAction("Copy File Path")
        act_reveal = menu.addAction("Show in Folder")
        menu.addSeparator()
        act_auto = menu.addAction("Auto-Censor Sensitive Photos")
        act_auto.setCheckable(True)
        act_auto.setChecked(photo_censor.auto_enabled())
        act_download = None
        if not model_ready:
            if photo_censor.is_downloading():
                act_download = menu.addAction("Cancel Auto-Censor Model Download")
            else:
                act_download = menu.addAction(f"Download Auto-Censor Model ({MODEL_SIZE_DISPLAY})")

        res = menu.exec(global_pos)
        if res is None:
            return
        if res == act_toggle:
            photo_censor.toggle_hidden(path)
        elif res == act_censor:
            photo_censor.set_manual(path, None if manual == MANUAL_CENSOR else MANUAL_CENSOR)
        elif res == act_safe:
            photo_censor.set_manual(path, None if manual == MANUAL_SAFE else MANUAL_SAFE)
        elif res == act_reset:
            photo_censor.set_manual(path, None)
        elif res == act_rescan:
            photo_censor.rescan(path)
        elif res == act_copy:
            safe_copy_to_clipboard(os.path.normpath(path))
            self.copy_feedback_requested.emit("Copied Path!")
        elif res == act_reveal:
            import subprocess
            try:
                subprocess.Popen(f'explorer.exe /select,"{os.path.normpath(path)}"')
            except Exception:
                QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))
        elif res == act_auto:
            photo_censor.set_auto_enabled(not photo_censor.auto_enabled())
        elif act_download is not None and res == act_download:
            if photo_censor.is_downloading():
                photo_censor.cancel_download()
            else:
                photo_censor.download_model()

    def _show_context_menu(self, pos):
        photo_path = self.browser._image_file_at(QPointF(pos))
        if photo_path:
            self._show_photo_menu(photo_path, self.browser.mapToGlobal(pos))
            return

        cursor = self.browser.textCursor()
        selected_text = cursor.selectedText().strip().replace('\u2029', ' ')

        from ..theme import ThemeManager
        pal = ThemeManager.get_palette()
        accent = pal.get("accent", "#38bdf8")

        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: #1e1b1e;
                color: #ffffff;
                border: 1px solid #4c3d4c;
                border-radius: 8px;
                padding: 4px;
            }}
            QMenu::item:selected {{
                background-color: {accent};
                color: #ffffff;
                border-radius: 4px;
            }}
        """)

        timestamp_actions = [(menu.addAction(label), run) for label, run in self.timestamp_menu_choices(pos)]
        if timestamp_actions:
            menu.addSeparator()

        action_copy = menu.addAction("Copy (Ctrl+C)" if selected_text else "Copy Script (Ctrl+C)")
        action_select_all = menu.addAction("Select All (Ctrl+A)")
        action_edit_toggle = menu.addAction("Exit Edit Mode" if self.is_edit_mode else "Edit Script (Ctrl+E)")
        action_save = menu.addAction("Save (Ctrl+S)") if self.is_edit_mode else None
        action_note = None
        if selected_text:
            action_note = menu.addAction(f"Add Note: '{selected_text[:22]}...'")

        res = menu.exec(self.browser.mapToGlobal(pos))
        for action, run in timestamp_actions:
            if res is action or (res is not None and res == action):
                run()
                return
        if res == action_copy:
            self.copy_selection()
        elif res == action_select_all:
            self._on_select_all()
        elif res == action_edit_toggle:
            self.toggle_edit_mode()
        elif action_save and res == action_save:
            self.save_edits()
        elif action_note and res == action_note:
            # where the selection starts, so "Script order" can place the note in the script
            start_block = cursor.document().findBlock(cursor.selectionStart())
            ud = start_block.userData()
            block_id = ud.block_id if isinstance(ud, ScriptBlockUserData) and ud.block_id is not None else start_block.blockNumber()
            self.add_note_requested.emit(selected_text, int(block_id))
