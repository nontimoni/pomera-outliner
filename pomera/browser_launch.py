"""Open a real graphical browser without Xfce's possibly broken www-browser.

Only startup is watched. Closing the dialog/editor never kills the browser.
No credentials or browser output are logged; URLs are passed without a shell.
"""
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from PyQt5.QtCore import QObject, QTimer, QUrl, pyqtSignal
from PyQt5.QtGui import QDesktopServices

BROWSERS = ('firefox-esr', 'firefox', 'chromium', 'chromium-browser',
            'google-chrome-stable', 'google-chrome', 'epiphany', 'falkon')


def installed_browsers():
    result, seen = [], set()
    for name in BROWSERS:
        executable = shutil.which(name)
        if executable:
            real = str(Path(executable).resolve())
            if real not in seen:
                seen.add(real)
                result.append(executable)
    return result


def _reap(process):
    """Wait without a polling timer, even if the browser stays open for hours."""
    if process is not None:
        threading.Thread(target=process.wait, daemon=True,
                         name='pomera-browser-exit').start()


class BrowserLauncher(QObject):
    failed = pyqtSignal(str)

    def __init__(self, parent=None, *, platform=None):
        super().__init__(parent)
        self.platform = sys.platform if platform is None else platform
        self.error = None
        self.process = None
        self.remaining = []
        self.url = None
        self.started_at = 0
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.check)

    def open(self, url):
        self.cancel()
        parsed = QUrl(url)
        if (not parsed.isValid() or parsed.scheme() != 'https' or not parsed.host()
                or parsed.userInfo() or any(ord(c) < 32 for c in url)):
            self.error = 'invalid_url'
            return False
        self.error = None
        if not self.platform.startswith('linux'):
            opened = QDesktopServices.openUrl(parsed)
            if not opened:
                self.error = 'browser_failed'
            return opened
        self.remaining = installed_browsers()
        if not self.remaining:
            self.error = 'browser_missing'
            return False
        self.url = url
        return self._start_next()

    def _start_next(self):
        while self.remaining:
            executable = self.remaining.pop(0)
            try:
                self.process = subprocess.Popen(
                    [executable, self.url], stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    close_fds=True, start_new_session=True)
            except OSError:
                continue
            self.started_at = time.monotonic()
            self.timer.start()
            return True
        self.url = None
        self.error = 'browser_failed'
        return False

    def check(self):
        if self.process is None:
            return
        code = self.process.poll()
        if code is None:
            if time.monotonic() - self.started_at >= 10:
                self.cancel()  # Keep the browser open, stop startup polling.
            return
        self.process = None  # poll() has reaped this child.
        self.timer.stop()
        if code == 0:
            self.cancel()  # A running browser may have accepted the new tab.
        elif not self._start_next():
            self.failed.emit(self.error)

    def cancel(self):
        self.timer.stop()
        process, self.process = self.process, None
        self.remaining = []
        self.url = None
        _reap(process)
