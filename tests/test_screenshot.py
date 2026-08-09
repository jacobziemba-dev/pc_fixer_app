from datetime import datetime
import os
import time

from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication

from app import screenshot as shot


def _ensure_app():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


_ensure_app()


def test_default_save_dir_under_pictures(tmp_path):
    result = shot.default_save_dir(tmp_path)
    assert result == tmp_path / "Pictures" / "PC Fix Screenshots"


def test_ensure_save_dir_creates_folder(tmp_path):
    target = tmp_path / "Pictures" / "PC Fix Screenshots"
    assert not target.exists()
    created = shot.ensure_save_dir(target)
    assert created == target
    assert target.is_dir()


def test_make_capture_filename_pattern():
    when = datetime(2026, 8, 9, 18, 37, 5)
    name = shot.make_capture_filename(when)
    assert name == "PCFix_20260809_183705.png"


def test_make_capture_filename_avoids_collision():
    when = datetime(2026, 8, 9, 18, 37, 5)
    existing = {"PCFix_20260809_183705.png", "PCFix_20260809_183705_1.png"}
    name = shot.make_capture_filename(when, existing=existing)
    assert name == "PCFix_20260809_183705_2.png"


def test_clamp_crop_rect_normalizes_and_clips():
    bounds = QRect(0, 0, 100, 80)
    # Dragged bottom-right to top-left, overflowing
    raw = QRect(90, 70, -120, -100)
    clipped = shot.clamp_crop_rect(raw, bounds)
    assert clipped == QRect(0, 0, 90, 70)


def test_clamp_crop_rect_rejects_empty():
    bounds = QRect(0, 0, 100, 80)
    assert shot.clamp_crop_rect(QRect(10, 10, 0, 5), bounds).isEmpty()
    assert shot.clamp_crop_rect(QRect(200, 200, 10, 10), bounds).isEmpty()


def test_stitch_screen_pixmaps_places_by_geometry():
    virtual = QRect(0, 0, 200, 100)
    left = QPixmap(100, 100)
    left.fill(QColor("red"))
    right = QPixmap(100, 100)
    right.fill(QColor("blue"))
    canvas = shot.stitch_screen_pixmaps(
        [(left, QRect(0, 0, 100, 100)), (right, QRect(100, 0, 100, 100))],
        virtual,
    )
    assert canvas.width() == 200
    assert canvas.height() == 100
    assert canvas.toImage().pixelColor(10, 10) == QColor(Qt.red)
    assert canvas.toImage().pixelColor(150, 10) == QColor(Qt.blue)


def test_crop_pixmap_uses_clamped_rect():
    pix = QPixmap(50, 40)
    pix.fill(QColor("green"))
    cropped = shot.crop_pixmap(pix, QRect(-5, -5, 20, 15))
    assert cropped.width() == 15
    assert cropped.height() == 10


def test_list_recent_captures_orders_by_mtime(tmp_path):
    folder = tmp_path / "shots"
    folder.mkdir()
    older = folder / "a.png"
    newer = folder / "b.png"
    older.write_bytes(b"x")
    newer.write_bytes(b"y")
    now = time.time()
    os.utime(older, (now - 10, now - 10))
    os.utime(newer, (now, now))
    (folder / "note.txt").write_text("ignore")

    recent = shot.list_recent_captures(folder, limit=12)
    assert recent == [newer, older]


def test_save_pixmap_png(tmp_path):
    pix = QPixmap(8, 8)
    pix.fill(QColor("white"))
    path = tmp_path / "out.png"
    assert shot.save_pixmap_png(pix, path) is True
    assert path.is_file()
    assert path.stat().st_size > 0
