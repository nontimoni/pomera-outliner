"""Coalesce palette changes off the editor's event thread."""
import sys
from pathlib import Path

from PyQt5.QtCore import QObject, QProcess, QTimer

from .ime_theme import CandidateTheme


class CandidateThemeController(QObject):
    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.pending = None
        self.last = None
        self.closed = False
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(self.failed)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.start)
        self.deadline = QTimer(self)
        self.deadline.setSingleShot(True)
        self.deadline.timeout.connect(self.timeout)

    def request(self, name):
        if self.closed or not sys.platform.startswith("linux"):
            return
        if name == self.last and self.pending is None and self.process.state() == QProcess.NotRunning:
            return
        if not CandidateTheme().state.is_file():
            return
        self.pending = name
        self.timer.start(100)

    def start(self):
        if self.closed or self.pending is None or self.process.state() != QProcess.NotRunning:
            return
        if self.window.view.composing:
            self.timer.start(100)
            return
        self.running = self.pending
        self.pending = None
        self.deadline.start(20000)
        self.process.start(sys.executable, [str(Path(__file__).with_name("ime_theme.py")),
                                           "--sync", self.running])

    def finished(self, code, status):
        self.deadline.stop()
        if self.closed:
            return
        if code == 0 and status == QProcess.NormalExit:
            self.last = self.running
            if self.pending is not None:
                self.timer.start(0)
        else:
            detail = bytes(self.process.readAllStandardOutput()).decode("utf-8", "replace").strip()
            self.pending = None
            self.window.notice = detail or "変換候補の配色を切り替えられませんでした。配色メニューから状態を確認してください。"
            self.window.update_status()

    def failed(self, error):
        if error == QProcess.FailedToStart:
            self.finished(1, QProcess.CrashExit)

    def timeout(self):
        self.process.kill()

    def close(self):
        self.closed = True
        self.timer.stop()
        self.deadline.stop()
        if self.process.state() != QProcess.NotRunning:
            if not self.process.waitForFinished(1500):
                self.process.kill()
                self.process.waitForFinished(1000)
