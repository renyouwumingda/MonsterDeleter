"""Regression tests for the fixes applied during the adversarial review.

Run with:  python -m pytest tests/test_fixes.py -v
Requires QT_QPA_PLATFORM=offscreen for the widget-level tests.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QRect, QPoint
from PyQt6.QtGui import QImage, QColor

from main import (clamp_point_to_screen, compute_dialog_layout, SCREEN_MARGIN,
                  _strip_black_fringe, _load_sheet_frames, _sprite_cache,
                  _sprite_cache_lock, register_context_menu, MENU_KEY_BASES)


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


def make_screen(scr_left=0, scr_top=0, scr_w=1920, scr_h=1080):
    return QRect(scr_left, scr_top, scr_w, scr_h)


# ---------------------------------------------------------------- pure math

def test_clamp_pushes_right_overflow_left():
    rect = make_screen(scr_w=1920)
    left, top = clamp_point_to_screen(1900, 100, 400, 50, rect)
    assert left + 400 <= rect.right() - SCREEN_MARGIN
    assert left <= rect.right() - SCREEN_MARGIN


def test_clamp_pushes_left_overflow_right():
    rect = make_screen(scr_w=1920)
    left, top = clamp_point_to_screen(-300, 100, 400, 50, rect)
    assert left >= rect.left() + SCREEN_MARGIN


def test_clamp_pushes_bottom_overflow_up():
    rect = make_screen(scr_h=1080)
    left, top = clamp_point_to_screen(100, 1100, 200, 300, rect)
    assert top + 300 <= rect.bottom() - SCREEN_MARGIN


def test_clamp_pushes_top_overflow_down():
    rect = make_screen(scr_h=1080)
    left, top = clamp_point_to_screen(100, -400, 200, 300, rect)
    assert top >= rect.top() + SCREEN_MARGIN


def test_clamp_keeps_fitting_position():
    rect = make_screen()
    assert clamp_point_to_screen(500, 500, 200, 300, rect) == (500, 500)


def test_clamp_wider_than_screen_never_escapes():
    # Even an oversized widget must stay within the screen
    rect = make_screen(scr_w=800, scr_h=600)
    left, top = clamp_point_to_screen(-50, -50, 5000, 5000, rect)
    assert rect.left() + SCREEN_MARGIN <= left
    assert left <= rect.right() - SCREEN_MARGIN
    assert rect.top() + SCREEN_MARGIN <= top
    assert top <= rect.bottom() - SCREEN_MARGIN


def test_layout_normal_below_screen_middle():
    rect = make_screen()  # 1920x1080
    monster_w, monster_h = 300, 250
    anchor_x, anchor_y = 800, 400  # monster top-left somewhere in the middle
    (bx, by), (cx, cy) = compute_dialog_layout(
        anchor_x, anchor_y, monster_w, monster_h, 260, 60, 300, 44, rect)
    # Bubble above the monster, choices below it
    assert by + 60 <= anchor_y - 10
    assert cy >= anchor_y + monster_h - 20
    # Everything within the screen
    assert rect.contains(QRect(bx, by, 260, 60))
    assert rect.contains(QRect(cx, cy, 300, 44))


def test_layout_flips_above_when_bottom_would_overflow():
    rect = make_screen()  # 1920x1080
    monster_w, monster_h = 200, 200
    anchor_y = 1050  # monster near the very bottom
    _, (cx, cy) = compute_dialog_layout(
        800, anchor_y, monster_w, monster_h, 260, 60, 300, 44, rect)
    # Choices must end up above the monster, not below the screen
    assert cy + 44 <= rect.bottom() - SCREEN_MARGIN
    assert cy < anchor_y
    # And both widgets are fully visible
    (bx, by), (cx2, cy2) = compute_dialog_layout(
        800, anchor_y, monster_w, monster_h, 260, 60, 300, 44, rect)
    assert rect.contains(QRect(bx, by, 260, 60))
    assert rect.contains(QRect(cx2, cy2, 300, 44))


def test_layout_flips_above_when_even_walk_space_not_enough():
    rect = make_screen(scr_h=100)  # tiny screen, both layouts must clamp
    monster_w, monster_h = 200, 80
    (bx, by), (cx, cy) = compute_dialog_layout(
        0, 50, monster_w, monster_h, 260, 60, 300, 44, rect)
    assert rect.contains(QRect(bx, by, 260, 60))
    assert rect.contains(QRect(cx, cy, 300, 44))


def test_layout_does_not_overflow_left_or_right():
    rect = make_screen()
    (bx, by), (cx, cy) = compute_dialog_layout(
        -400, 500, 200, 200, 800, 60, 900, 44, rect)
    assert rect.left() - SCREEN_MARGIN - 1 <= bx
    assert cx >= rect.left() + SCREEN_MARGIN
    assert bx + 800 <= rect.right() + SCREEN_MARGIN
    assert cx + 900 <= rect.right() + SCREEN_MARGIN


# ---------------------------------------------------------------- registry

def test_register_context_menu_writes_all_three_entries(monkeypatch):
    created = []
    values = []

    class FakeKey:
        def __init__(self, path):
            self.path = path

    def fake_createkey(hive, path):
        created.append(path)
        return FakeKey(path)

    def fake_setvalue(key, name, typ, value):
        values.append((key.path, name, value))

    def fake_setvalueex(key, name, *args):
        values.append((key.path, name, args[2]))

    def fake_closekey(key):
        pass

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr("main.winreg.CreateKey", fake_createkey)
    monkeypatch.setattr("main.winreg.SetValue", fake_setvalue)
    monkeypatch.setattr("main.winreg.SetValueEx", fake_setvalueex)
    monkeypatch.setattr("main.winreg.CloseKey", fake_closekey)

    register_context_menu()

    # One entry for files, one for folders, one for the desktop background
    menu_keys = [p for p in created if not p.endswith(r"\command")]
    assert [p for p, _ in MENU_KEY_BASES] == menu_keys
    # The background entry must NOT pass a %1 target
    bg_command = next(v for k, n, v in values
                      if n == "" and k == r"Software\Classes\Directory\Background\shell\SummonMonster\command")
    assert "%1" not in bg_command
    # The file entry must pass %1
    file_command = next(v for k, n, v in values
                        if n == "" and k == r"Software\Classes\*\shell\SummonMonster\command")
    assert "%1" in file_command


# ---------------------------------------------------------------- sprite cleanup

def _make_fringe_sheet(path):
    """Write a 5x3 sheet whose frames include dark semi-transparent pixels."""
    image = QImage(50, 30, QImage.Format.Format_ARGB32)
    image.fill(QColor(0, 0, 0, 0))
    # A dark, semi-transparent pixel (the chroma-key bleed we must kill)
    image.setPixelColor(1, 1, QColor(5, 8, 3, 20))
    # A legit dark pixel with real alpha (must be preserved)
    image.setPixelColor(2, 2, QColor(6, 6, 6, 200))
    ok = image.save(path)
    assert ok


def test_fringe_pixels_are_removed(tmp_path):
    sheet = str(tmp_path / "sheet.png")
    _make_fringe_sheet(sheet)
    frames = _load_sheet_frames(sheet, 5, 3, 200)
    assert frames is not None
    # sheet is 50x30, each frame is 10x10, scaled x20 to a 200x200 frame
    frame = frames[0]  # top-left frame slice
    # The bleed pixel at sheet (1,1) -> frame (20,20) became fully transparent
    bleed = frame.pixelColor(20, 20)
    assert bleed.alpha() == 0
    # The legit dark pixel at sheet (2,2) -> frame (40,40) keeps real alpha
    surface = frame.pixelColor(40, 40)
    assert surface.alpha() >= 40


def test_sprite_cache_is_shared(monkeypatch, tmp_path, qapp):
    from main import SpriteAnimator
    sheet = str(tmp_path / "sheet2.png")
    _make_fringe_sheet(sheet)
    with _sprite_cache_lock:
        _sprite_cache.clear()
    animator = SpriteAnimator()
    assert animator.load_spritesheet(sheet, target_height=200)
    with _sprite_cache_lock:
        frames = _sprite_cache.get((sheet, 200))
    assert frames is not None and len(frames) == 15
    assert len(animator.frames) == 15


# ---------------------------------------------------------------- integration

def test_show_dialog_stays_on_screen_at_bottom_of_screen(qapp, tmp_path, monkeypatch):
    """Reproduces issues #5/#8: file at the screen bottom previously pushed the
    choice buttons off-screen (stuck, only killable via Task Manager)."""
    from main import MonsterDeleter

    target = str(tmp_path / "target.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write("x")

    # Replace heavy sprite loading with a stub so the test is fast
    def fake_load(self, filepath, cols=5, rows=3, target_height=250, frame_indices=None):
        self.frames = [QImage(30, 30, QImage.Format.Format_ARGB32) for _ in range(4)]
        self.resize(30, 30)
        return True

    monkeypatch.setattr("main.SpriteAnimator.load_spritesheet", fake_load)

    ex = MonsterDeleter(target)
    screen = ex.geometry()

    # Simulate: user clicked a file icon near the very bottom of the screen
    ex.target_pos = QPoint(screen.width() // 2, screen.height() - 40)
    # Monster ends its walk right beside the target
    ex.animator.resize(300, 250)
    ex.animator.move(ex.target_pos.x() - 330, ex.target_pos.y() - 150)
    ex.show()

    ex.show_dialog()

    for widget in (ex.bubble, ex.choices):
        geo = widget.frameGeometry()
        assert geo.bottom() <= screen.bottom() + 1, f"{widget} overflows bottom"
        assert geo.top() >= screen.top() - 1, f"{widget} overflows top"
        assert geo.left() >= screen.left() - 1, f"{widget} overflows left"
        assert geo.right() <= screen.right() + 1, f"{widget} overflows right"

    ex.bubble.hide()
    ex.choices.hide()
    ex.close()


def test_delete_failure_is_reported(qapp, tmp_path, monkeypatch):
    """Issue #4: a failed trash operation must surface visibly, not vanish."""
    import send2trash
    from main import MonsterDeleter

    target = str(tmp_path / "locked.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write("x")

    def fake_load(self, filepath, cols=5, rows=3, target_height=250, frame_indices=None):
        self.frames = [QImage(30, 30, QImage.Format.Format_ARGB32) for _ in range(4)]
        self.resize(30, 30)
        return True

    def boom(path):
        raise OSError("file in use by another program")

    monkeypatch.setattr("main.SpriteAnimator.load_spritesheet", fake_load)
    monkeypatch.setattr(send2trash, "send2trash", boom)

    ex = MonsterDeleter(target)
    ex.show()
    seen = []

    def record(ok, error):
        seen.append((ok, error))

    ex.deleteFinished.connect(record)
    ex.delete_target_file()  # sync in test; in production it runs in a thread
    assert seen and seen[0][0] is False and "file in use" in seen[0][1]
    ex.close()