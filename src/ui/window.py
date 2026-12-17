import os
import sys
from typing import Optional
from ctypes.wintypes import MSG
import win32con
from PySide6.QtCore import Qt, QEventLoop, QThreadPool, QTimer
from PySide6.QtGui import QIcon, QColor, QPainter, QImage, QBrush, QKeySequence, QShortcut, QTextCursor
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QStackedWidget, QApplication, QFileDialog, QInputDialog,
    QSystemTrayIcon
)
from qfluentwidgets import (
    FluentWindow, FluentTitleBar, InfoBar, InfoBarIcon, InfoBarPosition, PushButton, isDarkTheme
)

from .theme import ThemeManager, ThemeVariant
from .components.preferences_dialog import PreferencesDialog
from .components.about_dialog import AboutWindow
from .components.data_vault import DataVaultWindow
from .components.titlebar import TitleBarBrandingWidget, TitleBarStatsWidget, TitleBarMenuWidget
from .components.sidebar import SidebarDock
from .views.home_view import HomeView
from .views.workspace_view import WorkspaceView
from .views.gate_view import GateView
from .views.update_required_view import UpdateRequiredView
from ..core.models import DocumentState
from ..core.parser import DocxParseWorker, ProjectLoadWorker
from ..core.license_core import license_gate_disabled
from ..core.database import db

class MainWindow(FluentWindow):
    """The root desktop window with native Windows 11 Mica backdrop and MSFluentTitleBar snap layouts."""
    _is_resizing = False
    _is_left_resizing = False

    def __init__(self):
        super().__init__()
        self.setObjectName("MainWindow")
        self.setWindowTitle("RAINY")
        self.current_doc: Optional[DocumentState] = None
        self.thread_pool = QThreadPool.globalInstance()

        # One script parse at a time (see load_docx_file); Re-import sets the reset flags below
        self._parsing = False
        self._parse_dialog = None
        self._parse_worker = None       # the background reader the Cancel button stops
        self._parse_reset = False
        self._reset_old_signature = ""

        # License gate: while True the whole app is replaced by the gate screen (see _set_gated)
        self._gated = False
        self._license_locked = False    # the license says locked
        self._update_required = False   # this version is below the minimum supported one
        self._pre_gate_widget = None
        self._shortcuts = []

        # Win32 Sizing State Machine to eliminate left-side jitter & ghosting
        self._is_resizing = False
        self._is_left_resizing = False
        self._resize_reset_timer = QTimer(self)
        self._resize_reset_timer.setSingleShot(True)
        self._resize_reset_timer.setInterval(120)
        self._resize_reset_timer.timeout.connect(self._on_resize_finished)

        # Fluent Acrylic noise texture to eliminate color banding
        self._noise_brush = None
        self._init_noise_brush()

        # 1. Enable Windows 11 Desktop Acrylic backdrop (true frosted glass translucency)
        self.setMicaEffectEnabled(True)
        try:
            from ctypes import c_int, byref
            # 3 = DWMSBT_TRANSIENTWINDOW (Windows 11 Desktop Acrylic blur)
            self.windowEffect.DwmSetWindowAttribute(int(self.winId()), 38, byref(c_int(3)), 4)
        except Exception:
            pass

        # Load Fox Logo
        logo_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "assets", "logo.png"))
        if os.path.exists(logo_path):
            self.setWindowIcon(QIcon(logo_path))

        # Desktop proportions matching production
        self.resize(1340, 840)
        self.setMinimumSize(1024, 640)

        # Early Theme Loading from SQLite so child widgets construct with correct palette
        saved_var_str = db.get_setting("theme_variant", "gray")
        saved_dark_str = db.get_setting("theme_dark", "true")
        saved_orb_str = db.get_setting("orb_glow_intensity", "25")
        saved_glass_str = db.get_setting("glass_transparency", "65")
        try:
            self._saved_variant = ThemeVariant(saved_var_str)
        except ValueError:
            self._saved_variant = ThemeVariant.GRAY
        self._saved_dark = (saved_dark_str.lower() != "false")
        try:
            ThemeManager.orb_glow_intensity = max(0, min(100, int(saved_orb_str)))
        except ValueError:
            ThemeManager.orb_glow_intensity = 25
        try:
            ThemeManager.glass_transparency = max(0, min(100, int(saved_glass_str)))
        except ValueError:
            ThemeManager.glass_transparency = 65
        from .tooltips import install_tooltips
        install_tooltips()
        ThemeManager.current_variant = self._saved_variant
        ThemeManager.is_dark = self._saved_dark

        # 2. Native FluentTitleBar Configuration with Windows 11 Snap Layouts
        self.setTitleBar(FluentTitleBar(self))
        self.titleBar.setFixedHeight(40)
        self.titleBar.setObjectName("TitleBar")
        self.titleBar.move(0, 0)
        self.titleBar.hBoxLayout.setContentsMargins(12, 0, 0, 0)
        self.titleBar.hBoxLayout.setSpacing(0)
        if hasattr(self.titleBar, 'iconLabel') and self.titleBar.iconLabel:
            self.titleBar.iconLabel.hide()
        if hasattr(self.titleBar, 'titleLabel') and self.titleBar.titleLabel:
            self.titleBar.titleLabel.hide()

        # Left branding (flush to top-left corner)
        # Native caption buttons are 32px tall and top-anchored, so branding/stats/pin share that
        # same 32px row to line up on one center line with min/max/close.
        self.title_branding = TitleBarBrandingWidget(self.titleBar)
        self.title_branding.setFixedHeight(32)
        self.titleBar.hBoxLayout.insertWidget(0, self.title_branding, 0, Qt.AlignTop)

        # Inline Action Menubar: File | Edit | Export | Help
        self.title_menu = TitleBarMenuWidget(self.titleBar)
        self.title_menu.setFixedHeight(32)
        self.titleBar.hBoxLayout.insertWidget(1, self.title_menu, 0, Qt.AlignTop)

        # Wire title menu actions
        self.title_menu.open_doc_requested.connect(self._on_menu_open_doc)
        self.title_menu.open_project_requested.connect(self._on_menu_open_project)
        self.title_menu.reimport_script_requested.connect(self._on_menu_reimport_script)
        self.title_menu.save_project_as_requested.connect(self._on_menu_save_project_as)
        self.title_menu.set_footage_requested.connect(self._on_menu_set_footage)
        self.title_menu.open_projects_folder_requested.connect(self._on_menu_open_projects_folder)
        self.title_menu.close_workspace_requested.connect(self.go_home)
        self.title_menu.exit_requested.connect(self.close)

        self.title_menu.find_requested.connect(self._on_menu_find)
        self.title_menu.mark_all_done_requested.connect(lambda: self.workspace_view.mark_all_done())
        self.title_menu.reset_checklists_requested.connect(lambda: self.workspace_view.reset_all_checklists())

        self.title_menu.export_xml_requested.connect(self._on_menu_export_xml)
        self.title_menu.export_timestamps_requested.connect(self._on_menu_export_timestamps)
        self.title_menu.export_script_requested.connect(self._on_menu_export_script)

        self.title_menu.shortcuts_requested.connect(self._on_menu_shortcuts)
        self.title_menu.settings_requested.connect(self.open_settings)
        self.title_menu.about_requested.connect(self.open_about)
        self.title_menu.guide_requested.connect(self.open_guide)
        self.title_menu.report_problem_requested.connect(self.open_bug_report)

        # Global Keyboard Accelerators
        self._shortcuts = [
            QShortcut(QKeySequence("Ctrl+O"), self, self._on_menu_open_doc),
            QShortcut(QKeySequence("Ctrl+Shift+S"), self, self._on_menu_save_project_as),
            QShortcut(QKeySequence("Ctrl+E"), self, self._on_menu_export_xml),
            QShortcut(QKeySequence("Ctrl+F"), self, self._on_menu_find),
            QShortcut(QKeySequence("F1"), self, self._on_menu_shortcuts),
        ]

        # Right stats widget (inserted right before window control buttons)
        self.title_stats = TitleBarStatsWidget(self.titleBar)
        self.title_stats.setFixedHeight(32)
        self.title_stats.pin_toggled.connect(self._on_pin_toggled)
        self.title_stats.render_queue_clicked.connect(self._on_menu_set_footage)
        self.title_stats.update_requested.connect(self.open_about)
        insert_idx = max(1, self.titleBar.hBoxLayout.count() - 1)
        self.titleBar.hBoxLayout.insertWidget(insert_idx, self.title_stats, 0, Qt.AlignTop)
        self._apply_caption_button_theme()

        # Global Render Queue wiring (persists & runs even when Footage modal is closed)
        from ..core.render_queue import render_queue
        render_queue.queue_changed.connect(self._sync_render_queue_indicator)
        render_queue.job_progress.connect(lambda *_: self._sync_render_queue_indicator())
        render_queue.job_finished.connect(self._on_global_render_job_finished)
        render_queue.batch_finished.connect(self._on_global_render_batch_finished)
        self._sync_render_queue_indicator()

        # System Tray for Windows Toast Notifications
        self._init_tray_notifications()

        # Remove default navigation interface and stackedWidget so TitleBar and MainBody start flush at x=0
        if hasattr(self, 'navigationInterface') and self.navigationInterface:
            self.hBoxLayout.removeWidget(self.navigationInterface)
            self.navigationInterface.deleteLater()
            self.navigationInterface = None

        if hasattr(self, 'stackedWidget') and self.stackedWidget:
            self.widgetLayout.removeWidget(self.stackedWidget)
            self.stackedWidget.deleteLater()

        self.widgetLayout.setContentsMargins(0, 40, 0, 0)
        self.widgetLayout.setSpacing(0)

        # Central Body: Horizontal split between SidebarDock and Central Stack
        body_container = QWidget(self)
        body_container.setObjectName("MainBody")
        body_layout = QHBoxLayout(body_container)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        # Sidebar Dock - Hidden by default on Home Screen!
        self.sidebar = SidebarDock(body_container)
        self.sidebar.home_clicked.connect(self.go_home)
        self.sidebar.outline_clicked.connect(self._on_outline_clicked)
        self.sidebar.notes_clicked.connect(self._on_notes_clicked)
        self.sidebar.links_clicked.connect(self._on_links_clicked)
        self.sidebar.footage_clicked.connect(self._on_footage_clicked)
        self.sidebar.vault_clicked.connect(self.open_vault)
        self.sidebar.settings_clicked.connect(self.open_settings)
        self.sidebar.hide()
        body_layout.addWidget(self.sidebar)

        # Central Stack of Views: Strictly HomeView & WorkspaceView
        self.stack = QStackedWidget(body_container)
        if self.stack.layout():
            self.stack.layout().setContentsMargins(0, 0, 0, 0)

        self.home_view = HomeView(self.stack)
        self.home_view.file_selected.connect(self.open_file)
        self.home_view.settings_requested.connect(self.open_settings)
        self.home_view.updates_requested.connect(self.open_about)
        self.stack.addWidget(self.home_view)

        self.workspace_view = WorkspaceView(self.stack)
        self.workspace_view.stats_updated.connect(self.title_stats.update_stats)
        self.workspace_view.est_total_source_changed.connect(self.title_stats.set_est_total_source)
        self.workspace_view.copy_feedback_requested.connect(self.title_stats.trigger_copied)
        self.workspace_view.notes_count_changed.connect(self.sidebar.set_notes_count)
        self.workspace_view.links_count_changed.connect(self.sidebar.set_links_count)
        self.workspace_view.footage_count_changed.connect(self.sidebar.set_footage_count)
        self.workspace_view.set_footage_folder_requested.connect(self._on_menu_set_footage)
        self.workspace_view.relink_requested.connect(self._on_menu_set_footage)
        self.workspace_view.links_drawer.relink_requested.connect(self._on_menu_set_footage)
        self.workspace_view.open_settings_requested.connect(self.open_settings)
        self.stack.addWidget(self.workspace_view)

        self.gate_view = GateView(self.stack)
        self.stack.addWidget(self.gate_view)
        self.update_view = UpdateRequiredView(parent=self.stack)
        self.stack.addWidget(self.update_view)

        # Refuse MCP / live-bridge calls while the app is locked
        ipc_server = getattr(self.workspace_view, "mcp_ipc_server", None)
        if ipc_server is not None:
            ipc_server.set_gate(self._ipc_gate_reason)

        body_layout.addWidget(self.stack, 1)
        self.widgetLayout.addWidget(body_container, 1)

        # Initial View: Home Screen (Full Width, Centered, No Sidebar, No Contextual Stats)
        self.go_home()

        # Initial Theme & Ambient Orb Glow Apply
        self.apply_palette(self._saved_variant, dark=self._saved_dark)

        # 3. Asynchronous Licensing & Auth Verification
        self._init_auth()

        # 4. Idle pre-warm settings window and hardware encoder probe (instant 0ms opening)
        QTimer.singleShot(1000, self._idle_prewarm_services)

        # 5. Photo auto-censor model: fetch once on first launch, with a cancellable notice
        self._censor_dl_bar = None
        from ..core.photo_censor import photo_censor
        photo_censor.model_state_changed.connect(self._sync_censor_download_notice)
        photo_censor.model_download_progress.connect(self._on_censor_download_progress)
        photo_censor.model_download_finished.connect(self._on_censor_download_finished)
        if license_gate_disabled():     # installed builds start it after approval, inside the first-run window
            QTimer.singleShot(4000, photo_censor.maybe_auto_download)

    # --- Photo auto-censor model download notice ---
    def _sync_censor_download_notice(self):
        """Shows a small persistent notice while the censor model downloads, wherever it was started."""
        from ..core.photo_censor import photo_censor
        if self._first_run_owns_censor_download():
            return
        if not photo_censor.is_downloading() or self._censor_dl_bar is not None:
            return
        bar = InfoBar.new(
            InfoBarIcon.INFORMATION,
            "Setting up automatic photo censoring",
            "Downloading a small on-device model (about 155 MB)\u2026",
            orient=Qt.Vertical,
            isClosable=True,
            duration=-1,
            position=InfoBarPosition.BOTTOM_RIGHT,
            parent=self,
        )
        cancel_btn = PushButton("Cancel Download", bar)
        cancel_btn.setFixedHeight(28)
        cancel_btn.clicked.connect(photo_censor.cancel_download)
        bar.addWidget(cancel_btn)
        bar.closedSignal.connect(self._on_censor_notice_closed)   # closing only hides the notice
        self._censor_dl_bar = bar

    def _on_censor_notice_closed(self):
        self._censor_dl_bar = None

    def _on_censor_download_progress(self, pct: int, status: str):
        bar = self._censor_dl_bar
        if bar is not None:
            bar.content = f"Downloading a small on-device model\u2026 {pct}%  ({status})"
            bar._adjustText()

    def _first_run_owns_censor_download(self) -> bool:
        setup = getattr(self, "_engine_setup", None)
        return bool(setup is not None and setup.owns_censor_download)

    def _on_censor_download_finished(self, outcome: str, message: str):
        from ..core import photo_censor as pc
        if self._first_run_owns_censor_download():
            return                                  # the first-run window reports it
        bar, self._censor_dl_bar = self._censor_dl_bar, None
        if bar is not None:
            try:
                bar.closedSignal.disconnect(self._on_censor_notice_closed)
                bar.close()
            except Exception:
                pass
        where = "Preferences \u203a AI Models"
        if outcome == pc.DOWNLOAD_OK:
            InfoBar.success(
                "Automatic photo censoring is on",
                "Graphic photos in your scripts are now blurred until you click to view.",
                parent=self, position=InfoBarPosition.BOTTOM_RIGHT, duration=5000,
            )
        elif outcome == pc.DOWNLOAD_CANCELLED:
            if self.isVisible():
                InfoBar.info(
                    "Download cancelled",
                    f"Photos will not be censored automatically. You can get the model later in {where}.",
                    parent=self, position=InfoBarPosition.BOTTOM_RIGHT, duration=6000,
                )
        else:
            InfoBar.warning(
                "Could not download the photo censor model",
                f"{message} It will try again next launch, or retry in {where}.",
                parent=self, position=InfoBarPosition.BOTTOM_RIGHT, duration=8000,
            )

    def _idle_prewarm_services(self):
        """Pre-warms independent background services and windows during main thread idle."""
        import threading
        threading.Thread(target=self._warm_media_tool_checks, daemon=True, name="media-tool-warmup").start()

        try:
            if not hasattr(self, 'pref_window') or self.pref_window is None:
                self.pref_window = PreferencesDialog(None, initial_tab=0)
                self.pref_window.theme_changed.connect(self.apply_palette)
                self.pref_window.document_opened.connect(self.load_docx_file)
                self.pref_window.smpte_conforming_changed.connect(self._on_smpte_conforming_changed)
                self.pref_window.mcp_bridge_toggled.connect(self.set_mcp_bridge_enabled)
        except Exception as e:
            logger.warning(f"Could not pre-warm preferences dialog: {e}")

    @staticmethod
    def _warm_media_tool_checks():
        """Runs on a worker thread: asks ffmpeg / ffprobe for their versions and the hardware encoder list once, so
        every status label drawn later is answered from memory instead of starting a program on the main thread."""
        from ..core.ffmpeg_encoder import detect_available_encoders, get_ffmpeg_status
        from ..core.media_probe import get_ffprobe_status
        for check in (get_ffmpeg_status, get_ffprobe_status, detect_available_encoders):
            try:
                check()
            except Exception as e:
                logger.warning(f"Startup check {check.__name__} failed: {e}")

    def _init_noise_brush(self):
        try:
            noise_img = QImage(':/qfluentwidgets/images/acrylic/noise.png')
            if not noise_img.isNull():
                noise_tile = QImage(noise_img.size(), QImage.Format_ARGB32_Premultiplied)
                noise_tile.fill(Qt.transparent)
                np = QPainter(noise_tile)
                np.setOpacity(0.04) # 4% subtle grain to smooth color banding
                np.drawImage(0, 0, noise_img)
                np.end()
                self._noise_brush = QBrush(noise_tile)
        except Exception:
            self._noise_brush = None

    def _normalBackgroundColor(self):
        # 20% black tint (alpha 51 = 20% of 255) over Windows 11 Desktop Acrylic for soft glass
        return QColor(0, 0, 0, 51) if isDarkTheme() else QColor(255, 255, 255, 60)

    def _apply_backdrop_effect(self):
        """Enforces Windows 11 Desktop Acrylic for consumer glass themes or solid opaque wall for Pro themes."""
        ThemeManager.enable_window_backdrop(self)
        self.setBackgroundColor(self._normalBackgroundColor())
        self.update()

    def paintEvent(self, e):
        painter = QPainter(self)
        ThemeManager.paint_window_backdrop(self, painter)

    def moveEvent(self, e):
        super().moveEvent(e)
        # While actively moving/dragging the window across the screen, NEVER trigger synchronous repaints!
        # Windows DWM handles window position translation in GPU hardware with zero CPU lag.
        # Once the move finishes (WM_EXITSIZEMOVE), _on_resize_finished refreshes the screen-space orb parallax.

    def _on_resize_finished(self):
        self._is_in_sizemove = False
        self._is_resizing = False
        self._is_left_resizing = False
        if hasattr(self, 'workspace_view') and self.stack.currentWidget() == self.workspace_view:
            self.workspace_view.set_hold_reflow(False)
        if ThemeManager.orb_glow_intensity > 0:
            self.update()

    def nativeEvent(self, eventType, message):
        msg = MSG.from_address(message.__int__())
        if not msg.hWnd:
            return super().nativeEvent(eventType, message)

        if msg.message == win32con.WM_ENTERSIZEMOVE:
            self._is_in_sizemove = True
            self._is_resizing = False
            self._is_left_resizing = False

        elif msg.message == win32con.WM_SIZING:
            edge = msg.wParam
            # Win32 Sizing edges: WMSZ_LEFT = 1, WMSZ_TOPLEFT = 4, WMSZ_BOTTOMLEFT = 7
            is_left = edge in (win32con.WMSZ_LEFT, win32con.WMSZ_TOPLEFT, win32con.WMSZ_BOTTOMLEFT)
            self._is_resizing = True
            self._is_left_resizing = is_left
            if is_left and hasattr(self, 'workspace_view') and self.stack.currentWidget() == self.workspace_view:
                self.workspace_view.set_hold_reflow(True)
            self._resize_reset_timer.start(120)

        elif msg.message == win32con.WM_EXITSIZEMOVE:
            self._resize_reset_timer.stop()
            self._on_resize_finished()

        return super().nativeEvent(eventType, message)

    def showEvent(self, e):
        super().showEvent(e)
        self._apply_backdrop_effect()

    def _onThemeChangedFinished(self):
        super()._onThemeChangedFinished()
        self._apply_backdrop_effect()

    def resizeEvent(self, e):
        super(FluentWindow, self).resizeEvent(e)
        if self.titleBar.x() != 0 or self.titleBar.y() != 0:
            self.titleBar.move(0, 0)
        if self.titleBar.width() != self.width():
            self.titleBar.resize(self.width(), self.titleBar.height())
        if self.titleBar.layout():
            self.titleBar.layout().activate()
        if self.layout():
            self.layout().activate()

    def _init_auth(self):
        """Lock the app behind the license gate until rainy-api says this device is approved."""
        self._license = None
        if license_gate_disabled():  # dev/test only, ignored in compiled builds
            self.title_stats.set_editor_identity("DEV BUILD")
            self._init_updater()
            return

        from ..core.license_service import LicenseService
        self._license_locked = True
        self._apply_lock()
        self._license = LicenseService.instance()
        self.gate_view.register_requested.connect(self._license.register)
        self.gate_view.retry_requested.connect(self._license.check_now)
        self._license.state_changed.connect(self._on_license_state)
        self._license.update_nudged.connect(self._on_update_nudge)
        self._init_extras()
        self._init_engine_setup()
        self._license.start()
        # Asynchronously check for application updates (No-OTA Policy)
        self._init_updater()

    def _init_extras(self):
        """Announcements, the usage-sharing question and crash reporting. A problem here must never
        stop the app from starting, so any failure just leaves these features off."""
        self._extras = None
        try:
            from ..core.extras_service import AnalyticsService, AnnouncementService
            from ..core.updater import APP_VERSION
            from .extras_controller import ExtrasController
            analytics = AnalyticsService.instance()
            self._extras = ExtrasController(self, AnnouncementService.instance(), analytics, APP_VERSION)
            self._license.announcements_nudged.connect(self._extras.announcements.refresh)
            analytics.start()
        except Exception:
            self._extras = None

    def _init_engine_setup(self):
        """First-run setup of the video player and tools. A problem here must never stop the app starting."""
        self._engine_setup = None
        try:
            from .first_run_controller import FirstRunController
            self._engine_setup = FirstRunController(self)
            extras = getattr(self, "_extras", None)
            if extras is not None:
                self._engine_setup.quiet_changed.connect(extras.set_quiet)    # one thing at a time on a first start
        except Exception:
            self._engine_setup = None

    def open_bug_report(self):
        """Help > Report a Problem."""
        extras = getattr(self, "_extras", None)
        if extras is not None:
            extras.open_bug_report()
            return
        from .components.bug_report_dialog import BugReportDialog
        BugReportDialog(self).exec()

    def _ipc_gate_reason(self):
        if self._update_required:
            return "Rainy needs an update before it can be used. Open the app to install it."
        lic = getattr(self, "_license", None)
        return lic.lock_reason() if lic is not None else None

    def _on_license_state(self, snap):
        self.gate_view.show_snapshot(snap)
        if snap.unlocked:
            left = snap.time_left_text() if snap.offline else ""
            self.title_stats.set_editor_identity((snap.editor_name or "EDITOR"), snap.offline, left)
        else:
            self.title_stats.set_editor_identity((snap.editor_name or "UNVERIFIED"), True, "LOCKED")
        self._license_locked = not snap.unlocked
        self._apply_lock()
        extras = getattr(self, "_extras", None)
        if extras is not None:
            extras.on_license_state(snap)
        setup = getattr(self, "_engine_setup", None)
        if setup is not None:
            setup.on_license_state(snap)

    def _on_update_required(self, required: bool):
        self._update_required = bool(required)
        if required:
            self.update_view.apply_theme()
        self._apply_lock()
        if required:
            self.update_view.start_if_needed()

    def _on_update_nudge(self, version: str):
        try:
            from ..core.updater import UpdateService
            UpdateService.instance().on_nudge(version)
        except Exception:
            pass

    def _apply_lock(self):
        """One place that decides what the user sees: the update screen beats the license gate,
        which beats the app. Either reason is enough to keep the app locked."""
        want = self._license_locked or self._update_required
        target = self.update_view if self._update_required else self.gate_view
        if want and not self._gated:
            self._set_gated(True, target)
        elif want:
            self.stack.setCurrentWidget(target)   # already locked: just switch which screen explains why
        elif self._gated:
            self._set_gated(False)

    def _set_gated(self, gated: bool, target=None):
        """Swap the whole app for the gate screen (or back), and disable every way around it."""
        if gated == self._gated:
            return
        self._gated = gated
        extras = getattr(self, "_extras", None)
        if extras is not None:
            extras.set_gated(gated)
        setup = getattr(self, "_engine_setup", None)
        if setup is not None:
            setup.set_gated(gated)
        for sc in self._shortcuts:
            sc.setEnabled(not gated)
        self.title_menu.setEnabled(not gated)
        if gated:
            current = self.stack.currentWidget()
            self._pre_gate_widget = current if current not in (self.gate_view, self.update_view) else None
            self.sidebar.hide()
            self.workspace_view.close_drawers()
            for attr in ('pref_window', 'vault_window', 'about_window', 'guide_window'):
                win = getattr(self, attr, None)
                if win is not None:
                    win.hide()
            self.stack.setCurrentWidget(target or self.gate_view)
        else:
            target = self._pre_gate_widget or self.home_view
            self._pre_gate_widget = None
            self.stack.setCurrentWidget(target)
            if target is self.workspace_view:
                self.sidebar.show()

    def _init_updater(self):
        try:
            from ..core.updater import UpdateService
            updater = UpdateService.instance()
            updater.required_changed.connect(self._on_update_required)
            updater.start_periodic()
            updater.check_for_updates(on_available=self._on_update_available)
        except Exception:
            pass

    def _on_update_available(self, version: str, url: str, changelog: list):
        self.title_stats.set_update_available(version)

    def _apply_caption_button_theme(self):
        """Bind min/max/close caption button colors to the active theme palette."""
        from PySide6.QtGui import QColor
        tb = getattr(self, 'titleBar', None)
        if tb is None:
            return
        pal = ThemeManager.get_palette()
        base = QColor(pal.get("text", "#ffffff"))
        hover_bg = QColor(base.red(), base.green(), base.blue(), 28)
        press_bg = QColor(base.red(), base.green(), base.blue(), 46)

        def rgba(c: QColor) -> str:
            return f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"

        # qfluentwidgets re-applies its own dark/light QSS (qproperty-*) on style polish, which
        # would overwrite plain setters; a widget-level stylesheet takes precedence over it.
        for btn in (tb.minBtn, tb.maxBtn):
            btn.setStyleSheet(
                f"qproperty-normalColor: {rgba(base)}; qproperty-hoverColor: {rgba(base)}; "
                f"qproperty-pressedColor: {rgba(base)}; "
                f"qproperty-normalBackgroundColor: rgba(0, 0, 0, 0); "
                f"qproperty-hoverBackgroundColor: {rgba(hover_bg)}; "
                f"qproperty-pressedBackgroundColor: {rgba(press_bg)};"
            )
            btn.update()
        tb.closeBtn.setStyleSheet(
            f"qproperty-normalColor: {rgba(base)}; qproperty-hoverColor: rgba(255, 255, 255, 255); "
            f"qproperty-pressedColor: rgba(255, 255, 255, 255); "
            f"qproperty-normalBackgroundColor: rgba(0, 0, 0, 0); "
            f"qproperty-hoverBackgroundColor: rgba(232, 17, 35, 255); "
            f"qproperty-pressedBackgroundColor: rgba(241, 112, 122, 255);"
        )
        tb.closeBtn.update()
        if hasattr(self, 'title_stats') and self.title_stats:
            self.title_stats.pin_btn.update()

    def apply_palette(self, variant: ThemeVariant, dark: bool = True):
        # Persist to SQLite single source of truth
        db.set_setting("theme_variant", variant.value)
        db.set_setting("theme_dark", "true" if dark else "false")

        qss = ThemeManager.apply_theme(variant, dark=dark)
        app = QApplication.instance()
        if app:
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)
        if hasattr(self, 'title_branding') and self.title_branding:
            self.title_branding.apply_theme()
        if hasattr(self, 'title_menu') and self.title_menu:
            self.title_menu.apply_theme()
        if hasattr(self, 'title_stats') and self.title_stats:
            self.title_stats.apply_theme()
        self._apply_caption_button_theme()
        if hasattr(self, 'sidebar') and self.sidebar:
            self.sidebar.apply_theme()
        if hasattr(self, 'workspace_view') and self.workspace_view:
            self.workspace_view.apply_theme(variant, dark=dark)
        if hasattr(self, 'home_view') and self.home_view:
            self.home_view.apply_theme(variant, dark=dark)
        if hasattr(self, 'gate_view') and self.gate_view:
            self.gate_view.apply_theme()
        if hasattr(self, 'update_view') and self.update_view:
            self.update_view.apply_theme()
        self._apply_backdrop_effect()
        for attr in ('pref_window', 'vault_window', 'about_window', 'guide_window'):
            win = getattr(self, attr, None)
            if win is not None:
                if hasattr(win, 'apply_theme'):
                    win.apply_theme()
                ThemeManager.enable_window_backdrop(win)
        if hasattr(self, 'workspace_view') and self.workspace_view:
            for d_attr in ('notes_drawer', 'links_drawer'):
                drawer = getattr(self.workspace_view, d_attr, None)
                if drawer is not None:
                    if hasattr(drawer, 'apply_theme'):
                        drawer.apply_theme()
                    ThemeManager.enable_window_backdrop(drawer)

    def go_home(self):
        """Switches to Home Screen: Hides Sidebar, closes floating tool drawers, & resets pending jobs."""
        if self._gated:  # locked: remember where to land once unlocked, never leave the gate screen
            self._pre_gate_widget = self.home_view
            return
        self.sidebar.hide()
        self.title_stats.set_has_document(False)
        if hasattr(self, 'title_menu') and self.title_menu:
            self.title_menu.set_has_document(False)
        if hasattr(self, 'workspace_view') and self.workspace_view:
            self.workspace_view.close_drawers()
        from ..core.unfurl_engine import unfurl_engine
        unfurl_engine.cancel_pending()
        self.stack.setCurrentWidget(self.home_view)
        self.home_view.refresh_recents()

    def open_workspace(self):
        """Switches to Workspace View: Shows Sidebar & Shows Contextual Stats."""
        if self._gated:  # e.g. a background parse finishing while locked must not pull us off the gate
            self._pre_gate_widget = self.workspace_view
            return
        self.sidebar.show()
        self.title_stats.set_has_document(True)
        if hasattr(self, 'title_menu') and self.title_menu:
            self.title_menu.set_has_document(True)
        self.stack.setCurrentWidget(self.workspace_view)

    def open_settings(self, initial_tab=0):
        """Opens or focuses the independent Preferences desktop window."""
        if self._gated:
            return
        if not hasattr(self, 'pref_window') or self.pref_window is None:
            self.pref_window = PreferencesDialog(None, initial_tab=initial_tab)
            self.pref_window.theme_changed.connect(self.apply_palette)
            self.pref_window.document_opened.connect(self.load_docx_file)
            self.pref_window.smpte_conforming_changed.connect(self._on_smpte_conforming_changed)
            self.pref_window.mcp_bridge_toggled.connect(self.set_mcp_bridge_enabled)
        else:
            self.pref_window.switch_tab(initial_tab)

        self.pref_window.show()
        self.pref_window.raise_()
        self.pref_window.activateWindow()

    def _on_smpte_conforming_changed(self, checked: bool = True):
        if hasattr(self, 'workspace_view') and self.workspace_view:
            self.workspace_view.refresh_timecodes()

    def open_about(self):
        """Opens or focuses the independent About & Updates desktop window."""
        if self._gated:
            return
        if not hasattr(self, 'about_window') or self.about_window is None:
            self.about_window = AboutWindow()
        self.about_window.show()
        self.about_window.raise_()
        self.about_window.activateWindow()

    # Where a link in the user guide may send you outside the guide
    GUIDE_SETTINGS_TABS = {
        "settings/cookies": "cookies",
        "settings/ai-models": "ai",
        "settings/mcp": "mcp",
        "settings/shortcuts": "shortcuts",
        "settings/data-vault": "vault",
        "settings/core-engines": "engines",
    }

    def open_guide(self):
        """Opens or focuses the user guide: its own window, only once this install is approved."""
        if self._gated:
            return
        if getattr(self, 'guide_window', None) is None:
            from .components.guide_window import GuideWindow
            self.guide_window = GuideWindow()
            self.guide_window.app_link_requested.connect(self._on_guide_link)
        self.guide_window.show()
        self.guide_window.raise_()
        self.guide_window.activateWindow()

    def _on_guide_link(self, place: str):
        """A link in the guide pointing into the app: open that Settings tab, or the Footage Manager."""
        if self._gated:
            return
        tab = self.GUIDE_SETTINGS_TABS.get(place)
        if tab is not None:
            self.open_settings(tab)
        elif place == "footage":
            if not self.current_doc:
                InfoBar.info(
                    title="Open a script first",
                    content="The Footage Manager works on the script that is open.",
                    parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000)
                return
            self._on_footage_clicked()

    def open_vault(self):
        """Opens or focuses the independent Data Vault desktop window."""
        if self._gated:
            return
        if hasattr(self, 'pref_window') and self.pref_window is not None:
            self.pref_window.switch_tab(1)
        if not hasattr(self, 'vault_window') or self.vault_window is None:
            self.vault_window = DataVaultWindow()
            self.vault_window.document_opened.connect(self.load_docx_file)
        self.vault_window.refresh()
        self.vault_window.show()
        self.vault_window.raise_()
        self.vault_window.activateWindow()

    def _on_outline_clicked(self):
        if self.stack.currentWidget() != self.workspace_view:
            self.open_workspace()
        self.workspace_view.toggle_outline()

    def _on_notes_clicked(self):
        if self.stack.currentWidget() != self.workspace_view:
            self.open_workspace()
        self.workspace_view.toggle_notes_drawer()

    def _on_links_clicked(self):
        if self.stack.currentWidget() != self.workspace_view:
            self.open_workspace()
        self.workspace_view.toggle_links_drawer()

    def _on_footage_clicked(self):
        if self._gated:
            return
        if self.stack.currentWidget() != self.workspace_view:
            self.open_workspace()
        self._on_menu_set_footage()

    def _on_focus_mode_clicked(self):
        if self.stack.currentWidget() != self.workspace_view:
            self.open_workspace()
        self.workspace_view.toggle_split_view()

    def load_docx_file(self, file_path: str, reset: bool = False):
        """Asynchronous, non-blocking DOCX parser using worker threads. reset=True is Re-import (clean start)."""
        if self._gated:
            return False
        if self._parsing:
            # A second click must not queue a second parse + heavy workspace load behind the first one
            self._notify_still_parsing()
            return False
        if not os.path.exists(file_path):
            InfoBar.error(
                title="File Not Found",
                content=f"Could not open file: {file_path}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3000
            )
            return False

        self._begin_parse_ui()
        worker = DocxParseWorker(file_path, fresh=reset)
        worker.signals.progress.connect(self._on_parse_progress)
        worker.signals.finished.connect(self._on_parse_worker_done)
        worker.signals.error.connect(self._on_parse_error)
        self._parse_worker = worker
        self.thread_pool.start(worker)
        return True

    def _notify_still_parsing(self):
        InfoBar.warning(
            title="Still reading the script",
            content="Wait for the current import to finish.",
            parent=self,
            position=InfoBarPosition.TOP_RIGHT,
            duration=2500
        )

    def _begin_parse_ui(self, title: str = "Reading script"):
        """Modal progress window: the app can't be used until the work is done, so say so plainly. It has a Cancel
        button for the "oops, not this one" moment (it works while the file is being read)."""
        self._parsing = True
        try:
            from .components.parse_progress import ParseProgressDialog
            self._parse_dialog = ParseProgressDialog(self, title)
            self._parse_dialog.cancel_requested.connect(self._cancel_parse)
            self._parse_dialog.show()
        except Exception:
            self._parse_dialog = None

    def _cancel_parse(self):
        """Cancel pressed: stop reading, forget the result, leave whatever was open exactly as it was."""
        worker, self._parse_worker = self._parse_worker, None
        if worker is not None:
            worker.cancel()
            for sig in (getattr(worker.signals, "progress", None), worker.signals.finished, worker.signals.error):
                try:
                    if sig is not None:
                        sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
        self._parse_reset = False
        self._reset_old_signature = ""
        self._end_parse_ui()
        InfoBar.info(
            title="Cancelled",
            content="Nothing was opened or changed.",
            parent=self,
            position=InfoBarPosition.TOP_RIGHT,
            duration=2500
        )

    def _enter_build_phase(self, message: str):
        """The file is read; what is left builds the cards on screen and cannot be stopped half way. Say so, and keep
        the window up (it used to close here, which is when the freeze with nothing on screen happened)."""
        dlg = self._parse_dialog
        if dlg is not None:
            try:
                dlg.bar.setValue(100)
                dlg.msg_lbl.setText(message)
                dlg.set_cancellable(False, "This last step can't be cancelled. The window may pause for a moment.")
            except Exception:
                pass
        # Paint the new text now: the heavy part below runs on this same thread and nothing is drawn while it runs.
        # Clicks are left out, so nothing can be pressed in the middle of the switch.
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)

    def _end_parse_ui(self):
        self._parsing = False
        dlg, self._parse_dialog = self._parse_dialog, None
        if dlg is not None:
            try:
                dlg.finish()
            except Exception:
                pass

    def _on_parse_progress(self, pct: int, msg: str):
        dlg = self._parse_dialog
        if dlg is not None:
            try:
                dlg.set_progress(pct, msg)
            except Exception:
                pass

    def _on_parse_worker_done(self, doc_state: DocumentState):
        """The background read finished. Show the "building" step, let it paint, then do the heavy part."""
        self._parse_worker = None
        self._enter_build_phase("Building your cards...")
        self._finish_parse(doc_state)

    def _finish_parse(self, doc_state: DocumentState):
        try:
            self._on_parse_finished(doc_state)
        except Exception as e:
            logger.error(f"Opening the parsed script failed: {e}", exc_info=True)
            InfoBar.error(
                title="Could not open the script",
                content=str(e)[:200],
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000
            )
        finally:
            self._end_parse_ui()

    def _on_parse_finished(self, doc_state: DocumentState):
        reset, self._parse_reset = self._parse_reset, False
        old_sig, self._reset_old_signature = self._reset_old_signature, ""
        self.current_doc = doc_state
        if reset:
            if old_sig:
                db.delete_overrides(old_sig)
            self.workspace_view.load_document(
                doc_state,
                project_path=getattr(self.workspace_view, "current_project_path", "") or None,
                reset_script_state=True,
            )
        else:
            self.workspace_view.load_document(doc_state)

        # Update sidebar badge counts
        all_notes_count = len(doc_state.notes) + len(doc_state.custom_notes)
        self.sidebar.set_notes_count(all_notes_count)
        self.sidebar.set_links_count(len(doc_state.links))
        self.sidebar.set_footage_count(len(getattr(self.workspace_view, "linked_footage", {})))

        # Switch to Workspace View
        self.open_workspace()

    def _on_parse_error(self, err_msg: str):
        self._parse_worker = None
        self._end_parse_ui()
        self._parse_reset = False
        self._reset_old_signature = ""
        InfoBar.error(
            title="Parser Error",
            content=f"Failed to parse document: {err_msg}",
            parent=self,
            position=InfoBarPosition.TOP_RIGHT,
            duration=5000
        )

    def _on_pin_toggled(self, is_pinned: bool):
        flags = self.windowFlags()
        if is_pinned:
            self.setWindowFlags(flags | Qt.WindowStaysOnTopHint)
        else:
            self.setWindowFlags(flags & ~Qt.WindowStaysOnTopHint)
        if hasattr(self, "updateFrameless"):
            self.updateFrameless()
        self.show()
        self._apply_backdrop_effect()

    def open_file(self, file_path: str, force_reimport: bool = False):
        """Unified intelligent file opener. Loads standalone .rainyproj in <10ms if available,
        falling back to parsing .docx only when no project exists or user requests an explicit re-import."""
        if self._gated or not file_path or not os.path.exists(file_path):
            return

        # 1. Direct .rainyproj file selection
        if file_path.lower().endswith(".rainyproj"):
            self._open_project(file_path)
            return

        # 2. DOCX file selection
        if not force_reimport:
            from ..core.project_manager import project_manager
            auto_proj = project_manager.get_auto_project_path(os.path.basename(file_path))
            if os.path.exists(auto_proj):
                # Load from the self-contained project, behind the same progress window
                self._open_project(auto_proj)
                return

        # 3. First-time import or explicit re-import of DOCX
        self.load_docx_file(file_path)

    def _on_menu_reimport_script(self):
        """Re-import / Refresh: a hard wall, then a clean start. The project file is the editor's state and the
        .docx is only ever read, so this recomputes everything built from the script (footage links and the
        voiceover transcript/review are kept). A backup of the project is written first."""
        if not self.current_doc:
            return
        if self._parsing:
            self._notify_still_parsing()
            return
        from .components.reimport_wall import ReimportWallDialog, CHOICE_PICK, CHOICE_REPARSE

        linked = getattr(self.current_doc, "file_path", "") or ""
        linked = linked if linked and os.path.exists(linked) else ""
        wall = ReimportWallDialog(linked, self)
        wall.exec()
        if wall.choice not in (CHOICE_PICK, CHOICE_REPARSE):
            return

        target_docx = linked if wall.choice == CHOICE_REPARSE else ""
        if not target_docx:
            target_docx, _ = QFileDialog.getOpenFileName(
                self,
                f"Choose the Word Document for {self.current_doc.name}",
                os.path.dirname(linked) if linked else "",
                "Word Documents (*.docx);;All Files (*.*)"
            )
        if not target_docx or not os.path.exists(target_docx):
            return

        self.workspace_view.backup_project_before_reset()
        self._parse_reset = True
        self._reset_old_signature = getattr(self.current_doc, "file_signature", "") or ""
        if not self.load_docx_file(target_docx, reset=True):
            self._parse_reset = False
            self._reset_old_signature = ""

    def _on_menu_open_doc(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Script or Project",
            "",
            "Supported Files (*.docx *.rainyproj);;Word Documents (*.docx);;Rainy Projects (*.rainyproj);;All Files (*.*)"
        )
        if not file_path:
            return
        self.open_file(file_path)

    def _on_menu_open_project(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Rainy Project",
            "",
            "Rainy Projects (*.rainyproj);;All Files (*.*)"
        )
        if not file_path:
            return
        self.open_file(file_path)

    def _open_project(self, proj_path: str):
        """Open a .rainyproj behind the same progress window as a script: the file is read on a worker thread (Cancel
        works here), then the workspace is built on screen (no Cancel)."""
        if self._gated:
            return
        if self._parsing:
            self._notify_still_parsing()
            return
        self._begin_parse_ui("Opening project")
        dlg = self._parse_dialog
        if dlg is not None:
            dlg.bar.setValue(15)
            dlg.msg_lbl.setText("Reading the project file...")
        worker = ProjectLoadWorker(proj_path)
        worker.signals.finished.connect(lambda proj, p=proj_path: self._on_project_read(p, proj))
        worker.signals.error.connect(self._on_project_read_error)
        self._parse_worker = worker
        self.thread_pool.start(worker)

    def _on_project_read(self, proj_path: str, proj):
        self._parse_worker = None
        if proj is None or not proj.has_embedded_document():
            # Unreadable, or an old project that needs its .docx: both are handled (with their own messages and, for
            # the .docx, their own progress window) by the plain loader, so close this window first.
            self._end_parse_ui()
            self._load_rainyproj_file(proj_path, proj)
            return
        self._enter_build_phase("Building your workspace...")
        self._finish_project_open(proj_path, proj)

    def _finish_project_open(self, proj_path: str, proj):
        try:
            self._load_rainyproj_file(proj_path, proj)
        except Exception as e:
            logger.error(f"Opening the project failed: {e}", exc_info=True)
            InfoBar.error(
                title="Could not open the project",
                content=str(e)[:200],
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=5000
            )
        finally:
            self._end_parse_ui()

    def _on_project_read_error(self, err_msg: str):
        self._parse_worker = None
        self._end_parse_ui()
        InfoBar.error(
            title="Invalid Project",
            content=f"Could not read the project: {err_msg[:160]}",
            parent=self,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500
        )

    def _load_rainyproj_file(self, proj_path: str, proj=None):
        """Builds the workspace from a project. `proj` is the already-read project (the background reader hands it
        over); without it the file is read right here (kept for callers that want it all in one go)."""
        from ..core.project_manager import project_manager
        if proj is None:
            proj = project_manager.load_project(proj_path)
        if not proj:
            InfoBar.error(
                title="Invalid Project",
                content=f"Could not load project: {os.path.basename(proj_path)}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )
            return

        # 1. Instant load from self-contained project data (no DOCX required!)
        if proj.has_embedded_document():
            doc_state = proj.to_document_state()
            self.current_doc = doc_state
            from ..core.database import db
            if proj.overrides and doc_state.file_signature:
                for itm_id, ov in proj.overrides.items():
                    db.save_override(
                        doc_state.file_signature,
                        itm_id,
                        ov.get("start_tc") or ov.get("in_tc") or "",
                        ov.get("end_tc") or ov.get("out_tc") or "",
                        ov.get("text"),
                        start_sec=ov.get("start_sec"),
                        end_sec=ov.get("end_sec"),
                    )
            self.workspace_view.load_document(doc_state, project_path=proj_path)

            all_notes_count = len(doc_state.notes) + len(doc_state.custom_notes)
            self.sidebar.set_notes_count(all_notes_count)
            self.sidebar.set_links_count(len(doc_state.links))
            self.sidebar.set_footage_count(len(getattr(self.workspace_view, "linked_footage", {})))
            self.open_workspace()

            db.add_recent_file(proj_path, proj.project_name or os.path.basename(proj_path))

            InfoBar.success(
                title="Project Loaded",
                content=f"Opened standalone project: {proj.project_name or os.path.basename(proj_path)}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=2500
            )
            return

        # 2. Fallback for legacy v1 projects that only stored check state
        target_docx = proj.docx_path or proj.script_file_name
        if not target_docx or not os.path.exists(target_docx):
            target_docx, _ = QFileDialog.getOpenFileName(
                self,
                f"Locate Associated Script (.docx) for {proj.doc_name or os.path.basename(proj_path)}",
                "",
                "Word Documents (*.docx);;All Files (*.*)"
            )
        if target_docx and os.path.exists(target_docx):
            self.load_docx_file(target_docx)
        else:
            InfoBar.warning(
                title="Associated Script Not Found",
                content=f"Legacy project '{proj.doc_name or os.path.basename(proj_path)}' requires its original .docx script to open.",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000
            )

    def _on_menu_save_project_as(self):
        if not self.current_doc:
            return
        doc_base = self.current_doc.name or "Project"
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Save Project Copy As",
            f"{doc_base}_copy.rainyproj",
            "Rainy Project (*.rainyproj);;All Files (*.*)"
        )
        if save_path:
            self.workspace_view._save_auto_project(custom_path=save_path)
            InfoBar.success(
                title="Project Copy Saved",
                content=f"Saved copy to {os.path.basename(save_path)}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )

    def _on_menu_set_footage(self):
        if self._gated or not self.current_doc:
            return
        from .components.footage_relink_dialog import FootageRelinkDialog
        curr_folder = getattr(self.workspace_view, "footage_folder", "")
        curr_linked = getattr(self.workspace_view, "linked_footage", {})
        curr_vo = getattr(self.current_doc, "vo_file_path", "")
        curr_vo_segs = getattr(self.current_doc, "vo_segments", [])
        curr_vo_files = getattr(self.current_doc, "vo_files", []) or ([curr_vo] if curr_vo else [])
        curr_vo_trans = getattr(self.current_doc, "vo_transcript_path", "")
        proj_name = getattr(self.current_doc, "name", "") or "Voiceover"

        dlg = FootageRelinkDialog(
            links=self.current_doc.links,
            current_footage_dir=curr_folder,
            existing_linked=curr_linked,
            current_vo_path=curr_vo,
            existing_vo_segments=curr_vo_segs,
            doc_signature=getattr(self.current_doc, "file_signature", "") or getattr(self.current_doc, "id", ""),
            parent=self,
            project_name=proj_name,
            vo_transcript_path=curr_vo_trans,
            vo_files=curr_vo_files,
            non_footage_links=self.current_doc.non_footage_links,
        )
        locate = []  # link to show in the script once the window has closed
        dlg.locate_in_script_requested.connect(locate.append)
        dlg.not_footage_changed.connect(self.workspace_view.set_non_footage_links)

        def _on_linked(folder: str, mapping: dict):
            self.workspace_view.set_footage_folder(folder, mapping)
            total = len(self.current_doc.footage_links())
            matched = len(mapping)
            dir_name = os.path.basename(folder) or folder
            InfoBar.success(
                title="Footage Audit Complete",
                content=f"Linked {matched} of {total} media assets in {dir_name}.",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000
            )

        def _on_vo_linked(vo_path: str, vo_segments: list):
            self.workspace_view.set_vo_data(vo_path, vo_segments)

        def _on_vo_transcript_ready(json_path: str, vo_files: list, vo_segments: list):
            primary = vo_files[0] if vo_files else curr_vo
            self.workspace_view.set_vo_data(primary, vo_segments, vo_transcript_path=json_path, vo_files=vo_files)

        dlg.footage_linked.connect(_on_linked)
        dlg.footage_changed.connect(self.workspace_view.set_footage_folder)
        dlg.vo_linked.connect(_on_vo_linked)
        dlg.vo_transcript_ready.connect(_on_vo_transcript_ready)
        dlg.exec()
        # The Review tab inside may have changed what is kept (dropped takes, re-snapped silence): re-measure the VO
        self.workspace_view.refresh_vo_length()
        if locate:
            self.workspace_view.locate_link_in_script(locate[-1])

    def _sync_render_queue_indicator(self):
        from ..core.render_queue import render_queue
        counts = render_queue.get_summary_counts()
        running_job = next((j for j in render_queue.jobs if j.status == "RUNNING"), None)
        if running_job:
            active_total = counts["done"] + 1 + counts["queued"]
            idx_num = counts["done"] + 1
            txt = f"Rendering {idx_num}/{active_total} · {running_job.progress:.0f}%"
            self.title_stats.update_render_queue_indicator(True, txt)
        elif counts["queued"] > 0:
            self.title_stats.update_render_queue_indicator(True, f"Queue ({counts['queued']} waiting)")
        else:
            self.title_stats.update_render_queue_indicator(False, "")

    def _init_tray_notifications(self):
        """Initializes native Windows system tray notification bridge for background rendering."""
        self.tray_icon: Optional[QSystemTrayIcon] = None
        if QSystemTrayIcon.isSystemTrayAvailable():
            logo_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "assets", "logo.png"))
            icon = QIcon(logo_path) if os.path.exists(logo_path) else self.windowIcon()
            self.tray_icon = QSystemTrayIcon(icon, self)
            self.tray_icon.setToolTip("Rainy")
            self.tray_icon.messageClicked.connect(self._on_tray_message_clicked)
            self.tray_icon.show()

    def _on_tray_message_clicked(self):
        """Brings Rainy to the foreground when a Windows toast notification is clicked."""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_system_notification(self, title: str, message: str, is_error: bool = False):
        """Dispatches a native Windows 11 Action Center notification."""
        if self.tray_icon and self.tray_icon.isVisible():
            icon_type = QSystemTrayIcon.Warning if is_error else QSystemTrayIcon.Information
            self.tray_icon.showMessage(title, message, icon_type, 6000)

    def _on_global_render_job_finished(self, job, success: bool, final_path_or_err: str):
        if success and final_path_or_err and os.path.isfile(final_path_or_err):
            # If the file path changed (e.g. .avi -> .mp4), update linked footage in workspace
            if hasattr(self, "workspace_view") and self.workspace_view:
                self.workspace_view.replace_linked_footage_path(job.source_path, final_path_or_err)

        if not success and final_path_or_err != "Cancelled by user":
            title = f"Render Failed: {os.path.basename(job.source_path)}"
            err_msg = str(final_path_or_err)[:120]
            if not self.isActiveWindow():
                self.show_system_notification(title, err_msg, is_error=True)
            InfoBar.error(
                title=title,
                content=err_msg,
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4500,
            )

    def _on_global_render_batch_finished(self, done_count: int, fail_count: int):
        if done_count > 0 and fail_count == 0:
            title = "Render Queue Complete"
            msg = f"Finished encoding {done_count} clip{'s' if done_count != 1 else ''}. Originals moved safely to Recycle Bin."
            self.show_system_notification(title, msg, is_error=False)
            if self.isActiveWindow():
                InfoBar.success(
                    title=title,
                    content=msg,
                    parent=self,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=4000,
                )
        elif done_count > 0 and fail_count > 0:
            title = "Render Queue Finished with Warnings"
            msg = f"{done_count} succeeded, {fail_count} failed. Open Footage Library to retry failed jobs."
            self.show_system_notification(title, msg, is_error=True)
            if self.isActiveWindow():
                InfoBar.warning(
                    title=title,
                    content=msg,
                    parent=self,
                    position=InfoBarPosition.TOP_RIGHT,
                    duration=4500,
                )

    def set_mcp_bridge_enabled(self, enabled: bool):
        if hasattr(self, "workspace_view") and hasattr(self.workspace_view, "mcp_ipc_server"):
            if enabled:
                self.workspace_view.mcp_ipc_server.start()
            else:
                self.workspace_view.mcp_ipc_server.stop()

    def _on_menu_open_projects_folder(self):
        from ..core.project_manager import project_manager
        folder = project_manager.get_projects_dir()
        if sys.platform == "win32":
            os.startfile(folder)
        else:
            from PySide6.QtGui import QDesktopServices
            from PySide6.QtCore import QUrl
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _on_menu_find(self):
        if self.stack.currentWidget() != self.workspace_view or not self.current_doc:
            return
        self.workspace_view.script_viewer.open_find()

    def _on_menu_export_xml(self):
        if not self.current_doc:
            return

        from ..core.parser import normalize_link
        from qfluentwidgets import MessageBox

        footage = getattr(self.workspace_view, "footage_folder", "")
        linked_map = getattr(self.workspace_view, "linked_footage", {})
        footage_links = self.current_doc.footage_links()
        total_links = len(footage_links)
        matched_count = len([lk for lk in footage_links if linked_map.get(normalize_link(lk)) or linked_map.get(lk)])
        missing_count = total_links - matched_count

        if total_links > 0 and missing_count > 0:
            box = MessageBox(
                "Unlinked Media Detected",
                f"{matched_count} of {total_links} media assets are linked to local files.\n\n"
                f"{missing_count} asset(s) are currently unlinked and will be exported as offline media placeholders in Premiere Pro.\n\n"
                "Would you like to locate the missing files first, or export anyway?",
                self
            )
            box.yesButton.setText("Locate Missing Files...")
            box.cancelButton.setText("Export Anyway")
            if box.exec():
                self._on_menu_set_footage()
                return

        from ..core.xml_exporter import project_title
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Premiere Pro XML Sequence",
            f"{project_title(self.current_doc)}.xml",
            "Premiere Pro XML (*.xml);;All Files (*.*)"
        )
        if not save_path:
            return
        from ..core.xml_exporter import export_fcp_xml_file, export_assembled_fcp_xml_file
        try:
            has_vo_locks = any(getattr(it, "vo_cut_after_sec", None) is not None for it in self.current_doc.active_items())
            has_assembly = bool(getattr(self.current_doc, "timeline_assembly", None))
            if has_vo_locks or has_assembly:
                export_assembled_fcp_xml_file(
                    save_path,
                    self.current_doc,
                    vo_file_path=getattr(self.current_doc, "vo_file_path", ""),
                    linked_footage=linked_map,
                )
            else:
                export_fcp_xml_file(save_path, self.current_doc, footage_folder=footage, linked_footage=linked_map)
            InfoBar.success(
                title="XML Exported",
                content=f"Saved Premiere Pro XML sequence to {os.path.basename(save_path)}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )
        except Exception as e:
            InfoBar.error(
                title="Export Failed",
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000
            )

    def _on_menu_export_timestamps(self):
        if not self.current_doc:
            return
        doc_base = self.current_doc.name or "Script"
        save_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Timestamps",
            f"{doc_base}_timestamps.txt",
            "Text Files (*.txt);;CSV Files (*.csv);;All Files (*.*)"
        )
        if not save_path:
            return
        is_csv = save_path.lower().endswith(".csv")
        try:
            with open(save_path, "w", encoding="utf-8") as f:
                if is_csv:
                    f.write("Status,Start Timecode,End Timecode,Duration,Text,Speaker\n")
                    for item in self.current_doc.active_items():
                        status = "Checked" if item.is_checked else "Pending"
                        speaker = (getattr(item, "speaker", "") or "").replace('"', '""')
                        clean_text = (item.text or "").replace('"', '""')
                        f.write(f'"{status}","{item.start_timecode}","{item.end_timecode}","{item.duration_seconds}s","{clean_text}","{speaker}"\n')
                else:
                    f.write(f"Rainy Timestamps Export - {doc_base}\n")
                    f.write("=" * 60 + "\n\n")
                    for item in self.current_doc.active_items():
                        box = "[x]" if item.is_checked else "[ ]"
                        f.write(f"{box} {item.start_timecode} - {item.end_timecode} ({item.duration_seconds}s): {item.text}\n")
            InfoBar.success(
                title="Timestamps Exported",
                content=f"Saved timestamps to {os.path.basename(save_path)}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )
        except Exception as e:
            InfoBar.error(
                title="Export Failed",
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )

    def _on_menu_export_script(self):
        """Saves the script, with the editor's refined timestamps, as a fresh .docx / .md / .txt (script_export.py)."""
        if not self.current_doc:
            return
        from ..core.script_export import export_script
        doc_base = os.path.splitext(self.current_doc.name or "Script")[0]
        save_path, chosen = QFileDialog.getSaveFileName(
            self,
            "Export Script",
            f"{doc_base}_script.docx",
            "Word Document (*.docx);;Markdown (*.md);;Plain Text (*.txt)"
        )
        if not save_path:
            return
        ext = os.path.splitext(save_path)[1].lower()
        if ext not in (".docx", ".md", ".txt"):      # no extension typed: take it from the filter picked
            ext = ".md" if "*.md" in chosen else ".txt" if "*.txt" in chosen else ".docx"
            save_path += ext
        try:
            export_script(self.current_doc, save_path, getattr(self.workspace_view, "linked_footage", {}))
            InfoBar.success(
                title="Script Exported",
                content=f"Saved {os.path.basename(save_path)}",
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=3500
            )
        except Exception as e:
            InfoBar.error(
                title="Export Failed",
                content=str(e),
                parent=self,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000
            )

    def _on_menu_shortcuts(self):
        """Opens Preferences window directly to the Keyboard Navigation & Shortcuts reference tab."""
        self.open_settings(initial_tab=5)

    def closeEvent(self, event):
        lic = getattr(self, '_license', None)
        if lic is not None and lic.live is not None:
            lic.live.stop()  # close the live channel cleanly so the server marks us offline at once
        extras = getattr(self, '_extras', None)
        if extras is not None:
            extras.shutdown()  # send any waiting usage events (only if opted in), but never hold the window long
        setup = getattr(self, '_engine_setup', None)
        if setup is not None:
            setup.shutdown()  # stop a running engine download so the window can close at once
        if hasattr(self, 'tray_icon') and self.tray_icon:
            try:
                self.tray_icon.hide()
            except Exception:
                pass
        if hasattr(self, 'pref_window') and self.pref_window:
            self.pref_window.close()
        if hasattr(self, 'about_window') and self.about_window:
            self.about_window.close()
        if getattr(self, 'guide_window', None) is not None:
            self.guide_window.close()
        if hasattr(self, 'vault_window') and self.vault_window:
            self.vault_window.close()
        if hasattr(self, 'workspace_view') and self.workspace_view:
            if hasattr(self.workspace_view, 'trimmer_window') and self.workspace_view.trimmer_window:
                try:
                    self.workspace_view.trimmer_window.destroy_window()
                except Exception:
                    pass
            if hasattr(self.workspace_view, 'notes_drawer') and self.workspace_view.notes_drawer:
                self.workspace_view.notes_drawer.close()
            if hasattr(self.workspace_view, 'links_drawer') and self.workspace_view.links_drawer:
                self.workspace_view.links_drawer.close()
            if hasattr(self.workspace_view, 'mcp_ipc_server') and self.workspace_view.mcp_ipc_server:
                try:
                    self.workspace_view.mcp_ipc_server.stop()
                except Exception:
                    pass
        try:
            from ..core.waveform_engine import waveform_precache_manager
            waveform_precache_manager.cancel_all()
        except Exception:
            pass
        super().closeEvent(event)
