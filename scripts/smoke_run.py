"""Offscreen end-to-end smoke test: runs the whole monster sequence against a
real temp file and verifies the file is trashed and the app exits cleanly.

Usage:  py -3.12 scripts/smoke_run.py
"""
import os
import sys
import tempfile
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QPoint, QTimer, QPropertyAnimation
from PyQt6.QtGui import QImage, QPixmap

import main

orig_set_duration = QPropertyAnimation.setDuration

def fast_animation(self, duration):
    orig_set_duration(self, min(duration, 150))

QPropertyAnimation.setDuration = fast_animation

def fake_load(self, filepath, cols=5, rows=3, target_height=250, frame_indices=None):
    # Real sheets have 15 frames; the kick detection counts on frame index 5
    self.frames = [QPixmap.fromImage(QImage(30, 30, QImage.Format.Format_ARGB32))
                   for _ in range(15)]
    self.resize(30, 30)
    return True

main.SpriteAnimator.load_spritesheet = fake_load

def fake_preload():
    pass

main.preload_spritesheets = fake_preload

# The app calls sys.exit(0) itself when done; neutralize it so this harness
# can verify the post-condition (file actually trashed) before it exits.
main.sys.exit = lambda code=None: None

app = QApplication(sys.argv)

with tempfile.TemporaryDirectory() as tmp:
    target = os.path.join(tmp, "smoke_target.txt")
    with open(target, "w", encoding="utf-8") as f:
        f.write("delete me")

    ex = main.MonsterDeleter(target)
    ex.show()
    tried_exit = {"done": False}

    def watch_exit():
        app.processEvents()
        if ex.choices.isVisible():
            ex.choices.btn1.click()
        if ex._exiting:
            tried_exit["done"] = True
        else:
            QTimer.singleShot(20, watch_exit)

    # Kick the state machine off: simulate the sniper click on the file
    ex.target_pos = QPoint(100, 100)
    ex.monster_sequence_started = True
    ex.init_monster_sequence()
    QTimer.singleShot(50, watch_exit)

    deadline = 15000
    elapsed = 0
    while not tried_exit["done"] and elapsed < deadline:
        app.processEvents()
        threading.Event().wait(0.02)
        elapsed += 20

    if not tried_exit["done"]:
        print("FAIL: app did not exit on its own")
        sys.exit(1)

    # Wait for any pending trash thread
    if ex._delete_thread is not None:
        ex._delete_thread.join(timeout=5)

    if os.path.exists(target):
        print("FAIL: target file was NOT trashed")
        sys.exit(1)

    print("PASS: animation completed, file trashed, app exited")
    sys.exit(0)