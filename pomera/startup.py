"""Black transition screens, including a short-lived cover across exec().

The cover is a standalone process: replacing the editor or updater cannot
destroy its window. Its pipe closes on a crash, so it never traps the desktop.
"""
import argparse
import json
import os
from pathlib import Path
import select
import stat
import subprocess
import sys
import tempfile
import time

from PyQt5.QtCore import QEvent, QEventLoop, QSocketNotifier, QTimer, Qt
from PyQt5.QtGui import QColor, QPalette
from PyQt5.QtWidgets import QApplication, QLabel, QMessageBox, QVBoxLayout, QWidget


COVER_FD = "POMERA_TRANSITION_FD"
COVER_PID = "POMERA_TRANSITION_PID"
BOOT_FIFO = "POMERA_BOOT_COVER"
RECOVERY_TIMEOUT_MS = 30000
_children = []


def phase_message(request):
    return ("日本語入力を反映中…" if request.get("refresh_ime") else
            "更新中…" if request.get("update") else "再起動中…")


def cover_fd():
    try:
        fd = int(os.environ.get(COVER_FD, "-1"))
        if fd > 2 and stat.S_ISFIFO(os.fstat(fd).st_mode):
            # Adopt the handoff without passing it to unrelated subprocesses.
            os.set_inheritable(fd, False)
            return fd
        return None
    except (OSError, ValueError):
        return None


def set_cover_message(message):
    fd = cover_fd()
    if fd is None:
        return False
    try:
        os.write(fd, (json.dumps({"message": message}) + "\n").encode())
        return True
    except OSError:
        return False


def exec_with_cover(command):
    """Pass the cover only to the replacement editor/helper process."""
    fd = cover_fd()
    if fd is not None:
        os.set_inheritable(fd, True)
    try:
        os.execv(command[0], command)
    finally:
        if fd is not None:
            os.set_inheritable(fd, False)


def _reap(pid, attempts=100):
    for child in list(_children):
        if child.pid == pid:
            if child.poll() is not None:
                _children.remove(child)
                return
            if attempts:
                QTimer.singleShot(50, lambda: _reap(pid, attempts - 1))
            return
    try:
        done, _ = os.waitpid(pid, os.WNOHANG)
    except (ChildProcessError, OSError):
        return
    if not done and attempts and QApplication.instance() is not None:
        QTimer.singleShot(50, lambda: _reap(pid, attempts - 1))


def finish_cover():
    fd = cover_fd()
    os.environ.pop(COVER_FD, None)
    pid = os.environ.pop(COVER_PID, "")
    if fd is not None:
        os.close(fd)
    if pid.isdecimal() and int(pid) > 0:
        _reap(int(pid))
    fifo = os.environ.pop(BOOT_FIFO, "")
    if fifo:
        try:
            info = os.lstat(fifo)
            if stat.S_ISFIFO(info.st_mode) and info.st_uid == os.getuid():
                pipe = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
                try:
                    os.write(pipe, b"READY\n")
                finally:
                    os.close(pipe)
        except OSError:
            pass  # A previous boot cover may already have finished.


def start_cover(fullscreen, message):
    """Wait for the cover's first painted frame before closing the editor."""
    if set_cover_message(message):
        return
    finish_cover()
    read_fd, write_fd = os.pipe()
    ready_read, ready_write = os.pipe()
    child = None
    try:
        command = [sys.executable, str(Path(__file__).resolve()), "--cover-fd", str(read_fd),
                   "--ready-fd", str(ready_write), "--message", message]
        if fullscreen:
            command.append("--fullscreen")
        child = subprocess.Popen(command, pass_fds=(read_fd, ready_write),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        os.close(read_fd)
        read_fd = -1
        os.close(ready_write)
        ready_write = -1
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            readable, _, _ = select.select([ready_read], [], [], .02)
            if readable:
                if os.read(ready_read, 32) != b"READY\n":
                    raise OSError("起動画面を表示できませんでした。")
                os.environ[COVER_FD] = str(write_fd)
                os.environ[COVER_PID] = str(child.pid)
                _children.append(child)
                write_fd = -1
                return
            QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
        raise OSError("起動画面の準備が時間内に完了しませんでした。")
    finally:
        for fd in (read_fd, write_fd, ready_read, ready_write):
            if fd >= 0:
                os.close(fd)
        if child is not None and write_fd >= 0:
            # Closing the pipe normally exits the cover; terminate only this
            # child if it never reached its event loop.
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                child.terminate()
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


class StartupScreen(QWidget):
    def __init__(self, fullscreen=False, message="起動中…"):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.fullscreen = fullscreen
        self.allow_close = False
        self.target = None
        self.finishing = False
        self.recovery_timer = QTimer(self)
        self.recovery_timer.setSingleShot(True)
        self.recovery_timer.timeout.connect(self.release_cover)
        self.setWindowTitle("Pomera Outliner")
        self.setCursor(Qt.BlankCursor)
        palette = self.palette()
        palette.setColor(QPalette.Window, QColor("#000000"))
        palette.setColor(QPalette.WindowText, QColor("#ffffff"))
        self.setPalette(palette)
        self.setAutoFillBackground(True)
        self.setStyleSheet("QWidget { background: #000000; color: #ffffff; } "
                           "QLabel { font-size: 22px; }")
        layout = QVBoxLayout(self)
        self.heading = QLabel(message)
        self.heading.setAlignment(Qt.AlignCenter)
        self.heading.setTextFormat(Qt.PlainText)
        self.heading.setWordWrap(True)
        layout.addWidget(self.heading)
        self.resize(1000, 640)

    def present(self):
        self.recovery_timer.start(RECOVERY_TIMEOUT_MS)
        self.showFullScreen() if self.fullscreen else self.show()
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
        QApplication.sync()

    def finish_when_ready(self, window):
        self.target = window
        window.installEventFilter(self)
        if window.isVisible():
            self.queue_ready()

    def queue_ready(self):
        if not self.finishing:
            self.finishing = True
            QTimer.singleShot(0, self.editor_ready)

    def eventFilter(self, watched, event):
        # X11 may defer Paint while our opaque cover obscures the editor.
        # Show is delivered even then; render explicitly on the next turn.
        if watched is self.target and event.type() in (QEvent.Show, QEvent.Paint):
            self.queue_ready()
        return False

    def editor_ready(self):
        if self.target is None:
            return
        if not self.target.isVisible():
            self.finishing = False
            return
        # QWidget.grab renders the complete widget tree without depending on
        # a native expose event. The image is temporary and is never saved.
        self.target.grab()
        self.release_cover()

    def release_cover(self):
        target = self.target
        finish_cover()
        self.dismiss()
        if target is not None and target.isVisible():
            target.raise_()
            target.activateWindow()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.release_cover()
            event.accept()
            return
        super().keyPressEvent(event)

    def fail(self, title, detail):
        if self.target is not None:
            self.target.removeEventFilter(self)
            self.target = None
        self.heading.setText(title)
        self.present()
        self.recovery_timer.stop()
        finish_cover()
        message = QMessageBox(QMessageBox.Critical, title,
                              "起動を続けられません。Enterで閉じます。", QMessageBox.Ok, self)
        message.setDetailedText(detail)
        message.button(QMessageBox.Ok).setText("閉じる [Enter]")
        message.exec_()

    def dismiss(self):
        self.recovery_timer.stop()
        if self.target is not None:
            self.target.removeEventFilter(self)
            self.target = None
        self.allow_close = True
        self.close()

    def closeEvent(self, event):
        event.accept() if self.allow_close else event.ignore()


class PipeCover(StartupScreen):
    def __init__(self, fd, ready_fd, fullscreen, message):
        super().__init__(fullscreen, message)
        self.fd = fd
        self.ready_fd = ready_fd
        self.buffer = b""
        os.set_blocking(fd, False)
        self.notifier = QSocketNotifier(fd, QSocketNotifier.Read, self)
        self.notifier.activated.connect(self.read_commands)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.ready_fd is not None:
            fd, self.ready_fd = self.ready_fd, None
            QTimer.singleShot(0, lambda: self.acknowledge(fd))

    def acknowledge(self, fd):
        try:
            QApplication.sync()
            os.write(fd, b"READY\n")
        except OSError:
            self.stop()
        finally:
            os.close(fd)

    def read_commands(self):
        try:
            data = os.read(self.fd, 4096)
        except BlockingIOError:
            return
        if not data:
            self.stop()
            return
        self.buffer = (self.buffer + data)[-8192:]
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                message = json.loads(line).get("message")
                if isinstance(message, str):
                    self.heading.setText(message[:200])
            except (ValueError, AttributeError):
                continue

    def stop(self):
        self.notifier.setEnabled(False)
        self.dismiss()
        QApplication.quit()

    def release_cover(self):
        # The updater/editor is a different process and keeps running.
        self.stop()


class BootCover(StartupScreen):
    """Cover Xfce startup, then shed Qt while waiting for the X session."""
    def __init__(self, original, state_dir):
        super().__init__(True)
        self.original = Path(original)
        self.state_dir = Path(state_dir)
        self.desktop = None
        self.finished = False
        self.runtime = tempfile.TemporaryDirectory(prefix="pomera-boot-")
        self.fifo = Path(self.runtime.name) / "ready"
        os.mkfifo(self.fifo, 0o600)
        self.fd = os.open(self.fifo, os.O_RDWR | os.O_NONBLOCK)
        self.notifier = QSocketNotifier(self.fd, QSocketNotifier.Read, self)
        self.notifier.activated.connect(self.read_ready)
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.check_desktop)
        self.buffer = b""

    def launch_desktop(self):
        logs = self.state_dir / "logs"
        environment = dict(os.environ, **{BOOT_FIFO: str(self.fifo)})
        try:
            logs.mkdir(parents=True, exist_ok=True)
            with (logs / "desktop-start.log").open("w") as log:
                self.desktop = subprocess.Popen(["/bin/sh", str(self.original)], env=environment,
                                                stdout=log, stderr=subprocess.STDOUT)
        except OSError:
            self.heading.setText("デスクトップを起動できません。\nEnterで通常の起動を試します。")
            self.allow_close = True
            return
        self.poll.start(250)
        QTimer.singleShot(5000, self.slow_start)

    def read_ready(self):
        self.buffer = (self.buffer + os.read(self.fd, 4096))[-4096:]
        if b"READY\n" in self.buffer:
            self.release_desktop()

    def check_desktop(self):
        if self.desktop is not None and self.desktop.poll() is not None:
            self.poll.stop()
            if self.finished:
                QApplication.exit(self.desktop.returncode)
                return
            self.heading.setText("デスクトップの起動が終了しました。\nEnterで通常の起動を試します。")
            self.allow_close = True

    def slow_start(self):
        if not self.finished:
            self.heading.setText("エディタの起動を待っています…\nEsc: デスクトップを表示")

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape or (self.allow_close and event.key() in (Qt.Key_Return, Qt.Key_Enter)):
            self.release_desktop()
            return
        super().keyPressEvent(event)

    def release_desktop(self):
        if self.finished:
            return
        self.finished = True
        self.poll.stop()
        self.notifier.setEnabled(False)
        os.close(self.fd)
        self.runtime.cleanup()
        self.dismiss()
        if self.desktop is None or self.desktop.poll() is not None:
            QApplication.exit(70)
            return
        # The shell from .xinitrc must live until Xfce exits. Replace this Qt
        # process with a small waitpid process instead of retaining a GUI.
        wait_code = "import os,sys; _,s=os.waitpid(int(sys.argv[1]),0); sys.exit(os.waitstatus_to_exitcode(s))"
        try:
            os.execv(sys.executable, [sys.executable, "-c", wait_code, str(self.desktop.pid)])
        except OSError:
            # Keep the live desktop session alive even if exec is unavailable.
            self.poll.start(250)

    def release_cover(self):
        self.release_desktop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cover-fd", type=int)
    parser.add_argument("--ready-fd", type=int)
    parser.add_argument("--boot-session", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--message", default="起動中…")
    args = parser.parse_args()
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    if args.boot_session:
        if args.state_dir is None:
            parser.error("--boot-session needs --state-dir")
        screen = BootCover(args.boot_session, args.state_dir)
        QTimer.singleShot(0, screen.launch_desktop)
    else:
        if args.cover_fd is None or args.ready_fd is None:
            parser.error("--cover-fd and --ready-fd are required")
        screen = PipeCover(args.cover_fd, args.ready_fd, args.fullscreen, args.message)
    screen.present()
    return app.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
