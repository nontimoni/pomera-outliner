"""Visible-edge scrolling and reanchored vertical pages, through real keys."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QFocusEvent, QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Node, Outline
from pomera.storage import AtomicStore


class ItemScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.roots[0]
        self.outline.nodes[self.first].text = "あいうえお" * 60
        self.second = self.outline.add_after(self.first, "かきくけこ" * 60)
        self.outline.selected_id = self.first
        self.outline.appearance = {"writing_mode": "vertical", "font_size": 16}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.window.timer.stop()
        self.view = self.window.view
        self.view.begin_edit(self.first, cursor=0)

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

    def visible_positions(self):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        layout = editor._layout()
        origin = editor._text_origin(layout)
        column = layout.position_location(editor.cursorPosition())[0]
        return [pos for pos in layout.boundaries if layout.position_location(pos)[0] == column
                and editor.rect().contains(layout.caret(pos).translated(origin))]

    def assert_caret_visible(self):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        self.assertTrue(editor.rect().contains(editor.caret_rect()), editor.caret_rect())
        self.assertEqual(editor.inputMethodQuery(Qt.ImCursorRectangle).toRect(), editor.caret_rect())

    def test_only_outward_arrow_at_visible_edge_scrolls_current_item(self):
        editor = self.view.title_edit
        initial_geometry = editor.geometry()
        other_frame = self.view.field_rects(1)
        before = self.outline.nodes[self.first].text
        # Reach the last visible insertion position without any scrolling.
        last_visible = max(self.visible_positions())
        for _ in range(last_visible):
            self.key(Qt.Key_Down)
            self.assertEqual(self.view.item_scroll(), 0)
        self.assertEqual(editor.cursorPosition(), last_visible)
        self.key(Qt.Key_Down)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertEqual(editor.cursorPosition(), last_visible + 1)
        self.assertEqual(editor.geometry(), initial_geometry)
        self.assertEqual(self.view.field_rects(1), other_frame)
        self.assertEqual(self.view.verticalScrollBar().value(), 0)
        self.assertEqual(self.view.item_scroll(self.second, "text"), 0)
        self.assertEqual(self.outline.nodes[self.first].text, before)
        self.assert_caret_visible()
        offset = self.view.item_scroll()
        self.key(Qt.Key_Up)  # Inward arrow is ordinary caret movement.
        self.assertEqual(self.view.item_scroll(), offset)

    def test_up_at_visible_start_reveals_only_hidden_part(self):
        editor = self.view.title_edit
        editor.setCursorPosition(100)
        self.assertGreater(self.view.item_scroll(), 0)
        first_visible = min(self.visible_positions())
        editor.setCursorPosition(first_visible)
        offset = self.view.item_scroll()
        self.key(Qt.Key_Up)
        self.assertLess(self.view.item_scroll(), offset)
        self.assertEqual(editor.cursorPosition(), first_visible - 1)
        self.assertEqual(self.view.verticalScrollBar().value(), 0)
        self.assert_caret_visible()

    def test_short_item_does_not_scroll_even_when_neighbor_overflows(self):
        self.outline.nodes[self.first].text = "短文"
        self.view.rebuild(self.first, cursor=0)
        for key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Down, Qt.Key_Down):
            self.key(key)
            self.assertEqual(self.view.item_scroll(), 0)
            self.assertEqual(self.view.verticalScrollBar().value(), 0)
        self.assertEqual(self.view.title_edit.cursorPosition(), 2)

    def test_item_revisit_restores_caret_and_scroll_without_moving_other_frame(self):
        editor = self.view.title_edit
        editor.setCursorPosition(150)
        offset = self.view.item_scroll()
        frame = self.view.field_rects(0)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.view.item_scroll(), 0)
        self.assertEqual(self.view.field_rects(0), frame)
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.view.title_edit.cursorPosition(), 150)
        self.assertEqual(self.view.item_scroll(), offset)
        self.assert_caret_visible()

    def test_title_and_note_offsets_are_independent_and_survive_switch(self):
        self.outline.nodes[self.first].note = "補足😀" * 100
        self.view.rebuild(self.first, cursor=100)
        title_offset = self.view.item_scroll()
        self.view.begin_edit(self.first, "note", cursor=0)
        self.assertEqual(self.view.item_scroll(), 0)
        self.assertEqual(self.view.item_scroll(self.first, "text"), title_offset)
        editor = self.view.note_edit
        editor.setCursorPosition(max(self.visible_positions()))
        self.key(Qt.Key_Down)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertEqual(self.view.item_scroll(self.first, "text"), title_offset)
        self.view.begin_edit(self.first, "text")
        self.assertEqual(self.view.title_edit.cursorPosition(), 100)
        self.assertEqual(self.view.item_scroll(), title_offset)

    def test_shortening_clamps_item_offset_and_keeps_frame_fixed(self):
        editor = self.view.title_edit
        editor.setCursorPosition(250)
        geometry = editor.geometry()
        editor.selectAll()
        editor.insert("短文")
        self.app.processEvents()
        self.assertEqual(self.view.item_scroll(), 0)
        self.assertEqual(editor.geometry(), geometry)
        self.assert_caret_visible()

    def tab_jump(self, key):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        QTest.keyClick(editor, key)
        QTest.keyRelease(editor, Qt.Key_Tab)
        self.app.processEvents()

    def marker_keys(self):
        return {marker.key for marker in self.view._overflow_indicators if not marker.isHidden()}

    def test_single_parent_marker_toggles_children_without_zooming(self):
        self.make_staircase(3)
        self.view.begin_edit("0", cursor=0)
        title = self.view.field_rects(0)[0]
        center = int(title.right() - self.view.title_layouts["0"].column_width / 2 - 4)
        point = QPoint(center, title.top() - 14)
        self.assertEqual(len(self.view.rows), 3)
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=point)
        self.app.processEvents()
        self.assertTrue(self.outline.nodes["0"].collapsed)
        self.assertEqual(len(self.view.rows), 1)
        self.assertIsNone(self.outline.focus_id)
        self.assertNotIn((None, None, "left"), self.marker_keys())
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=point)
        self.app.processEvents()
        self.assertFalse(self.outline.nodes["0"].collapsed)
        self.assertEqual(len(self.view.rows), 3)
        self.assertIsNone(self.outline.focus_id)
        leaf = self.view.field_rects(2)[0]
        point = QPoint(int(leaf.right() - self.view.title_layouts["2"].column_width / 2 - 4), leaf.top() - 14)
        QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=point)
        self.app.processEvents()
        self.assertEqual(self.outline.focus_id, "2")

    def test_overflow_hints_follow_top_middle_bottom_and_disappear_after_shortening(self):
        frame = self.view.field_rects(0)
        before = self.outline.to_dict()
        self.assertIn((self.first, "text", "down"), self.marker_keys())
        self.assertNotIn((self.first, "text", "up"), self.marker_keys())
        self.view.title_edit.setCursorPosition(100)
        self.assertIn((self.first, "text", "up"), self.marker_keys())
        self.assertIn((self.first, "text", "down"), self.marker_keys())
        self.tab_jump(Qt.Key_Down)
        self.assertIn((self.first, "text", "up"), self.marker_keys())
        self.assertNotIn((self.first, "text", "down"), self.marker_keys())
        self.tab_jump(Qt.Key_Up)
        self.assertNotIn((self.first, "text", "up"), self.marker_keys())
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(self.view.field_rects(0), frame)
        self.view.title_edit.selectAll()
        self.view.title_edit.insert("短文")
        self.app.processEvents()
        self.assertFalse(any(key[0] == self.first for key in self.marker_keys()))
        self.assertIn((self.second, "text", "down"), self.marker_keys())

    def test_note_hints_are_independent_and_empty_note_placeholder_has_no_hint(self):
        self.outline.nodes[self.first].text = "短文"
        self.outline.nodes[self.first].note = "補足" * 100
        self.view.rebuild(self.first, cursor=0)
        self.assertIn((self.first, "note", "down"), self.marker_keys())
        self.assertFalse(any(key[:2] == (self.first, "text") for key in self.marker_keys()))
        self.view.begin_edit(self.first, "note", cursor=0)
        self.tab_jump(Qt.Key_Down)
        self.assertIn((self.first, "note", "up"), self.marker_keys())
        self.assertNotIn((self.first, "note", "down"), self.marker_keys())
        self.view.note_edit.selectAll()
        self.view.note_edit.insert("")
        self.app.processEvents()
        self.assertFalse(any(key[0] == self.first for key in self.marker_keys()))

    def test_page_hints_show_both_directions_only_when_items_remain(self):
        self.make_siblings(30)
        self.assertIn((None, None, "left"), self.marker_keys())
        self.assertNotIn((None, None, "right"), self.marker_keys())
        self.tab_jump(Qt.Key_Left)
        self.assertIn((None, None, "left"), self.marker_keys())
        self.assertIn((None, None, "right"), self.marker_keys())
        for _ in range(30):
            self.tab_jump(Qt.Key_Left)
        self.assertNotIn((None, None, "left"), self.marker_keys())
        self.assertIn((None, None, "right"), self.marker_keys())
        for _ in range(30):
            self.tab_jump(Qt.Key_Right)
        self.assertIn((None, None, "left"), self.marker_keys())
        self.assertNotIn((None, None, "right"), self.marker_keys())

    def test_single_wide_item_and_note_show_horizontal_continuation(self):
        self.outline.nodes.pop(self.second)
        self.outline.roots.remove(self.second)
        for field in ("text", "note"):
            with self.subTest(field=field):
                node = self.outline.nodes[self.first]
                node.text, node.note = "本文", ""
                setattr(node, field, "あいう\n" * 50)
                self.view.rebuild(self.first, field=field, cursor=0)
                self.assertIn((None, None, "left"), self.marker_keys())
                self.assertNotIn((None, None, "right"), self.marker_keys())
                self.key(Qt.Key_Left, Qt.ShiftModifier)
                self.assertIn((None, None, "left"), self.marker_keys())
                self.assertIn((None, None, "right"), self.marker_keys())
                self.assertFalse(any(key[-1] in ("up", "down") for key in self.marker_keys()))

    def test_wrapping_changes_vertical_hint_to_horizontal_and_resize_clears_it(self):
        self.outline.nodes.pop(self.second)
        self.outline.roots.remove(self.second)
        self.view.rebuild(self.first, cursor=0)
        self.assertIn((self.first, "text", "down"), self.marker_keys())
        self.window.set_wrap_lines(True)
        self.view = self.window.view
        self.view.begin_edit(self.first, cursor=0)
        self.app.processEvents()
        self.assertFalse(any(key[-1] in ("up", "down") for key in self.marker_keys()))
        self.assertIn((None, None, "left"), self.marker_keys())
        self.window.resize(1800, 1000)
        self.app.processEvents()
        self.assertFalse(self.marker_keys())

    def test_hints_follow_preedit_cancel_theme_and_do_not_take_input_focus(self):
        self.outline.nodes[self.first].text = "短文"
        self.outline.nodes[self.second].text = "短文"
        self.view.rebuild(self.first, cursor=2)
        editor = self.view.title_edit
        original = self.outline.nodes[self.first].text
        self.assertFalse(self.marker_keys())
        self.app.sendEvent(editor, QInputMethodEvent("か" * 40, []))
        # Following the preedit caret reveals its end and hides the beginning.
        self.assertIn((self.first, "text", "up"), self.marker_keys())
        self.assertEqual(self.outline.nodes[self.first].text, original)
        for theme in ("black", "green", "blue"):
            self.window.set_theme(theme)
            self.app.processEvents()
            for marker in self.view._overflow_indicators:
                if marker.isHidden():
                    continue
                self.assertEqual(marker.style[1], self.window.colors["muted"])
                self.assertEqual(marker.grab().toImage().pixelColor(0, 0).name(), marker.style[2])
                self.assertTrue(marker.testAttribute(Qt.WA_TransparentForMouseEvents))
                self.assertEqual(marker.focusPolicy(), Qt.NoFocus)
                self.assertTrue(self.view.viewport().rect().contains(marker.geometry()))
            self.assertTrue(editor.hasFocus())
        self.app.sendEvent(editor, QInputMethodEvent())
        self.app.processEvents()
        self.assertFalse(self.marker_keys())
        self.assertEqual(self.outline.nodes[self.first].text, original)

    def test_tab_arrows_show_item_edges_without_indenting_or_changing_other_item(self):
        self.view.begin_edit(self.second, cursor=100)
        frame = self.view.field_rects(0)
        before = self.outline.to_dict()
        self.tab_jump(Qt.Key_Down)
        self.assertEqual(self.view.title_edit.cursorPosition(), 300)
        self.assertEqual(self.view.item_scroll(), self.view.item_scroll_maximum())
        self.assert_caret_visible()
        self.tab_jump(Qt.Key_Up)
        self.assertEqual(self.view.title_edit.cursorPosition(), 0)
        self.assertEqual(self.view.item_scroll(), 0)
        self.assertEqual(self.view.field_rects(0), frame)
        self.assertEqual(self.outline.to_dict(), before)
        self.assert_caret_visible()

    def test_tab_alone_still_indents_on_release_and_shift_tab_outdents(self):
        self.view.begin_edit(self.second, cursor=0)
        editor = self.view.title_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        self.assertIsNone(self.outline.nodes[self.second].parent)
        QTest.keyRelease(editor, Qt.Key_Tab)
        self.assertEqual(self.outline.nodes[self.second].parent, self.first)
        self.key(Qt.Key_Backtab, Qt.ShiftModifier)
        self.assertIsNone(self.outline.nodes[self.second].parent)

    def test_tab_chord_works_in_note_with_utf16_text(self):
        note = "補足😀か\u3099" * 100
        self.outline.nodes[self.second].note = note
        self.view.rebuild(self.second, field="note", cursor=0)
        self.tab_jump(Qt.Key_Down)
        self.assertEqual(self.view.note_edit.cursorPosition(), len(note.encode("utf-16-le")) // 2)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertIsNone(self.outline.nodes[self.second].parent)
        self.assert_caret_visible()
        self.tab_jump(Qt.Key_Up)
        self.assertEqual(self.view.note_edit.cursorPosition(), 0)
        self.assertEqual(self.view.item_scroll(), 0)

    def test_tab_focus_loss_or_ime_does_not_indent(self):
        self.view.begin_edit(self.second, cursor=0)
        editor = self.view.title_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        self.app.sendEvent(editor, QFocusEvent(QEvent.FocusOut))
        QTest.keyRelease(editor, Qt.Key_Tab)
        self.assertIsNone(self.outline.nodes[self.second].parent)
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        position = editor.cursorPosition()
        self.tab_jump(Qt.Key_Down)
        self.assertEqual(editor.cursorPosition(), position)
        self.assertIsNone(self.outline.nodes[self.second].parent)

    def test_tab_autorepeat_does_not_repeat_indent_after_chord(self):
        self.view.begin_edit(self.second, cursor=0)
        editor = self.view.title_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        self.key(Qt.Key_Down)
        for event_type in (QEvent.KeyRelease, QEvent.KeyPress):
            self.app.sendEvent(editor, QKeyEvent(event_type, Qt.Key_Tab, Qt.NoModifier, "", True))
        self.key(Qt.Key_Up)
        QTest.keyRelease(editor, Qt.Key_Tab)
        self.assertIsNone(self.outline.nodes[self.second].parent)
        self.assertEqual(editor.cursorPosition(), 0)

    def test_menu_item_jump_uses_same_behavior(self):
        actions = self.window.vertical_navigation_menu.actions()
        next(action for action in actions if "項目の末尾" in action.text()).trigger()
        self.assertEqual(self.view.title_edit.cursorPosition(), 300)
        self.assertEqual(self.view.item_scroll(), self.view.item_scroll_maximum())
        next(action for action in actions if "項目の先頭" in action.text()).trigger()
        self.assertEqual(self.view.title_edit.cursorPosition(), 0)
        self.assertEqual(self.view.item_scroll(), 0)

    def test_grapheme_scrolling_never_splits_emoji_or_combining_sequence(self):
        self.outline.nodes[self.first].text = "😀か\u3099👩\u200d💻" * 30
        self.view.rebuild(self.first, cursor=0)
        editor = self.view.title_edit
        boundaries = set(editor._layout().boundaries)
        for _ in range(40):
            self.key(Qt.Key_Down)
            self.assertIn(editor.cursorPosition(), boundaries)
            self.assert_caret_visible()
        self.assertGreater(self.view.item_scroll(), 0)

    def make_staircase(self, count=30):
        self.outline.nodes = {}
        for i in range(count):
            node = Node(str(i), "段落" + str(i), parent=str(i - 1) if i else None)
            if i < count - 1:
                node.children = [str(i + 1)]
            self.outline.nodes[node.id] = node
        self.outline.roots = ["0"]
        self.outline.selected_id = "0"
        self.view.rebuild("0", cursor=0)
        self.app.processEvents()

    def make_siblings(self, count=30):
        self.outline.nodes = {str(i): Node(str(i), "項目" + str(i)) for i in range(count)}
        self.outline.roots = list(self.outline.nodes)
        self.outline.selected_id = "0"
        self.view.rebuild("0", cursor=0)
        self.app.processEvents()

    def test_left_at_last_item_hides_one_rightmost_item_per_press(self):
        self.make_staircase(3)
        self.view.begin_edit("2", cursor=1)
        before = self.outline.to_dict()
        self.window.dirty = False
        for anchor in (1, 2, 2):
            self.key(Qt.Key_Left)
            self.assertEqual(self.view.edit_id, "2")
            self.assertEqual(self.view.title_edit.cursorPosition(), 1)
            self.assertEqual(self.view.horizontalScrollBar().value(), self.view.offsets[anchor] - 16)
            self.assertEqual(self.view.field_rects(anchor)[0].top(), 48)
            self.assertGreaterEqual(self.view.field_rects(anchor - 1)[0].left(), self.view.viewport().width())
            self.assert_caret_visible()
            self.assertEqual(self.outline.to_dict(), before)
            self.assertFalse(self.window.dirty)
        self.view.title_edit.insert("追記")
        self.assertEqual(self.outline.nodes["2"].text, "段追記落2")

    def test_left_at_last_item_moves_through_its_columns_before_panning(self):
        self.make_staircase(3)
        self.outline.nodes["2"].text = "甲乙\n丙丁"
        self.view.rebuild("2", cursor=1)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.title_edit.cursorPosition(), 4)
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.title_edit.cursorPosition(), 4)
        self.assertEqual(self.view.horizontalScrollBar().value(), self.view.offsets[1] - 16)
        self.assert_caret_visible()

    def test_left_at_last_item_removes_whole_leading_item_including_note(self):
        self.make_staircase(3)
        self.outline.nodes["0"].text = "甲\n乙\n丙"
        self.outline.nodes["0"].note = "注\n記"
        self.view.rebuild("2", cursor=1)
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)
        before = self.outline.to_dict()
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.horizontalScrollBar().value(), self.view.offsets[1] - 16)
        self.assertGreaterEqual(self.view.field_rects(0)[1].left(), self.view.viewport().width())
        self.assertEqual(self.view.field_rects(1)[0].top(), 48)
        self.assertEqual(self.outline.to_dict(), before)

    def test_left_at_last_item_skips_folded_children(self):
        self.make_staircase(3)
        self.outline.nodes["0"].children = ["1"]
        self.outline.nodes["0"].collapsed = True
        self.outline.nodes["1"].children = []
        self.outline.nodes["2"].parent = None
        self.outline.roots = ["0", "2"]
        self.view.rebuild("2", cursor=1)
        before = self.outline.to_dict()
        self.key(Qt.Key_Left)
        self.assertEqual([node_id for node_id, _ in self.view.rows], ["0", "2"])
        self.assertEqual(self.view.field_rects(1)[0].right(), self.view.viewport().width() - 25)
        self.assertEqual(self.view.edit_id, "2")
        self.assertEqual(self.outline.to_dict(), before)

    def test_left_at_last_item_reflows_wrapped_text_without_moving_caret(self):
        self.make_staircase(3)
        self.outline.nodes["2"].text = "長い文章" * 12
        self.window.set_wrap_lines(True)
        self.view.rebuild("2", cursor=48)
        before = self.outline.to_dict()
        old_height = self.view.field_rects(2)[0].height()
        for anchor in (1, 2):
            self.key(Qt.Key_Left)
            self.assertEqual(self.view.title_edit.cursorPosition(), 48)
            self.assertEqual(self.view.horizontalScrollBar().value(), self.view.offsets[anchor] - 16)
            self.assertEqual(self.view.field_rects(anchor)[0].top(), 48)
            self.assert_caret_visible()
        self.assertGreater(self.view.field_rects(2)[0].height(), old_height)
        self.assertEqual(self.outline.to_dict(), before)

    def test_left_at_last_item_preserves_selection_and_ime_handling(self):
        self.make_staircase(3)
        self.view.begin_edit("2", cursor=0)
        editor = self.view.title_edit
        editor.setSelection(0, 2)
        self.key(Qt.Key_Left)
        self.assertFalse(editor.hasSelectedText())
        self.assertEqual(editor.cursorPosition(), 2)
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        self.key(Qt.Key_Left)
        self.assertEqual(editor.preedit, "へんかん")
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)

    def test_left_at_last_item_stops_when_it_is_already_the_only_item(self):
        self.make_staircase(1)
        before = self.outline.to_dict()
        for _ in range(4):
            self.key(Qt.Key_Left)
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)
        self.assertEqual(self.outline.to_dict(), before)
        self.assert_caret_visible()

    def test_left_at_last_item_allows_right_to_return_to_hidden_items(self):
        self.make_staircase(3)
        self.view.begin_edit("2", cursor=1)
        self.key(Qt.Key_Left)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.field_rects(2)[0].top(), 48)
        for target in ("1", "0"):
            self.key(Qt.Key_Right)
            self.assertEqual(self.view.edit_id, target)
            self.assert_caret_visible()
            self.assert_rightmost_step_at_top()

    def test_left_at_last_item_steps_from_an_already_scrolled_deep_view(self):
        for width, size in ((640, 16), (1000, 24)):
            with self.subTest(width=width, font=size):
                self.window.resize(width, 480)
                self.window.set_font_size(size)
                self.make_staircase(25)
                self.view.begin_edit("24", cursor=1)
                before = self.outline.to_dict()
                leading = next(row for row in self.view.visible_row_indices()
                               if self.view.field_rects(row)[0].left() < self.view.viewport().width()
                               and self.view.field_rects(row)[0].right() >= 0)
                self.assertGreater(leading, 0)
                for anchor in range(leading + 1, 25):
                    self.key(Qt.Key_Left)
                    self.assertEqual(self.view.horizontalScrollBar().value(), self.view.offsets[anchor] - 16)
                    self.assertGreaterEqual(self.view.field_rects(anchor - 1)[0].left(), self.view.viewport().width())
                    self.assertEqual(self.view.field_rects(anchor)[0].top(), 48)
                    self.assertEqual(self.view.title_edit.cursorPosition(), 1)
                    self.assert_caret_visible()
                self.assertEqual(self.outline.to_dict(), before)

    def test_left_at_last_item_keeps_unicode_cursor_and_local_scroll_valid(self):
        self.make_staircase(3)
        self.outline.nodes["2"].text = "あ😀か\u3099" * 40
        self.view.rebuild("2", cursor=160)
        before = self.outline.to_dict()
        position = self.view.title_edit.cursorPosition()
        self.assertGreater(self.view.item_scroll(), 0)
        for anchor in (1, 2):
            self.key(Qt.Key_Left)
            self.assertEqual(self.view.title_edit.cursorPosition(), position)
            self.assertEqual(self.view.field_rects(anchor)[0].top(), 48)
            self.assertLessEqual(self.view.item_scroll(), self.view.item_scroll_maximum())
            self.assert_caret_visible()
        self.assertEqual(self.outline.to_dict(), before)

    def test_opening_a_deep_selection_keeps_parent_child_steps(self):
        self.make_staircase(12)
        self.outline.selected_id = "7"
        reopened = MainWindow(Outline.from_dict(self.outline.to_dict()), AtomicStore(Path(self.temp.name) / "reopened.json"))
        reopened.resize(800, 440)
        reopened.show()
        self.app.processEvents()
        try:
            view = reopened.view
            for i in range(1, 8):
                self.assertEqual(view.field_rects(i)[0].top() - view.field_rects(i - 1)[0].top(), view.indent)
            self.assertEqual(view.edit_id, "7")
            self.assertTrue(view.title_edit.rect().contains(view.title_edit.caret_rect()))
        finally:
            reopened.timer.stop()
            reopened.dirty = False
            reopened.close()
            reopened.deleteLater()
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_plain_movement_preserves_steps_until_horizontal_following_is_needed(self):
        self.make_staircase(20)
        changed = False
        for i in range(1, 13):
            self.key(Qt.Key_Left)
            self.assertEqual(self.view.edit_id, str(i))
            if self.view.horizontalScrollBar().value() == 0:
                self.assertEqual(self.view.field_rects(i)[0].top(), 48 + i * self.view.indent)
            else:
                self.assert_rightmost_step_at_top()
                changed |= self.view._stair_base_depth > 0
            self.assert_caret_visible()
        self.assertTrue(changed)

    def assert_rightmost_step_at_top(self):
        for row in self.view.visible_row_indices():
            node_id, _ = self.view.rows[row]
            title, note = self.view.field_rects(row)
            left = note.left() if self.outline.nodes[node_id].note else title.left()
            if left < self.view.viewport().width() and title.right() >= 0:
                self.assertEqual(title.top(), 48)
                return
        self.fail("No rightmost visible item")

    def test_automatic_rebase_keeps_editing_target_and_structure_while_creating_items(self):
        self.make_staircase(1)
        for i in range(18):
            current = self.view.edit_id
            self.view.title_edit.setCursorPosition(len(self.outline.nodes[current].text))
            self.key(Qt.Key_Return)
            new_id = self.view.edit_id
            self.assertNotEqual(new_id, current)
            self.assertEqual(self.outline.nodes[new_id].parent, current)
            self.view.title_edit.insert("追加文章")
            self.app.processEvents()
            self.assertEqual(self.outline.nodes[new_id].text, "追加文章")
            self.assertEqual(self.view.edit_id, new_id)
            if self.view.horizontalScrollBar().value():
                self.assert_rightmost_step_at_top()
            self.assert_caret_visible()

    def test_automatic_rebase_reflows_wrapped_text_without_losing_cursor(self):
        self.make_staircase(15)
        for node in self.outline.nodes.values():
            node.text = "文章😀" * 35
        self.view.rebuild("0", cursor=0)
        self.window.set_wrap_lines(True)
        self.view = self.window.view
        before = self.outline.to_dict()["nodes"]
        for i in range(1, 12):
            self.view.begin_edit(str(i), cursor=0)
            self.assertEqual(self.view.edit_id, str(i))
            self.assertEqual(self.view.title_edit.cursorPosition(), 0)
            self.assert_rightmost_step_at_top()
            self.assert_caret_visible()
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_tab_indents_page_anchor_visibly_and_undo_redo_restore_the_step(self):
        self.make_siblings()
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        selected = self.view.edit_id
        self.assertGreater(int(selected), 1)
        top = self.view.field_rects(self.view.row_lookup[selected])[0].top()
        self.key(Qt.Key_Tab)
        self.assertEqual(self.outline.nodes[selected].parent, str(int(selected) - 1))
        self.assertEqual(self.view.field_rects(self.view.row_lookup[selected])[0].top(), top + self.view.indent)
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertIsNone(self.outline.nodes[selected].parent)
        self.assertEqual(self.view.field_rects(self.view.row_lookup[selected])[0].top(), top)
        self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.view.field_rects(self.view.row_lookup[selected])[0].top(), top + self.view.indent)
        self.assert_caret_visible()

    def test_tab_left_right_step_one_item_without_changing_the_hierarchy(self):
        self.make_siblings()
        before = self.outline.to_dict()
        self.tab_jump(Qt.Key_Left)
        selected = int(self.view.edit_id)
        self.assertEqual(selected, 1)
        self.assertEqual(self.view.field_rects(self.view.row_lookup[self.view.edit_id])[0].top(), 48)
        self.assertEqual(self.outline.to_dict()["nodes"], before["nodes"])
        self.assertEqual(self.outline.roots, before["roots"])
        self.tab_jump(Qt.Key_Right)
        self.assertEqual(int(self.view.edit_id), 0)
        self.assertEqual(self.outline.to_dict()["nodes"], before["nodes"])
        self.assertTrue(self.view.title_edit.hasFocus())
        self.assert_caret_visible()

    def test_held_tab_steps_once_per_arrow_and_never_indents(self):
        self.make_siblings(45)
        before = self.outline.to_dict()["nodes"]
        editor = self.view.title_edit
        QTest.keyPress(editor, Qt.Key_Tab)
        self.key(Qt.Key_Left)
        first_page = int(self.view.edit_id)
        self.assertEqual(first_page, 1)
        self.key(Qt.Key_Left)
        second_page = int(self.view.edit_id)
        self.assertEqual(second_page, first_page + 1)
        self.key(Qt.Key_Right)
        self.assertEqual(int(self.view.edit_id), second_page - 1)
        QTest.keyRelease(self.view.title_edit, Qt.Key_Tab)
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_tab_step_uses_selected_item_at_every_window_width_and_depth(self):
        self.make_staircase(20)
        before = self.outline.to_dict()["nodes"]
        for width, size in ((640, 16), (1000, 24)):
            self.window.resize(width, 480)
            self.window.set_font_size(size)
            self.app.processEvents()
            self.view.begin_edit("3", cursor=0)
            for key, target in ((Qt.Key_Left, "4"), (Qt.Key_Left, "5"), (Qt.Key_Right, "4")):
                self.tab_jump(key)
                self.assertEqual(self.view.edit_id, target)
                frame = self.view.field_rects(self.view.row_lookup[target])[0]
                self.assertEqual(frame.top(), 48)
                self.assertEqual(frame.right(), self.view.viewport().width() - 25)
                self.assertEqual(self.view.horizontalScrollBar().value(), self.view.offsets[int(target)] - 16)
                self.assertEqual(self.view.field_rects(int(target) + 1)[0].top(), 48 + self.view.indent)
                self.assert_caret_visible()
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_tab_step_skips_folded_children_and_stops_at_document_ends(self):
        self.make_siblings(4)
        self.outline.nodes["child"] = Node("child", "隠れた子", parent="1")
        self.outline.nodes["1"].children = ["child"]
        self.outline.nodes["1"].collapsed = True
        self.view.rebuild("0", cursor=0)
        before = self.outline.to_dict()["nodes"]
        for key, expected in ((Qt.Key_Right, "0"), (Qt.Key_Left, "1"),
                              (Qt.Key_Left, "2"), (Qt.Key_Left, "3"),
                              (Qt.Key_Left, "3"), (Qt.Key_Right, "2"),
                              (Qt.Key_Right, "1"), (Qt.Key_Right, "0")):
            self.tab_jump(key)
            self.assertEqual(self.view.edit_id, expected)
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_tab_step_leaves_wide_text_and_note_for_exactly_the_neighbor(self):
        self.make_siblings(4)
        for field in ("text", "note"):
            for wrap in (False, True):
                with self.subTest(field=field, wrap=wrap):
                    setattr(self.outline.nodes["1"], field, "長い文章\n" * 80)
                    self.window.set_wrap_lines(wrap)
                    self.view = self.window.view
                    self.view.rebuild("1", field=field, cursor=90)
                    before = self.outline.to_dict()["nodes"]
                    self.tab_jump(Qt.Key_Left)
                    self.assertEqual(self.view.edit_id, "2")
                    self.assertEqual(self.view.edit_field, "text")
                    self.tab_jump(Qt.Key_Right)
                    self.assertEqual(self.view.edit_id, "1")
                    self.assertEqual(self.view.field_rects(1)[0].right(), self.view.viewport().width() - 25)
                    self.assertEqual(self.outline.to_dict()["nodes"], before)
                    self.assert_caret_visible()

    def test_one_item_menu_moves_and_edits_only_the_adjacent_item(self):
        self.make_staircase(12)
        actions = self.window.vertical_navigation_menu.actions()
        next(action for action in actions if "左へ1項目" in action.text()).trigger()
        self.assertEqual(self.view.edit_id, "1")
        self.view.title_edit.insert("追記")
        self.assertTrue(self.outline.nodes["1"].text.startswith("追記"))
        self.assertEqual(self.outline.nodes["0"].text, "段落0")
        next(action for action in actions if "右へ1項目" in action.text()).trigger()
        self.assertEqual(self.view.edit_id, "0")

    def test_tab_horizontal_page_keys_leave_ime_composition_intact(self):
        self.make_siblings()
        editor = self.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        before = self.outline.to_dict()
        self.tab_jump(Qt.Key_Left)
        self.tab_jump(Qt.Key_Right)
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(editor.preedit, "へんかん")

    def test_shift_left_reanchors_page_and_moves_actual_input_target(self):
        self.make_staircase()
        structure = [(node.id, node.parent, list(node.children)) for node in self.outline.nodes.values()]
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        selected = self.view.edit_id
        self.assertNotEqual(selected, "0")
        row = self.view.row_lookup[selected]
        frame = self.view.field_rects(row)[0]
        self.assertEqual(frame.top(), 48)
        self.assertGreater(frame.right(), self.view.viewport().width() - 40)
        self.assertLessEqual(frame.right(), self.view.viewport().width())
        self.assertTrue(self.view.title_edit.hasFocus())
        self.view.title_edit.insert("追記")
        self.assertTrue(self.outline.nodes[selected].text.startswith("追記"))
        self.assertEqual(structure, [(node.id, node.parent, list(node.children)) for node in self.outline.nodes.values()])
        self.assert_caret_visible()
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.assertLess(int(self.view.edit_id), int(selected))
        self.assertEqual(self.view.field_rects(self.view.row_lookup[self.view.edit_id])[0].top(), 48)

    def test_page_keys_stop_at_ends_and_do_not_create_items(self):
        self.make_staircase(15)
        for _ in range(10):
            self.key(Qt.Key_Left, Qt.ShiftModifier)
        self.assertEqual(self.view.edit_id, "14")
        position = self.view.horizontalScrollBar().value()
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        self.assertEqual(self.view.horizontalScrollBar().value(), position)
        for _ in range(10):
            self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.assertEqual(self.view.edit_id, "0")
        self.assertEqual(len(self.outline.nodes), 15)

    def test_wide_item_pages_through_columns_before_next_item(self):
        self.outline.nodes[self.first].text = "\n".join(["列" * 3] * 80)
        self.view.rebuild(self.first, cursor=0)
        original = self.outline.nodes[self.first].text
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        self.assertEqual(self.view.edit_id, self.first)
        first_column = self.view.title_edit._layout().position_location(self.view.title_edit.cursorPosition())[0]
        self.assertGreater(first_column, 0)
        self.assert_caret_visible()
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        self.assertGreater(self.view.title_edit._layout().position_location(self.view.title_edit.cursorPosition())[0], first_column)
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.outline.nodes[self.first].text, original)
        self.assert_caret_visible()
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.assertEqual(self.view.title_edit._layout().position_location(self.view.title_edit.cursorPosition())[0], 0)
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)

    def test_wide_note_can_be_paged_without_snapping_back_to_title(self):
        self.outline.nodes[self.first].text = "本文"
        self.outline.nodes[self.first].note = "\n".join(["補足" * 2] * 80)
        self.view.rebuild(self.first, cursor=0)
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        first_offset = self.view.horizontalScrollBar().value()
        self.assertGreater(first_offset, 500)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.view.edit_field, "note")
        self.assert_caret_visible()
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        self.assertGreater(self.view.horizontalScrollBar().value(), first_offset)
        self.assert_caret_visible()
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.assertEqual(self.view.edit_field, "text")
        self.assertEqual(self.view.horizontalScrollBar().value(), 0)

    def test_page_rebase_reflows_wrapped_deep_items_and_clamps_local_offsets(self):
        self.make_staircase(25)
        for node in self.outline.nodes.values():
            node.text = "長い文章" * 30
        self.view.rebuild("0", cursor=30)
        self.window.set_wrap_lines(True)
        self.view = self.window.view
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        row = self.view.row_lookup[self.view.edit_id]
        self.assertEqual(self.view.field_rects(row)[0].top(), 48)
        self.assertEqual(self.view.item_scroll(), 0)
        self.assertEqual(self.view.title_edit._layout().wrap_height, self.view.field_rects(row)[0].height())
        self.assert_caret_visible()
        self.window.resize(720, 380)
        self.window.set_font_size(24)
        self.app.processEvents()
        self.assert_caret_visible()
        self.assertEqual(self.view.item_scroll(), 0)

    def test_shift_up_and_ctrl_shift_columns_select_text(self):
        self.outline.nodes[self.first].text = "あいう\nかきく"
        self.view.rebuild(self.first, cursor=1)
        self.key(Qt.Key_Left, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertTrue(self.view.title_edit.hasSelectedText())
        self.assertEqual(self.view.title_edit.selectedText(), "いう\nか")
        self.view.title_edit.setCursorPosition(2)
        self.key(Qt.Key_Up, Qt.ShiftModifier)
        self.assertEqual(self.view.title_edit.selectedText(), "い")

    def test_preedit_arrow_keys_do_not_page_or_scroll(self):
        editor = self.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("みかくてい", []))
        before = (self.view.edit_id, self.view.horizontalScrollBar().value(), self.view.item_scroll())
        for key, mods in ((Qt.Key_Down, Qt.NoModifier), (Qt.Key_Left, Qt.ShiftModifier), (Qt.Key_Right, Qt.ShiftModifier)):
            self.key(key, mods)
            self.assertEqual((self.view.edit_id, self.view.horizontalScrollBar().value(), self.view.item_scroll()), before)

    def test_return_to_shallow_ancestor_does_not_place_it_above_viewport(self):
        self.make_staircase(15)
        root = Node("last-root", "別の章")
        self.outline.nodes[root.id] = root
        self.outline.roots.append(root.id)
        self.view.rebuild("0", cursor=0)
        self.key(Qt.Key_Left, Qt.ShiftModifier)
        self.assertEqual(self.view.field_rects(self.view.row_lookup[root.id])[0].top(), 48)
        self.assertIsNone(root.parent)


if __name__ == "__main__":
    unittest.main()
