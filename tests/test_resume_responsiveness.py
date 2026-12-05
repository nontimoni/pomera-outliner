"""A stalled backlight helper must not stall editing or process cleanup.

These tests simulate a device operation that never returns. They do not
reproduce a real suspend failure and never write host sysfs or request sleep.
"""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, QProcess, Qt, QTimer, pyqtSignal
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.brightness import BrightnessController
from pomera.model import Outline
from pomera.storage import AtomicStore


class UninterruptibleProcess(QObject):
    """Model a killed child that has not yet returned from a kernel operation."""
    readyReadStandardOutput = pyqtSignal()
    readyReadStandardError = pyqtSignal()
    finished = pyqtSignal(int, int)
    errorOccurred = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.running = False
        self.kills = 0
        self.deletions = 0
        self.stdout = b""
        self.arguments = None

    def start(self, executable, arguments):
        self.arguments = executable, arguments
        self.running = True

    def state(self):
        return QProcess.Running if self.running else QProcess.NotRunning

    def kill(self):
        self.kills += 1

    def waitForFinished(self, *args):
        raise AssertionError("The GUI must never synchronously wait for a backlight child")

    def deleteLater(self):
        self.deletions += 1

    def readAllStandardOutput(self):
        output, self.stdout = self.stdout, b""
        return output

    def readAllStandardError(self):
        return b""

    def errorString(self):
        return "simulated process error"

    def complete(self, value=128):
        self.stdout = json.dumps({"value": value, "maximum": 255}).encode()
        self.readyReadStandardOutput.emit()
        self.running = False
        self.finished.emit(0, QProcess.NormalExit)


class ResumeResponsivenessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.sysfs = self.root / "backlights"
        device = self.sysfs / "backlight"
        device.mkdir(parents=True)
        (device / "brightness").write_text("0")
        (device / "max_brightness").write_text("255")
        self.started = self.root / "started"
        self.worker = self.root / "blocked_worker.py"
        self.worker.write_text(
            "from pathlib import Path\nimport time\n"
            f"Path({str(self.started)!r}).write_text('started')\n"
            "time.sleep(60)\n"
            "print('{\"value\": 128, \"maximum\": 255}', flush=True)\n"
        )
        self.controllers = []
        self.processes = []
        self.window = None
        self.patches = ExitStack()
        # A test must not turn into a real suspend if local preferences differ.
        self.patches.enter_context(patch("pomera.power.SystemSleepBackend.request_suspend",
                                         side_effect=AssertionError("Unexpected real suspend request")))
        self.warning = self.patches.enter_context(patch("pomera.app.QMessageBox.warning"))

    def tearDown(self):
        if self.window is not None:
            self.window.command_menu.close()
            self.window.timer.stop()
            self.window.dirty = False
            self.window.close()
            self.window.deleteLater()
        for controller in self.controllers:
            controller.close()
        for process in self.processes:
            if isinstance(process, UninterruptibleProcess) and process.running:
                process.complete()
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.patches.close()
        self.temp.cleanup()

    def wait_until(self, condition, timeout=2):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() >= deadline:
                self.fail("Timed out waiting for asynchronous backlight state")
            QTest.qWait(5)

    def controller(self, *, fake=False):
        def factory(parent):
            process = UninterruptibleProcess(parent) if fake else QProcess(parent)
            self.processes.append(process)
            return process
        controller = BrightnessController(platform="linux", executable="",
                                          sysfs_root=self.sysfs, worker_path=self.worker,
                                          process_factory=factory)
        self.controllers.append(controller)
        return controller

    def test_resume_with_blocked_real_worker_keeps_heartbeat_editor_and_menu_responsive(self):
        controller = self.controller()
        controller.timeout.setInterval(1000)
        errors, changes = [], []
        controller.restoreFailed.connect(errors.append)
        controller.changed.connect(changes.append)
        outline = Outline()
        node_id = outline.selected_id
        outline.set_text(node_id, "draft ")
        outline.appearance = {"font_size": 16, "writing_mode": "horizontal"}
        store = AtomicStore(self.root / "outline.json")
        store.save(outline)
        with patch("pomera.brightness.BrightnessController", return_value=controller):
            self.window = MainWindow(outline, store)
        window = self.window
        window.sleep_controller.timer.stop()
        window.show()
        window.activateWindow()
        self.app.processEvents()
        window.view.begin_edit(node_id, cursor=6)
        ticks = []
        heartbeat = QTimer(window)
        heartbeat.setInterval(10)
        heartbeat.timeout.connect(lambda: ticks.append(time.monotonic()))
        heartbeat.start()
        # The actual resume signal must return before any slow device work.
        start = time.monotonic()
        with patch("pomera.brightness.restore_direct", side_effect=AssertionError("GUI sysfs read")):
            window.desktop_controller.resumed.emit()
        self.assertLess(time.monotonic() - start, 0.2)
        self.wait_until(self.started.exists)
        self.assertIsNotNone(controller.process)
        self.assertEqual(errors, [])
        QTest.keyClicks(window.view.title_edit, "awake")
        QTest.keyClick(window.view.title_edit, Qt.Key_Menu)
        self.app.processEvents()
        self.assertTrue(window.command_menu.isVisible())
        first_action = window.command_menu.activeAction()
        QTest.keyClick(window.command_menu, Qt.Key_Down)
        self.assertIsNot(window.command_menu.activeAction(), first_action)
        QTest.keyClick(window.command_menu, Qt.Key_Escape)
        self.app.processEvents()
        self.assertFalse(window.command_menu.isVisible())
        QTest.keyClicks(window.view.title_edit, "!")
        QTest.qWait(80)
        self.assertEqual(outline.nodes[node_id].text, "draft awake!")
        self.assertGreaterEqual(len(ticks), 3)
        self.assertIsNotNone(controller.process)
        self.wait_until(lambda: len(errors) == 1)
        self.assertLess(time.monotonic() - start, 2)
        self.wait_until(lambda: controller.process is None)
        heartbeat.stop()
        self.assertEqual(changes, [])
        self.assertEqual(outline.nodes[node_id].text, "draft awake!")
        self.warning.assert_not_called()
        self.assertEqual((self.sysfs / "backlight" / "brightness").read_text(), "0")

    def test_timed_out_worker_keeps_slot_until_exit_and_cannot_publish_late_result(self):
        controller = self.controller(fake=True)
        controller.timeout.setInterval(20)
        errors, changes = [], []
        controller.failed.connect(errors.append)
        controller.changed.connect(changes.append)
        self.assertTrue(controller.change(10))
        first = self.processes[0]
        self.assertTrue(controller.change(-10))
        self.wait_until(lambda: len(errors) == 1)
        self.assertEqual(first.kills, 1)
        self.assertIs(controller.process, first)
        self.assertEqual(first.deletions, 0)
        self.assertFalse(controller.pending)
        for _ in range(3):
            self.assertFalse(controller.change(10))
            self.assertFalse(controller.restore_after_wake())
        self.assertEqual(len(self.processes), 1)
        first.complete(value=0)
        self.app.processEvents()
        self.assertIsNone(controller.process)
        self.assertEqual(changes, [])
        self.assertFalse(controller._blanked)
        self.assertEqual(len(errors), 1)
        self.assertTrue(controller.change(10))
        self.assertEqual(len(self.processes), 2)
        self.processes[1].complete(value=154)
        self.assertEqual(changes, [60])

    def test_close_detaches_uninterruptible_child_without_waiting_or_late_signals(self):
        controller = self.controller(fake=True)
        errors, changes = [], []
        controller.restoreFailed.connect(errors.append)
        controller.failed.connect(errors.append)
        controller.changed.connect(changes.append)
        self.assertTrue(controller.restore_after_wake())
        child = self.processes[0]
        self.assertTrue(controller.change(10))
        start = time.monotonic()
        controller.close()
        self.assertLess(time.monotonic() - start, 0.1)
        self.assertEqual(child.kills, 1)
        self.assertTrue(child.running)
        self.assertIsNone(child.parent())
        self.assertEqual(child.deletions, 0)
        self.assertFalse(controller.pending)
        self.assertFalse(controller.change(10))
        self.assertFalse(controller.restore_after_wake())
        child.complete()
        self.app.processEvents()
        self.assertEqual(changes, [])
        self.assertEqual(errors, [])
        self.assertEqual(child.deletions, 1)

    def test_close_of_real_blocked_worker_returns_before_process_exit(self):
        controller = self.controller()
        changes, errors = [], []
        controller.changed.connect(changes.append)
        controller.restoreFailed.connect(errors.append)
        self.assertTrue(controller.restore_after_wake())
        self.wait_until(self.started.exists)
        child = self.processes[0]
        exits = []
        child.finished.connect(lambda *args: exits.append(args))
        with patch.object(child, "waitForFinished", side_effect=AssertionError("Blocking wait")):
            start = time.monotonic()
            controller.close()
            self.assertLess(time.monotonic() - start, 0.2)
        self.wait_until(lambda: bool(exits))
        self.assertEqual(changes, [])
        self.assertEqual(errors, [])
        self.assertFalse(controller.change(-10))


if __name__ == "__main__":
    unittest.main()
