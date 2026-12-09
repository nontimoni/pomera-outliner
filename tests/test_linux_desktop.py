"""Exercise guard ownership/lifecycle without grabbing the test host keyboard."""
import os
import unittest
from contextlib import ExitStack
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, Qt, pyqtSignal
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QMenu, QWidget
from pomera.linux_desktop import LinuxDesktopController


class FakeSuspendMonitor(QObject):
    sleepingChanged = pyqtSignal(bool)
    lidOpened = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.available = True
        self.closed = False

    def close(self):
        self.closed = True


class NativeHandle:
    def __init__(self, succeeds=True, above=False):
        self.grabs = []
        self.exposed = True
        self.succeeds = succeeds
        self.bits = Qt.Window | (Qt.WindowStaysOnTopHint if above else Qt.Widget)
        self.flag_changes = []
        self.raised = 0

    def isExposed(self):
        return self.exposed

    def flags(self):
        return self.bits

    def setFlag(self, flag, on):
        self.flag_changes.append((flag, on))
        self.bits = self.bits | flag if on else self.bits & ~flag

    def setKeyboardGrabEnabled(self, grab):
        self.grabs.append(grab)
        return self.succeeds

    def raise_(self):
        self.raised += 1


class LinuxDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QWidget()
        self.window.show()
        self.app.processEvents()
        self.handle = NativeHandle()
        self.monitor = FakeSuspendMonitor()
        self.guard = LinuxDesktopController(self.window, platform="linux", qt_platform="xcb",
                                            sleep_monitor=self.monitor)
        self.guard.timer.stop()
        self.stack = ExitStack()
        self.handles = self.stack.enter_context(patch.object(self.guard, "_handle_for", return_value=self.handle))
        self.active = self.stack.enter_context(patch.object(QApplication, "activeWindow", return_value=self.window))
        self.popup = self.stack.enter_context(patch.object(QApplication, "activePopupWidget", return_value=None))
        self.modal = self.stack.enter_context(patch.object(QApplication, "activeModalWidget", return_value=None))
        self.appstate = self.stack.enter_context(patch.object(QApplication, "applicationState", return_value=Qt.ApplicationActive))

    def tearDown(self):
        self.guard.close()
        self.stack.close()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_native_grab_preserves_widget_focus_and_releases_on_blur(self):
        editor = QLineEdit(self.window)
        editor.show()
        editor.setFocus()
        focused = self.window.focusWidget()
        self.guard.refresh()
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True])
        self.assertIs(self.window.focusWidget(), focused)
        self.assertIsNone(QWidget.keyboardGrabber())
        self.active.return_value = None
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])

    def test_popup_keeps_qt_grab_then_editor_reacquires(self):
        self.guard.refresh()
        menu = QMenu(self.window)
        self.popup.return_value = menu
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True])
        self.assertIsNone(self.guard._held)
        self.popup.return_value = None
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, True])

    def test_owned_dialog_takes_grab_without_ungrabbing_replacement(self):
        self.guard.refresh()
        dialog = QDialog(self.window)
        dialog_handle = NativeHandle()
        self.modal.return_value = dialog
        self.handles.side_effect = lambda widget: dialog_handle if widget is dialog else self.handle
        self.guard.refresh()
        self.assertEqual(dialog_handle.grabs, [True])
        self.assertEqual(self.handle.grabs, [True])
        self.modal.return_value = None
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, True])
        self.assertEqual(dialog_handle.grabs, [True])

    def test_fullscreen_adds_and_restores_only_our_above_hint(self):
        self.guard.set_fullscreen(True)
        self.assertTrue(self.handle.flags() & Qt.WindowStaysOnTopHint)
        self.assertEqual(self.handle.raised, 1)
        self.guard.refresh()
        self.assertEqual(self.handle.raised, 1)
        self.guard.set_fullscreen(False)
        self.assertFalse(self.handle.flags() & Qt.WindowStaysOnTopHint)
        self.assertEqual(self.handle.flag_changes, [(Qt.WindowStaysOnTopHint, True),
                                                   (Qt.WindowStaysOnTopHint, False)])
        self.handle.bits |= Qt.WindowStaysOnTopHint
        self.handle.flag_changes.clear()
        self.guard.set_fullscreen(True)
        self.guard.release()
        self.assertTrue(self.handle.flags() & Qt.WindowStaysOnTopHint)
        self.assertEqual(self.handle.flag_changes, [])

    def test_explicit_handoff_stays_released_until_leave_and_return(self):
        self.guard.set_fullscreen(True)
        self.guard.release()
        self.guard.refresh()
        self.guard.eventFilter(self.window, QEvent(QEvent.WindowActivate))
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.assertFalse(self.handle.flags() & Qt.WindowStaysOnTopHint)
        self.guard.eventFilter(self.window, QEvent(QEvent.WindowDeactivate))
        self.guard.eventFilter(self.window, QEvent(QEvent.WindowActivate))
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False, True])

    def test_hidden_inactive_or_disabled_window_does_not_capture(self):
        self.appstate.return_value = Qt.ApplicationInactive
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [])
        self.appstate.return_value = Qt.ApplicationActive
        self.guard.set_active(False)
        self.assertEqual(self.handle.grabs, [])
        self.guard.set_active(True)
        self.assertEqual(self.handle.grabs, [True])
        self.window.hide()
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])

    def test_external_workflow_cannot_regrab_after_window_activation_or_explicit_restore(self):
        self.guard.set_fullscreen(True)
        with self.guard.external_input():
            self.guard.eventFilter(self.window, QEvent(QEvent.WindowDeactivate))
            self.guard.eventFilter(self.window, QEvent(QEvent.WindowActivate))
            self.guard.set_active(True)
            self.guard.set_fullscreen(True)
            self.guard.refresh()
            self.assertEqual(self.handle.grabs, [True, False])
            self.assertFalse(self.handle.flags() & Qt.WindowStaysOnTopHint)
            self.assertFalse(self.guard.retry_timer.isActive())
        # Even stale activeWindow/applicationState cannot steal browser input.
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.assertTrue(self.guard._awaiting_input)
        editor = QLineEdit(self.window)
        editor.show(); editor.setFocus()
        QTest.keyClick(editor, Qt.Key_A)
        self.guard.refresh()
        self.assertEqual(editor.text(), 'a')
        self.assertEqual(self.handle.grabs, [True, False, True])

    def test_external_workflow_keeps_modal_dialog_ungrabbed_during_sleep_and_input(self):
        self.guard.refresh()
        dialog = QDialog(self.window)
        dialog_handle = NativeHandle()
        self.modal.return_value = dialog
        self.handles.side_effect = lambda widget: dialog_handle if widget is dialog else self.handle
        with self.guard.external_input():
            self.monitor.sleepingChanged.emit(True)
            self.monitor.sleepingChanged.emit(False)
            QTest.keyClick(dialog, Qt.Key_Shift)
            self.guard.set_active(True)
            self.guard.refresh()
            self.assertEqual(dialog_handle.grabs, [])
            self.assertEqual(self.handle.grabs, [True, False])

    def test_nested_external_workflows_and_errors_restore_only_after_final_exit(self):
        self.guard.refresh()
        with self.assertRaisesRegex(ValueError, 'fixture'):
            with self.guard.external_input():
                with self.guard.external_input():
                    self.guard.set_active(True)
                QTest.keyClick(self.window, Qt.Key_Shift)
                self.guard.refresh()
                self.assertEqual(self.handle.grabs, [True, False])
                raise ValueError('fixture')
        self.assertEqual(self.guard._external_input_depth, 0)
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])

    def test_sharing_entry_point_holds_external_input_for_entire_dialog(self):
        from pomera.app import MainWindow
        self.window.desktop_controller = self.guard
        self.guard.refresh()

        def show_dialog():
            self.assertEqual(self.guard._external_input_depth, 1)
            self.guard.eventFilter(self.window, QEvent(QEvent.WindowDeactivate))
            self.guard.eventFilter(self.window, QEvent(QEvent.WindowActivate))
            self.guard.set_active(True)
            self.assertEqual(self.handle.grabs, [True, False])

        with patch('pomera.wake_sharing.SharingDialog') as dialog:
            dialog.return_value.exec_.side_effect = show_dialog
            MainWindow.configure_wake_sharing(self.window)
        self.assertEqual(self.guard._external_input_depth, 0)
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])

    def test_failure_reported_once_and_can_recover(self):
        errors = []
        self.guard.failed.connect(errors.append)
        self.handle.succeeds = False
        self.guard.refresh()
        self.guard.refresh()
        self.assertEqual(errors, [])
        self.assertEqual(self.handle.grabs, [True])
        for _ in self.guard.RETRY_DELAYS:
            self.guard.retry_timer.stop()
            self.guard.refresh()
        self.assertEqual(len(errors), 1)
        self.assertFalse(self.guard.retry_timer.isActive())
        self.guard.refresh()
        self.assertEqual(len(errors), 1)
        recovered = []
        self.guard.recovered.connect(lambda: recovered.append(True))
        self.handle.succeeds = True
        self.guard.refresh()
        self.assertIs(self.guard._held, self.handle)
        self.assertEqual(recovered, [True])

    def test_ime_text_and_shortcuts_are_never_consumed_or_rewritten(self):
        editor = QLineEdit(self.window)
        events = [QInputMethodEvent("へんかん", []),
                  QKeyEvent(QEvent.KeyPress, Qt.Key_Space, Qt.ControlModifier),
                  QKeyEvent(QEvent.KeyPress, Qt.Key_Menu, Qt.NoModifier),
                  QKeyEvent(QEvent.KeyPress, Qt.Key_Up, Qt.ControlModifier | Qt.AltModifier)]
        for event in events:
            self.assertFalse(self.guard.eventFilter(editor, event))
        self.assertEqual(events[0].preeditString(), "へんかん")

    def test_sleep_releases_without_window_events_and_resume_waits_for_input(self):
        editor = QLineEdit(self.window)
        editor.show()
        editor.setFocus()
        resumed = []
        self.guard.resumed.connect(lambda: resumed.append(True))
        self.guard.set_fullscreen(True)
        # Neither activeWindow nor applicationState changes over this suspend.
        self.monitor.sleepingChanged.emit(True)
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.assertFalse(self.handle.flags() & Qt.WindowStaysOnTopHint)
        QTest.keyClick(editor, Qt.Key_Shift)  # A queued key during suspend.
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.monitor.sleepingChanged.emit(False)
        self.guard.set_active(True)
        self.guard.set_fullscreen(True)
        self.guard.eventFilter(self.window, QEvent(QEvent.WindowActivate))
        self.guard.refresh()
        self.assertEqual(resumed, [True])
        self.assertEqual(self.handle.grabs, [True, False])
        # Synthetic messages and key repeats do not prove the OS returned input.
        self.app.sendEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_A, Qt.NoModifier, ""))
        with patch.object(QKeyEvent, "spontaneous", return_value=True):
            self.guard.eventFilter(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_A,
                                                   Qt.NoModifier, "", True))
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        # QTest sends a spontaneous Qt key event; the first character is retained.
        QTest.keyClick(editor, Qt.Key_A)
        self.guard.refresh()
        self.assertEqual(editor.text(), "a")
        self.assertEqual(self.handle.grabs, [True, False, True])

    def test_resume_does_not_capture_input_from_an_unrelated_window(self):
        self.guard.refresh()
        self.monitor.sleepingChanged.emit(True)
        self.monitor.sleepingChanged.emit(False)
        other = QLineEdit()
        QTest.keyClick(other, Qt.Key_A)
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.assertTrue(self.guard._awaiting_input)
        other.close()

    def test_resume_preserves_explicit_desktop_handoff(self):
        self.guard.refresh()
        self.guard.release()
        self.monitor.sleepingChanged.emit(True)
        self.monitor.sleepingChanged.emit(False)
        QTest.keyClick(self.window, Qt.Key_Shift)
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.assertTrue(self.guard._suspended)

    def test_sleep_closes_owned_popup_and_leaves_other_windows_alone(self):
        self.guard.refresh()
        menu = QMenu(self.window)
        self.popup.return_value = menu
        self.guard.refresh()
        with patch.object(menu, "close") as close:
            self.monitor.sleepingChanged.emit(True)
            close.assert_called_once()
        self.assertIsNone(self.guard._held)
        other = QMenu()
        self.popup.return_value = other
        with patch.object(other, "close") as close:
            self.monitor.sleepingChanged.emit(False)
            close.assert_not_called()
        self.popup.return_value = None
        other.close()

    def test_no_sleep_subscription_means_no_exclusive_input_or_above_hint(self):
        self.monitor.available = False
        self.guard.set_fullscreen(True)
        self.assertEqual(self.handle.grabs, [])
        self.assertEqual(self.handle.flag_changes, [])

    def test_native_window_recreation_invalidates_cached_grab(self):
        self.guard.refresh()
        self.guard.eventFilter(self.window, QEvent(QEvent.WinIdChange))
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False, True])

    def test_close_is_idempotent_and_restores_without_showing_window(self):
        self.guard.set_fullscreen(True)
        self.window.hide()
        self.guard.close()
        self.guard.close()
        self.guard.refresh()
        self.assertEqual(self.handle.grabs, [True, False])
        self.assertFalse(self.handle.flags() & Qt.WindowStaysOnTopHint)
        self.assertFalse(self.window.isVisible())
        self.assertTrue(self.monitor.closed)
        self.monitor.sleepingChanged.emit(False)
        self.assertEqual(self.handle.grabs, [True, False])

    def test_macos_and_wayland_do_not_touch_keyboard_or_flags(self):
        for platform, qt_platform in (("darwin", "cocoa"), ("linux", "wayland"), ("linux", "offscreen")):
            with self.subTest(platform=platform, qt_platform=qt_platform):
                guard = LinuxDesktopController(self.window, platform=platform, qt_platform=qt_platform)
                with patch.object(guard, "_handle_for") as get_handle:
                    self.assertFalse(guard.supported)
                    guard.set_fullscreen(True)
                    guard.set_active(True)
                    guard.close()
                    get_handle.assert_not_called()

    def test_dialog_not_exposed_waits_then_retries_without_warning(self):
        self.guard.refresh()
        dialog = QDialog(self.window)
        dialog_handle = NativeHandle()
        dialog_handle.exposed = False
        self.modal.return_value = dialog
        self.handles.side_effect = lambda w: dialog_handle if w is dialog else self.handle
        errors = []
        self.guard.failed.connect(errors.append)
        self.guard.refresh()
        self.assertEqual(dialog_handle.grabs, [])
        self.assertIsNone(self.guard._held)
        self.assertTrue(self.guard.retry_timer.isActive())
        dialog_handle.exposed = True
        QTest.qWait(180)
        self.assertIs(self.guard._held, dialog_handle)
        self.assertEqual(dialog_handle.grabs, [True])
        self.assertFalse(self.guard.retry_timer.isActive())
        self.assertEqual(errors, [])

    def test_temporary_grab_failure_recovers_on_timer(self):
        self.handle.succeeds = False
        errors = []
        self.guard.failed.connect(errors.append)
        self.guard.refresh()
        self.handle.succeeds = True
        QTest.qWait(180)
        self.assertIs(self.guard._held, self.handle)
        self.assertEqual(self.handle.grabs, [True, True])
        self.assertEqual(errors, [])

    def test_pending_retry_is_canceled_for_handoff_sleep_and_close(self):
        self.handle.succeeds = False
        self.guard.refresh()
        self.assertTrue(self.guard.retry_timer.isActive())
        self.guard.release()
        self.assertFalse(self.guard.retry_timer.isActive())
        self.guard.set_active(True)
        self.assertTrue(self.guard.retry_timer.isActive())
        self.monitor.sleepingChanged.emit(True)
        self.assertFalse(self.guard.retry_timer.isActive())
        self.monitor.sleepingChanged.emit(False)
        self.guard._awaiting_input = False
        self.guard.refresh()
        self.assertTrue(self.guard.retry_timer.isActive())
        self.guard.close()
        self.assertFalse(self.guard.retry_timer.isActive())

    def test_popup_cancels_retry_without_ungrabbing_qt(self):
        self.handle.succeeds = False
        self.guard.refresh()
        self.assertTrue(self.guard.retry_timer.isActive())
        self.popup.return_value = QMenu(self.window)
        self.guard.refresh()
        self.assertFalse(self.guard.retry_timer.isActive())
        self.assertEqual(self.handle.grabs, [True])


if __name__ == "__main__":
    unittest.main()
