"""Render a QR locally with a four-module quiet zone, including in dark mode."""
from PyQt5.QtGui import QColor, QPainter
from PyQt5.QtWidgets import QWidget

from ._qrcodegen import QrCode


class QrWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.code = None
        self.setMinimumSize(300, 300)
        self.setAccessibleName('スマホで読み取る接続用QRコード')

    def set_text(self, text):
        self.code = QrCode.encode_text(text, QrCode.Ecc.MEDIUM) if text else None
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('white'))
        if self.code is None:
            return
        count = self.code.get_size()
        scale = max(1, min(self.width(), self.height()) // (count + 8))
        x = (self.width() - count * scale) // 2
        y = (self.height() - count * scale) // 2
        for row in range(count):
            for col in range(count):
                if self.code.get_module(col, row):
                    painter.fillRect(x + col * scale, y + row * scale, scale, scale, QColor('black'))
