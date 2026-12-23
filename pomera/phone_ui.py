"""Keyboard-accessible QR pairing; no browser and no network work on the GUI."""
from pathlib import Path
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout,
                            QLabel, QPushButton, QVBoxLayout)
from .phone_connect import PhoneSession
from .qr_widget import QrWidget
from . import wake_upload as sharing
from .wake_service import ensure_running


class PhoneDialog(QDialog):
    def __init__(self, parent=None, root=None):
        super().__init__(parent)
        self.root = Path(root) if root is not None else sharing.directory()
        self.session = None
        self.shown_url = None
        self.connected = False
        self.setWindowTitle('スマホで診断ログを接続')
        self.resize(740, 440)
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        self.qr = QrWidget(self)
        self.qr.setFixedSize(330, 330)
        body.addWidget(self.qr)
        side = QVBoxLayout()
        instructions = QLabel('1. スマホとポメラを同じWi-Fiにつなぐ\n'
            '2. スマホのカメラでQRを読む\n'
            '3. スマホで本人のChatGPTアカウントにログインし、「このポメラを接続」を押す\n\n'
            'ローカルネットワークへの接続許可が出たら許可してください。\n'
            'この画面は接続が終わるまで開いたままにします。')
        instructions.setWordWrap(True)
        side.addWidget(instructions)
        self.address = QLabel()
        self.address.setTextFormat(Qt.PlainText)
        side.addWidget(self.address)
        self.address_choice = QComboBox()
        self.address_choice.setAccessibleName('スマホと同じネットワークのIPアドレス')
        self.address_choice.hide()
        self.address_choice.activated[str].connect(self.start)
        side.addWidget(self.address_choice)
        self.status = QLabel()
        self.status.setWordWrap(True)
        side.addWidget(self.status)
        side.addStretch()
        self.retry = QPushButton('QRコードを作り直す')
        self.retry.setAutoDefault(False)
        self.retry.clicked.connect(lambda: self.start())
        side.addWidget(self.retry)
        body.addLayout(side, 1)
        outer.addLayout(body)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText('閉じる（Esc）')
        buttons.button(QDialogButtonBox.Close).setDefault(True)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.poll)
        self.finished.connect(self.stop)
        self.start()

    def start(self, address=None):
        self.stop()
        self.connected = False
        self.shown_url = None
        self.qr.set_text(None)
        self.address.clear()
        self.address_choice.hide()
        self.status.setText('接続用QRコードを準備しています…')
        self.retry.setEnabled(False)
        self.session = PhoneSession(address)
        self.timer.start()

    def stop(self, *_):
        self.timer.stop()
        if self.session is not None:
            self.session.close()
            self.session = None
        self.qr.set_text(None)

    def poll(self):
        session = self.session
        if session is None:
            return
        config = session.take_result()
        if config is not None:
            self.stop()
            try:
                sharing.save_connection(config, self.root)
            except (OSError, sharing.SharingError):
                self.status.setText('保存できませんでした。空き容量を確認し、QRコードを作り直してください。')
            else:
                self.connected = True
                ensure_running()
                self.status.setText('接続しました。残っている診断ログを自動送信します。\nこの画面は閉じられます。')
            self.retry.setEnabled(True)
            return
        if session.error or session.expired:
            error = session.error
            self.stop()
            self.retry.setEnabled(True)
            self.status.setText({
                'no_lan': 'ポメラのWi-Fi接続を確認してください。スマホと同じWi-Fiが必要です。',
                'openssl_missing': '暗号化に必要なopensslが見つかりません。接続ファイルの読み込みを使えます。',
                'crypto_failed': '接続の準備に失敗しました。QRコードを作り直してください。',
                'listen_failed': '接続を待ち受けられません。Wi-Fi接続を確認してください。',
            }.get(error, '10分の待ち時間が終了しました。QRコードを作り直してください。'))
            return
        if session.url and session.url != self.shown_url:
            self.shown_url = session.url
            self.qr.set_text(session.url)
            self.address.setText('ポメラのIP：' + session.address)
            if len(session.addresses) > 1:
                self.address_choice.clear()
                self.address_choice.addItems(session.addresses)
                self.address_choice.show()
            self.status.setText('スマホからの接続を待っています（10分間）。')
            self.retry.setEnabled(True)
