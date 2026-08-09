"""Screenshot tab: fullscreen and region capture with preview and recent list."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PySide6.QtCore import QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app import screenshot as shot
from app.screenshot_overlay import run_region_select
from app.ui_kit import build_context_row, clear_layout, empty_row, rows_card, section_panel


class ScreenshotTab(QWidget):
    status_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self._last_pixmap: QPixmap | None = None
        self._last_path: Path | None = None
        self._overlay = None
        self._pending_mode: str | None = None  # "full" | "region"
        self._hidden_window = None
        self._delay_remaining = 0

        self._delay_timer = QTimer(self)
        self._delay_timer.setInterval(1000)
        self._delay_timer.timeout.connect(self._on_delay_tick)

        outer = QVBoxLayout(self)

        header = QHBoxLayout()
        title = QLabel("Screenshot")
        title.setProperty("role", "heading")
        header.addWidget(title)
        header.addStretch(1)
        outer.addLayout(header)

        subtitle = QLabel(
            "Capture the full screen or a region. Every shot is copied to the clipboard "
            "and saved as a PNG under Pictures\\PC Fix Screenshots."
        )
        subtitle.setProperty("role", "caption")
        subtitle.setWordWrap(True)
        outer.addWidget(subtitle)

        capture_group, capture_layout = section_panel("CAPTURE")
        row = QHBoxLayout()
        row.setSpacing(8)

        self.monitor_combo = QComboBox()
        self.monitor_combo.setMinimumWidth(180)
        row.addWidget(self.monitor_combo, 1)

        delay_label = QLabel("Delay")
        delay_label.setProperty("role", "caption")
        row.addWidget(delay_label)
        self.delay_combo = QComboBox()
        self.delay_combo.addItem("None", 0)
        self.delay_combo.addItem("3 seconds", 3)
        self.delay_combo.addItem("5 seconds", 5)
        row.addWidget(self.delay_combo)

        self.full_btn = QPushButton("Full Screen")
        self.full_btn.clicked.connect(lambda: self._start_capture("full"))
        row.addWidget(self.full_btn)

        self.region_btn = QPushButton("Region")
        self.region_btn.setProperty("variant", "secondary")
        self.region_btn.clicked.connect(lambda: self._start_capture("region"))
        row.addWidget(self.region_btn)

        capture_layout.addLayout(row)

        hint = QLabel("Shortcuts while this tab is focused: Ctrl+Shift+S full · Ctrl+Shift+R region")
        hint.setProperty("role", "caption")
        hint.setWordWrap(True)
        capture_layout.addWidget(hint)
        outer.addWidget(capture_group)

        preview_group, preview_layout = section_panel("LAST CAPTURE")
        self.preview_label = QLabel("No capture yet")
        self.preview_label.setProperty("role", "caption")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumHeight(220)
        self.preview_label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.preview_label.setStyleSheet(
            "QLabel { background-color: #10151d; border: 1px solid #232b36; border-radius: 8px; }"
        )
        preview_layout.addWidget(self.preview_label)

        self.path_label = QLabel("")
        self.path_label.setProperty("role", "caption")
        self.path_label.setWordWrap(True)
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        preview_layout.addWidget(self.path_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.copy_btn = QPushButton("Copy again")
        self.copy_btn.setProperty("variant", "secondary")
        self.copy_btn.clicked.connect(self._copy_again)
        self.open_file_btn = QPushButton("Open file")
        self.open_file_btn.setProperty("variant", "secondary")
        self.open_file_btn.clicked.connect(self._open_file)
        self.open_folder_btn = QPushButton("Open folder")
        self.open_folder_btn.setProperty("variant", "secondary")
        self.open_folder_btn.clicked.connect(self._open_folder)
        self.save_as_btn = QPushButton("Save As…")
        self.save_as_btn.setProperty("variant", "secondary")
        self.save_as_btn.clicked.connect(self._save_as)
        for btn in (self.copy_btn, self.open_file_btn, self.open_folder_btn, self.save_as_btn):
            actions.addWidget(btn)
        actions.addStretch(1)
        preview_layout.addLayout(actions)
        outer.addWidget(preview_group, 1)

        recent_group, recent_layout = section_panel("RECENT")
        self.recent_card, self.recent_rows = rows_card()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidget(self.recent_card)
        scroll.setMaximumHeight(180)
        recent_layout.addWidget(scroll)
        outer.addWidget(recent_group)

        self.status_label = QLabel("Ready")
        self.status_label.setProperty("role", "caption")
        outer.addWidget(self.status_label)

        QShortcut(QKeySequence("Ctrl+Shift+S"), self, activated=lambda: self._start_capture("full"))
        QShortcut(QKeySequence("Ctrl+Shift+R"), self, activated=lambda: self._start_capture("region"))

        self._set_action_enabled(False)
        self._refresh_monitors()
        self._refresh_recent()

    def showEvent(self, event):
        super().showEvent(event)
        self._refresh_monitors()
        self._refresh_recent()

    def _set_status(self, text: str, *, state: str | None = None):
        self.status_label.setText(text)
        if state:
            self.status_label.setProperty("state", state)
        else:
            self.status_label.setProperty("state", "")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)
        self.status_changed.emit(text)

    def _set_busy(self, busy: bool):
        self.full_btn.setEnabled(not busy)
        self.region_btn.setEnabled(not busy)
        self.monitor_combo.setEnabled(not busy)
        self.delay_combo.setEnabled(not busy)

    def _set_action_enabled(self, enabled: bool):
        self.copy_btn.setEnabled(enabled)
        self.open_file_btn.setEnabled(enabled and self._last_path is not None)
        self.open_folder_btn.setEnabled(True)
        self.save_as_btn.setEnabled(enabled)

    def _refresh_monitors(self):
        current = self.monitor_combo.currentData()
        self.monitor_combo.blockSignals(True)
        self.monitor_combo.clear()
        self.monitor_combo.addItem("All monitors", -1)
        for info in shot.list_screens():
            label = info.name
            if info.is_primary:
                label = f"{label} (primary)"
            self.monitor_combo.addItem(label, info.index)
        # restore selection if possible
        idx = self.monitor_combo.findData(current)
        self.monitor_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.monitor_combo.blockSignals(False)

    def _start_capture(self, mode: str):
        if self._delay_timer.isActive() or self._overlay is not None:
            return
        self._pending_mode = mode
        delay = int(self.delay_combo.currentData() or 0)
        if delay <= 0:
            self._begin_grab()
            return
        self._delay_remaining = delay
        self._set_busy(True)
        self._set_status(f"Capturing in {self._delay_remaining}…")
        self._delay_timer.start()

    def _on_delay_tick(self):
        self._delay_remaining -= 1
        if self._delay_remaining <= 0:
            self._delay_timer.stop()
            self._begin_grab()
            return
        self._set_status(f"Capturing in {self._delay_remaining}…")

    def _begin_grab(self):
        self._set_busy(True)
        self._set_status("Capturing…")
        self._hidden_window = self.window()
        if self._hidden_window is not None:
            self._hidden_window.hide()
        QGuiApplication.processEvents()
        # Brief settle so hide completes before grab
        QTimer.singleShot(120, self._perform_grab)

    def _perform_grab(self):
        mode = self._pending_mode or "full"
        try:
            if mode == "region":
                desktop = shot.grab_all_screens()
                if desktop.isNull():
                    self._restore_and_fail("Could not grab the desktop.")
                    return
                virtual_geo = shot.virtual_desktop_geometry()
                self._overlay = run_region_select(desktop, virtual_geo)
                self._overlay.region_selected.connect(
                    lambda rect, pix=desktop: self._on_region_selected(pix, rect)
                )
                self._overlay.cancelled.connect(self._on_region_cancelled)
                # Keep main window hidden while selecting
                return

            monitor_index = self.monitor_combo.currentData()
            if monitor_index is None or int(monitor_index) < 0:
                pixmap = shot.grab_all_screens()
            else:
                pixmap = shot.grab_screen_at_index(int(monitor_index))
            if pixmap.isNull():
                self._restore_and_fail("Could not grab the screen.")
                return
            self._finish_capture(pixmap)
        except Exception as exc:
            self._restore_and_fail(f"Capture failed: {exc}")

    def _on_region_selected(self, desktop: QPixmap, pixmap_rect: QRect):
        self._overlay = None
        cropped = shot.crop_pixmap(desktop, pixmap_rect)
        if cropped.isNull():
            self._restore_and_fail("Selection was too small.")
            return
        self._finish_capture(cropped)

    def _on_region_cancelled(self):
        self._overlay = None
        self._restore_window()
        self._set_busy(False)
        self._set_status("Region capture cancelled.")

    def _finish_capture(self, pixmap: QPixmap):
        result = shot.save_and_copy(pixmap)
        self._restore_window()
        self._set_busy(False)
        self._pending_mode = None
        if not result.success or result.pixmap is None:
            self._set_status(result.summary, state="error")
            return
        self._show_capture(result.pixmap, result.path)
        self._set_status(result.summary, state="success")
        self._refresh_recent()

    def _restore_and_fail(self, message: str):
        self._overlay = None
        self._pending_mode = None
        self._restore_window()
        self._set_busy(False)
        self._set_status(message, state="error")

    def _restore_window(self):
        win = self._hidden_window
        self._hidden_window = None
        if win is not None:
            win.show()
            win.raise_()
            win.activateWindow()

    def _show_capture(self, pixmap: QPixmap, path: Path | None):
        self._last_pixmap = pixmap
        self._last_path = path
        self._set_action_enabled(True)
        self._update_preview_pixmap()
        if path is not None:
            self.path_label.setText(str(path))
        else:
            self.path_label.setText("")

    def _update_preview_pixmap(self):
        if self._last_pixmap is None or self._last_pixmap.isNull():
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("No capture yet")
            return
        area = self.preview_label.size()
        target_w = max(area.width() - 16, 200)
        target_h = max(area.height() - 16, 160)
        scaled = self._last_pixmap.scaled(
            target_w,
            target_h,
            Qt.KeepAspectRatio,
            Qt.SmoothTransformation,
        )
        self.preview_label.setText("")
        self.preview_label.setPixmap(scaled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._last_pixmap is not None:
            self._update_preview_pixmap()

    def _copy_again(self):
        if self._last_pixmap is None:
            return
        if shot.copy_pixmap_to_clipboard(self._last_pixmap):
            self._set_status("Copied to clipboard.", state="success")
        else:
            self._set_status("Could not copy to clipboard.", state="error")

    def _open_file(self):
        if self._last_path is None or not self._last_path.is_file():
            self._set_status("No file to open.", state="error")
            return
        self._reveal_path(self._last_path)

    def _open_folder(self):
        folder = shot.ensure_save_dir()
        self._reveal_path(folder)

    def _save_as(self):
        if self._last_pixmap is None or self._last_pixmap.isNull():
            return
        suggested = shot.default_save_dir() / (
            self._last_path.name if self._last_path else shot.make_capture_filename()
        )
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save Screenshot As",
            str(suggested),
            "PNG Images (*.png)",
        )
        if not path_str:
            return
        path = Path(path_str)
        if path.suffix.lower() != ".png":
            path = path.with_suffix(".png")
        if shot.save_pixmap_png(self._last_pixmap, path):
            self._last_path = path
            self.path_label.setText(str(path))
            self._set_action_enabled(True)
            self._set_status(f"Saved: {path}", state="success")
            self._refresh_recent()
        else:
            self._set_status("Save As failed.", state="error")

    def _reveal_path(self, path: Path):
        try:
            if path.is_dir():
                os.startfile(str(path))  # noqa: S606 — Windows explorer
            else:
                subprocess.run(
                    ["explorer", "/select,", str(path)],
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
        except Exception as exc:
            self._set_status(f"Could not open: {exc}", state="error")

    def _refresh_recent(self):
        clear_layout(self.recent_rows)
        files = shot.list_recent_captures()
        if not files:
            self.recent_rows.addWidget(empty_row("No screenshots yet."))
            return
        for path in files:
            row = build_context_row(
                path.name,
                secondary_text=str(path.parent),
                on_click=lambda p=path: self._load_recent(p),
            )
            self.recent_rows.addWidget(row)

    def _load_recent(self, path: Path):
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            self._set_status(f"Could not load {path.name}", state="error")
            return
        self._show_capture(pixmap, path)
        shot.copy_pixmap_to_clipboard(pixmap)
        self._set_status(f"Loaded and copied: {path.name}", state="success")
