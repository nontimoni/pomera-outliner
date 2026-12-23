"""Keyboard-first Syncthing registration. The QR contains only our public device ID."""
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QFontDatabase
from PyQt5.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget,
                             QListWidgetItem, QPushButton, QVBoxLayout)

from .qr_widget import QrWidget
from .sync_transport import normalize_device_id


class SyncPairingDialog(QDialog):
    def __init__(self, parent, controller):
        super().__init__(parent)
        self.controller = controller
        self.local_id = normalize_device_id(controller.network.get("device_id", ""))
        self.approving = None
        self.notice = ""
        self.setWindowTitle("スマホ接続")
        self.resize(760, 375)

        layout = QHBoxLayout(self)
        layout.setSpacing(18)
        self.qr = QrWidget(self)
        self.qr.setFixedSize(287, 287)
        self.qr.setAccessibleName("この端末のSyncthing ID")
        self.qr.set_text(self.local_id)
        layout.addWidget(self.qr, 0, Qt.AlignVCenter)
        body = QVBoxLayout()
        layout.addLayout(body, 1)

        self.guide = QLabel("同じWi-Fiでスマホの Syncthing を開き、\n"
                            "「デバイスを追加」で左のQRを読み取って登録します。")
        self.guide.setWordWrap(True)
        body.addWidget(self.guide)
        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        self.requests = QListWidget()
        self.requests.setAccessibleName("接続申請の一覧")
        self.requests.setMinimumHeight(70)
        self.requests.currentRowChanged.connect(self._selection_changed)
        self.requests.itemActivated.connect(self.review)
        body.addWidget(self.requests, 1)
        actions = QHBoxLayout()
        self.review_button = QPushButton("相手を確認(&P)…")
        self.review_button.clicked.connect(self.review)
        self.review_button.setAutoDefault(False)
        actions.addWidget(self.review_button)
        self.close_button = QPushButton("閉じる（Esc）")
        self.close_button.setAutoDefault(False)
        self.close_button.clicked.connect(self.reject)
        actions.addWidget(self.close_button)
        body.addLayout(actions)

        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(controller._poll_network)
        controller.changed.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def showEvent(self, event):
        super().showEvent(event)
        self.requests.setFocus()
        if self.timer.isActive():
            self.controller._poll_network()

    def keyPressEvent(self, event):
        # Keep Return on the list from also clicking the dialog's default button.
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            button = self.focusWidget()
            if button in (self.review_button, self.close_button):
                button.click()
                return
        super().keyPressEvent(event)

    def hideEvent(self, event):
        self.timer.stop()
        super().hideEvent(event)

    def _selection_changed(self):
        self.review_button.setEnabled(self.requests.currentItem() is not None and not self.approving)

    def _finish(self, message):
        self.timer.stop()
        self.qr.hide()
        self.requests.hide()
        self.review_button.hide()
        self.guide.hide()
        self.status.setText(message)
        self.close_button.setFocus()

    def refresh(self):
        if not self.timer.isActive():
            return
        net = self.controller.network
        if (not self.controller.enabled or not net.get("running")
                or net.get("device_id") != self.local_id):
            self._finish("同期の接続状態が変わりました。閉じてから同期を再接続してください。")
            return
        if self.approving:
            if self.controller._network_task is not None:
                return
            if any(p["device_id"] == self.approving for p in net.get("paired_peers", [])):
                self._finish("スマホを登録しました。\n\n"
                             "1　スマホの Syncthing で「Pomera Outliner」の共有を承認し、"
                             "原稿専用の空フォルダーを指定します。\n\n"
                             "2　「ポメラ原稿」の「同期」で同じフォルダーを選び、同期する範囲を決めてください。")
                return
            self.approving = None
            self.notice = net.get("approval_error") or "登録を確認できません。相手のIDをもう一度確認してください。"

        peers = net.get("pending_devices", [])
        self.status.setText(net.get("pending_error") or self.notice or
                            ("接続申請　相手を選んで Enter" if peers else
                             "接続申請を待っています。登録済みの端末は表示されません。"))
        self._set_requests(peers)
        self._selection_changed()

    def _set_requests(self, peers):
        # Keep the same ID selected when a second request arrives or the list reorders.
        if peers == [self.requests.item(i).data(Qt.UserRole) for i in range(self.requests.count())]:
            return
        current = self.requests.currentItem()
        selected = current.data(Qt.UserRole)["device_id"] if current else None
        self.requests.clear()
        for peer in peers:
            device_id = peer["device_id"]
            item = QListWidgetItem(f'{device_id[:7]} … {device_id[-7:]}　{peer["name"]}')
            item.setData(Qt.UserRole, peer)
            self.requests.addItem(item)
            if device_id == selected or (not selected and len(peers) == 1):
                self.requests.setCurrentItem(item)

    def _confirm(self, peer):
        device_id = peer["device_id"]
        dialog = QDialog(self)
        dialog.setWindowTitle("原稿の共有先を確認")
        layout = QVBoxLayout(dialog)
        layout.setSpacing(14)
        layout.addWidget(QLabel("Syncthing でスマホの端末IDと照合してください。"))
        name = QLabel()
        name.setTextFormat(Qt.PlainText)
        name.setText(name.fontMetrics().elidedText(peer["name"], Qt.ElideRight, 480))
        layout.addWidget(name)
        # Four groups per line, without clipping or wrapping inside a group.
        blocks = device_id.split("-")
        identifier = QLabel("-".join(blocks[:4]) + "\n" + "-".join(blocks[4:]))
        identifier.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        identifier.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        layout.addWidget(identifier)
        layout.addWidget(QLabel("同期対象の原稿と過去の版を、この相手と共有します。"))
        actions = QHBoxLayout()
        actions.addStretch()
        cancel = QPushButton("キャンセル", dialog)
        cancel.clicked.connect(dialog.reject)
        actions.addWidget(cancel)
        approve = QPushButton("登録して共有(&Y)", dialog)
        approve.clicked.connect(dialog.accept)
        actions.addWidget(approve)
        layout.addLayout(actions)
        # Enter on a newly opened confirmation (including key repeat) must cancel.
        cancel.setDefault(True)
        cancel.setFocus()
        try:
            return dialog.exec_() == QDialog.Accepted
        finally:
            dialog.deleteLater()

    def review(self, *_):
        item = self.requests.currentItem()
        if self.approving or not item or not self.timer.isActive():
            return
        # Snapshot the ID before opening the nested confirmation event loop.
        peer = item.data(Qt.UserRole)
        self.timer.stop()
        confirmed = self._confirm(peer)
        if not self.isVisible():
            return
        self.timer.start()
        if self.controller.network.get("device_id") != self.local_id:
            self.refresh()
            return
        if confirmed:
            self.approving = peer["device_id"]
            self.status.setText("登録しています…")
            self._selection_changed()
            if self.controller.accept_pending(self.approving):
                return
            self.approving = None
            self.notice = "申請を確認できませんでした。少し待って再度確認してください。"
        self.refresh()
