"""Keyboard-friendly file selection using the current document's app theme."""
from pathlib import Path

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtGui import QFont, QKeySequence, QPalette
from PyQt5.QtWidgets import QApplication, QFileDialog, QLabel, QLineEdit, QShortcut, QToolButton


class AppFileDialog(QFileDialog):
    """Keep file selection inside Qt instead of opening a desktop file portal."""

    def __init__(self, parent=None, caption="", directory="", name_filter="",
                 mode="open", options=QFileDialog.Options()):
        super().__init__(parent)
        # This must be set before other properties so no native dialog is used.
        self.setOption(QFileDialog.DontUseNativeDialog, True)
        self.setOptions(options | QFileDialog.DontUseNativeDialog)
        self.setWindowTitle(caption)
        self.setWindowModality(Qt.WindowModal)
        self.setViewMode(QFileDialog.List)
        self.setAcceptMode(QFileDialog.AcceptSave if mode == "save" else QFileDialog.AcceptOpen)
        self.setFileMode({"open": QFileDialog.ExistingFile,
                          "save": QFileDialog.AnyFile,
                          "directory": QFileDialog.Directory}[mode])
        if mode == "directory":
            self.setOption(QFileDialog.ShowDirsOnly, True)
        if name_filter:
            self.setNameFilter(name_filter)
        if directory:
            initial = Path(directory).expanduser()
            if initial.is_dir():
                self.setDirectory(str(initial))
            else:
                self.setDirectory(str(initial.parent))
                self.selectFile(initial.name)
        self.setLabelText(QFileDialog.LookIn, "場所")
        self.setLabelText(QFileDialog.FileName, "フォルダー名" if mode == "directory" else "ファイル名")
        self.setLabelText(QFileDialog.FileType, "ファイルの種類")
        action = "保存" if mode == "save" else "開く"
        self.setLabelText(QFileDialog.Accept, action + "（Enter）")
        self.setLabelText(QFileDialog.Reject, "キャンセル（Esc）")

        path_key = QKeySequence("Ctrl+L").toString(QKeySequence.NativeText)
        self.keyboard_help = QLabel(
            "Esc：キャンセルして戻る　 Tab / Shift+Tab：操作場所を移動\n"
            f"矢印：一覧の選択　 Enter：決定　 {path_key}：名前・パス入力", self)
        self.keyboard_help.setObjectName("fileDialogKeyboardHelp")
        self.keyboard_help.setTextFormat(Qt.PlainText)
        self.keyboard_help.setWordWrap(True)
        self.keyboard_help.setFocusPolicy(Qt.NoFocus)
        self.keyboard_help.setContentsMargins(0, 6, 0, 0)
        grid = self.layout()
        grid.addWidget(self.keyboard_help, grid.rowCount(), 0, 1, grid.columnCount())

        self._apply_theme(parent)
        for button in self.findChildren(QToolButton):
            button.setIconSize(QSize(20, 20))
        self._fit_screen(parent)
        self.path_shortcut = QShortcut(QKeySequence("Ctrl+L"), self)
        self.path_shortcut.activated.connect(self.focus_filename)
        editor = self.findChild(QLineEdit, "fileNameEdit")
        if editor is not None:
            editor.setAccessibleName("ファイル名またはパス")
            editor.setToolTip(f"ファイル名・パスを入力（{path_key}）。Tabで移動、Enterで開く・保存、Escで閉じる。")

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
        selected_text = color("selection_text", QPalette.HighlightedText)
        font = QFont(parent.font() if parent is not None else QApplication.font())
        font.setPointSize(max(12, min(16, font.pointSize())))
        self.setFont(font)
        self.setStyleSheet(f"""
            QFileDialog, QWidget {{ background: {background}; color: {text}; }}
            QLabel {{ color: {muted}; }}
            QLineEdit, QComboBox {{ background: {active}; color: {text};
                border: 1px solid {border}; border-radius: 4px; padding: 5px;
                selection-background-color: {selection}; selection-color: {selected_text}; }}
            QLineEdit:focus, QComboBox:focus {{ border-color: {accent}; }}
            QAbstractItemView {{ background: {background}; alternate-background-color: {active};
                color: {text}; border: 1px solid {border}; outline: none;
                selection-background-color: {selection}; selection-color: {selected_text}; }}
            QAbstractItemView::item {{ padding: 4px; }}
            QAbstractItemView::item:selected {{ background: {selection}; color: {selected_text}; }}
            QAbstractItemView::item:hover:!selected {{ background: {hover}; }}
            QPushButton {{ background: {background}; color: {text};
                border: 1px solid {border}; border-radius: 4px; padding: 6px 10px; }}
            QToolButton {{ background: {background}; color: {text};
                border: 1px solid {border}; border-radius: 4px; padding: 2px;
                min-width: 24px; min-height: 24px; }}
            QPushButton:hover, QToolButton:hover {{ background: {hover}; }}
            QPushButton:focus, QToolButton:focus {{ border-color: {accent}; }}
            QPushButton:default {{ border-color: {accent}; }}
            QPushButton:disabled, QToolButton:disabled {{ color: {muted}; }}
            QHeaderView::section {{ background: {background}; color: {muted};
                border: none; border-bottom: 1px solid {border}; padding: 5px; }}
            QMenu {{ background: {background}; color: {text}; border: 1px solid {border}; }}
            QMenu::item:selected {{ background: {selection}; color: {selected_text}; }}
            QScrollBar {{ background: {background}; border: none; }}
            QScrollBar:horizontal {{ height: 12px; }}
            QScrollBar:vertical {{ width: 12px; }}
            QScrollBar::handle {{ background: {border}; border-radius: 4px; min-width: 20px; min-height: 20px; }}
            QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
            QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        """)

    def _fit_screen(self, parent):
        screen = parent.screen() if parent is not None else QApplication.primaryScreen()
        available = screen.availableGeometry() if screen is not None else None
        width = min(900, available.width() - 40) if available is not None else 900
        height = min(520, available.height() - 60) if available is not None else 520
        self.resize(max(320, width), max(240, height))

    def focus_filename(self):
        editor = self.findChild(QLineEdit, "fileNameEdit")
        if editor is not None:
            editor.setFocus(Qt.ShortcutFocusReason)
            editor.selectAll()

    @classmethod
    def _choose(cls, parent, caption, directory, name_filter, initial_filter, options, mode):
        dialog = cls(parent, caption, directory, name_filter, mode, options)
        if initial_filter:
            dialog.selectNameFilter(initial_filter)
        try:
            if dialog.exec_() != QFileDialog.Accepted:
                return "", ""
            selected = dialog.selectedFiles()
            return (selected[0] if selected else ""), dialog.selectedNameFilter()
        finally:
            dialog.deleteLater()

    @classmethod
    def getOpenFileName(cls, parent=None, caption="", directory="", filter="",
                        initialFilter="", options=QFileDialog.Options()):
        return cls._choose(parent, caption, directory, filter, initialFilter, options, "open")

    @classmethod
    def getSaveFileName(cls, parent=None, caption="", directory="", filter="",
                        initialFilter="", options=QFileDialog.Options()):
        return cls._choose(parent, caption, directory, filter, initialFilter, options, "save")

    @classmethod
    def getExistingDirectory(cls, parent=None, caption="", directory="",
                             options=QFileDialog.ShowDirsOnly):
        return cls._choose(parent, caption, directory, "", "", options, "directory")[0]
