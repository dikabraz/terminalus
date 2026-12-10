import errno
import os
import sys

from PySide6.QtCore import Qt, QSocketNotifier, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPalette, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

import pyte
from pyte.screens import Screen

from .config import Connection
from .sshutil import ssh_argv, ssh_env

_IS_WINDOWS = sys.platform == "win32"
if _IS_WINDOWS:
    from winpty import PtyProcess
else:
    import fcntl
    import pty
    import signal
    import struct
    import termios

_BASIC_COLORS = [
    "#000000", "#cd0000", "#00cd00", "#cdcd00",
    "#0000ee", "#cd00cd", "#00cdcd", "#e5e5e5",
    "#555555", "#ff0000", "#00ff00", "#ffff00",
    "#5c5cff", "#ff00ff", "#00ffff", "#ffffff",
]

_RAMP = (0, 95, 135, 175, 215, 255)


def _color256(n: int) -> str:
    if n < 16:
        return _BASIC_COLORS[n]
    if n < 232:
        n -= 16
        r, g, b = n // 36, (n // 6) % 6, n % 6
        return "#%02x%02x%02x" % (_RAMP[r], _RAMP[g], _RAMP[b])
    v = 8 + (n - 232) * 10
    return "#%02x%02x%02x" % (v, v, v)


def _resolve(color):
    if color is None or color == "default":
        return None
    if isinstance(color, int):
        return _color256(color)
    return None


_CONTROL_KEYS = {
    Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Tab, Qt.Key.Key_Backspace,
    Qt.Key.Key_Escape, Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left,
    Qt.Key.Key_Right, Qt.Key.Key_Insert, Qt.Key.Key_Delete, Qt.Key.Key_Home,
    Qt.Key.Key_End, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown,
}

_SHIFT_ARROWS = {
    Qt.Key.Key_Up: b"\x1b[1;2A", Qt.Key.Key_Down: b"\x1b[1;2B",
    Qt.Key.Key_Right: b"\x1b[1;2C", Qt.Key.Key_Left: b"\x1b[1;2D",
}

_SPECIAL_KEYS = {
    Qt.Key.Key_Up: b"\x1b[A", Qt.Key.Key_Down: b"\x1b[B",
    Qt.Key.Key_Right: b"\x1b[C", Qt.Key.Key_Left: b"\x1b[D",
    Qt.Key.Key_Home: b"\x1b[H", Qt.Key.Key_End: b"\x1b[F",
    Qt.Key.Key_Insert: b"\x1b[2~", Qt.Key.Key_Delete: b"\x1b[3~",
    Qt.Key.Key_PageUp: b"\x1b[5~", Qt.Key.Key_PageDown: b"\x1b[6~",
    Qt.Key.Key_F1: b"\x1bOP", Qt.Key.Key_F2: b"\x1bOQ", Qt.Key.Key_F3: b"\x1bOR",
    Qt.Key.Key_F4: b"\x1bOS", Qt.Key.Key_F5: b"\x1b[15~", Qt.Key.Key_F6: b"\x1b[17~",
    Qt.Key.Key_F7: b"\x1b[18~", Qt.Key.Key_F8: b"\x1b[19~", Qt.Key.Key_F9: b"\x1b[20~",
    Qt.Key.Key_F10: b"\x1b[21~", Qt.Key.Key_F11: b"\x1b[23~", Qt.Key.Key_F12: b"\x1b[24~",
}

_HISTORY_CAP = 2000


class _ScrollbackScreen(Screen):
    """Screen that keeps lines scrolled off the top for scrollback."""

    def __init__(self, cols: int, rows: int, history=None):
        super().__init__(cols, rows)
        self.history = history if history is not None else []

    def index(self):
        top, bottom = self.margins or (0, self.lines - 1)
        if self.cursor.y == bottom and top == 0 and bottom == self.lines - 1:
            self.history.append(self.buffer[top])
        super().index()


class _TerminalView(QPlainTextEdit):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.term = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.term is not None:
            self.term._update_grid()

    def paintEvent(self, event):
        super().paintEvent(event)
        term = self.term
        if term is None or not term.caret_visible():
            return
        block = self.document().findBlockByNumber(term._hist_rendered + term._caret_y)
        if not block.isValid():
            return
        cw = self.fontMetrics().horizontalAdvance("0")
        tc = self.textCursor()
        tc.setPosition(block.position() + min(term._caret_x, block.length()))
        rect = self.cursorRect(tc)
        color = QColor(self.palette().color(QPalette.ColorRole.WindowText))
        painter = QPainter(self.viewport())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRect(rect.x(), rect.y(), max(2, cw // 5), rect.height())
        painter.end()


class TerminalWidget(QWidget):
    disconnected = Signal(str)

    def __init__(self, conn: Connection, font_size: int = 10, parent=None):
        super().__init__(parent)
        self._conn = conn
        self._font = QFont("Monospace", font_size)
        self._font.setStyleHint(QFont.StyleHint.Monospace)

        self._edit = _TerminalView(self)
        self._edit.term = self
        self._edit.setReadOnly(True)
        self._edit.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._edit.setUndoRedoEnabled(False)
        self._edit.setFont(self._font)
        self._edit.setFrameShape(QFrame.Shape.NoFrame)
        self._edit.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._edit.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        self._edit.document().setDocumentMargin(6)
        self._edit.setViewportMargins(0, 0, 0, 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._edit)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._screen = None
        self._hist_rendered = 0
        self._needs_rebuild = True
        self._stream = None
        self._fd = None
        self._proc = None
        self._pid = None
        self._notifier = None
        self._cols = 80
        self._rows = 24
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(30)
        self._render_timer.timeout.connect(self._render)
        self._formats = {}
        self._caret_on = True
        self._caret_x = 0
        self._caret_y = 0
        self._screen_is_full = False
        self._caret_timer = QTimer(self)
        self._caret_timer.setInterval(530)
        self._caret_timer.timeout.connect(self._blink)
        self._caret_timer.start()

        self.start()

    @property
    def alive(self) -> bool:
        return self._fd is not None

    def start(self):
        if self._fd is not None:
            return
        env = ssh_env(self._conn)
        env["TERM"] = "xterm-256color"
        argv = ssh_argv(self._conn, tty=True)
        if _IS_WINDOWS:
            try:
                proc = PtyProcess.spawn(
                    argv, env=env, dimensions=(self._rows, self._cols)
                )
            except Exception as exc:  # noqa: BLE001
                self.disconnected.emit(f"не удалось запустить ssh: {exc}")
                return
            self._proc = proc
            self._fd = proc.fileno()
            self._pid = proc.pid
            self._make_screen(self._cols, self._rows)
            self._notifier = QSocketNotifier(
                self._fd, QSocketNotifier.Type.Read, self
            )
            self._notifier.activated.connect(self._on_readable)
            self._schedule_render()
            return
        try:
            pid, fd = pty.fork()
        except OSError as exc:
            self.disconnected.emit(f"не удалось запустить ssh: {exc}")
            return
        if pid == 0:
            try:
                os.execvpe(argv[0], argv, env)
            except OSError:
                os._exit(127)
        self._pid = pid
        self._fd = fd
        self._make_screen(self._cols, self._rows)
        self._notifier = QSocketNotifier(fd, QSocketNotifier.Type.Read, self)
        self._notifier.activated.connect(self._on_readable)
        self._apply_winsize()
        self._schedule_render()

    def close_session(self):
        self._teardown()

    def set_font_size(self, size: int):
        self._font.setPointSize(size)
        self._edit.setFont(self._font)
        self._formats.clear()
        self._cols = self._rows = -1
        self._update_grid()

    def mousePressEvent(self, event):
        self.setFocus()
        super().mousePressEvent(event)

    def _on_readable(self, _fd):
        if self._fd is None:
            return
        if _IS_WINDOWS:
            try:
                text = self._proc.read(65536)
            except EOFError:
                self._teardown("сервер закрыл соединение")
                return
            except Exception:  # noqa: BLE001
                self._teardown("соединение закрыто")
                return
            if not text:
                return
            data = text.encode("utf-8")
        else:
            try:
                data = os.read(self._fd, 65536)
            except OSError as exc:
                if exc.errno == errno.EAGAIN:
                    return
                self._teardown("соединение закрыто")
                return
            if not data:
                self._teardown("сервер закрыл соединение")
                return
        self._stream.feed(data)
        self._reset_caret()
        self._schedule_render()

    def _schedule_render(self):
        if not self._render_timer.isActive():
            self._render_timer.start()

    def _blink(self):
        self._caret_on = not self._caret_on
        self._edit.update()

    def _reset_caret(self):
        if not self._caret_on:
            self._caret_on = True
            self._edit.update()

    def caret_visible(self) -> bool:
        if self._fd is None or self._screen is None or not self._caret_on:
            return False
        cur = self._screen.cursor
        if cur.hidden:
            return False
        self._caret_x = min(cur.x, self._cols - 1)
        self._caret_y = cur.y
        return True

    def _make_screen(self, cols: int, rows: int):
        old = self._screen
        old_lines = list(old.display) if old is not None else []
        old_history = old.history if old is not None else []
        self._screen = _ScrollbackScreen(cols, rows, old_history)
        self._stream = pyte.ByteStream(self._screen)
        if old_lines:
            keep = old_lines[-rows:]
            base = rows - len(keep)
            for i, line in enumerate(keep):
                self._screen.cursor.x = 0
                self._screen.cursor.y = base + i
                self._screen.draw(line[:cols])
        self._screen.cursor.x = 0
        self._screen.cursor.y = rows - 1
        self._needs_rebuild = True

    def _apply_winsize(self):
        if _IS_WINDOWS:
            if self._proc is not None:
                try:
                    self._proc.setwinsize(self._rows, self._cols)
                except Exception:  # noqa: BLE001
                    pass
            return
        if self._fd is None:
            return
        packed = struct.pack("HHHH", self._rows, self._cols, 0, 0)
        try:
            fcntl.ioctl(self._fd, termios.TIOCSWINSZ, packed)
        except OSError:
            pass

    def focusNextPrevChild(self, next: bool) -> bool:
        # Tab/Backtab must go to the remote app, not move focus away
        return False

    def _update_grid(self):
        if self._screen is None:
            return
        fm = self._edit.fontMetrics()
        margin = int(self._edit.document().documentMargin())
        width = max(20, (self._edit.viewport().width() - 2 * margin)
                    // fm.horizontalAdvance("0"))
        height = max(4, (self._edit.viewport().height() - 2 * margin)
                       // fm.height())
        if width == self._cols and height == self._rows:
            return
        self._cols, self._rows = width, height
        self._make_screen(self._cols, self._rows)
        self._apply_winsize()
        self._render()

    def _format_for(self, key) -> QTextCharFormat:
        fmt = self._formats.get(key)
        if fmt is not None:
            return fmt
        fg, bg, bold, italics, underscore, reverse = key
        fmt = QTextCharFormat()
        fmt.setFont(self._font)
        fg_hex = _resolve(fg)
        bg_hex = _resolve(bg)
        if reverse:
            fg_hex, bg_hex = bg_hex, fg_hex
        if fg_hex:
            fmt.setForeground(QColor(fg_hex))
        if bg_hex:
            fmt.setBackground(QColor(bg_hex))
        if bold:
            fmt.setFontWeight(QFont.Weight.Bold)
        if italics:
            fmt.setFontItalic(True)
        if underscore:
            fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SingleUnderline)
        self._formats[key] = fmt
        return fmt

    def _insert_line(self, cursor: QTextCursor, line):
        x = 0
        prev_key = None
        seg = []
        while x < self._cols:
            ch = line.get(x)
            if ch is None:
                x += 1
                continue
            key = (ch.fg, ch.bg, ch.bold, ch.italics, ch.underscore, ch.reverse)
            if prev_key is not None and key != prev_key:
                cursor.insertText("".join(seg), self._format_for(prev_key))
                seg = []
            prev_key = key
            seg.append(ch.data)
            x += 1
        if seg:
            cursor.insertText("".join(seg), self._format_for(prev_key))

    def _delete_top_lines(self, count: int):
        if count <= 0:
            return
        block = self._edit.document().findBlockByNumber(count)
        if not block.isValid():
            return
        cursor = self._edit.textCursor()
        cursor.setPosition(block.position())
        cursor.movePosition(QTextCursor.MoveOperation.Start,
                            QTextCursor.MoveMode.KeepAnchor)
        cursor.removeSelectedText()

    def _render(self):
        screen = self._screen
        if screen is None:
            return
        vbar = self._edit.verticalScrollBar()
        at_bottom = vbar.value() >= vbar.maximum() - 2
        hist = screen.history
        doc = self._edit.document()

        if self._needs_rebuild:
            self._edit.clear()
            self._hist_rendered = 0
            self._needs_rebuild = False

        if len(hist) > _HISTORY_CAP:
            removed = len(hist) - _HISTORY_CAP
            del hist[:removed]
            drop = min(removed, self._hist_rendered)
            self._delete_top_lines(drop)
            self._hist_rendered -= drop

        cursor = self._edit.textCursor()
        while self._hist_rendered < len(hist):
            block = doc.findBlockByNumber(self._hist_rendered)
            if block.isValid():
                cursor.setPosition(block.position())
            else:
                cursor.movePosition(QTextCursor.MoveOperation.End)
            self._insert_line(cursor, hist[self._hist_rendered])
            cursor.insertText("\n")
            self._hist_rendered += 1

        block = doc.findBlockByNumber(self._hist_rendered)
        if block.isValid():
            cursor.setPosition(block.position())
            cursor.movePosition(QTextCursor.MoveOperation.End,
                                QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()

        lines = screen.display
        for y in range(len(lines)):
            if y:
                cursor.insertText("\n")
            self._insert_line(cursor, screen.buffer[y])

        # A full-screen TUI (nano, htop, ...) owns the view: pin it to the
        # bottom so scrollback can't be dragged away while it runs.
        self._screen_is_full = self._screen_is_tui(screen)

        if at_bottom or self._screen_is_full:
            vbar.setValue(vbar.maximum())

    def _screen_is_tui(self, screen) -> bool:
        # TUIs (nano, htop, ...) draw highlighted/status rows (reverse video)
        # and keep the cursor off the last row; a bare shell has no reverse
        # video and its cursor sits on the prompt row. Only judge the current
        # screen — scrollback may predate the TUI.
        reverse = 0
        for y in range(screen.lines):
            line = screen.buffer.get(y)
            if not line:
                continue
            for ch in line.values():
                if ch.reverse:
                    reverse += 1
        return reverse > 0 and screen.cursor.y < screen.lines - 1

    def _send(self, data: bytes):
        if self._fd is None:
            return
        if _IS_WINDOWS:
            try:
                self._proc.write(data.decode("utf-8"))
            except (EOFError, OSError):
                self._teardown("соединение потеряно")
            return
        try:
            os.write(self._fd, data)
        except OSError:
            self._teardown("соединение потеряно")

    def keyPressEvent(self, event):
        if self._fd is None:
            super().keyPressEvent(event)
            return
        self._reset_caret()
        key = event.key()
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

        if key == Qt.Key.Key_Insert and shift and not ctrl and not alt:
            text = QApplication.clipboard().text()
            if text:
                self._send(text.encode("utf-8"))
            return
        if (ctrl and shift and key == Qt.Key.Key_C
                and self._edit.textCursor().hasSelection()):
            self._edit.copy()
            return
        if ctrl and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
            self._send(bytes([key & 0x1F]))
            return

        data = None
        text = event.text()
        if text and len(text) == 1 and text >= " " and not ctrl and not alt and key not in _CONTROL_KEYS:
            data = text.encode("utf-8")
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            data = b"\r"
        elif key == Qt.Key.Key_Backspace:
            data = b"\x08" if ctrl else b"\x7f"
        elif key in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            data = b"\x1b[Z" if shift or key == Qt.Key.Key_Backtab else b"\t"
        elif key == Qt.Key.Key_Escape:
            data = b"\x1b"
        elif alt and text:
            data = b"\x1b" + text.encode("utf-8")
        else:
            if shift and not ctrl and not alt and key in _SHIFT_ARROWS:
                data = _SHIFT_ARROWS[key]
            else:
                data = _SPECIAL_KEYS.get(key)
                if data is None and ctrl and key == Qt.Key.Key_Space:
                    data = b"\x00"
        if data is not None:
            self._send(data)
        else:
            super().keyPressEvent(event)

    def _teardown(self, reason: str | None = None):
        self._caret_timer.stop()
        if self._fd is None and self._pid is None:
            return
        fd, self._fd = self._fd, None
        pid, self._pid = self._pid, None
        if self._notifier is not None:
            self._notifier.activated.disconnect()
            self._notifier.deleteLater()
            self._notifier = None
        if _IS_WINDOWS:
            proc, self._proc = self._proc, None
            if proc is not None:
                try:
                    proc.close()
                except Exception:  # noqa: BLE001
                    pass
        else:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if pid is not None:
                self._reap(pid, 0)
        if reason:
            self.disconnected.emit(reason)

    def _reap(self, pid: int, attempt: int):
        try:
            wpid, _status = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            return
        if wpid == 0:
            if attempt < 5:
                QTimer.singleShot(500, lambda: self._reap(pid, attempt + 1))
            else:
                try:
                    os.killpg(pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass