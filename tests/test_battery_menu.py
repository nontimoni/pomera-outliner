"""Menu-only battery information must not interrupt keyboard editing."""
import itertools
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QTextCursor
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class BatteryMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        reader = patch("pomera.app.read_battery_status")
        self.reader = reader.start()
        self.addCleanup(reader.stop)
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：78%（充電中）")
        self.outline = Outline()
        self.outline.appearance = {"font_size": 16, "writing_mode": "horizontal"}
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "あ😀いうえお")
        self.outline.set_note(self.first, "か😀きくけこ")
        store = AtomicStore(Path(self.temp.name) / "outline.json")
        store.save(self.outline)
        self.window = MainWindow(self.outline, store)
        self.window.showFullScreen()
        self.window.activateWindow()
        self.app.processEvents()

    def tearDown(self):
        self.window.command_menu.close()
        if self.window.view.composing:
            self.app.sendEvent(self.editor(), QInputMethodEvent())
        self.app.processEvents()
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def editor(self):
        view = self.window.view
        return view.title_edit if view.edit_field == "text" else view.note_edit

    def key(self, target, key, modifiers=Qt.NoModifier):
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def open_menu(self):
        self.editor().setFocus()
        self.key(self.editor(), Qt.Key_Menu)
        menu = self.window.command_menu
        self.assertTrue(menu.isVisible())
        return menu

    def test_open_reads_immediately_and_closed_menu_does_not_poll(self):
        timer = self.window.battery_refresh_timer
        self.assertEqual(timer.interval(), 1000)
        timer.setInterval(30)
        self.assertFalse(timer.isActive())
        self.reader.assert_not_called()
        self.editor().insert("追記")
        QTest.qWait(100)
        self.reader.assert_not_called()
        menu = self.open_menu()
        self.reader.assert_called_once_with()
        self.assertTrue(timer.isActive())
        action = self.window.battery_action
        self.assertEqual(action.text(), "バッテリー残量：78%（充電中）")
        self.assertIs(menu.actions()[-1], action)
        self.assertTrue(action.isVisible())
        self.assertFalse(action.isEnabled())
        self.assertTrue(menu.rect().contains(menu.actionGeometry(action)))
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：77%（バッテリー使用中）")
        self.key(menu, Qt.Key_Escape)
        self.assertFalse(timer.isActive())
        count = self.reader.call_count
        QTest.qWait(100)
        self.assertEqual(self.reader.call_count, count)
        self.open_menu()
        self.assertEqual(self.reader.call_count, count + 1)
        self.assertEqual(action.text(), "バッテリー残量：77%（バッテリー使用中）")

    def test_unknown_battery_voltage_label_fits_dm200_menu(self):
        from pomera.battery import BatteryReading, BatteryStatus
        self.window.showNormal()
        self.window.resize(1024, 600)
        self.reader.return_value = BatteryStatus((BatteryReading(
            "BATTERY", None, "Discharging", 3750000),))
        menu = self.open_menu()
        label = self.window.battery_action
        self.assertEqual(label.text(), "バッテリー残量：不明（電圧3.750V・バッテリー使用中）")
        self.assertTrue(menu.rect().contains(menu.actionGeometry(label)))
        self.assertLessEqual(menu.width(), 1024)
        self.assertFalse(label.isEnabled())

    def test_rk818_invalid_full_and_voltage_label_fits_dm200_menu(self):
        from pomera.battery import read_battery_status
        self.window.showNormal()
        self.window.resize(1024, 600)
        root = Path(self.temp.name) / "power_supply"
        device = root / "BATTERY"
        (device / "device").mkdir(parents=True)
        driver = root / "rk818-charger"
        driver.mkdir()
        (device / "device/driver").symlink_to(driver, target_is_directory=True)
        for name, value in dict(type="Battery", capacity=100, voltage_now=3750000,
                                status="Discharging", current_now=100000,
                                charge_now=4001000, charge_full=4000000).items():
            (device / name).write_text(str(value))
        self.reader.return_value = read_battery_status(root, platform="linux")
        menu = self.open_menu()
        label = self.window.battery_action
        self.assertEqual(label.text(), "バッテリー残量：電荷異常・電流不整合（3.750V・電池使用中）")
        self.assertTrue(menu.rect().contains(menu.actionGeometry(label)))
        self.assertLessEqual(menu.width(), 1024)
        self.assertFalse(label.isEnabled())

    def test_open_menu_updates_charging_without_reopening_or_losing_selection(self):
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：77%（バッテリー使用中）")
        self.window.battery_refresh_timer.setInterval(30)
        menu = self.open_menu()
        action = self.window.battery_action
        self.assertEqual(action.text(), "バッテリー残量：77%（バッテリー使用中）")
        self.key(menu, Qt.Key_Down)
        selected = menu.activeAction()
        self.assertTrue(selected.text().startswith("編集"))
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：77%（充電中）")
        count = self.reader.call_count
        QTest.qWait(110)
        self.assertGreater(self.reader.call_count, count)
        self.assertEqual(action.text(), "バッテリー残量：77%（充電中）")
        self.assertTrue(menu.isVisible())
        self.assertIs(menu.activeAction(), selected)
        self.assertIs(self.app.activePopupWidget(), menu)
        self.assertFalse(selected.menu().isVisible())
        self.assertTrue(menu.rect().contains(menu.actionGeometry(action)))
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：76%（バッテリー使用中）")
        QTest.qWait(110)
        self.assertEqual(action.text(), "バッテリー残量：76%（バッテリー使用中）")
        self.assertIs(menu.activeAction(), selected)

    def test_unchanged_readings_do_not_reapply_action_text(self):
        self.window.battery_refresh_timer.setInterval(30)
        self.open_menu()
        action = self.window.battery_action
        changes = QSignalSpy(action.changed)
        count = self.reader.call_count
        QTest.qWait(110)
        self.assertGreater(self.reader.call_count, count)
        self.assertEqual(len(changes), 0)
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：78%（満充電）")
        QTest.qWait(110)
        self.assertEqual(action.text(), "バッテリー残量：78%（満充電）")
        self.assertEqual(len(changes), 1)
        QTest.qWait(110)
        self.assertEqual(len(changes), 1)

    def test_window_close_stops_refresh_even_with_menu_open(self):
        self.window.battery_refresh_timer.setInterval(30)
        self.open_menu()
        self.assertTrue(self.window.battery_refresh_timer.isActive())
        self.window.close()
        self.app.processEvents()
        self.assertFalse(self.window.battery_refresh_timer.isActive())
        count = self.reader.call_count
        QTest.qWait(100)
        self.assertEqual(self.reader.call_count, count)

    def test_refresh_keeps_submenu_open_and_escape_only_stops_at_root(self):
        self.window.battery_refresh_timer.setInterval(30)
        menu = self.open_menu()
        self.key(menu, Qt.Key_Down)
        selected = menu.activeAction()
        submenu = selected.menu()
        self.key(menu, Qt.Key_Right)
        self.assertTrue(submenu.isVisible())
        self.assertIs(self.app.activePopupWidget(), submenu)
        submenu_selection = submenu.activeAction()
        focus = self.app.focusWidget()
        count = self.reader.call_count
        self.reader.return_value = SimpleNamespace(menu_text="バッテリー残量：77%（バッテリー使用中）")
        QTest.qWait(110)
        self.assertGreater(self.reader.call_count, count)
        self.assertEqual(self.window.battery_action.text(), "バッテリー残量：77%（バッテリー使用中）")
        self.assertTrue(menu.isVisible())
        self.assertTrue(submenu.isVisible())
        self.assertIs(menu.activeAction(), selected)
        self.assertIs(submenu.activeAction(), submenu_selection)
        self.assertIs(self.app.activePopupWidget(), submenu)
        self.assertIs(self.app.focusWidget(), focus)
        self.key(submenu, Qt.Key_Escape)
        self.assertFalse(submenu.isVisible())
        self.assertTrue(menu.isVisible())
        self.assertTrue(self.window.battery_refresh_timer.isActive())
        count = self.reader.call_count
        QTest.qWait(80)
        self.assertGreater(self.reader.call_count, count)
        self.key(menu, Qt.Key_Escape)
        self.assertFalse(self.window.battery_refresh_timer.isActive())
        count = self.reader.call_count
        QTest.qWait(80)
        self.assertEqual(self.reader.call_count, count)

    def test_unavailable_reading_is_distinct_from_real_zero_percent(self):
        for label in ("バッテリー残量：取得できません", "バッテリー残量：0%（バッテリー使用中）"):
            with self.subTest(label=label):
                self.reader.return_value = SimpleNamespace(menu_text=label)
                menu = self.open_menu()
                self.assertEqual(self.window.battery_action.text(), label)
                self.key(menu, Qt.Key_Escape)

    def test_file_then_down_edit_navigation_skips_battery_information(self):
        menu = self.open_menu()
        first = menu.actions()[0]
        self.assertTrue(first.text().startswith("ファイル"))
        self.assertIs(menu.activeAction(), first)
        QTest.qWait(350)  # Include Qt's delayed submenu-open behavior.
        self.assertFalse(first.menu().isVisible())
        self.key(menu, Qt.Key_Down)
        self.assertTrue(menu.activeAction().text().startswith("編集"))
        self.assertIs(self.app.activePopupWidget(), menu)
        self.assertFalse(menu.activeAction().menu().isVisible())
        for unused in range(len(menu.actions()) + 2):
            self.key(menu, Qt.Key_Down)
            self.assertIsNot(menu.activeAction(), self.window.battery_action)
        self.reader.assert_called_once_with()

    def test_menu_info_keeps_document_editor_and_selection_unchanged(self):
        self.window.battery_refresh_timer.setInterval(30)
        for mode, field in itertools.product(("horizontal", "vertical"), ("text", "note")):
            with self.subTest(mode=mode, field=field):
                self.window.set_writing_mode(mode)
                view = self.window.view
                view.begin_edit(self.first, field)
                editor = self.editor()
                cursor = editor.textCursor()
                cursor.setPosition(5)
                cursor.setPosition(1, QTextCursor.KeepAnchor)
                editor.setTextCursor(cursor)
                before = (cursor.position(), cursor.anchor(), cursor.selectedText())
                document = self.outline.to_dict()
                menu = self.open_menu()
                count = self.reader.call_count
                QTest.qWait(80)
                self.assertGreater(self.reader.call_count, count)
                self.key(menu, Qt.Key_Escape)
                self.assertIs(self.window.view, view)
                self.assertEqual(view.edit_field, field)
                self.assertIs(self.app.focusWidget(), editor)
                cursor = editor.textCursor()
                self.assertEqual((cursor.position(), cursor.anchor(), cursor.selectedText()), before)
                self.assertEqual(self.outline.to_dict(), document)
                self.assertTrue(self.window.isFullScreen())
                self.assertFalse(self.window.footer.isVisible())

    def test_composing_input_does_not_open_menu_or_read_battery(self):
        self.app.sendEvent(self.editor(), QInputMethodEvent("へんかん", []))
        self.assertTrue(self.window.view.composing)
        self.key(self.editor(), Qt.Key_Menu)
        self.assertFalse(self.window.command_menu.isVisible())
        self.assertFalse(self.window.battery_refresh_timer.isActive())
        self.reader.assert_not_called()
        self.assertTrue(self.window.view.composing)


if __name__ == "__main__":
    unittest.main()
