"""Bound work per edit/paint without machine-dependent timing assertions."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore
from pomera.vertical import VerticalLayout, graphemes


class EditorPerformanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        outline = Outline()
        outline.nodes = {str(i): Node(str(i), "文章" * 10) for i in range(1000)}
        outline.roots = list(outline.nodes)
        outline.selected_id = "0"
        outline.appearance = {"font_size": 16, "writing_mode": "vertical"}
        self.window = MainWindow(outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.show()
        self.app.processEvents()
        self.window.timer.stop()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def test_one_edit_builds_one_layout_and_does_not_remeasure_offscreen_rows(self):
        view = self.window.view
        editor = view.title_edit
        editor.insert("あ" * 1000)
        self.app.processEvents()
        with patch("pomera.vertical.VerticalLayout", wraps=VerticalLayout) as editor_layout, \
                patch("pomera.vertical_view.VerticalLayout", wraps=VerticalLayout) as row_layout, \
                patch.object(view, "node_width", wraps=view.node_width) as measure, \
                patch.object(view, "field_rects", wraps=view.field_rects) as rects:
            editor.insert("文")
            self.app.processEvents()
        self.assertEqual(editor_layout.call_count + row_layout.call_count, 1)
        self.assertLessEqual(measure.call_count, 2)
        self.assertLess(rects.call_count, 100)
        self.assertEqual(view.title_layouts[view.edit_id].text, editor.text())
        self.assertTrue(view.viewport().rect().contains(editor.caret_rect().translated(editor.pos())))

    def test_visible_column_search_keeps_every_exposed_item_at_both_ends(self):
        view = self.window.view
        # Include a wide item and a note, so uniform-width arithmetic cannot
        # accidentally pass this check.
        self.window.outline.nodes["500"].text = "列\n" * 20
        self.window.outline.nodes["998"].note = "補足\n別の列"
        view.rebuild()
        bar = view.horizontalScrollBar()
        for position in (0, bar.maximum() // 2, bar.maximum()):
            with self.subTest(position=position):
                bar.setValue(position)
                visible = set(view.visible_row_indices())
                exposed = set()
                for row, (node_id, _) in enumerate(view.rows):
                    title, note = view.field_rects(row)
                    left = note.left() if self.window.outline.nodes[node_id].note else title.left()
                    # A previous item left only in the leading 24px gutter
                    # is hidden after item-by-item page movement.
                    if title.right() >= 0 and left < view.viewport().width() - 24:
                        exposed.add(row)
                self.assertTrue(exposed.issubset(visible))
                self.assertLess(len(visible), 100)

    def test_shared_layout_stays_correct_for_combining_emoji_and_ime(self):
        view = self.window.view
        editor = view.title_edit
        for suffix in ("か", "\u3099", "👩", "\u200d💻", "\n次の列"):
            editor.insert(suffix)
            current = editor._layout()
            reference = VerticalLayout(editor.text(), editor.font())
            self.assertEqual(current.boundaries, reference.boundaries)
            self.assertEqual(current._positions, reference._positions)
            self.assertEqual((current.width, current.height), (reference.width, reference.height))
        self.app.sendEvent(editor, QInputMethodEvent("変換中", []))
        committed = self.window.outline.nodes[view.edit_id].text
        self.assertNotIn("変換中", committed)
        event = QInputMethodEvent()
        event.setCommitString("確定")
        self.app.sendEvent(editor, event)
        self.app.processEvents()
        self.assertEqual(view.title_layouts[view.edit_id].text, editor.text())
        self.assertTrue(editor.text().endswith("確定"))
        self.assertFalse(view.composing)

    def test_repeated_typing_does_not_reapply_status_style(self):
        editor = self.window.view.title_edit
        editor.insert("文")
        with patch.object(self.window.status, "setStyleSheet", wraps=self.window.status.setStyleSheet) as style:
            for _ in range(5):
                editor.insert("あ")
            self.assertEqual(style.call_count, 0)
            self.assertTrue(self.window.save())
            self.assertEqual(style.call_count, 1)
        self.assertFalse(self.window.dirty)
        self.assertIn("保存済み", self.window.status.text())

    def test_bmp_fast_path_has_the_same_utf16_boundaries_as_mixed_text(self):
        text = "か\u3099\r\n文\t末"
        bmp = list(graphemes(text))
        mixed = list(graphemes(text + "😀"))[:-1]
        self.assertEqual(bmp, mixed)
        self.assertEqual("".join(cluster for cluster, _, _ in bmp), text)


if __name__ == "__main__":
    unittest.main()
