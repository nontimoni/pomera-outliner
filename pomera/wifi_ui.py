"""Small Wi-Fi menus using the editor's existing colors and menu controls."""
from PyQt5.QtCore import QObject, Qt, QTimer
from PyQt5.QtWidgets import QDialog, QDialogButtonBox, QLabel, QLineEdit, QVBoxLayout

from .wifi import WifiBackend, WifiNotifications, network_rows, wifi_status


def display_name(text):
    return ''.join(char if char.isprintable() else ' ' for char in text)


class WifiPasswordDialog(QDialog):
    def __init__(self, parent, ssid):
        super().__init__(parent)
        self.setWindowTitle('Wi-Fiに接続')
        layout = QVBoxLayout(self)
        label = QLabel(display_name(ssid) + '\nWi-Fiのパスワード', self)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        layout.addWidget(label)
        self.password = QLineEdit(self)
        self.password.setEchoMode(QLineEdit.Password)
        self.password.setAccessibleName('Wi-Fiのパスワード')
        layout.addWidget(self.password)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel, self)
        buttons.button(QDialogButtonBox.Ok).setText('接続')
        buttons.button(QDialogButtonBox.Cancel).setText('キャンセル')
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.resize(min(480, max(280, parent.width() - 40)), self.sizeHint().height())


class WifiController(QObject):
    def __init__(self, window, *, backend=None, notifications=None):
        super().__init__(window)
        self.window = window
        self.backend = backend or WifiBackend(self)
        self.notifications = notifications or WifiNotifications(self)
        self.backend.finished.connect(self.finished)
        self.backend.secretRequested.connect(self.ask_password)
        self.notifications.finished.connect(self.notification_finished)
        self.status = '接続状況を確認できます' if self.backend.supported else 'NetworkManagerを利用できません'
        self.device = None
        self.radio_enabled = None
        self.radio_pending = None
        self.networks = []
        self.scan_state = 'idle'
        self.menus = []
        self.connecting = None
        self.dialog = None
        self.last_result = ''
        self.hidden = str(window.settings.value('wifi/hide_notifications', 'true')).lower() != 'false'
        self.notification_ok = True
        self.closed = False
        QTimer.singleShot(0, self.initialize_notifications)

    def initialize_notifications(self):
        if not self.closed:
            self.notifications.set_hidden(self.hidden)

    def attach(self, menu):
        menu.setProperty('pomeraWifiMenu', True)
        status = menu.addAction(self.status)
        status.setEnabled(False)
        result = menu.addAction('')
        result.setEnabled(False)
        result.setVisible(False)
        networks = menu.addMenu('接続先を選ぶ')
        networks.setEnabled(self.backend.supported)
        networks.aboutToShow.connect(self.scan)
        disconnect = menu.addAction('切断', self.disconnect)
        on = menu.addAction('Wi-Fiをオンにする', self.enable)
        off = menu.addAction('Wi-Fiをオフにする（省電力）', self.disable)
        menu.addSeparator()
        hidden = menu.addAction('接続・切断の通知を表示しない')
        hidden.setCheckable(True)
        hidden.setChecked(self.hidden)
        hidden.toggled.connect(self.set_hidden)
        self.menus.append(dict(menu=menu, status=status, result=result, networks=networks,
                               disconnect=disconnect, on=on, off=off, hidden=hidden))
        menu.aboutToShow.connect(self.refresh)
        self.render()

    def refresh(self):
        if self.radio_pending is not None:
            return
        self.backend.submit('radio', ['--terse', 'radio', 'wifi'])
        self.backend.submit('status', ['--terse', '--escape', 'yes', '--fields',
                                      'DEVICE,TYPE,STATE,CONNECTION', 'device', 'status'])

    def scan(self):
        if self.connecting is None and self.radio_pending is None and self.radio_enabled is not False:
            if self.backend.submit('scan', ['--terse', '--escape', 'yes', '--fields',
                                           'IN-USE,SSID,BSSID,SIGNAL,SECURITY,DEVICE',
                                           'device', 'wifi', 'list', '--rescan', 'auto']):
                self.scan_state = 'scanning'
                self.render()

    def connect(self, network):
        if self.connecting is not None or self.radio_pending is not None or self.radio_enabled is False:
            return
        if not self.window._finish_input_for_file_action():
            return
        if '802.1X' in network['security'] or 'EAP' in network['security']:
            self.last_result = 'この接続先はLinux側で認証情報の設定が必要です'
            self.render()
            return
        self.connecting = network
        self.last_result = '接続中：' + display_name(network['ssid'])
        accepted = self.backend.submit('connect', ['--ask', 'device', 'wifi', 'connect',
                                                  network['bssid'], 'ifname', network['device']])
        if not accepted:
            self.connecting = None
            self.last_result = '接続処理を開始できませんでした'
        self.render()

    def ask_password(self):
        if self.connecting is None or self.dialog is not None:
            self.backend.provide_secret(None)
            return
        dialog = self.dialog = WifiPasswordDialog(self.window, self.connecting['ssid'])
        accepted = dialog.exec_() == QDialog.Accepted
        value = dialog.password.text() if accepted else None
        dialog.password.clear()
        self.dialog = None
        self.backend.provide_secret(value)
        dialog.deleteLater()

    def disconnect(self):
        if self.device is not None and self.connecting is None and self.radio_pending is None:
            self.last_result = '切断中…'
            self.backend.submit('disconnect', ['device', 'disconnect', self.device])
            self.render()

    def enable(self):
        self.set_radio(True)

    def disable(self):
        self.set_radio(False)

    def set_radio(self, enabled):
        if self.connecting is not None or self.radio_pending is not None:
            return
        self.radio_pending = enabled
        self.last_result = 'Wi-Fiを切り替えています…'
        if not self.backend.submit('enable' if enabled else 'disable',
                                   ['radio', 'wifi', 'on' if enabled else 'off']):
            self.radio_pending = None
            self.last_result = 'Wi-Fiの切り替えを開始できませんでした'
        self.render()

    def finished(self, kind, success, text):
        if self.closed:
            return
        if kind == 'radio':
            self.radio_enabled = {'enabled': True, 'disabled': False}.get(text.strip()) if success else None
            if self.radio_enabled is False:
                self.device = None
                self.networks = []
                self.scan_state = 'idle'
        elif kind in ('enable', 'disable'):
            self.radio_pending = None
            self.radio_enabled = None
            self.device = None
            self.status = '接続状況を確認中…'
            self.last_result = ('Wi-Fiを切り替えました' if success else
                                'Wi-Fiを切り替えられませんでした（権限を確認）')
            self.refresh()
        elif kind == 'status':
            self.status, self.device = wifi_status(text) if success else ('接続状況を取得できませんでした', None)
            if self.radio_enabled is False:
                self.device = None
        elif kind == 'scan':
            self.networks = network_rows(text) if success else []
            self.scan_state = 'done' if success else 'failed'
            if not success:
                self.last_result = '接続先を取得できませんでした'
        else:
            if self.dialog is not None:
                self.dialog.reject()
            self.connecting = None
            labels = {'connect': '接続しました', 'disconnect': '切断しました'}
            self.last_result = labels.get(kind, '完了しました') if success else '接続できませんでした（パスワード・権限を確認）'
            self.refresh()
        self.render()

    def set_hidden(self, hidden):
        self.hidden = hidden
        self.window.settings.setValue('wifi/hide_notifications', 'true' if hidden else 'false')
        self.notifications.set_hidden(hidden)
        self.render()

    def notification_finished(self, success):
        self.notification_ok = success
        self.render()

    def render(self):
        if self.closed:
            return
        idle = self.connecting is None and self.radio_pending is None
        ready = self.backend.supported and idle
        off = self.radio_enabled is False
        status = 'Wi-Fiはオフです（同期・送信は接続後）' if off else self.status
        for item in self.menus:
            item['status'].setText(display_name(status).replace('&', '&&'))
            item['result'].setText(display_name(self.last_result).replace('&', '&&'))
            item['result'].setVisible(bool(self.last_result))
            item['disconnect'].setEnabled(idle and not off and self.device is not None)
            item['on'].setEnabled(ready)
            item['off'].setEnabled(ready and not off)
            item['networks'].setEnabled(ready and not off)
            hidden = item['hidden']
            hidden.blockSignals(True)
            hidden.setChecked(self.hidden)
            hidden.setText('接続・切断の通知を表示しない' if self.notification_ok
                           else '接続・切断の通知を表示しない（設定を確認できません）')
            hidden.blockSignals(False)
            menu = item['networks']
            signature = (repr(self.networks), self.connecting is not None, self.scan_state)
            if item.get('network_signature') == signature:
                continue
            item['network_signature'] = signature
            menu.clear()
            if not self.networks:
                label = ('NetworkManagerを利用できません' if not self.backend.supported else
                         '接続先が見つかりません' if self.scan_state == 'done' else
                         '接続先を取得できませんでした' if self.scan_state == 'failed' else
                         '接続先を検索しています…')
                menu.addAction(label).setEnabled(False)
            for network in self.networks:
                label = display_name(network['ssid']).replace('&', '&&')
                label += '  ' + str(network['signal']) + '%'
                if network['active']:
                    label += '（接続中）'
                elif network['security'] and network['security'] != '--':
                    label += '（認証あり）'
                action = menu.addAction(label, lambda checked=False, n=network: self.connect(n))
                action.setEnabled(self.connecting is None and not network['active'])

    def close(self):
        self.closed = True
        if self.dialog is not None:
            self.dialog.reject()
        self.backend.close()
        self.notifications.close()
