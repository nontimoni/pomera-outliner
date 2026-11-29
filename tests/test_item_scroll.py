"""Visible-edge scrolling and reanchored vertical pages, through real keys."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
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
