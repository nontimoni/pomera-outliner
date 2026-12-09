"""NetworkManager operations without a shell, notifications or secret argv."""
import re
import codecs
import shutil
import sys

from PyQt5.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, pyqtSignal
from PyQt5.QtWidgets import QApplication


def split_fields(line):
    fields, value, escaped = [], [], False
    for char in line:
        if escaped:
            value.append(char)
            escaped = False
        elif char == '\\':
            escaped = True
        elif char == ':':
            fields.append(''.join(value))
            value = []
        else:
            value.append(char)
    if escaped:
        value.append('\\')
    fields.append(''.join(value))
    return fields


def network_rows(text):
    networks = []
    for line in text.splitlines():
        fields = split_fields(line)
        if len(fields) != 6:
            continue
        active, ssid, bssid, signal, security, device = fields
        if not re.fullmatch(r'(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}', bssid) or not device:
            continue
        try:
            strength = max(0, min(100, int(signal)))
        except ValueError:
            continue
        if not ssid:
            continue
        networks.append(dict(active=active == '*', ssid=ssid, bssid=bssid,
                             signal=strength, security=security, device=device))
    return sorted(networks, key=lambda item: (not item['active'], -item['signal'], item['ssid']))


def wifi_status(text):
    devices = [split_fields(line) for line in text.splitlines()]
    devices = [row for row in devices if len(row) == 4 and row[1] in ('wifi', '802-11-wireless')]
    for device, _, state, name in devices:
        if state.startswith('connected'):
            return '接続中：' + name, device
    if any(row[2].startswith('connecting') for row in devices):
        return '接続中…', None
    if devices:
        return '未接続', None
    return 'Wi-Fi機器が見つかりません', None


class WifiBackend(QObject):
    finished = pyqtSignal(str, bool, str)
    secretRequested = pyqtSignal()

    def __init__(self, parent=None, *, executable=None, process_factory=QProcess):
        super().__init__(parent)
        self.executable = executable or shutil.which('nmcli')
        self.supported = bool(self.executable and sys.platform.startswith('linux')
                              and QApplication.platformName() in ('xcb', 'wayland'))
        self.process_factory = process_factory
        self.process = None
        self.queue = []
        self.output = ''
        self.current = None
        self.secret_pending = False
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self.cancel)
        self.closed = False

    def submit(self, kind, args):
        if self.closed or not self.supported:
            return False
        if kind in ('status', 'scan', 'radio') and any(job[0] == kind for job in self.queue):
            return True
        self.queue.append((kind, list(args)))
        self._next()
        return True

    def _next(self):
        if self.closed or self.process is not None or not self.queue:
            return
        self.current, args = self.queue.pop(0)
        self.output = ''
        self.decoder = codecs.getincrementaldecoder('utf-8')('replace')
        self.secret_pending = False
        process = self.process = self.process_factory(self)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert('LC_ALL', 'C')
        environment.insert('LANG', 'C')
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.readyReadStandardOutput.connect(self._read)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._failed)
        self.timeout.start(60000 if self.current == 'connect' else 20000)
        prefix = ['--colors', 'no', '--wait', '45' if self.current == 'connect' else '15']
        process.start(self.executable, prefix + args)

    def _read(self):
        if self.process is None:
            return
        chunk = self.decoder.decode(bytes(self.process.readAllStandardOutput()))
        self.output = (self.output + chunk)[-65536:]
        # --ask uses stdin for secrets. Only Wi-Fi PSK/WEP prompts are handled
        # here, never root/polkit/enterprise credentials. Do not expose nmcli's
        # connection transcript: readline versions may echo input on pipes.
        if self.current == 'connect' and not self.secret_pending and re.search(
                r'(?:Password|WEP key) \((?:802-11-wireless-security|wifi-sec)\.(?:psk|wep-key[0-3])\):\s*$',
                self.output):
            self.secret_pending = True
            self.output = ''
            self.timeout.stop()
            self.secretRequested.emit()

    def provide_secret(self, secret):
        if self.process is None or not self.secret_pending:
            return
        self.secret_pending = False
        self.output = ''
        if secret is None or '\n' in secret or '\r' in secret or '\x00' in secret:
            self.process.closeWriteChannel()
            self.timeout.start(2000)
            return
        self.process.write((secret + '\n').encode('utf-8'))
        self.timeout.start(60000)

    def _finished(self, code, status):
        if self.process is None:
            return
        # Read remaining query output; never open another prompt after exit.
        self.output += self.decoder.decode(bytes(self.process.readAllStandardOutput()), final=True)
        kind = self.current
        ok = code == 0 and status == QProcess.NormalExit
        text = self.output if ok and kind in ('status', 'scan', 'radio') else ''
        self._release()
        if not self.closed:
            self.finished.emit(kind, ok, text)
            self._next()

    def _failed(self, error):
        if error == QProcess.FailedToStart:
            self._finished(1, QProcess.CrashExit)

    def _release(self):
        self.timeout.stop()
        process, self.process = self.process, None
        self.output = ''
        self.secret_pending = False
        if process is not None:
            process.deleteLater()

    def cancel(self):
        if self.process is not None:
            self.process.kill()

    def close(self):
        self.closed = True
        self.queue.clear()
        self.timeout.stop()
        if self.process is not None:
            process = self.process
            process.kill()
            process.waitForFinished(1000)
            if self.process is not None:
                self._release()


class WifiNotifications(QObject):
    finished = pyqtSignal(bool)
    KEYS = ('disable-connected-notifications', 'disable-disconnected-notifications')

    def __init__(self, parent=None):
        super().__init__(parent)
        self.process = QProcess(self)
        self.process.finished.connect(self._done)
        self.process.errorOccurred.connect(self._error)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.process.kill)
        self.queue = []
        self.desired = None
        self.ok = True

    def set_hidden(self, hidden):
        if not sys.platform.startswith('linux') or QApplication.platformName() not in ('xcb', 'wayland'):
            return
        self.desired = hidden
        if self.process.state() == QProcess.NotRunning:
            self._start()

    def _start(self):
        hidden, self.desired = self.desired, None
        self.ok = True
        self.queue = [('set', key, 'true' if hidden else 'false') for key in self.KEYS]
        self._next()

    def _next(self):
        if self.queue:
            action, key, value = self.queue.pop(0)
            self.timer.start(5000)
            self.process.start('gsettings', [action, 'org.gnome.nm-applet', key, value])
        elif self.desired is not None:
            self._start()
        else:
            self.finished.emit(self.ok)

    def _done(self, code, status):
        self.timer.stop()
        self.ok = self.ok and code == 0 and status == QProcess.NormalExit
        self._next()

    def _error(self, error):
        if error == QProcess.FailedToStart:
            self._done(1, QProcess.CrashExit)

    def close(self):
        self.queue.clear()
        self.desired = None
        self.timer.stop()
        self.process.kill()
        self.process.waitForFinished(1000)
