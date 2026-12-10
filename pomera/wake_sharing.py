"""Browser-assisted connection and status; network work stays outside Qt's GUI."""
from datetime import datetime
from pathlib import Path
import sys
from PyQt5.QtCore import QTimer
from PyQt5.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                            QLabel, QMessageBox, QPushButton, QVBoxLayout)
from . import wake_upload as sharing
from .wake_connect import ConnectionSession
from .browser_launch import BrowserLauncher
from .wake_service import ensure_running, enabled as recording_enabled
from .suspend_trace import collection_status_text


ERRORS = {
    'http_401': '接続情報を更新してください。',
    'http_403': '受け取り先への接続が拒否されました。「接続する」から接続し直してください。',
    'http_507': '受け取り先の保存件数が上限です。送信待ちは端末に保持しています。',
    'queue_full': '送信待ちが100 MiBに達しました。未送信の元ファイルも保持しています。',
    'network_unavailable': '通信できません。接続が戻ると自動で再試行します。',
    'invalid_acknowledgement': '受信を確認できません。記録を残して再試行します。',
    'unsafe_connection_permissions': '接続ファイルを読み込み直してください。',
}


class SharingDialog(QDialog):
    def __init__(self, parent=None, root=None):
        super().__init__(parent)
        self.root = Path(root) if root is not None else sharing.directory()
        self.connection = None
        self.browser = BrowserLauncher(self)
        self.browser.failed.connect(self.browser_failed)
        self.setWindowTitle('診断ログの共有設定')
        self.resize(560, 460)
        layout = QVBoxLayout(self)
        description = QLabel('スマホでQRコードを読み、本人のアカウントでログインします。\n'
                             '同じWi-Fiに接続してください。ポメラのブラウザーは不要です。\n'
                             '原稿・入力した文字は送信しません。')
        description.setWordWrap(True)
        layout.addWidget(description)
        self.connect_button = QPushButton('スマホで接続する（QRコード）')
        self.connect_button.clicked.connect(self.connect_phone)
        layout.addWidget(self.connect_button)
        self.browser_button = QPushButton('この端末のブラウザーで接続する（従来の方法）')
        self.browser_button.clicked.connect(self.connect_browser)
        layout.addWidget(self.browser_button)
        self.connection_status = QLabel()
        self.connection_status.setWordWrap(True)
        layout.addWidget(self.connection_status)
        self.prepare_browser_button = QPushButton('ブラウザーを準備する')
        self.prepare_browser_button.clicked.connect(self.prepare_browser)
        self.prepare_browser_button.hide()
        layout.addWidget(self.prepare_browser_button)
        button = QPushButton('接続ファイルを読み込む…')
        button.clicked.connect(self.choose_file)
        layout.addWidget(button)
        self.destination = QLabel()
        self.destination.setWordWrap(True)
        self.destination.setTextFormat(0)  # PlainText, never interpret a configured URL as HTML.
        layout.addWidget(self.destination)
        self.enabled = QCheckBox('自動送信する（オフの間も送信待ちの記録は保持）')
        self.enabled.toggled.connect(self.toggle)
        layout.addWidget(self.enabled)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.open_site = QPushButton('受け取り先を開く')
        self.open_site.clicked.connect(self.open_receiver)
        layout.addWidget(self.open_site)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.connection_timer = QTimer(self)
        self.connection_timer.setInterval(200)
        self.connection_timer.timeout.connect(self.check_connection)
        self.finished.connect(self.stop_connection)
        self.refresh()

    def refresh(self):
        try:
            config = sharing.load_config(self.root)
            status = sharing.read_status(self.root)
            queue_error = status.get('error')
            try:
                queue_error = sharing.read_json(self.root / 'sharing-queue-status.json').get('error') or queue_error
            except (OSError, sharing.SharingError, AttributeError):
                pass
            self.enabled.blockSignals(True)
            self.enabled.setEnabled(config is not None)
            self.enabled.setChecked(bool(config and config['enabled']))
            self.enabled.blockSignals(False)
            self.open_site.setEnabled(config is not None)
            self.destination.setText('送信先：' + config['site_url'] if config else '未接続です。')
            if not config:
                self.status.setText('「スマホで接続する」で初回設定すると、残っている記録も自動送信します。')
                return
            last = status.get('last_success')
            try:
                last = datetime.fromisoformat(last).astimezone().strftime('%Y/%m/%d %H:%M:%S') if last else 'まだありません'
            except (TypeError, ValueError):
                last = '確認できません'
            text = '送信待ち：{}件\n最終送信：{}'.format(len(sharing.queued(self.root)), last)
            text += '\n' + collection_status_text(self.root)
            if queue_error:
                text += '\n' + ERRORS.get(queue_error, '送信できません。記録を保持して再試行します。')
            if not recording_enabled():
                text += '\nLinuxメニューの「復帰の自動記録」を有効にすると、記録・送信を再開します。'
            self.status.setText(text)
        except (OSError, sharing.SharingError):
            self.status.setText('設定を読み取れません。接続ファイルを読み込み直してください。')
            self.enabled.setEnabled(False)
            self.open_site.setEnabled(False)

    def _desktop(self):
        return getattr(self.parentWidget(), 'desktop_controller', None)

    def connect_phone(self):
        self.stop_connection()
        try:
            from .phone_ui import PhoneDialog
        except ImportError:
            # Exceptions escaping a Qt clicked slot can terminate the whole
            # editor. An incomplete install must leave manuscripts usable.
            self.connection_status.setText('スマホ接続に必要なファイルが不足しています。\n'
                '「ファイル → 更新して再起動」で更新し直してください。本文の編集は続けられます。')
            return
        dialog = PhoneDialog(self, root=self.root)
        dialog.exec_()
        if dialog.connected:
            self.connection_status.setText('接続しました。残っている記録を自動送信します。')
        self.refresh()

    def connect_browser(self):
        if self.connection is not None:
            return
        parent = self.parentWidget()
        prepare = getattr(parent, '_prepare_linux_escape', None)
        if prepare is not None and not prepare():
            return
        try:
            self.connection = ConnectionSession()
        except OSError:
            self.connection_status.setText('接続の準備ができませんでした。もう一度試してください。')
            return
        desktop = self._desktop()
        if desktop is not None:
            desktop.release()
        self.prepare_browser_button.hide()
        if not self.browser.open(self.connection.url):
            self.browser_failed(self.browser.error)
            return
        self.connect_button.setEnabled(False)
        self.browser_button.setEnabled(False)
        self.connection_status.setText('接続待ちです。開いたブラウザーでログインしてください。\nこの設定画面は開いたままにしてください。')
        self.connection_timer.start()
        self.lower()
        if parent is not None:
            parent.lower()

    def stop_connection(self, *_):
        self.browser.cancel()
        self.connection_timer.stop()
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        self.connect_button.setEnabled(True)
        self.browser_button.setEnabled(True)

    def browser_failed(self, error):
        self.stop_connection()
        if error == 'browser_missing':
            self.connection_status.setText('対応ブラウザーが見つかりません。「ブラウザーを準備する」を押してください。')
            self.prepare_browser_button.show()
        else:
            self.connection_status.setText('ブラウザーを起動できませんでした。接続を中止しました。「接続する」で再試行できます。')
        self.raise_()
        self.activateWindow()
        desktop = self._desktop()
        if desktop is not None:
            desktop.set_active(True)

    def prepare_browser(self):
        self.stop_connection()
        parent = self.parentWidget()
        launch = getattr(parent, '_launch_linux_terminal', None)
        directory = str(Path(__file__).resolve().parent.parent)
        if launch is None or not launch(
                ['--disable-server', '--hold', '--execute', sys.executable,
                 '-m', 'pomera.browser_setup'], directory):
            self.connection_status.setText('準備用の端末を開けませんでした。Linuxメニューから端末を開いてください。')
            return
        self.connection_status.setText('端末でブラウザーを準備します。完了後に「接続する」を押してください。')
        self.lower()

    def check_connection(self):
        session = self.connection
        if session is None:
            return
        config = session.take_result()
        if config is None:
            if session.expired:
                self.stop_connection()
                self.connection_status.setText('接続の待ち時間が終了しました。「接続する」から再開できます。')
            return
        self.stop_connection()
        try:
            sharing.save_connection(config, self.root)
        except (OSError, sharing.SharingError):
            self.connection_status.setText('接続情報を保存できませんでした。空き容量などを確認してやり直してください。')
        else:
            ensure_running()
            self.connection_status.setText('接続しました。残っている記録を自動送信します。')
        self.refresh()
        parent = self.parentWidget()
        if parent is not None:
            parent.raise_()
            parent.activateWindow()
        self.raise_()
        self.activateWindow()
        desktop = self._desktop()
        if desktop is not None:
            desktop.set_active(True)

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '診断ログの接続ファイル', '', '接続ファイル (*.json)')
        if not path:
            return
        self.stop_connection()
        try:
            sharing.import_connection(path, self.root)
            ensure_running()
            self.refresh()
        except (OSError, sharing.SharingError):
            QMessageBox.warning(self, '接続できません', '診断ログページでダウンロードした接続ファイルを選んでください。')

    def toggle(self, checked):
        try:
            sharing.set_enabled(checked, self.root)
            if checked:
                ensure_running()
        except (OSError, sharing.SharingError):
            QMessageBox.warning(self, '設定できません', '接続ファイルを読み込み直してください。')
        self.refresh()

    def open_receiver(self):
        try:
            config = sharing.load_config(self.root)
            if config:
                desktop = self._desktop()
                if desktop is not None:
                    desktop.release()
                if not self.browser.open(config['site_url']):
                    self.browser_failed(self.browser.error)
                    return
                self.lower()
                if self.parentWidget() is not None:
                    self.parentWidget().lower()
        except (OSError, sharing.SharingError):
            self.refresh()
