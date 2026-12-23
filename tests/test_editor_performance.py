"""Bound work per edit/paint without machine-dependent timing assertions."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, QRectF, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication
from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore
from pomera.vertical import VerticalEditor, VerticalGlyph, VerticalLayout, graphemes


class VerticalInputCostTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_long_text_allocates_glyphs_only_for_exposed_rows(self):
        for unit in ("横浜、鎌倉。", "英語ABC 👩‍💻か\u3099"):
            with self.subTest(unit=unit), patch("pomera.vertical.VerticalGlyph", wraps=VerticalGlyph) as glyph:
                layout = VerticalLayout(unit * 1000, self.app.font())
                self.assertEqual(glyph.call_count, 0)
                view = QRectF(0, layout.height / 2, layout.width, 150)
                exposed = list(layout.glyphs_in_rect(view))
                self.assertGreater(len(exposed), 0)
                self.assertLess(len(exposed), 60)
                self.assertEqual(glyph.call_count, len(exposed))
                self.assertTrue(all(g.rect.intersects(view) for g in exposed))

    def test_uniform_japanese_columns_match_full_grapheme_layout(self):
        font = self.app.font()
        cell = VerticalLayout("", font).cell_height
        for text in ("", "\n\n", "　月の夜\n\n何時？\n", "句読点、。「」ー…！？" * 8):
            for height in (None, cell + 10, cell * 4 + 10):
                with self.subTest(text=text, height=height):
                    with patch("pomera.vertical.graphemes", wraps=graphemes) as segmentation:
                        layout = VerticalLayout(text, font, wrap_height=height)
                        segmentation.assert_not_called()
                    with patch("pomera.vertical._CELL_TEXT") as check:
                        check.fullmatch.return_value = False
                        expected = VerticalLayout(text, font, wrap_height=height)
                    self.assertEqual(layout._positions, expected._positions)
                    self.assertEqual(layout.glyphs, expected.glyphs)
                    self.assertEqual(layout.text_bounds, expected.text_bounds)
                    self.assertEqual((layout.width, layout.height), (expected.width, expected.height))

    def test_preedit_does_not_relayout_hidden_document_until_edit(self):
        editor = VerticalEditor()
        self.addCleanup(editor.deleteLater)
        editor.setText("前後")
        editor.setCursorPosition(1)
        with patch.object(editor._engine, "process_input_method",
                          wraps=editor._engine.process_input_method) as native:
            for preedit in ("k", "か", "かな", "仮名", ""):
                self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
                self.assertEqual(editor._layout().text, "前" + preedit + "後")
                self.assertEqual(editor.text(), "前後")
            native.assert_not_called()
            commit = QInputMethodEvent()
            commit.setCommitString("仮名")
            self.app.sendEvent(editor, commit)
            self.assertEqual(native.call_count, 1)
            self.assertEqual(editor.text(), "前仮名後")
            # Starting composition over a selection must still go through Qt,
            # including its matching cancellation event.
            editor.setSelection(1, 2)
            self.app.sendEvent(editor, QInputMethodEvent("か", []))
            self.assertEqual(editor._layout().text, "前か後")
            self.app.sendEvent(editor, QInputMethodEvent())
            self.assertEqual(native.call_count, 3)
            self.assertEqual(editor._layout().text, "前後")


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

    def test_pan_extents_follow_growing_and_shrinking_columns_incrementally(self):
        view = self.window.view
        view._update_vertical_pan_range()
        cache = view._pan_bottoms
        original = list(view._row_bottoms)
        for row, bottom in ((800, 8000), (450, 9000), (800, original[800]),
                            (0, 12000), (450, original[450]), (0, original[0])):
            view._set_row_bottom(row, bottom)
            self.assertIs(view._pan_bottoms, cache)
            expected = 0
            for index in reversed(range(len(original))):
                expected = max(expected, view._row_bottoms[index])
                self.assertEqual(cache[index], expected)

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
