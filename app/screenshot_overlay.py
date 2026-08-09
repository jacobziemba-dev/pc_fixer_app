"""Fullscreen dim overlay for region screenshot selection."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget


class RegionSelectOverlay(QWidget):
    """Dim rubber-band overlay. Emits desktop-relative selection or cancelled."""

    region_selected = Signal(QRect)
    cancelled = Signal()

    def __init__(self, desktop_pixmap: QPixmap, virtual_geo: QRect, parent=None):
        super().__init__(parent)
        self._desktop = desktop_pixmap
        self._virtual_geo = QRect(virtual_geo)
        self._origin: QPoint | None = None
        self._current: QPoint | None = None
        self._finished = False

        self.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, False)
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.setGeometry(self._virtual_geo)
        self.setFocusPolicy(Qt.StrongFocus)

    def selection_rect(self) -> QRect:
        if self._origin is None or self._current is None:
            return QRect()
        local = QRect(self._origin, self._current).normalized()
        if local.width() < 2 or local.height() < 2:
            return QRect()
        # Map overlay-local coords to virtual-desktop coords used by the pixmap
        return QRect(
            local.x() + self._virtual_geo.x(),
            local.y() + self._virtual_geo.y(),
            local.width(),
            local.height(),
        )

    def showEvent(self, event):
        super().showEvent(event)
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.ActiveWindowFocusReason)

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)

        # Draw the pre-captured desktop so the dim UI is not in the shot source
        if not self._desktop.isNull():
            painter.drawPixmap(0, 0, self._desktop)
        else:
            painter.fillRect(self.rect(), QColor(20, 24, 32))

        selection = QRect()
        if self._origin is not None and self._current is not None:
            selection = QRect(self._origin, self._current).normalized()

        dim = QColor(0, 0, 0, 140)
        if selection.isEmpty() or selection.width() < 2 or selection.height() < 2:
            painter.fillRect(self.rect(), dim)
        else:
            # Dim everything except the selection hole
            painter.fillRect(0, 0, self.width(), selection.top(), dim)
            painter.fillRect(
                0,
                selection.bottom() + 1,
                self.width(),
                self.height() - selection.bottom() - 1,
                dim,
            )
            painter.fillRect(
                0,
                selection.top(),
                selection.left(),
                selection.height(),
                dim,
            )
            painter.fillRect(
                selection.right() + 1,
                selection.top(),
                self.width() - selection.right() - 1,
                selection.height(),
                dim,
            )
            pen = QPen(QColor(88, 160, 255), 2)
            painter.setPen(pen)
            painter.drawRect(selection.adjusted(0, 0, -1, -1))

            # Size label
            label = f"{selection.width()} × {selection.height()}"
            painter.setPen(QColor(230, 230, 236))
            painter.drawText(
                selection.left() + 8,
                max(selection.top() - 8, 16),
                label,
            )

        painter.setPen(QColor(200, 200, 210))
        painter.drawText(
            16,
            28,
            "Drag to select · Esc to cancel · Release to capture",
        )
        painter.end()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.LeftButton or self._finished:
            return
        self._origin = event.position().toPoint()
        self._current = self._origin
        self.update()

    def mouseMoveEvent(self, event: QMouseEvent):
        if self._origin is None or self._finished:
            return
        self._current = event.position().toPoint()
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() != Qt.LeftButton or self._finished:
            return
        self._current = event.position().toPoint()
        rect = self.selection_rect()
        # Convert desktop-absolute rect into pixmap-local coords (0,0 = virtual top-left)
        pixmap_rect = QRect(
            rect.x() - self._virtual_geo.x(),
            rect.y() - self._virtual_geo.y(),
            rect.width(),
            rect.height(),
        )
        if pixmap_rect.width() < 2 or pixmap_rect.height() < 2:
            self._finish_cancel()
            return
        self._finish_select(pixmap_rect)

    def keyPressEvent(self, event: QKeyEvent):
        if event.key() == Qt.Key_Escape:
            self._finish_cancel()
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            rect = self.selection_rect()
            pixmap_rect = QRect(
                rect.x() - self._virtual_geo.x(),
                rect.y() - self._virtual_geo.y(),
                rect.width(),
                rect.height(),
            )
            if pixmap_rect.width() >= 2 and pixmap_rect.height() >= 2:
                self._finish_select(pixmap_rect)
                return
            self._finish_cancel()
            return
        super().keyPressEvent(event)

    def _finish_select(self, pixmap_rect: QRect):
        if self._finished:
            return
        self._finished = True
        self.hide()
        self.region_selected.emit(pixmap_rect)
        self.close()

    def _finish_cancel(self):
        if self._finished:
            return
        self._finished = True
        self.hide()
        self.cancelled.emit()
        self.close()


def run_region_select(desktop_pixmap: QPixmap, virtual_geo: QRect | None = None) -> RegionSelectOverlay:
    """Create and show a region overlay. Caller connects signals."""
    geo = virtual_geo if virtual_geo is not None else (
        QGuiApplication.primaryScreen().virtualGeometry()
        if QGuiApplication.primaryScreen()
        else QRect()
    )
    overlay = RegionSelectOverlay(desktop_pixmap, geo)
    overlay.show()
    overlay.raise_()
    overlay.activateWindow()
    return overlay
