"""One-time connection import and status; network work stays outside Qt's GUI."""
from datetime import datetime
from PyQt5.QtCore import QTimer, QUrl
from PyQt5.QtGui import QDesktopServices
from PyQt5.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                            QLabel, QMessageBox, QPushButton, QVBoxLayout)
from . import wake_upload as sharing
from .wake_service import ensure_running, enabled as recording_enabled


ERRORS = {
    'http_401': '接続情報を更新してください。',
    'http_403': '受け取り先への接続が拒否されました。接続ファイルを読み込み直してください。',
    'http_507': '受け取り先の保存件数が上限です。送信待ちは端末に保持しています。',
    'queue_full': '送信待ちが100 MiBに達しました。未送信の元ファイルも保持しています。',
    'network_unavailable': '通信できません。接続が戻ると自動で再試行します。',
    'invalid_acknowledgement': '受信を確認できません。記録を残して再試行します。',
    'unsafe_connection_permissions': '接続ファイルを読み込み直してください。',
}


class SharingDialog(QDialog):
    def __init__(self, parent=None, root=None):
        super().__init__(parent)
        from pathlib import Path
        self.root = Path(root) if root is not None else sharing.directory()
        self.setWindowTitle('診断ログの共有設定')
        self.resize(560, 340)
        layout = QVBoxLayout(self)
        description = QLabel('本人限定の診断ログページで接続ファイルをダウンロードし、ここで一度読み込みます。\n'
                             '以後、Ctrl＋Alt＋Mで印を付けた前後の記録を自動送信します。\n'
                             '原稿・入力した文字は含みません。接続ファイルは本人だけで保管してください。')
        description.setWordWrap(True)
        layout.addWidget(description)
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
                self.status.setText('接続ファイルを読み込むまで外部へ送信しません。')
                return
            last = status.get('last_success')
            try:
                last = datetime.fromisoformat(last).astimezone().strftime('%Y/%m/%d %H:%M:%S') if last else 'まだありません'
            except (TypeError, ValueError):
                last = '確認できません'
            text = '送信待ち：{}件\n最終送信：{}'.format(len(sharing.queued(self.root)), last)
            if queue_error:
                text += '\n' + ERRORS.get(queue_error, '送信できません。記録を保持して再試行します。')
            if not recording_enabled():
                text += '\nLinuxメニューの「復帰の自動記録」を有効にすると、記録・送信を再開します。'
            self.status.setText(text)
        except (OSError, sharing.SharingError):
            self.status.setText('設定を読み取れません。接続ファイルを読み込み直してください。')
            self.enabled.setEnabled(False)
            self.open_site.setEnabled(False)

    def choose_file(self):
        path, _ = QFileDialog.getOpenFileName(self, '診断ログの接続ファイル', '', '接続ファイル (*.json)')
        if not path:
            return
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
                QDesktopServices.openUrl(QUrl(config['site_url']))
        except (OSError, sharing.SharingError):
            self.refresh()
