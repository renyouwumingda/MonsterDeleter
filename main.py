import sys
import os
import threading
import winreg
from PyQt6.QtWidgets import QApplication, QWidget, QLabel, QPushButton, QVBoxLayout, QHBoxLayout, QGraphicsDropShadowEffect
from PyQt6.QtCore import Qt, QTimer, QPropertyAnimation, QPoint, QEasingCurve, pyqtSignal, QUrl, pyqtProperty
from PyQt6.QtGui import QPixmap, QPainter, QColor, QTransform, QImage, QPainterPath, QCursor, QPen
from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput

def get_resource_path(relative_path):
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, relative_path)

SPRITE_DIR = get_resource_path("assets")
COLS = 5
ROWS = 3

# Margin kept between any popup and the screen edge
SCREEN_MARGIN = 10

# Chroma-key bleed cleanup: pixels darker than this (per channel) and more
# transparent than this were green-screen leftovers (RGB kept in the alpha=0
# region of the spritesheets) and produce black fringes after smooth scaling.
FRINGE_MAX_LUMINANCE = 25
FRINGE_MAX_ALPHA = 40

# Sprite frame cache: (filepath, target_height) -> list[QImage].
# Populated once (ideally on a background thread at startup) so phase changes,
# especially the ~13 MB explosion sheet, never freeze the UI thread.
_sprite_cache = {}
_sprite_cache_lock = threading.Lock()

# Context menu entries: (registry key path, pass %1 to the app)
# The desktop-background entry is spectacle-only: it receives no path argument
# so it can never accidentally send a folder (e.g. the current directory) to trash.
MENU_KEY_BASES = [
    (r"Software\Classes\*\shell\SummonMonster", True),
    (r"Software\Classes\Directory\shell\SummonMonster", True),
    (r"Software\Classes\Directory\Background\shell\SummonMonster", False),
]

def _load_sheet_frames(filepath, cols, rows, target_height):
    image = QImage(filepath)
    if image.isNull():
        return None
    frame_w = image.width() // cols
    frame_h = image.height() // rows
    frames = []
    for r in range(rows):
        for c in range(cols):
            frame = image.copy(c * frame_w, r * frame_h, frame_w, frame_h)
            frame = frame.scaledToHeight(target_height, Qt.TransformationMode.SmoothTransformation)
            frames.append(_strip_black_fringe(frame))
    return frames

def _strip_black_fringe(image):
    """Remove chroma-key bleed: near-transparent near-black pixels become fully transparent.

    Works directly on the ARGB32 byte buffer (BGRA on little-endian) instead of
    pixelColor()/setPixelColor() per pixel - roughly 5x faster, which keeps the
    startup preload thread from hogging the GIL for as long."""
    if image.format() != QImage.Format.Format_ARGB32:
        image = image.convertToFormat(QImage.Format.Format_ARGB32)
    width = image.width()
    height = image.height()
    bpl = image.bytesPerLine()
    ptr = image.bits()
    ptr.setsize(height * bpl)
    buf = bytearray(memoryview(ptr))
    for y in range(height):
        row = y * bpl
        for x in range(width):
            i = row + x * 4
            alpha = buf[i + 3]
            if 0 < alpha <= FRINGE_MAX_ALPHA:
                if (buf[i] <= FRINGE_MAX_LUMINANCE and buf[i + 1] <= FRINGE_MAX_LUMINANCE
                        and buf[i + 2] <= FRINGE_MAX_LUMINANCE):
                    buf[i] = buf[i + 1] = buf[i + 2] = buf[i + 3] = 0
    return QImage(bytes(buf), width, height, bpl, QImage.Format.Format_ARGB32)

def preload_spritesheets():
    """Load every spritesheet into the cache off the UI thread."""
    sheets = [
        ("走路动效_spritesheet_transparent.png", 250),
        ("指着文件_spritesheet_transparent.png", 250),
        ("踹文件动效_spritesheet_transparent.png", 250),
        ("雷欧登场_spritesheet_transparent.png", 250),
        ("出场飞行动效_spritesheet_transparent.png", 250),
        ("爆炸_spritesheet_transparent.png", 150),
    ]
    for name, target_height in sheets:
        path = os.path.join(SPRITE_DIR, name)
        if os.path.exists(path):
            frames = _load_sheet_frames(path, COLS, ROWS, target_height)
            if frames is not None:
                with _sprite_cache_lock:
                    _sprite_cache[(path, target_height)] = frames

def clamp_point_to_screen(left, top, width, height, screen_rect):
    """Push (left, top) so the rect [left, top, width, height] stays fully
    inside screen_rect with SCREEN_MARGIN on every edge. Pure, testable."""
    margin = SCREEN_MARGIN
    left = max(screen_rect.left() + margin,
               min(left, screen_rect.right() - margin - width))
    top = max(screen_rect.top() + margin,
              min(top, screen_rect.bottom() - margin - height))
    return left, top

def compute_dialog_layout(anchor_x, anchor_y, monster_w, monster_h,
                          bubble_w, bubble_h, choices_w, choices_h, screen_rect):
    """Compute clamped positions for the bubble and the choices popup around
    the monster's top-left global position. Prefers bubble above / choices
    below the monster; if the screen is too short, stacks both above it.
    Returns ((bubble_x, bubble_y), (choices_x, choices_y))."""
    bubble_left = anchor_x + monster_w // 2 - bubble_w // 2
    choices_left = anchor_x + monster_w // 2 - choices_w // 2
    below_bottom = anchor_y + monster_h + choices_h + 20
    if below_bottom <= screen_rect.bottom() - SCREEN_MARGIN:
        bubble_y = anchor_y - bubble_h - 20
        choices_y = anchor_y + monster_h - 20
    else:
        choices_y = anchor_y - choices_h - 20
        bubble_y = anchor_y - choices_h - bubble_h - 30
    bubble_pos = clamp_point_to_screen(bubble_left, bubble_y, bubble_w, bubble_h, screen_rect)
    choices_pos = clamp_point_to_screen(choices_left, choices_y, choices_w, choices_h, screen_rect)
    return bubble_pos, choices_pos

def register_context_menu():
    try:
        is_frozen = bool(getattr(sys, "frozen", False))
        if is_frozen:
            command_base = f'"{sys.executable}"'
            icon_str = f'"{sys.executable}",0'
        else:
            script_path = os.path.abspath(__file__)
            command_base = f'"{sys.executable}" "{script_path}"'
            icon_str = "shell32.dll,32"
        for key_path, pass_target in MENU_KEY_BASES:
            command_str = command_base + (' "%1"' if pass_target else '')
            key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path)
            winreg.SetValue(key, "", winreg.REG_SZ, "召唤大将怪兽摧毁")
            winreg.SetValueEx(key, "Icon", 0, winreg.REG_SZ, icon_str)
            winreg.CloseKey(key)
            command_key_path = key_path + r"\command"
            command_key = winreg.CreateKey(winreg.HKEY_CURRENT_USER, command_key_path)
            winreg.SetValue(command_key, "", winreg.REG_SZ, command_str)
            winreg.CloseKey(command_key)
    except Exception as e:
        print(f"Error registering menu: {e}")

class SpriteAnimator(QLabel):
    animationFinished = pyqtSignal()
    frameChanged = pyqtSignal(int)
    
    def __init__(self, parent=None):
        super().__init__(parent)
        self.frames = []
        self.current_frame = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.next_frame)
        self.loop = True
        self.flip_horizontal = False
        self.is_playing = False

    def load_spritesheet(self, filepath, cols=COLS, rows=ROWS, target_height=250, frame_indices=None):
        transparent_path = filepath.replace(".png", "_transparent.png")
        if os.path.exists(transparent_path):
            filepath = transparent_path
            
        if not os.path.exists(filepath):
            print(f"Error: Sprite not found at {filepath}")
            return False

        key = (filepath, target_height)
        with _sprite_cache_lock:
            frames = _sprite_cache.get(key)
        if frames is None:
            frames = _load_sheet_frames(filepath, cols, rows, target_height)
            if frames is None:
                print(f"Error: Failed to load image {filepath}")
                return False
            with _sprite_cache_lock:
                _sprite_cache[key] = frames
        self.frames = [QPixmap.fromImage(frame) for frame in frames]
                
        if frame_indices is not None:
            self.frames = [self.frames[i] for i in frame_indices if i < len(self.frames)]
                
        if self.frames:
            self.resize(self.frames[0].size())
        return True

    def set_flip(self, flip):
        self.flip_horizontal = flip
        self._update_frame()

    def play(self, fps=8, loop=True):
        self.loop = loop
        self.current_frame = 0
        self.is_playing = True
        self.timer.start(1000 // fps)
        self._update_frame()

    def stop(self):
        self.timer.stop()
        self.is_playing = False

    def next_frame(self):
        if not self.frames:
            return
            
        self.current_frame += 1
        if self.current_frame >= len(self.frames):
            if self.loop:
                self.current_frame = 0
            else:
                self.current_frame = len(self.frames) - 1
                self.stop()
                self._update_frame()
                self.frameChanged.emit(self.current_frame)
                self.animationFinished.emit()
                return
                
        self._update_frame()
        self.frameChanged.emit(self.current_frame)
        
    def _update_frame(self):
        if not self.frames:
            return
        frame = self.frames[self.current_frame]
        if self.flip_horizontal:
            transform = QTransform().scale(-1, 1)
            frame = frame.transformed(transform, Qt.TransformationMode.SmoothTransformation)
        self.setPixmap(frame)


class BubbleWidget(QWidget):
    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        
        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 15) # Leave space at bottom for the tail
        self.lbl_text = QLabel(text)
        
        # Modern Sleek UI Design for text
        style = """
            QLabel {
                color: #1c1c1e; 
                padding: 15px 30px; 
                font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif; 
                font-size: 20px; 
                font-weight: 600;
            }
        """
        self.lbl_text.setStyleSheet(style)
        
        self.lbl_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_text)
        self.setLayout(layout)
        
        # Soft realistic modern shadow on the whole widget
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 8)
        shadow.setColor(QColor(0, 0, 0, 40))
        self.setGraphicsEffect(shadow)

    def set_text(self, text):
        self.lbl_text.setText(text)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 240))
        
        rect = self.rect()
        
        # Bubble body
        path = QPainterPath()
        path.addRoundedRect(0, 0, float(rect.width()), float(rect.height() - 15), 20.0, 20.0)
        
        # Dialog Tail pointing to the monster (bottom middle)
        tail = QPainterPath()
        tail.moveTo(float(rect.width()) / 2 - 15, float(rect.height() - 15))
        tail.lineTo(float(rect.width()) / 2, float(rect.height()))
        tail.lineTo(float(rect.width()) / 2 + 15, float(rect.height() - 15))
        path.addPath(tail)
        
        painter.drawPath(path)

class ChoicesWidget(QWidget):
    choiceMade = pyqtSignal()
    cancelRequested = pyqtSignal()
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        layout = QHBoxLayout()
        layout.setSpacing(15)
        
        self.btn1 = QPushButton("是的")
        self.btn2 = QPushButton("嘤嘤嘤就是这个")
        
        # Modern Sleek UI Design
        btn_style = """
            QPushButton {
                background-color: rgba(255, 255, 255, 240); 
                color: #1c1c1e; 
                border: 1px solid #e5e5ea; 
                border-radius: 18px; 
                padding: 12px 25px; 
                font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif; 
                font-size: 16px; 
                font-weight: 600;
            }
            QPushButton:hover {
                background-color: #007aff;
                color: #ffffff;
                border: 1px solid #007aff;
            }
            QPushButton:pressed {
                background-color: #005bb5;
                color: #ffffff;
            }
        """
        self.btn1.setStyleSheet(btn_style)
        self.btn2.setStyleSheet(btn_style)
        
        # Add soft shadows to buttons
        shadow1 = QGraphicsDropShadowEffect()
        shadow1.setBlurRadius(15)
        shadow1.setOffset(0, 5)
        shadow1.setColor(QColor(0, 0, 0, 30))
        self.btn1.setGraphicsEffect(shadow1)

        shadow2 = QGraphicsDropShadowEffect()
        shadow2.setBlurRadius(15)
        shadow2.setOffset(0, 5)
        shadow2.setColor(QColor(0, 0, 0, 30))
        self.btn2.setGraphicsEffect(shadow2)
        
        self.btn1.clicked.connect(self.on_click)
        self.btn2.clicked.connect(self.on_click)
        
        layout.addWidget(self.btn1)
        layout.addWidget(self.btn2)
        self.setLayout(layout)

    def on_click(self):
        self.hide()
        self.choiceMade.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.cancelRequested.emit()
        else:
            super().keyPressEvent(event)


class MonsterDeleter(QWidget):
    deleteFinished = pyqtSignal(bool, str)

    def __init__(self, target_file):
        super().__init__()
        self.target_file = target_file
        self.target_pos = None
        self._bg_opacity = 0.0
        self.monster_sequence_started = False
        self._bg_pixmap = None
        self._bg_offset = QPoint()
        self._delete_thread = None
        self._exiting = False
        
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        
        # Cover the screen the mouse is on (multi-monitor support)
        screen = QApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = QApplication.primaryScreen()
        self.setGeometry(screen.geometry())
        
        self.animator = SpriteAnimator(self)
        self.animator.hide()
        
        self.explosion_animator = SpriteAnimator(self)
        self.explosion_animator.hide()
        
        self.bubble = BubbleWidget("喂，是这个吗？")
        self.choices = ChoicesWidget()
        self.choices.cancelRequested.connect(self.on_app_exit)
        self.deleteFinished.connect(self.on_delete_result)
        
        # Defer audio player creation + silent decoder prewarm until right
        # after the window shows: creating QMediaPlayer loads the Qt
        # multimedia backend (~600 ms in the packaged exe) and would
        # otherwise delay the first frame. _ensure_audio() covers the
        # unlikely case that the user acts before the timer fires.
        QTimer.singleShot(300, self.init_audio)
        
        # Always launch the sniper targeting UI for interactive aiming
        self.init_targeting_ui()

    @pyqtProperty(float)
    def bg_opacity(self):
        return self._bg_opacity
        
    @bg_opacity.setter
    def bg_opacity(self, value):
        self._bg_opacity = value
        self.update()

    def _ensure_audio(self):
        """Audio is created lazily after the window shows; if something
        needs it before the deferred timer has run, create it now."""
        if not hasattr(self, "bgm_player"):
            self.init_audio()

    def init_audio(self):
        if hasattr(self, "bgm_player"):
            return
        # Background Music
        self.bgm_player = QMediaPlayer()
        self.bgm_audio = QAudioOutput()
        self.bgm_player.setAudioOutput(self.bgm_audio)
        bgm_path = get_resource_path(r"assets\音频\bgm(1).mp3")
        self.bgm_player.setSource(QUrl.fromLocalFile(bgm_path))
        self.bgm_audio.setVolume(0.5)
        self.bgm_player.mediaStatusChanged.connect(self.loop_bgm)
        
        # Sound Effects
        self.sfx_player = QMediaPlayer()
        self.sfx_audio = QAudioOutput()
        self.sfx_player.setAudioOutput(self.sfx_audio)
        sfx_path = get_resource_path(r"assets\音频\怪兽说话.mp3")
        self.sfx_player.setSource(QUrl.fromLocalFile(sfx_path))
        self.sfx_audio.setVolume(1.0)
        
        # Explosion Sound
        self.exp_player = QMediaPlayer()
        self.exp_audio = QAudioOutput()
        self.exp_player.setAudioOutput(self.exp_audio)
        exp_path = get_resource_path(r"assets\音频\爆炸.mp3")
        self.exp_player.setSource(QUrl.fromLocalFile(exp_path))
        self.exp_audio.setVolume(0.3)
        
        # Silently preload the BGM decoder at startup so the first play() after
        # the user clicks has no hiccup. SFX / explosion are prewarmed later in
        # prewarm_sfx() (hidden inside the click fade-out) so startup stays light.
        self.bgm_audio.setVolume(0.0)
        self.bgm_player.play()
        QTimer.singleShot(400, lambda: (self.bgm_player.pause(), self.bgm_audio.setVolume(0.5)))

    def prewarm_sfx(self):
        """Silently start the SFX / explosion decoders when the user clicks.
        They finish decoding long before phase 2/3 needs the sounds."""
        for player, audio, volume in ((self.sfx_player, self.sfx_audio, 1.0),
                                      (self.exp_player, self.exp_audio, 0.3)):
            audio.setVolume(0.0)
            player.play()
            QTimer.singleShot(400, lambda p=player, a=audio, v=volume: (p.pause(), a.setVolume(v)))

    def loop_bgm(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.bgm_player.setPosition(0)
            self.bgm_player.play()

    def init_targeting_ui(self):
        # Create a custom red sniper cursor
        cursor_size = 40
        cursor_pixmap = QPixmap(cursor_size, cursor_size)
        cursor_pixmap.fill(Qt.GlobalColor.transparent)
        
        painter = QPainter(cursor_pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        
        pen = QPen(QColor(255, 0, 0)) # Red color
        pen.setWidth(2)
        painter.setPen(pen)
        
        center = cursor_size // 2
        radius = 12
        # Draw outer circle
        painter.drawEllipse(center - radius, center - radius, radius * 2, radius * 2)
        
        # Draw crosshairs
        painter.drawLine(center, 0, center, center - 4) # Top
        painter.drawLine(center, center + 4, center, cursor_size) # Bottom
        painter.drawLine(0, center, center - 4, center) # Left
        painter.drawLine(center + 4, center, cursor_size, center) # Right
        
        painter.end()
        
        self.setCursor(QCursor(cursor_pixmap, center, center))
        
        # Start fade in
        self.fade_in_anim = QPropertyAnimation(self, b"bg_opacity")
        self.fade_in_anim.setDuration(800)
        self.fade_in_anim.setStartValue(0.0)
        self.fade_in_anim.setEndValue(0.35) # Reduced opacity
        self.fade_in_anim.start()
        
    def paintEvent(self, event):
        if self._bg_opacity > 0.01:
            painter = QPainter(self)
            
            # Draw cached semi-transparent background (decoded/scaled once)
            if self._bg_pixmap is None or self._bg_pixmap.size() != self.size():
                bg_image_path = ""
                for ext in [".png", ".jpg", ".jpeg"]:
                    test_path = get_resource_path(rf"assets\选择界面\选择界面{ext}")
                    if os.path.exists(test_path):
                        bg_image_path = test_path
                        break
                        
                bg_image = QImage(bg_image_path) if os.path.exists(bg_image_path) else QImage()
                if bg_image.isNull():
                    self._bg_pixmap = QPixmap(self.size())
                    self._bg_pixmap.fill(QColor(0, 0, 0, 160))
                    self._bg_offset = QPoint(0, 0)
                else:
                    scaled_img = bg_image.scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
                    self._bg_pixmap = QPixmap.fromImage(scaled_img)
                    self._bg_offset = QPoint((self.width() - scaled_img.width()) // 2, (self.height() - scaled_img.height()) // 2)
                    
            painter.setOpacity(self._bg_opacity) # Animated opacity
            painter.drawPixmap(self._bg_offset, self._bg_pixmap)
            
            # Scale text opacity relative to bg_opacity max (0.35)
            text_opacity = min(1.0, self._bg_opacity / 0.35)
            painter.setOpacity(text_opacity)
            painter.setPen(QColor(255, 255, 255))
            font = painter.font()
            font.setPointSize(30)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "请选择你要摧毁的文件")

    def keyPressEvent(self, event):
        # Esc works at every stage (targeting, walking, dialog, animation)
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.on_app_exit()
        else:
            super().keyPressEvent(event)

    def grab_focus(self):
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def mousePressEvent(self, event):
        if not self.monster_sequence_started and event.button() == Qt.MouseButton.LeftButton:
            self.target_pos = event.pos()
            self.monster_sequence_started = True
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self._ensure_audio()
            self.prewarm_sfx()
            
            self.fade_out_anim = QPropertyAnimation(self, b"bg_opacity")
            self.fade_out_anim.setDuration(500)
            self.fade_out_anim.setStartValue(self._bg_opacity)
            self.fade_out_anim.setEndValue(0.0)
            self.fade_out_anim.finished.connect(self.init_monster_sequence)
            self.fade_out_anim.start()

    def init_monster_sequence(self):
        self.start_phase1_walk()

    def start_phase1_walk(self):
        
        # Start playing BGM here
        self._ensure_audio()
        self.bgm_player.play()
        
        self.animator.load_spritesheet(os.path.join(SPRITE_DIR, "走路动效_spritesheet.png"))
        
        screen = self.geometry()
        start_x = -self.animator.width()
        start_y = self.target_pos.y() - self.animator.height() // 2 + 50 # Move pet down
        start_y = max(screen.top(), min(start_y, screen.bottom() - self.animator.height()))
        
        self.from_right = False
        self.animator.set_flip(False) 
            
        self.animator.move(start_x, start_y)
        self.animator.show()
        self.animator.play(fps=8, loop=True)
        
        self.move_anim = QPropertyAnimation(self.animator, b"pos")
        self.move_anim.setDuration(4500) # Slower walking speed
        
        # Move pet left so the finger hits the file exactly
        end_x = self.target_pos.x() - self.animator.width() - 30
        end_x = max(0, end_x)

        self.move_anim.setStartValue(QPoint(start_x, start_y))
        self.move_anim.setEndValue(QPoint(end_x, start_y))
        self.move_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self.move_anim.finished.connect(self.start_phase2_point)
        self.move_anim.start()

    def start_phase2_point(self):
        # Play SFX once when pointing animation starts
        self._ensure_audio()
        self.sfx_player.play()
        
        # Phase 2: Pointing (Play ONCE, frames 11-14 only)
        self.animator.load_spritesheet(os.path.join(SPRITE_DIR, "指着文件_spritesheet.png"), frame_indices=[11, 12, 13, 14])
        
        try:
            self.animator.animationFinished.disconnect()
        except TypeError:
            pass
            
        self.animator.animationFinished.connect(self.show_dialog)
        self.animator.play(fps=8, loop=False)

    def show_dialog(self):
        try:
            self.animator.animationFinished.disconnect()
        except TypeError:
            pass
            
        global_pos = self.mapToGlobal(self.animator.pos())
        
        screen = QApplication.screenAt(global_pos)
        if screen is None:
            screen = QApplication.primaryScreen()
        screen_rect = screen.availableGeometry()
        
        # The widgets' layouts are already set up, so sizeHint matches the
        # size they will take once shown; measuring before showing avoids the
        # "flashes at the wrong position first" flicker.
        bubble_w = max(self.bubble.sizeHint().width(), 1)
        bubble_h = max(self.bubble.sizeHint().height(), 1)
        choices_w = max(self.choices.sizeHint().width(), 1)
        choices_h = max(self.choices.sizeHint().height(), 1)
        
        (bubble_x, bubble_y), (choices_x, choices_y) = compute_dialog_layout(
            global_pos.x(), global_pos.y(),
            self.animator.width(), self.animator.height(),
            bubble_w, bubble_h, choices_w, choices_h, screen_rect)
        
        self.bubble.resize(bubble_w, bubble_h)
        self.bubble.move(bubble_x, bubble_y)
        self.bubble.show()

        self.choices.resize(choices_w, choices_h)
        self.choices.move(choices_x, choices_y)
        
        try:
            self.choices.choiceMade.disconnect()
        except TypeError:
            pass
            
        self.choices.choiceMade.connect(self.start_phase3_kick)
        self.choices.show()

    def start_phase3_kick(self):
        self.bubble.hide()
        
        try:
            self.animator.animationFinished.disconnect()
            self.animator.frameChanged.disconnect()
        except TypeError:
            pass
            
        self.animator.load_spritesheet(os.path.join(SPRITE_DIR, "踹文件动效_spritesheet.png"))
        self.animator.animationFinished.connect(self.on_kick_finished)
        self.animator.frameChanged.connect(self.on_kick_frame)
        self.animator.play(fps=8, loop=False)

    def on_kick_frame(self, frame_idx):
        # Trigger explosion precisely on the 6th frame (index 5)
        if frame_idx == 5:
            self.trigger_explosion()

    def trigger_explosion(self):
        # Play explosion sound
        self._ensure_audio()
        self.exp_player.play()
        
        # Slightly larger explosion (150 instead of 100)
        self.explosion_animator.load_spritesheet(os.path.join(SPRITE_DIR, "爆炸_spritesheet.png"), target_height=150)
        
        # Center explosion slightly higher to cover the file icon properly,
        # clamped so it never spills off the screen edges
        exp_x = self.target_pos.x() - self.explosion_animator.width() // 2
        exp_y = self.target_pos.y() - self.explosion_animator.height() // 2 - 40
        exp_x, exp_y = clamp_point_to_screen(
            exp_x, exp_y,
            self.explosion_animator.width(), self.explosion_animator.height(),
            self.geometry())
        self.explosion_animator.move(exp_x, exp_y)
        self.explosion_animator.show()
        
        try:
            self.explosion_animator.animationFinished.disconnect()
        except TypeError:
            pass
            
        self.explosion_animator.animationFinished.connect(self.explosion_animator.hide)
        self.explosion_animator.play(fps=8, loop=False)
        
        # Move the file to trash off the UI thread so a slow filesystem
        # (large files / network drives) never freezes the animation
        self._delete_thread = threading.Thread(target=self.delete_target_file, daemon=True)
        self._delete_thread.start()

    def delete_target_file(self):
        """Runs in a background thread. Reports the result on the UI thread."""
        target = self.target_file
        if not target:
            self.deleteFinished.emit(True, "")
            return
        try:
            from send2trash import send2trash
            if not os.path.exists(target):
                self.deleteFinished.emit(False, "目标文件不存在，可能已被移动")
                return
            send2trash(target)
            if os.path.exists(target):
                self.deleteFinished.emit(False, "文件仍在原位置（可能被占用）")
            else:
                self.deleteFinished.emit(True, "")
        except Exception as e:
            self.deleteFinished.emit(False, str(e))

    def on_delete_result(self, ok, error):
        if not ok:
            # Make silent failures visible: show the reason near the monster
            self.bubble.set_text(f"删除失败：{error}")
            screen = self.geometry()
            bx = screen.center().x() - self.bubble.sizeHint().width() // 2
            by = screen.center().y() - self.bubble.sizeHint().height() // 2
            self.bubble.resize(self.bubble.sizeHint())
            self.bubble.move(bx, by)
            self.bubble.show()
            print(f"Delete failed: {error}")

    def on_kick_finished(self):
        try:
            self.animator.animationFinished.disconnect()
            self.animator.frameChanged.disconnect()
        except TypeError:
            pass
            
        self.start_phase4_leo()

    def start_phase4_leo(self):
        self.animator.load_spritesheet(os.path.join(SPRITE_DIR, "雷欧登场_spritesheet.png"))
        self.animator.animationFinished.connect(self.start_phase5_fly)
        self.animator.play(fps=8, loop=False)

    def start_phase5_fly(self):
        try:
            self.animator.animationFinished.disconnect()
        except TypeError:
            pass
            
        self.animator.load_spritesheet(os.path.join(SPRITE_DIR, "出场飞行动效_spritesheet.png"))
        self.animator.play(fps=8, loop=True)
        
        screen = self.geometry()
        self.move_anim2 = QPropertyAnimation(self.animator, b"pos")
        self.move_anim2.setDuration(2000)
        self.move_anim2.setStartValue(self.animator.pos())
        
        end_x = screen.width() + 200
        end_y = self.animator.pos().y()
            
        self.move_anim2.setEndValue(QPoint(end_x, end_y))
        self.move_anim2.setEasingCurve(QEasingCurve.Type.InQuad)
        self.move_anim2.finished.connect(self.on_app_exit)
        self.move_anim2.start()

    def on_app_exit(self):
        if self._exiting:
            return
        self._exiting = True
        # Explicitly stop multimedia to free resources and stop background audio
        for player in (getattr(self, "bgm_player", None),
                       getattr(self, "sfx_player", None),
                       getattr(self, "exp_player", None)):
            if player is not None:
                player.stop()
        # Let a pending trash operation finish so the delete never silently drops
        if self._delete_thread is not None and self._delete_thread.is_alive():
            self._delete_thread.join(timeout=5)
        self.close()
        QApplication.quit()
        sys.exit(0)

if __name__ == '__main__':
    register_context_menu()
    
    target = None
    if len(sys.argv) >= 2:
        target = sys.argv[1]
        
    app = QApplication(sys.argv)
    threading.Thread(target=preload_spritesheets, daemon=True).start()
    ex = MonsterDeleter(target)
    ex.show()
    ex.grab_focus()
    QTimer.singleShot(200, ex.grab_focus)
    sys.exit(app.exec())
