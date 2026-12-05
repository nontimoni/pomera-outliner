"""Horizontal adaptations exercised through Qt keys, layout and IME events."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class HorizontalNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.roots[0]
        self.outline.set_text(self.first, "あいうえお" * 100)
        self.second = self.outline.add_after(self.first, "次の項目")
        self.outline.appearance = {"writing_mode": "horizontal", "font_size": 16}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.window.view.begin_edit(self.first, cursor=0)

    @property
    def view(self):
        return self.window.view

    def tearDown(self):
        for editor in (self.view.title_edit, self.view.note_edit):
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def key(self, key, mods=Qt.NoModifier):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        QTest.keyClick(editor, key, mods)
        self.app.processEvents()

    def chord(self, key, repeat=1):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        for _ in range(repeat):
            self.key(key)
        QTest.keyRelease(editor, Qt.Key_Tab)
        self.app.processEvents()

    def assert_caret_visible(self):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        self.assertTrue(editor.viewport().rect().contains(editor.cursorRect()))
        self.assertTrue(self.view.viewport().rect().contains(editor.cursorRect().translated(editor.pos())))

    def markers(self):
        return {marker.key for marker in self.view._overflow_indicators if not marker.isHidden()}

    def test_long_text_scrolls_inside_fixed_frame_only_at_visible_edge(self):
        editor = self.view.title_edit
        geometry = editor.geometry()
        for _ in range(3):
            self.key(Qt.Key_Right)
        self.assertEqual(self.view.item_scroll(), 0)
        for _ in range(80):
            self.key(Qt.Key_Right)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertEqual(editor.geometry(), geometry)
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)
        self.assert_caret_visible()
        self.chord(Qt.Key_Right)
        maximum = self.view.item_scroll_maximum()
        self.assertEqual(self.view.item_scroll(), maximum)
        for _ in range(5):
            self.key(Qt.Key_Right)
        self.assertEqual(self.view.item_scroll(), maximum)
        self.assertEqual(editor.cursorPosition(), 500)
        self.chord(Qt.Key_Left)
        self.assertEqual((editor.cursorPosition(), self.view.item_scroll()), (0, 0))

    def test_long_item_revisit_resets_cursor_but_same_item_note_switch_keeps_it(self):
        editor = self.view.title_edit
        editor.setCursorPosition(180)
        self.app.processEvents()
        self.assertGreater(self.view.item_scroll(), 0)
        self.view.begin_edit(self.second)
        self.view.begin_edit(self.first)
        self.assertEqual(editor.cursorPosition(), 0)
        self.assertEqual(self.view.item_scroll(), 0)
        editor.setCursorPosition(180)
        before = self.view.item_scroll()
        self.outline.set_note(self.first, "ノート" * 200)
        self.view.begin_edit(self.first, "note", cursor=250)
        note_scroll = self.view.item_scroll()
        self.assertGreater(note_scroll, 0)
        self.key(Qt.Key_Escape)
        self.assertEqual((editor.cursorPosition(), self.view.item_scroll()), (180, before))
        self.view.begin_edit(self.first, "note")
        self.assertEqual((self.view.note_edit.cursorPosition(), self.view.item_scroll()), (250, note_scroll))

    def test_tab_chord_steps_without_structure_changes_then_root_tab_attaches(self):
        third = self.outline.add_after(self.second, "三番目")
        self.view.rebuild(self.first, cursor=0)
        before = self.outline.to_dict()["nodes"]
        self.chord(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.view.title_edit.y(), 20)
        self.chord(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, third)
        self.chord(Qt.Key_Up, repeat=2)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.outline.to_dict()["nodes"], before)
        self.chord(Qt.Key_Down)
        self.key(Qt.Key_Tab)
        self.assertEqual(self.outline.nodes[self.second].parent, self.first)
        self.assertEqual(self.view.title_edit.x(), 48 + self.view.indent)
        self.key(Qt.Key_Backtab, Qt.ShiftModifier)
        self.assertIsNone(self.outline.nodes[self.second].parent)

    def test_last_item_adds_child_and_up_returns_to_parent(self):
        self.outline.set_text(self.first, "一")
        third = self.outline.add_after(self.second, "三")
        self.view.rebuild(third, cursor=1)
        before = self.outline.to_dict()["nodes"]
        self.key(Qt.Key_Down)
        child = self.view.edit_id
        self.assertEqual(self.outline.nodes[child].parent, third)
        self.assert_caret_visible()
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.edit_id, third)
        self.assertEqual(self.view.title_edit.cursorPosition(), 1)
        self.assertEqual(self.outline.to_dict()["nodes"], before)
        self.assert_caret_visible()

    def test_wrapped_visual_lines_precede_item_navigation_and_selection_is_native(self):
        self.window.set_wrap_lines(True)
        editor = self.view.title_edit
        editor.setCursorPosition(0)
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertGreater(editor.cursorPosition(), 0)
        self.chord(Qt.Key_Right)
        editor.setSelection(0, 500)
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertFalse(editor.hasSelectedText())
        self.chord(Qt.Key_Right)
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, self.second)
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.edit_id, self.first)
        self.assert_caret_visible()

    def test_shift_pages_through_long_title_and_note_and_back(self):
        self.outline.set_text(self.first, "本文" * 1600)
        self.outline.set_note(self.first, "ノート" * 1600)
        self.window.set_wrap_lines(True)
        self.view.begin_edit(self.first, cursor=0)
        before = self.outline.to_dict()["nodes"]
        pages = []
        fields = set()
        for _ in range(35):
            previous = self.view.verticalScrollBar().value()
            self.key(Qt.Key_Down, Qt.ShiftModifier)
            pages.append(self.view.verticalScrollBar().value())
            fields.add(self.view.edit_field)
            self.assertGreaterEqual(pages[-1], previous)
            self.assert_caret_visible()
            if self.view.edit_id == self.second:
                break
        self.assertIn("note", fields)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertGreater(len(set(pages)), 3)
        self.key(Qt.Key_Up, Qt.ShiftModifier)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertLess(self.view.verticalScrollBar().value(), pages[-1])
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_overflow_indicators_follow_fields_and_disappear_after_shortening(self):
        self.assertIn((self.first, "text", "right"), self.markers())
        self.chord(Qt.Key_Right)
        self.assertIn((self.first, "text", "left"), self.markers())
        self.assertNotIn((self.first, "text", "right"), self.markers())
        self.view.title_edit.selectAll()
        self.view.title_edit.insert("短文")
        self.app.processEvents()
        self.assertEqual(self.view.item_scroll_maximum(), 0)
        self.assertFalse(any(key[0] == self.first for key in self.markers()))

    def test_parent_marker_toggles_and_leaf_marker_zooms(self):
        self.outline.indent(self.second)
        self.view.rebuild(self.first, cursor=0)
        point = QPoint(36, self.view.offsets[0] + self.view.title_height // 2)
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=point)
        self.assertTrue(self.outline.nodes[self.first].collapsed)
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=point)
        self.assertFalse(self.outline.nodes[self.first].collapsed)
        point = QPoint(36 + self.view.indent, self.view.offsets[1] + self.view.title_height // 2)
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=point)
        self.assertEqual(self.outline.focus_id, self.second)

    def test_conversion_does_not_page_or_step_and_menus_match_mode(self):
        before = self.outline.to_dict()
        self.app.sendEvent(self.view.title_edit, QInputMethodEvent("へんかん", []))
        self.key(Qt.Key_Down, Qt.ShiftModifier)
        self.chord(Qt.Key_Down)
        self.window.horizontal_navigation_menu.actions()[0].trigger()
        self.assertEqual(self.outline.to_dict(), before)
        self.assertTrue(self.window.horizontal_navigation_menu.isEnabled())
        self.app.sendEvent(self.view.title_edit, QInputMethodEvent())
        self.window.horizontal_navigation_menu.actions()[0].trigger()
        self.assertEqual(self.view.edit_id, self.second)
        self.window.set_writing_mode("vertical")
        self.assertFalse(self.window.horizontal_navigation_menu.isEnabled())

    def test_unwrapped_edit_only_measures_active_item(self):
        last = self.second
        for _ in range(300):
            last = self.outline.add_after(last, "項目")
        self.view.rebuild(self.first, cursor=0)
        with patch.object(self.view, "node_height", wraps=self.view.node_height) as measure:
            self.view.title_edit.insert("追記")
            self.assertLessEqual(measure.call_count, 2)

    def test_normal_navigation_rebases_deep_staircase_and_returns_without_rewinding(self):
        self.outline.nodes = {}
        self.outline.roots = ["0"]
        for row in range(30):
            self.outline.nodes[str(row)] = Node(str(row), "段落" + str(row),
                                               parent=str(row - 1) if row else None,
                                               children=[str(row + 1)] if row < 29 else [])
        self.outline.selected_id = "0"
        self.view.rebuild("0", cursor=1)
        before = self.outline.to_dict()["nodes"]
        for row in range(1, 30):
            self.key(Qt.Key_Down)
            self.assertEqual(self.view.edit_id, str(row))
            self.assert_caret_visible()
            self.assertGreaterEqual(self.view.title_edit.width(), self.view.metrics.height() * 3)
        scroll = self.view.verticalScrollBar().value()
        self.key(Qt.Key_Up)
        self.assertGreater(self.view.verticalScrollBar().value(), scroll - self.view.title_height * 2)
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_wrapped_deep_page_does_not_skip_or_leave_caret_offscreen(self):
        self.outline.set_text(self.first, "親")
        self.outline.indent(self.second)
        self.outline.set_text(self.second, "長い子項目" * 400)
        self.window.set_wrap_lines(True)
        self.view.begin_edit(self.first, cursor=0)
        positions = []
        for _ in range(15):
            self.key(Qt.Key_Down, Qt.ShiftModifier)
            self.assert_caret_visible()
            positions.append(self.view.title_edit.cursorPosition())
        self.assertEqual(self.view.edit_id, self.second)
        self.assertGreater(max(positions), min(positions))
        self.key(Qt.Key_Up, Qt.ShiftModifier)
        self.assert_caret_visible()

    def test_page_down_from_short_item_enters_next_page_of_long_field(self):
        self.outline.set_text(self.first, "short")
        long_text = "あいうえお" * 400
        self.window.set_wrap_lines(True)
        for field in ("text", "note"):
            with self.subTest(field=field):
                self.outline.set_text(self.second, long_text if field == "text" else "補足")
                self.outline.set_note(self.second, long_text if field == "note" else "")
                self.view.rebuild(self.first, cursor=3)
                self.view.verticalScrollBar().setValue(0)
                self.app.processEvents()
                before = self.outline.to_dict()["nodes"]
                page_height = self.view.viewport().height()

                self.key(Qt.Key_PageDown)

                self.assertEqual((self.view.edit_id, self.view.edit_field), (self.second, field))
                # A single page key enters the next screen, not the distant
                # end exposed by the editor's previous, one-line geometry.
                self.assertGreater(self.view.verticalScrollBar().value(), page_height // 2)
                self.assertLessEqual(self.view.verticalScrollBar().value(), page_height)
                editor = self.view.title_edit if field == "text" else self.view.note_edit
                self.assertGreater(editor.cursorPosition(), 0)
                self.assertLess(editor.cursorPosition(), len(long_text) // 2)
                self.assertEqual(editor.verticalScrollBar().value(), 0)
                self.assert_caret_visible()
                self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_tab_down_from_short_item_starts_long_item_at_top(self):
        self.outline.set_text(self.first, "short")
        self.outline.set_text(self.second, "あいうえお" * 400)
        self.window.set_wrap_lines(True)
        self.view.begin_edit(self.second, cursor=1900)
        self.view.begin_edit(self.first, cursor=3)
        self.app.processEvents()
        before = self.outline.to_dict()["nodes"]

        self.chord(Qt.Key_Down)

        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.view.title_edit.cursorPosition(), 0)
        self.assertEqual(self.view.title_edit.verticalScrollBar().value(), 0)
        self.assertEqual(self.view.offsets[self.view.row_lookup[self.second]]
                         - self.view.verticalScrollBar().value(), 16)
        self.assert_caret_visible()
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_resize_theme_and_typing_keep_frame_stable_and_markers_outside_text(self):
        self.chord(Qt.Key_Right)
        editor = self.view.title_edit
        geometry = editor.geometry()
        self.view.title_edit.insert("😀e\u0301追記")
        self.app.processEvents()
        self.assertEqual(editor.geometry(), geometry)
        self.window.set_theme("black")
        self.assertEqual(editor.geometry(), geometry)
        for marker in self.view._overflow_indicators:
            if not marker.isHidden() and marker.key[0] == self.first:
                self.assertFalse(marker.geometry().intersects(editor.geometry()))
        self.window.resize(520, 340)
        self.app.processEvents()
        self.assert_caret_visible()
        self.assertLess(editor.width(), geometry.width())


if __name__ == "__main__":
    unittest.main()
