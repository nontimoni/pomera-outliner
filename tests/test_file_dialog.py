"""App file selection works without the desktop portal or a pointing device."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication, QFileDialog, QLineEdit, QWidget
    from pomera.file_dialog import AppFileDialog
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for file dialog tests")
class FileDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.parent = QWidget()
        self.parent.colors = {
            "background": "#000000", "active": "#000000", "text": "#ffffff",
            "muted": "#bebebe", "border": "#414141", "accent": "#d0d0d0",
            "hover": "#303030", "selection": "#484848", "selection_text": "#ffffff",
        }
        self.dialogs = []

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.reject()
            dialog.deleteLater()
        self.parent.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def dialog(self, mode="open", initial=None, **kwargs):
        dialog = AppFileDialog(self.parent, "原稿", str(initial or self.directory),
                               "原稿・ThinkDraw (*.json root.md)", mode, **kwargs)
        self.dialogs.append(dialog)
        dialog.show()
        self.app.processEvents()
        return dialog

    def test_keyboard_open_accepts_unicode_path(self):
        target = self.directory / "日本語の原稿.json"
        target.write_text("{}", encoding="utf-8")
        dialog = self.dialog()
        self.assertTrue(dialog.testOption(QFileDialog.DontUseNativeDialog))
        editor = dialog.findChild(QLineEdit, "fileNameEdit")
        self.assertIsNotNone(editor)
        dialog.focus_filename()
        editor.setText(str(target))
        QTest.keyClick(editor, Qt.Key_Return)
        self.app.processEvents()
        self.assertEqual(dialog.result(), QFileDialog.Accepted)
        self.assertEqual(dialog.selectedFiles(), [str(target)])
        self.assertEqual(target.read_text(), "{}")

    def test_save_starts_with_date_name_and_does_not_write_file(self):
        target = self.directory / "2026-11-29.json"
        dialog = self.dialog("save", target, options=QFileDialog.DontConfirmOverwrite)
        self.assertTrue(dialog.testOption(QFileDialog.DontUseNativeDialog))
        self.assertTrue(dialog.testOption(QFileDialog.DontConfirmOverwrite))
        self.assertEqual(dialog.findChild(QLineEdit, "fileNameEdit").text(), target.name)
        dialog.accept()
        self.assertEqual(dialog.result(), QFileDialog.Accepted)
        self.assertEqual(dialog.selectedFiles(), [str(target)])
        self.assertFalse(target.exists())

    def test_control_l_focuses_and_selects_filename_for_path_entry(self):
        dialog = self.dialog("save", self.directory / "draft.json")
        editor = dialog.findChild(QLineEdit, "fileNameEdit")
        dialog.setFocus()
        QTest.keyClick(dialog, Qt.Key_L, Qt.ControlModifier)
        self.app.processEvents()
        self.assertTrue(editor.hasFocus())
        self.assertEqual(editor.selectedText(), "draft.json")

    def test_thinkdraw_directory_can_be_selected(self):
        target = self.directory / "アイデア.thinkdraw"
        target.mkdir()
        (target / "root.md").write_text("# Idea", encoding="utf-8")
        dialog = self.dialog("directory")
        dialog.findChild(QLineEdit, "fileNameEdit").setText(str(target))
        dialog.accept()
        self.assertEqual(dialog.result(), QFileDialog.Accepted)
        self.assertEqual(dialog.selectedFiles(), [str(target)])
        self.assertTrue(dialog.testOption(QFileDialog.ShowDirsOnly))

    def test_escape_cancels_without_creating_a_save_target(self):
        target = self.directory / "cancel.json"
        dialog = self.dialog("save", target)
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.app.processEvents()
        self.assertEqual(dialog.result(), QFileDialog.Rejected)
        self.assertFalse(target.exists())

    def test_cancel_helpers_return_empty_compatible_results(self):
        with patch.object(AppFileDialog, "exec_", return_value=QFileDialog.Rejected):
            self.assertEqual(AppFileDialog.getOpenFileName(self.parent, directory=str(self.directory)), ("", ""))
            self.assertEqual(AppFileDialog.getSaveFileName(self.parent, directory=str(self.directory)), ("", ""))
            self.assertEqual(AppFileDialog.getExistingDirectory(self.parent, directory=str(self.directory)), "")

    def test_black_dialog_background_and_filename_field_are_pure_black(self):
        dialog = self.dialog()
        image = dialog.grab().toImage()
        self.assertEqual(image.pixelColor(3, 3).name(), "#000000")
        editor = dialog.findChild(QLineEdit, "fileNameEdit")
        field_image = editor.grab().toImage()
        self.assertEqual(field_image.pixelColor(field_image.width() // 2, field_image.height() // 2).name(), "#000000")
        screen = dialog.screen().availableGeometry()
        self.assertLessEqual(dialog.height(), screen.height())
        self.assertLessEqual(dialog.width(), screen.width())


if __name__ == "__main__":
    unittest.main()
