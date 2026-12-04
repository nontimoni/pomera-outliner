"""Hidden, unre-based ancestors must not add sideways blank-page travel."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class HorizontalStairBoundsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_revealing_and_hiding_ancestors_updates_and_clamps_sideways_range(self):
        with tempfile.TemporaryDirectory() as directory:
            outline = Outline()
            outline.nodes = {}
            outline.roots = ["0", "a"]
            for index in range(31):
                outline.nodes[str(index)] = Node(str(index), "階層" + str(index),
                    parent=str(index - 1) if index else None,
                    children=[str(index + 1)] if index < 30 else [])
            outline.nodes["a"] = Node("a", "別グループ", children=["b"])
            outline.nodes["b"] = Node("b", "子", parent="a", children=["c"])
            outline.nodes["c"] = Node("c", "孫", parent="b")
            outline.selected_id = "30"
            outline.appearance = {"writing_mode": "horizontal", "font_size": 16}
            window = MainWindow(outline, AtomicStore(Path(directory) / "outline.json"))
            window.resize(800, 440)
            window.show()
            self.app.processEvents()
            try:
                view = window.view
                view.begin_edit("30", cursor=0, reanchor=True)
                self.app.processEvents()
                horizontal, vertical = view.horizontalScrollBar(), view.verticalScrollBar()
                page = vertical.value()
                before = outline.to_dict()
                self.assertGreater(page, 0)
                self.assertEqual((horizontal.value(), horizontal.maximum()), (0, 0))
                self.assertEqual(view.title_edit.x(), 48)

                # Return to the preceding deeply indented rows, then leave
                # them again. Their extent exists only while on/ahead of page.
                vertical.setValue(0)
                self.app.processEvents()
                self.assertGreater(horizontal.maximum(), 0)
                horizontal.setValue(horizontal.maximum())
                self.assertGreater(horizontal.value(), 0)
                vertical.setValue(page)
                self.app.processEvents()
                self.assertEqual((horizontal.value(), horizontal.maximum()), (0, 0))
                self.assertEqual(view.title_edit.x(), 48)
                self.assertEqual(view.edit_id, "30")
                self.assertEqual(view.title_edit.cursorPosition(), 0)
                self.assertEqual(outline.to_dict(), before)
            finally:
                window.timer.stop()
                window.dirty = False
                window.close()
                window.deleteLater()
                self.app.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    unittest.main()
