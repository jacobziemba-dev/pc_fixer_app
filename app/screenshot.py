"""Qt-only screenshot helpers: grab, crop, save PNG, clipboard."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QGuiApplication, QPainter, QPixmap


SAVE_FOLDER_NAME = "PC Fix Screenshots"
FILENAME_PREFIX = "PCFix_"
RECENT_LIMIT = 12


@dataclass(frozen=True)
class ScreenInfo:
    index: int
    name: str
    geometry: QRect
    is_primary: bool


@dataclass(frozen=True)
class CaptureResult:
    success: bool
    pixmap: QPixmap | None
    path: Path | None
    summary: str


def default_save_dir(home: Path | None = None) -> Path:
    base = Path(home) if home is not None else Path.home()
    return base / "Pictures" / SAVE_FOLDER_NAME


def ensure_save_dir(directory: Path | None = None) -> Path:
    target = Path(directory) if directory is not None else default_save_dir()
    target.mkdir(parents=True, exist_ok=True)
    return target


def make_capture_filename(when: datetime | None = None, *, existing: set[str] | None = None) -> str:
    stamp = (when or datetime.now()).strftime("%Y%m%d_%H%M%S")
    base = f"{FILENAME_PREFIX}{stamp}.png"
    if not existing or base not in existing:
        return base
    counter = 1
    while True:
        candidate = f"{FILENAME_PREFIX}{stamp}_{counter}.png"
        if candidate not in existing:
            return candidate
        counter += 1


def clamp_crop_rect(rect: QRect, bounds: QRect) -> QRect:
    """Normalize and clamp a selection rect to pixmap/image bounds."""
    normalized = QRect(rect).normalized()
    if not bounds.isValid() or bounds.isEmpty():
        return QRect()
    clipped = normalized.intersected(bounds)
    if clipped.width() < 1 or clipped.height() < 1:
        return QRect()
    return clipped


def list_screens(app=None) -> list[ScreenInfo]:
    gui = app or QGuiApplication.instance()
    if gui is None:
        return []
    primary = gui.primaryScreen()
    screens = []
    for index, screen in enumerate(gui.screens()):
        screens.append(
            ScreenInfo(
                index=index,
                name=screen.name() or f"Monitor {index + 1}",
                geometry=screen.geometry(),
                is_primary=screen is primary,
            )
        )
    return screens


def virtual_desktop_geometry(app=None) -> QRect:
    gui = app or QGuiApplication.instance()
    if gui is None:
        return QRect()
    primary = gui.primaryScreen()
    if primary is None:
        return QRect()
    return QRect(primary.virtualGeometry())


def stitch_screen_pixmaps(
    grabs: list[tuple[QPixmap, QRect]],
    virtual_geo: QRect,
) -> QPixmap:
    """Composite per-screen grabs into one pixmap covering virtual_geo."""
    if not virtual_geo.isValid() or virtual_geo.isEmpty():
        return QPixmap()
    canvas = QPixmap(virtual_geo.width(), virtual_geo.height())
    canvas.fill(Qt.black)
    painter = QPainter(canvas)
    try:
        for pixmap, geo in grabs:
            if pixmap.isNull() or not geo.isValid():
                continue
            painter.drawPixmap(geo.x() - virtual_geo.x(), geo.y() - virtual_geo.y(), pixmap)
    finally:
        painter.end()
    return canvas


def grab_all_screens(app=None) -> QPixmap:
    gui = app or QGuiApplication.instance()
    if gui is None:
        return QPixmap()
    virtual_geo = virtual_desktop_geometry(gui)
    grabs: list[tuple[QPixmap, QRect]] = []
    for screen in gui.screens():
        pixmap = screen.grabWindow(0)
        grabs.append((pixmap, screen.geometry()))
    return stitch_screen_pixmaps(grabs, virtual_geo)


def grab_screen_at_index(index: int, app=None) -> QPixmap:
    gui = app or QGuiApplication.instance()
    if gui is None:
        return QPixmap()
    screens = gui.screens()
    if index < 0 or index >= len(screens):
        return QPixmap()
    return screens[index].grabWindow(0)


def crop_pixmap(pixmap: QPixmap, rect: QRect) -> QPixmap:
    if pixmap.isNull():
        return QPixmap()
    bounds = QRect(0, 0, pixmap.width(), pixmap.height())
    clipped = clamp_crop_rect(rect, bounds)
    if clipped.isEmpty():
        return QPixmap()
    return pixmap.copy(clipped)


def copy_pixmap_to_clipboard(pixmap: QPixmap, app=None) -> bool:
    if pixmap.isNull():
        return False
    gui = app or QGuiApplication.instance()
    if gui is None:
        return False
    clipboard = gui.clipboard()
    if clipboard is None:
        return False
    clipboard.setPixmap(pixmap)
    return True


def save_pixmap_png(pixmap: QPixmap, path: Path) -> bool:
    if pixmap.isNull():
        return False
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return bool(pixmap.save(str(path), "PNG"))


def list_recent_captures(directory: Path | None = None, limit: int = RECENT_LIMIT) -> list[Path]:
    folder = Path(directory) if directory is not None else default_save_dir()
    if not folder.is_dir():
        return []
    files = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".png"]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return files[: max(0, limit)]


def save_and_copy(
    pixmap: QPixmap,
    *,
    directory: Path | None = None,
    when: datetime | None = None,
    app=None,
) -> CaptureResult:
    if pixmap.isNull():
        return CaptureResult(False, None, None, "Capture was empty.")

    folder = ensure_save_dir(directory)
    existing = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
    filename = make_capture_filename(when, existing=existing)
    path = folder / filename

    if not save_pixmap_png(pixmap, path):
        return CaptureResult(False, pixmap, None, "Could not save PNG.")

    copied = copy_pixmap_to_clipboard(pixmap, app=app)
    if copied:
        summary = f"Saved and copied: {path}"
    else:
        summary = f"Saved (clipboard unavailable): {path}"
    return CaptureResult(True, pixmap, path, summary)
