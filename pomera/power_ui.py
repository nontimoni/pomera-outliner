"""An app-themed, keyboard-accessible idle sleep preference dialog."""
import sys
from PyQt5.QtCore import Qt
from PyQt5.QtGui import QFont, QPalette
from PyQt5.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
    QRadioButton, QSpinBox, QVBoxLayout,
)


class SleepSettingsDialog(QDialog):
    def __init__(self, parent=None, current_minutes=0):
        super().__init__(parent)
        self.setWindowTitle("スリープ設定")
        self.setWindowModality(Qt.WindowModal)
        self.setObjectName("sleepSettings")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(16)
        heading = QLabel("スリープ設定")
        heading.setObjectName("sleepHeading")
        layout.addWidget(heading)
        description = QLabel("最後の操作から指定時間が経つと、\n原稿を保存してスリープします。")
        description.setObjectName("sleepDescription")
        description.setWordWrap(True)
        layout.addWidget(description)
        if sys.platform != "linux":
            platform_note = QLabel("この設定はポメラのLinux上で有効です。")
            platform_note.setObjectName("sleepDescription")
            platform_note.setWordWrap(True)
            layout.addWidget(platform_note)

        self.unlimited = QRadioButton("制限なし")
        self.unlimited.setAccessibleName("制限なし")
        self.timed = QRadioButton("無操作でスリープ")
        self.timed.setAccessibleName("無操作でスリープ")
        layout.addWidget(self.unlimited)
        layout.addWidget(self.timed)

        time_row = QHBoxLayout()
        time_row.setContentsMargins(24, 0, 0, 0)
        self.hours = QSpinBox()
        self.hours.setRange(0, 9999)
        self.hours.setSuffix(" 時間")
        self.hours.setAccessibleName("スリープまでの時間")
        self.hours.setMinimumWidth(160)
        self.minutes = QSpinBox()
        self.minutes.setRange(0, 59)
        self.minutes.setSuffix(" 分")
        self.minutes.setAccessibleName("スリープまでの分")
        self.minutes.setMinimumWidth(120)
        time_row.addWidget(self.hours)
        time_row.addWidget(self.minutes)
        time_row.addStretch()
        layout.addLayout(time_row)
        self.validation = QLabel("1分以上の時間を指定してください。")
        self.validation.setObjectName("sleepValidation")
        layout.addWidget(self.validation)

        self.buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self.save_button = self.buttons.button(QDialogButtonBox.Save)
        self.save_button.setText("保存")
        self.save_button.setDefault(True)
        self.buttons.button(QDialogButtonBox.Cancel).setText("キャンセル")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        current_minutes = max(0, int(current_minutes))
        initial = current_minutes or 30
        self.hours.setValue(initial // 60)
        self.minutes.setValue(initial % 60)
        self.unlimited.setChecked(current_minutes == 0)
        self.timed.setChecked(current_minutes > 0)
        self.unlimited.toggled.connect(self._update_controls)
        self.hours.valueChanged.connect(self._update_controls)
        self.minutes.valueChanged.connect(self._update_controls)
        self._apply_theme(parent)
        self._update_controls()
        self.setTabOrder(self.unlimited, self.timed)
        self.setTabOrder(self.timed, self.hours)
        self.setTabOrder(self.hours, self.minutes)
        self.setTabOrder(self.minutes, self.save_button)
        self.setTabOrder(self.save_button, self.buttons.button(QDialogButtonBox.Cancel))
        self.resize(520, self.sizeHint().height())

    def _update_controls(self):
        enabled = not self.unlimited.isChecked()
        self.hours.setEnabled(enabled)
        self.minutes.setEnabled(enabled)
        valid = not enabled or self.timeout_minutes() > 0
        self.save_button.setEnabled(valid)
        self.validation.setVisible(not valid)

    def timeout_minutes(self):
        return 0 if self.unlimited.isChecked() else self.hours.value() * 60 + self.minutes.value()

    def accept(self):
        self.hours.interpretText()
        self.minutes.interpretText()
        self._update_controls()
        if self.save_button.isEnabled():
            super().accept()

    def _apply_theme(self, parent):
        palette = QPalette(parent.palette() if parent is not None else QApplication.palette())
        self.setPalette(palette)
        source = parent
        while source is not None and not hasattr(source, "colors"):
            source = source.parentWidget()
        colors = getattr(source, "colors", {})

        def color(name, role):
            return colors.get(name, palette.color(role).name())

        background = color("background", QPalette.Window)
        active = color("active", QPalette.Base)
        text = color("text", QPalette.Text)
        muted = color("muted", QPalette.PlaceholderText)
        border = color("border", QPalette.Mid)
        accent = color("accent", QPalette.Highlight)
        hover = color("hover", QPalette.AlternateBase)
        selection = color("selection", QPalette.Highlight)
        error = color("error", QPalette.BrightText)
        font = QFont(parent.font() if parent is not None else QApplication.font())
        font.setPointSize(14)
        self.setFont(font)
        self.setStyleSheet(f"""
            QDialog, QWidget {{ background: {background}; color: {text}; }}
            QLabel#sleepHeading {{ font-size: 20px; font-weight: bold; }}
            QLabel#sleepDescription {{ color: {muted}; }}
            QLabel#sleepValidation {{ color: {error}; font-size: 12px; }}
            QRadioButton {{ spacing: 10px; padding: 5px 0; }}
            QRadioButton:focus {{ color: {accent}; text-decoration: underline; }}
            QRadioButton::indicator {{ width: 16px; height: 16px;
                border: 1px solid {accent}; border-radius: 8px; background: {background}; }}
            QRadioButton::indicator:checked {{ background: {accent}; }}
            QSpinBox {{ background: {active}; color: {text}; border: 1px solid {border};
                border-radius: 4px; padding: 8px; selection-background-color: {selection}; }}
            QSpinBox:focus {{ border-color: {accent}; }}
            QSpinBox:disabled {{ color: {muted}; border-color: {border}; }}
            QPushButton {{ background: {background}; color: {text}; border: 1px solid {border};
                border-radius: 4px; padding: 8px 14px; min-width: 80px; }}
            QPushButton:hover {{ background: {hover}; }}
            QPushButton:focus, QPushButton:default {{ border-color: {accent}; }}
            QPushButton:disabled {{ color: {muted}; }}
        """)


def choose_sleep_timeout(parent, current_minutes):
    """Return 0 for unlimited, the selected minutes, or None when cancelled."""
    dialog = SleepSettingsDialog(parent, current_minutes)
    try:
        if dialog.exec_() == QDialog.Accepted:
            return dialog.timeout_minutes()
        return None
    finally:
        dialog.deleteLater()
