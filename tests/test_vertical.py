"""Vertical text and integration regression tests (Qt offscreen)."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QRectF, Qt
    from PyQt5.QtGui import QFont, QInputMethodEvent, QTextCharFormat
    from PyQt5.QtTest import QSignalSpy, QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Node, Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow, utf16_position
    from pomera.vertical import VerticalEditor, VerticalLayout


def units(text):
    return len(text.encode("utf-16-le")) // 2


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for vertical tests")
class VerticalEditorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.editor = VerticalEditor()
        font = QFont(self.app.font())
        font.setPointSize(18)
        self.editor.setFont(font)
        self.editor.resize(500, 160)
        self.editor.show()
        self.editor.setFocus()
        self.app.processEvents()

    def tearDown(self):
        self.editor.close()
        self.editor.deleteLater()
        self.app.processEvents()

    def key(self, key, modifiers=None):
        if modifiers is None:
            modifiers = Qt.NoModifier
        QTest.keyClick(self.editor, key, modifiers)
        self.app.processEvents()

    def test_idle_caret_stays_visible_until_navigation_or_ime_activity(self):
        self.addCleanup(self.app.setCursorFlashTime, self.app.cursorFlashTime())
        self.app.setCursorFlashTime(1000)
        editor = self.editor
        editor.insert("テスト")
        self.assertTrue(editor._blink.isActive())
        editor._blink.timeout.emit()
        self.assertFalse(editor._blink_visible)
        editor._blink_until = 0
        editor._blink.timeout.emit()
        self.assertFalse(editor._blink.isActive())
        self.assertTrue(editor._blink_visible)
        self.key(Qt.Key_Up)
        self.assertTrue(editor._blink.isActive())
        editor._blink_until = 0
        editor._blink.timeout.emit()
        self.assertFalse(editor._blink.isActive())
        self.assertTrue(editor._blink_visible)
        self.app.sendEvent(editor, QInputMethodEvent("あ", []))
        self.assertTrue(editor._blink.isActive())
        hidden = QInputMethodEvent.Attribute(QInputMethodEvent.Cursor, 1, 0, None)
        self.app.sendEvent(editor, QInputMethodEvent("あ", [hidden]))
        self.assertFalse(editor._blink.isActive())
        self.assertFalse(editor._preedit_cursor_visible)
        self.assertEqual(editor.text(), "テスト")

    def test_disabled_caret_flash_does_not_start_fastest_timer(self):
        self.addCleanup(self.app.setCursorFlashTime, self.app.cursorFlashTime())
        self.app.setCursorFlashTime(0)
        self.editor.insert("通常")
        self.assertFalse(self.editor._blink.isActive())
        self.assertTrue(self.editor._blink_visible)

    def test_characters_descend_without_wrapping_at_viewport_bottom(self):
        text = "あいうえおかきくけこさしすせそたちつてと"
        self.editor.setText(text)
        points = []
        for pos in range(len(text) + 1):
            self.editor.setCursorPosition(pos)
            points.append(self.editor.caret_rect().center())
        self.assertEqual(points[0].x(), points[1].x())
        self.assertGreater(points[1].y(), points[0].y())
        self.assertTrue(all(point.x() == points[0].x() for point in points))
        self.assertTrue(all(after.y() > before.y() for before, after in zip(points, points[1:])))
        self.assertGreater(points[-1].y(), self.editor.height())
        self.assertGreater(self.editor.needed_height(), points[-1].y())
        self.assertEqual(self.editor.text(), text)
        self.assertGreater(self.editor.needed_width(), 30)

    def test_only_explicit_newline_starts_a_column_to_the_left(self):
        text = "あ" * 100 + "\nい" * 2
        self.editor.setText(text)
        layout = self.editor._layout()
        self.assertEqual(layout.columns, 3)
        before = layout.caret(100)
        after = layout.caret(101)
        self.assertLess(after.x(), before.x())
        self.assertLess(after.y(), before.y())
        self.editor.setCursorPosition(101)
        self.key(Qt.Key_Right)
        self.assertEqual(self.editor.cursorPosition(), 0)

    def test_overflow_hints_ignore_padding_and_nonvisible_long_columns(self):
        layout = VerticalLayout("あ" * 100 + "\n短", self.editor.font())
        short = layout.glyphs[-1].rect
        visible = QRectF(short.left(), 0, short.width(), 150)
        self.assertEqual(layout.overflow_directions(visible), {"right"})
        self.assertEqual(layout.overflow_directions(layout.text_bounds), set())
        self.assertEqual(VerticalLayout("", self.editor.font()).overflow_directions(visible), set())

    def test_long_column_paints_only_visible_glyph_rows(self):
        layout = VerticalLayout("あ" * 20000, self.editor.font(), 80)
        visible = QRectF(0, layout.height / 2, layout.width, 160)
        glyphs = list(layout.glyphs_in_rect(visible))
        self.assertEqual(layout.columns, 1)
        self.assertGreater(len(glyphs), 0)
        self.assertLess(len(glyphs), 20)
        self.assertTrue(all(glyph.rect.intersects(visible) for glyph in glyphs))
        self.assertGreater(glyphs[0].start, 9000)

    def test_visual_selection_keeps_emoji_and_combining_cluster_whole(self):
        text = "前👩\u200d💻か\u3099後"
        self.editor.setText(text)
        self.editor.setCursorPosition(units("前"))
        self.key(Qt.Key_Down, Qt.ShiftModifier)
        self.assertEqual(self.editor.selectedText(), "👩\u200d💻")
        self.assertEqual(self.editor.cursorPosition(), units("前👩\u200d💻"))
        self.editor.setCursorPosition(units("前👩\u200d💻"))
        self.key(Qt.Key_Down, Qt.ShiftModifier)
        self.assertEqual(self.editor.selectedText(), "か\u3099")
        self.editor.cut()
        self.assertEqual(self.editor.text(), "前👩\u200d💻後")
        self.editor.paste()
        self.assertEqual(self.editor.text(), text)

    def test_preedit_does_not_modify_committed_text_then_commits(self):
        self.editor.setText("前後")
        self.editor.setCursorPosition(1)
        changed = QSignalSpy(self.editor.textEdited)
        fmt = QTextCharFormat()
        fmt.setFontUnderline(True)
        attributes = [
            QInputMethodEvent.Attribute(QInputMethodEvent.TextFormat, 0, 3, fmt),
            QInputMethodEvent.Attribute(QInputMethodEvent.Cursor, 2, 1, None),
        ]
        QApplication.sendEvent(self.editor, QInputMethodEvent("にほん", attributes))
        # The original event is gone when the next paint occurs; cached IME
        # attributes must still be safe to use for the composing text.
        self.app.processEvents()
        self.assertFalse(self.editor.grab().isNull())
        self.assertEqual(self.editor.text(), "前後")
        self.assertEqual(len(changed), 0)
        committed = QInputMethodEvent()
        committed.setCommitString("日本")
        QApplication.sendEvent(self.editor, committed)
        self.assertEqual(self.editor.text(), "前日本後")
        self.assertEqual(self.editor.cursorPosition(), 3)
        self.assertEqual(len(changed), 1)

    def test_ime_negative_replacement_and_cancel(self):
        self.editor.setText("abcd")
        self.editor.setCursorPosition(2)
        QApplication.sendEvent(self.editor, QInputMethodEvent("かな", []))
        replacement = QInputMethodEvent()
        replacement.setCommitString("字", -1, 2)
        QApplication.sendEvent(self.editor, replacement)
        self.assertEqual(self.editor.text(), "a字d")
        QApplication.sendEvent(self.editor, QInputMethodEvent("みかくてい", []))
        QApplication.sendEvent(self.editor, QInputMethodEvent())
        self.assertEqual(self.editor.text(), "a字d")

    def test_input_queries_use_consistent_utf16_positions(self):
        text = "第一行\n😀第二行"
        self.editor.setPlainText(text)
        position = units("第一行\n😀")
        self.editor.setCursorPosition(position)
        self.assertEqual(self.editor.inputMethodQuery(Qt.ImSurroundingText), text)
        self.assertEqual(self.editor.inputMethodQuery(Qt.ImCursorPosition), position)
        self.assertEqual(self.editor.inputMethodQuery(Qt.ImAnchorPosition), position)
        self.assertEqual(self.editor.inputMethodQuery(Qt.ImAbsolutePosition), position)
        rect = self.editor.inputMethodQuery(Qt.ImCursorRectangle)
        self.assertTrue(rect.isValid())
        self.assertEqual(rect.toRect(), self.editor.caret_rect())
        self.editor.setSelection(units("第一行\n"), units("😀第"))
        self.assertEqual(self.editor.inputMethodQuery(Qt.ImCurrentSelection), "😀第")
        self.assertEqual(self.editor.inputMethodQuery(Qt.ImAnchorPosition), units("第一行\n"))

    def test_font_and_resize_keep_text_cursor_and_selection(self):
        text = "「きゃー、そうだ。」（ＡＢＣ）… Hello 2026 👩\u200d💻"
        self.editor.setText(text)
        self.editor.setSelection(1, 5)
        before = (self.editor.text(), self.editor.cursorPosition(), self.editor.selectedText())
        font = self.editor.font()
        font.setPointSize(30)
        self.editor.setFont(font)
        self.editor.resize(700, 280)
        self.app.processEvents()
        self.assertEqual((self.editor.text(), self.editor.cursorPosition(), self.editor.selectedText()), before)
        self.assertEqual(self.editor.font().pointSize(), 30)
        self.assertTrue(self.editor.caret_rect().isValid())
        self.assertEqual(self.editor._layout().columns, 1)
        self.editor.resize(70, 50)
        self.app.processEvents()
        self.assertEqual(self.editor._layout().columns, 1)


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for vertical tests")
class VerticalOutlineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.roots[0]
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.window = MainWindow(self.outline, self.store)
        self.window.show()
        self.app.processEvents()
        self.window.set_writing_mode("vertical")
        self.app.processEvents()

    def tearDown(self):
        for editor in (self.window.view.title_edit, self.window.view.note_edit):
            QApplication.sendEvent(editor, QInputMethodEvent())
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def key(self, key, modifiers=None):
        if modifiers is None:
            modifiers = Qt.NoModifier
        view = self.window.view
        editor = view.title_edit if view.edit_field == "text" else view.note_edit
        QTest.keyClick(editor, key, modifiers)
        self.app.processEvents()

    def test_vertical_enter_indent_undo_and_hidden_branch(self):
        view = self.window.view
        view.title_edit.insert("前😀後")
        view.title_edit.setCursorPosition(utf16_position("前😀後", 2))
        self.key(Qt.Key_Return)
        second = self.window.view.edit_id
        self.assertEqual(self.outline.roots, [self.first, second])
        self.assertEqual(self.outline.nodes[self.first].text, "前😀")
        self.assertEqual(self.outline.nodes[second].text, "後")
        self.assertIsNone(self.outline.nodes[second].parent)
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertNotIn(second, self.outline.nodes)
        self.assertEqual(self.outline.nodes[self.first].text, "前😀後")
        self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertIsNone(self.outline.nodes[second].parent)
        self.key(Qt.Key_Tab)
        self.assertEqual(self.outline.nodes[second].parent, self.first)
        self.key(Qt.Key_Backtab, Qt.ShiftModifier)
        self.assertIsNone(self.outline.nodes[second].parent)
        self.key(Qt.Key_Tab)
        self.assertEqual(self.outline.nodes[second].parent, self.first)
        self.window.view.begin_edit(self.first)
        self.key(Qt.Key_F6)
        self.assertNotIn(second, self.window.view.row_lookup)
        self.key(Qt.Key_F6)
        self.assertIn(second, self.window.view.row_lookup)
        self.assertTrue(self.window.save())
        self.assertEqual(self.store.load().to_dict(), self.outline.to_dict())

    def test_vertical_note_and_preedit_enter_guard(self):
        editor = self.window.view.title_edit
        QApplication.sendEvent(editor, QInputMethodEvent("へんかん", []))
        self.assertTrue(self.window.view.composing)
        self.key(Qt.Key_Return)
        self.assertEqual(len(self.outline.nodes), 1)
        committed = QInputMethodEvent()
        committed.setCommitString("変換")
        QApplication.sendEvent(editor, committed)
        self.assertEqual(self.outline.nodes[self.first].text, "変換")
        self.window.note_action.trigger()
        self.assertEqual(self.window.view.edit_field, "note")
        self.window.view.note_edit.insert("補足\n二列目")
        self.assertEqual(self.outline.nodes[self.first].note, "補足\n二列目")
        self.key(Qt.Key_Escape)
        self.assertEqual(self.window.view.edit_field, "text")

    def assert_caret_visible(self, editor):
        view = self.window.view
        caret = editor.caret_rect().translated(editor.pos())
        self.assertTrue(view.viewport().rect().contains(caret), (caret, view.viewport().rect()))
        self.assertEqual(editor.inputMethodQuery(Qt.ImCursorRectangle).toRect(), editor.caret_rect())
        self.assertLessEqual(editor.height(), view.viewport().height())
        self.assertLessEqual(editor.width(), view.viewport().width())
        return caret

    def test_long_title_scrolls_down_and_keeps_editor_viewport_sized(self):
        view = self.window.view
        editor = view.title_edit
        editor.insert("あ" * 20000)
        self.app.processEvents()
        self.assertEqual(view.title_layouts[self.first].columns, 1)
        self.assertGreater(view.item_scroll(), 100000)
        self.assert_caret_visible(editor)
        self.assertEqual(editor.cursorPositionAt(editor.caret_rect().center()), editor.cursorPosition())
        editor.setCursorPosition(0)
        self.app.processEvents()
        self.assertLess(view.item_scroll(), 100)
        self.assert_caret_visible(editor)
        editor.setCursorPosition(20000)
        self.window.set_font_size(30)
        self.window.resize(760, 420)
        self.app.processEvents()
        self.assertEqual(view.title_layouts[self.first].columns, 1)
        self.assert_caret_visible(editor)
        self.assertEqual(self.outline.nodes[self.first].text, "あ" * 20000)

    def test_preedit_extends_vertical_scroll_and_ime_rect_follows_caret(self):
        view = self.window.view
        editor = view.title_edit
        editor.insert("文" * 200)
        self.app.processEvents()
        previous = view.item_scroll()
        QApplication.sendEvent(editor, QInputMethodEvent("みかくてい" * 30, []))
        self.app.processEvents()
        self.assertGreater(view.item_scroll(), previous)
        self.assertEqual(editor._layout().columns, 1)
        self.assertEqual(self.outline.nodes[self.first].text, "文" * 200)
        self.assert_caret_visible(editor)
        committed = QInputMethodEvent()
        committed.setCommitString("確定")
        QApplication.sendEvent(editor, committed)
        self.app.processEvents()
        self.assert_caret_visible(editor)
        self.assertEqual(self.outline.nodes[self.first].text, "文" * 200 + "確定")

    def test_note_explicit_columns_scroll_both_axes_without_automatic_wrapping(self):
        view = self.window.view
        view.begin_edit(self.first, "note")
        editor = view.note_edit
        text = "\n".join(["補" * 100] * 50)
        editor.insert(text)
        self.app.processEvents()
        self.assertEqual(view.note_layouts[self.first].columns, 50)
        self.assertGreater(view.horizontalScrollBar().maximum(), 0)
        self.assertGreater(view.item_scroll(), 0)
        self.assert_caret_visible(editor)
        editor.setCursorPosition(0)
        self.app.processEvents()
        self.assert_caret_visible(editor)
        self.assertEqual(editor.cursorPositionAt(editor.caret_rect().center()), 0)
        self.assertEqual(self.outline.nodes[self.first].note, text)

    def test_thousand_levels_scroll_into_view_without_flattening_steps(self):
        parent = self.first
        for depth in range(1, 1001):
            node = Node("depth-" + str(depth), text="深", parent=parent)
            self.outline.nodes[node.id] = node
            self.outline.nodes[parent].children.append(node.id)
            parent = node.id
        view = self.window.view
        view.rebuild(selected=parent)
        self.app.processEvents()
        self.assertEqual(view.rows[-1], (parent, 1000))
        self.assertTrue(view.viewport().rect().intersects(view.field_rects(view.row_lookup[parent])[0]))
        self.assertEqual(view.field_rects(1000)[0].top() - view.field_rects(999)[0].top(), view.indent)
        self.assertEqual(view.verticalScrollBar().value(), 0)
        rightmost = next(row for row in view.visible_row_indices()
                         if view.field_rects(row)[0].left() < view.viewport().width()
                         and view.field_rects(row)[0].right() >= 0)
        self.assertEqual(view.field_rects(rightmost)[0].top(), 48)
        self.assertGreater(view.horizontalScrollBar().maximum(), 0)
        self.assert_caret_visible(view.title_edit)
        self.assertEqual(view.title_layouts[parent].columns, 1)

    def test_font_and_writing_mode_persist_without_document_changes(self):
        self.window.view.title_edit.insert("読みやすい大きさに変える😀")
        self.window.view.title_edit.setSelection(2, 4)
        before = self.outline.to_dict()
        before.pop("appearance", None)

        def assert_manuscript_unchanged():
            current = self.outline.to_dict()
            current.pop("appearance", None)
            self.assertEqual(current, before)

        self.window.set_font_size(24)
        self.assertEqual(self.window.font_size, 24)
        self.assertEqual(self.window.view.title_edit.font().pointSize(), 24)
        assert_manuscript_unchanged()
        self.assertEqual(self.outline.appearance, {"font_size": 24, "writing_mode": "vertical"})
        self.window.writing_button.setChecked(False)
        self.assertEqual(self.window.writing_mode, "horizontal")
        assert_manuscript_unchanged()
        self.assertEqual(self.outline.appearance, {"font_size": 24, "writing_mode": "horizontal"})
        self.window.writing_button.setChecked(True)
        assert_manuscript_unchanged()
        self.assertEqual(self.outline.appearance, {"font_size": 24, "writing_mode": "vertical"})
        self.assertTrue(self.window.save())
        other = MainWindow(self.store.load(), self.store)
        try:
            self.assertEqual(other.font_size, 24)
            self.assertEqual(other.writing_mode, "vertical")
            self.assertEqual(other.outline.to_dict(), self.outline.to_dict())
        finally:
            other.timer.stop()
            other.dirty = False
            other.close()
            other.deleteLater()


if __name__ == "__main__":
    unittest.main()
