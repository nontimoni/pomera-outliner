"""Kick the existing outbox on desktop events, even with an older recorder."""
from pathlib import Path
import sys
import time

from PyQt5.QtCore import QObject, QProcess, QTimer, pyqtSlot

from . import wake_upload as sharing


def launch(root, *, manual=False):
    """Do local preflight only. The detached worker rechecks opt-ins under the lock."""
    trigger = 'manual' if manual else 'event'
    try:
        if not sharing.upload_due(root, trigger=trigger):
            return False
        result = QProcess.startDetached(
            sys.executable, [str(Path(sharing.__file__).resolve()), '--directory', str(root),
                             '--trigger', trigger])
        return result[0] if isinstance(result, tuple) else result
    except (OSError, RuntimeError, ValueError, sharing.SharingError):
        return False


class UploadRetry(QObject):
    """No periodic timer, Wi-Fi scans, radio changes or connectivity probes."""
    SIGNAL = ('org.freedesktop.NetworkManager', '/org/freedesktop/NetworkManager',
              'org.freedesktop.NetworkManager', 'StateChanged')

    def __init__(self, parent, root, *, bus=None):
        super().__init__(parent)
        self.root = root
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.attempt)
        self.last_launch = None
        try:
            if bus is None:
                from PyQt5.QtDBus import QDBusConnection
                bus = QDBusConnection.systemBus()
            self.bus = bus
            if bus.isConnected():
                bus.connect(*self.SIGNAL, self.network_changed)
        except (ImportError, RuntimeError, TypeError):
            pass  # Startup, resume and the standard recorder remain independent.
        self.schedule()

    @pyqtSlot('uint')
    def network_changed(self, state):
        # CONNECTED_SITE or CONNECTED_GLOBAL: there is a default route.
        # Only a matching acknowledgement can confirm delivery.
        if state in (60, 70):
            self.schedule()

    def schedule(self):
        # Allow addresses and resolver state to settle. Merge bursts after resume.
        delay = 4
        if self.last_launch is not None:
            delay = max(delay, 30 - (time.monotonic() - self.last_launch))
        self.timer.start(int(delay * 1000))

    def attempt(self):
        if launch(self.root):
            self.last_launch = time.monotonic()
