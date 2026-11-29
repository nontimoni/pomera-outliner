"""Sleep preferences must be operable without a mouse or hidden zero timeout."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication, QDialog, QWidget
    from pomera.power_ui import SleepSettingsDialog, choose_sleep_timeout
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class SleepSettingsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.parent = QWidget()
        self.parent.colors = {
            "background": "#000000", "active": "#000000", "text": "#ffffff",
            "muted": "#bebebe", "border": "#414141", "accent": "#d0d0d0",
            "hover": "#303030", "selection": "#484848", "error": "#ffacae",
        }
        self.dialogs = []

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.reject()
            dialog.deleteLater()
        self.parent.deleteLater()
        self.app.processEvents()

    def dialog(self, minutes=0):
        dialog = SleepSettingsDialog(self.parent, minutes)
        self.dialogs.append(dialog)
        dialog.show()
        self.app.processEvents()
        return dialog

    def test_unlimited_is_preserved_and_disables_time_fields(self):
        dialog = self.dialog()
        self.assertTrue(dialog.unlimited.isChecked())
        self.assertFalse(dialog.hours.isEnabled())
        self.assertFalse(dialog.minutes.isEnabled())
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(dialog.timeout_minutes(), 0)

    def test_existing_timeout_has_hours_and_minutes_and_accepts_keyboard_edits(self):
        dialog = self.dialog(125)
        self.assertTrue(dialog.timed.isChecked())
        self.assertEqual((dialog.hours.value(), dialog.minutes.value()), (2, 5))
        dialog.hours.setFocus()
        dialog.hours.selectAll()
        QTest.keyClicks(dialog.hours, "3")
        QTest.keyClick(dialog.hours, Qt.Key_Tab)
        self.assertTrue(dialog.minutes.hasFocus())
        dialog.minutes.selectAll()
        QTest.keyClicks(dialog.minutes, "45")
        QTest.keyClick(dialog.minutes, Qt.Key_Return)
        self.app.processEvents()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(dialog.timeout_minutes(), 225)

    def test_radio_buttons_can_enable_sleep_and_return_to_unlimited_with_keyboard(self):
        dialog = self.dialog()
        dialog.unlimited.setFocus()
        QTest.keyClick(dialog.unlimited, Qt.Key_Down)
        self.assertTrue(dialog.timed.isChecked())
        self.assertTrue(dialog.minutes.isEnabled())
        self.assertEqual(dialog.timeout_minutes(), 30)
        QTest.keyClick(dialog.timed, Qt.Key_Up)
        self.assertTrue(dialog.unlimited.isChecked())
        self.assertEqual(dialog.timeout_minutes(), 0)

    def test_zero_timed_sleep_cannot_be_saved_and_one_minute_can(self):
        dialog = self.dialog(60)
        dialog.hours.setValue(0)
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertTrue(dialog.validation.isVisible())
        dialog.accept()
        self.assertNotEqual(dialog.result(), QDialog.Accepted)
        dialog.minutes.setValue(1)
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(dialog.timeout_minutes(), 1)

    def test_escape_cancels_and_wrapper_distinguishes_cancel_from_unlimited(self):
        dialog = self.dialog(120)
        QTest.keyClick(dialog, Qt.Key_Escape)
        self.assertEqual(dialog.result(), QDialog.Rejected)
        with patch.object(SleepSettingsDialog, "exec_", return_value=QDialog.Rejected):
            self.assertIsNone(choose_sleep_timeout(self.parent, 120))
        with patch.object(SleepSettingsDialog, "exec_", return_value=QDialog.Accepted):
            self.assertEqual(choose_sleep_timeout(self.parent, 0), 0)
            self.assertEqual(choose_sleep_timeout(self.parent, 240), 240)

    def test_pure_black_dialog_fits_pomera_screen_and_fields_are_readable(self):
        dialog = self.dialog(120)
        self.assertEqual(dialog.grab().toImage().pixelColor(3, 3).name(), "#000000")
        self.assertLessEqual(dialog.width(), 1024)
        self.assertLessEqual(dialog.height(), 600)
        for widget in (dialog.hours, dialog.minutes, dialog.save_button):
            self.assertTrue(widget.isVisible())
            self.assertTrue(dialog.rect().contains(widget.mapTo(dialog, widget.rect().bottomRight())))


if __name__ == "__main__":
    unittest.main()
