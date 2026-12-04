"""Standalone update/restart window, executed after the editor releases its locks.

Only the standalone startup screen is imported, before any update begins.
Both modules are already loaded while the updater replaces application files.
"""
import argparse
import codecs
import os
from pathlib import Path
import sys

from PyQt5.QtCore import QEventLoop, QProcess, QTimer, Qt
from PyQt5.QtGui import QColor, QPalette
from PyQt5.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar,
    QPushButton, QVBoxLayout,
)
if __package__:
    from .startup import exec_with_cover, finish_cover, set_cover_message, start_cover
else:
    from startup import exec_with_cover, finish_cover, set_cover_message, start_cover


LOG_LIMIT = 12000
THEMES = {
    "dark": ("#131b29", "#1c2b40", "#344b68", "#245c91"),
    "black": ("#000000", "#000000", "#414141", "#484848"),
    "green": ("#141d19", "#213029", "#3d5447", "#345f49"),
}


def build_app_command(app_dir, state_dir, fullscreen=False, python=None):
    """Keep the running interpreter and workspace; never replay an old --file."""
    command = [python or sys.executable, "-m", "pomera", "--state-dir",
               str(Path(state_dir).expanduser().resolve())]
    if fullscreen:
        command.append("--fullscreen")
    return command


def build_helper_command(app_dir, state_dir, fullscreen=False, theme="dark",
                         update=False, python=None, refresh_ime=False):
    directory = Path(app_dir).expanduser().resolve()
    command = [python or sys.executable, str(directory / "pomera/relaunch.py"),
               "--app-dir", str(directory), "--state-dir",
               str(Path(state_dir).expanduser().resolve()), "--theme", theme]
    if fullscreen:
        command.append("--fullscreen")
    if update:
        command.append("--update")
    if refresh_ime:
        command.append("--refresh-ime")
    return command


class RelaunchDialog(QDialog):
    def __init__(self, app_dir, state_dir, fullscreen=False, theme="dark", update=False, refresh_ime=False):
        super().__init__()
        self.app_dir = Path(app_dir).expanduser().resolve()
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.fullscreen = fullscreen
        self.update = update
        self.refresh_ime = refresh_ime
        self.busy = True
        self.started = False
        self.update_finished = False
        self.log_text = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.setWindowTitle("Pomera Outliner")
        self.setObjectName("relaunchWindow")
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        self.setCursor(Qt.BlankCursor)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 22)
        layout.setSpacing(14)
        layout.addStretch(1)
        self.heading = QLabel("日本語入力を反映中…" if refresh_ime else
                              "更新中…" if update else "再起動中…")
        self.heading.setObjectName("relaunchHeading")
        self.heading.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.heading)
        self.description = QLabel("原稿は保存しました。日本語入力を再起動してから、同じ原稿を開き直します。" if refresh_ime else
                                  "原稿は保存しました。更新が終わると自動で開き直します。"
                                  if update else "保存した原稿を開き直します。")
        self.description.setWordWrap(True)
        self.description.setTextFormat(Qt.PlainText)
        self.description.hide()
        layout.addWidget(self.description)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setAccessibleName("更新の詳細")
        self.log.setMinimumHeight(100)
        self.log.setMaximumHeight(180)
        self.log.hide()
        layout.addWidget(self.log)
        self.hint = QLabel("Enter: 開き直す　Esc: 閉じる　F2: 詳細")
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.hide()
        layout.addWidget(self.hint)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.close_button = QPushButton("閉じる")
        self.close_button.clicked.connect(self.reject)
        buttons.addWidget(self.close_button)
        self.restart_button = QPushButton("アプリを開き直す")
        self.restart_button.clicked.connect(self.restart_app)
        self.restart_button.setDefault(True)
        buttons.addWidget(self.restart_button)
        layout.addLayout(buttons)
        layout.addStretch(1)
        self.close_button.hide()
        self.restart_button.hide()
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.MergedChannels)
        self.process.setWorkingDirectory(str(self.app_dir))
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.errorOccurred.connect(self.process_error)
        self.process.finished.connect(self.process_finished)
        self.slow_timer = QTimer(self)
        self.slow_timer.setSingleShot(True)
        self.slow_timer.timeout.connect(self.show_busy_hint)
        self.apply_theme(theme)
        self.resize(1000, 640)

    def apply_theme(self, theme):
        background, active, border, selected = THEMES["black"]
        palette = QPalette()
        for role, color in ((QPalette.Window, background), (QPalette.Base, active),
                            (QPalette.Button, active), (QPalette.WindowText, "#ffffff"),
                            (QPalette.Text, "#ffffff"), (QPalette.ButtonText, "#ffffff"),
                            (QPalette.Highlight, selected), (QPalette.HighlightedText, "#ffffff")):
            palette.setColor(role, QColor(color))
        self.setPalette(palette)
        self.setStyleSheet("""
            QDialog, QLabel { background: %s; color: #ffffff; }
            QLabel#relaunchHeading { font-size: 20px; font-weight: 600; }
            QPlainTextEdit { background: %s; color: #ffffff; border: 1px solid %s; }
            QPushButton { background: %s; color: #ffffff; border: 1px solid %s;
                          border-radius: 4px; padding: 7px 12px; }
            QPushButton:focus, QPushButton:hover { background: %s; }
            QProgressBar { background: %s; border: 1px solid %s; max-height: 6px; }
            QProgressBar::chunk { background: #b8c7da; }
        """ % (background, active, border, active, border, selected, active, border))

    def start(self):
        if self.started:
            return
        self.started = True
        set_cover_message(self.heading.text())
        # This dialog now owns the black screen. Release the separate cover
        # so it cannot hide live progress, errors, or the F2 diagnostics key.
        self.grab()
        finish_cover()
        self.raise_()
        self.activateWindow()
        if self.update or self.refresh_ime:
            self.slow_timer.start(10000)
        if self.refresh_ime:
            helper = self.app_dir / "pomera/ime_theme.py"
            if not helper.is_file():
                self.update_failed("日本語入力の反映プログラムが見つかりません: " + str(helper))
                return
            self.process.start(sys.executable, [str(helper), "--restart"])
            return
        if not self.update:
            self.restart_app()
            return
        updater = self.app_dir / "update.py"
        if not updater.is_file():
            self.update_failed("更新プログラムが見つかりません: " + str(updater))
            return
        self.process.start(sys.executable, [str(updater), "--app-dir", str(self.app_dir),
                                           "--state-dir", str(self.state_dir)])

    def append_output(self, text):
        self.log_text = (self.log_text + text)[-LOG_LIMIT:]
        self.log.setPlainText(self.log_text)
        self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())

    def read_output(self):
        self.append_output(self.decoder.decode(bytes(self.process.readAllStandardOutput())))
        if self.busy and self.update and not self.update_finished:
            phases = (("GitHubの更新版を確認しています", "更新を確認中…"),
                      ("更新ファイルをダウンロードしています", "ダウンロード中…"),
                      ("更新ファイルを検証しています", "更新内容を確認中…"),
                      ("更新を適用しています", "更新を適用中…"))
            for prefix, message in reversed(phases):
                if prefix in self.log_text:
                    self.heading.setText(message)
                    break

    def show_busy_hint(self):
        if self.busy and not self.update_finished:
            self.hint.setText("F2: 詳細を表示／非表示（更新は続行）")
            self.hint.show()

    def process_error(self, error):
        if error == QProcess.FailedToStart:
            self.update_failed("補助プログラムを起動できません。\n" + self.process.errorString())

    def process_finished(self, exit_code, exit_status):
        if self.update_finished:
            return
        self.slow_timer.stop()
        self.read_output()
        self.append_output(self.decoder.decode(b"", final=True))
        if exit_status == QProcess.NormalExit and exit_code == 0:
            self.update_finished = True
            self.heading.setText("日本語入力を再起動しました" if self.refresh_ime else "更新が完了しました")
            self.restart_app()
        else:
            self.update_failed("日本語入力の再起動を確認できませんでした。" if self.refresh_ime else
                               "更新処理が正常に完了しませんでした。")

    def update_failed(self, message):
        if self.update_finished:
            return
        self.update_finished = True
        self.busy = False
        self.slow_timer.stop()
        self.hint.setText("Enter: 開き直す　Esc: 閉じる　F2: 詳細")
        self.heading.setText("日本語入力に反映できませんでした" if self.refresh_ime else "更新できませんでした")
        self.description.setText("保存した原稿を開き直せます。\n" + message)
        self.progress.hide()
        self.show_recovery()

    def show_recovery(self):
        self.setCursor(Qt.ArrowCursor)
        self.description.show()
        self.hint.show()
        self.close_button.show()
        self.restart_button.show()
        self.restart_button.setFocus()
        self.showFullScreen() if self.fullscreen else self.show()
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
        QApplication.sync()
        finish_cover()
        self.raise_()
        self.activateWindow()

    def restart_app(self):
        # A button is never available while the updater is replacing files.
        if (self.update or self.refresh_ime) and not self.update_finished:
            return
        self.busy = True
        self.close_button.hide()
        self.restart_button.hide()
        self.description.hide()
        self.log.hide()
        self.hint.hide()
        self.heading.setText("起動中…")
        self.setCursor(Qt.BlankCursor)
        command = build_app_command(self.app_dir, self.state_dir, self.fullscreen)
        try:
            start_cover(self.fullscreen, "起動中…")
            os.chdir(self.app_dir)
            exec_with_cover(command)
        except OSError as error:
            self.busy = False
            self.heading.setText("アプリを再起動できません")
            self.description.setText("原稿は保存されています。F2で詳細を確認し、再試行できます。")
            self.append_output("\n再起動エラー: " + str(error) + "\n起動スクリプト: "
                               + str(self.app_dir / "launch.sh") + "\n原稿の保存領域: " + str(self.state_dir))
            self.progress.hide()
            self.restart_button.setText("再試行")
            self.hint.setText("Enter: 再試行　Esc: 閉じる　F2: 詳細")
            self.show_recovery()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_F2:
            self.log.setVisible(not self.log.isVisible())
            event.accept()
            return
        super().keyPressEvent(event)

    def reject(self):
        if not self.busy:
            super().reject()

    def closeEvent(self, event):
        event.ignore() if self.busy else event.accept()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Pomera Outlinerの更新・再起動")
    parser.add_argument("--app-dir", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--theme", choices=tuple(THEMES), default="dark")
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--refresh-ime", action="store_true")
    args = parser.parse_args(argv)
    application = QApplication(sys.argv[:1])
    application.setApplicationName("Pomera Outliner")
    dialog = RelaunchDialog(args.app_dir, args.state_dir, args.fullscreen, args.theme, args.update, args.refresh_ime)
    dialog.showFullScreen() if args.fullscreen else dialog.show()
    QTimer.singleShot(0, dialog.start)
    return application.exec_()


if __name__ == "__main__":
    raise SystemExit(main())
