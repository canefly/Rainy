import os
import webbrowser
from typing import List, Optional
from PySide6.QtCore import Qt, QTimer, Signal, QUrl, QSize, QEvent, QItemSelection, QItemSelectionModel, QPointF, QRectF
from PySide6.QtGui import QDesktopServices, QColor, QPainter, QPen, QFontMetrics
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QTableView,
    QHeaderView, QAbstractItemView, QSizePolicy, QApplication, QStyle,
    QStyledItemDelegate, QStyleOptionViewItem
)
from qfluentwidgets import (
    PushButton, ToolButton, CheckBox, ComboBox, SearchLineEdit,
    FluentIcon, RoundMenu, Action, SmoothScrollDelegate, HyperlinkButton, TransparentToolButton
)

import threading
from qfluentwidgets import MessageBox
from ....core import audio_timestamps
from ....core.ffmpeg_encoder import TranscodeConfig
from ...theme import ThemeManager
from ....core.footage_matcher import FootageMatchItem
from ....core.render_queue import render_queue
from ..widgets import safe_copy_to_clipboard, GpuSmoothScroller, MiddleClickAutoScroller
from .library_model import FootageLibraryModel
from .action_bar import BulkActionBar
from .queue_strip import ElidedLabel


class LibraryCheckDelegate(QStyledItemDelegate):
    """Draws the checkbox column: accent-filled box when ticked, outlined box when not.

    Qt's default indicator all but disappears on the dark background. Clicks are
    handled by the stage's event filter, so this only paints.
    """

    BOX = 16

    def __init__(self, parent=None):
        super().__init__(parent)
        self.set_colors("#4391E0", True)

    def set_colors(self, accent: str, is_dark: bool):
        self.fill = QColor(accent)
        # Some themes have a near-white accent, where a white tick would vanish
        self.tick = QColor("#16181d" if self.fill.lightnessF() > 0.7 else "#ffffff")
        self.outline = QColor(255, 255, 255, 140) if is_dark else QColor(0, 0, 0, 120)

    def paint(self, painter, option, index):
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        checked = opt.checkState == Qt.Checked
        opt.features &= ~QStyleOptionViewItem.HasCheckIndicator
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, opt, painter, opt.widget)  # row background and hairline

        draw_check_box(painter, QRectF(opt.rect), self.fill, self.tick, self.outline,
                       2 if checked else 0)


def draw_check_box(painter, rect: QRectF, fill, tick, outline, state: int, size: int = 16):
    """Accent box (state 2 = ticked, 1 = partial dash, 0 = empty outline) centred in `rect`."""
    box = QRectF(0, 0, size, size)
    box.moveCenter(rect.center())
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    if state:
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(box, 4, 4)
        pen = QPen(tick, 2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        x, y = box.x(), box.y()
        if state == 2:
            painter.drawPolyline([QPointF(x + 3.6, y + 8.4), QPointF(x + 6.6, y + 11.4), QPointF(x + 12.4, y + 4.9)])
        else:
            painter.drawLine(QPointF(x + 4, y + 8), QPointF(x + 12, y + 8))
    else:
        painter.setPen(QPen(outline, 1.2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box.adjusted(0.6, 0.6, -0.6, -0.6), 4, 4)
    painter.restore()


class CheckHeaderView(QHeaderView):
    """Horizontal header whose first column is a select-all checkbox (none / some / all)."""
    toggle_all_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._state = 0
        self._colors = (QColor("#4391E0"), QColor("#ffffff"), QColor(255, 255, 255, 140))
        self.setSectionsClickable(True)

    def set_colors(self, accent: str, is_dark: bool):
        fill = QColor(accent)
        tick = QColor("#16181d" if fill.lightnessF() > 0.7 else "#ffffff")
        outline = QColor(255, 255, 255, 140) if is_dark else QColor(0, 0, 0, 120)
        self._colors = (fill, tick, outline)
        self.viewport().update()

    def set_state(self, state: int):
        if state != self._state:
            self._state = state
            self.viewport().update()

    def paintSection(self, painter, rect, logicalIndex):
        super().paintSection(painter, rect, logicalIndex)
        if logicalIndex == 0:
            draw_check_box(painter, QRectF(rect), *self._colors, self._state)

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.logicalIndexAt(e.position().toPoint()) == 0:
            self.toggle_all_requested.emit()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        if self.logicalIndexAt(e.position().toPoint()) == 0:
            e.accept()
            return
        super().mouseReleaseEvent(e)


class FootageLibraryStage(QWidget):
    """
    Stage B: Footage Library & Media Audit Explorer.
    Provides a fast QTableView with smooth pixel scrolling, multi-select, quick filters,
    dismissible VFR selection hint, and BulkActionBar for batch re-encoding/explorer operations.
    Strictly no emojis.
    """
    _audio_scan_done = Signal()
    batch_transcode_requested = Signal(list, str)  # (List[FootageMatchItem], preset_mode: "cfr" | "compress" | "custom")
    reveal_requested = Signal(str)                 # file_path
    locate_requested = Signal(object)              # FootageMatchItem
    unlink_requested = Signal(list)                # List[FootageMatchItem]
    properties_requested = Signal(object)          # FootageMatchItem
    switch_to_relink_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._vfr_hint_dismissed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # 1. Filter / sort and search live in the window's header row (the dialog adopts them via
        #    header_widgets()), so the page itself starts with the data. "By Folder" is a view
        #    mode of the same dropdown, like "Largest First".
        self.filter_combo = ComboBox(self)
        self.filter_combo.addItems([
            "All Clips",
            "VFR Warning Only",
            "Interlaced Only",
            "Missing / Offline",
            "Largest First",
            "Video Only",
            "Photos Only",
            "Grouped by Folder",
        ])
        self.filter_combo.setFixedWidth(160)
        self.filter_combo.setFixedHeight(32)
        self.filter_combo.setToolTip("Filter and sort the list")
        self.filter_combo.currentIndexChanged.connect(self._apply_filters)

        self.search_edit = SearchLineEdit(self)
        self.search_edit.setPlaceholderText("Search clips")
        self.search_edit.setToolTip("Search filename, folder or script title")
        self.search_edit.setFixedHeight(32)
        self.search_edit.textChanged.connect(self._apply_filters)

        # Clip count + size on disk: shown in the window's footer (set_summary feeds it)
        self.summary_text = "No clips linked yet"

        # Dismissible VFR / interlaced / uneven-audio notice
        self.vfr_banner = QFrame(self)
        self.vfr_banner.setObjectName("LibraryVfrBanner")
        self.vfr_banner.setFixedHeight(34)
        self.vfr_banner.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        vb_layout = QHBoxLayout(self.vfr_banner)
        vb_layout.setContentsMargins(12, 0, 4, 0)
        vb_layout.setSpacing(8)

        self.vfr_banner_lbl = ElidedLabel("0 clips are VFR", self.vfr_banner)
        vb_layout.addWidget(self.vfr_banner_lbl, 1, Qt.AlignVCenter)

        self.select_vfr_btn = HyperlinkButton("", "Select flagged clips", self.vfr_banner)
        self.select_vfr_btn.setFixedHeight(26)
        self.select_vfr_btn.clicked.connect(self._on_select_vfr_clicked)
        vb_layout.addWidget(self.select_vfr_btn, 0, Qt.AlignVCenter)

        self.dismiss_vfr_btn = TransparentToolButton(FluentIcon.CLOSE, self.vfr_banner)
        self.dismiss_vfr_btn.setFixedSize(26, 26)
        self.dismiss_vfr_btn.setIconSize(QSize(10, 10))
        self.dismiss_vfr_btn.setToolTip("Dismiss")
        self.dismiss_vfr_btn.clicked.connect(self._on_dismiss_vfr_hint)
        vb_layout.addWidget(self.dismiss_vfr_btn, 0, Qt.AlignVCenter)

        self.vfr_banner.hide()
        layout.addWidget(self.vfr_banner, 0)

        # Offline / missing notice (Fixed height so it never stretches vertically)
        self.offline_banner = QFrame(self)
        self.offline_banner.setObjectName("LibraryOfflineBanner")
        self.offline_banner.setFixedHeight(34)
        self.offline_banner.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        ob_layout = QHBoxLayout(self.offline_banner)
        ob_layout.setContentsMargins(12, 0, 4, 0)
        ob_layout.setSpacing(8)

        self.offline_banner_lbl = ElidedLabel("All media files are active and verified on disk.", self.offline_banner)
        ob_layout.addWidget(self.offline_banner_lbl, 1, Qt.AlignVCenter)

        self.back_relink_btn = HyperlinkButton("", "Fix in Relink", self.offline_banner)
        self.back_relink_btn.setFixedHeight(26)
        self.back_relink_btn.clicked.connect(self.switch_to_relink_requested.emit)
        ob_layout.addWidget(self.back_relink_btn, 0, Qt.AlignVCenter)

        self.offline_banner.hide()
        layout.addWidget(self.offline_banner, 0)

        # Contextual bulk action bar: only in the layout while something is selected (Appears when >=1 items are selected)
        self.action_bar = BulkActionBar(self)
        self.action_bar.reencode_requested.connect(self._trigger_reencode)
        self.action_bar.reveal_requested.connect(self._on_bulk_reveal)
        self.action_bar.open_requested.connect(self._on_bulk_open)
        self.action_bar.copy_path_requested.connect(self._on_bulk_copy_path)
        self.action_bar.properties_requested.connect(self._on_bulk_properties)
        self.action_bar.unlink_requested.connect(self._on_bulk_unlink)
        self.action_bar.clear_selection_requested.connect(self._clear_all_selections)
        layout.addWidget(self.action_bar, 0)

        # 5. High-Performance QTableView + FootageLibraryModel + Smooth Pixel Scrolling
        self.model = FootageLibraryModel(self)
        self.table = QTableView(self)
        self.table.setObjectName("FootageLibraryTable")
        self.table.setModel(self.model)
        self.check_delegate = LibraryCheckDelegate(self.table)
        self.table.setItemDelegateForColumn(FootageLibraryModel.COL_CHECK, self.check_delegate)
        self.check_header = CheckHeaderView(self.table)
        self.check_header.toggle_all_requested.connect(self._on_header_toggle_all)
        self.table.setHorizontalHeader(self.check_header)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setAlternatingRowColors(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.setMinimumHeight(120)
        self.table.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        self.table.doubleClicked.connect(self._on_table_double_clicked)
        self.table.clicked.connect(self._on_table_clicked)

        # Attach Fluent ScrollBar styling but disable its 60fps QTimer step-loop,
        # and drive wheel scrolling with the native VSync GpuSmoothScroller (same as TimelineList)
        self.scroll_delegate = SmoothScrollDelegate(self.table, useAni=True)
        try:
            from qfluentwidgets.common.smooth_scroll import SmoothMode
            self.scroll_delegate.verticalSmoothScroll.setSmoothMode(SmoothMode.NO_SMOOTH)
        except Exception:
            pass
        if self.table.viewport():
            self.table.viewport().setAttribute(Qt.WA_StaticContents, True)
        if self.table.verticalScrollBar():
            self.table.verticalScrollBar().setSingleStep(16)
        self.smooth_scroller = GpuSmoothScroller(self.table, self)
        self.smooth_scroller.enable_smooth_wheel = True
        self.middle_scroller = MiddleClickAutoScroller(self.table, self)

        hdr = self.check_header
        hdr.setHighlightSections(False)
        hdr.setStretchLastSection(False)
        hdr.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        hdr.setFixedHeight(30)
        hdr.setMinimumSectionSize(30)
        M = FootageLibraryModel
        # Name takes whatever is left; the others are as wide as their content needs
        # (status is measured from its text in _fit_status_column so it is never cut off).
        widths = {
            M.COL_CHECK: 36, M.COL_FOLDER: 100, M.COL_FORMAT: 156,
            M.COL_DURATION: 76, M.COL_SIZE: 84, M.COL_FLAGS: 96,
        }
        for col, w in widths.items():
            hdr.setSectionResizeMode(col, QHeaderView.Fixed)
            self.table.setColumnWidth(col, w)
        hdr.setSectionResizeMode(M.COL_NAME, QHeaderView.Stretch)
        self.model.modelReset.connect(self._fit_status_column)
        self.model.dataChanged.connect(lambda *_: self._fit_status_column())
        self.table.installEventFilter(self)

        # Row selection is the single source of truth; checkboxes mirror it.
        self.table.selectionModel().selectionChanged.connect(self._on_table_selection_changed)
        self.table.viewport().installEventFilter(self)
        self.model.selection_changed.connect(self._sync_selection_state)

        layout.addWidget(self.table, 1)

        # Live refresh on render queue updates
        render_queue.queue_changed.connect(self.model.refresh_rows)
        render_queue.job_progress.connect(lambda *_: self.model.refresh_rows())
        self._audio_scanned = set()
        self._audio_scan_done.connect(self._on_audio_scan_done)

        self.apply_theme()

    def set_items(self, items: List[FootageMatchItem]):
        keep = self.model.get_checked_items()
        self.model.set_items(items)
        self._select_items(keep)
        self.update_banners()
        self._scan_audio_timestamps()

    def _scan_audio_timestamps(self):
        """Checks clips not checked before for uneven audio timestamps, off the UI thread."""
        import sys
        if "pytest" in sys.modules:
            return                        # ffprobe would hold test files open while tests move and delete them
        paths = [
            it.matched_path for it in self.model._all_items
            if self.model._is_item_online(it) and not self.model.is_still(it)
            and audio_timestamps.cached_drift(it.matched_path) is None
            and it.matched_path not in self._audio_scanned
        ]
        if not paths:
            return
        self._audio_scanned.update(paths)

        def work():
            for path in paths:
                audio_timestamps.drift_seconds(path)
            try:
                self._audio_scan_done.emit()
            except RuntimeError:
                pass                      # the window was closed meanwhile

        threading.Thread(target=work, daemon=True).start()

    def _on_audio_scan_done(self):
        self.model.refresh_rows()
        self.update_banners()

    def _is_uneven(self, it) -> bool:
        return (self.model._is_item_online(it) and not self.model.is_still(it)
                and audio_timestamps.is_uneven(audio_timestamps.cached_drift(it.matched_path)))

    def _fix_uneven_audio(self, items):
        paths = [it.matched_path for it in items]
        n = len(paths)
        box = MessageBox(
            "Fix uneven audio",
            f"Rebuild the audio of {n} clip{'s' if n != 1 else ''} so Premiere and Rainy agree on where every word is? "
            "The video is not re-encoded, and each original goes to the Recycle Bin.\n\n"
            "Don't run this on a project you have already cut in Premiere: your manual sync fixes would then be off.",
            self.window(),
        )
        if not box.exec():
            return
        _added, skipped = render_queue.enqueue(paths, TranscodeConfig(audio_mode="fix"))
        if skipped:
            warn = MessageBox("Some clips were skipped",
                              "\n".join(f"{os.path.basename(p)}: {why}" for p, why in skipped), self.window())
            warn.cancelButton.hide()
            warn.exec()

    def set_summary(self, clip_count: int, size_display: str):
        """Stores the one-line clip count / size text; the window shows it in its footer."""
        if clip_count <= 0:
            self.summary_text = "No clips linked yet"
        else:
            self.summary_text = f"{clip_count} clip{'s' if clip_count != 1 else ''}  ·  {size_display} on disk"

    def header_widgets(self):
        """Filter dropdown and search field, for the window to place in its header row."""
        return [self.filter_combo, self.search_edit]

    def update_banners(self):
        items = self.model._all_items
        vfr_count = sum(
            1 for it in items
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path) and it.is_vfr
            and not self.model.is_still(it)
        )
        interlaced_count = sum(
            1 for it in items
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path) and getattr(it, "is_interlaced", False)
            and not self.model.is_still(it)
        )
        offline_count = sum(
            1 for it in items
            if not (it.is_matched and it.matched_path and os.path.isfile(it.matched_path))
        )

        uneven_count = sum(1 for it in items if self._is_uneven(it))

        if (vfr_count > 0 or interlaced_count > 0 or uneven_count > 0) and not self._vfr_hint_dismissed:
            parts = []
            if uneven_count > 0:
                parts.append(f"{uneven_count} uneven-audio")
            if vfr_count > 0:
                parts.append(f"{vfr_count} VFR")
            if interlaced_count > 0:
                parts.append(f"{interlaced_count} interlaced")
            n = uneven_count + vfr_count + interlaced_count
            what = "drift or comb" if (vfr_count or interlaced_count) else "drift"
            self.vfr_banner_lbl.setText(
                f"{' and '.join(parts)} clip{'s' if n != 1 else ''} may {what} in Premiere. Fix before cutting."
            )
            self.vfr_banner.show()
        else:
            self.vfr_banner.hide()

        if offline_count > 0:
            self.offline_banner_lbl.setText(
                f"{offline_count} file{'s are' if offline_count != 1 else ' is'} missing or offline on disk."
            )
            self.offline_banner.show()
        else:
            self.offline_banner.hide()

    def _on_select_vfr_clicked(self):
        self._select_items([
            it for it in self.model._all_items
            if self.model._is_item_online(it) and not self.model.is_still(it)
            and (it.is_vfr or getattr(it, "is_interlaced", False) or self._is_uneven(it))
        ])

    # ------------------------------------------------------------------
    # Selection <-> checkbox sync
    # ------------------------------------------------------------------
    def _on_table_selection_changed(self, *_):
        sm = self.table.selectionModel()
        items = [self.model.item_at(i.row()) for i in sm.selectedRows()] if sm else []
        self.model.set_checked_items([it for it in items if it])  # emits selection_changed -> action bar
        all_visible = self.model.rowCount() > 0 and len(items) == self.model.rowCount()
        self.check_header.set_state(2 if all_visible else (1 if items else 0))

    def _select_items(self, items: List[FootageMatchItem]):
        """Selects the visible rows for `items` (checkboxes follow via the mirror)."""
        sm = self.table.selectionModel()
        if not sm:
            return
        wanted = {it.norm_url for it in items}
        sel = QItemSelection()
        last_col = self.model.columnCount() - 1
        for row in range(self.model.rowCount()):
            it = self.model.item_at(row)
            if it and it.norm_url in wanted:
                sel.select(self.model.index(row, 0), self.model.index(row, last_col))
        sm.select(sel, QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows)
        if not wanted:
            self._on_table_selection_changed()

    def eventFilter(self, obj, e):
        if obj is self.table and e.type() == QEvent.Resize:
            QTimer.singleShot(0, self._fit_columns_to_width)  # viewport has its new width only after this event
        # Clicking the checkbox column toggles just that row (like Ctrl+click) instead of
        # replacing the selection; swallow the rest so the delegate doesn't toggle it twice.
        if obj is self.table.viewport() and e.type() in (
            QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick
        ):
            if e.button() == Qt.LeftButton:
                idx = self.table.indexAt(e.position().toPoint())
                if idx.isValid() and idx.column() == FootageLibraryModel.COL_CHECK:
                    if e.type() == QEvent.MouseButtonPress:
                        self.table.selectionModel().select(
                            idx, QItemSelectionModel.Toggle | QItemSelectionModel.Rows
                        )
                    return True
        return super().eventFilter(obj, e)

    def _on_dismiss_vfr_hint(self):
        self._vfr_hint_dismissed = True
        self.vfr_banner.hide()

    def set_all_selected(self, selected: bool):
        if selected:
            self.table.selectAll()
        else:
            self.table.clearSelection()

    def _on_header_toggle_all(self):
        # Anything short of "all selected" selects all; a full selection clears
        sm = self.table.selectionModel()
        n = len(sm.selectedRows()) if sm else 0
        self.set_all_selected(not (self.model.rowCount() > 0 and n == self.model.rowCount()))

    def _fit_status_column(self):
        """Sizes the status column to its longest text so e.g. 'UNEVEN AUDIO' is never cut off."""
        M = FootageLibraryModel
        fm = QFontMetrics(self.model._FONT_BY_COL[M.COL_FLAGS] or self.table.font())
        widest = max((fm.horizontalAdvance(r[M.COL_FLAGS]) for r in self.model._row_display_cache), default=0)
        want = max(72, min(280, widest + 24))  # 16px cell padding + a little air
        if self.table.columnWidth(M.COL_FLAGS) != want:
            self.table.setColumnWidth(M.COL_FLAGS, want)
        self._fit_columns_to_width()

    def _fit_columns_to_width(self):
        """On a narrow window Folder, then Format, give way so the name keeps at least ~200px."""
        M = FootageLibraryModel
        t = self.table
        avail = t.viewport().width()
        if avail <= 0:
            return
        fixed = {c: t.columnWidth(c) for c in (M.COL_CHECK, M.COL_DURATION, M.COL_SIZE, M.COL_FLAGS)}
        base = sum(fixed.values())
        hide_folder = avail - base - 100 - 156 < 200
        hide_format = hide_folder and (avail - base - 156 < 200)
        for col, hide, w in ((M.COL_FOLDER, hide_folder, 100), (M.COL_FORMAT, hide_format, 156)):
            if t.isColumnHidden(col) != hide:
                t.setColumnHidden(col, hide)
                if not hide:
                    t.setColumnWidth(col, w)
                t.horizontalHeader().viewport().update()
                t.viewport().update()

    def _apply_filters(self, *_):
        idx = self.filter_combo.currentIndex()
        modes = {0: "ALL", 1: "VFR", 2: "INTERLACED", 3: "OFFLINE", 4: "LARGEST", 5: "VIDEO", 6: "PHOTO", 7: "ALL"}
        mode = modes.get(idx, "ALL")
        keep = self.model.get_checked_items()
        self.model.set_filter(
            mode=mode,
            search_query=self.search_edit.text(),
            group_by_folder=(idx == 7),
        )
        self._select_items(keep)  # model reset drops the view selection; restore visible picks

    def get_effective_selected_items(self) -> List[FootageMatchItem]:
        """Combines checkbox-checked items and Ctrl/Shift highlighted table rows."""
        checked = self.model.get_checked_items()
        seen = {it.norm_url for it in checked}
        result = list(checked)

        if self.table.selectionModel():
            for idx in self.table.selectionModel().selectedRows():
                it = self.model.item_at(idx.row())
                if it and it.norm_url not in seen:
                    seen.add(it.norm_url)
                    result.append(it)
        return result

    def _sync_selection_state(self, *_):
        selected = self.get_effective_selected_items()
        online = [
            it for it in selected
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path)
        ]
        reencodable = [it for it in online if not self.model.is_still(it)]
        single_still = len(selected) == 1 and len(online) == 1 and self.model.is_still(online[0])
        self.action_bar.set_selection_count(len(selected), len(online), len(reencodable), single_still)

    def _clear_all_selections(self):
        self.check_header.set_state(0)
        if self.table.selectionModel():
            self.table.selectionModel().clearSelection()
        self.model.clear_selection()

    def _on_table_clicked(self, index):
        # Checkbox-column clicks are handled in eventFilter; row clicks via selection sync.
        return

    def _on_table_double_clicked(self, index):
        if not index.isValid():
            return
        it = self.model.item_at(index.row())
        if not it:
            return
        if it.is_matched and it.matched_path and os.path.isfile(it.matched_path):
            self._open_file_in_os(it.matched_path)
        else:
            self.locate_requested.emit(it)

    def _open_file_in_os(self, path: str):
        if not path or not os.path.isfile(path):
            return
        abs_p = os.path.abspath(path)
        if os.name == "nt":
            try:
                os.startfile(abs_p)
                return
            except Exception:
                pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(abs_p))

    def _trigger_reencode(self):
        selected = self.get_effective_selected_items()
        online = [
            it for it in selected
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path)
        ]
        online = [it for it in online if not self.model.is_still(it)]  # photos can't be re-encoded
        if not online:
            return
        # Default to CFR preset if any selected clip is VFR, else custom/global settings
        preset_mode = "cfr" if any(it.is_vfr for it in online) else "custom"
        self.batch_transcode_requested.emit(online, preset_mode)

    def _on_bulk_reveal(self):
        selected = self.get_effective_selected_items()
        online = [
            it for it in selected
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path)
        ]
        if len(online) == 1:
            self.reveal_requested.emit(online[0].matched_path)

    def _on_bulk_open(self):
        selected = self.get_effective_selected_items()
        online = [
            it for it in selected
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path)
        ]
        if len(online) == 1:
            self._open_file_in_os(online[0].matched_path)

    def _on_bulk_copy_path(self):
        selected = self.get_effective_selected_items()
        paths = [os.path.abspath(it.matched_path) for it in selected if it.matched_path]
        if paths:
            safe_copy_to_clipboard("\n".join(paths))

    def _on_bulk_properties(self):
        selected = self.get_effective_selected_items()
        if selected:
            self.properties_requested.emit(selected[0])

    def _on_bulk_unlink(self):
        selected = self.get_effective_selected_items()
        if selected:
            self.unlink_requested.emit(selected)

    def _on_table_context_menu(self, pos):
        idx = self.table.indexAt(pos)
        if idx.isValid():
            row_item = self.model.item_at(idx.row())
            selected = self.get_effective_selected_items()
            if row_item and all(it.norm_url != row_item.norm_url for it in selected):
                selected = [row_item]
        else:
            selected = self.get_effective_selected_items()

        if not selected:
            return

        online = [
            it for it in selected
            if it.is_matched and it.matched_path and os.path.isfile(it.matched_path)
        ]
        single = selected[0] if len(selected) == 1 else None
        is_single_online = (len(selected) == 1 and len(online) == 1)

        menu = RoundMenu(parent=self)

        videos = [it for it in online if not self.model.is_still(it)]
        stills_skipped = len(online) - len(videos)
        if videos:
            re_lbl = f"Re-encode {len(videos)} Clips..." if len(videos) > 1 else "Re-encode Clip..."
            if stills_skipped:
                re_lbl = re_lbl.replace("...", f" (skips {stills_skipped} photo{'s' if stills_skipped != 1 else ''})...")
            preset = "cfr" if any(it.is_vfr for it in videos) else "custom"
            re_act = Action(FluentIcon.MOVIE, re_lbl, menu)
            re_act.triggered.connect(lambda: self.batch_transcode_requested.emit(videos, preset))
            menu.addAction(re_act)
            uneven = [it for it in videos if self._is_uneven(it)]
            if uneven:
                fix_lbl = f"Fix uneven audio ({len(uneven)} clips)..." if len(uneven) > 1 else "Fix uneven audio..."
                fix_act = Action(FluentIcon.MUSIC, fix_lbl, menu)
                fix_act.triggered.connect(lambda *_: self._fix_uneven_audio(uneven))
                menu.addAction(fix_act)
            menu.addSeparator()

        if online:

            rev_act = Action(FluentIcon.FOLDER, "Show in File Explorer", menu)
            rev_act.setEnabled(is_single_online)
            if is_single_online:
                rev_act.triggered.connect(lambda: self.reveal_requested.emit(online[0].matched_path))
            menu.addAction(rev_act)

            single_still = is_single_online and self.model.is_still(online[0])
            open_act = Action(
                FluentIcon.PHOTO if single_still else FluentIcon.PLAY,
                "Open in Photo Viewer" if single_still else "Open in Default Player",
                menu,
            )
            open_act.setEnabled(is_single_online)
            if is_single_online:
                open_act.triggered.connect(lambda: self._open_file_in_os(online[0].matched_path))
            menu.addAction(open_act)

            cp_act = Action(FluentIcon.COPY, "Copy Local Path(s)", menu)
            cp_act.triggered.connect(
                lambda: safe_copy_to_clipboard(
                    "\n".join(os.path.abspath(it.matched_path) for it in online if it.matched_path)
                )
            )
            menu.addAction(cp_act)

        if single:
            menu.addSeparator()
            loc_act = Action(FluentIcon.FOLDER_ADD, "Locate / Relink File Manually...", menu)
            loc_act.triggered.connect(lambda: self.locate_requested.emit(single))
            menu.addAction(loc_act)

            src_act = Action(FluentIcon.SHARE, "Open Source Link in Browser", menu)
            src_act.triggered.connect(lambda: webbrowser.open(single.url))
            menu.addAction(src_act)

            prop_act = Action(FluentIcon.INFO, "Properties & Details...", menu)
            prop_act.triggered.connect(lambda: self.properties_requested.emit(single))
            menu.addAction(prop_act)

        menu.addSeparator()
        un_lbl = f"Unlink {len(selected)} Files" if len(selected) > 1 else "Unlink File"
        un_act = Action(FluentIcon.DELETE, un_lbl, menu)
        un_act.triggered.connect(lambda: self.unlink_requested.emit(selected))
        menu.addAction(un_act)

        menu.exec(self.table.viewport().mapToGlobal(pos), ani=False)

    def apply_theme(self):
        pal = ThemeManager.get_palette()
        text_col = pal.get("text", "#ffffff")
        muted_col = pal.get("muted", "#94a3b8")
        is_dark = pal.get("is_dark", True)
        line_col = "rgba(255, 255, 255, 0.07)" if is_dark else "rgba(0, 0, 0, 0.08)"
        row_line = "rgba(255, 255, 255, 0.05)" if is_dark else "rgba(0, 0, 0, 0.06)"
        hover_col = "rgba(255, 255, 255, 0.04)" if is_dark else "rgba(0, 0, 0, 0.04)"

        # Notices: soft tint, no outline, same height as a toolbar row
        self.vfr_banner.setStyleSheet("""
            QFrame#LibraryVfrBanner {
                background-color: rgba(251, 191, 36, 0.08);
                border: none;
                border-radius: 6px;
            }
        """)
        self.vfr_banner_lbl.setStyleSheet("color: #fbbf24; font-size: 12px; border: none; background: transparent;")
        # Fluent's link button keeps ~11px of vertical padding, which leaves a 26px button too little room for its
        # text: the letters touch the edges. Fixed padding, a 13px font and the theme colour keep it readable.
        from qfluentwidgets import themeColor
        for link_btn in (self.select_vfr_btn, self.back_relink_btn):
            link_btn.setStyleSheet(
                "HyperlinkButton { background: transparent; border: none; border-radius: 5px; padding: 0px 10px;"
                f" font-size: 13px; color: {themeColor().name()}; }}"
                " HyperlinkButton:hover { background: rgba(255, 255, 255, 0.07); }"
                " HyperlinkButton:pressed { background: rgba(255, 255, 255, 0.04); }")
            link_btn.setFixedHeight(28)
        self.offline_banner.setStyleSheet("""
            QFrame#LibraryOfflineBanner {
                background-color: rgba(248, 113, 113, 0.08);
                border: none;
                border-radius: 6px;
            }
        """)
        self.offline_banner_lbl.setStyleSheet("color: #f87171; font-size: 12px; border: none; background: transparent;")

        accent = QColor(pal.get("accent", "#4391E0"))
        rgb = f"{accent.red()}, {accent.green()}, {accent.blue()}"
        selected_col = f"rgba({rgb}, 0.18)"
        selected_hover_col = f"rgba({rgb}, 0.25)"
        self.check_delegate.set_colors(accent.name(), is_dark)
        self.check_header.set_colors(accent.name(), is_dark)

        # Flat list: hairlines between rows, no outer box
        self.table.setStyleSheet(f"""
            QTableView#FootageLibraryTable {{
                background-color: transparent;
                border: none;
                color: {text_col};
                font-size: 12px;
                selection-background-color: transparent;
                selection-color: {text_col};
                outline: none;
            }}
            QTableView#FootageLibraryTable::item {{
                padding: 0px 8px;
                border: none;
                border-bottom: 1px solid {row_line};
            }}
            QTableView#FootageLibraryTable::item:hover {{
                background-color: {hover_col};
            }}
            QTableView#FootageLibraryTable::item:selected {{
                background-color: {selected_col};
            }}
            QTableView#FootageLibraryTable::item:selected:hover {{
                background-color: {selected_hover_col};
            }}
            QHeaderView {{ background-color: transparent; border: none; }}
            QHeaderView::section {{
                background-color: transparent;
                color: {muted_col};
                font-size: 10.5px;
                font-weight: 600;
                border: none;
                border-top: 1px solid {line_col};
                border-bottom: 1px solid {line_col};
                padding: 0px 8px;
            }}
        """)
        self.model.update_palette_cache()
        self.action_bar.apply_theme()
